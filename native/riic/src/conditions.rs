//! Compile effective backup groups and evaluate pure selections against a physical
//! or projected scheduling state. A rule's dependencies include its memberships.
mod expression;
mod parser;

use crate::catalog::GameData;
use crate::model::{Diagnostics, NONE, Op, Product, ROOMS, Room};
use expression::Expr;
use serde_json::Value;

#[derive(Copy, Clone, Debug, Eq, PartialEq, Hash)]
pub struct Selection {
    pub plans: u128,
    pub groups: u128,
}

impl Default for Selection {
    fn default() -> Self {
        Self {
            plans: 0,
            groups: 1,
        }
    }
}

/// An absent observation uses the physical room and configured primary supplied
/// by the caller. current_mood is distinct from the last observed mood.
#[derive(Clone, Copy, Debug)]
pub struct Worker<'a> {
    pub current_room: Room,
    pub current_index: i32,
    pub room: Room,
    pub index: i32,
    pub mood: f64,
    pub current_mood: Option<f64>,
    pub upper_limit: f64,
    pub lower_limit: f64,
    pub group: &'a str,
    pub workaholic: bool,
    pub exhaust_require: bool,
    pub rest_in_full: bool,
    pub operator_type: &'a str,
    pub resting_priority: &'a str,
}

impl Default for Worker<'_> {
    fn default() -> Self {
        Self {
            current_room: NONE,
            current_index: -1,
            room: NONE,
            index: -1,
            mood: 24.,
            current_mood: None,
            upper_limit: 24.,
            lower_limit: 0.,
            group: "",
            workaholic: false,
            exhaust_require: false,
            rest_in_full: false,
            operator_type: "low",
            resting_priority: "low",
        }
    }
}

pub trait Input {
    fn worker(&self, op: Op) -> Worker<'_>;
    /// The common placement tests need neither a forecast nor policy fields.
    fn worker_room(&self, op: Op) -> Room {
        self.worker(op).current_room
    }
    fn worker_current_mood(&self, op: Op) -> Option<f64> {
        self.worker(op).current_mood
    }
    fn time(&self) -> f64 {
        0.
    }
    fn maintenance_start(&self) -> Option<f64> {
        None
    }
    fn maintenance_duration(&self) -> Option<f64> {
        None
    }
    fn party_time(&self) -> Option<i64> {
        None
    }
    /// Gold, fragments, orirock, devices, LMD and experience in ledger order.
    fn inventory(&self) -> Option<[f64; 6]> {
        None
    }
    fn products(&self) -> Option<&[Product; ROOMS]> {
        None
    }
    fn group_mood(&self, _name: &str, _maximum: bool) -> Result<f64, String> {
        Err("缺少绑组心情观测状态".into())
    }
}

#[derive(Debug, Clone)]
pub struct Rule {
    pub id: String,
    pub name: String,
    pub timing: u16,
    pub exit_timing: u16,
    pub participants: Vec<Op>,
    pub uses_inventory: bool,
    pub uses_facility_product: bool,
    pub uses_current_mood: bool,
    pub uses_major_maintenance: bool,
    pub uses_mastery_plan: bool,
    pub uses_crafting_plan: bool,
    pub own_major_maintenance: bool,
    pub maintenance_groups: u128,
    pub condition_waitable: bool,
    pub memberships: u128,
    pub exclusive: bool,
    pub excluded: u128,
    condition: Expr,
}

fn extend_names(target: &mut Vec<Op>, source: &[Op]) {
    for &op in source {
        if !target.contains(&op) {
            target.push(op);
        }
    }
}

impl Rule {
    fn compile(game: &GameData, id: String, name: String, trigger: &Value) -> Result<Self, String> {
        let (condition, deps) = parser::compile(game, trigger).map_err(|s| format!("副表：{s}"))?;
        Ok(Self {
            id,
            name,
            timing: 600,
            exit_timing: 600,
            uses_inventory: deps.inventory,
            uses_facility_product: deps.product,
            uses_current_mood: deps.mood,
            uses_major_maintenance: deps.maintenance,
            own_major_maintenance: deps.maintenance,
            uses_mastery_plan: deps.mastery,
            uses_crafting_plan: deps.crafting,
            maintenance_groups: 0,
            condition_waitable: !deps.ops.is_empty() && !deps.other,
            participants: deps.ops,
            memberships: 0,
            exclusive: false,
            excluded: 0,
            condition,
        })
    }

    pub fn evaluate(&self, input: &impl Input) -> Result<bool, String> {
        self.condition
            .eval(input)
            .map(|v| v.truth())
            .map_err(|s| format!("副表：{s}"))
    }

    fn include(&mut self, group: &Rule, bit: u128) {
        extend_names(&mut self.participants, &group.participants);
        self.condition_waitable &= group.condition_waitable;
        self.uses_inventory |= group.uses_inventory;
        self.uses_facility_product |= group.uses_facility_product;
        self.uses_current_mood |= group.uses_current_mood;
        self.uses_major_maintenance |= group.uses_major_maintenance;
        self.uses_mastery_plan |= group.uses_mastery_plan;
        self.uses_crafting_plan |= group.uses_crafting_plan;
        if group.uses_major_maintenance {
            self.maintenance_groups |= bit;
        }
    }
}

#[derive(Debug, Clone, Default)]
pub struct Conditions {
    pub plans: Vec<Rule>,
    /// Default group (bit zero) followed by the original nondefault order.
    pub groups: Vec<Rule>,
    pub observation_names: Vec<Op>,
    pub condition_observation_names: Vec<Vec<Op>>,
    observed_plans: u128,
    observed_groups: u128,
    exclusive: u128,
    current_mood: bool,
    maintenance: bool,
    inventory: bool,
    product: bool,
}

fn timing(s: &str) -> u16 {
    match s.to_ascii_uppercase().as_str() {
        "BEGINNING" => 0,
        "BEFORE_WORK" => 100,
        "BEFORE_DORM" => 200,
        "BEFORE_PLANNING" => 300,
        "END" => 999,
        _ => 600,
    }
}

fn list<'a>(value: &'a Value, error: &str) -> Result<&'a [Value], String> {
    if value.is_null() {
        return Ok(&[]);
    }
    value
        .as_array()
        .map(Vec::as_slice)
        .ok_or_else(|| error.to_owned())
}

fn ids_mask(ids: &[&str], values: &Value) -> Option<u128> {
    let mut bits = 0u128;
    for value in values.as_array()? {
        let id = value.as_str()?;
        let bit = 1u128 << ids.iter().position(|&s| s == id)?;
        if bits & bit != 0 {
            return None;
        }
        bits |= bit;
    }
    Some(bits)
}

fn compile_groups(game: &GameData, raw: &[Value]) -> Result<Vec<Rule>, String> {
    const INVALID: &str = "副表分组名称或标识无效，标识不能重复";
    const EXCLUSIONS: &str = "副表分组的互斥对象无效，不能重复、引用自身或默认分组";
    let mut ids = vec!["default"];
    let mut items = vec![None];
    let mut legacy = 0u128;
    for item in raw {
        let id = item["id"]
            .as_str()
            .filter(|s| !s.is_empty())
            .ok_or(INVALID)?;
        if item["name"].as_str().is_none_or(str::is_empty) {
            return Err(INVALID.into());
        }
        if id == "default" {
            if items[0].replace(item).is_some() {
                return Err(INVALID.into());
            }
            continue;
        }
        if ids.contains(&id) {
            return Err(INVALID.into());
        }
        if ids.len() == 128 {
            return Err("Unsupported: 副表分组含默认分组超过 128 项".into());
        }
        if item.get("exclusive_with").is_none() {
            legacy |= 1 << ids.len();
        }
        ids.push(id);
        items.push(Some(item));
    }
    let mut exclusions = vec![0u128; ids.len()];
    for (i, item) in items.iter().enumerate() {
        let Some(item) = item else { continue };
        let bit = 1u128 << i;
        let mask = match item.get("exclusive_with") {
            Some(v) => ids_mask(&ids, v).ok_or(EXCLUSIONS)?,
            None if i == 0 => 0,
            None => legacy & !bit,
        };
        if mask & (1 | bit) != 0 || i == 0 && mask != 0 {
            return Err(EXCLUSIONS.into());
        }
        exclusions[i] |= mask;
        for j in indices(mask) {
            exclusions[j] |= bit;
        }
    }
    let mut groups = Vec::with_capacity(items.len());
    for (i, item) in items.into_iter().enumerate() {
        let name = item.and_then(|v| v["name"].as_str()).unwrap_or("默认分组");
        let default = Value::Bool(i == 0 || legacy & (1 << i) == 0);
        let trigger = if i == 0 {
            &default
        } else {
            item.and_then(|v| v.get("trigger")).unwrap_or(&default)
        };
        let mut group = Rule::compile(game, ids[i].into(), name.into(), trigger)?;
        group.excluded = exclusions[i];
        groups.push(group);
    }
    Ok(groups)
}

fn indices(mut bits: u128) -> impl Iterator<Item = usize> {
    std::iter::from_fn(move || {
        if bits == 0 {
            return None;
        }
        let i = bits.trailing_zeros() as usize;
        bits &= bits - 1;
        Some(i)
    })
}

impl Conditions {
    pub fn compile(game: &GameData, plan: &Value, diag: &mut Diagnostics) -> Result<Self, String> {
        Self::compile_with_maintenance(game, plan, diag, None)
    }
    pub fn compile_with_maintenance(
        game: &GameData,
        plan: &Value,
        diag: &mut Diagnostics,
        maintenance_start: Option<f64>,
    ) -> Result<Self, String> {
        let groups = compile_groups(game, list(&plan["backup_groups"], "副表分组必须为列表")?)?;
        let ids: Vec<_> = groups.iter().map(|g| g.id.as_str()).collect();
        let raw = match plan.get("backup_plans") {
            Some(Value::Array(items)) => items.as_slice(),
            Some(_) => return Err("Invalid Mower JSON: \"backup_plans\" must be an array".into()),
            None => &[],
        };
        if raw.len() > 128 {
            return Err("Unsupported: 副表超过 128 项".into());
        }
        let mut plans = Vec::with_capacity(raw.len());
        for (i, p) in raw.iter().enumerate() {
            if !p.is_object() {
                return Err(format!("副表：#{} 格式错误", i + 1));
            }
            let number = format!("#{}", i + 1);
            let name = p["name"].as_str().unwrap_or(&number);
            let memberships = if p["group_ids"].is_null() {
                1
            } else {
                ids_mask(&ids, &p["group_ids"]).unwrap_or(0)
            };
            let exclusive = match &p["type"] {
                Value::Null => false,
                Value::String(s) if s == "exclusive" => true,
                Value::String(s) if s == "global" => false,
                _ => return Err("副表分组或类型无效".into()),
            };
            if memberships == 0 {
                return Err("副表分组或类型无效".into());
            }
            let mut rule = Rule::compile(game, number.clone(), name.into(), &p["trigger"])
                .map_err(|e| format!("副表：{name}：{e}"))?;
            rule.memberships = memberships;
            rule.exclusive = exclusive;
            rule.timing = timing(p["trigger_timing"].as_str().unwrap_or_default());
            rule.exit_timing = p["exit_trigger_timing"]
                .as_str()
                .filter(|s| !s.is_empty())
                .map(timing)
                .unwrap_or(rule.timing);
            for j in indices(memberships & !1) {
                rule.include(&groups[j], 1 << j);
            }
            plans.push(rule);
        }
        if maintenance_start.is_none() && plans.iter().any(|p| p.uses_major_maintenance) {
            diag.add(
                "MOWER_MAINTENANCE_ASSUMPTION",
                "未提供维护时间，本次模拟没有停服窗口",
            );
        }
        if plans.iter().any(|p| p.uses_mastery_plan) {
            diag.add("MOWER_MASTERY_PLAN_ASSUMPTION","本次模拟固定为无未完成的训练计划且未在训练、训练室不受保护，不模拟训练进度、保护变化或计划完成时刻");
        }
        if plans.iter().any(|p| p.uses_crafting_plan) {
            diag.add(
                "MOWER_CRAFTING_PLAN_ASSUMPTION",
                "本次模拟固定为无自动养成合成计划，不模拟合成内容或材料准备进度",
            );
        }
        let mut out = Self {
            plans,
            groups,
            ..Self::default()
        };
        for rule in out.plans.iter().chain(out.groups.iter().skip(1)) {
            extend_names(&mut out.observation_names, &rule.participants);
            out.current_mood |= rule.uses_current_mood;
            out.maintenance |= rule.uses_major_maintenance;
            out.inventory |= rule.uses_inventory;
            out.product |= rule.uses_facility_product;
        }
        let waitable = out.groups.iter().skip(1).all(|g| g.condition_waitable);
        for (i, p) in out.plans.iter().enumerate() {
            if p.uses_inventory || p.uses_facility_product {
                out.observed_plans |= 1 << i;
            }
            if p.exclusive {
                out.exclusive |= 1 << i;
            }
            let mut names = Vec::new();
            if p.condition_waitable && waitable {
                names.extend_from_slice(&p.participants);
                for g in out.groups.iter().skip(1) {
                    extend_names(&mut names, &g.participants);
                }
            }
            out.condition_observation_names.push(names);
        }
        for (i, g) in out.groups.iter().enumerate().skip(1) {
            if g.uses_inventory || g.uses_facility_product {
                out.observed_groups |= 1 << i;
            }
        }
        Ok(out)
    }

    pub fn uses_inventory(&self) -> bool {
        self.inventory
    }
    pub fn uses_facility_product(&self) -> bool {
        self.product
    }
    pub fn uses_current_mood(&self) -> bool {
        self.current_mood
    }
    pub fn uses_major_maintenance(&self) -> bool {
        self.maintenance
    }

    pub fn select(&self, input: &impl Input, previous: Selection) -> Result<Selection, String> {
        let mut selected = Selection::default();
        for (i, g) in self.groups.iter().enumerate().skip(1) {
            // Even a blocked group is evaluated, so errors remain observable.
            if g.evaluate(input)? && selected.groups & g.excluded == 0 {
                selected.groups |= 1 << i;
            }
        }
        for (i, p) in self.plans.iter().enumerate() {
            if selected.groups & p.memberships != 0 && p.evaluate(input)? {
                selected.plans |= 1 << i;
            }
        }
        let exclusive = self.exclusive & selected.plans;
        let mut occupied = 0u128;
        for i in indices(exclusive & previous.plans).chain(indices(exclusive & !previous.plans)) {
            let groups = self.plans[i].memberships & selected.groups;
            if groups & occupied != 0 {
                selected.plans &= !(1 << i);
            } else {
                occupied |= groups;
            }
        }
        Ok(selected)
    }

    pub fn observation_signature(
        &self,
        input: &impl Input,
    ) -> Result<Option<(u128, u128)>, String> {
        if self.observed_plans | self.observed_groups == 0 {
            return Ok(None);
        }
        let (mut plans, mut groups) = (0u128, 0u128);
        for i in indices(self.observed_plans) {
            if self.plans[i].evaluate(input)? {
                plans |= 1 << i;
            }
        }
        for i in indices(self.observed_groups) {
            if self.groups[i].evaluate(input)? {
                groups |= 1 << i;
            }
        }
        Ok(Some((plans, groups)))
    }
}

#[cfg(test)]
mod tests;
