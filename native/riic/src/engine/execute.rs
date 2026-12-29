//! A shift owns the scheduler until a room boundary gives control back to
//! the physical clock. Confirmation removes only the room just completed.
use super::{Simulation, T, Task, planning::triggers, route};
use crate::{
    arrangement::Arrangement,
    model::*,
    scheduler::{metadata, ordinary, protection, shared, task, urgent},
};
use serde_json::{Value, json};

impl Simulation {
    fn enter_phase(&mut self, t: &mut Task, work: bool) -> Result<bool, String> {
        if t.backup_active {
            return Ok(false);
        }
        let phase = if work { "BEFORE_WORK" } else { "BEFORE_DORM" };
        let result = self.phase(phase, Some(t), Some(t.time - 1))?;
        if !result.changed {
            return Ok(false);
        }
        let first = self
            .queue
            .iter()
            .filter(|n| !n.kind.run() && !result.generated.contains(&n.id))
            .map(|n| n.time)
            .min()
            .unwrap_or(t.time);
        for (i, id) in result.generated.iter().rev().enumerate() {
            if let Some(n) = self.queue.iter_mut().find(|n| n.id == *id) {
                n.time = first - i as i64 - 1;
                for (r, row) in n.plan.rows() {
                    if !t.plan.has(r) {
                        continue;
                    }
                    if work {
                        for (name, &next) in t.plan.entry(r, 0).iter_mut().zip(row) {
                            if next != CURRENT {
                                *name = CURRENT
                            }
                        }
                    } else if dorm(r) {
                        t.plan.remove(r);
                    }
                }
            }
        }
        if work {
            t.plan.strip()
        }
        if t.plan.is_empty() {
            task::consume(&mut self.queue, t.id)
        } else {
            self.update_task(t)
        }
        Ok(true)
    }

    fn track_urgent(&mut self, t: &mut Task, positions: &[Position]) {
        urgent::record_support(&self.data, t, &mut self.queue, positions);
        urgent::record_recovery(&mut self.data, t, &self.queue);
        urgent::reconcile(&mut self.data);
    }

    pub(super) fn after_planning(&mut self, t: &Task) -> Result<(), String> {
        if task::find(&self.queue, |n| !n.kind.run()).is_some_and(|n| n.kind == T::On) {
            self.phase("AFTER_PLANNING", Some(t), None)?;
        }
        Ok(())
    }
    fn complete_group(&mut self, t: &mut Task, intent: &Arrangement) {
        let mut changes = shared::transitions(&self.data, intent);
        changes.extend(t.shifts.iter().map(|(&g, &v)| (g, v)));
        self.data.commit(&changes);
        self.progress();
        if t.exhaust_support
            && t.coordination
            && t.admission_plan.is_some()
            && !self.queue.iter().any(|n| urgent::matches(&self.data, n, t))
        {
            let origins = triggers(&self.data, t).unwrap_or_default();
            let plan = self.with_options(Some(t), |d, _, o| {
                ordinary::support_admission(d, &origins, o)
            });
            if let Some(plan) = plan.or_else(|| t.admission_plan.take()) {
                let mut off = Task::new(T::Off, t.time).with_plan(plan);
                off.coordination = true;
                off.requests = origins;
                urgent::inherit(&mut off, t);
                self.queue.push(off);
            }
        }
        if t.admission_plan.is_some() {
            t.admission_plan = None
        }
    }
    fn shifted(&mut self, t: &Task, positions: &[Position], registered: crate::arrangement::OpSet) {
        let mut off = Vec::new();
        let mut on = Vec::new();
        let d = &self.data;
        for &id in d.order.iter() {
            let spec = d.spec(id);
            if !registered.contains(id) || !spec.high() || spec.dorm() {
                continue;
            }
            let old = positions[id].slot();
            if old != NONE && !dorm(room(old)) && d.resting(id) {
                off.push(id)
            }
            if old != spec.home && d.pos(id) == spec.home {
                on.push(id)
            }
        }
        if t.kind == T::On {
            for &id in &on {
                let group = self.data.group(id);
                if group != 0 && dorm(room(positions[id].slot())) && self.data.spec(id).anchor() {
                    self.data.last_return.insert(group, self.data.now);
                }
            }
        }
        if !off.is_empty() {
            self.record
                .event(&self.physical, &self.plan, "shift-off", &off, Value::Null)
        }
        if !on.is_empty() {
            self.record.event(
                &self.physical,
                &self.plan,
                "shift-on",
                &on,
                if t.kind == T::Correction {
                    json!({"reason":"position-correction"})
                } else {
                    Value::Null
                },
            )
        }
    }
    fn idle_groups(&self, t: &mut Task) {
        if !t.idle_groups.is_empty()
            || !matches!(t.kind, T::Off | T::Exhaust | T::Correction | T::Reorder)
        {
            return;
        }
        let d = &self.data;
        let mut groups = indexmap::IndexMap::<Group, Vec<Op>>::new();
        for (s, n) in t.plan.cells() {
            if !dorm(room(s)) || !d.has(n) {
                continue;
            }
            let spec = d.spec(n);
            let g = d.group(n);
            if spec.high() && g != 0 && !spec.dorm() && !spec.workaholic && !d.resting(n) {
                groups.entry(g).or_default().push(n)
            }
        }
        groups.retain(|_, ids| ids.len() >= 2);
        if !groups.is_empty() {
            t.idle_groups = groups
        }
    }

    fn arrange_steps(
        &mut self,
        t: &mut Task,
        intent: &Arrangement,
        positions: &[Position],
    ) -> Result<bool, String> {
        if t.plan.is_empty() && !t.backup_active {
            task::consume(&mut self.queue, t.id);
            self.after_planning(t)?;
            return Ok(true);
        }
        if protection::protected(t) {
            t.backup_active = true
        }
        self.update_task(t);
        let mut get_time = t.backup_active
            || matches!(
                t.kind,
                T::Off | T::Correction | T::Reorder | T::Fill | T::Empty
            );
        if t.kind == T::Release {
            get_time = self.prepare_release(t)?;
            self.update_task(t)
        }
        let rooms = route::order(self, t);
        let mut before = [false; 2];
        let mut restoration = Arrangement::default();
        for r in rooms {
            let index = dorm(r) as usize;
            if !before[index] {
                before[index] = true;
                if self.enter_phase(t, index == 0)? {
                    return Ok(false);
                }
            }
            if !t.plan.has(r) {
                continue;
            }
            // Ideal run orders cannot interrupt a protected dorm move.
            if dorm(r)
                && !t.strict
                && t.recovery_restore.is_empty()
                && t.plan.rows().all(|(r, _)| dorm(r))
                && matches!(
                    t.kind,
                    T::Off | T::On | T::Reorder | T::Release | T::Fill | T::Empty
                )
                && let Some(deadline) = self
                    .queue
                    .iter()
                    .filter(|n| {
                        n.kind == T::Support
                            && n.failure.is_none()
                            && (t.time <= self.data.now || t.time <= n.time)
                            && n.time <= self.data.now + 150 * SECOND
                    })
                    .map(|n| n.time)
                    .min()
            {
                t.time = self.data.now.max(deadline) + SECOND;
                self.update_task(t);
                task::sort(&mut self.queue);
                return Ok(false);
            }
            t.started = true;
            let mut attempt = usize::from(t.retry_room == Some(r));
            loop {
                self.update_task(t);
                match self.arrange_room(r, t, get_time, attempt, &mut restoration) {
                    Ok(()) => break,
                    Err(error) => {
                        let retained =
                            !matches!(t.kind, T::RunOrder | T::Fia | T::Upgrade | T::Support)
                                && self.queue.iter().any(|n| n.id == t.id);
                        let urgent = retained
                            && t.recovery_restore.is_empty()
                            && self.queue.iter().any(|n| {
                                n.id != t.id
                                    && n.failure.is_none()
                                    && matches!(n.kind, T::Fia | T::Support | T::Upgrade)
                                    && n.time <= self.data.now + MINUTE
                            });
                        if retained && (attempt >= 3 || urgent) {
                            self.messages.add("mower-task-exception", error.message());
                            self.retain_arrangement(t, r, &error);
                            self.runtime.flags.skip();
                            self.runtime.detail_room = None;
                            return Ok(false);
                        }
                        if attempt >= 3 {
                            return Err(error.message());
                        }
                        attempt += 1;
                        self.update_task(t);
                        self.track_urgent(t, positions);
                        if !self.plan.theoretical {
                            self.delay(SECOND / 2)?
                        }
                        self.runtime.detail_room = None;
                    }
                }
            }
            if t.retry_room == Some(r) {
                t.retry_room = None;
                t.retry_count = 0;
            }
            t.plan.remove(r);
            if !t.recovery_restore.is_empty() {
                t.recovery_restore.retain(|&other| other != r)
            }
            self.track_urgent(t, positions);
            self.update_task(t);
            if !self.plan.theoretical {
                self.delay(SECOND / 2)?
            }
            self.runtime.detail_room = None;
        }
        if t.kind == T::Fia {
            if restoration.is_empty() {
                self.queue_fia_return(t)
            } else {
                let time = task::find(&self.queue, |n| !n.kind.run()).map_or(t.time, |n| n.time);
                let mut restore = Task::new(T::Fia, time).with_plan(restoration);
                restore.fia_target = t.fia_target;
                restore.fia_return = t.fia_return;
                restore.fia_confirmed = t.fia_confirmed;
                restore.fia_restore = true;
                self.queue.push(restore);
                self.runtime.flags.skip();
            }
        }
        t.backup_active = false;
        self.update_task(t);
        self.complete_group(t, intent);
        if get_time {
            let result = self.phase("BEFORE_PLANNING", Some(t), None)?;
            if !result.changed {
                metadata::plan(&mut self.data, &mut self.queue)?
            } else if !result.generated.is_empty() {
                let old = self.queue.len();
                self.read_moods();
                self.corrections(true, Some(t.id), false);
                if let Some(anchor) = self
                    .queue
                    .iter()
                    .filter(|n| result.generated.contains(&n.id))
                    .map(|n| n.time)
                    .min()
                {
                    for (index, n) in self
                        .queue
                        .iter_mut()
                        .skip(old)
                        .filter(|n| n.kind == T::Correction)
                        .enumerate()
                    {
                        n.time = anchor - index as i64 - 1
                    }
                }
            }
        }
        task::consume(&mut self.queue, t.id);
        self.after_planning(t)?;
        Ok(true)
    }

    /// Returns whether the planner should skip the rest of this pass.
    pub(super) fn execute(&mut self, t: &mut Task) -> Result<bool, String> {
        let intent = t.plan.clone();
        let positions = self.data.positions.clone();
        let registered = self.data.registered;
        let mut changes = shared::transitions(&self.data, &intent);
        changes.extend(t.shifts.iter().map(|(&g, &v)| (g, v)));
        self.data.pending = changes.clone();
        self.idle_groups(t);
        let success = self.arrange_steps(t, &intent, &positions)?;
        self.track_urgent(t, &positions);
        self.data.pending.clear();
        let mut skip = !success || t.kind == T::Reorder;
        if success
            && (t.kind == T::Reorder
                || t.exhaust_support && t.coordination
                || t.kind == T::Correction && t.metadata == "副表内存收敛")
        {
            let wake = Task::new(T::Empty, self.data.now);
            if !ordinary::has_wake(&self.queue, &wake, Some(t.id)) {
                self.queue.push(wake)
            }
            skip = true
        }
        if success {
            self.data.commit(&changes);
            self.track_urgent(t, &positions);
            // Only a timed room return can interrupt the sibling's
            // execution. Atomic theoretical departures always replan.
            if !self.plan.theoretical && t.kind == T::Off && t.coordination {
                ordinary::confirm_cover_moves(&self.data, &mut self.queue, &intent, &positions);
            }
            self.shifted(t, &positions, registered)
        }
        Ok(skip)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{
        Engine,
        engine::{Detail, arrange::RoomError},
        plan::tests::fixture,
    };
    use std::sync::Arc;

    #[test]
    fn vacant_current_rechecks_the_returned_occupant_after_an_empty_card_search() {
        let plan = Arc::new(fixture("drone-feedback").unwrap());
        for intent in [CURRENT, FREE] {
            let mut sim = Simulation::new(plan.clone(), Detail::Score).unwrap();
            let mut occupants = sim.physical.occupants(CENTRAL, WIDTH).to_vec();
            let s = slot(CENTRAL, 4);
            sim.physical
                .confirm(&sim.data, CENTRAL, &mut occupants[..4]);
            sim.observe(CENTRAL, None, Default::default());
            let mut task = Task::new(T::On, -HOUR);
            task.plan.set(s, intent, WIDTH);
            task.released = sim.data.order.to_vec();
            let mut restoration = Arrangement::default();
            let err = sim
                .arrange_room(CENTRAL, &mut task, false, 0, &mut restoration)
                .unwrap_err();
            assert!(matches!(err, RoomError::EmptyFreePool(missing) if missing == s));
            assert_eq!(task.plan.get(s), intent);
            task.started = true;
            task.backup_active = true;
            let other = Task::new(T::Fia, 0);
            sim.queue = vec![task.clone(), other.clone()];
            sim.retain_arrangement(&mut task, CENTRAL, &err);
            for _ in 0..3 {
                sim.data.now += HOUR;
                sim.physical.time = hours(sim.data.now);
                sim.observe(CENTRAL, None, Default::default());
                assert!(!sim.resume_failures());
                assert_eq!(task::find(&sim.queue, |_| true).unwrap().id, other.id);
                assert_eq!(sim.queue[0].retry_due, Some(-HOUR));
                assert_eq!(sim.queue[0].time, -HOUR);
                assert_eq!(sim.queue[0].retry_count, 1);
            }
            sim.physical.confirm(&sim.data, CENTRAL, &mut occupants);
            sim.observe(CENTRAL, None, Default::default());
            assert_eq!(sim.resume_failures(), intent == CURRENT);
            if intent == CURRENT {
                let mut task = sim.queue[0].clone();
                let revision = sim.physical.revision;
                assert!(
                    sim.arrange_room(CENTRAL, &mut task, false, 1, &mut restoration)
                        .is_ok()
                );
                assert_eq!(task.plan.get(s), occupants[4]);
                assert_eq!(sim.physical.revision, revision);
            }
        }
    }

    #[test]
    fn a_working_room_move_can_wait_for_an_idle_card_without_blocking_returns() {
        // Moving 芬 leaves an unnamed position. Ordinary replacements
        // become eligible only after the independent roster has rotated.
        let plan = Engine::load_game_data(&[]).unwrap().compile(
            json!({"plan1":{
                "room_3_3":{"name":"发电站","plans":[]},
                "central":{"plans":[{"agent":"芬","replacement":["香草"]},{"agent":"克洛丝","replacement":["米格鲁"]}]},
                "meeting":{"plans":[{"agent":"夜刀","replacement":["翎羽"]}]},
                "dormitory_1":{"plans":[{"agent":"Free"},{"agent":"Free"},{"agent":"Free"}]}
            }, "backup_plans":[{"name":"换位","trigger":"op_data.operators['芬'].is_working()","task":{"central":["Current","芬"]}}]}),
            json!({"operatorMode":"maximum","warmupDays":0,"sampleDays":1,
                "expectationMode":true,"weightMode":"custom","inventorySource":"manual"})
        ).unwrap();
        let mut sim = Simulation::new(plan, Detail::Score).unwrap();
        sim.run().unwrap();
        let result = sim.recorded().unwrap().metadata;
        assert!(
            result["diagnostics"]
                .as_array()
                .unwrap()
                .iter()
                .any(|d| d["message"].as_str().unwrap().contains("Free selection"))
        );
        assert!(sim.queue.iter().all(|t| t.retry_room.is_none()));
        assert_eq!(result["shifts"], 11);
    }
}
