use super::*;
use serde_json::json;

fn document() -> Value {
    json!({"plan1":{
        "room_1_1":{"name":"贸易站","plans":[{"agent":"芬","replacement":["香草"]}]},
        "room_3_1":{"name":"发电站","plans":[]},
        "room_3_2":{"name":"发电站","plans":[]},
        "room_3_3":{"name":"发电站","plans":[]},
        "dormitory_1":{"plans":[{"agent":"Free"}]}
    }})
}

fn sampling() -> Value {
    json!({
        "operatorMode":"maximum","warmupDays":0,"sampleDays":1,
        "expectationMode":false,"weightMode":"custom"
    })
}

#[test]
fn plans_require_the_same_income_sources_as_the_worker() {
    let engine = Engine::load_game_data(&[]).unwrap();
    let mut settings = sampling();
    settings.as_object_mut().unwrap().shift_remove("weightMode");
    assert_eq!(
        engine.compile(document(), settings).err().unwrap(),
        "产出权重来源无效"
    );
    let mut settings = sampling();
    settings["finiteInventory"] = true.into();
    assert_eq!(
        engine.compile(document(), settings).err().unwrap(),
        "库存来源无效"
    );
    let mut settings = sampling();
    assert!(engine.compile(document(), settings.clone()).is_err());
    settings["seed"] = Value::Null;
    assert!(engine.compile(document(), settings).is_err());
}

#[test]
fn idle_only_inventory_uses_catalog_staff_but_clues_require_an_observed_stage() {
    let engine = Engine::load_game_data(&[]).unwrap();
    let mut settings = sampling();
    settings["operatorMode"] = "custom".into();
    settings["operatorText"] = "香草,0,1".into();
    settings["seed"] = 1.into();
    let plan = engine.compile(document(), settings.clone()).unwrap();
    let result = engine.simulate(plan, Detail::Full).unwrap().into_value();
    assert_eq!(result["success"], true);
    let mut missing = document();
    missing["plan1"]["meeting"] = json!({
        "plans":[{"agent":"令","replacement":["豆苗"]}]
    });
    let plan = engine.compile(missing, settings).unwrap();
    for detail in [Detail::Score, Detail::Full] {
        let result = engine.simulate(plan.clone(), detail).unwrap().into_value();
        assert_eq!(result["success"], false);
        assert_eq!(result["error"], "缺少会客室干员练度：char_2023_ling");
        assert!(
            result["diagnostics"]
                .as_array()
                .unwrap()
                .iter()
                .all(|d| d["code"] != "BACKUP_EXECUTION_FAILED")
        );
    }
}

#[test]
fn legacy_sampling_and_integral_json_days_match_the_explicit_options() {
    let engine = Engine::load_game_data(&[]).unwrap();
    let mut settings = sampling();
    settings["seed"] = 42.into();
    let explicit = engine.compile(document(), settings.clone()).unwrap();
    settings
        .as_object_mut()
        .unwrap()
        .shift_remove("expectationMode");
    settings["sampleDays"] = json!(1.0);
    settings["warmupDays"] = json!(-0.0);
    let implicit = engine.compile(document(), settings.clone()).unwrap();
    assert!(!implicit.theoretical);
    assert_eq!(
        engine
            .simulate(implicit, Detail::Full)
            .unwrap()
            .into_value(),
        engine
            .simulate(explicit, Detail::Full)
            .unwrap()
            .into_value()
    );
    settings.as_object_mut().unwrap().shift_remove("seed");
    settings["expectationMode"] = Value::Null;
    let default = engine.compile(document(), settings.clone()).unwrap();
    assert!(default.theoretical);
    settings["sampleDays"] = json!(1.5);
    assert!(engine.compile(document(), settings).is_err());
}

#[test]
fn missing_manual_inventory_does_not_emit_a_finite_stock_diagnostic() {
    let engine = Engine::load_game_data(&[]).unwrap();
    let mut settings = sampling();
    settings["seed"] = 0.into();
    settings["finiteInventory"] = true.into();
    settings["inventorySource"] = "manual".into();
    for finite in [false, true] {
        if finite {
            settings["initialInventory"] = json!({});
        }
        let plan = engine.compile(document(), settings.clone()).unwrap();
        let full = engine.simulate(plan, Detail::Full).unwrap().into_value();
        let report = &full["simulationReport"];
        assert_eq!(
            report["production"]["assumptions"]["inventoryMode"],
            if finite { "finite" } else { "unlimited" }
        );
        assert_eq!(
            report["diagnostics"]
                .as_array()
                .unwrap()
                .iter()
                .any(|d| d["code"] == "FINITE_INVENTORY_MODEL"),
            finite
        );
    }
}

#[test]
fn full_reports_reproduce_warmup_and_isolate_cached_rosters() {
    let engine = Engine::load_game_data(&[]).unwrap();
    let mut settings = sampling();
    settings["warmupDays"] = 1.into();
    settings["fixedSeed"] = 42.into();
    let maximum = engine.compile(document(), settings.clone()).unwrap();
    settings["operatorMode"] = "cache".into();
    settings["cachedOperators"] = json!([
        {"operator":"芬","elitePhase":0,"level":1},
        {"operator":"香草","elitePhase":0,"level":1}
    ]);
    let plan = engine.compile(document(), settings).unwrap();
    assert!(!Arc::ptr_eq(&maximum.game, &plan.game));
    let id = plan.game.lookup("芬").unwrap();
    assert_eq!(plan.game.ops[id].elite_phase, 0);
    assert!(maximum.game.ops[id].elite_phase > 0);

    let first = engine
        .simulate(plan.clone(), Detail::Full)
        .unwrap()
        .into_value();
    let repeated = engine
        .simulate(plan.clone(), Detail::Full)
        .unwrap()
        .into_value();
    assert_eq!(first, repeated);
    let mut settings = plan.settings.clone();
    settings["seed"] = 43.into();
    let other = engine.compile(document(), settings).unwrap();
    let second = engine.simulate(other, Detail::Full).unwrap().into_value();
    let a = &second["simulationReport"];
    let b = &first["simulationReport"];
    assert_eq!(a["inputs"]["options"]["production"]["seed"], 43);
    assert_eq!(a["production"]["assumptions"]["seed"], 43);
    assert_eq!(b["inputs"]["options"]["production"]["seed"], 42);
    assert_ne!(a["production"]["events"], b["production"]["events"]);
    assert!((a["elapsedHours"].as_f64().unwrap() - 48.).abs() < 1e-6);
    assert!((a["observedHours"].as_f64().unwrap() - 24.).abs() < 1e-6);
}
