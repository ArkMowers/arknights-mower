use super::*;
use std::ops::{Index, IndexMut};

#[derive(Clone, Copy, PartialEq, Debug)]
#[repr(usize)]
pub(super) enum Resource {
    Gold,
    Lmd,
    Exp,
    Fragment,
    Orundum,
    Drone,
    Orirock,
    Device,
}
use Resource::*;

pub(super) const KEYS: [&str; 8] = [
    "gold", "lmd", "exp", "fragment", "orundum", "drone", "orirock", "device",
];
const RESOURCES: [Resource; 8] = [Gold, Lmd, Exp, Fragment, Orundum, Drone, Orirock, Device];
// Match the income dialog's validation order and its cache projection.
const INVENTORY: [(Resource, &str); 6] = [
    (Gold, "赤金"),
    (Fragment, "源石碎片"),
    (Orirock, "固源岩"),
    (Device, "装置"),
    (Lmd, "龙门币"),
    (Exp, "全部经验（计算）"),
];
const MAX_SAFE_INTEGER: f64 = 9_007_199_254_740_991.0;

impl Resource {
    fn parse(name: &str) -> Option<Self> {
        Some(match name {
            "赤金" | "gold" => Gold,
            "源石碎片" | "fragment" => Fragment,
            "龙门币" | "lmd" => Lmd,
            "全部经验（计算）" | "exp" => Exp,
            "固源岩" | "orirock" => Orirock,
            "装置" | "device" => Device,
            "orundum" => Orundum,
            "drone" => Drone,
            _ => return None,
        })
    }
    fn raw(self) -> bool {
        matches!(self, Gold | Lmd | Fragment | Orirock | Device)
    }
}

/// Preserve absent keys and explicit zero amounts in physical transactions.
#[derive(Clone, Copy, Debug, Default)]
pub(crate) struct Amounts {
    data: [f64; 8],
    pub(super) mask: u8,
}
impl Index<Resource> for Amounts {
    type Output = f64;
    fn index(&self, key: Resource) -> &f64 {
        &self.data[key as usize]
    }
}
impl IndexMut<Resource> for Amounts {
    fn index_mut(&mut self, key: Resource) -> &mut f64 {
        self.mask |= 1 << (key as u8);
        &mut self.data[key as usize]
    }
}

impl Amounts {
    pub(super) fn new<const N: usize>(pairs: [(Resource, f64); N]) -> Self {
        let mut a = Self::default();
        for (r, x) in pairs {
            a[r] = x;
        }
        a
    }
    pub(super) fn iter(&self) -> impl Iterator<Item = (Resource, f64)> + '_ {
        RESOURCES
            .into_iter()
            .filter(|&r| self.mask & (1 << (r as u8)) != 0)
            .map(|r| (r, self[r]))
    }
    pub fn empty(&self) -> bool {
        self.mask == 0
    }
    pub fn difference(&self, opening: &Self) -> Self {
        Self {
            mask: 0xff,
            data: std::array::from_fn(|i| self.data[i] - opening.data[i]),
        }
    }
    fn inventory(value: Option<&Value>, cache: bool) -> Result<Self, String> {
        let mut a = Self::default();
        let Some(value) = value else { return Ok(a) };
        let input = value.as_object().ok_or("初始库存必须为物品数量对象")?;
        if !cache {
            for key in input.keys() {
                if !INVENTORY.iter().any(|&(r, _)| KEYS[r as usize] == key) {
                    return Err(format!("不支持的初始库存物品：{key}"));
                }
            }
        }
        for (r, label) in INVENTORY {
            let Some(v) = input.get(KEYS[r as usize]) else {
                continue;
            };
            if cache && v.is_null() {
                continue;
            }
            a[r] = v
                .as_f64()
                .filter(|x| (0.0..=MAX_SAFE_INTEGER).contains(x) && x.fract() == 0.0)
                .ok_or_else(|| format!("{label}初始库存必须为不小于 0 的安全整数"))?;
        }
        Ok(a)
    }
    fn external(value: Option<&Value>) -> Result<Self, String> {
        let mut a = Self::default();
        let Some(value) = value else { return Ok(a) };
        for (k, v) in value.as_object().ok_or("日均外源材料必须为物品数量对象")? {
            let r = Resource::parse(k)
                .filter(|&r| KEYS[r as usize] == k && r.raw())
                .ok_or_else(|| format!("不支持的外源材料：{k}"))?;
            a[r] = v
                .as_f64()
                .filter(|x| (0.0..=MAX_SAFE_INTEGER).contains(x))
                .ok_or("日均外源材料数量必须为不小于 0 的有限数值")?;
        }
        Ok(a)
    }
}
impl serde::Serialize for Amounts {
    fn serialize<S: serde::Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        s.collect_map(self.iter().map(|(r, x)| (KEYS[r as usize], x)))
    }
}

#[derive(Default, Clone, Copy)]
pub(super) struct Totals {
    pub balances: Amounts,
    pub inflows: Amounts,
    pub outflows: Amounts,
    pub external: Amounts,
    pub completed: Amounts,
}

#[derive(Clone)]
pub(crate) struct Settings {
    pub warmup: f64,
    pub seed: Option<u32>,
    pub potential: bool,
    pub debt: bool,
    pub gold_debt: bool,
    pub initial: Amounts,
    pub daily: Amounts,
    pub external: bool,
    pub drone_room: Room,
    pub drone_target: &'static str,
    pub weights: [f64; 5],
    pub(super) sanity: Option<super::sanity::Valuation>,
    pub(super) switching: SwitchSettings,
}

impl Settings {
    pub fn compile(
        layout: &Layout,
        plan: &Value,
        settings: &Value,
        inventory_required: bool,
    ) -> Result<Self, String> {
        if (inventory_required || settings["finiteInventory"] == true)
            && !matches!(
                settings["inventorySource"].as_str(),
                Some("manual" | "cache")
            )
        {
            return Err("库存来源无效".into());
        }
        if settings.get("weightMode").is_none() {
            return Err("产出权重来源无效".into());
        }
        Self::parse(layout, plan, settings, inventory_required)
    }

    pub fn parse(
        layout: &Layout,
        plan: &Value,
        settings: &Value,
        inventory_required: bool,
    ) -> Result<Self, String> {
        let warmup = settings["warmupDays"].as_f64().unwrap_or(3.0) * 24.0;
        let theoretical = expectation_mode(settings)?;
        let fixed = settings
            .get("fixedSeed")
            .or_else(|| settings.get("tailorSeed"));
        // The Worker freezes a random draw before a run or a fallback.
        let seed = if theoretical {
            None
        } else {
            let value = settings.get("seed").or(fixed);
            Some(
                value
                    .and_then(Value::as_f64)
                    .filter(|x| x.fract() == 0.0 && (0.0..=u32::MAX as f64).contains(x))
                    .ok_or("随机种子必须为 0–4294967295 的整数")? as u32,
            )
        };
        let source = settings.get("inventorySource");
        let manual = settings.get("initialInventory");
        // The worker leaves manual stock undefined in older requests. An
        // explicit empty object, however, opens a finite ledger at zero.
        let potential = !(inventory_required
            || settings["finiteInventory"].as_bool().unwrap_or(false))
            || source.is_some_and(|v| v == "manual") && manual.is_none();
        let mut initial = if potential {
            Amounts::default()
        } else if source.is_none_or(|v| v == "manual") {
            Amounts::inventory(manual, false)?
        } else if settings["inventorySource"] == "cache" {
            if !settings["cachedInventory"].is_object() {
                return Err("没有可用的森空岛库存缓存，请先同步或选择手动设定".into());
            }
            Amounts::inventory(settings.get("cachedInventory"), true)?
        } else {
            return Err("库存来源无效".into());
        };
        initial.mask = if potential {
            0xff
        } else {
            0xff ^ (1 << Orundum as u8)
        };
        let daily = Amounts::external(settings.get("dailyExternalResources"))?;
        let external = daily.iter().any(|(_, v)| v > 0.0);
        let advanced = &plan["advanced_settings"];
        let switching = SwitchSettings::parse(&advanced["product_switching"])?;
        let drone_room = match advanced["drone_room"].as_str() {
            None | Some("") => NONE,
            Some(id) => room_id(id)
                .filter(|&r| matches!(layout.kinds[r], Kind::Trading | Kind::Manufacture))
                .ok_or("无人机目标不在本次排班中")?,
        };
        let drone_target = if drone_room == NONE {
            "none"
        } else if layout.kinds[drone_room] == Kind::Trading {
            "trading"
        } else if layout.products[drone_room] == Product::Exp {
            "exp"
        } else {
            "gold"
        };
        let mode = match settings.get("weightMode") {
            None => "custom",
            Some(value) => value.as_str().ok_or("产出权重来源无效")?,
        };
        let sanity = if mode == "sanity" {
            Some(super::sanity::Valuation::parse(
                &settings["sanityValuation"],
            )?)
        } else {
            None
        };
        let source = match mode {
            "sanity" => &Value::Null,
            "custom" => &settings["productionWeights"],
            "mower" if settings["mowerWeights"].is_object() => &settings["mowerWeights"],
            "mower" => return Err("Mower 收益算法尚未读取，请重试或选择本次自定义权重".into()),
            _ => return Err("产出权重来源无效".into()),
        };
        let mut weights = [1.0, 0.8, 0.2, 0.0, 0.0];
        for (i, k) in ["exp", "gold", "orders", "fragments", "orundum"]
            .into_iter()
            .enumerate()
        {
            if let Some(value) = source.get(k) {
                weights[i] = value
                    .as_f64()
                    .filter(|x| x.is_finite() && *x >= 0.0)
                    .ok_or("产出加权系数必须是有限的非负数")?;
            }
        }
        Ok(Self {
            warmup,
            seed,
            potential,
            initial,
            daily,
            external,
            switching,
            drone_room,
            drone_target,
            weights,
            sanity,
            debt: settings["allowMaterialDebt"]
                .as_bool()
                .unwrap_or_else(|| settings.get("allowGoldDebt").is_none()),
            gold_debt: settings["allowGoldDebt"].as_bool().unwrap_or(false),
        })
    }
    pub(super) fn allow_debt(&self, r: Resource) -> bool {
        self.debt && r.raw() || self.gold_debt && r == Gold
    }
}

impl Production {
    pub fn inventory(&self, name: &str) -> Option<f64> {
        Resource::parse(name).map(|r| self.physical.balances[r])
    }
    /// Test every debit before changing any stock or publishing a receipt.
    pub(super) fn transact(&mut self, time: f64, delta: Amounts, reason: Reason) -> bool {
        let eps = if self.theoretical || self.config.external {
            EPS
        } else {
            0.0
        };
        if delta
            .iter()
            .any(|(r, x)| self.physical.balances[r] + x < -eps && !self.config.allow_debt(r))
        {
            return false;
        }
        for (r, x) in delta.iter() {
            let next = self.physical.balances[r] + x;
            self.physical.balances[r] = if eps > 0.0 && next < 0.0 && next >= -eps {
                0.0
            } else {
                next
            };
            if x >= 0.0 {
                self.physical.inflows[r] += x;
            } else {
                self.physical.outflows[r] -= x;
            }
        }
        self.transaction_count += 1;
        self.event_count += 1;
        if self.full {
            self.log
                .transaction(time, self.transaction_count, reason, delta);
        }
        true
    }
    pub(super) fn funding_wait(&self, required: Amounts) -> f64 {
        let mut wait = 0.0_f64;
        for (r, x) in required.iter() {
            if self.config.allow_debt(r) {
                continue;
            }
            let gap = x - self.physical.balances[r];
            if gap <= EPS {
                continue;
            }
            if self.config.daily[r] <= 0.0 {
                return f64::INFINITY;
            }
            wait = wait.max(gap / (self.config.daily[r] / 24.0));
        }
        if wait > EPS { wait } else { f64::INFINITY }
    }
}
