"""自动日常在每项工作交接时检查暂停和基建剩余时间。"""

from datetime import datetime, timedelta, timezone
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask

from arknights_mower import __main__ as main
from arknights_mower.solvers import base_schedule, daily_tasks, trust_rotation
from arknights_mower.tests.event_sign_in_dispatch_tests import main_runtime
from arknights_mower.utils import config, news_checker, scheduler_task
from arknights_mower.utils.config.conf import Conf
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes
from arknights_mower.views import task as route


@pytest.fixture
def daily(monkeypatch, offline_maintenance):
    class Clock(datetime):
        current = datetime(2026, 10, 22, 12)

        @classmethod
        def now(cls, tz=None):
            return cls.current if tz is None else cls.current.astimezone(tz)

    for module in (main, scheduler_task, news_checker):
        monkeypatch.setattr(module, "datetime", Clock)
    monkeypatch.setattr(main, "get_server_time", Clock.now)
    for flag in ("stop_mower", "wake_scheduler", "maintenance_recheck"):
        monkeypatch.setattr(config, flag, Event())
    monkeypatch.setattr(config, "conf", Conf(check_mail_enable=True))
    today = Clock.now().date()
    state = SimpleNamespace(daily_event_sign_in=today, daily_event_sign_in_attempt=None)
    worker = main_runtime(monkeypatch, state)
    worker.daily_visit_friend = worker.daily_report = today
    worker.event_sign_in_plan_solver = Mock()
    worker.find_next_task = base_schedule.BaseSchedulerSolver.find_next_task.__get__(
        worker
    )
    worker.run.side_effect = MowerExit
    worker.rest_until_next_task.side_effect = MowerExit
    worker.tasks = [SchedulerTask(Clock.now() + timedelta(minutes=20))]
    return worker, Clock


def test_quick_pause_during_mail_waits_before_recruitment(daily, monkeypatch):
    worker, clock = daily
    app = Flask(__name__)
    app.token = "test-token"
    app.register_blueprint(route.task_bp)
    monkeypatch.setattr(route, "mower_thread", Mock(is_alive=lambda: True))
    monkeypatch.setattr(main, "_manual_pause", None)
    later = worker.tasks[0]
    actions = []

    def collect_mail():
        task = {
            "time": clock.now(timezone.utc).isoformat(timespec="milliseconds"),
            "task_type": "计划暂停",
            "duration_minutes": 10,
            "maintenance_mode": "pause",
            "quick_pause": True,
            "plan": {},
            "meta_data": "",
        }
        response = app.test_client().post(
            "/task", json={"task": task}, headers={"token": app.token}
        )
        assert response.text == "添加任务成功！"
        assert config.maintenance_recheck.is_set()
        actions.append("mail")
        return True

    def wait(seconds, *, allow_wakeup, cancelled):
        assert seconds == 600 and not allow_wakeup
        assert worker.daily_mail == clock.now().date()
        actions.append("pause")
        assert main.cancel_manual_pause(main.get_manual_pause()["id"])
        assert cancelled()

    worker.mail_plan_solver.side_effect = collect_mail
    worker._idle_sleep.side_effect = wait
    worker.recruit_plan_solver = (
        base_schedule.BaseSchedulerSolver.recruit_plan_solver.__get__(worker)
    )
    worker.last_execution = {"recruit": None}
    recruit = Mock()
    recruit.return_value.run.side_effect = lambda: actions.append("recruit")
    monkeypatch.setattr(base_schedule, "RecruitSolver", recruit)
    main.simulate(None)

    assert actions == ["mail", "pause", "recruit"]
    assert len(worker.tasks) == 1 and worker.tasks[0] is later
    worker.mail_plan_solver.assert_called_once()
    worker.run.assert_not_called()


@pytest.mark.parametrize("remaining", [71, 540, 541])
def test_trust_rotation_spends_the_run_order_window(daily, remaining):
    worker, clock = daily
    order = SchedulerTask(
        clock.now() + timedelta(seconds=550),
        {"room_1_1": ["Current", "Current", "但书"]},
        TaskTypes.RUN_ORDER,
        "room_1_1",
    )
    worker.tasks = [order]
    original_time = order.time
    worker.daily_visit_friend -= timedelta(days=1)
    config.conf.trust_rotation_enable = True
    config.conf.event_sign_in_enable = True
    worker.has_maa_tasks.return_value = True

    def rotate(device, recog, deadline):
        assert deadline == original_time
        clock.current += timedelta(seconds=550 - remaining)

    trust_rotation.run_trust_rotation.side_effect = rotate
    main.simulate(None)

    admitted = int(remaining > 540)
    assert worker.visit_friend_plan_solver.call_count == admitted
    assert worker.mail_plan_solver.call_count == admitted
    assert worker.event_sign_in_plan_solver.call_count == admitted
    assert worker.recruit_plan_solver.call_count == admitted
    assert worker.maa_plan_solver.call_count == int(remaining >= 540)
    worker.run.assert_not_called()
    worker.rest_until_next_task.assert_called_once()
    assert len(worker.tasks) == 1 and worker.tasks[0] is order
    assert order.time == original_time


@pytest.mark.parametrize("blocked", [True, False])
def test_mail_adds_an_earlier_dependency_during_daily_work(daily, blocked):
    worker, clock = daily
    dependency = SchedulerTask(clock.now(), task_type=TaskTypes.SKILL_UPGRADE)
    if blocked:
        dependency.execution_failure = {"reason": "等待实读"}
    later = worker.tasks[0]
    config.conf.event_sign_in_enable = True
    config.conf.stage_plan_enable = True
    config.conf.stage_plan_runner = "mower"
    worker.has_maa_tasks.return_value = True

    def collect_mail():
        worker.tasks.append(dependency)
        return True

    worker.mail_plan_solver.side_effect = collect_mail
    main.simulate(None)

    assert worker.daily_mail == clock.now().date()
    assert worker.event_sign_in_plan_solver.call_count == int(blocked)
    assert worker.recruit_plan_solver.call_count == int(blocked)
    assert worker.mower_plan_solver.call_count == int(blocked)
    assert worker.maa_plan_solver.call_count == int(blocked)
    assert worker.run.call_count == int(not blocked)
    assert worker.rest_until_next_task.call_count == int(blocked)
    assert len(worker.tasks) == 2
    assert worker.tasks[0] is (later if blocked else dependency)
    assert dependency.time == clock.now()


def test_maintenance_timer_stops_dispatch_before_the_next_step(daily):
    worker, clock = daily
    config.conf.stage_plan_enable = True
    config.conf.stage_plan_runner = "mower"
    worker.has_maa_tasks.return_value = True
    main.refresh_resource_at_boundary.side_effect = [None, MowerExit]

    def collect_mail():
        config.maintenance_recheck.set()
        return True

    worker.mail_plan_solver.side_effect = collect_mail
    main.simulate(None)

    assert worker.daily_mail == clock.now().date()
    worker.event_sign_in_plan_solver.assert_not_called()
    worker.recruit_plan_solver.assert_not_called()
    worker.mower_plan_solver.assert_not_called()
    worker.maa_plan_solver.assert_not_called()
    worker.rest_until_next_task.assert_not_called()
    worker.run.assert_not_called()
    assert main.refresh_resource_at_boundary.call_count == 2


def test_stop_after_depot_scan_leaves_due_upgrade_for_restart(daily, monkeypatch):
    worker, clock = daily
    config.conf.maa_depot_enable = True
    monkeypatch.setattr(daily_tasks, "_depot_scan_due", lambda now: True)
    due = SchedulerTask(clock.now(), task_type=TaskTypes.SKILL_UPGRADE)

    def scan():
        worker.tasks.append(due)
        config.stop_mower.set()

    worker.仓库扫描.side_effect = scan
    main.simulate(None)

    worker.仓库扫描.assert_called_once()
    worker.run.assert_not_called()
    worker.rest_until_next_task.assert_not_called()
    assert any(task is due for task in worker.tasks)


def test_daily_priority_checks_follow_the_dispatch_clock(daily, monkeypatch):
    worker, clock = daily
    protect = Mock(wraps=scheduler_task.protect_priority_tasks)
    monkeypatch.setattr(daily_tasks, "protect_priority_tasks", protect)
    observed = clock.now() + timedelta(minutes=2)
    daily_tasks.dispatch_daily_tasks(
        worker, now=lambda: observed, server_time=clock.now
    )

    assert protect.call_count > 1
    assert all(
        call.kwargs.get("time_now") == observed for call in protect.call_args_list
    )


def test_stage_plan_releases_a_prerequisite_before_maa(daily):
    worker, clock = daily
    config.conf.stage_plan_enable = True
    config.conf.stage_plan_runner = "mower"
    worker.has_maa_tasks.return_value = True
    pending = SchedulerTask(clock.now(), task_type=TaskTypes.SKILL_UPGRADE)
    pending.execution_failure = {"reason": "等待实读"}
    worker.tasks.insert(0, pending)

    def stage_plan():
        del pending.execution_failure

    worker.mower_plan_solver.side_effect = stage_plan
    main.simulate(None)

    worker.mower_plan_solver.assert_called_once()
    worker.maa_plan_solver.assert_not_called()
    worker.run.assert_called_once()
    worker.rest_until_next_task.assert_not_called()
    assert worker.tasks[0] is pending
    assert pending.time == clock.now()
