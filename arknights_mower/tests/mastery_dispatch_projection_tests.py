"""Offline checks for the recommendation data consumed by automatic mastery."""

import json
import os
from unittest.mock import Mock

import pytest

from arknights_mower.utils import config, growth, mastery_db
from arknights_mower.utils import mastery_recommendation as rec


@pytest.fixture
def roster(tmp_path, monkeypatch, income_db):
    monkeypatch.setattr(config, "plan", {})
    monkeypatch.setattr(config, "conf", config.Conf())
    monkeypatch.setattr(mastery_db, "_tables_created", set())
    monkeypatch.setattr(
        mastery_db,
        "get_path",
        lambda key: tmp_path / "plans.db" if key.endswith(".db") else tmp_path,
    )
    monkeypatch.setattr(growth, "get_path", lambda key: tmp_path / key.split("/")[-1])
    box = tmp_path / "cultivate.json"
    path = tmp_path / "skill_data.json"
    monkeypatch.setattr(rec, "get_path", lambda _: box)
    monkeypatch.setattr(rec, "_find_skill_data", lambda: path)
    monkeypatch.setattr(rec, "_skill_data_cache", None)
    chars = [
        {
            "id": cid,
            "evolvePhase": 2,
            "mainSkillLevel": rank,
            "skills": [{"level": level} for level in levels],
        }
        for cid, rank, levels in [
            ("a", 7, [0, 1]),
            ("b", 7, [3, 1]),
            ("c", 6, [1, 1]),
            ("char_4195_radian", 7, [1, 1]),
        ]
    ]
    box.write_text(json.dumps({"data": {"characters": chars}}), encoding="utf-8")
    levels = [{"materials": [{"id": "x", "count": n}]} for n in (2, 3, 9)]
    data = {
        "growth": {"characters": {}},
        "characters": {
            c["id"]: {
                "name": c["id"],
                "skills": [{"levels": levels}, {"levels": levels}],
            }
            for c in chars
        },
        "items": {"x": {"name": "成品", "rarity": 4}, "y": {"name": "原料"}},
        "composite": {"x": {"pathway": [{"id": "y", "count": 1}]}},
    }
    path.write_text(json.dumps(data), encoding="utf-8")
    assert mastery_db.insert_plan("a", 0, 1, "技能甲", "a") > 0
    return path


def test_scan_validates_recipes_once_and_uses_new_waiting_plan(roster, monkeypatch):
    preview = Mock(wraps=growth.calculate_growth_materials)
    monkeypatch.setattr(growth, "calculate_growth_materials", preview)
    waiting = {
        "id": 2,
        "char_id": "b",
        "skill_index": 1,
        "target_level": 2,
        "status": "idle",
        "expires_at": "2030-01-01",
        "failed_reason": "材料不足",
    }
    normalize = Mock(return_value=[waiting])
    monkeypatch.setattr(mastery_db, "normalize_mastery_queue", normalize)
    result = rec.auto_schedule_mastery_tasks(inventory={"成品": 3})
    normalize.assert_called_once_with({("a", 0): 0, ("a", 1): 1, ("b", 1): 1})
    assert [(r["char_id"], r["skill_index"]) for r in result["scheduled"]] == [("b", 1)]
    assert not result["skipped"]
    assert preview.call_count == 1


def test_joint_budget_rechecks_stock_and_same_size_recipe_replacement(roster):
    assert mastery_db.insert_plan("a", 1, 2, "技能乙", "a", priority=1) > 0
    stock = {"成品": 2, "原料": 3}

    def scheduled(inventory):
        result = rec.auto_schedule_mastery_tasks(inventory=inventory)
        return [row["skill_index"] for row in result["scheduled"]]

    assert scheduled(stock) == [0]
    assert scheduled({}) == []
    assert scheduled({"原料": 5}) == []
    before = roster.stat()
    data = json.loads(roster.read_text(encoding="utf-8"))
    data["composite"]["x"]["pathway"][0]["count"] = 2
    roster.write_text(json.dumps(data), encoding="utf-8")
    os.utime(roster, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert roster.stat().st_size == before.st_size
    assert scheduled(stock) == []
    assert scheduled({"成品": 2, "原料": 6}) == [0]


@pytest.mark.parametrize("status", ["training", "waiting_collect"])
def test_paid_stage_and_costs_above_target_are_both_excluded(roster, status):
    with mastery_db._conn() as conn:
        conn.execute(
            "UPDATE mastery_plan SET status=?, target_level=2, support_runtime=?",
            (status, json.dumps({"level": 1})),
        )
        conn.commit()
    assert not rec.auto_schedule_mastery_tasks(inventory={"成品": 2})["scheduled"]
    result = rec.auto_schedule_mastery_tasks(inventory={"成品": 3})
    assert [row["char_id"] for row in result["scheduled"]] == ["a"]


@pytest.mark.parametrize("bad_field", ["count", "time"])
def test_corrupt_unplanned_stage_fails_before_reordering(
    roster, monkeypatch, bad_field
):
    stage = rec.get_skill_data()["characters"]["b"]["skills"][1]["levels"][2]
    if bad_field == "count":
        del stage["materials"][0]["count"]
    else:
        stage["time"] = "invalid"
    normalize = Mock()
    monkeypatch.setattr(mastery_db, "normalize_mastery_queue", normalize)
    with pytest.raises(KeyError if bad_field == "count" else TypeError):
        rec.auto_schedule_mastery_tasks(inventory={"成品": 2})
    normalize.assert_not_called()


def test_failed_basic_preview_does_not_validate_recipe_fees(roster, monkeypatch):
    from arknights_mower.data import workshop_formula

    data = rec.get_skill_data()
    data["growth"]["characters"]["a"] = {
        "basic_skills": [[{"id": "x", "count": 1}]] * 6,
    }
    box = rec.get_path("@app/tmp/cultivate.json")
    snapshot = json.loads(box.read_text(encoding="utf-8"))
    snapshot["data"]["characters"][0]["mainSkillLevel"] = 6
    box.write_text(json.dumps(snapshot), encoding="utf-8")
    monkeypatch.setitem(
        workshop_formula, "坏配方", {"tab": "技巧概要", "goldCost": "invalid"}
    )
    normalize = Mock()
    monkeypatch.setattr(mastery_db, "normalize_mastery_queue", normalize)
    with pytest.raises(ValueError, match="invalid"):
        rec.auto_schedule_mastery_tasks(inventory={"成品": 2})
    normalize.assert_not_called()


def test_unplanned_intermediate_target_failure_precedes_queue_write(
    roster, monkeypatch
):
    data = rec.get_skill_data()
    data["composite"]["x"]["pathway"][0]["count"] = -1
    levels = data["characters"]["b"]["skills"][1]["levels"]
    # This malformed recipe cancels the direct requirement for y at mastery
    # two only. The extra y at mastery three would mask the missing supply.
    levels[1]["materials"] = [{"id": "x", "count": 1}, {"id": "y", "count": 1}]
    levels[2]["materials"] = [{"id": "y", "count": 1}]
    normalize = Mock(return_value=[])
    monkeypatch.setattr(mastery_db, "normalize_mastery_queue", normalize)
    with pytest.raises(KeyError, match="y"):
        rec.auto_schedule_mastery_tasks(inventory={"成品": 2})
    normalize.assert_not_called()


@pytest.mark.parametrize("source", ["direct", "chain", "fee"])
def test_batch_overflow_precedes_queue_write(roster, monkeypatch, source):
    from arknights_mower.data import workshop_formula

    data = rec.get_skill_data()
    levels = data["characters"]["b"]["skills"][1]["levels"]
    if source == "direct":
        levels[2]["materials"][0]["count"] = 10**309
    elif source == "chain":
        # Each input fits in a machine integer but the expanded amount overflows.
        for i in range(19):
            data["composite"][f"p{i}"] = {
                "pathway": [{"id": f"p{i + 1}", "count": 10**18}]
            }
        levels[2]["materials"] = [{"id": "p0", "count": 1}]
    else:
        data["items"]["z"] = {"name": "昂贵材料"}
        for item in ("4001", "z"):
            data["composite"][item] = {"pathway": [{"id": "y", "count": 1}]}
        monkeypatch.setitem(
            workshop_formula,
            "昂贵材料",
            {"tab": "精英材料", "apCost": 1, "items": [], "goldCost": 10**309},
        )
        levels[2]["materials"] = [{"id": "z", "count": 1}]

    normalize = Mock(return_value=[])
    monkeypatch.setattr(mastery_db, "normalize_mastery_queue", normalize)
    with pytest.raises(OverflowError):
        rec.auto_schedule_mastery_tasks(inventory={"成品": 2})
    normalize.assert_not_called()


@pytest.mark.parametrize("change", ["recipe", "operators"])
def test_fee_change_after_first_preview_precedes_queue_write(
    roster, monkeypatch, change
):
    from arknights_mower.data import workshop_formula

    formula = {"tab": "精英材料", "apCost": 1, "items": [], "goldCost": "invalid"}
    if change == "operators":
        monkeypatch.setattr(config.conf, "fodder_operators", ["瑕光"])
        monkeypatch.setitem(workshop_formula, "测试配方", formula)
    else:
        monkeypatch.setitem(workshop_formula, "测试配方", {**formula, "goldCost": 1})

    calculate = growth.calculate_growth_materials

    def refresh(budget, materials):
        result = calculate(budget, materials)
        if change == "operators":
            monkeypatch.setattr(config.conf, "fodder_operators", [])
        else:
            monkeypatch.setitem(workshop_formula, "测试配方", formula)
        return result

    normalize = Mock(return_value=[])
    monkeypatch.setattr(growth, "calculate_growth_materials", refresh)
    monkeypatch.setattr(mastery_db, "normalize_mastery_queue", normalize)
    with pytest.raises(ValueError, match="invalid"):
        rec.auto_schedule_mastery_tasks(inventory={"成品": 2})
    normalize.assert_not_called()
