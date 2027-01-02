//! Eligibility for fresh departures and revalidation after backup changes.
//! Based on mowerExhaustPolicy.ts (MIT).
use super::*;

pub fn exhaust_groups(d: &Data) -> &[Group] {
    &d.rules.exhaust_groups
}

pub(crate) fn rest_due(d: &Data, id: Op, mood: f64) -> bool {
    let s = d.spec(id);
    let threshold = (s.upper - s.lower) * d.threshold(id) + s.lower;
    if s.custom_limit {
        mood < s.upper && mood <= threshold
    } else {
        s.upper - mood >= 2. && mood <= threshold.floor()
    }
}

pub(super) fn eligible(
    d: &Data,
    id: Op,
    mood: f64,
    o: &Options,
    exhausted: &[Group],
    recheck: bool,
) -> bool {
    let s = d.spec(id);
    let g = d.group(id);
    if !rest_due(d, id, mood)
        || !s.high()
        || s.workaholic
        || d.resting(id)
        || d.is_standby(id)
        || [room(s.home), room(d.pos(id))].contains(&FACTORY)
        || recheck
            && ([room(s.home), room(d.pos(id))].contains(&TRAIN) || d.claims.busy.contains(id))
        || s.multi() && s.shift_group == 0 && !s.independent()
        || g != 0 && !s.anchor()
        || d.claims.reserved.contains(id)
        || o.returning.contains(id)
        || o.returning_groups.contains(&g)
        || g != 0
            && !o.returning.is_empty()
            && d.order
                .iter()
                .any(|&n| d.group(n) == g && o.returning.contains(n))
        || s.exhaust
        || exhausted.contains(&g)
        || coordination::forced_work(d, g)
        || dorm::tier(d, id) == 7
    {
        return false;
    }
    true
}

/// Multiple requesters from one group form a single unit. Every outstanding
/// unit must still contain an eligible primary.
pub fn coordination_needed(d: &Data, names: &[Op]) -> bool {
    let mut units = IndexMap::<(Group, Op), Vec<Op>>::new();
    for &id in names {
        if !d.has(id) {
            continue;
        }
        let s = d.spec(id);
        let g = d.group(id);
        if !s.high()
            || s.dorm()
            || s.workaholic
            || s.multi() && s.shift_group == 0 && !s.independent()
        {
            continue;
        }
        units
            .entry((g, if g == 0 { id } else { NONE }))
            .or_default()
            .push(id);
    }
    let exhausted = exhaust_groups(d);
    let mut any = false;
    for ((group, _), request) in units {
        if coordination::fulfilled(d, &request, false) {
            continue;
        }
        let members = if group != 0 {
            &d.rules.members[group]
        } else {
            &request
        };
        if !members.iter().any(|&id| {
            d.candidate_mood(id)
                .is_some_and(|m| eligible(d, id, m, &Options::default(), exhausted, true))
        }) {
            return false;
        }
        any = true;
    }
    any
}

pub fn pending_departure(d: &Data, tasks: &[Task], members: &[Op], request: &[Op]) -> bool {
    if !tasks.iter().any(|t| t.kind == T::Off) {
        return false;
    }
    let groups = d.request_groups(request);
    let required: Vec<_> = members
        .iter()
        .copied()
        .filter(|&id| {
            let s = d.spec(id);
            !s.dorm()
                && !s.workaholic
                && (!s.multi()
                    || groups.contains(&s.shift_group)
                    || s.independent() && request.contains(&id))
        })
        .collect();
    !required.is_empty()
        && tasks.iter().filter(|t| t.kind == T::Off).any(|t| {
            required.iter().all(|&id| {
                let p = d.pos(id);
                let mut resting = d.resting(id)
                    && (!t.plan.has(room(p)) || t.plan.get(p) == CURRENT || t.plan.get(p) == id);
                for (s, n) in t.plan.cells() {
                    if id != n {
                        continue;
                    }
                    if !dorm(room(s)) {
                        return false;
                    }
                    resting = true;
                }
                resting
            })
        })
}
