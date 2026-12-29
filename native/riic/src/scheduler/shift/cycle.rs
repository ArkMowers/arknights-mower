//! State shared by successive arrangements in one shift preview.
use super::*;
use indexmap::IndexMap;
use required::Required;

#[derive(PartialEq, Eq)]
struct State {
    conditions: u128,
    explicit: u128,
    unresolved: u128,
    positions: Vec<(Op, Slot)>,
}

#[derive(Default)]
pub(super) struct Cycle<'a> {
    pub queued: Vec<&'a Task>,
    pub required: Required,
    pub requests: IndexSet<Op>,
    pub explicit: u128,
    pub released: IndexSet<Op>,
    pub admissions: IndexSet<Op>,
    pub empty: IndexMap<Slot, Op>,
    pub returning: OpSet,
    pub groups: Vec<Group>,
    initial: bool,
    unresolved: u128,
    ordinary_unknown: u128,
    cleared: u128,
    seen: Vec<State>,
}

impl<'a> Cycle<'a> {
    pub fn new(d: &Data, t: &Task, q: &'a [Task], effective: &Data) -> (Self, Task) {
        let mut state = Self {
            initial: t.initial,
            explicit: t.explicit,
            ..Self::default()
        };
        let mut plan = retention::task_plan(effective, t, intent::source(t), true);
        let current_required = !intent::required(d, t).is_empty();
        if t.return_names.as_ref().is_none_or(Vec::is_empty) {
            let mut candidates: Vec<_> = q
                .iter()
                .filter(|other| {
                    other.id != t.id
                        && intent::plannable(other)
                        && other.time <= d.now
                        && matches!(
                            other.kind,
                            T::On | T::Off | T::Exhaust | T::Correction | T::Reorder | T::Fill
                        )
                })
                .collect();
            candidates.sort_by_key(|other| other.time);
            for queued in candidates {
                if !current_required && !intent::required(d, queued).is_empty() {
                    continue;
                }
                if queued.kind != T::Fill {
                    let mut combined = plan.clone();
                    let mut explicit = intent::select_slots(&plan, state.explicit);
                    let slots = state.explicit | queued.explicit;
                    let source =
                        retention::task_plan(effective, queued, intent::source(queued), false);
                    rules::merge(&mut combined, &source, d);
                    rules::merge(
                        &mut explicit,
                        &intent::select_slots(&queued.plan, queued.explicit),
                        d,
                    );
                    rules::merge(&mut combined, &explicit, d);
                    let changes = shared::transitions(d, &combined);
                    if !shared::normalize(d, &mut combined, &changes, slots) {
                        continue;
                    }
                    plan = combined;
                    state.explicit = slots;
                }
                state.queued.push(queued);
            }
        }
        for source in std::iter::once(t).chain(state.queued.iter().copied()) {
            state.required.collect(d, source);
            state.released.extend(source.released.iter().copied());
            state.admissions.extend(source.admissions.iter().copied());
            state
                .empty
                .extend(source.empty_slots.iter().map(|(&s, &n)| (s, n)));
            if source.coordination {
                state.requests.extend(source.requests.iter().copied());
            }
        }
        state.requests.retain(|&n| !state.required.contains(d, n));
        let mut step = Task::new(t.kind, 0).with_plan(plan);
        step.shifts = shared::transitions(d, &step.plan);
        step.requests = state.requests.iter().copied().collect();
        step.coordination = !step.requests.is_empty();
        step.fill_plan = t.fill_plan.clone();
        step.empty_slots = state.empty.clone();
        state.carry(&mut step);
        (state, step)
    }

    fn carry(&self, step: &mut Task) {
        step.explicit = self.explicit;
        step.released = self.released.iter().copied().collect();
        step.admissions = self.admissions.iter().copied().collect();
    }

    fn remember_groups(&mut self, d: &Data, changes: &Transitions) {
        for (&g, &off) in changes {
            if !off && d.group_resting(g) && !self.groups.contains(&g) {
                self.groups.push(g);
            }
        }
    }

    /// Commit only to the simulated roster. Normalize on both sides of bed
    /// isolation because a returning keeper can close a recovery bed.
    pub fn apply(
        &mut self,
        sim: &mut Data,
        step: &mut Task,
        pending: &[Task],
    ) -> Result<(), Preview> {
        if !self.initial {
            self.remember_groups(sim, &step.shifts);
        }
        sim.commit(&step.shifts);
        self.explicit |= step.explicit;
        let (names, slots) = beds::reservations_iter(
            sim,
            pending.iter().filter(|t| {
                t.kind != T::On
                    || t.retains()
                    || t.backup_active
                    || t.locked
                    || !t.recovery_restore.is_empty()
            }),
            NONE,
        );
        let conflict =
            || Preview::Resource("绑组共享替班冲突，保留原任务并等待岗位释放".into(), vec![]);
        let mut plan = std::mem::take(&mut step.plan);
        if !shared::normalize(sim, &mut plan, &step.shifts, self.explicit) {
            return Err(conflict());
        }
        let complete = switch::complete(sim, &plan, self.explicit, slots, pending)?;
        plan = beds::isolate(
            sim,
            complete,
            slots | self.explicit,
            names,
            OpSet::default(),
        );
        if !shared::normalize(sim, &mut plan, &step.shifts, self.explicit) {
            return Err(conflict());
        }
        step.plan = plan;

        let mut initial;
        let returning = if self.initial {
            initial = intent::select_slots(&step.plan, self.explicit);
            for queued in self.queued.iter().filter(|q| !q.initial) {
                rules::merge(&mut initial, &queued.plan, sim);
            }
            &initial
        } else {
            &step.plan
        };
        self.returning.extend(
            returning.cells().filter_map(|(s, n)| {
                (!dorm(room(s)) && sim.has(n) && !sim.working(n)).then_some(n)
            }),
        );
        self.remember_groups(sim, &shared::transitions(sim, returning));
        self.initial = false;

        let mut projected = sim.project(&[&step.plan], &step.shifts);
        for (s, n) in step.plan.cells() {
            if n == CURRENT {
                continue;
            }
            if dorm(room(s)) && sim.has(n) {
                rules::admission(&mut projected, step, n, sim.pos(n));
            }
            let bit = 1u128 << s;
            self.cleared &= !bit;
            self.unresolved &= !bit;
            self.ordinary_unknown &= !bit;
            if n == NONE {
                self.cleared |= bit;
            }
            if n == FREE {
                self.unresolved |= bit;
                if step.fill_plan.get(s) == FREE {
                    self.ordinary_unknown |= bit;
                }
            }
        }
        *sim = projected;
        let key = State {
            conditions: sim.selection.plans,
            explicit: self.explicit,
            unresolved: self.unresolved,
            positions: sim.order.iter().map(|&id| (id, sim.pos(id))).collect(),
        };
        if self.seen.contains(&key) {
            return Err(Preview::Blocked(
                "完整换班预演出现循环，保留原任务，暂不执行换人".into(),
            ));
        }
        self.seen.push(key);
        Ok(())
    }

    pub fn next(
        &mut self,
        sim: &mut Data,
        step: &Task,
        pending: &[Task],
        o: &Options,
    ) -> Result<Option<Task>, Preview> {
        let mut local = pending.to_vec();
        let mut next = ordinary::resting(
            sim,
            &mut local,
            &Options {
                returning: self.returning,
                returning_groups: &self.groups,
                retained: Some(pending),
                ..*o
            },
        )?;
        let order = ordinary::reorder(
            sim,
            &next,
            &Options {
                retained: Some(&local),
                ..*o
            },
        );
        rules::overlay(&mut next, &order, sim);
        next.strip();
        if next.is_empty() {
            next = correction::plan(sim, false, self.explicit, pending, Some(step.id));
            for (r, row) in &mut next.0 {
                for (i, n) in row.iter_mut().enumerate() {
                    if *n < CURRENT && sim.at(slot(*r, i)) == *n {
                        *n = CURRENT;
                    }
                }
            }
            next.strip();
        }
        let mut fill = Arrangement::default();
        if next.is_empty() {
            fill = beds::fill_plan(sim, pending);
            next = fill.clone();
        }
        if self.unresolved != 0 {
            for (r, row) in &mut next.0 {
                for (i, n) in row.iter_mut().enumerate() {
                    if *n == FREE && self.unresolved & (1 << slot(*r, i)) != 0 {
                        *n = CURRENT;
                    }
                }
            }
        }
        next.strip();
        if next.is_empty() {
            return Ok(None);
        }
        let mut step = Task::new(T::Off, 0).with_plan(next);
        let mut unique = IndexSet::new();
        for t in local.iter().filter(|t| {
            t.coordination && !t.plan.is_empty() && !pending.iter().any(|p| p.id == t.id)
        }) {
            step.coordination = true;
            unique.extend(t.requests.iter().copied());
        }
        self.requests.extend(unique.iter().copied());
        step.requests = unique.into_iter().collect();
        step.fill_plan = fill;
        self.carry(&mut step);
        Ok(Some(step))
    }

    pub fn final_plan(
        &self,
        d: &Data,
        sim: &Data,
        pending: &[Task],
        intent: &Arrangement,
    ) -> Result<Arrangement, Preview> {
        let mut plan = Arrangement::default();
        let positions = |data: &Data| {
            let mut ids = [NONE; SLOTS];
            for &id in data.order.iter().rev() {
                let s = data.pos(id);
                if s != NONE {
                    ids[s] = id;
                }
            }
            ids
        };
        let old = positions(d);
        let new = positions(sim);
        for (r, &size) in sim.rules.sizes.iter().enumerate() {
            for i in 0..size {
                let s = slot(r, i);
                if old[s] != new[s] || self.unresolved & (1 << s) != 0 {
                    let n = if new[s] == NONE && self.cleared & (1 << s) == 0 {
                        FREE
                    } else {
                        new[s]
                    };
                    plan.set(s, n, size);
                }
            }
        }
        if d.selection != sim.selection {
            let mut explicit: OpSet = intent.names().collect();
            explicit.extend(
                plan.cells()
                    .filter_map(|(s, n)| (self.explicit & (1 << s) != 0).then_some(n)),
            );
            plan = retention::reconcile(d, sim, plan, pending, explicit, &sim.shifts)?;
        }
        Ok(plan)
    }

    pub fn publish(
        self,
        d: &mut Data,
        t: &mut Task,
        sim: &Data,
        plan: Arrangement,
        intent: Arrangement,
    ) {
        let inferred = shared::transitions(sim, &plan);
        t.shifts = sim
            .shifts
            .iter()
            .filter_map(|(&g, &off)| {
                (d.group_resting(g) != off || inferred.get(&g).is_some_and(|&v| v != off))
                    .then_some((g, off))
            })
            .collect();
        t.requests = self
            .requests
            .into_iter()
            .filter(|&n| !d.resting(n) && sim.resting(n))
            .collect();
        t.coordination = !t.requests.is_empty();
        t.explicit = self.explicit;
        t.conditions = Some(sim.selection.plans);
        t.backup_group = Some(sim.selection.groups);
        t.plan = plan;
        let explicit = intent
            .names()
            .filter(|n| !self.admissions.contains(n))
            .collect();
        t.intent = Some(intent);
        t.released = self.released.into_iter().collect();
        t.admissions = self.admissions.into_iter().collect();
        t.empty_slots = self.empty;
        retention::record(d, sim, t, explicit);
        for queued in self.queued {
            rules::inherit(t, std::slice::from_ref(queued));
        }
        let mut fill = Arrangement::default();
        for (r, row) in t.plan.rows().filter(|(r, _)| dorm(*r)) {
            fill.insert(
                r,
                row.iter().enumerate().map(|(i, &n)| {
                    if d.has(n) && sim.has(n) && d.obs(n).fallback != sim.obs(n).fallback {
                        d.obs_mut(n).fallback = sim.obs(n).fallback;
                    }
                    if sim.has(n) && sim.obs(n).temporary
                        || self.ordinary_unknown & (1 << slot(r, i)) != 0
                    {
                        n
                    } else {
                        CURRENT
                    }
                }),
            );
        }
        t.fill_plan = fill;
    }
}
