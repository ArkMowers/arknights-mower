//! A legal recall must sustain every connected worker until complete returns.
//! Forecast staffing changes follow mowerCoordinationReturn.ts (MIT).
use super::*;
use crate::{
    scheduler::{metadata, recovery, retained},
    skills::Rates,
};

/// Calculated recalls need current mood evidence. The dorm operation
/// allowance still applies to scheduled returns and non-calculated recalls.
pub fn recall_ready(d: &Data, id: Op) -> bool {
    if !d.has(id) {
        return false;
    }
    let calculated = d.predictive();
    let ready = |worker| {
        if calculated {
            recovery::mood_complete(d, worker)
        } else {
            recovery::ready(d, worker)
        }
    };
    let s = d.spec(id);
    if (s.rest_full || s.limit && (calculated || d.working(id))) && !ready(id) {
        return false;
    }
    let g = d.group(id);
    if d.resting(id) && held(d, g) {
        return false;
    }
    g == 0 || recovery::worker_ids(d, g).all(|n| !d.spec(n).rest_full || ready(n))
}

pub fn mood_admissible(d: &Data, recalled: OpSet, candidates: &[Op], request: &[Op]) -> bool {
    let groups = d.request_groups(request);
    let anchor = |id: Op| {
        let s = d.spec(id);
        s.anchor()
            || request.contains(&id)
                && s.high()
                && s.independent()
                && !s.workaholic
                && !s.dorm()
                && !s.standby()
    };
    candidates.iter().any(|&id| {
        d.has(id)
            && anchor(id)
            && (d.group(id) == 0 || groups.contains(&d.group(id)))
            && d.working(id)
            && d.candidate_mood(id).is_some_and(|m| m <= d.rescue(id))
    }) && recalled
        .ids()
        .all(|id| d.has(id) && (!anchor(id) || d.candidate_mood(id).is_some()))
}

fn materialize(original: &Data, shadow: &mut Data) -> bool {
    shadow.snapshot = None;
    let now = shadow.now;
    for &id in shadow.order.clone().iter() {
        let mood = original
            .forecast_moods
            .as_ref()
            .and_then(|m| m.get(id))
            .copied()
            .filter(|m| !m.is_nan())
            .or_else(|| original.candidate_mood(id));
        if shadow.pos(id) != NONE && mood.is_none_or(|m| !(0.0..=24.).contains(&m)) {
            return false;
        }
        let obs = shadow.obs_mut(id);
        if let Some(value) = mood {
            obs.mood = value;
        }
        obs.stamp = Some(now);
        obs.depletion = 0.;
    }
    true
}

// The forecast only needs the destination of each requested worker until
// a return is due. Preserve the last explicit placement and any untouched
// home slot, including a Current cell in an edited room.
fn returns_home(d: &Data, edit: &Arrangement, id: Op) -> bool {
    if !d.has(id) {
        return false;
    }
    let home = d.spec(id).home;
    if let Some(s) = edit
        .rows()
        .rev()
        .find_map(|(r, row)| row.iter().rposition(|&n| n == id).map(|i| slot(r, i)))
    {
        return s == home;
    }
    d.pos(id) == home
        && edit
            .row(room(home))
            .get(home % WIDTH)
            .is_none_or(|&n| n == CURRENT)
}

fn complete_return(
    shadow: &mut Data,
    units: &[Vec<Op>],
    rates: &Rates,
    o: &Options,
) -> Option<(Task, Vec<usize>)> {
    // The forecast owns its observation pages. Only the temporary bed
    // readings expire at this boundary. Group wait caps must carry forward.
    let beds = shadow.beds.clone();
    let mut readings = SmallVec::<[_; 16]>::new();
    for bed in beds.iter() {
        let id = bed.name;
        if shadow.has(id) && shadow.resting(id) {
            let obs = shadow.obs(id);
            readings.push((id, obs.stamp, obs.recovery));
        }
    }
    let result = timed_return(shadow, units, rates, o);
    shadow.beds = beds;
    for (id, stamp, recovery) in readings {
        let obs = shadow.obs_mut(id);
        obs.stamp = stamp;
        obs.recovery = recovery;
    }
    result
}

fn timed_return(
    trial: &mut Data,
    units: &[Vec<Op>],
    rates: &Rates,
    o: &Options,
) -> Option<(Task, Vec<usize>)> {
    let now = trial.now;
    for i in 0..trial.beds.len() {
        let id = trial.beds[i].name;
        if !trial.has(id) || !trial.resting(id) {
            continue;
        }
        let rate = rates.recovery[id];
        if !rate.is_finite() || rate < 0. {
            return None;
        }
        trial.beds[i].time = None;
        let old = trial.obs(id);
        let mood = old.mood;
        if old.stamp != Some(now) || old.recovery.is_some() {
            let op = trial.obs_mut(id);
            op.stamp = Some(now);
            op.recovery = None;
        }
        let upper = trial.spec(id).upper;
        if mood >= upper {
            trial.beds[i].time = Some(now);
        } else if rate > 0. {
            let due = |limit: f64| {
                now.saturating_add(((limit - mood) / rate * HOUR as f64).ceil() as i64)
            };
            trial.refresh_timer(id, trial.pos(id), due(24.), false);
            trial.beds[i].time = Some(due(upper));
        }
    }
    let names = trial
        .claims
        .busy
        .union(trial.claims.reserved)
        .union(o.names);
    let slots = trial
        .claims
        .reserved_beds
        .keys()
        .fold(o.slots, |m, &s| m | (1 << s));
    let tasks = o.tasks.or(o.retained).unwrap_or_default();
    let filtered;
    let pending = if tasks.iter().any(|t| retained::completed(trial, t)) {
        filtered = tasks
            .iter()
            .filter(|t| !retained::completed(trial, t))
            .cloned()
            .collect::<Vec<_>>();
        filtered.as_slice()
    } else {
        tasks
    };
    let mut tasks = metadata::returns(trial, pending, names, slots);
    let (forced, forced_slots) = forced_covers(trial);
    tasks.retain(|t| t.kind == T::On);
    tasks.sort_by_key(|t| t.time);
    for t in tasks {
        if t.plan.cells().any(|(s, id)| {
            id != CURRENT
                && (names.contains(id)
                    || slot_reserved(slots, s)
                    || (forced.contains(id) || slot_reserved(forced_slots, s)) && trial.at(s) != id)
        }) {
            continue;
        }
        let completed: Vec<_> = units
            .iter()
            .enumerate()
            .filter_map(|(i, unit)| {
                (!unit.is_empty() && unit.iter().all(|&id| returns_home(trial, &t.plan, id)))
                    .then_some(i)
            })
            .collect();
        if completed.is_empty() || t.time <= now && !recovery::unfinished(trial, &t).is_empty() {
            continue;
        }
        return Some((t, completed));
    }
    None
}

/// All thresholds on this trajectory share a velocity. Division by a
/// positive number preserves ordering and a negative one reverses it. The
/// forecast rounds the final duration up to microseconds, with no epsilon.
fn next_crossing(mood: f64, v: f64, lower: f64, upper: f64) -> f64 {
    let fixed = std::iter::once(0.)
        .chain(crate::skills::THRESHOLDS)
        .chain([24.]);
    let next = if v > 0. {
        let first = fixed
            .into_iter()
            .find(|&b| b > mood)
            .unwrap_or(f64::INFINITY);
        [lower, upper]
            .into_iter()
            .filter(|&x| x > mood)
            .fold(first, f64::min)
    } else {
        let first = fixed.rev().find(|&b| b < mood).unwrap_or(f64::NEG_INFINITY);
        [lower, upper]
            .into_iter()
            .filter(|&x| x < mood)
            .fold(first, f64::max)
    };
    (next - mood) / v
}

pub fn can_sustain(
    original: &Data,
    admitted: &Data,
    recalled: OpSet,
    candidates: &[Op],
    o: &Options,
) -> bool {
    if !recalled.is_empty()
        && (urgent_blocked(original, candidates, o.pending_supporters)
            || recalled
                .ids()
                .any(|id| original.claims.supporters.contains_key(&id)))
    {
        return false;
    }
    if recalled.ids().any(|id| !recall_ready(original, id)) {
        return false;
    }
    if o.urgent {
        return true;
    }
    let request = o.request_names.unwrap_or(candidates);
    if !mood_admissible(original, recalled, candidates, request) {
        return false;
    }
    let seeds: Vec<_> = candidates.iter().copied().chain(recalled.ids()).collect();
    let connected = dependencies(original, &seeds);
    let mut shadow = admitted.project(&[], &Transitions::new());
    if !materialize(original, &mut shadow) {
        return false;
    }
    let mut units: Vec<Vec<Op>> = original
        .request_groups(request)
        .into_iter()
        .map(|g| {
            original.rules.members[g]
                .iter()
                .copied()
                .filter(|&id| original.group(id) == g && original.spec(id).anchor())
                .collect()
        })
        .collect();
    for &id in request {
        if !original.has(id) {
            continue;
        }
        let s = original.spec(id);
        if s.high()
            && !s.workaholic
            && !s.dorm()
            && !s.standby()
            && (original.group(id) == 0 || s.independent())
            && !units.iter().any(|u| u.contains(&id))
        {
            units.push(vec![id]);
        }
    }
    if units.is_empty()
        || units
            .iter()
            .any(|u| u.is_empty() || u.iter().any(|&id| !shadow.resting(id)))
    {
        return false;
    }
    let unsafe_work = |d: &Data| {
        d.order.iter().any(|&id| {
            connected.contains(id)
                && d.working(id)
                && !d.spec(id).workaholic
                && d.obs(id).mood <= d.spec(id).lower + EPS
        })
    };
    // A staffing change consumes a unit. With fixed staffing, each actor
    // crosses only a finite set of mood and skill boundaries.
    let maximum = (units.len() + 1) * (shadow.order.len() * 16 + 1) + units.len();
    let mut actors = Vec::with_capacity(shadow.order.len());
    let mut rates = Rates::new(shadow.game());
    let mut moods = vec![24.; shadow.game().len()];
    for _ in 0..maximum {
        if unsafe_work(&shadow) {
            return false;
        }
        shadow.forecast_into(&mut moods, &mut rates);
        actors.clear();
        for &id in shadow.order.iter() {
            if shadow.pos(id) == NONE {
                continue;
            }
            let velocity = if shadow.resting(id) {
                rates.recovery[id]
            } else {
                -rates.work[id]
            };
            if !velocity.is_finite() || shadow.resting(id) && velocity < 0. {
                return false;
            }
            actors.push((id, velocity));
        }
        let mut duration = f64::INFINITY;
        if let Some((t, completed)) = complete_return(&mut shadow, &units, &rates, o) {
            if t.time <= shadow.now {
                shadow.project_in_place(&[&t.plan], &Transitions::new());
                if unsafe_work(&shadow) {
                    return false;
                }
                for i in completed.into_iter().rev() {
                    units.remove(i);
                }
                if units.is_empty() {
                    return true;
                }
                continue;
            }
            duration = hours(t.time - shadow.now);
        }
        for &(id, v) in &actors {
            if v == 0. {
                continue;
            }
            let s = shadow.spec(id);
            let mood = shadow.obs(id).mood;
            duration = duration.min(next_crossing(mood, v, s.lower, s.upper));
        }
        let elapsed = (duration * HOUR as f64).ceil();
        if !(1.0..=9_007_199_254_740_991.).contains(&elapsed) {
            return false;
        }
        let next = shadow.now + elapsed as i64;
        for &(id, v) in &actors {
            let op = shadow.obs_mut(id);
            op.mood = (op.mood + v * hours(elapsed as i64)).clamp(0., 24.);
            op.stamp = Some(next);
        }
        shadow.now = next;
    }
    false
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::plan::tests::fixture;
    use std::sync::Arc;

    #[test]
    fn return_destination_agrees_with_the_full_projection() {
        let mut d = Data::new(Arc::new(fixture("21trade-3proviso").unwrap()));
        let id = d.game().lookup("令").unwrap();
        let home = d.spec(id).home;
        let bed = d.beds[0].position;
        for start in [home, bed, NONE] {
            d.set_position(id, start);
            for target in [CURRENT, FREE, NONE, id] {
                let mut edit = Arrangement::default();
                let check = |edit: &Arrangement| {
                    let trial = d.project(&[edit], &Transitions::new());
                    assert_eq!(returns_home(&d, edit, id), trial.pos(id) == home);
                };
                check(&edit);
                edit.set(home, target, WIDTH);
                check(&edit);
                edit.set(bed, id, WIDTH);
                check(&edit);
                let row = edit.remove(room(home)).unwrap();
                edit.insert(room(home), row);
                check(&edit);
            }
        }
    }

    #[test]
    fn temporary_return_timers_are_restored_even_on_an_invalid_rate() {
        let mut d = Data::new(Arc::new(fixture("342-smoke-aroma").unwrap()));
        let mut rates = Rates::new(d.game());
        for i in 0..2 {
            let id = d.order[i];
            let s = d.beds[i].position;
            d.set_position(id, s);
            d.beds[i].name = id;
            d.beds[i].time = Some(HOUR);
            let obs = d.obs_mut(id);
            obs.mood = 5.;
            obs.stamp = Some(0);
            obs.recovery = Some((s, 0, HOUR));
            rates.recovery[id] = 1.;
        }
        let mut shadow = d.project(&[], &Transitions::new());
        shadow.now = MINUTE;
        for rate in [f64::NAN, 2.] {
            rates.recovery[d.order[1]] = rate;
            complete_return(&mut shadow, &[], &rates, &Options::default());
            assert_eq!(shadow.beds, d.beds);
            for &id in &d.order[..2] {
                assert_eq!(shadow.obs(id).stamp, d.obs(id).stamp);
                assert_eq!(shadow.obs(id).recovery, d.obs(id).recovery);
            }
        }
    }

    #[test]
    fn nearest_mood_limit_preserves_the_forecast_microsecond() {
        let fixed = [0.0f64, 4., 8., 12., 16., 18., 20., 24.];
        for (lower, upper) in [(0., 24.), (0., 12.), (5.125, 21.25), (12., 24.)] {
            let limits = fixed.into_iter().chain([lower, upper]);
            for limit in limits.clone() {
                for m in [
                    limit.next_down(),
                    limit,
                    limit.next_up(),
                    limit - 1e-10,
                    limit + 1e-10,
                ] {
                    for v in [-4.1, -1.3, -0.3, -0.05, 0.22, 1.1, 2., 3.65] {
                        let expected = limits
                            .clone()
                            .filter(|&b| v > 0. && b > m || v < 0. && b < m)
                            .map(|b| (b - m) / v)
                            .fold(f64::INFINITY, f64::min);
                        let actual = next_crossing(m, v, lower, upper);
                        assert_eq!(actual.to_bits(), expected.to_bits());
                        assert_eq!(
                            (actual * HOUR as f64).ceil(),
                            (expected * HOUR as f64).ceil()
                        );
                    }
                }
            }
        }
    }
}
