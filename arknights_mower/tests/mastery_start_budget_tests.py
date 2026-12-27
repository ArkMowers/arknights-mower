"""Manual mastery starts keep roster validation and budget the selected operator."""

import json
import sys
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask

from arknights_mower.solvers import record
from arknights_mower.utils import config, growth, mastery_db
from arknights_mower.utils import mastery_recommendation as rec
from arknights_mower.views import mastery


@pytest.fixture
def start(tmp_path, monkeypatch, income_db):
    scheduler = SimpleNamespace(tasks=[], task=None)
    main = SimpleNamespace(base_scheduler=scheduler)
    monkeypatch.setitem(sys.modules, "arknights_mower.__main__", main)
    monkeypatch.setattr(
        config, "conf", config.Conf(enable_mastery=True, enable_crafting=True)
    )
    monkeypatch.setattr(config, "plan", {})
    monkeypatch.setattr(config, "stop_mower", Event())
    monkeypatch.setattr(config, "wake_scheduler", Event())
    monkeypatch.setattr(mastery, "refresh_workshop_after_plan_change", Mock())
    monkeypatch.setattr(mastery_db, "_tables_created", set())
    monkeypatch.setattr(
        mastery_db,
        "get_path",
        lambda key: tmp_path / "plans.db" if key.endswith(".db") else tmp_path,
    )
    monkeypatch.setattr(growth, "get_path", lambda key: tmp_path / key.split("/")[-1])
    box = tmp_path / "cultivate.json"
    monkeypatch.setattr(rec, "get_path", lambda _: box)
    monkeypatch.setattr(
        rec, "_read_cultivate_data", rec._read_cultivate_data.__wrapped__
    )

    def skill(count):
        return {
            "levels": [{"materials": [{"id": "x", "count": count}]} for _ in range(3)]
        }

    chars = []
    definitions = {}
    for cid, count in (("char_a", 4), ("char_b", 2), ("char_c", 6)):
        chars.append(
            dict(
                id=cid,
                evolvePhase=2,
                mainSkillLevel=7,
                skills=[{"level": 0}, {"level": 1}],
            )
        )
        definitions[cid] = {"name": "同名", "skills": [skill(1), skill(count)]}
    data = {
        "growth": {"characters": {}},
        "characters": definitions,
        "items": {"x": {"name": "成品"}, "y": {"name": "原料"}},
        "composite": {"x": {"pathway": [{"id": "y", "count": 1}]}},
    }
    monkeypatch.setattr(rec, "_skill_data_cache", data)
    box.write_text(json.dumps({"data": {"characters": chars}}), encoding="utf-8")
    record.save_inventory_counts({"成品": 1, "原料": 10})
    plan_id = mastery_db.insert_plan("char_b", 1, 2, "技能", "同名")
    app = Flask(__name__)
    app.testing = True
    app.register_blueprint(mastery.mastery_bp)
    client = app.test_client()

    def submit(cid="char_b", *, dialog=False):
        payload = dict(char_id=cid, skill_index=1, target_level=2)
        if dialog:
            body = dict(create_task=True, items=[dict(name="同名", **payload)])
            result = client.post("/mastery-plan", json=body).get_json()
            return result["results"][0]["task"]
        return client.post("/mastery-plan/start", json=payload).get_json()

    return SimpleNamespace(
        submit=submit,
        tasks=scheduler.tasks,
        plan_id=plan_id,
        box=box,
        last=definitions["char_c"]["skills"][1]["levels"][2],
    )


@pytest.mark.parametrize("dialog", [False, True])
def test_start_budgets_selected_form_and_rechecks_finished_stock(
    start, monkeypatch, dialog
):
    preview = Mock(wraps=growth.calculate_growth_materials)
    monkeypatch.setattr(growth, "calculate_growth_materials", preview)
    result = start.submit(dialog=dialog)
    assert result["status"] == "insufficient"
    summary = result["material_summary"]
    assert summary["craftable"] and not summary["available"]
    assert [(m["id"], m["required"], m["owned"]) for m in summary["materials"]] == [
        ("x", 2, 1)
    ]
    assert not start.tasks
    # The other forms need only the first successful fee check.
    assert all(
        row["count"] not in (4, 6)
        for call in preview.call_args_list
        for row in call.args[1]
    )

    record.save_inventory_counts({"成品": 2})
    assert start.submit(dialog=dialog)["status"] == "inserted"
    assert start.submit(dialog=dialog)["status"] == "queued"
    assert [(t.plan_key, t.step_level) for t in start.tasks] == [
        (str(start.plan_id), 2)
    ]
    assert len(mastery_db.get_all_plans()) == 1


def test_legacy_box_with_only_skill_costs_available_can_start(start):
    # A missing phase retains the old admission rule but adds promotion costs
    # to the growth preview.
    data = json.loads(start.box.read_text(encoding="utf-8"))
    del data["data"]["characters"][1]["evolvePhase"]
    start.box.write_text(json.dumps(data), encoding="utf-8")
    growth_data = rec.get_skill_data()["growth"]
    growth_data.update(
        experience=[[1] * 50] * 3,
        level_gold=[[1] * 50] * 3,
        promotion_gold=[[1, 1]] * 6,
    )
    growth_data["characters"]["char_b"] = {
        "rarity": 5,
        "phases": [{"max_level": 50, "materials": []}] * 3,
    }
    record.save_inventory_counts({"成品": 2, "龙门币": 0})
    op = rec.get_mastery_recommendations(char_id="char_b")["operators"][0]
    target = op["recommendations"][1]["targets"]["2"]
    assert not target["material_summary"]["available"]
    assert target["skill_material_summary"]["available"]
    assert start.submit()["status"] == "inserted"


def test_missing_or_ineligible_target_does_not_queue(start):
    assert start.submit("char_missing")["status"] == "blocked"
    data = json.loads(start.box.read_text(encoding="utf-8"))
    data["data"]["characters"][1]["mainSkillLevel"] = 6
    start.box.write_text(json.dumps(data), encoding="utf-8")
    assert "基础技能仅 6 级" in start.submit()["reason"]
    assert not start.tasks


def test_account_error_precedes_late_roster_error_and_admission(start, monkeypatch):
    history = Mock(wraps=growth.statistics_history)
    monkeypatch.setattr(growth, "statistics_history", history)
    growth._goal_path().write_text("{}", encoding="utf-8")
    start.last["time"] = "bad"
    del start.last["materials"][0]["count"]
    assert "养成计划文件格式错误" in start.submit()["reason"]
    history.assert_not_called()
    growth._goal_path().write_text("[]", encoding="utf-8")
    with pytest.raises(KeyError, match="count"):
        start.submit()
    history.assert_called_once_with()
    start.last["materials"][0]["count"] = 1
    with pytest.raises(TypeError):
        start.submit("char_missing")
    assert not start.tasks and not config.wake_scheduler.is_set()


def test_recipe_change_after_successful_preview_is_revalidated(start, monkeypatch):
    from arknights_mower.data import workshop_formula

    calculate = growth.calculate_growth_materials

    def replace_recipe(budget, materials):
        result = calculate(budget, materials)
        monkeypatch.setitem(
            workshop_formula, "坏配方", {"tab": "技巧概要", "goldCost": "invalid"}
        )
        return result

    monkeypatch.setattr(growth, "calculate_growth_materials", replace_recipe)
    with pytest.raises(ValueError, match="invalid"):
        start.submit("char_missing")
    assert not start.tasks


@pytest.mark.parametrize("dialog", [False, True])
def test_rolled_back_invalid_fee_still_blocks_later_operator(
    start, monkeypatch, dialog
):
    from arknights_mower.data import workshop_formula

    # The first operator has just one skill preview before the selected form.
    data = json.loads(start.box.read_text(encoding="utf-8"))
    data["data"]["characters"][0].update(
        evolvePhase=1, skills=[{"level": 3}, {"level": 2}]
    )
    start.box.write_text(json.dumps(data), encoding="utf-8")
    record.save_inventory_counts({"成品": 2})
    bad = {"tab": "技巧概要", "goldCost": "invalid"}
    monkeypatch.setitem(workshop_formula, "测试配方", bad)
    calculate = growth.calculate_growth_materials
    modules = growth.available_modules

    def reload_before_calculation(budget, materials):
        if workshop_formula["测试配方"] is bad:
            workshop_formula["测试配方"] = {**bad, "goldCost": 1}
        return calculate(budget, materials)

    def rollback_before_last_operator(cid, char, growth_data):
        if cid == "char_c":
            workshop_formula["测试配方"] = bad.copy()
        return modules(cid, char, growth_data)

    monkeypatch.setattr(growth, "calculate_growth_materials", reload_before_calculation)
    monkeypatch.setattr(growth, "available_modules", rollback_before_last_operator)
    with pytest.raises(ValueError, match="invalid"):
        start.submit(dialog=dialog)
    assert not start.tasks and not config.wake_scheduler.is_set()
