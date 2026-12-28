"""批量切产物先读数、逐站完成，并为整批操作保留关键任务窗口。"""

import socket
import subprocess
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import requests


@pytest.fixture
def batch(monkeypatch, offline_maintenance):
    from arknights_mower.solvers import base_schedule as base
    from arknights_mower.utils import config, scheduler_task

    def forbidden_io(*args, **kwargs):
        pytest.fail("离线切产物回归不得连接设备、外部服务或启动进程")

    monkeypatch.setattr(base.Device, "create", forbidden_io)
    monkeypatch.setattr(socket, "socket", forbidden_io)
    monkeypatch.setattr(subprocess, "Popen", forbidden_io)
    monkeypatch.setattr(requests.sessions.Session, "request", forbidden_io)
    monkeypatch.setattr(config, "conf", config.Conf(product_switching={"enable": True}))

    class Clock(datetime):
        current = datetime(2026, 10, 28, 12)

        @classmethod
        def now(cls, tz=None):
            return cls.current

    monkeypatch.setattr(base, "datetime", Clock)
    monkeypatch.setattr(scheduler_task, "datetime", Clock)
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = SimpleNamespace()
    solver.tasks = []
    solver.task = None
    solver.recog = SimpleNamespace(update=MagicMock())
    solver.sleep = MagicMock()
    solver._change_trade_product = MagicMock()
    return SimpleNamespace(
        base=base, scheduling=scheduler_task, config=config, clock=Clock, solver=solver
    )


def switches(ui, count=2, *, product="gold"):
    tasks = [
        ui.scheduling.SchedulerTask(
            task_type=ui.scheduling.TaskTypes.SWITCH_PRODUCT,
            meta_data=f"room_{index}_2,{product}",
        )
        for index in range(1, count + 1)
    ]
    ui.solver.tasks = tasks[:]
    ui.solver.task = tasks[0]
    return tasks


def order(ui, seconds):
    task = ui.scheduling.SchedulerTask(
        time=ui.clock.now() + timedelta(seconds=seconds),
        task_type=ui.scheduling.TaskTypes.RUN_ORDER,
        meta_data="room_1_1",
    )
    ui.solver.tasks.append(task)
    return task


def observe(ui, waits):
    events = []

    def survey(room, target):
        events.append(("survey", room))
        wait, rate = waits[room]
        return {
            "room": room,
            "facility": "manufacture",
            "current_product": "exp3",
            "target_product": target,
            "needs_switch": True,
            "drone_count": 2,
            "available_drones": 100,
            "current_remaining": 360 + wait,
            "total_seconds": 360 + wait,
            "wait_seconds": wait,
            "production_rate": rate,
            "observed_at": ui.clock.now(),
        }

    ui.solver._survey_manufacture_switch = MagicMock(side_effect=survey)
    ui.solver._execute_manufacture_acceleration = MagicMock(
        side_effect=lambda item: events.append(("accelerate", item["room"])) or 0
    )
    ui.solver._change_manufacture_product = MagicMock(
        side_effect=lambda item, **kwargs: events.append(("change", item["room"]))
    )
    return events


def track_manufacture_orders(ui, *orders):
    from arknights_mower.utils.plan import Room

    data = object.__new__(ui.base.Operators)
    data.facility_states = {}
    data.run_order_rooms = {task.meta_data: {} for task in orders}
    data.plan = {
        room: [Room(name, "", ["但书"], "贸易站")]
        for room, name in zip(data.run_order_rooms, ("鸿雪", "图耶"))
    }
    data.operators = {
        slots[0].agent: SimpleNamespace(
            name=slots[0].agent, current_room=room, current_index=0
        )
        for room, slots in data.plan.items()
    }
    ui.solver.op_data = data


@pytest.mark.parametrize("worker", ["鸿雪", "图耶"])
def test_gold_change_only_refreshes_the_affected_roster_once(batch, worker):
    ui = batch
    solver = ui.solver
    affected = order(ui, 3600)
    other = order(ui, 3600)
    other.meta_data = "room_2_1"
    original_time = other.time
    track_manufacture_orders(ui, affected, other)
    data = solver.op_data
    # 实际在岗优先。另一站的主班是图耶，当前由伺夜代班。
    data.plan[affected.meta_data][0].agent = "能天使"
    data.operators = {
        worker: SimpleNamespace(
            name=worker, current_room=affected.meta_data, current_index=0
        ),
        "伺夜": SimpleNamespace(
            name="伺夜",
            current_room=other.meta_data,
            current_index=0,
            refresh_order_room=[True, []],
        ),
    }
    for room in ("room_3_1", "room_3_3"):
        solver._cache_facility_state(room, "manufacture", "gold")
        solver._cache_facility_state(room, "manufacture", "exp3")

    assert len(solver.tasks) == 2
    assert any(task is other for task in solver.tasks)
    assert other.time == original_time
    refresh = next(task for task in solver.tasks if task is not other)
    assert refresh.type == ui.scheduling.TaskTypes.REFRESH_TIME
    assert refresh.meta_data == affected.meta_data


def test_gold_change_uses_only_unread_slots_for_planned_workers(batch):
    ui = batch
    solver = ui.solver
    affected = order(ui, 1800)
    other = order(ui, 2400)
    other.meta_data = "room_2_1"
    track_manufacture_orders(ui, affected, other)
    data = solver.op_data
    data.operators = {}
    slot = data.plan[affected.meta_data][0]
    slot.agent = "伺夜"
    slot.replacement.append("图耶")
    data.plan[other.meta_data][0].agent = "绮良"

    solver._cache_facility_state("room_3_1", "manufacture", "exp3")
    solver._cache_facility_state("room_3_1", "manufacture", "gold")

    assert len(solver.tasks) == 2
    assert any(task is other for task in solver.tasks)
    refresh = next(task for task in solver.tasks if task is not other)
    assert refresh.type == ui.scheduling.TaskTypes.REFRESH_TIME
    assert refresh.meta_data == affected.meta_data


def test_first_read_and_repeat_observation_keep_the_current_order(batch):
    ui = batch
    solver = ui.solver
    pending = order(ui, 3600)
    track_manufacture_orders(ui, pending)
    solver._cache_facility_state("room_3_1", "manufacture", "gold")
    assert solver.tasks == [pending]

    solver._cache_facility_state("room_3_1", "manufacture", "exp3")
    assert len(solver.tasks) == 1
    assert solver.tasks.pop().type == ui.scheduling.TaskTypes.REFRESH_TIME

    updated = order(ui, 1800)
    solver._cache_facility_state("room_3_1", "manufacture", "exp3")
    assert solver.tasks == [updated]


@pytest.mark.parametrize("before_arrangement", [False, True])
@pytest.mark.parametrize("failure", ["queue", "read"])
def test_retry_observes_gold_change_before_refilling_queue(
    batch, before_arrangement, failure
):
    ui = batch
    solver = ui.solver
    tasks = switches(ui, count=1)
    if before_arrangement:
        solver.task = ui.scheduling.SchedulerTask(
            task_type=ui.scheduling.TaskTypes.SHIFT_OFF
        )
    pending = order(ui, 3600)
    track_manufacture_orders(ui, pending)
    solver._open_manufacture_product_detail = MagicMock()
    solver._manufacture_is_idle = MagicMock(return_value=True)
    solver.digit_reader = MagicMock()
    solver.digit_reader.get_drone.return_value = 0
    solver.recog.gray = None
    solver.recog.h, solver.recog.w = 1080, 1920
    solver._execute_manufacture_acceleration = MagicMock()
    error = ui.base.RecognizeError("切换后读取失败")
    reads = ["exp3", "exp3"]
    if failure == "read":
        reads.append(error)
    solver.read_manufacture_product = MagicMock(side_effect=[*reads, "gold", "gold"])
    solver._select_manufacture_product = MagicMock(
        side_effect=error if failure == "queue" else None
    )
    solver._fill_manufacture_queue = MagicMock()

    with pytest.raises(ui.base.ProductSwitchFailed, match="切换后读取失败"):
        solver.switch_base_products(tasks, before_arrangement=before_arrangement)
    assert any(t is pending for t in solver.tasks)
    assert not any(t.type == ui.scheduling.TaskTypes.REFRESH_TIME for t in solver.tasks)

    solver.switch_base_products(tasks, before_arrangement=before_arrangement)

    solver._select_manufacture_product.assert_called_once()
    solver._fill_manufacture_queue.assert_called_once()
    assert len(solver.tasks) == 1
    assert solver.tasks[0].type == ui.scheduling.TaskTypes.REFRESH_TIME
    assert solver.tasks[0].meta_data == pending.meta_data


@pytest.mark.parametrize("before_arrangement", [False, True])
@pytest.mark.parametrize("protect_second", [False, True])
def test_partial_gold_switch_replans_only_unstarted_orders(
    batch, before_arrangement, protect_second
):
    ui = batch
    solver = ui.solver
    kinds = ui.scheduling.TaskTypes
    tasks = switches(ui, product="exp3")
    if before_arrangement:
        solver.task = ui.scheduling.SchedulerTask(task_type=kinds.SHIFT_OFF)
    # 同时刻、相同计划的任务可以判等，先放可能需要保留的另一站。
    second = order(ui, 3600)
    second.meta_data = "room_2_1"
    if protect_second:
        second.run_order_restore_pending = True
    pending = order(ui, 3600)
    track_manufacture_orders(ui, pending, second)
    solver._survey_manufacture_switch = lambda room, target: {
        "room": room,
        "facility": "manufacture",
        "current_product": "gold",
        "target_product": target,
        "needs_switch": True,
        "drone_count": 0,
        "available_drones": 0,
    }
    solver._execute_manufacture_acceleration = MagicMock()
    solver._open_manufacture_product_detail = MagicMock()
    solver._manufacture_is_idle = MagicMock(return_value=True)
    solver.read_manufacture_product = MagicMock(side_effect=["gold", "exp3", "gold"])
    solver._select_manufacture_product = MagicMock(
        side_effect=[None, ui.base.RecognizeError("第二站未出现确认画面")]
    )

    with pytest.raises(ui.base.ProductSwitchFailed, match="第二站未出现确认画面"):
        solver.switch_base_products(tasks, before_arrangement=before_arrangement)

    assert all(task is not tasks[0] for task in solver.tasks)
    assert any(task is tasks[1] for task in solver.tasks)
    assert all(task is not pending for task in solver.tasks)
    assert any(task is second for task in solver.tasks) == protect_second
    expected = (
        [pending.meta_data] if protect_second else [pending.meta_data, second.meta_data]
    )
    assert (
        sorted(t.meta_data for t in solver.tasks if t.type == kinds.REFRESH_TIME)
        == expected
    )


@pytest.mark.parametrize(
    "initial,target,actual,refresh",
    [
        ("exp3", "gold", "gold", True),
        ("gold", "exp3", "gold", False),
        ("exp3", "orirock", "orirock", False),
        ("gold", "gold", "gold", False),
    ],
)
def test_only_verified_gold_line_changes_refresh_orders(
    batch, initial, target, actual, refresh
):
    ui = batch
    solver = ui.solver
    pending = order(ui, 3600)
    track_manufacture_orders(ui, pending)
    solver._open_manufacture_product_detail = MagicMock()
    solver.read_manufacture_product = MagicMock(side_effect=[initial, actual])
    solver._select_manufacture_product = MagicMock()
    solver._fill_manufacture_queue = MagicMock()
    observation = {"room": "room_3_1", "target_product": target}
    if actual != target:
        with pytest.raises(ui.base.RecognizeError, match="产物切换校验失败"):
            solver._change_manufacture_product(observation, direct=True)
    else:
        solver._change_manufacture_product(observation, direct=True)

    if refresh:
        assert len(solver.tasks) == 1
        assert solver.tasks[0].type == ui.scheduling.TaskTypes.REFRESH_TIME
        assert solver.tasks[0].meta_data == pending.meta_data
    else:
        assert solver.tasks == [pending]


def test_surveys_all_then_finishes_smallest_remainder_station_first(batch):
    ui = batch
    tasks = switches(ui)
    events = observe(ui, {"room_1_2": (120, 4), "room_2_2": (60, 1)})
    ui.solver.switch_base_products(tasks)
    assert events == [
        ("survey", "room_1_2"),
        ("survey", "room_2_2"),
        ("accelerate", "room_2_2"),
        ("change", "room_2_2"),
        ("accelerate", "room_1_2"),
        ("change", "room_1_2"),
    ]
    assert ui.solver.tasks == []


@pytest.mark.parametrize("count, minutes", [(1, 3), (2, 5), (3, 7)])
def test_switch_budget_counts_complete_batch(batch, count, minutes):
    ui = batch
    tasks = switches(ui, count)
    deadline = order(ui, minutes * 60)
    ui.scheduling.protect_priority_tasks(ui.solver.tasks, time_now=ui.clock.now())
    assert ui.solver.tasks[0] is deadline
    assert all(task.time > deadline.time for task in tasks)


def test_two_stations_fit_five_minutes_plus_existing_margin(batch):
    ui = batch
    tasks = switches(ui)
    deadline = order(ui, 5 * 60 + 15)
    ui.scheduling.protect_priority_tasks(ui.solver.tasks, time_now=ui.clock.now())
    assert ui.solver.tasks == [*tasks, deadline]
    assert all(task.time == ui.clock.now() for task in tasks)


@pytest.mark.parametrize("dispatch", [False, True])
def test_runtime_rechecks_after_survey_before_any_acceleration(batch, dispatch):
    ui = batch
    tasks = switches(ui)
    deadline = order(ui, 6 * 60)
    events = observe(ui, {"room_1_2": (20, 1), "room_2_2": (30, 1)})
    survey = ui.solver._survey_manufacture_switch.side_effect

    def slow_survey(room, target):
        result = survey(room, target)
        ui.clock.current += timedelta(seconds=40)
        return result

    ui.solver._survey_manufacture_switch.side_effect = slow_survey
    original = [task.time for task in tasks]
    if dispatch:
        ui.solver.op_data = SimpleNamespace(operators={}, run_order_rooms={})
        ui.solver.find = MagicMock(return_value=(1, 1))
        ui.solver.skip = MagicMock()
        ui.solver.refresh_connecting = False
        ui.solver.infra_main()
        assert ui.solver.tasks == [deadline, *tasks]
        assert all(task.retains_execution for task in tasks)
        assert ui.solver._product_batch_active is False
    else:
        with pytest.raises(ui.base.ProductSwitchPriorityDeferred):
            ui.solver.switch_base_products(tasks)
        assert ui.solver.tasks == [*tasks, deadline]
    assert events == [("survey", "room_1_2"), ("survey", "room_2_2")]
    assert [task.time for task in tasks] == original


def test_known_shift_product_budget_is_added_to_staffing(batch):
    ui = batch
    task = ui.scheduling.SchedulerTask(
        task_type=ui.scheduling.TaskTypes.SHIFT_OFF,
        task_plan={"room_1_2": ["Lancet-2"]},
    )
    ordinary = ui.scheduling.estimate_task_duration(task)
    task.pending_product_targets = {"room_1_2": "gold", "room_2_2": "exp3"}
    assert ui.scheduling.estimate_task_duration(task) == ordinary + timedelta(minutes=5)


@pytest.mark.parametrize("buffer_seconds", [0, 2, 60])
def test_observed_long_wait_increases_budget_before_any_side_effect(
    batch, buffer_seconds
):
    ui = batch
    ui.config.conf.product_switching.waiting_seconds = buffer_seconds
    ui.config.conf.run_order_delay = 5
    tasks = switches(ui, 1)
    order(ui, 5 * 60)
    events = observe(ui, {"room_1_2": (120, 0.5)})
    with pytest.raises(ui.base.ProductSwitchPriorityDeferred):
        ui.solver.switch_base_products(tasks)
    assert events == [("survey", "room_1_2")]
    assert ui.scheduling.estimate_task_duration(tasks[0]) == timedelta(
        minutes=6, seconds=buffer_seconds
    )


def test_drone_shortage_releases_dispatch_without_page_wait(batch):
    ui = batch
    tasks = switches(ui, 1)
    shift = ui.scheduling.SchedulerTask(
        task_type=ui.scheduling.TaskTypes.SHIFT_OFF,
        task_plan={"room_1_2": ["Current"]},
    )
    ui.solver.task = shift
    ui.solver.tasks.append(shift)
    order(ui, 5 * 60)
    observe(ui, {"room_1_2": (60, 2)})
    survey = ui.solver._survey_manufacture_switch.side_effect

    def scarce_drones(room, target):
        result = survey(room, target)
        result.update(drone_count=8, available_drones=3, current_remaining=1500)
        return result

    ui.solver._survey_manufacture_switch.side_effect = scarce_drones
    ready_at = ui.clock.now() + timedelta(seconds=90)
    ui.solver._estimate_product_switch_ready_at = MagicMock(return_value=ready_at)
    with pytest.raises(ui.base.ProductSwitchDeferred) as deferred:
        ui.solver.switch_base_products(tasks, before_arrangement=True)
    assert deferred.value.ready_at == ready_at
    assert shift in ui.solver.tasks
    ui.solver.sleep.assert_not_called()
    ui.solver._execute_manufacture_acceleration.assert_not_called()
    ui.solver._change_manufacture_product.assert_not_called()


def test_retained_batch_keeps_original_times_and_resumes_after_priority(batch):
    ui = batch
    tasks = switches(ui)
    original = [task.time for task in tasks]
    for task in tasks:
        task.execution_retained = True
    deadline = order(ui, 4 * 60)
    other = ui.scheduling.SchedulerTask(time=ui.clock.now() - timedelta(minutes=1))
    ui.solver.tasks.insert(0, other)
    events = observe(ui, {"room_1_2": (20, 1), "room_2_2": (30, 1)})
    for seconds in (0, 30, 60):
        ui.clock.current = original[0] + timedelta(seconds=seconds)
        ui.scheduling.protect_priority_tasks(ui.solver.tasks, time_now=ui.clock.now())
        assert ui.solver.tasks == [other, deadline, *tasks]
        assert [task.time for task in tasks] == original
        assert events == []
    ui.solver.tasks.remove(other)
    ui.solver.tasks.remove(deadline)
    ui.clock.current = deadline.time + timedelta(minutes=3)
    ui.solver.switch_base_products(tasks)
    assert ui.solver.tasks == []
    assert [task.time for task in tasks] == original
    assert events[-1] == ("change", "room_2_2")


def test_future_and_failed_switches_do_not_join_due_batch(batch):
    ui = batch
    tasks = switches(ui, 3)
    tasks[1].time += timedelta(minutes=20)
    tasks[2].execution_failure = {"reason": "等待新观测"}
    deadline = order(ui, 4 * 60)
    ui.scheduling.protect_priority_tasks(ui.solver.tasks, time_now=ui.clock.now())
    assert ui.solver.tasks[0] is tasks[0]
    assert ui.solver.tasks.index(tasks[1]) > ui.solver.tasks.index(deadline)
    assert ui.solver.tasks[-1] is tasks[2]
