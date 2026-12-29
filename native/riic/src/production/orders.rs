use super::*;
use smallvec::SmallVec;

#[derive(Default, Clone, Copy, Debug)]
struct Buffs {
    proviso: u8,
    tequila: u8,
    official: bool,
    closure: bool,
    pepe: bool,
}

#[derive(Default, Debug)]
pub(crate) struct TradeSkill {
    buffs: Buffs,
    runner: bool,
    tequila_runner: bool,
    pub(super) quality: u8,
    pub id: String,
    name: String,
}
impl TradeSkill {
    pub fn new(game: &GameData, id: Op) -> Self {
        let rank = |high, low| {
            if game.has(id, high) {
                2
            } else {
                u8::from(game.has(id, low))
            }
        };
        let buffs = Buffs {
            proviso: rank("trade_ord_against[010]", "trade_ord_against[000]"),
            tequila: rank("trade_ord_long[010]", "trade_ord_long[000]"),
            official: game.has(id, "trade_ord_spd&wt[000]"),
            pepe: game.has(id, "trade_ord_pepe[000]"),
            closure: game.has(id, "trade_ord_closure[000]"),
        };
        let runner = game.name(id) == "但书";
        let tequila_runner = game.name(id) == "龙舌兰";
        let quality = game.ops[id].quality_hours;
        Self {
            buffs,
            runner,
            tequila_runner,
            quality,
            id: if runner || tequila_runner {
                game.id(id).to_owned()
            } else {
                String::new()
            },
            name: if quality > 0 {
                game.name(id).to_owned()
            } else {
                String::new()
            },
        }
    }
}

#[derive(Copy, Clone, PartialEq, Debug)]
pub(super) enum Mode {
    Normal,
    Pepe,
    Closure,
    Originium,
}
use Mode::*;
impl Mode {
    fn name(self) -> &'static str {
        match self {
            Normal => "gold",
            Pepe => "pepe",
            Closure => "closure",
            Originium => "orundum",
        }
    }
}

#[derive(Copy, Clone, Default, Debug)]
pub(super) struct Reward {
    pub gold: f64,
    pub lmd: f64,
    pub fragment: f64,
    pub orundum: f64,
}
impl Reward {
    pub fn premium(self) -> f64 {
        (self.lmd - self.gold * 500.0).max(0.0) / 500.0
    }
    pub fn costs(self) -> Amounts {
        Amounts::new([(Gold, self.gold), (Fragment, self.fragment)])
    }
}

const MINUTES: [f64; 3] = [144.0, 210.0, 276.0];

/// The workload and distribution stay fixed until this order completes.
#[derive(Copy, Clone, Debug)]
pub(super) struct Order {
    pub number: usize,
    pub mode: Mode,
    pub started: f64,
    pub minutes: f64,
    pub left: f64,
    probabilities: [f64; 3],
    choices: usize,
    sampled: Option<usize>,
}
#[derive(Copy, Clone, Debug)]
pub(super) struct Completed {
    pub base: Order,
    pub time: f64,
    pub reward: Reward,
    kind: &'static str,
}

fn distribution(level: u8, quality: u8, warmup: f64) -> ([f64; 3], usize) {
    let normal = match level {
        1 => [1.0, 0.0, 0.0],
        2 => [0.6, 0.4, 0.0],
        _ => [0.3, 0.5, 0.2],
    };
    let peak = match quality {
        1 => [0.15, 0.3, 0.55],
        2 => [0.05, 0.1, 0.85],
        _ => return (normal, level as usize),
    };
    (
        std::array::from_fn(|i| normal[i] * (1.0 - warmup) + peak[i] * warmup),
        3,
    )
}

fn convert(i: usize, b: Buffs) -> (&'static str, Reward) {
    let mut gold = 2.0 + i as f64;
    let mut lmd = gold * 500.0;
    let kind = if b.official {
        gold = 2.0;
        lmd = 1000.0;
        "uOfficial"
    } else if b.proviso > 0 && gold < 4.0 {
        gold += b.proviso as f64;
        lmd += b.proviso as f64 * 500.0;
        "proviso"
    } else if b.tequila > 0 && gold > 3.0 {
        lmd += if b.tequila == 2 { 500.0 } else { 250.0 };
        "tequila"
    } else {
        "gold"
    };
    (
        kind,
        Reward {
            gold,
            lmd,
            ..Reward::default()
        },
    )
}

impl Order {
    fn new(
        number: usize,
        time: f64,
        mode: Mode,
        level: u8,
        quality: (u8, f64),
        random: Option<f64>,
    ) -> Result<Self, String> {
        let (probabilities, choices) = if mode == Normal {
            distribution(level, quality.0, quality.1)
        } else {
            ([1.0, 0.0, 0.0], 1)
        };
        let sampled = if let Some(choice) = random {
            let mut p = 0.0;
            Some(
                probabilities
                    .iter()
                    .position(|v| {
                        p += v;
                        choice < p - 1e-12
                    })
                    .ok_or("Order distribution does not cover choice")?,
            )
        } else {
            None
        };
        let minutes = match mode {
            Originium if level != 3 => return Err("Orundum orders require level 3".into()),
            Originium => 120.0,
            Pepe => 270.0,
            Closure => 144.0,
            Normal => sampled
                .map(|i| MINUTES[i])
                .unwrap_or_else(|| probabilities.iter().zip(MINUTES).map(|(p, m)| p * m).sum()),
        };
        Ok(Self {
            number,
            started: time,
            minutes,
            mode,
            left: minutes,
            probabilities,
            choices,
            sampled,
        })
    }
    pub fn speed(&self, e: f64) -> f64 {
        if self.mode == Pepe { 1.0 } else { e / 100.0 }
    }
    fn capture(self, buffs: Buffs, time: f64) -> Completed {
        let (mut kind, reward) = match self.mode {
            Normal => {
                if let Some(i) = self.sampled {
                    convert(i, buffs)
                } else {
                    let mut sum = Reward::default();
                    for i in 0..self.choices {
                        let (_, r) = convert(i, buffs);
                        sum.gold += self.probabilities[i] * r.gold;
                        sum.lmd += self.probabilities[i] * r.lmd;
                    }
                    ("expected", sum)
                }
            }
            Pepe => (
                "pepe",
                Reward {
                    lmd: 1000.0,
                    ..Reward::default()
                },
            ),
            Closure => (
                "closure",
                Reward {
                    gold: 2.0,
                    lmd: 1200.0,
                    ..Reward::default()
                },
            ),
            Originium => (
                "orundum",
                Reward {
                    fragment: 2.0,
                    orundum: 20.0,
                    ..Reward::default()
                },
            ),
        };
        if self.sampled.is_none() {
            kind = "expected";
        }
        Completed {
            base: self,
            time,
            reward,
            kind,
        }
    }
}

pub(super) struct OrderId(pub Room, pub usize);
impl serde::Serialize for OrderId {
    fn serialize<S: serde::Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        s.collect_str(&format_args!("{}:{}", ROOM_IDS[self.0], self.1))
    }
}

#[derive(serde::Serialize)]
#[serde(rename_all = "camelCase")]
struct OrderFields {
    probability: f64,
    base_minutes: f64,
    gold_cost: f64,
    lmd_reward: f64,
    fragment_cost: f64,
    orundum_reward: f64,
    efficiency_affected: bool,
    mode: &'static str,
}

#[derive(serde::Serialize)]
#[serde(rename_all = "camelCase")]
struct OrderView {
    #[serde(flatten)]
    fields: OrderFields,
    #[serde(skip_serializing_if = "Option::is_none")]
    expectation_components: Option<SmallVec<[OrderFields; 3]>>,
    kind: &'static str,
    completed_at: f64,
    started_at: f64,
    id: OrderId,
}

impl Completed {
    pub fn view(self, r: Room) -> impl serde::Serialize {
        let base = self.base;
        let fields = |probability: f64, base_minutes: f64, v: Reward| OrderFields {
            probability,
            base_minutes,
            gold_cost: v.gold,
            lmd_reward: v.lmd,
            fragment_cost: v.fragment,
            orundum_reward: v.orundum,
            efficiency_affected: base.mode != Pepe,
            mode: base.mode.name(),
        };
        OrderView {
            fields: fields(
                base.sampled.map_or(1.0, |i| base.probabilities[i]),
                base.minutes,
                self.reward,
            ),
            expectation_components: base.sampled.is_none().then(|| {
                (0..base.choices)
                    .map(|i| {
                        if base.mode == Normal {
                            fields(
                                base.probabilities[i],
                                MINUTES[i],
                                convert(i, Buffs::default()).1,
                            )
                        } else {
                            fields(1.0, base.minutes, self.reward)
                        }
                    })
                    .collect()
            }),
            kind: self.kind,
            completed_at: self.time,
            started_at: base.started,
            id: OrderId(r, base.number),
        }
    }
}

#[derive(Default)]
pub(super) struct Distribution {
    total: f64,
    other: f64,
    gold: [f64; 3],
}
impl Distribution {
    pub fn add(&mut self, order: Order, amount: f64) {
        self.total += amount;
        if order.mode != Normal {
            self.other += amount;
        } else if let Some(i) = order.sampled {
            self.gold[i] += amount;
        } else {
            for i in 0..order.choices {
                self.gold[i] += amount * order.probabilities[i];
            }
        }
    }
    pub fn json(&self, theoretical: bool) -> Value {
        let rows: Vec<_> = self
            .gold
            .iter()
            .enumerate()
            .map(|(i, n)| {
                json!({"gold":i+2,"count":n,
            "ratio":if self.total>0.0{*n/self.total}else{0.0}})
            })
            .collect();
        let mut value = json!({"total":self.total,"other":self.other,"rows":rows});
        if theoretical {
            value["expected"] = true.into();
        }
        value
    }
}

#[derive(Default)]
pub(super) struct Trade {
    pub disabled: bool,
    pub active: Option<Order>,
    pub pending: VecDeque<Completed>,
    pub completed: usize,
    pub collected: usize,
    pub blocked: f64,
    pub limit: usize,
    rng: u32,
}
impl Trade {
    pub fn new(r: Room, seed: Option<u32>) -> Self {
        let rng = ROOM_IDS[r].bytes().fold(seed.unwrap_or(0), |hash, c| {
            (hash ^ c as u32).wrapping_mul(16777619)
        });
        Self {
            rng,
            ..Self::default()
        }
    }
    fn roll(&mut self) -> f64 {
        self.rng = self.rng.wrapping_mul(1664525).wrapping_add(1013904223);
        self.rng as f64 / 4294967296.0
    }
}

type Runners = SmallVec<[Op; WIDTH]>;

impl Production {
    fn effects(&self, r: Room, frame: Frame<'_>, normal: bool) -> (Buffs, Runners) {
        let mut b = Buffs::default();
        let mut runners = Runners::new();
        let level = self.layout.levels[r];
        for id in frame.board.occupants(r).filter(|&id| frame.mood[id] > 0.0) {
            let skill = self.skills[id].buffs;
            b.official |= skill.official;
            b.proviso = b.proviso.max(skill.proviso);
            if level == 3 {
                b.tequila = b.tequila.max(skill.tequila);
            }
            b.closure |= skill.closure;
            b.pepe |= skill.pepe;
        }
        for &id in &frame.runners[slot(r, 0)..slot(r + 1, 0)] {
            if id == NONE {
                continue;
            }
            let s = &self.skills[id];
            b.closure |= s.buffs.closure;
            b.pepe |= s.buffs.pepe;
            if normal && (s.runner || level == 3 && s.tequila_runner) {
                b.proviso = b.proviso.max(s.buffs.proviso);
                b.tequila = b.tequila.max(s.buffs.tequila);
                if !runners.contains(&id) {
                    runners.push(id);
                }
            }
        }
        (b, runners)
    }

    fn quality(&self, r: Room, frame: Frame<'_>) -> Result<(u8, f64), String> {
        let runners = &frame.runners[slot(r, 0)..slot(r + 1, 0)];
        let ideal = runners.iter().any(|&id| id != NONE);
        let mut tailors = Runners::new();
        for s in slot(r, 0)..slot(r + 1, 0) {
            let id = frame.board.slots[s];
            // A backup may move the same runner to a different slot.
            if id != NONE
                && frame.runners[s] == NONE
                && frame.mood[id] > 0.0
                && self.skills[id].quality > 0
            {
                tailors.push(id);
            }
        }
        if tailors.len() > 1 {
            let names = tailors
                .iter()
                .map(|&id| self.skills[id].name.as_str())
                .collect::<Vec<_>>()
                .join("、");
            return Err(format!(
                "{}：暂不支持多名裁缝类干员同时影响订单概率（{names}）；请调整排班后重新演算。",
                ROOM_IDS[r]
            ));
        }
        if !ideal {
            return Ok((frame.eval[r].quality, frame.eval[r].quality_warmup));
        }
        let Some(&id) = tailors.first() else {
            return Ok((0, 1.0));
        };
        let cap = self.skills[id].quality;
        Ok((
            if cap == 5 { 2 } else { 1 },
            ((frame.time - frame.entered[id]).floor().max(0.0) / (cap as f64)).min(1.0),
        ))
    }

    pub(super) fn open_work(&mut self, frame: Frame<'_>) -> Result<(), String> {
        for i in 0..self.manufactures.len() {
            self.fund(self.manufactures[i], frame.time);
        }
        for i in 0..self.trades.len() {
            let r = self.trades[i];
            let t = &self.trade[r];
            if !self.staffed[r] || t.disabled || t.active.is_some() || t.pending.len() >= t.limit {
                continue;
            }
            let (b, _) = self.effects(r, frame, false);
            let mode = if self.products[r] == Product::Orundum {
                Originium
            } else if b.pepe {
                Pepe
            } else if b.closure {
                Closure
            } else {
                Normal
            };
            let quality = if mode == Normal {
                self.quality(r, frame)?
            } else {
                (0, 1.0)
            };
            if mode == Pepe && self.config.drone_target == "trading" {
                self.diagnostics.add(
                    "PEPE_DRONE_UNVERIFIED",
                    format!(
                        "{}：佩佩订单无人机加速未核实；保留无人机库存，不计加速",
                        ROOM_IDS[r]
                    ),
                );
            }
            let random = (!self.theoretical).then(|| self.trade[r].roll());
            #[cfg(feature = "trace")]
            if random.is_some() {
                eprintln!(
                    "{}",
                    serde_json::json!({"room": ROOM_IDS[r], "draw": self.trade[r].rng})
                );
            }
            let order = match Order::new(
                self.trade[r].completed + 1,
                frame.time,
                mode,
                self.layout.levels[r],
                quality,
                random,
            ) {
                Ok(order) => order,
                Err(message) => {
                    self.trade[r].disabled = true;
                    self.unsupported(
                        "ORDER_DISTRIBUTION_UNSUPPORTED",
                        format!("{}：Error: {message}", ROOM_IDS[r]),
                    );
                    continue;
                }
            };
            self.trade[r].active = Some(order);
            self.record(frame.time, r, Action::Started(order.number));
        }
        Ok(())
    }

    pub(super) fn reward(&self, r: Room, order: Order, frame: Frame<'_>) -> Reward {
        order
            .capture(self.effects(r, frame, order.mode == Normal).0, frame.time)
            .reward
    }
    pub(super) fn finish(&mut self, frame: Frame<'_>) {
        for i in 0..self.trades.len() {
            let r = self.trades[i];
            let Some(order) = self.trade[r].active.filter(|a| a.left <= EPS) else {
                continue;
            };
            let (b, runners) = self.effects(r, frame, order.mode == Normal);
            if !runners.is_empty() {
                self.event_count += 1;
                if self.full {
                    self.log.ideal(
                        frame.time,
                        r,
                        order.number,
                        runners.iter().map(|&id| self.skills[id].id.as_str()),
                    );
                }
            }
            let done = order.capture(b, frame.time);
            self.trade[r].pending.push_back(done);
            self.trade[r].completed += 1;
            self.trade[r].active = None;
            self.physical.completed[Lmd] += done.reward.lmd;
            if frame.time <= self.config.warmup {
                self.warmup_required[Gold] += done.reward.gold;
                self.warmup_required[Fragment] += done.reward.fragment;
            } else if !self.theoretical {
                self.distribution.add(order, 1.0);
                if self.config.potential {
                    self.output_order(done.reward);
                }
            }
            self.event_count += 1;
            if self.full {
                self.log.order(frame.time, r, done, false);
            }
        }
    }

    fn output_order(&mut self, v: Reward) {
        self.virtual_gold += v.premium();
        self.order_gold += v.gold;
        self.order_fragments += v.fragment;
        self.order_orundum += v.orundum;
    }

    pub(super) fn collect_orders(&mut self, r: Room, time: f64, limit: usize) -> bool {
        let mut accepted = false;
        for _ in 0..limit {
            let Some(&done) = self.trade[r].pending.front() else {
                break;
            };
            let v = done.reward;
            let delta = Amounts::new([
                (Gold, if self.config.potential { 0.0 } else { -v.gold }),
                (
                    Fragment,
                    if self.config.potential {
                        0.0
                    } else {
                        -v.fragment
                    },
                ),
                (Lmd, v.lmd),
                (Orundum, v.orundum),
            ]);
            if !self.transact(time, delta, Reason::Order(r, done.base.number)) {
                break;
            }
            self.received(time, delta);
            self.materials[Gold] += v.gold;
            self.materials[Fragment] += v.fragment;
            if self.observed && done.time <= self.config.warmup {
                self.carried[Lmd] += v.lmd;
                self.carried[Orundum] += v.orundum;
            }
            if time > self.config.warmup
                && done.time > self.config.warmup
                && !self.config.potential
                && !self.theoretical
            {
                self.output_order(v);
            }
            self.trade[r].pending.pop_front();
            self.trade[r].collected += 1;
            accepted = true;
            self.event_count += 1;
            if self.full {
                self.log.order(time, r, done, true);
            }
        }
        accepted
    }
}
