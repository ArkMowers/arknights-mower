"""Correction prefers replacements and recalls operators when none are available."""

import sys
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

sys.modules.setdefault("arknights_mower.utils.skland", MagicMock())

from arknights_mower.solvers.base_schedule import BaseSchedulerSolver  # noqa: E402
from arknights_mower.utils.operators import Dormitory, Operator, Operators  # noqa: E402
from arknights_mower.utils.plan import Plan, PlanConfig, Room  # noqa: E402
from arknights_mower.utils.resting_correction import (  # noqa: E402
    prefer_resting_replacements,
    reconsider_low_mood_replacements,
)


@pytest.fixture
def solver():
    data = Operators(
        {
            "default_plan": Plan({}, PlanConfig("", "", "")),
            "backup_plans": [],
        }
    )
    data.plan = {
        "central": [Room("歌蕾蒂娅", "深海", ["薇薇安娜"])],
        "room_2_2": [Room("引星棘刺", "自动化", ["淬羽赫默"])],
        "room_3_2": [Room("清流", "", ["砾"]), Room("温蒂", "自动化", ["多萝西"])],
        "room_3_3": [
            Room("斯卡蒂", "深海", ["多萝西"]),
            Room("幽灵鲨", "深海", ["淬羽赫默"]),
        ],
        "dormitory_1": [Room("Free", "", [])],
        "train": [Room("逻各斯", "", ["赫默"])],
    }
    data.groups = {
        "深海": ["歌蕾蒂娅", "斯卡蒂", "幽灵鲨"],
        "自动化": ["引星棘刺", "温蒂"],
    }
    data.operators = {}
    for room, slots in data.plan.items():
        for index, slot in enumerate(slots):
            if slot.agent == "Free":
                continue
            data.operators[slot.agent] = Operator(
                slot.agent,
                room,
                index=index,
                group=slot.group,
                replacement=slot.replacement,
                operator_type="high",
                time_stamp=datetime.now(),
            )
    for name in ("薇薇安娜", "淬羽赫默", "多萝西", "归溟幽灵鲨", "砾", "赫默"):
        data.operators[name] = Operator(name, "", time_stamp=datetime.now())
    actual = {
        "central": ["薇薇安娜"],
        "room_3_3": ["引星棘刺", "温蒂"],
        "room_3_2": ["多萝西", "淬羽赫默"],
        "dormitory_1": ["歌蕾蒂娅"],
        "train": ["归溟幽灵鲨"],
    }
    for room, names in actual.items():
        for index, name in enumerate(names):
            data.operators[name].current_room = room
            data.operators[name].current_index = index
    data.operators["歌蕾蒂娅"].mood = 0
    data.dorm = [
        Dormitory(("dormitory_1", 0), "歌蕾蒂娅", datetime.now() + timedelta(hours=7))
    ]
    instance = object.__new__(BaseSchedulerSolver)
    instance.op_data, instance.tasks = data, []
    instance.find_next_task = MagicMock(return_value=None)
    instance.enter_room = MagicMock(
        side_effect=AssertionError("unexpected device read")
    )
    instance._suppress_train_correction = lambda plan: plan.pop("train", None)
    return instance


def apply_plan(solver, plan):
    """Apply confirmed placements to the cache without operating a device."""
    for room, names in plan.items():
        for index, name in enumerate(names):
            if name in ("Current", "Free"):
                continue
            for op in solver.op_data.operators.values():
                if op.current_room == room and op.current_index == index:
                    op.current_room, op.current_index = "", -1
            op = solver.op_data.operators[name]
            op.current_room, op.current_index = room, index


def test_backup_room_change_converges_using_replacements(solver, monkeypatch):
    monkeypatch.setattr(
        "arknights_mower.solvers.base_schedule._is_mastery_busy", lambda name: False
    )
    assert solver.agent_get_mood() == "self_correction"
    plan = solver.tasks.pop().plan
    assert plan["room_3_3"] == ["多萝西", "淬羽赫默"]
    assert plan["room_3_2"] == ["清流", "温蒂"]
    assert plan["room_2_2"] == ["引星棘刺"]
    assert "central" not in plan
    apply_plan(solver, plan)
    for _ in range(3):
        assert solver.agent_get_mood() is None
        assert solver.tasks == []
    assert solver.op_data.operators["歌蕾蒂娅"].current_room == "dormitory_1"
    solver.enter_room.assert_not_called()


def test_partial_group_at_work_recalls_whole_group_even_without_other_errors(solver):
    apply_plan(
        solver,
        {
            "room_2_2": ["引星棘刺"],
            "room_3_2": ["清流", "温蒂"],
            "room_3_3": ["斯卡蒂", "幽灵鲨"],
        },
    )
    apply_plan(solver, {"train": ["逻各斯"]})
    assert solver.agent_get_mood(read_rooms=False) == "self_correction"
    plan = solver.tasks.pop().plan
    assert plan == {"central": ["歌蕾蒂娅"]}
    assert solver.op_data.operators["歌蕾蒂娅"].mood == 0
    apply_plan(solver, plan)
    assert solver.agent_get_mood(skip_dorm=True, read_rooms=False) is None
    assert solver.tasks == []


@pytest.mark.parametrize("configured_slots", [0, 1])
@pytest.mark.parametrize("trainee_present", [False, True])
def test_correction_leaves_unconfigured_training_slot_alone(
    solver, configured_slots, trainee_present
):
    solver.op_data.plan["train"] = solver.op_data.plan["train"][:configured_slots]
    if not configured_slots:
        del solver.op_data.operators["逻各斯"]
    if trainee_present:
        trainee = Operator("号角", "", time_stamp=datetime.now())
        trainee.current_room, trainee.current_index = "train", 1
        solver.op_data.operators[trainee.name] = trainee
    # 不依赖专精保护抑制纠错，也不得为用户未配置的训练位生成安排。
    solver._suppress_train_correction = lambda plan: None
    solver.agent_get_mood()
    for task in solver.tasks:
        if configured_slots:
            assert task.plan.get("train", ["逻各斯"]) == ["逻各斯"]
        else:
            assert "train" not in task.plan
    if trainee_present:
        assert solver.op_data.operators["号角"].current_room == "train"


def test_completed_rest_allows_normal_group_return(solver):
    solver.op_data.dorm[0].time = datetime.now() - timedelta(seconds=1)
    solver.op_data.operators["歌蕾蒂娅"].mood = 24
    solver.agent_get_mood()
    first = solver.tasks.pop().plan
    apply_plan(solver, first)
    if "central" not in first:
        solver.agent_get_mood()
        first = solver.tasks.pop().plan
    assert first["central"] == ["歌蕾蒂娅"]


def test_replacements_in_other_working_rooms_are_not_taken(solver):
    plan = {"room_3_3": ["斯卡蒂", "幽灵鲨"]}
    busy = MagicMock(return_value=False)
    prefer_resting_replacements(solver.op_data, plan, busy)
    assert plan == {"room_3_3": ["斯卡蒂", "幽灵鲨"], "central": ["歌蕾蒂娅"]}
    busy.assert_not_called()


def test_cancelled_recall_keeps_its_bed_and_unrelated_corrections(solver):
    data = solver.op_data
    for _ in range(2):
        plan = {
            "central": ["歌蕾蒂娅"],
            "dormitory_1": ["Free"],
            "room_3_2": ["清流", "Current"],
        }
        prefer_resting_replacements(data, plan, lambda _: False)
        assert plan == {"room_3_2": ["清流", "Current"]}
    data.operators["薇薇安娜"].current_room = "contact"
    plan = {"central": ["歌蕾蒂娅"], "dormitory_1": ["Free"]}
    prefer_resting_replacements(data, plan, lambda _: False)
    assert plan["central"] == ["歌蕾蒂娅"] and plan["dormitory_1"] == ["Free"]


def test_shared_replacement_is_assigned_only_once(solver):
    data = solver.op_data
    data.operators["多萝西"].current_room = ""
    data.operators["幽灵鲨"].replacement = ["多萝西"]
    plan = {"room_3_3": ["斯卡蒂", "幽灵鲨"]}
    busy = MagicMock(return_value=False)
    prefer_resting_replacements(data, plan, busy)
    assert plan == {"room_3_3": ["斯卡蒂", "幽灵鲨"], "central": ["歌蕾蒂娅"]}
    busy.assert_called_once_with("多萝西")


def test_mastery_busy_replacement_is_not_used_and_checked_once(solver):
    data = solver.op_data
    data.operators["多萝西"].current_room = ""
    data.operators["幽灵鲨"].replacement = ["多萝西"]
    plan = {"room_3_3": ["斯卡蒂", "幽灵鲨"]}
    busy = MagicMock(return_value=True)
    prefer_resting_replacements(data, plan, busy)
    assert plan == {"room_3_3": ["斯卡蒂", "幽灵鲨"], "central": ["歌蕾蒂娅"]}
    busy.assert_called_once_with("多萝西")


def test_replacement_reserved_by_another_correction_is_not_reused(solver):
    data = solver.op_data
    data.operators["多萝西"].current_room = ""
    plan = {"room_3_2": ["Current", "多萝西"], "room_3_3": ["斯卡蒂", "幽灵鲨"]}
    prefer_resting_replacements(data, plan, MagicMock(return_value=False))
    assert plan == {
        "room_3_2": ["Current", "多萝西"],
        "room_3_3": ["斯卡蒂", "幽灵鲨"],
        "central": ["歌蕾蒂娅"],
    }


def test_correctly_placed_replacement_is_not_stolen_for_another_slot(solver):
    data = solver.op_data
    apply_plan(solver, {"room_3_3": ["多萝西", "Current"]})
    data.operators["幽灵鲨"].replacement = ["多萝西"]
    plan = {"room_3_3": ["Current", "幽灵鲨"]}
    prefer_resting_replacements(data, plan, MagicMock(return_value=False))
    assert plan == {"room_3_3": ["斯卡蒂", "幽灵鲨"], "central": ["歌蕾蒂娅"]}


@pytest.mark.parametrize("end", [None, "future"])
def test_individual_rest_is_also_protected(solver, end):
    data = solver.op_data
    data.operators["歌蕾蒂娅"].group = ""
    data.dorm[0].time = None if end is None else datetime.now() + timedelta(hours=1)
    # A missing bed deadline still has valid cached mood and an actual dorm slot.
    plan = {"central": ["歌蕾蒂娅"]}
    prefer_resting_replacements(data, plan, MagicMock(return_value=False))
    assert plan == {}


def test_zero_mood_workaholic_does_not_block_group_correction(solver):
    data = solver.op_data
    data.operators["歌蕾蒂娅"].workaholic = True
    plan = {"room_3_3": ["斯卡蒂", "幽灵鲨"]}
    prefer_resting_replacements(data, plan, MagicMock(return_value=False))
    assert plan == {"room_3_3": ["斯卡蒂", "幽灵鲨"]}


def test_temporary_trade_operator_is_replaced_by_regular_cover(solver):
    data = solver.op_data
    data.operators["但书"] = Operator("但书", "", time_stamp=datetime.now())
    data.operators["斯卡蒂"].replacement = ["但书", "多萝西"]
    data.operators["多萝西"].current_room = ""
    apply_plan(solver, {"room_3_3": ["但书", "Current"]})
    plan = {"room_3_3": ["斯卡蒂", "Current"]}
    prefer_resting_replacements(data, plan, MagicMock(return_value=False))
    assert plan == {"room_3_3": ["多萝西", "Current"]}


def test_no_available_replacement_allows_group_correction_to_recall(solver):
    apply_plan(
        solver,
        {
            "room_2_2": ["引星棘刺"],
            "room_3_2": ["清流", "温蒂"],
            "room_3_3": ["斯卡蒂", "幽灵鲨"],
        },
    )
    # The only cover is working elsewhere and this correction does not free her.
    solver.op_data.operators["薇薇安娜"].current_room = "contact"
    assert solver.agent_get_mood() == "self_correction"
    plan = solver.tasks.pop().plan
    assert plan == {"central": ["歌蕾蒂娅"]}
    assert solver.op_data.operators["歌蕾蒂娅"].mood == 0
    apply_plan(solver, plan)
    assert solver.agent_get_mood(skip_dorm=True) is None
    assert solver.tasks == []
    solver.enter_room.assert_not_called()


def test_correction_outside_planned_slot_is_not_silently_removed(solver):
    apply_plan(solver, {"room_3_2": ["清流", "温蒂"]})
    plan = {"room_3_2": ["斯卡蒂", "Current"]}
    prefer_resting_replacements(solver.op_data, plan, MagicMock(return_value=False))
    assert plan == {"room_3_2": ["斯卡蒂", "Current"]}


@pytest.mark.parametrize("cached", [False, True])
def test_idle_group_member_does_not_force_recovering_peers_to_return(solver, cached):
    """空闲成员缺少实读时保留同组休息，默认心情不构成召回依据。"""
    apply_plan(
        solver,
        {
            "room_2_2": ["引星棘刺"],
            "room_3_2": ["清流", "温蒂"],
            "room_3_3": ["多萝西", "淬羽赫默"],
            "train": ["逻各斯"],
        },
    )
    idle = solver.op_data.operators["斯卡蒂"]
    idle.time_stamp = datetime.now() if cached else None
    assert idle.mood == 24 and idle.current_room == ""
    plan = solver.agent_get_mood(read_rooms=False, return_plan=True)
    assert plan == {}
    assert idle.time_stamp is not None if cached else idle.time_stamp is None
    solver.enter_room.assert_not_called()


def test_correction_prefers_cached_healthy_cover(solver):
    data = solver.op_data
    data.operators["斯卡蒂"].replacement = ["多萝西", "砾"]
    data.operators["多萝西"].current_room = ""
    data.operators["多萝西"].mood = 0
    plan = {"room_3_3": ["斯卡蒂", "Current"]}
    prefer_resting_replacements(data, plan, MagicMock(return_value=False))
    assert plan == {"room_3_3": ["砾", "Current"]}
    solver.enter_room.assert_not_called()


@pytest.mark.parametrize("zero_mood_work", [False, True])
def test_correction_preserves_rest_with_exempt_zero_mood_cover(solver, zero_mood_work):
    data = solver.op_data
    owner = data.operators["斯卡蒂"]
    owner.replacement = ["多萝西", "砾"] if zero_mood_work else ["多萝西"]
    data.operators["多萝西"].current_room = ""
    data.operators["多萝西"].mood = 0
    if zero_mood_work:
        data.config.workaholic = ["多萝西"]
    plan = {"room_3_3": ["斯卡蒂", "Current"]}

    prefer_resting_replacements(data, plan, MagicMock(return_value=False))

    assert plan == {"room_3_3": ["多萝西", "Current"]}
    assert data.operators["歌蕾蒂娅"].is_resting()


@pytest.mark.parametrize(
    "moods,expected",
    [
        ([6, 12, 20], [0, 1, 2]),
        ([0, 12, 20], [1, 2, 0]),
        ([0, 0, 20], [2, 0, 1]),
        ([6, None, 20], [0, 1, 2]),
        ([None, 12, 20], [0, 1, 2]),
    ],
)
def test_work_replacement_preserves_configured_priority(
    solver, monkeypatch, moods, expected
):
    from arknights_mower.utils import config

    monkeypatch.setattr(config.conf, "rescue_threshold", 0.75)
    data = solver.op_data
    op = data.operators["斯卡蒂"]
    names = ["多萝西", "砾", "淬羽赫默"]
    op.replacement = names.copy()
    for name, mood in zip(names, moods):
        data.operators[name].mood = mood if mood is not None else 24
        data.operators[name].time_stamp = datetime.now() if mood is not None else None
    assert data.replacement_candidates(op) == [names[index] for index in expected]
    assert op.replacement == names


def test_work_replacement_uses_own_mood_limits(solver):
    data = solver.op_data
    op = data.operators["斯卡蒂"]
    op.replacement = ["多萝西", "砾"]
    cover = data.operators["多萝西"]
    cover.time_stamp = datetime.now()
    cover.lower_limit, cover.upper_limit, cover.mood = 12, 24, 15
    assert data.replacement_candidates(op) == ["多萝西", "砾"]
    cover.mood = 12
    assert data.replacement_candidates(op) == ["砾", "多萝西"]


def test_work_replacement_accepts_measured_mood_above_recovery_upper_limit(solver):
    data = solver.op_data
    op = data.operators["斯卡蒂"]
    op.replacement = ["多萝西", "砾"]
    data.config = PlanConfig(
        "",
        "",
        "",
        operator_mood_limits={"多萝西": {"lower": 12, "upper": 16}},
    )
    data.init_mood_limit()

    cover = data.operators["多萝西"]
    cover.mood = 17
    cover.time_stamp = datetime.now() - timedelta(hours=2)
    cover.depletion_rate = 3
    spare = data.operators["砾"]
    spare.mood = 20
    spare.time_stamp = datetime.now()

    assert cover.upper_limit == 16
    assert cover.current_mood() < cover.lower_limit
    assert data.replacement_candidates(op) == ["砾", "多萝西"]


def _redface_cover_scenario(solver, *, cover_mood=0, spare_mood=12):
    """The primary is recovering and the current legal cover has run out of mood."""
    data = solver.op_data
    original = data.operators["歌蕾蒂娅"]
    original.replacement = ["薇薇安娜", "赫默"]
    data.plan["central"][0].replacement = original.replacement.copy()
    cover = data.operators["薇薇安娜"]
    cover.mood = cover_mood
    cover.time_stamp = datetime.now()
    spare = data.operators["赫默"]
    spare.mood = spare_mood
    spare.time_stamp = datetime.now()
    return data, cover, spare


def test_redface_legal_cover_rechecks_other_configured_replacements(solver):
    data, cover, spare = _redface_cover_scenario(solver)
    plan = {}
    reconsider_low_mood_replacements(data, plan, MagicMock(return_value=False))
    assert plan == {"central": ["赫默"]}
    assert cover.current_room == "central"  # planning never directly moves an operator
    assert data.operators["歌蕾蒂娅"].is_resting()
    solver.enter_room.assert_not_called()


def test_zero_mood_working_cover_is_not_rotated_for_mood(solver):
    data, cover, _ = _redface_cover_scenario(solver)
    data.config.workaholic = [cover.name]
    plan = {}

    reconsider_low_mood_replacements(data, plan, MagicMock(return_value=False))

    assert plan == {}
    assert cover.current_room == "central"


@pytest.mark.parametrize(
    "cover_mood,moods,expected",
    [
        (0, [1, 15], "赫默"),
        (0, [1, 5], "赫默"),
        (0, [5, 1], "赫默"),
        (0, [15, 20], "赫默"),
        (5, [1, 5], None),  # 当前替班未用尽，不因后面的候补更满而提前更换。
    ],
)
def test_redface_recheck_preserves_configured_priority(
    solver, monkeypatch, cover_mood, moods, expected
):
    from arknights_mower.utils import config

    monkeypatch.setattr(config.conf, "rescue_threshold", 0.75)
    data, _, _ = _redface_cover_scenario(solver, cover_mood=cover_mood)
    owner = data.operators["歌蕾蒂娅"]
    owner.rest_in_full = True
    names = ["薇薇安娜", "赫默", "砾"]
    owner.replacement = names.copy()
    data.plan["central"][0].replacement = names.copy()
    for name, mood in zip(names[1:], moods):
        data.operators[name].mood = mood

    plan = {}
    reconsider_low_mood_replacements(data, plan, MagicMock(return_value=False))

    assert plan == ({"central": [expected]} if expected else {})
    assert owner.is_resting() and owner.mood == 0
    assert owner.replacement == names
    assert data.plan["central"][0].replacement == names
    solver.enter_room.assert_not_called()


@pytest.mark.parametrize("unavailable", ["working", "reserved", "busy", "rest_in_full"])
def test_redface_recheck_skips_unavailable_best_candidate(solver, unavailable):
    data, _, _ = _redface_cover_scenario(solver, spare_mood=3)
    owner = data.operators["歌蕾蒂娅"]
    owner.replacement.append("砾")
    data.plan["central"][0].replacement = owner.replacement.copy()
    best = data.operators["砾"]
    best.mood = 15
    if unavailable == "working":
        best.current_room = "meeting"
    elif unavailable == "reserved":
        data.reserved_product_replacements = {best.name}
    elif unavailable == "rest_in_full":
        best.current_room = "dormitory_2"
        best.rest_in_full = True
    busy = MagicMock(side_effect=lambda name: unavailable == "busy" and name == "砾")

    plan = {}
    reconsider_low_mood_replacements(data, plan, busy)

    assert plan == {"central": ["赫默"]}


def test_redface_recheck_accepts_measured_mood_above_recovery_upper_limit(solver):
    data, cover, spare = _redface_cover_scenario(solver, cover_mood=17, spare_mood=17)
    cover.lower_limit, cover.upper_limit = 12, 16
    cover.time_stamp = datetime.now() - timedelta(hours=2)
    cover.depletion_rate = 3
    spare.lower_limit, spare.upper_limit = 12, 16
    plan = {}

    reconsider_low_mood_replacements(data, plan, MagicMock(return_value=False))

    assert cover.current_mood() < cover.lower_limit
    assert spare.mood > spare.upper_limit
    assert plan == {"central": ["赫默"]}


@pytest.mark.parametrize("read_rooms", [True, False])
def test_redface_recheck_runs_only_after_live_read_in_experimental_mode(
    solver, monkeypatch, read_rooms
):
    monkeypatch.setattr(
        "arknights_mower.solvers.base_schedule._is_mastery_busy", lambda name: False
    )
    apply_plan(solver, solver.agent_get_mood(read_rooms=False, return_plan=True))
    data, _, spare = _redface_cover_scenario(solver, spare_mood=0)
    owner = data.operators["歌蕾蒂娅"]
    owner.rest_in_full = True
    owner.replacement.append("砾")
    data.plan["central"][0].replacement = owner.replacement.copy()
    data.operators["砾"].mood = 15
    solver._read_agent_mood = MagicMock()

    plan = solver.agent_get_mood(read_rooms=read_rooms, return_plan=True)

    assert plan == ({"central": ["砾"]} if (read_rooms) else {})
    assert solver._read_agent_mood.call_count == int(read_rooms)
    assert owner.is_resting()
    assert spare.current_room == ""


@pytest.mark.parametrize("reason", ["not_configured", "busy", "working", "same_mood"])
def test_redface_cover_remains_when_other_candidate_unavailable(solver, reason):
    data, cover, spare = _redface_cover_scenario(solver)
    if reason == "not_configured":
        data.plan["central"][0].replacement = [cover.name]
        data.operators["歌蕾蒂娅"].replacement = [cover.name]
    if reason == "working":
        spare.current_room = "room_1_1"
    if reason == "same_mood":
        spare.mood = cover.mood
    plan = {}
    busy = MagicMock(side_effect=lambda name: reason == "busy" and name == spare.name)
    reconsider_low_mood_replacements(data, plan, busy)
    assert plan == {}
    solver.enter_room.assert_not_called()


def test_redface_recheck_respects_existing_correction_and_healthy_cover(solver):
    data, cover, _ = _redface_cover_scenario(solver)
    already_planned = {"central": ["歌蕾蒂娅"]}
    reconsider_low_mood_replacements(
        data, already_planned, MagicMock(return_value=False)
    )
    assert already_planned == {"central": ["歌蕾蒂娅"]}
    cover.mood = 24
    plan = {}
    reconsider_low_mood_replacements(data, plan, MagicMock(return_value=False))
    assert plan == {}


def test_low_mood_recheck_ignores_partial_plan_room_without_replacement(solver):
    """Temporary room snapshots in other correction paths may omit replacements."""
    data, _, _ = _redface_cover_scenario(solver)
    data.plan["central"][0] = SimpleNamespace(agent="歌蕾蒂娅")
    plan = {}
    reconsider_low_mood_replacements(data, plan, MagicMock(return_value=False))
    assert plan == {}
    solver.enter_room.assert_not_called()
