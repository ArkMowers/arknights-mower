"""加工名单不改写排班身份；未排班加工干员自然属于空闲层级。"""

import sys
from datetime import datetime, timedelta
from unittest.mock import MagicMock

import pytest

sys.modules.setdefault("arknights_mower.utils.skland", MagicMock())

from arknights_mower.solvers.base_schedule import BaseSchedulerSolver  # noqa: E402
from arknights_mower.utils import config  # noqa: E402
from arknights_mower.utils.operators import Operator  # noqa: E402
from arknights_mower.utils.plan import Plan, PlanConfig, Room  # noqa: E402
from arknights_mower.utils.resting_priority import RestingTier  # noqa: E402
from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes  # noqa: E402


@pytest.fixture
def dorm_solver(monkeypatch):
    monkeypatch.setattr(config, "conf", config.Conf())
    config.conf.fodder_operators = []
    config.conf.t5_operators = []
    config.conf.book_operators = []
    config.conf.workshop_manual_backup = None
    config.conf.enable_mastery = False
    solver = object.__new__(BaseSchedulerSolver)
    solver.global_plan = {
        "default_plan": Plan(
            {
                "meeting": [Room("伊芙利特", "", ["红", "陈"])],
                "dormitory_1": [
                    Room(name, "", [])
                    for name in ["塑心", "冰酿", "Free", "Free", "Free"]
                ],
            },
            PlanConfig("", "", ""),
        ),
        "backup_plans": [],
    }
    solver.initialize_operators()
    solver.tasks = []
    solver.plan_metadata = MagicMock()
    for name in ["空爆", "红", "陈", "银灰", "伊内丝", "年"]:
        solver.op_data.add(Operator(name, "", mood=5))
        solver.op_data.operators[name].time_stamp = datetime.now()
    for name, index in [("银灰", 2), ("伊内丝", 4)]:
        op = solver.op_data.operators[name]
        op.operator_type = "high"
        op.resting_priority = "high"
        occupy(solver, name, index)
    return solver


def occupy(solver, name, index):
    op = solver.op_data.operators[name]
    op.current_room = "dormitory_1"
    op.current_index = index
    slot = next(d for d in solver.op_data.dorm if d.position[1] == index)
    slot.name = name
    slot.time = datetime.now() + timedelta(hours=4)
    return slot


@pytest.mark.parametrize(
    "mood,allowed", [(0, True), (19.2, True), (19.21, False), (22, False), (24, False)]
)
def test_replacement_identity_can_take_lower_crafter_bed(dorm_solver, mood, allowed):
    occupy(dorm_solver, "空爆", 3)
    dorm_solver.op_data.operators["红"].mood = mood
    result = dorm_solver.op_data.assign_dorm("红")
    assert (result is not None) == allowed
    assert next(d for d in dorm_solver.op_data.dorm if d.position[1] == 3).name == (
        "红" if allowed else "空爆"
    )


def test_regular_low_priority_main_operator_can_also_take_crafter_bed(dorm_solver):
    occupy(dorm_solver, "空爆", 3)
    op = dorm_solver.op_data.operators["红"]
    op.operator_type = "high"
    op.resting_priority = "low"
    assert dorm_solver.op_data.assign_dorm("红").name == "红"


def test_crafters_never_displace_resting_ordinary_replacements(dorm_solver):
    occupy(dorm_solver, "红", 3)
    assert dorm_solver.op_data.assign_dorm("空爆") is None


def test_crafters_do_not_evict_each_other(dorm_solver):
    config.conf.t5_operators = ["年"]
    occupy(dorm_solver, "空爆", 3)
    assert dorm_solver.op_data.assign_dorm("年") is None


@pytest.mark.parametrize("free_room", [False, True])
def test_vacancy_fill_allocates_last_free_slot_to_regular_replacement_first(
    dorm_solver, free_room
):
    dorm_solver.op_data.config.free_room = free_room
    crafter = dorm_solver.op_data.operators["空爆"]
    replacement = dorm_solver.op_data.operators["红"]
    crafter.mood = 0
    replacement.mood = 5
    dorm_solver.total_agent = [crafter, replacement]
    dorm_solver.resting()
    assert next(d for d in dorm_solver.op_data.dorm if d.position[1] == 3).name == ""
    assert dorm_solver._fill_empty_dorms(primary_planned=True)
    assert len(dorm_solver.tasks) == 1
    assert dorm_solver.tasks[0].type == TaskTypes.FILL_DORM
    assert dorm_solver.tasks[0].plan["dormitory_1"][3] == "红"


@pytest.mark.parametrize("free_room", [False, True])
def test_crafter_uses_spare_slot_when_replacements_are_full(dorm_solver, free_room):
    dorm_solver.op_data.config.free_room = free_room
    crafter = dorm_solver.op_data.operators["空爆"]
    replacement = dorm_solver.op_data.operators["红"]
    crafter.mood = 0
    replacement.mood = 24
    dorm_solver.op_data.operators["陈"].mood = 24
    dorm_solver.total_agent = [crafter, replacement]
    dorm_solver.resting()
    assert dorm_solver._fill_empty_dorms(primary_planned=True)
    assert len(dorm_solver.tasks) == 1
    assert dorm_solver.tasks[0].type == TaskTypes.FILL_DORM
    assert dorm_solver.tasks[0].plan["dormitory_1"][3] == "空爆"


def test_workshop_lists_do_not_lower_scheduled_main(dorm_solver):
    op = dorm_solver.op_data.operators["年"]
    op.operator_type = "high"
    op.resting_priority = "high"
    config.conf.t5_operators = ["年"]
    assert dorm_solver._resting_tier(op) == RestingTier.MAIN


def test_workshop_lists_do_not_lower_scheduled_replacement(dorm_solver):
    config.conf.fodder_operators = ["空爆"]
    dorm_solver.op_data.plan["meeting"][0].replacement.append("空爆")
    assert (
        dorm_solver._resting_tier(dorm_solver.op_data.operators["空爆"])
        == RestingTier.REPLACEMENT
    )


def test_unplanned_workshop_operator_is_idle(dorm_solver):
    config.conf.book_operators = ["空爆"]
    assert (
        dorm_solver._resting_tier(dorm_solver.op_data.operators["空爆"])
        == RestingTier.IDLE
    )


def test_scheduled_main_bed_counts_as_protected_high_resting(dorm_solver):
    before = dorm_solver.op_data.available_free("low")
    op = dorm_solver.op_data.operators["空爆"]
    op.operator_type = "high"
    op.resting_priority = "high"
    config.conf.fodder_operators = ["空爆"]
    occupy(dorm_solver, "空爆", 3)
    assert dorm_solver.op_data.available_free("low") == before - 1
    assert dorm_solver.op_data.active_high_resting_count() == 3
    assert dorm_solver.op_data.assign_dorm("红") is None


@pytest.mark.parametrize("mood,expected", [(19.2, "红"), (19.21, "空爆"), (24, "空爆")])
def test_free_placeholder_requires_replacement_below_takeover_threshold(
    dorm_solver, mood, expected
):
    occupy(dorm_solver, "空爆", 3)
    for name in ["红", "陈", "年"]:
        dorm_solver.op_data.operators[name].mood = mood if name == "红" else 24
    agents = ["塑心", "冰酿", "银灰", "Free", "伊内丝"]
    dorm_solver.task = SchedulerTask(
        task_plan={"dormitory_1": agents}, task_type=TaskTypes.FILL_DORM
    )
    dorm_solver.preserve_resting_crafters(agents, "dormitory_1")
    assert agents[3] == expected


def test_each_recovering_replacement_can_take_one_lower_crafter_bed(dorm_solver):
    config.conf.t5_operators = ["年"]
    occupy(dorm_solver, "空爆", 3)
    dorm_solver.op_data.operators["伊内丝"].current_room = ""
    occupy(dorm_solver, "年", 4)
    dorm_solver.op_data.operators["红"].mood = 18
    dorm_solver.op_data.operators["陈"].mood = 19.2
    agents = ["塑心", "冰酿", "银灰", "Free", "Free"]
    dorm_solver.task = SchedulerTask(
        task_plan={"dormitory_1": agents}, task_type=TaskTypes.FILL_DORM
    )
    dorm_solver.preserve_resting_crafters(agents, "dormitory_1")
    assert agents[3:] == ["红", "陈"]


def test_replacement_identity_controls_bed_allocation_and_ui_selection(dorm_solver):
    dorm_solver.op_data.plan["meeting"][0].replacement.append("空爆")
    config.conf.fodder_operators = ["空爆"]
    occupy(dorm_solver, "空爆", 3)
    # 两人都是普通替班，同级休息者不互踢。
    assert dorm_solver.op_data.assign_dorm("红") is None
    agents = ["塑心", "冰酿", "银灰", "Free", "伊内丝"]
    dorm_solver.task = SchedulerTask(
        task_plan={"dormitory_1": agents}, task_type=TaskTypes.FILL_DORM
    )
    dorm_solver.preserve_resting_crafters(agents, "dormitory_1")
    assert agents[3] == "空爆"
    # 实际 Free 选人也按普通替班层级与心情排序。
    dorm_solver.op_data.operators["空爆"].current_room = ""
    agents[3] = "Free"
    assert "空爆" in dorm_solver.get_free_list(agents)
    free_list = dorm_solver.get_free_list(["塑心", "冰酿", "银灰", "Free", "伊内丝"])
    assert free_list.index("红") < free_list.index("空爆")
    assert dorm_solver._resting_tier(
        dorm_solver.op_data.operators["空爆"]
    ) == dorm_solver._resting_tier(dorm_solver.op_data.operators["红"])


def test_actual_free_placeholder_prefers_replacement_over_lower_mood_idle(dorm_solver):
    dorm_solver.op_data.operators["红"].mood = 20
    dorm_solver.op_data.operators["陈"].mood = 23
    dorm_solver.op_data.operators["空爆"].mood = 0
    agents = ["塑心", "冰酿", "银灰", "Free", "伊内丝"]
    dorm_solver.task = SchedulerTask(
        task_plan={"dormitory_1": agents}, task_type=TaskTypes.FILL_DORM
    )
    dorm_solver.preserve_resting_crafters(agents, "dormitory_1")
    assert agents[3] == "红"
