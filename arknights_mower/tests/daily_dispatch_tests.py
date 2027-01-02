"""自动日常在每项工作交接时检查暂停和基建剩余时间。"""

from datetime import datetime, timedelta, timezone
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from flask import Flask

from arknights_mower import __main__ as main
from arknights_mower.solvers import base_schedule, daily_tasks, trust_rotation
from arknights_mower.tests.event_sign_in_dispatch_tests import main_runtime
from arknights_mower.utils import config, news_checker, scheduler_task
from arknights_mower.utils.config.conf import Conf
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.recognize import Scene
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


def test_missing_friend_entry_releases_mail_and_due_order(daily, monkeypatch):
    from arknights_mower.utils import solver

    worker, clock = daily
    due = clock.now() + timedelta(minutes=10)
    order = SchedulerTask(
        due,
        {"room_1_1": ["Current", "Current", "但书"]},
        TaskTypes.RUN_ORDER,
        "room_1_1",
    )
    worker.tasks = [order]
    yesterday = clock.now().date() - timedelta(days=1)
    worker.daily_visit_friend = yesterday
    worker.visit_friend_plan_solver = (
        base_schedule.BaseSchedulerSolver.visit_friend_plan_solver.__get__(worker)
    )
    worker._clue_credit_enabled.return_value = True
    worker.recog.get_scene.return_value = Scene.FRIEND_LIST
    worker.recog.gray = np.zeros((1080, 1920), dtype=np.uint8)
    monkeypatch.setattr(base_schedule, "get_server_time", clock.now)
    monkeypatch.setattr(base_schedule, "save_current_state", Mock())

    def advance(seconds):
        clock.current += timedelta(seconds=seconds)
        if clock.now() >= due:
            pytest.fail("访问入口始终不可见，访友未让出跑单窗口")

    def rest(**kwargs):
        assert clock.now() < due
        clock.current = due

    monkeypatch.setattr(solver, "csleep", advance)
    worker.rest_until_next_task.side_effect = rest
    main.simulate(None)

    worker.mail_plan_solver.assert_called_once()
    worker.run.assert_called_once()
    assert worker.find_next_task() is order and order.time == clock.now() == due
    assert worker.daily_visit_friend == yesterday
    assert worker.daily_visit_friend_attempt == clock.now().date()
    worker.device.tap.assert_not_called()
    worker.device.exit.assert_not_called()


@pytest.mark.parametrize("scene", [Scene.INDEX, Scene.MAIL])
def test_mail_timeout_clears_frame_without_marking_mail_collected(
    daily, monkeypatch, scene
):
    from arknights_mower.solvers import daily_solver
    from arknights_mower.utils import solver

    worker, clock = daily
    start = clock.now()
    previous = worker.daily_mail
    worker.mail_plan_solver = (
        base_schedule.BaseSchedulerSolver.mail_plan_solver.__get__(worker)
    )
    worker.recog.get_scene.side_effect = [scene] * 6

    def monotonic():
        return (clock.now() - start).total_seconds()

    def advance(seconds):
        clock.current += timedelta(seconds=seconds)

    # 登录消耗了本轮大部分时间，导航只剩半秒。
    worker.recog.check_current_focus.side_effect = lambda: advance(299.5)
    if scene == Scene.MAIL:
        worker.recog.find.return_value = ((50, 100), (150, 200))
        worker.device.tap.side_effect = lambda pos: advance(0.5)
    monkeypatch.setattr(daily_solver, "monotonic", monotonic)
    monkeypatch.setattr(solver, "time", SimpleNamespace(monotonic=monotonic))
    monkeypatch.setattr(solver, "csleep", advance)
    main.simulate(None)

    assert clock.now() == start + timedelta(minutes=5)
    assert worker.daily_mail == previous
    worker.device.tap.assert_called_once()
    worker.device.exit.assert_not_called()
    worker.recog.update.assert_called()
    worker.recruit_plan_solver.assert_called_once()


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
