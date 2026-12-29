//! Build the income report's input snapshot only for a full result.
//! The editor preserves fields that are not part of the scheduler's runtime
//! state. Read them from the immutable request, before any backup selection.
use crate::{
    model::{DORM, NONE, ROOM_IDS, slot},
    plan::Plan,
};
use serde_json::{Value, json};

mod options;
mod workspace;

const DRONE_CAPACITY: u16 = 250;

fn identifier<'a>(plan: &'a Plan, name: &'a str) -> &'a str {
    plan.game.resolve(name).map_or(name, |id| plan.game.id(id))
}
fn rows(v: &Value) -> &[Value] {
    v.as_array().map(Vec::as_slice).unwrap_or_default()
}
fn fields(v: &Value) -> impl Iterator<Item = (&String, &Value)> {
    v.as_object().into_iter().flatten()
}

fn policies(plan: &Plan, conf: &Value, diagnostics: &mut Vec<Value>) -> Value {
    let mut policies = conf.clone();
    for key in workspace::LISTS {
        if policies.get(key).is_none() {
            policies[key] = json!([]);
        }
    }
    for entry in policies["refresh_trading"]
        .as_array_mut()
        .into_iter()
        .flatten()
    {
        if let Some((name, suffix)) = entry.as_str().and_then(|s| s.split_once('('))
            && let Some(id) = plan.game.resolve(name.trim())
        {
            *entry = format!("{}({suffix}", plan.game.name(id)).into();
        }
    }
    for (key, _) in fields(conf) {
        if !workspace::LISTS.contains(&key.as_str())
            && !matches!(
                key.as_str(),
                "ling_xi"
                    | "free_room"
                    | "mood_limits"
                    | "operator_mood_limits"
                    | "dorm_order"
                    | "dorm_order_override"
            )
        {
            diagnostics.push(json!({"code":"UNKNOWN_POLICY","severity":"warning",
                "path":format!("mainPlan.conf.{key}"),"message":format!("保留但不执行未知策略 {key}")}));
        }
    }
    policies
}

fn slot_bindings(source: &Value) -> Value {
    std::iter::once(source).chain(rows(&source["groupBindings"])).map(|binding|{
        json!({"group":binding["groupId"].as_str().unwrap_or_default(),"replacement":binding["replacements"]})
    }).collect()
}

fn schedule(plan: &Plan) -> Value {
    let mut workspace = workspace::workspace(plan);
    let mut diagnostics = vec![];
    let conf = &mut workspace["mainPlan"]["conf"];
    let policies = policies(plan, conf, &mut diagnostics);
    // Theoretical mode patches the source and raw configuration after
    // compilation. Policies intentionally keep their earlier value.
    if plan.theoretical {
        conf["drone_room"] = json!(plan.advanced.drone_room);
    }
    let raw_conf = conf.clone();
    let mut rooms = vec![];
    let mut operators = json!({});
    let mut rest_pools = vec![];
    let mut runners = vec![];
    let mut fia = vec![];
    let facilities = &workspace["mainPlan"]["facilities"];
    let order = ROOM_IDS[..DORM]
        .iter()
        .copied()
        .chain(workspace::GAMING)
        .chain(ROOM_IDS[DORM..].iter().copied());
    for room in order {
        let facility = &facilities[room];
        if facility["level"] == 0 {
            continue;
        }
        let mut compiled = json!({
            "roomId": room,
            "type": facility["type"],
            "level": facility["level"]
        });
        if let Some(product) = facility.get("product") {
            compiled["product"] = product.clone();
        }
        let mut slots = vec![];
        let mut free = vec![];
        let mut run = vec![];
        for (i, source) in rows(&facility["slots"]).iter().enumerate() {
            let occupant = &source["occupant"];
            let primary = &occupant["operatorId"];
            let role = if occupant["kind"] == "free" {
                free.push(i);
                "free-rest"
            } else if primary == plan.game.id(plan.fia) {
                fia.push(json!({"roomId":room,"slotIndex":i,"operatorId":primary,"orderedTargets":source["replacements"]}));
                "fiammetta"
            } else if facility["type"] == "dormitory" {
                "dorm-keeper"
            } else {
                "work"
            };
            if let Some(id) = primary.as_str() {
                operators[id] = json!({"operatorId":id,"morale":24,"roomId":room,"slotIndex":i});
            }
            if facility["type"] == "trading"
                && let Some(r) = crate::model::room_id(room)
            {
                let op = plan.layout.runners[slot(r, i)];
                if op != NONE {
                    run.push(plan.game.id(op));
                }
            }
            let mut row = json!({"roomId":room,"slotIndex":i,"occupant":occupant,"primaryOperatorId":primary,
                "orderedCandidates":source["replacements"],"groupId":source["groupId"],"role":role});
            if !rows(&source["groupBindings"]).is_empty() {
                row["groupBindings"] = slot_bindings(source);
            }
            if let Some(meta) = source.get("metadata") {
                row["metadata"] = meta.clone();
            }
            slots.push(row);
        }
        if !free.is_empty() {
            rest_pools.push(json!({"roomId":room,"capacity":free.len(),"freeSlotIndices":free}));
        }
        if !run.is_empty() {
            runners.push(json!({"roomId":room,"orderedOperatorIds":run}));
        }
        compiled["capacity"] = slots.len().into();
        compiled["slots"] = Value::Array(slots);
        rooms.push(compiled);
    }
    json!({"schemaVersion":1,"rooms":rooms,"operators":operators,"restPools":rest_pools,
        "policies":policies,"rawConf":raw_conf,"runOrderPolicies":runners,
        "fiammettaPolicies":fia,"diagnostics":diagnostics,"sourceWorkspace":workspace,
        "assumptions":options::assumptions(plan)})
}

pub fn report(plan: &Plan) -> Value {
    let mut inputs = json!({});
    inputs["schedule"] = schedule(plan);
    inputs["options"] = options::options(plan, &plan.production);
    inputs
}
