//! Event-driven dispatch of the Mower Alpha income scheduler. Deadlines use
//! integral microseconds. Production and morale never borrow that tolerance.
use super::{Simulation, T, Task, planning::triggers, preflight::members, runtime::Flags};
use crate::{
    arrangement::Arrangement,
    model::*,
    scheduler::{
        coordination, correction, dorm as beds, exhaust, ordinary, preview::Preview, recovery,
        requests, retained, task, urgent, working,
    },
};
use indexmap::IndexMap;

impl Simulation {
    fn sync_checks(&mut self) {
        if working::sync(&self.data, &mut self.queue, &self.production.products) {
            self.runtime.return_at = None
        }
    }
    fn near(&self, minutes: i64) -> bool {
        task::find(&self.queue, |t| {
            !t.kind.run() && t.time < self.data.now + minutes * MINUTE
        })
        .is_some()
    }
    pub(super) fn cleanup_pending(&mut self, executing: bool) {
        urgent::reconcile(&mut self.data);
        if !executing {
            self.progress()
        }
        let d = &self.data;
        let completed = |t: &Task| {
            if executing && self.runtime.active == Some(t.id) {
                return false;
            }
            if t.coordination {
                if t.started
                    || t.backup_active
                    || t.locked
                    || t.explicit != 0
                    || t.request.is_some()
                    || !t.recovery_restore.is_empty()
                    || t.exhaust_support
                {
                    return false;
                }
                let remaining = retained::remaining(d, t);
                return !t.completed.is_empty() && remaining.is_empty()
                    || coordination::fulfilled(d, &remaining, true);
            }
            t.kind == T::Exhaust
                && coordination::fulfilled(
                    d,
                    &t.metadata
                        .split(',')
                        .filter_map(|n| d.game().resolve(n))
                        .collect::<Vec<_>>(),
                    false,
                )
        };
        let mut remove = Vec::new();
        for t in self.owners() {
            if completed(t) {
                remove.push(t.id)
            }
        }
        for id in remove {
            self.consume_pending(id)
        }
        let d = &self.data;
        let mut stale = Vec::new();
        for t in &self.queue {
            if (!executing || self.runtime.active != Some(t.id))
                && t.exhaust_support
                && !t.coordination
                && !t.requests.is_empty()
                && !self.queue.iter().any(|r| urgent::matches(d, r, t))
            {
                stale.push(t.id)
            }
        }
        for id in stale {
            task::consume(&mut self.queue, id)
        }
        if self.resume_failures() && !executing {
            self.runtime.return_at = None
        }
    }
    fn enter_run(&mut self) -> Result<bool, String> {
        if self.runtime.read_initial {
            self.sync_checks()
        }
        self.cleanup_pending(false);
        let now = self.data.now;
        if self.runtime.return_at.is_none()
            && self
                .window
                .planning
                .as_ref()
                .is_some_and(|w| w.deadline <= now)
        {
            let wake = self.window.planning.take().unwrap();
            self.runtime.planning_refresh.extend(wake.names);
            if !self
                .queue
                .iter()
                .any(|t| t.kind == T::Empty && t.plan.is_empty() && t.time <= now)
            {
                self.queue.push(Task::new(T::Empty, now))
            }
            task::sort(&mut self.queue);
        }
        let observed =
            self.runtime.return_at.is_some() && self.observation_wake()?.is_some_and(|t| t <= now);
        if (self.runtime.return_at.is_none() || observed)
            && self
                .window
                .condition
                .is_some_and(|deadline| deadline <= now)
        {
            self.window.condition = None;
            if observed {
                self.runtime.return_at = None
            }
            self.phase("END", None, None)?;
        }
        if self.next_preview_observation().is_some_and(|t| t <= now) {
            self.observe_preview()
        }
        if self.resume_preview() {
            self.runtime.return_at = None;
            task::sort(&mut self.queue)
        }
        if !self.runtime.read_initial {
            self.observe_initial()
        }
        if self.resume_failures() {
            self.runtime.return_at = None
        }
        if !self.runtime.waiting.is_empty() || self.queue.iter().any(|n| n.retains()) {
            let parked = self.parked();
            let owners = self
                .queue
                .iter()
                .filter(|t| t.retains())
                .chain(&parked)
                .cloned()
                .collect::<Vec<_>>();
            for t in &owners {
                if correction::return_recovery(&self.data, &mut self.queue, t, &parked).is_some() {
                    self.runtime.return_at = None
                }
            }
        }
        if let Some((wake, finish)) = self.runtime.return_at {
            if wake > now {
                return Ok(false);
            }
            if finish {
                self.runtime.flags.notification = true;
                task::fallback(&mut self.queue, now, false);
            }
            self.runtime.return_at = None;
            task::sort(&mut self.queue);
            if task::find(&self.queue, |_| true).is_none_or(|t| t.time > now) {
                return Ok(false);
            }
        }
        self.runtime.flags = Flags::default();
        self.runtime.error = false;
        if !self.plan.theoretical {
            self.prepare_run_entry()
        }
        Ok(true)
    }
    fn ready_task(&mut self) -> Result<Option<Task>, String> {
        let now = self.data.now;
        if self.runtime.initial_pending
            && !self.owners().any(|t| {
                t.backup_active
                    || matches!(t.kind, T::On | T::Off | T::Correction)
                        && !t.plan.is_empty()
                        && t.time <= now
            })
        {
            let flags = self.runtime.flags;
            if let Some(id) = self.corrections(true, None, false)
                && let Some(t) = self.queue.iter_mut().find(|t| t.id == id)
            {
                t.initial = true
            }
            self.runtime.flags = flags;
            self.runtime.initial_pending = false;
        }
        let mut parked = self.parked();
        requests::sync(
            &self.data,
            &mut self.queue,
            &mut self.runtime.issued,
            &mut parked,
            urgent::blocked,
        )?;
        if parked.len() != self.runtime.waiting.len() {
            self.runtime
                .waiting
                .retain(|w| parked.iter().any(|p| p.id == w.task.id));
            self.refresh_waiting_names();
        }
        self.sync_checks();
        self.sync_forecast();
        let blocked = super::planning::Blocked::default();
        let planned = beds::fill_empty(
            &mut self.data,
            &mut self.queue,
            false,
            &parked,
            Some(&|names| blocked.capture(names)),
        );
        blocked.apply(self);
        planned?;
        task::schedule(&self.data, &mut self.queue);
        let restore = self
            .plan
            .theoretical
            .then(|| task::find(&self.queue, |n| n.fia_restore && n.time <= now))
            .flatten();
        Ok(restore
            .or_else(|| task::find(&self.queue, |_| true))
            .filter(|t| t.time <= now)
            .cloned())
    }

    fn wait_exhaust(&mut self, t: &mut Task, names: &[Op], reason: &str) {
        let d = &self.data;
        let dependencies = coordination::dependencies(d, names);
        let mut rooms = Vec::new();
        for r in dependencies
            .ids()
            .filter(|&n| d.has(n))
            .flat_map(|id| [room(d.spec(id).home), room(d.pos(id))])
            .chain(d.beds.iter().map(|b| room(b.position)))
        {
            if r != NONE && !rooms.contains(&r) {
                rooms.push(r)
            }
        }
        t.dependency_wait = true;
        self.retain(t, reason, rooms, Vec::new(), false);
    }
    fn dispatch_exhaust(&mut self, t: &mut Task) -> Result<Option<bool>, String> {
        let origins = triggers(&self.data, t).unwrap_or_default();
        let members = members(&self.data, &origins);
        if ordinary::pending_departure(&self.data, &self.pending_recovery(), &members, &origins) {
            task::consume(&mut self.queue, t.id);
            return Ok(None);
        }
        if self.queue.iter().any(|n| {
            n.id != t.id && n.exhaust_support && n.requests.iter().any(|id| members.contains(id))
        }) {
            self.wait_exhaust(t, &members, "等待已排定的替班交接");
            return Ok(None);
        }
        let mut plan = Arrangement::default();
        self.with_options(Some(t), |d, _, o| {
            ordinary::get_resting_plan(d, &members, &mut Vec::new(), &mut plan, o);
        });
        let skip = plan.is_empty();
        if !skip {
            let reorder = self.with_options(Some(t), |d, _, o| ordinary::reorder(d, &plan, o));
            for (r, row) in reorder.0 {
                plan.insert(r, row)
            }
            let mut departure = Task::new(T::Off, self.data.now).with_plan(plan);
            urgent::inherit(&mut departure, t);
            departure.request = t.request;
            departure.coordination = t.coordination;
            departure.requests = origins;
            departure.dorm_proposal = task::DormProposal::capture(&self.data, &departure, &members);
            self.queue.push(departure);
            task::consume(&mut self.queue, t.id);
        } else if let Some(plan) = self
            .with_options(Some(t), |d, _, o| exhaust::support(d, &members, o))
            .filter(|a| !a.is_empty())
        {
            let mut support = Task::new(T::Correction, self.data.now).with_plan(plan);
            support.exhaust_support = true;
            support.request = t.request;
            support.coordination = t.coordination;
            support.requests = origins;
            self.queue.push(support);
            self.wait_exhaust(t, &members, "等待替班交接完成");
        } else {
            self.with_options(Some(t), |_, _, o| {
                if let Some(blocked) = o.on_blocked {
                    blocked(&members)
                }
            });
            self.wait_exhaust(t, &members, "替班或床位依赖尚未释放");
        }
        self.after_planning(t)?;
        Ok(Some(skip))
    }
    fn dispatch(&mut self, t: &mut Task) -> Result<Option<(bool, bool)>, Preview> {
        let Some(noop) = self.prepare_task(t)? else {
            return Ok(None);
        };
        #[cfg(feature = "trace")]
        self.trace_task(t);
        if self.runtime.recent.len() == 5 {
            self.runtime.recent.pop_front();
        }
        self.runtime
            .recent
            .push_back((self.data.now, t.kind, t.plan.clone(), t.metadata.clone()));
        let skip = if t.kind.run() && !self.plan.theoretical {
            self.dispatch_order(t)?;
            false
        } else if t.kind == T::Fia && t.plan.is_empty() {
            self.charge_task(t);
            false
        } else if t.kind == T::Exhaust && t.plan.is_empty() {
            let Some(skip) = self.dispatch_exhaust(t)? else {
                return Ok(None);
            };
            skip
        } else {
            let skip = self.execute(t).map_err(|s| {
                if t.kind == T::Release && s.starts_with("组员尚未") {
                    Preview::Resource(s, vec![])
                } else {
                    Preview::Invalid(s)
                }
            })?;
            // A retained room cannot end this dispatch pass while another
            // task is ready. Only the actual selection attempts cost time.
            if t.failure.is_some() {
                return Ok(None);
            }
            skip
        };
        Ok(Some((skip, noop)))
    }

    fn reject(&mut self, t: &mut Task, error: Preview) -> Result<(), String> {
        if let Preview::Invalid(reason) = error {
            return Err(reason);
        }
        t.backup_active = false;
        self.data.pending.clear();
        if let Preview::Departure(blocked) = &error
            && self.park_departure(t, blocked)
        {
            return Ok(());
        }
        self.messages.add("mower-task-exception", error.reason());
        self.runtime.flags.skip();
        let mut rooms = Vec::new();
        let mut names = Vec::new();
        match &error {
            Preview::Retention {
                names: who,
                rooms: where_,
                ..
            } => {
                t.retention_wait = Some(who.clone());
                rooms = where_.clone()
            }
            Preview::Resource(_, who) => names = who.clone(),
            _ => (),
        }
        self.retain(t, error.reason(), rooms, names, error.resource());
        if error.resource() {
            let parked = self.parked();
            correction::return_recovery(&self.data, &mut self.queue, t, &parked);
        }
        Ok(())
    }

    fn plan_roster(&mut self) -> Result<(), String> {
        if !self.runtime.planning_refresh.is_empty() {
            let mut rooms = IndexMap::<Room, u8>::new();
            for id in std::mem::take(&mut self.runtime.planning_refresh).ids() {
                let s = self.data.pos(id);
                if s != NONE {
                    *rooms.entry(room(s)).or_default() |= 1 << (s % WIDTH)
                }
            }
            for (r, indexes) in rooms {
                self.read_room(r, indexes)
            }
        }
        self.read_moods();
        if self.corrections(false, None, true).is_some() {
            self.runtime.flags.skip();
            return Ok(());
        }
        self.plan_orders()?;
        self.plan_special();
        self.with_options(None, ordinary::plan_with)?;
        let parked = self.parked();
        beds::fill_empty(&mut self.data, &mut self.queue, true, &parked, None)?;
        if self.data.rules.free_room || !self.near(5) {
            let extra = beds::waiting_reservations(&self.data, &parked);
            beds::plan_fill(&mut self.data, &mut self.queue, false, extra);
        }
        if !ordinary::near(&self.data, &self.queue) {
            self.read_moods();
            if self.corrections(false, None, false).is_none() {
                self.phase("END", None, None)?;
            }
        }
        Ok(())
    }
    fn plan_after(&mut self, skip: bool) -> Result<(), String> {
        self.return_to_main()?;
        if skip || self.near(1) {
            self.runtime.flags.skip()
        }
        if !self.runtime.flags.planned {
            self.plan_roster()?;
            self.runtime.flags.planned = true;
        }
        self.todo()?;
        self.notifications()?;
        self.resume_failures();
        self.sync_checks();
        self.resume_preview();
        Ok(())
    }
    fn next_decision(&mut self) -> Result<i64, String> {
        let mut next = self.next_run_recovery();
        if self.plan.conditions.uses_current_mood() {
            next = next.min(self.data.now + SECOND)
        }
        if let Some(wake) = self.observation_wake()? {
            next = next.min(wake)
        }
        let energy = self.next_energy(None);
        if energy.is_finite() {
            next = next.min(self.data.now.saturating_add(us(energy).max(1)))
        }
        Ok(next)
    }
    fn finish_run(&mut self, skip: bool, noop: bool) -> Result<(), String> {
        if self.runtime.error {
            self.prepare_run_entry()
        }
        let now = self.data.now;
        let due = |t: &Task| t.failure.is_none() && t.time <= now;
        let mut tasks = self
            .queue
            .iter()
            .filter(|t| due(t) && !t.kind.run())
            .peekable();
        if noop
            && tasks.peek().is_some()
            && tasks.all(|t| {
                matches!(
                    t.kind,
                    T::On | T::Off | T::Exhaust | T::Correction | T::Reorder | T::Fill | T::Empty
                )
            })
        {
            self.runtime.return_at = Some((self.next_decision()?, false))
        } else if !self.runtime.flags.notification && !skip && !self.near(1) {
            self.runtime.return_at = Some((now + SECOND, true))
        } else {
            self.runtime.flags.notification = true;
            task::fallback(&mut self.queue, now, false);
            if self.queue.iter().any(due) {
                self.runtime.return_at = Some((now + 1, false))
            }
        }
        Ok(())
    }

    fn settle(&mut self) -> Result<(), String> {
        self.sync_clock();
        if !self.enter_run()? {
            return self.after_settlement();
        }
        for pass in 0..=256 {
            if pass == 256 {
                let game = &self.plan.game;
                let queue: Vec<_> = self.queue.iter().take(4)
                    .map(|t| serde_json::json!({"type":t.kind.key(),"plan":t.plan.describe(game),"time":hours(t.time)})).collect();
                let trace: Vec<_> = self.runtime.recent.iter()
                    .map(|(now,kind,plan,metadata)| serde_json::json!({"timeMicros":now,"type":kind.key(),"plan":plan.describe(game),"metadata":metadata})).collect();
                let detail = serde_json::json!({"queue":queue,"trace":trace});
                return Err(format!("Mower source task chain did not converge {detail}"));
            }
            let Some(selected) = self.ready_task()? else {
                // A working-cover read can release a parked return without
                // entering the planning phase. Dispatch it at this same time.
                if self.resume_preview() {
                    task::sort(&mut self.queue);
                    continue;
                }
                break;
            };
            self.data.correct_dorm();
            self.phase("BEGINNING", Some(&selected), None)?;
            let active = recovery::limit_return(&mut self.data, &mut self.queue, selected.id)
                .unwrap_or(selected.id);
            let now = self.data.now;
            let Some(mut t) = self
                .queue
                .iter()
                .find(|n| n.id == active && n.time <= now)
                .cloned()
            else {
                if !self
                    .queue
                    .iter()
                    .any(|t| t.failure.is_none() && t.time <= now)
                {
                    self.runtime.flags.skip();
                    break;
                }
                self.runtime.flags = Flags::default();
                continue;
            };
            self.runtime.active = Some(t.id);
            let outcome = self.dispatch(&mut t);
            self.runtime.active = None;
            let (skip, noop) = match outcome {
                Ok(Some(done)) => done,
                Ok(None) => continue,
                Err(error) => {
                    self.reject(&mut t, error)?;
                    continue;
                }
            };
            self.plan_after(skip)?;
            if self.plan.theoretical {
                self.runtime.flags = Flags::default()
            } else {
                self.finish_run(skip, noop)?;
                break;
            }
        }
        task::sort(&mut self.queue);
        self.runtime.last_wake = Some(self.data.now);
        self.after_settlement()
    }
    fn next_action(&mut self) -> Result<i64, String> {
        if self.runtime.read_initial {
            self.sync_checks()
        }
        if self.resume_preview() {
            self.runtime.return_at = None
        }
        if self.resume_failures() {
            self.runtime.return_at = None
        }
        task::sort(&mut self.queue);
        let mut next = if let Some((when, _)) = self.runtime.return_at {
            when
        } else {
            let planned = self.planning_wake().unwrap_or(i64::MAX);
            let queued = task::find(&self.queue, |_| true).map_or(i64::MAX, |t| t.time);
            queued
                .min(planned)
                .min(self.window.condition.unwrap_or(i64::MAX))
        };
        if let Some(wake) = self.observation_wake()? {
            self.window.condition = Some(wake.min(self.window.condition.unwrap_or(i64::MAX)));
            next = next.min(wake)
        }
        Ok(next.min(self.next_preview_observation().unwrap_or(i64::MAX)))
    }
    fn simulate_until_end(&mut self) -> Result<(), String> {
        self.settle()?;
        let mut prepared = None;
        while self.physical.time < self.total {
            let mut action = if self.integrator.saved.is_some() {
                self.action_hours(i64::MAX)
            } else if let Some(deadline) = prepared.take() {
                self.action_hours(deadline)
            } else {
                let deadline = self.next_action()?;
                self.action_hours(deadline)
            };
            prepared = None;
            if action <= 0. {
                let before = self.data.now;
                self.settle()?;
                // Room I/O can advance the clock and release a previously
                // blocked task whose original deadline is already due.
                if self.data.now > before {
                    continue;
                }
                let deadline = self.next_action()?;
                action = self.action_hours(deadline);
                if action <= 0. {
                    return Err(format!(
                        "同刻调度未能稳定，结果未完成 (t={}, steps={})",
                        self.physical.time, self.steps
                    ));
                }
            }
            self.step(action)?;
            if self.physical.time >= self.total {
                break;
            }
            let deadline = self.next_action()?;
            if deadline <= self.data.now {
                self.settle()?
            } else {
                prepared = Some(deadline)
            }
        }
        Ok(())
    }
    /// Simulate the full horizon, including a possible final partial room
    /// operation. Its committed arrangement contributes until the horizon.
    pub fn run(&mut self) -> Result<(), String> {
        match self.simulate_until_end() {
            Err(e) if e == "end of sample" && self.physical.time >= self.total => (),
            result => result?,
        }
        self.finalize()
    }
    #[cfg(feature = "trace")]
    fn trace_task(&self, t: &Task) {
        eprintln!(
            "{}",
            serde_json::json!({"step":self.steps,"timeMicros":self.data.now,"type":t.kind.key(),"plan":t.plan.describe(&self.plan.game),"metadata":t.metadata,"active":self.data.selection.plans.to_string()})
        );
    }
}

#[cfg(test)]
mod tests;
