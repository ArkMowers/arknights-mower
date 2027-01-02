//! Evidence for retrying a retained task. An elapsed interval or a projected
//! mood is never a fresh room observation.
use super::{Simulation, arrange::RoomError};
use crate::{
    arrangement::{Arrangement, OpSet},
    model::*,
    plan::{Mode, Rules},
    scheduler::{
        coordination, correction,
        data::Data,
        retained, retention, shared,
        task::{Failure, T, Task},
    },
};
use smallvec::SmallVec;
use std::sync::Arc;

mod lifecycle;
#[cfg(test)]
mod tests;

#[derive(Debug, Clone, PartialEq, Eq)]
struct Follower {
    id: Op,
    home: Slot,
    groups: SmallVec<[Group; 4]>,
    covers: SmallVec<[Op; 8]>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
struct Occupant {
    id: Op,
    position: Slot,
    stamp: Option<i64>,
}

#[derive(Clone)]
pub struct Snapshot {
    plan: Arrangement,
    metadata: String,
    retention: Option<Arc<retention::Fingerprint>>,
    evidence: Option<Box<Evidence>>,
}

impl std::fmt::Debug for Snapshot {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Snapshot")
            .field("plan", &self.plan)
            .field("metadata", &self.metadata)
            .field("retention", &self.retention.is_some())
            .finish_non_exhaustive()
    }
}

#[derive(Clone)]
struct Evidence {
    rules: Arc<Rules>,
    completed: Vec<Op>,
    admissions: Vec<(Op, bool, Slot)>,
    groups: Vec<(Group, bool)>,
    products: Vec<Product>,
    followers: Vec<Follower>,
    eligibility: Vec<(Op, bool, bool, bool)>,
    reserved_slots: u128,
    occupants: Vec<Occupant>,
    resting: OpSet,
    coverage: Option<Coverage>,
}

/// An unchanged immutable plan fixes ordinary bindings. Shared owners can
/// still switch their active group and cover intersection during the wait.
#[derive(Clone)]
struct Coverage {
    order: Arc<[Op]>,
    followers: Vec<(Op, Group, Vec<Group>)>,
    dependencies: OpSet,
}

impl Coverage {
    fn capture(d: &Data, t: &Task) -> Self {
        let seeds: Vec<_> = t
            .metadata
            .split(',')
            .filter_map(|s| d.game().resolve(s))
            .collect();
        let followers = d
            .rules
            .followers
            .iter()
            .map(|&n| {
                (
                    n,
                    d.group(n),
                    shared::resting_bindings(d, n, &Default::default()),
                )
            })
            .collect();
        Self {
            order: d.order.clone(),
            followers,
            dependencies: coordination::dependencies(d, &seeds),
        }
    }
    fn unchanged(&self, d: &Data) -> bool {
        Arc::ptr_eq(&self.order, &d.order)
            && self.followers.iter().all(|(n, g, groups)| {
                d.group(*n) == *g
                    && d.spec(*n)
                        .bindings
                        .iter()
                        .map(|b| b.group)
                        .filter(|&g| g != 0 && d.group_resting(g))
                        .eq(groups.iter().copied())
            })
    }
}

fn equivalent_rules(d: &Data, saved: &Rules, rooms: &[Room]) -> bool {
    let selected = |bits: u128| {
        d.plan
            .layers
            .iter()
            .enumerate()
            .filter(move |(i, _)| bits & (1u128 << i) != 0)
            .map(|(_, l)| &l.requests)
    };
    let same_request =
        |v: &crate::plan::Request| -> (Group, bool, Mode) { (v.group, v.off, v.mode) };
    saved.active.count_ones() == d.rules.active.count_ones()
        && selected(saved.active)
            .zip(selected(d.rules.active))
            .all(|(a, b)| a.iter().map(same_request).eq(b.iter().map(same_request)))
        && rooms.iter().all(|&r| {
            d.rules.sizes[r] == saved.sizes[r]
                && (0..saved.sizes[r]).all(|i| {
                    let s = slot(r, i);
                    let n = saved.primary[s];
                    n == d.rules.primary[s]
                        && (n >= CURRENT || saved.workers[n].bindings == d.spec(n).bindings)
                })
        })
}

fn slots(rooms: &[Room]) -> u128 {
    rooms.iter().fold(0u128, |mask, &r| {
        mask | (((1u128 << WIDTH) - 1) << slot(r, 0))
    })
}
fn watched(mask: u128, s: Slot) -> bool {
    s != NONE && mask & (1u128 << s) != 0
}

fn groups(d: &Data, t: &Task) -> Vec<(Group, bool)> {
    if !t.derived || t.kind != T::Correction {
        return vec![];
    }
    let mut groups = Vec::new();
    for (s, n) in t.plan.cells().filter(|&(_, n)| n != CURRENT) {
        for name in [n, d.rules.primary[s]] {
            if !d.has(name) {
                continue;
            }
            groups.push(d.group(name));
            groups.extend(d.spec(name).bindings.iter().map(|b| b.group));
        }
    }
    groups.sort_unstable();
    groups.dedup();
    groups
        .into_iter()
        .filter(|&g| g != 0)
        .map(|g| (g, d.group_resting(g)))
        .collect()
}

/// Walk in registration order. A retained task can compare the existing
/// rows directly, including the order of active bindings and their covers.
fn followers<'a>(
    d: &'a Data,
    t: &'a Task,
    names: &'a mut OpSet,
) -> impl Iterator<Item = Follower> + 'a {
    // Multi-binding operators are all current owners, in the same order as
    // the registration prefix. A former owner kept after a backup is inert.
    let order = &d.rules.followers;
    let changes = if order.is_empty() {
        Default::default()
    } else {
        let mut changes = shared::transitions(d, &t.plan);
        changes.extend(t.shifts.iter().map(|(&g, &resting)| (g, resting)));
        changes
    };
    order.iter().filter_map(move |&id| {
        let op = d.spec(id);
        if op.home % WIDTH >= t.plan.row(room(op.home)).len()
            && !op.bindings.iter().any(|b| changes.contains_key(&b.group))
        {
            return None;
        }
        let groups: SmallVec<[Group; 4]> = shared::active_bindings(d, id, &changes).collect();
        let covers = if groups.is_empty() {
            SmallVec::new()
        } else {
            shared::replacement_iter(d, id, &groups).collect()
        };
        names.insert(id);
        names.extend(covers.iter().copied());
        Some(Follower {
            id,
            home: op.home,
            groups,
            covers,
        })
    })
}

impl Evidence {
    fn capture(sim: &Simulation, t: &Task, rooms: &[Room], extra: &[Op]) -> Self {
        let d = &sim.data;
        let mask = slots(rooms);
        let coverage = (t.kind == T::Exhaust).then(|| Coverage::capture(d, t));
        let mut names = coverage
            .as_ref()
            .map(|v| v.dependencies)
            .unwrap_or_default();
        names.extend(t.plan.names());
        names.extend(extra.iter().copied());
        let followers = followers(d, t, &mut names).collect();
        let (reserved, claimed) =
            coordination::reserved_by(d, sim.owners().filter(|q| q.id != t.id), None);
        let mut resting = OpSet::default();
        let occupants = d
            .order
            .iter()
            .copied()
            .filter(|&id| names.contains(id) || watched(mask, d.pos(id)))
            .map(|id| {
                if d.resting(id) {
                    resting.insert(id);
                }
                let op = d.obs(id);
                Occupant {
                    id,
                    position: d.pos(id),
                    stamp: if op.prediction { None } else { op.stamp },
                }
            })
            .collect();
        Self {
            rules: d.rules.clone(),
            completed: t.completed.clone(),
            admissions: t
                .admissions
                .iter()
                .map(|&id| (id, d.free_excluded(id), d.spec(id).home))
                .collect(),
            groups: groups(d, t),
            products: rooms.iter().map(|&r| d.products[r]).collect(),
            followers,
            eligibility: names
                .ids()
                .map(|id| {
                    (
                        id,
                        d.claims.busy.contains(id),
                        d.claims.excluded.contains(id),
                        reserved.contains(id),
                    )
                })
                .collect(),
            reserved_slots: claimed & mask,
            occupants,
            resting,
            coverage,
        }
    }

    fn matches(&self, sim: &Simulation, t: &Task, rooms: &[Room], extra: &[Op]) -> bool {
        let d = &sim.data;
        let same = Arc::ptr_eq(&d.rules, &self.rules);
        if self.completed != t.completed
            || !same && !equivalent_rules(d, &self.rules, rooms)
            || !rooms
                .iter()
                .map(|&r| d.products[r])
                .eq(self.products.iter().copied())
            || !t
                .admissions
                .iter()
                .map(|&id| (id, d.free_excluded(id), d.spec(id).home))
                .eq(self.admissions.iter().copied())
            || groups(d, t) != self.groups
        {
            return false;
        }
        let mut names = if t.kind != T::Exhaust {
            OpSet::default()
        } else if let Some(c) = &self.coverage
            && same
            && c.unchanged(d)
        {
            c.dependencies
        } else {
            Coverage::capture(d, t).dependencies
        };
        names.extend(t.plan.names());
        names.extend(extra.iter().copied());
        let mut previous = self.followers.iter();
        if followers(d, t, &mut names).any(|row| previous.next() != Some(&row))
            || previous.next().is_some()
        {
            return false;
        }
        let mask = slots(rooms);
        let (reserved, claimed) =
            coordination::reserved_by(d, sim.owners().filter(|q| q.id != t.id), None);
        if claimed & mask != self.reserved_slots
            || !names
                .ids()
                .map(|id| {
                    (
                        id,
                        d.claims.busy.contains(id),
                        d.claims.excluded.contains(id),
                        reserved.contains(id),
                    )
                })
                .eq(self.eligibility.iter().copied())
        {
            return false;
        }
        let mut rows = self.occupants.iter();
        for &n in d.order.iter() {
            let position = d.pos(n);
            if !names.contains(n) && !watched(mask, position) {
                continue;
            }
            let Some(row) = rows.next() else { return false };
            let op = d.obs(n);
            if row.id != n || row.position != position || !op.prediction && row.stamp != op.stamp {
                return false;
            }
        }
        rows.next().is_none()
    }
}

impl Simulation {
    fn retention_evidence(&self, t: &Task, names: &[Op]) -> retention::Fingerprint {
        let owners = self
            .owners()
            .filter(|q| q.id != t.id)
            .cloned()
            .collect::<Vec<_>>();
        let d = &self.data;
        retention::fingerprint(d, &owners, names, d.select().unwrap_or(d.selection))
    }

    /// Synchronize by identity even if another task has the same time and plan.
    pub fn retain(
        &mut self,
        t: &mut Task,
        reason: &str,
        rooms: Vec<Room>,
        names: Vec<Op>,
        resource: bool,
    ) {
        self.retain_failure(
            t,
            Failure {
                reason: reason.into(),
                rooms,
                names,
                resource,
                ..Default::default()
            },
        );
    }

    fn retain_failure(&mut self, t: &mut Task, mut failure: Failure) {
        if failure.rooms.is_empty() {
            failure.rooms.extend(t.plan.rows().map(|(r, _)| r));
        }
        let retention = t
            .retention_wait
            .as_ref()
            .map(|ns| Arc::new(self.retention_evidence(t, ns)));
        let evidence = (retention.is_none() && failure.free_selection.is_none())
            .then(|| Box::new(Evidence::capture(self, t, &failure.rooms, &failure.names)));
        failure.snapshot = Some(Snapshot {
            plan: t.plan.clone(),
            metadata: t.metadata.clone(),
            retention,
            evidence,
        });
        t.failure = Some(Arc::new(failure));
        if let Some(original) = self.queue.iter_mut().find(|q| q.id == t.id) {
            *original = t.clone();
        } else {
            self.queue.push(t.clone());
        }
    }

    pub(super) fn retain_arrangement(
        &mut self,
        t: &mut Task,
        failed_room: Room,
        error: &RoomError,
    ) {
        t.retry_count = if t.retry_room == Some(failed_room) {
            t.retry_count + 1
        } else {
            1
        };
        t.retry_room = Some(failed_room);
        let time = t.time;
        t.retry_due.get_or_insert(time);
        let mut rooms: Vec<_> = t.plan.rows().map(|(r, _)| r).collect();
        if !rooms.contains(&failed_room) {
            rooms.push(failed_room)
        }
        let free_selection = matches!(error, RoomError::EmptyFreePool(_)).then_some(failed_room);
        self.retain_failure(
            t,
            Failure {
                rooms,
                resource: free_selection.is_some(),
                free_selection,
                reason: error.message(),
                ..Default::default()
            },
        );
    }

    pub fn resume_failures(&mut self) -> bool {
        let mut changed = false;
        let mut i = 0;
        while i < self.queue.len() {
            let task = &self.queue[i];
            let Some(f) = &task.failure else {
                i += 1;
                continue;
            };
            if retained::completed(&self.data, task) {
                self.queue.remove(i);
                changed = true;
                continue;
            }
            if task.working_check.is_none() && f.snapshot.is_some() {
                changed |= self.resume_one(i);
            }
            i += 1;
        }
        changed
    }

    fn resume_one(&mut self, i: usize) -> bool {
        let t = &self.queue[i];
        let f = t.failure.as_ref().unwrap();
        if f.reason.starts_with("组员尚未确认回满心情")
            || f.reason.starts_with("需要回满的主班心情尚未满足要求")
        {
            let mut correction = t.clone();
            if correction::prepare(&self.data, &mut correction, &self.pending_recovery()) {
                correction.failure = None;
                correction.dependency_wait = false;
                correction.retained = false;
                self.queue[i] = correction;
                return true;
            }
        }
        if let Some(e) = f.snapshot.as_ref().unwrap().evidence.as_ref() {
            let previous = e.resting;
            if !previous.is_empty() {
                retained::reconcile(&self.data, &mut self.queue[i], previous);
            }
        }
        let t = &self.queue[i];
        let f = t.failure.as_ref().unwrap();
        let saved = f.snapshot.as_ref().unwrap();
        if t.plan == saved.plan && t.metadata == saved.metadata {
            match (
                f.free_selection,
                &t.retention_wait,
                &saved.retention,
                &saved.evidence,
            ) {
                (Some(room), _, _, _) => {
                    if !self.free_selection_ready(t, room) {
                        return false;
                    }
                }
                (_, Some(ns), Some(prior), _) if self.retention_evidence(t, ns) == **prior => {
                    return false;
                }
                (_, None, None, Some(e)) if e.matches(self, t, &f.rooms, &f.names) => {
                    // A prediction replaces the old measurement without reopening dispatch.
                    // The next actual reading must still be visible, even at the old time.
                    if e.occupants
                        .iter()
                        .any(|r| r.stamp.is_some() && self.data.obs(r.id).prediction)
                    {
                        let f = Arc::make_mut(self.queue[i].failure.as_mut().unwrap());
                        let e = f.snapshot.as_mut().unwrap().evidence.as_mut().unwrap();
                        for row in &mut e.occupants {
                            if self.data.obs(row.id).prediction {
                                row.stamp = None;
                            }
                        }
                    }
                    return false;
                }
                _ => (),
            }
        }
        let mut resumed = t.clone();
        correction::refresh(&self.data, &mut resumed, &self.pending_recovery());
        resumed.failure = None;
        resumed.dependency_wait = false;
        resumed.retained = true;
        self.queue[i] = resumed;
        true
    }
}
