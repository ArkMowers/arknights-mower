"""救急接管直接执行完整驻员，不消费普通调度的暂缓条件。"""

import copy
import pickle
from datetime import timedelta
from unittest.mock import MagicMock, call

import pytest

from arknights_mower.tests.emergency_group_return_tests import (
    group_return as recovery_fixture,  # noqa: F401
)
from arknights_mower.tests.emergency_group_staffing_tests import staffing as staffing
from arknights_mower.tests.mass_mood_recovery_tests import COVERS, NOW, PRIMARY
from arknights_mower.tests.mass_mood_recovery_tests import (
    solver as legacy_solver,  # noqa: F401
)
from arknights_mower.utils.operators import Operator
from arknights_mower.utils.plan import Room
from arknights_mower.utils.scheduler_task import (
    SchedulerTask,
    TaskTypes,
    find_next_task,
    scheduling,
)


def takeover(solver):
    return next(
        task for task in solver.tasks if getattr(task, "emergency_takeover", False)
    )


@pytest.mark.parametrize(
    "blocker", ["unknown", "training", "reserved", "compensation", "release"]
)
def test_takeover_dispatches_full_roster_despite_other_responsibilities(
    staffing, blocker
):
    solver, state = staffing.solver, staffing.state
    worker = solver.op_data.operators[COVERS[0]]
    if blocker == "unknown":
        worker.time_stamp = None
        solver.op_data.dorm_mood_estimates.clear()
    elif blocker == "training":
        worker._current_room, worker.current_index = "train", 0
    elif blocker == "reserved":
        solver.tasks.append(
            SchedulerTask(
                task_plan={"factory": [worker.name]}, task_type=TaskTypes.WORKSHOP
            )
        )
    elif blocker == "compensation":
        task = SchedulerTask(task_plan={worker.room or "room_1_1": [PRIMARY[0]]})
        task.emergency_original_roster = copy.deepcopy(task.plan)
        solver.tasks.append(task)
    else:
        solver.tasks.append(
            SchedulerTask(
                time=NOW + timedelta(seconds=10),
                task_plan={
                    "dormitory_1": ["Current", "Current", "Free", "Current", "Current"]
                },
                task_type=TaskTypes.RELEASE_DORM,
                strict_mood_limit=True,
            )
        )
    assert solver._emergency_schedule_staffing()
    task = takeover(solver)
    assert task.plan == state["rescue_plan"]
    assert staffing.saves[-1]["state"]["staffing_plan"] == task.plan


def test_takeover_precedes_observation_and_recovery_exit(staffing):
    solver = staffing.solver
    solver._emergency_observe_recovery = MagicMock(return_value=False)
    solver._emergency_ready = MagicMock(return_value=True)
    solver._emergency_restore = MagicMock(return_value=True)
    solver._emergency_tick()
    assert takeover(solver).plan == staffing.state["rescue_plan"]
    solver._emergency_observe_recovery.assert_not_called()
    solver._emergency_restore.assert_not_called()


@pytest.mark.parametrize(
    "kind",
    [
        TaskTypes.RUN_ORDER,
        TaskTypes.SWAP_SUPPORT,
        TaskTypes.FIAMMETTA,
        TaskTypes.RELEASE_DORM,
    ],
)
def test_due_takeover_precedes_ordinary_task_priority(staffing, kind):
    solver = staffing.solver
    urgent = SchedulerTask(
        time=NOW - timedelta(minutes=1),
        task_type=kind,
        task_plan={"dormitory_1": ["Free"]},
    )
    urgent.strict_mood_limit = kind == TaskTypes.RELEASE_DORM
    solver.tasks.append(urgent)
    assert solver._emergency_schedule_staffing()
    task = takeover(solver)
    task.time = NOW
    scheduling(solver.tasks, time_now=NOW, op_data=solver.op_data)
    assert solver.tasks[0] is task
    assert urgent in solver.tasks


def test_takeover_rebases_queued_run_order_restoration(staffing):
    solver, state = staffing.solver, staffing.state
    room = next(iter(state["rescue_plan"]))
    restore = SchedulerTask(
        task_type=TaskTypes.RUN_ORDER, task_plan={room: [PRIMARY[0]]}
    )
    restore.run_order_original_roster = copy.deepcopy(restore.plan)
    restore.run_order_restore_pending = True
    solver.tasks.append(restore)
    assert solver._emergency_schedule_staffing()
    task = takeover(solver)
    assert task.plan[room] == state["rescue_plan"][room]
    assert restore.run_order_original_roster == {room: [PRIMARY[0]]}
    staffing.place(task.plan)
    solver.tasks.remove(task)
    assert solver._emergency_reconcile_staffing()
    restore.prepare_run_order_restoration()
    assert restore.plan == {room: state["rescue_plan"][room]}


def test_takeover_dispatches_while_initial_charging_is_queued(staffing):
    solver, state = staffing.solver, staffing.state
    fia = SchedulerTask(time=NOW, task_type=TaskTypes.FIAMMETTA, initial_fia=True)
    solver.tasks.append(fia)
    assert solver._emergency_schedule_staffing()
    task = takeover(solver)
    solver.task = task
    solver.find = MagicMock(return_value=True)
    solver.skip = MagicMock()
    solver._product_switching_enabled = MagicMock(return_value=True)
    solver._emergency_tick = MagicMock()
    solver.agent_arrange.side_effect = lambda plan, get_time=False: staffing.place(
        plan, get_time=get_time
    )
    solver.refresh_connecting = True
    expected = copy.deepcopy(task.plan)
    solver.infra_main()
    solver.agent_arrange.assert_called_once()
    assert staffing.plans == [expected]
    assert task not in solver.tasks
    assert fia in solver.tasks
    assert all(
        solver.op_data.get_current_room(room, True) == row
        for room, row in state["rescue_plan"].items()
    )


def test_unsaved_takeover_is_not_dispatched(staffing):
    solver = staffing.solver
    solver._emergency_save.side_effect = RuntimeError("save failed")
    with pytest.raises(RuntimeError, match="save failed"):
        solver._emergency_schedule_staffing()
    assert not any(getattr(task, "emergency_takeover", False) for task in solver.tasks)


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("retained_release", [False, True])
def test_bed_reallocation_reconciles_old_release_summary(
    staffing, restart, retained_release
):
    solver, state = staffing.solver, staffing.state
    staffing.place(copy.deepcopy(state["rescue_plan"]))
    solver.op_data.operators[PRIMARY[-1]].time_stamp = None
    solver.op_data.dorm_mood_estimates.clear()
    state.update(
        phase="recovering",
        staffing_complete=True,
        takeover_complete=True,
        dorm_replan_pending=True,
        next_read=NOW,
        release_plan={
            "dormitory_1": ["Current", "Current", PRIMARY[0], "Current", "Current"]
        },
        release_members=[],
    )
    original = copy.deepcopy(state["release_plan"])
    if retained_release:
        task = SchedulerTask(NOW - timedelta(hours=3), task_plan=original)
        task.emergency_staffing = task.emergency_recovery_release = True
        solver.tasks.append(task)
        solver._retain_failed_task(task, "宿舍安排尚未确认", task.plan)
    if restart:
        solver.emergency_state, solver.tasks = pickle.loads(
            pickle.dumps((state, solver.tasks))
        )
        state = solver.emergency_state
    solver.plan_metadata = MagicMock()
    solver._emergency_observe_recovery = MagicMock(return_value=True)
    solver._emergency_update_targets = MagicMock()
    solver._emergency_replan_releases = MagicMock()

    solver._emergency_tick()

    if retained_release:
        for _ in range(3):
            solver._emergency_tick()
        pending = [
            task
            for task in solver.tasks
            if getattr(task, "emergency_recovery_release", False)
        ]
        assert len(pending) == 1
        assert pending[0].plan == original
        assert pending[0].time == NOW - timedelta(hours=3)
        assert pending[0].retains_execution
        assert state["release_plan"] == original
    else:
        assert "release_plan" not in state
        resting = {
            name
            for task in solver.tasks
            if getattr(task, "emergency_dorm", False)
            for row in task.plan.values()
            for name in row
        }
        assert set(PRIMARY[:-1]) <= resting


@pytest.mark.parametrize("fresh_observation", [False, True])
@pytest.mark.parametrize("training", [False, True])
def test_failed_takeover_observes_due_rooms_without_recreating_task(
    staffing, fresh_observation, training
):
    solver, state = staffing.solver, staffing.state
    if training:
        solver.op_data.plan["train"] = [Room("褐果", "", []), Room("桃金娘", "", [])]
        for name in ("褐果", "桃金娘"):
            solver.op_data.add(Operator(name, ""))
        state["rescue_plan"]["train"] = ["褐果", "桃金娘"]
    solver._emergency_schedule_staffing()
    task = takeover(solver)
    original = copy.deepcopy(task.plan)
    original_time = task.time
    solver._retain_failed_task(task, "读房失败", task.plan)
    paused_release = SchedulerTask(
        time=NOW - timedelta(seconds=10),
        task_type=TaskTypes.RELEASE_DORM,
        task_plan={"dormitory_1": ["Current", "Current", "Free", "Current", "Current"]},
        strict_mood_limit=True,
    )
    solver.tasks.append(paused_release)
    assert not solver._emergency_operation_fits(90)
    solver._retain_failed_task(paused_release, "读房失败", paused_release.plan)
    state["next_read"] = NOW - timedelta(minutes=1)
    state["observed_at"] = NOW
    solver.last_execution = {}
    solver.plan_metadata = MagicMock()
    solver._emergency_collect = MagicMock()
    solver._emergency_replan_releases = MagicMock()
    solver._emergency_update_targets = MagicMock()
    solver._open_emergency_beds = MagicMock()
    solver.enter_room = MagicMock()
    solver.back = MagicMock()
    solver.back_to_infrastructure = MagicMock()

    def read(room, *args, **kwargs):
        names = solver.op_data.get_current_room(room, True)
        for name in names:
            if name and fresh_observation:
                solver.op_data.operators[name].time_stamp = NOW + timedelta(seconds=1)
        return [{"agent": name} for name in names]

    solver.get_agent_from_room = MagicMock(side_effect=read)
    solver._emergency_tick()
    solver.get_agent_from_room.assert_not_called()
    assert task.execution_failure
    # 正常读房提供新观测；失败本身不再请求强制读房并重开自己的派发。
    solver._emergency_read_rooms(original)
    solver._resume_failed_tasks()
    assert {call.args[0] for call in solver.get_agent_from_room.call_args_list} == set(
        original
    )
    solver._emergency_replan_releases.assert_called()
    assert any(queued is task for queued in solver.tasks)
    assert task.plan == original
    assert task.time == original_time
    assert bool(getattr(task, "execution_failure", None)) != fresh_observation
    assert (find_next_task(solver.tasks) is task) == fresh_observation
    solver._retain_failed_task(task, "读房失败", task.plan)
    for _ in range(3):
        solver._emergency_tick()
        assert find_next_task(solver.tasks) is None
    assert solver.get_agent_from_room.call_count == len(original)
    assert solver.tasks == [task, paused_release]
    assert task.time == original_time


@pytest.mark.parametrize("restart", [False, True])
def test_later_rotation_retains_release_priority_after_partial_restart(
    staffing, restart
):
    solver, state = staffing.solver, staffing.state
    solver._emergency_schedule_staffing()
    initial = takeover(solver)
    solver.op_data = solver.op_data.project_arrangements([initial.plan])
    solver.tasks.clear()
    assert solver._emergency_reconcile_staffing()
    room = next(iter(state["rescue_plan"]))
    worker = state["rescue_plan"][room][0]
    solver.op_data.operators[worker].mood = 0
    solver.op_data.add(Operator("夜刀", "", mood=24, time_stamp=NOW))
    state["worker_replacements"] = {room: [["夜刀"]]}
    solver._emergency_schedule_staffing()
    if restart:
        solver.emergency_state = pickle.loads(pickle.dumps(state))
        solver.tasks.clear()
        solver._emergency_schedule_staffing()
    rotation = next(task for task in solver.tasks if task.emergency_staffing)
    assert rotation.plan == {room: ["夜刀"]}
    assert not rotation.emergency_takeover
    release = SchedulerTask(
        time=NOW - timedelta(seconds=10),
        task_type=TaskTypes.RELEASE_DORM,
        task_plan={"dormitory_1": ["Current", "Current", "Free", "Current", "Current"]},
        strict_mood_limit=True,
    )
    solver.tasks.append(release)
    scheduling(solver.tasks, time_now=NOW, op_data=solver.op_data)
    assert find_next_task(solver.tasks) is release


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("follow", [False, True])
@pytest.mark.parametrize(
    "room_status", ["training", "waiting_collect", "unreadable", "empty"]
)
def test_live_training_protection_skips_entire_room_during_takeover(
    monkeypatch, enabled, follow, room_status
):
    from arknights_mower.solvers import mastery_reader
    from arknights_mower.solvers.base_schedule import BaseSchedulerSolver
    from arknights_mower.tests import base_scheduler_tests
    from arknights_mower.utils import config

    monkeypatch.setattr(config.conf, "enable_mastery", enabled)
    monkeypatch.setattr(config.conf, "assistant_follows_schedule", follow)
    monkeypatch.setattr(BaseSchedulerSolver, "__init__", lambda _: None)
    plan = {"train": ["褐果", "桃金娘"]}
    solver = base_scheduler_tests.TestTrainGateReadThenJudge._make_solver(plan)
    solver.task = SchedulerTask(task_plan=plan)
    solver.task.emergency_staffing = solver.task.emergency_takeover = True
    solver.emergency_state = {"phase": "staffing", "staffing_plan": copy.deepcopy(plan)}
    solver._can_refresh_idle_dorm_search = lambda: False
    solver.op_data.get_current_room = MagicMock(return_value=["夜莺", "号角"])
    solver.choose_train = MagicMock()
    solver.record_selection_success = MagicMock()
    solver.get_agent_from_room = MagicMock(
        return_value=[{"agent": "褐果"}, {"agent": "桃金娘"}]
    )
    room_state = (
        None if room_status == "unreadable" else mastery_reader.RoomState(room_status)
    )
    read = MagicMock(return_value=room_state)
    monkeypatch.setattr(mastery_reader, "read_room_state", read)
    reconcile = MagicMock(return_value=False)
    monkeypatch.setattr(mastery_reader, "reconcile_short", reconcile)
    solver.agent_arrange_room({}, "train", plan)
    read.assert_called_once_with(solver, enter=False)
    if room_status == "empty":
        solver.choose_train.assert_called_once_with(
            ["褐果", "桃金娘"], fast_mode=True, choose_error=0
        )
        assert solver.task.training_skipped_slots == set()
    else:
        solver.choose_train.assert_not_called()
        reconcile.assert_not_called()
        assert solver.task.training_skipped_slots == {0, 1}
        assert solver.emergency_state["staffing_plan"] == {
            "train": ["Current", "Current"]
        }
        assert solver._emergency_reconcile_staffing()
        assert solver.emergency_state["staffing_complete"]
        assert solver.emergency_state["takeover_complete"]
    assert not plan


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize(
    "room_status",
    ["training", "waiting_collect", "unreadable", "unreliable_slots", "empty"],
)
def test_live_source_training_check_keeps_residents_and_dispatches_other_work(
    staffing, monkeypatch, room_status, enabled
):
    from arknights_mower.solvers import mastery_reader
    from arknights_mower.solvers.base_schedule import BaseSchedulerSolver
    from arknights_mower.utils import config

    monkeypatch.setattr(config.conf, "enable_mastery", enabled)
    solver, state = staffing.solver, staffing.state
    worker = solver.op_data.operators[COVERS[0]]
    worker._current_room, worker.current_index = "train", 0
    original_roster = {
        room: solver.op_data.get_current_room(room, True)
        for room in state["rescue_plan"]
    }
    restore = SchedulerTask(
        task_type=TaskTypes.RUN_ORDER, task_plan=copy.deepcopy(original_roster)
    )
    restore.run_order_original_roster = copy.deepcopy(original_roster)
    restore.emergency_original_roster = copy.deepcopy(original_roster)
    restore.run_order_restore_pending = True
    solver.tasks.append(restore)
    solver._emergency_schedule_staffing()
    assert restore.plan == original_roster
    task = takeover(solver)
    original_time = task.time
    original = copy.deepcopy(task.plan)
    solver.task = task
    solver.back_to_infrastructure = MagicMock()
    solver._track_idle_dorm_shift = MagicMock()
    solver._finish_idle_dorm_shift = MagicMock()
    read = MagicMock(
        return_value=None
        if room_status == "unreadable"
        else mastery_reader.RoomState("empty", slots_read=True, slots_reliable=False)
        if room_status == "unreliable_slots"
        else mastery_reader.RoomState(room_status)
    )
    monkeypatch.setattr(mastery_reader, "read_room_state", read)

    def arrange(new_plan, room, plan, **kwargs):
        staffing.place({room: plan[room]})
        del plan[room]
        return new_plan

    solver.agent_arrange_room = MagicMock(side_effect=arrange)
    BaseSchedulerSolver.agent_arrange(solver, task.plan)
    read.assert_called_once_with(solver)
    protected_room = next(room for room, row in original.items() if worker.name in row)
    expected = set(original) - ({protected_room} if room_status != "empty" else set())
    assert {
        call.args[1] for call in solver.agent_arrange_room.call_args_list
    } == expected
    assert not task.plan
    assert task.time == original_time
    solver.tasks.remove(task)
    assert solver._emergency_reconcile_staffing()
    assert state["staffing_complete"]
    assert (solver.op_data.operators[worker.name].current_room == "train") == (
        room_status != "empty"
    )
    expected_roster = {
        room: original[room] if room in expected else original_roster[room]
        for room in original
    }
    assert restore.plan == expected_roster
    assert restore.run_order_original_roster == expected_roster
    assert restore.emergency_original_roster == expected_roster
    assert solver._emergency_compensation_available(restore.plan)
    solver.tasks.remove(restore)
    for _ in range(3):
        solver._emergency_schedule_staffing()
        assert not solver.tasks

    if room_status != "empty":
        solver.plan_metadata = MagicMock()
        solver._emergency_ready = MagicMock(return_value=False)
        solver._emergency_update_targets = MagicMock()
        solver._emergency_plan_beds = MagicMock()
        solver._emergency_replan_releases = MagicMock()
        solver._emergency_collect = MagicMock()
        solver.enter_room = MagicMock()
        solver.get_agent_from_room = MagicMock()
        reconcile = MagicMock()
        monkeypatch.setattr(mastery_reader, "reconcile_short", reconcile)

        # 仍受保护的实读只消费本轮机会，不重复尝试或下发被挡住的换班。
        read.reset_mock()
        state["next_read"] = NOW
        solver._emergency_tick()
        read.assert_called_once_with(solver, observe_only=True)
        assert not solver.tasks
        assert state["next_read"] > NOW
        for _ in range(5):
            solver._emergency_tick()
        read.assert_called_once()
        assert not solver.tasks

        # 下一轮收到空闲实读后，只补做先前受保护的工作岗位。
        read.reset_mock()
        read.return_value = mastery_reader.RoomState("empty")
        state["next_read"] = NOW
        solver._emergency_tick()
        read.assert_called_once_with(solver, observe_only=True)
        train_entries = [
            entry
            for entry in solver.enter_room.call_args_list
            if entry.args[0] == "train"
        ]
        assert train_entries == [call("train", max_attempts=1)] * 2
        reconcile.assert_not_called()
        resumed = next(task for task in solver.tasks if task.emergency_staffing)
        assert resumed.plan == {protected_room: original[protected_room]}
        assert not state["staffing_complete"]


@pytest.mark.parametrize("restored", [False, True])
def test_rescue_takes_over_unsubmitted_exhaust_handoff_and_fills_beds(
    staffing, restored
):
    solver, state = staffing.solver, staffing.state
    request = SchedulerTask(
        NOW - timedelta(hours=8), task_type=TaskTypes.EXHAUST_OFF, meta_data=PRIMARY[2]
    )
    request.coordination_request_names = [PRIMARY[2]]
    solver.op_data.operators[PRIMARY[2]].exhaust_require = True
    support = SchedulerTask(
        request.time,
        task_plan={
            "dormitory_1": ["Current", "Current", PRIMARY[0], "Current", "Current"]
        },
        task_type=TaskTypes.SELF_CORRECTION,
    )
    support.exhaust_support = support.coordination_commit_pending = True
    support.group_shift_expected = {("dormitory_1", 2): PRIMARY[0]}
    support.coordination_request_names = [PRIMARY[2]]
    solver.tasks = [request, support]
    solver._retain_failed_task(
        request, "等待替班交接完成", support.plan, dependency=True
    )
    solver._retain_failed_task(
        support, "进房心情未达到本轮回班要求", support.plan, dependency=True
    )
    if restored:
        state["phase"] = "recovering"
        state["staffing_complete"] = state["takeover_complete"] = True
        stale = SchedulerTask(
            task_type=TaskTypes.FILL_DORM,
            task_plan={"dormitory_1": ["Current", "Current", "", "", ""]},
        )
        stale.emergency_dorm = True
        solver.tasks.append(stale)
        state["dorm_replan_plan"] = copy.deepcopy(stale.plan)
        solver.emergency_state, solver.tasks = pickle.loads(
            pickle.dumps((state, solver.tasks))
        )
        state = solver.emergency_state
    for _ in range(2):
        solver._emergency_tick()
    task = takeover(solver)
    assert task.plan == state["rescue_plan"]
    assert len(solver.tasks) == 1
    assert [t.time for t in state["deferred_exhaust_requests"]] == [request.time]
    assert "dorm_replan_plan" not in state
    staffing.place(task.plan)
    solver.tasks.remove(task)
    assert solver._emergency_reconcile_staffing()
    solver._emergency_sync_reservations()
    solver._open_emergency_beds()
    solver._emergency_plan_beds(state)
    filled = solver.op_data.project_arrangements([solver.tasks[0].plan])
    assert all(filled.operators[name].is_resting() for name in PRIMARY)


def test_rescue_reallocation_keeps_occupied_beds_until_workers_can_leave(staffing):
    solver, state = staffing.solver, staffing.state
    data = solver.op_data
    resident = COVERS[0]
    solver.op_data = data.project_arrangements(
        [{"dormitory_1": ["塑心", "冰酿", resident, "", ""]}]
    )
    state["dorm_replan_pending"] = True
    solver._emergency_plan_beds(state)
    projected = solver.op_data.project_arrangements(
        [task.plan for task in solver.tasks]
    )
    assert projected.get_current_operator("dormitory_1", 2).name == resident


@pytest.mark.parametrize("restored", [False, True])
@pytest.mark.parametrize("support_request", [None, PRIMARY[2], PRIMARY[3], PRIMARY[1]])
def test_rescue_adopts_exhaustion_reservations_only_after_support_finishes(
    staffing, restored, support_request
):
    solver, state = staffing.solver, staffing.state
    request = SchedulerTask(
        NOW - timedelta(hours=8), task_type=TaskTypes.EXHAUST_OFF, meta_data=PRIMARY[2]
    )
    request.coordination_request_names = [PRIMARY[2]]
    request.urgent_recovery_request_names = [PRIMARY[2]]
    request.urgent_recovery_support_names = [PRIMARY[0]]
    request.urgent_recovery_reserved_names = [COVERS[2]]
    request.urgent_recovery_reserved_slots = [("dormitory_1", 2)]
    solver.tasks = [request]
    solver._retain_failed_task(request, "没有同时满足替班和床位的方案", [])
    if support_request is not None:
        support = SchedulerTask(
            request.time,
            task_plan={solver.op_data.operators[PRIMARY[0]].room: [PRIMARY[0]]},
            task_type=TaskTypes.SELF_CORRECTION,
        )
        support.exhaust_support = support.mood_physical_started = True
        support.coordination_request_names = [support_request]
        solver.tasks.append(support)
        solver._retain_failed_task(support, "等待房间实读", list(support.plan))
    dependent = support_request in PRIMARY[2:]
    if dependent:
        solver.task = request
        solver.skip = MagicMock()
        solver.overtake_room()
        assert request.execution_failure["reason"] == "等待已排定的替班交接"
        solver.task = None
    if restored:
        solver.emergency_state, solver.tasks = pickle.loads(
            pickle.dumps((state, solver.tasks))
        )
        state = solver.emergency_state
        request = solver.tasks[0]
    for _ in range(2):
        solver._emergency_tick()
    task = takeover(solver)
    if dependent:
        assert request in solver.tasks
        assert not state.get("deferred_exhaust_requests")
        assert task.plan != state["rescue_plan"]
        assert request.urgent_recovery_reserved_names == [COVERS[2]]
        assert request.urgent_recovery_reserved_slots == [("dormitory_1", 2)]
        support = next(
            task for task in solver.tasks if getattr(task, "exhaust_support", False)
        )
        solver.tasks.remove(support)
        solver._emergency_tick()
        assert request not in solver.tasks
        assert state["deferred_exhaust_requests"] == [request]
        assert request.time == NOW - timedelta(hours=8)
        return
    if support_request is not None:
        assert state["deferred_exhaust_requests"] == [request]
        return
    assert request not in solver.tasks
    assert state["deferred_exhaust_requests"] == [request]
    assert request.time == NOW - timedelta(hours=8)
    assert task.plan == state["rescue_plan"]
    staffing.place(task.plan)
    solver.tasks.remove(task)
    assert solver._emergency_reconcile_staffing()
    solver._emergency_sync_reservations()
    solver._open_emergency_beds()
    solver._emergency_plan_beds(state)
    projected = solver.op_data.project_arrangements(
        [task.plan for task in solver.tasks]
    )
    assert all(projected.operators[name].is_resting() for name in PRIMARY)


def test_started_handoff_keeps_its_slots_and_rescue_finishes_after_release(staffing):
    from arknights_mower.solvers.base_schedule import BaseSchedulerSolver

    solver, state = staffing.solver, staffing.state
    room = solver.op_data.operators[PRIMARY[0]].room
    support = SchedulerTask(
        NOW - timedelta(hours=2),
        task_plan={room: [PRIMARY[0]]},
        task_type=TaskTypes.SELF_CORRECTION,
    )
    support.exhaust_support = support.coordination_commit_pending = True
    support.coordination_request_names = [PRIMARY[2]]
    support.mood_physical_started = True
    solver.tasks.append(support)
    solver._retain_failed_task(support, "进房失败", [room])
    solver._emergency_tick()
    partial = takeover(solver)
    assert room not in partial.plan
    staffing.place(partial.plan)
    solver.tasks.remove(partial)
    for _ in range(2):
        assert not solver._emergency_reconcile_staffing()
        solver._emergency_schedule_staffing()
        assert not state["takeover_complete"]
        assert solver.tasks == [support]
    # 岗位观测变化后通过原换人入口完成剩余交接。
    solver.task = support
    solver.back_to_infrastructure = MagicMock()
    solver._finish_idle_dorm_shift = MagicMock()

    def arrange(new_plan, room, plan, **kwargs):
        staffing.place({room: plan.pop(room)})
        return new_plan

    solver.agent_arrange_room = MagicMock(side_effect=arrange)
    support.mood_physical_started = False
    with pytest.raises(RuntimeError, match="救急期间暂停普通工作站换班"):
        BaseSchedulerSolver.agent_arrange(solver, support.plan)
    solver.agent_arrange_room.assert_not_called()
    support.mood_physical_started = True
    solver._resume_failed_tasks()
    assert not getattr(support, "execution_failure", None)
    solver.agent_arrange = BaseSchedulerSolver.agent_arrange.__get__(solver)
    solver.backup_plan_solver = BaseSchedulerSolver.backup_plan_solver.__get__(solver)
    solver.find = MagicMock(return_value=True)
    solver.skip = MagicMock()
    solver._emergency_tick = MagicMock()
    solver.refresh_connecting = True
    solver.infra_main()
    solver.agent_arrange_room.assert_called_once()
    assert not support.plan
    assert support not in solver.tasks
    solver._emergency_schedule_staffing()
    remainder = takeover(solver)
    assert remainder.plan == {
        solver.op_data.operators[name].room: [cover]
        for name, cover in zip(PRIMARY[:2], COVERS[:2])
    }
    staffing.place(remainder.plan)
    solver.tasks.remove(remainder)
    assert solver._emergency_reconcile_staffing()
    assert state["takeover_complete"]


@pytest.mark.parametrize("mood,still_due", [(0, True), (24, False)])
def test_confirmed_normal_handoff_rechecks_original_exhaust_request(
    staffing, mood, still_due
):
    solver, state = staffing.solver, staffing.state
    name = PRIMARY[0]
    request = SchedulerTask(
        NOW - timedelta(hours=8), task_type=TaskTypes.EXHAUST_OFF, meta_data=name
    )
    request.coordination_request_names = [name]
    request.urgent_recovery_request_names = [name]
    request.urgent_recovery_support_names = [PRIMARY[2]]
    request.urgent_recovery_reserved_names = [COVERS[0]]
    request.urgent_recovery_reserved_slots = [("dormitory_1", 2)]
    solver._retain_failed_task(request, "等待已排定的替班交接", [], dependency=True)
    state["deferred_exhaust_requests"] = [request]
    solver.emergency_state = pickle.loads(pickle.dumps(state))
    request = solver.emergency_state["deferred_exhaust_requests"][0]
    op = solver.op_data.operators[name]
    op.exhaust_require = True
    op.mood, op.time_stamp = mood, NOW
    solver._emergency_read_rooms = MagicMock(side_effect=[False, True])
    solver._emergency_defer_read = MagicMock()
    solver._emergency_ready = MagicMock(return_value=True)
    solver._emergency_handoff_feasible = MagicMock(return_value=True)
    solver.agent_get_mood = MagicMock(return_value={})
    solver.plan_metadata = MagicMock()
    assert not solver._emergency_finish_handoff()
    assert request not in solver.tasks
    assert request.urgent_recovery_reserved_names == [COVERS[0]]
    assert solver._emergency_finish_handoff()
    assert solver.emergency_state is None
    assert (request in solver.tasks) is still_due
    if still_due:
        assert not getattr(request, "execution_failure", None)
        assert request.time == NOW - timedelta(hours=8)
        assert not getattr(request, "urgent_recovery_reserved_names", ())
        assert not getattr(request, "urgent_recovery_reserved_slots", ())
        assert not getattr(request, "urgent_recovery_support_names", ())
