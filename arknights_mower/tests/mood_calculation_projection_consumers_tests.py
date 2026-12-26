"""分床、救急周转与共享替班召回使用隔离的心情预演。"""

from copy import deepcopy
from datetime import datetime, timedelta

import pytest

from arknights_mower.tests import exhaust_replacement_tests, mass_mood_recovery_tests
from arknights_mower.tests.mood_calculation_consumers_tests import set_e0_box
from arknights_mower.utils import calculated_mood, config, emergency_recovery
from arknights_mower.utils.operators import Operator
from arknights_mower.utils.replacement_coordination import recall_can_sustain
from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes

solver = mass_mood_recovery_tests.solver
recall_solver = exhaust_replacement_tests.solver
NOW = mass_mood_recovery_tests.NOW
PRIMARY = mass_mood_recovery_tests.PRIMARY
COVERS = mass_mood_recovery_tests.COVERS


def enable(data, now, monkeypatch, *, omitted=()):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(calculated_mood, "datetime", Clock)
    data.runtime_conf = config.conf.model_copy(deep=True)
    data.runtime_conf.test_mood_calculation = True
    set_e0_box(monkeypatch, data.operators)
    for room, slots in data.plan.items():
        if room.startswith("room_"):
            for slot in slots:
                slot.facility = "manufacture"
    for name, operator in data.operators.items():
        if name not in omitted:
            data.mood_model.observe(name, operator.mood, now)
    data.calculated_mood(next(iter(data.operators)), now)


def observations(data):
    return {
        name: (op.mood, op.time_stamp, op.current_room, op.current_index)
        for name, op in data.operators.items()
    }


@pytest.mark.parametrize("resting", [False, True])
def test_return_planning_skips_unrelated_work_exhaustion(solver, monkeypatch, resting):
    from arknights_mower.utils import scheduler_task

    data = solver.op_data
    resident = data.operators[PRIMARY[0]]
    if resting:
        cover = data.operators[COVERS[0]]
        cover._current_room, cover.current_index = resident.room, resident.index
        bed = data.dorm[0]
        resident._current_room, resident.current_index = bed.position
        resident.mood = 12
        bed.name, bed.time = resident.name, None
    enable(data, NOW, monkeypatch)
    before = observations(data)

    def unexpected(operator, now=None):
        pytest.fail(f"回班规划不需要推算在岗干员{operator.name}的耗尽时间")

    monkeypatch.setattr(Operator, "predict_exhaust", unexpected)
    tasks = scheduler_task.plan_metadata(data, [], now=NOW)
    if resting:
        (task,) = tasks
        assert task.type == TaskTypes.SHIFT_ON
        assert task.plan[resident.room] == [resident.name]
        due = data.calculated_mood_deadline(resident.name, 24, NOW)
        assert task.time == due - timedelta(minutes=8)
    else:
        assert tasks == []
    assert observations(data) == before
    solver.enter_room.assert_not_called()


def test_future_native_rotation_uses_model_recovery_deadline(solver, monkeypatch):
    data = solver.op_data
    required = data.operators[PRIMARY[0]]
    resident = data.operators[PRIMARY[1]]
    cover = data.operators[COVERS[0]]
    cover._current_room, cover.current_index = resident.room, resident.index
    bed = data.dorm[0]
    resident._current_room, resident.current_index = bed.position
    resident.mood = required.mood = 12
    bed.name, bed.time = resident.name, None
    for name in COVERS[1:]:
        data.operators[name].mood = 0
    enable(data, NOW, monkeypatch)
    before = deepcopy(vars(data.mood_model)), observations(data)
    result = emergency_recovery.native_opportunity(solver, [required.name], NOW)
    # 五级宿舍基础恢复 4，E0 闪灵的「善解人意」增加 0.55；冰酿未解锁宿舍技能。
    assert result.complete and result.opportunity is not None
    assert (result.opportunity - NOW).total_seconds() == pytest.approx(12 / 4.55 * 3600)
    assert (vars(data.mood_model), observations(data)) == before
    assert bed.time is None
    solver.enter_room.assert_not_called()


@pytest.mark.parametrize("known", [False, True])
def test_future_native_task_uses_model_endurance_without_measured_rate(
    solver, monkeypatch, known
):
    data = solver.op_data
    required = data.operators[PRIMARY[0]]
    required.mood, required.depletion_rate = 12, 0
    for name in COVERS:
        data.operators[name].mood = 0
    solver.tasks = [
        SchedulerTask(
            time=NOW + timedelta(minutes=10),
            task_type=TaskTypes.SHIFT_OFF,
            task_plan={
                required.room: [COVERS[0]],
                "dormitory_1": [
                    "Current",
                    "Current",
                    required.name,
                    "Current",
                    "Current",
                ],
            },
        )
    ]
    enable(data, NOW, monkeypatch, omitted=() if known else (required.name,))
    before = deepcopy(vars(data.mood_model)), observations(data)
    result = emergency_recovery.native_opportunity(solver, [required.name], NOW)
    if known:
        assert result.complete and result.opportunity == NOW + timedelta(minutes=10)
    else:
        assert result.opportunity is None and not result.complete
    assert (vars(data.mood_model), observations(data)) == before


@pytest.mark.parametrize("blocked", [1, 2])
def test_calculated_fiammetta_charge_is_consumed_once_without_measured_write(
    solver, monkeypatch, blocked
):
    data = solver.op_data
    for name in PRIMARY[:blocked]:
        data.operators[name].mood = 0
    for name in COVERS[:blocked]:
        data.operators[name].mood = 0
    data.plan["dormitory_1"][0].agent = "菲亚梅塔"
    data.operators["冰酿"]._current_room, data.operators["冰酿"].current_index = "", -1
    data.operators["菲亚梅塔"] = Operator(
        "菲亚梅塔",
        "dormitory_1",
        index=0,
        current_room="dormitory_1",
        current_index=0,
        mood=8,
        time_stamp=NOW,
        operator_type="high",
        replacement=PRIMARY[:blocked],
    )
    solver.tasks = [
        SchedulerTask(
            time=NOW,
            task_type=TaskTypes.FIAMMETTA,
            task_plan={"dormitory_1": [target, "菲亚梅塔"]},
            meta_data=target,
        )
        for target in PRIMARY[:blocked]
    ]
    enable(data, NOW, monkeypatch)
    data.mood_model.observe("菲亚梅塔", 24, NOW)
    before = deepcopy(vars(data.mood_model)), observations(data)
    result = emergency_recovery.native_opportunity(
        solver, PRIMARY[:blocked], NOW, current_only=True
    )
    assert result.complete
    assert (result.opportunity == NOW) is (blocked == 1)
    assert (vars(data.mood_model), observations(data)) == before
    solver.enter_room.assert_not_called()


@pytest.mark.parametrize("low,unknown", [(False, False), (True, False), (False, True)])
def test_real_recall_forecast_uses_projected_model_without_rate_history(
    recall_solver, monkeypatch, low, unknown
):
    data = recall_solver.op_data
    now = datetime.now()
    if low:
        data.operators["苍苔"].mood = 1
    enable(data, now, monkeypatch, omitted=("絮雨",) if unknown else ())
    admitted = data.project_arrangements(
        [
            {
                "room_2_2": ["苍苔"],
                "contact": ["絮雨"],
                "room_3_3": ["槐琥"],
                "dormitory_1": ["Current", "Current", "机械师", "Free", "Free"],
            }
        ]
    )
    before = deepcopy(vars(data.mood_model)), observations(data)
    admitted_before = deepcopy(vars(admitted.mood_model)), observations(admitted)
    assert recall_can_sustain(
        data, admitted, ["苍苔", "絮雨"], ["机械师"], now=now
    ) is (not low and not unknown)
    assert (vars(data.mood_model), observations(data)) == before
    assert (vars(admitted.mood_model), observations(admitted)) == admitted_before


@pytest.mark.parametrize("explicit", [False, True])
def test_recall_checks_current_group_mood_without_forecasting_completion(
    recall_solver, monkeypatch, explicit
):
    from arknights_mower.utils.exhaust_replacement import plan_exhaust_support
    from arknights_mower.utils.operators import Operators

    data = recall_solver.op_data
    now = datetime.now()
    data.operators["能天使"].mood = 0
    data.operators["絮雨"].rest_in_full = explicit
    # 距回满不足一次进房的提前量，仍不能通过当前的首次提交检查。
    data.operators["絮雨"].mood = 23.99
    enable(data, now, monkeypatch)
    data.runtime_conf.group_rest_in_full_on_mood_gap = True
    deadline = Operators.calculated_mood_deadline
    queried = []

    def track(self, name, *args, **kwargs):
        queried.append(name)
        return deadline(self, name, *args, **kwargs)

    monkeypatch.setattr(Operators, "calculated_mood_deadline", track)
    plan = plan_exhaust_support(
        data,
        ["能天使"],
        lambda projected: projected.operators["苍苔"].is_working(),
        lambda name: False,
    )
    assert plan == (None if explicit else {"room_2_2": ["苍苔"], "contact": ["絮雨"]})
    assert recall_can_sustain(
        data, data, ["苍苔"], ["能天使"], urgent=True, now=now
    ) is (not explicit)
    assert not queried
    assert data.operators["苍苔"].is_resting()
    assert data.operators["絮雨"].is_resting()


def test_bed_search_only_previews_same_recall_once(recall_solver, monkeypatch):
    from arknights_mower.utils.exhaust_replacement import plan_exhaust_support

    data = recall_solver.op_data
    data.operators["能天使"].mood = 0
    enable(data, datetime.now(), monkeypatch)
    attempts = []

    def reject(projected):
        attempts.append(
            [
                name
                for name in ("苍苔", "絮雨")
                if projected.operators[name].is_working()
            ]
        )
        return False

    assert (
        plan_exhaust_support(
            data,
            ["能天使"],
            lambda projected: False,
            lambda name: False,
            recall_viability=reject,
        )
        is None
    )
    assert attempts == [["苍苔", "絮雨"]]


def test_bed_search_retries_group_after_another_recall(recall_solver, monkeypatch):
    from arknights_mower.utils.exhaust_replacement import plan_exhaust_support

    data = recall_solver.op_data.project_arrangements(
        [{"meeting": ["陈"], "dormitory_1": ["Current"] * 4 + ["能天使"]}]
    )
    for name, mood in [("苍苔", 18), ("能天使", 15), ("絮雨", 12)]:
        data.operators[name].mood = mood
    enable(data, datetime.now(), monkeypatch)

    # 单独召回感知组不满足续航，需要能天使先回班。
    plan = plan_exhaust_support(
        data,
        ["机械师"],
        lambda state: all(
            state.operators[n].is_working() for n in ("苍苔", "絮雨", "能天使")
        ),
        lambda name: False,
        recall_viability=lambda state: state.operators["能天使"].is_working(),
    )
    assert plan == {"room_2_2": ["苍苔"], "contact": ["絮雨"], "meeting": ["能天使"]}


@pytest.mark.parametrize("moods", [(18, 12), (12, 18)])
def test_recall_order_preserves_the_reserved_bed(solver, monkeypatch, moods):
    from arknights_mower.utils.exhaust_replacement import plan_exhaust_support

    residents, workers = PRIMARY[:2], PRIMARY[2:]
    data = solver.op_data.project_arrangements(
        [
            {
                "room_1_1": [COVERS[0]],
                "room_1_2": [COVERS[1]],
                "dormitory_1": ["Current", "Current", *residents, "Free"],
            }
        ],
        now=NOW,
    )
    for name, group, mood in zip(residents, ("甲", "乙"), moods):
        data.operators[name].group = group
        data.groups[group] = [name]
        data.operators[name].mood = mood
    for name, mood in zip(workers, (0, 1)):
        data.operators[name].mood = mood
    # 两张可用床中，第一张专门留给后分床的干员。
    first, second, blocked = (bed.position for bed in data.dorm)
    data.reserved_product_beds[first] = workers[1]
    enable(data, NOW, monkeypatch)
    attempts = []

    def admit(state):
        attempts.append([n for n in residents if state.operators[n].is_working()])
        beds = state.assign_dorm_group(workers, reserved_slots={blocked})
        if beds is None:
            return False
        assert {bed.position: bed.name for bed in beds} == {
            first: workers[1],
            second: workers[0],
        }
        return True

    plan = plan_exhaust_support(data, workers, admit, lambda name: False)
    assert attempts == [[], [residents[moods.index(18)]], residents]
    assert plan == {"room_1_1": [residents[0]], "room_1_2": [residents[1]]}
    assert [bed.name for bed in data.dorm] == [*residents, ""]
    assert data.reserved_product_beds == {first: workers[1]}


def test_ordinary_recall_reads_request_and_returning_group_together(
    recall_solver, monkeypatch
):
    from arknights_mower.utils.replacement_coordination import (
        ordinary_recall_mood_admissible,
    )

    data = recall_solver.op_data
    now = datetime.now()
    enable(data, now, monkeypatch)
    sync = calculated_mood.sync_model
    owners = []

    def track(owner, *args, **kwargs):
        owners.append(owner)
        return sync(owner, *args, **kwargs)

    monkeypatch.setattr(calculated_mood, "sync_model", track)
    assert ordinary_recall_mood_admissible(data, ["苍苔", "絮雨"], ["机械师"], now=now)
    assert owners == [data]
    data.mood_model.observe("机械师", 24, now)
    assert not ordinary_recall_mood_admissible(
        data, ["苍苔", "絮雨"], ["机械师"], now=now
    )
    assert owners == [data, data]


def test_dorm_snapshot_is_limited_to_owner_clock_and_scope(recall_solver, monkeypatch):
    from arknights_mower.utils.dorm_candidates import (
        dorm_candidate_mood,
        dorm_mood_snapshot,
    )

    data = recall_solver.op_data
    now = datetime.now()
    enable(data, now, monkeypatch)
    other = data.project_arrangements([], now=now)
    other.mood_model.observe("苍苔", 3, now)
    later = now + timedelta(minutes=10)
    expected = data.calculated_mood("苍苔", later)
    assert expected > 12
    with pytest.raises(RuntimeError, match="结束选床"):
        with dorm_mood_snapshot(data, now):
            assert dorm_candidate_mood(data, "苍苔") == 12
            assert dorm_candidate_mood(data, "苍苔", later) == expected
            assert dorm_candidate_mood(other, "苍苔") == 3
            with dorm_mood_snapshot(other, now):
                assert dorm_candidate_mood(other, "苍苔") == 3
            assert dorm_candidate_mood(data, "苍苔") == 12
            raise RuntimeError("结束选床")
    data.mood_model.observe("苍苔", 8, now)
    assert dorm_candidate_mood(data, "苍苔", now) == 8


def test_bed_search_shares_moods_until_the_next_attempt(recall_solver, monkeypatch):
    data = recall_solver.op_data
    now = datetime.now()
    data.operators["能天使"].mood = 0
    enable(data, now, monkeypatch)
    data = data.project_arrangements([], now=now)
    sync = calculated_mood.sync_model
    calls = []

    def track(owner, *args, **kwargs):
        calls.append(owner)
        return sync(owner, *args, **kwargs)

    monkeypatch.setattr(calculated_mood, "sync_model", track)
    names = ["能天使", "机械师"]
    assert data.assign_dorm_group(names) is None
    assert calls == [data]
    assert [bed.name for bed in data.dorm] == ["苍苔", "絮雨", ""]

    data.mood_model.observe("苍苔", 24, now)
    beds = data.assign_dorm_group(names)
    assert [bed.name for bed in beds] == names
    assert [bed.position[1] for bed in beds] == [4, 2]
    assert calls == [data, data]


def test_dorm_reorder_shares_the_projected_roster_snapshot(recall_solver, monkeypatch):
    from arknights_mower.utils.scheduler_task import prioritize_new_dorm_recovery

    data = recall_solver.op_data
    data.operators["能天使"].mood = 0
    enable(data, datetime.now(), monkeypatch)
    sync = calculated_mood.sync_model
    queries = []

    def track(owner, *args, **kwargs):
        if not kwargs.get("advance_clock", True):
            queries.append(owner.get_current_room("dormitory_1", True))
        return sync(owner, *args, **kwargs)

    monkeypatch.setattr(calculated_mood, "sync_model", track)
    plan = {"dormitory_1": ["Current"] * 4 + ["能天使"]}
    assert prioritize_new_dorm_recovery(data, deepcopy(plan)) == plan
    assert queries == [["冰酿", "闪灵", "苍苔", "絮雨", "能天使"]]
    assert data.operators["能天使"].current_room == "meeting"


def test_projection_uses_explicit_clock_and_frozen_configuration(solver, monkeypatch):
    enable(solver.op_data, NOW, monkeypatch)
    data = solver.op_data
    future = NOW + timedelta(hours=2)
    projected = data.project_arrangements(
        [], now=future, runtime_conf=data.runtime_conf.model_copy(deep=True)
    )
    assert projected.mood_model.at == future
    assert data.mood_model.at == NOW
    assert projected.operators[PRIMARY[0]].current_mood() == pytest.approx(22)
    projected.runtime_conf.rescue_threshold = 0.1
    assert data.runtime_conf.rescue_threshold == 0.75


def test_projection_never_notifies_real_clock_position_setters(solver, monkeypatch):
    from arknights_mower.utils.calculated_mood import CalculatedMood

    enable(solver.op_data, NOW, monkeypatch)
    monkeypatch.setattr(
        CalculatedMood,
        "move",
        lambda *a, **k: pytest.fail("real position notification"),
    )
    projected = solver.op_data.project_arrangements(
        [{"room_1_1": [COVERS[0]], "dormitory_1": ["Current", "Current", PRIMARY[0]]}],
        now=NOW + timedelta(minutes=5),
    )
    assert projected.mood_model.at == NOW + timedelta(minutes=5)
    assert projected.operators[PRIMARY[0]].current_room == "dormitory_1"
    assert solver.op_data.mood_model.at == NOW
    assert solver.op_data.operators[PRIMARY[0]].current_room == "room_1_1"


@pytest.mark.parametrize("calculated", [False, True])
def test_projected_admission_allocates_by_current_mood(solver, monkeypatch, calculated):
    from arknights_mower.utils.scheduler_task import prioritize_new_dorm_recovery

    data = solver.op_data
    first, second = (data.operators[name] for name in PRIMARY[:2])
    first.mood, first.time_stamp, first.depletion_rate = 19, NOW - timedelta(hours=2), 1
    second.mood, second.time_stamp, second.depletion_rate = (
        18.5,
        NOW - timedelta(minutes=30),
        1,
    )
    if calculated:
        enable(data, NOW, monkeypatch)
        data.mood_model.observe(first.name, 17, NOW)
        data.mood_model.observe(second.name, 18, NOW)
    before = observations(data), deepcopy(vars(data.mood_model))
    plan = {"dormitory_1": ["Current", "Current", second.name, first.name, "Free"]}

    for _ in range(3):
        result = prioritize_new_dorm_recovery(data, deepcopy(plan))
        assert result["dormitory_1"][2:4] == [first.name, second.name]
    assert (observations(data), vars(data.mood_model)) == before
    solver.enter_room.assert_not_called()


def test_empirical_mood_survives_nested_position_projections(solver):
    from arknights_mower.utils.dorm_candidates import scheduling_mood_observation

    data = solver.op_data
    worker = data.operators[PRIMARY[0]]
    worker.mood, worker.time_stamp, worker.depletion_rate = (
        19,
        NOW - timedelta(hours=2),
        1,
    )
    resident = data.operators["闪灵"]
    resident.mood, resident.time_stamp, resident.depletion_rate = (
        12,
        NOW - timedelta(hours=2),
        1,
    )
    before = observations(data)
    projected = data.project_arrangements(
        [{"dormitory_1": ["Current", "Current", worker.name, "Free", "Free"]}], now=NOW
    )
    nested = projected.project_arrangements([{worker.room: [resident.name]}], now=NOW)
    assert nested.swap_plan([]) is None
    for name in (worker.name, resident.name):
        expected = scheduling_mood_observation(data, name, NOW)
        assert scheduling_mood_observation(projected, name) == expected
        assert scheduling_mood_observation(nested, name) == expected
        assert projected.operators[name].mood == data.operators[name].mood
        assert projected.operators[name].time_stamp == data.operators[name].time_stamp
    assert observations(data) == before


@pytest.mark.parametrize("kind", ["unknown", "predicted", "future", "card"])
def test_empirical_projection_preserves_observation_validity(solver, kind):
    from arknights_mower.utils.dorm_candidates import scheduling_mood_observation

    data = solver.op_data
    op = data.operators[PRIMARY[0]]
    if kind == "unknown":
        op.time_stamp = None
    elif kind == "predicted":
        op.mood_is_prediction = True
    elif kind == "future":
        op.time_stamp = NOW + timedelta(seconds=1)
    else:
        op.time_stamp = NOW - timedelta(hours=2)
        data.dorm_mood_estimates[op.name] = (10, NOW - timedelta(seconds=1))
    projected = data.project_arrangements(
        [{"dormitory_1": ["Current", "Current", op.name, "Free", "Free"]}], now=NOW
    )
    assert scheduling_mood_observation(projected, op.name) == (
        (10, NOW - timedelta(seconds=1)) if kind == "card" else None
    )
