"""救急轮休搜索在独立的候选副本上提交床位预约。"""

from weakref import ref

import pytest

from arknights_mower.tests.mass_mood_recovery_tests import NOW, PRIMARY
from arknights_mower.tests.mass_mood_recovery_tests import solver as solver
from arknights_mower.tests.mood_calculation_projection_consumers_tests import (
    enable,
    observations,
)
from arknights_mower.utils import config
from arknights_mower.utils.emergency_recovery import (
    NativeProjection,
    native_opportunity,
)
from arknights_mower.utils.operators import Operators


def test_reserved_candidate_advances_with_its_own_mood_model(solver, monkeypatch):
    data = solver.op_data
    enable(data, NOW, monkeypatch)
    before = observations(data)
    plan_rest = type(solver).get_resting_plan
    apply = Operators._apply_projected_arrangements
    reserved = {}
    advanced = []

    def plan_candidate(candidate, agents, replacements, plan, *args, **kwargs):
        result = plan_rest(candidate, agents, replacements, plan, *args, **kwargs)
        if plan:
            reserved[id(plan)] = ref(candidate.op_data)
        return result

    def advance(projected, plans, *, now=None):
        result = apply(projected, plans, now=now)
        if plans and (owner := reserved.pop(id(plans[0]), None)):
            advanced.append(owner() is projected)
            assert projected.mood_model is not data.mood_model
            assert projected.runtime_conf is not data.runtime_conf
            for op in projected.operators.values():
                assert op._mood_model is projected.mood_model
                assert op._mood_conf is projected.runtime_conf
        return result

    monkeypatch.setattr(type(solver), "get_resting_plan", plan_candidate)
    monkeypatch.setattr(Operators, "_apply_projected_arrangements", advance)

    result = native_opportunity(solver, PRIMARY[:2], NOW, current_only=True)

    assert result == NativeProjection(NOW, True)
    assert advanced and all(advanced) and not reserved
    assert observations(data) == before
    assert all(not bed.name for bed in data.dorm)


@pytest.mark.parametrize("explicit", [True, False])
def test_failed_reservation_leaves_sibling_and_retry_independent(
    solver, monkeypatch, explicit
):
    data = solver.op_data
    if explicit:
        data.runtime_conf = config.conf.model_copy(deep=True)
    first, second = PRIMARY[:2]
    room = data.operators[first].room
    before = observations(data)
    plan_rest = type(solver).get_resting_plan
    seen = []

    def fail_first(candidate, agents, replacements, plan, *args, **kwargs):
        branch = candidate.op_data
        seen.append(
            (
                agents[0],
                branch.plan[room][0].agent,
                branch.config.resting_threshold,
                branch.products.get(room),
                tuple(bed.name for bed in branch.dorm if bed.name),
                branch.runtime_conf is not None,
            )
        )
        result = plan_rest(candidate, agents, replacements, plan, *args, **kwargs)
        if len(seen) == 1:
            branch.plan[room][0].agent = second
            branch.config.resting_threshold = 0
            branch.products[room] = "orundum"
            raise ValueError("候选预约后失败")
        return result

    monkeypatch.setattr(type(solver), "get_resting_plan", fail_first)
    fields = (first, data.config.resting_threshold, data.products.get(room))

    result = native_opportunity(solver, [first, second], NOW, current_only=True)

    assert result == NativeProjection(NOW, True)
    assert seen == [
        (first, *fields, (), explicit),
        (second, *fields, (), explicit),
        (first, *fields, (second,), True),
    ]
    assert observations(data) == before
    assert (
        data.plan[room][0].agent,
        data.config.resting_threshold,
        data.products.get(room),
    ) == fields
    assert all(not bed.name for bed in data.dorm)
    solver.enter_room.assert_not_called()
