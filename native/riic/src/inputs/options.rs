use super::DRONE_CAPACITY;
use crate::{
    model::{NONE, ROOM_IDS},
    plan::Plan,
    production::Settings,
};
use indexmap::IndexSet;
use serde_json::{Value, json};

// Defaults are reported in compiler order, even when the caller explicitly
// supplied a setting equal to its default.
pub(super) fn assumptions(p: &Plan) -> Value {
    let a = &p.advanced;
    let raw = &p.document["advanced_settings"];
    let mut values = json!({
        "schemaVersion":1,
        "predictiveMoodControl":a.test_mood_calculation,
        "initialMorale":24,
        "enableParty":false,
        "leifengMode":true,
        "droneIntervalHours":a.drone_interval,
        "droneCountLimit":a.drone_count_limit,
        "reloadRooms":[],
        "maaGapHours":3,
        "restingThreshold":a.resting_threshold,
        "rescueThreshold":a.rescue_threshold,
        "freeRoom":a.free_room,
        "dormOrder":"",
        "groupRestInFullOnMoodGap":a.group_rest_in_full_on_mood_gap,
        "groupMoodGapThresholdMinutes":a.group_mood_gap_threshold_minutes.unwrap_or(if p.power_count==2 {90} else {60}),
        "groupMoodGapMaxExtraWaitHours":a.group_mood_gap_max_extra_wait_hours,
        "groupMoodGapExclusions":a.group_mood_gap_exclusions.iter().collect::<IndexSet<_>>().into_iter().collect::<Vec<_>>(),
        "mergeIntervalMinutes":a.merge_interval,
        "enableMastery":true,
        "fiammettaFool":a.fia_fool,
        "fiammettaThreshold":a.fia_threshold,
        "operatorMorale":{},
        "dormAtmosphere":0,
        "initialGold":0,
        "initialFragments":0,
        "initialDrones":0,
        "collectionIntervalHours":0,
        "operationDurationHours":0,
        "horizonHours":2160,
        "elitePhase":2,
        "currentOccupants":{}
    });
    let overrides = [
        ("predictiveMoodControl", "test_mood_calculation"),
        ("droneIntervalHours", "drone_interval"),
        ("droneCountLimit", "drone_count_limit"),
        ("restingThreshold", "resting_threshold"),
        ("rescueThreshold", "rescue_threshold"),
        ("freeRoom", "free_room"),
        ("groupRestInFullOnMoodGap", "group_rest_in_full_on_mood_gap"),
        (
            "groupMoodGapThresholdMinutes",
            "group_mood_gap_threshold_minutes",
        ),
        (
            "groupMoodGapMaxExtraWaitHours",
            "group_mood_gap_max_extra_wait_hours",
        ),
        ("groupMoodGapExclusions", "group_mood_gap_exclusions"),
        ("mergeIntervalMinutes", "merge_interval"),
        ("fiammettaFool", "fia_fool"),
        ("fiammettaThreshold", "fia_threshold"),
    ];
    let defaults = values
        .as_object()
        .unwrap()
        .keys()
        .filter(|key| {
            !overrides
                .iter()
                .any(|(field, source)| key == field && raw.get(*source).is_some())
        })
        .cloned()
        .collect::<Vec<_>>();
    if raw.get("dorm_isolation").is_some() {
        values["dormIsolation"] = a
            .dorm_isolation
            .iter()
            .map(|group| {
                let ids = group
                    .iter()
                    .map(|name| super::identifier(p, name))
                    .collect::<IndexSet<_>>();
                Value::Array(ids.into_iter().map(Value::from).collect())
            })
            .collect();
    }
    values["groupRestingThresholds"] = raw
        .get("group_resting_thresholds")
        .cloned()
        .unwrap_or_else(|| json!({}));
    values["dataVersion"] = json!(p.game.source_version);
    values["compilerVersion"] = "2-predictive-mood-control-v1".into();
    values["levelSource"] = if p.document["facility_levels"]
        .as_object()
        .is_some_and(|levels| !levels.is_empty())
    {
        "saved-with-inferred-fallback"
    } else {
        "workspace-inferred"
    }
    .into();
    values["importSource"] = "workspace".into();
    values["defaultsApplied"] = json!(defaults);
    values["runOrderSimulationMode"] = "ideal".into();
    values["theoreticalMode"] = p.theoretical.into();
    values["idealRunOrderWakeOnly"] = (!p.theoretical).into();
    values["droneRoom"] = json!((!a.drone_room.is_empty()).then_some(&a.drone_room));
    values
}

pub(super) fn options(p: &Plan, config: &Settings) -> Value {
    let raw = &p.settings;
    let mut production = if config.potential {
        json!({"outputMode":"potential"})
    } else {
        // The physical ledger also tracks drones. They are not a supplied stock item.
        let mut initial = json!(config.initial);
        initial.as_object_mut().unwrap().shift_remove("drone");
        json!({"outputMode":"settled", "inventoryMode":"finite", "initialResources":initial})
    };
    production["allowMaterialDebt"] = config.debt.into();
    if let Some(debt) = raw["allowGoldDebt"].as_bool() {
        production["allowGoldDebt"] = debt.into();
    }
    production["dailyExternalResources"] = json!(config.daily);
    production["runOrderMode"] = "ideal".into();
    production["expectationMode"] = p.theoretical.into();
    production["theoreticalMode"] = p.theoretical.into();
    if let Some(seed) = config.seed {
        production["seed"] = seed.into();
    }
    production["droneTarget"] = config.drone_target.into();
    if config.drone_room != NONE {
        let name = ROOM_IDS[config.drone_room];
        production["droneRoomId"] = name.into();
        if config.drone_target == "trading" {
            production["droneTradingRoomId"] = name.into();
        }
    }
    let [exp, gold, orders, fragments, orundum] = config.weights;
    let mut weights =
        json!({"exp":exp,"gold":gold,"orders":orders,"fragments":fragments,"orundum":orundum});
    let source = match raw["weightMode"].as_str() {
        Some("mower") => raw.get("mowerWeights"),
        Some("custom") => raw.get("productionWeights"),
        _ => None,
    };
    if let Some(fields) = source.and_then(Value::as_object) {
        weights.as_object_mut().unwrap().extend(fields.clone());
    }
    let mut options = json!({
        "schedulingModel":"mower-alpha", "warmupHours":p.warmup, "sampleHours":p.sample,
        "maxStepHours":0.25, "maxEvents":p.max_steps, "warmupModel":"hourly",
        "recordSegments":true, "productionWeights":weights,
        "production":production, "efficiencyResources":{"droneCapacity":DRONE_CAPACITY}
    });
    if let Some(jaye) = raw.get("jayeElite0") {
        options["jayeElite0"] = jaye.clone();
    }
    if let Some(owned) = &p.game.owned {
        options["operatorInventory"] = if raw["operatorMode"] == "cache" {
            raw["cachedOperators"].clone()
        } else {
            // Preserve the entered identifier, including char IDs versus display names.
            let lines = raw["operatorText"]
                .as_str()
                .unwrap_or_default()
                .lines()
                .filter(|s| !s.trim().is_empty());
            lines
                .zip(owned)
                .map(|(line, &id)| {
                    let op = &p.game.ops[id];
                    let name = line
                        .split([',', '，', '\t'])
                        .next()
                        .unwrap_or_default()
                        .trim();
                    json!({"operator":name,"elitePhase":op.elite_phase,"level":op.level})
                })
                .collect()
        };
    }
    options
}
