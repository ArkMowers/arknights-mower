//! Distinguish physical presence, an awake provider, and an empty bed.
use super::*;

#[derive(Copy, Clone)]
pub(super) struct View<'a> {
    pub book: &'a SkillBook,
    pub game: &'a GameData,
    pub layout: &'a Layout,
    pub board: &'a Board,
    pub mood: &'a [f64],
}
impl<'a> View<'a> {
    pub fn provider(self, op: Op) -> Provider {
        self.book.profiles[op].provider
    }
    pub fn tag(self, op: Op, tag: Tag) -> bool {
        self.book.profiles[op].tags & (1 << tag as u32) != 0
    }
    pub fn skills(self, op: Op, r: Room) -> impl Iterator<Item = (&'a Skill, &'a Buff)> + 'a {
        let kind = self.layout.kinds[r];
        self.game.ops[op]
            .skills
            .iter()
            .zip(&self.book.profiles[op].buffs)
            .filter(move |(_, buff)| buff.kind == kind)
    }
    pub fn present(self, r: Room) -> impl DoubleEndedIterator<Item = Op> + Clone + 'a {
        self.board.occupants(r).filter(move |&op| {
            op < self.game.real_count && (r != RECYCLE || self.layout.levels[r] > 0)
        })
    }
    pub fn awake(self, r: Room) -> impl DoubleEndedIterator<Item = Op> + Clone + 'a {
        self.present(r)
            .filter(move |&op| dorm(r) || self.mood[op] > 0.)
    }
    pub fn room_has(self, r: Room, id: &str) -> bool {
        self.awake(r).any(|op| self.game.id(op) == id)
    }
    pub fn count(self, r: Room, tag: Tag) -> usize {
        self.present(r).filter(|&op| self.tag(op, tag)).count()
    }
    pub fn offices(self) -> f64 {
        self.layout.levels[CONTACT].saturating_sub(1) as f64
    }
    pub fn product(self, r: Room) -> Product {
        let p = self.board.products[r];
        let p = if p == Product::None {
            self.layout.products[r]
        } else {
            p
        };
        if p.fragment() { Product::Fragment } else { p }
    }
    pub fn dorm_count(self) -> usize {
        self.board.slots[slot(DORM, 0)..slot(OUTPUT, 0)]
            .iter()
            .filter(|&&op| op != NONE)
            .count()
    }
    pub fn dorm_levels(self) -> f64 {
        self.layout.levels[DORM..OUTPUT]
            .iter()
            .map(|&n| n as f64)
            .sum()
    }
    pub fn enthusiasm(self) -> f64 {
        let mut n = 0.;
        for op in self.awake(CENTRAL) {
            n += match self.game.id(op) {
                "char_4186_tmoris" | "char_4185_amoris" => 10.,
                "char_4183_mortis" => 20.,
                "char_4184_dolris" => self.dorm_count() as f64,
                _ => 0.,
            }
        }
        n
    }
    pub fn fireworks(self) -> f64 {
        let mut n = 0.;
        for op in self.awake(CENTRAL) {
            n += match self.provider(op) {
                Provider::Ling if self.mood[op] > 12. => 15.,
                Provider::Dusk if self.mood[op] <= 12. => 15.,
                Provider::Chongyue => {
                    (0..ROOMS)
                        .filter(|&r| !dorm(r))
                        .flat_map(|r| self.awake(r))
                        .filter(|&op| self.tag(op, Sui))
                        .count()
                        .min(5) as f64
                        * 5.
                }
                _ => 0.,
            };
        }
        if self
            .awake(CONTACT)
            .any(|op| self.provider(op) == Provider::Mulberry)
        {
            n += self.offices() * 10.;
        }
        if (OUTPUT..ROOMS).any(|r| {
            self.layout.kinds[r] == Kind::Trading
                && self
                    .awake(r)
                    .any(|op| self.provider(op) == Provider::MrNothing)
        }) {
            n += self.dorm_count() as f64;
        }
        n
    }
}

#[derive(Debug, Default, Clone)]
pub(super) struct Global {
    pub control: ControlEffects,
    pub thought: f64,
    pub resonance: f64,
    pub effective_power: f64,
    pub trading: f64,
    pub physical_power: f64,
    pub manufacture: f64,
    pub robots: f64,
    pub platforms: f64,
    pub lines: f64,
    pub cuisine: f64,
    pub fireworks: f64,
    pub sui_facilities: usize,
    pub elite_facilities: usize,
    pub catnip: f64,
    pub drink: f64,
    pub workers: [u8; 32],
    pub hunters: f64,
    pub bubble_traders: f64,
    pub wares: usize,
    pub manufacture_bonus: f64,
    pub trade_bonus: f64,
    pub dorm_bonus: f64,
    pub elite_dorm_bonus: f64,
    pub dream_level: f64,
    pub justice: bool,
    pub makoto: bool,
    pub gummy: bool,
    pub toledo: bool,
    pub ulpianus: bool,
    pub ines: bool,
    pub w: bool,
}
impl Global {
    pub fn count(&self, tag: Tag) -> usize {
        self.workers[tag as usize] as usize
    }
    pub fn derive(v: View<'_>) -> Self {
        use Provider::*;
        let mut active_sui = 0usize;
        let mut chongyue = false;
        let mut g = Self {
            robots: v
                .layout
                .levels
                .iter()
                .map(|&n| n as f64)
                .sum::<f64>()
                .min(64.),
            ..Self::default()
        };
        let mut perception = 0.;
        let mut rosmontis = false;
        let mut ebenholz = false;
        let mut greyy = NONE;
        let mut platform_rooms = 0u32;
        let mut lancet = false;
        let mut pozemka = false;
        let mut kirara = None;
        let mut products = 0u8;
        let dorm_count = v.dorm_count() as f64;
        let game = v.game;
        for r in 0..ROOMS {
            let kind = v.layout.kinds[r];
            let level = v.layout.levels[r] as f64;
            let mut listed = 0u32;
            match kind {
                Kind::Manufacture => {
                    g.manufacture += 1.;
                    if v.product(r) == Product::Gold {
                        g.lines += 1.;
                    }
                    products |= 1 << v.product(r) as u8;
                }
                Kind::Trading => g.trading += 1.,
                Kind::Power => g.physical_power += 1.,
                _ => {}
            }
            for op in v.present(r) {
                let mut bits = v.book.profiles[op].tags;
                listed |= bits;
                while bits != 0 {
                    let bit = bits.trailing_zeros() as usize;
                    g.workers[bit] += 1;
                    bits &= bits - 1;
                }
                let provider = v.provider(op);
                let awake = dorm(r) || v.mood[op] > 0.;
                if r == CENTRAL && awake {
                    g.control.include(v.book.profiles[op].effects);
                }
                if awake && !dorm(r) && v.tag(op, Sui) {
                    active_sui += 1;
                }
                match provider {
                    Ulpianus => g.ulpianus = true,
                    Vigil => g.toledo = true,
                    Ines if !dorm(r) => g.ines = true,
                    W if !dorm(r) => g.w = true,
                    _ => {}
                }
                match kind {
                    Kind::Manufacture => {
                        if v.tag(op, Abyssal) {
                            g.hunters += 1.;
                        }
                        if provider == Makoto {
                            g.makoto = true;
                        }
                        if awake && provider == Rosmontis {
                            rosmontis = true;
                            perception += dorm_count;
                        }
                    }
                    Kind::Trading => {
                        if provider == Gummy {
                            g.gummy = true;
                        }
                        if v.tag(op, BubbleHunter) {
                            g.bubble_traders += 1.;
                        }
                        if awake {
                            match provider {
                                MrNothing => g.fireworks += dorm_count,
                                Ebenholz => {
                                    ebenholz = true;
                                    perception += dorm_count;
                                }
                                Pozemka => pozemka = true,
                                Kirara => {
                                    kirara = Some(if game.has(op, "trade_ord_line_gold[010]") {
                                        2.
                                    } else {
                                        4.
                                    })
                                }
                                _ => {}
                            }
                        }
                    }
                    Kind::Power => {
                        if provider == Lancet {
                            lancet = true;
                        }
                        if awake {
                            if v.tag(op, Platform) {
                                g.platforms += 1.;
                                platform_rooms |= 1 << r;
                            }
                            if provider == Greyy {
                                greyy = r;
                            }
                            if provider == Justice {
                                g.justice = true;
                            }
                        }
                    }
                    Kind::Contact if awake => match provider {
                        Mulberry => g.fireworks += v.offices() * 10.,
                        Whisperain => perception += v.offices() * 10.,
                        Bassline => g.resonance += v.offices() * 15.,
                        _ => {}
                    },
                    Kind::Dormitory => {
                        if v.book.profiles[op].dream {
                            g.dream_level = level;
                        }
                        match provider {
                            Iris | Czerny => perception += level,
                            Virtuosa => g.resonance += v.board.occupants(r).count() as f64,
                            Senshi => g.cuisine += level,
                            _ => {}
                        }
                    }
                    Kind::Central if awake => match provider {
                        Dusk if v.mood[op] > 12. => perception += 10.,
                        Ling if v.mood[op] <= 12. => perception += 10.,
                        Dusk | Ling => g.fireworks += 15.,
                        Chongyue => chongyue = true,
                        Yato => g.catnip += 8.,
                        Noir => g.catnip += v.count(CENTRAL, MonsterHunter) as f64 * 2.,
                        Tachanka => g.drink = v.count(CENTRAL, Student) as f64,
                        _ => {}
                    },
                    _ => {}
                }
            }
            g.sui_facilities += usize::from(listed & (1 << Sui as u32) != 0);
            g.elite_facilities += usize::from(listed & (1 << Elite as u32) != 0);
        }
        if chongyue {
            g.fireworks += active_sui.min(5) as f64 * 5.;
        }
        if rosmontis {
            g.thought = perception;
        }
        if ebenholz {
            g.resonance += perception;
        }
        if let Some(divisor) = kirara {
            g.lines += (g.lines / divisor).floor() * 2.;
        }
        if pozemka {
            g.lines += g.count(Durin).min(4) as f64;
        }
        g.effective_power = g.physical_power;
        if greyy != NONE && platform_rooms & !(1 << greyy) == 0 {
            g.effective_power += 1.;
        }
        if lancet && g.control.has(Support::Eunectes) {
            g.effective_power += 2.;
        }
        g.wares = products.count_ones() as usize;
        let external = g.physical_power + g.trading;
        for op in v.awake(CENTRAL) {
            let hunter = || v.awake(CENTRAL).any(|p| p != op && v.tag(p, MonsterHunter));
            for (skill, buff) in v.skills(op, CENTRAL) {
                let id = skill.buff_id.as_str();
                let manufacture = match id {
                    "control_prod_spd[000]" | "control_prod_spd[1000]" => 2.,
                    "control_token_prod_spd3[000]" => {
                        if v.awake(CENTRAL)
                            .any(|p| game.id(p) != "char_1044_hsgma2" && v.tag(p, Lgd))
                        {
                            3.
                        } else {
                            0.
                        }
                    }
                    "control_token_prod_spd2[000]" => {
                        if hunter() {
                            2.
                        } else {
                            0.
                        }
                    }
                    "control_token_prod_spd[000]" => {
                        if g.platforms >= 2. {
                            2.
                        } else {
                            0.
                        }
                    }
                    _ if game.id(op) == "char_2027_wang" => {
                        if g.manufacture > external {
                            2.
                        } else {
                            0.
                        }
                    }
                    _ => buff.direct.unwrap_or(0.),
                };
                let trade = match id {
                    _ if game.name(op) == "望" => {
                        if g.manufacture <= external {
                            7.
                        } else {
                            0.
                        }
                    }
                    "control_token_tra_spd[000]" => {
                        if hunter() {
                            7.
                        } else {
                            0.
                        }
                    }
                    "control_mp_bd&trade[000]" => (v.enthusiasm() / 8.).floor(),
                    _ => buff.per_trade.unwrap_or(0.),
                };
                g.manufacture_bonus = g.manufacture_bonus.max(manufacture);
                g.trade_bonus = g.trade_bonus.max(trade);
                if id.starts_with("control_dorm_rec[") || id.starts_with("control_dorm_rec2[") {
                    g.dorm_bonus = 0.05;
                }
                if id == "control_dorm_rec_tag[001]" {
                    g.elite_dorm_bonus = 0.1;
                }
            }
        }
        g
    }
}
