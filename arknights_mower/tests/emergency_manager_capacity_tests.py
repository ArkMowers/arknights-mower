"""救急按余量先补每房一名群回，再补每房一名单回。"""

from datetime import timedelta

import pytest

from arknights_mower.tests.mass_mood_recovery_tests import COVERS, NOW, PRIMARY
from arknights_mower.tests.mass_mood_recovery_tests import solver as solver
from arknights_mower.utils.operators import Dormitory, Operator
from arknights_mower.utils.plan import Room
from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes

RECOVERY_NAMES = [*PRIMARY, *COVERS, "阿米娅", "幽灵鲨"]


def setup_episode(solver, count, *, fiammetta=False):
    data = solver.op_data
    data.global_plan["default_plan"].plan["dormitory_2"] = [
        Room("杜林", "", []),
        Room("安赛尔", "", []),
        *[Room("Free", "", []) for _ in range(3)],
    ]
    data.swap_plan([])
    assert data.init_and_validate() is None
    for op in data.operators.values():
        op.mood, op.time_stamp, op.depletion_rate = 24, NOW, 0
        op._current_room, op.current_index = op.room, op.index
    if fiammetta:
        data.operators["冰酿"]._current_room, data.operators["冰酿"].current_index = (
            "",
            -1,
        )
        data.plan["dormitory_1"][0].agent = "菲亚梅塔"
        data.operators["菲亚梅塔"] = Operator(
            "菲亚梅塔",
            "dormitory_1",
            index=0,
            current_room="dormitory_1",
            current_index=0,
            mood=12,
            time_stamp=NOW,
            operator_type="high",
        )
    for name in RECOVERY_NAMES[:count]:
        if name not in data.operators:
            data.operators[name] = Operator(name, "room_3_1", time_stamp=NOW)
        op = data.operators[name]
        op._current_room, op.current_index = "", -1
        op.mood = 8
    state = {
        "phase": "recovering",
        "targets": {name: 16 for name in RECOVERY_NAMES[:count]},
        "ready_members": [],
        "dorm_layout": {
            room: [slot.agent for slot in row]
            for room, row in data.plan.items()
            if room.startswith("dorm")
        },
    }
    solver.emergency_state = state
    return data, state


@pytest.mark.parametrize("saved_plan", [False, True])
def test_rescue_returns_manager_from_another_slot_without_losing_resident(
    solver, saved_plan
):
    room = "dormitory_1"
    data, state = setup_episode(solver, 0)
    sleeper = COVERS[0]
    solver.op_data = data = data.project_arrangements(
        [{room: ["闪灵", sleeper, "Current", "Current", "Current"]}]
    )
    data.plan[room][0].agent = "Free"
    if saved_plan:
        state["dorm_replan_pending"] = True
        state["dorm_replan_plan"] = {room: ["Current", "闪灵", *["Current"] * 3]}

    solver._emergency_plan_beds(state)

    task = solver.tasks.pop()
    assert task.emergency_dorm
    assert task.plan[room] == [sleeper, "闪灵", *["Current"] * 3]
    solver.op_data = data.project_arrangements([task.plan])
    solver._emergency_plan_beds(state)
    assert not solver.tasks
    assert not state.get("dorm_replan_pending")
    assert "dorm_replan_plan" not in state


@pytest.mark.parametrize("explicit_swap", [False, True])
@pytest.mark.parametrize("reserved_index", [0, 1])
def test_saved_manager_return_waits_for_reserved_slot(
    solver, explicit_swap, reserved_index
):
    room = "dormitory_1"
    data, state = setup_episode(solver, 0)
    sleeper = COVERS[0]
    solver.op_data = data = data.project_arrangements(
        [{room: ["闪灵", sleeper, "Current", "Current", "Current"]}]
    )
    data.plan[room][0].agent = "Free"
    state["dorm_replan_pending"] = True
    state["dorm_replan_plan"] = {room: ["Current", "闪灵", *["Current"] * 3]}
    if explicit_swap:
        state["dorm_replan_plan"][room][0] = sleeper
    reservation = SchedulerTask(
        task_type=TaskTypes.RE_ORDER,
        task_plan={room: ["Current"] * reserved_index + ["Free"]},
    )
    solver.tasks.append(reservation)

    solver._emergency_plan_beds(state)
    solver._emergency_plan_beds(state)

    assert len(solver.tasks) == 1 and solver.tasks[0] is reservation
    assert "dorm_replan_plan" not in state
    assert data.get_current_room(room, True)[:2] == ["闪灵", sleeper]
    solver.tasks.remove(reservation)
    solver._emergency_plan_beds(state)
    assert solver.tasks[0].plan[room] == [sleeper, "闪灵", *["Current"] * 3]


def test_saved_explicit_manager_swap_uses_current_capacity(solver, monkeypatch):
    room = "dormitory_1"
    data, state = setup_episode(solver, 0)
    sleeper = COVERS[0]
    solver.op_data = data = data.project_arrangements(
        [{room: ["闪灵", sleeper, "Current", "Current", "Current"]}]
    )
    data.plan[room][0].agent = "Free"
    state["dorm_replan_pending"] = True
    state["dorm_replan_plan"] = {room: [sleeper, "闪灵", *["Current"] * 3]}
    with monkeypatch.context() as context:
        context.setattr(data, "dorm_capacity_allows", lambda *args, **kwargs: False)
        solver._emergency_plan_beds(state)
        assert not solver.tasks
        assert "dorm_replan_plan" not in state

    solver._emergency_plan_beds(state)
    assert solver.tasks[0].plan[room][:2] == [sleeper, "闪灵"]


@pytest.mark.parametrize("clear_last_bed", [False, True])
def test_rescue_bed_replan_settles_optional_padding_before_fiammetta(
    solver, clear_last_bed
):
    room = "dormitory_1"
    data, state = setup_episode(solver, 0, fiammetta=True)
    data.plan[room][0].agent = "冰酿"
    data.plan[room][3].agent = "菲亚梅塔"
    state["dorm_layout"][room] = [slot.agent for slot in data.plan[room]]
    resident, last = COVERS[:2]
    actual = ["冰酿", "闪灵", resident, "菲亚梅塔", last]
    solver.op_data = data.project_arrangements([{room: actual}])
    state["dorm_replan_pending"] = True
    state["dorm_replan_plan"] = {
        room: ["Current", "Current", "", "菲亚梅塔", "" if clear_last_bed else last]
    }
    order = SchedulerTask(
        task_type=TaskTypes.RUN_ORDER, task_plan={"room_1_1": ["但书"]}
    )
    solver.tasks.append(order)
    original_time = order.time

    solver._emergency_plan_beds(state)

    if clear_last_bed:
        task = solver.tasks.pop()
        assert task.emergency_dorm
        assert task.plan[room] == [*actual[:2], "Free", "菲亚梅塔", ""]
        assert state["dorm_replan_pending"]
        solver.op_data = solver.op_data.project_arrangements(
            [{room: [*actual[:4], ""]}]
        )
    else:
        assert not state["dorm_replan_pending"]
    solver._emergency_plan_beds(state)
    assert solver.tasks == [order]
    assert order.time == original_time
    assert not state["dorm_replan_pending"]
    assert "dorm_replan_plan" not in state


def test_saved_manager_swap_leaves_reserved_former_bed_alone(solver):
    room = "dormitory_1"
    data, state = setup_episode(solver, 0)
    sleeper, current_resident = COVERS[:2]
    solver.op_data = data = data.project_arrangements(
        [{room: ["闪灵", sleeper, "Current", "Current", "Current"]}]
    )
    data.plan[room][0].agent = "Free"
    state["dorm_replan_pending"] = True
    state["dorm_replan_plan"] = {room: [sleeper, "闪灵", *["Current"] * 3]}
    solver.op_data = data = data.project_arrangements(
        [{room: [current_resident, "闪灵", "Current", "Current", "Current"]}]
    )
    reservation = SchedulerTask(
        task_type=TaskTypes.RE_ORDER, task_plan={room: ["Free"]}
    )
    solver.tasks.append(reservation)

    solver._emergency_plan_beds(state)
    solver._emergency_plan_beds(state)

    assert solver.tasks == [reservation], [task.plan for task in solver.tasks]
    assert "dorm_replan_plan" not in state
    assert data.get_current_room(room, True)[:2] == [current_resident, "闪灵"]


def test_saved_manager_swap_uses_new_target_bed_resident(solver):
    room, other_room = "dormitory_1", "dormitory_2"
    data, state = setup_episode(solver, 0)
    original_resident, current_resident = COVERS[:2]
    solver.op_data = data = data.project_arrangements(
        [{room: ["闪灵", original_resident, "Current", "Current", "Current"]}]
    )
    data.plan[room][0].agent = "Free"
    state["dorm_replan_pending"] = True
    state["dorm_replan_plan"] = {room: ["Current", "闪灵", *["Current"] * 3]}
    solver._emergency_plan_beds(state)
    assert solver.tasks.pop().plan[room][:2] == [original_resident, "闪灵"]
    assert state["dorm_replan_plan"][room][:2] == ["Current", "闪灵"]
    solver.op_data = data = data.project_arrangements(
        [
            {
                room: ["Current", current_resident, *["Current"] * 3],
                other_room: ["Current", "Current", original_resident],
            }
        ]
    )

    solver._emergency_plan_beds(state)

    task = solver.tasks.pop()
    assert task.plan == {room: [current_resident, "闪灵", *["Current"] * 3]}
    solver.op_data = data.project_arrangements([task.plan])
    assert solver.op_data.get_current_room(other_room, True)[2] == original_resident
    solver._emergency_plan_beds(state)
    assert not solver.tasks
    assert "dorm_replan_plan" not in state


def test_saved_reallocation_keeps_independently_selected_resident(solver):
    room = "dormitory_1"
    data, state = setup_episode(solver, 1)
    candidate, sleeper = PRIMARY[0], COVERS[0]
    solver.op_data = data = data.project_arrangements(
        [{room: ["闪灵", sleeper, *["Current"] * 3]}]
    )
    data.plan[room][0].agent = "Free"
    data.dorm.insert(0, Dormitory((room, 0), "闪灵"))
    state["dorm_replan_pending"] = True

    solver._emergency_plan_beds(state)
    first = solver.tasks.pop()
    assert first.plan[room][:2] == [candidate, "闪灵"]

    solver._emergency_plan_beds(state)

    assert solver.tasks[0].plan == first.plan


def test_saved_manager_swap_preserves_restored_fixed_bed(solver):
    room = "dormitory_1"
    data, state = setup_episode(solver, 0)
    sleeper = COVERS[0]
    solver.op_data = data = data.project_arrangements(
        [{room: ["闪灵", sleeper, *["Current"] * 3]}]
    )
    data.plan[room][0].agent = "Free"
    state["dorm_replan_pending"] = True
    state["dorm_replan_plan"] = {room: [sleeper, "闪灵", *["Current"] * 3]}
    solver.op_data = data = data.project_arrangements(
        [{room: ["冰酿", "闪灵", *["Current"] * 3]}]
    )
    data.plan[room][0].agent = "冰酿"

    solver._emergency_plan_beds(state)

    assert not solver.tasks
    assert "dorm_replan_plan" not in state
    assert data.get_current_room(room, True)[:2] == ["冰酿", "闪灵"]


def test_conflicting_saved_plan_preserves_reallocation_for_other_rooms(solver):
    reserved_room, other_room = "dormitory_1", "dormitory_2"
    data, state = setup_episode(solver, 1)
    resting = PRIMARY[0]
    solver.op_data = data = data.project_arrangements(
        [{other_room: ["Current", "Current", "", "", resting]}]
    )
    state["dorm_replan_pending"] = True
    state["dorm_replan_plan"] = {
        reserved_room: ["Current", "Current", COVERS[0], "Current", "Current"],
        other_room: ["Current", "Current", resting, "", ""],
    }
    reservation = SchedulerTask(
        task_type=TaskTypes.RE_ORDER,
        task_plan={reserved_room: ["Current", "Current", *["Free"] * 3]},
    )
    solver.tasks.append(reservation)

    solver._emergency_plan_beds(state)

    assert solver.tasks[0] is reservation
    task = solver.tasks[1]
    assert reserved_room not in task.plan
    assert task.plan[other_room][2] == resting
    assert state["dorm_replan_pending"]


@pytest.mark.parametrize("planned_source", [False, True])
def test_reserved_source_cancels_linked_move_but_keeps_unrelated_bed(
    solver, planned_source
):
    source, target = "dormitory_1", "dormitory_2"
    data, state = setup_episode(solver, 0)
    resident, independent = COVERS[:2]
    solver.op_data = data.project_arrangements(
        [{source: ["Current", "Current", resident, "", ""]}]
    )
    state["dorm_replan_pending"] = True
    state["dorm_replan_plan"] = {
        target: ["Current", "Current", independent, resident, "Current"],
    }
    if planned_source:
        state["dorm_replan_plan"][source] = [
            "Current",
            "Current",
            "",
            "Current",
            "Current",
        ]
    reservation = SchedulerTask(
        task_type=TaskTypes.RE_ORDER, task_plan={source: ["Current", "Current", "Free"]}
    )
    solver.tasks.append(reservation)

    solver._emergency_plan_beds(state)

    assert solver.tasks[0] is reservation
    result = solver.op_data.project_arrangements([solver.tasks[1].plan])
    assert result.get_current_room(source, True)[2] == resident
    assert result.get_current_room(target, True)[2:4] == [independent, ""]


def test_cancelled_manager_swap_replans_the_residents_other_bed(solver):
    room = "dormitory_1"
    data, state = setup_episode(solver, 0)
    sleeper, other = COVERS[:2]
    solver.op_data = data = data.project_arrangements(
        [{room: ["闪灵", sleeper, other, "", ""]}]
    )
    data.plan[room][0].agent = "Free"
    state["dorm_replan_pending"] = True
    state["dorm_replan_plan"] = {
        room: ["Current", "闪灵", sleeper, "Current", "Current"]
    }

    attempts = []
    for _ in range(2):
        solver._emergency_plan_beds(state)
        task = solver.tasks.pop()
        attempts.append(task.plan)
        actual = data.get_current_room(room, True)
        row = [
            actual[i] if name == "Current" else name
            for i, name in enumerate(task.plan[room])
        ]
        names = [name for name in row if name not in ("", "Free")]
        assert len(names) == len(set(names))
        assert row[1] == "闪灵"
    assert attempts[0] == attempts[1]
    solver.op_data = data.project_arrangements([task.plan])
    solver._emergency_plan_beds(state)
    assert not solver.tasks


def test_first_reallocation_keeps_reserved_resident_in_place_after_compaction(solver):
    room = "dormitory_1"
    data, state = setup_episode(solver, 0)
    solver.op_data = data.project_arrangements(
        [{room: ["冰酿", "闪灵", *COVERS[:2], ""]}]
    )
    state["dorm_replan_pending"] = True
    reservation = SchedulerTask(
        task_type=TaskTypes.RE_ORDER, task_plan={room: ["Current"] * 3 + ["Free"]}
    )
    solver.tasks.append(reservation)

    solver._emergency_plan_beds(state)

    assert solver.tasks == [reservation]
    solver.tasks.clear()
    solver._emergency_plan_beds(state)
    task = solver.tasks.pop()
    assert task.plan[room][2:4] == ["", ""]


def test_high_need_opens_every_slot_and_produces_full_capacity_plan(solver):
    data, state = setup_episode(solver, 10)

    solver._open_emergency_beds()
    solver._emergency_plan_beds(state)

    assert len(data.dorm) == 10
    assert all(
        slot.agent == "Free"
        for room in state["dorm_layout"]
        for slot in data.plan[room]
    )
    task = solver.tasks[0]
    admitted = {name for row in task.plan.values() for name in row} - {"Current"}
    assert admitted == set(RECOVERY_NAMES)
    assert task.type == TaskTypes.FILL_DORM and task.emergency_dorm
    assert data.emergency_dorm_agents == {"冰酿", "闪灵", "杜林", "安赛尔"}


def test_waiting_primaries_receive_fiammetta_bed(solver):
    data, state = setup_episode(solver, 10, fiammetta=True)

    solver._open_emergency_beds()
    solver._emergency_plan_beds(state)

    assert len(data.dorm) == 10
    assert data.plan["dormitory_1"][0].agent == "Free"
    task = solver.tasks[0]
    assert "菲亚梅塔" not in {name for row in task.plan.values() for name in row}
    assert set(RECOVERY_NAMES) == {name for row in task.plan.values() for name in row}
    projected = data.project_arrangements([task.plan])
    assert not projected.operators["菲亚梅塔"].is_resting()


@pytest.mark.parametrize("count", [0, 9])
def test_fiammetta_returns_before_managers_when_primaries_have_beds(solver, count):
    data, state = setup_episode(solver, count, fiammetta=True)
    for op in data.operators.values():
        op._current_room, op.current_index = "", -1
    positions = [
        (room, i)
        for room in state["dorm_layout"]
        for i in range(5)
        if (room, i) != ("dormitory_1", 0)
    ]
    for name, position in zip(RECOVERY_NAMES[:count], positions):
        data.operators[name]._current_room, data.operators[name].current_index = (
            position
        )
    data.plan["dormitory_1"][0].agent = "Free"
    solver._open_emergency_beds()
    solver._emergency_plan_beds(state)
    assert data.plan["dormitory_1"][0].agent == "菲亚梅塔"
    assert solver.tasks[0].plan["dormitory_1"][0] == "菲亚梅塔"
    if count == 9:
        assert len(data.dorm) == 9
        assert all(slot.agent == "Free" for slot in data.plan["dormitory_2"])


@pytest.mark.parametrize("kind", ["charge", "dorm"])
def test_pending_arrangement_preserves_fiammetta_bed_until_completion(solver, kind):
    data, state = setup_episode(solver, 10, fiammetta=True)
    task = SchedulerTask(
        task_plan={"dormitory_1": ["菲亚梅塔"]},
        task_type=TaskTypes.FIAMMETTA if kind == "charge" else TaskTypes.FILL_DORM,
    )
    task.emergency_dorm = kind == "dorm"
    solver.tasks.append(task)
    solver._open_emergency_beds()
    assert data.plan["dormitory_1"][0].agent == "菲亚梅塔"
    solver.tasks.clear()
    solver._open_emergency_beds()
    assert data.plan["dormitory_1"][0].agent == "Free"


@pytest.mark.parametrize(
    ("need", "restored"),
    [
        (10, set()),
        (9, {("dormitory_1", 0)}),
        (8, {("dormitory_1", 0), ("dormitory_2", 0)}),
        (7, {("dormitory_1", 0), ("dormitory_2", 0), ("dormitory_1", 1)}),
        (
            0,
            {
                (room, index)
                for room in ("dormitory_1", "dormitory_2")
                for index in (0, 1)
            },
        ),
    ],
)
def test_group_and_shared_managers_restore_before_single_recovery(
    solver, need, restored
):
    data, state = setup_episode(solver, 10)
    solver._open_emergency_beds()
    state["ready_members"] = RECOVERY_NAMES[need:]
    for row in state["dorm_layout"].values():
        for name in row[:2]:
            data.operators[name]._current_room, data.operators[name].current_index = (
                "",
                -1,
            )

    solver._open_emergency_beds()
    solver._emergency_plan_beds(state)

    actual = {
        (room, index)
        for room, row in state["dorm_layout"].items()
        for index, name in enumerate(row)
        if name != "Free" and data.plan[room][index].agent == name
    }
    assert actual == restored
    assert len(data.dorm) == 10 - len(restored)
    task = solver.tasks[0]
    for room, index in restored:
        assert task.plan[room][index] == state["dorm_layout"][room][index]
    for room, row in state["dorm_layout"].items():
        for index, name in enumerate(row[:2]):
            if (room, index) not in restored:
                assert name not in {
                    value for row in task.plan.values() for value in row
                }
    assert not set(state["ready_members"]) & {
        name for row in task.plan.values() for name in row
    }


@pytest.mark.parametrize("position", [1, 2])
def test_group_recovery_manager_can_restore_its_configured_later_position(
    solver, position
):
    data = solver.op_data
    row = [Room("闪灵", "", []), Room("Lancet-2", "", [])] + [
        Room("Free", "", []) for _ in range(3)
    ]
    row[position] = Room("夜莺", "", [])
    data.global_plan["default_plan"].plan["dormitory_1"] = row
    data.swap_plan([])
    assert data.init_and_validate() is None
    data, state = setup_episode(solver, 0)
    data.operators["夜莺"]._current_room, data.operators["夜莺"].current_index = "", -1

    solver._open_emergency_beds()
    solver._emergency_plan_beds(state)

    expected = ["闪灵", *["Free"] * 4]
    expected[position] = "夜莺"
    assert [slot.agent for slot in data.plan["dormitory_1"]] == expected
    assert solver.tasks[0].plan["dormitory_1"][position] == "夜莺"


def test_manager_restoration_does_not_evict_unready_recovery_resident(solver):
    data, state = setup_episode(solver, 1)
    resident = data.operators[RECOVERY_NAMES[0]]
    data.operators["冰酿"]._current_room, data.operators["冰酿"].current_index = "", -1
    resident._current_room, resident.current_index = "dormitory_1", 0

    solver._open_emergency_beds()
    solver._emergency_plan_beds(state)

    assert data.plan["dormitory_1"][0].agent == "Free"
    assert (
        next(bed for bed in data.dorm if bed.position == ("dormitory_1", 0)).name
        == resident.name
    )
    assert (
        not solver.tasks
        or solver.tasks[0].plan.get("dormitory_1", ["Current"] * 5)[0] == "Current"
    )
    assert resident.current_room == "dormitory_1"


@pytest.mark.parametrize("manager", ["冰酿", "菲亚梅塔"])
def test_reserved_resident_does_not_block_other_recovery_deadlines(solver, manager):
    room = "dormitory_1"
    data, state = setup_episode(solver, 2, fiammetta=manager == "菲亚梅塔")
    ready, resting = (data.operators[name] for name in PRIMARY[:2])
    data.operators[manager]._current_room, data.operators[manager].current_index = (
        "",
        -1,
    )
    ready._current_room, ready.current_index, ready.mood = room, 0, 20
    resting._current_room, resting.current_index = room, 2
    bed = next(bed for bed in data.dorm if bed.position == (room, 2))
    bed.name, bed.time = resting.name, NOW + timedelta(hours=4)
    state["ready_members"] = [ready.name]
    state["dorm_replan_pending"] = True
    solver._emergency_sync_reservations()

    solver._open_emergency_beds()
    state["dorm_replan_plan"] = {
        room: [manager, "Current", resting.name, "Current", "Current"]
    }
    solver._emergency_plan_beds(state)
    solver._emergency_replan_releases()

    assert not state["dorm_replan_pending"]
    assert data.plan[room][0].agent == "Free"
    assert data.get_current_operator(room, 0) is ready
    assert any(
        getattr(task, "emergency_recovery_release", False)
        and resting.name in task.release_dorm_targets()
        and task.time == NOW + timedelta(hours=2)
        for task in solver.tasks
    )


def test_manager_used_in_working_facility_is_not_pulled_back(solver):
    data, state = setup_episode(solver, 0)
    manager = data.operators["冰酿"]
    manager._current_room, manager.current_index = "room_1_1", 0

    solver._open_emergency_beds()
    solver._emergency_plan_beds(state)

    assert data.plan["dormitory_1"][0].agent == "Free"
    assert all(
        manager.name not in row for task in solver.tasks for row in task.plan.values()
    )
    assert manager.current_room == "room_1_1"


def test_reserved_manager_stays_available_to_specialized_task(solver):
    data, state = setup_episode(solver, 0)
    manager = data.operators["冰酿"]
    manager._current_room, manager.current_index = "", -1
    solver.tasks.append(
        SchedulerTask(NOW, {"factory": [manager.name]}, TaskTypes.WORKSHOP)
    )

    solver._open_emergency_beds()
    solver._emergency_plan_beds(state)

    assert data.plan["dormitory_1"][0].agent == "Free"
    assert all(
        manager.name not in row
        for task in solver.tasks
        if getattr(task, "emergency_dorm", False)
        for row in task.plan.values()
    )


def test_rebuilding_capacity_preserves_actual_resident_and_recovery_deadline(solver):
    data, state = setup_episode(solver, 10)
    bed = data.dorm[0]
    resident = data.operators[RECOVERY_NAMES[0]]
    resident._current_room, resident.current_index = bed.position
    bed.name, bed.time = resident.name, NOW

    solver._open_emergency_beds()
    solver._open_emergency_beds()

    refreshed = next(
        candidate for candidate in data.dorm if candidate.position == bed.position
    )
    assert refreshed.name == resident.name and refreshed.time == NOW
    assert len({candidate.position for candidate in data.dorm}) == 10


@pytest.mark.parametrize("need", [9, 8, 7, 6, 0])
def test_at_most_one_manager_of_each_recovery_kind_restores_per_dorm(solver, need):
    data = solver.op_data
    data.global_plan["default_plan"].plan["dormitory_1"] = [
        Room("冰酿", "", []),
        Room("夜莺", "", []),
        Room("赫拉格", "", []),
        Room("Lancet-2", "", []),
        Room("Free", "", []),
    ]
    data.swap_plan([])
    assert data.init_and_validate() is None
    data, state = setup_episode(solver, 10)
    solver._open_emergency_beds()
    state["ready_members"] = RECOVERY_NAMES[need:]
    for row in state["dorm_layout"].values():
        for name in row:
            if name in data.operators:
                (
                    data.operators[name]._current_room,
                    data.operators[name].current_index,
                ) = "", -1

    solver._open_emergency_beds()
    solver._emergency_plan_beds(state)

    restored = {
        room: [slot.agent for slot in data.plan[room] if slot.agent != "Free"]
        for room in state["dorm_layout"]
    }
    assert restored["dormitory_1"] == (["冰酿"] if need >= 7 else ["冰酿", "Lancet-2"])
    assert restored["dormitory_2"] == (
        [] if need == 9 else ["杜林"] if need == 8 else ["杜林", "安赛尔"]
    )
    assert len(data.dorm) == (
        9 if need == 9 else 8 if need == 8 else 7 if need == 7 else 6
    )
    assert not {"夜莺", "赫拉格"} & {
        name for task in solver.tasks for row in task.plan.values() for name in row
    }


def test_single_manager_precedes_fillers_when_group_manager_is_unavailable(solver):
    data, state = setup_episode(solver, 0)
    for name in ("冰酿", "杜林"):
        data.operators[name]._current_room, data.operators[name].current_index = (
            "room_1_1",
            0,
        )

    solver._open_emergency_beds()
    solver._emergency_plan_beds(state)

    assert len(data.dorm) == 8
    assert data.plan["dormitory_1"][1].agent == "闪灵"
    assert data.plan["dormitory_2"][1].agent == "安赛尔"
    assert not solver.tasks


def test_manager_with_both_recovery_skills_does_not_take_both_positions(solver):
    data = solver.op_data
    data.global_plan["default_plan"].plan["dormitory_1"] = [
        Room("波登可", "", []),
        Room("夜莺", "", []),
        Room("闪灵", "", []),
        Room("Free", "", []),
        Room("Free", "", []),
    ]
    data.swap_plan([])
    assert data.init_and_validate() is None
    data, state = setup_episode(solver, 0)

    solver._open_emergency_beds()

    assert [slot.agent for slot in data.plan["dormitory_1"]] == [
        "波登可",
        "Free",
        "闪灵",
        "Free",
        "Free",
    ]
    assert len(data.dorm) == 6


def test_yielded_fiammetta_does_not_plan_or_retain_charging_wakeup(solver):
    del solver.check_fia
    data, state = setup_episode(solver, 10, fiammetta=True)
    state["fia_targets"] = [PRIMARY[0]]
    solver._open_emergency_beds()
    assert solver.check_fia() == (None, None)
    wakeup = SchedulerTask(task_type=TaskTypes.FIAMMETTA)
    solver.tasks.append(wakeup)
    solver._emergency_filter_tasks()
    assert wakeup not in solver.tasks


def test_return_does_not_displace_unfinished_primary_in_fiammetta_position(solver):
    data, state = setup_episode(solver, 1, fiammetta=True)
    fia = data.operators["菲亚梅塔"]
    fia._current_room, fia.current_index = "", -1
    resident = data.operators[RECOVERY_NAMES[0]]
    resident._current_room, resident.current_index = "dormitory_1", 0
    data.plan["dormitory_1"][0].agent = "Free"
    solver._open_emergency_beds()
    solver._emergency_plan_beds(state)
    assert data.plan["dormitory_1"][0].agent == "Free"
    assert all(
        "菲亚梅塔" not in row for task in solver.tasks for row in task.plan.values()
    )


def test_fiammetta_away_cancels_wakeup_but_keeps_compensation(solver):
    del solver.check_fia
    data, state = setup_episode(solver, 0, fiammetta=True)
    state["fia_targets"] = [PRIMARY[0]]
    fia = data.operators["菲亚梅塔"]
    fia._current_room, fia.current_index = "", -1
    assert solver.check_fia() == (None, None)
    wakeup = SchedulerTask(task_type=TaskTypes.FIAMMETTA)
    restore = SchedulerTask(
        task_type=TaskTypes.FIAMMETTA, task_plan={"dormitory_1": ["菲亚梅塔"]}
    )
    restore.emergency_original_roster = {"dormitory_1": ["菲亚梅塔"]}
    solver.tasks.extend([wakeup, restore])
    solver._emergency_filter_tasks()
    assert solver.tasks == [restore]
    fia._current_room, fia.current_index = "dormitory_1", 0
    assert solver.check_fia() == ([PRIMARY[0]], "dormitory_1")


@pytest.mark.parametrize("group_available", [True, False])
def test_managers_replace_ordinary_residents_before_idle_fill(solver, group_available):
    data, state = setup_episode(solver, 0)
    for name in ("冰酿", "闪灵", "杜林", "安赛尔"):
        data.operators[name]._current_room, data.operators[name].current_index = "", -1
    if not group_available:
        for name in ("冰酿", "杜林"):
            data.operators[name]._current_room = "room_3_1"
            data.operators[name].current_index = 0
    for name, index in zip(COVERS[:2], range(2)):
        op = data.operators[name]
        op._current_room, op.current_index, op.mood = "dormitory_1", index, 5
    data.config.free_room = True
    solver._open_emergency_beds()
    solver._emergency_plan_beds(state)
    task = solver.tasks[0]
    assert task.plan["dormitory_1"][1] == "闪灵"
    if group_available:
        assert task.plan["dormitory_1"][0] == "冰酿"
    projected = data.project_arrangements([task.plan])
    assert projected.get_current_operator("dormitory_1", 1).name == "闪灵"


def test_single_manager_returns_in_fiammetta_dorm_without_group_manager(solver):
    data, state = setup_episode(solver, 0, fiammetta=True)
    solver._open_emergency_beds()
    assert data.plan["dormitory_1"][0].agent == "菲亚梅塔"
    assert data.plan["dormitory_1"][1].agent == "闪灵"
