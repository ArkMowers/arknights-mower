use super::*;

pub(super) struct Reservation {
    pub remaining: f64,
    work_per_drone: f64,
    formula: Formula,
    costs: Amounts,
}
#[derive(Default)]
pub(super) struct Expected {
    initialized: bool,
    balances: Amounts,
    pub output: Amounts,
    pub premium: f64,
    pub costs: Amounts,
    pub recycle: f64,
    pub generated: f64,
    pub allocated: f64,
    pub unallocated: f64,
    pub lost: f64,
    pub switched: f64,
    pub reserved: VecDeque<Reservation>,
    warmup_paid: Amounts,
}

impl Expected {
    fn limit(&self, config: &Settings, mut work: f64, costs: Amounts, trade: bool) -> f64 {
        if config.potential || config.debt {
            return work;
        }
        for (r, x) in costs.iter() {
            if x > 0.0 && !(trade && r == Gold && config.gold_debt) {
                work = work.min(self.balances[r].max(0.0) / x);
            }
        }
        work.max(0.0)
    }
    fn manufactured(&mut self, c: &Settings, f: Formula, minutes: f64, record: bool) -> f64 {
        let batches = self.limit(c, minutes / f.minutes, f.costs, false);
        let amount = f.quantity(batches);
        if record {
            self.output[f.resource] += amount;
        }
        for (r, x) in f.costs.iter() {
            if record {
                self.costs[r] += x * batches;
            }
            self.balances[r] -= x * batches;
        }
        self.balances[f.resource] += amount;
        batches * f.minutes
    }
}
impl Production {
    pub(super) fn ensure_expected(&mut self) {
        if self.expected.initialized {
            return;
        }
        self.expected.initialized = true;
        self.expected.balances = self.physical.balances;
        // Manufacturing is paid up front. Return the unused fraction to continuous work.
        for &r in &self.manufactures {
            if !self.machine[r].paid {
                continue;
            }
            let f = Formula::of(self.products[r]);
            for (k, v) in f.costs.iter() {
                self.expected.balances[k] += v * self.machine[r].left / f.minutes;
            }
        }
    }
    pub(super) fn reserve(&mut self, f: Formula, work: f64, count: f64) {
        let x = &mut self.expected;
        let batches = x.limit(&self.config, work / f.minutes, f.costs, false);
        let mut costs = Amounts::default();
        for (k, v) in f.costs.iter() {
            x.balances[k] -= v * batches;
            costs[k] = v * batches / count;
        }
        x.reserved.push_back(Reservation {
            remaining: count,
            work_per_drone: batches * f.minutes / count,
            formula: f,
            costs,
        });
    }
    pub(super) fn reserve_warmup_orders(&mut self, frame: Frame<'_>) {
        if !self.expected.initialized {
            return;
        }
        let mut required = self.warmup_required;
        for &r in &self.trades {
            if let Some(order) = self.trade[r]
                .active
                .filter(|o| o.started < self.config.warmup)
            {
                let v = self.reward(r, order, frame);
                let fraction = (1.0 - order.left / order.minutes).clamp(0.0, 1.0);
                required[Gold] += fraction * v.gold;
                required[Fragment] += fraction * v.fragment;
            }
        }
        for k in [Gold, Fragment] {
            self.expected.balances[k] -= (required[k] - self.expected.warmup_paid[k]).max(0.0);
        }
    }
    fn credit_trade(&mut self, r: Room, work: f64, frame: Frame<'_>, record: bool) -> f64 {
        let Some(order) = self.trade[r].active else {
            return 0.0;
        };
        if work <= 0.0 {
            return 0.0;
        }
        let reward = self.reward(r, order, frame);
        let x = &mut self.expected;
        let part = x.limit(&self.config, work / order.minutes, reward.costs(), true);
        if record {
            x.output[Lmd] += part * reward.lmd;
            x.output[Orundum] += part * reward.orundum;
            x.premium += part * reward.premium();
            self.distribution.add(order, part);
        }
        for (k, v) in reward.costs().iter() {
            if record {
                x.costs[k] += part * v;
            } else {
                x.warmup_paid[k] += part * v;
            }
            x.balances[k] -= part * v;
        }
        x.balances[Lmd] += part * reward.lmd;
        x.balances[Orundum] += part * reward.orundum;
        part * order.minutes
    }

    /// Settle reserved work before ordinary acceleration. Only generated capacity
    /// belongs to this interval, even when a recipe switch used it earlier.
    fn allocate(&mut self, count: f64, frame: Frame<'_>, record: bool) {
        let mut available = count;
        let mut allocated = 0.0;
        let mut lost = 0.0;
        let x = &mut self.expected;
        while available > EPS {
            let Some(q) = x.reserved.front_mut() else {
                break;
            };
            let n = available.min(q.remaining);
            let work = n * q.work_per_drone;
            let amount = q.formula.quantity(work / q.formula.minutes);
            x.balances[q.formula.resource] += amount;
            if record {
                x.output[q.formula.resource] += amount;
                for (r, v) in q.costs.iter() {
                    x.costs[r] += v * n;
                }
            }
            allocated += work / 3.0;
            lost += n - work / 3.0;
            q.remaining -= n;
            available -= n;
            if q.remaining <= EPS {
                x.reserved.pop_front();
            }
        }
        let switched = allocated;
        if available > EPS
            && let Some(r) = self.target(frame)
        {
            let work = if self.layout.kinds[r] == Kind::Trading {
                self.credit_trade(r, available * 3.0, frame, record)
            } else {
                self.expected.manufactured(
                    &self.config,
                    Formula::of(self.products[r]),
                    available * 3.0,
                    record,
                )
            };
            allocated += work / 3.0;
        }
        if record {
            let x = &mut self.expected;
            x.generated += count;
            x.allocated += allocated;
            x.switched += switched;
            x.lost += lost.max(0.0);
            x.unallocated += (count - allocated - lost).max(0.0);
        }
    }

    pub(super) fn observe_expected(
        &mut self,
        dt: f64,
        frame: Frame<'_>,
        generated: f64,
        external: Amounts,
    ) {
        self.ensure_expected();
        let record = frame.time >= self.config.warmup - EPS;
        for (r, x) in external.iter() {
            self.expected.balances[r] += x;
        }
        for &r in &self.manufactures {
            let m = self.machine[r];
            if self.staffed[r] && m.paid {
                let work = m.left.min(dt * 60.0 * frame.eval[r].efficiency / 100.0);
                self.expected.manufactured(
                    &self.config,
                    Formula::of(self.products[r]),
                    work,
                    record,
                );
            }
        }
        for i in 0..self.trades.len() {
            let r = self.trades[i];
            if self.staffed[r]
                && let Some(a) = self.trade[r].active
            {
                self.credit_trade(
                    r,
                    a.left.min(dt * 60.0 * a.speed(frame.eval[r].efficiency)),
                    frame,
                    record,
                );
            }
        }
        self.allocate(generated, frame, record);
    }
}
