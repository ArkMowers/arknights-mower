//! Shared integer identifiers and physical occupancy.

//! Rooms follow Mower's plan order. An operator index belongs to one immutable catalog.
//! A slot keeps its identity when a backup changes the primary or product.

use serde::Serialize;

pub type Op = usize;
pub type Room = usize;
pub type Slot = usize;
pub type Group = usize;

pub const NONE: usize = usize::MAX;
pub const FREE: Op = NONE - 1;
pub const CURRENT: Op = NONE - 2;
pub const CENTRAL: Room = 0;
pub const MEETING: Room = 1;
pub const FACTORY: Room = 2;
pub const CONTACT: Room = 3;
pub const TRAIN: Room = 4;
pub const RECYCLE: Room = 5;
pub const DORM: Room = 6;
pub const OUTPUT: Room = 10;
pub const ROOMS: usize = 19;
pub const WIDTH: usize = 5;
pub const SLOTS: usize = ROOMS * WIDTH;
/// A snapshot needs only 95 physical slots plus one absent value. Store
/// one-based indices so a zero-filled column represents an empty roster.
#[repr(transparent)]
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Position(u8);

impl Position {
    #[inline]
    pub const fn new(slot: Slot) -> Self {
        const {
            assert!(SLOTS <= u8::MAX as usize);
        }
        assert!(slot == NONE || slot < SLOTS);
        Self(slot.wrapping_add(1) as u8)
    }
    #[inline]
    pub const fn slot(self) -> Slot {
        (self.0 as usize).wrapping_sub(1)
    }
}

pub const ROOM_IDS: [&str; ROOMS] = [
    "central",
    "meeting",
    "factory",
    "contact",
    "train",
    "recycle",
    "dormitory_1",
    "dormitory_2",
    "dormitory_3",
    "dormitory_4",
    "room_1_1",
    "room_1_2",
    "room_1_3",
    "room_2_1",
    "room_2_2",
    "room_2_3",
    "room_3_1",
    "room_3_2",
    "room_3_3",
];

pub const EPS: f64 = 1e-8;
pub const HOUR: i64 = 3_600_000_000;
pub const SECOND: i64 = 1_000_000;
pub const MINUTE: i64 = 60 * SECOND;
pub fn us(hours: f64) -> i64 {
    (hours * HOUR as f64).round_ties_even() as i64
}
pub fn hours(us: i64) -> f64 {
    us as f64 / HOUR as f64
}
pub const fn slot(r: Room, index: usize) -> Slot {
    r * WIDTH + index
}
pub const fn room(s: Slot) -> Room {
    if s == NONE { NONE } else { s / WIDTH }
}
pub const fn dorm(r: Room) -> bool {
    r >= DORM && r < OUTPUT
}
pub fn room_id(name: &str) -> Option<Room> {
    ROOM_IDS.iter().position(|&s| s == name)
}
pub fn slot_id(name: &str) -> Option<Slot> {
    let (r, s) = name.rsplit_once('_')?;
    let s: usize = s.parse().ok()?;
    (s < WIDTH).then_some(slot(room_id(r)?, s))
}
pub fn slot_name(s: Slot) -> String {
    format!("{}_{}", ROOM_IDS[room(s)], s % WIDTH)
}

#[derive(Debug, Copy, Clone, Default, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Kind {
    #[default]
    Empty,
    Central,
    Meeting,
    Factory,
    Contact,
    Train,
    Recycle,
    Dormitory,
    Manufacture,
    Trading,
    Power,
}

#[derive(Debug, Copy, Clone, Default, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Product {
    #[default]
    None,
    Gold,
    Exp,
    Fragment,
    FragmentDevice,
    Money,
    Orundum,
}

impl Product {
    pub fn parse(s: &str) -> Option<Self> {
        Some(match s {
            "exp" | "exp3" => Self::Exp,
            "gold" => Self::Gold,
            "orirock" | "fragment" => Self::Fragment,
            "orirock_device" => Self::FragmentDevice,
            "lmd" | "money" => Self::Money,
            "orundum" => Self::Orundum,
            "" => Self::None,
            _ => return None,
        })
    }
    pub fn raw(self) -> &'static str {
        match self {
            Self::None => "",
            Self::Gold => "gold",
            Self::Exp => "exp3",
            Self::Fragment => "orirock",
            Self::FragmentDevice => "orirock_device",
            Self::Money => "lmd",
            Self::Orundum => "orundum",
        }
    }
    pub fn fragment(self) -> bool {
        matches!(self, Self::Fragment | Self::FragmentDevice)
    }
}

#[derive(Debug, Clone)]
pub struct Layout {
    pub kinds: [Kind; ROOMS],
    pub levels: [u8; ROOMS],
    pub capacity: [usize; ROOMS],
    pub products: [Product; ROOMS],
    /// First ideal runner for each trading slot in the original main plan.
    pub runners: [Op; SLOTS],
}

impl Default for Layout {
    fn default() -> Self {
        Self {
            kinds: [Kind::Empty; ROOMS],
            levels: [0; ROOMS],
            capacity: [0; ROOMS],
            products: [Product::None; ROOMS],
            runners: [NONE; SLOTS],
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Board {
    /// Physical work and dorm occupants, including neutral fillers. Empty slots are NONE.
    pub slots: [Op; SLOTS],
    /// Products currently in production. The effective plan can request a different product.
    pub products: [Product; ROOMS],
}

impl Default for Board {
    fn default() -> Self {
        Self {
            slots: [NONE; SLOTS],
            products: [Product::None; ROOMS],
        }
    }
}

impl Board {
    pub fn occupants(&self, r: Room) -> impl DoubleEndedIterator<Item = Op> + Clone + '_ {
        self.slots[slot(r, 0)..slot(r + 1, 0)]
            .iter()
            .copied()
            .filter(|&id| id != NONE)
    }
    pub fn occupied(&self) -> impl Iterator<Item = (Slot, Op)> + '_ {
        self.slots
            .iter()
            .copied()
            .enumerate()
            .filter(|&(_, id)| id != NONE)
    }
}

#[derive(Default, Clone, Debug, Serialize)]
#[serde(transparent)]
pub struct Diagnostics(pub Vec<Diagnostic>);

#[derive(Clone, PartialEq, Eq, Debug, Serialize)]
pub struct Diagnostic {
    pub code: &'static str,
    pub message: String,
}

impl Diagnostics {
    pub fn add(&mut self, code: &'static str, message: impl Into<String>) {
        let item = Diagnostic {
            code,
            message: message.into(),
        };
        if !self.0.contains(&item) {
            self.0.push(item)
        }
    }
}

#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct RoomEval {
    pub efficiency: f64,
    pub capacity_bonus: f64,
    pub trade_limit: Option<usize>,
    /// Order quality, 0 for normal, 1 for alpha and 2 for beta.
    pub quality: u8,
    pub quality_warmup: f64,
}

/// A read-only view at one physical time. The scheduler owns the requested products
/// and runner policy. Actual products can lag the request while a batch completes.
#[derive(Clone, Copy)]
pub struct Frame<'a> {
    pub time: f64,
    pub board: &'a Board,
    pub mood: &'a [f64],
    /// Start of the current uninterrupted working session, NaN off duty.
    pub entered: &'a [f64],
    pub runners: &'a [Op; SLOTS],
    pub desired: &'a [Product; ROOMS],
    pub drone_room: Room,
    pub eval: &'a [RoomEval; ROOMS],
}
