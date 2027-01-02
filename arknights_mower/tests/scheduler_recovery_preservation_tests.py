import importlib
import socket
import subprocess
from datetime import datetime, timedelta
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from arknights_mower.utils import config, scheduler_task
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.device import recovery
from arknights_mower.utils.operators import Operators
from arknights_mower.utils.scheduler_task import (
    MAINTENANCE_TASK_TYPES,
    MANUAL_TASK_TYPES,
    SchedulerTask,
    TaskTypes,
)

CRITICAL_TYPES = (
    TaskTypes.SKILL_UPGRADE,
    TaskTypes.SWAP_SUPPORT,
    TaskTypes.REFRESH_TIME,
    TaskTypes.SWITCH_PRODUCT,
    TaskTypes.FIAMMETTA,
)
FUTURE_TYPES = (
    {
        TaskTypes.RUN_ORDER,
        TaskTypes.FURNITURE,
        TaskTypes.DEPOT,
        TaskTypes.CLUE,
        TaskTypes.WORKSHOP,
    }
    | MANUAL_TASK_TYPES
    | MAINTENANCE_TASK_TYPES
)
MANUAL_TYPES = (
    TaskTypes.FURNITURE,
    TaskTypes.DEPOT,
    TaskTypes.CLUE,
    TaskTypes.WORKSHOP,
)


@pytest.fixture
def scheduler(monkeypatch):
    forbidden_io = Mock(side_effect=AssertionError("external I/O is forbidden"))
    monkeypatch.setattr(socket.socket, "connect", forbidden_io)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden_io)
    monkeypatch.setattr(subprocess, "Popen", forbidden_io)
    base_schedule = importlib.import_module("arknights_mower.solvers.base_schedule")
    main = importlib.import_module("arknights_mower.__main__")

    class Clock(datetime):
        current = datetime(2026, 10, 1, 10)

        @classmethod
        def now(cls, tz=None):
            return cls.current if tz is None else cls.current.replace(tzinfo=tz)

    solver = object.__new__(base_schedule.BaseSchedulerSolver)
    solver.tasks = []
    solver.emergency_state = None
    solver.error = False
    solver.op_data = SimpleNamespace(
        mood_calculation_enabled=False,
        plan={},
        operators={},
        dorm=[],
        correct_dorm=Mock(),
        validate_backup_plans=Mock(return_value={"success": True}),
    )
    solver.op_data.arrangement_group_transitions = (
        Operators.arrangement_group_transitions.__get__(solver.op_data)
    )
    solver.device = Mock()
    solver.recog = Mock()
    solver.party_time = solver.free_clue = solver.credit_fight = None
    solver.daily_event_sign_in = Clock.current.date() - timedelta(days=1)
    solver.daily_event_sign_in_attempt = None
    solver.scene = Mock(return_value=base_schedule.Scene.INFRA_MAIN)
    solver.find = Mock(return_value=True)
    solver.check_current_focus = Mock()
    solver.backup_plan_solver = Mock(return_value=False)
    solver.queue_product_switches = Mock()
    solver._sync_run_order_tasks = Mock()
    solver._refresh_deferred_product_reservations = Mock()
    solver.agent_get_mood = Mock(return_value=None)
    solver.run_order_solver = Mock()
    solver.plan_solver = Mock(side_effect=solver.skip)
    solver.initialize_operators = Mock(return_value=None)
    solver.defer_backup_plan_until_mood_read = False
    monkeypatch.setattr(config, "stop_mower", Event())
    monkeypatch.setattr(config, "maintenance_recheck", Event())
    monkeypatch.setattr(config.conf, "enable_mastery", False)
    monkeypatch.setattr(base_schedule, "datetime", Clock)
    monkeypatch.setattr(scheduler_task, "datetime", Clock)
    monkeypatch.setattr(base_schedule, "save_log", Mock())
    monkeypatch.setattr(
        scheduler_task.NewsChecker, "get_update_time", Mock(return_value=(None, None))
    )
    monkeypatch.setattr(scheduler_task.NewsChecker, "get_maintenance", lambda: None)
    monkeypatch.setattr(main, "base_scheduler", solver)
    return SimpleNamespace(
        solver=solver, clock=Clock, module=base_schedule, main=main, io=forbidden_io
    )


@pytest.mark.parametrize("task_type", list(TaskTypes))
@pytest.mark.parametrize(
    "offset",
    [
        timedelta(minutes=-20),
        timedelta(minutes=-15),
        timedelta(seconds=-1),
        timedelta(0),
        timedelta(microseconds=1),
        timedelta(hours=1),
    ],
)
def test_stale_cleanup_preserves_only_critical_or_future_explicit_tasks(
    scheduler, task_type, offset
):
    now = scheduler.clock.now()
    stale = SchedulerTask(now - timedelta(minutes=20), task_type=TaskTypes.SHIFT_OFF)
    pending = SchedulerTask(
        now + offset,
        {"room_1_1": ["Current", "但书"]},
        task_type,
        meta_data="pending intent",
        adjusted=True,
    )
    pending.workshop_generation = 7
    pending.workshop_recipe = {"name": "固源岩", "count": 2}
    scheduler.solver.tasks = [stale, pending]

    scheduler.solver.handle_error(True)

    retained = any(task is pending for task in scheduler.solver.tasks)
    assert retained == (
        task_type in CRITICAL_TYPES
        or (task_type in FUTURE_TYPES and offset > timedelta(0))
    )
    assert all(task is not stale for task in scheduler.solver.tasks)
    correction = scheduler.solver.tasks[-1]
    assert correction.type == TaskTypes.NOT_SPECIFIC
    assert correction.time == now
    assert correction.plan == {}
    assert len(scheduler.solver.tasks) == 1 + retained
    assert pending.time == now + offset
    assert pending.plan == {"room_1_1": ["Current", "但书"]}
    assert pending.meta_data == "pending intent"
    assert pending.adjusted is True
    assert pending.workshop_generation == 7
    assert pending.workshop_recipe == {"name": "固源岩", "count": 2}
    scheduler.io.assert_not_called()


def test_overdue_maintenance_order_alone_does_not_rebuild_schedule(scheduler):
    now = scheduler.clock.now()
    order = SchedulerTask(now - timedelta(minutes=20), task_type=TaskTypes.RUN_ORDER)
    order.maintenance_start = now - timedelta(minutes=10)
    scheduler.solver.tasks = [order]
    scheduler.solver.handle_error(True)
    assert scheduler.solver.tasks == [order]
    assert order.time == now - timedelta(minutes=20)


def test_depot_mastery_dispatch_keeps_source_release_available(
    scheduler, monkeypatch, tmp_path
):
    solver, main = scheduler.solver, scheduler.main
    now = scheduler.clock.now()
    monkeypatch.setattr(config, "conf", config.Conf())
    config.conf.maa_depot_enable = True
    monkeypatch.setattr(main, "datetime", scheduler.clock)
    monkeypatch.setattr(main, "get_server_time", scheduler.clock.now)
    monkeypatch.setattr(main, "initialize", Mock(return_value=solver))
    monkeypatch.setattr(main, "refresh_resource_at_boundary", Mock())
    monkeypatch.setattr(main.NewsChecker, "get_maintenance", Mock(return_value=None))
    monkeypatch.setattr(main, "_apply_version_update_resting_threshold", Mock())
    monkeypatch.setattr(
        main,
        "_resume_device_dispatch",
        Mock(side_effect=AssertionError("unexpected device recovery during dispatch")),
    )
    from arknights_mower.solvers import daily_tasks

    depot = tmp_path / "depotresult.csv"
    depot.write_text(f"time\n{int(now.timestamp()) - 86400}\n", encoding="utf-8")
    monkeypatch.setattr(daily_tasks, "get_path", lambda value: depot)
    for daily in ("daily_visit_friend", "daily_report", "daily_skland", "daily_mail"):
        setattr(solver, daily, now.date())
    solver.recruit_plan_solver = Mock()
    solver.mower_plan_solver = Mock()
    solver.has_maa_tasks = Mock(return_value=False)
    solver.rest_until_next_task = Mock(side_effect=MowerExit)
    solver.tasks = [SchedulerTask(now + timedelta(hours=1))]
    upgrade = SchedulerTask(now, task_type=TaskTypes.SKILL_UPGRADE)
    restore = SchedulerTask(
        now + timedelta(minutes=1),
        {"room_1_1": ["陈"]},
        TaskTypes.RUN_ORDER,
    )
    restore.run_order_original_roster = {"room_1_1": ["陈"]}
    restore.run_order_restore_pending = True
    release = SchedulerTask(now, {"room_1_2": ["银灰"]}, TaskTypes.SELF_CORRECTION)
    solver.op_data.operators = {
        "陈": SimpleNamespace(current_room="room_1_2", is_working=lambda: True)
    }

    def scan():
        solver.tasks.append(upgrade)

    solver.仓库扫描 = Mock(side_effect=scan)
    solver.find_next_task = lambda task_type=None: next(
        (task for task in solver.tasks if task_type is None or task.type == task_type),
        None,
    )
    dispatched = []

    def run():
        if not dispatched:
            dispatched.append(upgrade)
            solver.tasks.remove(upgrade)
            solver.tasks.extend([restore, release])
            return
        dispatched.append(solver.tasks[0])
        raise MowerExit

    solver.run = Mock(side_effect=run)

    main.simulate(None)

    assert dispatched == [upgrade, release]
    assert release.time == now
    assert restore.time == now + timedelta(minutes=1)
    assert restore.run_order_original_roster == {"room_1_1": ["陈"]}
    assert restore.run_order_restore_pending
    solver.rest_until_next_task.assert_not_called()
    scheduler.io.assert_not_called()


def test_exact_fifteen_minute_boundary_does_not_rebuild_ordinary_queue(scheduler):
    now = scheduler.clock.now()
    tasks = [
        SchedulerTask(now - timedelta(minutes=15), task_type=TaskTypes.SHIFT_OFF),
        SchedulerTask(now + timedelta(hours=1), task_type=TaskTypes.SHIFT_ON),
    ]
    scheduler.solver.tasks = tasks

    scheduler.solver.handle_error(True)

    assert scheduler.solver.tasks is tasks
    assert len(tasks) == 2


@pytest.mark.parametrize(
    ("elapsed", "order_in"),
    [(900, None), (901, None), (86401, None), (901, 60), (901, 240)],
)
def test_device_recovery_resumes_only_unfinished_daily_steps(
    scheduler, monkeypatch, elapsed, order_in
):
    from arknights_mower.solvers import manual_tasks, mission, report

    solver, clock = scheduler.solver, scheduler.clock
    monkeypatch.setattr(manual_tasks, "datetime", clock)
    monkeypatch.setattr(
        config,
        "conf",
        config.Conf(
            report_enable=True,
            visit_friend_enable=False,
            skland_enable=False,
            check_mail_enable=False,
            recruit_enable=False,
            maa_mall_enable=False,
            maa_credit_fight=False,
            stage_plan_enable=False,
        ),
    )
    start = clock.now() - timedelta(seconds=1)
    daily = SchedulerTask(start, task_type=TaskTypes.DAILY)
    later = SchedulerTask(
        start + timedelta(seconds=elapsed, hours=1), task_type=TaskTypes.SHIFT_ON
    )
    solver.tasks = [daily, later]
    reader, reward = Mock(), Mock()
    monkeypatch.setattr(report, "ReportSolver", reader)
    monkeypatch.setattr(mission, "MissionSolver", reward)
    reward.return_value.run.side_effect = [
        recovery.DeviceRecoveryError("offline"),
        True,
    ]

    with pytest.raises(recovery.DeviceRecoveryError) as interrupted:
        solver.run()
    assert daily.manual_steps == ["领取任务奖励"]

    control = Mock(shutdown_requested=False)
    monkeypatch.setattr(scheduler.main, "device_control", control)
    monkeypatch.setattr(scheduler.main, "csleep", Mock())
    clock.current = start + timedelta(seconds=elapsed)
    device = scheduler.main._resume_device_dispatch(solver, interrupted.value)
    if order_in is not None:
        due = clock.now() + timedelta(seconds=order_in)
        order = SchedulerTask(
            due,
            {"room_1_1": ["Current", "Current", "但书"]},
            TaskTypes.RUN_ORDER,
            "room_1_1",
        )
        solver.op_data.run_order_rooms = {}
        solver.tasks.append(order)
        solver._arrange_with_shift_refresh_rules = Mock(return_value=True)
        if order_in == 240:
            # 先派发日常，由五分钟准入检查让出跑单窗口。
            solver.run()
            waiting = daily.execution_failure
            assert daily.manual_dependencies == [(order.type, due)]
            solver._resume_failed_tasks()
            assert daily.execution_failure is waiting
        else:
            # 跑单即将到期，优先级调度先于日常准入检查。
            solver._schedule_tasks()
        assert solver.find_next_task() is order
        assert daily.time == start and daily.manual_steps == ["领取任务奖励"]
        clock.current = due + timedelta(seconds=1)
        solver.run()
        solver._arrange_with_shift_refresh_rules.assert_called_once()
        assert order.time == due and all(task is not order for task in solver.tasks)
        assert reward.return_value.run.call_count == 1
    solver.run()

    reader.return_value.run.assert_called_once_with()
    reward.assert_called_with(device, solver.recog)
    assert reward.return_value.run.call_count == 2
    assert daily.time == start and daily.manual_steps == []
    assert len(solver.tasks) == 1 and solver.tasks[0] is later
    scheduler.io.assert_not_called()


def test_ordinary_rebuild_keeps_daily_remainder_and_yields_to_depot_scan(
    scheduler, monkeypatch
):
    from arknights_mower.solvers import manual_tasks, mission

    solver, now = scheduler.solver, scheduler.clock.now()
    monkeypatch.setattr(manual_tasks, "datetime", scheduler.clock)
    reward = Mock()
    monkeypatch.setattr(mission, "MissionSolver", reward)
    solver.op_data.run_order_rooms = {}
    start = now - timedelta(minutes=20)
    daily = SchedulerTask(start, task_type=TaskTypes.DAILY)
    daily.manual_steps = ["领取任务奖励"]
    stale = SchedulerTask(start, task_type=TaskTypes.SHIFT_OFF)
    scan = SchedulerTask(now + timedelta(minutes=1), task_type=TaskTypes.DEPOT)
    solver.仓库扫描 = Mock()
    solver.tasks = [daily, stale, scan]

    solver.run()

    assert any(task is daily for task in solver.tasks)
    assert all(task is not stale for task in solver.tasks)
    assert daily.time == start and daily.execution_failure
    assert daily.manual_steps == ["领取任务奖励"]
    correction = solver.find_next_task()
    assert correction.type == TaskTypes.NOT_SPECIFIC and correction.time == now
    scheduler.clock.current = scan.time + timedelta(seconds=1)
    for _ in range(3):
        solver.run()
        if solver.仓库扫描.called:
            break
    solver.仓库扫描.assert_called_once_with()
    reward.assert_not_called()
    solver.run()
    reward.return_value.run.assert_called_once_with()
    assert daily.time == start and daily.manual_steps == []
    assert all(task is not daily for task in solver.tasks)
    scheduler.io.assert_not_called()


@pytest.mark.parametrize("task_type", CRITICAL_TYPES)
def test_critical_overdue_task_does_not_trigger_ordinary_rebuild(scheduler, task_type):
    now = scheduler.clock.now()
    tasks = [
        SchedulerTask(now - timedelta(minutes=20), task_type=task_type),
        SchedulerTask(now + timedelta(hours=1), task_type=TaskTypes.SHIFT_ON),
    ]
    scheduler.solver.tasks = tasks

    scheduler.solver.handle_error(True)

    assert scheduler.solver.tasks is tasks
    assert len(tasks) == 2


@pytest.mark.parametrize("manual_type", MANUAL_TYPES)
def test_real_run_preserves_manual_task_until_its_own_dispatch_time(
    scheduler, monkeypatch, manual_type
):
    from arknights_mower.solvers import clue_credit

    monkeypatch.setattr(clue_credit, "get_server_time", scheduler.clock.now)
    now = scheduler.clock.now()
    manual = SchedulerTask(
        now + timedelta(hours=1), task_type=manual_type, meta_data="蜜莓"
    )
    gate = SchedulerTask(now + timedelta(hours=2), task_type=TaskTypes.SKILL_UPGRADE)
    stale = SchedulerTask(now - timedelta(minutes=20), task_type=TaskTypes.SHIFT_ON)
    scheduler.solver.tasks = [stale, manual, gate]
    furniture = importlib.import_module("arknights_mower.solvers.furniture")
    dispatch = Mock()
    if manual_type == TaskTypes.FURNITURE:
        monkeypatch.setattr(furniture.FurnitureDismantler, "run", dispatch)
    else:
        method = {
            TaskTypes.DEPOT: "仓库扫描",
            TaskTypes.CLUE: "_run_clue_flow",
            TaskTypes.WORKSHOP: "craft_material",
        }[manual_type]
        monkeypatch.setattr(scheduler.solver, method, dispatch)

    scheduler.solver.run()

    assert [id(task) for task in scheduler.solver.tasks] == [id(manual), id(gate)]
    scheduler.solver.agent_get_mood.assert_called_once_with(skip_dorm=True)
    scheduler.solver.run_order_solver.assert_called_once_with()
    scheduler.solver.plan_solver.assert_called_once_with()
    assert scheduler.solver.task is None
    dispatch.assert_not_called()

    scheduler.clock.current = manual.time
    scheduler.solver.run()

    dispatch.assert_called_once_with()
    assert all(task is not manual for task in scheduler.solver.tasks)
    assert any(task is gate for task in scheduler.solver.tasks)
    scheduler.io.assert_not_called()


@pytest.mark.parametrize("manual_type", MANUAL_TYPES)
@pytest.mark.parametrize("stale_type", [TaskTypes.RUN_ORDER, TaskTypes.SHIFT_OFF])
def test_real_worker_resumes_same_scheduler_and_replans_after_capture_refresh(
    scheduler, monkeypatch, manual_type, stale_type
):
    solver = scheduler.solver
    main = scheduler.main
    now = scheduler.clock.now()
    stale = SchedulerTask(now, task_type=stale_type)
    future_shift = SchedulerTask(
        now + timedelta(minutes=90), task_type=TaskTypes.SHIFT_ON
    )
    manual = SchedulerTask(
        now + timedelta(hours=1), task_type=manual_type, meta_data="蜜莓"
    )
    gate = SchedulerTask(now + timedelta(hours=2), task_type=TaskTypes.SKILL_UPGRADE)
    solver.tasks = [stale, manual, future_shift, gate]
    events = []
    ready_device = Mock()
    result = SimpleNamespace(unwrap=lambda: ready_device)

    def recover():
        if control.recover.call_count > 2:
            pytest.fail(
                "Unexpected repeated device recovery after scheduler resumption"
            )
        if control.recover.call_count == 1:
            assert any(task is stale for task in solver.tasks)
            assert any(task is manual for task in solver.tasks)
            scheduler.clock.current += timedelta(minutes=20)
            raise recovery.DeviceRecoveryError("budget")
        return result

    control = SimpleNamespace(
        shutdown_requested=False, recover=Mock(side_effect=recover)
    )

    def scene():
        if not events:
            events.append("startup-scene")
            return scheduler.module.Scene.INFRA_MAIN
        events.append("scene")
        if len(events) == 2:
            raise recovery.DeviceRecoveryError("runtime")
        assert "capture" in events
        return scheduler.module.Scene.INFRA_MAIN

    def sleep(seconds):
        scheduler.clock.current += timedelta(seconds=seconds)

    def stop_after_replanning():
        solver.skip()
        raise MowerExit

    def initialize(tasks, *, connection_retries):
        assert tasks == []
        assert connection_retries == 1
        solver.defer_backup_plan_until_mood_read = False
        return solver

    solver.scene = Mock(side_effect=scene)
    solver.recog.update = Mock(side_effect=lambda: events.append("capture"))
    solver.plan_solver = Mock(side_effect=stop_after_replanning)
    initialize_mock = Mock(side_effect=initialize)
    monkeypatch.setattr(main, "initialize", initialize_mock)
    monkeypatch.setattr(main, "device_control", control)
    monkeypatch.setattr(main, "csleep", sleep)
    monkeypatch.setattr(recovery, "csleep", sleep)
    monkeypatch.setattr(scheduler.module, "csleep", sleep)
    monkeypatch.setattr(main, "datetime", scheduler.clock)
    monkeypatch.setattr(main, "refresh_resource_at_boundary", Mock())
    monkeypatch.setattr(main.NewsChecker, "get_maintenance", Mock(return_value=None))
    monkeypatch.setattr(main, "_apply_version_update_resting_threshold", Mock())
    solver._read_agent_mood = Mock()
    solver._read_initial_card_mood = Mock()
    main.simulate(None)

    initialize_mock.assert_called_once_with([], connection_retries=1)
    assert main.base_scheduler is solver
    assert solver.device is ready_device
    assert solver.recog.device is ready_device
    assert control.recover.call_count == 2
    assert events[:4] == ["startup-scene", "scene", "capture", "scene"]
    assert any(task is manual for task in solver.tasks)
    assert any(task is gate for task in solver.tasks)
    assert all(task is not stale for task in solver.tasks)
    assert all(task is not future_shift for task in solver.tasks)
    solver.run_order_solver.assert_called_once_with()
    solver.plan_solver.assert_called_once_with()
    solver._read_initial_card_mood.assert_called_once_with()
    scheduler.io.assert_not_called()


@pytest.mark.parametrize(
    "save_result", [True, False, RuntimeError("snapshot unavailable")]
)
def test_original_target_conflict_completes_without_delaying_queue(
    scheduler, monkeypatch, save_result
):
    from arknights_mower.solvers.base_scheduler import group_shift

    solver = scheduler.solver
    now = scheduler.clock.now()
    pending = SchedulerTask(now, {"dormitory_1": ["银灰"]}, TaskTypes.SHIFT_ON)
    pending.group_shift_expected = {("dormitory_1", 0): "银灰"}
    pending.group_shift_transitions = {"轮休": False}
    other = SchedulerTask(now, task_type=TaskTypes.DEPOT)
    solver.tasks, solver.task = [pending, other], pending
    for method in (
        "_prepare_group_shift",
        "_prepare_shift_cycle",
        "_defer_conflicting_product_shift_slots",
        "_switch_products_before_arrangement",
        "_activate_shift_backup",
        "plan_metadata",
        "back_to_infrastructure",
    ):
        monkeypatch.setattr(solver, method, Mock())
    snapshots = []

    def save():
        snapshots.append((pending.time, dict(pending.plan)))
        if isinstance(save_result, Exception):
            raise RuntimeError(str(save_result)) from None
        return save_result

    monkeypatch.setattr(group_shift, "save_current_state", save)
    actual = SimpleNamespace(name="能天使")
    solver.op_data.plan = {"dormitory_1": [SimpleNamespace(agent="")]}
    solver.op_data.get_current_operator = lambda room, index: actual
    solver.op_data.group_is_resting = lambda group: True
    solver.op_data.shift_group_members = lambda group: ["银灰"]
    solver.op_data.commit_group_shifts = Mock()
    solver.op_data.is_dynamic_dorm_position = lambda *args, **kwargs: False
    solver._resume_waiting_group_shifts = Mock()
    selected = []

    def arrange(plan, *args):
        agents = ["能天使"]
        solver._check_group_shift_targets(
            agents, "dormitory_1", reason="执行边界准入与床位整理"
        )
        selected.extend(agents)
        actual.name = agents[0]
        plan.clear()

    solver.agent_arrange = Mock(side_effect=arrange)
    solver.仓库扫描 = Mock()

    solver.infra_main()

    assert selected == ["银灰"]
    assert not config.stop_mower.is_set() and not solver.error and solver.task is None
    assert solver.tasks == [other]
    assert pending.time == now and not hasattr(pending, "arrangement_retry_count")
    assert not pending.plan and not pending.group_shift_expected
    solver.op_data.commit_group_shifts.assert_called_once_with({"轮休": False})
    assert snapshots == [(now, {"dormitory_1": ["银灰"]})]
    solver.back_to_infrastructure.assert_not_called()

    solver.task = other
    solver.infra_main()

    solver.仓库扫描.assert_called_once()
    assert solver.tasks == []
    assert not config.stop_mower.is_set()
    scheduler.io.assert_not_called()


@pytest.mark.parametrize("entry", ["run", "handle_error"])
def test_stopped_scheduler_preserves_queue_without_rebuilding(scheduler, entry):
    solver = scheduler.solver
    original = SchedulerTask(
        time=scheduler.clock.now() - timedelta(hours=4),
        task_type=TaskTypes.REFRESH_TIME,
    )
    solver.tasks = [original]
    config.stop_mower.set()
    with pytest.raises(MowerExit):
        getattr(solver, entry)()
    assert solver.tasks == [original]
    solver.scene.assert_not_called()
    solver.recog.update.assert_not_called()
