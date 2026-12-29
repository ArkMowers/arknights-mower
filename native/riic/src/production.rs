//! Facility clocks, physical stock, and continuous sample-window income.
//! The caller advances the roster and dispatches native I/O on the same clock.
use crate::{catalog::GameData, model::*};
use serde_json::{Value, json};
use std::collections::VecDeque;

mod expected;
mod log;
mod manufacture;
mod native;
mod orders;
mod report;
mod resources;
mod sanity;
#[cfg(test)]
mod tests;

use expected::Expected;
pub use log::ProductionLog;
use log::{Action, Reason};
use manufacture::{Formula, Manufacture, SwitchSettings, valid_recipe};
use native::{DRONE_CAPACITY, Drones, Recycle};
pub(crate) use orders::TradeSkill;
use orders::{Distribution, Mode, Trade};
pub(crate) use resources::Settings;
use resources::{Amounts, Resource, Resource::*, Totals};

/// Legacy requests select sampling by supplying a seed and omitting the mode.
pub(crate) fn expectation_mode(settings: &Value) -> Result<bool, String> {
    match settings.get("expectationMode") {
        None | Some(Value::Null) => Ok(settings.get("seed").is_none()),
        Some(value) => value
            .as_bool()
            .ok_or_else(|| "理论期望模式必须为开启或关闭".into()),
    }
}

pub struct Production {
    pub products: [Product; ROOMS],
    pub diagnostics: Diagnostics,
    pub event_count: usize,
    pub transaction_count: usize,
    pub theoretical: bool,
    valid: bool,
    layout: Layout,
    config: Settings,
    skills: std::sync::Arc<[TradeSkill]>,
    staffed: [bool; ROOMS],
    manufactures: Vec<Room>,
    trades: Vec<Room>,
    powers: Vec<Room>,
    machine: [Manufacture; ROOMS],
    trade: [Trade; ROOMS],
    recycle: Recycle,
    drones: Drones,
    physical: Totals,
    expected: Expected,
    materials: Amounts,
    distribution: Distribution,
    observed: bool,
    opening: Totals,
    opening_drones: Drones,
    carried: Amounts,
    receipts: Amounts,
    receipts_at_opening: [bool; 8],
    warmup_required: Amounts,
    potential_costs: Amounts,
    virtual_gold: f64,
    order_gold: f64,
    order_fragments: f64,
    order_orundum: f64,
    full: bool,
    log: ProductionLog,
    resuming: bool,
}

impl Production {
    /// Unsupported mechanics invalidate the income report while other facilities
    /// continue to advance on the shared roster clock.
    pub fn success(&self) -> bool {
        self.valid
    }
    fn unsupported(&mut self, code: &'static str, message: String) {
        self.valid = false;
        self.diagnostics.add(code, message);
    }

    pub(crate) fn settings(&self) -> &Settings {
        &self.config
    }

    pub fn seed(&self) -> Option<u32> {
        self.config.seed
    }

    pub fn new(
        game: &GameData,
        layout: &Layout,
        plan: &Value,
        settings: &Value,
        inventory_required: bool,
        full: bool,
    ) -> Result<Self, String> {
        let config = Settings::parse(layout, plan, settings, inventory_required)?;
        Self::start(game, layout, plan, config, full)
    }

    pub(crate) fn start(
        game: &GameData,
        layout: &Layout,
        plan: &Value,
        config: Settings,
        full: bool,
    ) -> Result<Self, String> {
        let theoretical = config.seed.is_none();
        let skills = game.book().trade.clone();
        let rooms = |k| {
            (OUTPUT..ROOMS)
                .filter(|&r| layout.kinds[r] == k)
                .collect::<Vec<_>>()
        };
        let manufactures = rooms(Kind::Manufacture);
        let trades = rooms(Kind::Trading);
        let powers = rooms(Kind::Power);
        let mut machine = [Manufacture::default(); ROOMS];
        let mut trade = std::array::from_fn(|_| Trade::default());
        for &r in manufactures.iter().chain(&trades) {
            if !(1..=3).contains(&layout.levels[r]) {
                return Err(format!("{}：无效设施等级", ROOM_IDS[r]));
            }
        }
        for &r in &manufactures {
            if !valid_recipe(layout.products[r]) {
                return Err(format!("{}：未知制造配方", ROOM_IDS[r]));
            }
            machine[r] = Manufacture::new(layout.products[r]);
        }
        for &r in &trades {
            trade[r] = Trade::new(r, config.seed);
        }
        if layout.levels[RECYCLE] > 3 {
            return Err("无效回收站等级".into());
        }
        let physical = Totals {
            balances: config.initial,
            ..Totals::default()
        };
        let mut p = Self {
            products: layout.products,
            diagnostics: Diagnostics::default(),
            event_count: 0,
            transaction_count: 0,
            theoretical,
            valid: true,
            layout: layout.clone(),
            config,
            skills,
            staffed: [false; ROOMS],
            manufactures,
            trades,
            powers,
            machine,
            trade,
            recycle: Recycle::new(layout.levels[RECYCLE]),
            drones: Drones::default(),
            physical,
            expected: Expected::default(),
            materials: Amounts::default(),
            distribution: Distribution::default(),
            observed: false,
            opening: physical,
            opening_drones: Drones::default(),
            carried: Amounts::default(),
            warmup_required: Amounts::default(),
            receipts: Amounts::default(),
            receipts_at_opening: [false; 8],
            potential_costs: Amounts::default(),
            virtual_gold: 0.0,
            order_gold: 0.0,
            order_fragments: 0.0,
            order_orundum: 0.0,
            full,
            log: ProductionLog::default(),
            resuming: false,
        };
        p.describe_model(plan);
        Ok(p)
    }
    fn record(&mut self, time: f64, room: Room, action: Action) {
        self.event_count += 1;
        if self.full {
            self.log.push(time, room, action);
        }
    }
    fn received(&mut self, time: f64, delta: Amounts) {
        if !self.config.external || self.theoretical || self.config.potential {
            return;
        }
        for (k, v) in delta.iter().filter(|(_, v)| *v > 0.0) {
            if time == self.config.warmup {
                self.receipts_at_opening[k as usize] = true;
            }
            if time > self.config.warmup {
                self.receipts[k] += v;
            }
        }
    }
    fn mark_observation(&mut self, frame: Frame<'_>) {
        if self.observed || frame.time < self.config.warmup - EPS {
            return;
        }
        self.observed = true;
        if self.config.warmup > 0.0 {
            self.opening = self.physical;
            self.opening_drones = self.drones;
            self.recycle.opening = self.recycle.completed;
            if self.theoretical {
                self.reserve_warmup_orders(frame);
            }
            for &r in &self.manufactures {
                self.machine[r].opening = self.machine[r].lifetime;
            }
        }
        for &r in &self.manufactures {
            self.machine[r].carried = self.machine[r].pending;
        }
    }
    fn synchronize(&mut self, frame: Frame<'_>) -> Result<(), String> {
        for &r in &self.manufactures {
            self.staffed[r] = frame.board.occupants(r).next().is_some();
            self.machine[r].capacity = ([0.0, 24.0, 36.0, 54.0][self.layout.levels[r] as usize]
                + frame.eval[r].capacity_bonus)
                .max(0.0);
        }
        for i in 0..self.trades.len() {
            let r = self.trades[i];
            self.staffed[r] = frame.board.occupants(r).next().is_some();
            // The live limit with Jaye and Shamare is unverified even before
            // Shamare unlocks her clearing skill. Retain active and queued orders.
            self.trade[r].limit = frame.eval[r].trade_limit.unwrap_or(0);
            if frame.eval[r].trade_limit.is_none() {
                self.unsupported(
                    "UNQUANTIFIED_ORDER_CAPACITY",
                    format!(
                        "{}：JAYE_SHAMARE_CAPACITY_UNVERIFIED，停止新单获取",
                        ROOM_IDS[r]
                    ),
                );
            }
        }
        self.synchronize_products(frame)
    }
    fn collect_all(&mut self, frame: Frame<'_>) -> Result<(), String> {
        for i in 0..self.manufactures.len() {
            self.collect_factory(self.manufactures[i], frame.time);
        }
        for i in 0..self.trades.len() {
            self.collect_orders(self.trades[i], frame.time, usize::MAX);
        }
        self.collect_recycle_items(frame)
    }
    /// If true, copy products into the board and call again with a fresh evaluation.
    /// Finish old orders before accepting any new work at this timestamp.
    pub fn settle(&mut self, frame: Frame<'_>) -> Result<bool, String> {
        if !self.resuming {
            self.synchronize(frame)?;
            self.finish(frame);
            if self.theoretical {
                self.collect_all(frame)?;
            }
            if self.products != frame.board.products {
                self.resuming = true;
                return Ok(true);
            }
        }
        self.resuming = false;
        self.synchronize(frame)?;
        self.open_work(frame)?;
        self.mark_observation(frame);
        Ok(false)
    }

    fn target(&self, frame: Frame<'_>) -> Option<Room> {
        let r = frame.drone_room;
        if r >= ROOMS || !self.staffed[r] {
            return None;
        }
        if self.trade_drone_available(r) || self.machine[r].paid && self.machine[r].switch.is_none()
        {
            Some(r)
        } else {
            None
        }
    }
    fn charge_rate(&self, frame: Frame<'_>) -> f64 {
        let bonus: f64 = self
            .powers
            .iter()
            .map(|&r| (frame.eval[r].efficiency - 100.0) / 100.0)
            .sum();
        (1.0 + bonus).max(0.0) / 6.0
    }
    /// Hourly skill boundaries come from the roster. Within this interval each
    /// rate is constant, so only the earliest physical completion needs refinement.
    pub fn next_step(&self, max_h: f64, frame: Frame<'_>) -> f64 {
        let mut dt = max_h.min(self.recycle.next(frame.eval[RECYCLE].efficiency));
        let constrained = !self.config.potential && !self.config.debt;
        for &r in &self.manufactures {
            let m = self.machine[r];
            if let Some(s) = m.switch {
                if let Some(ready) = s.ready {
                    dt = dt.min((ready - frame.time).max(0.0));
                } else if !s.accelerated && self.staffed[r] {
                    dt = dt.min(1.0 / 60.0);
                }
            }
            if constrained && !m.paid {
                let f = Formula::of(self.products[r]);
                if !m.full(f) {
                    dt = dt.min(self.funding_wait(f.costs));
                }
            }
        }
        if constrained && self.theoretical {
            for &r in &self.trades {
                if let Some(done) = self.trade[r].pending.front() {
                    dt = dt.min(self.funding_wait(done.reward.costs()));
                }
            }
        }
        let charge = self.charge_rate(frame);
        let mut limits = smallvec::SmallVec::<[(f64, f64); 10]>::new();
        let mut target = None;
        if self.theoretical {
            if let Some(q) = self.expected.reserved.front() {
                limits.push((charge, q.remaining));
            } else {
                target = self.target(frame);
            }
        }
        let rate = |r: Room, natural: f64| {
            if !self.staffed[r] {
                0.0
            } else if target == Some(r) {
                natural + charge * 3.0
            } else {
                natural
            }
        };
        for &r in &self.manufactures {
            let m = self.machine[r];
            if m.paid {
                limits.push((rate(r, frame.eval[r].efficiency / 100.0), m.left));
            }
        }
        for &r in &self.trades {
            if let Some(a) = self.trade[r].active {
                limits.push((rate(r, a.speed(frame.eval[r].efficiency)), a.left.max(0.0)));
            }
        }
        let mut first: Option<(f64, f64)> = None;
        for &(rate, left) in &limits {
            if dt * 60.0 * rate >= left
                && first.is_none_or(|(speed, remaining)| left / rate < remaining / speed)
            {
                first = Some((rate, left));
            }
        }
        let Some((speed, left)) = first else {
            return dt;
        };
        // Match the clock's upper endpoint even when a pair of equal deadlines
        // rounds differently under division and multiplication.
        let bisect = |crosses: &dyn Fn(f64) -> bool| {
            let (mut lo, mut hi) = (0.0, dt);
            for _ in 0..48 {
                let mid = (lo + hi) / 2.0;
                if crosses(mid) {
                    hi = mid;
                } else {
                    lo = mid;
                }
            }
            (lo, hi)
        };
        let (lo, hi) = bisect(&|h| h * 60.0 * speed >= left);
        let crosses = |h: f64| limits.iter().any(|&(v, x)| h * 60.0 * v >= x);
        if lo == 0.0 || !crosses(lo) {
            hi
        } else {
            bisect(&crosses).1
        }
    }

    /// The frame clock is the interval start. Efficiencies are evaluated at its midpoint.
    pub fn advance(&mut self, dt: f64, frame: Frame<'_>) -> Result<(), String> {
        if !dt.is_finite() || dt <= 0.0 {
            return Err("Invalid production interval".into());
        }
        let target = if self.theoretical && self.expected.reserved.is_empty() {
            self.target(frame)
        } else {
            None
        };
        let generated = dt * 60.0 * self.charge_rate(frame);
        let drone_work = |r| {
            if target == Some(r) {
                generated * 3.0
            } else {
                0.0
            }
        };
        let mut external = Amounts::default();
        if self.config.external {
            for (r, n) in self.config.daily.iter().filter(|(_, v)| *v > 0.0) {
                external[r] = n * dt / 24.0;
            }
        }
        if self.theoretical {
            self.observe_expected(dt, frame, generated, external);
        }
        if self.config.external {
            self.transact(
                frame.time + dt,
                external,
                Reason::Fixed("external-material"),
            );
            for (r, n) in external.iter() {
                self.physical.external[r] += n;
            }
        }
        let count = self.recycle.work(dt, frame.eval[RECYCLE].efficiency);
        if self.theoretical && frame.time >= self.config.warmup - EPS {
            self.expected.recycle += count;
        }
        if !self.theoretical {
            self.generate(generated, frame.time + dt);
        }
        for i in 0..self.manufactures.len() {
            let r = self.manufactures[i];
            let m = &mut self.machine[r];
            if m.full(Formula::of(self.products[r])) {
                m.blocked += dt;
            } else if !m.paid {
                m.unfunded += dt;
            }
            let natural = if self.staffed[r] {
                dt * 60.0 * frame.eval[r].efficiency / 100.0
            } else {
                0.0
            };
            self.work(r, natural + drone_work(r));
        }
        for &r in &self.trades {
            if let Some(a) = &mut self.trade[r].active {
                let natural = if self.staffed[r] {
                    dt * 60.0 * a.speed(frame.eval[r].efficiency)
                } else {
                    0.0
                };
                a.left = (a.left - natural).max(0.0);
                a.left -= a.left.min(drone_work(r));
            } else if !self.trade[r].disabled {
                self.trade[r].blocked += dt;
            }
        }
        Ok(())
    }
    /// Collect completed work without paying for a batch outside the horizon.
    pub fn finalize(&mut self, frame: Frame<'_>) -> Result<(), String> {
        if !self.valid {
            return Ok(());
        }
        self.finish(frame);
        self.collect_all(frame)
    }
}
