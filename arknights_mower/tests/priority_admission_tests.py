"""Trade orders and enabled mastery handoffs share admission guarantees."""

import copy
from datetime import datetime, timedelta
from unittest.mock import MagicMock

import pytest

from arknights_mower.tests import order_admission_tests as room_fixtures
from arknights_mower.utils import config, operation_timing
from arknights_mower.utils.dorm_candidates import dorm_task_reservations
from arknights_mower.utils.scheduler_task import (
    NewsChecker,
    SchedulerTask,
    TaskTypes,
    defer_dorm_before_priority_task,
    estimate_task_duration,
    logger,
    protect_priority_tasks,
    scheduling,
)

NOW = datetime(2026, 10, 8, 12)
CRITICAL_TYPES = [TaskTypes.RUN_ORDER, TaskTypes.SWAP_SUPPORT]


@pytest.fixture(autouse=True)
def offline_admission(monkeypatch):
    monkeypatch.setattr(config.conf, "enable_mastery", True)
    monkeypatch.setattr(config.conf.run_order_grandet_mode, "enable", False)
    monkeypatch.setattr(NewsChecker, "get_update_time", lambda: (None, None))
    monkeypatch.setattr(NewsChecker, "get_maintenance", lambda: None)
    monkeypatch.setattr(operation_timing, "_work_durations", {})
    monkeypatch.setattr(operation_timing, "_dorm_durations", {})


def task(kind, seconds=0, plan=None, **kwargs):
    return SchedulerTask(NOW + timedelta(seconds=seconds), plan or {}, kind, **kwargs)


@pytest.mark.parametrize("kind", CRITICAL_TYPES)
@pytest.mark.parametrize("dispatch", [scheduling, protect_priority_tasks])
def test_observed_slow_work_yields_at_both_dispatch_entries(kind, dispatch):
    operation_timing._work_durations["room_1_1"] = [180]
    work = task(TaskTypes.SHIFT_ON, plan={"room_1_1": ["A"]})
    critical = task(kind, 180)
    tasks = [work, critical]
    dispatch(tasks, time_now=NOW)
    assert tasks == [critical, work]
    assert work.time == critical.time + timedelta(seconds=1)
    assert critical.time == NOW + timedelta(seconds=180)


@pytest.mark.parametrize("kind", CRITICAL_TYPES)
def test_independent_rooms_split_and_keep_actual_occupancy(kind):
    data = room_fixtures.TestSchedulingRoomPlans().make_op_data(
        {"room_1_1": ["A"], "room_1_2": ["B"]}, targets=("C", "D")
    )
    work = task(TaskTypes.SHIFT_ON, plan={"room_1_1": ["C"], "room_1_2": ["D"]})
    critical = task(kind, 85)
    tasks = [work, critical]
    for _ in range(3):
        protect_priority_tasks(tasks, time_now=NOW, op_data=data)
        assert len(tasks) == 3
        assert tasks[:2] == [work, critical]
        assert work.plan == {"room_1_1": ["C"]}
        assert tasks[2].plan == {"room_1_2": ["D"]}
        assert tasks[2].time == critical.time + timedelta(seconds=1)
        assert data.get_current_room("room_1_1") == ["A"]
    tasks[2].plan["room_1_2"][0] = "B"
    assert work.plan == {"room_1_1": ["C"]}


@pytest.mark.parametrize("kind", CRITICAL_TYPES)
@pytest.mark.parametrize("binding", ["move", "group", "phase", "unknown"])
def test_dependent_or_unobserved_rooms_remain_atomic(kind, binding):
    data = room_fixtures.TestSchedulingRoomPlans().make_op_data(
        {"room_1_1": ["A"], "room_1_2": ["B"]}, targets=("C", "D")
    )
    work = task(TaskTypes.SHIFT_ON, plan={"room_1_1": ["C"], "room_1_2": ["D"]})
    if binding == "move":
        work.plan = {"room_1_1": ["B"], "room_1_2": ["A"]}
    elif binding == "group":
        data.operators["C"].group_bindings = [{"group": "shared"}]
        data.operators["D"].group = "shared"
    elif binding == "phase":
        work.return_window = {"deadline": NOW + timedelta(hours=1)}
    else:
        data.operators["A"].current_room = ""
    original = copy.deepcopy(work.plan)
    critical = task(kind, 85)
    tasks = [work, critical]
    scheduling(tasks, time_now=NOW, op_data=data)
    assert tasks == [critical, work]
    assert work.plan == original


@pytest.mark.parametrize("kind", CRITICAL_TYPES)
@pytest.mark.parametrize(
    "plan,seconds,admitted",
    [
        ({"room_1_1": ["A"]}, 69, False),
        ({"room_1_1": ["A"]}, 70, True),
        ({"room_1_1": ["A"]}, 71, True),
        ({"dormitory_1": ["A"]}, 130, False),
        ({"dormitory_1": ["A"]}, 131, True),
        (
            {"room_1_1": ["A"], "dormitory_1": ["B"], "dormitory_2": ["C"]},
            235,
            False,
        ),
        (
            {"room_1_1": ["A"], "dormitory_1": ["B"], "dormitory_2": ["C"]},
            236,
            True,
        ),
    ],
)
def test_work_and_mixed_dorm_budget_boundaries(kind, plan, seconds, admitted):
    work = task(TaskTypes.SHIFT_ON, plan=copy.deepcopy(plan))
    critical = task(kind, seconds)
    tasks = [work, critical]
    scheduling(tasks, time_now=NOW)
    assert (tasks[0] is work) == admitted
    assert work.time == (NOW if admitted else critical.time + timedelta(seconds=1))
    assert work.plan == plan


@pytest.fixture
def overview_data(monkeypatch):
    from arknights_mower.utils.operators import Operators
    from arknights_mower.utils.plan import Plan, PlanConfig

    monkeypatch.setattr(config.conf, "test_mood_calculation", True)
    rooms = room_fixtures.TestSchedulingRoomPlans().make_op_data(
        {"contact": ["A"], "dormitory_1": ["B"]}, targets=("C", "D")
    )
    data = Operators(
        {"default_plan": Plan(rooms.plan, PlanConfig("", "", "")), "backup_plans": []}
    )
    data.operators = rooms.operators
    data.overview_rooms.update(data.plan)
    return data


@pytest.mark.parametrize("kind", CRITICAL_TYPES)
@pytest.mark.parametrize(
    "room,seconds,admitted",
    [
        ("contact", 54, False),
        ("contact", 55, True),
        ("dormitory_1", 105, False),
        ("dormitory_1", 106, True),
    ],
)
def test_overview_keeps_priority_margin(overview_data, kind, room, seconds, admitted):
    work = task(TaskTypes.SHIFT_ON, plan={room: ["C"]})
    critical = task(kind, seconds)
    tasks = [work, critical]
    scheduling(tasks, time_now=NOW, op_data=overview_data)
    assert (tasks[0] is work) == admitted
    assert critical.time == NOW + timedelta(seconds=seconds)


@pytest.mark.parametrize("calculated", [False, True])
def test_overview_budget_requires_a_successful_read_for_each_room(
    overview_data, monkeypatch, calculated
):
    monkeypatch.setattr(config.conf, "test_mood_calculation", calculated)
    work = task(TaskTypes.SHIFT_OFF, plan={"contact": ["C"], "dormitory_1": ["D"]})
    overview_data.overview_rooms.clear()
    assert estimate_task_duration(work, op_data=overview_data) == timedelta(seconds=115)
    overview_data.overview_rooms.add("contact")
    assert estimate_task_duration(work, op_data=overview_data) == timedelta(seconds=100)


def test_overview_mixed_plan_keeps_slow_samples_and_overrides(overview_data):
    work = task(TaskTypes.SHIFT_OFF, plan={"contact": ["C"], "dormitory_1": ["D"]})
    assert estimate_task_duration(work, op_data=overview_data) == timedelta(seconds=75)
    assert estimate_task_duration(work, 0.75, overview_data) == timedelta(seconds=105)
    work.plan["contact"] = ["A"]
    assert estimate_task_duration(work, op_data=overview_data) == timedelta(seconds=60)
    work.plan["contact"] = ["C"]
    operation_timing._work_durations["contact"] = [80]
    operation_timing._dorm_durations[("dormitory_1", False)] = [70]
    assert estimate_task_duration(work, op_data=overview_data) == timedelta(seconds=220)


@pytest.mark.parametrize(
    "kind", [TaskTypes.RUN_ORDER, TaskTypes.SWAP_SUPPORT, TaskTypes.WORKSHOP]
)
def test_overview_keeps_special_room_budgets(overview_data, kind):
    work = task(kind, plan={"contact": ["C"], "dormitory_1": ["D"]})
    assert estimate_task_duration(work, op_data=overview_data) == timedelta(seconds=115)


@pytest.mark.parametrize(
    "flag", ["strict_mood_limit", "emergency_staffing", "emergency_takeover"]
)
def test_overview_keeps_protected_budgets(overview_data, flag):
    work = task(TaskTypes.SHIFT_OFF, plan={"contact": ["C"], "dormitory_1": ["D"]})
    setattr(work, flag, True)
    assert estimate_task_duration(work, op_data=overview_data) == timedelta(seconds=115)


def test_overview_retry_keeps_room_budget_at_dispatch(overview_data):
    from arknights_mower.solvers.base_schedule import BaseSchedulerSolver

    solver = object.__new__(BaseSchedulerSolver)
    solver.op_data = overview_data
    work = solver.task = task(
        TaskTypes.SHIFT_ON, plan={"contact": ["C"], "train": ["D"]}
    )
    assert solver._arrangement_room_budget("contact", work.plan) == timedelta(
        seconds=40
    )
    assert solver._arrangement_room_budget("train", work.plan) == timedelta(seconds=55)
    work.arrangement_retry_room = "contact"
    assert solver._arrangement_room_budget("contact", work.plan) == timedelta(
        seconds=55
    )
    assert estimate_task_duration(work, op_data=overview_data) == timedelta(seconds=100)
    assert set(work.plan) == {"contact", "train"}


@pytest.mark.parametrize("kind", CRITICAL_TYPES)
@pytest.mark.parametrize("seconds,admitted", [(169, False), (170, True)])
def test_future_waiting_counts_before_work(kind, seconds, admitted):
    work = task(TaskTypes.SHIFT_ON, 100, {"room_1_1": ["A"]})
    critical = task(kind, seconds)
    tasks = [work, critical]
    scheduling(tasks, time_now=NOW)
    assert (tasks[0] is work) == admitted


@pytest.mark.parametrize("kind", CRITICAL_TYPES)
def test_cumulative_work_retains_only_the_executable_prefix(kind):
    work = [task(TaskTypes.SHIFT_ON, plan={f"room_1_{i}": [f"A{i}"]}) for i in range(3)]
    critical = task(kind, 179)
    tasks = work + [critical]
    for _ in range(3):
        scheduling(tasks, time_now=NOW)
        assert tasks == [work[0], work[1], critical, work[2]]
        assert [t.time for t in work[:2]] == [NOW, NOW]
        assert work[2].time == critical.time + timedelta(seconds=1)


@pytest.mark.parametrize("kind", CRITICAL_TYPES)
@pytest.mark.parametrize("seconds,admitted", [(150, False), (194, False), (195, True)])
def test_workshop_batch_is_admitted_or_deferred_in_full(kind, seconds, admitted):
    jobs = [task(TaskTypes.WORKSHOP, meta_data=f"A{i}") for i in range(3)]
    critical = task(kind, seconds)
    tasks = jobs + [critical]
    for _ in range(3):
        scheduling(tasks, time_now=NOW)
        assert tasks == (jobs + [critical] if admitted else [critical] + jobs)
        assert [job.meta_data for job in jobs] == [f"A{i}" for i in range(3)]
        assert [job.time for job in jobs] == (
            [NOW] * 3
            if admitted
            else [critical.time + timedelta(seconds=i) for i in range(1, 4)]
        )


@pytest.mark.parametrize("kind", CRITICAL_TYPES)
def test_workshop_batch_includes_waiting_intervening_dorm_and_keeps_work_prefix(kind):
    prefix = task(TaskTypes.SHIFT_ON, plan={"room_1_1": ["A"]})
    first = task(TaskTypes.WORKSHOP)
    dorm = task(TaskTypes.RE_ORDER, 100, {"dormitory_1": ["B"]})
    last = task(TaskTypes.WORKSHOP, 100)
    critical = task(kind, 240)
    tasks = [prefix, first, dorm, last, critical]
    scheduling(tasks, time_now=NOW)
    assert tasks == [prefix, critical, first, dorm, last]
    assert prefix.time == NOW
    assert [t.time for t in [first, dorm, last]] == [
        critical.time + timedelta(seconds=i) for i in range(1, 4)
    ]


@pytest.mark.parametrize("kind", CRITICAL_TYPES)
@pytest.mark.parametrize("seconds,admitted", [(274, False), (275, True)])
def test_workshop_batch_counts_future_start_waiting(kind, seconds, admitted):
    jobs = [task(TaskTypes.WORKSHOP), task(TaskTypes.WORKSHOP, 200)]
    critical = task(kind, seconds)
    tasks = jobs + [critical]
    scheduling(tasks, time_now=NOW)
    assert tasks == (jobs + [critical] if admitted else [critical] + jobs)
    assert jobs[0].time == (NOW if admitted else critical.time + timedelta(seconds=1))


@pytest.mark.parametrize("kind", CRITICAL_TYPES)
def test_deferred_workshop_backlog_is_rechecked_at_later_critical_task(kind):
    jobs = [task(TaskTypes.WORKSHOP, meta_data=f"A{i}") for i in range(3)]
    first, second = task(kind, 90), task(kind, 120)
    tasks = jobs + [first, second]
    for _ in range(3):
        scheduling(tasks, time_now=NOW)
        assert tasks == [first, second] + jobs
        assert [job.time for job in jobs] == [
            second.time + timedelta(seconds=i) for i in range(1, 4)
        ]


@pytest.mark.parametrize("previous_kind", CRITICAL_TYPES)
@pytest.mark.parametrize("kind", CRITICAL_TYPES)
def test_prior_critical_operation_consumes_time_before_later_critical_task(
    previous_kind, kind
):
    previous = task(previous_kind)
    work = task(TaskTypes.SHIFT_ON, 1, {"room_1_1": ["A"]})
    critical = task(kind, 120)
    tasks = [previous, work, critical]
    scheduling(tasks, time_now=NOW)
    assert tasks == [previous, critical, work]
    assert work.time == critical.time + timedelta(seconds=1)


@pytest.mark.parametrize(
    "kind,seconds", [(TaskTypes.RUN_ORDER, 140), (TaskTypes.SWAP_SUPPORT, 110)]
)
def test_prior_critical_task_invalidates_occupancy_projection(kind, seconds):
    data = room_fixtures.TestSchedulingRoomPlans().make_op_data({"room_1_1": ["A"]})
    previous = task(kind)
    work = task(TaskTypes.SHIFT_ON, 1, {"room_1_1": ["A"]})
    critical = task(TaskTypes.SWAP_SUPPORT, seconds)
    tasks = [previous, work, critical]
    scheduling(tasks, time_now=NOW, op_data=data)
    assert tasks == [previous, critical, work]
    assert data.get_current_room("room_1_1") == ["A"]


def test_observed_slow_training_room_reserves_the_handoff_operation():
    operation_timing._work_durations["train"] = [180]
    swap = task(TaskTypes.SWAP_SUPPORT, plan={"train": ["A"]})
    work = task(TaskTypes.SHIFT_ON, 1, {"room_1_1": ["B"]})
    critical = task(TaskTypes.RUN_ORDER, 250)
    tasks = [swap, work, critical]
    scheduling(tasks, time_now=NOW)
    assert tasks == [swap, critical, work]
    assert swap.time == NOW


def test_disabled_mastery_does_not_add_a_deadline():
    config.conf.enable_mastery = False
    operation_timing._work_durations["room_1_1"] = [180]
    work = task(TaskTypes.SHIFT_ON, plan={"room_1_1": ["A"]})
    stale = task(TaskTypes.SWAP_SUPPORT, 180)
    tasks = [work, stale]
    scheduling(tasks, time_now=NOW)
    assert tasks == [work, stale]
    assert work.time == NOW


@pytest.mark.parametrize("kind", CRITICAL_TYPES)
def test_strict_release_and_fill_phase_are_preserved(kind):
    release = task(TaskTypes.RELEASE_DORM, plan={"dormitory_1": ["Free"]})
    release.strict_mood_limit = True
    fill = task(TaskTypes.FILL_DORM, plan={"dormitory_2": ["A"]})
    fill.dorm_fill_plan = copy.deepcopy(fill.plan)
    critical = task(kind, 120)
    tasks = [release, fill, critical]
    scheduling(tasks, time_now=NOW)
    assert any(t is release for t in tasks)
    assert release.time <= NOW
    assert any(t is fill for t in tasks)
    assert fill.time > critical.time
    assert fill.plan == fill.dorm_fill_plan == {"dormitory_2": ["A"]}


@pytest.mark.parametrize("dispatch", [scheduling, protect_priority_tasks])
@pytest.mark.parametrize(
    "plan", [{"room_1_1": ["A"]}, {"room_1_1": ["A"], "dormitory_1": ["B"]}]
)
def test_future_work_waits_for_run_order_window(dispatch, plan, monkeypatch):
    work = task(TaskTypes.SHIFT_ON, 1190, copy.deepcopy(plan))
    order = task(TaskTypes.RUN_ORDER, 1200)
    tasks = [work, order]
    info = []
    monkeypatch.setattr(logger, "info", lambda *args: info.append(args))

    for seconds in (0, 300, 599):
        dispatch(tasks, time_now=NOW + timedelta(seconds=seconds))
        assert tasks == [work, order]
        assert work.time == NOW + timedelta(seconds=1190)
        assert work.plan == plan
    assert not info

    dispatch(tasks, time_now=NOW + timedelta(seconds=600))
    assert tasks == [order, work]
    assert work.time == order.time + timedelta(seconds=1)
    assert work.plan == plan
    assert not info


@pytest.mark.parametrize("dispatch", [scheduling, protect_priority_tasks])
def test_distant_mastery_still_protects_future_work(dispatch):
    work = task(TaskTypes.SHIFT_ON, 1190, {"room_1_1": ["A"]})
    swap = task(TaskTypes.SWAP_SUPPORT, 1200)
    tasks = [work, swap]
    dispatch(tasks, time_now=NOW)
    assert tasks == [swap, work]
    assert work.time == swap.time + timedelta(seconds=1)


@pytest.mark.parametrize("dispatch", [scheduling, protect_priority_tasks])
def test_dorm_forecast_rebuilding_does_not_repeat_info_or_defer_work(
    dispatch, monkeypatch
):
    info, debug = [], []
    monkeypatch.setattr(logger, "info", lambda *args: info.append(args))
    monkeypatch.setattr(logger, "debug", lambda *args: debug.append(args))
    # 实例中的 9.1 秒来自未来清退与跑单间隔扣去一分钟，并非当前剩余时间。
    original_time = datetime(2026, 10, 9, 1, 37, 6, 136646)
    order_time = datetime(2026, 10, 9, 1, 38, 15, 262450)
    data = room_fixtures.TestSchedulingRoomPlans().make_op_data(
        {"dormitory_3": ["M1", "M2", "幽灵鲨", "M3", "M4"], "room_1_2": ["B"]},
        targets=("A",),
    )
    for now in (
        datetime(2026, 10, 9, 0, 23, 43),
        datetime(2026, 10, 9, 0, 24, 7),
        datetime(2026, 10, 9, 0, 24, 35),
    ):
        dorm = SchedulerTask(
            original_time,
            {"dormitory_3": ["Current", "Current", "Free", "Current", "Current"]},
            TaskTypes.RELEASE_DORM,
            meta_data="幽灵鲨",
        )
        work = SchedulerTask(original_time + timedelta(seconds=1), {"room_1_2": ["A"]})
        order = SchedulerTask(order_time, task_type=TaskTypes.RUN_ORDER)
        tasks = [dorm, work, order]
        for _ in range(2):
            dispatch(tasks, time_now=now, op_data=data)
            assert tasks == [work, order, dorm]
            assert dorm.time == order_time + timedelta(seconds=1)
            assert work.time == original_time + timedelta(seconds=1)
    assert not info
    forecasts = [args for args in debug if args[0].startswith("宿舍提前规划")]
    assert len(forecasts) == 3
    assert all(args[1:3] == ("dormitory_3", "幽灵鲨") for args in forecasts)
    assert all(args[3] == original_time and args[5] == order_time for args in forecasts)


@pytest.mark.parametrize("dispatch", [scheduling, protect_priority_tasks])
@pytest.mark.parametrize("kind", [TaskTypes.NOT_SPECIFIC, TaskTypes.RE_ORDER])
@pytest.mark.parametrize("same_time", [False, True])
def test_future_dorm_deferrals_preserve_arrangement_order(dispatch, kind, same_time):
    plans = [{"dormitory_1": ["Current", "Current", name]} for name in ("A", "B", "C")]
    dorms = [
        task(kind, 1140 + (0 if same_time else index), copy.deepcopy(plan))
        for index, plan in enumerate(plans)
    ]
    work = task(TaskTypes.SHIFT_ON, 1150, {"room_1_1": ["Current"]})
    order = task(TaskTypes.RUN_ORDER, 1200)
    tasks = dorms + [work, order]

    for seconds in (0, 0, 600):
        dispatch(tasks, time_now=NOW + timedelta(seconds=seconds))
        assert tasks == [work, order] + dorms
        assert [dorm.time for dorm in dorms] == [order.time + timedelta(seconds=1)] * 3
        assert [dorm.plan for dorm in dorms] == plans
        assert work.time == NOW + timedelta(seconds=1150)
        # 同一槽位按原顺序完成安排，最终驻员仍为最后指定的 C。
        assert tasks[-1].plan["dormitory_1"][2] == "C"


@pytest.mark.parametrize("dispatch", [scheduling, protect_priority_tasks])
def test_future_dorm_deferrals_preserve_order_across_later_run_orders(dispatch):
    dorms = [
        task(TaskTypes.NOT_SPECIFIC, 1140 + index, {"dormitory_1": [name]})
        for index, name in enumerate(("A", "B", "C"))
    ]
    orders = [task(TaskTypes.RUN_ORDER, seconds) for seconds in (1200, 1260)]
    tasks = dorms + orders

    for _ in range(3):
        dispatch(tasks, time_now=NOW)
        assert tasks == orders + dorms
        assert [dorm.time for dorm in dorms] == [
            orders[-1].time + timedelta(seconds=1)
        ] * 3


@pytest.mark.parametrize("dispatch", [scheduling, protect_priority_tasks])
def test_future_dorm_deferrals_do_not_pass_a_later_arrangement(dispatch):
    first = task(TaskTypes.NOT_SPECIFIC, 1140, {"dormitory_1": ["A"]})
    second = task(TaskTypes.NOT_SPECIFIC, 1141, {"dormitory_1": ["B"]})
    order = task(TaskTypes.RUN_ORDER, 1200)
    last = task(TaskTypes.NOT_SPECIFIC, 1201, {"dormitory_1": ["C"]})
    tasks = [first, second, order, last]

    for _ in range(3):
        dispatch(tasks, time_now=NOW)
        assert tasks == [order, first, second, last]
        assert last.time == NOW + timedelta(seconds=1201)
        assert tasks[-1].plan["dormitory_1"] == ["C"]


@pytest.mark.parametrize("dispatch", [scheduling, protect_priority_tasks])
@pytest.mark.parametrize("observed", [False, True])
def test_future_dorm_and_return_preserve_final_work_occupancy(dispatch, observed):
    data = room_fixtures.TestSchedulingRoomPlans().make_op_data(
        {"dormitory_1": ["B"], "room_1_1": ["A"]}
    )
    dorm = task(TaskTypes.NOT_SPECIFIC, 1140, {"dormitory_1": ["A"]})
    work = task(TaskTypes.SHIFT_ON, 1150, {"room_1_1": ["A"]})
    order = task(TaskTypes.RUN_ORDER, 1200)
    tasks = [dorm, work, order]

    for seconds in (0, 0, 600):
        dispatch(
            tasks,
            time_now=NOW + timedelta(seconds=seconds),
            op_data=data if observed else None,
        )
        assert tasks == [order, dorm, work]
        assert dorm.time <= work.time
        final = data.project_arrangements([pending.plan for pending in tasks])
        assert final.operators["A"].current_room == "room_1_1"
        assert data.get_current_room("dormitory_1") == ["B"]
        assert data.get_current_room("room_1_1") == ["A"]


@pytest.mark.parametrize("dispatch", [scheduling, protect_priority_tasks])
@pytest.mark.parametrize(
    "dependency", ["displaced", "group", "binding", "phase", "unknown", "free"]
)
def test_future_dorm_deferral_keeps_unproven_followups(dispatch, dependency):
    data = room_fixtures.TestSchedulingRoomPlans().make_op_data(
        {"dormitory_1": ["B"], "room_1_1": ["C"]}, targets=("A", "D")
    )
    dorm = task(TaskTypes.NOT_SPECIFIC, 1140, {"dormitory_1": ["A"]})
    work = task(TaskTypes.SHIFT_ON, 1150, {"room_1_1": ["D"]})
    if dependency == "displaced":
        work.plan = {"room_1_1": ["B"]}
    elif dependency == "group":
        data.operators["A"].group = data.operators["D"].group = "shared"
    elif dependency == "binding":
        data.operators["A"].group_bindings = [{"group": "shared"}]
        data.operators["D"].group = "shared"
    elif dependency == "phase":
        work.return_window = {"deadline": NOW + timedelta(hours=1)}
    elif dependency == "free":
        dorm.plan = {"dormitory_1": ["Free"]}
    else:
        data.operators["C"].current_room = ""
    order = task(TaskTypes.RUN_ORDER, 1200)
    tasks = [dorm, work, order]
    for _ in range(3):
        dispatch(tasks, time_now=NOW, op_data=data)
        assert tasks == [order, dorm, work]
        assert dorm.time <= work.time


@pytest.mark.parametrize("dispatch", [scheduling, protect_priority_tasks])
def test_future_dorm_deferral_keeps_transitive_dependencies_and_independent_work(
    dispatch,
):
    data = room_fixtures.TestSchedulingRoomPlans().make_op_data(
        {"dormitory_1": ["A"], "room_1_1": ["B"], "room_1_2": ["C"]},
        targets=("D", "E"),
    )
    dorm = task(TaskTypes.NOT_SPECIFIC, 1140, {"dormitory_1": ["B"]})
    unrelated = task(TaskTypes.SHIFT_ON, 1141, {"room_1_2": ["D"]})
    middle = task(TaskTypes.SHIFT_ON, 1142, {"room_1_1": ["A"]})
    last = task(TaskTypes.SHIFT_ON, 1143, {"room_1_1": ["E"]})
    order = task(TaskTypes.RUN_ORDER, 1200)
    tasks = [dorm, unrelated, middle, last, order]
    for _ in range(3):
        dispatch(tasks, time_now=NOW, op_data=data)
        assert tasks == [unrelated, order, dorm, middle, last]
        assert unrelated.time == NOW + timedelta(seconds=1141)
        assert dorm.time <= middle.time <= last.time


@pytest.mark.parametrize("dispatch", [scheduling, protect_priority_tasks])
def test_future_dorm_dependency_preserves_adjusted_followup(dispatch):
    dorm = task(TaskTypes.NOT_SPECIFIC, 1140, {"dormitory_1": ["A"]})
    work = task(TaskTypes.SHIFT_ON, 1150, {"room_1_1": ["A"]}, adjusted=True)
    order = task(TaskTypes.RUN_ORDER, 1200)
    tasks = [dorm, work, order]
    dispatch(tasks, time_now=NOW)
    assert tasks == [dorm, work, order]
    assert dorm.time == NOW + timedelta(seconds=1140)
    assert work.time == NOW + timedelta(seconds=1150)


@pytest.mark.parametrize("dispatch", [scheduling, protect_priority_tasks])
def test_future_unchanged_dorm_retains_the_deferral_anchor(dispatch):
    dorm = task(TaskTypes.NOT_SPECIFIC, 1140, {"dormitory_1": ["Current"]})
    work = task(TaskTypes.SHIFT_ON, 1150, {"room_1_1": ["A"]})
    order = task(TaskTypes.RUN_ORDER, 1200)
    tasks = [dorm, work, order]
    dispatch(tasks, time_now=NOW)
    assert tasks == [order, dorm, work]


@pytest.mark.parametrize("seconds", [0, 1])
def test_due_deferral_logs_info_and_future_deferral_logs_debug(seconds, monkeypatch):
    info, debug = [], []
    monkeypatch.setattr(logger, "info", lambda *args: info.append(args))
    monkeypatch.setattr(logger, "debug", lambda *args: debug.append(args))
    work = task(TaskTypes.SHIFT_ON, seconds, {"room_1_1": ["A"]})
    order = task(TaskTypes.RUN_ORDER, 60)
    tasks = [work, order]
    scheduling(tasks, time_now=NOW)
    assert tasks == [order, work]
    messages = [
        args for args in (info if seconds == 0 else debug) if "预计耗时" in args[0]
    ]
    assert len(messages) == 1
    assert messages[0][1:4] == ("上班", "room_1_1", NOW + timedelta(seconds=seconds))
    assert messages[0][-1] == order.time
    assert not any("预计耗时" in args[0] for args in (debug if seconds == 0 else info))


def test_future_workshop_batch_waits_for_run_order_window():
    jobs = [task(TaskTypes.WORKSHOP, 1190, meta_data=f"A{i}") for i in range(3)]
    order = task(TaskTypes.RUN_ORDER, 1200)
    tasks = jobs + [order]
    scheduling(tasks, time_now=NOW)
    assert tasks == jobs + [order]
    assert [job.time for job in jobs] == [NOW + timedelta(seconds=1190)] * 3
    scheduling(tasks, time_now=NOW + timedelta(minutes=10))
    assert tasks == [order] + jobs
    assert [job.time for job in jobs] == [
        order.time + timedelta(seconds=i) for i in range(1, 4)
    ]


def test_runtime_dorm_recheck_keeps_info(monkeypatch):
    info = []
    monkeypatch.setattr(logger, "info", lambda *args: info.append(args))
    dorm = task(TaskTypes.RELEASE_DORM, plan={"dormitory_3": ["Current", "Free"]})
    order = task(TaskTypes.RUN_ORDER, 100)
    assert defer_dorm_before_priority_task(
        dorm, [dorm, order], "dormitory_3", time_now=NOW
    )
    assert dorm.time == order.time + timedelta(seconds=1)
    assert len(info) == 1
    assert "dormitory_3" in info[0][0] and "跑单" in info[0][0]


def waiting_run_orders(restore_seconds=0, insertion_seconds=0):
    data = room_fixtures.TestSchedulingRoomPlans().make_op_data(
        {"room_1_1": ["但书"], "room_1_2": ["图耶"]}, targets=("B", "C")
    )
    restore = task(TaskTypes.RUN_ORDER, restore_seconds, {"room_1_1": ["图耶"]})
    restore.run_order_original_roster = copy.deepcopy(restore.plan)
    restore.run_order_restore_pending = True
    insertion = task(
        TaskTypes.RUN_ORDER,
        insertion_seconds,
        {"room_2_1": ["但书"]},
        meta_data="room_2_1",
    )
    return data, restore, insertion


@pytest.mark.parametrize("dispatch", [scheduling, protect_priority_tasks])
def test_waiting_orders_keep_state_without_delaying_work_or_mastery(dispatch):
    config.conf.run_order_grandet_mode.enable = True
    data, restore, insertion = waiting_run_orders(120, 180)
    work = task(TaskTypes.SHIFT_ON, 60, {"room_1_2": ["B"]})
    handoff = task(TaskTypes.SWAP_SUPPORT, 240, {"train": ["C"]})
    tasks = [restore, work, insertion, handoff]
    original_states = [copy.deepcopy(vars(t)) for t in (restore, insertion)]
    original_reservations = dorm_task_reservations(data, [restore, insertion])

    for _ in range(3):
        assert dispatch(tasks, time_now=NOW, op_data=data) is None
        assert work.time == NOW + timedelta(seconds=60)
        assert handoff.time == NOW + timedelta(seconds=240)
        assert not getattr(handoff, "advance_support_swap", False)
        for waiting, original in zip((restore, insertion), original_states):
            assert any(t is waiting for t in tasks)
            assert vars(waiting) == original
        assert (
            dorm_task_reservations(data, [restore, insertion]) == original_reservations
        )
        assert "图耶" in original_reservations[0]
        assert data.operators["图耶"].current_room == "room_1_2"


@pytest.mark.parametrize("dispatch", [scheduling, protect_priority_tasks])
def test_waiting_orders_do_not_create_an_early_strict_release_window(dispatch):
    config.conf.run_order_grandet_mode.enable = True
    data, restore, insertion = waiting_run_orders(120, 180)
    release = task(
        TaskTypes.RELEASE_DORM,
        300,
        {"dormitory_1": ["Free"]},
        meta_data="红",
        strict_mood_limit=True,
    )
    tasks = [restore, insertion, release]

    for _ in range(3):
        dispatch(tasks, time_now=NOW, op_data=data)
        assert release.time == NOW + timedelta(seconds=210)
        assert release.mood_limit_deadline == NOW + timedelta(seconds=300)
        assert release.plan == {"dormitory_1": ["Free"]}
        assert restore.time == NOW + timedelta(seconds=120)
        assert insertion.time == NOW + timedelta(seconds=180)


@pytest.mark.parametrize("dispatch", [scheduling, protect_priority_tasks])
@pytest.mark.parametrize("actual_room", [None, "", "dormitory_1", "room_1_1"])
def test_ready_or_unobserved_restoration_retains_priority(dispatch, actual_room):
    data, restore, insertion = waiting_run_orders()
    if actual_room is not None:
        data.operators["图耶"]._current_room = actual_room
    work = task(TaskTypes.SELF_CORRECTION, -60, {"central": ["B"]})
    tasks = [work, insertion, restore]

    dispatch(tasks, time_now=NOW, op_data=None if actual_room is None else data)

    assert tasks[0] is restore
    assert work.time == NOW + timedelta(seconds=1)
    assert restore.plan == restore.run_order_original_roster == {"room_1_1": ["图耶"]}
    assert insertion.plan == {"room_2_1": ["但书"]}
    assert insertion.time == NOW
    assert not insertion.adjusted


def test_planned_worker_release_does_not_unlock_restoration_before_observation(
    monkeypatch,
):
    data, restore, insertion = waiting_run_orders(120, 180)
    work = task(TaskTypes.SHIFT_ON, 60, {"room_1_2": ["B"]})
    handoff = task(TaskTypes.SWAP_SUPPORT, 240, {"train": ["C"]})
    projected_workers = []
    project = data.project_arrangements

    def observe_projection(plans):
        projected = project(plans)
        projected_workers.append(projected.operators["图耶"].current_room)
        return projected

    monkeypatch.setattr(data, "project_arrangements", observe_projection)
    tasks = [restore, work, insertion, handoff]

    scheduling(tasks, time_now=NOW, op_data=data)

    assert "" in projected_workers
    assert data.operators["图耶"].current_room == "room_1_2"
    assert work.time == NOW + timedelta(seconds=60)
    assert restore.time == NOW + timedelta(seconds=120)
    assert insertion.time == NOW + timedelta(seconds=180)
    tasks.remove(work)
    data.operators["图耶"]._current_room = ""
    ordinary = task(TaskTypes.SELF_CORRECTION, 120, {"central": ["B"]})
    tasks.append(ordinary)

    scheduling(tasks, time_now=NOW + timedelta(seconds=120), op_data=data)

    assert tasks[0] is restore
    assert ordinary.time > restore.time
    assert restore.plan == restore.run_order_original_roster == {"room_1_1": ["图耶"]}
    assert insertion.time == NOW + timedelta(seconds=180)


@pytest.mark.parametrize("original_is_busy", [True, False])
def test_room_dispatch_dorm_guard_uses_executable_restoration(
    monkeypatch, original_is_busy
):
    from arknights_mower.solvers import base_schedule

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(base_schedule, "datetime", Clock)
    data, restore, insertion = waiting_run_orders(60, 90)
    if not original_is_busy:
        data.operators["图耶"]._current_room = ""
    dorm = task(TaskTypes.RE_ORDER, plan={"dormitory_1": ["B"]})
    solver = object.__new__(base_schedule.BaseSchedulerSolver)
    solver.task, solver.tasks, solver.op_data = dorm, [dorm, restore, insertion], data
    solver._emergency_frozen = MagicMock(return_value=False)
    solver._track_idle_dorm_shift = MagicMock()
    solver._finish_idle_dorm_shift = MagicMock()
    solver.preserve_resting_crafters = MagicMock()

    def arrange(new_plan, room, plan, **kwargs):
        del plan[room]
        return new_plan

    solver.agent_arrange_room = MagicMock(side_effect=arrange)

    completed = solver.agent_arrange(dorm.plan)

    if original_is_busy:
        assert completed is not False
        solver.agent_arrange_room.assert_called_once()
        assert dorm.plan == {}
        assert dorm.time == NOW
    else:
        assert completed is False
        solver.agent_arrange_room.assert_not_called()
        assert dorm.plan == {"dormitory_1": ["B"]}
        assert dorm.time == restore.time + timedelta(seconds=1)
    assert restore.plan == restore.run_order_original_roster == {"room_1_1": ["图耶"]}
    assert insertion.plan == {"room_2_1": ["但书"]}


@pytest.mark.parametrize("kind", CRITICAL_TYPES)
@pytest.mark.parametrize("dispatch", [scheduling, protect_priority_tasks])
@pytest.mark.parametrize("room", ["room_1_1", "dormitory_1"])
def test_reopened_execution_yields_by_order_without_rewriting(kind, dispatch, room):
    work = task(TaskTypes.SHIFT_ON, -600, {room: ["A"]})
    work.execution_retained = True
    critical = task(kind, 30)
    tasks = [work, critical]
    original = copy.deepcopy(vars(work))
    for _ in range(3):
        dispatch(tasks, time_now=NOW)
        assert len(tasks) == 2
        assert tasks[0] is critical and tasks[1] is work
        assert vars(work) == original
    tasks.remove(critical)
    dispatch(tasks, time_now=NOW)
    assert tasks == [work]
    assert tasks[0] is work
    assert vars(work) == original


@pytest.mark.parametrize("kind", CRITICAL_TYPES)
def test_runtime_dorm_recheck_resumes_only_unfinished_rooms(monkeypatch, kind):

    from arknights_mower.solvers import base_schedule

    class Clock(datetime):
        current = NOW

        @classmethod
        def now(cls, tz=None):
            return cls.current

    monkeypatch.setattr(base_schedule, "datetime", Clock)
    data = room_fixtures.TestSchedulingRoomPlans().make_op_data(
        {"dormitory_1": ["A"], "dormitory_2": ["B"]}, targets=("C", "D")
    )
    dorm = task(
        TaskTypes.RE_ORDER,
        plan={"dormitory_1": ["C"], "dormitory_2": ["D"]},
    )
    critical = task(
        kind, 180, meta_data="room_1_1" if kind == TaskTypes.RUN_ORDER else ""
    )
    solver = object.__new__(base_schedule.BaseSchedulerSolver)
    solver.task, solver.tasks, solver.op_data = dorm, [dorm, critical], data
    solver._emergency_frozen = MagicMock(return_value=False)
    solver._track_idle_dorm_shift = MagicMock()
    solver._finish_idle_dorm_shift = MagicMock()
    solver.preserve_resting_crafters = MagicMock()
    arranged = []

    def arrange(new_plan, room, plan, **kwargs):
        arranged.append((room, plan[room].copy()))
        del plan[room]
        Clock.current += timedelta(minutes=2)
        return new_plan

    solver.agent_arrange_room = MagicMock(side_effect=arrange)

    assert solver.agent_arrange(dorm.plan) is False
    assert arranged == [("dormitory_1", ["C"])]
    assert dorm.plan == {"dormitory_2": ["D"]}
    assert solver.tasks[0] is critical and solver.tasks[1] is dorm
    assert dorm.time == NOW
    assert critical.time == NOW + timedelta(seconds=180)

    solver.tasks.remove(critical)
    Clock.current = critical.time + timedelta(seconds=1)

    assert solver.agent_arrange(dorm.plan) is not False
    assert arranged == [("dormitory_1", ["C"]), ("dormitory_2", ["D"])]
    assert dorm.plan == {}
    assert solver.task is dorm and solver.tasks == [dorm]
    assert dorm.time == NOW


@pytest.mark.parametrize("kind", CRITICAL_TYPES)
def test_reopened_dorm_runtime_guard_preserves_time_and_releases_dependency(kind):
    work = task(TaskTypes.SHIFT_ON, -600, {"dormitory_1": ["A"]})
    work.execution_retained = True
    critical = task(kind, 30)
    tasks = [work, critical]
    original = copy.deepcopy(vars(work))
    assert defer_dorm_before_priority_task(work, tasks, "dormitory_1", NOW)
    assert tasks[0] is critical and tasks[1] is work
    assert vars(work) == original
    tasks.remove(critical)
    assert not defer_dorm_before_priority_task(work, tasks, "dormitory_1", NOW)
    assert vars(work) == original


@pytest.mark.parametrize("kind", CRITICAL_TYPES)
@pytest.mark.parametrize("overview,budget", [(True, 110), (False, 175)])
@pytest.mark.parametrize("spare", [0, 1])
def test_charge_reserves_original_roster_before_leaving_work(
    overview_data, kind, overview, budget, spare
):
    if not overview:
        overview_data.overview_rooms.clear()
    charge = task(
        TaskTypes.FIAMMETTA, plan={"dormitory_1": ["A", "菲亚梅塔"]}, meta_data="A"
    )
    assert estimate_task_duration(charge, op_data=overview_data) == timedelta(
        seconds=budget
    )
    critical = task(kind, budget + 60 + spare)
    tasks = [charge, critical]
    protect_priority_tasks(tasks, time_now=NOW, op_data=overview_data)
    assert tasks[0] is (charge if spare else critical)
    assert charge.plan == {"dormitory_1": ["A", "菲亚梅塔"]}
    assert overview_data.get_current_room("contact") == ["A"]


def test_charge_budget_uses_slow_rooms_and_only_remaining_work_after_exchange(
    overview_data,
):
    charge = task(
        TaskTypes.FIAMMETTA, plan={"dormitory_1": ["A", "菲亚梅塔"]}, meta_data="A"
    )
    operation_timing._work_durations["contact"] = [80]
    operation_timing._dorm_durations[("dormitory_1", False)] = [70]
    assert estimate_task_duration(charge, op_data=overview_data) == timedelta(
        seconds=319
    )
    restore = task(TaskTypes.FIAMMETTA, plan={"dormitory_1": ["B"], "contact": ["C"]})
    assert estimate_task_duration(restore, op_data=overview_data) == timedelta(
        seconds=220
    )
    restore.plan.pop("contact")
    assert estimate_task_duration(restore, op_data=overview_data) == timedelta(
        seconds=109
    )


def test_rescue_charge_budgets_observed_work_room(overview_data):
    charge = task(
        TaskTypes.FIAMMETTA, plan={"dormitory_1": ["A", "菲亚梅塔"]}, meta_data="A"
    )
    charge.fia_restore_actual_room = True
    overview_data.operators["A"]._current_room = "meeting"
    assert estimate_task_duration(charge, op_data=overview_data) == timedelta(
        seconds=125
    )
    assert estimate_task_duration(charge, 1.5, overview_data) == timedelta(seconds=270)


def test_saved_office_and_dorm_restoration_fits_before_order(overview_data):
    restore = task(TaskTypes.FIAMMETTA, plan={"dormitory_1": ["B"], "contact": ["C"]})
    order = task(TaskTypes.RUN_ORDER, 236.4)
    tasks = [restore, order]
    assert estimate_task_duration(restore, op_data=overview_data) == timedelta(
        seconds=75
    )
    protect_priority_tasks(tasks, time_now=NOW, op_data=overview_data)
    assert tasks == [restore, order]
    assert restore.time == NOW


@pytest.fixture
def active_base(monkeypatch):
    from types import SimpleNamespace

    from arknights_mower.utils.scene import Scene

    monkeypatch.setattr(config.conf, "run_order_delay", 3.25)
    monkeypatch.setattr(config.conf.run_order_grandet_mode, "enable", True)
    monkeypatch.setattr(config.conf.run_order_grandet_mode, "buffer_time", 8)
    monkeypatch.setattr(config.conf, "performance_mode", "auto")
    monkeypatch.setattr(config, "screenshot_avg", 125)
    monkeypatch.setattr(config, "operation_feedback_avg", 0)
    monkeypatch.setattr(config, "operation_feedback_mode", "xhigh")
    monkeypatch.setattr(config, "operation_failure_streak", 0)
    monkeypatch.setattr(config, "operation_feedback_cap", None)
    return SimpleNamespace(scene=Scene.INFRA_MAIN, capture_started_at=NOW)


def trade_order(seconds):
    return task(
        TaskTypes.RUN_ORDER, seconds, {"room_1_1": ["但书"]}, meta_data="room_1_1"
    )


@pytest.mark.parametrize("dispatch", [scheduling, protect_priority_tasks])
@pytest.mark.parametrize("spare", [0, 1])
def test_active_charge_keeps_ninety_seconds_to_completion(
    active_base, overview_data, dispatch, spare
):
    charge = task(
        TaskTypes.FIAMMETTA, plan={"dormitory_1": ["A", "菲亚梅塔"]}, meta_data="A"
    )
    order = trade_order(5 + spare)
    tasks = [charge, order]
    # 充能、办公室回岗和恢复宿舍共 110 秒。提前 195 秒唤醒。
    for _ in range(2):
        dispatch(tasks, time_now=NOW, op_data=overview_data, recog=active_base)
        assert tasks[0] is (charge if spare else order)
        assert order.time == NOW + timedelta(seconds=5 + spare)


@pytest.mark.parametrize(
    "case",
    [
        "cold",
        "loading",
        "stale",
        "lag",
        "slow_frame",
        "failed",
        "low",
        "network",
        "compensated",
        "drone",
        "collect",
        "adjusted",
        "restoring",
        "maintenance",
        "future",
        "product",
    ],
)
def test_active_base_never_borrows_startup_when_unavailable(
    active_base, monkeypatch, case
):
    from arknights_mower.utils.network_adaptation import get_network_adaptation
    from arknights_mower.utils.scene import Scene

    work = task(TaskTypes.SHIFT_ON, plan={"contact": ["A"]})
    order = trade_order(50)
    if case == "cold":
        active_base = None
    elif case == "loading":
        active_base.scene = Scene.STARTUP_LOADING
    elif case == "stale":
        active_base.capture_started_at -= timedelta(seconds=3)
    elif case == "lag":
        monkeypatch.setattr(config, "operation_feedback_avg", 2)
        monkeypatch.setattr(config, "operation_feedback_count", 10)
    elif case == "slow_frame":
        monkeypatch.setattr(config, "screenshot_avg", 750)
    elif case == "failed":
        monkeypatch.setattr(config, "operation_failure_streak", 1)
    elif case == "low":
        monkeypatch.setattr(config.conf, "performance_mode", "low")
    elif case == "network":
        get_network_adaptation(active_base).record(
            "CONNECTING", elapsed_seconds=5, base_seconds=8, observed_at=NOW
        )
    elif case == "compensated":
        order.run_order_network_timing = MagicMock()
    elif case == "drone":
        monkeypatch.setattr(config.conf.run_order_grandet_mode, "enable", False)
    elif case == "collect":
        order.run_order_collect_only = True
    elif case == "adjusted":
        order.adjusted = True
    elif case == "restoring":
        order.run_order_restore_pending = True
    elif case == "maintenance":
        order.maintenance_replacement_run = True
    elif case == "future":
        work.time += timedelta(seconds=1)
    elif case == "product":
        work.pending_product_targets = {"room_1_2": "作战记录"}
    tasks = [work, order]
    protect_priority_tasks(tasks, time_now=NOW, recog=active_base)
    assert tasks[0] is order


def test_active_base_protects_mastery_after_trade_entry(active_base):
    work = task(TaskTypes.SHIFT_ON, plan={"dormitory_1": ["A"]})
    order = trade_order(20)
    swap = task(TaskTypes.SWAP_SUPPORT, 110)
    tasks = [work, order, swap]
    protect_priority_tasks(tasks, time_now=NOW, recog=active_base)
    assert tasks.index(order) < tasks.index(work)
    assert swap.time == NOW and tasks[0] is swap


def test_active_base_preserves_larger_grandet_buffer(active_base, monkeypatch):
    monkeypatch.setattr(config.conf.run_order_grandet_mode, "buffer_time", 30)
    work = task(
        TaskTypes.FIAMMETTA, plan={"dormitory_1": ["A", "菲亚梅塔"]}, meta_data="A"
    )
    order = trade_order(90)
    tasks = [work, order]
    protect_priority_tasks(tasks, time_now=NOW, recog=active_base)
    assert tasks[0] is order


def test_active_base_rechecks_dorm_before_submission(
    active_base, monkeypatch, overview_data
):
    from arknights_mower.solvers import base_schedule

    class Clock(datetime):
        current = NOW

        @classmethod
        def now(cls, tz=None):
            return cls.current

    monkeypatch.setattr(base_schedule, "datetime", Clock)
    monkeypatch.setattr("arknights_mower.utils.scheduler_task.datetime", Clock)
    solver = object.__new__(base_schedule.BaseSchedulerSolver)
    solver.op_data = overview_data
    solver.recog = active_base
    work = solver.task = task(TaskTypes.SHIFT_ON, plan={"dormitory_1": ["C"]})
    order = trade_order(20)
    solver.tasks = [work, order]
    assert not solver._defer_arrangement_for_priority_task("dormitory_1", work.plan)
    assert not defer_dorm_before_priority_task(
        work, solver.tasks, "dormitory_1", NOW, overview_data, active_base
    )
    Clock.current = active_base.capture_started_at = NOW + timedelta(seconds=80)
    for _ in range(2):
        assert solver._defer_arrangement_for_priority_task("dormitory_1", work.plan)
        assert solver.tasks == [order, work]
        assert work.time == NOW and work.plan == {"dormitory_1": ["C"]}
    solver.tasks.remove(order)
    assert not solver._defer_arrangement_for_priority_task("dormitory_1", work.plan)


def test_active_base_also_respects_next_order(active_base):
    work = task(TaskTypes.SHIFT_ON, plan={"dormitory_1": ["A"]})
    first = trade_order(20)
    second = task(
        TaskTypes.RUN_ORDER, 110, {"room_2_1": ["但书"]}, meta_data="room_2_1"
    )
    tasks = [work, first, second]
    protect_priority_tasks(tasks, time_now=NOW, recog=active_base)
    assert tasks[0] is first
    assert first.time == NOW + timedelta(seconds=20)
    assert second.time == NOW + timedelta(seconds=110)


def test_overview_can_use_cached_frame_without_scene_recognition(active_base):
    from arknights_mower.tests.staffing_overview_tests import frame
    from arknights_mower.utils.scene import Scene

    active_base.scene = Scene.UNDEFINED
    active_base._img = frame("dorm")
    work = task(TaskTypes.SHIFT_ON, plan={"dormitory_1": ["A"]})
    order = trade_order(20)
    tasks = [work, order]
    protect_priority_tasks(tasks, time_now=NOW, recog=active_base)
    assert tasks[0] is work
    active_base._img = None
    protect_priority_tasks(tasks, time_now=NOW, recog=active_base)
    assert tasks[0] is order


@pytest.mark.parametrize("offset,allowed", [(0, True), (1, False)])
def test_active_work_preserves_exact_finish_rule(
    active_base, monkeypatch, offset, allowed
):
    # 直接进房换人 55 秒，距订单完成 145 秒时刚好留下 90 秒。
    monkeypatch.setattr(config.conf, "run_order_delay", 2)
    work = task(TaskTypes.SHIFT_ON, plan={"contact": ["A"]})
    order = trade_order(25 - offset)
    tasks = [work, order]
    protect_priority_tasks(tasks, time_now=NOW, recog=active_base)
    assert (tasks[0] is work) == allowed


def test_active_base_with_due_order_does_not_start_another_shift(active_base):
    work = task(TaskTypes.SHIFT_ON, -1, {"contact": ["A"]})
    order = trade_order(0)
    tasks = [work, order]
    protect_priority_tasks(tasks, time_now=NOW, recog=active_base)
    assert tasks[0] is order


@pytest.mark.parametrize("startup", [False, True])
def test_order_conflict_recheck_only_reuses_frame_for_live_queue(
    active_base, overview_data, monkeypatch, startup
):
    from arknights_mower.solvers.base_schedule import BaseSchedulerSolver

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr("arknights_mower.utils.scheduler_task.datetime", Clock)
    solver = object.__new__(BaseSchedulerSolver)
    solver.recog = active_base
    solver.op_data = overview_data
    work = task(TaskTypes.SHIFT_ON, plan={"dormitory_1": ["C"]})
    order = trade_order(20)
    tasks = [work, order]
    solver.tasks = [] if startup else tasks
    assert solver._adjust_run_orders(tasks, startup=startup)
    assert tasks[0] is (order if startup else work)


@pytest.mark.parametrize("reason", ["refresh", "direct", "due"])
def test_charge_rechecks_deadline_before_vacating_work(
    active_base, overview_data, monkeypatch, reason
):
    from arknights_mower.solvers import base_schedule
    from arknights_mower.solvers.staffing_overview import (
        OverviewFallbackDeferred,
        StaffingOverview,
    )

    class Clock(datetime):
        current = NOW

        @classmethod
        def now(cls, tz=None):
            return cls.current

    monkeypatch.setattr(base_schedule, "datetime", Clock)
    monkeypatch.setattr("arknights_mower.utils.scheduler_task.datetime", Clock)
    room = "dormitory_1"
    charge = task(TaskTypes.FIAMMETTA, plan={room: ["A", "菲亚梅塔"]}, meta_data="A")
    order = trade_order(6)
    solver = object.__new__(base_schedule.BaseSchedulerSolver)
    solver.task, solver.tasks = charge, [charge, order]
    solver.op_data, solver.recog = overview_data, active_base
    solver._fia_targets_all_full = MagicMock(return_value=False)
    solver._track_idle_dorm_shift = MagicMock()
    solver._finish_idle_dorm_shift = MagicMock()
    solver.enter_room = MagicMock()
    solver.agent_arrange_room = MagicMock(return_value={})
    solver._protect_priority_tasks()
    assert solver.tasks[0] is charge

    def refresh(names):
        assert names == ["A"]
        Clock.current += timedelta(seconds=6 if reason == "due" else 2)
        active_base.capture_started_at = Clock.current

    solver._refresh_fia_candidate_moods = MagicMock(side_effect=refresh)
    if reason == "direct":
        session = StaffingOverview(solver)
        session.pending_plan = charge.plan
        with pytest.raises(OverviewFallbackDeferred):
            session.enter_detail(room)
        assert room not in overview_data.overview_rooms
    else:
        assert solver.agent_arrange(charge.plan) is False
        solver._refresh_fia_candidate_moods.assert_called_once()
    solver.enter_room.assert_not_called()
    solver.agent_arrange_room.assert_not_called()
    assert solver.tasks == [order, charge]
    assert solver._unstarted_fia_charge(charge, charge.plan)
    assert overview_data.get_current_room("contact") == ["A"]

    solver.tasks.remove(order)
    Clock.current = charge.time + timedelta(minutes=4)
    solver._fia_targets_all_full.return_value = True
    assert solver.agent_arrange(charge.plan) is True
    solver.agent_arrange_room.assert_not_called()


@pytest.mark.parametrize("phase", ["submitted", "confirmed", "restoring"])
def test_started_exchange_and_restoration_do_not_yield(
    active_base, overview_data, phase
):
    from arknights_mower.solvers.base_schedule import BaseSchedulerSolver

    room = "dormitory_1"
    charge = task(TaskTypes.FIAMMETTA, plan={room: ["A", "菲亚梅塔"]}, meta_data="A")
    if phase == "submitted":
        charge.mood_physical_started = True
    elif phase == "confirmed":
        charge.fia_charge_confirmed = True
    else:
        charge.meta_data = ""
        charge.plan = {"contact": ["A"], room: ["B"]}
    solver = object.__new__(BaseSchedulerSolver)
    solver.task, solver.tasks = charge, [charge, trade_order(0)]
    solver.op_data, solver.recog = overview_data, active_base
    assert not solver._defer_arrangement_for_priority_task(room, charge.plan)
    assert not solver._defer_overview_fallback(room, charge.plan)


@pytest.mark.parametrize("case", ["due", "adjacent"])
@pytest.mark.parametrize("guard", ["room", "dorm"])
def test_next_room_respects_due_and_adjacent_orders(
    active_base, overview_data, monkeypatch, case, guard
):
    from arknights_mower.solvers import base_schedule

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(base_schedule, "datetime", Clock)
    monkeypatch.setattr("arknights_mower.utils.scheduler_task.datetime", Clock)
    solver = object.__new__(base_schedule.BaseSchedulerSolver)
    solver.op_data, solver.recog = overview_data, active_base
    room = "dormitory_1"
    work = solver.task = task(TaskTypes.SHIFT_ON, -1, {room: ["C"]})
    work.execution_retained = True
    first = trade_order(0 if case == "due" else 20)
    solver.tasks = [work, first]
    if case == "adjacent":
        second = task(
            TaskTypes.RUN_ORDER, 110, {"room_2_1": ["但书"]}, meta_data="room_2_1"
        )
        solver.tasks.insert(0, second)
    operation_timing._dorm_durations[(room, False)] = [50]
    for _ in range(2):
        if guard == "room":
            assert solver._defer_arrangement_for_priority_task(room, work.plan)
        else:
            assert defer_dorm_before_priority_task(
                work, solver.tasks, room, NOW, overview_data, active_base
            )
        assert solver.tasks.index(first) < solver.tasks.index(work)
        assert work.time == NOW - timedelta(seconds=1)
        assert work.plan == {room: ["C"]}
    solver.tasks[:] = [work]
    assert not solver._defer_arrangement_for_priority_task(room, work.plan)
    assert not defer_dorm_before_priority_task(
        work, solver.tasks, room, NOW, overview_data, active_base
    )


@pytest.mark.parametrize(
    "phase",
    [
        "_startup_run_order_check_pending",
        "_emergency_startup_pending",
        "defer_backup_plan_until_mood_read",
        "_initial_staffing_pending",
        "initial_fia",
        "initial_staffing",
    ],
)
def test_startup_keeps_original_order_margin_until_complete(
    active_base, overview_data, monkeypatch, phase
):
    from arknights_mower.solvers import base_schedule

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(base_schedule, "datetime", Clock)
    monkeypatch.setattr("arknights_mower.utils.scheduler_task.datetime", Clock)
    solver = object.__new__(base_schedule.BaseSchedulerSolver)
    solver.op_data, solver.recog = overview_data, active_base
    room = "dormitory_1"
    if phase == "initial_fia":
        work = task(
            TaskTypes.FIAMMETTA,
            plan={room: ["A", "菲亚梅塔"]},
            meta_data="A",
            initial_fia=True,
        )
    else:
        work = task(TaskTypes.SELF_CORRECTION, plan={room: ["C"]})
        if phase == "initial_staffing":
            work.initial_staffing = True
        else:
            setattr(solver, phase, True)
    order = trade_order(20)
    solver.task, solver.tasks = work, [work, order]
    solver._protect_priority_tasks()
    assert solver.tasks[0] is order
    work.time = NOW
    solver.tasks = [work, order]
    assert solver._defer_arrangement_for_priority_task(room, work.plan)
    assert solver.tasks[0] is order
    if phase in ("initial_staffing", "initial_fia"):
        setattr(work, phase, False)
    else:
        setattr(solver, phase, False)
    work.time = NOW
    solver._protect_priority_tasks()
    assert solver.tasks[0] is work
    assert not solver._defer_arrangement_for_priority_task(room, work.plan)


@pytest.mark.parametrize("kind", CRITICAL_TYPES)
@pytest.mark.parametrize("seconds,admitted", [(120, False), (720, True)])
def test_workshop_restoration_covers_both_reads_and_all_rooms(kind, seconds, admitted):
    restore = task(TaskTypes.WORKSHOP, meta_data="蜜莓")
    restore.workshop_restore = {"plan": {"factory": ["年"], "dormitory_1": ["蜜莓"]}}
    restore.execution_retained = True
    critical = task(kind, seconds)
    tasks = [restore, critical]
    for _ in range(3):
        scheduling(tasks, time_now=NOW)
        assert (tasks[0] is restore) == admitted
        assert restore.plan == {} and restore.time == NOW
        assert critical.time == NOW + timedelta(seconds=seconds)


@pytest.mark.parametrize("dispatch", [scheduling, protect_priority_tasks])
@pytest.mark.parametrize("kind", [TaskTypes.SHIFT_ON, TaskTypes.SHIFT_OFF])
@pytest.mark.parametrize("critical", CRITICAL_TYPES)
def test_workshop_restoration_yields_only_its_own_budget(dispatch, kind, critical):
    restore = task(TaskTypes.WORKSHOP, -120, meta_data="蜜莓")
    restore.workshop_restore = {"plan": {"factory": ["年"], "dormitory_1": ["蜜莓"]}}
    restore.execution_retained = True
    tasks = [restore]
    for minute in range(0, 20, 5):
        now = NOW + timedelta(minutes=minute)
        shift = task(kind, minute * 60, {"room_1_1": ["银灰"]})
        priority = task(critical, minute * 60 + 240)
        tasks.extend([shift, priority])
        for _ in range(2):
            dispatch(tasks, time_now=now)
            assert tasks == [shift, priority, restore]
            assert shift.time == now
            assert priority.time == now + timedelta(minutes=4)
            assert restore.time == NOW - timedelta(minutes=2)
            assert restore.plan == {}
        tasks.remove(shift)
        dispatch(tasks, time_now=priority.time)
        assert tasks == [priority, restore]
        tasks.remove(priority)
    dispatch(tasks, time_now=NOW + timedelta(minutes=20))
    assert tasks == [restore]


def test_short_window_still_defers_shift_after_workshop_restoration_yields():
    restore = task(TaskTypes.WORKSHOP, -120, meta_data="蜜莓")
    restore.workshop_restore = {"plan": {"factory": ["年"], "dormitory_1": ["蜜莓"]}}
    restore.execution_retained = True
    shift = task(TaskTypes.SHIFT_ON, plan={"room_1_1": ["银灰"]})
    order = task(TaskTypes.RUN_ORDER, 30)
    tasks = [restore, shift, order]
    protect_priority_tasks(tasks, time_now=NOW)
    assert tasks[0] is order
    assert shift.time > order.time
    assert restore.time == NOW - timedelta(minutes=2)
