//! Alpha return planning. Preserve the original target of a pending return
//! across backup changes. The planning copy can consume only projected beds.
use super::{
    coordination,
    data::{Bed, Data, Transitions},
    derivation, dorm as beds, recovery, requests, shared,
    task::{self, T, Task},
};
use crate::{
    arrangement::{Arrangement, OpSet},
    model::*,
};
use smallvec::SmallVec;

mod batches;
mod generate;
#[cfg(test)]
mod tests;
use batches::{Batch, Kind};
use generate::Pending;

struct Protection {
    names: OpSet,
    slots: u128,
    groups: SmallVec<[Group; 8]>,
}
impl Protection {
    fn new(d: &Data, names: OpSet, slots: u128) -> Self {
        let groups = names
            .ids()
            .map(|n| d.group(n))
            .filter(|&g| g != 0)
            .collect();
        Self {
            names,
            slots,
            groups,
        }
    }
}

pub(super) fn single_return(d: &Data, b: Bed) -> Vec<Task> {
    generate::generate(
        d,
        smallvec::smallvec![Batch {
            due: d.now,
            names: smallvec::smallvec![b.name],
            kind: Kind::Ordinary,
        }],
        &[],
        &[],
        Vec::new(),
    )
}

pub fn returns(
    d: &mut Data,
    pending: &[Task],
    protected_names: OpSet,
    protected_slots: u128,
) -> Vec<Task> {
    let protection = Protection::new(d, protected_names, protected_slots);
    let batches = batches::batches(None, d, &protection);
    let generated = generate::generate(d, batches, &[], &[], Vec::new());
    derivation::admit(d, pending, generated, true)
}

pub fn limited(d: &Data, previous: &[Task]) -> Vec<Task> {
    let mut result = vec![];
    for b in &d.beds {
        let n = b.name;
        if b.group
            || !d.has(n)
            || !d.spec(n).limit
            || d.free_excluded(n)
            || d.pos(n) != b.position
            || !d.recovery_bed(b, n)
        {
            continue;
        }
        let done = d.complete(n);
        let Some(due) = (if done {
            Some(d.now)
        } else {
            b.time.map(|t| d.now.max(t))
        }) else {
            continue;
        };
        let limit = d.spec(n).upper;
        let mut edit = Arrangement::default();
        edit.set(b.position, FREE, d.rules.sizes[room(b.position)]);
        let source = Some((b.time, limit, done));
        let name = d.game().id(n);
        if let Some(old) = previous
            .iter()
            .find(|t| t.strict && t.metadata == name && t.limit_source == source && t.plan == edit)
        {
            result.push(old.clone());
        } else {
            let mut t = Task::new(T::Release, due).meta(name).with_plan(edit);
            t.strict = true;
            t.limit = Some(limit);
            t.limit_source = source;
            result.push(t);
        }
    }
    result
}

fn keep_pending(t: &Task) -> bool {
    t.request.is_some()
        || t.retains()
        || t.backup_active
        || t.locked
        || !matches!(t.kind, T::On | T::Release)
}

fn prune_queue(d: &Data, q: &mut Vec<Task>) {
    q.retain(keep_pending);
    if !q.iter().any(|t| t.kind == T::Fill) {
        return;
    }
    let reserved = q
        .iter()
        .filter(|t| t.kind != T::Fill)
        .fold(0, |bits, t| bits | t.plan.addressed());
    let vacancies = d
        .beds
        .iter()
        .filter(|b| {
            !b.group
                && b.name == NONE
                && reserved & (1 << b.position) == 0
                && d.effective_free(b, &[], &[])
                && d.at(b.position) == NONE
        })
        .fold(0u128, |s, b| s | (1 << b.position));
    q.retain(|t| {
        if t.kind != T::Fill || t.retains() || t.locked || !t.recovery_restore.is_empty() {
            return true;
        }
        let slots = if t.fill_plan.is_empty() {
            t.plan.addressed()
        } else {
            t.fill_plan.addressed()
        };
        slots != 0 && slots & !vacancies == 0
    })
}

/// Idle owners can still advance a group recovery deadline. Do that before
/// considering reservations or constructing a queued return.
fn idle_deadline(actual: &mut Data, d: &mut Data, id: Op) -> Option<recovery::Deadline> {
    let s = d.spec(id);
    let g = d.group(id);
    if d.pos(id) != NONE
        || s.dorm()
        || requests::held(d, g, false)
        || batches::waiting_for_binding(actual, id)
        || s.multi()
            && s.shift_group == 0
            && (!s.independent() || batches::waiting_for_binding(d, id))
        || g != 0 && s.standby()
    {
        return None;
    }
    let independent = s.independent();
    let recovery = if g == 0 {
        recovery::Deadline::default()
    } else {
        recovery::deadline(d, g)
    };
    let recovered = g != 0
        && d.plan.advanced.group_rest_in_full_on_mood_gap
        && d.group_resting(g)
        && d.observed_full(id)
        && !d.obs(id).prediction;
    if !(g == 0 && recovery::mood_complete(d, id)
        || recovered
        || d.complete(id)
        || independent && d.has_mood(id) && d.current_mood(id) >= d.spec(id).upper
        || recovery.strict() && d.observed_full(id))
    {
        return None;
    }
    if g != 0 {
        batches::sync(actual, d, g)
    }
    Some(recovery)
}

fn idle_returns(
    actual: &mut Data,
    d: &mut Data,
    q: &mut Vec<Task>,
    pending: &[Pending],
    p: &Protection,
    mut returning: OpSet,
    verify: bool,
) {
    let mut idle = d.idle_owners;
    while idle != 0 {
        let id = d.rules.primary[idle.trailing_zeros() as usize];
        idle &= idle - 1;
        let Some(recovery) = idle_deadline(actual, d, id) else {
            continue;
        };
        let g = d.group(id);
        let strict = recovery.strict();
        let full = |n| d.has_mood(n) && d.current_mood(n) >= d.spec(n).upper;
        if strict && recovery.time.is_none() {
            continue;
        }
        let members: SmallVec<[Op; 16]> = if g == 0 {
            smallvec::smallvec![id]
        } else {
            d.rules.members[g]
                .iter()
                .copied()
                .filter(|&n| !d.spec(n).independent())
                .collect()
        };
        if p.groups.contains(&g)
            || members
                .iter()
                .any(|&n| returning.contains(n) || p.names.contains(n) || d.claims.busy.contains(n))
        {
            continue;
        }
        if !strict
            && !members
                .iter()
                .copied()
                .filter(|&n| d.spec(n).anchor() && d.group(n) == g)
                .all(|n| {
                    d.pos(n) == NONE
                        && (d.spec(n).standby()
                            || d.group(n) == 0 && recovery::mood_complete(d, n)
                            || d.complete(n)
                            || full(n))
                })
        {
            continue;
        }
        let mut edit = Arrangement::default();
        for &n in &members {
            let home = d.spec(n).home;
            if home != NONE && (matches!(edit.get(home), NONE | CURRENT) || edit.get(home) == n) {
                edit.set(home, n, d.rules.sizes[room(home)])
            }
        }
        let transitions = shared::transitions(d, &edit);
        if !shared::normalize(d, &mut edit, &transitions, 0) {
            continue;
        }
        let participants: SmallVec<[Op; 16]> =
            members.into_iter().filter(|&n| edit.contains(n)).collect();
        let recalled = if beds::closes_beds(d, &edit) {
            beds::rebalance_closing(d, &mut edit, &participants, true)
        } else {
            // The no-migration case returns only the already checked participants.
            vec![]
        };
        if recalled
            .iter()
            .any(|&n| p.names.contains(n) || d.claims.busy.contains(n))
            || edit.addressed() & p.slots != 0
        {
            continue;
        }
        let due = recovery
            .time
            .unwrap_or(d.now)
            .max(generate::after_pending(&edit, pending));
        let task = Task::new(T::On, due).with_plan(edit);
        q.extend(derivation::admit(actual, q, vec![task], verify));
        returning.extend(participants);
        returning.extend(recalled);
    }
}

fn restore(actual: &Data, d: &Data, q: &mut Vec<Task>, p: &Protection) {
    if actual.rules.ranked_owners.is_empty() {
        return;
    }
    let (reserved, mut slots) = coordination::reservations(actual, q, None);
    let mut names = p.names.union(reserved);
    slots |= p.slots;
    for t in q
        .iter()
        .filter(|t| t.time <= d.now && !matches!(t.kind, T::On | T::Release))
    {
        names.extend(t.plan.names());
        slots |= t.plan.addressed();
        if t.kind == T::Exhaust {
            let origins: SmallVec<[Op; 8]> = t
                .metadata
                .split(',')
                .filter_map(|name| d.game().resolve(name))
                .collect();
            names = names.union(coordination::dependencies(d, &origins));
        }
    }
    let edit = coordination::preferred_restore(actual, names, slots);
    if !edit.is_empty() {
        let mut task = Task::new(T::Correction, d.now).with_plan(edit);
        task.exhaust_support = true;
        task.preferred_restore = true;
        q.push(task)
    }
}

/// The ordinary planner reads moods between two metadata passes. With only
/// disposable home returns and ordinary releases, the second pass prunes the
/// first pass's output and regenerates it from identical inputs. Keep both
/// passes if either queue has an exceptional owner, projected edit or timer.
pub(super) fn ordinary_fixed_point(d: &Data, q: &[Task]) -> bool {
    if !d.full_members.is_empty()
        || !d.return_times.is_empty()
        || d.idle.is_some_and(|t| d.now - t >= HOUR)
    {
        return false;
    }
    q.iter().all(|t| {
        if t.request.is_some()
            || t.retains()
            || t.backup_active
            || t.locked
            || t.strict
            || !t.recovery_restore.is_empty()
            || !t.urgent_names.is_empty()
            || t.urgent_slots != 0
        {
            return false;
        }
        match t.kind {
            T::On => {
                d.selection.plans == 0
                    || t.plan.cells().all(|(s, id)| {
                        id >= CURRENT
                            || (dorm(room(s)) && (!d.has(id) || !d.spec(id).dorm()))
                            || (d.has(id) && d.spec(id).home == s)
                    })
            }
            T::Release | T::RunOrder | T::Refresh | T::Fia | T::Empty => true,
            _ => false,
        }
    })
}

pub fn plan(actual: &mut Data, q: &mut Vec<Task>) -> Result<(), String> {
    let frozen = q.iter().any(|t| t.backup_active && t.failure.is_none());
    q.retain_mut(|t| {
        if t.kind != T::Release {
            return true;
        }
        // Ordinary releases are regenerated from the beds. Strict releases
        // still supply their original deadline to limited(), and a backup
        // can freeze the entire queue before regeneration.
        if !frozen && !t.strict && !keep_pending(t) {
            return false;
        }
        for n in t.targets(actual.game()).into_keys() {
            if actual.free_excluded(n) {
                t.remove_release(actual.game(), n)
            }
        }
        !t.plan.is_empty()
    });
    if frozen && q.iter().any(|t| t.backup_active && t.failure.is_none()) {
        return Ok(());
    }
    let limited = limited(actual, q);
    plan_alpha(actual, q, limited, true)
}

/// Preview the ordinary releases after a backup switch. The temporary queue
/// belongs to the caller. Recovery latches and idle observations stay local.
pub fn preview(actual: &mut Data, q: &mut Vec<Task>) -> Result<(), String> {
    let mut projection = actual.project(&[], &Transitions::new());
    plan_alpha(&mut projection, q, vec![], false)
}

fn refresh_evidence(actual: &mut Data) {
    for (g, &excluded) in actual.plan.excluded_gaps.iter().enumerate() {
        if excluded {
            actual.full_members.shift_remove(&g);
            actual.return_times.shift_remove(&g);
        }
    }
    actual.refresh_idle(false, None);
}

/// A shift trial consumes new departures and handoffs only. When there
/// are no pending edits or dependencies, return and release tasks would
/// be discarded immediately. Carry forward the recovery evidence alone.
pub(super) fn preview_evidence(actual: &mut Data) {
    refresh_evidence(actual);
    if !actual.plan.advanced.group_rest_in_full_on_mood_gap && actual.full_members.is_empty() {
        return;
    }
    let mut d = actual.project(&[], &Transitions::new());
    batches::sync_beds(actual, &mut d);
    let mut idle = d.idle_owners;
    while idle != 0 {
        let id = d.rules.primary[idle.trailing_zeros() as usize];
        idle &= idle - 1;
        idle_deadline(actual, &mut d, id);
    }
}

fn plan_alpha(
    actual: &mut Data,
    q: &mut Vec<Task>,
    limited: Vec<Task>,
    verify: bool,
) -> Result<(), String> {
    refresh_evidence(actual);
    // A backup can retain a target from the previous plan. The final
    // assignment per operator wins before disposable returns are pruned.
    let mut existing = [Position::default(); OpSet::LIMIT];
    let mut names = OpSet::default();
    let mut slots = 0;
    for task in q.iter() {
        if task.locked {
            names = names.union(task.lock_names);
            slots |= task.lock_slots
        }
        if actual.selection.plans != 0 && task.kind == T::On {
            for (s, id) in task.plan.cells() {
                if id < OpSet::LIMIT && (!dorm(room(s)) || actual.has(id) && actual.spec(id).dorm())
                {
                    existing[id] = Position::new(s);
                }
            }
        }
    }
    let p = Protection::new(actual, names, slots);
    prune_queue(actual, q);
    let mut pending: SmallVec<[&Task; 2]> = q
        .iter()
        .filter(|t| {
            matches!(t.kind, T::Correction | T::Reorder)
                && t.failure.is_none()
                && !t.locked
                && !t.plan.is_empty()
        })
        .collect();
    pending.sort_by_key(|t| t.time);
    let mut d = actual.project(
        &pending
            .iter()
            .map(|t| &t.plan)
            .collect::<SmallVec<[_; 2]>>(),
        &Transitions::new(),
    );
    let pending: SmallVec<[Pending; 2]> = pending.into_iter().map(Pending::new).collect();
    let batches = batches::batches(Some(actual), &mut d, &p);
    // A fully pruned queue already owns space for the regenerated tasks.
    let buffer = if q.is_empty() {
        std::mem::take(q)
    } else {
        Vec::new()
    };
    let generated = derivation::admit(
        actual,
        q,
        generate::generate(&d, batches, &existing, &pending, buffer),
        verify,
    );
    let returning = generated.iter().flat_map(|t| t.plan.names()).collect();
    if q.is_empty() {
        *q = generated;
    } else {
        q.extend(generated);
    }
    idle_returns(actual, &mut d, q, &pending, &p, returning, verify);
    restore(actual, &d, q, &p);
    q.extend(derivation::admit(actual, q, limited, verify));
    let retained = q
        .extract_if(.., |t| t.retains())
        .collect::<SmallVec<[Task; 1]>>();
    task::merge_releases(q, d.plan.advanced.merge_interval, d.game());
    q.extend(retained);
    Ok(())
}
