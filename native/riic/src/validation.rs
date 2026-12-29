//! Static income validation in editor room order. A backup preview overlays
//! immutable seat references and cannot alter the live or compiled roster.
use crate::{
    arrangement::OpSet,
    display::facility_label,
    model::*,
    plan::{Layer, Plan, Seat, capacity},
};
use serde_json::{Value, json};

mod groups;
#[cfg(test)]
mod tests;

#[derive(Clone)]
struct Preview<'a> {
    seats: [Option<&'a Seat>; SLOTS],
    widths: [usize; ROOMS],
    products: [Product; ROOMS],
    workaholic: OpSet,
    standby: OpSet,
    exhaust: OpSet,
    full: OpSet,
}

fn room_order() -> impl Iterator<Item = Room> {
    (OUTPUT..ROOMS)
        .chain([CENTRAL])
        .chain(DORM..OUTPUT)
        .chain(MEETING..=RECYCLE)
}

impl<'a> Preview<'a> {
    fn main(plan: &'a Plan) -> Self {
        let mut view = Self {
            seats: [None; SLOTS],
            widths: [0; ROOMS],
            products: plan.layout.products,
            workaholic: OpSet::default(),
            standby: OpSet::default(),
            exhaust: OpSet::default(),
            full: OpSet::default(),
        };
        view.apply(&plan.base);
        view
    }

    fn apply(&mut self, layer: &'a Layer) {
        for (s, seat) in &layer.slots {
            self.seats[*s] = Some(seat);
        }
        for r in 0..ROOMS {
            self.widths[r] = self.widths[r].max(layer.sizes[r]);
            if layer.products[r] != Product::None {
                self.products[r] = layer.products[r];
            }
        }
        for (index, set) in [
            (0, &mut self.full),
            (1, &mut self.exhaust),
            (5, &mut self.standby),
            (6, &mut self.workaholic),
        ] {
            set.extend(layer.policy.lists[index].iter().copied());
            for &id in &layer.policy.removed[index] {
                set.remove(id);
            }
        }
    }

    fn entries(&self) -> impl Iterator<Item = (Room, &'a Seat)> + '_ {
        room_order().flat_map(|r| self.room(r).map(move |seat| (r, seat)))
    }
    fn room(&self, r: Room) -> impl Iterator<Item = &'a Seat> + '_ {
        self.seats[slot(r, 0)..slot(r, self.widths[r])]
            .iter()
            .flatten()
            .copied()
    }
    fn required(&self, plan: &Plan, id: Op) -> bool {
        !self.workaholic.contains(id)
            && (!self.standby.contains(id)
                || self.exhaust.contains(id)
                || self.full.contains(id)
                || matches!(plan.game.name(id), "年" | "司霆惊蛰" | "九色鹿"))
    }
}

struct Issue {
    code: &'static str,
    message: String,
}
impl Issue {
    fn new(code: &'static str, message: impl Into<String>) -> Self {
        Self {
            code,
            message: message.into(),
        }
    }
    fn invalid(message: impl Into<String>) -> Self {
        Self::new("INVALID_CONFIG", message)
    }
    fn value(self, severity: &str) -> Value {
        json!({"code":self.code,"severity":severity,"message":self.message})
    }
}

fn power(plan: &Plan) -> (i32, i32) {
    let mut generated = 0;
    let mut used = 0;
    for r in 0..ROOMS {
        let level = plan.layout.levels[r] as usize;
        if level == 0 {
            continue;
        }
        match plan.layout.kinds[r] {
            Kind::Power => generated += [0, 60, 130, 270][level],
            Kind::Trading | Kind::Manufacture | Kind::Meeting | Kind::Contact | Kind::Train => {
                used += [0, 10, 30, 60][level]
            }
            Kind::Dormitory => used += [0, 10, 20, 30, 45, 65][level],
            Kind::Factory => used += 10,
            _ => (),
        }
    }
    (generated, used)
}

fn errors(plan: &Plan, view: &Preview) -> Vec<Issue> {
    let mut errors = vec![];
    let mut first = vec![NONE; plan.game.len()];
    for (r, seat) in view.entries() {
        let id = seat.primary;
        if id >= CURRENT {
            continue;
        }
        if first[id] == NONE {
            first[id] = r;
        } else {
            errors.push(Issue::new(
                "DUPLICATE_OPERATOR",
                format!(
                    "干员 {} 在 {} 和 {} 同时在岗，不可重复指派主力。",
                    plan.game.name(id),
                    facility_label(first[id], Kind::Empty),
                    facility_label(r, Kind::Empty)
                ),
            ));
        }
    }
    groups::check(plan, view, &mut errors);
    let (generation, consumption) = power(plan);
    if consumption > generation {
        errors.push(Issue::new(
            "POWER_DEFICIT",
            format!("基建总耗电量 ({consumption}) 超过总发电量 ({generation})，存在电力赤字。"),
        ));
    }
    for r in room_order() {
        let name = ROOM_IDS[r];
        let kind = plan.layout.kinds[r];
        let level = plan.layout.levels[r];
        let product = view.products[r];
        match (kind, product) {
            (Kind::Manufacture, Product::Money | Product::Orundum) => {
                let product = if product == Product::Money {
                    "money"
                } else {
                    "orundum"
                };
                errors.push(Issue::invalid(format!(
                    "制造站 {name} 产物配置无效：{product}，必须为赤金、作战记录或源石碎片。"
                )));
            }
            (
                Kind::Trading,
                Product::Gold | Product::Exp | Product::Fragment | Product::FragmentDevice,
            ) => {
                let product = match product {
                    Product::Gold => "gold",
                    Product::Exp => "exp",
                    _ => "fragment",
                };
                errors.push(Issue::invalid(format!(
                    "贸易站 {name} 产物配置无效：{product}，必须为龙门币或源石订单。"
                )));
            }
            _ => (),
        }
        let active = view.room(r).filter(|s| s.primary != NONE).count();
        let max = capacity(kind, level);
        if active > max {
            errors.push(Issue::new(
                "SLOT_OVERFLOW",
                format!("{name} 的在岗人数 ({active}) 超过了设施等级容量 ({max})。"),
            ));
        }
    }
    errors
}

fn warnings(plan: &Plan, view: &Preview) -> Vec<Issue> {
    let mut out = vec![];
    for (r, seat) in view.entries() {
        let id = seat.primary;
        if id < CURRENT
            && (!dorm(r) || id == plan.fia)
            && !view.workaholic.contains(id)
            && seat.bindings[0].candidates.is_empty()
        {
            out.push(Issue::new(
                "NO_REPLACEMENT",
                format!(
                    "{} 席位干员 ({}) 未配置替补。",
                    facility_label(r, plan.layout.kinds[r]),
                    plan.game.name(id)
                ),
            ));
        }
    }
    let key = plan.document["default"]
        .as_str()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .unwrap_or("plan1");
    for gid in 1..=3 {
        let room = format!("gaming_{gid}");
        let slots = plan.document[key][&room]["plans"]
            .as_array()
            .into_iter()
            .flatten()
            .collect::<Vec<_>>();
        if slots
            .iter()
            .any(|slot| slot["agent"].as_str().is_some_and(|s| !s.trim().is_empty()))
        {
            out.push(Issue::new(
                "UNSUPPORTED_GAMING",
                format!("活动室 ({room}) 暂不支持收益计算与电力模拟，已从电力总计中忽略。"),
            ));
        }
        for seat in slots {
            let Some(id) = seat["agent"]
                .as_str()
                .and_then(|s| plan.game.resolve(s.trim()))
            else {
                continue;
            };
            if !view.workaholic.contains(id)
                && seat["replacement"].as_array().is_none_or(|a| a.is_empty())
            {
                out.push(Issue::new(
                    "NO_REPLACEMENT",
                    format!("活动室{gid} 席位干员 ({}) 未配置替补。", plan.game.name(id)),
                ));
            }
        }
    }
    out
}

fn format_error(plan: &Plan, raw: &Value, layer: &Layer) -> Option<String> {
    if ["plan", "conf", "task"]
        .iter()
        .any(|k| raw.get(k).is_some_and(|v| !v.is_object()))
    {
        return Some("plan/conf/task 格式错误".into());
    }
    if raw
        .get("group_tasks")
        .is_some_and(|tasks| !tasks.is_array())
    {
        return Some("绑组任务必须为列表".into());
    }
    for task in &layer.requests {
        let known = std::iter::once(&plan.base)
            .chain(&plan.layers)
            .any(|source| {
                source
                    .slots
                    .iter()
                    .any(|(_, seat)| seat.bindings.iter().any(|b| b.group == task.group))
            });
        if !known {
            return Some(format!("绑组任务组名不存在：{}", plan.name(task.group)));
        }
    }
    for (name, task) in raw["task"].as_object().into_iter().flatten() {
        if let Some(r) = room_id(name)
            && !(MEETING..=RECYCLE).contains(&r)
            && task
                .as_array()
                .is_some_and(|v| v.len() > plan.base.sizes[r])
        {
            return Some(format!("任务房间或岗位数量无效：{name}"));
        }
    }
    None
}

fn preview_error(view: &Preview, raw: &Value) -> Option<String> {
    for (r, name) in ROOM_IDS.iter().enumerate().take(RECYCLE + 1).skip(MEETING) {
        if view.room(r).count() < view.widths[r] {
            return Some(format!("副表新增岗位不能使用 Current：{name}"));
        }
    }
    for (name, task) in raw["task"].as_object().into_iter().flatten() {
        if let Some(r) = room_id(name)
            && task.as_array().is_some_and(|v| v.len() > view.widths[r])
        {
            return Some(format!("副表任务缺少有效排班岗位：{name}"));
        }
    }
    None
}

/// Return the worker's validation issues in stable order, before any runtime
/// diagnostics. Only a lone unconditional backup proves isolated activation.
pub fn issues(plan: &Plan) -> Vec<Value> {
    let main = Preview::main(plan);
    let mut critical = errors(plan, &main);
    let mut advisory = warnings(plan, &main);
    for (index, layer) in plan.layers.iter().enumerate() {
        let raw = &plan.document["backup_plans"][index];
        let label = raw["name"]
            .as_str()
            .map(str::to_owned)
            .unwrap_or_else(|| (index + 1).to_string());
        if let Some(problem) = format_error(plan, raw, layer) {
            critical.push(Issue::invalid(format!("副表 {label}：{problem}")));
            continue;
        }
        let trigger = &raw["trigger"];
        let certain = plan.layers.len() == 1
            && (trigger == true || trigger.as_str().is_some_and(|s| s.trim() == "True"));
        let mut effective = main.clone();
        effective.apply(layer);
        let destination = if certain {
            &mut critical
        } else {
            &mut advisory
        };
        if let Some(problem) = preview_error(&effective, raw) {
            destination.push(Issue::invalid(format!("副表 {label}：{problem}")));
        }
        for mut error in errors(plan, &effective) {
            error.message = if certain {
                format!("副表 {label}：{}", error.message)
            } else {
                format!(
                    "副表 {label} 单独生效时：{} 实际组合将在切表前校验。",
                    error.message
                )
            };
            destination.push(error);
        }
    }
    critical
        .into_iter()
        .map(|issue| issue.value("critical"))
        .chain(advisory.into_iter().map(|issue| issue.value("warning")))
        .collect()
}
