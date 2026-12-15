import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from arknights_mower.utils.maa_stage_inventory import (
    build_stage_options,
    default_materials_for_stage,
    load_inventory_snapshot,
    maa_fight_drop_targets,
    select_stages_by_inventory,
)


@pytest.mark.parametrize("history_first", [True, False])
@pytest.mark.parametrize("rerun", [True, False])
def test_inventory_route_keeps_saved_preload_drops_separate_from_current_binding(
    monkeypatch, history_first, rerun
):
    import server
    from arknights_mower.utils import maa_stage_inventory as inventory

    def stage(code, event, start, *items):
        return {
            "id": code,
            "stageType": "ACTIVITY",
            "zoneNameSecond": event,
            "endTs": {"startTs": start, "endTs": start + 99},
            "drop": [
                {"id": item, "type": "MATERIAL", "dropType": "NORMAL"} for item in items
            ],
        }

    stages = [
        stage("DS-6", "星星不愿入睡", 100, "30053"),
        stage("DS-7", "星星不愿入睡", 100, "31013"),
        stage("UR-4", "未许之地", 200, "30062", "30052"),
        stage("UR-5", "未许之地", 200, "30012", "30022"),
        stage("UR-6", "未许之地", 200, "30033"),
    ]
    if rerun:
        for row in stages[2:]:
            row["zoneId"] = "act47sre_zone1"
    stages.extend({**row, "endTs": None, "drop": None} for row in stages[2:])
    if history_first:
        stages.reverse()
    conf = SimpleNamespace(
        maa_weekly_plan=[{"stage": ["UR-4"]}],
        maa_stage_limit_rules=[{"stage": "UR-5"}],
        maa_stage_ratio_rules=[{"members": [{"stage": "UR-6"}]}],
    )
    monkeypatch.setattr(server.app, "token", "inventory-test", raising=False)
    monkeypatch.setattr(server, "config", SimpleNamespace(conf=conf))
    monkeypatch.setattr(inventory, "stage_data_full", stages)
    monkeypatch.setattr(inventory, "load_inventory_snapshot", lambda: ({}, None))
    monkeypatch.setattr(
        "arknights_mower.utils.config.weekly_plan_loader.WeeklyPlanManager._current_server_timestamp",
        staticmethod(lambda: 199),
    )
    response = server.app.test_client().get(
        "/stage/inventory-rules", headers={"token": "inventory-test"}
    )
    assert response.status_code == 200
    options = {row["code"]: row for row in response.json["stages"]}
    for code, item in [("UR-4", "30062"), ("UR-5", "30012"), ("UR-6", "30033")]:
        assert [mat["id"] for mat in options[code]["materials"]] == [item]
        assert options[code]["activity"] is rerun
    suggestion = response.json["activity_ratio_suggestion"]
    assert [member["stage"] for member in suggestion["members"]] == ["DS-7", "DS-6"]
    suggestions = response.json["activity_ratio_suggestions"]
    assert response.json["server_ts"] == 199
    assert suggestion["activity_end_ts"] == 199
    assert suggestions[0] == suggestion
    if rerun:
        assert suggestions[1]["activity_end_ts"] == 299
        assert [item["name"] for item in suggestions] == [
            "星星不愿入睡",
            "未许之地·复刻",
        ]
        assert [member["stage"] for member in suggestions[1]["members"]] == [
            "UR-6",
            "UR-5",
            "UR-4",
        ]
    else:
        assert suggestions == [suggestion]


@pytest.mark.parametrize("reverse", [False, True])
def test_saved_stage_prefers_open_then_preloaded_materials(reverse, monkeypatch):
    from arknights_mower.utils import maa_stage_inventory as inventory

    stages = [
        {
            "id": code,
            "stageType": "ACTIVITY",
            "zoneNameSecond": event,
            "endTs": {"startTs": start, "endTs": end},
            "drop": [{"type": "MATERIAL", "id": item, "dropType": "NORMAL"}],
        }
        for code, event, start, end, item in [
            ("AB-1", "往期", 10, 19, "30011"),
            ("AB-1", "本期", 20, 29, "30012"),
            ("AB-1", "复刻", 40, 49, "30062"),
            ("CD-1", "推荐活动", 21, 39, "30023"),
        ]
    ]
    monkeypatch.setattr(
        inventory, "stage_data_full", stages[::-1] if reverse else stages
    )
    for now, expected in [(25, "30012"), (30, "30062")]:
        options, _ = build_stage_options(weekly_plan=[{"stage": ["AB-1"]}], now=now)
        saved = next(row for row in options if row["code"] == "AB-1")
        assert not saved["activity"]
        assert [mat["id"] for mat in saved["materials"]] == [expected]


class MaaStageInventoryTests(unittest.TestCase):
    def test_inventory_priority_and_fallback(self):
        rules = [
            {"stage": "PR-A-1", "items": [{"item_id": "3231", "limit": 5}]},
            {"stage": "PR-B-1", "items": [{"item_id": "3241", "limit": 5}]},
        ]
        cases = [
            (["1-7", "PR-A-1", "Annihilation"], {}, ["Annihilation", "PR-A-1"]),
            (
                ["1-7", "PR-A-1", "PR-B-1", "Annihilation"],
                {"3231": 5, "3241": 4},
                ["Annihilation", "PR-B-1"],
            ),
            (
                ["1-7", "PR-A-1", "PR-B-1", "Annihilation"],
                {"3231": 5, "3241": 5},
                ["Annihilation", "1-7"],
            ),
            (["1-7", "PR-A-1"], {"3231": 5}, ["1-7"]),
            (["PR-A-1", "Annihilation"], {"3231": 5}, ["Annihilation"]),
            ([], {}, []),
            (["1-7", "Annihilation"], {}, ["Annihilation", "1-7"]),
            (["", "PR-A-1"], {}, ["PR-A-1"]),
            (["", "PR-A-1"], {"3231": 5}, [""]),
        ]
        for stages, inventory, expected in cases:
            with self.subTest(stages=stages, inventory=inventory):
                original = list(stages)
                result = select_stages_by_inventory(stages, rules, inventory=inventory)
                self.assertEqual(result["stages"], expected)
                self.assertFalse(result["limit_fallback"])
                self.assertEqual(stages, original)

    def test_inactive_limits_do_not_claim_priority(self):
        for rule in (
            {"enabled": False, "items": [{"item_id": "3231", "limit": 5}]},
            {"items": [{"item_id": "3231", "limit": 0}]},
            {"items": [{"limit": 5}]},
            {"items": []},
        ):
            with self.subTest(rule=rule):
                result = select_stages_by_inventory(
                    ["1-7", "PR-A-1"], [{"stage": "PR-A-1", **rule}]
                )
                self.assertEqual(result["stages"], ["1-7", "PR-A-1"])

    def test_ratio_bound_stages_have_priority_without_limits(self):
        result = select_stages_by_inventory(
            ["1-7", "ACT-B", "ACT-A", "Annihilation"],
            ratio_rules=[
                {
                    "members": [
                        {"stage": "ACT-A", "item_id": "A", "ratio": 1},
                        {"stage": "ACT-B", "item_id": "B", "ratio": 1},
                    ]
                }
            ],
            inventory={"A": 10, "B": 10},
        )
        self.assertEqual(result["stages"], ["Annihilation", "ACT-B"])
        self.assertEqual(result["ratio_decisions"][0]["selected"], "ACT-B")

    def test_inactive_ratios_and_unbound_stages_do_not_claim_priority(self):
        for rule in (
            {
                "enabled": False,
                "members": [{"stage": "ACT-A", "item_id": "A", "ratio": 1}],
            },
            {"members": [{"stage": "ACT-A", "item_id": "A", "ratio": 0}]},
            {"members": [{"stage": "ACT-A", "ratio": 1}]},
            {"members": [{"stage": "Annihilation", "item_id": "A", "ratio": 1}]},
        ):
            with self.subTest(rule=rule):
                result = select_stages_by_inventory(
                    ["1-7", "ACT-A", "Annihilation"], ratio_rules=[rule]
                )
                self.assertEqual(result["stages"], ["Annihilation", "1-7", "ACT-A"])

    def test_default_regular_drops(self):
        self.assertEqual(
            default_materials_for_stage("SK-5"),
            [
                {"id": "3114", "name": "碳素组"},
                {"id": "3113", "name": "碳素"},
                {"id": "3401", "name": "家具零件"},
            ],
        )
        self.assertEqual(
            default_materials_for_stage("PR-A-2"),
            [
                {"id": "3232", "name": "重装芯片组"},
                {"id": "3262", "name": "医疗芯片组"},
            ],
        )

    def test_and_limit_requires_every_positive_limit(self):
        result = select_stages_by_inventory(
            ["SK-5", "1-7"],
            limit_rules=[
                {
                    "stage": "SK-5",
                    "operator": "and",
                    "items": [
                        {"item_id": "3114", "limit": 100},
                        {"item_id": "3113", "limit": 60},
                        {"item_id": "3401", "limit": 0},
                    ],
                }
            ],
            inventory={"3114": 100, "3113": 59, "3401": 9999},
        )
        self.assertEqual(result["stages"], ["SK-5"])

        result = select_stages_by_inventory(
            ["SK-5", "1-7"],
            limit_rules=[
                {
                    "stage": "SK-5",
                    "operator": "and",
                    "items": [
                        {"item_id": "3114", "limit": 100},
                        {"item_id": "3113", "limit": 60},
                    ],
                }
            ],
            inventory={"3114": 100, "3113": 60},
        )
        self.assertEqual(result["stages"], ["1-7"])
        self.assertEqual(result["limit_skipped"], ["SK-5"])

    def test_or_limit_skips_when_any_item_reaches_limit(self):
        result = select_stages_by_inventory(
            ["PR-A-2", "1-7"],
            limit_rules=[
                {
                    "stage": "PR-A-2",
                    "operator": "or",
                    "items": [
                        {"item_id": "3232", "limit": 20},
                        {"item_id": "3262", "limit": 20},
                    ],
                }
            ],
            inventory={"3232": 20, "3262": 1},
        )
        self.assertEqual(result["stages"], ["1-7"])

    def test_all_limits_reached_restores_plan_without_ratio_selection(self):
        result = select_stages_by_inventory(
            ["1-7", "CE-6"],
            limit_rules=[
                {"stage": "1-7", "items": [{"item_id": "30012", "limit": 10}]},
                {"stage": "CE-6", "items": [{"item_id": "4001", "limit": 10}]},
            ],
            ratio_rules=[
                {
                    "members": [
                        {"stage": "1-7", "item_id": "30012", "ratio": 1},
                        {"stage": "CE-6", "item_id": "4001", "ratio": 5},
                    ]
                }
            ],
            inventory={"30012": 10, "4001": 12},
        )
        self.assertTrue(result["limit_fallback"])
        self.assertEqual(result["stages"], ["1-7", "CE-6"])
        self.assertEqual(result["limit_skipped"], [])
        self.assertEqual(result["ratio_decisions"], [])

    def test_ratio_selects_lowest_inventory_per_weight(self):
        result = select_stages_by_inventory(
            ["ACT-A", "ACT-B"],
            ratio_rules=[
                {
                    "name": "2比1",
                    "members": [
                        {"stage": "ACT-A", "item_id": "A", "ratio": 2},
                        {"stage": "ACT-B", "item_id": "B", "ratio": 1},
                    ],
                }
            ],
            inventory={"A": 100, "B": 60},
        )
        self.assertEqual(result["stages"], ["ACT-A"])
        self.assertEqual(result["ratio_decisions"][0]["selected"], "ACT-A")

    def test_ratio_score_tie_uses_weekly_plan_order(self):
        result = select_stages_by_inventory(
            ["ACT-B", "ACT-A"],
            ratio_rules=[
                {
                    "members": [
                        {"stage": "ACT-A", "item_id": "A", "ratio": 1},
                        {"stage": "ACT-B", "item_id": "B", "ratio": 1},
                    ]
                }
            ],
            inventory={"A": 10, "B": 10},
        )
        self.assertEqual(result["stages"], ["ACT-B"])
        self.assertEqual(result["ratio_decisions"][0]["selected"], "ACT-B")

    def test_item_name_alias_matches_inventory_item_id(self):
        for item in ({"item_id": "固源岩"}, {"item_name": "固源岩"}):
            with self.subTest(item=item):
                result = select_stages_by_inventory(
                    ["1-7", "CE-6"],
                    limit_rules=[
                        {
                            "stage": "1-7",
                            "items": [{**item, "limit": 100}],
                        }
                    ],
                    inventory={"30012": 100},
                )
                self.assertEqual(result["stages"], ["CE-6"])
                self.assertEqual(result["limit_skipped"], ["1-7"])

    def test_zero_ratio_member_does_not_participate(self):
        result = select_stages_by_inventory(
            ["ACT-A", "ACT-B", "ACT-C"],
            ratio_rules=[
                {
                    "members": [
                        {"stage": "ACT-A", "item_id": "A", "ratio": 2},
                        {"stage": "ACT-B", "item_id": "B", "ratio": 1},
                        {"stage": "ACT-C", "item_id": "C", "ratio": 0},
                    ]
                }
            ],
            inventory={"A": 100, "B": 60, "C": 0},
        )
        self.assertEqual(result["stages"], ["ACT-A"])
        self.assertEqual(result["ratio_decisions"][0]["selected"], "ACT-A")

    def test_rules_never_add_unselected_stage_to_weekly_plan(self):
        result = select_stages_by_inventory(
            ["1-7"],
            limit_rules=[{"stage": "ACT-A", "items": [{"item_id": "A", "limit": 10}]}],
            ratio_rules=[
                {
                    "members": [
                        {"stage": "ACT-A", "item_id": "A", "ratio": 1},
                        {"stage": "ACT-B", "item_id": "B", "ratio": 1},
                    ]
                }
            ],
            inventory={"A": 0, "B": 0},
        )
        self.assertEqual(result["stages"], ["1-7"])
        self.assertEqual(result["ratio_decisions"], [])

    def test_activity_materials_use_selected_stage_entry(self):
        stages = [
            {"id": "ACT-8", "drop": [{"id": "OLD"}]},
            {"id": "ACT-8", "drop": None},
        ]
        selected = [
            {"code": "ACT-8", "materials": [{"id": "NEW", "name": "新材料"}]},
            {"code": "ACT-7", "materials": [{"id": "OTHER", "name": "另一材料"}]},
        ]
        for entry in selected:
            entry.update(activity="示例活动", preloaded=False, activity_end_ts=200)
        with (
            patch("arknights_mower.utils.maa_stage_inventory.stage_data_full", stages),
            patch(
                "arknights_mower.utils.maa_stage_inventory.select_latest_activity_stages",
                return_value=selected,
            ),
        ):
            options, [suggestion] = build_stage_options()
        self.assertEqual(options[0]["materials"], selected[0]["materials"])
        self.assertEqual(options[0]["label"], "ACT-8：新材料")
        self.assertEqual(suggestion["name"], "示例活动")
        self.assertEqual(suggestion["members"][0]["item_id"], "NEW")
        self.assertEqual(suggestion["members"][0]["ratio"], 0)

    def test_activity_bindings_skip_clear_only_stage_and_keep_saved_selection(self):
        stages = [
            {
                "id": f"TL-{number}",
                "stageType": "ACTIVITY",
                "zoneNameSecond": "时间啊，向前！",
                "difficulty": "NORMAL",
                "endTs": {"startTs": 1000, "endTs": 2000},
                "drop": [{"id": item, "type": "MATERIAL", "dropType": "NORMAL"}]
                if item
                else [{"id": "4002", "type": "DIAMOND", "dropType": "COMPLETE"}],
            }
            for number, item in [(7, "31043"), (8, "31083"), (9, "31113"), (10, None)]
        ]
        weekly_plan = [{"weekday": "周一", "stage": ["TL-10"]}]
        with patch("arknights_mower.utils.maa_stage_inventory.stage_data_full", stages):
            options, [suggestion] = build_stage_options(
                weekly_plan=weekly_plan, now=1500
            )

        self.assertEqual(
            [option["code"] for option in options if option["activity"]],
            ["TL-9", "TL-8", "TL-7"],
        )
        self.assertEqual(
            [member["stage"] for member in suggestion["members"]],
            ["TL-9", "TL-8", "TL-7"],
        )
        saved_option = next(option for option in options if option["code"] == "TL-10")
        self.assertFalse(saved_option["activity"])
        self.assertEqual(saved_option["materials"], [])
        self.assertEqual(weekly_plan, [{"weekday": "周一", "stage": ["TL-10"]}])

    def test_inventory_bindings_follow_the_open_event_after_preload(self):
        stages = [
            {
                "id": code,
                "stageType": "ACTIVITY",
                "zoneNameSecond": name,
                "zoneId": "act47sre_zone1"
                if code.startswith("UR-")
                else "act56side_zone1",
                "endTs": {"startTs": start, "endTs": end},
                "drop": [{"id": item, "type": "MATERIAL", "dropType": "NORMAL"}],
            }
            for code, name, start, end, item in [
                ("DS-6", "星星不愿入睡", 1000, 2000, "30053"),
                ("DS-7", "星星不愿入睡", 1000, 2000, "31013"),
                ("UR-4", "未许之地", 2001, 3000, "30062"),
                ("UR-5", "未许之地", 2001, 3000, "30012"),
            ]
        ]
        with patch("arknights_mower.utils.maa_stage_inventory.stage_data_full", stages):
            options, suggestions = build_stage_options(now=1500)
            self.assertEqual(
                [opt["value"] for opt in options if opt["activity"]],
                ["DS-7", "DS-6", "UR-5", "UR-4"],
            )
            self.assertEqual(
                [(item["name"], item["preloaded"]) for item in suggestions],
                [("星星不愿入睡", False), ("未许之地·复刻", True)],
            )
            self.assertEqual(
                [
                    [(m["stage"], m["item_id"]) for m in item["members"]]
                    for item in suggestions
                ],
                [
                    [("DS-7", "31013"), ("DS-6", "30053")],
                    [("UR-5", "30012"), ("UR-4", "30062")],
                ],
            )
            options, [rerun] = build_stage_options(now=2001)
            self.assertEqual(
                [opt["value"] for opt in options if opt["activity"]], ["UR-5", "UR-4"]
            )
            self.assertEqual(rerun, {**suggestions[1], "preloaded": False})

    def test_limit_is_applied_before_ratio(self):
        result = select_stages_by_inventory(
            ["ACT-A", "ACT-B", "1-7"],
            limit_rules=[{"stage": "ACT-A", "items": [{"item_id": "A", "limit": 100}]}],
            ratio_rules=[
                {
                    "members": [
                        {"stage": "ACT-A", "item_id": "A", "ratio": 1},
                        {"stage": "ACT-B", "item_id": "B", "ratio": 1},
                    ]
                }
            ],
            inventory={"A": 100, "B": 999},
        )
        self.assertEqual(result["limit_skipped"], ["ACT-A"])
        self.assertEqual(result["stages"], ["ACT-B"])
        self.assertEqual(result["ratio_decisions"], [])

    def test_load_inventory_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cultivate.json"
            path.write_text(
                json.dumps(
                    {
                        "data": {
                            "items": [
                                {"id": "30012", "count": "123"},
                                {"id": "4001", "count": 456},
                            ]
                        }
                    }
                ),
                encoding="utf-8",
            )
            inventory, updated_at = load_inventory_snapshot(path)
        self.assertEqual(inventory, {"30012": 123, "4001": 456})
        self.assertIsNotNone(updated_at)

    def test_default_snapshot_maps_shared_inventory_names_and_aliases(self):
        with patch(
            "arknights_mower.solvers.record.get_inventory_counts",
            return_value={"固源岩": 123, "4001": 456, "未知材料": 99},
        ):
            inventory, updated_at = load_inventory_snapshot()
        self.assertEqual(inventory, {"30012": 123, "4001": 456})
        self.assertIsNone(updated_at)


@pytest.fixture
def shared_inventory(monkeypatch, tmp_path):
    from arknights_mower.solvers import record

    monkeypatch.setattr(record, "_tables_created", False)
    monkeypatch.setattr(
        record,
        "get_path",
        lambda name: tmp_path / "data.db" if name.endswith(".db") else tmp_path,
    )
    return record


def test_selection_observes_confirmed_local_inventory_changes(shared_inventory):
    shared_inventory.save_inventory_counts({"固源岩": 10, "固源岩组": 0})
    shared_inventory.apply_workshop_inventory({"固源岩": -5, "固源岩组": 1})
    inventory, _ = load_inventory_snapshot()
    assert inventory == {"30012": 5, "30013": 1}
    rules = [{"stage": "1-7", "items": [{"item_id": "30012", "limit": 8}]}]
    result = select_stages_by_inventory(["1-7", "CE-6"], rules, inventory=inventory)
    assert result["stages"] == ["1-7"]


def test_stale_cloud_does_not_replace_local_stock_for_selection(shared_inventory):
    old = {"固源岩": 10, "固源岩组": 0}
    shared_inventory.save_inventory_counts(old)
    shared_inventory.apply_workshop_inventory({"固源岩": -5, "固源岩组": 1})
    shared_inventory.save_inventory_counts(
        old, scanned_counts={}, cloud_counts=old, cloud_at=10_000_000_000
    )
    with patch.object(Path, "read_text", side_effect=AssertionError("Cloud reread")):
        inventory, _ = load_inventory_snapshot()
    assert inventory == {"30012": 5, "30013": 1}


def test_invalidated_counts_stay_absent_from_selection_snapshot(shared_inventory):
    old = {"固源岩": 10, "固源岩组": 0}
    shared_inventory.save_inventory_counts(old)
    shared_inventory.invalidate_workshop_inventory(["固源岩"])
    shared_inventory.save_inventory_counts(
        old, scanned_counts={}, cloud_counts=old, cloud_at=1
    )
    inventory, _ = load_inventory_snapshot()
    assert inventory == {"30013": 0}


@pytest.mark.parametrize(
    "operator,stock,accumulated,expected",
    [
        ("or", {"3212": 2, "3272": 3}, {}, {"3212": 3, "3272": 2}),
        ("and", {"3212": 2, "3272": 3}, {}, {}),
        ("and", {"3212": 5, "3272": 3}, {"3272": 1}, {"3272": 3}),
        ("and", {"3212": 5}, {}, {}),
        ("and", {"3212": 2}, {}, {}),
        ("or", {"3212": 2}, {}, {"3212": 3}),
        ("or", {}, {}, {}),
    ],
)
def test_maa_drop_targets_preserve_any_all_and_unknown_stock(
    operator, stock, accumulated, expected
):
    rules = [
        {
            "stage": "PR-C-2",
            "operator": operator,
            "items": [
                {"item_id": "3212", "limit": 5},
                {"item_id": "3272", "limit": 5},
            ],
        }
    ]
    assert maa_fight_drop_targets("PR-C-2", rules, stock, accumulated) == {
        "drops": expected,
        "reached": False,
        "bound": True,
    }


def test_maa_drop_targets_use_strictest_of_multiple_rules_and_resolve_aliases():
    rules = [
        {"stage": "PR-C-2", "items": [{"item_name": "先锋芯片组", "limit": 6}]},
        {"stage": "PR-C-2", "items": [{"item_id": "3212", "limit": 5}]},
        {
            "stage": "PR-C-2",
            "enabled": False,
            "items": [{"item_id": "3212", "limit": 2}],
        },
        {"stage": "PR-C-1", "items": [{"item_id": "3212", "limit": 2}]},
    ]
    assert maa_fight_drop_targets("PR-C-2", rules, {"3212": 2}, {"3212": 1}) == {
        "drops": {"3212": 4},
        "reached": False,
        "bound": True,
    }
    assert maa_fight_drop_targets("PR-C-2", rules, {"3212": 5}) == {
        "drops": {},
        "reached": True,
        "bound": True,
    }


def test_maa_and_targets_deduplicate_same_item_caps():
    rule = {
        "stage": "PR-C-2",
        "items": [
            {"item_id": "3212", "limit": 3},
            {"item_name": "先锋芯片组", "limit": 5},
        ],
    }
    assert maa_fight_drop_targets("PR-C-2", [rule], {"3212": 2}) == {
        "drops": {"3212": 3},
        "reached": False,
        "bound": True,
    }


def test_maa_targets_ignore_disabled_and_nonpositive_caps():
    rules = [
        {"stage": "PR-C-2", "items": [{"item_id": "3212", "limit": 0}]},
        {"stage": "PR-C-2", "items": [{"limit": 10}]},
    ]
    assert maa_fight_drop_targets("PR-C-2", rules, {}) == {
        "drops": {},
        "reached": False,
        "bound": False,
    }


@pytest.mark.parametrize("stage", ["", "Annihilation"])
def test_maa_targets_do_not_bind_last_stage_or_annihilation(stage):
    assert maa_fight_drop_targets(
        stage,
        [{"stage": stage, "items": [{"item_id": "3212", "limit": 1}]}],
        {"3212": 5},
    ) == {"drops": {}, "reached": False, "bound": False}


if __name__ == "__main__":
    unittest.main()
