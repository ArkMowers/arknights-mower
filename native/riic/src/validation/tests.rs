use super::*;
use crate::{catalog::GameData, plan::tests::fixture};
use std::sync::Arc;
use std::{fs, path::Path};

const AROMA: &str = "342-smoke-aroma";

fn preview_warnings() -> Vec<Value> {
    let mut result = vec![];
    for name in ["结城理", "安哲拉", "幽灵鲨"] {
        result.push(json!({"code":"CONFLICTING_REPLACEMENT","severity":"warning",
            "message":format!("副表 烟火阿罗玛 单独生效时：替补干员 {name} 必须为同一非空组内的其他主力或未在岗的替补。 实际组合将在切表前校验。")}));
    }
    for (name, room) in [("娜斯提", "B301"), ("清流", "B302")] {
        result.push(json!({"code":"DUPLICATE_OPERATOR","severity":"warning",
            "message":format!("副表 自动化阿罗玛 单独生效时：干员 {name} 在 B202 和 {room} 同时在岗，不可重复指派主力。 实际组合将在切表前校验。")}));
    }
    result
}

#[test]
fn repository_previews_match_editor_issue_order() {
    let game = Arc::new(GameData::bundled().unwrap());
    let path = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../ui/src/riic/fixtures");
    let mut count = 0;
    for entry in fs::read_dir(path).unwrap() {
        let path = entry.unwrap().path();
        let Some(name) = path
            .file_stem()
            .and_then(|s| s.to_str())
            .and_then(|s| s.strip_prefix("income-"))
        else {
            continue;
        };
        if path.extension().is_none_or(|x| x != "json") {
            continue;
        }
        let document: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
        let settings = json!({"operatorMode":"maximum","warmupDays":0,"sampleDays":1,
            "expectationMode":true,"finiteInventory":false,"weightMode":"custom"});
        let plan = Plan::compile(game.clone(), document.clone(), settings)
            .unwrap_or_else(|e| panic!("{name} {e}"));
        let expected = if matches!(name, AROMA | "fiammetta-return") {
            preview_warnings()
        } else {
            vec![]
        };
        assert_eq!(plan.issues, expected, "{name}");
        assert_eq!(issues(&plan), expected, "{name}");
        assert_eq!(plan.document, document);
        count += 1;
    }
    assert_eq!(count, 12);
}

#[test]
fn one_proven_overlay_blocks_only_when_it_is_unconditional() {
    let mut plan = fixture(AROMA).unwrap();
    let backup = plan.document["backup_plans"]
        .as_array()
        .unwrap()
        .iter()
        .position(|r| r["name"] == "自动化阿罗玛")
        .unwrap();
    let layer = plan.layers.remove(backup);
    plan.layers = vec![layer];
    plan.document["backup_plans"] = json!([plan.document["backup_plans"][backup]]);
    plan.document["backup_plans"][0]["trigger"] = json!(" True ");
    let result = issues(&plan);
    assert_eq!(result.len(), 2);
    assert_eq!(
        result[0],
        json!({"code":"DUPLICATE_OPERATOR","severity":"critical",
        "message":"副表 自动化阿罗玛：干员 娜斯提 在 B202 和 B301 同时在岗，不可重复指派主力。"})
    );
    plan.document["backup_plans"][0]["trigger"] = json!(false);
    assert_eq!(issues(&plan), preview_warnings()[3..]);
}

#[test]
fn room_capacity_power_and_member_failures_precede_warnings() {
    let mut plan = fixture(AROMA).unwrap();
    plan.layers.clear();
    let levels = plan.layout.levels;
    for r in [OUTPUT + 2, OUTPUT + 5, OUTPUT + 8] {
        plan.layout.levels[r] = 1;
    }
    let result = issues(&plan);
    assert_eq!(result,json!([
        {"code":"POWER_DEFICIT","severity":"critical","message":"基建总耗电量 (520) 超过总发电量 (120)，存在电力赤字。"},
        {"code":"SLOT_OVERFLOW","severity":"critical","message":"room_3_3 的在岗人数 (2) 超过了设施等级容量 (1)。"}
    ]).as_array().unwrap().clone());
    plan.layout.levels = levels;
    let (_, first) = plan
        .base
        .slots
        .iter_mut()
        .find(|(s, _)| *s == slot(OUTPUT, 0))
        .unwrap();
    Arc::make_mut(&mut first.bindings)[0].candidates.clear();
    let result = issues(&plan);
    assert_eq!(result.len(), 2);
    assert_eq!(
        result[0]["message"],
        "自动化 分组无法排班：替班名单不能覆盖所有成员。"
    );
    assert_eq!(
        result[1],
        json!({"code":"NO_REPLACEMENT","severity":"warning","message":"B101 (贸易站) 席位干员 (巫恋) 未配置替补。"})
    );
}

#[test]
fn right_side_position_must_exist_before_current_or_task() {
    let mut plan = fixture(AROMA).unwrap();
    plan.base.slots.retain(|(s, _)| room(*s) != MEETING);
    plan.base.sizes[MEETING] = 0;
    let mut overlay = Layer::default();
    overlay.sizes[MEETING] = 1;
    plan.layers = vec![overlay];
    plan.document["backup_plans"] = json!([{"name":"新增","trigger":false}]);
    assert_eq!(
        issues(&plan)[0],
        json!({"code":"INVALID_CONFIG","severity":"warning",
        "message":"副表 新增：副表新增岗位不能使用 Current：meeting"})
    );
    plan.layers[0].sizes[MEETING] = 0;
    plan.document["backup_plans"] =
        json!([{"name":"任务","trigger":true,"task":{"meeting":["阿罗玛"]}}]);
    assert_eq!(
        issues(&plan)[0],
        json!({"code":"INVALID_CONFIG","severity":"critical",
        "message":"副表 任务：副表任务缺少有效排班岗位：meeting"})
    );
}

#[test]
fn a_working_cover_can_save_one_bed_but_never_two() {
    let game = Arc::new(GameData::bundled().unwrap());
    let settings = json!({"operatorMode":"maximum","warmupDays":0,"sampleDays":1,"expectationMode":true,"weightMode":"custom","inventorySource":"manual"});
    let mut doc = json!({"plan1":{
        "room_3_3":{"name":"发电站","plans":[]},
        "central":{"plans":[
            {"agent":"芬","group":"同组","replacement":["翎羽","克洛丝"]},
            {"agent":"克洛丝","group":"同组","replacement":["香草"]}
        ]},
        "dormitory_1":{"plans":[{"agent":"Free"}]}
    }});
    let plan = Plan::compile(game.clone(), doc.clone(), settings.clone()).unwrap();
    assert!(plan.issues.is_empty());
    doc["plan1"]["dormitory_1"]["plans"] = json!([]);
    let problem = Plan::compile(game, doc, settings).err().unwrap();
    assert!(problem.contains("同组 分组无法排班：有效宿舍床位不足。"));
}

#[test]
fn invalid_group_task_is_critical_even_if_the_backup_is_inactive() {
    let sample = fixture(AROMA).unwrap();
    let mut doc = sample.document;
    for (tasks, message) in [
        (
            json!([{"group":"不存在","action":"on","mode":"once"}]),
            "绑组任务组名不存在：不存在",
        ),
        (json!("错误"), "绑组任务必须为列表"),
    ] {
        doc["backup_plans"] = json!([{"name":"无效","trigger":false,"group_tasks":tasks}]);
        let problem = Plan::compile(sample.game.clone(), doc.clone(), sample.settings.clone())
            .err()
            .unwrap();
        assert!(
            problem.contains(&format!("副表 无效：{message}")),
            "{problem}"
        );
    }
}
