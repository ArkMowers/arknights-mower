//! A backup may release a protected dorm resident or require a new admission.
//! The caller commits the proposed changes only after every reservation fits.
use super::{
    data::{Data, Transitions},
    dorm,
    preview::Preview,
    task::{T, Task},
};
use crate::{
    arrangement::{Arrangement, OpSet},
    conditions::Selection,
    model::*,
};
use indexmap::IndexMap;
use std::borrow::Cow;

pub fn protected(t: &Task) -> bool {
    t.kind != T::On || t.retains() || t.backup_active || t.locked || !t.recovery_restore.is_empty()
}

#[derive(PartialEq, Eq)]
pub struct Fingerprint {
    selected: Selection,
    current: Selection,
    exclusions: Vec<Op>,
    actors: Vec<(Op, Slot, Slot, bool)>,
    beds: Vec<(Slot, Op, bool, Op)>,
    reserved: (OpSet, u128),
    product: Vec<(Slot, Op)>,
}
pub fn fingerprint(d: &Data, pending: &[Task], names: &[Op], selected: Selection) -> Fingerprint {
    Fingerprint {
        selected,
        current: d.selection,
        exclusions: d.rules.free_exclusions.clone(),
        actors: d
            .order
            .iter()
            .copied()
            .filter(|&n| names.contains(&n) || d.resting(n))
            .map(|n| (n, d.spec(n).home, d.pos(n), d.free_excluded(n)))
            .collect(),
        beds: d
            .beds
            .iter()
            .filter(|b| !b.group)
            .map(|b| {
                (
                    b.position,
                    b.name,
                    d.effective_free(b, &[], &[]),
                    d.rules.primary[b.position],
                )
            })
            .collect(),
        reserved: dorm::reservations_iter(d, pending.iter().filter(|t| protected(t)), NONE),
        product: d
            .claims
            .reserved_beds
            .iter()
            .map(|(&s, &n)| (s, n))
            .collect(),
    }
}
fn started(t: &Task, allow: bool) -> bool {
    t.started || t.backup_active || t.retains() && (!allow || t.failure.is_some())
}

fn needs_filter(t: &Task, source: &Arrangement, allow: bool) -> bool {
    !t.empty_slots.is_empty()
        || !started(t, allow)
            && (!t.admissions.is_empty()
                || source
                    .rows()
                    .any(|(_, row)| row.iter().all(|&id| id == CURRENT)))
}

pub fn task_plan(next: &Data, t: &Task, source: &Arrangement, allow: bool) -> Arrangement {
    let mut plan = source.clone();
    if !needs_filter(t, source, allow) {
        return plan;
    }
    let started = started(t, allow);
    for (r, row) in &mut plan.0 {
        for (i, id) in row.iter_mut().enumerate() {
            let s = slot(*r, i);
            if *id == NONE
                && let Some(&old) = t.empty_slots.get(&s)
                && (next.free_excluded(old) || next.spec(old).high() || next.at(s) != old)
            {
                *id = CURRENT;
            }
            if !started
                && dorm(*r)
                && t.admissions.contains(id)
                && (!next.free_excluded(*id) || next.spec(*id).high() || next.working(*id))
                && t.explicit & (1 << s) == 0
            {
                *id = CURRENT;
            }
        }
    }
    if !started {
        plan.strip()
    }
    plan
}
fn filter_plans(next: &Data, t: &mut Task) {
    t.plan = task_plan(next, t, &t.plan, false);
    if let Some(a) = &t.intent {
        t.intent = Some(task_plan(next, t, a, false))
    }
    if !t.fill_plan.is_empty() {
        t.fill_plan = task_plan(next, t, &t.fill_plan, false)
    }
}
/// Most pending tasks have neither admissions nor vacancies to revisit.
/// Keep their original queue borrowed throughout the speculative shift.
pub fn pending<'a>(next: &Data, q: &'a [Task]) -> Cow<'a, [Task]> {
    let mut result = Cow::Borrowed(q);
    for (i, t) in q.iter().enumerate() {
        if needs_filter(t, &t.plan, false)
            || t.intent.as_ref().is_some_and(|a| needs_filter(t, a, false))
            || !t.fill_plan.is_empty() && needs_filter(t, &t.fill_plan, false)
        {
            filter_plans(next, &mut result.to_mut()[i]);
        }
    }
    result
}
pub fn cancel(next: &Data, q: &mut Vec<Task>, active: Option<usize>) {
    q.retain_mut(|t| {
        if Some(t.id) == active || t.retains() || t.started || t.backup_active {
            return true;
        }
        let had = !t.admissions.is_empty() || !t.empty_slots.is_empty();
        filter_plans(next, t);
        if !t.admissions.is_empty() {
            let names: OpSet = t.plan.names().collect();
            t.admissions
                .retain(|&n| next.free_excluded(n) && names.contains(n));
        }
        !had || !t.plan.is_empty()
    })
}
pub fn released(old: &Data, next: &Data, explicit: OpSet) -> Vec<Op> {
    old.rules
        .free_exclusions
        .iter()
        .copied()
        .filter(|&id| {
            old.free_excluded(id)
                && !next.free_excluded(id)
                && next.has(id)
                && !next.spec(id).high()
                && !explicit.contains(id)
        })
        .collect()
}
pub fn record(old: &Data, next: &Data, t: &mut Task, explicit: OpSet) {
    let mut leaving = t.released.clone();
    for id in released(old, next, explicit) {
        if !leaving.contains(&id) {
            leaving.push(id)
        }
    }
    leaving
        .retain(|&id| !next.free_excluded(id) && !next.spec(id).high() && !explicit.contains(id));
    let mut new = OpSet::default();
    let mut slots = IndexMap::new();
    for (s, id) in t.plan.cells().filter(|(s, _)| dorm(room(*s))) {
        let n = old.at(s);
        if id == NONE && n != NONE && leaving.contains(&n) {
            slots.insert(s, n);
        }
        new.insert(id);
    }
    let mut joining = t.admissions.clone();
    for &id in &next.rules.free_exclusions {
        if next.free_excluded(id)
            && !next.spec(id).high()
            && old.pos(id) == NONE
            && new.contains(id)
            && !explicit.contains(id)
            && !joining.contains(&id)
        {
            joining.push(id)
        }
    }
    if !slots.is_empty() {
        t.empty_slots.extend(slots)
    }
    if !joining.is_empty() {
        t.admissions = joining
    }
    if !leaving.is_empty() || !t.released.is_empty() {
        t.released = leaving
    }
}
pub fn reconcile(
    old: &Data,
    next: &Data,
    mut plan: Arrangement,
    tasks: &[Task],
    explicit: OpSet,
    shifts: &Transitions,
) -> Result<Arrangement, Preview> {
    let leaving = released(old, next, explicit);
    if leaving.is_empty() && next.rules.free_exclusions.is_empty() {
        return Ok(plan);
    }
    let view = next.project(&[&plan], shifts);
    let normalized = pending(next, tasks);
    let (names, positions) =
        dorm::reservations_iter(&view, normalized.iter().filter(|t| protected(t)), NONE);
    let blocked = |names: Vec<Op>| {
        let mut rooms = Vec::new();
        for b in view.beds.iter().filter(|b| !b.group) {
            if !rooms.contains(&room(b.position)) {
                rooms.push(room(b.position))
            }
        }
        Preview::Retention {
            names,
            rooms,
            proof: None,
        }
    };
    let mut locked = positions;
    for (s, id) in plan.cells() {
        if dorm(room(s)) && id != CURRENT && id != FREE {
            locked |= 1 << s
        }
    }
    for id in leaving {
        let s = view.pos(id);
        if !view.resting(id)
            || !view
                .beds
                .iter()
                .any(|b| !b.group && b.position == s && view.effective_free(b, &[], &[]))
        {
            continue;
        }
        if names.contains(id)
            || positions & (1 << s) != 0
            || view.claims.reserved_beds.contains_key(&s)
        {
            return Err(blocked(vec![id]));
        }
        plan.set(s, NONE, view.rules.sizes[room(s)]);
    }
    if next.rules.free_exclusions.is_empty() {
        return Ok(plan);
    }
    let mut released = next.project(&[&plan], shifts);
    let required: Vec<_> = next
        .rules
        .free_exclusions
        .iter()
        .copied()
        .filter(|&id| {
            next.free_excluded(id)
                && released.has(id)
                && !released.spec(id).high()
                && released.pos(id) == NONE
                && !explicit.contains(id)
        })
        .collect();
    if required.is_empty() {
        return Ok(plan);
    }
    if required.iter().any(|&id| names.contains(id)) {
        return Err(blocked(required));
    }
    for &s in released.claims.reserved_beds.keys() {
        locked |= 1 << s
    }
    for b in released.beds.iter().filter(|b| !b.group) {
        let resident = released.at(b.position);
        if b.name != NONE && b.name != resident
            || resident != NONE
                && (names.contains(resident) || !dorm::full_filler(&released, resident))
        {
            locked |= 1 << b.position;
        }
    }
    let empty = IndexMap::new();
    let Some(admitted) = dorm::assign_group(
        &mut released,
        &required,
        &[],
        &Arrangement::default(),
        locked,
        &empty,
        &empty,
    )
    .filter(|v| v.len() == required.len()) else {
        return Err(blocked(required));
    };
    for b in admitted {
        plan.set(b.position, b.name, released.rules.sizes[room(b.position)])
    }
    Ok(plan)
}
