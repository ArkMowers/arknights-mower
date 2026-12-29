//! Validate a prospective assignment and isolate recovery-dependent work.
//! The queue and fallback rooms have a single rollback point. Observations
//! taken while rechecking a return survive a rejected proposal.
use super::{Simulation, T, Task, observe::Read, planning::triggers};
use crate::{
    arrangement::{Arrangement, OpSet},
    conditions::Selection,
    model::*,
    scheduler::{
        coordination, correction, data::Data, dorm as beds, exhaust, ordinary, preview::Preview,
        recovery, shared, shift, task, urgent, working,
    },
};
use indexmap::IndexMap;

pub(super) fn members(d: &Data, triggers: &[Op]) -> Vec<Op> {
    let mut seen = OpSet::default();
    let mut result = Vec::new();
    for &id in triggers {
        if !d.has(id) {
            continue;
        }
        let g = d.group(id);
        let ids = if g != 0 {
            d.rules.members[g].as_slice()
        } else {
            std::slice::from_ref(&id)
        };
        for &n in ids {
            if seen.insert(n) {
                result.push(n)
            }
        }
    }
    result
}
fn mutable(t: &Task) -> bool {
    !t.started && !t.backup_active && !t.locked
}
fn returns(t: &Task) -> bool {
    matches!(t.kind, T::On | T::Correction | T::Reorder)
}
fn normalize(d: &Data, t: &mut Task) -> Result<(), Preview> {
    let details = &**t;
    let changes = details.shifts.clone();
    let explicit = details.explicit;
    if !shared::normalize(d, &mut t.plan, &changes, explicit) {
        return Err(Preview::Resource(
            "绑组共享替班冲突，保留原任务并等待岗位释放".into(),
            vec![],
        ));
    }
    Ok(())
}
fn selection(d: &Data, t: &Task) -> Selection {
    Selection {
        plans: t.conditions.unwrap_or(d.selection.plans),
        groups: t.backup_group.unwrap_or(d.selection.groups),
    }
}

impl Simulation {
    pub(super) fn parked(&self) -> Vec<Task> {
        self.runtime
            .waiting
            .iter()
            .map(|w| w.task.clone())
            .collect()
    }
    fn read_missing(&mut self, t: &mut Task) {
        if !mutable(t) || !returns(t) {
            return;
        }
        let d = &self.data;
        let requested: OpSet = t
            .plan
            .cells()
            .filter_map(|(s, id)| {
                (!dorm(room(s)) && d.has(id) && d.spec(id).home == s).then_some(id)
            })
            .collect();
        let groups: Vec<_> = requested
            .ids()
            .map(|n| d.group(n))
            .filter(|&g| g != 0)
            .collect();
        let mut rooms = IndexMap::<Room, u8>::new();
        for &n in d.order.iter() {
            if !d.resting(n) || !requested.contains(n) && !groups.contains(&d.group(n)) {
                continue;
            }
            let o = d.obs(n);
            if o.stamp.is_some()
                && !o.prediction
                && d.bed_index(n).is_none_or(|i| d.beds[i].time.is_some())
            {
                continue;
            }
            let s = d.pos(n);
            *rooms.entry(room(s)).or_default() |= 1 << (s % WIDTH)
        }
        for (r, indexes) in rooms {
            self.observe(
                r,
                Some(t),
                Read {
                    indexes,
                    ..Read::default()
                },
            );
        }
    }
    fn confirm_group(
        &mut self,
        t: &mut Task,
        effective: Option<&Data>,
    ) -> Result<Option<i64>, Preview> {
        let d = &self.data;
        let mut changes = shared::transitions(d, &t.plan);
        changes.extend(t.shifts.iter().map(|(&g, &v)| (g, v)));
        let mut relevant = Vec::new();
        let mut rooms = IndexMap::<Room, u8>::new();
        for (&g, &resting) in &changes {
            if resting || !d.group_resting(g) {
                continue;
            }
            if !t.started && coordination::held(effective.unwrap_or(d), g) {
                return Err(Preview::Blocked(
                    "副表要求整组强制下班，等待副表退出".into(),
                ));
            }
            if coordination::forced_work(d, g)
                || d.rules.members[g].iter().any(|&n| {
                    let s = d.spec(n).home;
                    s != NONE && !dorm(room(s)) && t.plan.get(s) == n && t.explicit & (1 << s) != 0
                })
            {
                continue;
            }
            let workers = recovery::worker_ids(d, g);
            let gap = !d.plan.excluded_gaps[g]
                && (d.plan.advanced.group_rest_in_full_on_mood_gap
                    || d.full_members.get(&g).is_some_and(|v| !v.is_empty()));
            if !gap && !workers.clone().any(|n| d.spec(n).rest_full) {
                continue;
            }
            relevant.push(g);
            for n in workers {
                if d.resting(n) && !recovery::mood_complete(d, n) {
                    let s = d.pos(n);
                    *rooms.entry(room(s)).or_default() |= 1 << (s % WIDTH)
                }
            }
        }
        for (r, indexes) in rooms {
            self.data.invalidate_dorm(r);
            self.observe(
                r,
                Some(t),
                Read {
                    indexes,
                    ..Read::default()
                },
            );
        }
        let d = &mut self.data;
        let mut deadline = d.now;
        for g in relevant {
            let recovery = recovery::deadline(d, g);
            for n in recovery.required {
                if t.exhaust_support && !d.spec(n).rest_full || recovery::ready(d, n) {
                    continue;
                }
                if let Some(due) =
                    recovery::observed(d, n).filter(|&time| d.resting(n) && time > d.now)
                {
                    deadline = deadline.max(due.min(recovery.time.unwrap_or(due)))
                } else if !d.spec(n).rest_full
                    && let Some(end) = recovery.time.filter(|&time| time > d.now)
                {
                    deadline = deadline.max(end);
                } else {
                    return Err(Preview::Resource(
                        format!(
                            "组员尚未确认回满心情，保留回班任务并等待有效恢复观察：{}",
                            d.game().name(n)
                        ),
                        vec![],
                    ));
                }
            }
        }
        Ok((deadline > d.now).then_some(deadline))
    }
    fn stage(
        &mut self,
        t: &mut Task,
        original: &Task,
        pending: &[Task],
    ) -> Result<Option<bool>, Preview> {
        let d = &mut self.data;
        d.commit(&Default::default());
        let shifts = shared::transitions(d, &t.plan);
        if mutable(t) {
            t.shifts = shifts
        } else {
            t.shifts.extend(shifts);
            normalize(d, t)?
        }
        self.with_options(Some(&t.clone()), |d, q, o| shift::prepare(d, t, q, o))?;
        if t.time > self.data.now {
            task::sort(&mut self.queue);
            return Ok(None);
        }
        let preview = t
            .conditions
            .map(|_| self.data.swap(selection(&self.data, t)))
            .transpose()?;
        let effective = preview.as_ref().unwrap_or(&self.data);
        if !t.started {
            let mut shifts = shared::transitions(effective, &t.plan);
            shifts.extend(t.shifts.iter().map(|(&g, &v)| (g, v)));
            if shifts
                .iter()
                .any(|(&g, &resting)| resting && coordination::forced_work(effective, g))
            {
                return Err(Preview::Blocked(
                    "副表要求整组强制上班，等待副表退出".into(),
                ));
            }
        }
        normalize(effective, t)?;
        let noop = t.plan.is_empty();
        if noop && self.park_preview(t, original, pending) {
            return Ok(None);
        }
        if returns(t)
            && let Some(due) = self.confirm_group(t, preview.as_ref())?
        {
            t.time = due;
            self.update_task(t);
            task::sort(&mut self.queue);
            return Ok(None);
        }
        if t.exhaust_support && !t.requests.is_empty() {
            let effective = t
                .conditions
                .map(|_| self.data.swap(selection(&self.data, t)))
                .transpose()?;
            let request = triggers(&self.data, t).unwrap_or_default();
            let admission = self.with_options(Some(t), |d, _, o| {
                let view = effective.as_ref().unwrap_or(d);
                let members = members(view, &request);
                if !exhaust::validate(view, &t.plan, &members, o) {
                    return Err(Preview::Resource(
                        "替班交接条件已变化，保留原任务等待依赖释放".into(),
                        members,
                    ));
                }
                Ok(if t.coordination {
                    ordinary::support_admission(
                        &view.project(&[&t.plan], &Default::default()),
                        &request,
                        o,
                    )
                } else {
                    None
                })
            })?;
            if t.coordination {
                t.admission_plan = admission
            }
        }
        if t.preferred_restore && t.conditions.is_some() {
            let effective = self.data.swap(selection(&self.data, t))?;
            let others = self
                .queue
                .iter()
                .filter(|n| n.id != t.id)
                .cloned()
                .collect::<Vec<_>>();
            let (names, slots) = coordination::reservations(&effective, &others, None);
            let current = coordination::preferred_restore(&effective, names, slots);
            if t.plan
                .cells()
                .any(|(s, id)| id != CURRENT && t.explicit & (1 << s) == 0 && current.get(s) != id)
            {
                return Err(Preview::Blocked(
                    "副表改变首选替班，等待实际配置后重新协调".into(),
                ));
            }
        }
        Ok(Some(noop))
    }

    fn shift_preview(&mut self, t: &mut Task) -> Result<Option<bool>, Preview> {
        let mut independent = Vec::new();
        if !t.initial {
            let pending = self.pending_recovery();
            if t.kind == T::Correction
                && t.return_names.is_some()
                && correction::refresh(&self.data, t, &pending)
                && t.plan.is_empty()
            {
                task::consume(&mut self.queue, t.id);
                return Ok(None);
            }
            correction::prepare(&self.data, t, &pending);
            drop(pending);
            self.read_missing(t);
            correction::prepare(&self.data, t, &self.pending_recovery());
            let unfinished = recovery::unfinished(&self.data, t);
            recovery::split(&self.data, t, &mut independent, unfinished, false);
        }
        self.update_task(t);
        let original = t.clone();
        let pending = self.queue.clone();
        let fallbacks = self
            .data
            .order
            .iter()
            .map(|&id| (id, self.data.obs(id).fallback))
            .collect::<Vec<_>>();
        let result = self.stage(t, &original, &pending);
        if result.is_err() && mutable(&original) {
            *t = original;
            self.queue = pending;
            for (id, old) in fallbacks {
                if self.data.has(id) && self.data.obs(id).fallback != old {
                    self.data.obs_mut(id).fallback = old
                }
            }
        }
        self.queue.extend(independent);
        let Some(noop) = result? else { return Ok(None) };
        if t.conditions.is_some() {
            self.activate(selection(&self.data, t), t, "END")?;
            t.backup_active = true;
        }
        self.update_task(t);
        Ok(Some(noop))
    }

    fn handoff(&mut self, t: &mut Task) -> bool {
        let old = self
            .queue
            .iter()
            .find(|r| r.exhaust_support && urgent::matches(&self.data, t, r));
        let mut support = old.map(|n| n.plan.clone());
        if support.is_none() {
            let names = members(&self.data, &t.urgent_requests);
            support = self
                .with_options(Some(t), |d, _, o| {
                    exhaust::support(
                        d,
                        &names,
                        &ordinary::Options {
                            urgent: !t.coordination,
                            ..*o
                        },
                    )
                })
                .filter(|a| !a.is_empty());
            if let Some(plan) = &support {
                let mut task = Task::new(T::Correction, self.data.now).with_plan(plan.clone());
                task.exhaust_support = true;
                task.coordination = t.coordination;
                task.requests = triggers(&self.data, t).unwrap_or_default();
                urgent::inherit(&mut task, t);
                self.queue.push(task);
            }
        }
        if let Some(support) = support {
            let mut rooms = t.plan.rows().map(|(r, _)| r).collect::<Vec<_>>();
            for (r, _) in support.rows() {
                if !rooms.contains(&r) {
                    rooms.push(r)
                }
            }
            t.dependency_wait = true;
            self.retain(t, "等待原下班请求的替班交接", rooms, vec![], false);
            return true;
        }
        false
    }

    pub(super) fn prepare_task(&mut self, t: &mut Task) -> Result<Option<bool>, Preview> {
        if let Some(check) = t.working_check {
            if working::applies(&self.data, check) {
                self.observe(
                    room(check.0),
                    Some(t),
                    Read {
                        indexes: 1 << (check.0 % WIDTH),
                        ..Read::default()
                    },
                );
            }
            working::run(&self.data, &mut self.queue, t.id, &self.production.products);
            return Ok(None);
        }
        if mutable(t) && t.explicit == 0 {
            if t.coordination
                && (t.exhaust_support || matches!(t.kind, T::Off | T::Exhaust))
                && (!t.retains()
                    || t.kind == T::Exhaust && t.plan.is_empty() && t.recovery_restore.is_empty())
                && !ordinary::coordination_needed(
                    &self.data,
                    &triggers(&self.data, t).unwrap_or_default(),
                )
            {
                task::consume(&mut self.queue, t.id);
                return Ok(None);
            }
            if t.retained && t.kind == T::Off && !t.urgent_requests.is_empty() && self.handoff(t) {
                return Ok(None);
            }
        }
        self.refresh_exhaust_dorm(t);
        let mut original_support = None;
        if t.exhaust_support && mutable(t) {
            let names = members(&self.data, &triggers(&self.data, t).unwrap_or_default());
            let support = if names.is_empty() {
                Some((Arrangement::default(), false))
            } else {
                self.with_options(Some(t), |d, _, o| {
                    let edit = exhaust::support(d, &names, o)?;
                    Some(
                        match ordinary::conditional_departure(d, t, &edit, &names, o) {
                            Some(plan) => (plan, true),
                            None => (edit, false),
                        },
                    )
                })
            };
            if let Some((edit, departure)) = support {
                // A retry may propose recalling a different group. That
                // proposal must not reserve its rooms if the preview fails.
                original_support = Some(t.clone());
                t.plan = edit;
                if departure {
                    t.kind = T::Off;
                    t.exhaust_support = false;
                }
            } else if ordinary::cover_moves_complete(&self.data, t) {
                task::consume(&mut self.queue, t.id);
                return Ok(None);
            }
            t.completed_moves = None;
            if t.intent.is_some() {
                t.intent = Some(t.plan.clone())
            }
            t.shifts = shared::transitions(&self.data, &t.plan);
            self.update_task(t);
        }
        if t.preferred_restore && !t.retains() && mutable(t) {
            let d = &self.data;
            let pending = self
                .queue
                .iter()
                .filter(|n| n.id != t.id)
                .cloned()
                .collect::<Vec<_>>();
            let (mut names, slots) = coordination::reservations(d, &pending, None);
            for other in pending
                .iter()
                .filter(|n| n.kind == T::Exhaust && n.time <= d.now)
            {
                let names_in_task = other
                    .metadata
                    .split(',')
                    .filter_map(|name| d.game().resolve(name))
                    .collect::<Vec<_>>();
                names = names.union(coordination::dependencies(d, &names_in_task))
            }
            t.plan = coordination::preferred_restore(d, names, slots);
            if t.plan.is_empty() {
                task::consume(&mut self.queue, t.id);
                return Ok(None);
            }
            self.update_task(t);
        }
        if t.kind == T::On && t.fia_target.is_some() {
            self.prepare_fia_return(t)
                .map_err(|reason| Preview::Resource(reason, vec![]))?;
            self.update_task(t);
            if t.time > self.data.now {
                task::sort(&mut self.queue);
                return Ok(None);
            }
        }
        // Taking over an occupied bed is queued as an ordinary task.
        // A preceding shift can change its recipient or remove it entirely.
        if matches!(t.kind, T::Empty | T::Fill) && !t.fill_plan.is_empty() {
            let pending = self.pending_recovery().into_owned();
            let parked = self.parked();
            let updated = beds::prepare_fill(&mut self.data, t, &pending, &parked);
            self.update_task(t);
            if updated {
                beds::protect_dispatch(&mut self.queue, self.data.now);
                if let Some(q) = self.queue.iter().find(|q| q.id == t.id) {
                    *t = q.clone()
                }
                if t.time > self.data.now
                    || task::find(&self.queue, |n| !n.kind.run()).is_none_or(|n| n.id != t.id)
                {
                    return Ok(None);
                }
            }
        }
        if matches!(
            t.kind,
            T::On | T::Off | T::Exhaust | T::Correction | T::Reorder
        ) && !t.plan.is_empty()
        {
            let result = self.shift_preview(t);
            if result.is_err()
                && let Some(original) = original_support
            {
                *t = original;
                self.update_task(t);
            }
            return result;
        }
        Ok(Some(false))
    }
}
