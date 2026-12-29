//! Alpha ordinary departures and dormant scheduling wakes.
//! Port of mowerOrdinaryPlanning.ts and mowerOrdinaryPlanningWake.ts (MIT).

use super::{
    coordination,
    data::{Data, Transitions},
    dorm, exhaust, metadata, shared,
    task::{self, T, Task},
};
use crate::{
    arrangement::{Arrangement, OpSet},
    model::*,
};
use indexmap::IndexMap;

mod admission;
mod handoff;
mod policy;
#[cfg(test)]
mod tests;
pub use admission::get_resting_plan;
pub(crate) use handoff::{
    conditional_departure, confirm_cover_moves, cover_moves_complete, ordinary_handoff,
};
pub(crate) use policy::rest_due;
pub use policy::{coordination_needed, exhaust_groups, pending_departure};

pub type BlockedCallback<'a> = &'a dyn Fn(&[Op]);

/// Claims and urgent reservations are captured separately from the original
/// queue. Departures inspect Off tasks, and a retained owner can refer to any
/// other task during a dependency check. Without either, there are no records
/// to copy. Preserve whether a queue existed for the fallback in forecasts.
pub(crate) struct Pending {
    tasks: Vec<Task>,
    queued: usize,
    present: bool,
}
impl Pending {
    pub(crate) fn capture<'a>(
        queued: impl Iterator<Item = &'a Task> + Clone,
        parked: impl Iterator<Item = &'a Task> + Clone,
    ) -> Self {
        let mut present = false;
        let copy = queued.clone().chain(parked.clone()).any(|t| {
            present = true;
            t.kind == T::Off || t.retains()
        });
        if !copy {
            return Self {
                tasks: vec![],
                queued: 0,
                present,
            };
        }
        let mut tasks: Vec<_> = queued.cloned().collect();
        let queued = tasks.len();
        tasks.extend(parked.cloned());
        Self {
            tasks,
            queued,
            present,
        }
    }
    pub(crate) fn tasks(&self) -> Option<&[Task]> {
        self.present.then_some(&self.tasks)
    }
    pub(crate) fn queued(&self) -> &[Task] {
        &self.tasks[..self.queued]
    }
}

#[derive(Default, Copy, Clone)]
pub struct Options<'a> {
    pub names: OpSet,
    pub slots: u128,
    pub tasks: Option<&'a [Task]>,
    pub retained: Option<&'a [Task]>,
    pub request_names: Option<&'a [Op]>,
    pub returning: OpSet,
    pub returning_groups: &'a [Group],
    pub urgent: bool,
    pub adjust_for_run_orders: bool,
    pub pending_supporters: OpSet,
    pub on_blocked: Option<BlockedCallback<'a>>,
}

impl Options<'_> {
    fn protected(&self, d: &Data) -> (OpSet, u128) {
        let retained = self
            .retained
            .or(self.tasks)
            .unwrap_or_default()
            .iter()
            .filter(|t| {
                t.retains()
                    && (t.kind == T::On
                        || !t.recovery_restore.is_empty()
                        || t.started
                        || t.backup_active
                        || t.locked)
            });
        let (names, slots) = dorm::reservations_iter(d, retained, NONE);
        (self.names.union(names), self.slots | slots)
    }
}

pub fn has_wake(tasks: &[Task], fresh: &Task, current: Option<usize>) -> bool {
    tasks.iter().any(|t| {
        Some(t.id) != current
            && t.time <= fresh.time
            && t.is_plain()
            && fresh.is_plain()
            && t.kind == fresh.kind
            && t.plan.is_empty()
            && fresh.plan.is_empty()
            && t.metadata == fresh.metadata
            && t.request == fresh.request
            && t.adjusted == fresh.adjusted
            && t.strict == fresh.strict
            && t.limit == fresh.limit
            && t.failure.is_none()
            && fresh.failure.is_none()
            && t.retained == fresh.retained
            && t.derived == fresh.derived
            && t.initial == fresh.initial
            && t.backup_active == fresh.backup_active
            && t.started == fresh.started
            && t.locked == fresh.locked
    })
}

pub fn near(d: &Data, tasks: &[Task]) -> bool {
    task::find(tasks, |t| !t.kind.run() && t.time < d.now + 15 * SECOND).is_some()
}

pub fn plan(d: &mut Data, q: &mut Vec<Task>, names: OpSet, slots: u128) -> Result<(), String> {
    let (reserved, protected) = coordination::reservations(d, q, None);
    let o = Options {
        names: names.union(reserved),
        slots: slots | protected,
        pending_supporters: coordination::pending_supporters(q),
        ..Options::default()
    };
    plan_with(d, q, &o)
}

pub fn plan_with(d: &mut Data, q: &mut Vec<Task>, o: &Options) -> Result<(), String> {
    if task::find(q, |t| t.kind == T::Off).is_some() {
        return Ok(());
    }
    // In Alpha the outer planner refreshes metadata first. Resting takes its
    // mood snapshot between this refresh and the inner metadata pass.
    let ordinary = metadata::ordinary_fixed_point(d, q);
    metadata::plan(d, q)?;
    let stable = ordinary && metadata::ordinary_fixed_point(d, q);
    let plan = plan_rest(
        d,
        q,
        o,
        if stable {
            Returns::Current
        } else {
            Returns::Schedule
        },
    )?;
    let moves = reorder(
        d,
        &plan,
        &Options {
            retained: Some(q),
            ..*o
        },
    );
    if moves.is_empty() {
        return Ok(());
    }
    if plan.is_empty() {
        q.push(Task::new(T::Empty, d.now).with_plan(moves));
    } else {
        let task = q.last_mut().expect("new ordinary departure");
        debug_assert_eq!(task.kind, T::Off);
        task.plan.overlay(&moves, &d.rules.sizes);
    }
    Ok(())
}

pub fn resting(d: &mut Data, q: &mut Vec<Task>, o: &Options) -> Result<Arrangement, String> {
    plan_rest(d, q, o, Returns::Schedule)
}

enum Returns {
    Current,
    Schedule,
    Evidence,
}

pub(super) fn preview_rest(
    d: &mut Data,
    pending: &[Task],
    o: &Options,
) -> Result<(Arrangement, Vec<Task>), String> {
    // A retained task may inspect the full queue during validation. An
    // outstanding departure or coordination task can reserve a cover.
    let simple = pending.iter().all(|t| {
        matches!(
            t.kind,
            T::On | T::Release | T::Fia | T::RunOrder | T::Refresh | T::Empty
        ) && !t.retains()
            && !t.locked
            && !t.backup_active
            && !t.exhaust_support
            && t.request.is_none()
            && !t.coordination
    });
    let mut local = if simple { Vec::new() } else { pending.to_vec() };
    let plan = plan_rest(
        d,
        &mut local,
        o,
        if simple {
            Returns::Evidence
        } else {
            Returns::Schedule
        },
    )?;
    Ok((plan, local))
}

/// A pending exhaust may become feasible in the return preview. Do not
/// spend its only available cover on an incidental ordinary departure.
/// Both trials include bed admission and leave the live state untouched.
fn protect_due_exhaust(d: &Data, tasks: &[Task], o: &mut Options) {
    for t in tasks {
        if t.kind != T::Exhaust
            || t.coordination
            || !t.dependency_wait
            || t.time > d.now
            || !t.plan.is_empty()
        {
            continue;
        }
        let origins = super::urgent::origins(d, t);
        if origins.is_empty()
            || !origins
                .iter()
                .all(|&id| d.has(id) && d.spec(id).exhaust && d.working(id))
        {
            continue;
        }
        let mut members = Vec::new();
        for &id in origins.iter() {
            let group = d.group(id);
            let unit = if group == 0 {
                std::slice::from_ref(&id)
            } else {
                &d.rules.members[group][..]
            };
            for &member in unit {
                if !members.contains(&member) {
                    members.push(member);
                }
            }
        }
        if pending_departure(d, tasks, &members, &origins)
            || tasks
                .iter()
                .any(|s| s.exhaust_support && s.requests.iter().any(|id| members.contains(id)))
        {
            continue;
        }
        let trial = |names| {
            let mut state = d.project(&[], &Transitions::new());
            let mut covers = Vec::new();
            let ok = get_resting_plan(
                &mut state,
                &members,
                &mut covers,
                &mut Arrangement::default(),
                &Options {
                    names,
                    request_names: Some(&origins),
                    tasks: Some(tasks),
                    on_blocked: None,
                    ..*o
                },
            );
            ok.then_some(covers)
        };
        let mut reserved = o.names;
        if let Some(covers) = trial(o.names) {
            for cover in covers {
                if d.working(cover) {
                    continue;
                }
                let mut without = o.names;
                without.insert(cover);
                if trial(without).is_none() {
                    reserved.insert(cover);
                }
            }
        }
        o.names = reserved;
    }
}

fn plan_rest(
    d: &mut Data,
    q: &mut Vec<Task>,
    o: &Options,
    returns: Returns,
) -> Result<Arrangement, String> {
    // Capture the measured moods before the metadata pass. Reservation
    // eligibility is pure. Filtering before the stable sort keeps ties in
    // the original roster order and avoids sorting workers still on duty.
    let mut ranked: smallvec::SmallVec<[(Op, f64); 64]> = d
        .rules
        .ordinary_owners
        .iter()
        .copied()
        .filter_map(|id| Some((id, d.candidate_mood(id)?)))
        .collect();
    match returns {
        Returns::Current => {}
        Returns::Schedule => metadata::plan(d, q)?,
        Returns::Evidence => metadata::preview_evidence(d),
    }
    let mut options = *o;
    protect_due_exhaust(d, q, &mut options);
    let o = &options;
    let exhausted = exhaust_groups(d);
    ranked.retain(|&mut (id, m)| policy::eligible(d, id, m, o, exhausted, false));
    if ranked.is_empty() {
        return Ok(Arrangement::default());
    }
    ranked.sort_by(|&(a, am), &(b, bm)| (am - d.spec(a).lower).total_cmp(&(bm - d.spec(b).lower)));
    let current = dorm::active_high(d);
    let effective = d
        .beds
        .iter()
        .filter(|b| !b.group && d.effective_free(b, &[], &[]))
        .count();
    let advanced = &d.plan.advanced;
    let ideal = if dorm::average_mood(d) > advanced.resting_threshold * advanced.rescue_threshold {
        effective.min(4)
    } else {
        effective
    };
    let mut requests = Vec::new();
    let mut replacements = Vec::new();
    let mut admissions = IndexMap::new();
    let mut plan = Arrangement::default();
    let mut attempted = Vec::new();
    let mut high_done = false;
    let first_handoff = q.len();
    for (id, _) in ranked {
        let group = d.group(id);
        if replacements.contains(&id) {
            continue;
        }
        if high_done || current + replacements.len() >= ideal && dorm::available_free(d, true) == 0
        {
            let standby = if group != 0 {
                dorm::standby_candidates(d, &d.members(group))
            } else {
                dorm::standby_candidates(d, &[id])
            };
            let tier = dorm::tier(d, id);
            let preempt = tier <= 2
                && d.beds.iter().any(|b| {
                    !b.group
                        && b.name != NONE
                        && dorm::tier(d, b.name) > tier
                        && dorm::slot_takable(d, b, id, &[], &Arrangement::default())
                });
            let group_bed = group != 0
                && d.beds.iter().any(|b| {
                    (b.group || b.auto_free) && d.group(d.rules.primary[b.position]) == group
                });
            if standby.is_empty() && !preempt && !group_bed {
                high_done = true;
                continue;
            }
        }
        if d.spec(id).multi()
            && d.spec(id).shift_group == 0
            && (!d.spec(id).independent()
                || shared::has_resting_binding(d, id, &Transitions::new()))
        {
            continue;
        }
        if group != 0 {
            if attempted.contains(&group) {
                continue;
            }
            attempted.push(group);
        }
        let rules = d.rules.clone();
        let request = [id];
        let members = if group != 0 {
            rules.members[group].as_slice()
        } else {
            &request
        };
        if pending_departure(d, q, members, &request)
            || pending_departure(d, o.tasks.unwrap_or_default(), members, &request)
        {
            continue;
        }
        let attempt = Options {
            request_names: Some(&request),
            tasks: (!q.is_empty()).then_some(q),
            ..*o
        };
        if admission::attempt(
            d,
            members,
            &mut replacements,
            &mut plan,
            &attempt,
            &mut admissions,
        ) {
            requests.push(id);
            continue;
        }
        if let Some(blocked) = o.on_blocked {
            blocked(members);
        }
        if q.iter()
            .any(|t| t.exhaust_support && t.requests.iter().any(|id| members.contains(id)))
        {
            continue;
        }
        let mut support = Options {
            request_names: Some(&request),
            urgent: false,
            ..*o
        };
        if support.tasks.is_none() && !q.is_empty() {
            support.tasks = Some(q);
        }
        support.names.extend(replacements.iter().copied());
        // Earlier handoffs in this pass were not in the frozen queue.
        // A second handoff cannot promise the same cover or destination.
        for sibling in &q[first_handoff..] {
            support.names.extend(sibling.plan.names());
            support.slots |= sibling.plan.addressed();
        }
        for (&s, &name) in &admissions {
            support.names.insert(name);
            support.slots |= 1 << s;
        }
        if let Some(swap) = exhaust::support(d, members, &support).filter(|p| !p.is_empty()) {
            let mut task = Task::new(T::Correction, d.now).with_plan(swap);
            task.exhaust_support = true;
            task.coordination = true;
            task.requests.push(id);
            q.push(task);
        }
    }
    if !plan.is_empty() {
        let mut task = Task::new(T::Off, d.now).with_plan(plan.clone());
        task.coordination = !requests.is_empty();
        task.requests = requests;
        q.push(task);
    }
    Ok(plan)
}

/// Every destination is known before freeing source beds. This prevents
/// erasing a previous admission when two residents exchange positions.
pub fn reorder(d: &mut Data, plan: &Arrangement, o: &Options) -> Arrangement {
    let (names, slots) = o.protected(d);
    let protected = |s: Slot, id: Op| names.contains(id) || slots & (1 << s) != 0;
    let assigned: OpSet = plan.names().collect();
    if !assigned.is_empty() {
        for i in 0..d.beds.len() {
            let b = d.beds[i];
            if !b.group && assigned.contains(b.name) && !protected(b.position, b.name) {
                d.beds[i].reset();
            }
        }
    }
    let mut active = smallvec::SmallVec::<[Group; 8]>::new();
    let mut inactive = smallvec::SmallVec::<[Group; 8]>::new();
    for (g, v) in shared::transitions(d, plan) {
        if v { active.push(g) } else { inactive.push(g) }
    }
    let destinations = d
        .beds
        .iter()
        .filter(|b| !b.group && b.name != NONE && d.effective_free(b, &inactive, &active))
        .fold(0u128, |slots, b| slots | (1 << b.position));
    let mut result = Arrangement::default();
    for b in &d.beds {
        let s = b.position;
        if b.group || destinations & (1 << s) == 0 || protected(s, b.name) {
            continue;
        }
        let old = d.pos(b.name);
        if s == old {
            continue;
        }
        result.set(s, b.name, d.rules.sizes[room(s)]);
        if old != NONE && d.dynamic_dorm(old, NONE) && destinations & (1 << old) == 0 {
            result.set(old, FREE, d.rules.sizes[room(old)]);
        }
    }
    dorm::prioritize(d, result, plan, slots, names)
}

pub fn support_admission(d: &Data, names: &[Op], o: &Options) -> Option<Arrangement> {
    let mut trial = d.project(&[], &Transitions::new());
    let mut members = Vec::new();
    for &id in names {
        if !d.has(id) {
            continue;
        }
        if d.group(id) != 0 {
            for &n in &d.rules.members[d.group(id)] {
                if !members.contains(&n) {
                    members.push(n);
                }
            }
        } else if !members.contains(&id) {
            members.push(id);
        }
    }
    let mut plan = Arrangement::default();
    let options = Options {
        request_names: Some(o.request_names.unwrap_or(names)),
        ..*o
    };
    if members.is_empty()
        || !get_resting_plan(&mut trial, &members, &mut Vec::new(), &mut plan, &options)
    {
        return None;
    }
    for (r, row) in reorder(&mut trial, &plan, o).0 {
        plan.insert(r, row);
    }
    (!plan.is_empty()).then_some(plan)
}
