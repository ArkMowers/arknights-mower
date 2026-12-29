//! Full in-memory shift replay from mowerShiftCycle.ts (MIT).
//! Position changes and derived work stay local until the backup selection,
//! recovery obligations and final arrangement agree.
use super::{
    backup as rules, correction,
    data::{Data, Transitions},
    dorm as beds, exhaust,
    ordinary::{self, Options},
    preview::Preview,
    recovery, requests, retained, retention, shared,
    task::{self, T, Task},
};
use crate::{
    arrangement::{Arrangement, OpSet},
    conditions::Selection,
    model::*,
};
use indexmap::IndexSet;
mod cycle;
mod intent;
mod required;
mod switch;
#[cfg(test)]
mod tests;
pub use intent::coalesce;
pub use switch::backup;

pub(super) fn selection(d: &Data, t: &Task) -> Selection {
    Selection {
        plans: t.conditions.unwrap_or(d.selection.plans),
        groups: t.backup_group.unwrap_or(d.selection.groups),
    }
}

fn eligible_for_delay(t: &Task) -> bool {
    t.kind == T::On
        && !t.initial
        && !t.retains()
        && !t.started
        && !t.backup_active
        && !t.locked
        && t.explicit == 0
        && !t.exhaust_support
        && t.recovery_restore.is_empty()
}

enum Update {
    Keep,
    Remove(Vec<usize>),
    Replace(Vec<Task>),
}

/// Split only work requested by the source. Moves introduced by the forecast
/// may no longer be valid when the delayed parent next becomes executable.
#[allow(clippy::too_many_arguments)]
fn delay(
    d: &mut Data,
    t: &mut Task,
    requested: &Arrangement,
    cycle: &cycle::Cycle<'_>,
    effective: &mut Data,
    pending: Vec<Task>,
    deadline: i64,
    groups: &[Group],
    o: &Options,
) -> Result<Update, Preview> {
    let mut work = requested.clone();
    work.0.retain(|(r, _)| !dorm(*r));
    let mut split = Task::new(t.kind, t.time).with_plan(work);
    let mut independent = vec![];
    let unfinished = groups
        .iter()
        .flat_map(|&g| effective.rules.members[g].iter().copied())
        .collect();
    recovery::split(d, &mut split, &mut independent, unfinished, true);
    if independent.is_empty() {
        t.time = t.time.max(deadline);
        return Ok(Update::Keep);
    }
    let mut delayed = t.clone();
    delayed.plan = split.plan;
    delayed.shifts.clear();
    delayed.intent = None;
    delayed.conditions = None;
    delayed.time = delayed.time.max(deadline);
    let mut trial = pending;
    trial.push(delayed.clone());
    for mut sibling in independent {
        sibling.time = std::iter::once(&*t)
            .chain(cycle.queued.iter().copied())
            .filter(|src| {
                sibling.plan.cells().any(|(s, n)| {
                    n != CURRENT && intent::source(src).row(room(s)).get(s % WIDTH) == Some(&n)
                })
            })
            .map(|src| src.time)
            .min()
            .unwrap_or(t.time);
        trial.push(sibling.clone());
        prepare(d, &mut sibling, &mut trial, o)?;
    }
    *t = delayed;
    Ok(Update::Replace(trial))
}

fn replay(d: &mut Data, t: &mut Task, q: &[Task], o: &Options) -> Result<Update, Preview> {
    if t.preview_veto.is_some() {
        t.preview_veto = None;
    }
    if t.backup_active || t.started {
        return Ok(Update::Keep);
    }
    if let Some(plan) = &mut t.intent {
        shared::complete_return(d, plan);
    } else {
        shared::complete_return(d, &mut t.plan);
    }
    if t.fia_target.is_some() {
        return Ok(Update::Keep);
    }
    if t.exhaust_support
        || task::priority_near_fill(q, d.now, d.now, o.adjust_for_run_orders)
        || t.locked
        || q.iter().any(|other| {
            other.id != t.id
                && (other.kind == T::Fia && other.time <= d.now
                    || other.backup_active
                    || other.locked)
        })
    {
        let pending: Vec<_> = q.iter().filter(|p| p.id != t.id).cloned().collect();
        backup(d, t, &pending)?;
        if !t.exhaust_support {
            let (names, slots) =
                beds::reservations_iter(d, pending.iter().filter(|p| p.kind != T::On), NONE);
            t.plan = beds::isolate(
                d,
                std::mem::take(&mut t.plan),
                slots | t.explicit,
                names,
                OpSet::default(),
            );
        }
        return Ok(Update::Keep);
    }
    let selected = d.select()?;
    let mut initial = d.swap(selected)?;
    let (mut cycle, mut step) = cycle::Cycle::new(d, t, q, &initial);
    let requested = step.plan.clone();
    let mut intent = Arrangement::default();
    let mut pending: Vec<_> = q
        .iter()
        .filter(|p| p.id != t.id && !cycle.queued.iter().any(|c| c.id == p.id))
        .cloned()
        .collect();
    let signatures = exhaust::signatures(d, &pending);
    let mut sim = d.project(&[], &Transitions::new());
    for pass in 0..64 {
        backup(&mut sim, &mut step, &pending)?;
        if pass == 0 {
            intent = intent::source(&step).clone();
            t.preview_veto = step.preview_veto.clone();
        }
        let next = selection(&sim, &step);
        cycle.required.remember(&step.plan, sim.explicit(next));
        sim.change_rules(next)?;
        requests::validate(&sim)?;
        cycle.released.extend(step.released.iter().copied());
        for &n in &cycle.released {
            if !sim.free_excluded(n) {
                sim.claims_mut().extra_blacklist.insert(n);
            }
        }
        exhaust::invalidate(&sim, &mut pending, &signatures);
        let active = retention::pending(&sim, &pending);
        cycle.apply(&mut sim, &mut step, &active)?;
        if let Some(more) = cycle.next(&mut sim, &step, &active, o)? {
            step = more;
            continue;
        }
        let final_plan = cycle.final_plan(d, &sim, &active, &intent)?;
        cycle.required.verify(d, &sim)?;
        if required::cancelled(d, &sim, t, &intent, &cycle.queued, &final_plan) {
            return Err(Preview::Blocked(
                "原下班意图被完全取消，仅剩普通填床换位，保留原任务，暂不执行换人".into(),
            ));
        }
        if eligible_for_delay(t) {
            let mut alternative;
            let effective = if sim.selection == selected {
                &mut initial
            } else {
                alternative = d.swap(sim.selection)?;
                &mut alternative
            };
            let mut delayed = vec![];
            if let Some(deadline) = recovery::restored(d, effective, &cycle.groups, &mut delayed) {
                return delay(
                    d, t, &requested, &cycle, effective, pending, deadline, &delayed, o,
                );
            }
        }
        let consumed = cycle.queued.iter().map(|q| q.id).collect();
        cycle.publish(d, t, &sim, final_plan, intent);
        return Ok(Update::Remove(consumed));
    }
    Err(Preview::Blocked(
        "完整换班预演未收敛，保留原任务，暂不执行换人".into(),
    ))
}

/// The caller owns the active task separately. Queued copies with the same
/// identity are excluded from all pending claims and synchronized on success.
pub fn prepare(d: &mut Data, t: &mut Task, q: &mut Vec<Task>, o: &Options) -> Result<(), Preview> {
    match replay(d, t, q, o)? {
        Update::Keep => {}
        Update::Remove(ids) => q.retain(|other| !ids.contains(&other.id)),
        Update::Replace(tasks) => *q = tasks,
    }
    if let Some(existing) = q.iter_mut().find(|other| other.id == t.id) {
        *existing = t.clone();
    }
    Ok(())
}
