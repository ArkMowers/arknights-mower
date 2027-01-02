"""宿舍成员跟随工作组换班，固定岗位不占用轮休床位。"""

from copy import deepcopy
from datetime import datetime, timedelta
from unittest.mock import MagicMock

import numpy as np
import pytest

from arknights_mower.solvers import base_schedule
from arknights_mower.solvers.base_schedule import BaseSchedulerSolver
from arknights_mower.utils import config, scheduler_task
from arknights_mower.utils.operators import Dormitory, Operator
from arknights_mower.utils.plan import Plan, PlanConfig, Room
from arknights_mower.utils.scheduler_task import (
    SchedulerTask,
    TaskTypes,
    generate_plan_by_drom,
    plan_metadata,
    rebalance_closing_dorm_slots,
    try_add_release_dorm,
    try_reorder,
)


@pytest.fixture
def solver(monkeypatch):
    monkeypatch.setattr(config, "conf", config.Conf())
    monkeypatch.setattr(config, "save_conf", lambda: None)
    monkeypatch.setattr(base_schedule, "_is_mastery_busy", lambda name: False)
    config.conf.enable_mastery = False
    config.conf.rescue_threshold = 0
    instance = object.__new__(BaseSchedulerSolver)
    instance.global_plan = {
        "default_plan": Plan(
            {
                "meeting": [
                    Room("伊内丝", "联动", ["陈"]),
                    Room("银灰", "联动", ["初雪"]),
                ],
                "contact": [Room("讯使", "联动", ["红"])],
                "dormitory_1": [
                    Room("塑心", "联动", ["黑角"]),
                    Room("冰酿", "", []),
                    *[Room("Free", "", []) for _ in range(3)],
                ],
            },
            PlanConfig("", "", ""),
        ),
        "backup_plans": [],
    }
    assert instance.initialize_operators() is None
    instance.tasks = []
    instance.find_next_task = MagicMock(return_value=None)
    instance.enter_room = MagicMock(
        side_effect=AssertionError("unexpected device read")
    )
    # 本夹具只验证宿舍调度；模拟训练室刚被扫描，避免无设备实例进入读房流程。
    instance.last_train_mood_read = datetime.now()
    instance._suppress_train_correction = lambda plan: None
    for name in ["泥岩", "能天使", "年"]:
        instance.op_data.add(Operator(name, ""))
    actual = {
        "meeting": ["伊内丝", "银灰"],
        "contact": ["讯使"],
        "dormitory_1": ["塑心", "冰酿", "泥岩", "能天使", "年"],
    }
    apply_plan(instance, actual)
    for op in instance.op_data.operators.values():
        op.time_stamp = datetime.now()
        op.mood = 5 if op.group and not op.room.startswith("dorm") else 24
    return instance


def apply_plan(solver, plan):
    for room, names in plan.items():
        for index, name in enumerate(names):
            if name in ("Current", "Free"):
                continue
            for op in solver.op_data.operators.values():
                if op.current_room == room and op.current_index == index:
                    op.current_room, op.current_index = "", -1
            op = solver.op_data.operators[name]
            op.current_room, op.current_index = room, index
            op.time_stamp = datetime.now()
    for dorm in solver.op_data.all_dorms():
        op = solver.op_data.get_current_operator(*dorm.position)
        tracked = op is not None and solver.op_data.is_recovery_dorm(dorm, op.name)
        dorm.name = op.name if tracked else ""
        dorm.time = datetime.now() + timedelta(hours=4) if tracked else None


def shift_off(solver):
    plan, replacements = {}, []
    solver.get_resting_plan(solver.op_data.groups["联动"], replacements, plan, 0)
    beds = try_reorder(solver.op_data, plan)
    apply_plan(solver, plan)
    apply_plan(solver, beds)
    return plan, replacements


def configure_explicit_free_bed(solver):
    resident = solver.global_plan["default_plan"].plan["dormitory_1"][0]
    resident.replacement = ["Free"]
    assert solver.initialize_operators() is None
    for name in ["泥岩", "能天使", "年"]:
        solver.op_data.add(Operator(name, ""))
    apply_plan(
        solver,
        {
            "meeting": ["伊内丝", "银灰"],
            "contact": ["讯使"],
            "dormitory_1": ["塑心", "冰酿", "泥岩", "能天使", "年"],
        },
    )
    for op in solver.op_data.operators.values():
        op.time_stamp = datetime.now()
        op.mood = 5 if op.group and not op.room.startswith("dorm") else 24


def test_group_larger_than_bed_count_validates_and_round_trip_converges(solver):
    data = solver.op_data
    assert len(data.groups["联动"]) == 4
    assert len(data.dorm) == 3
    original_order = data.groups["联动"].copy()
    plan, replacements = shift_off(solver)
    assert plan == {
        "meeting": ["陈", "初雪"],
        "contact": ["红"],
        "dormitory_1": ["黑角", "Current", "Current", "Current", "Current"],
    }
    assert len(replacements) == len(set(replacements)) == 4
    assert {d.name for d in data.dorm} == {"伊内丝", "银灰", "讯使"}
    assert data.operators["塑心"].current_room == ""
    assert data.groups["联动"] == original_order
    assert solver.agent_get_mood() is None
    assert solver.tasks == []
    tasks = generate_plan_by_drom(
        {datetime.now() + timedelta(hours=4): (data.dorm, True)}, data
    )
    assert len(tasks) == 1
    assert tasks[0].type == TaskTypes.SHIFT_ON
    assert tasks[0].plan["dormitory_1"][0] == "塑心"
    apply_plan(solver, tasks[0].plan)
    assert solver.agent_get_mood(skip_dorm=True) is None
    assert data.operators["黑角"].current_room == ""
    # 下一轮仍可使用相同替班。
    assert shift_off(solver)[0]["dormitory_1"][0] == "黑角"


@pytest.mark.parametrize("replacement", ["黑角", "Free"])
def test_completed_exhaust_ignores_departed_group_dorm_resident(
    solver, monkeypatch, replacement
):
    if replacement == "Free":
        configure_explicit_free_bed(solver)
    shift_off(solver)
    data = solver.op_data
    assert data.operators["塑心"].current_room == ""
    assert all(data.operators[name].is_resting() for name in ("伊内丝", "银灰", "讯使"))
    stale = SchedulerTask(
        time=datetime.now() - timedelta(minutes=9),
        task_type=TaskTypes.EXHAUST_OFF,
        meta_data="伊内丝",
    )
    solver.task = stale
    future = SchedulerTask(time=datetime.now() + timedelta(hours=3))
    solver.tasks = [stale, future]
    solver.planned = solver.todo_task = solver.collect_notification = False
    solver.find = MagicMock(return_value=True)
    solver._refresh_deferred_product_reservations = MagicMock()
    solver.get_resting_plan = MagicMock(wraps=solver.get_resting_plan)
    solver._plan_exhaust_support = MagicMock(wraps=solver._plan_exhaust_support)
    notification = MagicMock()
    monkeypatch.setattr(base_schedule, "send_message", notification)
    before = deepcopy(data.dorm)
    positions = {
        name: (op.current_room, op.current_index) for name, op in data.operators.items()
    }

    solver.infra_main()

    assert solver.tasks == [future]
    assert solver.task is None
    assert not solver.planned
    assert not solver.todo_task
    assert not solver.collect_notification
    assert [(bed.name, bed.time) for bed in data.dorm] == [
        (bed.name, bed.time) for bed in before
    ]
    assert {
        name: (op.current_room, op.current_index) for name, op in data.operators.items()
    } == positions
    solver.get_resting_plan.assert_not_called()
    solver._plan_exhaust_support.assert_not_called()
    notification.assert_not_called()
    solver.enter_room.assert_not_called()


def test_group_mood_gap_full_rest_can_be_disabled(solver):
    config.conf.rescue_threshold = 0
    shift_off(solver)
    data = solver.op_data
    now = datetime.now()
    for index, bed in enumerate(data.dorm):
        bed.time = now + timedelta(hours=4 - index)

    def group_return_time():
        return min(
            task.time
            for task in plan_metadata(data, [])
            if task.type == TaskTypes.SHIFT_ON
            and "伊内丝" in (name for names in task.plan.values() for name in names)
        )

    assert config.conf.group_rest_in_full_on_mood_gap
    full_rest_time = group_return_time()
    config.conf.group_mood_gap_max_extra_wait_hours = 0.5
    capped_time = now + timedelta(hours=2, minutes=22)
    assert group_return_time() == capped_time
    config.conf.group_rest_in_full_on_mood_gap = False
    # 已触发的等待属于当前休息周期；新周期才使用关闭后的配置。
    assert group_return_time() == capped_time
    data.commit_group_shifts({"联动": False})
    data.commit_group_shifts({"联动": True})
    earliest_time = group_return_time()
    assert full_rest_time > earliest_time + timedelta(hours=1)

    config.conf.group_rest_in_full_on_mood_gap = True
    data.operators[data.dorm[0].name].rest_in_full = True
    assert group_return_time() == full_rest_time


@pytest.fixture
def return_window(solver, monkeypatch):
    shift_off(solver)
    data = solver.op_data
    config.conf.group_rest_in_full_on_mood_gap = False
    clock = [datetime(2026, 10, 8, 3, 20)]

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0]

    monkeypatch.setattr(scheduler_task, "datetime", Clock)
    prediction = [datetime(2026, 10, 8, 4, 17)]
    monkeypatch.setattr(Operator, "predict_exhaust", lambda self: prediction[0])
    worker = data.operators["泥岩"]
    worker.operator_type = "high"
    worker.room = worker.current_room = "factory"
    for bed in data.all_dorms():
        if bed.name:
            bed.time = clock[0] + timedelta(hours=4)
    return data, clock, prediction


def test_return_window_does_not_restart_on_each_planning_pass(return_window):
    data, clock, _ = return_window
    tasks = plan_metadata(data, [])
    expected = datetime(2026, 10, 8, 7, 12)
    for at in [(4, 1), (4, 4), (4, 8), (4, 9)]:
        clock[0] = datetime(2026, 10, 8, *at)
        tasks = plan_metadata(data, tasks)
        returns = [task for task in tasks if task.type == TaskTypes.SHIFT_ON]
        assert len(returns) == 1
        assert returns[0].time == expected


def test_due_return_window_remains_immediate(return_window):
    data, clock, _ = return_window
    tasks = plan_metadata(data, [])
    clock[0] = datetime(2026, 10, 8, 7, 25)
    returned = next(
        task for task in plan_metadata(data, tasks) if task.type == TaskTypes.SHIFT_ON
    )
    assert clock[0] - timedelta(seconds=1) <= returned.time <= clock[0]


def test_return_window_ignores_an_earlier_unrelated_exhaust_prediction(return_window):
    data, clock, prediction = return_window
    tasks = plan_metadata(data, [])
    clock[0] = datetime(2026, 10, 8, 4, 1)
    prediction[0] = datetime(2026, 10, 8, 4, 10)
    returned = next(
        task for task in plan_metadata(data, tasks) if task.type == TaskTypes.SHIFT_ON
    )
    assert returned.time == datetime(2026, 10, 8, 7, 12)


@pytest.mark.parametrize("change", ["read", "new_episode", "target", "full_rest"])
def test_return_window_reconciles_current_recovery_rules(return_window, change):
    data, clock, _ = return_window
    tasks = plan_metadata(data, [])
    clock[0] = datetime(2026, 10, 8, 4, 1)
    member = data.operators["伊内丝"]
    if change == "read":
        member.time_stamp = clock[0]
        member.mood = 15
    elif change == "new_episode":
        room = member.current_room
        member.current_room = "meeting"
        member.current_room = room
    elif change == "target":
        member.index = 1
        data.operators["银灰"].index = 0
    else:
        member.rest_in_full = True
    returned = next(
        task for task in plan_metadata(data, tasks) if task.type == TaskTypes.SHIFT_ON
    )
    if change == "read":
        assert returned.time == datetime(2026, 10, 8, 7, 12)
    elif change == "full_rest":
        assert returned.time == datetime(2026, 10, 8, 7, 20)
    else:
        assert returned.time == datetime(2026, 10, 8, 7, 12)


def test_return_windows_survive_batch_split_and_merge(return_window):
    data, clock, _ = return_window
    for name in ["伊内丝", "银灰", "讯使"]:
        data.operators[name].group = ""
    tasks = plan_metadata(data, [])
    clock[0] = datetime(2026, 10, 8, 4, 1)
    _, bed = data.get_dorm_by_name("伊内丝")
    bed.time = datetime(2026, 10, 8, 4, 12)
    tasks = plan_metadata(data, tasks)
    assert sorted(t.time for t in tasks if t.type == TaskTypes.SHIFT_ON) == [
        datetime(2026, 10, 8, 4, 4),
        datetime(2026, 10, 8, 7, 12),
    ]
    clock[0] = datetime(2026, 10, 8, 4, 2)
    bed.time = datetime(2026, 10, 8, 7, 20)
    tasks = plan_metadata(data, tasks)
    assert [t.time for t in tasks if t.type == TaskTypes.SHIFT_ON] == [
        datetime(2026, 10, 8, 7, 12)
    ]


def test_return_window_respects_pending_arrangement(return_window):
    data, clock, _ = return_window
    tasks = plan_metadata(data, [])
    clock[0] = datetime(2026, 10, 8, 4, 1)
    pending = SchedulerTask(
        time=datetime(2026, 10, 8, 7, 30),
        task_plan={"contact": ["红"]},
        task_type=TaskTypes.SELF_CORRECTION,
    )
    returned = next(
        t
        for t in plan_metadata(data, tasks + [pending])
        if t.type == TaskTypes.SHIFT_ON
    )
    assert returned.time == pending.time + timedelta(seconds=1)


def test_return_window_keeps_locked_product_task(return_window):
    data, clock, _ = return_window
    tasks = plan_metadata(data, [])
    locked = next(task for task in tasks if task.type == TaskTypes.SHIFT_ON)
    locked.product_shift_locked = True
    locked.product_lock_names = {"伊内丝", "银灰", "讯使"}
    locked.product_lock_slots = set()
    clock[0] = datetime(2026, 10, 8, 4, 1)
    regenerated = plan_metadata(data, tasks)
    assert [task for task in regenerated if task.type == TaskTypes.SHIFT_ON] == [locked]
    assert locked.time == datetime(2026, 10, 8, 7, 12)


def test_return_window_initializes_legacy_task_then_survives_copy(return_window):
    data, clock, _ = return_window
    tasks = plan_metadata(data, [])
    for task in tasks:
        if task.type == TaskTypes.SHIFT_ON:
            del task.return_windows
    clock[0] = datetime(2026, 10, 8, 4, 1)
    tasks = plan_metadata(data, tasks)
    clock[0] = datetime(2026, 10, 8, 4, 4)
    copied = deepcopy(tasks)
    returns = [t for t in plan_metadata(data, copied) if t.type == TaskTypes.SHIFT_ON]
    assert [t.time for t in returns] == [datetime(2026, 10, 8, 7, 12)]


@pytest.mark.parametrize("priority", ["high", "low", "standby"])
def test_idle_release_of_main_keeps_later_group_return(solver, priority):
    shift_off(solver)
    data = solver.op_data
    data.config.free_room = True
    config.conf.group_rest_in_full_on_mood_gap = False
    now = datetime.now()
    # 对应日志中的挂件先回满、核心成员还需恢复数小时。
    for bed in data.dorm:
        bed.time = now + timedelta(hours=5)
        data.operators[bed.name].mood = 5
    member = data.operators["银灰"]
    member.resting_priority = priority
    # 高优成员提前回满时，整组仍须等另一个设置了回满的成员。
    data.operators["伊内丝"].rest_in_full = True
    _, bed = data.get_dorm_by_name(member.name)
    bed.time = now - timedelta(minutes=1)
    member.mood = member.upper_limit
    before = deepcopy([vars(item) for item in data.dorm])

    tasks = plan_metadata(data, [])

    release = next(task for task in tasks if task.type == TaskTypes.RELEASE_DORM)
    assert release.meta_data == member.name
    expected = ["Current"] * 5
    expected[member.current_index] = "Free"
    assert release.plan == {member.current_room: expected}
    assert release.time < now + timedelta(minutes=1)
    returns = [task for task in tasks if task.type == TaskTypes.SHIFT_ON]
    assert len(returns) == 1
    assert returns[0].time > now + timedelta(hours=4)
    assert returns[0].plan["meeting"] == ["伊内丝", "银灰"]
    assert returns[0].plan["contact"] == ["讯使"]
    assert [vars(item) for item in data.dorm] == before

    # 执行清退不会删除工作目标；离宿后的再次规划仍会带上待命成员。
    solver.tasks = tasks
    assert solver.prepare_release_dorm(release)
    assert returns[0] in solver.tasks
    member.current_room, member.current_index = "", -1
    bed.reset()
    regenerated = plan_metadata(data, tasks)
    assert not any(member.name in task.release_dorm_targets() for task in regenerated)
    assert next(task for task in regenerated if task.type == TaskTypes.SHIFT_ON).plan[
        "meeting"
    ] == ["伊内丝", "银灰"]


@pytest.mark.parametrize("protection", ["excluded", "disabled"])
def test_main_idle_release_respects_switch_and_exclusions(solver, protection):
    config.conf.rescue_threshold = 0
    shift_off(solver)
    data = solver.op_data
    data.config.free_room = protection != "disabled"
    if protection == "excluded":
        data.config.free_room_exclusions = ["银灰"]
    member = data.operators["银灰"]
    member.resting_priority = "low"
    member.mood = member.upper_limit
    _, bed = data.get_dorm_by_name(member.name)
    bed.time = datetime.now() - timedelta(minutes=1)

    tasks = plan_metadata(data, [])

    releases = [task for task in tasks if task.type == TaskTypes.RELEASE_DORM]
    if protection == "excluded":
        assert not any("银灰" in task.release_dorm_targets() for task in releases)
    else:
        assert releases == []
    assert next(task for task in tasks if task.type == TaskTypes.SHIFT_ON).plan[
        "meeting"
    ] == ["伊内丝", "银灰"]


def test_main_idle_releases_keep_ten_minute_merge(solver):
    shift_off(solver)
    data = solver.op_data
    data.config.free_room = True
    config.conf.merge_interval = 10
    now = datetime.now()
    for name, minutes in [("伊内丝", 300), ("银灰", 10), ("讯使", 15)]:
        data.operators[name].resting_priority = "high" if minutes == 300 else "low"
        _, bed = data.get_dorm_by_name(name)
        bed.time = now + timedelta(minutes=minutes)

    tasks = plan_metadata(data, [])

    releases = [task for task in tasks if task.type == TaskTypes.RELEASE_DORM]
    assert len(releases) == 2
    assert set(releases[0].release_dorm_targets()) == {"银灰", "讯使"}
    assert releases[0].time == now + timedelta(minutes=15)
    assert set(releases[1].release_dorm_targets()) == {"伊内丝"}
    assert releases[1].time == now + timedelta(minutes=300)
    assert next(task for task in tasks if task.type == TaskTypes.SHIFT_ON).plan[
        "meeting"
    ] == ["伊内丝", "银灰"]


def test_main_idle_release_waits_for_full_mood_despite_other_exhausted_worker(solver):
    shift_off(solver)
    data = solver.op_data
    data.config.free_room = True
    now = datetime.now()
    for name, hours in [("伊内丝", 5), ("银灰", 1), ("讯使", 5)]:
        data.operators[name].resting_priority = "high" if hours == 5 else "low"
        data.operators[name].rest_in_full = hours == 5
        _, bed = data.get_dorm_by_name(name)
        bed.time = now + timedelta(hours=hours)
    # 另一工作组已经耗尽，预测最低休息时间会缩短到半小时。
    worker = data.operators["泥岩"]
    worker.operator_type = "high"
    worker.current_room = worker.room = "factory"
    worker.mood = 0

    tasks = plan_metadata(data, [])

    release = next(task for task in tasks if task.type == TaskTypes.RELEASE_DORM)
    assert release.meta_data == "银灰"
    assert release.time == now + timedelta(hours=1)


def test_released_main_can_still_trigger_its_own_return_batch(solver):
    shift_off(solver)
    data = solver.op_data
    data.config.free_room = True
    now = datetime.now()
    _, bed = data.get_dorm_by_name("银灰")

    tasks = generate_plan_by_drom(
        {now + timedelta(hours=1): ([bed], True)},
        data,
        release_tasks={now: ([bed], None)},
    )

    assert [task.type for task in tasks] == [TaskTypes.RELEASE_DORM, TaskTypes.SHIFT_ON]
    assert tasks[0].meta_data == "银灰"
    assert tasks[1].plan["meeting"] == ["伊内丝", "银灰"]


@pytest.mark.parametrize("rescue", [False, True])
def test_zero_mood_worker_only_follows_group_shift(solver, rescue):
    if rescue:
        config.conf.rescue_threshold = 0.75
    worker = solver.op_data.operators["讯使"]
    worker.workaholic = True
    worker.mood = 0
    solver.op_data.workaholic_agent.add(worker.name)

    plan, _ = shift_off(solver)

    assert plan["contact"] == ["红"]
    assert worker.current_room == ""
    assert all(dorm.name != worker.name for dorm in solver.op_data.dorm)

    tasks = generate_plan_by_drom(
        {datetime.now() + timedelta(hours=4): (solver.op_data.dorm, True)},
        solver.op_data,
    )
    assert len(tasks) == 1
    assert tasks[0].type == TaskTypes.SHIFT_ON
    assert tasks[0].plan["contact"] == [worker.name]


@pytest.mark.parametrize("failure", ["busy", "working", "missing", "duplicate", "beds"])
def test_failed_group_assignment_is_atomic(solver, monkeypatch, failure):
    data = solver.op_data
    if failure == "busy":
        monkeypatch.setattr(
            base_schedule, "_is_mastery_busy", lambda name: name == "黑角"
        )
    elif failure == "working":
        data.operators["黑角"].current_room = "central"
    elif failure == "missing":
        data.operators["塑心"].replacement = []
    elif failure == "duplicate":
        data.operators["塑心"].replacement = ["陈"]
    else:
        data.operators["泥岩"].operator_type = "high"
        data.operators["泥岩"].resting_priority = "high"
        data.operators["泥岩"].mood = 10
    before = [(d.name, d.time) for d in data.dorm]
    plan, replacements = {}, []
    solver.get_resting_plan(data.groups["联动"], replacements, plan, 0)
    assert plan == {}
    assert replacements == []
    assert [(d.name, d.time) for d in data.dorm] == before


def test_replacement_can_move_from_free_bed_in_same_dorm(solver):
    apply_plan(
        solver, {"dormitory_1": ["Current", "Current", "黑角", "Current", "Current"]}
    )
    plan, _ = shift_off(solver)
    assert plan["dormitory_1"][0] == "黑角"
    assert "黑角" not in [d.name for d in solver.op_data.dorm]


def test_exhaust_off_includes_dorm_replacement(solver):
    solver.task = SchedulerTask(task_type=TaskTypes.EXHAUST_OFF, meta_data="伊内丝")
    solver.overtake_room()
    assert solver.tasks[0].type == TaskTypes.SHIFT_OFF
    assert solver.tasks[0].plan["dormitory_1"][0] == "黑角"
    assert "塑心" not in [d.name for d in solver.op_data.dorm]


def test_working_group_does_not_treat_resident_as_resting_witness(solver):
    # 引入无关房间的错误以执行整组一致性检查。
    solver.op_data.operators["冰酿"].current_room = ""
    solver.op_data.operators["冰酿"].current_index = -1
    assert solver.agent_get_mood() == "self_correction"
    assert solver.tasks[0].plan == {
        "dormitory_1": ["Current", "冰酿", "Current", "Current", "Current"]
    }


def test_unified_correction_does_not_duplicate_pending_plan(solver):
    solver.op_data.operators["冰酿"].current_room = ""
    solver.op_data.operators["冰酿"].current_index = -1

    assert solver.agent_get_mood() == "self_correction"
    assert len(solver.tasks) == 1
    assert solver.agent_get_mood() == "self_correction"
    assert len(solver.tasks) == 1


def test_restart_with_absent_stale_resident_preserves_cover(solver):
    shift_off(solver)
    solver.op_data.operators["塑心"].time_stamp = None
    assert solver.agent_get_mood() is None
    assert solver.tasks == []


def test_room_scan_clears_stale_occupant_from_closed_group_bed(solver):
    configure_explicit_free_bed(solver)
    data = solver.op_data
    bed = next(d for d in data.dorm if d.position == ("dormitory_1", 0))
    stale = data.operators["陈"]
    stale.current_room, stale.current_index = bed.position
    bed.name = stale.name
    bed.time = datetime.now() + timedelta(hours=4)

    solver.task = None
    solver.recog = MagicMock(gray=np.zeros((1080, 1920), dtype=np.uint8))
    solver.refresh_facility_state = MagicMock()
    solver.turn_on_room_detail = MagicMock()
    solver.detect_product_complete = MagicMock(return_value=False)
    solver.scroll_room_operators = MagicMock()
    solver.find = MagicMock(return_value=None)
    solver.read_screen = MagicMock(side_effect=["塑心", "冰酿", "泥岩", "能天使", "年"])
    solver.read_accurate_mood = MagicMock(return_value=5)
    solver.read_operator_time = MagicMock(
        return_value=datetime.now() + timedelta(hours=4)
    )

    solver.get_agent_from_room("dormitory_1")

    assert (stale.current_room, stale.current_index) == ("", -1)
    assert (bed.name, bed.time) == ("", None)
    assert data.is_effective_free_slot(bed) is False


def test_room_scan_keeps_new_occupant_when_clearing_stale_operator(solver):
    data = solver.op_data
    bed = next(d for d in data.dorm if d.position == ("dormitory_1", 3))
    stale = data.operators["陈"]
    incoming = data.operators["能天使"]
    stale.current_room, stale.current_index = bed.position
    incoming.current_room, incoming.current_index = "", -1
    bed.name = stale.name
    bed.time = datetime.now() + timedelta(hours=4)

    solver.task = None
    solver.recog = MagicMock(gray=np.zeros((1080, 1920), dtype=np.uint8))
    solver.refresh_facility_state = MagicMock()
    solver.turn_on_room_detail = MagicMock()
    solver.detect_product_complete = MagicMock(return_value=False)
    solver.scroll_room_operators = MagicMock()
    solver.find = MagicMock(return_value=None)
    solver.read_screen = MagicMock(
        side_effect=["塑心", "冰酿", "泥岩", incoming.name, "年"]
    )
    solver.read_accurate_mood = MagicMock(return_value=5)
    solver.read_operator_time = MagicMock(
        return_value=datetime.now() + timedelta(hours=4)
    )

    solver.get_agent_from_room("dormitory_1")

    assert (stale.current_room, stale.current_index) == ("", -1)
    assert (incoming.current_room, incoming.current_index) == bed.position
    assert bed.name == incoming.name
    assert bed.time is not None


def test_correction_completes_partial_dorm_shift_and_restores_after_return(solver):
    shift_off(solver)
    apply_plan(
        solver, {"dormitory_1": ["塑心", "Current", "Current", "Current", "Current"]}
    )
    assert solver.agent_get_mood() == "self_correction"
    assert solver.tasks[-1].plan["dormitory_1"][0] == "黑角"
    apply_plan(solver, solver.tasks.pop().plan)
    assert solver.agent_get_mood(skip_dorm=True) is None
    apply_plan(solver, {"meeting": ["伊内丝", "银灰"], "contact": ["讯使"]})
    assert solver.agent_get_mood() == "self_correction"
    assert solver.tasks[-1].plan["dormitory_1"][0] == "塑心"
    apply_plan(solver, solver.tasks.pop().plan)
    assert solver.agent_get_mood(skip_dorm=True) is None


def test_other_group_cannot_borrow_occupied_dorm_cover(solver):
    shift_off(solver)
    data = solver.op_data
    data.add(
        Operator("砾", "central", index=0, replacement=["黑角"], operator_type="high")
    )
    data.plan["central"] = [Room("砾", "", ["黑角"])]
    plan = {}
    solver.get_resting_plan(["砾"], [], plan, 0)
    assert plan == {}
    assert data.is_dorm_replacement("黑角")


@pytest.mark.parametrize("free_room", [False, True])
def test_full_mood_cover_is_preserved_during_actual_selection(
    solver, monkeypatch, free_room
):
    agents = ["黑角", "冰酿", "陈", "红", "初雪"]
    solver.op_data.config.free_room = free_room
    monkeypatch.setattr(
        solver, "preserve_resting_crafters", lambda agents, room, **kwargs: None
    )
    monkeypatch.setattr(
        solver.op_data,
        "get_current_room",
        MagicMock(side_effect=RuntimeError("before UI")),
    )
    with pytest.raises(RuntimeError, match="before UI"):
        solver.choose_agent(agents, "dormitory_1")
    assert agents == ["黑角", "冰酿", "陈", "红", "初雪"]


@pytest.mark.parametrize("field", ["exhaust_require", "rest_in_full"])
def test_resident_mood_flags_do_not_control_work_group(solver, field):
    setattr(solver.global_plan["default_plan"].config, field, ["塑心"])
    assert solver.initialize_operators() is None
    groups = (
        solver.op_data.exhaust_group
        if field == "exhaust_require"
        else solver.op_data.rest_in_full_group
    )
    assert "联动" not in groups


def test_validation_rejects_missing_resident_cover(solver):
    solver.global_plan["default_plan"].plan["dormitory_1"][0].replacement = []
    assert "替换组数量不够" in solver.initialize_operators()


def test_validation_rejects_group_without_working_trigger(solver):
    solver.global_plan["default_plan"].plan["dormitory_1"][0].group = "只有宿舍"
    assert "只有宿舍 缺少决定上下班的工作主班" in solver.initialize_operators()


def test_absent_resident_does_not_change_average_work_mood(solver):
    before = solver.op_data.average_mood()
    solver.op_data.operators["塑心"].current_room = ""
    assert solver.op_data.average_mood() == before


def test_correction_does_not_steal_cover_or_recall_workers(solver):
    shift_off(solver)
    apply_plan(
        solver, {"dormitory_1": ["塑心", "Current", "Current", "Current", "Current"]}
    )
    solver.op_data.operators["黑角"].current_room = "central"
    assert solver.agent_get_mood() is None
    assert solver.tasks == []
    assert solver.op_data.group_is_resting("联动")


def test_correction_can_use_next_available_resident_cover(solver):
    shift_off(solver)
    apply_plan(
        solver, {"dormitory_1": ["塑心", "Current", "Current", "Current", "Current"]}
    )
    solver.op_data.operators["黑角"].current_room = "central"
    solver.op_data.operators["塑心"].replacement.append("泥岩")
    solver.op_data.plan["dormitory_1"][0].replacement.append("泥岩")
    assert solver.agent_get_mood() == "self_correction"
    assert solver.tasks[0].plan["dormitory_1"][0] == "泥岩"
    assert "meeting" not in solver.tasks[0].plan


@pytest.mark.parametrize("resident", ["Free", "菲亚梅塔"])
def test_validation_rejects_special_dorm_group_members(solver, resident):
    solver.global_plan["default_plan"].plan["dormitory_1"][0].agent = resident
    assert "不能参与宿舍绑组换班" in solver.initialize_operators()


def test_multiple_residents_swap_without_using_extra_beds(solver):
    slot = solver.global_plan["default_plan"].plan["dormitory_1"][1]
    slot.group, slot.replacement = "联动", ["砾"]
    assert solver.initialize_operators() is None
    for name in ["伊内丝", "银灰", "讯使"]:
        solver.op_data.operators[name].mood = 5
    plan, _ = shift_off(solver)
    assert plan["dormitory_1"][:2] == ["黑角", "砾"]
    assert {d.name for d in solver.op_data.dorm} == {"伊内丝", "银灰", "讯使"}
    assert solver.agent_get_mood() is None


def test_same_group_worker_can_be_used_as_dorm_replacement(solver):
    resident = solver.global_plan["default_plan"].plan["dormitory_1"][0]
    resident.replacement = ["伊内丝"]

    assert solver.initialize_operators() is None
    worker = solver.op_data.operators["伊内丝"]
    assert worker.is_high() and worker.room == "meeting" and worker.group == "联动"
    fixed = solver.op_data.get_group_dorm("dormitory_1", 0)
    assert solver.op_data.is_recovery_dorm(fixed, worker.name)
    assert not solver.op_data.is_effective_free_slot(fixed)


def test_explicit_free_uses_resident_slot_as_resting_bed(solver):
    configure_explicit_free_bed(solver)

    plan, replacements = shift_off(solver)

    assert plan == {
        "meeting": ["陈", "初雪"],
        "contact": ["红"],
        "dormitory_1": ["Free", "Current", "Current", "Current", "Current"],
    }
    assert len(replacements) == len(set(replacements)) == 3
    assert {d.name for d in solver.op_data.dorm} == {"伊内丝", "银灰", "讯使", "年"}
    assert solver.op_data.get_dorm_by_name("伊内丝")[1].position == (
        "dormitory_1",
        0,
    )

    tasks = generate_plan_by_drom(
        {datetime.now() + timedelta(hours=4): (solver.op_data.all_dorms(), True)},
        solver.op_data,
    )
    assert len(tasks) == 1
    assert tasks[0].plan["meeting"] == ["伊内丝", "银灰"]
    assert tasks[0].plan["contact"] == ["讯使"]
    assert tasks[0].plan["dormitory_1"][0] == "塑心"


@pytest.fixture
def grouped_free_capacity(solver):
    """Three ordinary units and one group unit; all ordinary units are protected."""
    configure_explicit_free_bed(solver)
    data = solver.op_data
    data.group_shift_state["联动"] = True
    data.operators["塑心"].current_room = ""
    for name in ("泥岩", "能天使", "年"):
        op = data.operators[name]
        op.operator_type, op.resting_priority, op.room = "high", "low", "factory"
        op.mood = 10
    apply_plan(solver, {"dormitory_1": ["Free", "冰酿", "泥岩", "能天使", "年"]})
    data.operators["银灰"].current_room = ""
    return solver


@pytest.mark.parametrize("position", [0, 2, 3, 4])
@pytest.mark.parametrize("same_group", [False, True])
def test_grouped_free_capacity_is_independent_of_bed_position(
    grouped_free_capacity, position, same_group
):
    instance = grouped_free_capacity
    data = instance.op_data
    # Move the vacancy, including to an ordinary Free position.
    current = data.get_current_operator("dormitory_1", position)
    if current is not None:
        apply_plan(instance, {"dormitory_1": [current.name]})
        current.current_index = 0
        for bed in data.dorm:
            bed.name = (
                resident.name
                if (resident := data.get_current_operator(*bed.position))
                else ""
            )
    incoming = data.operators["银灰"]
    incoming.group = "联动" if same_group else "外组"
    bed = data.assign_dorm(incoming.name)
    assert (bed is not None) is same_group
    if same_group:
        assert bed.position == ("dormitory_1", position)


@pytest.mark.parametrize("entry", ["allocation", "planner", "selection", "rescue"])
@pytest.mark.parametrize("same_group", [False, True])
def test_grouped_free_capacity_guards_real_admission_paths(
    grouped_free_capacity, entry, same_group
):
    from arknights_mower.utils.emergency_recovery import emergency_dorm_plan

    instance = grouped_free_capacity
    data = instance.op_data
    incoming = data.operators["银灰"]
    incoming.group = "联动" if same_group else "外组"
    before = deepcopy([vars(bed) for bed in data.dorm])
    if entry == "allocation":
        assert (data.assign_dorm(incoming.name) is not None) is same_group
        return
    if entry == "planner":
        # Ordinary primaries rest through group allocation, not automatic Free fill.
        # Exercise automatic fill with an ordinary/priority replacement instead.
        incoming.operator_type = "low"
        data.plan["meeting"][0].replacement.append(incoming.name)
        if not same_group:
            data.config.resting_priority_replacement.append(incoming.name)
        tasks = []
        try_add_release_dorm({}, None, data, tasks)
        admitted = any(
            incoming.name in row for task in tasks for row in task.plan.values()
        )
    elif entry == "selection":
        instance.task = SchedulerTask(
            task_plan={
                "dormitory_1": [
                    incoming.name,
                    "Current",
                    "Current",
                    "Current",
                    "Current",
                ]
            }
        )
        row = instance.task.plan["dormitory_1"]
        instance.preserve_resting_crafters(row, "dormitory_1")
        admitted = incoming.name in row
    else:
        plan = emergency_dorm_plan(data, {"targets": {incoming.name: 24}})
        admitted = any(incoming.name in row for row in plan.values())
    assert admitted is (same_group or entry == "planner")
    assert [vars(bed) for bed in data.dorm] == before


@pytest.mark.parametrize("priority", ["explicit", "main", "low", "low_replacement"])
def test_grouped_free_capacity_cannot_admit_outside_protected_tiers(
    grouped_free_capacity, priority
):
    data = grouped_free_capacity.op_data
    incoming = data.operators["银灰"]
    incoming.group = "外组"
    if priority == "explicit":
        data.config.ope_resting_priority.append(incoming.name)
    elif priority == "low":
        incoming.resting_priority = "low"
    elif priority == "low_replacement":
        incoming.operator_type = "low"
        data.config.resting_priority.append(incoming.name)
        data.plan["meeting"][0].replacement.append(incoming.name)
    assert data.assign_dorm(incoming.name) is None


@pytest.mark.parametrize(
    "tier", ["priority_replacement", "standby", "replacement", "idle"]
)
def test_grouped_free_capacity_admits_replacements_standby_and_idle(
    grouped_free_capacity, tier
):
    data = grouped_free_capacity.op_data
    incoming = data.operators["银灰"]
    incoming.group = "外组"
    if tier == "standby":
        incoming.resting_priority = "standby"
    else:
        incoming.operator_type = "low"
        if tier in ("replacement", "priority_replacement"):
            data.plan["meeting"][0].replacement.append(incoming.name)
        if tier == "priority_replacement":
            data.config.resting_priority_replacement.append(incoming.name)
    assert data.assign_dorm(incoming.name) is not None


def test_same_group_primary_can_use_group_capacity_from_ordinary_bed(
    grouped_free_capacity,
):
    instance = grouped_free_capacity
    data = instance.op_data
    # Two outsiders plus one same-group primary leave one ordinary unit for an outsider.
    apply_plan(
        instance, {"dormitory_1": ["泥岩", "Current", "伊内丝", "能天使", "Free"]}
    )
    data.operators["年"].current_room = ""
    data.operators["年"].current_index = -1
    data.dorm[-1].reset()
    incoming = data.operators["银灰"]
    incoming.group = "外组"
    assert data.assign_dorm(incoming.name) is not None


def test_priority_replacement_resident_does_not_consume_protected_capacity(
    grouped_free_capacity,
):
    data = grouped_free_capacity.op_data
    resident = data.operators["年"]
    resident.operator_type = "low"
    data.plan["meeting"][0].replacement.append(resident.name)
    data.config.resting_priority_replacement.append(resident.name)
    data.operators["银灰"].group = "外组"

    bed = data.assign_dorm("银灰")

    assert bed is not None
    assert bed.position == ("dormitory_1", 0)
    assert resident.current_room == "dormitory_1"
    assert resident.current_index == 4


def test_grouped_free_capacity_keeps_same_group_protected_resident(
    grouped_free_capacity,
):
    instance = grouped_free_capacity
    data = instance.op_data
    apply_plan(instance, {"dormitory_1": ["伊内丝"]})
    data.operators["伊内丝"].mood = 24
    data.config.free_room_exclusions.append("伊内丝")
    data.config.ope_resting_priority.append("银灰")
    assert data.assign_dorm("银灰") is None


@pytest.mark.parametrize("same_group", [False, True])
def test_grouped_free_capacity_checks_occupied_takeover(
    grouped_free_capacity, same_group
):
    instance = grouped_free_capacity
    data = instance.op_data
    apply_plan(instance, {"dormitory_1": ["陈"]})
    data.operators["银灰"].group = "联动" if same_group else "外组"
    result = data.assign_dorm("银灰")
    assert (result is not None) is same_group


def test_grouped_free_capacity_does_not_borrow_other_group_quota(grouped_free_capacity):
    data = grouped_free_capacity.op_data
    # Open another group unit without adding ordinary capacity.
    data.plan["dormitory_1"][1] = Room("冰酿", "乙", ["Free"])
    owner = data.operators["冰酿"]
    owner.group, owner.replacement, owner.current_room = "乙", ["Free"], ""
    data.group_shift_state["乙"] = True
    data.dorm.append(Dormitory(("dormitory_1", 1)))
    data.operators["伊内丝"].current_room = ""
    before = deepcopy([vars(bed) for bed in data.dorm])
    assert data.assign_dorm_group(["银灰", "伊内丝"], active_groups={"联动"}) is None
    assert [vars(bed) for bed in data.dorm] == before


@pytest.mark.parametrize("cached_name", ["", "伊内丝", "陈"])
def test_resting_plan_counts_actual_outsiders_despite_stale_bed_cache(
    grouped_free_capacity, cached_name
):
    instance = grouped_free_capacity
    data = instance.op_data
    data.operators["银灰"].group = "外组"
    bed = next(bed for bed in data.dorm if bed.position == ("dormitory_1", 2))
    bed.name, bed.time = cached_name, None
    before = deepcopy([vars(bed) for bed in data.dorm])
    plan, replacements = {}, []

    assert not instance.get_resting_plan(["银灰"], replacements, plan, 3)

    assert data.get_current_operator("dormitory_1", 2).name == "泥岩"
    assert plan == {}
    assert replacements == []
    assert [vars(bed) for bed in data.dorm] == before


@pytest.mark.parametrize("vacant", [False, True])
@pytest.mark.parametrize("same_group", [False, True])
def test_resting_plan_counts_explicit_admissions_across_groups(
    grouped_free_capacity, same_group, vacant
):
    instance = grouped_free_capacity
    data = instance.op_data
    # Two protected outsiders and one idle resident leave one ordinary unit.
    apply_plan(instance, {"dormitory_1": ["Free" if vacant else "红", "Current", "陈"]})
    data.operators["银灰"].group = "外组"
    data.operators["伊内丝"].group = "联动" if same_group else "另一组"
    plan, replacements, admissions = {}, [], {}
    assert instance.get_resting_plan(
        ["银灰"], replacements, plan, 2, dorm_admissions=admissions
    )
    assert list(admissions.values()) == ["银灰"]
    before = deepcopy((plan, replacements, admissions, data.dorm))

    accepted = instance.get_resting_plan(
        ["伊内丝"], replacements, plan, 2, dorm_admissions=admissions
    )

    assert bool(accepted) is same_group
    assert data.get_current_operator("dormitory_1", 2).name == "陈"
    if same_group:
        assert set(admissions.values()) == {"银灰", "伊内丝"}
    else:
        assert (plan, replacements, admissions) == before[:3]
        assert [vars(bed) for bed in data.dorm] == [vars(bed) for bed in before[3]]


def test_resting_round_retains_prior_group_admissions(grouped_free_capacity):
    instance = grouped_free_capacity
    data = instance.op_data
    apply_plan(instance, {"dormitory_1": ["Free", "Current", "陈"]})
    for name in ("银灰", "伊内丝"):
        op = data.operators[name]
        op.group = ""
        op.mood = 5
    data.operators["银灰"].current_room = "meeting"
    data.operators["银灰"].current_index = 1
    data.operators["讯使"].mood = 24
    instance.total_agent = list(data.operators.values())
    instance.plan_metadata = MagicMock()

    plan = instance.resting()

    assert plan.get("meeting", []).count("Current") == 1
    assert len([bed for bed in data.dorm if bed.name in ("银灰", "伊内丝")]) == 1


@pytest.mark.parametrize("same_group", [False, True])
def test_resting_plan_counts_admissions_in_queued_shift(
    grouped_free_capacity, same_group
):
    instance = grouped_free_capacity
    data = instance.op_data
    apply_plan(instance, {"dormitory_1": ["Free", "Current", "陈"]})
    data.operators["银灰"].group = "外组"
    data.operators["伊内丝"].group = "联动" if same_group else "另一组"
    queued_plan = {}
    assert instance.get_resting_plan(["银灰"], [], queued_plan, 2)
    queued_plan.update(try_reorder(data, queued_plan))
    instance.tasks.append(
        SchedulerTask(task_plan=queued_plan, task_type=TaskTypes.SHIFT_OFF)
    )
    plan = {}

    accepted = instance.get_resting_plan(["伊内丝"], [], plan, 2)

    assert bool(accepted) is same_group


def test_grouped_free_capacity_uses_secondary_binding(grouped_free_capacity):
    data = grouped_free_capacity.op_data
    owner = data.operators["塑心"]
    owner.replacement = ["黑角"]
    owner.group_bindings = [
        {"group": "联动", "replacement": ["黑角"]},
        {"group": "附加", "replacement": ["Free"]},
    ]
    slot = data.plan["dormitory_1"][0]
    slot.replacement = ["黑角"]
    slot.group_bindings = [{"group": "附加", "replacement": ["Free"]}]
    data.group_shift_state["联动"] = False
    data.operators["银灰"].group = "附加"
    assert data.assign_dorm_group(["银灰"], active_groups={"附加"}) is not None


def test_capacity_rejection_preserves_original_confirmation_target(
    grouped_free_capacity, monkeypatch
):
    from threading import Event

    instance = grouped_free_capacity
    data = instance.op_data
    monkeypatch.setattr(config, "stop_mower", Event())
    error_log = MagicMock()
    monkeypatch.setattr(base_schedule.logger, "warning", error_log)
    data.operators["银灰"].group = "外组"
    task = SchedulerTask(
        task_type=TaskTypes.SHIFT_OFF,
        task_plan={"dormitory_1": ["银灰", "冰酿", "泥岩", "能天使", "年"]},
    )
    task.group_shift_transitions = {"联动": True}
    task.group_shift_expected = {("dormitory_1", 0): "银灰"}
    instance.task, instance.tasks = task, [task]

    before_time = task.time
    instance.prepare_dorm_selection(task.plan["dormitory_1"], "dormitory_1")
    assert task.time == before_time and not hasattr(task, "arrangement_retry_count")

    assert task.plan["dormitory_1"][0] == "银灰"
    assert task.group_shift_expected == {("dormitory_1", 0): "银灰"}
    assert data.group_is_resting("联动")
    assert not config.stop_mower.is_set()
    assert "保留原任务目标，继续本次安排" in error_log.call_args.args[0]


@pytest.mark.parametrize("entry", ["prepare", "arrange"])
@pytest.mark.parametrize("exclusion", ["blacklist", "workaholic"])
def test_excluded_target_cancels_confirmation_before_roster_rewrite(
    grouped_free_capacity, monkeypatch, entry, exclusion
):
    from threading import Event

    instance = grouped_free_capacity
    data = instance.op_data
    monkeypatch.setattr(config, "stop_mower", Event())
    error_log = MagicMock()
    monkeypatch.setattr(base_schedule.logger, "warning", error_log)
    if exclusion == "blacklist":
        data.config.free_blacklist.append("银灰")
    else:
        data.operators["银灰"].workaholic = True
    task = SchedulerTask(
        task_type=TaskTypes.SHIFT_OFF,
        task_plan={"dormitory_1": ["银灰", "冰酿", "泥岩", "能天使", "年"]},
    )
    task.group_shift_transitions = {"联动": True}
    task.group_shift_expected = {
        ("dormitory_1", 0): "银灰",
        ("dormitory_1", 1): "冰酿",
    }
    instance.task, instance.tasks = task, [task]

    def select_room(new_plan, room, plan, **kwargs):
        instance.prepare_dorm_selection(plan[room], room)
        return new_plan

    monkeypatch.setattr(instance, "agent_arrange_room", select_room)
    if entry == "arrange":
        instance.agent_arrange(task.plan)
    else:
        instance.prepare_dorm_selection(task.plan["dormitory_1"], "dormitory_1")

    assert "银灰" not in task.plan["dormitory_1"]
    assert task.group_shift_expected == {("dormitory_1", 1): "冰酿"}
    assert not config.stop_mower.is_set()
    error_log.assert_not_called()
    task.plan.clear()
    assert instance._complete_group_shift(task)
    assert not task.plan and not task.group_shift_expected


@pytest.mark.parametrize("retry", [False, True])
@pytest.mark.parametrize("consumed", [False, True])
@pytest.mark.parametrize(
    "applicant", ["outside", "same", "blacklist", "workaholic", "cap", "outside_cap"]
)
def test_mixed_shared_binding_checks_capacity_at_arrangement_entry(
    solver, monkeypatch, retry, consumed, applicant
):
    from threading import Event

    instance = solver
    monkeypatch.setattr(config, "stop_mower", Event())
    monkeypatch.setattr(base_schedule.logger, "error", MagicMock())
    plans = instance.global_plan["default_plan"].plan
    plans["meeting"][1].group = "另一组"
    plans["contact"][0].group = "第三组"
    plans["dormitory_1"][0].group_bindings = [
        {"group": "另一组", "replacement": ["Free"]}
    ]
    assert instance.initialize_operators() is None
    data = instance.op_data
    for name in ("泥岩", "能天使", "年"):
        data.add(Operator(name, "factory"))
        data.operators[name].operator_type = "high"
        data.operators[name].resting_priority = "low"
    apply_plan(
        instance,
        {
            "meeting": ["伊内丝", "银灰"],
            "contact": ["讯使"],
            "dormitory_1": ["塑心", "冰酿", "泥岩", "能天使", "年"],
        },
    )
    for op in data.operators.values():
        op.mood, op.time_stamp = 5, datetime.now()
    data.commit_group_shifts({"联动": False, "另一组": False, "第三组": False})
    incoming = "讯使" if applicant in ("outside", "outside_cap") else "银灰"
    # The other departing member already has a confirmed recovery destination.
    other = "银灰" if incoming == "讯使" else "讯使"
    apply_plan(
        instance, {"dormitory_1": ["Current", "Current", other, "Current", "Current"]}
    )
    task = SchedulerTask(
        task_type=TaskTypes.SHIFT_OFF,
        task_plan={
            "meeting": ["Current", "初雪"],
            "contact": ["红"],
            "dormitory_1": [incoming, "冰酿", other, "能天使", "年"],
        },
    )
    instance.task, instance.tasks = task, [task]
    instance._prepare_group_shift(task, remember_targets=True)
    work = {room: list(task.plan[room]) for room in ("meeting", "contact")}
    apply_plan(instance, work)
    if consumed:
        for room in work:
            task.plan.pop(room)
    if retry:
        assert not instance._complete_group_shift(task)
        instance._prepare_group_shift(task, remember_targets=True)
    if applicant == "blacklist":
        data.config.free_blacklist.append(incoming)
    elif applicant == "workaholic":
        data.operators[incoming].workaholic = True
    elif applicant in ("cap", "outside_cap"):
        data.config.operator_mood_limits[incoming] = {"lower": 0, "upper": 12}
        data.operators[incoming].upper_limit = 12
        data.operators[incoming].mood = 12
    before_time = task.time
    before_expected = dict(task.group_shift_expected)
    room_selection = MagicMock()

    def select_room(new_plan, room, plan, **kwargs):
        instance.prepare_dorm_selection(plan[room], room)
        room_selection(room)
        return new_plan

    monkeypatch.setattr(instance, "agent_arrange_room", select_room)
    if applicant != "outside":
        instance.agent_arrange(task.plan)
        if applicant == "same":
            assert task.plan["dormitory_1"][0] == incoming
        else:
            assert incoming not in task.plan["dormitory_1"]
            assert incoming not in task.group_shift_expected.values()
        room_selection.assert_any_call("dormitory_1")
        assert not config.stop_mower.is_set()
        assert not data.group_is_resting("另一组")
        apply_plan(instance, {"dormitory_1": task.plan["dormitory_1"]})
        task.plan.clear()
        assert instance._complete_group_shift(task)
        assert data.group_is_resting("另一组")
    else:
        instance.agent_arrange(task.plan)
        room_selection.assert_any_call("dormitory_1")
        assert task.plan["dormitory_1"][0] == incoming
        assert task.group_shift_expected == before_expected
        assert task.time == before_time
        assert not config.stop_mower.is_set()
        assert not data.group_is_resting("另一组")
        assert not data.group_is_resting("第三组")


@pytest.mark.parametrize("consumed", [False, True])
@pytest.mark.parametrize("exclusion", ["blacklist", "workaholic"])
def test_mixed_shared_pending_return_keeps_named_fixed_cover(
    solver, monkeypatch, consumed, exclusion
):
    from threading import Event

    monkeypatch.setattr(config, "stop_mower", Event())
    plans = solver.global_plan["default_plan"].plan
    plans["meeting"][1].group = "另一组"
    plans["dormitory_1"][0].group_bindings = [
        {"group": "另一组", "replacement": ["Free"]}
    ]
    assert solver.initialize_operators() is None
    data = solver.op_data
    for op in data.operators.values():
        op._current_room, op.current_index = op.room, op.index
        op.mood, op.time_stamp = 5, datetime.now()
    data.commit_group_shifts({"联动": False, "另一组": True})
    if exclusion == "blacklist":
        data.config.free_blacklist.append("黑角")
    else:
        data.operators["黑角"].workaholic = True
    task = SchedulerTask(
        task_type=TaskTypes.SHIFT_OFF,
        task_plan={
            "meeting": ["陈", "银灰"],
            "contact": ["红"],
            "dormitory_1": ["黑角", *["Current"] * 4],
        },
    )
    solver.task, solver.tasks = task, [task]
    solver._prepare_group_shift(task, remember_targets=True)
    work = {room: list(task.plan[room]) for room in ("meeting", "contact")}
    apply_plan(solver, work)
    if consumed:
        for room in work:
            task.plan.pop(room)

    def select_room(new_plan, room, plan, **kwargs):
        solver.prepare_dorm_selection(plan[room], room)
        return new_plan

    monkeypatch.setattr(solver, "agent_arrange_room", select_room)
    solver.agent_arrange(task.plan)

    assert task.plan["dormitory_1"][0] == "黑角"
    assert task.group_shift_expected["dormitory_1", 0] == "黑角"
    assert not config.stop_mower.is_set()
    assert data.group_is_resting("另一组")
    apply_plan(solver, {"dormitory_1": task.plan["dormitory_1"]})
    task.plan.clear()
    assert solver._complete_group_shift(task)
    assert data.group_is_resting("联动")
    assert not data.group_is_resting("另一组")


@pytest.mark.parametrize("retry", [False, True])
@pytest.mark.parametrize("consumed", [False, True])
@pytest.mark.parametrize("returning", ["联动", "另一组"])
def test_shared_free_capacity_survives_first_group_return(
    solver, retry, consumed, returning
):
    instance = solver
    plans = instance.global_plan["default_plan"].plan
    plans["meeting"][1].group = "另一组"
    plans["contact"][0].group = "第三组"
    plans["dormitory_1"][0].replacement = ["Free"]
    plans["dormitory_1"][0].group_bindings = [
        {"group": "另一组", "replacement": ["Free"]}
    ]
    assert instance.initialize_operators() is None
    data = instance.op_data
    for name in ("泥岩", "年"):
        data.add(Operator(name, "factory"))
        data.operators[name].operator_type = "high"
        data.operators[name].resting_priority = "low"
    for op in data.operators.values():
        op.current_room, op.current_index = "", -1
        op.mood, op.time_stamp = 5, datetime.now()
    first, remaining = ("伊内丝", "银灰") if returning == "联动" else ("银灰", "伊内丝")
    apply_plan(
        instance,
        {
            "meeting": ["陈", "初雪"],
            "contact": ["讯使"],
            "dormitory_1": [first, "冰酿", remaining, "泥岩", "年"],
        },
    )
    data.commit_group_shifts({"联动": True, "另一组": True, "第三组": False})
    data.select_group_binding("塑心", returning)
    work = {
        "meeting": [first, "Current"] if returning == "联动" else ["Current", first],
        "contact": ["红"],
    }
    task = SchedulerTask(
        task_type=TaskTypes.SHIFT_ON,
        task_plan={
            **work,
            "dormitory_1": [remaining, "Current", "讯使", "Current", "Current"],
        },
    )
    instance.task, instance.tasks = task, [task]
    instance._prepare_group_shift(task, remember_targets=True)
    apply_plan(instance, work)
    if consumed:
        for room in work:
            task.plan.pop(room)
    if retry:
        assert not instance._complete_group_shift(task)
        instance._prepare_group_shift(task, remember_targets=True)
    row = task.plan["dormitory_1"]

    instance.prepare_dorm_selection(row, "dormitory_1")

    assert row[0] == remaining and row[2] == "讯使"
    assert data.group_is_resting(returning)
    apply_plan(instance, {"dormitory_1": row})
    task.plan.clear()
    assert instance._complete_group_shift(task)
    assert not data.group_is_resting(returning)
    other = "另一组" if returning == "联动" else "联动"
    assert data.group_is_resting(other)
    bed = next(bed for bed in data.dorm if bed.position == ("dormitory_1", 0))
    assert data.is_effective_free_slot(bed)
    assert not data.is_effective_free_slot(bed, inactive_groups={returning, other})


@pytest.mark.parametrize("retry", [False, True])
@pytest.mark.parametrize("occupied", [False, True])
@pytest.mark.parametrize("secondary", [False, True])
def test_pending_shift_keeps_capacity_after_work_rooms_finish(
    grouped_free_capacity, retry, occupied, secondary
):
    instance = grouped_free_capacity
    data = instance.op_data
    data.commit_group_shifts({"联动": False})
    if occupied:
        data.add(Operator("乌尔比安", "factory"))
        resident = data.operators["乌尔比安"]
        resident.operator_type, resident.resting_priority, resident.mood = (
            "high",
            "standby",
            19,
        )
        apply_plan(instance, {"dormitory_1": [resident.name]})
    if secondary:
        owner = data.operators["塑心"]
        owner.group, owner.replacement = "主组", ["黑角"]
        owner.group_bindings = [
            {"group": "主组", "replacement": ["黑角"]},
            {"group": "联动", "replacement": ["Free"]},
        ]
        slot = data.plan["dormitory_1"][0]
        slot.group, slot.replacement = "主组", ["黑角"]
        slot.group_bindings = [{"group": "联动", "replacement": ["Free"]}]
    # Keep the fixed-bed admission under test; the other members already rest.
    apply_plan(
        instance, {"dormitory_1": ["Current", "Current", "伊内丝", "讯使", "Current"]}
    )
    task = SchedulerTask(
        task_type=TaskTypes.SHIFT_OFF,
        task_plan={
            "meeting": ["陈", "初雪"],
            "contact": ["红"],
            "dormitory_1": ["银灰", "Current", "Current", "Current", "Current"],
        },
    )
    instance.task, instance.tasks = task, [task]
    instance._prepare_group_shift(task, remember_targets=True)
    work = {room: task.plan.pop(room) for room in ("meeting", "contact")}
    observed = data.project_arrangements([work])
    data.operators, data.dorm = observed.operators, observed.dorm
    assert not data.group_is_resting("联动")
    if occupied:
        assert data.get_current_operator("dormitory_1", 0).name == "乌尔比安"
    if retry:
        assert not instance._complete_group_shift(task)
        instance._prepare_group_shift(task, remember_targets=True)
    row = task.plan["dormitory_1"]

    instance.prepare_dorm_selection(row, "dormitory_1")

    assert row[0] == "银灰"
    assert not data.group_is_resting("联动")
    observed = data.project_arrangements([task.plan])
    data.operators, data.dorm = observed.operators, observed.dorm
    task.plan.clear()
    assert instance._complete_group_shift(task)
    assert data.group_is_resting("联动")
    assert not task.plan and not task.group_shift_expected


@pytest.mark.parametrize("resting", [False, True])
@pytest.mark.parametrize("same_group", [False, True])
@pytest.mark.parametrize("entry", ["named", "page", "mood_page"])
def test_pending_shift_capacity_applies_to_selection(
    grouped_free_capacity, monkeypatch, resting, same_group, entry
):
    from arknights_mower.tests.choose_agent_filter_tests import selection_solver

    data = grouped_free_capacity.op_data
    data.commit_group_shifts({"联动": not resting})
    incoming = data.operators["银灰"]
    incoming.group = "联动" if same_group else "外组"
    row = [incoming.name, "冰酿", "泥岩", "能天使", "年"]
    task = SchedulerTask(task_type=TaskTypes.SHIFT_ON, task_plan={"dormitory_1": row})
    task.group_shift_transitions = {"联动": resting}
    grouped_free_capacity.task = task
    if entry == "named":
        grouped_free_capacity.prepare_dorm_selection(row, "dormitory_1")
        assert (row[0] == incoming.name) is (resting and same_group)
        assert data.group_is_resting("联动") is not resting
        return

    instance, selected = selection_solver(
        monkeypatch, residents=["冰酿", "泥岩", "能天使", "年"]
    )
    data.add(Operator("杜林", ""))
    instance.op_data, instance.task = data, task
    instance.get_free_list = MagicMock(
        side_effect=lambda *args, **kwargs: (
            ["杜林"] if kwargs.get("include_full") else [incoming.name]
        )
    )
    row = ["Free", "冰酿", "泥岩", "能天使", "年"]
    task.plan["dormitory_1"] = row
    instance.choose_agent(
        row,
        "dormitory_1",
        dorm_mood_candidates=[incoming.name, "杜林"] if entry == "mood_page" else [],
    )
    assert row[0] == (incoming.name if resting and same_group else "杜林")
    assert selected == row
    assert data.group_is_resting("联动") is not resting


@pytest.mark.parametrize("resting", [False, True])
@pytest.mark.parametrize("resident", [None, "陈", "泥岩"])
def test_pending_shift_preserves_capacity_and_occupied_bed_protection(
    grouped_free_capacity, resting, resident
):
    instance = grouped_free_capacity
    data = instance.op_data
    data.commit_group_shifts({"联动": not resting})
    if resident:
        apply_plan(instance, {"dormitory_1": [resident]})
    bed = next(bed for bed in data.dorm if bed.position == ("dormitory_1", 0))
    transitions = {"联动": resting}
    assert data._slot_takable(bed, requester="银灰", group_transitions=transitions) is (
        resting and resident != "泥岩"
    )
    assert transitions == {"联动": resting}
    assert data.group_is_resting("联动") is not resting


@pytest.mark.parametrize("mood_fallback", [False, True])
def test_unknown_page_selection_respects_grouped_free_capacity(
    grouped_free_capacity, monkeypatch, mood_fallback
):
    from arknights_mower.tests.choose_agent_filter_tests import selection_solver

    data = grouped_free_capacity.op_data
    for name in ("伊芙利特", "杜林"):
        data.add(Operator(name, ""))
        data.operators[name].time_stamp = None
    data.config.ope_resting_priority.append("伊芙利特")
    instance, selected = selection_solver(
        monkeypatch, residents=["冰酿", "泥岩", "能天使", "年"]
    )
    instance.op_data = data
    instance.get_free_list = MagicMock(
        side_effect=lambda *args, **kwargs: (
            ["杜林"] if kwargs.get("include_full") else ["伊芙利特"]
        )
    )
    row = ["Free", "冰酿", "泥岩", "能天使", "年"]
    instance.choose_agent(
        row,
        "dormitory_1",
        dorm_mood_candidates=["伊芙利特", "杜林"] if mood_fallback else [],
    )
    assert row[0] == "杜林"
    assert selected == row
    if not mood_fallback:
        assert any(
            call.kwargs.get("include_full")
            for call in instance.get_free_list.call_args_list
        )


def test_returning_group_reclaims_lower_tier_capacity_across_positions(
    grouped_free_capacity,
):
    instance = grouped_free_capacity
    data = instance.op_data
    # An outsider occupies the manager's physical position; the idle resident is elsewhere.
    data.operators["陈"].current_room = ""
    apply_plan(instance, {"dormitory_1": ["泥岩", "Current", "陈", "能天使", "年"]})
    data.plan["meeting"][0].replacement = ["黑角"]
    data.operators["陈"].operator_type = "low"
    plan = {"dormitory_1": ["塑心", "Current", "Current", "Current", "Current"]}
    recalled = rebalance_closing_dorm_slots(data, plan, {"塑心"})
    assert recalled == {"塑心"}
    assert {bed.name for bed in data.dorm if bed.name} == {"泥岩", "能天使", "年"}
    assert "泥岩" in plan["dormitory_1"]


def test_later_release_follows_occupant_after_projected_bed_closure(solver):
    configure_explicit_free_bed(solver)
    data = solver.op_data
    now = datetime.now()
    occupants = ["泥岩", "陈", "能天使", "年"]
    for bed, name in zip(data.dorm, occupants):
        bed.name = name
        bed.time = now + timedelta(hours=4)
        op = data.operators[name]
        op.current_room, op.current_index = bed.position
        op.time_stamp = now

    # 未来回班关闭 0 号位后，泥岩会迁到其他床；释放任务必须跟人，
    # 不能因为原床被清空而消失，也不能提前修改当前真实床位。
    data.config.free_room = True
    closing = Dormitory(data.dorm[0].position, "伊内丝", now + timedelta(hours=1))
    future = data.dorm[0]
    tasks = generate_plan_by_drom(
        {
            now + timedelta(hours=1): ([closing], False),
            now + timedelta(hours=4): ([future], None),
        },
        data,
    )

    assert future.name == "泥岩"
    assert len(tasks) == 2
    assert tasks[0].type == TaskTypes.SHIFT_ON
    assert tasks[0].plan["dormitory_1"][0] == "塑心"
    destination = tasks[0].plan["dormitory_1"].index("泥岩")
    assert tasks[1].type == TaskTypes.RELEASE_DORM
    assert tasks[1].time == now + timedelta(hours=4)
    assert tasks[1].plan["dormitory_1"][destination] == "Free"
    assert tasks[1].plan["dormitory_1"][0] == "Current"


def test_future_return_does_not_clear_live_resting_state(solver):
    configure_explicit_free_bed(solver)
    shift_off(solver)
    data = solver.op_data
    before_beds = deepcopy([vars(bed) for bed in data.dorm])
    before_operators = deepcopy({name: vars(op) for name, op in data.operators.items()})
    batches = {datetime.now() + timedelta(hours=4): (data.dorm, True)}

    first = generate_plan_by_drom(batches, data)
    second = generate_plan_by_drom(batches, data)

    assert [vars(bed) for bed in data.dorm] == before_beds
    assert {name: vars(op) for name, op in data.operators.items()} == before_operators
    assert [(task.time, task.type, task.plan) for task in first] == [
        (task.time, task.type, task.plan) for task in second
    ]
    assert first[0].plan["dormitory_1"][0] == "塑心"


def test_repeated_metadata_keeps_resting_group_and_prevents_false_fill(solver):
    solver.global_plan["default_plan"].plan["factory"] = [Room("鸿雪", "", ["空弦"])]
    configure_explicit_free_bed(solver)
    apply_plan(solver, {"factory": ["鸿雪"]})
    shift_off(solver)
    data = solver.op_data
    data.config.free_room = True
    data.operators["泥岩"].mood = 2
    data.operators["能天使"].mood = 2
    # 固定相同的完成时间，避免 datetime.now() 的微秒差掩盖批次碰撞。
    completed_at = datetime.now() + timedelta(hours=4)
    for bed in data.dorm:
        if bed.name:
            bed.time = completed_at
    before = [(bed.name, bed.time) for bed in data.dorm]

    solver.plan_metadata()
    first = [
        (task.time, task.plan)
        for task in solver.tasks
        if task.type == TaskTypes.SHIFT_ON
    ]
    solver.plan_metadata()
    second = [
        (task.time, task.plan)
        for task in solver.tasks
        if task.type == TaskTypes.SHIFT_ON
    ]

    assert first and first == second
    assert [(bed.name, bed.time) for bed in data.dorm] == before
    fill_tasks = []
    try_add_release_dorm({}, None, data, fill_tasks)
    protected = {bed.position for bed in data.dorm if bed.name in data.groups["联动"]}
    assert not any(
        names[index] != "Current" and (room, index) in protected
        for task in fill_tasks
        for room, names in task.plan.items()
        for index in range(len(names))
    )
    solver.tasks = []
    assert solver.agent_get_mood() is None
    assert solver.tasks == []


def test_equal_time_releases_keep_return_task_type(solver):
    configure_explicit_free_bed(solver)
    shift_off(solver)
    data = solver.op_data
    data.config.free_room = True
    completed_at = datetime.now() + timedelta(hours=4)
    for bed in data.dorm:
        if bed.name:
            bed.time = completed_at
            data.operators[bed.name].mood = 10

    solver.plan_metadata()

    returns = [task for task in solver.tasks if task.type == TaskTypes.SHIFT_ON]
    releases = [task for task in solver.tasks if task.type == TaskTypes.RELEASE_DORM]
    assert returns and releases
    assert returns[0].plan["meeting"] == ["伊内丝", "银灰"]
    assert all(room.startswith("dormitory_") for task in releases for room in task.plan)
    assert all(task.time == completed_at for task in releases)


def test_metadata_preserves_product_locked_return_and_other_releases(solver):
    apply_plan(
        solver,
        {
            "meeting": ["陈", "初雪"],
            "dormitory_1": ["塑心", "冰酿", "伊内丝", "银灰", "年"],
        },
    )
    solver.op_data.config.free_room = True
    solver.plan_metadata()
    locked = next(task for task in solver.tasks if task.type == TaskTypes.SHIFT_ON)
    slots = {
        (room, index)
        for room, names in locked.plan.items()
        for index, name in enumerate(names)
        if name != "Current"
    }
    solver._reserve_deferred_product_shift(locked, slots)
    locked.time += timedelta(hours=1)
    locked.pending_product_targets = {"room_3_1": "exp3"}
    solver._refresh_deferred_product_reservations()
    before = deepcopy(vars(locked))
    reserved = solver.op_data.reserved_product_replacements.copy()
    beds_before = deepcopy([vars(bed) for bed in solver.op_data.dorm])

    for _ in range(2):
        solver.plan_metadata()
        solver._refresh_deferred_product_reservations()
        assert any(task is locked for task in solver.tasks)
        assert vars(locked) == before
        assert solver.op_data.reserved_product_replacements == reserved
        assert [task for task in solver.tasks if task.type == TaskTypes.SHIFT_ON] == [
            locked
        ]
        assert any(task.type == TaskTypes.RELEASE_DORM for task in solver.tasks)
        assert [vars(bed) for bed in solver.op_data.dorm] == beds_before

    solver.tasks.remove(locked)
    solver._refresh_deferred_product_reservations()
    solver.plan_metadata()
    assert not solver.op_data.reserved_product_replacements
    assert any(task.type == TaskTypes.SHIFT_ON for task in solver.tasks)


def test_release_ignores_operator_with_stale_empty_position(solver):
    data = solver.op_data
    bed = data.dorm[0]
    bed.name = "年"
    bed.time = datetime.now() + timedelta(hours=1)
    data.operators["年"].current_room = ""
    data.operators["年"].current_index = -1
    data.config.free_room = True

    assert (
        generate_plan_by_drom(
            {bed.time: ([bed], None)},
            data,
        )
        == []
    )


@pytest.mark.parametrize("resident", ["塑心", "银灰"])
def test_explicit_free_correction_only_removes_fixed_resident(solver, resident):
    configure_explicit_free_bed(solver)
    if resident != "塑心":
        apply_plan(solver, {"dormitory_1": [resident] + ["Current"] * 4})
    solver.task = None
    agents = ["Free", "冰酿", "泥岩", "能天使", "年"]

    solver.preserve_resting_crafters(agents, "dormitory_1")

    # 固定宿管遵循明确离宿；占用同一动态床位的工作主班仍须保床。
    if resident == "塑心":
        assert agents[0] in {"陈", "初雪", "红", "黑角"}
    else:
        assert agents[0] == resident
    assert agents[1:] == ["冰酿", "泥岩", "能天使", "年"]


def test_explicit_free_resident_slot_reduces_required_free_beds(solver):
    configure_explicit_free_bed(solver)
    # 三名工作成员只需要两个 Free 床位；第三个床位由不可接管的主力占用。
    solver.op_data.operators["泥岩"].operator_type = "high"
    solver.op_data.operators["泥岩"].mood = 10
    apply_plan(
        solver,
        {"dormitory_1": ["Current", "Current", "泥岩", "Current", "Current"]},
    )
    for name in ["伊内丝", "银灰", "讯使"]:
        solver.op_data.operators[name].mood = 5

    plan, _ = shift_off(solver)
    assert plan["dormitory_1"][0] == "Free"
    assert {d.name for d in solver.op_data.dorm} == {
        "伊内丝",
        "泥岩",
        "银灰",
        "讯使",
    }


def test_returning_resident_rebalances_all_resting_agents_before_closing_bed(solver):
    configure_explicit_free_bed(solver)
    data = solver.op_data
    now = datetime.now()
    occupants = ["泥岩", "陈", "能天使", "年"]
    for bed, name in zip(data.dorm, occupants):
        bed.name = name
        bed.time = now + timedelta(hours=4)
        op = data.operators[name]
        op.current_room, op.current_index = bed.position
        op.time_stamp = now
    data.operators["泥岩"].operator_type = "high"
    data.operators["泥岩"].resting_priority = "low"
    data.operators["泥岩"].mood = 20
    data.operators["陈"].mood = 2
    data.operators["能天使"].mood = 2
    data.operators["年"].mood = 20

    returning = set(data.groups["联动"])
    plan = {
        "meeting": ["伊内丝", "银灰"],
        "contact": ["讯使"],
        "dormitory_1": ["塑心", "Current", "Current", "Current", "Current"],
    }
    rebalance_closing_dorm_slots(data, plan, returning)

    # 容量缩为三张后，只淘汰排序最低且心情最高的年；陈和能天使保留
    # 有效原床，泥岩迁入年腾出的床，不把整间宿舍按排名重新搬一遍。
    assert plan["dormitory_1"] == ["塑心", "Current", "Current", "Current", "泥岩"]
    assert [bed.name for bed in data.dorm] == ["", "陈", "能天使", "泥岩"]
    assert all(bed.time == now + timedelta(hours=4) for bed in data.dorm[1:])


def test_closing_bed_keeps_existing_single_recovery_target(solver):
    from arknights_mower.utils.calculated_mood import known_operator_stages
    from arknights_mower.utils.dorm_recovery import (
        record_recovery_target,
        recovery_managers,
    )

    configure_explicit_free_bed(solver)
    data = solver.op_data
    room = "dormitory_1"
    names = ["泥岩", "闪灵", "陈", "能天使", "年"]
    data.add(Operator("闪灵", ""))
    apply_plan(solver, {room: names})
    now = datetime.now()
    for bed in data.dorm:
        bed.time = now + timedelta(hours=4)
        op = data.operators[bed.name]
        op.time_stamp = now
        op.mood = 2
    target = data.operators["年"]
    target.mood = 23
    stages = known_operator_stages(data)
    managers = recovery_managers(data, room, names, stages=stages)
    record_recovery_target(
        data, room, target, target.current_index, managers, names, stages
    )
    plan = {
        "meeting": ["伊内丝", "银灰"],
        "contact": ["讯使"],
        "dormitory_1": ["塑心", "Current", "Current", "Current", "Current"],
    }

    rebalance_closing_dorm_slots(data, plan, set(data.groups["联动"]))

    assert "年" in [bed.name for bed in data.dorm]
    assert "能天使" not in [bed.name for bed in data.dorm]
    assert target.dorm_recovery_room == "dormitory_1"


@pytest.mark.parametrize("other_beds_occupied", [False, True])
@pytest.mark.parametrize("replacement", [False, True])
def test_auto_free_recovery_fills_vacancy_before_replacing_full_resident(
    solver, other_beds_occupied, replacement
):
    configure_explicit_free_bed(solver)
    data = solver.op_data
    data.config.free_room = True
    for name in ("泥岩", "年"):
        data.operators[name].current_room = ""
        data.operators[name].current_index = -1
    apply_plan(
        solver,
        {
            "dormitory_1": [
                "年",
                "冰酿",
                "陈",
                "能天使",
                "红" if other_beds_occupied else "Free",
            ]
        },
    )
    data.operators["陈"].mood = data.operators["红"].mood = 24
    bed = data.dorm[0]
    bed.time = datetime.now() - timedelta(minutes=1)
    data.operators["年"].mood = 24
    data.operators["泥岩"].mood = 5
    data.operators["泥岩"].time_stamp = datetime.now()
    if replacement:
        data.plan["meeting"][0].replacement.append("泥岩")
    tasks = []

    try_add_release_dorm({}, None, data, tasks)

    # 有空床先补空床；没有空床时，实读低心情候选可接管已回满住客。
    assert len(tasks) == 1
    row = tasks[0].plan["dormitory_1"]
    projected = data.project_arrangements([tasks[0].plan])
    assert projected.operators["泥岩"].is_resting()
    if not other_beds_occupied:
        # 单回分配可以把原住者移入空床，但不能因填空床而清退原住者。
        assert projected.operators["年"].is_resting()
        assert {bed.name for bed in projected.dorm} == {"泥岩", "年", "陈", "能天使"}
    else:
        assert row[0] == "泥岩"
    assert data.operators["年"].current_index == 0
    assert data.operators["泥岩"].current_room == ""


def test_mood_driven_resting_schedules_resident_cover(solver, monkeypatch):
    config.conf.rescue_threshold = 0
    monkeypatch.setattr(solver, "plan_metadata", lambda: None)
    solver.total_agent = [
        op
        for op in solver.op_data.operators.values()
        if op.is_high() and not op.room.startswith("dorm")
    ]
    solver.resting()
    assert solver.tasks[0].type == TaskTypes.SHIFT_OFF
    assert solver.tasks[0].plan["dormitory_1"][0] == "黑角"
    assert {d.name for d in solver.op_data.dorm} == {"伊内丝", "银灰", "讯使"}


def set_resident_candidates(solver, names):
    solver.op_data.operators["塑心"].replacement = names.copy()
    solver.op_data.plan["dormitory_1"][0].replacement = names.copy()


@pytest.mark.parametrize(
    "first_mood,second_mood,first_known,second_known,expected",
    [
        (20, 5, True, True, "泥岩"),
        (5, 20, True, True, "黑角"),
        (5, 5, True, True, "黑角"),
        (0, 20, False, True, "泥岩"),
        (20, 0, True, False, "黑角"),
        (20, 0, False, False, "黑角"),
        (-1, 20, True, True, "泥岩"),
    ],
)
def test_dorm_candidates_prefer_lowest_known_mood(
    solver, first_mood, second_mood, first_known, second_known, expected
):
    set_resident_candidates(solver, ["黑角", "泥岩"])
    for name, mood, known in [
        ("黑角", first_mood, first_known),
        ("泥岩", second_mood, second_known),
    ]:
        op = solver.op_data.operators[name]
        op.mood = mood
        op.time_stamp = datetime.now() if known else None
    plan, _ = shift_off(solver)
    assert plan["dormitory_1"][0] == expected
    assert solver.op_data.operators["塑心"].replacement == ["黑角", "泥岩"]
    solver.enter_room.assert_not_called()


def test_dorm_candidate_order_uses_predicted_current_mood(solver):
    set_resident_candidates(solver, ["黑角", "泥岩"])
    first = solver.op_data.operators["黑角"]
    first.mood = 10
    first.time_stamp = datetime.now() - timedelta(hours=2)
    first.depletion_rate = -2  # 已恢复到约 14 点。
    solver.op_data.operators["泥岩"].mood = 12
    assert shift_off(solver)[0]["dormitory_1"][0] == "泥岩"


def test_dorm_candidates_compare_current_mood_without_subtracting_limit(solver):
    set_resident_candidates(solver, ["黑角", "泥岩"])
    solver.op_data.operators["黑角"].mood = 10
    solver.op_data.operators["黑角"].lower_limit = 9
    solver.op_data.operators["泥岩"].mood = 8
    assert shift_off(solver)[0]["dormitory_1"][0] == "泥岩"


@pytest.mark.parametrize("unavailable", ["working", "busy", "reserved"])
def test_lowest_mood_dorm_candidate_must_still_be_available(
    solver, monkeypatch, unavailable
):
    set_resident_candidates(solver, ["黑角", "泥岩"])
    solver.op_data.operators["黑角"].mood = 0
    solver.op_data.operators["泥岩"].mood = 10
    used = []
    if unavailable == "working":
        solver.op_data.operators["黑角"].current_room = "central"
    elif unavailable == "busy":
        monkeypatch.setattr(
            base_schedule, "_is_mastery_busy", lambda name: name == "黑角"
        )
    else:
        used.append("黑角")
    plan = {}
    solver.get_resting_plan(solver.op_data.groups["联动"], used, plan, 0)
    assert plan["dormitory_1"][0] == "泥岩"


def test_normal_workplace_keeps_configured_replacement_order(solver):
    solver.op_data.operators["伊内丝"].replacement = ["陈", "泥岩"]
    solver.op_data.operators["陈"].mood = 24
    solver.op_data.operators["泥岩"].mood = 0
    assert shift_off(solver)[0]["meeting"][0] == "陈"


def configure_work_cover_mood_limits(solver, second_mood):
    data = solver.op_data
    data.add(Operator("砾", ""))
    worker = data.operators["伊内丝"]
    worker.replacement = ["陈", "砾"]
    data.plan["meeting"][0].replacement = worker.replacement.copy()
    data.config.operator_mood_limits = {"砾": {"lower": 12, "upper": 16}}
    data.init_mood_limit()

    now = datetime.now()
    first = data.operators["陈"]
    first.current_room, first.current_index = "", -1
    first.mood, first.time_stamp = 0, now
    second = data.operators["砾"]
    second.current_room, second.current_index = "", -1
    second.mood, second.time_stamp = second_mood, now
    return data


def test_work_replacement_all_exhausted_aborts_group_shift(solver):
    data = configure_work_cover_mood_limits(solver, 11)
    plan, replacements = {}, []

    solver.get_resting_plan(data.groups["联动"], replacements, plan, 0)

    assert plan == {}
    assert replacements == []


@pytest.mark.parametrize("blocked", ["busy", "reserved"])
def test_work_replacement_never_falls_back_to_exhausted_when_healthy_is_blocked(
    solver, monkeypatch, blocked
):
    data = configure_work_cover_mood_limits(solver, 13)
    if blocked == "busy":
        monkeypatch.setattr(
            base_schedule, "_is_mastery_busy", lambda name: name == "砾"
        )
    else:
        task = SchedulerTask(
            task_type=TaskTypes.SHIFT_OFF, task_plan={"meeting": ["砾"]}
        )
        task.product_shift_locked = True
        task.product_lock_names = {"砾"}
        solver.tasks.append(task)
    plan, replacements = {}, []

    solver.get_resting_plan(data.groups["联动"], replacements, plan, 0)

    assert plan == {}
    assert replacements == []


def test_dorm_correction_selects_low_mood_cover_but_does_not_churn(solver):
    set_resident_candidates(solver, ["黑角", "泥岩"])
    solver.op_data.operators["黑角"].mood = 20
    solver.op_data.operators["泥岩"].mood = 5
    shift_off(solver)
    # 模拟宿舍换班尚未执行，组内工作干员已经休息。
    apply_plan(
        solver, {"dormitory_1": ["塑心", "Current", "Current", "Current", "Current"]}
    )
    assert solver.agent_get_mood() == "self_correction"
    assert solver.tasks[-1].plan == {
        "dormitory_1": ["泥岩", "Current", "Current", "Current", "Current"]
    }
    apply_plan(solver, solver.tasks.pop().plan)
    # 候选心情高低反转，已入驻的有效替班仍保留，不拉工作组回班。
    solver.op_data.operators["黑角"].mood = 0
    solver.op_data.operators["泥岩"].mood = 24
    for _ in range(2):
        assert solver.agent_get_mood() is None
        assert solver.tasks == []
        assert solver.op_data.get_current_operator("dormitory_1", 0).name == "泥岩"
        assert solver.op_data.group_is_resting("联动")


@pytest.mark.parametrize("mood", [0, 12, 24, -1])
def test_resident_mood_does_not_compete_for_worker_replacements(
    solver, monkeypatch, mood
):
    resident = solver.op_data.operators["塑心"]
    resident.mood = mood
    # 即使宿舍成员最先配置、心情最低，也不能先抢走工作成员唯一的替班。
    solver.op_data.groups["联动"].remove("塑心")
    solver.op_data.groups["联动"].insert(0, "塑心")
    set_resident_candidates(solver, ["陈", "黑角"])
    # 这个用例只验证宿舍成员心情不参与工作替班竞争；工作替班本身需保持可用。
    solver.op_data.operators["陈"].mood = 1
    monkeypatch.setattr(
        resident,
        "current_mood",
        MagicMock(side_effect=AssertionError("resident mood must not be compared")),
    )
    plan, _ = shift_off(solver)
    assert plan["meeting"][0] == "陈"
    assert plan["dormitory_1"][0] == "黑角"
    resident.current_mood.assert_not_called()


@pytest.mark.parametrize(
    "room,targets,first",
    [
        ("meeting", None, "银灰"),
        ("factory", [], "伊内丝"),
        ("train", None, "伊内丝"),
        ("train", ["银灰"], "银灰"),
    ],
)
def test_group_priority_and_shift_off_use_the_same_order(
    solver, monkeypatch, room, targets, first
):
    data = solver.op_data
    # 银灰心情最高，距个人下限最近。伊内丝与讯使同分，沿用组内顺序。
    for name, mood, lower in [("伊内丝", 6, 0), ("银灰", 10, 9), ("讯使", 6, 0)]:
        op = data.operators[name]
        op.mood, op.lower_limit, op.depletion_rate = mood, lower, 0
        op.resting_priority = "high" if name == "讯使" else "low"
    data.operators["银灰"].current_room = room
    monkeypatch.setattr(
        solver, "check_fia", lambda: (targets, "dormitory_1" if targets else None)
    )

    solver.rearrange_resting_priority("联动")
    assert data.operators[first].resting_priority == "high"
    covers = []
    assert solver.get_resting_plan(data.groups["联动"], covers, {}, 0)
    assert covers == (
        ["初雪", "陈", "红", "黑角"]
        if first == "银灰"
        else ["陈", "红", "初雪", "黑角"]
    )


def test_resting_priority_ignores_resident_mood_and_priority(solver, monkeypatch):
    resident = solver.op_data.operators["塑心"]
    original_group = solver.op_data.groups["联动"].copy()
    resident.resting_priority = "high"
    for name in ["伊内丝", "银灰", "讯使"]:
        solver.op_data.operators[name].resting_priority = "low"
    monkeypatch.setattr(
        resident,
        "current_mood",
        MagicMock(side_effect=AssertionError("resident mood must not be compared")),
    )
    solver.rearrange_resting_priority("联动")
    assert resident.resting_priority == "high"
    assert all(
        solver.op_data.operators[name].resting_priority == "low"
        for name in ["伊内丝", "银灰", "讯使"]
    )
    assert solver.op_data.groups["联动"] == original_group
    resident.current_mood.assert_not_called()


def test_fia_working_target_does_not_compare_resident_mood(solver, monkeypatch):
    solver.op_data.operators["伊内丝"].depletion_rate = 1
    resident = solver.op_data.operators["塑心"]
    monkeypatch.setattr(
        resident,
        "current_mood",
        MagicMock(side_effect=AssertionError("resident mood must not be compared")),
    )
    monkeypatch.setattr(solver, "check_fia", lambda: (["伊内丝"], "dormitory_1"))
    solver.task = SchedulerTask(task_type=TaskTypes.FIAMMETTA)
    solver.plan_fia()
    assert solver.tasks[0].plan["dormitory_1"] == ["伊内丝", "菲亚梅塔"]
    assert solver.tasks[0].meta_data == "伊内丝"
    resident.current_mood.assert_not_called()


@pytest.mark.parametrize("lower_limit,selected", [(0, False), (2, True), (6, True)])
def test_fia_keeps_group_comparison_relative_to_lower_limit(
    solver, monkeypatch, lower_limit, selected
):
    for name, mood in [("伊内丝", 10), ("银灰", 8), ("讯使", 24)]:
        solver.op_data.operators[name].mood = mood
    solver.op_data.operators["伊内丝"].lower_limit = lower_limit
    # 此用例只验证阈值比较，读房更新由专门的充能回归覆盖。
    solver._refresh_fia_candidate_moods = MagicMock()
    monkeypatch.setattr(config.conf, "fia_fool", True)
    monkeypatch.setattr(solver, "check_fia", lambda: (["伊内丝"], "dormitory_1"))
    solver.task = SchedulerTask(task_type=TaskTypes.FIAMMETTA)
    solver.plan_fia()
    assert bool(solver.tasks[0].plan) is selected
    if selected:
        assert solver.tasks[0].plan["dormitory_1"] == ["伊内丝", "菲亚梅塔"]


@pytest.mark.parametrize("ling_xi", [1, 2])
@pytest.mark.parametrize("room", ["central", "dormitory_1"])
def test_ling_xi_group_mood_limits_exclude_dorm_residents(solver, ling_xi, room):
    data = solver.op_data
    data.config.ling_xi = ling_xi
    data.add(Operator("夕", room, index=0, group="联动", operator_type="high"))
    data.init_mood_limit()
    assert data.operators["塑心"].lower_limit == 0
    assert data.operators["伊内丝"].lower_limit == (12 if room == "central" else 0)


@pytest.mark.parametrize(
    "name,group",
    [("塑心", ""), ("菲亚梅塔", ""), ("菲亚梅塔", "感知")],
)
def test_mood_sort_excludes_ungrouped_dorms_and_fia(solver, name, group):
    operator = Operator(name, "dormitory_1", group=group, replacement=["黑角", "泥岩"])
    solver.op_data.operators["黑角"].mood = 20
    solver.op_data.operators["泥岩"].mood = 0
    assert solver.op_data.replacement_candidates(operator) == ["黑角", "泥岩"]
    assert operator.replacement == ["黑角", "泥岩"]


def test_fia_keeps_original_priority_instead_of_dorm_candidate_mood_sort(
    solver, monkeypatch
):
    candidates = ["伊内丝", "讯使"]
    for name, mood in [("伊内丝", 10), ("讯使", 2)]:
        operator = solver.op_data.operators[name]
        operator.group = ""
        operator.mood = mood
        operator.depletion_rate = 1
    monkeypatch.setattr(solver, "check_fia", lambda: (candidates, "dormitory_1"))
    monkeypatch.setattr(
        solver.op_data,
        "replacement_candidates",
        MagicMock(
            side_effect=AssertionError("Fia must not use dorm candidate sorting")
        ),
    )
    monkeypatch.setattr(config.conf, "fia_fool", True)
    solver.task = SchedulerTask(task_type=TaskTypes.FIAMMETTA)
    solver.plan_fia()
    assert solver.tasks[0].plan["dormitory_1"] == ["伊内丝", "菲亚梅塔"]
    assert candidates == ["伊内丝", "讯使"]
    solver.op_data.replacement_candidates.assert_not_called()


@pytest.fixture
def ungrouped_solver(solver):
    solver.global_plan["default_plan"].plan["dormitory_1"][0].group = ""
    solver.op_data.plan["dormitory_1"][0].group = ""
    solver.op_data.operators["塑心"].group = ""
    solver.op_data.groups["联动"].remove("塑心")
    return solver


def test_ungrouped_dorm_does_not_run_group_correction(ungrouped_solver, monkeypatch):
    from arknights_mower.utils import resting_correction

    correction = MagicMock(side_effect=AssertionError("dorm groups are disabled"))
    monkeypatch.setattr(resting_correction, "correct_group_dorms", correction)
    assert not ungrouped_solver.op_data.has_dorm_groups()
    assert ungrouped_solver.agent_get_mood() is None
    assert ungrouped_solver.tasks == []
    correction.assert_not_called()


def test_ungrouped_absent_resident_keeps_average_mood(ungrouped_solver):
    data = ungrouped_solver.op_data
    data.operators["塑心"].current_room = ""
    assert data.average_mood() == pytest.approx(39 / 96)


def test_ungrouped_resident_keeps_exhaust_flag(ungrouped_solver):
    ungrouped_solver.global_plan["default_plan"].config.exhaust_require = ["塑心"]
    assert ungrouped_solver.initialize_operators() is None
    assert "塑心" in ungrouped_solver.op_data.exhaust_agent
    assert not ungrouped_solver.op_data.has_dorm_groups()


@pytest.mark.parametrize("free_room", [False, True])
def test_ungrouped_explicit_full_roster_is_preserved(
    ungrouped_solver, monkeypatch, free_room
):
    agents = ["黑角", "冰酿", "陈", "红", "初雪"]
    ungrouped_solver.op_data.config.free_room = free_room
    monkeypatch.setattr(
        ungrouped_solver,
        "preserve_resting_crafters",
        lambda agents, room, **kwargs: None,
    )
    monkeypatch.setattr(
        ungrouped_solver.op_data,
        "get_current_room",
        MagicMock(side_effect=RuntimeError("before UI")),
    )
    with pytest.raises(RuntimeError, match="before UI"):
        ungrouped_solver.choose_agent(agents, "dormitory_1")
    assert agents == ["黑角", "冰酿", "陈", "红", "初雪"]


@pytest.mark.parametrize("operation", ["shift", "priority"])
def test_normal_group_keeps_legacy_in_place_order(ungrouped_solver, operation):
    data = ungrouped_solver.op_data
    original = data.groups["联动"]
    for name, mood in [("伊内丝", 10), ("银灰", 8), ("讯使", 3)]:
        data.operators[name].mood = mood
    if operation == "shift":
        plan, _ = shift_off(ungrouped_solver)
        assert "dormitory_1" not in plan
    else:
        ungrouped_solver.rearrange_resting_priority("联动")
    assert data.groups["联动"] is original
    assert original == ["讯使", "银灰", "伊内丝"]


def test_multiple_idle_beds_finishing_together_generate_release(solver):
    data = solver.op_data
    data.config.free_room = True
    completed_at = datetime.now() + timedelta(hours=1)
    for bed in data.dorm:
        bed.time = completed_at
        data.operators[bed.name].mood = 10

    solver.plan_metadata()
    assert len(solver.tasks) == 1
    task = solver.tasks[0]
    assert task.type == TaskTypes.RELEASE_DORM
    assert task.time == completed_at
    assert task.release_dorm_targets() == {bed.name: bed.position for bed in data.dorm}
    assert task.plan == {"dormitory_1": ["Current", "Current", "Free", "Free", "Free"]}


@pytest.mark.parametrize("power_plants", [2, 3])
@pytest.mark.parametrize("offsets", [(0, 30, 68), (68, 0, 30), (30, 68, 0)])
def test_group_recovery_spread_uses_extremes_and_configured_minutes(
    solver, power_plants, offsets
):
    shift_off(solver)
    data = solver.op_data
    data.power_plant_count = power_plants
    now = datetime.now()
    beds = [bed for bed in data.dorm if data.operators[bed.name].is_high()]
    assert len(beds) == 3
    for bed, minutes in zip(beds, offsets):
        bed.time = now + timedelta(hours=2, minutes=minutes)

    def return_time():
        return next(
            task.time
            for task in plan_metadata(data, [])
            if task.type == TaskTypes.SHIFT_ON
            and "伊内丝" in [name for names in task.plan.values() for name in names]
        )

    config.conf.group_mood_gap_threshold_minutes = 60
    delayed = return_time()
    assert delayed == max(bed.time for bed in beds)
    config.conf.group_mood_gap_threshold_minutes = 68
    assert return_time() == delayed
    data.commit_group_shifts({"联动": False})
    data.commit_group_shifts({"联动": True})
    normal = return_time()
    assert normal < delayed
    config.conf.group_mood_gap_threshold_minutes = 90
    assert return_time() == normal
    config.conf.group_mood_gap_threshold_minutes = 60
    config.conf.group_mood_gap_max_extra_wait_hours = 0.5
    assert return_time() == normal + timedelta(minutes=30)


def test_priority_reorder_keeps_named_group_cover_in_fixed_bed(solver):
    resident = solver.global_plan["default_plan"].plan["dormitory_1"][0]
    resident.replacement = ["伊内丝"]
    assert solver.initialize_operators() is None
    data = solver.op_data
    data.config.dorm_order = ["dormitory_1_low", "dormitory_1"]
    apply_plan(
        solver, {"dormitory_1": ["伊内丝", "冰酿", "银灰", "Current", "Current"]}
    )
    fixed = data.get_group_dorm("dormitory_1", 0)
    before = (fixed.name, fixed.time)
    plan = scheduler_task.rebalance_plan_swap_dorms(
        data, deepcopy(data.all_dorms()), reorder=True
    )
    assert plan["dormitory_1"][0] == "Current"
    assert plan["dormitory_1"][3] == "银灰"
    assert (fixed.name, fixed.time) == before
    assert all(bed.name != "伊内丝" for bed in data.dorm)


@pytest.mark.parametrize("free_room", [True, False])
@pytest.mark.parametrize("closing_bed", [True, False])
def test_completed_group_keeps_personal_release_when_return_is_deferred(
    solver, free_room, closing_bed
):
    if closing_bed:
        configure_explicit_free_bed(solver)
    shift_off(solver)
    data = solver.op_data
    data.config.free_room = free_room
    config.conf.group_rest_in_full_on_mood_gap = False
    now = datetime.now()
    for bed in data.dorm:
        if not bed.name:
            continue
        bed.time = now
        member = data.operators[bed.name]
        member.mood = member.upper_limit
        member.time_stamp = now
        member.depletion_rate = 0
    data.operators["银灰"].rest_in_full = True

    tasks = plan_metadata(data, [])
    returning = next(task for task in tasks if task.type == TaskTypes.SHIFT_ON)
    returning.time = now + timedelta(hours=5)
    releases = [task for task in tasks if task.type == TaskTypes.RELEASE_DORM]
    targets = {name for task in releases for name in task.release_dorm_targets()}
    if free_room:
        assert {"伊内丝", "银灰", "讯使"} <= targets
    else:
        assert not targets
    if free_room:
        release = next(
            task for task in releases if "银灰" in task.release_dorm_targets()
        )
        solver.tasks = tasks
        assert solver.prepare_release_dorm(release)
        assert returning in solver.tasks
    assert returning.time == now + timedelta(hours=5)
    assert returning.plan["meeting"] == ["伊内丝", "银灰"]
    assert returning.plan["contact"] == ["讯使"]


@pytest.mark.parametrize(
    "power_plants, spread, delayed",
    [(2, 90, False), (2, 91, True), (3, 60, False), (3, 61, True)],
)
def test_group_recovery_default_depends_on_power_plants(
    solver, power_plants, spread, delayed
):
    shift_off(solver)
    data = solver.op_data
    data.power_plant_count = power_plants
    assert config.conf.group_mood_gap_threshold_minutes is None
    now = datetime.now()
    beds = [bed for bed in data.dorm if data.operators[bed.name].is_high()]
    for bed, minutes in zip(beds, (0, 30, spread)):
        bed.time = now + timedelta(hours=2, minutes=minutes)
    task = next(
        task
        for task in plan_metadata(data, [])
        if task.type == TaskTypes.SHIFT_ON
        and "伊内丝" in [name for names in task.plan.values() for name in names]
    )
    latest = max(bed.time for bed in beds)
    assert (task.time == latest) is delayed
    assert config.conf.group_mood_gap_threshold_minutes is None
