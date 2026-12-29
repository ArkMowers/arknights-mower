//! Return and release batches use a private projection of both bindings and
//! beds. A projected return does not consume the physical release fallback.
use super::{
    Arrangement, Data, T, Task, Transitions,
    batches::{Batch, Batches, Kind},
    shared,
};
use crate::{arrangement::OpSet, model::*, scheduler::dorm as beds};
use smallvec::SmallVec;

/// Once projected, a pending correction only defers a return by sharing
/// an operator or a slot. These claims also apply to idle returns.
pub(super) struct Pending {
    time: i64,
    slots: u128,
    names: OpSet,
}

impl Pending {
    pub(super) fn new(task: &Task) -> Self {
        Self {
            time: task.time,
            slots: task.plan.addressed(),
            names: task.plan.names().collect(),
        }
    }
}

pub(super) fn after_pending(plan: &Arrangement, pending: &[Pending]) -> i64 {
    if pending.is_empty() {
        return i64::MIN;
    }
    let names: OpSet = plan.names().collect();
    let slots = plan.addressed();
    pending
        .iter()
        .rev()
        .find(|t| t.slots & slots != 0 || t.names.intersects(names))
        .map(|t| t.time + SECOND)
        .unwrap_or(i64::MIN)
}

fn native_target(
    d: &Data,
    plan: &Arrangement,
    batch: &Batch,
    id: Op,
    existing: &[Position],
) -> Slot {
    let home = d.spec(id).home;
    if let Some(s) = existing.get(id).map(|p| p.slot())
        && s != NONE
        && (!dorm(room(s)) || d.spec(id).dorm())
        && s % WIDTH < d.rules.sizes[room(s)]
        && (matches!(plan.get(s), NONE | CURRENT) || plan.get(s) == id)
    {
        let primary = d.rules.primary[s];
        if primary == id || !batch.names.contains(&primary) {
            return s;
        }
    }
    home
}

pub(super) fn generate(
    d: &Data,
    mut batches: Batches,
    existing: &[Position],
    pending: &[Pending],
    mut result: Vec<Task>,
) -> Vec<Task> {
    debug_assert!(result.is_empty());
    if batches.is_empty() {
        return result;
    }
    let mut projection: Option<Data> = None;
    // Fixed, disjoint bindings cannot change another return. Only a closing
    // automatic bed can make a later batch read an earlier bed edit.
    let linked = d.rules.auto_free != 0
        || !d.rules.followers.is_empty()
        || !d.rules.primary_covers.is_empty();
    // Only the guarded group loses its lead. Put it after ordinary
    // returns with the same timer so it cannot delay those returns.
    batches.sort_by_key(|b| {
        (
            b.due,
            match b.kind {
                Kind::Ordinary | Kind::Full => 0,
                Kind::OnTime => 1,
                Kind::Release => 2,
            },
        )
    });
    // Releases sharing a deadline still create one task per bed. Returns
    // sharing a deadline contribute at most one combined arrangement.
    let mut capacity = 0;
    let mut last_return = None;
    for (index, b) in batches.iter().enumerate() {
        if b.kind == Kind::Release {
            capacity += b.names.len();
        } else {
            capacity += 1;
            last_return = Some(index);
        }
    }
    result.reserve_exact(capacity);
    let mut planned = SmallVec::<[Op; 24]>::new();
    let mut selected = OpSet::default();
    // Only a closing bed needs to materialize earlier releases for migration.
    // Keep consumed bed indices separate from the physical fallback.
    let mut released = 0u64;
    for (index, batch) in batches.into_iter().enumerate() {
        let mut plan = Arrangement::default();
        let release = batch.kind == Kind::Release;
        for &id in &batch.names {
            let shadow = projection.as_ref().unwrap_or(d);
            if !shadow.has(id) || !release && selected.contains(id) {
                continue;
            }
            let high = shadow.spec(id).high();
            if !high || release {
                let pos = shadow.pos(id);
                if release && shadow.skip_release(id)
                    || pos == NONE
                    || pos % WIDTH >= shadow.rules.sizes[room(pos)]
                {
                    continue;
                }
                let s = if let Some(i) = shadow
                    .beds
                    .iter()
                    .enumerate()
                    .position(|(i, b)| !b.group && b.name == id && released & (1 << i) == 0)
                {
                    let position = shadow.beds[i].position;
                    released |= 1 << i;
                    // A release before a possible migration also ends the
                    // in-flight binding overlay for subsequent returns.
                    if !d.pending.is_empty()
                        && d.rules.auto_free != 0
                        && last_return.is_some_and(|last| index <= last)
                    {
                        projection.get_or_insert_with(|| d.project(&[], &Transitions::new()));
                    }
                    position
                } else if release
                    && let Some(b) = d.beds.iter().rev().find(|b| !b.group && b.name == id)
                {
                    b.position
                } else {
                    continue;
                };
                if release {
                    if d.rules.free_room {
                        let mut edit = Arrangement::default();
                        edit.set(s, FREE, d.rules.sizes[room(s)]);
                        let due = batch
                            .due
                            .max(d.now - SECOND)
                            .max(after_pending(&edit, pending));
                        result.push(Task::release(d.game(), id, due, edit));
                        if !high && selected.insert(id) {
                            planned.push(id);
                        }
                    }
                    continue;
                }
                plan.set(s, FREE, d.rules.sizes[room(s)]);
            } else {
                let group = shadow.group(id);
                let members = if group == 0 {
                    std::slice::from_ref(&id)
                } else {
                    &shadow.rules.members[group][..]
                };
                // A previous backup can redirect a member, and a tied batch
                // can already occupy its home. Only then resolve cells anew.
                if group != 0
                    && plan.is_empty()
                    && members.iter().all(|&n| {
                        existing
                            .get(n)
                            .is_none_or(|s| s.slot() == NONE || s.slot() == shadow.spec(n).home)
                    })
                {
                    plan = shadow.rules.group_returns[group].clone();
                    for &n in members {
                        if !shadow.spec(n).independent() && selected.insert(n) {
                            planned.push(n);
                        }
                    }
                    continue;
                }
                for &n in members {
                    if shadow.spec(n).independent()
                        && (n != id || shared::has_resting_binding(shadow, n, &Transitions::new()))
                    {
                        continue;
                    }
                    let s = native_target(shadow, &plan, &batch, n, existing);
                    plan.set(s, n, shadow.rules.sizes[room(s)]);
                    if selected.insert(n) {
                        planned.push(n);
                    }
                }
            }
        }
        if plan.is_empty() {
            continue;
        }
        // Releases were emitted above and never build a combined plan.
        let shadow = projection.as_ref().unwrap_or(d);
        let changes = if linked {
            shared::transitions(shadow, &plan)
        } else {
            Transitions::new()
        };
        if linked && !shared::normalize(shadow, &mut plan, &changes, 0) {
            continue;
        }
        let closing = beds::closes_beds(shadow, &plan);
        // Only later returns and bed migration observe group transitions.
        // A trailing release reads the bed and mood, never the active group.
        if linked && last_return != Some(index) || closing {
            let shadow = projection.get_or_insert_with(|| d.project(&[], &Transitions::new()));
            for &id in &shadow.rules.followers {
                if selected.contains(id) && shared::has_resting_binding(shadow, id, &changes) {
                    selected.remove(id);
                    planned.retain(|n| *n != id);
                }
            }
            shadow.commit(&changes);
            if closing {
                while released != 0 {
                    shadow.beds[released.trailing_zeros() as usize].reset();
                    released &= released - 1;
                }
                for id in beds::rebalance_closing(shadow, &mut plan, &planned, false) {
                    if selected.insert(id) {
                        planned.push(id);
                    }
                }
            }
        }
        let earliest = after_pending(&plan, pending);
        if matches!(batch.kind, Kind::Full | Kind::OnTime) {
            result.push(Task::new(T::On, batch.due.max(d.now).max(earliest)).with_plan(plan));
            continue;
        }
        let index = result
            .iter()
            .enumerate()
            .rev()
            .take_while(|(_, t)| t.time >= batch.due)
            .find_map(|(i, t)| (t.kind == T::On).then_some(i));
        let due = index.map_or_else(
            || batch.due - super::batches::RETURN_LEAD,
            |i| result[i].time,
        );
        let t = Task::new(T::On, due.max(d.now - SECOND).max(earliest)).with_plan(plan);
        if let Some(i) = index {
            result.insert(i, t)
        } else {
            result.push(t)
        }
    }
    result.sort_by_key(|t| t.time);
    result
}
