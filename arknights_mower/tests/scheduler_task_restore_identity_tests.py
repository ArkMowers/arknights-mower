"""存档恢复按原任务身份重连前置和已经让行的救急换班。"""

from copy import deepcopy
from datetime import timedelta

import pytest

from arknights_mower.tests import mastery_backup_restore_tests as recovery
from arknights_mower.utils import config
from arknights_mower.utils.config.plan import migrate_backup_tasks
from arknights_mower.utils.scheduler_task import (
    SchedulerTask,
    TaskTypes,
    defer_dorm_before_priority_task,
    scheduling,
)
from arknights_mower.utils.scheduler_task_restore import restore_scheduler_tasks

scheduler = recovery.scheduler
dispatch = recovery.dispatch
restart = recovery.restart
pytestmark = pytest.mark.usefixtures("offline_maintenance")


def test_restart_dispatches_yield_target_before_remaining_rescue(restart):
    now = restart.clock.now()
    solver = restart.solver
    rescue = SchedulerTask(now - timedelta(minutes=1), {"room_1_2": ["阿米娅"]})
    rescue.emergency_takeover = rescue.emergency_staffing = True
    order = SchedulerTask(now, {"room_1_1": ["但书"]}, TaskTypes.RUN_ORDER, "room_1_1")
    solver.tasks = [rescue, order]
    solver.task = rescue
    assert solver._defer_arrangement_for_priority_task("room_1_2", rescue.plan)
    assert solver.find_next_task() is order
    deadline = rescue.emergency_priority_yield[1]

    for _ in range(2):
        saved = restart.load(solver.tasks)
        saved_order = next(t for t in saved["tasks"] if t.type == TaskTypes.RUN_ORDER)
        saved_rescue = next(
            t for t in saved["tasks"] if t.type == TaskTypes.NOT_SPECIFIC
        )
        assert saved_rescue.emergency_priority_yield[0] is saved_order
        queued = next(t for t in solver.tasks if t.type == TaskTypes.RUN_ORDER)
        remaining = next(t for t in solver.tasks if t.type == TaskTypes.NOT_SPECIFIC)
        assert queued is not saved_order
        solver.run()
        assert restart.observed[-1] is queued
        assert remaining.emergency_priority_yield[0] is queued
        assert remaining.emergency_priority_yield[1] == deadline

    solver.tasks.remove(queued)
    solver.run()
    assert restart.observed[-1] is remaining
    assert remaining.plan == rescue.plan and remaining.time == rescue.time
    assert remaining.retains_execution
    assert not hasattr(remaining, "emergency_priority_yield")


@pytest.mark.parametrize("state", ["ready", "removed", "replaced", "later", "failed"])
def test_restored_dorm_yield_tracks_only_the_original_dispatchable_order(
    restart, state
):
    now = restart.clock.now()
    rescue = SchedulerTask(
        now, {"dormitory_1": ["冰酿", "闪灵", "阿米娅", "Free", "Free"]}
    )
    rescue.emergency_takeover = rescue.emergency_staffing = True
    order = SchedulerTask(
        now + timedelta(seconds=30), task_type=TaskTypes.RUN_ORDER, meta_data="room_1_1"
    )
    tasks = [rescue, order]
    assert defer_dorm_before_priority_task(rescue, tasks, "dormitory_1", now)
    assert tasks[0] is order
    if state == "removed":
        tasks.remove(order)
    elif state == "replaced":
        tasks[0] = deepcopy(order)
        assert tasks[0] == order and tasks[0] is not order
    elif state == "later":
        order.time += timedelta(hours=1)
    elif state == "failed":
        order.execution_failure = {"reason": "订单画面待复查"}

    restart.load(tasks)
    solver = restart.solver
    remaining = next(t for t in solver.tasks if t.type == TaskTypes.NOT_SPECIFIC)
    expected = (
        next(t for t in solver.tasks if t.type == TaskTypes.RUN_ORDER)
        if state == "ready"
        else remaining
    )
    for _ in range(3):
        scheduling(solver.tasks, time_now=now)
        assert solver.find_next_task() is expected
        assert remaining.time == now and remaining.plan == rescue.plan
        assert remaining.retains_execution
    if state != "ready":
        assert not hasattr(remaining, "emergency_priority_yield")


@pytest.mark.parametrize("enabled", [True, False])
def test_restored_support_swap_obeys_current_mastery_setting(
    restart, monkeypatch, enabled
):
    now = restart.clock.now()
    solver = restart.solver
    rescue = SchedulerTask(now - timedelta(minutes=1), {"room_1_2": ["阿米娅"]})
    rescue.emergency_takeover = rescue.emergency_staffing = True
    swap = SchedulerTask(now, task_type=TaskTypes.SWAP_SUPPORT)
    solver.tasks = [rescue, swap]
    solver.task = rescue
    assert solver._defer_arrangement_for_priority_task("room_1_2", rescue.plan)
    assert rescue.emergency_priority_yield[0] is swap
    monkeypatch.setattr(config.conf, "enable_mastery", enabled)
    restart.load(solver.tasks)
    remaining = next(t for t in solver.tasks if getattr(t, "emergency_takeover", False))
    scheduling(solver.tasks, time_now=now)
    if enabled:
        assert solver.find_next_task() is remaining.emergency_priority_yield[0]
        assert solver.find_next_task().type == TaskTypes.SWAP_SUPPORT
    else:
        assert solver.find_next_task() is remaining
        assert not hasattr(remaining, "emergency_priority_yield")


def test_repeated_and_equal_sources_keep_their_own_responsibilities(restart):
    first = recovery.backup(restart.clock.now())
    other = deepcopy(first)
    first.execution_failure = {"reason": "换班待核验"}
    assert first == other
    start = restart.start
    start.mastery_backup_predecessors = (first, other)
    start.product_shift_predecessors = (other, first)
    restart.load([first, start, other, first])
    owner, current, independent, repeated = restart.solver.tasks
    assert owner is repeated and owner is not independent
    assert owner.execution_failure == first.execution_failure
    assert not getattr(independent, "execution_failure", None)
    assert current.mastery_backup_predecessors[0] is owner
    assert current.mastery_backup_predecessors[1] is independent
    assert current.product_shift_predecessors[0] is independent
    assert current.product_shift_predecessors[1] is owner


def test_restore_isolates_payloads_and_preserves_cycles():
    plan = {"central": ["阿米娅"]}
    sources = [SchedulerTask(task_plan=plan) for _ in range(300)]
    for i, task in enumerate(sources):
        task.group_shift_predecessors = (sources[i - 1],)
        task.product_shift_predecessors = (sources[0],)
        task.backup_shift_intent = task.plan

    tasks, waiting = restore_scheduler_tasks(sources, [], [], [], {}, retired=False)
    assert not waiting and len(tasks) == len(sources)
    for i, task in enumerate(tasks):
        assert task.group_shift_predecessors[0] is tasks[i - 1]
        assert task.product_shift_predecessors[0] is tasks[0]
        assert task.backup_shift_intent is task.plan
        assert not hasattr(task, "emergency_priority_yield")
    tasks[0].plan["central"].clear()
    assert plan["central"] == tasks[1].plan["central"] == ["阿米娅"]


@pytest.mark.parametrize("retired", [False, True])
def test_waiting_aliases_and_unqueued_predecessors(restart, retired):
    now = restart.clock.now()
    early = SchedulerTask(now, {"central": ["阿米娅"]}, TaskTypes.SHIFT_ON)
    early.group_shift_waiting = {"恢复组"}
    late = deepcopy(early)
    late.time += timedelta(seconds=2)
    detached = recovery.backup(now)
    start = restart.start
    start.group_shift_predecessors = (late, detached)
    start.product_shift_predecessors = (early, detached)
    start.mastery_backup_predecessors = (late,)
    saved = restart.load([start, late], [late, early], retired=retired)
    (current,) = restart.solver.tasks
    waiting = restart.solver.waiting_group_shifts
    original = saved["tasks"][0].group_shift_predecessors[1]
    if retired:
        assert not waiting and not current.mastery_backup_predecessors
    else:
        (owner,) = waiting
        assert owner is saved["waiting_group_shifts"][1]
        assert current.mastery_backup_predecessors[0] is owner
    for links in (current.group_shift_predecessors, current.product_shift_predecessors):
        assert len(links) == len(waiting) + 1
        assert links[-1] is original
        if waiting:
            assert links[0] is waiting[0]


@pytest.mark.parametrize("retired", [False, True])
def test_same_waiting_object_reconnects_once_across_restarts(restart, retired):
    now = restart.clock.now()
    order = SchedulerTask(now, task_type=TaskTypes.RUN_ORDER, meta_data="room_1_1")
    gate = SchedulerTask(now, {"central": ["阿米娅"]}, TaskTypes.SHIFT_ON)
    gate.group_shift_waiting = {"恢复组"}
    gate.emergency_priority_yield = (order, now + timedelta(minutes=1))
    other = deepcopy(gate)
    other.emergency_priority_yield = gate.emergency_priority_yield
    gate.group_shift_predecessors = (other,)
    other.group_shift_predecessors = (gate,)
    start = restart.start
    start.mastery_backup_predecessors = (gate, other)
    tasks, waiting = [start, order, gate], [gate, other, gate]
    for _ in range(2):
        saved = restart.load(tasks, waiting, retired=retired)
        tasks = restart.solver.tasks
        waiting = restart.solver.waiting_group_shifts
        current, queued = tasks
        if retired:
            assert not waiting and not current.mastery_backup_predecessors
            continue
        first, second, repeated = waiting
        assert first is repeated is saved["waiting_group_shifts"][0]
        assert first == second and first is not second
        assert first.group_shift_predecessors[0] is second
        assert second.group_shift_predecessors[0] is first
        assert current.mastery_backup_predecessors[0] is first
        assert current.mastery_backup_predecessors[1] is second
        assert first.emergency_priority_yield[0] is queued
        assert second.emergency_priority_yield[0] is queued


@pytest.mark.parametrize(
    ("names", "indices", "flags"),
    [(["甲", "乙"], {}, [True, False]), ([], {0: 1, 2: 0}, [True, False, False])],
)
def test_named_and_indexed_conditions_migrate_for_both_queues(names, indices, flags):
    active = SchedulerTask(task_type=TaskTypes.RE_ORDER)
    waiting = SchedulerTask(task_type=TaskTypes.SHIFT_ON)
    waiting.group_shift_waiting = {"恢复组"}
    active.backup_shift_conditions = waiting.backup_shift_conditions = flags
    waiting.group_shift_predecessors = (active,)
    tasks, suspended = restore_scheduler_tasks(
        [active], [waiting, waiting], names, ["乙", "甲"], indices, retired=False
    )
    assert tasks[0].backup_shift_conditions == [False, True]
    assert len(suspended) == 2 and suspended[0] is suspended[1] is waiting
    assert waiting.backup_shift_conditions == [False, True]
    assert waiting.group_shift_predecessors[0] is tasks[0]
    assert active.backup_shift_conditions == flags and flags[0]


def test_standalone_backup_migration_still_owns_nested_data(restart):
    start = restart.start
    previous = recovery.backup(restart.clock.now())
    start.mastery_backup_predecessors = (previous,)
    (migrated,) = migrate_backup_tasks([start], [], [], {})
    (owner,) = migrated.mastery_backup_predecessors
    assert owner is not previous
    owner.plan["central"].clear()
    assert previous.plan["central"] == ["阿米娅"]
