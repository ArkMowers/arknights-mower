use super::*;
use crate::model::{DORM, OUTPUT};
use serde_json::json;
use std::sync::OnceLock;

fn game() -> &'static GameData {
    static GAME: OnceLock<GameData> = OnceLock::new();
    GAME.get_or_init(|| GameData::bundled().unwrap())
}
struct View;
impl Input for View {
    fn worker(&self, _: Op) -> Worker<'_> {
        Worker {
            current_room: DORM,
            current_index: 3,
            room: OUTPUT,
            index: 2,
            mood: 5.,
            current_mood: Some(9.),
            group: "Test",
            ..Default::default()
        }
    }
    fn inventory(&self) -> Option<[f64; 6]> {
        Some([42., 0., 0., 0., 0., 0.])
    }
    fn maintenance_start(&self) -> Option<f64> {
        Some(3.)
    }
    fn maintenance_duration(&self) -> Option<f64> {
        Some(4.5)
    }
    fn time(&self) -> f64 {
        2.75
    }
}
fn compile(source: Value) -> Result<Conditions, String> {
    Conditions::compile(game(), &source, &mut Diagnostics::default())
}
fn expr(source: Value) -> Result<bool, String> {
    let c = compile(json!({"backup_plans":[{"trigger":source}]}))?;
    Ok(c.select(&View, Selection::default())?.plans == 1)
}

#[test]
fn mixed_priorities_and_previous_exclusives() {
    let c = compile(json!({
        "backup_groups":[
            {"id":"a","name":"A","exclusive_with":["b"]},
            {"id":"b","name":"B","exclusive_with":["c"]},
            {"id":"c","name":"C","exclusive_with":[]}
        ],
        "backup_plans":[
            {"type":"exclusive","group_ids":["default","a"],"trigger":true},
            {"type":"exclusive","trigger":true},
            {"type":"exclusive","group_ids":["a","c"],"trigger":true},
            {"type":"exclusive","group_ids":["c"],"trigger":true},
            {"group_ids":["b"],"trigger":"1 / 0"},
            {"trigger":true}
        ]
    }))
    .unwrap();
    assert_eq!(
        c.select(&View, Selection::default()).unwrap(),
        Selection {
            groups: 11,
            plans: 41
        }
    );
    assert_eq!(
        c.select(
            &View,
            Selection {
                groups: 1,
                plans: 4
            }
        )
        .unwrap(),
        Selection {
            groups: 11,
            plans: 38
        }
    );
}
#[test]
fn legacy_priority_and_observation_independence() {
    let c = compile(json!({
        "backup_groups":[
            {"id":"a","name":"A","trigger":true},
            {"id":"b","name":"B","trigger":"op_data.inventory_count('赤金') == 42"},
            {"id":"x","name":"X","trigger":{},"exclusive_with":[]}
        ],
        "backup_plans":[{"group_ids":["b"],"trigger":true},{"group_ids":["x"],"trigger":true}]
    }))
    .unwrap();
    assert_eq!(
        c.select(&View, Selection::default()).unwrap(),
        Selection {
            groups: 3,
            plans: 0
        }
    );
    assert_eq!(c.observation_signature(&View).unwrap(), Some((1, 4)));
    assert!(c.uses_inventory());
}
#[test]
fn participant_order_and_waitability() {
    let c = compile(json!({
        "backup_groups":[
            {"id":"a","name":"A","trigger":"op_data.operators['阿罗玛'].current_index == 3"},
            {"id":"b","name":"B","trigger":"op_data.operators['芬'].current_mood() > 0"}
        ],
        "backup_plans":[
            {"group_ids":["b","a"],"trigger":"op_data.operators['孑'].is_resting()"},
            {"trigger":"op_data.operators['芬'].group == 'Test'"}
        ]
    }))
    .unwrap();
    let ids = ["孑", "阿罗玛", "芬"].map(|s| game().lookup(s).unwrap());
    assert_eq!(c.observation_names, ids);
    assert_eq!(c.condition_observation_names[0], ids);
    assert!(c.condition_observation_names[1].is_empty());
    assert!(c.uses_current_mood());
    assert_eq!(c.select(&View, Selection::default()).unwrap().plans, 3);
}
#[test]
fn arithmetic_and_truth() {
    for s in [
        "-2 ** 2 == -4",
        "(-2) ** +2 == 4",
        "2 ** (3) == 8",
        "sum([1,True,2]) == 4",
        "min([7]) == 7",
        "max('abc','def') == 'def'",
        "'ab' in 'xabc' and 'c' not in 'xyz'",
        "not not 5",
        "True == 1 and True is not 1",
        "not (3 < 2 < 1/0)",
        "True or (1 / 0)",
        "() is False",
        "op_data.party_time is None",
        "op_data.major_maintenance_remaining_hours('>=',4.5) == .25",
        "op_data.major_maintenance_remaining_hours('>',4.5) > 1e9",
        "op_data.operators['孑'].current_room == dormitory_1 and op_data.operators['孑'].room == room_1_1",
        "op_data.operators['Jaye'].mood < op_data.operators['孑'].current_mood()",
    ] {
        assert_eq!(expr(json!(s)), Ok(true), "{s}");
    }
    assert_eq!(
        expr(json!({"function":"all","args":[true,{"function":"min","args":[1,3]}]})),
        Ok(true)
    );
}
#[test]
fn invalid_queries_and_bounds() {
    for s in [
        "2 ** -1",
        "2 ** 65",
        "2 ** 2.0",
        "2 ** 3 ** 2",
        "1/0",
        "abs(2,3)",
        "max(3)",
        "sum(1,2)",
        "all([False,1/0])",
        "any([True,1/0])",
        "1 not 2",
        "False or op_data.inventory_count('foo')",
        "op_data.group_min_mood('G')",
        "op_data.facility_product(room_3_2)",
        "op_data.operators['未知'].room",
    ] {
        assert!(expr(json!(s)).is_err(), "{s}");
    }
    assert!(expr(json!("(".repeat(33) + &")".repeat(33))).is_err());
    assert!(expr(json!("1+".repeat(512) + "1")).is_err());
    assert!(expr(json!(" ".repeat(20001))).is_err());
    let mut plans = vec![json!({"trigger":"True"}); 128];
    assert_eq!(
        compile(json!({"backup_plans":plans}))
            .unwrap()
            .select(&View, Selection::default())
            .unwrap()
            .plans,
        u128::MAX
    );
    plans.push(json!({"trigger":false}));
    assert!(
        compile(json!({"backup_plans":plans}))
            .unwrap_err()
            .starts_with("Unsupported:")
    );
}
#[test]
fn rejects_bad_membership_and_groups() {
    for source in [
        json!({"backup_groups":[{"id":"a","name":"A","exclusive_with":["default"]}]}),
        json!({"backup_groups":[{"id":"a","name":"A","exclusive_with":["a"]}]}),
        json!({"backup_groups":[{"id":"a","name":"A","exclusive_with":null}]}),
        json!({"backup_plans":[{"group_ids":[],"trigger":true}]}),
        json!({"backup_plans":[{"group_ids":["default","default"],"trigger":true}]}),
    ] {
        assert!(compile(source).is_err());
    }
}

struct Probe {
    room: Room,
    rooms: std::cell::Cell<usize>,
    moods: std::cell::Cell<usize>,
}

impl Probe {
    fn at(room: Room) -> Self {
        Self {
            room,
            rooms: 0.into(),
            moods: 0.into(),
        }
    }
}

impl Input for Probe {
    fn worker(&self, _: Op) -> Worker<'_> {
        panic!("placement and forecast queries must not read all worker fields")
    }
    fn worker_room(&self, _: Op) -> Room {
        self.rooms.set(self.rooms.get() + 1);
        self.room
    }
    fn worker_current_mood(&self, _: Op) -> Option<f64> {
        self.moods.set(self.moods.get() + 1);
        None
    }
    fn party_time(&self) -> Option<i64> {
        Some(0)
    }
}

#[test]
fn smoke_rules_only_read_placements() {
    for name in ["342-smoke-aroma", "342-smoke-products"] {
        let plan = crate::plan::tests::fixture(name).unwrap();
        for room in [NONE, DORM, OUTPUT] {
            let input = Probe::at(room);
            plan.conditions
                .select(&input, Selection::default())
                .unwrap();
            assert!(input.rooms.get() > 0);
            assert_eq!(input.moods.get(), 0);
        }
    }
}

#[test]
fn placement_comparisons_preserve_type_and_chaining() {
    let working = "op_data.operators['孑'].is_working()";
    let resting = "op_data.operators['孑'].is_resting()";
    for (test, truth) in [(working, false), (resting, true)] {
        for (op, equal) in [("==", true), ("!=", false), ("is", true), ("is not", false)] {
            for (rhs, value) in [("True", true), ("False", false)] {
                let source = format!("{test} {op} {rhs}");
                let (ast, _) = parser::compile(game(), &json!(source)).unwrap();
                assert!(matches!(ast, Expr::Worker(..)));
                assert_eq!(
                    ast.eval(&View).unwrap().truth(),
                    (truth == value) == equal,
                    "{source}"
                );
            }
        }
    }
    for source in [
        format!("{resting} == 1 and {resting} is not 1"),
        format!("({working} != True) is True"),
        format!("{resting} != False == 0"),
        format!("not ({working} == True < 1/0)"),
        format!("({resting} and 0.1 + 0.2) > 0.3"),
    ] {
        assert_eq!(expr(json!(source)), Ok(true), "{source}");
    }
}

#[test]
fn missing_forecast_is_only_an_error_on_the_evaluated_path() {
    let trigger = "op_data.operators['Jaye'].current_room == room_1_1 and op_data.operators['Jaye'].current_mood() > 0";
    let c = compile(json!({"backup_plans":[{"trigger":trigger}]})).unwrap();
    let input = Probe::at(NONE);
    assert!(!c.plans[0].evaluate(&input).unwrap());
    assert_eq!((input.rooms.get(), input.moods.get()), (1, 0));
    let input = Probe::at(OUTPUT);
    assert_eq!(
        c.plans[0].evaluate(&input).unwrap_err(),
        "副表：缺少 Jaye 的心情"
    );
    assert_eq!((input.rooms.get(), input.moods.get()), (1, 1));
    let (date, _) = parser::compile(
        game(),
        &json!("op_data.party_time == op_data.party_time and op_data.party_time != 0"),
    )
    .unwrap();
    assert!(date.eval(&input).unwrap().truth());
}
