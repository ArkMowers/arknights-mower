use super::{
    Data, NONE, Op, OpSet, dorm, fill::ordinary_reservations, plan_fill, waiting_reservations,
};
use crate::scheduler::{
    coordination, ordinary, retained,
    task::{T, Task},
};

/// mowerDormTaskReservations. For a specific recovering worker a pending
/// return can give up its own prerequisites while other claims stay intact.
pub fn reservations(d: &Data, tasks: &[Task], recovering: Op) -> (OpSet, u128) {
    reservations_iter(d, tasks, recovering)
}

pub fn reservations_iter<'a>(
    d: &Data,
    tasks: impl IntoIterator<Item = &'a Task>,
    recovering: Op,
) -> (OpSet, u128) {
    if recovering == NONE {
        return ordinary_reservations(d, tasks);
    }
    let required = retained::off_duty_full(d);
    let (mut names, mut slots) = (d.claims.reserved, 0u128);
    for task in tasks {
        let (mut owned, mut held) = ordinary_reservations(d, [task]);
        if retained::pending_allows(d, task, recovering, required) {
            owned.remove(recovering);
            held &= !retained::pending_slots(d, task, recovering, required);
        }
        names = names.union(owned);
        slots |= held;
    }
    (names, slots)
}

/// fillMowerAlphaEmptyDorms. Temporarily release the destinations of due
/// unstarted fills while planning primary recovery. Restore them on error.
pub fn fill_empty(
    d: &mut Data,
    q: &mut Vec<Task>,
    primary_planned: bool,
    waiting: &[Task],
    on_blocked: Option<ordinary::BlockedCallback<'_>>,
) -> Result<bool, String> {
    let extra = waiting_reservations(d, waiting);
    let vacant = |reserved: u128| {
        d.beds.iter().any(|b| {
            !b.group
                && b.name == NONE
                && reserved & (1 << b.position) == 0
                && d.effective_free(b, &[], &[])
                && d.at(b.position) == NONE
        })
    };
    let due = |t: &Task| {
        !t.retains()
            && t.kind == T::Fill
            && t.time <= d.now
            && t.retry_room.is_none()
            && t.recovery_restore.is_empty()
            && !t.locked
            && !t.backup_active
            && !t.strict
            && t.plan.len() == t.fill_plan.len()
            && t.plan.rows().all(|(r, _)| t.fill_plan.has(r))
    };
    let has_due = q.iter().any(due);
    if !has_due && !vacant(0) {
        return Ok(false);
    }
    if !primary_planned {
        if q.iter().any(|t| {
            t.failure.is_none()
                && (matches!(t.kind, T::Off | T::Exhaust)
                    || t.kind == T::Fill && !due(t)
                    || t.time <= d.now
                        && matches!(t.kind, T::On | T::Fia | T::Correction | T::Reorder)
                    || t.kind == T::Empty && t.plan.rows().any(|(r, _)| dorm(r)))
        }) {
            return Ok(false);
        }
        // Freeze claims before temporarily removing the due fill tasks.
        // This entry can detect a failed departure before plan_roster runs.
        let (reserved, held) = coordination::reservations(d, q, None);
        let pending_supporters = coordination::pending_supporters(q);
        let pending = ordinary::Pending::capture(q.iter(), waiting.iter());
        let mut fills = Vec::new();
        if has_due {
            q.retain(|t| {
                if due(t) {
                    fills.push(t.clone());
                    false
                } else {
                    true
                }
            });
        }
        let (names, slots) = ordinary_reservations(d, q.iter());
        if !has_due && !vacant(slots | extra.1) {
            return Ok(false);
        }
        let planned = ordinary::plan_with(
            d,
            q,
            &ordinary::Options {
                names: reserved.union(names).union(extra.0),
                slots: held | slots | extra.1,
                tasks: pending.tasks(),
                retained: Some(pending.queued()),
                pending_supporters,
                on_blocked,
                ..Default::default()
            },
        );
        if planned.is_ok()
            && q.iter().any(|t| {
                t.failure.is_none()
                    && t.time <= d.now
                    && (matches!(t.kind, T::On | T::Off) || t.plan.rows().any(|(r, _)| dorm(r)))
            })
        {
            return Ok(false);
        }
        for t in fills {
            if !q.iter().any(|other| other.id == t.id) {
                q.push(t);
            }
        }
        planned?;
        if has_due {
            return Ok(false);
        }
    }
    Ok(plan_fill(d, q, true, extra))
}
