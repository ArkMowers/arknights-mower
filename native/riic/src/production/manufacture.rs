use super::*;

#[derive(Default, Clone, Copy, Debug)]
pub(super) struct Manufacture {
    pub capacity: f64,
    pub pending: usize,
    pub lifetime: usize,
    pub opening: usize,
    pub carried: usize,
    pub left: f64,
    pub paid: bool,
    pub blocked: f64,
    pub unfunded: f64,
    pub switch: Option<Switch>,
}
#[derive(Clone, Copy, Debug)]
pub(super) struct Switch {
    pub target: Product,
    pub accelerated: bool,
    pub ready: Option<f64>,
}

#[derive(Clone, Copy)]
pub(super) struct Formula {
    pub resource: Resource,
    pub minutes: f64,
    pub weight: f64,
    pub costs: Amounts,
}
impl Formula {
    pub fn of(product: Product) -> Self {
        let (resource, minutes, weight, costs) = match product {
            Product::Exp => (Exp, 180.0, 5.0, Amounts::default()),
            Product::Gold => (Gold, 72.0, 2.0, Amounts::default()),
            Product::Fragment => (
                Fragment,
                60.0,
                3.0,
                Amounts::new([(Orirock, 2.0), (Lmd, 1600.0)]),
            ),
            Product::FragmentDevice => (
                Fragment,
                60.0,
                3.0,
                Amounts::new([(Device, 1.0), (Lmd, 1000.0)]),
            ),
            _ => unreachable!("Unvalidated manufacture product"),
        };
        Self {
            resource,
            minutes,
            weight,
            costs,
        }
    }
    pub fn quantity(self, count: f64) -> f64 {
        if self.resource == Exp {
            count * 1000.0
        } else {
            count
        }
    }
    pub fn name(self) -> &'static str {
        match self.resource {
            Exp => "exp",
            Gold => "gold",
            _ => "fragment",
        }
    }
}
pub(super) fn valid_recipe(p: Product) -> bool {
    matches!(p, Product::Gold | Product::Exp) || p.fragment()
}

impl Manufacture {
    pub fn new(p: Product) -> Self {
        Self {
            left: Formula::of(p).minutes,
            ..Self::default()
        }
    }
    pub fn full(self, f: Formula) -> bool {
        !self.paid && (self.pending + 1) as f64 * f.weight > self.capacity + EPS
    }
}

#[derive(Clone)]
pub(super) struct SwitchSettings {
    pub enabled: bool,
    max: usize,
    grandet: bool,
    use_when_leaving: bool,
    direct: bool,
    loss: f64,
    wait: f64,
}
impl SwitchSettings {
    pub fn parse(v: &Value) -> Result<Self, String> {
        let boolean = |key: &str, base: bool| v[key].as_bool().unwrap_or(base);
        let integer = |key: &str, base: f64, limit: f64| -> Result<f64, String> {
            match v.get(key) {
                None => Ok(base),
                Some(n) => n
                    .as_f64()
                    .filter(|x| x.fract() == 0.0 && *x >= 0.0 && *x <= limit)
                    .ok_or_else(|| format!("Invalid product_switching.{key}")),
            }
        };
        let grandet = boolean("grandet_mode", true);
        let wait = integer("waiting_seconds", 2.0, 60.0)? / 3600.0;
        Ok(Self {
            enabled: boolean("enable", false),
            grandet,
            max: integer("max_drones_per_switch", 0.0, 200.0)? as usize,
            use_when_leaving: boolean("use_drones_when_leaving_orirock", true),
            direct: boolean("direct_when_drones_insufficient", false),
            loss: integer("drone_loss_seconds", 30.0, 180.0)?,
            wait: if grandet { wait } else { 0.0 },
        })
    }
    fn plan(&self, seconds: f64, old: Product, new: Product) -> (usize, bool) {
        if self.grandet && !self.use_when_leaving && old.fragment() && !new.fragment() {
            return (0, true);
        }
        let mut n = (seconds / 180.0).floor() as usize;
        let remainder = seconds % 180.0;
        if remainder > 1e-6
            && 180.0 - remainder <= (if self.grandet { self.loss } else { 180.0 }) + 1e-6
        {
            n += 1;
        }
        (if self.max > 0 { n.min(self.max) } else { n }, false)
    }
}

impl Production {
    pub(super) fn fund(&mut self, r: Room, time: f64) {
        let m = self.machine[r];
        if !self.staffed[r] || m.paid || m.switch.is_some() {
            return;
        }
        let f = Formula::of(self.products[r]);
        if m.full(f) {
            return;
        }
        if !f.costs.empty() {
            let mut delta = Amounts::default();
            for (k, x) in f.costs.iter() {
                delta[k] = -x;
            }
            if self.config.potential {
                self.event_count += 1;
                if self.full {
                    self.log.cost(time, r, delta);
                }
                if time >= self.config.warmup {
                    for (k, x) in f.costs.iter() {
                        self.potential_costs[k] += x;
                    }
                }
            } else if !self.transact(time, delta, Reason::Start(r)) {
                return;
            }
            for (k, x) in f.costs.iter() {
                self.materials[k] += x;
            }
        }
        self.machine[r].paid = true;
        self.machine[r].left = f.minutes;
    }
    /// Apply at most one paid batch. Excess drone work can fund the next batch.
    pub(super) fn work(&mut self, r: Room, minutes: f64) -> f64 {
        let m = &mut self.machine[r];
        if !m.paid {
            return 0.0;
        }
        let used = m.left.min(minutes);
        m.left -= used;
        if m.left <= EPS {
            let f = Formula::of(self.products[r]);
            m.pending += 1;
            m.lifetime += 1;
            self.physical.completed[f.resource] += f.quantity(1.0);
            m.left = f.minutes;
            m.paid = false;
        }
        used
    }
    pub(super) fn collect_factory(&mut self, r: Room, time: f64) {
        let m = self.machine[r];
        if m.pending == 0 {
            return;
        }
        let f = Formula::of(self.products[r]);
        let delta = Amounts::new([(f.resource, f.quantity(m.pending as f64))]);
        self.transact(time, delta, Reason::Collect(r));
        self.received(time, delta);
        if m.carried > 0 {
            self.carried[f.resource] += f.quantity(m.carried as f64);
            self.machine[r].carried = 0;
        }
        self.machine[r].pending = 0;
    }
    fn change(&mut self, r: Room, target: Product, time: f64, direct: bool) {
        let old = self.products[r];
        if self.layout.kinds[r] == Kind::Manufacture {
            let m = self.machine[r];
            if direct && m.paid {
                self.record(
                    time,
                    r,
                    Action::Cancelled(old, target, Formula::of(old).minutes - m.left),
                );
            }
            self.collect_factory(r, time);
            self.machine[r].left = Formula::of(target).minutes;
            self.machine[r].paid = false;
            self.machine[r].switch = None;
        }
        self.products[r] = target;
        self.record(time, r, Action::Switched(old, target));
    }

    /// All rooms share the same drone stock. Check the entire request before spending.
    pub(super) fn synchronize_products(&mut self, frame: Frame<'_>) -> Result<(), String> {
        if !self.config.switching.enabled {
            return Ok(());
        }
        let time = frame.time;
        let mut plans = smallvec::SmallVec::<[(Room, usize, bool, Product); 9]>::new();
        let mut required = 0;
        for i in 0..self.manufactures.len() {
            let r = self.manufactures[i];
            let target = frame.desired[r];
            let m = &mut self.machine[r];
            if target == Product::None || target == self.products[r] {
                m.switch = None;
                continue;
            }
            if !valid_recipe(target) {
                m.switch = None;
                self.unsupported(
                    "PRODUCT_SWITCH_UNSUPPORTED",
                    format!("{}：切换目标配方未知", ROOM_IDS[r]),
                );
                continue;
            }
            if m.switch.is_none_or(|s| s.target != target) {
                m.switch = Some(Switch {
                    target,
                    accelerated: false,
                    ready: None,
                });
            }
            let s = m.switch.as_mut().unwrap();
            if !m.paid {
                let ready = *s.ready.get_or_insert(
                    time + if s.accelerated {
                        self.config.switching.wait
                    } else {
                        0.0
                    },
                );
                if time >= ready - EPS {
                    self.change(r, target, time, false);
                }
            } else if self.staffed[r] && !s.accelerated {
                let (n, natural) =
                    self.config
                        .switching
                        .plan(m.left * 60.0, self.products[r], target);
                required += n;
                plans.push((r, n, natural, target));
            }
        }
        let insufficient = !self.theoretical && required > self.drone_count();
        for (r, n, natural, target) in plans {
            if insufficient && !natural {
                if self.config.switching.direct {
                    self.change(r, target, time, true);
                }
                continue;
            }
            self.machine[r].switch.as_mut().unwrap().accelerated = true;
            if n > 0 {
                if self.theoretical {
                    self.ensure_expected();
                } else {
                    self.spend(n, time, "product-switch-drone")?;
                }
                let f = Formula::of(self.products[r]);
                let work = self.work(r, n as f64 * 3.0);
                if self.theoretical {
                    self.reserve(f, work, n as f64);
                }
                let action = if self.theoretical {
                    Action::Reserved(n)
                } else {
                    Action::SwitchDrone(n)
                };
                self.record(time, r, action);
                let lost = n as f64 * 3.0 - work;
                if lost > EPS {
                    self.record(time, r, Action::LostMinutes(lost));
                }
            }
            if !self.machine[r].paid {
                let ready = time + self.config.switching.wait;
                self.machine[r].switch.as_mut().unwrap().ready = Some(ready);
                if time >= ready - EPS {
                    self.change(r, target, time, false);
                }
            }
        }
        for i in 0..self.trades.len() {
            let r = self.trades[i];
            let target = frame.desired[r];
            if target == Product::None || target == self.products[r] {
                continue;
            }
            if !matches!(target, Product::Money | Product::Orundum) || self.layout.levels[r] < 3 {
                self.unsupported(
                    "PRODUCT_SWITCH_UNSUPPORTED",
                    format!(
                        "{}：贸易订单类型切换需要三级设施及有效订单类型",
                        ROOM_IDS[r]
                    ),
                );
                continue;
            }
            self.change(r, target, time, false);
        }
        Ok(())
    }
}
