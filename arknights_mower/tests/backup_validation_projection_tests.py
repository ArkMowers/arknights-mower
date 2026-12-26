"""副表组合复用相同的合并结果，逐个检查切入任务。"""

from itertools import product

import pytest

from arknights_mower.utils import config, operators
from arknights_mower.utils.backup_validation import OrundumEntryTargets
from arknights_mower.utils.operators import Operators
from arknights_mower.utils.plan import Plan, PlanConfig, Room


@pytest.fixture
def plan(monkeypatch):
    monkeypatch.setattr(config, "conf", config.Conf())
    return {
        "default_plan": Plan(
            {"central": [Room("能天使", "", ["芬"]), Room("银灰", "", ["初雪"])]},
            PlanConfig("", "", ""),
        ),
        "backup_plans": [],
    }


@pytest.mark.parametrize("task_only", [False, True])
def test_equivalent_overlays_share_merges_but_check_all_entries(
    plan, monkeypatch, task_only
):
    if task_only:
        monkeypatch.setattr(operators, "_MAX_VALIDATION_TRANSITIONS", 1)
    backups = plan["backup_plans"]
    for _ in range(8):
        backups.append(
            Plan(
                {} if task_only else {"central": [Room("陈", "", ["红"])]},
                PlanConfig("", "", ""),
                task={"central": ["陈"]},
            )
        )
    merges = 0
    checked = []
    merge, check = PlanConfig.merge_config, OrundumEntryTargets.error

    def count_merge(self, target):
        nonlocal merges
        merges += 1
        return merge(self, target)

    def record_entry(self, flags, layout, products):
        checked.append(flags)
        return check(self, flags, layout, products)

    monkeypatch.setattr(PlanConfig, "merge_config", count_merge)
    monkeypatch.setattr(OrundumEntryTargets, "error", record_entry)
    result = Operators(plan).validate_backup_plans(check_owned=False)
    assert result["message"] == "验证成功，共验证 2 次"
    assert checked == sorted(product([False, True], repeat=len(backups)), key=sum)
    # 同一副表至多从主表和已覆盖的排班各合并一次。
    assert merges <= (1 if task_only else 2 * len(backups))


@pytest.mark.parametrize("limit", [0, 3, 256])
def test_validation_and_uncached_tail_cannot_modify_shared_prefix(
    plan, monkeypatch, limit
):
    monkeypatch.setattr(operators, "_MAX_VALIDATION_TRANSITIONS", limit)
    conf = PlanConfig("", "", "")
    plan["backup_plans"] = [
        Plan({"central": [Room("陈", "", ["红"])]}, conf),
        Plan({"central": [Room("Current", "", []), Room("讯使", "", ["黑角"])]}, conf),
        Plan({"central": [Room("德克萨斯", "", ["砾"])]}, conf),
    ]
    original = Operators.init_and_validate
    checked = []

    def check(self, update=False):
        checked.append(tuple(slot.agent for slot in self.plan["central"]))
        result = original(self, update)
        if update:
            self.plan["central"][0].replacement.clear()
            self.config.free_room_exclusions.append("无效干员")
        return result

    monkeypatch.setattr(Operators, "init_and_validate", check)
    result = Operators(plan).validate_backup_plans(check_owned=False)
    assert result["message"] == "验证成功，共验证 6 次"
    assert set(checked) == set(product(["能天使", "陈", "德克萨斯"], ["银灰", "讯使"]))
    assert plan["default_plan"].plan["central"][0].replacement == ["芬"]
    assert plan["backup_plans"][0].plan["central"][0].replacement == ["红"]
    assert "无效干员" not in conf.free_room_exclusions


def test_task_entry_uses_product_from_the_shared_schedule(plan):
    config.conf.product_switching.enable = True
    room = "room_1_1"
    conf = PlanConfig("", "", "")
    plan["default_plan"] = Plan(
        {
            room: [
                Room("能天使", "", ["芬"], "贸易站", "lmd"),
                Room("银灰", "", ["初雪"], "贸易站", "lmd"),
                Room("陈", "", ["红"], "贸易站", "lmd"),
            ]
        },
        conf,
        products={room: "lmd"},
    )
    plan["backup_plans"] = [
        Plan({}, conf, name="卖玉", products={room: "orundum"}),
        Plan({}, conf, name="切入", task={room: ["但书"]}),
    ]
    result = Operators(plan).validate_backup_plans(check_owned=False)
    assert result["status"] == "failed"
    assert "卖玉、切入" in result["message"]
    assert "卖玉时不能安排跑单干员但书" in result["message"]


def test_overwritten_right_side_room_keeps_its_original_position(plan):
    conf = PlanConfig("", "", "")
    plan["backup_plans"] = [
        Plan({"meeting": [Room("陈", "", ["红"])]}, conf),
        Plan(
            {
                "contact": [Room("讯使", "", ["黑角"])],
                "meeting": [Room("德克萨斯", "", ["砾"])],
            },
            conf,
            trigger="True",
        ),
    ]
    result = Operators(plan).validate_backup_plans(check_owned=False)
    # 两张副表同时生效时先加入会客室，只有第二张生效时先加入办公室。
    assert result["message"] == "验证成功，共验证 3 次"
