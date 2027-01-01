"""清零启动实读后的驻员纠错和普通轮休任务展示。"""

from datetime import datetime, timedelta
from unittest.mock import MagicMock

import pytest

from arknights_mower.tests.observed_group_return_tests import solver as solver
from arknights_mower.utils import detector
from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes

pytestmark = pytest.mark.usefixtures("offline_maintenance")


def test_reset_releases_stale_fixed_cover_before_ordinary_recovery(solver):
    data = solver.op_data
    data.group_shift_state.clear()
    solver._initial_staffing_pending = True
    solver.defer_backup_plan_until_mood_read = False
    release = SchedulerTask(
        task_type=TaskTypes.RELEASE_DORM,
        task_plan={"dormitory_3": ["Current", "Current", "Free", "Current", "Current"]},
        meta_data="能天使",
    )
    solver.tasks = [release]
    solver.find_next_task = lambda *a, task_type=None, **kw: next(
        (t for t in solver.tasks if task_type is None or t.type == task_type), None
    )
    assert solver._reconcile_initial_staffing()
    correction = next(t for t in solver.tasks if t.type == TaskTypes.SELF_CORRECTION)
    assert correction.plan["dormitory_2"][0] == "流明"
    assert any(t is release for t in solver.tasks)
    assert data.operators["妮芙"].current_room == "dormitory_2"
    assert not solver._initial_staffing_pending
    solver.task = correction
    solver._prepare_group_shift(correction)
    solver._prepare_shift_cycle(correction)
    solver._prepare_group_shift(correction, remember_targets=True)
    assert correction.plan["dormitory_2"][0] == "流明"
    solver.op_data = data.project_arrangements([correction.plan])
    assert solver._complete_group_shift(correction)
    assert not solver.op_data.is_dorm_replacement("妮芙")
    solver.enter_room.assert_not_called()


@pytest.mark.parametrize("blocked", ["unread", "retained_shift", "backup", "rescue"])
def test_initial_reconciliation_waits_for_actual_dependencies(solver, blocked):
    solver._initial_staffing_pending = True
    solver.defer_backup_plan_until_mood_read = blocked == "unread"
    if blocked in ("retained_shift", "backup"):
        task = SchedulerTask(
            task_type=TaskTypes.SHIFT_OFF, task_plan={"meeting": ["能天使"]}
        )
        if blocked == "backup":
            task.backup_shift_active = True
        else:
            task.execution_failure = {"reason": "waiting"}
        solver.tasks = [task]
    if blocked == "rescue":
        solver._emergency_active = lambda: True
    solver.agent_get_mood = MagicMock()
    assert not solver._reconcile_initial_staffing()
    assert solver._initial_staffing_pending
    solver.agent_get_mood.assert_not_called()


def test_resumed_state_does_not_run_reset_reconciliation(solver):
    solver._initial_staffing_pending = False
    solver.agent_get_mood = MagicMock()
    assert not solver._reconcile_initial_staffing()
    solver.agent_get_mood.assert_not_called()


@pytest.mark.parametrize("ordinary", [False, True])
def test_task_format_distinguishes_ordinary_coordination_without_mutation(ordinary):
    at = datetime(2026, 10, 17, 3, 57, 38)
    task = SchedulerTask(time=at, task_type=TaskTypes.EXHAUST_OFF, meta_data="令,絮雨")
    if ordinary:
        task.ordinary_coordination = True
    formatted = task.format(8)
    assert formatted.type == ("轮休协调" if ordinary else "用尽下班")
    assert formatted.time == at + timedelta(hours=8)
    assert task.type == TaskTypes.EXHAUST_OFF
    assert task.time == at


def test_startup_observation_reconciles_despite_release_and_future_return(solver):
    solver.op_data.group_shift_state.clear()
    solver._initial_staffing_pending = True
    solver._emergency_startup_pending = True
    solver.defer_backup_plan_until_mood_read = True
    release = SchedulerTask(task_type=TaskTypes.RELEASE_DORM, meta_data="能天使")
    future = SchedulerTask(
        time=datetime.now() + timedelta(hours=2),
        task_type=TaskTypes.SHIFT_ON,
        task_plan={"meeting": ["绮良"]},
    )
    solver.tasks = [release, future]
    solver._emergency_replan_releases = MagicMock()
    solver._emergency_operation_fits = lambda seconds: True
    solver._read_initial_card_mood = MagicMock()
    solver._queue_initial_fia = lambda: False
    solver.backup_plan_solver = MagicMock()
    solver._emergency_save = MagicMock()
    solver._emergency_startup()
    corrections = [t for t in solver.tasks if t.type == TaskTypes.SELF_CORRECTION]
    assert corrections, "初始化须生成恢复宿管、释放旧替班的实际任务"
    assert corrections[0].plan["dormitory_2"][0] == "流明"
    assert not solver._initial_staffing_pending
    assert not solver._emergency_startup_pending
    assert any(t is future for t in solver.tasks)
    assert any(t is release for t in solver.tasks)
    solver._read_agent_mood.assert_called_once()
    solver.enter_room.assert_not_called()


def test_task_api_exposes_ordinary_name_and_preserves_dispatch_type(
    solver, monkeypatch
):
    from types import SimpleNamespace

    from flask import Flask

    from arknights_mower import __main__ as main
    from arknights_mower.views import task as task_view

    ordinary = SchedulerTask(task_type=TaskTypes.EXHAUST_OFF)
    ordinary.ordinary_coordination = True
    exhausted = SchedulerTask(task_type=TaskTypes.EXHAUST_OFF)
    recovery = SchedulerTask(task_type=TaskTypes.REFRESH_TIME)
    recovery.recovery_observation_rooms = {"dormitory_3", "dormitory_1"}
    recovery.recovery_observation_targets = {
        "温蒂": "dormitory_3",
        "图耶": "dormitory_1",
    }
    legacy_recovery = SchedulerTask(task_type=TaskTypes.REFRESH_TIME)
    legacy_recovery.recovery_observation_rooms = {"dormitory_2"}
    order = SchedulerTask(task_type=TaskTypes.REFRESH_TIME, meta_data="room_1_1")
    solver.tasks = [ordinary, exhausted, recovery, legacy_recovery, order]
    monkeypatch.setattr(main, "base_scheduler", solver)
    monkeypatch.setattr(
        task_view, "mower_thread", SimpleNamespace(is_alive=lambda: True)
    )
    app = Flask(__name__)
    app.register_blueprint(task_view.task_bp)
    response = app.test_client().get("/task")
    assert response.status_code == 200
    rows = response.get_json()
    assert [row["display_name"] for row in rows] == [
        "轮休协调",
        "用尽下班",
        "复查宿舍心情：宿舍1（图耶）、宿舍3（温蒂）",
        "复查宿舍心情：宿舍2",
        "刷新跑单时间",
    ]
    assert ordinary.type == exhausted.type == TaskTypes.EXHAUST_OFF
    assert recovery.type == legacy_recovery.type == order.type == TaskTypes.REFRESH_TIME
    assert order.meta_data == "room_1_1"
    assert recovery.format().type == rows[2]["display_name"]


def test_reset_preserves_observed_low_mood_group_recovery(solver):
    data = solver.op_data.project_arrangements(
        [
            {
                "central": ["夕", "令"],
                "meeting": ["能天使"],
                "dormitory_2": ["妮芙", "冰酿", "森蚺", "绮良", "Free"],
            }
        ]
    )
    data.group_shift_state.clear()
    for name in ("森蚺", "绮良"):
        data.operators[name].mood = 3
        data.operators[name].time_stamp = datetime.now()
    solver.op_data = data
    solver._initial_staffing_pending = True
    solver.defer_backup_plan_until_mood_read = False
    solver._reconcile_initial_staffing()
    for task in solver.tasks:
        assert task.plan.get("central", ["Current"])[0] != "森蚺"
        assert task.plan.get("meeting", ["Current"])[0] != "绮良"
        assert task.plan.get("dormitory_2", ["Current"])[0] != "流明"
    assert data.operators["森蚺"].is_resting()
    assert data.operators["绮良"].is_resting()


def test_blocked_dependency_release_retries_once_without_changing_task(solver):
    solver._initial_staffing_pending = True
    solver.defer_backup_plan_until_mood_read = False
    solver.op_data.group_shift_state.clear()
    pending = SchedulerTask(
        task_type=TaskTypes.SHIFT_OFF, task_plan={"meeting": ["能天使"]}
    )
    at = pending.time
    pending.execution_failure = {"reason": "waiting"}
    solver.tasks = [pending]
    for _ in range(3):
        assert not solver._reconcile_initial_staffing()
        assert solver.tasks == [pending]
        assert pending.time == at
    solver.tasks.clear()
    assert solver._reconcile_initial_staffing()
    correction = solver.tasks[-1]
    assert not solver._reconcile_initial_staffing()
    assert solver.tasks == [correction]


@pytest.mark.parametrize("source", ["room", "selection"])
def test_initial_correction_rotates_low_mood_group_before_any_device_change(
    monkeypatch, source
):
    from arknights_mower.tests import shift_backup_convergence_tests as backup

    solver = backup.solver.__wrapped__(monkeypatch)
    data = solver.op_data
    data.backup_plans = []
    data.plan_condition = []
    data.operators["薇薇安娜"]._current_room = "dormitory_1"
    data.operators["薇薇安娜"].current_index = 2
    data.operators["陈"]._current_room = "central"
    data.operators["陈"].current_index = 0
    data.dorm[0].name = "薇薇安娜"
    data.dorm[0].time = datetime.now() + timedelta(hours=4)
    for op in data.operators.values():
        op.mood = 24
    for name in data.groups["红松"]:
        op = data.operators[name]
        if source == "room":
            op.mood = 3
        else:
            op.time_stamp = None
            data.dorm_mood_estimates[name] = (3, datetime.now())
    solver._initial_staffing_pending = True
    solver.defer_backup_plan_until_mood_read = False
    solver.find_next_task = MagicMock(return_value=None)
    solver.enter_room = MagicMock(side_effect=AssertionError("device access"))
    assert solver._reconcile_initial_staffing()
    task = solver.tasks[-1]
    solver.task = task
    solver._prepare_group_shift(task)
    solver._prepare_shift_cycle(task)
    projected = data.project_arrangements([task.plan])
    assert all(projected.operators[name].is_resting() for name in data.groups["红松"])
    assert projected.operators["陈"].current_room == "central"
    assert projected.operators["酒神"].current_room == "room_1_2"
    assert projected.operators["食铁兽"].current_room == "room_1_2"
    assert task.plan.get("central", ["Current"])[0] != "薇薇安娜"
    assert data.operators["野鬃"].is_working()
    if source == "selection":
        assert all(
            data.operators[name].time_stamp is None for name in data.groups["红松"]
        )
        assert all(data.operators[name].mood == 24 for name in data.groups["红松"])
    solver.op_data = projected
    solver.tasks = []
    next_task = SchedulerTask(task_type=TaskTypes.SHIFT_OFF)
    solver._prepare_shift_cycle(next_task)
    assert not next_task.plan
    solver.enter_room.assert_not_called()


@pytest.mark.parametrize("explicit", [False, True])
def test_initial_correction_preserves_explicit_due_return(monkeypatch, explicit):
    from arknights_mower.tests import shift_backup_convergence_tests as backup

    solver = backup.solver.__wrapped__(monkeypatch)
    task = backup.resting(solver)
    solver.op_data.backup_plans = []
    solver.op_data.plan_condition = []
    task.type = TaskTypes.SELF_CORRECTION
    task.initial_staffing = True
    for name in solver.op_data.groups["红松"]:
        solver.op_data.operators[name].mood = 3
    for name in solver.op_data.groups["深海"]:
        solver.op_data.operators[name].mood = 24
    if explicit:
        due = SchedulerTask(task_type=TaskTypes.SHIFT_ON, task_plan=task.plan.copy())
        solver.tasks.append(due)
    solver._prepare_group_shift(task)
    solver._prepare_shift_cycle(task)
    projected = solver.op_data.project_arrangements([task.plan])
    assert all(
        projected.operators[name].is_working() == explicit
        for name in solver.op_data.groups["红松"]
    )


def test_matching_startup_roster_still_rotates_before_idle_release(monkeypatch):
    from arknights_mower.solvers.base_scheduler.room_route import (
        _arrangement_room_order,
    )
    from arknights_mower.tests import shift_backup_convergence_tests as backup
    from arknights_mower.utils.scheduler_task import protect_priority_tasks

    s = backup.solver.__wrapped__(monkeypatch)
    s._initial_staffing_pending = True
    s.op_data.backup_plans = []
    s.op_data.plan_condition = []
    for op in s.op_data.operators.values():
        op.mood = 3 if op.name in s.op_data.groups["红松"] else 24
    s._scan_card_moods = MagicMock(side_effect=AssertionError("不能重复扫卡"))
    release = SchedulerTask(
        task_type=TaskTypes.RELEASE_DORM,
        meta_data="能天使",
        task_plan={"dormitory_1": ["Current"] * 4 + ["Free"]},
    )
    s.tasks = [release]
    assert s._reconcile_initial_staffing()
    protect_priority_tasks(s.tasks, op_data=s.op_data)
    task = s.tasks[0]
    assert task.type == TaskTypes.SHIFT_OFF
    assert len(s.tasks) == 1
    s.task = task
    s._prepare_shift_cycle(task)
    rooms = _arrangement_room_order(task.plan, s.op_data)
    assert rooms[-1] == "dormitory_1"
    assert set(rooms[:-1]) == {"central", "room_1_2"}
    assert not s._reconcile_initial_staffing()
    s._scan_card_moods.assert_not_called()


def test_urgent_handoff_precedes_ordinary_release_only_while_ready(solver):
    from arknights_mower.utils.scheduler_task import protect_priority_tasks

    now = datetime.now()
    release = SchedulerTask(
        time=now - timedelta(seconds=25),
        task_type=TaskTypes.RELEASE_DORM,
        task_plan={"dormitory_3": ["Current"] * 4 + ["Free"]},
    )
    support = SchedulerTask(
        time=now, task_type=TaskTypes.SELF_CORRECTION, task_plan={"meeting": ["能天使"]}
    )
    support.exhaust_support = True
    tasks = [release, support]
    for _ in range(3):
        protect_priority_tasks(tasks, time_now=now, op_data=solver.op_data)
        assert tasks[0] is support
    support.execution_failure = {"reason": "等待替班"}
    protect_priority_tasks(tasks, time_now=now, op_data=solver.op_data)
    assert tasks[0] is release
    assert tasks[1] is support and support.time == now
    assert release.time == now - timedelta(seconds=25)
    del support.execution_failure
    release.strict_mood_limit = True
    protect_priority_tasks(tasks, time_now=now, op_data=solver.op_data)
    assert tasks[0] is release


@pytest.mark.parametrize(
    ("full", "recovery_minutes", "return_minutes", "panel_open"),
    [
        (False, 120, 112, False),
        (False, 120, 112, True),
        (True, 120, 120, False),
        (True, 2.5, 2.5, False),
        (True, 1.5, 1.5, False),
        (True, 0.5, 0.5, False),
    ],
)
def test_initial_return_keeps_available_base_tasks(
    monkeypatch, full, recovery_minutes, return_minutes, panel_open
):
    from arknights_mower.solvers import base_schedule as base
    from arknights_mower.solvers.base_scheduler import rest_planning
    from arknights_mower.utils import config, operators, scheduler_task
    from arknights_mower.utils.plan import Plan, PlanConfig, Room

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 17, 10)

    for module in (base, operators, scheduler_task):
        monkeypatch.setattr(module, "datetime", Clock)
    monkeypatch.setattr(
        config, "conf", config.Conf(enable_mastery=False, maa_mall_enable=False)
    )
    monkeypatch.setattr(operators.Operators, "current_room_changed_callback", None)
    room, dorm = "room_1_2", "dormitory_1"
    s = object.__new__(base.BaseSchedulerSolver)
    s.op_data = operators.Operators(
        {
            "default_plan": Plan(
                {
                    room: [Room("鸿雪", "", ["图耶"], "制造站")],
                    dorm: [
                        Room(name, "", [])
                        for name in ("杜林", "闪灵", "芬", "香草", "Free")
                    ],
                },
                PlanConfig("鸿雪" if full else "", "", ""),
            ),
            "backup_plans": [],
        }
    )
    assert s.op_data.init_and_validate() is None
    for op in s.op_data.operators.values():
        op.current_room, op.current_index = op.room, op.index
        op.time_stamp, op.mood = Clock.now(), 24
    bed = s.op_data.dorm[0]
    primary, cover = s.op_data.operators["鸿雪"], s.op_data.operators["图耶"]
    primary.current_room, primary.current_index = bed.position
    primary.mood = 16 if recovery_minutes == 120 else 23.9
    cover.current_room, cover.current_index = room, 0
    bed.name, bed.time = "鸿雪", Clock.now() + timedelta(minutes=recovery_minutes)
    s.tasks, s.task = [], None
    s.planned = s.todo_task = s.collect_notification = False
    s.defer_backup_plan_until_mood_read = s._initial_staffing_pending = True
    s.find = MagicMock(return_value=True)
    s._read_agent_mood = MagicMock()
    s._read_initial_card_mood = MagicMock()
    s._scan_card_moods = MagicMock()
    s.enable_party = True
    s.last_clue = s.drone_time = s.reload_time = None
    s.drone_room = room
    s.clue_new, s.drone, s.reload = MagicMock(), MagicMock(), MagicMock()
    s.collect_recycling = MagicMock(return_value=False)
    s.recog, s.sleep = MagicMock(), MagicMock()
    s.error = False
    monkeypatch.setattr(base, "recover_base_scene", MagicMock())
    workshop = MagicMock()
    monkeypatch.setattr(base, "try_workshop_tasks", workshop)
    monkeypatch.setattr(rest_planning, "try_workshop_tasks", workshop)
    monkeypatch.setattr(detector, "infra_notification", MagicMock(return_value=None))

    if panel_open:
        s.last_execution = {"todo": None}
        s.tap = MagicMock()
        s.find.return_value = None
        s.todo_list()
        s.find.return_value = True
        s.tap.assert_called_once_with((1840, 140))

    for _ in range(4):
        if s.infra_main():
            break
    else:
        pytest.fail("初始化未结束")
    assert not s.error
    (task,) = s.tasks
    assert task.type == TaskTypes.SHIFT_ON and task.plan == {room: ["鸿雪"]}
    assert task.time == Clock.now() + timedelta(minutes=return_minutes)
    assert s.clue_new.call_count == int(return_minutes >= 3)
    assert s.drone.call_count == s.reload.call_count == int(return_minutes >= 2)
    assert detector.infra_notification.called == (return_minutes >= 1)
    if return_minutes >= 2:
        s.drone.assert_called_once_with(room, routine=True)
