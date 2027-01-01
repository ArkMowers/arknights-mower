import threading
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import arknights_mower.solvers.base_schedule as base_schedule
from arknights_mower.solvers import local_operation_execution
from arknights_mower.solvers.base_scheduler import clue_flow, maa_execution, maa_session
from arknights_mower.utils.config.conf import Conf
from arknights_mower.utils.recognize import Recognizer, Scene
from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes


@pytest.fixture
def scheduler(monkeypatch):
    instance = object.__new__(base_schedule.BaseSchedulerSolver)
    instance.device = MagicMock()
    instance.recog = Recognizer(instance.device)
    instance.MAA = MagicMock()
    instance.MAA.get_version.return_value = "v6.17.3"
    instance.MAA.append_task.return_value = 1
    instance.MAA.running.return_value = False
    instance.last_execution = {"maa": None, "recruit": None, "todo": None}
    instance.credit_fight = None
    instance.stages = []
    instance.tasks = [
        SchedulerTask(
            time=datetime.now() + timedelta(hours=1),
            task_plan={},
            task_type=TaskTypes.NOT_SPECIFIC,
        )
    ]
    instance.back_to_index = MagicMock()
    instance.initialize_maa = MagicMock()
    instance.rest_until_next_task = MagicMock()
    send = MagicMock()
    for module in (
        base_schedule,
        maa_execution,
        maa_session,
        local_operation_execution,
    ):
        monkeypatch.setattr(module, "send_message", send)
    monkeypatch.setattr(base_schedule.config, "stop_maa", threading.Event())
    monkeypatch.setattr(base_schedule.config, "stop_mower", threading.Event())
    return instance


def test_has_maa_tasks_true_when_maa_stage_plan_enabled(scheduler, monkeypatch):
    monkeypatch.setattr(
        base_schedule.config,
        "conf",
        Conf(stage_plan_enable=True, stage_plan_runner="maa", maa_mall_enable=False),
    )
    assert scheduler.has_maa_tasks() is True


def test_has_maa_tasks_true_when_mall_enabled(scheduler, monkeypatch):
    monkeypatch.setattr(
        base_schedule.config,
        "conf",
        Conf(stage_plan_enable=False, stage_plan_runner="maa", maa_mall_enable=True),
    )
    assert scheduler.has_maa_tasks() is True


def test_has_maa_tasks_false_when_all_maa_tasks_disabled(scheduler, monkeypatch):
    monkeypatch.setattr(
        base_schedule.config,
        "conf",
        Conf(
            maa_credit_fight=False,
            stage_plan_enable=False,
            stage_plan_runner="mower",
            maa_mall_enable=False,
            visit_friend_enable=False,
            maa_mail=False,
            maa_recruit=False,
            maa_orundum=False,
            maa_mining=False,
            maa_specialaccess=False,
        ),
    )
    assert scheduler.has_maa_tasks() is False


def test_maa_plan_solver_omits_fight_when_stage_plan_disabled(scheduler, monkeypatch):
    monkeypatch.setattr(
        base_schedule.config,
        "conf",
        Conf(
            stage_plan_enable=False,
            stage_plan_runner="maa",
            maa_mall_enable=True,
            visit_friend_enable=False,
        ),
    )
    order = MagicMock()
    order.attach_mock(scheduler.MAA.append_task, "append")
    scheduler.append_maa_task = MagicMock(side_effect=lambda task: order.append(task))

    scheduler.maa_plan_solver()

    assert "Fight" not in [c.args[0] for c in order.append.mock_calls]
    assert "Mall" in [c.args[0] for c in order.append.mock_calls]


def test_maa_plan_solver_omits_fight_when_runner_is_mower(scheduler, monkeypatch):
    monkeypatch.setattr(
        base_schedule.config,
        "conf",
        Conf(
            stage_plan_enable=True,
            stage_plan_runner="mower",
            maa_mall_enable=True,
            visit_friend_enable=False,
        ),
    )
    order = MagicMock()
    order.attach_mock(scheduler.MAA.append_task, "append")
    scheduler.append_maa_task = MagicMock(side_effect=lambda task: order.append(task))

    scheduler.maa_plan_solver()

    assert "Fight" not in [c.args[0] for c in order.append.mock_calls]


def test_maa_plan_solver_includes_fight_when_runner_is_maa(scheduler, monkeypatch):
    monkeypatch.setattr(
        base_schedule.config,
        "conf",
        Conf(stage_plan_enable=True, stage_plan_runner="maa", maa_mall_enable=True),
    )
    order = MagicMock()
    order.attach_mock(scheduler.MAA.append_task, "append")
    scheduler.append_maa_task = MagicMock(side_effect=lambda task: order.append(task))

    scheduler.maa_plan_solver()

    assert "Fight" in [c.args[0] for c in order.append.mock_calls]


def test_maa_plan_solver_skips_when_has_maa_tasks_is_false(scheduler, monkeypatch):
    monkeypatch.setattr(
        base_schedule.config,
        "conf",
        Conf(
            maa_credit_fight=False,
            stage_plan_enable=False,
            stage_plan_runner="mower",
            maa_mall_enable=False,
            visit_friend_enable=False,
            maa_mail=False,
            maa_recruit=False,
            maa_orundum=False,
            maa_mining=False,
            maa_specialaccess=False,
        ),
    )
    scheduler.maa_plan_solver()
    scheduler.initialize_maa.assert_not_called()


def test_has_maa_tasks_false_when_mall_mode_is_mower_and_others_disabled(
    scheduler, monkeypatch
):
    monkeypatch.setattr(
        base_schedule.config,
        "conf",
        Conf(
            maa_credit_fight=False,
            stage_plan_enable=False,
            stage_plan_runner="mower",
            maa_mall_enable=True,
            maa_mall_mode="mower",
            visit_friend_enable=False,
            maa_mail=False,
            maa_recruit=False,
            maa_orundum=False,
            maa_mining=False,
            maa_specialaccess=False,
        ),
    )
    assert scheduler.has_maa_tasks() is False


def test_legacy_maa_visit_choice_does_not_admit_maa_tasks(scheduler, monkeypatch):
    monkeypatch.setattr(
        base_schedule.config,
        "conf",
        Conf(
            maa_credit_fight=False,
            stage_plan_enable=False,
            stage_plan_runner="mower",
            maa_mall_enable=False,
            visit_friend_enable=True,
            visit_friend_mode="maa",
            maa_mail=False,
            maa_recruit=False,
            maa_orundum=False,
            maa_mining=False,
            maa_specialaccess=False,
        ),
    )
    assert scheduler.has_maa_tasks() is False


@pytest.mark.parametrize("credit_fight_enabled", [False, True])
def test_maa_plan_solver_controls_mall_independently_of_mower_modes(
    scheduler, monkeypatch, credit_fight_enabled
):
    monkeypatch.setattr(
        base_schedule.config,
        "conf",
        Conf(
            maa_credit_fight=credit_fight_enabled,
            stage_plan_enable=True,
            stage_plan_runner="maa",
            maa_mall_enable=True,
            maa_mall_mode="mower",
            visit_friend_mode="mower",
        ),
    )
    order = MagicMock()
    order.attach_mock(scheduler.MAA.append_task, "append")
    scheduler.append_maa_task = MagicMock(side_effect=lambda task: order.append(task))

    scheduler.maa_plan_solver()

    assert "Fight" in [c.args[0] for c in order.append.mock_calls]
    assert (
        "Mall" in [c.args[0] for c in order.append.mock_calls]
    ) is credit_fight_enabled


def test_maa_plan_solver_includes_mall_for_visit_friends_when_mall_mode_is_mower(
    scheduler, monkeypatch
):
    monkeypatch.setattr(
        base_schedule.config,
        "conf",
        Conf(
            stage_plan_enable=True,
            stage_plan_runner="maa",
            maa_mall_enable=True,
            maa_mall_mode="mower",
            visit_friend_enable=True,
            visit_friend_mode="maa",
        ),
    )
    order = MagicMock()
    order.attach_mock(scheduler.MAA.append_task, "append")
    scheduler.append_maa_task = MagicMock(side_effect=lambda task: order.append(task))

    scheduler.maa_plan_solver()

    assert "Fight" in [c.args[0] for c in order.append.mock_calls]
    assert "Mall" in [c.args[0] for c in order.append.mock_calls]


def test_append_maa_task_mall_shopping_flag(scheduler, monkeypatch):
    monkeypatch.setattr(
        base_schedule.config,
        "conf",
        Conf(
            maa_mall_enable=True,
            maa_mall_mode="mower",
            visit_friend_enable=False,
        ),
    )
    scheduler.append_maa_task("Mall")
    assert scheduler.MAA.append_task.call_args[0][0] == "Mall"
    assert scheduler.MAA.append_task.call_args[0][1]["shopping"] is False

    monkeypatch.setattr(
        base_schedule.config,
        "conf",
        Conf(
            maa_mall_enable=True,
            maa_mall_mode="maa",
            visit_friend_enable=False,
        ),
    )
    scheduler.append_maa_task("Mall")
    assert scheduler.MAA.append_task.call_args[0][1]["shopping"] is False


@pytest.mark.parametrize("legacy_conf", [False, True])
@pytest.mark.parametrize("native_services_enabled", [False, True])
@pytest.mark.parametrize("credit_fight_enabled", [False, True])
def test_credit_fight_admission_is_independent_of_native_credit_services(
    scheduler, monkeypatch, legacy_conf, native_services_enabled, credit_fight_enabled
):
    conf = Conf(
        stage_plan_enable=False,
        maa_credit_fight=credit_fight_enabled,
        maa_mall_enable=native_services_enabled,
        maa_mall_mode="mower",
        visit_friend_enable=native_services_enabled,
        visit_friend_mode="mower",
        maa_mail=False,
        maa_recruit=False,
        maa_orundum=False,
        maa_mining=False,
        maa_specialaccess=False,
    )
    if legacy_conf:
        conf = SimpleNamespace(
            **dict(conf), RG=False, SSS=False, RCL=False, RA=False, SF=False
        )
    monkeypatch.setattr(base_schedule.config, "conf", conf)
    scheduler.maa_stop = MagicMock()
    scheduler._idle_sleep = MagicMock(side_effect=AssertionError("unexpected failure"))
    maa = scheduler.MAA

    assert scheduler.has_maa_daily_tasks() is credit_fight_enabled
    assert scheduler.has_maa_tasks() is credit_fight_enabled
    scheduler.maa_plan_solver()

    if credit_fight_enabled:
        scheduler.initialize_maa.assert_called_once()
        assert [call.args[0] for call in maa.append_task.call_args_list] == [
            "StartUp",
            "Mall",
            "Award",
        ]
        params = maa.append_task.call_args_list[1].args[1]
        assert params["credit_fight"] is True
        assert params["shopping"] is False
        assert params["visit_friends"] is False
        maa.start.assert_called_once()
        assert scheduler.last_execution["maa"] is not None
    else:
        scheduler.initialize_maa.assert_not_called()
        maa.append_task.assert_not_called()
        maa.start.assert_not_called()
        assert scheduler.last_execution["maa"] is None


@pytest.mark.parametrize(
    "credit_fight_enabled, completed_day, stages, expected",
    [
        (True, None, [], True),
        (False, None, [], False),
        (True, 0, [], False),
        (True, None, [""], False),
    ],
)
def test_mall_credit_fight_keeps_existing_execution_guards(
    scheduler, monkeypatch, credit_fight_enabled, completed_day, stages, expected
):
    monkeypatch.setattr(
        base_schedule.config, "conf", Conf(maa_credit_fight=credit_fight_enabled)
    )
    scheduler.credit_fight = completed_day
    scheduler.stages = stages

    scheduler.append_maa_task("Mall")

    assert scheduler.MAA.append_task.call_args.args[1]["credit_fight"] is expected


def test_run_clue_shop_conditional_execution(scheduler, monkeypatch):
    mock_shop = MagicMock()
    monkeypatch.setattr(clue_flow, "CreditShop", mock_shop)
    scheduler.scene_graph_navigation = MagicMock()

    # 1. enabled + mower -> runs CreditShop
    monkeypatch.setattr(
        base_schedule.config,
        "conf",
        Conf(maa_mall_enable=True, maa_mall_mode="mower", visit_friend_enable=False),
    )
    scheduler._run_clue_shop()
    assert mock_shop.call_count == 1
    scheduler.scene_graph_navigation.assert_called_once_with(Scene.INFRA_MAIN)

    # 2. Legacy MAA choice migrates to native shopping.
    mock_shop.reset_mock()
    scheduler.scene_graph_navigation.reset_mock()
    monkeypatch.setattr(
        base_schedule.config,
        "conf",
        Conf(maa_mall_enable=True, maa_mall_mode="maa", visit_friend_enable=False),
    )
    scheduler._run_clue_shop()
    assert mock_shop.call_count == 1
    scheduler.scene_graph_navigation.assert_called_once_with(Scene.INFRA_MAIN)

    # 3. disabled + mower -> does NOT run CreditShop
    mock_shop.reset_mock()
    scheduler.scene_graph_navigation.reset_mock()
    monkeypatch.setattr(
        base_schedule.config,
        "conf",
        Conf(maa_mall_enable=False, maa_mall_mode="mower"),
    )
    scheduler._run_clue_shop()
    mock_shop.assert_not_called()
    scheduler.scene_graph_navigation.assert_not_called()


def test_conf_helper_properties():
    c1 = Conf(stage_plan_enable=True, stage_plan_runner="maa")
    assert c1.should_run_maa_stage_plan is True
    assert c1.should_run_mower_stage_plan is False

    c2 = Conf(stage_plan_enable=True, stage_plan_runner="mower")
    assert c2.should_run_maa_stage_plan is False
    assert c2.should_run_mower_stage_plan is True

    c3 = Conf(stage_plan_enable=False, stage_plan_runner="maa")
    assert c3.should_run_maa_stage_plan is False
    assert c3.should_run_mower_stage_plan is False

    c4 = Conf(maa_mall_enable=True, maa_mall_mode="maa")
    assert c4.should_run_maa_mall is False
    assert c4.should_run_mower_mall is True

    c5 = Conf(maa_mall_enable=True, maa_mall_mode="mower")
    assert c5.should_run_maa_mall is False
    assert c5.should_run_mower_mall is True

    c6 = Conf(maa_mall_enable=False, maa_mall_mode="maa")
    assert c6.should_run_maa_mall is False
    assert c6.should_run_mower_mall is False

    c7 = Conf(
        maa_credit_fight=False,
        maa_mall_enable=False,
        visit_friend_enable=True,
        visit_friend_mode="maa",
    )
    assert c7.should_run_maa_visit_friend is False
    assert c7.should_run_maa_mall_task is False

    c8 = Conf(
        maa_credit_fight=False,
        maa_mall_enable=False,
        visit_friend_enable=True,
        visit_friend_mode="mower",
    )
    assert c8.should_run_maa_visit_friend is False
    assert c8.should_run_maa_mall_task is False


def test_maa_plan_solver_skips_when_next_task_within_5_minutes(scheduler, monkeypatch):
    scheduler.tasks = [
        SimpleNamespace(time=datetime.now() + timedelta(seconds=120), plan={})
    ]
    monkeypatch.setattr(scheduler, "has_maa_daily_tasks", lambda: True)
    scheduler.initialize_maa = MagicMock()
    scheduler.maa_plan_solver()
    scheduler.initialize_maa.assert_not_called()


def test_mower_plan_solver_does_not_rest_until_next_task(scheduler, monkeypatch):
    scheduler.local_operation_followup_time = None
    scheduler.maybe_switch_expired_activity_plan = MagicMock(return_value=None)
    scheduler.tasks[0].time = datetime.now() + timedelta(minutes=10)
    monkeypatch.setattr(
        scheduler,
        "run_local_operation_stage",
        MagicMock(
            return_value={
                "simulated_current_ap": 100,
                "executed_any": False,
                "should_break": True,
            }
        ),
    )
    player = MagicMock()
    player.return_value.get_first_available_snapshot.return_value = None
    monkeypatch.setattr(local_operation_execution, "PlayerInfoClient", player)
    monkeypatch.setattr(local_operation_execution, "MissionSolver", MagicMock())
    monkeypatch.setattr(local_operation_execution, "scheduling", MagicMock())
    monkeypatch.setattr(local_operation_execution, "save_exception", MagicMock())
    scheduler.rest_until_next_task = MagicMock()
    conf = Conf(stage_plan_enable=True, stage_plan_runner="mower", maa_gap=4)
    for day in conf.maa_weekly_plan:
        day.stage = ["1-7"]
    monkeypatch.setattr(base_schedule.config, "conf", conf)
    scheduler.mower_plan_solver()
    scheduler.run_local_operation_stage.assert_called_once()
    local_operation_execution.save_exception.assert_not_called()
    scheduler.rest_until_next_task.assert_not_called()


@pytest.mark.parametrize("phase", ["staffing", "recovering", "returning"])
def test_rescue_keeps_configured_maa_daily_tasks(scheduler, monkeypatch, phase):
    monkeypatch.setattr(
        base_schedule.config,
        "conf",
        Conf(stage_plan_enable=True, stage_plan_runner="maa", maa_mall_enable=True),
    )
    scheduler.emergency_state = {"phase": phase}
    scheduler.append_maa_task = MagicMock()
    assert scheduler.has_maa_tasks()
    maa = scheduler.MAA
    scheduler.maa_plan_solver()
    assert [call.args[0] for call in scheduler.append_maa_task.call_args_list] == [
        "StartUp",
        "Fight",
        "Mall",
        "Award",
    ]
    maa.start.assert_called_once()


def test_rescue_daily_yields_to_near_base_task(scheduler, monkeypatch):
    monkeypatch.setattr(base_schedule.config, "conf", Conf())
    scheduler.emergency_state = {"phase": "recovering"}
    scheduler.tasks[0].time = datetime.now() + timedelta(minutes=2)
    scheduler.maa_plan_solver()
    scheduler.initialize_maa.assert_not_called()


@pytest.mark.parametrize("manual", [False, True])
def test_maa_checks_rerun_before_initializing_or_appending_fight(
    scheduler, monkeypatch, manual
):
    from arknights_mower.solvers import event_rerun

    conf = Conf(stage_plan_runner="maa", event_rerun={"enabled": True})
    monkeypatch.setattr(base_schedule.config, "conf", conf)
    scheduler.task = SimpleNamespace(type=TaskTypes.STAGE_PLAN)
    scheduler._maa_refresh_deadline = lambda: None
    order = []

    def rerun(owner, deadline):
        assert owner is scheduler
        assert deadline() > datetime.now()
        order.append("rerun")
        return True

    monkeypatch.setattr(event_rerun, "run_event_rerun", rerun)
    scheduler.initialize_maa = lambda: order.append("initialize")
    scheduler.append_maa_task = lambda task: order.append(task)
    scheduler.maa_plan_solver(["Fight", "Award"] if manual else "All", manual=manual)
    assert order[:2] == ["rerun", "initialize"]
    assert "Fight" in order[2:]
