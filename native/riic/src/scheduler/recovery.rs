//! Recovery evidence, group deadlines and return eligibility. The observation
//! used to predict a deadline is distinct from an observed full mood.
use super::{data::Data, requests, task::Task};
use crate::{arrangement::OpSet, model::*, plan::Priority};
use smallvec::SmallVec;

mod limit;
mod split;
#[cfg(test)]
mod tests;
pub use limit::limit_return;
pub(crate) use limit::returning_mood;
pub use split::split;

pub fn mood_complete(d: &Data, id: Op) -> bool {
    d.has(id) && d.candidate_mood(id).is_some_and(|m| m >= d.spec(id).upper)
}

pub fn observed(d: &Data, id: Op) -> Option<i64> {
    if !d.has(id) {
        return None;
    }
    if let Some(i) = d.bed_index(id) {
        return d.beds[i].time;
    }
    let o = d.obs(id);
    let (slot, stamp, due) = o.recovery?;
    if o.prediction || slot != d.pos(id) || o.stamp != Some(stamp) {
        return None;
    }
    Some(if o.mood < 24. {
        stamp
            + ((d.spec(id).upper - o.mood) * (due - stamp) as f64 / (24. - o.mood))
                .round_ties_even() as i64
    } else {
        due
    })
}

pub fn workers(d: &Data, g: Group) -> Vec<Op> {
    worker_ids(d, g).collect()
}

pub(crate) fn worker_ids(d: &Data, g: Group) -> impl Iterator<Item = Op> + Clone + '_ {
    d.rules
        .members
        .get(g)
        .into_iter()
        .flatten()
        .copied()
        .filter(move |&id| {
            let s = d.spec(id);
            s.high()
                && !s.dorm()
                && !s.workaholic
                && !s.independent()
                && (s.shift_group == 0 || d.group(id) == g)
                && !s.standby()
                && !d.working(id)
        })
}

fn completed_at(d: &Data, id: Op) -> Option<i64> {
    if mood_complete(d, id) || (d.pos(id) == NONE && !d.obs(id).prediction && d.complete(id)) {
        Some(d.now)
    } else {
        observed(d, id)
    }
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Deadline {
    pub required: Vec<Op>,
    pub time: Option<i64>,
}
impl Deadline {
    pub fn strict(&self) -> bool {
        !self.required.is_empty() || self.time.is_some()
    }
}

type Members = SmallVec<[Op; 16]>;

struct Gap {
    members: Option<Members>,
    anchor: Option<i64>,
}

/// The cap is anchored to the first ordinary return for the current rest.
/// Replanning must keep that anchor even after a bed has been vacated.
fn evaluate(d: &Data, g: Group) -> (Deadline, Gap) {
    let excluded = d.plan.excluded_gaps.get(g).copied().unwrap_or(false);
    let check_gap = !excluded
        && (d.plan.advanced.group_rest_in_full_on_mood_gap || d.full_members.contains_key(&g));
    let mut anchors = Members::new();
    let mut required = Members::new();
    for id in worker_ids(d, g) {
        let spec = d.spec(id);
        if spec.rest_full {
            required.push(id);
        }
        if check_gap && spec.anchor() && d.group(id) == g {
            anchors.push(id);
        }
    }
    let mut gap = if excluded {
        Gap {
            members: None,
            anchor: None,
        }
    } else {
        Gap {
            members: d.full_members.get(&g).map(|old| {
                anchors
                    .iter()
                    .copied()
                    .filter(|&id| d.resting(id) || old.contains(&id))
                    .collect()
            }),
            anchor: d.return_times.get(&g).copied(),
        }
    };
    if !excluded && d.plan.advanced.group_rest_in_full_on_mood_gap && gap.members.is_none() {
        let mut times = anchors.iter().filter_map(|&n| completed_at(d, n));
        if let Some(first) = times.next() {
            let (lo, hi) = times.fold((first, first), |(lo, hi), t| (lo.min(t), hi.max(t)));
            if hi - lo > i64::from(d.plan.gap_minutes()) * MINUTE {
                gap.members = Some(anchors.clone())
            }
        }
    }
    let names = gap.members.as_deref().unwrap_or(&[]);
    if !names.is_empty() && gap.anchor.is_none() {
        let rank = |n: Op| {
            if !d.resting(n) {
                2
            } else if d.spec(n).priority == Priority::High {
                0
            } else {
                1
            }
        };
        let best = anchors.iter().map(|&n| rank(n)).min();
        gap.anchor = anchors
            .iter()
            .copied()
            .filter(|&id| Some(rank(id)) == best)
            .filter_map(|id| completed_at(d, id))
            .min()
            .map(|time| d.now.max(time - 8 * MINUTE));
    }
    let extra = d.plan.advanced.group_mood_gap_max_extra_wait_hours;
    let cap = gap
        .anchor
        .filter(|_| !names.is_empty() && extra > 0.)
        .map(|t| t + us(extra));
    let mut due = required
        .iter()
        .try_fold(d.now, |time, &id| completed_at(d, id).map(|t| time.max(t)));
    if !names.is_empty() {
        if cap.is_none_or(|t| d.now < t) {
            for &id in names {
                if !required.contains(&id) {
                    required.push(id)
                }
            }
        }
        let latest = names.iter().try_fold(i64::MIN, |time, &id| {
            completed_at(d, id).map(|t| time.max(t))
        });
        let at = match (latest, cap) {
            (Some(t), Some(c)) => Some(t.min(c)),
            (Some(t), None) => Some(t),
            (None, c) => c,
        };
        due = due.zip(at).map(|(x, y)| x.max(y));
    }
    (
        Deadline {
            time: if required.is_empty() && names.is_empty() {
                None
            } else {
                due
            },
            required: required.into_vec(),
        },
        gap,
    )
}

/// Read-only forecasts never modify the caller's recovery membership.
pub fn forecast(d: &Data, g: Group) -> Deadline {
    evaluate(d, g).0
}

// Preview and physical states may share both maps. Even overwriting an
// identical value would detach the entire map and copy its other groups.
fn store_members(d: &mut Data, g: Group, members: &[Op]) {
    if d.full_members.get(&g).map(Vec::as_slice) != Some(members) {
        d.full_members.insert(g, members.to_vec());
    }
}

fn store_anchor(d: &mut Data, g: Group, time: i64) {
    if d.return_times.get(&g) != Some(&time) {
        d.return_times.insert(g, time);
    }
}

pub fn deadline(d: &mut Data, g: Group) -> Deadline {
    let (result, gap) = evaluate(d, g);
    if let Some(members) = gap.members {
        store_members(d, g, &members);
    } else {
        d.full_members.shift_remove(&g);
    }
    if let Some(t) = gap.anchor {
        store_anchor(d, g, t);
    } else {
        d.return_times.shift_remove(&g);
    }
    result
}

pub(crate) fn copy_group(actual: &mut Data, trial: &Data, g: Group) {
    if let Some(members) = trial.full_members.get(&g) {
        store_members(actual, g, members);
    }
    if let Some(&time) = trial.return_times.get(&g) {
        store_anchor(actual, g, time);
    }
}

pub fn restored(
    actual: &mut Data,
    effective: &mut Data,
    groups: &[Group],
    delayed: &mut Vec<Group>,
) -> Option<i64> {
    let mut latest = None;
    for &g in groups {
        if requests::forced(effective, g)
            || !worker_ids(effective, g).any(|n| {
                actual.has(n)
                    && !actual.working(n)
                    && !(actual.group(n) == g && actual.spec(n).anchor())
            })
        {
            continue;
        }
        let result = deadline(effective, g);
        if let Some(t) = result.time
            && !result.required.is_empty()
            && t > actual.now
        {
            copy_group(actual, effective, g);
            if !delayed.contains(&g) {
                delayed.push(g)
            }
            latest = Some(latest.map_or(t, |old: i64| old.max(t)));
        }
    }
    latest
}

pub fn ready(d: &Data, id: Op) -> bool {
    if !d.has(id) {
        return false;
    }
    if mood_complete(d, id) {
        return true;
    }
    let o = d.obs(id);
    if o.prediction || !o.known() || d.actual_mood(id).is_some_and(|(_, t)| Some(t) > o.stamp) {
        return false;
    }
    if d.pos(id) == NONE && d.complete(id) {
        return true;
    }
    // The simulator uses the default 90 second dormitory operation allowance.
    d.resting(id) && observed(d, id).is_some_and(|t| t > d.now && t - d.now <= 90 * SECOND)
}

pub fn unfinished(d: &Data, t: &Task) -> OpSet {
    let mut required = OpSet::default();
    let mut groups = SmallVec::<[Group; 8]>::new();
    for (s, id) in t.plan.cells() {
        if dorm(room(s))
            || t.explicit & (1 << s) != 0
            || !d.has(id)
            || requests::forced_return(d, id)
            || d.spec(id).home != s
            || d.working(id)
        {
            continue;
        }
        let spec = d.spec(id);
        if spec.rest_full && !spec.workaholic {
            required.insert(id);
        }
        let g = d.group(id);
        if g != 0 && !groups.contains(&g) {
            groups.push(g);
            required.extend(forecast(d, g).required);
        }
    }
    required.ids().filter(|&id| !ready(d, id)).collect()
}
