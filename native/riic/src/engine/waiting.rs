//! Recovery waits own the original task but do not participate in dispatch.
use super::Simulation;
use crate::{
    arrangement::{Arrangement, OpSet},
    model::*,
    scheduler::{
        correction,
        data::Data,
        dorm as beds,
        task::{self, T, Task},
    },
};
use indexmap::{IndexMap, IndexSet};
use std::borrow::Cow;

mod recovery;

pub struct Wait {
    pub task: Task,
    pub reason: &'static str,
    pub deadlines: IndexMap<Room, i64>,
    pub names: Vec<Op>,
    pub rooms: Vec<Room>,
    conditions: u128,
    observed: Option<OpSet>,
    evidence: Evidence,
    reservations: Option<Reservations>,
}

#[derive(Default, PartialEq, Eq)]
struct Evidence {
    conditions: u128,
    groups: Vec<(Group, bool)>,
    actors: Vec<(Op, Slot, Slot, Option<i64>)>,
    beds: Vec<(Slot, Op, Option<i64>)>,
}

#[derive(Default, PartialEq, Eq)]
struct Reservations {
    related: Vec<(T, i64, Arrangement, bool, bool)>,
    beds: Vec<(Slot, Op)>,
    names: OpSet,
}

impl Wait {
    fn evidence(&self, d: &Data) -> Evidence {
        let mut groups = IndexSet::new();
        for &id in &self.names {
            if d.has(id) {
                groups.insert(d.group(id));
                groups.extend(d.spec(id).bindings.iter().map(|b| b.group))
            }
        }
        let selected: OpSet = self.names.iter().copied().collect();
        let actors = d
            .order
            .iter()
            .copied()
            .filter(|&n| selected.contains(n) || self.rooms.contains(&room(d.pos(n))))
            .map(|n| {
                let op = d.obs(n);
                let stamp = if self.observed.is_some_and(|names| !names.contains(n)) {
                    None
                } else if op.prediction {
                    self.evidence
                        .actors
                        .iter()
                        .find(|row| row.0 == n)
                        .and_then(|row| row.3)
                } else {
                    op.stamp
                };
                (n, d.spec(n).home, d.pos(n), stamp)
            })
            .collect();
        Evidence {
            conditions: d.selection.plans & self.conditions,
            groups: groups
                .into_iter()
                .filter(|&g| g != 0)
                .filter_map(|g| d.shifts.get(&g).map(|&value| (g, value)))
                .collect(),
            actors,
            beds: d
                .beds
                .iter()
                .filter(|b| self.rooms.contains(&room(b.position)))
                .map(|b| (b.position, b.name, b.time))
                .collect(),
        }
    }
    fn claims(&self, sim: &Simulation) -> Reservations {
        let mut related: Vec<_> = sim
            .owners()
            .filter(|t| {
                t.id != self.task.id
                    && t.plan.rows().any(|(r, row)| {
                        self.rooms.contains(&r) || row.iter().any(|id| self.names.contains(id))
                    })
            })
            .map(|t| (t.kind, t.time, t.plan.clone(), t.started, t.locked))
            .collect();
        // Moving an owner between the queue and the parked set changes no reservation.
        related.sort_unstable_by(|a, b| {
            (a.0.key(), a.1, &a.2.0, a.3, a.4).cmp(&(b.0.key(), b.1, &b.2.0, b.3, b.4))
        });
        Reservations {
            related,
            beds: sim
                .data
                .claims
                .reserved_beds
                .iter()
                .map(|(&s, &n)| (s, n))
                .collect(),
            names: sim.data.claims.reserved,
        }
    }
}

impl Simulation {
    /// Include parked owners in reservation checks, without changing dispatch order.
    pub fn pending_recovery(&self) -> Cow<'_, [Task]> {
        if self.runtime.waiting.is_empty() {
            return Cow::Borrowed(&self.queue);
        }
        Cow::Owned(self.owners().cloned().collect())
    }

    pub(super) fn owners(&self) -> impl Iterator<Item = &Task> + Clone {
        self.queue
            .iter()
            .chain(self.runtime.waiting.iter().map(|w| &w.task))
    }

    pub fn refresh_waiting_names(&mut self) {
        self.data.claims_mut().waiting = self
            .runtime
            .waiting
            .iter()
            .flat_map(|w| w.task.plan.names())
            .filter(|&n| self.data.has(n))
            .collect();
    }

    pub fn consume_pending(&mut self, id: usize) {
        task::consume(&mut self.queue, id);
        self.runtime.waiting.retain(|w| w.task.id != id);
        self.refresh_waiting_names();
    }

    pub fn next_preview_observation(&self) -> Option<i64> {
        self.runtime
            .waiting
            .iter()
            .flat_map(|w| w.deadlines.values().copied())
            .min()
    }

    /// A verified timer permits one room read. Only the result of that read
    /// can wake the original request.
    pub fn observe_preview(&mut self) {
        let mut rooms = IndexSet::new();
        for wait in &mut self.runtime.waiting {
            wait.deadlines.retain(|&r, due| {
                if *due > self.data.now {
                    return true;
                }
                rooms.insert(r);
                false
            });
        }
        for r in rooms {
            self.data.invalidate_dorm(r);
            self.read_room(r, u8::MAX);
        }
    }

    pub fn resume_preview(&mut self) -> bool {
        if self.runtime.waiting.is_empty() {
            return false;
        }
        // Determine all releases against the very same ownership state before
        // refreshing any derived correction that might change another plan.
        let released: Vec<_> = self
            .runtime
            .waiting
            .iter()
            .filter(|w| {
                w.evidence != w.evidence(&self.data)
                    || w.reservations
                        .as_ref()
                        .is_some_and(|old| *old != w.claims(self))
            })
            .map(|w| w.task.id)
            .collect();
        if released.is_empty() {
            return false;
        }
        let start = self.queue.len();
        for mut w in self
            .runtime
            .waiting
            .extract_if(.., |w| released.contains(&w.task.id))
        {
            if self.queue.iter().all(|t| t.id != w.task.id) {
                w.task.retained = true;
                self.queue.push(w.task);
            }
        }
        self.refresh_waiting_names();
        for i in start..self.queue.len() {
            if self.queue[i].derived {
                let mut t = self.queue[i].clone();
                correction::refresh(&self.data, &mut t, &self.pending_recovery());
                self.queue[i] = t;
            }
        }
        true
    }

    pub fn park_preview(&mut self, t: &mut Task, original: &Task, pending: &[Task]) -> bool {
        if !t.plan.is_empty()
            || !matches!(original.kind, T::On | T::Correction | T::Reorder)
            || original.started
            || original.backup_active
            || original.locked
            || !original.recovery_restore.is_empty()
            || t.conditions.is_some_and(|c| c != self.data.selection.plans)
        {
            return false;
        }
        let d = &self.data;
        let deadlines = recovery::return_timers(d, original);
        let mut names: IndexSet<_> = original.plan.names().collect();
        let mut rooms = IndexSet::new();
        let (reason, conditions, observed) = if deadlines.is_empty() {
            let Some((conditions, observed)) =
                t.preview_veto.as_ref().filter(|(bits, _)| *bits != 0)
            else {
                return false;
            };
            names.extend(observed.iter().copied());
            (
                "backup-veto",
                *conditions,
                Some(observed.iter().copied().collect()),
            )
        } else {
            names.extend(self.plan.conditions.observation_names.iter().copied());
            let groups: IndexSet<_> = names
                .iter()
                .map(|&n| d.group(n))
                .filter(|&g| g != 0)
                .collect();
            for &n in d.order.iter() {
                if groups.contains(&d.group(n)) {
                    names.insert(n);
                    names.extend(d.replacements(n).iter().copied());
                }
            }
            rooms.extend(original.plan.rows().map(|(r, _)| r));
            rooms.extend(deadlines.keys().copied());
            ("recovery", u128::MAX, None)
        };
        *t = original.clone();
        t.preview_veto = None;
        self.queue = pending.iter().filter(|q| q.id != t.id).cloned().collect();
        let mut wait = Wait {
            task: t.clone(),
            reason,
            deadlines,
            names: names.into_iter().collect(),
            rooms: rooms.into_iter().collect(),
            conditions,
            observed,
            evidence: Evidence::default(),
            reservations: None,
        };
        wait.evidence = wait.evidence(d);
        self.runtime.waiting.push(wait);
        self.refresh_waiting_names();
        true
    }

    pub fn park_departure(&mut self, t: &Task, blocked: &correction::Blocked) -> bool {
        if t.started || t.backup_active || t.locked {
            return false;
        }
        let d = &self.data;
        let Some(deadlines) = recovery::departure_timers(d, blocked) else {
            return false;
        };
        let p = &blocked.projection;
        let mut names: IndexSet<_> = blocked.names.iter().copied().collect();
        names.extend(self.plan.conditions.observation_names.iter().copied());
        names.extend(
            p.order
                .iter()
                .copied()
                .filter(|&n| d.has(n) && d.pos(n) != p.pos(n)),
        );
        names.extend(t.plan.names());
        for &n in &blocked.names {
            if p.has(n) {
                names.extend(p.replacements(n).iter().copied());
            }
        }
        let mut rooms: IndexSet<_> = t.plan.rows().map(|(r, _)| r).collect();
        rooms.extend(p.beds.iter().map(|b| room(b.position)));
        rooms.extend(
            (0..SLOTS)
                .filter(|&s| blocked.reserved & (1 << s) != 0)
                .map(room),
        );
        let mut wait = Wait {
            task: t.clone(),
            reason: "departure-bed",
            deadlines,
            names: names.into_iter().collect(),
            rooms: rooms.into_iter().collect(),
            conditions: u128::MAX,
            observed: None,
            evidence: Evidence::default(),
            reservations: None,
        };
        task::consume(&mut self.queue, t.id);
        wait.evidence = wait.evidence(d);
        wait.reservations = Some(wait.claims(self));
        self.runtime.waiting.push(wait);
        self.refresh_waiting_names();
        true
    }
}
