use super::{Arrangement, Data, OpSet, T, Task, Transitions, beds, derivation, prefer, retained};
use crate::model::*;
use indexmap::{IndexMap, IndexSet};

/// Admission must be all-or-nothing. An owner may free its own recovery
/// prerequisite, but reservations belonging to every other owner still apply.
pub(super) fn complete(
    d: &Data,
    plan: &mut Arrangement,
    names: &[Op],
    pending: &[Task],
    reserved: u128,
) -> bool {
    if names.is_empty() {
        return true;
    }
    let mut trial = d.project(&[plan], &Transitions::new());
    let missing: Vec<_> = names
        .iter()
        .copied()
        .filter(|&n| {
            let s = trial.spec(n);
            !s.workaholic
                && !s.dorm()
                && trial.pos(n) == NONE
                && (trial.free_excluded(n)
                    || !trial.complete(n) && trial.candidate_mood(n).is_none_or(|m| m < s.upper))
        })
        .collect();
    if missing.is_empty() {
        return true;
    }
    let mut by_name = IndexMap::new();
    let mut preferred = IndexMap::new();
    let all = beds::reservations(&trial, pending, NONE).1;
    let fixed = plan
        .cells()
        .filter(|&(s, n)| dorm(room(s)) && n != CURRENT)
        .fold(reserved, |mask, (s, _)| mask | 1 << s);
    for &id in &missing {
        let (names, slots) = beds::reservations(&trial, pending, id);
        if names.contains(id) {
            return false;
        }
        by_name.insert(id, slots | fixed);
        preferred.insert(id, all & !(slots | fixed));
    }
    let active: Vec<_> = missing
        .iter()
        .map(|&id| trial.group(id))
        .collect::<IndexSet<_>>()
        .into_iter()
        .collect();
    let Some(assignments) = beds::assign_group(
        &mut trial, &missing, &active, plan, reserved, &by_name, &preferred,
    ) else {
        return false;
    };
    for b in assignments {
        plan.set(b.position, b.name, trial.rules.sizes[room(b.position)])
    }
    true
}

fn admitted(d: &Data, names: &[Op], pending: &[Task], t: Task) -> Option<Task> {
    let admitted = derivation::admit(d, pending, vec![t], false).pop()?;
    let trial = d.project(&[&admitted.plan], &Transitions::new());
    names.iter().all(|&n| trial.resting(n)).then_some(admitted)
}

pub fn return_recovery(d: &Data, q: &mut Vec<Task>, owner: &Task, extra: &[Task]) -> Option<usize> {
    let required = retained::off_duty_full(d);
    let names: Vec<_> = d
        .order
        .iter()
        .copied()
        .filter(|&n| {
            required.contains(n)
                && d.pos(n) == NONE
                && !d.claims.busy.contains(n)
                && retained::pending_allows(d, owner, n, required)
        })
        .collect();
    if names.is_empty() {
        return None;
    }
    let pending = super::pending(q, extra, None);
    let mut plan = Arrangement::default();
    if !complete(d, &mut plan, &names, &pending, 0) {
        return None;
    }
    let mut t = Task::new(T::Correction, d.now).with_plan(plan);
    t.derived = true;
    t.return_names = Some(names.clone());
    let t = admitted(d, &names, &pending, t)?;
    let id = t.id;
    q.push(t);
    Some(id)
}

fn ordinary(t: &Task) -> bool {
    t.kind == T::Correction
        && t.derived
        && t.metadata.is_empty()
        && !t.started
        && !t.backup_active
        && t.explicit == 0
        && !t.locked
        && !t.exhaust_support
        && !t.coordination
        && !t.preferred_restore
        && t.recovery_restore.is_empty()
}

pub fn prepare(d: &Data, t: &mut Task, pending: &[Task]) -> bool {
    if !ordinary(t) {
        return false;
    }
    let required = retained::off_duty_full(d);
    let names: Vec<_> = d
        .order
        .iter()
        .copied()
        .filter(|&n| {
            required.contains(n)
                && !d.claims.busy.contains(n)
                && !matches!(t.plan.get(d.spec(n).home), NONE | CURRENT)
        })
        .collect();
    if names.is_empty() {
        return false;
    }
    let before = t.plan.clone();
    prefer(d, &mut t.plan);
    let pending = super::pending(pending, &[], Some(t.id));
    complete(d, &mut t.plan, &names, &pending, 0);
    if t.plan == before {
        return false;
    }
    t.intent = None;
    t.conditions = None;
    t.shifts.clear();
    t.fill_plan = Arrangement::default();
    true
}

pub fn refresh(d: &Data, t: &mut Task, pending: &[Task]) -> bool {
    if !ordinary(t)
        || t.intent.is_some()
        || t.conditions.is_some()
        || !t.refresh_rules.is_empty()
        || !t.lock_names.is_empty()
        || t.lock_slots != 0
        || !t.requests.is_empty()
        || t.strict
        || t.advance_swap
        || t.retry_due.is_some()
        || t.retry_room.is_some()
        || t.retry_count != 0
    {
        return false;
    }
    if let Some(request) = &t.return_names {
        let required: OpSet = retained::off_duty_full(d);
        let owners = super::pending(pending, &[], Some(t.id));
        let names: Vec<_> = request
            .iter()
            .copied()
            .filter(|&n| {
                required.contains(n)
                    && d.pos(n) == NONE
                    && !d.claims.busy.contains(n)
                    && owners
                        .iter()
                        .any(|owner| retained::pending_allows(d, owner, n, required))
            })
            .collect();
        let mut plan = Arrangement::default();
        if !names.is_empty() && complete(d, &mut plan, &names, &owners, 0) {
            t.plan = plan;
            t.plan = admitted(d, &names, &owners, t.clone())
                .map(|admission| admission.plan)
                .unwrap_or_default();
        } else {
            t.plan = Arrangement::default()
        }
    } else {
        t.plan = super::plan(d, t.skip_dorm, 0, pending, Some(t.id))
    }
    t.shifts.clear();
    t.fill_plan = Arrangement::default();
    t.preview_veto = None;
    true
}
