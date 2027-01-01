"""Confirmed crafting admits mastery without waiting for another depot scan."""

import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, call

import pytest

from arknights_mower.solvers import base_schedule as base
from arknights_mower.solvers import record
from arknights_mower.solvers.base_scheduler import workshop_batch, workshop_execution
from arknights_mower.utils import (
    config,
    mastery_db,
    mastery_recommendation,
    workshop_automation,
    workshop_limits,
    workshop_mood,
)
from arknights_mower.utils.config.conf import RIICPart, WorkShopItem
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes


@pytest.fixture
def crafting(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "conf", config.Conf(enable_mastery=True))
    db_path = tmp_path / "data.db"
    monkeypatch.setattr(
        record,
        "get_path",
        lambda value: db_path if value.endswith("data.db") else tmp_path,
    )
    monkeypatch.setattr(record, "_tables_created", False)
    monkeypatch.setattr(mastery_db, "get_path", record.get_path)
    monkeypatch.setattr(mastery_db, "_tables_created", set())
    record.save_inventory_counts({"技巧概要·卷3": 0, "技巧概要·卷2": 30})
    plan_id = mastery_db.insert_plan(
        "char_fixture", 0, 3, char_name="测试干员", skill_name="测试技能"
    )
    assert plan_id > 0
    cloud = tmp_path / "cultivate.json"
    cloud.write_text(
        json.dumps(
            {
                "data": {
                    "items": [{"id": "3303", "count": 0}, {"id": "3302", "count": 30}]
                }
            }
        )
    )
    skills = tmp_path / "skill_data.json"
    skills.write_text(
        json.dumps(
            {
                "items": {
                    "3303": {"name": "技巧概要·卷3"},
                    "3302": {"name": "技巧概要·卷2"},
                }
            }
        )
    )
    monkeypatch.setattr(mastery_recommendation, "get_path", lambda _: cloud)
    monkeypatch.setattr(mastery_recommendation, "_find_skill_data", lambda: skills)
    recommendations = {
        "has_data": True,
        "operators": [
            {
                "char_id": "char_fixture",
                "name": "测试干员",
                "profession": "CASTER",
                "recommendations": [
                    {
                        "skill_index": 0,
                        "skill_name": "测试技能",
                        "current_level": 0,
                        "chain_needed_materials": [
                            {"name": "技巧概要·卷3", "count": 2}
                        ],
                    }
                ],
            }
        ],
    }
    monkeypatch.setattr(
        mastery_recommendation,
        "get_mastery_recommendations",
        lambda *, for_dispatch=False: recommendations,
    )
    monkeypatch.setattr(
        "arknights_mower.utils.mastery_support_data.trainee_schedule_conflict",
        lambda _: None,
    )
    monkeypatch.setattr(workshop_automation, "restore_if_no_plans", lambda: None)
    monkeypatch.setattr(workshop_limits, "blocked_workshop_recipes", lambda _: set())
    monkeypatch.setattr(
        workshop_mood,
        "operator_mood_rules",
        lambda _, *, assume_maximum=False: ([], True),
    )
    monkeypatch.setattr(
        "arknights_mower.utils.workshop_recommendation.scope_workshop_items",
        lambda _, items, __: items,
    )
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.task = None
    solver.tasks = []
    solver.recog = MagicMock(w=1920, h=1080)
    solver.op_data = SimpleNamespace(operators={"赫拉格": SimpleNamespace(mood=24)})
    for method in (
        "tap",
        "back",
        "sleep",
        "enter_room",
        "back_to_infrastructure",
        "swipe_noinertia",
    ):
        setattr(solver, method, MagicMock())
    solver.find = MagicMock(return_value=False)
    solver.item_valid = MagicMock(return_value=True)
    solver.item_list = MagicMock(
        return_value=[("技巧概要·卷3", ((10, 10), (20, 20)), True)]
    )
    errors = MagicMock()
    monkeypatch.setattr(workshop_execution, "save_exception", errors)
    notify = MagicMock()
    monkeypatch.setattr(workshop_execution, "send_message", notify)
    update = MagicMock()
    monkeypatch.setattr(workshop_automation, "update_workshop_config", update)

    def prepare(target=2, confirmed=True):
        item = WorkShopItem(
            item_names=["技巧概要·卷3"], self_upper_limit=target, children_lower_limit=0
        )
        snapshot = workshop_automation.WorkshopSnapshot(
            [RIICPart.WorkShopSetting(operator="赫拉格", items=[item])],
            config.conf.workshop_generation,
        )
        solver.factory_scene = MagicMock(
            side_effect=[
                base.Scene.FACTORY_DASHBOARD,
                base.Scene.FACTORY_DASHBOARD,
                base.Scene.FACTORY_FORMULA,
                base.Scene.FACTORY_DASHBOARD,
                *(
                    [base.Scene.FACTORY_PRODUCT_COLLECT]
                    if confirmed
                    else [base.Scene.UNKNOWN] * 11
                ),
            ]
        )
        return snapshot

    def run(target=2, confirmed=True):
        return solver.generate_product("赫拉格", snapshot=prepare(target, confirmed))

    return SimpleNamespace(
        solver=solver,
        prepare=prepare,
        run=run,
        plan_id=plan_id,
        recommendations=recommendations,
        errors=errors,
        notify=notify,
        update=update,
    )


def upgrades(crafting):
    return [t for t in crafting.solver.tasks if t.type == TaskTypes.SKILL_UPGRADE]


@pytest.mark.parametrize("mood", [-1, 0, 1])
def test_full_card_cannot_raise_known_low_mood_but_can_supply_missing_budget(
    crafting, mood
):
    crafting.solver.op_data.operators["赫拉格"].mood = mood
    crafting.solver.op_data.dorm_mood_estimates = {"赫拉格": (24, datetime.now())}
    before = record.get_inventory_counts()

    crafting.run()

    if mood < 0:
        assert record.get_inventory_counts()["技巧概要·卷3"] == 2
        assert record.get_inventory_counts()["技巧概要·卷2"] == 24
        assert len(upgrades(crafting)) == 1
    else:
        assert record.get_inventory_counts() == before
        crafting.solver.tap.assert_not_called()
        assert upgrades(crafting) == []
    crafting.errors.assert_not_called()


def test_confirmed_output_dispatches_once_before_next_scan(crafting):
    before = datetime.now()
    crafting.run()
    tasks = upgrades(crafting)
    assert len(tasks) == 1
    assert tasks[0].plan_key == str(crafting.plan_id)
    assert tasks[0].step_level == 1
    assert before <= tasks[0].time <= datetime.now()
    assert record.get_inventory_counts()["技巧概要·卷3"] == 2
    # A later confirmed batch reuses the existing task for this idle plan.
    crafting.run(target=3)
    assert upgrades(crafting) == tasks
    assert mastery_db.get_plan_by_id(crafting.plan_id)["status"] == "idle"
    crafting.errors.assert_not_called()


def test_partial_preparation_waits_for_all_target_costs(crafting):
    crafting.run(target=1)
    assert upgrades(crafting) == []
    crafting.run(target=2)
    assert len(upgrades(crafting)) == 1


@pytest.mark.parametrize("failure", ["before", "event", "after"])
def test_mood_failure_ends_handoff_and_keeps_only_confirmed_training(
    crafting, monkeypatch, caplog, failure
):
    from arknights_mower.utils.calculated_mood import CalculatedMood

    solver = crafting.solver
    config.conf.workshop_auto_active = True
    snapshot = crafting.prepare()
    snapshot.settings.append(RIICPart.WorkShopSetting(operator="九色鹿", items=[]))
    monkeypatch.setattr(
        workshop_automation, "workshop_task_snapshot", lambda _: snapshot
    )
    monkeypatch.setattr(
        workshop_limits, "workshop_material_block_reason", lambda *a: None
    )
    monkeypatch.setattr(workshop_batch, "save_exception", crafting.errors)
    continuation = MagicMock()
    monkeypatch.setattr(workshop_batch, "try_workshop_tasks", continuation)
    model = CalculatedMood()
    solver.op_data.mood_model = model
    solver.op_data.mood_calculation_enabled = True
    solver.op_data.calculated_mood = lambda _: 24
    if failure == "event":
        model.event = MagicMock(side_effect=RuntimeError("心情更新失败"))
    persist = MagicMock(side_effect=[failure != "before", False])
    monkeypatch.setattr(workshop_execution, "save_current_state", persist)
    solver.task = SchedulerTask(task_type=TaskTypes.WORKSHOP, meta_data="赫拉格")
    solver.tasks = [solver.task]
    solver.op_data.plan = {}
    monkeypatch.setattr(record, "current_state", lambda: {"tasks": solver.tasks})
    solver.op_data.operators["赫拉格"] = SimpleNamespace(
        mood=24, current_room="", current_index=-1
    )
    solver.get_agent_from_room = MagicMock(return_value=[{"agent": "特克诺"}])
    solver.agent_arrange = MagicMock()
    solver._read_missing_workshop_moods = MagicMock(return_value=False)
    solver._next_workshop_task = MagicMock(return_value=None)
    solver.op_data.refresh_idle_dorm_search = MagicMock()
    solver._plan_dorm_recovery = MagicMock(return_value=True)

    solver.craft_material()

    confirmed = failure != "before"
    assert record.get_inventory_counts()["技巧概要·卷3"] == (2 if confirmed else 0)
    assert len(upgrades(crafting)) == int(confirmed)
    solver.back_to_infrastructure.assert_called_once_with()
    assert solver.agent_arrange.call_args_list == [
        call({"factory": ["赫拉格"]}),
        call({"factory": ["特克诺"]}, get_time=True),
    ]
    continuation.assert_not_called()
    solver._next_workshop_task.assert_not_called()
    crafting.errors.assert_not_called()
    crafting.notify.assert_not_called()
    assert not any(r.levelname == "ERROR" for r in caplog.records)


def test_disabled_mastery_keeps_confirmed_output_without_dispatch(crafting):
    config.conf.enable_mastery = False
    crafting.run()
    assert record.get_inventory_counts()["技巧概要·卷3"] == 2
    assert upgrades(crafting) == []


def test_confirmed_output_does_not_dispatch_during_existing_training(crafting):
    mastery_db.update_plan_status(crafting.plan_id, "training")
    before = mastery_db.get_plan_by_id(crafting.plan_id)
    crafting.run()
    assert record.get_inventory_counts()["技巧概要·卷3"] == 2
    assert upgrades(crafting) == []
    assert mastery_db.get_plan_by_id(crafting.plan_id) == before


def test_unconfirmed_batch_never_dispatches_or_retains_predicted_output(crafting):
    names = ["技巧概要·卷3", "技巧概要·卷2"]
    before = record.get_inventory_counts(names)
    assert crafting.run(confirmed=False) is False
    assert "技巧概要·卷3" not in record.get_inventory_counts()
    assert record.get_inventory_counts(names, for_display=True) == before
    assert upgrades(crafting) == []
    crafting.notify.assert_called_once()


@pytest.mark.parametrize(
    "failure", [MowerExit, base.DeviceRecoveryError, base.SharedADBError]
)
@pytest.mark.parametrize("during_tap", [False, True])
def test_stop_at_submission_only_invalidates_stock_after_tap(
    crafting, during_tap, failure
):
    stock = {"技巧概要·卷3": 0, "技巧概要·卷2": 30, "固源岩": 8}
    record.save_inventory_counts(stock)
    produce = (1920 * 0.88, 1080 * 0.88)
    stop = failure()

    def tap(pos, **kwargs):
        if pos == produce:
            raise stop

    crafting.solver.tap.side_effect = tap
    if not during_tap:
        crafting.solver.item_valid.side_effect = stop
    with pytest.raises(failure) as raised:
        crafting.run()

    assert raised.value is stop
    taps = [c for c in crafting.solver.tap.call_args_list if c.args[0] == produce]
    assert len(taps) == int(during_tap)
    assert record.get_inventory_counts() == ({"固源岩": 8} if during_tap else stock)
    assert record.get_inventory_counts(list(stock), for_display=True) == stock
    assert crafting.notify.call_count == int(during_tap)
    assert upgrades(crafting) == []
    crafting.errors.assert_not_called()


def test_dispatch_failure_does_not_invalidate_confirmed_batch(crafting):
    crafting.solver._dispatch_scan_start_tasks = MagicMock(
        side_effect=ValueError("queue")
    )
    crafting.run()
    crafting.solver._dispatch_scan_start_tasks.assert_called_once()
    assert record.get_inventory_counts()["技巧概要·卷3"] == 2
    crafting.notify.assert_not_called()
    crafting.errors.assert_not_called()


@pytest.mark.parametrize("error_type", [base.DeviceRecoveryError, base.SharedADBError])
def test_disconnect_after_inventory_commit_keeps_stock_and_reaches_recovery(
    crafting, error_type
):
    error = error_type("专精派发时断线")
    crafting.solver._dispatch_scan_start_tasks = MagicMock(side_effect=error)
    with pytest.raises(error_type) as raised:
        crafting.run()
    assert raised.value is error
    assert record.get_inventory_counts() == {"技巧概要·卷3": 2, "技巧概要·卷2": 24}
    crafting.notify.assert_not_called()
    crafting.errors.assert_not_called()


def test_consumed_or_unknown_stock_never_uses_cloud_fallback(crafting):
    cloud = mastery_recommendation.get_path("@app/tmp/cultivate.json")
    cloud.write_text(
        json.dumps(
            {
                "data": {
                    "items": [{"id": "3303", "count": 20}, {"id": "3302", "count": 30}]
                }
            }
        )
    )
    needed = crafting.recommendations["operators"][0]["recommendations"][0][
        "chain_needed_materials"
    ]
    needed.append({"name": "技巧概要·卷2", "count": 25})
    crafting.run()
    assert record.get_inventory_counts()["技巧概要·卷2"] == 24
    assert upgrades(crafting) == []
    record.invalidate_workshop_inventory(["技巧概要·卷2"])
    assert (
        mastery_recommendation.auto_schedule_mastery_tasks(
            inventory=record.get_inventory_counts()
        )["scheduled"]
        == []
    )
    assert (
        mastery_recommendation.auto_schedule_mastery_tasks(inventory={})["scheduled"]
        == []
    )


def test_restoring_manual_crafting_does_not_drop_ready_training(crafting):
    config.conf.workshop_auto_active = True

    def restore():
        config.conf.workshop_auto_active = False
        config.conf.workshop_generation += 1

    crafting.update.side_effect = restore
    crafting.run()
    assert len(upgrades(crafting)) == 1
    crafting.update.assert_called_once()
    assert not config.conf.workshop_auto_active


@pytest.mark.parametrize("blocked", ["prerequisite", "schedule"])
def test_confirmed_materials_retain_training_admission_checks(
    crafting, monkeypatch, blocked
):
    if blocked == "prerequisite":
        crafting.recommendations["operators"][0]["mastery_error"] = "尚未精二"
    else:
        monkeypatch.setattr(
            "arknights_mower.utils.mastery_support_data.trainee_schedule_conflict",
            lambda _: "非训练室排班占用",
        )
    crafting.run()
    assert upgrades(crafting) == []
    assert record.get_inventory_counts()["技巧概要·卷3"] == 2


def test_confirmed_product_with_failed_stock_update_reports_sync_failure(
    crafting, monkeypatch
):
    stock = {"技巧概要·卷3": 0, "技巧概要·卷2": 30, "固源岩": 8}
    record.save_inventory_counts(stock)
    update = MagicMock(side_effect=RuntimeError("模拟库存写入失败"))
    monkeypatch.setattr(workshop_execution, "apply_workshop_inventory", update)
    assert crafting.run() is False
    update.assert_called_once()
    assert record.get_inventory_counts() == {"固源岩": 8}
    assert record.get_inventory_counts(list(stock), for_display=True) == stock
    crafting.notify.assert_called_once()
    assert crafting.notify.call_args.kwargs["subject"] == "加工库存同步失败"
    assert "未能确认" not in crafting.notify.call_args.args[0]
    assert upgrades(crafting) == []
    assert (
        sum(
            c.args[0] == (1920 * 0.88, 1080 * 0.88)
            for c in crafting.solver.tap.call_args_list
        )
        == 1
    )
