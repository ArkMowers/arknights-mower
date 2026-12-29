//! Ordinary replacement moves are proposals until the room is confirmed.
use super::*;

pub(crate) fn ordinary_handoff(t: &Task) -> bool {
    t.kind == T::Correction
        && t.coordination
        && t.exhaust_support
        && t.requests.len() == 1
        && !t.started
        && !t.backup_active
        && !t.locked
        && t.explicit == 0
        && t.intent.is_none()
        && t.request.is_none()
        && t.admission_plan.is_none()
        && t.recovery_restore.is_empty()
        && t.urgent_requests.is_empty()
}

fn standalone(t: &Task) -> bool {
    !t.retains() && ordinary_handoff(t)
}

/// A backup can put an idle cover back before it reaches its destination.
/// Try the complete handoff only if the destination removes that conflict.
/// The ordinary departure still has to pass the full backup and bed preview.
pub(crate) fn conditional_departure(
    d: &Data,
    t: &Task,
    edit: &Arrangement,
    members: &[Op],
    o: &Options,
) -> Option<Arrangement> {
    if !standalone(t) || edit.is_empty() || d.plan.layers.is_empty() {
        return None;
    }
    let released = d.project(&[edit], &Transitions::new());
    if !coordination::restores_cover(d, &released, edit)? || !exhaust::validate(d, edit, members, o)
    {
        return None;
    }
    let mut plan = support_admission(&released, &t.requests, o)?;
    for (s, incoming) in edit.cells().filter(|&(_, n)| n != CURRENT) {
        let cover = d.at(s);
        if dorm(room(s))
            || !d.has(cover)
            || d.spec(cover).high()
            || !d.has(incoming)
            || d.spec(incoming).high()
            || incoming == cover
            || d.working(incoming)
            || plan.contains(incoming)
            || plan.has(room(s)) && plan.get(s) != CURRENT
        {
            return None;
        }
        let target = {
            let mut targets = plan.cells().filter(|&(_, n)| n == cover);
            let (dest, _) = targets.next()?;
            if targets.next().is_some() {
                return None;
            }
            dest
        };
        let owner = d.at(target);
        if dorm(room(target))
            || !members.contains(&owner)
            || !d.replacements(owner).contains(&cover)
        {
            return None;
        }
        plan.set(s, incoming, d.rules.sizes[room(s)]);
    }
    let together = d.project(&[&plan], &Transitions::new());
    (!coordination::restores_cover(d, &together, edit)?).then_some(plan)
}

/// A sibling departure may have completed this exact move while the room
/// was open. Save only confirmed moves and recheck them at dispatch.
pub(crate) fn confirm_cover_moves(
    d: &Data,
    pending: &mut [Task],
    intent: &Arrangement,
    positions: &[Position],
) {
    for task in pending {
        if standalone(task) && matches_moves(d, &task.plan, intent, Some(positions)) {
            task.completed_moves = Some(Box::new(task.plan.clone()));
        }
    }
}

pub(crate) fn cover_moves_complete(d: &Data, t: &Task) -> bool {
    standalone(t)
        && t.completed_moves
            .as_ref()
            .is_some_and(|saved| matches_moves(d, &t.plan, saved, None))
}

fn matches_moves(
    d: &Data,
    plan: &Arrangement,
    completed: &Arrangement,
    before: Option<&[Position]>,
) -> bool {
    let mut moved = false;
    for (s, id) in plan.cells().filter(|&(_, id)| id != CURRENT) {
        if dorm(room(s))
            || !d.has(id)
            || d.spec(id).high()
            || d.at(s) != id
            || completed.get(s) != id
            || before.is_some_and(|old| old[id].slot() == s)
        {
            return false;
        }
        moved = true;
    }
    moved
}
