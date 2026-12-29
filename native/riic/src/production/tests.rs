use super::*;
use std::sync::OnceLock;

const R: Room = OUTPUT;
fn game() -> &'static GameData {
    static DATA: OnceLock<GameData> = OnceLock::new();
    DATA.get_or_init(|| GameData::bundled().unwrap())
}
fn id(name: &str) -> Op {
    game().lookup(name).unwrap()
}
struct Scene {
    time: f64,
    layout: Layout,
    board: Board,
    desired: [Product; ROOMS],
    runners: [Op; SLOTS],
    mood: Vec<f64>,
    entered: Vec<f64>,
    eval: [RoomEval; ROOMS],
    target: Room,
}
impl Scene {
    fn one(product: Product) -> Self {
        let mut layout = Layout::default();
        layout.kinds[R] = if valid_recipe(product) {
            Kind::Manufacture
        } else {
            Kind::Trading
        };
        layout.levels[R] = 3;
        layout.products[R] = product;
        let mut board = Board {
            products: layout.products,
            ..Default::default()
        };
        board.slots[slot(R, 0)] = id("杜林");
        Self {
            time: 0.0,
            desired: layout.products,
            layout,
            board,
            runners: [NONE; SLOTS],
            mood: vec![24.0; game().len()],
            entered: vec![0.0; game().len()],
            target: NONE,
            eval: [RoomEval {
                efficiency: 100.0,
                trade_limit: Some(10),
                quality_warmup: 1.0,
                ..Default::default()
            }; ROOMS],
        }
    }
    fn frame(&self) -> Frame<'_> {
        Frame {
            time: self.time,
            board: &self.board,
            mood: &self.mood,
            entered: &self.entered,
            eval: &self.eval,
            desired: &self.desired,
            runners: &self.runners,
            drone_room: self.target,
        }
    }
    fn run(&self, mut settings: Value) -> Production {
        if settings.get("warmupDays").is_none() {
            settings["warmupDays"] = 0.into();
        }
        let plan =
            json!({"advanced_settings":{"product_switching":{"enable":true,"grandet_mode":false}}});
        Production::new(game(), &self.layout, &plan, &settings, false, true).unwrap()
    }
    fn settle(&mut self, p: &mut Production) {
        if p.settle(self.frame()).unwrap() {
            self.board.products = p.products;
            assert!(!p.settle(self.frame()).unwrap());
        }
    }
    fn advance_to(&mut self, p: &mut Production, end: f64) {
        while self.time < end {
            self.settle(p);
            let dt = p.next_step((end - self.time).min(0.25), self.frame());
            p.advance(dt, self.frame()).unwrap();
            self.time += dt;
        }
    }
}
fn close(value: f64, target: f64) {
    assert!((value - target).abs() < 1e-8, "{value} vs {target}");
}

#[test]
fn manual_inventory_distinguishes_missing_stock_from_zero_stock() {
    for missing in [true, false] {
        let mut s = Scene::one(Product::Orundum);
        let mut settings = json!({"seed":0, "finiteInventory":true, "inventorySource":"manual",
            "allowMaterialDebt":false});
        if !missing {
            settings["initialInventory"] = json!({});
        }
        let mut p = s.run(settings);
        s.advance_to(&mut p, 2.0);
        p.finalize(s.frame()).unwrap();
        assert_eq!(p.settings().potential, missing);
        assert_eq!(p.summary(2.0)["orundum"], if missing { 240.0 } else { 0.0 });
        assert_eq!(p.pending_trade_orders(None), usize::from(!missing));
    }
}

#[test]
fn inventory_uses_safe_integers_and_accepts_fractional_external_materials() {
    let s = Scene::one(Product::Gold);
    let parse = |v: Value| Settings::parse(&s.layout, &Value::Null, &v, true);
    let mut settings = json!({"inventorySource":"manual",
        "initialInventory":{"lmd":9_007_199_254_740_991u64},
        "dailyExternalResources":{"gold":0.125, "device":9_007_199_254_740_991u64}});
    let config = parse(settings.clone()).unwrap();
    assert_eq!(config.initial[Lmd], 9_007_199_254_740_991.0);
    assert_eq!(config.daily[Device], 9_007_199_254_740_991.0);
    assert_eq!(config.daily[Gold], 0.125);
    settings["dailyExternalResources"]["gold"] = json!(9_007_199_254_740_992u64);
    assert_eq!(
        parse(settings.clone()).err().unwrap(),
        "日均外源材料数量必须为不小于 0 的有限数值"
    );
    settings["dailyExternalResources"] = json!({"exp":1});
    assert_eq!(
        parse(settings.clone()).err().unwrap(),
        "不支持的外源材料：exp"
    );
    settings["dailyExternalResources"] = json!({});
    settings["initialInventory"] = json!({"lmd":9_007_199_254_740_992u64,"gold":0.25});
    assert_eq!(
        parse(settings.clone()).err().unwrap(),
        "赤金初始库存必须为不小于 0 的安全整数"
    );
    settings["initialInventory"]["drone"] = 0.into();
    assert_eq!(
        parse(settings.clone()).err().unwrap(),
        "不支持的初始库存物品：drone"
    );
    settings["inventorySource"] = "cache".into();
    settings["cachedInventory"] = json!({"gold":null,"exp":1000,"drone":5});
    let config = parse(settings).unwrap();
    assert_eq!(config.initial[Gold], 0.);
    assert_eq!(config.initial[Exp], 1000.);
    assert_eq!(config.initial[Drone], 0.);
}

#[test]
fn frozen_seed_wins_over_fixed_and_legacy_seeds_in_each_trade_room() {
    assert!(expectation_mode(&json!({"fixedSeed":0})).unwrap());
    assert!(!expectation_mode(&json!({"expectationMode":null,"seed":0})).unwrap());
    assert!(expectation_mode(&json!({"expectationMode":true,"seed":0})).unwrap());
    assert!(expectation_mode(&json!({"expectationMode":1})).is_err());
    for (settings, seed, first, second) in [
        (
            json!({"seed":0,"fixedSeed":42}),
            0,
            [276., 144., 144.],
            [144., 210., 210.],
        ),
        (
            json!({"expectationMode":false,"fixedSeed":42,"tailorSeed":0}),
            42,
            [210., 276., 144.],
            [276., 210., 210.],
        ),
        (
            json!({"expectationMode":false,"tailorSeed":u32::MAX}),
            u32::MAX,
            [144., 210., 144.],
            [210., 144., 210.],
        ),
    ] {
        let mut s = Scene::one(Product::Money);
        s.layout.kinds[R + 1] = Kind::Trading;
        s.layout.levels[R + 1] = 3;
        s.layout.products[R + 1] = Product::Money;
        s.desired = s.layout.products;
        s.board.products = s.layout.products;
        s.board.slots[slot(R + 1, 0)] = id("安赛尔");
        let mut p = s.run(settings);
        s.advance_to(&mut p, 12.);
        assert_eq!(p.seed(), Some(seed));
        for (room, expected) in [(R, first), (R + 1, second)] {
            let workloads: Vec<_> = p.trade[room]
                .pending
                .iter()
                .take(3)
                .map(|d| d.base.minutes)
                .collect();
            assert_eq!(workloads, expected);
        }
    }
}

fn prices() -> Value {
    json!({"version":1,"creditDailyLimit":null,"unitValues":{
        "exp":0.004,"gold":2,"lmd":0.0036,"fragment":5,"orundum":0.75,
        "orirock":3,"device":8,"recycle":10,"recruitment":-1,"clue":2,"exchange":10.5
    }})
}

fn quantities() -> Value {
    json!({"exp":1000,"goldCount":10,"virtualGoldValue":2000,"orderLmd":4000,
        "lmdConsumed":1000,"fragments":4,"orundum":10,"orirockConsumed":2,"deviceConsumed":1,
        "recycleCount":0.5,"recruitmentCount":2,"clueCount":3})
}

#[test]
fn sanity_uses_physical_quantities_and_saved_prices() {
    let s = Scene::one(Product::Gold);
    let mut p = s.run(
        json!({"weightMode":"sanity","sanityValuation":prices(),"productionWeights":{"orders":9}}),
    );
    p.expected.costs[Gold] = 8.0;
    p.expected.costs[Fragment] = 4.0;
    let mut summary = quantities();
    p.apply_sanity(&mut summary, 48.0).unwrap();
    let result = &summary["sanity"];
    close(result["total"].as_f64().unwrap(), 39.3);
    assert_eq!(result["parts"][1]["quantity"], 6.0);
    assert_eq!(result["credits"]["produced"], 120.0);
    assert_eq!(result["partial"], false);
    assert_eq!(p.config.weights, [1.0, 0.8, 0.2, 0.0, 0.0]);
}

#[test]
fn checked_summary_rejects_overflow_from_finite_weights() {
    let mut s = Scene::one(Product::Exp);
    let mut p = s.run(json!({"productionWeights":{"exp":1e308}}));
    s.advance_to(&mut p, 3.0);
    p.finalize(s.frame()).unwrap();
    assert_eq!(
        p.checked_summary(3.0).unwrap_err(),
        "加权产出超出有效数值范围"
    );
    assert!(p.checked_summary(0.0).is_err());
    p.config.weights[0] = 0.0;
    assert_eq!(p.checked_summary(3.0).unwrap()["totalScore82"], 0.0);
}

#[test]
fn sanity_capped_credits_value_exchange_first() {
    let mut s = Scene::one(Product::Gold);
    s.layout.levels[MEETING] = 1;
    let mut values = prices();
    values["creditDailyLimit"] = 240.into();
    let p = s.run(json!({"weightMode":"sanity","sanityValuation":values}));
    let mut summary = quantities();
    p.apply_sanity(&mut summary, 24.0).unwrap();
    let result = &summary["sanity"];
    assert_eq!(result["credits"], json!({"produced":330.0,"valued":240.0}));
    assert_eq!(result["parts"][9]["value"], 1.5);
    assert_eq!(result["parts"][10]["value"], 10.5);
    values["creditDailyLimit"] = 0.into();
    values["unitValues"]["exchange"] = Value::Null;
    values["unitValues"]["clue"] = Value::Null;
    let p = s.run(json!({"weightMode":"sanity","sanityValuation":values}));
    p.apply_sanity(&mut summary, 24.0).unwrap();
    assert_eq!(summary["sanity"]["partial"], false);
    assert_eq!(summary["sanity"]["credits"]["valued"], 0.0);
}

#[test]
fn balanced_chain_cancels_unknown_fragment_value() {
    let s = Scene::one(Product::Orundum);
    let mut values = prices();
    values["unitValues"]["fragment"] = Value::Null;
    let mut p = s.run(json!({"weightMode":"sanity","sanityValuation":values}));
    p.expected.costs[Fragment] = 4.0;
    let mut summary = quantities();
    p.apply_sanity(&mut summary, 24.0).unwrap();
    let chain = &summary["sanity"]["orundumChain"];
    assert!(chain["manufacturing"].is_null() && chain["trading"].is_null());
    assert_eq!(chain["partial"], false);
    close(chain["total"].as_f64().unwrap(), -10.1);
    summary["fragments"] = 3.into();
    p.apply_sanity(&mut summary, 24.0).unwrap();
    assert_eq!(summary["sanity"]["unpriced"], json!(["源石碎片净产出"]));
    assert_eq!(summary["sanity"]["orundumChain"]["partial"], true);
}

#[test]
fn sanity_validates_snapshots_and_reports_numeric_overflow() {
    let mut values = prices();
    assert!(sanity::Valuation::parse(&Value::Null).is_err());
    assert!(sanity::Valuation::parse(&values).is_ok());
    values["unitValues"]["fragment"] = (-1).into();
    assert!(sanity::Valuation::parse(&values).is_err());
    values["unitValues"]["fragment"] = 0.into();
    values.as_object_mut().unwrap().remove("creditDailyLimit");
    assert!(sanity::Valuation::parse(&values).is_err());
    values["creditDailyLimit"] = 0.into();
    values["unitValues"].as_object_mut().unwrap().remove("exp");
    assert!(sanity::Valuation::parse(&values).is_err());
    values["unitValues"]["exp"] = f64::MAX.into();
    let p = Scene::one(Product::Gold).run(json!({"weightMode":"sanity","sanityValuation":values}));
    assert!(
        p.apply_sanity(&mut quantities(), 24.0)
            .unwrap_err()
            .contains("有效数值范围")
    );
}

#[test]
fn warmup_diagnostic_follows_initial_roster_including_dorm_keepers() {
    let mut s = Scene::one(Product::Money);
    let op = game().ops.iter().position(|o| o.quality_hours > 0).unwrap();
    s.layout.runners[slot(R, 0)] = op;
    let p = s.run(json!({}));
    let mut diagnostics = Diagnostics::default();
    p.append_diagnostics(&mut diagnostics, &s.board.slots);
    assert_eq!(diagnostics.0, p.diagnostics.0);
    s.board.slots[slot(DORM, 0)] = op;
    let mut diagnostics = Diagnostics::default();
    diagnostics.add("MOWER_CONTINUOUS_MOOD_MODEL", "initial");
    p.append_diagnostics(&mut diagnostics, &s.board.slots);
    assert_eq!(diagnostics.0[1].code, "TRADE_QUALITY_WARMUP_MODEL");
    assert_eq!(diagnostics.0[2..], p.diagnostics.0);
}

#[test]
fn daily_consumption_follows_income_orders_in_each_mode() {
    for (settings, fragments) in [
        (json!({"expectationMode":true}), 24.0),
        (json!({"seed":42}), 16.0),
        (
            json!({"seed":42,"finiteInventory":true,"allowMaterialDebt":false}),
            0.0,
        ),
        (
            json!({"seed":42,"finiteInventory":true,"initialInventory":{"fragment":2}}),
            16.0,
        ),
    ] {
        let mut s = Scene::one(Product::Orundum);
        let mut p = s.run(settings);
        s.advance_to(&mut p, 3.0);
        p.finalize(s.frame()).unwrap();
        let (gold, used) = p.order_consumption(3.0);
        close(gold, 0.0);
        close(used, fragments);
        p.take_report();
        close(p.order_consumption(3.0).1, fragments);
    }
}

#[test]
fn delayed_warmup_payment_is_not_a_daily_order_cost() {
    let mut s = Scene::one(Product::Orundum);
    let mut p = s.run(json!({"seed":42,"warmupDays":0.125,"finiteInventory":true,
        "initialInventory":{"fragment":10}}));
    s.advance_to(&mut p, 4.5);
    p.finalize(s.frame()).unwrap();
    close(p.summary(1.5)["fragmentsConsumed"].as_f64().unwrap(), 64.0);
    close(p.order_consumption(1.5).1, 32.0);
}

#[test]
fn unsupported_order_mode_identifies_the_room_and_reason() {
    let mut s = Scene::one(Product::Orundum);
    s.layout.levels[R] = 2;
    let mut p = s.run(json!({}));
    s.advance_to(&mut p, 3.0);
    p.finalize(s.frame()).unwrap();
    assert!(!p.success());
    assert_eq!(p.report()["success"], false);
    assert_eq!(p.trade[R].blocked, 0.0);
    let err = p.diagnostics.0.last().unwrap();
    assert_eq!(err.code, "ORDER_DISTRIBUTION_UNSUPPORTED");
    assert_eq!(
        err.message,
        "room_1_1：Error: Orundum orders require level 3"
    );
}

#[test]
fn unsupported_capacity_keeps_the_active_order_and_suspends_acquisition() {
    let mut s = Scene::one(Product::Money);
    s.layout.levels[R] = 1;
    let mut p = s.run(json!({"seed":42}));
    s.advance_to(&mut p, 1.0);
    s.eval[R].trade_limit = None;
    s.advance_to(&mut p, 3.0);
    assert!(!p.success());
    assert!(p.trade[R].active.is_none());
    assert_eq!(p.pending_trade_orders(Some(R)), 1);
    assert_eq!(
        p.diagnostics.0.last().unwrap().code,
        "UNQUANTIFIED_ORDER_CAPACITY"
    );
    assert_eq!(
        p.diagnostics
            .0
            .iter()
            .filter(|d| d.code == "UNQUANTIFIED_ORDER_CAPACITY")
            .count(),
        1
    );
    s.eval[R].trade_limit = Some(6);
    s.settle(&mut p);
    assert!(p.trade[R].active.is_some());
    p.finalize(s.frame()).unwrap();
    assert_eq!(p.pending_trade_orders(Some(R)), 1);
    assert!(!p.success());
}

#[test]
fn unsupported_switch_leaves_the_current_product_and_unrelated_work_running() {
    let mut s = Scene::one(Product::Money);
    s.layout.levels[R] = 2;
    s.layout.levels[R + 1] = 1;
    s.layout.kinds[R + 1] = Kind::Manufacture;
    s.layout.products[R + 1] = Product::Gold;
    s.board.products = s.layout.products;
    s.board.slots[slot(R + 1, 0)] = id("安赛尔");
    s.desired[R] = Product::Orundum;
    let mut p = s.run(json!({"seed":0}));
    s.advance_to(&mut p, 1.5);
    p.finalize(s.frame()).unwrap();
    assert!(!p.success());
    assert_eq!(
        p.diagnostics.0.last().unwrap().code,
        "PRODUCT_SWITCH_UNSUPPORTED"
    );
    assert_eq!(p.products[R], Product::Money);
    assert_eq!(p.pending_manufacturing_items(), 1);
    assert_eq!(p.inventory("赤金"), Some(0.0));
}

#[test]
fn pepe_warning_requires_a_trading_drone_target_and_only_appears_once() {
    for enabled in [false, true] {
        let mut s = Scene::one(Product::Money);
        s.runners[slot(R, 0)] = id("佩佩");
        let plan = if enabled {
            json!({"advanced_settings":{"drone_room":"room_1_1"}})
        } else {
            json!({})
        };
        let mut p = Production::new(
            game(),
            &s.layout,
            &plan,
            &json!({"warmupDays":0}),
            false,
            true,
        )
        .unwrap();
        s.advance_to(&mut p, 10.0);
        let warnings = p
            .diagnostics
            .0
            .iter()
            .filter(|d| d.code == "PEPE_DRONE_UNVERIFIED")
            .count();
        assert_eq!(warnings, usize::from(enabled));
    }
}

#[test]
fn constant_speed_charges_only_the_active_target() {
    let mut s = Scene::one(Product::Gold);
    s.target = R;
    let mut p = s.run(json!({}));
    s.advance_to(&mut p, 12.0);
    s.target = NONE;
    s.advance_to(&mut p, 24.0);
    p.finalize(s.frame()).unwrap();
    close(p.expected.output[Gold], 25.0);
    close(p.expected.allocated, 120.0);
    close(p.expected.unallocated, 120.0);
    close(p.expected.generated, 240.0);
    close(p.summary(24.0)["totalScore82"].as_f64().unwrap(), 10000.0);
    assert_eq!(p.drone_count(), 0);
}

#[test]
fn change_is_billed_as_future_capacity_arrives() {
    let mut s = Scene::one(Product::Fragment);
    s.target = R;
    let mut p=s.run(json!({"finiteInventory":true,"initialInventory":{"orirock":2,"lmd":1600},"allowMaterialDebt":false}));
    s.settle(&mut p);
    s.desired[R] = Product::Gold;
    s.settle(&mut p);
    assert_eq!(p.products[R], Product::Gold);
    assert_eq!(p.inventory("固源岩"), Some(0.0));
    assert_eq!(p.inventory("源石碎片"), Some(1.0));
    assert_eq!(p.expected.output[Fragment], 0.0);
    s.advance_to(&mut p, 1.0);
    p.finalize(s.frame()).unwrap();
    close(p.expected.output[Fragment], 0.5);
    close(p.expected.output[Gold], 60.0 / 72.0);
    close(p.expected.costs[Lmd], 800.0);
    close(p.expected.switched, 10.0);
    close(
        p.report()["expected"]["pendingSwitchDrones"]
            .as_f64()
            .unwrap(),
        10.0,
    );
}

#[test]
fn physical_debit_is_atomic_and_stops_at_endpoint() {
    let mut s = Scene::one(Product::FragmentDevice);
    let mut p = s.run(
        json!({"seed":0,"finiteInventory":true,"allowMaterialDebt":false,
        "initialInventory":{"lmd":2000},"dailyExternalResources":{"device":24}}),
    );
    s.settle(&mut p);
    assert_eq!(p.inventory("龙门币"), Some(2000.0));
    assert_eq!(p.next_step(5.0, s.frame()), 1.0);
    s.advance_to(&mut p, 2.0);
    p.finalize(s.frame()).unwrap();
    assert_eq!(p.inventory("龙门币"), Some(1000.0));
    assert_eq!(p.inventory("装置"), Some(1.0));
    assert_eq!(p.inventory("源石碎片"), Some(1.0));
    assert_eq!(p.summary(2.0)["fragments"], 12.0);
    assert_eq!(p.summary(2.0)["deviceConsumed"], 12.0);
}

#[test]
fn opening_inventory_and_large_external_receipts_are_excluded() {
    let mut s = Scene::one(Product::Gold);
    let mut p = s.run(
        json!({"seed":42,"finiteInventory":true,"initialInventory":{"gold":500},
        "dailyExternalResources":{"gold":8000000000000000.0}}),
    );
    s.advance_to(&mut p, 2.0);
    p.finalize(s.frame()).unwrap();
    assert_eq!(p.summary(2.0)["goldCount"], 12.0);
}

#[test]
fn delayed_warmup_items_are_collected_without_income() {
    let mut s = Scene::one(Product::Exp);
    let mut p = s.run(json!({"seed":1,"finiteInventory":true,"warmupDays":0.125}));
    s.advance_to(&mut p, 3.5);
    p.finalize(s.frame()).unwrap();
    assert_eq!(p.inventory("全部经验（计算）"), Some(1000.0));
    assert_eq!(p.report()["sample"]["warmupReceipts"]["exp"], 1000.0);
    assert_eq!(p.summary(0.5)["exp"], 0.0);
}

#[test]
fn runner_rewards_convert_each_acquisition_tier() {
    let mut s = Scene::one(Product::Money);
    let mut p = s.run(json!({}));
    s.runners[slot(R, 0)] = id("但书");
    s.runners[slot(R, 1)] = id("龙舌兰");
    s.settle(&mut p);
    let order = p.trade[R].active.unwrap();
    close(order.minutes, 203.4);
    let v = p.reward(R, order, s.frame());
    close(v.gold, 4.5);
    close(v.lmd, 2350.0);
    close(v.premium(), 0.2);
    s.board.slots[slot(R, 0)] = id("char_4091_ulika");
    let v = p.reward(R, order, s.frame());
    close(v.gold, 2.0);
    close(v.lmd, 1000.0);
}

#[test]
fn pepe_workload_is_locked_and_unaffected_by_speed() {
    let mut s = Scene::one(Product::Money);
    s.runners[slot(R, 0)] = id("佩佩");
    s.eval[R].efficiency = 300.0;
    let mut p = s.run(json!({"seed":4294967295u32}));
    s.settle(&mut p);
    s.runners[slot(R, 0)] = id("但书");
    assert!(!p.trade_drone_available(R));
    assert_eq!(p.remaining_seconds(R, s.frame()).unwrap(), 270.0 * 60.0);
    s.advance_to(&mut p, 4.5);
    p.finalize(s.frame()).unwrap();
    assert_eq!(p.physical.completed[Lmd], 1000.0);
    assert_eq!(p.order_gold, 0.0);
    assert_eq!(p.order_distribution(4.5)["other"], 1.0);
}

#[test]
fn closure_reward_survives_replacement_and_orundum_takes_priority_on_next_order() {
    let mut s = Scene::one(Product::Money);
    s.runners[slot(R, 0)] = id("可露希尔");
    let mut p = s.run(json!({"seed":0}));
    s.settle(&mut p);
    assert_eq!(p.trade_required_drones(R), 48);
    p.generate(260., 0.);
    assert_eq!(p.drone_count(), 250);
    assert_eq!(p.drones.overflow, 10.);
    p.spend_trade_drones(R, 24, s.frame()).unwrap();
    assert_eq!(p.trade_required_drones(R), 24);
    s.runners[slot(R, 0)] = id("佩佩");
    s.desired[R] = Product::Orundum;
    s.settle(&mut p);
    assert!(!p.trade_drone_available(R));
    assert!(p.spend_trade_drones(R, 1, s.frame()).is_err());
    assert_eq!(p.drone_count(), 226);
    s.advance_to(&mut p, 3.25);
    p.finalize(s.frame()).unwrap();
    assert_eq!(p.physical.completed[Lmd], 1200.);
    assert_eq!(p.order_gold, 2.);
    close(p.virtual_gold, 0.4);
    assert_eq!(p.order_orundum, 20.);
    assert_eq!(p.order_distribution(3.25)["other"], 2.);
}

#[test]
fn delayed_warmup_order_is_paid_but_not_scored() {
    let mut s = Scene::one(Product::Money);
    s.layout.levels[R] = 1;
    let mut p = s.run(json!({"seed":42,"warmupDays":0.125,"finiteInventory":true,
        "initialInventory":{"gold":10},"allowMaterialDebt":false}));
    s.advance_to(&mut p, 3.5);
    p.finalize(s.frame()).unwrap();
    assert_eq!(p.inventory("赤金"), Some(8.0));
    assert_eq!(p.inventory("龙门币"), Some(1000.0));
    assert_eq!(p.summary(0.5)["totalScore82"], 0.0);
    assert_eq!(p.report()["sample"]["warmupReceipts"]["lmd"], 1000.0);
    assert_eq!(p.order_consumption(0.5), (0.0, 0.0));
}

#[test]
fn unpaid_order_stays_first_and_next_order_uses_new_product() {
    let mut s = Scene::one(Product::Money);
    s.eval[R].trade_limit = Some(1);
    let mut p=s.run(json!({"seed":42,"finiteInventory":true,"allowMaterialDebt":false,"initialInventory":{"fragment":2}}));
    s.settle(&mut p);
    s.desired[R] = Product::Orundum;
    s.settle(&mut p);
    assert!(!p.trade_drone_available(R));
    let due = p.remaining_seconds(R, s.frame()).unwrap() / 3600.0;
    s.advance_to(&mut p, due);
    s.settle(&mut p);
    assert_eq!(p.pending_trade_orders(Some(R)), 1);
    assert!(!p.accept_order(R, s.frame()).unwrap());
    assert_eq!(p.inventory("源石碎片"), Some(2.0));
    p.transact(due, Amounts::new([(Gold, 4.0)]), Reason::Fixed("test"));
    assert!(p.accept_order(R, s.frame()).unwrap());
    assert_eq!(p.trade[R].active.unwrap().mode, Mode::Originium);
}

#[test]
fn single_payment_caps_manufacturing_drone_work() {
    let mut s = Scene::one(Product::Fragment);
    let mut p=s.run(json!({"seed":10,"finiteInventory":true,"allowMaterialDebt":false,"initialInventory":{"orirock":2,"lmd":1600}}));
    s.settle(&mut p);
    p.generate(50.5, 0.0);
    assert_eq!(p.manufacture_drone_maximum(R), 50);
    p.spend_manufacturing_drones(R, 50, s.frame()).unwrap();
    assert_eq!(p.pending_manufacturing_items(), 1);
    assert_eq!(p.manufacture_drone_maximum(R), 0);
    assert_eq!(p.drone_count(), 0);
    assert!(
        p.report()["events"]
            .as_array()
            .unwrap()
            .iter()
            .any(|e| e["type"] == "unused-drone-base-minutes" && e["amount"] == 90.0)
    );
}

#[test]
fn final_export_moves_events_and_preserves_totals() {
    let mut s = Scene::one(Product::Gold);
    let mut p = s.run(json!({"seed":42}));
    s.advance_to(&mut p, 3.0);
    p.finalize(s.frame()).unwrap();
    let snapshot = p.report();
    let summary = p.summary(3.0);
    let n = p.event_count;
    let ledger = p.transaction_count;
    let balance = p.inventory("赤金");
    assert_eq!(p.take_report(), snapshot);
    assert!(p.log.is_empty() && p.log.transaction_count() == 0);
    assert_eq!(p.summary(3.0), summary);
    assert_eq!(p.event_count, n);
    assert_eq!(p.transaction_count, ledger);
    assert_eq!(p.inventory("赤金"), balance);
}

#[test]
fn compact_ledger_and_orders_keep_original_wire_order() {
    let mut s = Scene::one(Product::Orundum);
    let mut p = s.run(json!({}));
    s.advance_to(&mut p, 2.0);
    p.finalize(s.frame()).unwrap();
    let (mut report, log) = p.take_compact_report();
    assert_eq!(report["events"], json!([]));
    assert_eq!(report["ledger"]["entries"], json!([]));
    assert_eq!(report["ledger"]["appliedReasons"], json!([]));
    assert_eq!(log.len(), 4);
    assert_eq!(log.transaction_count(), 1);
    let order = json!({
        "probability":1.0,"baseMinutes":120.0,"goldCost":0.0,"lmdReward":0.0,
        "fragmentCost":2.0,"orundumReward":20.0,"efficiencyAffected":true,"mode":"orundum",
        "expectationComponents":[{"probability":1.0,"baseMinutes":120.0,"goldCost":0.0,
            "lmdReward":0.0,"fragmentCost":2.0,"orundumReward":20.0,"efficiencyAffected":true,
            "mode":"orundum"}],
        "kind":"expected","completedAt":2.0,"startedAt":0.0,"id":"room_1_1:1"
    });
    let delta = json!({"gold":0.0,"lmd":0.0,"fragment":0.0,"orundum":20.0});
    let reason = "1:collect-order:room_1_1:1";
    let events = json!([
        {"type":"order-started","roomId":"room_1_1","orderId":"room_1_1:1","time":0.0},
        {"type":"order-completed","roomId":"room_1_1","orderId":"room_1_1:1","order":order,"time":2.0},
        {"time":2.0,"type":"collect-order:room_1_1:1","delta":delta},
        {"type":"order-collected","roomId":"room_1_1","orderId":"room_1_1:1","order":order,"time":2.0}
    ]);
    let entries = json!([{"reason":reason,"delta":delta}]);
    assert_eq!(
        serde_json::to_string(&log.events()).unwrap(),
        events.to_string()
    );
    assert_eq!(
        serde_json::to_string(&log.entries()).unwrap(),
        entries.to_string()
    );
    assert_eq!(
        serde_json::to_string(&log.applied_reasons()).unwrap(),
        json!([reason]).to_string()
    );
    for i in 0..log.len() {
        assert_eq!(log.time(i), events[i]["time"].as_f64().unwrap());
        assert_eq!(log.room(i), events[i]["roomId"].as_str());
        assert_eq!(log.kind(i), events[i]["type"]);
        assert_eq!(log.event(i).to_string(), events[i].to_string());
    }
    log.attach(&mut report);
    assert_eq!(report["events"].to_string(), events.to_string());
    assert_eq!(report["ledger"]["entries"].to_string(), entries.to_string());
    assert_eq!(report["ledger"]["appliedReasons"], json!([reason]));
}

#[test]
fn exporting_between_completion_and_collection_preserves_ids() {
    let mut s = Scene::one(Product::Money);
    s.runners[slot(R, 0)] = id("但书");
    let mut p = s.run(json!({"seed":42}));
    s.settle(&mut p);
    let due = p.remaining_seconds(R, s.frame()).unwrap() / 3600.0;
    s.advance_to(&mut p, due);
    s.settle(&mut p);
    let count = p.transaction_count;
    let (report, first) = p.take_compact_report();
    let pending = &report["trading"][0]["pendingOrders"][0];
    assert!(pending.is_object() && pending.get("expectationComponents").is_none());
    let runner = (0..first.len())
        .find(|&i| first.kind(i) == "run-order-ideal")
        .unwrap();
    assert_eq!(
        first.event(runner)["operatorIds"],
        json!([game().id(id("但书"))])
    );
    assert_eq!(&first.event(runner + 1)["order"], pending);
    assert!(p.accept_order(R, s.frame()).unwrap());
    let (mut second, log) = p.take_compact_report();
    assert_eq!(log.len(), 2);
    assert_eq!(log.transaction_count(), 1);
    assert_eq!(log.kind(0), "collect-order:room_1_1:1");
    assert_eq!(log.kind(1), "order-collected");
    assert_eq!(&log.event(1)["order"], pending);
    log.attach(&mut second);
    assert_eq!(
        second["ledger"]["appliedReasons"],
        json!([format!("{}:collect-order:room_1_1:1", count + 1)])
    );
}

#[test]
fn only_tailors_still_in_the_room_affect_the_new_distribution() {
    let mut s = Scene::one(Product::Money);
    let mut ids = game()
        .ops
        .iter()
        .enumerate()
        .filter(|(_, op)| op.quality_hours > 0)
        .map(|(i, _)| i);
    let a = ids.next().unwrap();
    let b = ids.next().unwrap();
    s.board.slots[slot(R, 0)] = a;
    s.board.slots[slot(R, 1)] = b;
    s.layout.runners[slot(R, 0)] = id("但书");
    let mut p = s.run(json!({}));
    assert!(p.settle(s.frame()).unwrap_err().contains("多名裁缝"));
    s.runners = s.layout.runners;
    s.time = game().ops[b].quality_hours as f64;
    let mut p = s.run(json!({}));
    s.settle(&mut p);
    let minutes = if s.time == 5.0 { 262.8 } else { 236.4 };
    close(p.trade[R].active.unwrap().minutes, minutes);

    // A backup can keep the same runner but move the replacement to a third seat.
    s.runners.swap(slot(R, 0), slot(R, 2));
    s.board.slots[slot(R, 2)] = id("芬");
    let mut p = s.run(json!({"seed": 42}));
    assert!(p.settle(s.frame()).unwrap_err().contains("多名裁缝"));
}

#[test]
fn a_runner_in_a_zero_morale_binding_does_not_need_a_shift_anchor() {
    let doc = json!({
        "conf": {"workaholic":"巫恋,柏喙"},
        "plan1": {
            "room_1_1":{"name":"贸易站","product":"lmd","plans":[
                {"agent":"巫恋","replacement":["芬"],
                 "group_bindings":[{"group":"贸易","replacement":["但书"]}]},
                {"agent":"柏喙"}
            ]},
            "room_1_3":{"name":"发电站","plans":[]},
            "room_2_3":{"name":"发电站","plans":[]}
        }
    });
    let settings = json!({"operatorMode":"maximum","warmupDays":0,"sampleDays":1,
        "expectationMode":true,"weightMode":"custom"});
    let plan = crate::Plan::compile(
        std::sync::Arc::new(GameData::bundled().unwrap()),
        doc,
        settings,
    )
    .unwrap();
    assert_eq!(plan.initial.runners[slot(R, 0)], id("但书"));
}

#[test]
fn no_staff_pauses_work_and_recycle_keeps_the_base_speed() {
    let mut s = Scene::one(Product::Gold);
    s.layout.levels[RECYCLE] = 1;
    let mut p = s.run(json!({"seed":0}));
    s.advance_to(&mut p, 0.5);
    s.board.slots[slot(R, 0)] = NONE;
    s.advance_to(&mut p, 250.0);
    assert_eq!(p.pending_recycle_items(), 5);
    close(p.recycle.blocked, 10.0);
    close(p.machine[R].left, 42.0);
    assert_eq!(p.inventory("赤金"), Some(0.0));
    p.collect_recycle_items(s.frame()).unwrap();
    assert_eq!(p.pending_recycle_items(), 0);
    assert_eq!(p.inventory("固源岩"), Some(0.0));
}

#[test]
fn sampled_switch_waits_for_shared_stock_then_for_confirmation() {
    let mut s = Scene::one(Product::Gold);
    let plan = json!({"advanced_settings":{"product_switching":{"enable":true,"grandet_mode":true,"waiting_seconds":2}}});
    let mut p = Production::new(
        game(),
        &s.layout,
        &plan,
        &json!({"warmupDays":0,"seed":0}),
        false,
        true,
    )
    .unwrap();
    s.settle(&mut p);
    s.desired[R] = Product::Exp;
    s.settle(&mut p);
    assert_eq!(p.products[R], Product::Gold);
    close(p.next_step(0.25, s.frame()), 1.0 / 60.0);
    p.generate(24.0, 0.0);
    s.settle(&mut p);
    assert_eq!(p.products[R], Product::Gold);
    assert_eq!(p.drone_count(), 0);
    close(p.next_step(0.25, s.frame()), 2.0 / 3600.0);
    s.advance_to(&mut p, 2.0 / 3600.0);
    s.settle(&mut p);
    assert_eq!(p.products[R], Product::Exp);
    assert_eq!(p.inventory("赤金"), Some(1.0));
    close(p.machine[R].left, 180.0);
}

#[test]
fn insufficient_ingredients_stop_trade_without_removing_the_order() {
    let mut s = Scene::one(Product::Orundum);
    let mut p = s.run(
        json!({"finiteInventory":true,"allowMaterialDebt":false,"initialInventory":{"fragment":1},
        "dailyExternalResources":{"fragment":6}}),
    );
    s.advance_to(&mut p, 2.0);
    s.settle(&mut p);
    assert_eq!(p.pending_trade_orders(None), 1);
    close(p.inventory("源石碎片").unwrap(), 1.5);
    close(p.next_step(10.0, s.frame()), 2.0);
    s.advance_to(&mut p, 4.0);
    p.finalize(s.frame()).unwrap();
    assert_eq!(p.pending_trade_orders(None), 1);
    close(p.inventory("源石碎片").unwrap(), 0.0);
    close(p.inventory("orundum").unwrap(), 20.0);
    close(p.expected.output[Orundum], 20.0);
}
