"""深海一高优、六候补：显式启用待命，原低优保持原有行为。"""

import pickle
import sys
from datetime import datetime, timedelta
from unittest.mock import MagicMock

import pytest

sys.modules.setdefault("arknights_mower.utils.skland", MagicMock())

from arknights_mower.solvers import base_schedule  # noqa: E402
from arknights_mower.solvers.base_schedule import BaseSchedulerSolver  # noqa: E402
from arknights_mower.utils import config  # noqa: E402
from arknights_mower.utils.config.plan import PlanModel  # noqa: E402
from arknights_mower.utils.log import logger  # noqa: E402
from arknights_mower.utils.news_checker import NewsChecker  # noqa: E402
from arknights_mower.utils.operators import Operator, build_global_plan  # noqa: E402
from arknights_mower.utils.plan import Plan, PlanConfig, Room  # noqa: E402
from arknights_mower.utils.resting_priority import (  # noqa: E402
    RestingTier,
    resting_tier,
)
from arknights_mower.utils.scheduler_task import (  # noqa: E402
    SchedulerTask,
    TaskTypes,
    plan_metadata,
    try_add_release_dorm,
    try_reorder,
)

DEEP = ["歌蕾蒂娅", "能天使", "蕾缪安", "乌尔比安", "安哲拉", "斯卡蒂", "幽灵鲨"]
COVERS = ["薇薇安娜", "火哨", "巫恋", "苍苔", "砾", "多萝西", "淬羽赫默"]
OTHERS = ["令", "夕", "森蚺", "温蒂", "清流", "絮雨", "槐琥", "鸿雪"]
OTHER_COVERS = ["阿米娅", "陈", "初雪", "红", "黑角", "芬", "翎羽", "香草"]


def apply_plan(solver, plan):
    data = solver.op_data
    end_times = {bed.name: bed.time for bed in data.dorm if bed.name}
    for room, names in plan.items():
        for index, name in enumerate(names):
            if name == "Current":
                continue
            occupant = data.get_current_operator(room, index)
            if occupant:
                occupant.current_room, occupant.current_index = "", -1
            if name not in ("Free", ""):
                op = data.operators[name]
                op.current_room, op.current_index = room, index
                op.time_stamp = datetime.now()
    for bed in data.dorm:
        occupant = data.get_current_operator(*bed.position)
        bed.name = occupant.name if occupant else ""
        bed.time = (
            end_times.get(occupant.name) or datetime.now() + timedelta(hours=8)
            if occupant
            else None
        )


@pytest.fixture
def solver(monkeypatch):
    monkeypatch.setattr(logger, "disabled", True)
    monkeypatch.setattr(NewsChecker, "get_maintenance", lambda: None)
    monkeypatch.setattr(config, "conf", config.Conf())
    monkeypatch.setattr(config, "save_conf", lambda: None)
    monkeypatch.setattr(base_schedule, "_is_mastery_busy", lambda name: False)
    config.conf.enable_mastery = False
    for field in (
        "fodder_operators",
        "t5_operators",
        "book_operators",
        "workshop_settings",
    ):
        setattr(config.conf, field, [])
    config.conf.workshop_manual_backup = None
    slots = [Room(name, "深海", [cover]) for name, cover in zip(DEEP, COVERS)]
    others = [Room(name, "", [cover]) for name, cover in zip(OTHERS, OTHER_COVERS)]
    rooms = {
        "central": slots[:1],
        "meeting": slots[1:3],
        "room_2_2": slots[3:5],
        "room_3_3": slots[5:],
        "room_1_1": others[:3],
        "room_1_2": others[3:6],
        "room_3_2": others[6:],
    }
    for index, residents in enumerate(
        [("塑心", "冰酿"), ("流明", "蜜莓"), ("杜林", "车尔尼")], 1
    ):
        rooms[f"dormitory_{index}"] = [
            *[Room(name, "", []) for name in residents],
            *[Room("Free", "", []) for _ in range(3)],
        ]
    instance = object.__new__(BaseSchedulerSolver)
    instance._scan_card_moods = MagicMock()
    instance.global_plan = {
        "default_plan": Plan(
            rooms,
            PlanConfig(
                "",
                "",
                "",
                resting_standby=",".join(DEEP[1:]),
                ope_resting_priority=DEEP[0],
            ),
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
    instance.plan_metadata = MagicMock()
    apply_plan(
        instance,
        {room: [slot.agent for slot in slots] for room, slots in rooms.items()},
    )
    for op in instance.op_data.operators.values():
        op.mood = 20
        op.time_stamp = datetime.now()
    instance.op_data.operators[DEEP[0]].mood = 0
    instance.total_agent = [instance.op_data.operators[name] for name in DEEP]
    return instance


def occupy_beds(solver, kind):
    """只留一个空位，其余由普通替班或正在休息的其他主力占据。"""
    data = solver.op_data
    occupants = OTHERS if kind != "replacement" else OTHER_COVERS
    if kind != "replacement":
        apply_plan(
            solver,
            {
                room: [s.replacement[0] for s in data.plan[room]]
                for room in ("room_1_1", "room_1_2", "room_3_2")
            },
        )
        for name in OTHERS:
            data.operators[name].resting_priority = kind
    else:
        for name in OTHER_COVERS:
            data.operators[name].mood = 5
    arrangement = {}
    for bed, name in zip(data.dorm[1:], occupants):
        room, index = bed.position
        arrangement.setdefault(room, ["Current"] * 5)[index] = name
    apply_plan(solver, arrangement)
    return [(bed.position, bed.name, bed.time) for bed in data.dorm[1:]]


def shift_off(solver):
    plan = solver.resting()
    assert plan
    assert [name for names in plan.values() for name in names] == COVERS
    beds = try_reorder(solver.op_data, plan)
    apply_plan(solver, plan)
    apply_plan(solver, beds)
    solver.tasks = []


@pytest.mark.parametrize("occupants", ["replacement", "high", "low"])
@pytest.mark.parametrize("standby_mood", [19.2, 20])
def test_deep_group_one_empty_bed_round_trip_without_correction(
    solver, occupants, standby_mood
):
    before = occupy_beds(solver, occupants)
    for name in DEEP[1:]:
        solver.op_data.operators[name].mood = standby_mood
    shift_off(solver)
    data = solver.op_data
    expected_standby = (
        set(DEEP[1:]) if occupants != "replacement" or standby_mood > 19.2 else set()
    )
    assert {name for name in DEEP if data.is_standby(name)} == expected_standby
    assert data.operators[DEEP[0]].is_resting()
    assert [data.operators[n].resting_priority for n in DEEP] == [
        "high",
        *["standby"] * 6,
    ]
    if occupants != "replacement":
        assert all(data.operators[name].is_resting() for name in OTHERS)
        assert [(bed.position, bed.name, bed.time) for bed in data.dorm[1:]] == before
    for _ in range(3):
        assert solver.agent_get_mood() is None
        assert solver.resting() == {}
        assert solver.tasks == []
    tasks = plan_metadata(data, [])
    back = [
        task
        for task in tasks
        if task.type == TaskTypes.SHIFT_ON and DEEP[0] in task.plan.get("central", [])
    ]
    assert len(back) == 1
    assert set(DEEP) <= {name for names in back[0].plan.values() for name in names}
    apply_plan(solver, back[0].plan)
    assert solver.agent_get_mood(skip_dorm=True) is None
    assert not any(data.is_standby(name) for name in DEEP)
    assert all(data.operators[n].current_room == data.operators[n].room for n in DEEP)
    solver.enter_room.assert_not_called()


def test_unrelated_correction_does_not_recall_standby_group(solver):
    occupy_beds(solver, "low")
    shift_off(solver)
    op = solver.op_data.operators["冰酿"]
    op.current_room, op.current_index = "", -1
    assert solver.agent_get_mood() == "self_correction"
    plan = solver.tasks.pop().plan
    assert plan == {"dormitory_1": ["Current", "冰酿", "Current", "Current", "Current"]}
    apply_plan(solver, plan)
    assert solver.agent_get_mood() is None
    assert all(solver.op_data.is_standby(n) for n in DEEP[1:])


@pytest.mark.parametrize(
    "failure", ["no_bed", "exhaust", "full", "full_anchor", "cover"]
)
def test_required_beds_and_replacements_fail_without_partial_assignment(
    solver, failure
):
    occupy_beds(solver, "high")
    data = solver.op_data
    if failure == "no_bed":
        data.config.ope_resting_priority = []
        data.add(
            Operator(
                "年", "meeting", operator_type="high", resting_priority="high", mood=5
            )
        )
        room, index = data.dorm[0].position
        names = ["Current"] * 5
        names[index] = "年"
        apply_plan(solver, {room: names})
    elif failure in ("exhaust", "full"):
        if failure == "full":
            data.config.rest_in_full.append(DEEP[1])
        setattr(
            data.operators[DEEP[1]],
            "exhaust_require" if failure == "exhaust" else "rest_in_full",
            True,
        )
    elif failure == "full_anchor":
        data.operators[DEEP[0]].mood = 24
    else:
        data.operators[COVERS[-1]].current_room = "contact"
    before = [(bed.name, bed.time) for bed in data.dorm]
    plan, replacements = {}, []
    solver.get_resting_plan(data.groups["深海"], replacements, plan, 0)
    assert plan == {}
    assert replacements == []
    assert [(bed.name, bed.time) for bed in data.dorm] == before


def test_standby_with_stale_mood_does_not_affect_work_mood(solver, monkeypatch):
    occupy_beds(solver, "low")
    shift_off(solver)
    data = solver.op_data
    # 仅依赖配置和读取到的实际阵容；待命成员心情未知也不触发进房纠错。
    for name in DEEP[1:]:
        data.operators[name].time_stamp = None
        monkeypatch.setattr(
            data.operators[name],
            "current_mood",
            MagicMock(side_effect=AssertionError("standby mood is not work mood")),
        )
    assert data.average_mood() == 0
    assert solver.agent_get_mood() is None
    assert plan_metadata(data, [])


def test_restart_rebuilds_standby_from_observed_rooms(solver):
    occupy_beds(solver, "low")
    shift_off(solver)
    previous = solver.op_data
    observed = {room: previous.get_current_room(room, True) for room in previous.plan}
    assert solver.initialize_operators() is None
    assert solver.op_data is not previous
    for name, op in solver.op_data.operators.items():
        op.mood = previous.operators[name].mood
        op.time_stamp = datetime.now()
    apply_plan(solver, observed)
    for name in DEEP[1:]:
        solver.op_data.operators[name].time_stamp = None
    assert all(solver.op_data.is_standby(n) for n in DEEP[1:])
    assert solver.agent_get_mood() is None
    assert solver.tasks == []


def test_missing_cover_is_repaired_without_recalling_standby_group(solver):
    occupy_beds(solver, "low")
    shift_off(solver)
    apply_plan(solver, {"meeting": ["Free", "Current"]})
    assert not solver.op_data.is_standby(DEEP[1])
    assert solver.agent_get_mood() == "self_correction"
    plan = solver.tasks.pop().plan
    assert plan == {"meeting": [COVERS[1], "Current"]}
    apply_plan(solver, plan)
    for _ in range(3):
        assert solver.agent_get_mood() is None
        assert solver.tasks == []


@pytest.mark.parametrize(
    "invalid", ["anchor_working", "wrong_room", "priority_changed"]
)
def test_standby_does_not_hide_invalid_group_state(solver, invalid):
    occupy_beds(solver, "low")
    shift_off(solver)
    data = solver.op_data
    if invalid == "anchor_working":
        apply_plan(solver, {"central": [DEEP[0]]})
    elif invalid == "wrong_room":
        data.operators[DEEP[1]].current_room = "contact"
    else:
        data.operators[DEEP[1]].resting_priority = "high"
    assert not data.is_standby(DEEP[1])


def test_ordinary_low_cannot_evict_resting_main_or_another_replacement(solver):
    occupy_beds(solver, "replacement")
    data = solver.op_data
    data.add(Operator("年", "", mood=5))
    data.plan["central"][0].replacement.append("年")
    room, index = data.dorm[0].position
    names = ["Current"] * 5
    names[index] = "年"
    apply_plan(solver, {room: names})
    assert data.assign_dorm(COVERS[0]) is None
    shift_off(solver)
    assert data.assign_dorm(COVERS[0]) is None


@pytest.mark.parametrize("occupants", ["replacement", "high", "low"])
def test_low_main_requires_beds_but_can_take_resting_replacements(solver, occupants):
    conf = solver.global_plan["default_plan"].config
    conf.resting_standby = []
    conf.resting_priority = DEEP[1:]
    assert solver.initialize_operators() is None
    occupy_beds(solver, occupants)
    data = solver.op_data
    for name in OTHERS:
        data.operators[name].mood = 10
    data.operators[DEEP[0]].mood = 0
    before = [(bed.name, bed.time) for bed in data.dorm]
    plan, replacements = {}, []
    solver.get_resting_plan(data.groups["深海"], replacements, plan, 0)
    if occupants == "replacement":
        assert replacements == COVERS
        assert {bed.name for bed in data.dorm} >= set(DEEP)
        assert plan
        return
    assert plan == {}
    assert replacements == []
    assert [(bed.name, bed.time) for bed in data.dorm] == before
    assert all(data.operators[name].resting_priority == "low" for name in DEEP[1:])


@pytest.mark.parametrize(
    "name,invalid",
    [
        (COVERS[0], "replacement"),
        ("塑心", "dorm"),
        (DEEP[1], "workaholic"),
        (DEEP[1], "exhaust_require"),
        (DEEP[1], "rest_in_full"),
    ],
)
def test_candidate_setting_only_applies_to_eligible_main(solver, name, invalid):
    conf = solver.global_plan["default_plan"].config
    conf.resting_standby = [name]
    if invalid in ("workaholic", "exhaust_require", "rest_in_full"):
        setattr(conf, invalid, [name])
    assert solver.initialize_operators() is None
    assert solver.op_data.operators[name].resting_priority != "standby"
    assert not solver.op_data._can_standby(solver.op_data.operators[name])


def test_workshop_selection_does_not_disable_group_standby(solver):
    name = DEEP[1]
    solver.global_plan["default_plan"].config.resting_standby = [name]
    config.conf.t5_operators = [name]
    assert solver.initialize_operators() is None
    assert solver.op_data.operators[name].resting_priority == "standby"
    assert solver.op_data._can_standby(solver.op_data.operators[name])


def test_ungrouped_candidate_waits_without_bed_and_fills_later_free_bed(solver):
    config.conf.rescue_threshold = 0
    name = OTHERS[0]
    observed = {
        room: [slot.agent for slot in slots]
        for room, slots in solver.op_data.plan.items()
    }
    solver.global_plan["default_plan"].config.resting_standby = [name]
    assert solver.initialize_operators() is None
    apply_plan(solver, observed)
    data = solver.op_data
    now = datetime.now()

    occupants = [OTHERS[1], *OTHERS[2:], DEEP[0], DEEP[1]]
    assert len(occupants) == len(data.dorm)
    for index, (bed, occupant_name) in enumerate(zip(data.dorm, occupants)):
        occupant = data.operators[occupant_name]
        occupant.current_room, occupant.current_index = bed.position
        occupant.resting_priority = "high"
        occupant.mood = 10
        occupant.time_stamp = now
        bed.name = occupant_name
        bed.time = now + timedelta(hours=1 if index == 0 else 2)

    candidate = data.operators[name]
    # 默认急救线为 50% 换班阈值 × 75% 急救阈值，即 9 点；10 点仍为候补。
    candidate.mood = 10
    candidate.time_stamp = now
    solver.total_agent = [candidate]

    plan = solver.resting()

    assert plan == {"room_1_1": [OTHER_COVERS[0], "Current", "Current"]}
    assert candidate.resting_priority == "standby"
    assert data.get_dorm_by_name(name)[0] is None
    apply_plan(solver, plan)
    assert data.is_standby(name)

    tasks = plan_metadata(data, [])
    assert any(
        name in {agent for agents in task.plan.values() for agent in agents}
        for task in tasks
        if task.type == TaskTypes.SHIFT_ON
    )

    data.config.free_room = True
    bed = next(
        bed for bed in data.dorm if data.is_effective_free_slot(bed) and bed.name
    )
    occupant = data.get_current_operator(*bed.position)
    occupant.current_room, occupant.current_index = "", -1
    bed.reset()
    residents = {item.name for item in data.dorm if item.name}
    tasks = []
    try_add_release_dorm({}, None, data, tasks)
    assert tasks
    projected = data.project_arrangements([tasks[0].plan])
    assert {item.name for item in projected.dorm if item.name} == residents | {name}
    room, index = bed.position
    # 候补获得床位；单回位仍由已有高优先级主班取得。
    assert projected.get_current_operator(room, index).name == DEEP[0]
    assert projected.get_dorm_by_name(name)[0] is not None


@pytest.fixture
def ungrouped_standby(solver):
    data = solver.op_data
    data.operators[DEEP[0]].mood = 20
    now = datetime.now()
    primary = data.operators[OTHERS[0]]
    data.config.resting_standby = [primary.name]
    primary.resting_priority = "standby"
    primary.current_room, primary.current_index = "", -1
    primary.mood, primary.time_stamp = 24, now
    cover = data.operators[OTHER_COVERS[0]]
    cover.current_room, cover.current_index = primary.room, primary.index
    cover.mood, cover.time_stamp = 0, now
    anchor = data.operators[OTHERS[1]]
    bed = data.dorm[0]
    bed.name, bed.time = anchor.name, now + timedelta(hours=1)
    anchor.current_room, anchor.current_index = bed.position
    anchor.mood, anchor.time_stamp = 10, now
    anchor_cover = data.operators[OTHER_COVERS[1]]
    anchor_cover.current_room, anchor_cover.current_index = anchor.room, anchor.index
    return solver, primary, cover, anchor, bed


@pytest.mark.parametrize("priority", ["high", "low", "standby"])
@pytest.mark.parametrize("free_room", [False, True])
def test_ungrouped_resident_keeps_own_return_deadline(
    ungrouped_standby, priority, free_room
):
    solver, primary, _, anchor, anchor_bed = ungrouped_standby
    data = solver.op_data
    now = primary.time_stamp
    data.config.free_room = free_room
    primary.resting_priority = priority
    anchor.resting_priority = "high"
    bed = data.dorm[1]
    bed.name, bed.time = primary.name, now + timedelta(minutes=30)
    primary.current_room, primary.current_index = bed.position
    primary.mood = 20
    before = [(item.position, item.name, item.time) for item in data.dorm]
    tasks = []
    for _ in range(2):
        tasks = plan_metadata(data, tasks, now=now)
        returns = [task for task in tasks if task.type == TaskTypes.SHIFT_ON]
        own = [task for task in returns if primary.name in task.plan[primary.room]]
        assert len(own) == 1
        assert own[0].time == bed.time - timedelta(minutes=8)
        assert anchor.name not in own[0].plan[anchor.room]
        assert any(
            task.time == anchor_bed.time - timedelta(minutes=8) for task in returns
        )
        assert [(item.position, item.name, item.time) for item in data.dorm] == before
        assert primary.current_room == bed.position[0]


@pytest.mark.parametrize("countdown", [None, 30])
@pytest.mark.parametrize("require_full", [False, True])
@pytest.mark.parametrize("free_room", [False, True])
def test_full_ungrouped_resident_returns_from_valid_mood(
    ungrouped_standby, countdown, require_full, free_room
):
    solver, primary, _, anchor, _ = ungrouped_standby
    data = solver.op_data
    now = primary.time_stamp
    data.config.free_room = free_room
    primary.rest_in_full = require_full
    bed = data.dorm[1]
    bed.name = primary.name
    bed.time = now + timedelta(minutes=countdown) if countdown is not None else None
    previous_time = bed.time
    primary.current_room, primary.current_index = bed.position
    tasks = plan_metadata(data, [], now=now)
    own = [
        task
        for task in tasks
        if task.type == TaskTypes.SHIFT_ON
        and primary.name in task.plan.get(primary.room, [])
    ]
    assert len(own) == 1
    assert now - timedelta(seconds=1) <= own[0].time <= now
    assert own[0].plan[primary.room][anchor.index] == "Current"
    assert primary.current_room == bed.position[0]
    assert bed.name == primary.name
    assert bed.time == previous_time


@pytest.mark.parametrize("priority", ["low", "standby"])
@pytest.mark.parametrize("free_room", [False, True])
def test_full_idle_ungrouped_primary_returns_without_waiting_for_other_batch(
    ungrouped_standby, priority, free_room
):
    solver, primary, cover, anchor, bed = ungrouped_standby
    data = solver.op_data
    now = primary.time_stamp
    data.config.free_room = free_room
    primary.resting_priority = priority
    tasks = []
    for _ in range(2):
        tasks = plan_metadata(data, tasks, now=now)
        own = [
            task
            for task in tasks
            if task.type == TaskTypes.SHIFT_ON
            and primary.name in task.plan.get(primary.room, [])
        ]
        assert len(own) == 1
        assert own[0].time == now
        assert own[0].plan[primary.room][anchor.index] == "Current"
        assert primary.current_room == ""
        assert cover.current_room == primary.room
        assert bed.name == anchor.name


@pytest.mark.parametrize("priority", ["low", "standby"])
@pytest.mark.parametrize(
    "observation",
    ["full", "partial", "unknown", "prediction", "newer_low_card", "full_card"],
)
def test_idle_ungrouped_return_without_another_deadline(
    ungrouped_standby, priority, observation
):
    solver, primary, _, _, bed = ungrouped_standby
    data = solver.op_data
    now = primary.time_stamp + timedelta(seconds=1)
    primary.resting_priority = priority
    data.config.free_room = False
    bed.time = None
    if observation == "partial":
        primary.mood = 10
    elif observation == "unknown":
        primary.time_stamp = None
    elif observation == "prediction":
        primary.mood_is_prediction = True
    elif observation in ("newer_low_card", "full_card"):
        primary.mood = 24 if observation == "newer_low_card" else 10
        data.dorm_mood_estimates = {
            primary.name: (10 if observation == "newer_low_card" else 24, now)
        }
    tasks = plan_metadata(data, [], now=now)
    returns = [task for task in tasks if task.type == TaskTypes.SHIFT_ON]
    if observation in ("full", "full_card"):
        assert len(returns) == 1
        assert returns[0].time == now
        assert returns[0].plan[primary.room][primary.index] == primary.name
    else:
        assert returns == []


@pytest.mark.parametrize("cover_mood", [0, 10])
def test_ungrouped_standby_joins_next_return_batch(ungrouped_standby, cover_mood):
    solver, primary, cover, anchor, bed = ungrouped_standby
    data = solver.op_data
    primary.mood, cover.mood = 10, cover_mood
    original_beds = [(item.position, item.name, item.time) for item in data.dorm]
    assert data.is_standby(primary.name)
    assert not data.rest_mood_complete(primary.name)
    for _ in range(2):
        tasks = plan_metadata(data, [])
        returns = [task for task in tasks if task.type == TaskTypes.SHIFT_ON]
        assert len(returns) == 1
        assert returns[0].time == bed.time - timedelta(minutes=8)
        assert returns[0].plan[primary.room][primary.index] == primary.name
        assert returns[0].plan[anchor.room][anchor.index] == anchor.name
        assert primary.current_room == ""
        assert cover.current_room == primary.room
        assert [(item.position, item.name, item.time) for item in data.dorm] == (
            original_beds
        )


def test_ungrouped_standby_does_not_create_independent_return(ungrouped_standby):
    solver, primary, _, _, bed = ungrouped_standby
    primary.mood = 10
    bed.time = None
    solver.op_data.config.free_room = False
    assert solver.op_data.is_standby(primary.name)
    assert plan_metadata(solver.op_data, []) == []


def test_ungrouped_standby_does_not_join_release_only_batch(ungrouped_standby):
    solver, primary, _, anchor, bed = ungrouped_standby
    primary.mood = 10
    anchor.operator_type = "low"
    other_bed = solver.op_data.dorm[3]
    primary_anchor = solver.op_data.operators[DEEP[0]]
    primary_anchor.current_room, primary_anchor.current_index = other_bed.position
    other_bed.name, other_bed.time = DEEP[0], None
    solver.op_data.config.free_room = True
    assert solver.op_data.is_standby(primary.name)
    tasks = plan_metadata(solver.op_data, [])
    assert any(task.type == TaskTypes.RELEASE_DORM for task in tasks)
    assert all(
        primary.name not in names for task in tasks for names in task.plan.values()
    )
    assert bed.name == anchor.name


@pytest.mark.parametrize("reservation", ["name", "slot", "busy"])
def test_reserved_ungrouped_standby_keeps_waiting(
    ungrouped_standby, monkeypatch, reservation
):
    solver, primary, cover, _, _ = ungrouped_standby
    tasks = []
    if reservation == "busy":
        monkeypatch.setattr(
            "arknights_mower.utils.scheduler_task.busy_resting_names",
            lambda: {primary.name},
        )
    else:
        locked = SchedulerTask(
            task_plan={primary.room: [cover.name, "Current", "Current"]},
            task_type=TaskTypes.SELF_CORRECTION,
        )
        locked.product_shift_locked = True
        locked.product_lock_names = {primary.name} if reservation == "name" else set()
        locked.product_lock_groups = set()
        locked.product_lock_slots = (
            {(primary.room, primary.index)} if reservation == "slot" else set()
        )
        tasks.append(locked)
    rebuilt = plan_metadata(solver.op_data, tasks)
    assert any(task.type == TaskTypes.SHIFT_ON for task in rebuilt)
    assert all(
        primary.name not in names
        for task in rebuilt
        if task.type == TaskTypes.SHIFT_ON
        for names in task.plan.values()
    )

    monkeypatch.setattr(
        "arknights_mower.utils.scheduler_task.busy_resting_names", lambda: set()
    )
    released = plan_metadata(solver.op_data, [], now=primary.time_stamp)
    own = [
        task
        for task in released
        if task.type == TaskTypes.SHIFT_ON
        and primary.name in task.plan.get(primary.room, [])
    ]
    assert len(own) == 1
    assert own[0].time == primary.time_stamp


@pytest.mark.parametrize("later_batch", [False, True])
def test_ungrouped_standby_respects_pending_native_slot_arrangement(
    ungrouped_standby, later_batch
):
    solver, primary, cover, anchor, bed = ungrouped_standby
    primary.mood = 10
    pending = SchedulerTask(
        time=bed.time + timedelta(hours=1),
        task_plan={primary.room: [cover.name, "Current", "Current"]},
        task_type=TaskTypes.SELF_CORRECTION,
    )
    later_anchor = solver.op_data.operators[OTHERS[3]]
    later_bed = solver.op_data.dorm[1]
    if later_batch:
        later_bed.name, later_bed.time = (
            later_anchor.name,
            bed.time + timedelta(hours=2),
        )
        later_anchor.current_room, later_anchor.current_index = later_bed.position
        later_anchor.mood = 10
        later_cover = solver.op_data.operators[OTHER_COVERS[3]]
        later_cover.current_room, later_cover.current_index = (
            later_anchor.room,
            later_anchor.index,
        )
    tasks = plan_metadata(solver.op_data, [pending])
    returns = sorted(
        (task for task in tasks if task.type == TaskTypes.SHIFT_ON),
        key=lambda task: task.time,
    )
    assert returns[0].time == bed.time - timedelta(minutes=8)
    assert returns[0].plan[anchor.room][anchor.index] == anchor.name
    assert returns[0].plan[primary.room][primary.index] == "Current"
    if later_batch:
        assert len(returns) == 2
        assert returns[1].time == later_bed.time - timedelta(minutes=8)
        assert returns[1].plan[primary.room][primary.index] == primary.name
    else:
        assert len(returns) == 1


def test_full_standby_does_not_refill_vacant_bed(solver):
    occupy_beds(solver, "high")
    shift_off(solver)
    data = solver.op_data
    data.config.free_room = True
    for op in data.operators.values():
        op.mood, op.depletion_rate, op.time_stamp = 24, 0, datetime.now()
    assert data.is_standby(DEEP[1])
    bed = data.dorm[-1]
    data.operators[bed.name].current_room = ""
    bed.reset()
    tasks = []
    try_add_release_dorm({}, None, data, tasks)
    # 满心情候补仍不重新入住；空床改由游戏页选择其他空闲者补满。
    assert len(tasks) == 1
    room, index = bed.position
    assert tasks[0].plan[room][index] == "Free"
    solver.task = tasks[0]
    assert DEEP[1] not in solver.get_free_list([], include_full=True)


@pytest.mark.parametrize(
    ("waiting_target", "vacant_target"),
    [
        (None, False),
        ("plan", False),
        ("expected", False),
        ("plan", True),
        ("expected", True),
    ],
)
@pytest.mark.parametrize("revalidate", [False, True])
@pytest.mark.parametrize("promoted", [False, True])
def test_grouped_candidate_fills_vacancy_without_changing_return_time(
    solver, waiting_target, vacant_target, revalidate, promoted
):
    occupy_beds(solver, "high")
    shift_off(solver)
    data = solver.op_data
    candidate = DEEP[1]
    assert data.is_standby(candidate)

    data.config.free_room = True
    if promoted:
        data.config.dorm_order.insert(2, "dormitory_1_low")
    baseline_tasks = plan_metadata(data, [])
    baseline_return_time = min(
        task.time for task in baseline_tasks if task.type == TaskTypes.SHIFT_ON
    )
    bed = next(
        bed
        for bed in data.dorm
        if data.is_effective_free_slot(bed) and bed.name and bed.name not in DEEP
    )
    occupant = data.get_current_operator(*bed.position)
    occupant.current_room, occupant.current_index = "", -1
    bed.reset()

    protected = None
    if waiting_target is not None:
        reserved_bed = data.dorm[-1]
        assert reserved_bed is not bed
        room, index = reserved_bed.position
        if vacant_target:
            occupant = data.get_current_operator(room, index)
            occupant.current_room, occupant.current_index = "", -1
            reserved_bed.reset()
        row = ["Current"] * len(data.plan[room])
        if waiting_target == "plan":
            row[index] = COVERS[-1]
        protected = SchedulerTask(task_type=TaskTypes.SHIFT_OFF, task_plan={room: row})
        protected.group_shift_waiting = {"深海"}
        protected.group_shift_predecessors = ()
        if waiting_target == "expected":
            protected.group_shift_expected = {reserved_bed.position: COVERS[-1]}
        protected = pickle.loads(pickle.dumps(protected))
        solver.waiting_group_shifts = [protected]
        protected_before = pickle.dumps(protected)
        reserved_occupant = reserved_bed.name

    tasks = plan_metadata(data, [])
    return_tasks = [task for task in tasks if task.type == TaskTypes.SHIFT_ON]
    assert return_tasks
    solver.tasks = tasks
    assert all(
        task.type in (TaskTypes.SHIFT_ON, TaskTypes.RELEASE_DORM) for task in tasks
    )
    assert solver._fill_empty_dorms()
    assert not solver._fill_empty_dorms()
    fill_tasks = [
        task
        for task in tasks
        if task.type != TaskTypes.SHIFT_ON
        and candidate in {agent for agents in task.plan.values() for agent in agents}
    ]
    assert fill_tasks
    if revalidate:
        solver.task = fill_tasks[0]
        solver._track_idle_dorm_shift = MagicMock()
        solver._finish_idle_dorm_shift = MagicMock()
        solver.preserve_resting_crafters = MagicMock()

        class SelectedRoom(Exception):
            pass

        # 执行重验保持真实，停在设备房间操作前。
        solver.agent_arrange_room = MagicMock(side_effect=SelectedRoom)
        with pytest.raises(SelectedRoom):
            solver.agent_arrange(solver.task.plan)
    room, index = bed.position
    projected = data.project_arrangements([fill_tasks[0].plan])
    assert projected.operators[candidate].is_resting()
    assert (room, index) == ("dormitory_1", 3)
    preferred = projected.get_current_operator(room, index).name
    if promoted:
        # 普通床排在第三间单回位前，优先给更高层级的住客。
        assert resting_tier(projected, preferred) < resting_tier(projected, candidate)
    else:
        # 所有单回位在前，候补直接补空床，其他宿舍不调床。
        assert preferred == candidate
        assert all(
            projected.get_current_operator(*other.position).name == other.name
            for other in data.dorm
            if other.name
        )
    assert data.operators[candidate].current_room == ""
    assert abs(
        min(task.time for task in return_tasks) - baseline_return_time
    ) < timedelta(seconds=1)
    if protected is not None:
        assert pickle.dumps(protected) == protected_before
        for observed in (projected, data):
            occupant = observed.get_current_operator(*reserved_bed.position)
            assert (occupant.name if occupant is not None else "") == reserved_occupant
    solver.enter_room.assert_not_called()


@pytest.mark.parametrize("mood", [0, 8.9, 20, 24])
def test_candidate_uses_standby_tier_only_below_cap_through_readback_and_return(
    solver, mood
):
    data = solver.op_data
    candidate = data.operators[DEEP[1]]
    for room, index in [data.dorm[0].position, (candidate.room, candidate.index)]:
        data.update_detail(candidate.name, mood, room, index, True)
        assert solver._resting_tier(candidate).name == (
            "IDLE" if mood == 24 else "STANDBY"
        )
        assert data._can_standby(candidate)


@pytest.mark.parametrize("available_beds", [2, 3])
def test_full_required_member_keeps_bed_before_optional_standby(solver, available_beds):
    data = solver.op_data
    full = data.operators[DEEP[2]]
    data.config.resting_standby.remove(full.name)
    full.resting_priority = "high"
    full.mood = full.upper_limit
    occupy_beds(solver, "high")
    vacancies = {}
    for bed in data.dorm[1:available_beds]:
        room, index = bed.position
        vacancies.setdefault(room, ["Current"] * 5)[index] = "Free"
    apply_plan(solver, vacancies)
    protected = [
        (bed.position, bed.name, bed.time) for bed in data.dorm[available_beds:]
    ]

    plan, replacements = {}, []
    assert solver.get_resting_plan(data.groups["深海"], replacements, plan, 0)

    admitted = {bed.name for bed in data.dorm[:available_beds]}
    required = {DEEP[0], full.name}
    assert required <= admitted
    assert len(admitted & (set(DEEP) - required)) == available_beds - 2
    assert set(replacements) == set(COVERS)
    assert {name for row in plan.values() for name in row} == set(COVERS)
    assert [
        (bed.position, bed.name, bed.time) for bed in data.dorm[available_beds:]
    ] == protected


def test_low_mood_candidate_can_wait_without_bed(solver):
    occupy_beds(solver, "high")
    data = solver.op_data
    candidate = data.operators[DEEP[1]]
    candidate.mood, candidate.time_stamp = 0, datetime.now()
    before = [(bed.name, bed.time) for bed in data.dorm]
    plan = {}
    assert solver.get_resting_plan(data.groups["深海"], [], plan, 0)
    assert candidate.name not in {bed.name for bed in data.dorm}
    assert before[1:] == [(bed.name, bed.time) for bed in data.dorm][1:]
    assert data.dorm[0].name == DEEP[0]
    assert solver._resting_tier(candidate).name == "STANDBY"


def test_normal_low_gets_last_spare_bed_before_candidate(solver):
    occupy_beds(solver, "high")
    data = solver.op_data
    normal = data.operators[DEEP[1]]
    normal.resting_priority = "low"
    data.config.resting_standby.remove(normal.name)
    room, index = data.dorm[1].position
    names = ["Current"] * 5
    names[index] = "Free"
    apply_plan(solver, {room: names})
    beds = data.assign_dorm_group(DEEP)
    assert {bed.name for bed in beds} == {DEEP[0], DEEP[1]}
    assert data.operators[DEEP[2]].resting_priority == "standby"


def test_priority_rearrangement_preserves_explicit_candidates(solver):
    before = solver.op_data.groups["深海"].copy()
    solver.rearrange_resting_priority("深海")
    assert solver.op_data.groups["深海"] == before
    assert all(
        solver.op_data.operators[name].resting_priority == "standby"
        for name in DEEP[1:]
    )
    assert solver.op_data.operators[DEEP[0]].resting_priority == "high"


def test_normal_low_controls_return_before_candidate_when_no_high_member(solver):
    data = solver.op_data
    data.operators[DEEP[0]].resting_priority = "low"
    shift_off(solver)
    now = datetime.now()
    for bed in data.dorm:
        if bed.name in DEEP:
            bed.time = now + (
                timedelta(hours=8) if bed.name == DEEP[0] else timedelta(minutes=10)
            )
    tasks = plan_metadata(data, [])
    back = next(task for task in tasks if DEEP[0] in task.plan.get("central", []))
    assert back.time > now + timedelta(hours=7)


def test_normal_low_precedes_candidate_in_resting_and_dorm_order(solver):
    data = solver.op_data
    data.operators[DEEP[1]].resting_priority = "low"
    data.config.resting_standby.remove(DEEP[1])
    data.operators[DEEP[1]].mood = 20
    # 高于默认 9 点急救线，仍保持候补层级。
    data.operators[DEEP[2]].mood = 10
    assert solver._resting_tier(data.operators[DEEP[1]]) < solver._resting_tier(
        data.operators[DEEP[2]]
    )
    shift_off(solver)
    names = [bed.name for bed in data.ordered_dorms()]
    assert names.index(DEEP[1]) < names.index(DEEP[2])


def test_candidate_config_round_trip_and_backup_merge(solver, monkeypatch):
    raw = {
        "plan1": {
            room: {
                "plans": [
                    {
                        "agent": slot.agent,
                        "group": slot.group,
                        "replacement": slot.replacement,
                    }
                    for slot in slots
                ]
            }
            for room, slots in solver.global_plan["default_plan"].plan.items()
        },
        "conf": {"resting_priority": DEEP[1]},
        "backup_plans": [{"conf": {"resting_standby": DEEP[2]}}],
    }
    old = PlanModel(**raw)
    assert old.conf.resting_standby == ""
    assert old.conf.resting_priority_replacement == ""
    assert old.conf.free_room_exclusions == ""
    old.conf.free_room_exclusions = OTHER_COVERS[0]
    old.backup_plans[0].conf.free_room_exclusions = ",".join(OTHER_COVERS[:2])
    old.conf.resting_priority_replacement = OTHER_COVERS[0]
    old.backup_plans[0].conf.resting_priority_replacement = ",".join(OTHER_COVERS[:2])
    old.conf.resting_standby = DEEP[1]
    loaded = PlanModel.model_validate_json(old.model_dump_json())
    monkeypatch.setattr(config, "plan", loaded)
    solver.global_plan = build_global_plan()
    assert solver.initialize_operators() is None
    assert (
        resting_tier(solver.op_data, OTHER_COVERS[0])
        == RestingTier.PRIORITY_REPLACEMENT
    )
    assert resting_tier(solver.op_data, OTHER_COVERS[1]) == RestingTier.REPLACEMENT
    assert solver.op_data.operators[DEEP[1]].resting_priority == "standby"
    assert solver.op_data.operators[DEEP[2]].resting_priority == "high"
    assert solver.op_data.swap_plan([True], refresh=True) is None
    assert (
        resting_tier(solver.op_data, OTHER_COVERS[1])
        == RestingTier.PRIORITY_REPLACEMENT
    )
    assert solver.op_data.config.resting_priority_replacement == OTHER_COVERS[:2]
    assert solver.op_data.config.free_room_exclusions == OTHER_COVERS[:2]
    assert solver.op_data.operators[DEEP[2]].resting_priority == "standby"
    assert solver.op_data.swap_plan([False], refresh=True) is None
    assert solver.op_data.config.free_room_exclusions == [OTHER_COVERS[0]]
    assert resting_tier(solver.op_data, OTHER_COVERS[1]) == RestingTier.REPLACEMENT
    assert solver.op_data.operators[DEEP[2]].resting_priority == "high"
