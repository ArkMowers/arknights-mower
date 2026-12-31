"""Local operation scheduling consumes confirmed inventory without cloud refresh."""

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from arknights_mower.solvers import base_schedule, local_operation_execution
from arknights_mower.solvers.base_scheduler import local_operation as local_scheduler
from arknights_mower.solvers.base_scheduler import stage_planning
from arknights_mower.solvers.cultivate_depot import cultivate
from arknights_mower.solvers.local_operation import FOLLOWUP_TASK_META
from arknights_mower.utils import maa_stage_inventory


@pytest.fixture
def scheduler(monkeypatch):
    solver = object.__new__(base_schedule.BaseSchedulerSolver)
    solver.device = MagicMock()
    solver.recog = MagicMock()
    solver.tasks = [
        SimpleNamespace(time=datetime.now() + timedelta(hours=2), meta_data="")
    ]
    solver.local_operation_followup_time = None
    solver.last_execution = {"maa": None}
    solver.back_to_index = MagicMock()
    solver.maybe_switch_expired_activity_plan = MagicMock()
    solver.check_current_focus = MagicMock()
    monkeypatch.setattr(stage_planning, "get_server_weekday", lambda: 0)
    monkeypatch.setattr(local_operation_execution, "get_server_weekday", lambda: 0)
    monkeypatch.setattr(local_operation_execution, "scheduling", MagicMock())
    monkeypatch.setattr(local_operation_execution, "send_message", MagicMock())
    monkeypatch.setattr(local_operation_execution, "save_exception", MagicMock())
    return solver


@pytest.mark.parametrize(
    ("stop_reason", "should_break"),
    [("stopped_by_inventory", False), ("inventory_unconfirmed", True)],
)
def test_inventory_result_never_renavigates_same_stage(
    scheduler, monkeypatch, stop_reason, should_break
):
    navigation = MagicMock()
    operation = MagicMock()
    operation.return_value.run.return_value = {
        "simulated_current_ap": 96,
        "executed_runs": 4,
        "remaining_runs": 6,
        "sanity_drain": False,
        "stopped_by_deadline": False,
        stop_reason: True,
    }
    monkeypatch.setattr(local_scheduler, "NavigationSolver", navigation)
    monkeypatch.setattr(local_scheduler, "OperationSolver", operation)

    result = scheduler.run_local_operation_stage(
        "1-7", datetime.now() + timedelta(hours=1), 120, 6, 10, "threshold", 100
    )

    assert result["simulated_current_ap"] == 96
    assert result["executed_any"] is True
    assert result["should_break"] is should_break
    assert result.get("inventory_unconfirmed", False) is should_break
    navigation.return_value.run.assert_called_once_with("1-7")
    operation.return_value.run.assert_called_once()


@pytest.mark.parametrize(
    ("fallback", "fallback_cost", "unconfirmed"),
    [(False, 6, False), (True, 6, False), (True, None, False), (True, 6, True)],
)
def test_local_plan_reselects_after_drops_and_continues_daily_tasks(
    scheduler, monkeypatch, fallback, fallback_cost, unconfirmed
):
    inventory = {"30012": 9}
    # Both stages drop the same item: completing one also caps the other.
    planned = ["1-7", "S2-1"] + (["CE-6"] if fallback else [])
    conf = SimpleNamespace(
        maa_gap=4,
        maa_stage_inventory_enable=True,
        maa_stage_limit_rules=[
            {"stage": stage, "items": [{"item_id": "30012", "limit": 10}]}
            for stage in ("1-7", "S2-1")
        ],
        maa_stage_ratio_rules=[],
        maa_weekly_plan=[SimpleNamespace(stage=planned, sanity_threshold=100)],
    )
    monkeypatch.setattr(base_schedule.config, "conf", conf)
    monkeypatch.setattr(
        maa_stage_inventory, "load_inventory_snapshot", lambda: (inventory, None)
    )
    player = MagicMock()
    player.return_value.get_first_available_snapshot.return_value = SimpleNamespace(
        current_ap=120
    )
    monkeypatch.setattr(local_operation_execution, "PlayerInfoClient", player)
    refresh = MagicMock()
    monkeypatch.setattr(cultivate, "start", refresh)
    mission = MagicMock()
    monkeypatch.setattr(local_operation_execution, "MissionSolver", mission)
    scheduler.mower_stage_ap_cost = MagicMock(
        side_effect=lambda stage: fallback_cost if stage == "CE-6" else 6
    )
    scheduler.upsert_local_operation_followup = MagicMock()
    scheduler.clear_local_operation_followups = MagicMock()

    def run_stage(**kwargs):
        inventory["30012"] = 10
        return {
            "simulated_current_ap": kwargs["simulated_current_ap"]
            - (kwargs["ap_cost"] or 0),
            "executed_any": not unconfirmed,
            "should_break": unconfirmed or kwargs["stage"] == "CE-6",
            "inventory_unconfirmed": unconfirmed,
        }

    scheduler.run_local_operation_stage = MagicMock(side_effect=run_stage)
    scheduler.mower_plan_solver()

    assert [
        call.kwargs["stage"]
        for call in scheduler.run_local_operation_stage.call_args_list
    ] == (["1-7", "CE-6"] if fallback and not unconfirmed else ["1-7"])
    mission.return_value.run.assert_called_once()
    player.return_value.get_first_available_snapshot.assert_called_once()
    refresh.assert_not_called()
    scheduler.device.exit.assert_not_called()
    assert scheduler.last_execution["maa"] is not None
    if not fallback or fallback_cost is None or unconfirmed:
        scheduler.upsert_local_operation_followup.assert_not_called()
        scheduler.clear_local_operation_followups.assert_called_once()
    if fallback_cost is None:
        fallback_call = scheduler.run_local_operation_stage.call_args.kwargs
        assert fallback_call["mode"] == "fallback"
        assert fallback_call["threshold"] is None
        assert fallback_call["target_total_runs"] is None


def test_local_reselection_excludes_attempted_stage_before_ratio_choice(
    scheduler, monkeypatch
):
    conf = SimpleNamespace(
        maa_stage_inventory_enable=True,
        maa_stage_limit_rules=[],
        maa_stage_ratio_rules=[
            {
                "members": [
                    {"stage": "1-7", "item_id": "30012", "ratio": 1},
                    {"stage": "CE-6", "item_id": "4001", "ratio": 1},
                ]
            }
        ],
        maa_weekly_plan=[SimpleNamespace(stage=["1-7", "CE-6"])],
    )
    monkeypatch.setattr(base_schedule.config, "conf", conf)
    monkeypatch.setattr(
        maa_stage_inventory,
        "load_inventory_snapshot",
        lambda: ({"30012": 0, "4001": 5}, None),
    )
    assert scheduler.mower_stage_plan().stages == ["1-7"]
    assert scheduler.mower_stage_plan(excluded_stages={"1-7"}).stages == ["CE-6"]


def test_empty_plan_clears_old_followup_and_continues_daily_tasks(
    scheduler, monkeypatch
):
    followup = SimpleNamespace(
        time=datetime.now() + timedelta(minutes=1),
        meta_data=FOLLOWUP_TASK_META,
    )
    scheduler.tasks.append(followup)
    scheduler.local_operation_followup_time = followup.time
    scheduler.mower_stage_plan = MagicMock(return_value=base_schedule.StagePlan([]))
    monkeypatch.setattr(base_schedule.config, "conf", SimpleNamespace(maa_gap=4))
    player = MagicMock()
    monkeypatch.setattr(local_operation_execution, "PlayerInfoClient", player)
    mission = MagicMock()
    monkeypatch.setattr(local_operation_execution, "MissionSolver", mission)

    scheduler.mower_plan_solver()

    assert followup not in scheduler.tasks
    assert scheduler.local_operation_followup_time is None
    player.assert_not_called()
    mission.return_value.run.assert_called_once()
    scheduler.device.exit.assert_not_called()


def test_initially_capped_plan_runs_in_order_without_batch_limits(
    scheduler, monkeypatch
):
    stages = ["DS-8", "DS-7", "DS-6"]
    conf = SimpleNamespace(
        maa_gap=4,
        maa_stage_inventory_enable=True,
        maa_stage_limit_rules=[
            {"stage": stage, "items": [{"item_id": item, "limit": limit}]}
            for stage, item, limit in zip(
                stages, ("31093", "31013", "30053"), (250, 250, 200)
            )
        ],
        maa_stage_ratio_rules=[],
        maa_weekly_plan=[SimpleNamespace(stage=stages.copy(), sanity_threshold=0)],
    )
    monkeypatch.setattr(base_schedule.config, "conf", conf)
    stock = {"31093": 251, "31013": 259, "30053": 207}
    load = MagicMock(return_value=(stock, None))
    monkeypatch.setattr(maa_stage_inventory, "load_inventory_snapshot", load)
    player = MagicMock()
    player.return_value.get_first_available_snapshot.return_value = None
    monkeypatch.setattr(local_operation_execution, "PlayerInfoClient", player)
    monkeypatch.setattr(local_operation_execution, "MissionSolver", MagicMock())
    scheduler.mower_stage_ap_cost = MagicMock(return_value=21)
    scheduler.run_local_operation_stage = MagicMock(
        return_value={
            "simulated_current_ap": None,
            "executed_any": True,
            "should_break": False,
        }
    )
    scheduler.mower_plan_solver()
    assert [
        (call.kwargs["stage"], call.kwargs["inventory_limit_rules"])
        for call in scheduler.run_local_operation_stage.call_args_list
    ] == [(stage, []) for stage in stages]
    assert conf.maa_stage_inventory_enable
    assert conf.maa_weekly_plan[0].stage == stages
    load.assert_called_once_with()

    stock["31013"] = 249
    next_plan = scheduler.mower_stage_plan()
    assert next_plan.stages == ["DS-7"]
    assert not next_plan.limit_fallback


@pytest.mark.parametrize(
    "updated, expected",
    [
        ([], [("1-7", [])]),
        (["CE-6", "AP-5"], [("1-7", []), ("CE-6", [])]),
        (["AP-5", "LS-6"], [("1-7", []), ("LS-6", None)]),
    ],
)
def test_fallback_rechecks_edited_plan_before_navigation(
    scheduler, monkeypatch, updated, expected
):
    day = SimpleNamespace(stage=["1-7", "CE-6"], sanity_threshold=0)
    conf = SimpleNamespace(
        maa_gap=4,
        maa_weekly_plan=[day],
        maa_stage_inventory_enable=True,
        maa_stage_limit_rules=[
            {"stage": stage, "items": [{"item_id": item, "limit": 5}]}
            for stage, item in [("1-7", "30012"), ("CE-6", "4001"), ("AP-5", "4006")]
        ],
        maa_stage_ratio_rules=[],
    )
    monkeypatch.setattr(base_schedule.config, "conf", conf)
    monkeypatch.setattr(
        maa_stage_inventory,
        "load_inventory_snapshot",
        lambda: ({"30012": 6, "4001": 6, "4006": 6}, None),
    )
    player = MagicMock()
    player.return_value.get_first_available_snapshot.return_value = None
    monkeypatch.setattr(local_operation_execution, "PlayerInfoClient", player)
    monkeypatch.setattr(local_operation_execution, "MissionSolver", MagicMock())
    scheduler.mower_stage_ap_cost = MagicMock(return_value=6)

    def run_stage(**kwargs):
        day.stage = updated
        return {
            "simulated_current_ap": None,
            "executed_any": True,
            "should_break": False,
        }

    scheduler.run_local_operation_stage = MagicMock(side_effect=run_stage)
    scheduler.mower_plan_solver()

    assert [
        (call.kwargs["stage"], call.kwargs["inventory_limit_rules"])
        for call in scheduler.run_local_operation_stage.call_args_list
    ] == expected


@pytest.mark.parametrize("change", ["expiry", "weekday"])
def test_fallback_respects_limits_after_plan_or_weekday_change(
    scheduler, monkeypatch, tmp_path, change
):
    from arknights_mower.utils.config import weekly_plan_loader

    manager = object.__new__(weekly_plan_loader.WeeklyPlanManager)
    monkeypatch.setattr(manager, "WEEKLY_PLANS_FILE", tmp_path / "plans.yml")
    monkeypatch.setattr(weekly_plan_loader, "get_weekly_plan_manager", lambda: manager)
    state = {"active_weekly_plan": "活动"}
    monkeypatch.setattr(manager, "_read_state", state.copy)
    monkeypatch.setattr(manager, "_write_state", state.update)
    now = 100
    monkeypatch.setattr(manager, "_current_server_timestamp", lambda: now)
    conf = base_schedule.config.conf.model_copy(deep=True)
    monkeypatch.setattr(base_schedule.config, "conf", conf)
    rules = {
        "enabled": True,
        "limit_rules": [
            {"stage": stage, "items": [{"item_id": item, "limit": 5}]}
            for stage, item in [("1-7", "30012"), ("CE-6", "4001")]
        ],
        "ratio_rules": [],
    }
    manager._write_weekly_plans(
        {
            "plans": {
                "活动": [
                    {"weekday": "周一", "stage": ["1-7", "CE-6"]},
                    {"weekday": "周二", "stage": ["CE-6", "LS-6"]},
                ],
                "常规": [{"weekday": "周一", "stage": ["CE-6", "LS-6"]}],
            },
            "inventory_configs": {"活动": rules, "常规": rules},
            "activity_fallbacks": {"活动": "常规"},
            "activity_fallback_switch_times": {"活动": 200},
        }
    )
    assert manager.sync_active_plan_to_config()
    monkeypatch.delattr(scheduler, "maybe_switch_expired_activity_plan")
    monkeypatch.setattr(
        maa_stage_inventory,
        "load_inventory_snapshot",
        lambda: ({"30012": 6, "4001": 6}, None),
    )
    initial = scheduler.mower_stage_plan()
    assert initial.limit_fallback
    if change == "expiry":
        now = 201
    else:
        monkeypatch.setattr(stage_planning, "get_server_weekday", lambda: 1)
    remaining = scheduler.mower_stage_plan(
        excluded_stages={"1-7"}, initial_plan=initial
    )
    assert state["active_weekly_plan"] == ("常规" if change == "expiry" else "活动")
    assert remaining.stages == ["LS-6"]
    assert not remaining.limit_fallback
