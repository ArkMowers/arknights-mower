"""救急主表完整下发与部分失败后的续排。"""

import pickle
from datetime import timedelta
from unittest.mock import MagicMock

import pytest

from arknights_mower.tests.emergency_group_return_tests import (
    group_return as recovery_fixture,  # noqa: F401
)
from arknights_mower.tests.emergency_group_return_tests import (
    legacy_solver as legacy_solver,
)
from arknights_mower.tests.mass_mood_recovery_tests import COVERS, NOW, PRIMARY
from arknights_mower.utils.operators import Operator
from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes


@pytest.fixture
def staffing(recovery_fixture, monkeypatch):  # noqa: F811
    episode, solver = recovery_fixture, recovery_fixture.solver
    data = solver.op_data
    original = {data.operators[name].room: [name] for name in PRIMARY}
    original.update(
        {
            "dormitory_1": ["塑心", "冰酿", "", "", ""],
            "dormitory_2": ["闪灵", "白面鸮", "", "", ""],
        }
    )
    solver.op_data = data.project_arrangements([original])
    for name in PRIMARY:
        op = solver.op_data.operators[name]
        op.mood = 8
        solver.op_data.plan[op.room][0].facility = "制造站"
    episode.state["phase"] = "staffing"
    episode.state["staffing_complete"] = False
    episode.state["rescue_plan"] = {
        data.operators[name].room: [COVERS[index]] for index, name in enumerate(PRIMARY)
    }
    return episode


def staffing_task(solver):
    return next(
        task for task in solver.tasks if getattr(task, "emergency_staffing", False)
    )


def test_all_workrooms_precede_dorm_tasks(staffing):
    solver = staffing.solver
    assert solver._emergency_schedule_staffing()
    task = staffing_task(solver)
    assert task.plan == staffing.state["rescue_plan"]
    assert all(not room.startswith("dorm") for room in task.plan)
    assert set(task.emergency_staffing_members) == set(PRIMARY)
    assert staffing.saves[0]["state"]["staffing_plan"] == task.plan
    solver.backup_plan_solver.assert_not_called()


def test_restart_only_requeues_outstanding_rooms(staffing):
    solver = staffing.solver
    assert solver._emergency_schedule_staffing()
    first = staffing_task(solver)
    room = next(iter(first.plan))
    solver.op_data = solver.op_data.project_arrangements([{room: first.plan[room]}])
    solver.emergency_state = pickle.loads(pickle.dumps(staffing.state))
    solver.tasks.clear()
    assert solver._emergency_schedule_staffing()
    assert room not in staffing_task(solver).plan
    assert len(staffing_task(solver).plan) == 3
    assert staffing_task(solver).emergency_takeover


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("entry", ["staffing", "tick"])
def test_completed_rescue_rechecks_workers_after_interrupted_handoff(
    staffing, restart, entry
):
    solver, state = staffing.solver, staffing.state
    assert solver._emergency_schedule_staffing()
    solver.op_data = solver.op_data.project_arrangements([staffing_task(solver).plan])
    solver.tasks.clear()
    assert solver._emergency_reconcile_staffing()
    returned = PRIMARY[:2]
    changed = {solver.op_data.operators[name].room: [name] for name in returned}
    solver.op_data = solver.op_data.project_arrangements([changed])
    for name in returned:
        solver.op_data.operators[name].mood = 0
    if restart:
        solver.emergency_state = pickle.loads(pickle.dumps(state))
        state = solver.emergency_state

    if entry == "tick":
        state["next_read"] = NOW
        solver.plan_metadata = MagicMock()
        solver._emergency_observe_recovery = MagicMock(return_value=True)
        solver._emergency_update_targets = MagicMock()
        solver._emergency_replan_releases = MagicMock()
        solver._emergency_tick()
    else:
        assert solver._emergency_schedule_staffing()

    task = staffing_task(solver)
    assert task.plan == {room: state["rescue_plan"][room] for room in changed}
    assert not state["staffing_complete"]
    assert state["phase"] == "staffing"
    assert not task.emergency_takeover
    for _ in range(3):
        solver._emergency_schedule_staffing()
        assert solver.tasks == [task]
    solver.op_data = solver.op_data.project_arrangements([task.plan])
    solver.tasks.remove(task)
    assert solver._emergency_reconcile_staffing()
    assert state["phase"] == "recovering"
    solver._emergency_sync_reservations()
    solver._open_emergency_beds()
    solver._emergency_plan_beds(state)
    resting = {
        name
        for queued in solver.tasks
        if getattr(queued, "emergency_dorm", False)
        for names in queued.plan.values()
        for name in names
    }
    assert set(returned) <= resting


def test_completed_rescue_rechecks_an_unobserved_workroom(staffing, monkeypatch):
    solver, state = staffing.solver, staffing.state
    solver.op_data = solver.op_data.project_arrangements([state["rescue_plan"]])
    state.update(phase="recovering", staffing_complete=True, takeover_complete=True)
    room = next(iter(state["rescue_plan"]))
    observed = solver.op_data.get_current_room
    monkeypatch.setattr(
        solver.op_data,
        "get_current_room",
        lambda name, *args: None if name == room else observed(name, *args),
    )

    solver._emergency_schedule_staffing()

    assert staffing_task(solver).plan == {room: state["rescue_plan"][room]}
    assert not state["staffing_complete"]


def test_finished_manual_workers_keep_working_after_mood_drops(staffing):
    solver = staffing.solver
    staffing.state["dorm_replan_pending"] = True
    assert solver._emergency_schedule_staffing()
    solver.op_data = solver.op_data.project_arrangements([staffing_task(solver).plan])
    solver.tasks.clear()
    assert solver._emergency_reconcile_staffing()
    for name in COVERS:
        solver.op_data.operators[name].mood = 0
    assert solver._emergency_schedule_staffing()
    assert not solver.tasks


@pytest.mark.parametrize("mood", [None, 0, 8])
def test_configured_worker_staffs_with_known_or_unknown_mood(staffing, mood):
    solver = staffing.solver
    op = solver.op_data.operators[COVERS[-1]]
    op.mood = mood if mood is not None else 24
    op.time_stamp = NOW if mood is not None else None
    solver.op_data.dorm_mood_estimates.clear()
    assert solver._emergency_schedule_staffing()
    assert staffing_task(solver).plan == staffing.state["rescue_plan"]


def test_near_strict_release_does_not_defer_work_roster(staffing):
    solver = staffing.solver
    task = SchedulerTask(
        time=NOW + timedelta(seconds=50),
        task_type=TaskTypes.RELEASE_DORM,
        task_plan={"dormitory_1": ["Current", "Current", "Free", "Current", "Current"]},
    )
    task.strict_mood_limit = True
    solver.tasks.append(task)
    assert solver._emergency_schedule_staffing()
    assert staffing_task(solver).plan == staffing.state["rescue_plan"]
    assert task in solver.tasks


def test_rescue_staffing_replaces_specialized_compensation_roster(staffing):
    solver = staffing.solver
    room = next(iter(staffing.state["rescue_plan"]))
    task = SchedulerTask(task_plan={room: [COVERS[0]]})
    task.emergency_original_roster = {room: [PRIMARY[0]]}
    solver.tasks.append(task)
    assert solver._emergency_schedule_staffing()
    assert staffing_task(solver).plan == staffing.state["rescue_plan"]
    assert task in solver.tasks


@pytest.mark.parametrize("training_mood_known", [False, True])
def test_fixed_rooms_join_rescue_dispatch_and_reconcile(
    staffing, monkeypatch, training_mood_known
):
    from arknights_mower.utils import config
    from arknights_mower.utils.operators import Operator

    monkeypatch.setattr(config.conf, "enable_mastery", False)
    solver = staffing.solver
    for name in ("泡普卡", "安赛尔"):
        solver.op_data.add(Operator(name, "", mood=24, time_stamp=NOW))
    if not training_mood_known:
        solver.op_data.operators["安赛尔"].time_stamp = None
    staffing.state["rescue_plan"].update(
        {"factory": ["泡普卡"], "train": ["安赛尔", ""]}
    )
    assert solver._emergency_schedule_staffing()
    task = staffing_task(solver)
    assert task.plan["factory"] == ["泡普卡"]
    assert task.plan["train"] == ["安赛尔", ""]
    assert "" not in solver.op_data.operators
    solver.op_data = solver.op_data.project_arrangements([task.plan])
    solver.tasks.clear()
    assert solver._emergency_reconcile_staffing()
    assert staffing.state["staffing_complete"]


@pytest.mark.parametrize("follows", [False, True])
def test_rescue_training_protection_skips_without_delaying_other_rooms(
    staffing, monkeypatch, follows
):
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from arknights_mower.utils import config
    from arknights_mower.utils.operators import Operator

    monkeypatch.setattr(config.conf, "enable_mastery", True)
    monkeypatch.setattr(config.conf, "assistant_follows_schedule", follows)
    solver, state = staffing.solver, staffing.state
    solver._train_mastery_active = MagicMock(return_value=True)
    solver._train_protected = MagicMock(return_value=False)
    solver.train_room_state = SimpleNamespace(
        state="training", locked=True, protected=False
    )
    solver.op_data.add(Operator("泡普卡", "", mood=24, time_stamp=NOW))
    state["rescue_plan"]["train"] = ["泡普卡", "安赛尔"]
    assert solver._emergency_schedule_staffing()
    task = staffing_task(solver)
    assert "train" not in task.plan
    expected = {
        room: names for room, names in state["rescue_plan"].items() if room != "train"
    }
    assert task.plan == expected
    assert task.emergency_takeover
    solver.op_data = solver.op_data.project_arrangements([task.plan])
    solver.tasks.clear()
    assert solver._emergency_reconcile_staffing()
    assert state["staffing_complete"] and state["takeover_complete"]
    for _ in range(3):
        solver._emergency_schedule_staffing()
        assert not solver.tasks


@pytest.mark.parametrize("enabled", [False, True])
def test_rescue_training_protection_does_not_pull_residents_into_workrooms(
    staffing, monkeypatch, enabled
):
    from arknights_mower.solvers.mastery_reader import RoomState
    from arknights_mower.utils import config

    monkeypatch.setattr(config.conf, "enable_mastery", enabled)
    solver, state = staffing.solver, staffing.state
    worker = solver.op_data.operators[COVERS[0]]
    worker._current_room, worker.current_index = "train", 0
    solver.train_room_state = RoomState("training")
    assert solver._emergency_schedule_staffing()
    task = staffing_task(solver)
    protected_room = next(
        room for room, row in state["rescue_plan"].items() if worker.name in row
    )
    assert protected_room not in task.plan
    assert len(task.plan) == len(state["rescue_plan"]) - 1
    solver.op_data = solver.op_data.project_arrangements([task.plan])
    solver.tasks.clear()
    assert solver._emergency_reconcile_staffing()
    assert solver.op_data.operators[worker.name].current_room == "train"
    assert state["staffing_complete"]


def test_rescue_rechecks_a_workroom_blocked_by_cached_training_occupants(
    staffing, monkeypatch
):
    from arknights_mower.solvers import mastery_reader
    from arknights_mower.utils import config

    solver, state = staffing.solver, staffing.state
    monkeypatch.setattr(config.conf, "enable_mastery", True)
    monkeypatch.setattr(config.conf, "assistant_follows_schedule", False)
    solver._train_mastery_active = MagicMock(return_value=False)
    solver.train_room_state = None
    worker = solver.op_data.operators[COVERS[0]]
    support = Operator("逻各斯", "", mood=24, time_stamp=NOW)
    solver.op_data.add(support)
    solver.op_data.update_detail(support.name, 24, "train", 0, True)
    solver.op_data.update_detail(worker.name, 24, "train", 1, True)
    solver.op_data.facility_levels["train"] = 3
    blocked_room = solver.op_data.operators[PRIMARY[0]].room
    assert solver._train_protected()

    solver._emergency_schedule_staffing()

    task = staffing_task(solver)
    assert set(task.plan) == state["rescue_plan"].keys() - {blocked_room}
    staffing.place(task.plan)
    solver.tasks.remove(task)
    assert solver._emergency_reconcile_staffing()
    assert state["training_recheck_pending"]

    solver.plan_metadata = MagicMock()
    solver._emergency_ready = MagicMock(return_value=False)
    solver._emergency_update_targets = MagicMock()
    solver._emergency_plan_beds = MagicMock()
    solver._emergency_collect = MagicMock()
    solver.enter_room = MagicMock()
    solver.get_agent_from_room = MagicMock()
    solver.back = MagicMock()
    solver.back_to_infrastructure = MagicMock()
    read = MagicMock(
        return_value=mastery_reader.RoomState(
            "empty",
            support_slot=support.name,
            train_slot=worker.name,
            slots_read=True,
            slots_reliable=True,
        )
    )
    monkeypatch.setattr(mastery_reader, "read_room_state", read)
    state["next_read"] = NOW
    solver._emergency_tick()

    read.assert_called_once_with(solver, observe_only=True)
    assert staffing_task(solver).plan == {blocked_room: [worker.name]}
    assert "training_recheck_pending" not in state


@pytest.mark.parametrize("matched", [True, False])
def test_rescue_training_recheck_requires_a_missing_or_different_occupant(
    staffing, matched
):
    from arknights_mower.solvers.mastery_reader import RoomState

    solver, state = staffing.solver, staffing.state
    staffing.place({room: list(row) for room, row in state["rescue_plan"].items()})
    names = ["逻各斯", "阿米娅"]
    for index, name in enumerate(names):
        solver.op_data.add(Operator(name, "", mood=24, time_stamp=NOW))
        if matched or index == 0:
            solver.op_data.update_detail(name, 24, "train", index, True)
    solver.train_room_state = RoomState("training")
    state["rescue_plan"]["train"] = names

    solver._emergency_schedule_staffing()

    assert not solver.tasks
    assert bool(state.get("training_recheck_pending")) == (not matched)


@pytest.mark.parametrize(
    "waiting", ["scheduled", "deferred", "legacy", "unmatched", "canceled"]
)
def test_rescue_retires_training_recheck_once_the_blocked_slots_match(
    staffing, monkeypatch, waiting
):
    from arknights_mower.solvers import mastery_reader

    solver, state = staffing.solver, staffing.state
    staffing.place({room: list(row) for room, row in state["rescue_plan"].items()})
    names = ["逻各斯", "阿米娅"]
    state["rescue_plan"]["train"] = names
    for name in names:
        solver.op_data.add(Operator(name, "", mood=24, time_stamp=NOW))
    solver.op_data.facility_levels["train"] = 3
    solver.train_room_state = mastery_reader.RoomState("training")
    solver._emergency_schedule_staffing()
    assert state["training_recheck_pending"]
    assert not solver.tasks

    solver.op_data.update_detail(names[0], 24, "train", 0, True)
    if waiting == "canceled":
        del state["rescue_plan"]["train"]
    elif waiting != "unmatched":
        solver.op_data.update_detail(names[1], 24, "train", 1, True)
    if waiting == "legacy":
        state["training_recheck_pending"] = True
    if waiting in ("deferred", "legacy"):
        state["pending_read_rooms"] = ["train"]
    solver.enter_room = MagicMock()
    solver.get_agent_from_room = MagicMock()
    solver.back = MagicMock()
    solver.back_to_infrastructure = MagicMock()
    solver._emergency_collect = MagicMock()
    read = MagicMock(return_value=solver.train_room_state)
    monkeypatch.setattr(mastery_reader, "read_room_state", read)

    for _ in range(2):
        assert solver._emergency_observe_recovery()

    if waiting == "unmatched":
        assert read.call_count == 2
        assert state["training_recheck_pending"]
    else:
        read.assert_not_called()
        assert all(call.args[0] != "train" for call in solver.enter_room.call_args_list)
        assert "training_recheck_pending" not in state
    assert "pending_read_rooms" not in state


@pytest.mark.parametrize("restored", [False, True])
def test_rescue_low_mood_replacement_retires_the_old_training_target(
    staffing, monkeypatch, restored
):
    from arknights_mower.solvers import mastery_reader

    solver, state = staffing.solver, staffing.state
    staffing.place({room: list(row) for room, row in state["rescue_plan"].items()})
    room = solver.op_data.operators[PRIMARY[0]].room
    worker, replacement = COVERS[0], "年"
    solver.op_data.update_detail(worker, 24, "train", 0, True)
    solver.op_data.add(Operator(replacement, "", mood=24, time_stamp=NOW))
    solver.op_data.facility_levels["train"] = 3
    solver.train_room_state = mastery_reader.RoomState("training")
    solver._emergency_schedule_staffing()
    assert state["training_recheck_pending"] == {(room, 0): worker}

    solver.op_data.update_detail(worker, 0, room, 0, True)
    state["worker_replacements"] = {room: [[replacement]]}
    solver._emergency_schedule_staffing()
    assert state["rescue_plan"][room] == [replacement]
    task = staffing_task(solver)
    assert task.plan == {room: [replacement]}
    staffing.place(task.plan)
    solver.tasks.remove(task)
    if restored:
        state = solver.emergency_state = pickle.loads(pickle.dumps(state))
        solver.train_room_state = None
    solver.enter_room = MagicMock()
    solver.get_agent_from_room = MagicMock()
    solver.back = MagicMock()
    solver.back_to_infrastructure = MagicMock()
    solver._emergency_collect = MagicMock()
    read = MagicMock(return_value=mastery_reader.RoomState("training"))
    monkeypatch.setattr(mastery_reader, "read_room_state", read)

    for _ in range(2):
        assert solver._emergency_observe_recovery()

    read.assert_not_called()
    assert "training_recheck_pending" not in state


@pytest.mark.parametrize("complete", [False, True])
def test_rescue_group_leaves_together_without_reserving_beds(staffing, complete):
    from arknights_mower.utils.operators import Operator

    solver, state = staffing.solver, staffing.state
    solver.op_data = solver.op_data.project_arrangements([state["rescue_plan"]])
    data = solver.op_data
    state["staffing_complete"] = True
    state["phase"] = "recovering"
    rooms = list(state["rescue_plan"])[:2]
    state["worker_groups"] = {room: ["救急绑组"] for room in rooms}
    state["worker_replacements"] = {
        rooms[0]: [["年", "杜林"] if complete else ["年"]],
        rooms[1]: [["年"]],
    }
    for name in ("年", "杜林"):
        data.add(Operator(name, "", mood=24, time_stamp=NOW))
    data.operators[COVERS[0]].mood = 0
    original = {room: list(row) for room, row in state["rescue_plan"].items()}
    beds = [(bed.position, bed.name) for bed in data.all_dorms()]

    assert solver._emergency_schedule_staffing()

    if complete:
        task = staffing_task(solver)
        assert task.plan == {rooms[0]: ["杜林"], rooms[1]: ["年"]}
        assert not any(room.startswith("dorm") for room in task.plan)
        assert set(state["standby_workers"]) == set(COVERS[:2])
        solver._emergency_sync_reservations()
        assert not set(COVERS[:2]) & data.emergency_reserved_agents
    else:
        assert not solver.tasks
        assert state["rescue_plan"] == original
    assert [(bed.position, bed.name) for bed in data.all_dorms()] == beds


def test_original_primary_leaving_rescue_joins_recovery(staffing):
    from arknights_mower.utils.operators import Operator

    solver, state = staffing.solver, staffing.state
    room = next(iter(state["rescue_plan"]))
    name = PRIMARY[0]
    state["rescue_plan"][room] = [name]
    state["targets"].pop(name, None)
    state["worker_replacements"] = {room: [["年"]]}
    state["staffing_complete"] = True
    state["phase"] = "recovering"
    solver.op_data = solver.op_data.project_arrangements([state["rescue_plan"]])
    solver.op_data.add(Operator("年", "", mood=24, time_stamp=NOW))
    solver.op_data.operators[name].mood = 0

    assert solver._emergency_schedule_staffing()

    assert name in state["targets"]
    assert name not in state.get("standby_workers", [])
    assert staffing_task(solver).plan == {room: ["年"]}


def test_configured_zero_mood_worker_does_not_trigger_replacement(staffing):
    solver, state = staffing.solver, staffing.state
    room = next(iter(state["rescue_plan"]))
    solver.op_data = solver.op_data.project_arrangements([state["rescue_plan"]])
    solver.op_data.operators[COVERS[0]].mood = 0
    solver.op_data.config.workaholic.append(COVERS[0])
    state["worker_replacements"] = {room: [[COVERS[1]]]}
    state["staffing_complete"] = True
    assert solver._emergency_schedule_staffing()
    assert not solver.tasks


@pytest.mark.parametrize("configured_low", [False, True])
def test_group_member_without_replacement_keeps_working_at_zero(
    staffing, configured_low
):
    from arknights_mower.utils.operators import Operator

    solver, state = staffing.solver, staffing.state
    solver.op_data = solver.op_data.project_arrangements([state["rescue_plan"]])
    data = solver.op_data
    rooms = list(state["rescue_plan"])[:2]
    state["worker_groups"] = {room: ["同组"] for room in rooms}
    state["worker_replacements"] = {rooms[0]: [[]], rooms[1]: [["年"]]}
    state["staffing_complete"] = True
    data.operators[COVERS[0]].mood = 0
    data.operators[COVERS[1]].mood = 0 if configured_low else 24
    data.add(Operator("年", "", mood=24, time_stamp=NOW))

    assert solver._emergency_schedule_staffing()

    assert state["rescue_plan"][rooms[0]] == [COVERS[0]]
    assert COVERS[0] not in state.get("standby_workers", [])
    if configured_low:
        assert staffing_task(solver).plan == {rooms[1]: ["年"]}
    else:
        assert not solver.tasks


def test_staffing_completion_syncs_reservations_before_first_dorm_plan(staffing):
    from unittest.mock import MagicMock

    solver, state = staffing.solver, staffing.state
    state["dorm_replan_pending"] = True
    assert solver._emergency_schedule_staffing()
    solver.op_data = solver.op_data.project_arrangements([staffing_task(solver).plan])
    solver.tasks.clear()
    solver._emergency_sync_reservations()
    assert set(PRIMARY) <= solver.op_data.emergency_reserved_agents
    state["next_read"] = NOW + timedelta(hours=1)
    solver.plan_metadata = MagicMock()
    solver._emergency_update_targets = MagicMock()
    solver._emergency_ready = MagicMock(return_value=False)
    solver._open_emergency_beds = MagicMock()
    solver._emergency_replan_releases = MagicMock()

    def plan_beds(current_state):
        assert not set(PRIMARY) & solver.op_data.emergency_reserved_agents

    solver._emergency_plan_beds = MagicMock(side_effect=plan_beds)
    solver._emergency_tick()
    solver._emergency_plan_beds.assert_called_once_with(state)


@pytest.mark.parametrize("offset,replace", [(-0.01, True), (0, False), (0.01, False)])
def test_rescue_worker_rotates_only_below_personal_rescue_line(
    staffing, offset, replace
):
    from arknights_mower.utils.operators import Operator

    solver, state = staffing.solver, staffing.state
    solver.op_data = solver.op_data.project_arrangements([state["rescue_plan"]])
    data = solver.op_data
    state["staffing_complete"] = True
    state["phase"] = "recovering"
    room = next(iter(state["rescue_plan"]))
    state["worker_replacements"] = {room: [["杜林"]]}
    data.add(Operator("杜林", "", mood=24, time_stamp=NOW))
    op = data.operators[COVERS[0]]
    op.lower_limit, op.upper_limit = 4, 20
    op.mood = data.rescue_mood_threshold(op) + offset
    assert op.mood < data.resting_mood_threshold(op)
    assert solver._emergency_replace_low_workers() is replace


@pytest.mark.parametrize("normal_member", [False, True])
def test_departed_rescue_workers_can_fill_beds_only_when_in_normal_roster(
    staffing, normal_member
):
    from arknights_mower.utils.dorm_candidates import (
        dorm_candidates,
        dorm_task_reservations,
    )
    from arknights_mower.utils.operators import Operator

    solver, state = staffing.solver, staffing.state
    name = COVERS[0] if normal_member else "杜林"
    if not normal_member:
        solver.op_data.add(Operator(name, "", mood=0, time_stamp=NOW))
    op = solver.op_data.operators[name]
    op._current_room, op.current_index, op.mood = "", -1, 0
    state["standby_workers"] = [name]
    solver._emergency_sync_reservations()
    reserved, _ = dorm_task_reservations(solver.op_data, [])
    candidates = dorm_candidates(solver.op_data, reserved)
    assert (name in candidates.recovering) is normal_member
    # 专项任务预约仍保护正常表中出现的离岗干员。
    task = SchedulerTask(task_plan={"central": [name]})
    reserved, _ = dorm_task_reservations(solver.op_data, [task])
    assert name not in dorm_candidates(solver.op_data, reserved).recovering
