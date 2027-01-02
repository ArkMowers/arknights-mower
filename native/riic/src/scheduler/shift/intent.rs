//! Preserve the priority of explicit backup moves and the original departure
//! requests while combining compatible tasks. An empty destination and a Free
//! bed participate differently in the overlap test.
use super::*;

pub(super) fn plannable(t: &Task) -> bool {
    !t.retains()
        && !t.started
        && !t.exhaust_support
        && t.return_names.as_ref().is_none_or(Vec::is_empty)
        && t.urgent_requests.is_empty()
        && !t.plan.is_empty()
        && !t.strict
        && t.recovery_restore.is_empty()
}

pub(super) fn select_slots(plan: &Arrangement, slots: u128) -> Arrangement {
    let mut selected = plan.clone();
    for (r, row) in &mut selected.0 {
        for (i, n) in row.iter_mut().enumerate() {
            if slots & (1 << slot(*r, i)) == 0 {
                *n = CURRENT;
            }
        }
    }
    selected
}

pub(super) fn required(d: &Data, t: &Task) -> Vec<Op> {
    if t.coordination || !matches!(t.kind, T::Off | T::Exhaust) {
        return vec![];
    }
    let mut seen = OpSet::default();
    source(t)
        .cells()
        .filter_map(|(s, n)| {
            if !dorm(room(s)) || !d.has(n) || !d.working(n) || !seen.insert(n) {
                return None;
            }
            let w = d.spec(n);
            (w.high()
                && !w.dorm()
                && !w.workaholic
                && d.candidate_mood(n).is_none_or(|m| m < w.upper))
            .then_some(n)
        })
        .collect()
}

pub(super) fn source(t: &Task) -> &Arrangement {
    t.intent.as_ref().unwrap_or(&t.plan)
}

/// A freshly enabled exhaust policy affects only the ordinary members whose
/// work and rest positions have no explicit override.
pub(super) fn filter_exhausted(
    d: &Data,
    rules: &Data,
    task: &Task,
    intent: &mut Arrangement,
    transitions: &mut Transitions,
    explicit: u128,
) -> bool {
    if !task.coordination || task.backup_active || task.locked {
        return false;
    }
    let exhausted = ordinary::exhaust_groups(rules);
    let mut blocked = IndexSet::new();
    let mut groups = IndexSet::new();
    for &id in &task.requests {
        if !rules.has(id) {
            continue;
        }
        let w = rules.spec(id);
        let group = rules.group(id);
        if w.multi() && !w.independent() && w.shift_group == 0
            || !w.exhaust && !exhausted.contains(&group)
        {
            continue;
        }
        let members = if group == 0 {
            std::slice::from_ref(&id)
        } else {
            d.rules.members[group].as_slice()
        };
        if explicit != 0
            && members.iter().any(|&n| {
                let s = d.pos(n);
                s != NONE && explicit & (1 << s) != 0
                    || intent
                        .cells()
                        .any(|(s, t)| t == n && explicit & (1 << s) != 0)
            })
        {
            continue;
        }
        if group != 0 {
            groups.insert(group);
        }
        blocked.extend(members.iter().copied());
    }
    let mut changed = false;
    let mut removed = OpSet::default();
    for id in blocked {
        if !d.has(id) || d.pos(id) == NONE {
            continue;
        }
        let w = d.spec(id);
        if d.resting(id) && !w.dorm()
            || w.multi()
                && w.bindings.iter().any(|b| {
                    b.group != 0 && !groups.contains(&b.group) && rules.group_resting(b.group)
                })
        {
            continue;
        }
        for (r, row) in &mut intent.0 {
            if dorm(*r) {
                for n in row.iter_mut().filter(|v| **v == id) {
                    *n = CURRENT;
                    changed = true;
                }
            }
        }
        let pos = d.pos(id);
        if let Some(&n) = intent.row(room(pos)).get(pos % WIDTH)
            && n != CURRENT
            && n != id
        {
            removed.insert(n);
            intent.set(pos, CURRENT, 0);
            changed = true;
        }
        if d.group(id) != 0 {
            transitions.shift_remove(&d.group(id));
        }
    }
    if !removed.is_empty() {
        let keep: OpSet = intent.names().collect();
        for (r, row) in &mut intent.0 {
            if !dorm(*r) {
                continue;
            }
            for (i, n) in row.iter_mut().enumerate() {
                let s = slot(*r, i);
                if *n == FREE && explicit & (1 << s) == 0 {
                    let old = d.at(s);
                    if removed.contains(old) && !keep.contains(old) {
                        *n = CURRENT;
                    }
                }
            }
        }
    }
    changed
}

fn footprint(plan: &Arrangement) -> (OpSet, u128) {
    let mut slots = 0;
    let mut names = OpSet::default();
    for (s, n) in plan.cells() {
        if !matches!(n, NONE | CURRENT) {
            slots |= 1 << s;
            names.insert(n);
        }
    }
    (names, slots)
}

/// Expand overlapping sources in scan order, but replay their plans in
/// deadline order. The new backup action is always the final overlay.
pub fn coalesce(d: &Data, transition: Arrangement, tasks: &[Task]) -> (Arrangement, Vec<usize>) {
    let (mut names, mut slots) = footprint(&transition);
    let mut consumed = vec![];
    let mut pending: Vec<_> = tasks
        .iter()
        .filter(|t| {
            plannable(t)
                && matches!(
                    t.kind,
                    T::On | T::Off | T::Correction | T::Reorder | T::Empty | T::Fill
                )
                && t.time.min(t.retry_due.unwrap_or(t.time)) <= d.now + MINUTE
        })
        .map(|t| (t, footprint(&t.plan)))
        .collect();
    while !pending.is_empty() {
        let count = pending.len();
        pending.retain(|&(t, (other, positions))| {
            if !names.intersects(other) && slots & positions == 0 {
                return true;
            }
            names = names.union(other);
            slots |= positions;
            consumed.push(t);
            false
        });
        if count == pending.len() {
            break;
        }
    }
    if consumed.is_empty() {
        return (transition, vec![]);
    }
    let ids = consumed.iter().map(|t| t.id).collect();
    consumed.sort_by_key(|t| t.time);
    let mut plan = Arrangement::default();
    for t in consumed {
        if t.coordination {
            let mut source = t.plan.clone();
            filter_exhausted(d, d, t, &mut source, &mut t.shifts.clone(), t.explicit);
            rules::merge(&mut plan, &source, d);
        } else {
            rules::merge(&mut plan, &t.plan, d);
        }
    }
    rules::merge(&mut plan, &transition, d);
    plan.strip();
    (plan, ids)
}

pub(super) fn cancel_returns(d: &Data, plan: &mut Arrangement, slots: u128) {
    let departing = shared::transitions(d, &select_slots(plan, slots));
    if !departing.values().any(|&off| off) {
        return;
    }
    for (r, row) in &mut plan.0 {
        for (i, n) in row.iter_mut().enumerate() {
            let s = slot(*r, i);
            if d.has(*n)
                && departing.get(&d.group(*n)) == Some(&true)
                && d.spec(*n).home == s
                && slots & (1 << s) == 0
            {
                *n = CURRENT;
            }
        }
    }
}

pub(super) fn retained_shifts(d: &Data, effective: &Data, intent: &Arrangement) -> Transitions {
    let mut plan = intent.clone();
    for (r, row) in &mut plan.0 {
        for (i, n) in row.iter_mut().enumerate() {
            let s = slot(*r, i);
            if d.rules.primary[s] != effective.rules.primary[s] {
                *n = CURRENT;
            }
        }
    }
    shared::transitions(d, &plan)
}
