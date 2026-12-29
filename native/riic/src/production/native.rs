use super::*;

pub(super) const DRONE_CAPACITY: f64 = 250.0;
pub(super) const RECYCLE_HOURS: f64 = 48.0;

#[derive(Default, Clone, Copy)]
pub(super) struct Drones {
    pub stock: f64,
    pub consumed: f64,
    pub generated: f64,
    pub overflow: f64,
}
pub(super) struct Recycle {
    pub capacity: usize,
    pub completed: usize,
    pub pending: usize,
    pub opening: usize,
    pub left: f64,
    pub blocked: f64,
}
impl Recycle {
    pub fn new(level: u8) -> Self {
        Self {
            capacity: [0, 5, 10, 10][level as usize],
            completed: 0,
            pending: 0,
            opening: 0,
            left: RECYCLE_HOURS,
            blocked: 0.0,
        }
    }
    pub fn next(&self, efficiency: f64) -> f64 {
        if self.pending >= self.capacity || efficiency <= 0.0 {
            f64::INFINITY
        } else {
            self.left / (efficiency / 100.0)
        }
    }
    pub fn work(&mut self, mut dt: f64, efficiency: f64) -> f64 {
        if self.capacity == 0 {
            return 0.0;
        }
        let speed = efficiency / 100.0;
        let prev = (self.completed, self.left);
        while dt > 1e-10 {
            if self.pending >= self.capacity {
                self.blocked += dt;
                break;
            }
            if speed <= 0.0 {
                break;
            }
            let step = dt.min(self.left / speed);
            self.left -= step * speed;
            dt -= step;
            if self.left <= EPS {
                self.completed += 1;
                self.pending += 1;
                self.left = RECYCLE_HOURS;
            }
        }
        (self.completed - prev.0) as f64 + (prev.1 - self.left) / RECYCLE_HOURS
    }
}

impl Production {
    pub(super) fn generate(&mut self, n: f64, time: f64) {
        let d = &mut self.drones;
        let accepted = n.min(DRONE_CAPACITY - d.stock);
        let previous = d.stock;
        d.stock += accepted;
        d.generated += n;
        d.overflow = d.overflow + n - accepted;
        let change = d.stock - previous;
        if change > 0.0 {
            self.transact(
                time,
                Amounts::new([(Drone, change)]),
                Reason::Fixed("drone-generated"),
            );
        }
    }
    pub(super) fn spend(
        &mut self,
        n: usize,
        time: f64,
        reason: &'static str,
    ) -> Result<(), String> {
        if n > self.drone_count() {
            return Err("Invalid drone spend".into());
        }
        self.drones.stock = (self.drones.stock - n as f64).max(0.0);
        self.drones.consumed += n as f64;
        self.transact(
            time,
            Amounts::new([(Drone, -(n as f64))]),
            Reason::Fixed(reason),
        );
        Ok(())
    }
    pub fn drone_count(&self) -> usize {
        (self.drones.stock + EPS).floor() as usize
    }
    pub fn pending_recycle_items(&self) -> usize {
        self.recycle.pending
    }
    pub fn pending_trade_orders(&self, room: Option<Room>) -> usize {
        self.trades
            .iter()
            .filter(|&&r| room.is_none_or(|id| r == id))
            .map(|&r| self.trade[r].pending.len())
            .sum()
    }
    pub fn pending_manufacturing_items(&self) -> usize {
        self.manufactures
            .iter()
            .map(|&r| self.machine[r].pending)
            .sum()
    }
    pub fn remaining_seconds(&self, r: Room, frame: Frame<'_>) -> Result<f64, String> {
        if self.layout.kinds.get(r) != Some(&Kind::Trading) {
            return Err("Native trade facility is unavailable".into());
        }
        let Some(a) = self.trade[r].active else {
            return Ok(0.0);
        };
        let speed = a.speed(frame.eval[r].efficiency);
        if speed <= 0.0 {
            return Err("Native trade timer is unavailable".into());
        }
        Ok((a.left / speed * 60.0).max(0.0))
    }
    pub fn trade_drone_available(&self, r: Room) -> bool {
        self.staffed.get(r) == Some(&true)
            && self.products[r] != Product::Orundum
            && self.trade[r]
                .active
                .is_some_and(|a| !matches!(a.mode, Mode::Pepe | Mode::Originium))
    }
    pub fn trade_required_drones(&self, r: Room) -> usize {
        if !self.trade_drone_available(r) {
            return 0;
        }
        ((self.trade[r].active.unwrap().left - EPS).max(0.0) / 3.0).ceil() as usize
    }
    pub fn manufacture_drone_maximum(&self, r: Room) -> usize {
        if self.layout.kinds.get(r) != Some(&Kind::Manufacture)
            || !self.staffed[r]
            || !self.machine[r].paid
        {
            return 0;
        }
        let m = self.machine[r];
        let f = Formula::of(self.products[r]);
        let batches = if m.switch.is_some() {
            1
        } else {
            ((m.capacity - m.pending as f64 * f.weight + EPS) / f.weight).floor() as usize
        };
        if batches == 0 {
            return 0;
        }
        let minutes = m.left + (batches - 1) as f64 * f.minutes;
        self.drone_count()
            .min(((minutes - EPS).max(0.0) / 3.0).ceil() as usize)
    }
    pub fn spend_manufacturing_drones(
        &mut self,
        r: Room,
        count: usize,
        frame: Frame<'_>,
    ) -> Result<(), String> {
        if self.layout.kinds.get(r) != Some(&Kind::Manufacture)
            || count > self.manufacture_drone_maximum(r)
        {
            return Err("Native manufacture drone selection exceeds available work".into());
        }
        if count == 0 {
            return Ok(());
        }
        let time = frame.time;
        self.spend(count, time, "native-manufacture-drone")?;
        let mut work = count as f64 * 3.0;
        while work > EPS {
            self.fund(r, time);
            let consumed = self.work(r, work);
            work -= consumed;
            self.fund(r, time);
            if consumed == 0.0 || !self.machine[r].paid {
                break;
            }
        }
        if work > EPS {
            self.record(time, r, Action::UnusedMinutes(work));
        }
        self.record(time, r, Action::ManufactureDrone(count));
        Ok(())
    }
    pub fn spend_trade_drones(
        &mut self,
        r: Room,
        count: usize,
        frame: Frame<'_>,
    ) -> Result<(), String> {
        if !self.trade_drone_available(r) {
            return Err("Native trade drone acceleration is unavailable".into());
        }
        self.spend(count, frame.time, "native-trade-drone")?;
        let a = self.trade[r].active.as_mut().unwrap();
        a.left -= (count as f64 * 3.0).min(a.left);
        self.record(frame.time, r, Action::TradeDrone(count));
        self.finish(frame);
        self.open_work(frame)
    }
    pub fn accept_order(&mut self, r: Room, frame: Frame<'_>) -> Result<bool, String> {
        if self.layout.kinds.get(r) != Some(&Kind::Trading) {
            return Err("Native trade facility is unavailable".into());
        }
        self.finish(frame);
        let accepted = self.collect_orders(r, frame.time, 1);
        self.open_work(frame)?;
        Ok(accepted)
    }
    pub fn collect_trade_orders(&mut self, frame: Frame<'_>) -> Result<(), String> {
        self.finish(frame);
        for i in 0..self.trades.len() {
            self.collect_orders(self.trades[i], frame.time, usize::MAX);
        }
        self.open_work(frame)
    }
    pub fn collect_manufacturing_items(&mut self, frame: Frame<'_>) -> Result<(), String> {
        self.finish(frame);
        for i in 0..self.manufactures.len() {
            self.collect_factory(self.manufactures[i], frame.time);
        }
        self.open_work(frame)
    }
    pub fn collect_recycle_items(&mut self, frame: Frame<'_>) -> Result<(), String> {
        let n = std::mem::take(&mut self.recycle.pending);
        if n > 0 {
            self.record(frame.time, RECYCLE, Action::Recycle(n));
        }
        Ok(())
    }
}
