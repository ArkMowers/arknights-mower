//! Compile the main plan and backup layers in Mower room order.
//!
//! The physical clock never owns these definitions. A new selection combines
//! ordered overlays once and shares the resulting rules with later previews.

use crate::{
    arrangement::{Arrangement, OpSet},
    catalog::GameData,
    conditions::Conditions,
    model::{
        CENTRAL, CONTACT, CURRENT, DORM, Diagnostics, FACTORY, FREE, Group, Kind, Layout, MEETING,
        NONE, OUTPUT, Op, Product, RECYCLE, ROOM_IDS, ROOMS, Room, Slot, TRAIN, dorm, room,
        room_id, slot,
    },
};
use indexmap::IndexSet;
use serde::Deserialize;
use serde_json::Value;
use std::{
    collections::HashMap,
    sync::{Arc, RwLock},
};

mod rules;
pub use rules::{Priority, Rules, Spec};

#[derive(Clone, Debug, Deserialize)]
#[serde(default)]
pub struct Advanced {
    pub resting_threshold: f64,
    pub rescue_threshold: f64,
    pub test_mood_calculation: bool,
    pub free_room: bool,
    pub group_resting_thresholds: HashMap<String, f64>,
    pub group_rest_in_full_on_mood_gap: bool,
    pub group_mood_gap_threshold_minutes: Option<u32>,
    pub group_mood_gap_max_extra_wait_hours: f64,
    pub group_mood_gap_exclusions: Vec<String>,
    pub merge_interval: f64,
    pub fia_fool: bool,
    pub fia_threshold: f64,
    pub drone_count_limit: usize,
    pub drone_interval: f64,
    pub drone_room: String,
    pub dorm_isolation: Vec<Vec<String>>,
    pub dorm_order: String,
}

impl Default for Advanced {
    fn default() -> Self {
        Self {
            resting_threshold: 0.65,
            rescue_threshold: 0.75,
            test_mood_calculation: false,
            free_room: false,
            group_resting_thresholds: HashMap::new(),
            group_rest_in_full_on_mood_gap: true,
            group_mood_gap_threshold_minutes: None,
            group_mood_gap_max_extra_wait_hours: 0.,
            group_mood_gap_exclusions: Vec::new(),
            merge_interval: 10.,
            fia_fool: true,
            fia_threshold: 0.9,
            drone_count_limit: 100,
            drone_interval: 3.,
            drone_room: String::new(),
            dorm_isolation: Vec::new(),
            dorm_order: String::new(),
        }
    }
}

impl Advanced {
    fn parse(raw: &Value) -> Result<Self, String> {
        let a: Self = if raw.is_null() {
            Self::default()
        } else {
            serde_json::from_value(raw.clone()).map_err(|e| format!("高级设置格式错误：{e}"))?
        };
        if !(0.35..=1.).contains(&a.resting_threshold)
            || a.group_resting_thresholds
                .iter()
                .any(|(g, m)| g.trim().is_empty() || !(0.35..=1.).contains(m))
        {
            return Err("心情阈值必须在 0.35–1 之间".into());
        }
        if !(0.0..=1.).contains(&a.rescue_threshold)
            || !(0.0..=1.).contains(&a.fia_threshold)
            || !(0.0..=24.).contains(&a.group_mood_gap_max_extra_wait_hours)
            || a.group_mood_gap_threshold_minutes
                .is_some_and(|n| !(1..=1440).contains(&n))
            || a.group_mood_gap_exclusions
                .iter()
                .any(|g| g.trim().is_empty())
            || a.drone_interval < 0.
        {
            return Err("排班阈值或任务间隔无效".into());
        }
        Ok(a)
    }
}

#[derive(Debug, Copy, Clone, Eq, PartialEq)]
pub enum Mode {
    Once,
    While,
    Forced,
}

#[derive(Debug, Copy, Clone, Eq, PartialEq)]
pub struct Request {
    pub backup: usize,
    pub group: Group,
    pub off: bool,
    pub mode: Mode,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Binding {
    pub group: Group,
    pub candidates: Vec<Op>,
}

#[derive(Debug, Clone)]
pub(crate) struct Seat {
    pub(crate) primary: Op,
    pub(crate) bindings: Arc<[Binding]>,
}

#[derive(Debug, Clone, Copy, Default)]
struct Limits {
    lower: f64,
    upper: f64,
}

fn number(v: &Value) -> Option<f64> {
    v.as_f64()
        .or_else(|| v.as_str()?.trim().parse().ok())
        .or_else(|| v.as_bool().map(|b| if b { 1. } else { 0. }))
        .filter(|n| n.is_finite())
}

impl Limits {
    fn parse(v: &Value) -> Result<Self, String> {
        let get = |name: &str, d: f64| v.get(name).map_or(Some(d), number);
        if v.is_object()
            && let (Some(lower), Some(upper)) = (get("lower", 0.), get("upper", 24.))
            && lower >= 0.
            && lower < upper
            && upper <= 24.
        {
            return Ok(Self { lower, upper });
        }
        Err("心情上下限必须满足 0 ≤ 下限 < 上限 ≤ 24".into())
    }
}

const LISTS: [&str; 11] = [
    "rest_in_full",
    "exhaust_require",
    "resting_priority",
    "resting_priority_replacement",
    "free_room_exclusions",
    "resting_standby",
    "workaholic",
    "free_blacklist",
    "refresh_trading",
    "refresh_drained",
    "ope_resting_priority",
];
const REFRESH: usize = 8;

#[derive(Clone, Debug, Default)]
pub(crate) struct Policy {
    pub(crate) lists: [Vec<Op>; 11],
    pub(crate) removed: [Vec<Op>; 11],
    refresh: HashMap<Op, Vec<Room>>,
    global: Option<Limits>,
    limits: HashMap<Op, Limits>,
    dorm_order: Option<Vec<(Room, bool)>>,
    free_room: Option<bool>,
    drone_room: Option<Room>,
    drone_limit: Option<usize>,
}

fn strings<'a>(value: &'a Value, what: &str) -> Result<Vec<&'a str>, String> {
    Ok(match value {
        Value::Null => vec![],
        Value::String(text) => text
            .split([',', '，'])
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .collect(),
        Value::Array(values) => values
            .iter()
            .map(|s| {
                s.as_str()
                    .map(str::trim)
                    .ok_or_else(|| format!("{what} 名单格式错误"))
            })
            .collect::<Result<Vec<_>, _>>()?,
        _ => return Err(format!("{what} 名单格式错误")),
    })
}

fn dorm_order(s: &str) -> Vec<(Room, bool)> {
    let mut order = Vec::new();
    for text in s.split([',', '，']) {
        let text = text.trim();
        let tag = text
            .strip_suffix("_low")
            .or_else(|| {
                text.rsplit_once('_')
                    .filter(|(k, i)| k.starts_with("dormitory_") && i.parse::<usize>().is_ok())
                    .map(|p| p.0)
            })
            .unwrap_or(text);
        if let Some(r) = room_id(tag).filter(|&r| dorm(r)) {
            let pair = (r, text.ends_with("_low"));
            if !order.contains(&pair) {
                order.push(pair)
            }
        }
    }
    for r in DORM..OUTPUT {
        if !order.contains(&(r, false)) {
            order.push((r, false));
        }
    }
    order
}

fn drone_room(s: &str) -> Result<Room, String> {
    if s.is_empty() {
        Ok(NONE)
    } else {
        room_id(s)
            .filter(|&r| r >= OUTPUT)
            .ok_or_else(|| format!("无效的无人机目标：{s}"))
    }
}

impl Policy {
    fn read(
        v: &Value,
        game: &GameData,
        base: bool,
        participants: &mut IndexSet<Op>,
    ) -> Result<Self, String> {
        if !v.is_null() && !v.is_object() {
            return Err("排班策略格式错误".into());
        }
        let mut p = Self::default();
        for (i, &key) in LISTS.iter().enumerate() {
            for s in strings(&v[key], key)? {
                if s.is_empty() {
                    continue;
                }
                let (name, suffix) = if i == REFRESH {
                    s.split_once('(').unwrap_or((s, ""))
                } else {
                    (s, "")
                };
                let id = game.lookup(name)?;
                if !suffix.is_empty() {
                    let rooms = suffix
                        .trim_end_matches(')')
                        .split(',')
                        .filter_map(room_id)
                        .collect();
                    p.refresh.entry(id).or_insert(rooms);
                }
                p.lists[i].push(id);
                participants.insert(id);
            }
        }
        if let Some(removed) = v["removed_operators"].as_object() {
            for (key, names) in removed {
                let index = LISTS
                    .iter()
                    .position(|&s| s == key)
                    .ok_or_else(|| format!("无效的移除名单：{key}"))?;
                for name in strings(names, key)? {
                    let op = game.lookup(name)?;
                    p.removed[index].push(op);
                    participants.insert(op);
                }
            }
        } else if !v["removed_operators"].is_null() {
            return Err("removed_operators 必须是对象".into());
        }
        if let Some(limits) = v["operator_mood_limits"].as_object() {
            for (name, bounds) in limits {
                p.limits.insert(game.lookup(name)?, Limits::parse(bounds)?);
            }
        } else if !v["operator_mood_limits"].is_null() {
            return Err("个人心情上下限必须是对象".into());
        }
        if !v["mood_limits"].is_null() {
            p.global = Some(Limits::parse(&v["mood_limits"])?)
        }
        let order = v["dorm_order"].as_str().unwrap_or_default();
        if base && !order.is_empty()
            || !base
                && v["dorm_order_override"]
                    .as_bool()
                    .unwrap_or_else(|| !order.is_empty() && dorm_order(order) != dorm_order(""))
        {
            p.dorm_order = Some(dorm_order(order));
        }
        if !v["free_room"].is_null() {
            p.free_room = Some(v["free_room"].as_bool().ok_or("宿舍不养闲人必须为布尔值")?)
        }
        if !v["drone_room"].is_null() {
            p.drone_room = Some(drone_room(
                v["drone_room"].as_str().ok_or("无人机目标必须是字符串")?,
            )?)
        }
        if !v["drone_count_limit"].is_null() {
            let n = number(&v["drone_count_limit"])
                .filter(|x| x.fract() == 0.)
                .ok_or("无人机阈值必须为整数")?;
            p.drone_limit = Some(n.max(20.) as usize)
        }
        Ok(p)
    }

    fn merge(&mut self, next: &Self) {
        for (i, list) in self.lists.iter_mut().enumerate() {
            let mut seen = OpSet::default();
            list.extend(&next.lists[i]);
            list.retain(|id| seen.insert(*id) && !next.removed[i].contains(id));
        }
        for id in &next.removed[REFRESH] {
            self.refresh.remove(id);
        }
        for (id, rooms) in &next.refresh {
            self.refresh.entry(*id).or_insert_with(|| rooms.clone());
        }
        self.limits
            .extend(next.limits.iter().map(|(&k, &v)| (k, v)));
        self.global = next.global.or(self.global);
        if next.dorm_order.is_some() {
            self.dorm_order.clone_from(&next.dorm_order);
        }
        self.free_room = next.free_room.or(self.free_room);
        self.drone_room = next.drone_room.or(self.drone_room);
        self.drone_limit = next.drone_limit.or(self.drone_limit);
    }
}

#[derive(Debug, Default)]
pub struct Layer {
    pub(crate) slots: Vec<(Slot, Seat)>,
    pub(crate) sizes: [usize; ROOMS],
    pub(crate) products: [Product; ROOMS],
    pub(crate) policy: Policy,
    pub task: Arrangement,
    pub requests: Vec<Request>,
}

pub struct Plan {
    pub game: Arc<GameData>,
    pub layout: Layout,
    pub advanced: Advanced,
    pub theoretical: bool,
    pub power_count: usize,
    pub isolation: Vec<OpSet>,
    pub group_names: IndexSet<String>,
    pub thresholds: Vec<f64>,
    pub excluded_gaps: Vec<bool>,
    pub conditions: Conditions,
    pub layers: Vec<Layer>,
    pub initial: Arc<Rules>,
    pub tracked: Vec<Op>,
    pub diagnostics: Diagnostics,
    pub issues: Vec<Value>,
    pub fia: Op,
    pub jaye: Op,
    pub jaye_elite0: bool,
    pub warmup: f64,
    pub sample: f64,
    pub max_steps: usize,
    pub settings: Value,
    pub document: Value,
    pub(crate) production: crate::production::Settings,
    pub(crate) base: Layer,
    ling_mode: u8,
    variants: RwLock<HashMap<u128, Arc<Rules>>>,
}

pub(crate) fn capacity(kind: Kind, level: u8) -> usize {
    if level == 0 {
        return 0;
    }
    match kind {
        Kind::Manufacture | Kind::Trading | Kind::Central => level as usize,
        Kind::Meeting | Kind::Train => 2,
        Kind::Recycle => {
            if level == 1 {
                1
            } else {
                2
            }
        }
        Kind::Dormitory => 5,
        Kind::Empty => 0,
        _ => 1,
    }
}

fn get_layout(main: &Value, levels: &Value) -> Result<Layout, String> {
    if !main.is_object() {
        return Err("找不到主排班".into());
    }
    if !levels.is_null() && !levels.is_object() {
        return Err("设施等级必须为对象".into());
    }
    for key in levels.as_object().into_iter().flatten().map(|(k, _)| k) {
        if room_id(key).is_none() {
            return Err(format!("未知设施：{key}"));
        }
    }
    let mut layout = Layout::default();
    for (r, &name) in ROOM_IDS.iter().enumerate() {
        let row = &main[name];
        let slots = row["plans"].as_array();
        let count = slots.map_or(0, Vec::len);
        layout.capacity[r] = count;
        let kind = match r {
            CENTRAL => Kind::Central,
            MEETING => Kind::Meeting,
            FACTORY => Kind::Factory,
            CONTACT => Kind::Contact,
            TRAIN => Kind::Train,
            RECYCLE => Kind::Recycle,
            r if dorm(r) => Kind::Dormitory,
            _ => match row["name"].as_str().unwrap_or_default() {
                "制造站" => Kind::Manufacture,
                "贸易站" => Kind::Trading,
                "发电站" => Kind::Power,
                "" if count == 0 => Kind::Empty,
                _ => return Err(format!("请设置 {name} 的设施类别")),
            },
        };
        let max = if dorm(r) || r == CENTRAL { 5 } else { 3 };
        let level = if let Some(v) = levels.get(name) {
            v.as_u64()
                .filter(|&n| n <= max)
                .ok_or_else(|| format!("设施 {name} 等级必须为 0–{max} 的整数"))?
        } else if r == RECYCLE {
            row["level"].as_u64().filter(|&n| n <= 3).unwrap_or(3)
        } else if (MEETING..=TRAIN).contains(&r)
            || row.is_object() && kind != Kind::Empty && (!dorm(r) || count > 0)
        {
            max
        } else {
            0
        };
        if level > 0 && kind == Kind::Empty {
            return Err(format!("请先设置 {name} 的设施类别"));
        }
        layout.kinds[r] = if level == 0 { Kind::Empty } else { kind };
        layout.levels[r] = level as u8;
        let product = Product::parse(row["product"].as_str().unwrap_or_default())
            .ok_or_else(|| format!("未知产物：{name}"))?;
        layout.products[r] = match (layout.kinds[r], product) {
            (Kind::Manufacture, Product::None) => Product::Gold,
            (Kind::Trading, Product::None) => Product::Money,
            (
                Kind::Manufacture,
                Product::Gold | Product::Exp | Product::Fragment | Product::FragmentDevice,
            )
            | (Kind::Trading, Product::Money | Product::Orundum) => product,
            (Kind::Manufacture | Kind::Trading, _) => return Err(format!("{name} 产物不适用")),
            _ => Product::None,
        };
    }
    if layout.kinds.iter().filter(|&&k| k == Kind::Power).count() == 2 {
        for (r, &name) in ROOM_IDS.iter().enumerate() {
            if levels.get(name).is_none() {
                match layout.kinds[r] {
                    Kind::Dormitory => layout.levels[r] = 1,
                    Kind::Manufacture | Kind::Trading => {
                        layout.levels[r] = layout.capacity[r].clamp(1, 3) as u8
                    }
                    _ => (),
                }
            }
        }
    }
    Ok(layout)
}

struct Parser<'a> {
    game: &'a GameData,
    groups: IndexSet<String>,
    participants: IndexSet<Op>,
}

impl Parser<'_> {
    fn group(&mut self, name: &str) -> Group {
        self.groups.insert_full(name.to_owned()).0
    }

    fn agent(&mut self, value: &Value, backup: bool) -> Result<Op, String> {
        let name = value.as_str().unwrap_or_default().trim();
        Ok(match name {
            "" if !backup => NONE,
            "Current" if backup => CURRENT,
            "Current" => return Err("Current 需要显式当前干员状态".into()),
            "Free" => FREE,
            _ => {
                let id = self.game.lookup(name)?;
                if backup {
                    self.participants.insert(id);
                }
                id
            }
        })
    }

    fn binding(&mut self, raw: &Value, backup: bool) -> Result<Binding, String> {
        let group = self.group(raw["group"].as_str().unwrap_or_default());
        let mut candidates = vec![];
        if let Some(values) = raw["replacement"].as_array() {
            for entry in values {
                if !backup && entry.as_str() == Some("") {
                    continue;
                }
                let id = self.agent(entry, backup)?;
                if matches!(id, NONE | CURRENT) || candidates.contains(&id) {
                    return Err(format!("无效或重复的替班：{entry}"));
                }
                candidates.push(id);
            }
        } else if !raw["replacement"].is_null() {
            return Err("替班必须为列表".into());
        }
        Ok(Binding { group, candidates })
    }

    fn layer(
        &mut self,
        layout: &Layout,
        rows: &Value,
        doc: &Value,
        backup_index: Option<usize>,
    ) -> Result<Layer, String> {
        let backup = backup_index.is_some();
        let mut layer = Layer::default();
        if backup && let Some(rows) = rows.as_object() {
            for key in rows.keys() {
                if room_id(key).is_none() {
                    return Err(format!("未知副表房间：{key}"));
                }
            }
        }
        for (r, &name) in ROOM_IDS.iter().enumerate() {
            let raw = &rows[name];
            if raw.is_null() {
                continue;
            }
            let Some(list) = raw["plans"].as_array() else {
                return Err(format!("排班房间格式错误：{name}"));
            };
            let max = capacity(layout.kinds[r], layout.levels[r]);
            if list.len() > max && !(max == 0 && !backup && list.is_empty())
                || backup && !(MEETING..=RECYCLE).contains(&r) && list.len() > layout.capacity[r]
            {
                return Err(format!("岗位数量超出设施容量：{name}"));
            }
            if layout.levels[r] == 0 {
                continue;
            }
            layer.sizes[r] = list.len();
            if let Some(value) = raw["product"].as_str().filter(|s| !s.is_empty()) {
                layer.products[r] =
                    Product::parse(value).ok_or_else(|| format!("未知产物：{value}"))?;
            }
            for (i, item) in list.iter().enumerate() {
                if !item.is_object() {
                    return Err(format!("排班槽位错误：{name}.{i}"));
                }
                let primary = self.agent(&item["agent"], backup)?;
                if primary == CURRENT {
                    continue;
                }
                let mut bindings = vec![self.binding(item, backup)?];
                if let Some(extra) = item["group_bindings"].as_array() {
                    for b in extra {
                        let binding = self.binding(b, backup)?;
                        if bindings.iter().any(|other| other.group == binding.group) {
                            return Err(format!("{name} 多绑组的组名不能重复"));
                        }
                        bindings.push(binding);
                    }
                } else if !item["group_bindings"].is_null() {
                    return Err(format!("{name} 组合列格式错误"));
                }
                if primary == FREE && (!dorm(r) || bindings[0].group != 0 || bindings.len() > 1) {
                    return Err("Free 只能安排在宿舍且不能配置绑组".into());
                }
                if bindings
                    .iter()
                    .any(|b| b.candidates.contains(&FREE) && (!dorm(r) || b.group == 0))
                {
                    return Err("Free 替补仅用于宿舍绑组席位".into());
                }
                layer.slots.push((
                    slot(r, i),
                    Seat {
                        primary,
                        bindings: bindings.into(),
                    },
                ));
            }
        }
        layer.policy = Policy::read(&doc["conf"], self.game, !backup, &mut self.participants)?;
        if let Some(index) = backup_index {
            if let Some(task) = doc["task"].as_object() {
                for key in task.keys() {
                    if room_id(key).is_none() {
                        return Err(format!("未知副表任务房间：{key}"));
                    }
                }
                for (r, &name) in ROOM_IDS.iter().enumerate() {
                    if let Some(row) = task.get(name) {
                        let list = row.as_array().ok_or("副表任务必须为列表")?;
                        if list.len() > capacity(layout.kinds[r], layout.levels[r]) {
                            return Err(format!("副表任务超出容量：{name}"));
                        }
                        let mut ids = vec![];
                        for item in list {
                            let id = self.agent(item, true)?;
                            if id == FREE && !dorm(r) {
                                return Err("任务 Free 只能用于宿舍".into());
                            }
                            ids.push(id);
                        }
                        layer.task.insert(r, ids);
                    }
                }
            }
            for req in doc["group_tasks"].as_array().into_iter().flatten() {
                let name = req["group"]
                    .as_str()
                    .filter(|s| !s.is_empty() && s.trim() == *s)
                    .ok_or("绑组任务组名无效")?;
                let group = self.group(name);
                if layer.requests.iter().any(|req| req.group == group) {
                    return Err("同一副表不能重复安排同一绑组".into());
                }
                let off = match req["action"].as_str().unwrap_or("off") {
                    "off" => true,
                    "on" => false,
                    _ => return Err("绑组任务方向无效".into()),
                };
                let mode = match req["mode"].as_str().unwrap_or("once") {
                    "once" => Mode::Once,
                    "while_active" if off => Mode::While,
                    "forced" => Mode::Forced,
                    _ => return Err("绑组任务执行方式无效".into()),
                };
                layer.requests.push(Request {
                    backup: index,
                    group,
                    off,
                    mode,
                });
            }
        }
        Ok(layer)
    }
}

impl Plan {
    pub fn compile(game: Arc<GameData>, document: Value, settings: Value) -> Result<Self, String> {
        if game.len() > OpSet::LIMIT {
            return Err("Unsupported operator catalog size".into());
        }
        if !settings.is_object() || !document.is_object() {
            return Err("排班和收益设置必须为对象".into());
        }
        // The browser receives a Number regardless of whether JSON spelled
        // an integral day count as 1, 1.0 or 1e0.
        let days = |key: &str, lower: f64, upper: f64| {
            settings[key]
                .as_f64()
                .filter(|v| v.fract() == 0. && (lower..=upper).contains(v))
                .map(|v| v as u64)
        };
        let warmup = days("warmupDays", 0., 30.).ok_or("预热天数必须为 0–30 的整数")?;
        let sample = days("sampleDays", 1., 90.).ok_or("统计天数必须为 1–90 的整数")?;
        let max_steps = 200000.max((((warmup + sample) as f64 / 31.) * 200000.).ceil() as usize);
        let theoretical = crate::production::expectation_mode(&settings)?;
        if !settings["operatorMode"].is_string() {
            return Err("干员练度选项无效".into());
        }
        let game = game.for_settings(&settings)?;
        let key = document["default"]
            .as_str()
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .unwrap_or("plan1");
        let main = &document[key];
        let mut layout = get_layout(main, &document["facility_levels"])?;
        let advanced = Advanced::parse(&document["advanced_settings"])?;
        let power_count = layout.kinds.iter().filter(|&&k| k == Kind::Power).count();
        let drone = drone_room(&advanced.drone_room)?;
        if drone != NONE && !matches!(layout.kinds[drone], Kind::Trading | Kind::Manufacture) {
            return Err("无人机目标不在本次排班中".into());
        }
        let isolation = advanced
            .dorm_isolation
            .iter()
            .map(|names| {
                names
                    .iter()
                    .map(|s| game.lookup(s))
                    .collect::<Result<OpSet, String>>()
            })
            .collect::<Result<Vec<_>, _>>()?;
        let mut diagnostics = Diagnostics::default();
        let mut parser = Parser {
            game: &game,
            groups: IndexSet::new(),
            participants: IndexSet::new(),
        };
        parser.group("");
        let mut base = parser.layer(&layout, main, &document, None)?;
        if base.policy.dorm_order.is_none() {
            base.policy.dorm_order = Some(dorm_order(&advanced.dorm_order))
        }
        if theoretical {
            base.policy.drone_room = Some(drone)
        }
        let ling_mode = document["conf"]["ling_xi"]
            .as_u64()
            .filter(|&n| n <= 3)
            .unwrap_or(1) as u8;
        let conditions = Conditions::compile(&game, &document, &mut diagnostics)?;
        let production = crate::production::Settings::compile(
            &layout,
            &document,
            &settings,
            conditions.uses_inventory(),
        )?;
        let mut layers = Vec::new();
        parser.participants.clear();
        for group in &conditions.groups {
            parser
                .participants
                .extend(group.participants.iter().copied());
        }
        for (i, raw) in document["backup_plans"]
            .as_array()
            .into_iter()
            .flatten()
            .enumerate()
        {
            parser
                .participants
                .extend(conditions.plans[i].participants.iter().copied());
            layers.push(parser.layer(&layout, &raw["plan"], raw, Some(i))?);
        }
        let mut thresholds = vec![advanced.resting_threshold; parser.groups.len()];
        let mut excluded_gaps = vec![false; parser.groups.len()];
        for (g, name) in parser.groups.iter().enumerate() {
            if let Some(&v) = advanced.group_resting_thresholds.get(name) {
                thresholds[g] = v;
            }
            excluded_gaps[g] = advanced.group_mood_gap_exclusions.contains(name);
        }
        let fia = game.resolve("菲亚梅塔").unwrap_or(NONE);
        let jaye = game.resolve("孑").unwrap_or(NONE);
        let jaye_elite0 = settings["jayeElite0"].as_bool().unwrap_or(false)
            || game
                .owned
                .as_ref()
                .is_some_and(|v| v.contains(&jaye) && game.ops[jaye].elite_phase == 0);
        let mut tracked = IndexSet::new();
        for (s, seat) in &base.slots {
            let id = seat.primary;
            if id >= CURRENT {
                continue;
            }
            tracked.insert(id);
            if !dorm(room(*s)) && id != fia {
                tracked.extend(seat.bindings[0].candidates.iter().copied().filter(|&op| {
                    op < game.real_count
                        && !matches!(game.name(op), "但书" | "龙舌兰")
                        && (layout.kinds[room(*s)] != Kind::Trading || !game.is_runner(op))
                }));
            }
            if layout.kinds[room(*s)] == Kind::Trading {
                layout.runners[*s] = seat
                    .bindings
                    .iter()
                    .flat_map(|b| &b.candidates)
                    .find(|&&op| game.is_runner(op))
                    .copied()
                    .unwrap_or(NONE);
            }
        }
        if let Some((_, seat)) = base.slots.iter().find(|(_, s)| s.primary == fia) {
            tracked.extend(seat.bindings[0].candidates.iter().copied());
        }
        for (_, seat) in &base.slots {
            tracked.extend(
                seat.bindings[0]
                    .candidates
                    .iter()
                    .map(|&id| if id == FREE { game.free_column() } else { id }),
            );
        }
        tracked.extend(layout.runners.iter().copied().filter(|&id| id != NONE));
        tracked.extend(parser.participants);
        let mut p = Self {
            group_names: parser.groups,
            base,
            layers,
            conditions,
            layout,
            game,
            advanced,
            theoretical,
            ling_mode,
            warmup: warmup as f64 * 24.,
            sample: sample as f64 * 24.,
            max_steps,
            power_count,
            isolation,
            thresholds,
            excluded_gaps,
            tracked: vec![],
            initial: Arc::new(Rules::default()),
            diagnostics,
            issues: vec![],
            fia,
            jaye,
            jaye_elite0,
            settings,
            document,
            production,
            variants: RwLock::new(HashMap::new()),
        };
        p.issues = crate::validation::issues(&p);
        if p.issues.iter().any(|i| i["severity"] == "critical") {
            let messages = p
                .issues
                .iter()
                .filter(|i| i["severity"] == "critical")
                .filter_map(|i| i["message"].as_str())
                .collect::<Vec<_>>()
                .join("；");
            return Err(format!("排班存在阻断错误：{messages}"));
        }
        p.initial = Arc::new(Rules::compile(&p, 0, true)?);
        tracked.extend(p.initial.order.iter().copied());
        // An imported inventory can describe only idle cards. Staffed rooms
        // use catalog skills for missing entries. Reception observations
        // require an explicit promotion phase when a card enters that room.
        p.tracked = tracked.into_iter().collect();
        Ok(p)
    }

    pub fn rules(&self, active: u128) -> Result<Arc<Rules>, String> {
        if active == 0 && self.layers.is_empty() {
            return Ok(self.initial.clone());
        }
        if let Some(entry) = self
            .variants
            .read()
            .map_err(|_| "排班规则不可用")?
            .get(&active)
        {
            return Ok(entry.clone());
        }
        let rules = Arc::new(Rules::compile(self, active, false)?);
        let mut variants = self.variants.write().map_err(|_| "排班规则不可用")?;
        // Only immutable rules are reused. Very large selections can still run uncached.
        if variants.len() < 256 {
            variants.insert(active, rules.clone());
        }
        Ok(rules)
    }

    pub fn fia_threshold(&self) -> f64 {
        (if self.advanced.fia_fool {
            0.9
        } else {
            self.advanced.fia_threshold
        }) * 24.
    }
    pub fn gap_minutes(&self) -> u32 {
        self.advanced
            .group_mood_gap_threshold_minutes
            .unwrap_or(if self.power_count == 2 { 90 } else { 60 })
    }
    pub fn name(&self, group: Group) -> &str {
        self.group_names.get_index(group).map_or("", String::as_str)
    }
    pub fn requests(&self, mask: u128) -> impl Iterator<Item = Request> + '_ {
        self.layers
            .iter()
            .enumerate()
            .filter(move |(i, _)| mask & (1u128 << i) != 0)
            .flat_map(|(_, l)| l.requests.iter().copied())
    }
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;
    use std::{fs, path::Path};
    pub fn fixture(name: &str) -> Result<Plan, String> {
        let filename = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../../ui/src/riic/fixtures")
            .join(format!("income-{name}.json"));
        let input: Value = serde_json::from_slice(&fs::read(filename).unwrap()).unwrap();
        Plan::compile(
            Arc::new(GameData::bundled()?),
            input,
            serde_json::json!({
                "operatorMode":"maximum","warmupDays":0,"sampleDays":30,
                "expectationMode":true,"finiteInventory":false,"weightMode":"custom","inventorySource":"manual"
            }),
        )
    }

    #[test]
    fn repository_plans_compile() {
        let mut failures = vec![];
        for ent in
            fs::read_dir(Path::new(env!("CARGO_MANIFEST_DIR")).join("../../ui/src/riic/fixtures"))
                .unwrap()
        {
            let fname = ent.unwrap().file_name();
            let Some(name) = fname
                .to_str()
                .unwrap()
                .strip_prefix("income-")
                .and_then(|s| s.strip_suffix(".json"))
            else {
                continue;
            };
            if let Err(e) = fixture(name) {
                failures.push(format!("{name}: {e}"))
            }
        }
        assert!(failures.is_empty(), "{failures:#?}");
    }

    #[test]
    fn levels_bindings_and_activation_are_independent() {
        let p = fixture("21trade-3proviso").unwrap();
        assert_eq!(p.initial.owners.len(), 42);
        assert_eq!(p.layers.len(), 8);
        assert_eq!(&p.layout.levels[DORM..OUTPUT], &[1, 1, 1, 1]);
        assert_eq!(p.layout.levels[OUTPUT], 2);
        assert_eq!(p.initial.sizes[TRAIN], 0);
        let active = p.rules(1 | 1 << 5).unwrap();
        assert_eq!(active.sizes[TRAIN], 2);
        assert_eq!(p.game.name(active.primary[slot(TRAIN, 0)]), "桃金娘");
        assert_eq!(p.initial.sizes[TRAIN], 0);
        assert_eq!(p.initial.workers[p.game.lookup("令").unwrap()].upper, 12.);
        assert!(p.initial.fia_active);
        assert!(Arc::ptr_eq(&active, &p.rules(1 | 1 << 5).unwrap()));
    }
}
