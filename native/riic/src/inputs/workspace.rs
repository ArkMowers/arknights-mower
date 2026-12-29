use super::{DRONE_CAPACITY, fields, identifier, rows};
use crate::{model::*, plan::Plan};
use serde_json::{Value, json};

pub(super) const GAMING: [&str; 3] = ["gaming_1", "gaming_2", "gaming_3"];
pub(super) const LISTS: [&str; 11] = [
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

fn extra(value: &Value, keys: &[&str]) -> Value {
    fields(value)
        .filter(|(key, _)| !keys.contains(&key.as_str()))
        .map(|(key, value)| (key.clone(), value.clone()))
        .collect()
}

fn binding(plan: &Plan, raw: &Value, primary: bool) -> Value {
    let group = raw["group"].as_str().filter(|s| !s.is_empty());
    let candidates = rows(&raw["replacement"])
        .iter()
        .filter_map(Value::as_str)
        .filter(|s| !primary || !s.is_empty())
        .map(|name| identifier(plan, name))
        .collect::<Vec<_>>();
    let mut value = json!({"groupId":group,"replacements":candidates});
    let metadata = extra(
        raw,
        if primary {
            &["agent", "group", "replacement", "group_bindings"]
        } else {
            &["group", "replacement"]
        },
    );
    if metadata.as_object().is_some_and(|m| !m.is_empty()) {
        value["metadata"] = metadata;
    }
    if primary {
        let name = raw["agent"].as_str().unwrap_or_default().trim();
        value["occupant"] = match name {
            "" => json!({"kind":"empty"}),
            "Free" => json!({"kind":"free"}),
            _ => json!({"kind":"operator","operatorId":identifier(plan,name)}),
        };
        if let Some(bindings) = raw.get("group_bindings") {
            value["groupBindings"] = rows(bindings)
                .iter()
                .map(|b| binding(plan, b, false))
                .collect();
        }
    }
    value
}

// The source workspace also lists unbuilt facilities. Their editor defaults
// have no physical slots or effects in the compiled schedule.
fn facility(plan: &Plan, r: Room, raw: &Value, metadata: &mut Value) -> Value {
    let name = ROOM_IDS[r];
    let kind = match r {
        CENTRAL => Kind::Central,
        MEETING => Kind::Meeting,
        FACTORY => Kind::Factory,
        CONTACT => Kind::Contact,
        TRAIN => Kind::Train,
        RECYCLE => Kind::Recycle,
        _ if dorm(r) => Kind::Dormitory,
        _ => match raw["name"].as_str() {
            Some("制造站") => Kind::Manufacture,
            Some("贸易站") => Kind::Trading,
            Some("发电站") => Kind::Power,
            _ if (r - OUTPUT) % 3 == 2 => Kind::Power,
            _ if r >= OUTPUT + 6 => Kind::Trading,
            _ => Kind::Manufacture,
        },
    };
    let mut meta = extra(raw, &["name", "product", "plans"]);
    let mut item = json!({"roomId":name,"type":kind,"level":plan.layout.levels[r]});
    if let Some(legacy) = raw["name"].as_str().filter(|s| !s.is_empty()) {
        let fixed = match r {
            CENTRAL => "中枢",
            MEETING => "会客室",
            FACTORY => "加工站",
            CONTACT => "人力办公室",
            TRAIN => "训练室",
            _ if dorm(r) => "宿舍",
            _ => "",
        };
        if legacy != fixed && !matches!(legacy, "制造站" | "贸易站" | "发电站") {
            meta["rawName"] = legacy.into();
            if !(r == RECYCLE && legacy == "回收站") {
                item["type"] = "".into();
            }
        }
    }
    let mut product =
        Product::parse(raw["product"].as_str().unwrap_or_default()).unwrap_or_default();
    if product == Product::FragmentDevice {
        meta["rawProduct"] = raw["product"].clone();
        product = Product::Fragment;
    }
    if raw.is_null() && r >= OUTPUT {
        product = match kind {
            Kind::Trading => Product::Money,
            Kind::Manufacture if r >= OUTPUT + 3 => Product::Exp,
            Kind::Manufacture => Product::Gold,
            _ => Product::None,
        };
    }
    if product != Product::None {
        item["product"] = json!(product);
    }
    if meta.as_object().is_some_and(|m| !m.is_empty()) {
        metadata[name] = meta;
    }
    item["slots"] = rows(&raw["plans"])
        .iter()
        .map(|s| binding(plan, s, true))
        .collect();
    item
}

fn order(text: &str) -> String {
    let mut result = vec![];
    for name in text
        .split(',')
        .chain(ROOM_IDS[DORM..OUTPUT].iter().copied())
    {
        let name = name
            .rsplit_once('_')
            .filter(|(s, n)| {
                s.starts_with("dormitory_")
                    && !n.is_empty()
                    && n.bytes().all(|c| c.is_ascii_digit())
            })
            .map_or(name, |(s, _)| s);
        if room_id(name.strip_suffix("_low").unwrap_or(name)).is_some_and(dorm)
            && !result.contains(&name)
        {
            result.push(name);
        }
    }
    result.join(",")
}

fn conf(plan: &Plan, legacy_order: Option<&str>) -> Value {
    let raw = &plan.document["conf"];
    let mut conf = json!({"ling_xi":raw["ling_xi"].as_u64().filter(|&n|n<=3).unwrap_or(1),
        "exhaust_require":[],"rest_in_full":[],"resting_priority":[],"workaholic":[],
        "refresh_trading":[],"refresh_drained":[],"ope_resting_priority":[]});
    for (key, value) in fields(raw) {
        if LISTS.contains(&key.as_str()) {
            let names = if let Some(text) = value.as_str() {
                text.split([',', '，']).collect::<Vec<_>>()
            } else {
                rows(value).iter().filter_map(Value::as_str).collect()
            };
            conf[key] = names
                .into_iter()
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .map(|s| Value::from(identifier(plan, s)))
                .collect();
        } else if key != "ling_xi" {
            conf[key] = value.clone();
        }
    }
    if let Some(s) = conf["dorm_order"]
        .as_str()
        .filter(|s| !s.is_empty())
        .or(legacy_order)
    {
        conf["dorm_order"] = order(s).into();
    }
    conf
}

fn migrate(compat: &mut Value) {
    let mut warnings = Vec::new();
    if let Some(settings) = compat["unrecognizedFields"]
        .get_mut("advanced_settings")
        .and_then(Value::as_object_mut)
    {
        for key in [
            "dorm_order",
            "reload_room",
            "experimental_dorm_logic",
            "refresh_backup_plan_after_mood",
            "workshop_low_priority_rest",
        ] {
            if settings.shift_remove(key).is_some() {
                warnings.push(format!(
                    "已按 Mower alpha 迁移退役设置 advanced_settings.{key}"
                ));
            }
        }
    }
    for backup in compat["backupPlans"].as_array_mut().into_iter().flatten() {
        let Some(obj) = backup.as_object_mut() else {
            continue;
        };
        for key in ["trigger_timing", "exit_trigger_timing"] {
            if obj.shift_remove(key).is_some() {
                warnings.push(format!("已移除副表退役选项 {key}"));
            }
        }
        let Some(conf) = obj.get_mut("conf") else {
            continue;
        };
        let raw = conf["dorm_order"].as_str().unwrap_or_default();
        if !conf["dorm_order_override"].is_null() || !raw.is_empty() {
            let value = if raw.is_empty() {
                String::new()
            } else {
                order(raw)
            };
            let active = conf["dorm_order_override"]
                .as_bool()
                .unwrap_or_else(|| !value.is_empty() && value != order(""));
            conf["dorm_order"] = if active { value } else { String::new() }.into();
            conf["dorm_order_override"] = active.into();
        }
    }
    if !warnings.is_empty() {
        compat["migrationWarnings"] = json!(warnings);
    }
}

pub(super) fn workspace(plan: &Plan) -> Value {
    let doc = &plan.document;
    let key = doc["default"]
        .as_str()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .unwrap_or("plan1");
    let main = &doc[key];
    let legacy = doc["advanced_settings"]["dorm_order"]
        .as_str()
        .filter(|s| !s.is_empty());
    let mut compat = json!({
        "defaultPlanKey":key, "backupPlans":rows(&doc["backup_plans"]),
        "otherPlans":{}, "unrecognizedFields":{}, "unrecognizedRooms":{},
        "facilityMetadata":{}, "importedHasConf":doc.get("conf").is_some() || legacy.is_some(),
        "importedHasBackupPlans":doc.get("backup_plans").is_some()
    });
    let mut facilities = json!({});
    let mut present = vec![];
    for (id, room) in fields(main) {
        if room_id(id).is_some() || GAMING.contains(&id.as_str()) {
            present.push(id);
        } else {
            compat["unrecognizedRooms"][id] = room.clone();
        }
    }
    for (r, id) in ROOM_IDS.iter().enumerate() {
        facilities[*id] = facility(plan, r, &main[*id], &mut compat["facilityMetadata"]);
    }
    for id in GAMING {
        let raw = &main[id];
        facilities[id] = json!({"roomId":id,"type":"gaming","level":u8::from(raw.is_object()),
            "slots":rows(&raw["plans"]).iter().map(|s|binding(plan,s,true)).collect::<Vec<_>>()});
    }
    compat["importedPresentRooms"] = json!(present);
    for (k, v) in fields(doc) {
        if !["default", key, "conf", "backup_plans"].contains(&k.as_str()) {
            let bucket = if k.starts_with("plan") && v.is_object() {
                "otherPlans"
            } else {
                "unrecognizedFields"
            };
            compat[bucket][k] = v.clone();
        }
    }
    migrate(&mut compat);
    json!({
        "schemaVersion":8, "name":"默认排班","droneCapacity":DRONE_CAPACITY,
        "mainPlan":{"id":"plan1","name":"主力排班","facilities":facilities,"conf":conf(plan,legacy)},
        "compatibility":compat
    })
}
