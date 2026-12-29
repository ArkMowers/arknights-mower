use super::{Data, Task, deadline, observed};
use crate::{
    model::*,
    scheduler::{derivation, metadata, requests, task::T},
};
use smallvec::SmallVec;

pub(crate) fn returning_mood(d: &Data, n: Op) -> Option<f64> {
    let (mood, time) = d.scheduled_mood(n)?;
    let upper = d.spec(n).upper;
    if d.resting(n)
        && Some(time) == d.obs(n).stamp
        && mood < upper
        && let Some(due) = observed(d, n)
        && due > time
    {
        return Some(
            upper.min(mood + (upper - mood) * (d.now - time) as f64 / (due - time) as f64),
        );
    }
    Some(mood)
}

fn untouched(t: &Task) -> bool {
    !t.retains()
        && !t.started
        && !t.backup_active
        && !t.locked
        && t.explicit == 0
        && t.intent.is_none()
        && t.recovery_restore.is_empty()
        && t.retry_room.is_none()
}

/// The personal release remains available if the early group handoff fails.
pub fn limit_return(d: &mut Data, q: &mut Vec<Task>, release_id: usize) -> Option<usize> {
    let index = q.iter().position(|t| t.id == release_id)?;
    let release = &q[index];
    if release.kind != T::Release
        || !release.strict
        || release.time > d.now
        || !untouched(release)
        || release.limit_attempted
    {
        return None;
    }
    let id = d.game().resolve(&release.metadata)?;
    if !d.has(id) {
        return None;
    }
    let g = d.group(id);
    let s = d.spec(id);
    if !s.anchor()
        || g == 0
        || requests::held(d, g, false)
        || s.independent()
        || !d.group_resting(g)
        || !s.limit
        || d.free_excluded(id)
        || release.limit.is_some_and(|limit| limit != s.upper)
        || release.targets(d.game()).get(&id) != Some(&d.pos(id))
    {
        return None;
    }
    let home = s.home;
    if !q
        .iter()
        .any(|t| t.kind == T::On && untouched(t) && t.plan.get(home) == id)
    {
        return None;
    }
    let bed = d.beds[d.bed_index(id)?];
    let deadline_micros = release.limit_deadline.unwrap_or(release.time);
    let generated = metadata::single_return(d, bed);
    let task = derivation::admit(d, q, generated, false)
        .into_iter()
        .find(|task| task.plan.get(home) == id)?;
    let pos = task
        .plan
        .rows()
        .filter(|(r, _)| !dorm(*r))
        .position(|(r, _)| r == room(home))?;
    if d.now + (pos as i64 + 1) * 45 * SECOND > deadline_micros {
        return None;
    }
    let mut groups = SmallVec::<[Group; 4]>::new();
    let returning: SmallVec<[Op; 8]> = task
        .plan
        .cells()
        .filter_map(|(s, n)| {
            if dorm(room(s)) || !d.has(n) || d.spec(n).home != s {
                return None;
            }
            let g = d.group(n);
            if g != 0 && !groups.contains(&g) {
                groups.push(g)
            }
            Some(n)
        })
        .collect();
    if groups.into_iter().any(|group| deadline(d, group).strict()) {
        return None;
    }
    if returning.iter().any(|&n| {
        let spec = d.spec(n);
        let line = spec.lower + (spec.upper - spec.lower) * d.threshold(n);
        spec.rest_full
            || !spec.workaholic
                && !spec.standby()
                && returning_mood(d, n).is_none_or(|m| {
                    m <= if spec.custom_limit {
                        line
                    } else {
                        line.floor()
                    }
                })
    }) {
        return None;
    }
    q[index].limit_attempted = true;
    let task_id = task.id;
    q.push(task);
    Some(task_id)
}
