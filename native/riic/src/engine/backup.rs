//! Atomically apply an effective roster after all backup conditions converge.
//! The event log describes the activation. Physical rooms change later as
//! the resulting ordered task is confirmed.
use super::Simulation;
use crate::{
    arrangement::Arrangement,
    conditions::Selection,
    model::*,
    scheduler::{
        backup,
        data::Data,
        exhaust, metadata, ordinary,
        preview::Preview,
        requests, retention, shift,
        task::{T, Task},
    },
};
use serde_json::json;

#[derive(Default)]
pub struct PhaseResult {
    pub changed: bool,
    pub generated: Vec<usize>,
}
impl Simulation {
    // An activation inside a shift changes the source runtime immediately.
    // The outer simulator adopts its configuration at the end of the pass.
    pub(super) fn synchronize_schedule(&mut self) {
        let current = self.runtime.changed_rules.then_some(self.data.selection);
        if current != self.integrator.applied {
            self.integrator.applied = current;
            self.integrator.evaluated = None;
        }
    }
    fn backup_blocked(&self, active: Option<&Task>) -> bool {
        active.is_some_and(|t| t.kind == T::Fia)
            || self.queue.iter().any(|t| {
                t.failure.is_none()
                    && (t.backup_active
                        || t.kind == T::Fia && t.time <= self.data.now
                        || Some(t.id) == self.runtime.active && t.kind == T::Fia)
            })
    }
    pub fn observation_wake(&self) -> Result<Option<i64>, String> {
        let c = &self.plan.conditions;
        if !(c.uses_inventory() || c.uses_facility_product()) || self.backup_blocked(None) {
            return Ok(None);
        }
        Ok(
            (c.observation_signature(&self.data)? != self.runtime.observed)
                .then_some(self.data.now),
        )
    }
    pub fn activate(
        &mut self,
        selection: Selection,
        t: &mut Task,
        phase: &'static str,
    ) -> Result<(), String> {
        let exhausted = exhaust::signatures(&self.data, &self.queue);
        let old = self.data.clone();
        let delta = selection.plans ^ old.selection.plans;
        for (i, layer) in self.plan.conditions.plans.iter().enumerate() {
            if delta & (1u128 << i) == 0 {
                continue;
            }
            let active = selection.plans & (1u128 << i) != 0;
            self.record.event(
                &self.physical,
                &self.plan,
                "backup-plan",
                &[],
                json!({
                    "backupIndex":i,"backupName":layer.name,"active":active,"timing":phase
                }),
            )
        }
        // The first backup snapshot is distinct from the base configuration.
        // Reusing it later must preserve live group bindings and observations.
        if selection != old.selection
            || (!self.runtime.changed_rules && !self.plan.layers.is_empty())
        {
            self.data.change_rules(selection)?;
            requests::validate(&self.data)?;
            self.runtime.changed_rules = true;
            self.runtime
                .run_rooms
                .clone_from(&self.data.rules.run_rooms);
            self.physical.register(&self.data, old.registered);
            // Even an unchanged worker may have a different shift threshold.
            self.invalidate_energy_targets();
            self.physical.revision += 1;
        }
        self.sync_clock();
        self.sync_forecast();
        let mut preview = Vec::new();
        if self.data.rules.free_room {
            preview = self.queue.clone();
            metadata::preview(&mut self.data, &mut preview)?;
        }
        self.queue.retain(|t| t.kind != T::Release || t.strict);
        self.queue.extend(
            preview
                .into_iter()
                .filter(|t| t.kind == T::Release && !t.strict),
        );
        retention::cancel(&self.data, &mut self.queue, Some(t.id));
        exhaust::invalidate(&self.data, &mut self.queue, &exhausted);
        backup::capture(t, &old, &self.data);
        Ok(())
    }
    pub fn phase(
        &mut self,
        timing: &'static str,
        current: Option<&Task>,
        custom: Option<i64>,
    ) -> Result<PhaseResult, String> {
        let mut result = PhaseResult::default();
        if self.plan.layers.is_empty() && self.plan.conditions.groups.len() <= 1
            || self.backup_blocked(current)
        {
            return Ok(result);
        }
        self.sync_clock();
        self.sync_forecast();
        let d = &self.data;
        let active = current.map(|t| t.id).or(self.runtime.active);
        self.runtime.observed = self.plan.conditions.observation_signature(d)?;
        if let Some((names, fingerprint)) = &self.runtime.retention {
            let pending = self
                .queue
                .iter()
                .filter(|t| Some(t.id) != active)
                .cloned()
                .collect::<Vec<_>>();
            if retention::fingerprint(d, &pending, names, d.select()?) == *fingerprint {
                return Ok(result);
            }
            self.runtime.retention = None;
        }
        let mut next = match d.converge() {
            Ok(Some(n)) => n,
            Ok(None) => return Ok(result),
            Err(s) if s.starts_with("副表条件在") => {
                self.messages.add("mower-backup-cycle", s);
                return Ok(result);
            }
            Err(s) => return Err(s),
        };
        let sel = next.selection;
        let original = d.selection.plans;
        let pending = self
            .queue
            .iter()
            .filter(|t| Some(t.id) != active)
            .cloned()
            .collect::<Vec<_>>();
        let transition = match backup::transition(
            d,
            &mut next,
            original,
            sel.plans,
            d,
            &pending,
            &Arrangement::default(),
        ) {
            Ok(plan) => plan,
            Err(Preview::Invalid(e)) => return Err(e),
            Err(e) => {
                if let Preview::Retention { names, .. } = &e {
                    self.runtime.retention = Some((
                        names.clone(),
                        retention::fingerprint(d, &pending, names, d.select()?),
                    ));
                }
                self.messages.add("mower-backup-deferred", e.reason());
                return Ok(result);
            }
        };
        let pending = retention::pending(&next, &self.queue);
        let (merged, consumed) = shift::coalesce(&next, transition, &pending);
        let time = custom.unwrap_or(d.now);
        result.changed = !merged.is_empty();
        let mut activation = if result.changed {
            let kind = if merged.rows().any(|(r, _)| dorm(r)) {
                T::Reorder
            } else {
                T::Correction
            };
            let mut task = Task::new(kind, time).with_plan(merged).meta("副表内存收敛");
            retention::record(d, &next, &mut task, Default::default());
            let mut old = Vec::new();
            for id in consumed {
                if let Some(i) = self.queue.iter().position(|t| t.id == id) {
                    old.push(self.queue.remove(i))
                }
            }
            combine(&next, &mut task, &old, d.explicit(sel));
            task
        } else {
            Task::new(T::Empty, d.now)
        };
        activation.backup_group = Some(sel.groups);
        if result.changed {
            result.generated.push(activation.id);
            self.queue.push(activation.clone());
        }
        self.activate(sel, &mut activation, timing)?;
        self.synchronize_schedule();
        let count = next.rules.beds.len();
        self.data.beds[..count].copy_from_slice(&next.beds[..count]);
        if result.changed {
            if let Some(entry) = self.queue.iter_mut().find(|t| t.id == activation.id) {
                *entry = activation
            } else {
                self.queue.push(activation)
            }
        }
        if !self.record.events.is_empty() {
            let start = self
                .record
                .events
                .len()
                .saturating_sub(self.plan.layers.len());
            for event in &mut self.record.events[start..] {
                if event["type"] == "backup-plan"
                    && event["time"].as_f64() == Some(self.physical.time)
                {
                    event["timing"] = timing.into()
                }
            }
        }
        let followup = Task::new(T::Empty, time);
        if !ordinary::has_wake(&self.queue, &followup, active) {
            result.generated.push(followup.id);
            self.queue.push(followup);
        }
        if self
            .queue
            .iter()
            .any(|t| matches!(t.kind, T::On | T::Release))
        {
            metadata::plan(&mut self.data, &mut self.queue)?;
        }
        Ok(result)
    }
}

fn combine(d: &Data, t: &mut Task, old: &[Task], explicit: u128) {
    let mut slots = indexmap::IndexMap::<Slot, Op>::new();
    let mut explicit = explicit;
    for task in old {
        for &id in &task.released {
            if !t.released.contains(&id) {
                t.released.push(id)
            }
        }
        for &id in &task.admissions {
            if !t.admissions.contains(&id) {
                t.admissions.push(id)
            }
        }
        if task.coordination {
            for &id in &task.requests {
                if !t.requests.contains(&id) {
                    t.requests.push(id)
                }
            }
        }
        indexmap::IndexMap::extend(&mut slots, task.empty_slots.iter().map(|(&s, &n)| (s, n)));
        let mut mask = task.explicit;
        while mask != 0 {
            let s = mask.trailing_zeros() as usize;
            mask &= mask - 1;
            if task.plan.get(s) == t.plan.get(s) {
                explicit |= 1 << s
            }
        }
    }
    t.released.retain(|&n| !d.free_excluded(n));
    t.admissions.retain(|&n| d.free_excluded(n));
    slots.extend(t.empty_slots.iter().map(|(&s, &n)| (s, n)));
    t.empty_slots = slots;
    t.coordination = !t.requests.is_empty();
    t.explicit = explicit;
    backup::inherit(t, old)
}
