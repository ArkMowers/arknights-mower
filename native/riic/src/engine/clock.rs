//! Continuous energy integration and discrete task, skill and production deadlines.
//! Keep the original energy endpoint across subdivisions only when a ledger
//! observation cannot interrupt this interval.
use super::{Detail, EnergyStep, Simulation, Wake};
use crate::{
    arrangement::Arrangement,
    model::*,
    scheduler::task::T,
    skills::{Rates, THRESHOLDS},
};
use smallvec::SmallVec;

/// Only return arrangements and their active bindings determine which
/// operators share a deadline. A retimed task keeps its dependencies.
#[derive(Default)]
pub(super) struct ReturnTask {
    plan: Arrangement,
    keys: SmallVec<[usize; 4]>,
    time: i64,
}

fn endpoint(mood: f64, rate: f64, dt: f64) -> f64 {
    let value = mood + rate * dt;
    if value <= EPS {
        0.
    } else if value >= 24. - EPS {
        24.
    } else {
        value
    }
}
fn boundary(h: f64, best: &mut f64) {
    if h > EPS && h < *best {
        *best = h
    }
}
/// A slope stays constant between rate changes. Store the first reachable
/// mood, so each shorter action needs just one quotient in reference order.
/// An absolute deadline would drift by an ulp after a production subdivision.
pub(super) struct Lane {
    id: Op,
    rate: f64,
    work: f64,
    target: f64,
    band_min: f64,
    band_max: f64,
}

impl Lane {
    fn new(id: Op, rate: f64, work: f64, mood: f64) -> Self {
        Self {
            id,
            rate,
            work,
            target: mood,
            band_min: mood,
            band_max: mood,
        }
    }

    /// Bound a region with exactly the same predicates as changed_band.
    /// The wider 2*EPS margin only chooses the fast path. At a threshold
    /// or in either margin we still compare the original floating values.
    fn bound_band(&mut self, mood: f64) {
        self.band_min = mood;
        self.band_max = mood;
        if self.rate > 0. && mood > 0. {
            let t = THRESHOLDS
                .into_iter()
                .find(|&t| t + 2. * EPS >= mood)
                .unwrap_or(24.);
            self.band_max = t - 2. * EPS;
        } else if self.rate < 0. && mood < 24. - EPS {
            let t = THRESHOLDS
                .into_iter()
                .rev()
                .find(|&t| t - 2. * EPS <= mood)
                .unwrap_or(0.);
            self.band_min = t + 2. * EPS;
        }
    }
    #[inline]
    fn same_band(&self, value: f64) -> bool {
        self.band_min <= value && value <= self.band_max
    }

    fn advance_target(&mut self, mood: f64, spec: &crate::plan::Spec, fia: Option<f64>) -> f64 {
        self.bound_band(mood);
        let rate = self.rate;
        let mut next = f64::INFINITY;
        self.target = f64::INFINITY.copysign(rate);
        let mut consider = |level: f64| {
            let dt = (level - mood) / rate;
            // Adjacent levels can round to the same quotient. Keep the nearer
            // one so a shorter action can still distinguish them later.
            let nearer = if rate > 0. {
                level < self.target
            } else {
                level > self.target
            };
            if dt > EPS && (dt < next || dt == next && nearer) {
                self.target = level;
                next = dt;
                true
            } else {
                false
            }
        };
        if rate > 0. {
            for level in THRESHOLDS.into_iter().chain([24.]) {
                if level > mood && consider(level) {
                    break;
                }
            }
        } else {
            for level in THRESHOLDS.into_iter().rev().chain([0.]) {
                if level < mood && consider(level) {
                    break;
                }
            }
        }
        if spec.high() {
            consider(spec.shift_at(self.work));
            consider(spec.event_upper);
        }
        if let Some(level) = fia {
            consider(level);
        }
        next
    }
}
fn changed_band(before: f64, after: f64) -> bool {
    before != after
        && ((before > 0.) != (after > 0.)
            || (before >= 24. - EPS) != (after >= 24. - EPS)
            || (before <= 12.) != (after <= 12.)
            || (before <= 18.) != (after <= 18.)
            || (before <= 20.) != (after <= 20.)
            || THRESHOLDS
                .iter()
                .any(|&t| ((before - t).abs() < EPS) != ((after - t).abs() < EPS)))
}

impl Simulation {
    pub(super) fn invalidate_energy_targets(&mut self) {
        self.integrator.derivative.fill(0.);
        self.integrator.lanes.clear();
        self.integrator.derivatives_current = false;
    }

    /// Room reads invalidate this list, but deadlines during an in-flight
    /// operation use only the task queue. The planning pass is its sole reader.
    fn planning_candidates(&mut self) {
        if self.window.candidates_ready {
            return;
        }
        self.window.candidates_ready = true;
        let d = &self.data;
        self.window.candidates.clear();
        for &id in &d.rules.owners {
            let pos = self.physical.positions[id];
            if pos == NONE || dorm(room(pos)) || matches!(room(pos), FACTORY | TRAIN) {
                continue;
            }
            let op = d.spec(id);
            if op.workaholic
                || op.dorm()
                || d.resting(id)
                || d.is_standby(id)
                || d.claims.busy.contains(id)
                || matches!(room(op.home), FACTORY | TRAIN)
            {
                continue;
            }
            let g = d.group(id);
            let limit = if op.exhaust {
                op.lower + 2.
            } else {
                if g != 0
                    && d.rules.members[g]
                        .iter()
                        .any(|&n| d.group(n) == g && d.spec(n).exhaust)
                {
                    continue;
                }
                let threshold = op.lower + (op.upper - op.lower) * d.threshold(id);
                if op.custom_limit {
                    threshold
                } else {
                    threshold.floor().min(op.upper - 2.)
                }
            };
            self.window.candidates.push((id, limit))
        }
    }
    pub fn refresh_window(&mut self) {
        let window = &mut self.window;
        window.candidates_ready = false;
        let d = &self.data;
        window.next_planning = None;
        window.next_fia = None;
        let rebound = d.binding_revision != window.binding_revision;
        window.binding_revision = d.binding_revision;
        let mut changed = false;
        let mut index = 0;
        for t in &self.queue {
            match t.kind {
                T::Empty if t.plan.is_empty() => {
                    window.next_planning =
                        Some(t.time.min(window.next_planning.unwrap_or(i64::MAX)))
                }
                T::Fia => window.next_fia = Some(t.time.min(window.next_fia.unwrap_or(i64::MAX))),
                T::On => {
                    if index == window.return_tasks.len() {
                        window.return_tasks.push(ReturnTask::default());
                    }
                    let entry = &mut window.return_tasks[index];
                    index += 1;
                    if rebound || entry.plan != t.plan {
                        entry.plan.clone_from(&t.plan);
                        entry.keys.clear();
                        for id in t.plan.names() {
                            if !d.has(id) || !d.spec(id).high() || d.spec(id).dorm() {
                                continue;
                            }
                            let g = d.group(id);
                            let key = if g == 0 { d.spec(id).home } else { SLOTS + g };
                            if !entry.keys.contains(&key) {
                                entry.keys.push(key);
                            }
                        }
                        changed = true;
                    }
                    changed |= entry.time != t.time;
                    entry.time = t.time;
                }
                _ => (),
            }
        }
        if !changed && window.return_tasks.len() == index {
            return;
        }
        window.return_tasks.truncate(index);
        // A later task overrides the same group's earlier deadline. Removing
        // it must uncover the previous task, even at an unchanged clock.
        window.returns.clear();
        for task in &window.return_tasks {
            for &key in &task.keys {
                if let Some(p) = window.returns.iter_mut().find(|(k, _)| *k == key) {
                    p.1 = task.time;
                } else {
                    window.returns.push((key, task.time));
                }
            }
        }
    }
    pub fn planning_wake(&mut self) -> Option<i64> {
        let now = self.data.now;
        if let Some(w) = &self.window.planning
            && w.deadline <= now + 1
        {
            return Some(w.deadline);
        }
        self.planning_candidates();
        self.refresh_rates();
        let p = &self.physical;
        let rates = self.skills.current_rates();
        let mut wake = self.window.planning.take().unwrap_or_else(|| Wake {
            deadline: i64::MAX,
            names: vec![],
        });
        wake.names.clear();
        wake.deadline = i64::MAX;
        for &(id, threshold) in &self.window.candidates {
            let rate = rates.work[id];
            let mood = p.mood[id];
            if mood <= threshold || !rate.is_finite() || rate <= 0. {
                continue;
            }
            let micros = (p.time + (mood - threshold) / rate) * HOUR as f64;
            // Compare against the rounded winner so workers in the same
            // microsecond stay in roster order, including the now + 1 floor.
            if wake.deadline != i64::MAX && micros > wake.deadline as f64 {
                continue;
            }
            let due = (now + 1).max(micros.ceil() as i64);
            if due < wake.deadline {
                wake.deadline = due;
                wake.names.clear()
            }
            if due == wake.deadline {
                wake.names.push(id)
            }
        }
        if wake.names.is_empty() {
            None
        } else {
            let time = wake.deadline;
            self.window.planning = Some(wake);
            Some(time)
        }
    }
    /// Physical breakpoints include skill thresholds even when no task is due.
    pub fn next_energy(&mut self, action: Option<f64>) -> f64 {
        self.refresh_rates();
        let p = &self.physical;
        let rates = self.skills.current_rates();
        let mut best = action.unwrap_or(f64::INFINITY);
        if action.is_some() {
            for t in self
                .window
                .next_planning
                .into_iter()
                .chain(self.window.next_fia)
                .chain(self.window.returns.iter().map(|p| p.1))
            {
                boundary(hours(t) - p.time, &mut best);
            }
        }
        let rules = &self.data.rules;
        let lanes = &mut self.integrator.lanes;
        if !self.integrator.derivatives_current {
            let derivatives = &mut self.integrator.derivative;
            // An assignment or a new recovery recipient can change a few
            // slopes without changing anyone else's next mood threshold.
            for lane in lanes.iter() {
                derivatives[lane.id] = 0.;
            }
            let mut count = 0;
            for (s, id) in p.board.occupied() {
                let is_bed = p.bed_mask & (1 << s) != 0;
                if (is_bed && rules.bed_mask & (1 << s) != 0)
                    || (!is_bed && rules.primary[s] < CURRENT)
                {
                    derivatives[id] =
                        derivative(rates, id, s, rules.fia_active && self.plan.fia == id);
                }
                let rate = derivatives[id];
                let work = rates.work[id];
                if let Some(lane) = lanes.get_mut(count) {
                    if lane.id != id || lane.rate != rate || lane.work != work {
                        *lane = Lane::new(id, rate, work, p.mood[id]);
                    }
                } else {
                    lanes.push(Lane::new(id, rate, work, p.mood[id]));
                }
                count += 1;
            }
            lanes.truncate(count);
            self.integrator.derivatives_current = true;
        }
        for lane in lanes {
            if lane.rate == 0. {
                continue;
            }
            let id = lane.id;
            let m = p.mood[id];
            let mut dt = (lane.target - m) / lane.rate;
            if dt <= EPS {
                dt = lane.advance_target(
                    m,
                    &rules.workers[id],
                    rules
                        .fia_targets
                        .contains(&id)
                        .then(|| self.plan.fia_threshold()),
                );
            }
            best = best.min(dt);
        }
        best
    }
    /// Hourly skill breakpoints are absolute session times. Shorter room I/O
    /// and production events can neither move nor reorder them.
    fn next_skill(&mut self) -> f64 {
        let p = &self.physical;
        if let Some((revision, at)) = self.integrator.next_skill
            && p.revision == revision
            && at - p.time > EPS
        {
            return at - p.time;
        }
        let book = self.plan.game.book();
        let mut closest = f64::INFINITY;
        for (_, op) in p.board.occupied() {
            let entered = p.entered[op];
            if entered.is_finite() {
                let hours = book.boundaries(op);
                let first = hours.partition_point(|&t| t + entered - p.time <= EPS);
                if let Some(&at) = hours.get(first) {
                    closest = closest.min(at + entered);
                }
            }
        }
        self.integrator.next_skill = Some((p.revision, closest));
        closest - p.time
    }
    pub fn step(&mut self, action: f64) -> Result<(), String> {
        if self.steps >= self.plan.max_steps {
            return Err(format!(
                "达到 {} 个积分区间，结果未完成",
                self.plan.max_steps
            ));
        }
        self.steps += 1;
        let start = self.physical.time;
        let warmup = self.plan.warmup;
        let observed = start >= warmup - EPS;
        let mut dt = if self.integrator.saved.is_some() {
            // A production subdivision retains the original energy endpoint.
            // Only a change to rates or occupancy can invalidate the slopes.
            self.refresh_rates();
            if !self.integrator.derivatives_current {
                self.next_energy(None);
            }
            self.integrator.saved.as_ref().unwrap().end - start
        } else {
            let mut dt = 0.25_f64
                .min(self.total - start)
                .min(self.next_energy(Some(action)));
            if !observed {
                dt = dt.min(warmup - start)
            }
            dt.min(self.next_skill())
        };
        let energy_dt = dt;
        let eval = self.eval();
        let p = &self.physical;
        let frame = p.frame(&self.data.rules, &eval);
        dt = self.production.next_step(dt, frame);
        if !dt.is_finite() || dt <= 0. || start + dt == start {
            return Err("无法确定下一个正长度区间".into());
        }
        let rates = &self.integrator.derivative;
        if self.integrator.independent && self.integrator.saved.is_none() && dt != energy_dt {
            for &id in &p.tracked {
                self.integrator.endpoint[id] = endpoint(p.mood[id], rates[id], energy_dt)
            }
            self.integrator.saved = Some(EnergyStep {
                end: start + energy_dt,
                action: start + action,
            });
        }
        if observed {
            if self.detail == Detail::Full {
                self.record.interval(&self.data, p, rates, &eval, dt);
            }
            self.observed += dt;
        }
        let game = &self.plan.game;
        self.observations
            .observe(
                &self.skills,
                game,
                &self.plan.layout,
                &frame,
                start,
                start + dt,
            )
            .inspect_err(|_| self.observation_failed = true)?;
        self.production.advance(dt, frame)?;
        let p = &mut self.physical;
        p.time += dt;
        if self
            .integrator
            .saved
            .as_ref()
            .is_some_and(|s| (p.time - s.end).abs() <= EPS)
        {
            p.time = self.integrator.saved.take().unwrap().end;
            for &id in &p.tracked {
                if !self.integrator.band_changed
                    && changed_band(p.mood[id], self.integrator.endpoint[id])
                {
                    self.integrator.band_changed = true;
                }
                p.mood[id] = self.integrator.endpoint[id]
            }
        } else {
            for lane in &self.integrator.lanes {
                let id = lane.id;
                let value = endpoint(p.mood[id], lane.rate, dt);
                // As long as rates are current, all intermediate values have
                // matched the band that was active at advance_target.
                if !self.integrator.band_changed
                    && !lane.same_band(value)
                    && changed_band(p.mood[id], value)
                {
                    self.integrator.band_changed = true;
                }
                p.mood[id] = value
            }
        }
        self.sync_clock();
        if self.physical.time < self.total {
            self.settle_production()?
        }
        Ok(())
    }
    pub fn action_hours(&self, deadline: i64) -> f64 {
        if let Some(step) = &self.integrator.saved {
            return step.action - self.physical.time;
        }
        if deadline == i64::MAX {
            f64::INFINITY
        } else {
            hours((deadline - self.data.now).max(0))
        }
    }
    /// In-flight room I/O keeps its own deadline. Physical production and
    /// energy continue to change, including at intermediate skill boundaries.
    pub fn delay(&mut self, delay: i64) -> Result<(), String> {
        if delay == 0 {
            return Ok(());
        }
        let due = self.data.now + delay;
        self.after_settlement()?;
        self.resume_failures();
        crate::scheduler::task::sort(&mut self.queue);
        while self.data.now < due && self.physical.time < self.total {
            self.step(self.action_hours(due))?;
            if self.physical.time < self.total {
                self.resume_failures();
                crate::scheduler::task::sort(&mut self.queue);
            }
        }
        if self.physical.time >= self.total {
            return Err("end of sample".into());
        }
        self.cleanup_pending(true);
        Ok(())
    }
    pub fn after_settlement(&mut self) -> Result<(), String> {
        self.synchronize_schedule();
        self.sync_clock();
        self.record.flush_blocked(&self.physical, &self.data);
        // Reads and production can settle without changing the working roster.
        // A confirmed move (including a temporary charge) or plan activation
        // increments the physical revision. Only then can session starts change.
        if self.integrator.session_revision != Some(self.physical.revision) {
            self.physical.refresh_sessions(&self.data.rules);
            self.integrator.session_revision = Some(self.physical.revision);
            self.integrator.next_skill = None;
            self.integrator.frame_source = None;
        }
        self.refresh_window();
        self.settle_production()
    }
}
fn derivative(rates: &Rates, id: Op, s: Slot, fia: bool) -> f64 {
    if dorm(room(s)) {
        if fia { 2. } else { rates.recovery[id] }
    } else {
        -rates.work[id]
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::plan::tests::fixture;

    #[test]
    fn a_stationary_lane_keeps_its_work_rate_until_the_slot_is_active() {
        let plan = std::sync::Arc::new(fixture("21trade-3proviso").unwrap());
        let mut sim = Simulation::new(plan, Detail::Score).unwrap();
        let id = sim.data.rules.primary[0];
        let s = sim
            .data
            .beds
            .iter()
            .find(|b| sim.data.rules.primary[b.position] == FREE)
            .unwrap()
            .position;
        // After a rule change the physical occupant can precede activation
        // of the new recovery slot.
        sim.physical.board.slots[0] = NONE;
        sim.physical.board.slots[s] = id;
        sim.physical.positions[id] = s;
        sim.physical.mood[id] = 12.;
        for active in [false, false, true] {
            if active {
                sim.physical.bed_mask |= 1 << s;
            }
            sim.physical.revision += 1;
            sim.next_energy(None);
            let lane = sim
                .integrator
                .lanes
                .iter()
                .find(|lane| lane.id == id)
                .unwrap();
            assert_eq!(lane.work, sim.skills.current_rates().work[id]);
            assert_eq!(lane.rate > 0., active);
        }
    }

    #[test]
    fn skipped_band_comparisons_are_exact_at_the_limits_and_thresholds() {
        let mut values: Vec<_> = (0..=96).map(|v| f64::from(v) / 4.).collect();
        for t in [0.].into_iter().chain(THRESHOLDS).chain([24.]) {
            for factor in [-2., -1., -0.5, 0., 0.5, 1., 2.] {
                let m = t + factor * EPS;
                values.extend([m.next_down(), m, m.next_up()]);
            }
        }
        for rate in [-4., -1., -0., 0., 1., 4.] {
            for &start in &values {
                let mut lane = Lane::new(0, rate, 0., start);
                lane.bound_band(start);
                for &end in &values {
                    if lane.same_band(end) {
                        assert!(
                            !changed_band(start, end),
                            "{start:?} to {end:?} at {rate:?}"
                        );
                    }
                }
            }
        }
    }

    #[test]
    fn skill_deadlines_match_an_exhaustive_scan_through_reassignment() {
        let plan = std::sync::Arc::new(fixture("342-smoke-aroma").unwrap());
        let mut sim = Simulation::new(plan.clone(), Detail::Score).unwrap();
        let op = plan.game.lookup("阿罗玛").unwrap();
        let s = slot(OUTPUT, 0);
        sim.physical.board.slots.fill(NONE);
        sim.physical.board.slots[s] = op;
        for entered in [0.125, 12.437123, 31.6] {
            sim.physical.entered[op] = entered;
            sim.physical.revision += 1;
            for local in [
                0.,
                0.125,
                1. - 2. * EPS,
                1. - EPS,
                1.,
                1. + EPS,
                1.5,
                4.7,
                10.,
                11.,
            ] {
                sim.physical.time = entered + local;
                let mut expected = f64::INFINITY;
                for &hour in plan.game.book().boundaries(op) {
                    boundary(hour + entered - sim.physical.time, &mut expected);
                }
                assert_eq!(sim.next_skill().to_bits(), expected.to_bits());
            }
        }
    }

    #[test]
    fn return_deadlines_follow_retiming_removal_and_edits_at_the_same_clock() {
        use crate::scheduler::task::Task;
        let plan = std::sync::Arc::new(fixture("21trade-3proviso").unwrap());
        let mut sim = Simulation::new(plan, Detail::Score).unwrap();
        let [a, b] = [sim.data.rules.primary[0], sim.data.rules.primary[1]];
        let [ka, kb] = [SLOTS + sim.data.group(a), SLOTS + sim.data.group(b)];
        assert_ne!(ka, kb);
        let mut first = Task::new(T::On, HOUR);
        first.plan.insert(CENTRAL, [a, CURRENT]);
        let mut second = Task::new(T::On, 2 * HOUR);
        second.plan.insert(CENTRAL, [a, b]);
        sim.queue = vec![first, second];
        sim.refresh_window();
        assert_eq!(sim.window.returns, [(ka, 2 * HOUR), (kb, 2 * HOUR)]);
        sim.queue[0].time = MINUTE;
        sim.queue[1].plan.set(0, CURRENT, WIDTH);
        sim.refresh_window();
        assert_eq!(sim.window.returns, [(ka, MINUTE), (kb, 2 * HOUR)]);
        sim.queue[1].plan.set(0, a, WIDTH);
        sim.refresh_window();
        sim.queue.pop();
        sim.refresh_window();
        assert_eq!(sim.window.returns, [(ka, MINUTE)]);
        sim.queue.clear();
        sim.refresh_window();
        assert!(sim.window.returns.is_empty());
    }

    #[test]
    fn planning_reads_rebuild_after_intermediate_room_changes() {
        let plan = std::sync::Arc::new(fixture("21trade-3proviso").unwrap());
        let mut sim = Simulation::new(plan, Detail::Score).unwrap();
        sim.observe_initial();
        sim.refresh_window();
        assert!(!sim.window.candidates_ready);
        sim.planning_wake();
        let id = sim.window.candidates[0].0;
        sim.data.claims_mut().busy.insert(id);
        sim.refresh_window();
        sim.planning_wake();
        assert!(!sim.window.candidates.iter().any(|&(op, _)| op == id));
    }

    #[test]
    fn cached_targets_match_all_quotients_at_epsilon_edges() {
        let plan = fixture("21trade-3proviso").unwrap();
        let spec = &plan.initial.workers[plan.initial.owners[0]];
        assert!(THRESHOLDS.windows(2).all(|x| x[0] < x[1]));
        for t in THRESHOLDS.into_iter().chain([0., 24.]) {
            for delta in [-2. * EPS, -EPS, -EPS / 2., 0., EPS / 2., EPS, 2. * EPS] {
                let center = t + delta;
                for mood in [center.next_down(), center, center.next_up()] {
                    for rate in [-4.7, -2., -1., -0.05, 0.05, 1., 2., 4.7] {
                        let mut lane = Lane::new(0, rate, 1.25, mood);
                        for step in [0., 1e-12, 1e-9, EPS, 2. * EPS, 0.5, 1., 4., 12.] {
                            let mood = mood + step * rate;
                            let mut reference = f64::INFINITY;
                            for threshold in THRESHOLDS.into_iter().chain([
                                if rate > 0. { 24. } else { 0. },
                                spec.shift_at(1.25),
                                spec.event_upper,
                                14.3,
                            ]) {
                                boundary((threshold - mood) / rate, &mut reference);
                            }
                            let mut best = (lane.target - mood) / rate;
                            if best <= EPS {
                                best = lane.advance_target(mood, spec, Some(14.3));
                            }
                            assert_eq!(
                                best.to_bits(),
                                reference.to_bits(),
                                "mood {mood}, rate {rate}, threshold {t}"
                            );
                        }
                    }
                }
            }
        }
    }
}
