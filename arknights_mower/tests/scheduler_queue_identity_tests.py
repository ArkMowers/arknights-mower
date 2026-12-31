"""干员预约按完整姓名查找，队列只撤销选中的任务对象。"""

import pickle
from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest

from arknights_mower.solvers import base_schedule as base
from arknights_mower.solvers.base_scheduler import rest_planning
from arknights_mower.utils import config
from arknights_mower.utils.backup_group_tasks import filter_held_returns
from arknights_mower.utils.operators import Operator, Operators
from arknights_mower.utils.plan import Plan, PlanConfig, Room
from arknights_mower.utils.scheduler_task import (
    SchedulerTask,
    TaskScope,
    TaskTypes,
    add_release_dorm,
    find_next_task,
    remove_queued_task,
)

pytestmark = pytest.mark.usefixtures("offline_maintenance")


@pytest.fixture
def solver(monkeypatch):
    monkeypatch.setattr(config, "conf", config.Conf())
    monkeypatch.setattr(config, "save_conf", Mock())
    monkeypatch.setattr(Operators, "current_room_changed_callback", None)
    config.conf.enable_mastery = False
    instance = object.__new__(base.BaseSchedulerSolver)
    instance.tasks = []
    instance.task = None
    instance.global_plan = {
        "default_plan": Plan(
            {
                "central": [Room("红", "", ["阿米娅"])],
                "contact": [Room("红豆", "", ["银灰"])],
                "dormitory_1": [
                    Room(name, "", [])
                    for name in ("杜林", "闪灵", "爱丽丝", "Free", "Free")
                ],
            },
            PlanConfig("", "", "", free_room=True),
        ),
        "backup_plans": [],
    }
    assert instance.initialize_operators() is None
    data = instance.op_data
    data.exhaust_agent = {"红", "红豆"}
    for op in data.operators.values():
        op.current_room, op.current_index = op.room, op.index
        op.time_stamp = datetime.now()
        op.mood = 24
    for name in data.exhaust_agent:
        data.operators[name].mood = 1
        data.operators[name].rest_in_full = True
    data.first_init = False
    return instance


def test_planning_reads_only_the_unreserved_operator(solver, monkeypatch):
    due = datetime.now() + timedelta(hours=2)
    failed = SchedulerTask(due, {}, TaskTypes.EXHAUST_OFF, "红豆")
    solver.tasks = [failed]
    solver._retain_failed_task(failed, "等待读数", ["contact"])
    monkeypatch.setattr(rest_planning, "enter_staffing_room", Mock())
    solver.back = Mock()
    solver.get_agent_from_room = Mock(
        return_value=[{"agent": "红", "time": due + timedelta(minutes=10)}]
    )

    for _ in range(3):
        solver.run_order_solver()

    solver.get_agent_from_room.assert_called_once_with("central", [0])
    retained, planned = solver.tasks
    assert retained is failed and retained.time == due
    assert planned.meta_data == "红" and planned.time == due
    assert solver.find_next_task() is planned
    solver._resume_failed_tasks()
    assert solver.find_next_task() is planned
    solver._reconcile_room_observation("contact", [{"agent": "红豆"}])
    solver._resume_failed_tasks()
    assert solver.find_next_task() is retained
    assert retained.time == due and retained.execution_retained


@pytest.mark.parametrize("members", [["红豆", "红"], ["红", "红豆"]])
def test_group_planning_appends_operator_only_once(solver, monkeypatch, members):
    data = solver.op_data
    data.groups["轮休"] = members
    for name in members:
        data.operators[name].group = "轮休"
    due = datetime.now() + timedelta(hours=2)
    pending = SchedulerTask(due, {}, TaskTypes.EXHAUST_OFF, "红豆")
    solver.tasks = [pending]
    monkeypatch.setattr(rest_planning, "enter_staffing_room", Mock())
    solver.back = Mock()
    solver.get_agent_from_room = Mock(
        return_value=[{"agent": "红", "time": due + timedelta(minutes=5)}]
    )

    for _ in range(3):
        solver.run_order_solver()

    solver.get_agent_from_room.assert_called_once_with("central", [0])
    assert len(solver.tasks) == 1 and solver.tasks[0] is pending
    assert pending.meta_data == "红豆,红"
    assert pending.time == due - timedelta(minutes=5)


@pytest.mark.parametrize("state", ["failed", "retained", "replaced_during_read"])
def test_retained_group_cannot_block_independent_exhaust(solver, monkeypatch, state):
    data = solver.op_data
    data.groups["轮休"] = ["红", "红豆"]
    for name in data.groups["轮休"]:
        data.operators[name].group = "轮休"
    now = datetime.now()
    data.operators["能天使"] = Operator(
        "能天使",
        "meeting",
        0,
        operator_type="high",
        current_room="meeting",
        current_index=0,
        rest_in_full=True,
        exhaust_require=True,
        mood=1,
        time_stamp=now,
    )
    data.exhaust_agent = ["红", "红豆", "能天使"]
    due = now - timedelta(minutes=1)
    retained = SchedulerTask(due, {}, TaskTypes.EXHAUST_OFF, "红豆")
    solver.tasks = [retained]
    if state == "retained":
        retained.execution_retained = True
    else:
        solver._retain_failed_task(retained, "等待交接", ["contact"])
    if state == "replaced_during_read":
        previous = SchedulerTask(due, {}, TaskTypes.EXHAUST_OFF, "红豆")
        solver.tasks = [previous]
    monkeypatch.setattr(rest_planning, "enter_staffing_room", Mock())
    solver.back = Mock()
    readings = {
        "central": [{"agent": "红", "time": now + timedelta(minutes=5)}],
        "meeting": [{"agent": "能天使", "time": now + timedelta(minutes=45)}],
    }

    def read_room(room, indices):
        if state == "replaced_during_read" and room == "central":
            solver.tasks[:] = [retained]
        return readings[room]

    solver.get_agent_from_room = Mock(side_effect=read_room)
    for _ in range(3):
        solver.run_order_solver()

    rooms = [call.args[0] for call in solver.get_agent_from_room.call_args_list]
    if state == "replaced_during_read":
        assert rooms == ["central", "meeting"]
        assert previous.meta_data == "红豆" and previous.time == due
    else:
        assert rooms == ["meeting"]
    first, independent = solver.tasks
    assert first is retained and retained.time == due and retained.meta_data == "红豆"
    assert retained.retains_execution
    assert independent.meta_data == "能天使"
    assert independent.time == now + timedelta(minutes=35)
    assert solver.find_next_task() is (retained if state == "retained" else independent)


@pytest.mark.parametrize("seconds", [0, 1.499, 1.5])
def test_room_change_preserves_failed_task_after_reload(solver, seconds):
    due = datetime.now() + timedelta(hours=2)
    failed = SchedulerTask(due, {}, TaskTypes.EXHAUST_OFF, "红豆")
    refresh = SchedulerTask(
        due + timedelta(seconds=seconds), {}, TaskTypes.EXHAUST_OFF, "红"
    )
    solver.tasks = [failed, refresh]
    solver._retain_failed_task(failed, "等待读数", ["contact"])
    restored = pickle.loads(pickle.dumps(solver.tasks))
    assert restored == solver.tasks
    solver.tasks = restored
    retained, selected = restored
    assert retained is not failed
    assert (retained == selected) is (seconds < 1.5)
    trigger = Operator("槐琥", "room_1_2", refresh_drained=True)
    solver.op_data.operators[trigger.name] = trigger

    for room in ("room_1_2", ""):
        trigger.current_room = room
        assert len(solver.tasks) == 2
        assert solver.tasks[0] is retained
        assert (
            retained.time == due and retained.execution_failure["reason"] == "等待读数"
        )
        assert solver.tasks[1].type == TaskTypes.NOT_SPECIFIC
        assert solver.find_next_task() is solver.tasks[1]


def test_departure_cancels_only_own_release_in_merged_task(solver):
    room = "dormitory_1"
    other = SchedulerTask(
        datetime.now(),
        {room: ["Current"] * 3 + ["Free", "Current"]},
        TaskTypes.RELEASE_DORM,
        "红豆",
    )
    batch = SchedulerTask(
        datetime.now(),
        {room: ["Free", "Current", "Current", "Current", "Free"]},
        TaskTypes.RELEASE_DORM,
        "杜林,红",
    )
    batch.release_targets = {"杜林": (room, 0), "红": (room, 4)}
    solver.tasks = [other, batch]
    solver.task = SchedulerTask(task_plan={})

    solver._reconcile_room_observation("central", [{"agent": ""}])

    assert other.release_dorm_targets() == {"红豆": (room, 3)}
    assert batch.release_dorm_targets() == {"杜林": (room, 0)}
    assert batch.meta_data == "杜林"
    assert solver.tasks[0] is other and solver.tasks[1] is batch


def test_release_admission_checks_whole_names_in_pending_tasks(solver):
    now = datetime.now()
    data = solver.op_data
    for index, name in enumerate(("空爆", "空"), 3):
        data.add(Operator(name, ""))
        op = data.operators[name]
        op.current_room, op.current_index = "dormitory_1", index
        op.time_stamp, op.mood = now, 10
        bed = next(b for b in data.dorm if b.position[1] == index)
        bed.name, bed.time = name, now + timedelta(hours=index)
        add_release_dorm(solver.tasks, data, name, now=now)
    add_release_dorm(solver.tasks, data, "空", now=now)
    first, second = solver.tasks
    assert first.release_dorm_targets() == {"空爆": ("dormitory_1", 3)}
    assert second.release_dorm_targets() == {"空": ("dormitory_1", 4)}


def test_held_return_cannot_remove_an_equal_retained_task(solver):
    data = solver.op_data
    data.operators["红"].group = "轮休"
    data.groups["轮休"] = ["红"]
    data.backup_plans = [
        Plan(
            {},
            PlanConfig("", "", ""),
            group_tasks=[{"group": "轮休", "action": "off", "mode": "while_active"}],
        )
    ]
    data.plan_condition = [True]
    now = datetime.now()
    retained = SchedulerTask(now, {}, TaskTypes.SHIFT_ON)
    retained.execution_retained = True
    derived = SchedulerTask(now, {"central": ["红"]}, TaskTypes.SHIFT_ON)
    queue = [retained, derived, derived]

    filter_held_returns(data, queue)

    assert len(queue) == 1 and queue[0] is retained


@pytest.mark.parametrize("path", ["refresh", "old_read", "old_wait"])
@pytest.mark.parametrize("repeated", [False, True])
def test_order_refresh_keeps_other_rooms_retained_task(solver, path, repeated):
    room = "room_1_1"
    solver.op_data.run_order_rooms = {room: []}
    kind = TaskTypes.REFRESH_TIME if path == "old_read" else TaskTypes.RUN_ORDER
    due = datetime.now() + timedelta(hours=1)
    retained = SchedulerTask(due, {}, kind, "room_2_1")
    retained.execution_retained = True
    selected = SchedulerTask(due, {}, kind, room)
    solver.tasks = [retained, selected]
    if repeated:
        solver.tasks.append(selected)

    if path == "refresh":
        solver.refresh_run_order_time(room)
    else:
        if path == "old_read":
            selected.run_order_window_observation = True
        else:
            selected.run_order_window_wait = True
        solver._discard_legacy_run_order_waits()

    first, refresh = solver.tasks
    assert first is retained and first.time == due
    assert refresh is not selected and refresh.type == TaskTypes.REFRESH_TIME
    assert refresh.meta_data == room


def test_operator_query_preserves_scope_order_and_legacy_metadata():
    now = datetime.now()
    longer = SchedulerTask(now, {}, TaskTypes.EXHAUST_OFF, "红豆")
    failed = SchedulerTask(now, {}, TaskTypes.EXHAUST_OFF, "银灰,红")
    failed.execution_failure = {"reason": "等待读数"}
    retained = SchedulerTask(now, {}, TaskTypes.EXHAUST_OFF, "红,银灰")
    retained.execution_retained = True
    later = SchedulerTask(now, {}, TaskTypes.EXHAUST_OFF, "红")
    tasks = [longer, failed, retained, later]

    def query(scope):
        return find_next_task(
            tasks, task_type=TaskTypes.EXHAUST_OFF, scope=scope, operator_name="红"
        )

    assert query(TaskScope.PENDING) is failed
    assert query(TaskScope.DISPATCH) is retained
    assert query(TaskScope.REPLAN) is later
    assert find_next_task(tasks, meta_data="红") is longer
    assert find_next_task(tasks, meta_data="红,银灰") is retained
    assert find_next_task(tasks, meta_data="") is longer
    legacy = SchedulerTask(now, {}, TaskTypes.EXHAUST_OFF, ["银灰", "红"])
    assert find_next_task([legacy], meta_data="红") is legacy
    assert find_next_task([legacy], operator_name="红") is legacy


@pytest.mark.parametrize(
    ("comparison", "milliseconds", "matches"),
    [
        ("=", 1499, True),
        ("=", 1500, False),
        ("<", 0, False),
        (">", 0, False),
        ("<", -1, True),
        (">", 1, True),
    ],
)
def test_operator_query_respects_time_and_type(comparison, milliseconds, matches):
    now = datetime.now()
    wrong_type = SchedulerTask(now, {}, TaskTypes.RELEASE_DORM, "红")
    target = SchedulerTask(
        now + timedelta(milliseconds=milliseconds), {}, TaskTypes.EXHAUST_OFF, "红豆,红"
    )
    found = find_next_task(
        [wrong_type, target], now, TaskTypes.EXHAUST_OFF, comparison, operator_name="红"
    )
    assert found is (target if matches else None)


def test_remove_repeated_references_keeps_equal_owner_and_queue_identity():
    now = datetime.now()
    first = SchedulerTask(now, {}, TaskTypes.EXHAUST_OFF, "红豆")
    selected = SchedulerTask(now, {}, TaskTypes.EXHAUST_OFF, "红")
    queue = [first, selected, first, selected]
    alias = queue
    remove_queued_task(queue, selected)
    assert alias is queue and len(alias) == 2 and all(task is first for task in alias)
    with pytest.raises(ValueError):
        remove_queued_task(queue, selected)
    assert len(queue) == 2 and all(task is first for task in queue)


def test_empty_name_cannot_reserve_an_empty_slot():
    task = SchedulerTask(task_type=TaskTypes.EXHAUST_OFF, meta_data="")
    assert find_next_task([task], operator_name="") is None
    assert find_next_task([task], meta_data="") is task
