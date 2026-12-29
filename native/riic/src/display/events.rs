use super::{number, operator_name, rows, string};
use crate::catalog::GameData;
use indexmap::IndexSet;
use serde_json::{Value, json};

fn label(kind: &str) -> Option<&'static str> {
    Some(match kind {
        "shift-off" => "下班休息",
        "shift-on" => "上班",
        "fiammetta" => "菲亚梅塔充能",
        "backup-plan" => "副表切换",
        "backup-task" => "副表任务",
        "rest-limit-release" => "离开宿舍",
        "rest-bed-takeover" => "宿舍换人",
        "exhaust-support" => "用尽支援",
        "order-completed" => "订单完成",
        "order-collected" => "交付订单",
        "product-switched" => "切换产物",
        "product-switch-drone" => "切产物使用无人机",
        "trade-drone" | "native-trade-drone" => "贸易加速",
        "manufacture-drone" | "native-manufacture-drone" => "制造加速",
        "recycle-collected" => "回收站收取",
        _ => return None,
    })
}

// Exact half cents are odd multiples of 1/8 in binary. JS toFixed rounds
// these away from zero. Avoid scaling the other values before rounding.
fn amount(x: f64) -> String {
    if (x * 4.).fract().abs() == 0.5 {
        number((x * 100.).round() / 100.)
    } else {
        number(format!("{x:.2}").parse().unwrap_or(x))
    }
}

fn detail(e: &Value, game: &GameData) -> String {
    let mut parts = Vec::new();
    let field = if e["operators"].is_array() {
        "operators"
    } else {
        "operatorIds"
    };
    let ids = rows(e, field)
        .iter()
        .filter_map(Value::as_str)
        .map(|id| {
            game.resolve(id)
                .filter(|&op| game.id(op) == id)
                .map_or(id, |op| game.name(op))
        })
        .collect::<Vec<_>>()
        .join("、");
    if !ids.is_empty() {
        parts.push(ids)
    }
    let backup = string(e, "backupName");
    if !backup.is_empty() {
        let suffix = match e["active"].as_bool() {
            Some(true) => "（启用）",
            Some(false) => "（退出）",
            None => "",
        };
        parts.push(format!("{backup}{suffix}"))
    }
    let product = string(e, "toProduct");
    if !product.is_empty() {
        parts.push(format!(
            "{} → {product}",
            e["fromProduct"].as_str().unwrap_or("undefined")
        ))
    }
    if let Some(x) = e["amount"].as_f64() {
        parts.push(format!("数量 {}", amount(x)))
    }
    if let Some(order) = e["order"].as_object() {
        let value = |key: &str| number(order.get(key).and_then(Value::as_f64).unwrap_or(0.));
        parts.push(format!(
            "龙门币 {} · 赤金消耗 {} · 合成玉 {}",
            value("lmdReward"),
            value("goldCost"),
            value("orundumReward")
        ))
    }
    parts.join("；")
}

pub(super) fn log(
    report: &Value,
    game: &GameData,
    warmup: f64,
    production: Option<&crate::production::ProductionLog>,
) -> (Value, Value) {
    enum Entry<'a> {
        Json(&'a Value),
        Production(&'a crate::production::ProductionLog, usize),
    }
    let mut drone_rooms = IndexSet::new();
    let mut events = Vec::new();
    for (source, production) in [(report, false), (&report["production"], true)] {
        for e in rows(source, "events") {
            let kind = string(e, "type");
            let room = string(e, "roomId");
            if production {
                if room.is_empty() {
                    continue;
                }
                if (kind == "drone" || kind.ends_with("-drone"))
                    && e["amount"].as_f64().unwrap_or(0.) > 0.
                {
                    drone_rooms.insert(room);
                }
                if label(kind).is_none() {
                    continue;
                }
            }
            if let Some(t) = e["time"].as_f64().filter(|&t| t >= warmup) {
                events.push((t, Entry::Json(e)))
            }
        }
    }
    // Walk the typed log once. Ledger updates do not need temporary JSON
    // objects. The dashboard displays only the 5,000 latest visible events.
    if let Some(p) = production {
        for i in 0..p.len() {
            let Some(room) = p.room(i) else { continue };
            let kind = p.kind(i);
            if (kind == "drone" || kind.ends_with("-drone"))
                && p.event(i)["amount"].as_f64().unwrap_or(0.) > 0.
            {
                drone_rooms.insert(room);
            }
            if p.time(i) >= warmup && label(kind).is_some() {
                events.push((p.time(i), Entry::Production(p, i)));
            }
        }
    }
    // Keep scheduler entries before production entries at the same time.
    events.sort_by(|a, b| b.0.total_cmp(&a.0));
    let total = events.len();
    let mut log = json!({"total":total});
    log["entries"] = events
        .into_iter()
        .take(5000)
        .map(|(t, entry)| {
            let value;
            let e = match entry {
                Entry::Json(e) => e,
                Entry::Production(p, i) => {
                    value = p.event(i);
                    &value
                }
            };
            let kind = string(e, "type");
            json!({
                "hours":t-warmup, "type":label(kind).unwrap_or(kind),
                "room":string(e,"roomId"), "detail":detail(e,game)
            })
        })
        .collect();
    (log, json!(drone_rooms))
}

#[derive(serde::Serialize)]
#[serde(rename_all = "camelCase")]
pub(super) struct Marker {
    time: f64,
    #[serde(rename = "type")]
    kind: String,
    label: String,
    description: String,
    operator_ids: Vec<Value>,
    icon: &'static str,
    color: &'static str,
}

pub(super) fn markers(report: &Value, game: &GameData, warmup: f64, total: f64) -> Vec<Marker> {
    let mut events = Vec::new();
    for e in rows(report, "events") {
        let time = (e["time"].as_f64().unwrap_or(0.) - warmup).max(0.);
        if time > total {
            continue;
        }
        let kind = string(e, "type");
        let ids = rows(e, "operators");
        let ops = ids
            .iter()
            .filter_map(Value::as_str)
            .map(|id| operator_name(game, id))
            .collect::<Vec<_>>()
            .join("、");
        let target = if ops.is_empty() {
            "指定干员"
        } else {
            ops.as_str()
        };
        let backup = string(e, "backupName");
        let timing = string(e, "timing");
        let (label, desc, icon, color) = match kind {
            "fiammetta" => (
                "菲亚梅塔心情互换".into(),
                format!("菲亚梅塔将自身充沛心情转移至 {target}"),
                "🕊️",
                "#f59e0b",
            ),
            "backup-plan" => {
                let (action, mode) = if e["active"] == true {
                    ("启用", "激活")
                } else {
                    ("退出", "停用")
                };
                (
                    format!("副表{action}: {backup}"),
                    format!("副表【{backup}】在 {timing} 阶段切换为{mode}"),
                    "🔄",
                    "#8b5cf6",
                )
            }
            "backup-task" => (
                format!("副表任务: {backup}"),
                format!("副表【{backup}】在 {timing} 阶段执行任务：{target}"),
                "⚡",
                "#a855f7",
            ),
            "shift-on" => (
                "进驻上岗".into(),
                format!("{ops} 进驻设施"),
                "🟢",
                "#10b981",
            ),
            "shift-off" => (
                "下班休息".into(),
                format!("{ops} 心情耗尽/换班下岗"),
                "🟡",
                "#f59e0b",
            ),
            _ => continue,
        };
        events.push(Marker {
            time,
            kind: kind.to_owned(),
            label,
            description: desc,
            operator_ids: ids.to_vec(),
            icon,
            color,
        });
    }
    events
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn fixed_precision() {
        assert_eq!(amount(1.125), "1.13");
        assert_eq!(amount(-0.125), "-0.13");
        assert_eq!(amount(1.005), "1");
        assert_eq!(amount(1.375), "1.38");
    }
}
