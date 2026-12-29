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
                            let reason = error.message();
                            self.messages.add("mower-task-exception", reason.clone());
                            match error {
                                super::arrange::RoomError::EmptyFreePool(_) => {
                                    self.free_card_search(t, r)
                                }
                                super::arrange::RoomError::Confirmation(_) => {
                                    self.retain_arrangement(t, r, &reason)
                                }
                            }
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

    /// Simulated card-search clock from vendor/scheduler/mowerArrangementRetry.ts.
    /// Only the fixed calculator's unnamed non-dorm Free search uses these
    /// slots. Keep the logical deadline, ownership and every unfilled room.
    /// Named mismatches and failed previews always use evidence retention.
    fn free_card_search(&mut self, t: &mut Task, r: Room) {
        debug_assert!(!dorm(r) && t.plan.row(r).iter().any(|&id| matches!(id, FREE | CURRENT)));
        let original = t.time;
        t.retry_due.get_or_insert(original);
        t.retry_count = if t.retry_room == Some(r) {
            t.retry_count + 1
        } else {
            1
        };
        t.retry_room = Some(r);
        t.time = self.data.now + (t.retry_count.min(5) as i64) * MINUTE;
        self.update_task(t);
        task::sort(&mut self.queue);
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
    use crate::{engine::Detail, plan::tests::fixture};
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
            let mut task = Task::new(T::On, 0);
            task.plan.set(s, intent, WIDTH);
            task.released = sim.data.order.to_vec();
            let mut restoration = Arrangement::default();
            assert!(
                matches!(sim.arrange_room(CENTRAL, &mut task, false, 0, &mut restoration),
                Err(crate::engine::arrange::RoomError::EmptyFreePool(missing)) if missing == s)
            );
            assert_eq!(task.plan.get(s), intent);
            if intent == CURRENT {
                sim.physical.confirm(&sim.data, CENTRAL, &mut occupants);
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
    fn free_card_search_keeps_its_logical_due_time_and_releases_other_work() {
        let plan = Arc::new(fixture("drone-feedback").unwrap());
        let mut sim = Simulation::new(plan, Detail::Score).unwrap();
        let mut t = Task::new(T::On, -HOUR);
        t.plan.set(slot(CENTRAL, 4), FREE, WIDTH);
        t.started = true;
        t.backup_active = true;
        let other = Task::new(T::Fia, 0);
        sim.queue = vec![t.clone(), other.clone()];
        sim.data.now = SECOND;
        for pass in 1..=6 {
            sim.free_card_search(&mut t, CENTRAL);
            assert_eq!(t.retry_due, Some(-HOUR));
            assert_eq!(t.plan.get(slot(CENTRAL, 4)), FREE);
            assert!(t.started && t.backup_active && t.failure.is_none());
            assert_eq!(task::find(&sim.queue, |_| true).unwrap().id, other.id);
            assert_eq!(t.time, sim.data.now + pass.min(5) * MINUTE);
            sim.data.now = t.time;
        }
    }
}
