"""Backup relocations preserve recovery on entry and exit."""

from copy import deepcopy
from datetime import datetime, timedelta
from unittest.mock import MagicMock

import pytest

from arknights_mower.tests import multi_group_shift_tests as shared
from arknights_mower.utils import config
from arknights_mower.utils.logic_expression import LogicExpression
from arknights_mower.utils.operators import Operator
from arknights_mower.utils.plan import Plan, PlanConfig, Room
from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes, try_reorder

pytestmark = pytest.mark.usefixtures("offline_maintenance")


@pytest.fixture
def solver(monkeypatch):
    monkeypatch.setattr(shared.base_schedule.logger, "debug", lambda *a, **k: None)
    monkeypatch.setattr(shared.base_schedule.logger, "info", lambda *a, **k: None)
    monkeypatch.setattr(config, "conf", config.Conf())
    config.conf.enable_mastery = False
    monkeypatch.setattr(config, "save_conf", lambda: None)
    monkeypatch.setattr(shared.base_schedule, "_is_mastery_busy", lambda name: False)
    s = object.__new__(shared.BaseSchedulerSolver)
    plan = {
        "central": [Room("森蚺", "甲", ["夕"]), Room("歌蕾蒂娅", "乙", ["重岳"])],
        "room_1_1": [Room("清流", "甲", ["结城理"], "制造站", "gold")],
        "room_1_2": [Room("乌尔比安", "乙", ["槐琥"], "制造站", "gold")],
        "dormitory_1": [
            Room("塑心", "", []),
            Room("冰酿", "", []),
            *[Room("Free", "", []) for _ in range(3)],
        ],
        "dormitory_2": [
            Room("闪灵", "", []),
            Room("流明", "", []),
            *[Room("Free", "", []) for _ in range(3)],
        ],
    }
    bp = Plan(
        {
            "room_1_1": deepcopy(plan["room_1_2"]),
            "room_1_2": deepcopy(plan["room_1_1"]),
        },
        PlanConfig("", "", ""),
        trigger=LogicExpression("op_data.operators['森蚺'].is_resting()", "==", "True"),
    )
    s.global_plan = {
        "default_plan": Plan(plan, PlanConfig("", "", "")),
        "backup_plans": [bp],
    }
    assert s.initialize_operators() is None
    s.tasks, s.task = [], None
    s.find_next_task = MagicMock(return_value=None)
    s.enter_room = MagicMock(side_effect=AssertionError("device access"))
    s.last_train_mood_read = datetime.now()
    s._suppress_train_correction = lambda plan: None
    for op in s.op_data.operators.values():
        op._current_room, op.current_index = op.room, op.index
        op.mood, op.time_stamp = 22, datetime.now()
    return s


def recovery(s):
    return {
        bed.name: (bed.position, bed.time) for bed in s.op_data.all_dorms() if bed.name
    }


def finish(s, task, *, full=True):
    s.task, s.tasks = task, []
    if full:
        s._prepare_shift_cycle(task)
    else:
        s._prepare_shift_backup(task)
    assert s.op_data.swap_plan(task.backup_shift_conditions, refresh=True) is None
    s.op_data = s.op_data.project_arrangements([task.plan])
    for bed in s.op_data.all_dorms():
        if bed.name and bed.time is None:
            bed.time = datetime.now() + timedelta(hours=4)
    return task


def off(s, group):
    intent = {}
    for name in s.op_data.groups[group]:
        s.op_data.operators[name].mood = 0
    assert s.get_resting_plan(s.op_data.groups[group], [], intent, 0)
    shared.base_schedule._merge_dorm_arrangement(
        intent, try_reorder(s.op_data, intent) or {}
    )
    return finish(s, SchedulerTask(task_type=TaskTypes.SHIFT_OFF, task_plan=intent))


def test_downshift_relocation_does_not_cancel_its_trigger(solver):
    task = off(solver, "甲")
    assert task.backup_shift_conditions == [True]
    assert solver.op_data.operators["森蚺"].is_resting()
    assert solver.op_data.operators["清流"].is_resting()
    assert solver.op_data.operators["结城理"].current_room == "room_1_2"
    assert solver.op_data.operators["乌尔比安"].current_room == "room_1_1"


@pytest.fixture
def dorm_training_solver(solver):
    s = solver
    plan = s.global_plan["default_plan"].plan
    plan["dormitory_1"][2] = Room("桃金娘", "甲", ["Free"])
    plan["dormitory_2"][2] = Room("褐果", "甲", ["Free"])
    plan["dormitory_2"][3] = Room("岳羽由加莉", "乙", ["Free"])
    dorm = deepcopy(plan["dormitory_2"])
    dorm[2] = Room("Free", "", [])
    dorm[3] = Room(
        "岳羽由加莉",
        "乙",
        ["Free"],
        group_bindings=[{"group": "甲", "replacement": ["Free"]}],
    )
    s.global_plan["backup_plans"] = [
        Plan(
            {
                "train": [
                    Room("桃金娘", "甲", ["岳羽由加莉"]),
                    Room("褐果", "甲", ["白面鸮"]),
                ],
                "dormitory_1": [
                    Room("Current", "", []),
                    Room("Current", "", []),
                    Room("刺玫", "", []),
                    Room("Current", "", []),
                    Room("Current", "", []),
                ],
                "dormitory_2": dorm,
            },
            PlanConfig("", "", ""),
            trigger=LogicExpression("True", "==", "True"),
        )
    ]
    assert s.initialize_operators() is None
    s.op_data.add(Operator("白面鸮", ""))
    for op in s.op_data.operators.values():
        op._current_room, op.current_index = op.room, op.index
        op.mood, op.time_stamp = 24, datetime.now()
    s.op_data = s.op_data.project_arrangements(
        [
            {
                "central": ["夕", "Current"],
                "room_1_1": ["结城理"],
                "dormitory_1": ["Current", "Current", "Free", "森蚺", "清流"],
                "dormitory_2": [
                    "Current",
                    "Current",
                    "Free",
                    "Free",
                    "Current",
                ],
            }
        ]
    )
    for bed in s.op_data.all_dorms():
        if bed.name:
            bed.time = datetime.now() + timedelta(hours=4)
            s.op_data.operators[bed.name].mood = 12
    for name in ("桃金娘", "褐果"):
        s.op_data.operators[name].time_stamp = None
    # 训练室尚未配置排班时，仍可能已有实际驻员。
    for index, name in enumerate(("岳羽由加莉", "白面鸮")):
        op = s.op_data.operators[name]
        op._current_room, op.current_index = "train", index
    assert s.op_data.group_is_resting("甲")
    return s


@pytest.mark.parametrize("path", ["cached", "projection", "full"])
@pytest.mark.parametrize("observation", ["unknown", "low", "full"])
def test_dorm_primaries_follow_resting_group_when_moved_to_training(
    dorm_training_solver, path, observation
):
    s = dorm_training_solver
    if observation != "unknown":
        for name in ("桃金娘", "褐果"):
            op = s.op_data.operators[name]
            op.mood = 12 if observation == "low" else 24
            op.time_stamp = datetime.now()
    before = recovery(s)
    if path == "cached":
        generated = []
        s.backup_plan_solver(generated_tasks=generated)
        task = next(task for task in generated if task.plan)
    elif path == "projection":
        task = SchedulerTask(task_type=TaskTypes.SELF_CORRECTION)
        s._prepare_shift_backup(task)
    else:
        task = SchedulerTask(task_type=TaskTypes.SELF_CORRECTION)
        s._prepare_shift_cycle(task)
    assert all(
        target in ("Current", cover)
        for target, cover in zip(
            task.plan.get("train", ["Current", "Current"]),
            ("岳羽由加莉", "白面鸮"),
            strict=True,
        )
    )
    if path != "cached":
        assert s.op_data.swap_plan(task.backup_shift_conditions, refresh=True) is None
    projected = s.op_data.project_arrangements([task.plan])
    assert projected.group_is_resting("甲")
    assert projected.get_current_room("train", True) == ["岳羽由加莉", "白面鸮"]
    for name in ("桃金娘", "褐果"):
        assert s.op_data.operators[name].current_room == ""
        assert projected.operators[name].current_room != "train"
        if observation == "low":
            assert projected.operators[name].is_resting()
            assert projected.get_dorm_by_name(name)[1] is not None
    for name, (position, _) in before.items():
        bed = projected.get_dorm_by_name(name)[1]
        assert bed is not None
        if path != "full":
            assert bed.position == position


def test_dorm_primaries_move_to_training_when_group_is_working(dorm_training_solver):
    s = dorm_training_solver
    s.op_data = s.op_data.project_arrangements(
        [
            {
                "central": ["森蚺", "Current"],
                "room_1_1": ["清流"],
                "dormitory_1": ["Current", "Current", "桃金娘", "Free", "Free"],
                "dormitory_2": ["Current", "Current", "褐果", "Current", "Current"],
            }
        ]
    )
    assert not s.op_data.group_is_resting("甲")
    generated = []
    assert s.backup_plan_solver(generated_tasks=generated)
    task = next(task for task in generated if task.plan)
    assert task.plan["train"] == ["桃金娘", "褐果"]


def test_explicit_training_entry_can_override_resting_dorm_primaries(
    dorm_training_solver,
):
    s = dorm_training_solver
    s.op_data.backup_plans[0].task = {"train": ["桃金娘", "褐果"]}
    generated = []
    assert s.backup_plan_solver(generated_tasks=generated)
    task = next(task for task in generated if task.plan)
    assert task.plan["train"] == ["桃金娘", "褐果"]


def test_protected_training_keeps_occupants_on_dorm_primary_relocation(
    dorm_training_solver, monkeypatch
):
    s = dorm_training_solver
    config.conf.enable_mastery = True
    config.conf.assistant_follows_schedule = False
    monkeypatch.setattr(s, "_train_mastery_active", lambda: True)
    generated = []
    assert s.backup_plan_solver(generated_tasks=generated)
    task = next(task for task in generated if task.plan)
    assert "train" not in task.plan
    projected = s.op_data.project_arrangements([task.plan])
    assert projected.get_current_room("train", True) == ["岳羽由加莉", "白面鸮"]


@pytest.fixture
def restored_group_solver(solver):
    s = solver
    s.global_plan["default_plan"].plan["recycle"] = [Room("旅骨", "乙", ["星源"])]
    s.global_plan["backup_plans"] = [
        Plan(
            {"recycle": [Room("星源", "", ["旅骨"])]},
            PlanConfig("", "", ""),
            trigger=LogicExpression(
                "op_data.operators['歌蕾蒂娅'].is_working()", "==", "True"
            ),
        )
    ]
    assert s.initialize_operators() is None
    assert s.op_data.swap_plan([True], refresh=True) is None
    for op in s.op_data.operators.values():
        op._current_room, op.current_index = op.room, op.index
        op.mood, op.time_stamp = 22, datetime.now()
    s.op_data.operators["旅骨"].mood = 12.39
    return s


@pytest.mark.parametrize("in_dorm", [False, True])
def test_departure_restores_member_without_recalling_group(
    restored_group_solver, in_dorm
):
    s = restored_group_solver
    if in_dorm:
        s.op_data = s.op_data.project_arrangements(
            [{"dormitory_1": ["Current", "Current", "Current", "Current", "旅骨"]}]
        )
    task = off(s, "乙")
    assert task.backup_shift_conditions == [False]
    assert s.op_data.plan["recycle"][0].agent == "旅骨"
    assert all(
        "旅骨" not in row
        for room, row in task.plan.items()
        if not room.startswith("dorm")
    )
    assert s.op_data.group_is_resting("乙")
    for name in ("歌蕾蒂娅", "乌尔比安", "旅骨"):
        assert s.op_data.operators[name].is_resting()
        assert s.op_data.get_dorm_by_name(name)[1] is not None
    assert s.op_data.operators["星源"].current_room == "recycle"
    assert s.op_data.operators["重岳"].current_room == "central"
    assert s.op_data.operators["槐琥"].current_room == "room_1_2"


def prepare_group_before_backup_exit(s):
    intent, admissions = {}, {}
    for name in s.op_data.groups["乙"]:
        s.op_data.operators[name].mood = 0
    assert s.get_resting_plan(
        s.op_data.groups["乙"], [], intent, 0, dorm_admissions=admissions
    )
    for (room, index), name in admissions.items():
        intent.setdefault(room, ["Current"] * len(s.op_data.plan[room]))[index] = name
    s.op_data = s.op_data.project_arrangements([intent])
    for bed in s.op_data.all_dorms():
        if bed.name:
            bed.time = datetime.now() + timedelta(hours=4)


def test_cached_exit_admits_restored_member_without_changing_actual_beds(
    restored_group_solver,
):
    s = restored_group_solver
    prepare_group_before_backup_exit(s)
    before = recovery(s)
    generated = []
    assert s.backup_plan_solver(generated_tasks=generated)
    assert s.op_data.plan_condition == [False]
    assert recovery(s) == before
    assert s.op_data.operators["旅骨"].current_room == ""
    staffing = [task for task in generated if task.plan]
    assert len(staffing) == 1
    projected = s.op_data.project_arrangements([staffing[0].plan])
    assert projected.group_is_resting("乙")
    assert projected.operators["旅骨"].is_resting()
    assert projected.operators["星源"].current_room == "recycle"
    for name, (position, _) in before.items():
        assert projected.get_dorm_by_name(name)[1].position == position


def test_full_restored_member_can_wait_without_a_bed(restored_group_solver):
    s = restored_group_solver
    s.op_data.operators["旅骨"].mood = 24
    task = off(s, "乙")
    assert task.backup_shift_conditions == [False]
    assert s.op_data.group_is_resting("乙")
    assert s.op_data.operators["歌蕾蒂娅"].is_resting()
    assert s.op_data.operators["旅骨"].current_room == ""
    assert s.op_data.get_dorm_by_name("旅骨")[1] is None
    assert s.op_data.operators["星源"].current_room == "recycle"


@pytest.mark.parametrize("reservation", ["beds", "member"])
def test_restored_member_waits_for_reservation_release(
    restored_group_solver, reservation
):
    s = restored_group_solver
    prepare_group_before_backup_exit(s)
    if reservation == "beds":
        plan = {}
        for bed in s.op_data.all_dorms():
            if not bed.name:
                room, index = bed.position
                plan.setdefault(room, ["Current"] * len(s.op_data.plan[room]))[
                    index
                ] = "Free"
    else:
        plan = {"factory": ["旅骨"]}
    pending = SchedulerTask(task_type=TaskTypes.RE_ORDER, task_plan=plan)
    s.tasks = [pending]
    timestamp = pending.time
    before = recovery(s)
    for _ in range(3):
        generated = []
        assert not s.backup_plan_solver(generated_tasks=generated)
        assert generated == []
        assert s.op_data.plan_condition == [True]
        assert s.op_data.group_is_resting("乙")
        assert recovery(s) == before
        assert s.tasks == [pending]
        assert pending.time == timestamp
    s.tasks.remove(pending)
    generated = []
    assert s.backup_plan_solver(generated_tasks=generated)
    staffing = [task for task in generated if task.plan]
    assert len(staffing) == 1
    projected = s.op_data.project_arrangements([staffing[0].plan])
    assert projected.operators["旅骨"].is_resting()
    assert projected.operators["歌蕾蒂娅"].is_resting()


def test_explicit_entry_task_can_return_restored_primary(restored_group_solver):
    s = restored_group_solver
    prepare_group_before_backup_exit(s)
    s.op_data.backup_plans.append(
        Plan(
            {},
            PlanConfig("", "", ""),
            trigger=LogicExpression("True", "==", "True"),
            task={"recycle": ["旅骨"]},
        )
    )
    s.op_data.plan_condition.append(False)
    generated = []
    assert s.backup_plan_solver(generated_tasks=generated)
    assert s.op_data.plan_condition == [False, True]
    staffing = [task for task in generated if task.plan]
    assert len(staffing) == 1
    assert staffing[0].plan["recycle"] == ["旅骨"]
    assert all(
        "旅骨" not in row
        for room, row in staffing[0].plan.items()
        if room.startswith("dorm")
    )


def test_restored_training_member_does_not_block_other_recovery(
    restored_group_solver, monkeypatch
):
    s = restored_group_solver
    main = s.global_plan["default_plan"].plan
    main.pop("recycle")
    main["train"] = [Room("望", "", ["梅尔"]), Room("旅骨", "乙", ["星源"])]
    s.global_plan["backup_plans"][0].plan = {
        "train": [Room("Current", "", []), Room("星源", "", ["旅骨"])]
    }
    assert s.initialize_operators() is None
    assert s.op_data.swap_plan([True], refresh=True) is None
    for op in s.op_data.operators.values():
        op._current_room, op.current_index = op.room, op.index
        op.mood, op.time_stamp = 22, datetime.now()
    monkeypatch.setattr(s, "_protected_training_slots", lambda: {0, 1})
    prepare_group_before_backup_exit(s)
    before = recovery(s)
    task = SchedulerTask(task_type=TaskTypes.SELF_CORRECTION)
    s._prepare_shift_backup(task)
    assert task.backup_shift_conditions == [False]
    assert "train" not in task.plan
    assert all("旅骨" not in row for row in task.plan.values())
    assert recovery(s) == before
    assert s.op_data.operators["星源"].current_room == "train"


def test_new_recovery_does_not_replace_explicit_dorm_resident(restored_group_solver):
    s = restored_group_solver
    prepare_group_before_backup_exit(s)
    vacant = [bed.position for bed in s.op_data.all_dorms() if not bed.name]
    room, index = vacant[0]
    explicit = {room: ["Current"] * len(s.op_data.plan[room])}
    explicit[room][index] = "夕"
    s.op_data.backup_plans.append(
        Plan(
            {},
            PlanConfig("", "", ""),
            trigger=LogicExpression("True", "==", "True"),
            task=explicit,
        )
    )
    s.op_data.plan_condition.append(False)
    reserved = {}
    for bed_room, bed_index in vacant[1:]:
        reserved.setdefault(bed_room, ["Current"] * len(s.op_data.plan[bed_room]))[
            bed_index
        ] = "Free"
    pending = SchedulerTask(task_type=TaskTypes.RE_ORDER, task_plan=reserved)
    s.tasks = [pending]
    before = recovery(s)
    assert not s.backup_plan_solver(generated_tasks=[])
    assert s.op_data.plan_condition == [True, False]
    assert s.tasks == [pending]
    assert recovery(s) == before
    s.tasks.remove(pending)
    generated = []
    assert s.backup_plan_solver(generated_tasks=generated)
    staffing = [task for task in generated if task.plan]
    assert len(staffing) == 1
    assert staffing[0].plan[room][index] == "夕"
    projected = s.op_data.project_arrangements([staffing[0].plan])
    assert projected.operators["旅骨"].is_resting()
    assert projected.get_dorm_by_name("旅骨")[1].position != (room, index)


@pytest.mark.parametrize("explicit_task", [False, True], ids=["roster", "task"])
def test_backup_keeps_former_dynamic_resident_at_its_fixed_position(
    solver, explicit_task
):
    recovery_room, fixed_room = "dormitory_1", "dormitory_2"
    default = solver.global_plan["default_plan"]
    main = {room: default.plan[room] for room in (recovery_room, fixed_room)}
    default.plan = main
    main[recovery_room][2:4] = [Room("黑键", "", []), Room("蜜莓", "", [])]
    main[fixed_room][2:4] = [Room("杜林", "", []), Room("聆音", "", [])]
    fixed_slots = deepcopy(main[fixed_room])
    fixed_slots[4] = Room("至简", "", [])
    explicit = {fixed_room: ["Current"] * 4 + ["至简"]}
    solver.global_plan["backup_plans"] = [
        Plan(
            {fixed_room: fixed_slots},
            PlanConfig("", "", ""),
            trigger=LogicExpression("True", "==", "True"),
            task=explicit if explicit_task else None,
        )
    ]
    assert solver.initialize_operators() is None
    data = solver.op_data
    for op in data.operators.values():
        op._current_room, op.current_index = op.room, op.index
    observed = datetime.now()
    data.add(Operator("八幡海铃", ""))
    data.add(Operator("至简", ""))
    for room, name, mood in ((recovery_room, "八幡海铃", 19), (fixed_room, "至简", 24)):
        op = data.operators[name]
        op._current_room, op.current_index = room, 4
        op.mood, op.time_stamp = mood, observed
        bed = next(bed for bed in data.dorm if bed.position == (room, 4))
        bed.name = name

    generated = []
    changed_staffing = solver.backup_plan_solver(generated_tasks=generated)

    assert data.plan_condition == [True]
    staffing = [task for task in generated if task.plan]
    assert [task.plan for task in staffing] == ([explicit] if explicit_task else [])
    assert changed_staffing is explicit_task
    projected = data.project_arrangements([task.plan for task in staffing])
    assert projected.get_current_operator(fixed_room, 4).name == "至简"
    assert projected.get_current_operator(recovery_room, 4).name == "八幡海铃"


def test_backup_dorm_migration_keeps_explicit_dynamic_destination(solver):
    source, destination = "dormitory_1", "dormitory_2"
    data = solver.op_data
    data.add(Operator("至简", ""))
    data.add(Operator("八幡海铃", ""))
    observed = datetime.now()
    for name, mood in (("至简", 24), ("八幡海铃", 19)):
        op = data.operators[name]
        op.mood, op.time_stamp = mood, observed
    current = {
        source: ["Current"] * 2 + ["至简"],
        destination: ["Current"] * 4 + ["八幡海铃"],
    }
    solver.op_data = data.project_arrangements([current])
    backup = solver.op_data.backup_plans[0]
    source_roster = deepcopy(solver.op_data.plan[source])
    source_roster[2] = Room("真言", "", [])
    backup.plan = {source: source_roster}
    backup.task = {destination: ["Current"] * 4 + ["至简"]}
    backup.trigger = LogicExpression("True", "==", "True")

    generated = []
    assert solver.backup_plan_solver(generated_tasks=generated)

    staffing = [task.plan for task in generated if task.plan]
    assert len(staffing) == 1
    assert staffing[0][destination][4] == "至简"
    assert sum(row.count("至简") for row in staffing[0].values()) == 1
    projected = solver.op_data.project_arrangements(staffing)
    assert projected.get_current_operator(source, 2).name == "真言"
    assert projected.get_current_operator(destination, 4).name == "至简"
    _, displaced = projected.get_dorm_by_name("八幡海铃")
    assert displaced is not None
    assert displaced.position != (destination, 4)


@pytest.mark.parametrize("explicit_resident", ["至简", "森蚺"])
def test_backup_bed_shortage_resolves_group_return_before_dorm_migration(
    solver, explicit_resident
):
    source, destination = "dormitory_1", "dormitory_2"
    default = solver.global_plan["default_plan"].plan
    default[source][3:5] = [Room("黑键", "", []), Room("蜜莓", "", [])]
    default[destination][2] = Room("聆音", "", [])
    if explicit_resident == "森蚺":
        default[destination][3] = Room("杜林", "", [])
    next_source = deepcopy(default[source])
    next_source[2] = Room("真言", "", [])
    explicit = {destination: ["Current"] * 4 + [explicit_resident]}
    solver.global_plan["backup_plans"] = [
        Plan(
            {source: next_source},
            PlanConfig("", "", ""),
            trigger=LogicExpression("True", "==", "True"),
            task=explicit,
        )
    ]
    assert solver.initialize_operators() is None
    for op in solver.op_data.operators.values():
        op._current_room, op.current_index = op.room, op.index
        op.mood, op.time_stamp = 22, datetime.now()
    solver.op_data.add(Operator("至简", ""))
    current = {
        "central": ["夕", "Current"],
        "room_1_1": ["结城理"],
        source: ["Current"] * 2 + ["森蚺"],
        destination: ["Current"] * 4 + ["清流"],
    }
    solver.op_data = data = solver.op_data.project_arrangements([current])
    data.operators["森蚺"].mood = 5
    data.operators["清流"].mood = 15
    assert data.group_is_resting("甲")

    generated = []
    changed_staffing = solver.backup_plan_solver(generated_tasks=generated)

    if explicit_resident == "森蚺":
        assert not changed_staffing, [task.plan for task in generated]
        assert solver.op_data.plan_condition == [False]
        assert not generated
        assert solver.op_data.get_current_operator(source, 2).name == "森蚺"
        assert solver.op_data.get_current_operator(destination, 4).name == "清流"
        return

    assert changed_staffing
    assert solver.op_data.plan_condition == [True]
    (staffing,) = [task.plan for task in generated if task.plan]
    assigned = [
        name for names in staffing.values() for name in names if name in data.operators
    ]
    assert len(assigned) == len(set(assigned))
    projected = solver.op_data.project_arrangements([staffing])
    assert projected.get_current_operator("central", 0).name == "森蚺"
    assert projected.get_current_operator("room_1_1", 0).name == "清流"
    assert projected.get_current_operator(destination, 4).name == "至简"
    assert projected.get_current_operator(destination, 3) is None


@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize("full", [False, True])
def test_exit_does_not_recall_another_resting_group(solver, explicit, full):
    s = solver
    if explicit:
        s.op_data.backup_plans[0].task = {
            "room_1_1": ["乌尔比安"],
            "room_1_2": ["结城理"],
        }
    off(s, "甲")
    off(s, "乙")
    before = recovery(s)
    for name in s.op_data.groups["甲"]:
        s.op_data.operators[name].mood = 24
    finish(
        s,
        SchedulerTask(
            task_type=TaskTypes.SHIFT_ON,
            task_plan={"central": ["森蚺", "Current"], "room_1_2": ["清流"]},
        ),
        full=full,
    )
    assert s.op_data.plan_condition == [False]
    for name in ("歌蕾蒂娅", "乌尔比安"):
        assert s.op_data.operators[name].is_resting()
        # 同级保留原床；同宿舍其他成员离开后，留下者也重新读取恢复时间。
        if not full:
            assert recovery(s)[name][0] == before[name][0]
            assert recovery(s)[name][1] >= before[name][1]
    assert s.op_data.operators["槐琥"].current_room == "room_1_2"


def prepare_resting_relocation(s, *, both=False):
    s.op_data.backup_plans[0].trigger = LogicExpression("True", "==", "True")
    plan = {
        "central": ["夕", "重岳" if both else "Current"],
        "room_1_1": ["结城理"],
        "dormitory_1": ["Current", "Current", "森蚺", "清流", "Current"],
    }
    if both:
        plan.update(
            {
                "room_1_2": ["槐琥"],
                "dormitory_2": [
                    "Current",
                    "Current",
                    "歌蕾蒂娅",
                    "乌尔比安",
                    "Current",
                ],
            }
        )
    s.op_data = s.op_data.project_arrangements([plan])
    for bed in s.op_data.all_dorms():
        if bed.name:
            bed.time = datetime.now() + timedelta(hours=4)
            s.op_data.operators[bed.name].mood = 0


def test_both_resting_covers_move_without_spare(solver):
    s = solver
    prepare_resting_relocation(s, both=True)
    before = recovery(s)
    task = finish(s, SchedulerTask(task_type=TaskTypes.SELF_CORRECTION), full=False)
    assert task.plan == {"room_1_1": ["槐琥"], "room_1_2": ["结城理"]}
    assert recovery(s) == before


@pytest.mark.parametrize("path", ["cached", "projection"])
def test_relocation_with_manager_change_invalidates_room_timing(solver, path):
    prepare_resting_relocation(solver, both=True)
    before = recovery(solver)
    dorm = deepcopy(solver.op_data.plan["dormitory_1"])
    dorm[0] = Room("白面鸮", "", [])
    solver.op_data.backup_plans[0].plan["dormitory_1"] = dorm
    if path == "cached":
        generated = []
        assert solver.backup_plan_solver(generated_tasks=generated)
        task = next(task for task in generated if task.plan)
        assert solver.op_data.plan_condition == [True]
    else:
        task = SchedulerTask(task_type=TaskTypes.SELF_CORRECTION)
        solver._prepare_shift_backup(task)
        assert task.backup_shift_conditions == [True]
        assert solver.op_data.plan_condition == [False]
    assert task.plan["dormitory_1"][0] == "白面鸮"
    projected = solver.op_data.project_arrangements([task.plan])
    for name, (position, deadline) in before.items():
        bed = projected.get_dorm_by_name(name)[1]
        assert bed.position == position
        assert bed.time == (None if position[0] == "dormitory_1" else deadline)
    assert recovery(solver) == before


@pytest.mark.parametrize("blocking", ["mastery", "reservation"])
def test_protected_relocation_shortage_preserves_state(solver, monkeypatch, blocking):
    s = solver
    prepare_resting_relocation(s)
    before = recovery(s)
    if blocking == "mastery":
        monkeypatch.setattr(
            shared.base_schedule, "_is_mastery_busy", lambda n: n in ("清流", "结城理")
        )
    else:
        s.tasks = [
            SchedulerTask(task_plan={"contact": ["结城理"], "factory": ["清流"]})
        ]
    pending = list(s.tasks)
    task = SchedulerTask(task_type=TaskTypes.SELF_CORRECTION)
    with pytest.raises(shared.base_schedule.ProductSwitchDeferred):
        s._prepare_shift_backup(task)
    assert s.op_data.plan_condition == [False]
    assert recovery(s) == before
    assert s.tasks == pending


def test_explicit_entry_primary_keeps_its_precedence(solver):
    s = solver
    prepare_resting_relocation(s)
    s.op_data.backup_plans[0].task = {"room_1_2": ["清流"]}
    finish(s, SchedulerTask(task_type=TaskTypes.SELF_CORRECTION), full=False)
    assert s.op_data.operators["清流"].current_room == "room_1_2"


def test_relocated_worker_releases_cover_for_resting_primary(solver):
    s = solver
    # 新岗位的当前驻员虽可替班，迁移中的在岗主班仍需本人到岗。
    s.op_data.backup_plans[0].plan["room_1_1"][0].replacement = ["结城理"]
    task = off(s, "甲")
    assert task.backup_shift_conditions == [True]
    assert s.op_data.operators["乌尔比安"].current_room == "room_1_1"
    assert s.op_data.operators["结城理"].current_room == "room_1_2"


def test_relocation_allows_required_dorm_layout_migration(solver):
    s = solver
    prepare_resting_relocation(s)
    dorm = deepcopy(s.op_data.plan["dormitory_1"])
    dorm[3] = Room("白面鸮", "", [])
    s.op_data.backup_plans[0].plan["dormitory_1"] = dorm
    task = SchedulerTask(task_type=TaskTypes.SELF_CORRECTION)
    s._prepare_shift_backup(task)
    assert task.backup_shift_conditions == [True]
    assert s.op_data.swap_plan(task.backup_shift_conditions, refresh=True) is None
    projected = s.op_data.project_arrangements([task.plan])
    op = projected.operators["清流"]
    assert op.is_resting()
    assert (op.current_room, op.current_index) != ("dormitory_1", 3)
    assert projected.get_dorm_by_name("清流")[1].time is None
    assert projected.get_current_operator("dormitory_1", 3).name == "白面鸮"


def test_reserved_source_cover_cannot_migrate(solver):
    from arknights_mower.utils.resting_correction import preserve_backup_replacements

    s = solver
    prepare_resting_relocation(s)
    beds = deepcopy(s.op_data.all_dorms())
    assert s.op_data.swap_plan([True], refresh=True) is None
    # 保留原岗位上的替班供任务使用；主班可用时沿用提前回班兜底。
    plan = {"room_1_1": ["乌尔比安"]}
    assert preserve_backup_replacements(
        s.op_data,
        plan,
        {("room_1_2", 0)},
        beds,
        lambda name: False,
        reserved_slots={("room_1_1", 0)},
    )
    assert plan["room_1_2"] == ["清流"]


def test_independent_backup_transition_preserves_rest(solver):
    s = solver
    prepare_resting_relocation(s)
    before = recovery(s)
    generated = []
    s.backup_plan_solver(generated_tasks=generated)
    assert s.op_data.plan_condition == [True]
    task = next(t for t in generated if t.plan)
    assert task.plan["room_1_2"] == ["结城理"]
    assert s.op_data.operators["清流"].is_resting()
    assert recovery(s) == before


def test_changed_group_retains_explicit_primary_semantics(solver):
    s = solver
    prepare_resting_relocation(s)
    slot = s.op_data.backup_plans[0].plan["room_1_2"][0]
    slot.group = "乙"
    task = finish(s, SchedulerTask(task_type=TaskTypes.SELF_CORRECTION), full=False)
    assert task.plan["room_1_2"] == ["清流"]


def test_changed_facility_is_rejected_before_shift_projection(solver):
    s = solver
    prepare_resting_relocation(s)
    before = recovery(s)
    slot = s.op_data.backup_plans[0].plan["room_1_2"][0]
    slot.facility = "贸易站"
    slot.product = "lmd"
    with pytest.raises(ValueError, match="改变设施类型.*切设施功能尚未实现"):
        finish(s, SchedulerTask(task_type=TaskTypes.SELF_CORRECTION), full=False)
    assert s.op_data.plan_condition == [False]
    assert recovery(s) == before
    s.enter_room.assert_not_called()


@pytest.mark.parametrize("full", [False, True])
def test_task_only_backup_exit_keeps_resting_primary(solver, full):
    s = solver
    prepare_resting_relocation(s)
    bp = s.op_data.backup_plans[0]
    bp.plan = {}
    bp.task = {"room_1_1": ["结城理"]}
    assert s.op_data.swap_plan([True], refresh=True) is None
    bp.trigger = LogicExpression("False", "==", "True")
    before = recovery(s)
    finish(s, SchedulerTask(task_type=TaskTypes.SELF_CORRECTION), full=full)
    assert s.op_data.plan_condition == [False]
    for name in ("清流", "森蚺"):
        assert s.op_data.operators[name].is_resting()
        if not full:
            assert recovery(s)[name] == before[name]


def test_task_only_exit_restores_primary_without_recovery(solver):
    s = solver
    bp = s.op_data.backup_plans[0]
    bp.plan = {}
    bp.task = {"room_1_1": ["结城理"]}
    bp.trigger = LogicExpression("False", "==", "True")
    assert s.op_data.swap_plan([True], refresh=True) is None
    s.op_data = s.op_data.project_arrangements([bp.task])
    finish(s, SchedulerTask(task_type=TaskTypes.SELF_CORRECTION), full=False)
    assert s.op_data.operators["清流"].current_room == "room_1_1"


def test_task_only_exit_keeps_group_dorm_cover(solver):
    s = solver
    resident = s.global_plan["default_plan"].plan["dormitory_1"][0]
    resident.group, resident.replacement = "甲", ["白面鸮"]
    s.global_plan["backup_plans"][0].plan = {}
    assert s.initialize_operators() is None
    for op in s.op_data.operators.values():
        op._current_room, op.current_index = op.room, op.index
        op.mood, op.time_stamp = 22, datetime.now()
    prepare_resting_relocation(s)
    s.op_data = s.op_data.project_arrangements(
        [{"dormitory_1": ["白面鸮", *["Current"] * 4]}]
    )
    bp = s.op_data.backup_plans[0]
    bp.task = {"dormitory_1": ["白面鸮", *["Current"] * 4]}
    assert s.op_data.swap_plan([True], refresh=True) is None
    bp.trigger = LogicExpression("False", "==", "True")
    finish(s, SchedulerTask(task_type=TaskTypes.SELF_CORRECTION), full=False)
    assert s.op_data.get_current_operator("dormitory_1", 0).name == "白面鸮"
    assert s.op_data.operators["森蚺"].is_resting()


@pytest.mark.parametrize("already_active", [False, True])
def test_exit_preserves_later_backup_cover(solver, already_active):
    s = solver
    prepare_resting_relocation(s)
    first = s.op_data.backup_plans[0]
    first.plan = {}
    first.task = {"room_1_1": ["结城理"]}
    first.trigger = LogicExpression("False", "==", "True")
    second = Plan(
        {"room_1_1": [Room("清流", "甲", ["重岳"], "制造站", "gold")]},
        PlanConfig("", "", ""),
        trigger=LogicExpression("True", "==", "True"),
        task={"room_1_1": ["重岳"]},
    )
    s.op_data.backup_plans.append(second)
    assert s.op_data.swap_plan([True, already_active], refresh=True) is None
    if already_active:
        s.op_data = s.op_data.project_arrangements([second.task])
    before = recovery(s)
    finish(s, SchedulerTask(task_type=TaskTypes.SELF_CORRECTION), full=False)
    assert s.op_data.plan_condition == [False, True]
    assert s.op_data.get_current_operator("room_1_1", 0).name == "重岳"
    assert s.op_data.operators["清流"].is_resting()
    assert recovery(s) == before
