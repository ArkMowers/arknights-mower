use super::{
    Arrangement, CURRENT, Data, FREE, NONE, OpSet, Transitions, candidates::fill, dorm, isolate,
    prioritize, room,
};
use crate::scheduler::task::{self, T, Task};

/// mowerDormTaskReservations, before the per-recovering-worker exception.
pub(super) fn ordinary_reservations<'a>(
    d: &Data,
    tasks: impl IntoIterator<Item = &'a Task>,
) -> (OpSet, u128) {
    let mut names = OpSet::default();
    let mut future = OpSet::default();
    let mut slots = 0u128;
    let mut retained = 0u128;
    for t in tasks {
        names.extend(t.urgent_names.iter().copied());
        slots |= t.urgent_slots;
        retained |= t.urgent_slots;
        if t.retains() {
            names.extend(t.targets(d.game()).into_keys());
            names.extend(t.plan.names());
            retained |= t.plan.addressed();
        }
        // An ordinary future release is reconstructed from observed occupants.
        if t.kind == T::Release
            && t.time > d.now
            && !t.retains()
            && !t.strict
            && !t.locked
            && t.plan.len() == 1
        {
            let targets = t.targets(d.game()).len();
            if targets > 0
                && t.plan.cells().all(|(_, id)| matches!(id, CURRENT | FREE))
                && t.plan.cells().filter(|&(_, id)| id == FREE).count() == targets
            {
                continue;
            }
        }
        for (s, id) in t.plan.cells() {
            if dorm(room(s)) && id != CURRENT {
                slots |= 1 << s;
            }
            if id < CURRENT && !(t.kind == T::On && d.is_standby(id)) {
                future.insert(id);
            }
        }
    }
    if retained != 0 {
        for &id in d.order.iter() {
            let s = d.pos(id);
            if s != NONE && retained & (1 << s) != 0 {
                names.insert(id);
            }
        }
        while retained != 0 {
            let s = retained.trailing_zeros() as usize;
            if dorm(room(s)) {
                slots |= 1 << s;
            }
            retained &= retained - 1;
        }
    }
    // Only bindings of directly retained people expand the reservation.
    for id in names.ids().filter(|&id| d.has(id)) {
        for b in d.spec(id).bindings.iter().filter(|b| b.group != 0) {
            names.extend(d.rules.members[b.group].iter().copied());
        }
    }
    for id in names.ids() {
        if d.has(id) && d.resting(id) {
            slots |= 1 << d.pos(id);
        }
    }
    (names.union(future), slots)
}

/// mowerWaitingDormReservations
pub fn waiting_reservations(d: &Data, waiting: &[Task]) -> (OpSet, u128) {
    let (mut names, mut slots) = ordinary_reservations(d, waiting);
    for id in waiting
        .iter()
        .flat_map(|task| task.plan.names())
        .filter(|&id| d.has(id))
    {
        names.insert(id);
        if d.pos(id) != NONE {
            slots |= 1 << d.pos(id);
        }
    }
    (names, slots)
}

/// An ordinary fill must not displace a resident placed by an active
/// backup. A named destination stays available until the resident arrives.
fn occupied_backup_beds(d: &Data) -> u128 {
    let mut slots = 0;
    for (i, layer) in d.plan.layers.iter().enumerate() {
        if d.selection.plans & (1 << i) == 0 {
            continue;
        }
        for (s, n) in layer.task.cells() {
            if dorm(room(s)) && n < CURRENT && d.has(n) && d.pos(n) == s {
                slots |= 1 << s;
            }
        }
    }
    slots
}

/// mowerAlphaFillPlan
pub fn fill_plan(d: &mut Data, tasks: &[Task]) -> Arrangement {
    let (names, slots) = ordinary_reservations(d, tasks);
    let slots = slots | occupied_backup_beds(d);
    let plan = fill(d, true, names, slots).plan;
    let priority = prioritize(d, plan, &Arrangement::default(), slots, names);
    isolate(d, priority, slots, names, OpSet::default())
}

/// planMowerAlphaDormFill
pub fn plan_fill(d: &mut Data, q: &mut Vec<Task>, empty_only: bool, extra: (OpSet, u128)) -> bool {
    let (held, reserved) = ordinary_reservations(d, q.iter());
    let (names, slots) = (
        held.union(extra.0),
        reserved | extra.1 | occupied_backup_beds(d),
    );
    let result = fill(d, empty_only, names, slots);
    if result.plan.is_empty() {
        return false;
    }
    let kind = if result.vacancies == 0 {
        T::Empty
    } else {
        T::Fill
    };
    let mut task = Task::new(kind, d.now).with_plan(result.plan);
    task.fill_plan = task.plan.clone();
    task.residents = result.residents;
    if result.vacancies != 0 {
        task::simplify_fill(&mut task, q, d.now);
    }
    if !task.simple_fill {
        task.plan = prioritize(d, task.plan, &Arrangement::default(), slots, names);
    }
    if !d.plan.isolation.is_empty() {
        let isolated = isolate(d, task.plan.clone(), slots, names, OpSet::default());
        if isolated != task.plan {
            let filling: OpSet = task.fill_plan.names().collect();
            task.fill_plan = Arrangement::default();
            for (r, row) in isolated.rows().filter(|(r, _)| dorm(*r)) {
                task.fill_plan.insert(
                    r,
                    row.iter().map(|&id| {
                        if filling.contains(id) || id == FREE {
                            id
                        } else {
                            CURRENT
                        }
                    }),
                );
            }
            task.plan = isolated;
        }
    }
    q.push(task);
    true
}

/// prepareMowerAlphaDormFill. Recompute only the unstarted ordinary fill.
pub fn prepare_fill(d: &mut Data, t: &mut Task, pending: &[Task], waiting: &[Task]) -> bool {
    if !matches!(t.kind, T::Empty | T::Fill)
        || t.fill_plan.is_empty()
        || t.retains()
        || t.started
        || t.retry_room.is_some()
        || !t.recovery_restore.is_empty()
        || t.locked
        || t.backup_active
        || t.explicit != 0
        || t.strict
    {
        return false;
    }
    let mut projected = d.project(&[], &Transitions::new());
    let mut queue = Vec::<Task>::new();
    for other in pending {
        if other.id != t.id && !queue.iter().any(|v| v.id == other.id) {
            queue.push(other.clone());
        }
    }
    let paused: Vec<_> = waiting
        .iter()
        .filter(|other| other.id != t.id)
        .cloned()
        .collect();
    let extra = waiting_reservations(&projected, &paused);
    let updated = plan_fill(&mut projected, &mut queue, false, extra);
    if updated {
        let mut new = queue.pop().unwrap();
        t.kind = new.kind;
        t.plan = std::mem::take(&mut new.plan);
        t.fill_plan = std::mem::take(&mut new.fill_plan);
        t.residents = std::mem::take(&mut new.residents);
        t.simple_fill = new.simple_fill;
    } else {
        t.plan = Arrangement::default();
        t.fill_plan = Arrangement::default();
        t.residents.clear();
        t.simple_fill = false;
    }
    for (s, id) in t.plan.cells() {
        if dorm(room(s)) && d.has(id) {
            d.obs_mut(id).fallback = if projected.obs(id).fallback != NONE {
                room(s)
            } else {
                NONE
            };
        }
    }
    updated
}

/// protectMowerAlphaDormFillDispatch. Restore retained task objects after
/// priority scheduling while preserving the projected dispatch order.
pub fn protect_dispatch(q: &mut Vec<Task>, now: i64) {
    let mut originals = Vec::new();
    let mut waiting = Vec::new();
    q.retain(|t| {
        if t.failure.is_some() {
            waiting.push(t.clone());
            return false;
        }
        if t.retains() {
            originals.push(t.clone());
        }
        true
    });
    task::protect_tasks(q, now);
    for t in q.iter_mut() {
        if let Some(i) = originals.iter().position(|o| o.id == t.id) {
            *t = originals.swap_remove(i);
        }
    }
    q.extend(waiting);
}
