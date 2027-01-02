//! One independent physical clock per sample. The catalog and compiled plan
//! are shareable. The queue, observed roster, random streams and ledgers are not.
use crate::{
    arrangement::OpSet,
    model::*,
    plan::{Plan, Rules},
    production::Production,
    scheduler::{
        data::Data,
        task::{T, Task},
    },
    skills::{Observations, SkillState},
};
use std::sync::Arc;

mod clock;
pub mod failure;
mod observe;
pub mod record;
pub mod runtime;
pub mod waiting;
pub use record::Record;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Detail {
    Score,
    Full,
}

pub struct Physical {
    pub time: f64,
    pub board: Board,
    pub bed_mask: u128,
    pub mood: Vec<f64>,
    pub initial: Vec<f64>,
    pub entered: Vec<f64>,
    pub tracked: Vec<Op>,
    pub tracked_set: OpSet,
    pub positions: Vec<Slot>,
    pub changed: OpSet,
    pub revision: u64,
}
impl Physical {
    fn new(plan: &Plan) -> Self {
        let n = plan.game.len();
        let mut board = Board {
            products: plan.initial.products,
            ..Board::default()
        };
        let mut mood = vec![24.; n];
        if plan.fia < n {
            mood[plan.fia] = 16.
        }
        let mut positions = vec![NONE; n];
        let mut entered = vec![f64::NAN; n];
        for &op in &plan.initial.owners {
            let s = plan.initial.workers[op].home;
            board.slots[s] = op;
            positions[op] = s;
            if !dorm(room(s)) {
                entered[op] = 0.
            }
        }
        Self {
            time: 0.,
            board,
            bed_mask: 0,
            initial: mood.clone(),
            mood,
            entered,
            tracked: plan.tracked.clone(),
            tracked_set: plan.tracked.iter().copied().collect(),
            positions,
            changed: OpSet::default(),
            revision: 0,
        }
    }
    pub fn register(&mut self, d: &Data, old: OpSet) {
        for &id in d.order.iter() {
            if self.tracked_set.insert(id) {
                self.tracked.push(id)
            }
            if !old.contains(id) && id != d.plan.fia {
                self.mood[id] = d.spec(id).upper;
                self.initial[id] = self.mood[id];
            }
        }
    }
    pub fn occupants(&self, r: Room, count: usize) -> &[Op] {
        &self.board.slots[slot(r, 0)..slot(r, 0) + count]
    }
    pub fn confirm(&mut self, d: &Data, r: Room, names: &mut [Op]) {
        debug_assert!(names.len() <= WIDTH);
        if dorm(r) {
            for (i, id) in names.iter_mut().enumerate() {
                if *id < CURRENT && d.game().is_filler(*id) {
                    *id = d.game().filler(slot(r, i))
                }
            }
        }
        // Clear the destination row and the old slots of incoming workers.
        // A worker staying in the same slot keeps the current work session.
        let start = slot(r, 0);
        self.bed_mask &= !(((1u128 << WIDTH) - 1) << start);
        for (i, cell) in self.board.slots[start..start + WIDTH]
            .iter_mut()
            .enumerate()
        {
            let id = std::mem::replace(cell, NONE);
            if id == NONE {
                continue;
            }
            if !dorm(r) && names.get(i) != Some(&id) {
                self.changed.insert(id);
            }
            self.positions[id] = NONE;
        }
        for (i, &id) in names.iter().enumerate() {
            if id >= CURRENT {
                continue;
            }
            let old = self.positions[id];
            if old != NONE {
                if !dorm(room(old)) {
                    self.changed.insert(id);
                }
                self.board.slots[old] = NONE;
                self.bed_mask &= !(1u128 << old);
            }
            let s = slot(r, i);
            self.board.slots[s] = id;
            self.positions[id] = s;
            if d.rules.bed_mask & (1 << s) != 0 || d.dynamic_dorm(s, NONE) {
                self.bed_mask |= 1 << s
            }
        }
        self.revision += 1
    }
    pub fn frame<'a>(&'a self, rules: &'a Rules, eval: &'a [RoomEval; ROOMS]) -> Frame<'a> {
        Frame {
            time: self.time,
            board: &self.board,
            mood: &self.mood,
            entered: &self.entered,
            runners: &rules.runners,
            desired: &rules.products,
            drone_room: rules.drone_room,
            eval,
        }
    }
    pub fn refresh_sessions(&mut self, rules: &Rules) {
        for &id in &self.tracked {
            let s = self.positions[id];
            if s == NONE || dorm(room(s)) || rules.primary[s] >= CURRENT {
                self.entered[id] = f64::NAN
            } else if !self.entered[id].is_finite() || self.changed.contains(id) {
                self.entered[id] = self.time
            }
        }
        self.changed = OpSet::default()
    }
}

#[derive(Default)]
pub struct Wake {
    pub deadline: i64,
    pub names: Vec<Op>,
}
#[derive(Default)]
pub struct Window {
    pub candidates: Vec<(Op, f64)>,
    candidates_ready: bool,
    pub planning: Option<Wake>,
    pub next_planning: Option<i64>,
    pub next_fia: Option<i64>,
    pub returns: Vec<(Slot, i64)>,
    return_tasks: Vec<clock::ReturnTask>,
    binding_revision: u64,
    pub condition: Option<i64>,
}
struct EnergyStep {
    end: f64,
    action: f64,
}
struct Integrator {
    next_skill: Option<(u64, f64)>,
    snapshot_source: Option<(u64, u64, u32)>,
    frame_source: Option<(u64, u64, [Product; ROOMS])>,
    session_revision: Option<u64>,
    applied: Option<crate::conditions::Selection>,
    evaluated: Option<(u64, u32, [Product; ROOMS])>,
    band_changed: bool,
    saved: Option<EnergyStep>,
    endpoint: Vec<f64>,
    confirmed: Vec<Op>,
    derivative: Vec<f64>,
    lanes: Vec<clock::Lane>,
    derivatives_current: bool,
    independent: bool,
}
pub struct Simulation {
    pub runtime: runtime::Runtime,
    pub plan: Arc<Plan>,
    pub data: Data,
    pub physical: Physical,
    pub queue: Vec<Task>,
    pub window: Window,
    pub production: Production,
    pub skills: SkillState,
    pub observations: Observations,
    pub diagnostics: Diagnostics,
    pub messages: Diagnostics,
    pub record: Record,
    pub steps: usize,
    pub total: f64,
    pub observed: f64,
    pub detail: Detail,
    observation_failed: bool,
    integrator: Integrator,
}

impl Simulation {
    pub fn new(plan: Arc<Plan>, detail: Detail) -> Result<Self, String> {
        let data = Data::new(plan.clone());
        let physical = Physical::new(&plan);
        let n = plan.game.len();
        let full = detail == Detail::Full;
        let production = Production::start(
            &plan.game,
            &plan.layout,
            &plan.document,
            plan.production.clone(),
            full,
        )?;
        let independent =
            !plan.conditions.uses_facility_product() && !plan.conditions.uses_inventory();
        let mut sim = Self {
            runtime: runtime::Runtime {
                run_rooms: plan.initial.run_rooms.clone(),
                ..Default::default()
            },
            physical,
            queue: vec![Task::new(T::Empty, 0)],
            window: Window::default(),
            production,
            skills: SkillState::new(&plan.game, plan.jaye_elite0),
            observations: Observations::new(plan.warmup),
            diagnostics: plan.diagnostics.clone(),
            messages: Diagnostics::default(),
            record: Record::new(&plan, detail),
            steps: 0,
            total: plan.warmup + plan.sample,
            observed: 0.,
            detail,
            observation_failed: false,
            integrator: Integrator {
                next_skill: None,
                snapshot_source: None,
                frame_source: None,
                session_revision: None,
                applied: None,
                evaluated: None,
                band_changed: false,
                saved: None,
                endpoint: vec![0.; n],
                confirmed: vec![NONE; n],
                derivative: vec![0.; n],
                lanes: Vec::with_capacity(SLOTS),
                derivatives_current: false,
                independent,
            },
            data,
            plan,
        };
        sim.physical.board.products = sim.production.products;
        sim.physical.register(&sim.data, OpSet::default());
        sim.sync_clock();
        sim.settle_production()?;
        sim.refresh_window();
        Ok(sim)
    }
    pub fn sync_clock(&mut self) {
        self.data.now = us(self.physical.time);
        if self.data.predictive() {
            let source = (
                self.physical.time.to_bits(),
                self.physical.revision,
                self.data.baseline_version,
            );
            if self.integrator.snapshot_source != Some(source) {
                self.data.update_snapshot(&self.physical.mood);
                self.integrator.snapshot_source = Some(source);
            }
        }
        self.sync_collection();
    }
    pub fn sync_forecast(&mut self) {
        let values = self
            .data
            .forecast_moods
            .get_or_insert_with(|| Arc::new(vec![f64::NAN; self.plan.game.len()]));
        let v = Arc::make_mut(values);
        for &id in &self.physical.tracked {
            v[id] = self.physical.mood[id]
        }
        self.sync_resources();
    }
    pub fn sync_resources(&mut self) {
        self.data.products = self.production.products;
        if self.plan.conditions.uses_inventory() {
            self.data.inventory = Some(
                ["gold", "fragment", "orirock", "device", "lmd", "exp"]
                    .map(|key| self.production.inventory(key).unwrap_or(0.)),
            );
        }
    }
    pub fn eval(&mut self) -> [RoomEval; ROOMS] {
        let p = &self.physical;
        let key = (p.time.to_bits(), p.revision, p.board.products);
        if self.integrator.frame_source == Some(key) {
            return self.skills.current_frame();
        }
        self.integrator.frame_source = Some(key);
        let game = &self.plan.game;
        self.skills.frame(
            game.book(),
            game,
            &self.plan.layout,
            &p.board,
            &p.mood,
            &p.entered,
            p.time,
            &mut self.diagnostics,
        )
    }
    pub fn settle_production(&mut self) -> Result<(), String> {
        loop {
            let eval = self.eval();
            let again = self
                .production
                .settle(self.physical.frame(&self.data.rules, &eval))?;
            self.physical.board.products = self.production.products;
            if !again {
                self.sync_resources();
                return Ok(());
            }
        }
    }
    pub fn finalize(&mut self) -> Result<(), String> {
        let eval = self.eval();
        self.production
            .finalize(self.physical.frame(&self.data.rules, &eval))
    }
    pub fn rates(&mut self) -> &crate::skills::Rates {
        self.refresh_rates();
        self.skills.current_rates()
    }
    /// A room read updates observed positions one card at a time. Only a
    /// physical layout change, recovery order, product change or mood band
    /// reselects the single-recovery recipient. A later card in that same
    /// read must not change the recipient selected for the current interval.
    fn refresh_rates(&mut self) {
        let key = (
            self.physical.revision,
            self.data.recovery_version,
            self.physical.board.products,
        );
        let changed = self.integrator.evaluated != Some(key);
        if !changed && !self.integrator.band_changed {
            return;
        }
        self.integrator.band_changed = false;
        self.integrator.evaluated = Some(key);
        if changed {
            self.skills.invalidate_rates();
        }
        let game = &self.plan.game;
        let p = &self.physical;
        self.data.confirmed_targets(&mut self.integrator.confirmed);
        if self.skills.refresh_rates(
            game.book(),
            game,
            &self.plan.layout,
            &p.board,
            &p.mood,
            &self.integrator.confirmed,
            &self.data.positions,
            &self.data.versions,
            &mut self.diagnostics,
        ) {
            self.integrator.derivatives_current = false;
        }
    }
    pub fn rate(&mut self, id: Op, r: Room) -> f64 {
        if dorm(r) {
            if id == self.plan.fia {
                2.
            } else {
                self.rates().recovery[id]
            }
        } else {
            -self.rates().work[id]
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{arrangement::Arrangement, plan::tests::fixture};

    #[test]
    fn projections_preserve_measurements_and_rollback() {
        let plan = Arc::new(fixture("21trade-3proviso").unwrap());
        let mut d = Data::new(plan.clone());
        let id = plan.game.lookup("令").unwrap();
        let home = d.spec(id).home;
        let to = d.beds[0].position;
        d.update_detail(id, 10., home, true, true, false);
        let old = d.versions[id];
        let mut a = Arrangement::default();
        a.set(home, FREE, d.rules.sizes[room(home)]);
        a.set(to, id, d.rules.sizes[room(to)]);
        let mut projection = d.project(&[&a], &Default::default());
        assert_eq!(projection.pos(id), to);
        assert!(projection.changed.contains(id));
        assert_eq!(projection.beds[0].name, id);
        projection.obs_mut(id).mood = 3.;
        assert_eq!(d.obs(id).mood, 10.);
        assert_eq!(d.pos(id), home);
        assert_eq!(d.versions[id], old);
        assert_eq!(d.beds[0].name, NONE);
        assert!(d.shifts.is_empty());
    }

    #[test]
    fn current_measurement_never_uses_a_short_or_unrelated_work_sample() {
        let mut d = Data::new(Arc::new(fixture("21trade-3proviso").unwrap()));
        let id = d.game().lookup("令").unwrap();
        let at = d.spec(id).home;
        d.update_detail(id, 12., at, true, true, false);
        d.now = 29 * MINUTE;
        d.update_detail(id, 11., at, true, true, false);
        assert_eq!(d.obs(id).depletion, 0.);
        d.now += HOUR;
        d.update_detail(id, 10., at, true, true, false);
        assert_eq!(d.obs(id).depletion, 1.);
        d.now += HOUR;
        d.update_detail(id, 8., slot(MEETING, 0), true, false, false);
        assert_eq!(d.obs(id).depletion, 0.);
    }

    #[test]
    fn first_conditions_and_clock_are_independent_of_recording() {
        let plan = fixture("21trade-3proviso").unwrap();
        let plan = Arc::new(plan);
        let mut full = Simulation::new(plan.clone(), Detail::Full).unwrap();
        let mut score = Simulation::new(plan, Detail::Score).unwrap();
        full.observe_initial();
        score.observe_initial();
        full.sync_forecast();
        let active = full.data.converge().unwrap().unwrap();
        assert_eq!(active.selection.plans, 33);
        assert_eq!(active.rules.sizes[TRAIN], 2);
        assert_eq!(full.data.rules.sizes[TRAIN], 0);
        for _ in 0..40 {
            for sim in [&mut full, &mut score] {
                sim.step(sim.action_hours(i64::MAX)).unwrap();
            }
            assert_eq!(full.physical.time, score.physical.time);
            assert_eq!(full.physical.mood, score.physical.mood);
        }
        assert_eq!(
            full.production.summary(full.observed),
            score.production.summary(score.observed)
        );
        assert_eq!(full.record.columns.indexes.len(), 40);
        assert!(score.record.columns.indexes.is_empty());
    }
}
mod arrange;
pub mod backup;
mod dispatch;
mod execute;
mod exhaust_dorm;
mod fia;
mod planning;
mod preflight;
mod release;
mod report;
mod route;
pub mod services;
