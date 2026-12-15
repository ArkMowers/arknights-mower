"""Source workplaces are refilled before cross-facility transfers."""

import json
from copy import deepcopy
from datetime import timedelta
from functools import cache
from itertools import permutations
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from arknights_mower.tests import run_order_staffing_admission_tests as admission

staffed_order = admission.staffed_order


@pytest.mark.parametrize(
    "plan,positions,expected",
    [
        (
            {"meeting": ["A"], "room_2_3": ["N"]},
            {"A": "room_2_3", "N": "dormitory_1"},
            ["room_2_3", "meeting"],
        ),
        (
            {"meeting": ["A"], "room_1_1": ["B"], "room_3_1": ["N"]},
            {"A": "room_1_1", "B": "room_3_1", "N": ""},
            ["room_3_1", "room_1_1", "meeting"],
        ),
        (
            {"meeting": ["B"], "room_1_1": ["A"]},
            {"A": "meeting", "B": "room_1_1"},
            ["meeting", "room_1_1"],
        ),
        (
            {
                "dormitory_4": ["A"],
                "meeting": ["N", "Current"],
                "dormitory_1": ["B"],
                "room_1_1": ["Free"],
            },
            {"N": "room_3_1"},
            ["meeting", "room_1_1", "dormitory_1", "dormitory_4"],
        ),
    ],
)
def test_stable_dependencies_do_not_mutate_plan(
    staffed_order, plan, positions, expected
):
    original = deepcopy(plan)
    data = SimpleNamespace(
        operators={
            name: SimpleNamespace(current_room=room) for name, room in positions.items()
        }
    )
    assert staffed_order.base._arrangement_room_order(plan, data) == expected
    assert plan == original


def test_real_arrangement_refills_source_before_taking_its_operator(staffed_order):
    ui = staffed_order
    ui.occupants["room_1_1"] = [""]
    ui.occupants["room_2_2"] = ["鸿雪"]
    for name, room in [("鸿雪", "room_2_2"), ("图耶", "")]:
        ui.solver.op_data.operators[name].current_room = room
        ui.solver.op_data.operators[name].current_index = 0 if room else -1
    task = admission.correction(ui, {"room_1_1", "room_2_2"})
    original_time = task.time
    confirm = ui.solver.tap_confirm.side_effect
    confirmed = []

    def observe(room, new_plan):
        if room == "room_1_1":
            assert ui.occupants["room_2_2"] == ["图耶"]
        confirm(room, new_plan)
        confirmed.append(room)

    ui.solver.tap_confirm.side_effect = observe
    assert ui.solver.agent_arrange(task.plan) is not False
    assert confirmed == ["room_2_2", "room_1_1"]
    assert task.time == original_time and task.plan == {}


ROUTES = json.loads(
    (Path(__file__).parent / "fixtures/arrangement_room_routes.json").read_text(
        encoding="utf-8"
    )
)


@pytest.mark.parametrize("case", ROUTES, ids=[case["case"] for case in ROUTES])
def test_facility_map_route(staffed_order, case):
    plan = {room: case.get("targets", {}).get(room, [room]) for room in case["rooms"]}
    original = deepcopy(plan)
    data = SimpleNamespace(
        operators={
            name: SimpleNamespace(current_room=room)
            for name, room in case.get("positions", {}).items()
        }
    )
    assert staffed_order.base._arrangement_room_order(plan, data) == case["expected"]
    assert plan == original


@pytest.mark.parametrize("open_end", [False, True])
def test_route_matches_exhaustive_search_from_every_endpoint(staffed_order, open_end):
    base = staffed_order.base
    rooms = (
        "room_2_1",
        "factory",
        "room_1_3",
        "room_3_3" if open_end else "central",
        "contact",
        "meeting",
    )
    # B103 接走加工站的驻员，会客室再接走 B103 的驻员。
    positions = {"room_1_3": "factory", "meeting": "room_1_3"}
    data = SimpleNamespace(
        operators={
            name: SimpleNamespace(current_room=source)
            for name, source in positions.items()
        }
    )

    def drags(route):
        return sum(base._needs_map_drag(a, b) for a, b in zip(route, route[1:]))

    for original in permutations(rooms):
        plan = {room: [room] for room in original}
        stable = base._arrangement_room_order(plan, data, prefer_visible=False)
        possible = (
            [(stable[0], *tail) for tail in permutations(stable[1:])]
            if open_end
            else [
                (stable[0], *middle, stable[-1])
                for middle in permutations(stable[1:-1])
            ]
        )
        legal = [
            route
            for route in possible
            if all(
                route.index(source) < route.index(dest)
                for dest, source in positions.items()
            )
        ]
        result = base._arrangement_room_order(plan, data, allow_open_end=open_end)
        assert tuple(result) in legal
        assert drags(result) == min(map(drags, legal))
        if drags(result) == drags(stable):
            assert result == stable


@pytest.mark.parametrize(
    "case,fast_first",
    [
        ("positive_floor", True),
        ("missing_model", False),
        ("swapped_seats", True),
        ("borrowed_cover", False),
        ("workaholic", False),
        ("short_targets", True),
    ],
)
def test_actual_departures_supply_the_room_deadline(staffed_order, case, fast_first):
    from arknights_mower.utils.operators import Operator

    now = staffed_order.clock.now()
    slow_room, fast_room = "room_1_1", "room_3_1"

    def primary(name, room, index, actual, mood, rate):
        return Operator(
            name,
            room,
            index=index,
            current_room=room,
            current_index=actual,
            group="同组",
            operator_type="high",
            mood=mood,
            depletion_rate=rate,
            time_stamp=now,
        )

    slow = primary("鸿雪", slow_room, 0, 0, 1, 4)
    fast = primary("图耶", fast_room, 0, 0, 1, 8)
    other = primary("红", fast_room, 1, 1, 3, 1)
    operators = {op.name: op for op in (slow, fast, other)}
    data = SimpleNamespace(
        operators=operators,
        _projection_now=now,
        mood_calculation_enabled=case == "missing_model",
        calculated_mood_rates=lambda now: {slow.name: 4},
        calculated_mood=lambda name, now: {slow.name: 1}.get(name),
    )
    plan = {slow_room: ["孑"], fast_room: ["锏"], "dormitory_1": [slow.name, fast.name]}
    if case in ("positive_floor", "missing_model"):
        fast.mood = 0
        fast.lower_limit = 4 if case == "positive_floor" else 0
        fast.exhaust_time = now + timedelta(minutes=45)
        if case == "missing_model":
            other.current_room, other.current_index = "", -1
            plan = {
                fast_room: plan[fast_room],
                slow_room: plan[slow_room],
                "dormitory_1": plan["dormitory_1"],
            }
    elif case == "borrowed_cover":
        fast.room = "contact"
        plan["dormitory_1"].remove(fast.name)
    elif case == "short_targets":
        fast.depletion_rate = 0.5
        other.depletion_rate = 24
        plan["dormitory_1"].append(other.name)
    else:
        plan[fast_room].append("砾")
        if case == "swapped_seats":
            fast.current_index, other.current_index = 1, 0
            fast.depletion_rate = 8
        else:
            fast.depletion_rate = 0.5
            other.mood, other.workaholic = 0, True
    expected = [fast_room, slow_room] if fast_first else [slow_room, fast_room]
    assert staffed_order.base._arrangement_room_order(plan, data, shift_off=True) == [
        *expected,
        "dormitory_1",
    ]


@pytest.mark.parametrize("end", ["open", "fixed", "dormitory"])
def test_generated_handoffs_match_all_feasible_routes(staffed_order, end):
    from arknights_mower.utils.operators import Operator

    base = staffed_order.base
    now = staffed_order.clock.now()
    hours = {
        "room_1_1": 4,
        "factory": 2,
        "room_3_1": 1,
        "contact": 3,
        "room_1_3": 2,
        "meeting": 1,
    }
    entry = {
        "room_1_1": 1,
        "room_3_1": 1,
        "factory": 2,
        "contact": 2,
        "room_1_3": 3,
        "meeting": 4,
    }
    workers = {
        room: Operator(
            room,
            room,
            index=0,
            group="自定组名",
            current_room=room,
            current_index=0,
            mood=hours[room],
            depletion_rate=1,
            time_stamp=now,
            operator_type="high",
        )
        for room in hours
    }
    workers["cover-contact"] = Operator(
        "cover-contact", "", current_room="room_3_1", current_index=1
    )
    data = SimpleNamespace(
        operators=workers, _projection_now=now, mood_calculation_enabled=False
    )

    def drag(a, b):
        right = {"factory", "contact", "meeting"}
        return (
            a in right and b.startswith("room_") and (a, b) != ("meeting", "room_1_3")
        ) or (a.startswith("room_") and b in right)

    def drag_count(route):
        return sum(drag(a, b) for a, b in zip(route, route[1:]))

    @cache
    def detour_difference(old_from, old_to, new_from, new_to):
        stops = ["room_2_1", "room_1_3", "meeting", "contact", "central"]
        return max(
            drag_count([new_from, first, last, new_to])
            - drag_count([old_from, first, last, old_to])
            for first in stops
            for last in stops
        )

    def no_extra_drags(route, candidate, original, dorms):
        def resume(left):
            pending = [room for room in original if room in left]
            rest = []
            while pending:
                room = next(
                    r for r in pending if r != "contact" or "room_3_1" not in pending
                )
                rest.append(room)
                pending.remove(room)
            return (*rest, *(room for room in dorms if room in left))

        @cache
        def worst(old, new):
            if len(old) < 2 or old == new:
                return 0
            straight = drag(new[0], new[1]) - drag(old[0], old[1])
            old_left, new_left = resume(old[1:]), resume(new[1:])
            via_task = detour_difference(old[0], old_left[0], new[0], new_left[0])
            return max(
                straight + worst(old[1:], new[1:]),
                via_task + worst(old_left, new_left),
            )

        return worst((*route, *dorms), (*candidate, *dorms)) <= 0

    feasible = [
        (r, drag_count(r))
        for r in permutations(hours)
        if r.index("room_3_1") < r.index("contact")
    ]
    for original in permutations(hours):
        plan = {room: ["cover-" + room] for room in original}
        plan["room_3_1"].append("second-cover")
        if end == "dormitory":
            plan["dormitory_1"] = list(hours)[:3]
            plan["dormitory_2"] = list(hours)[3:]
        route = base._arrangement_room_order(plan, data, allow_open_end=end == "open")
        work = [room for room in route if room in hours]
        budget = drag_count(work)
        legal = (
            r
            for r, cost in feasible
            if cost <= budget
            and entry[r[0]] == entry[work[0]]
            and (end != "fixed" or r[-1] == work[-1])
        )
        dorms = route[len(work) :]
        ranked = sorted(
            legal, key=lambda r: tuple((hours[room], work.index(room)) for room in r)
        )
        expected = next(r for r in ranked if no_extra_drags(work, r, original, dorms))
        result = base._arrangement_room_order(
            plan, data, allow_open_end=end == "open", shift_off=True
        )
        assert result == [*expected, *dorms]


@pytest.mark.parametrize("target", ["Current", "Free", "_", ""])
def test_route_does_not_cross_a_room_that_resolves_its_occupants_at_execution(
    staffed_order, target
):
    plan = {"room_2_1": ["A"], "factory": [target], "room_2_2": ["B"], "contact": ["C"]}
    assert staffed_order.base._arrangement_room_order(
        plan, SimpleNamespace(operators={})
    ) == list(plan)


@pytest.fixture
def four_workplaces(staffed_order):
    from arknights_mower.utils.plan import Room

    ui = staffed_order
    data = ui.solver.op_data
    targets = {
        "room_1_1": ["鸿雪"],
        "factory": ["孑"],
        "room_2_2": ["图耶"],
        "contact": ["锏"],
    }
    for room in ("factory", "contact"):
        data.plan[room] = [Room(targets[room][0], "", [])]
        ui.occupants[room] = [""]
        ui.durations[room] = 20
    task = ui.task(
        time=ui.clock.now(),
        task_type=ui.task_type.SELF_CORRECTION,
        task_plan=deepcopy(targets),
    )
    ui.solver.task = task
    ui.solver.tasks.append(task)
    return ui, targets, task


@pytest.fixture
def overview_transfer(four_workplaces):
    from arknights_mower.solvers.staffing_overview import StaffingOverview

    ui, targets, task = four_workplaces
    s = ui.solver
    s._overview = StaffingOverview(s)
    s._overview.titles.update(room_1_1="贸易站1", room_2_2="制造站1")
    ui.occupants["room_1_1"] = ["图耶"]
    worker = s.op_data.operators["图耶"]
    worker.current_room, worker.current_index = "room_1_1", 0
    return ui, targets, task


@pytest.mark.parametrize("retained", [False, True])
def test_unavailable_overview_refills_source_before_first_transfer(
    overview_transfer, retained
):
    ui, targets, task = overview_transfer
    s = ui.solver
    task.execution_retained = retained
    start = task.time
    s._overview.enter = Mock(return_value=False)
    s.op_data.overview_rooms.update([*targets, "meeting"])
    assert s.agent_arrange(task.plan) is not False
    assert [r for event, r, _ in ui.events if event == "staffed"] == (
        list(targets) if retained else ["room_1_1", "room_2_2", "factory", "contact"]
    )
    s._overview.enter.assert_called_once_with("room_2_2")
    assert s.op_data.overview_rooms == {"meeting"}
    assert s._overview.pending_plan is None
    assert {room: ui.occupants[room] for room in targets} == targets
    assert task.time == start and task.plan == {}


@pytest.mark.parametrize("retry", [False, True])
def test_overview_failure_rechecks_new_first_room_before_priority_order(
    overview_transfer, retry
):
    ui, targets, task = overview_transfer
    s = ui.solver
    if retry:
        task.arrangement_retry_room = "room_2_2"
        task.arrangement_retry_count = 1
    start = task.time
    s._overview.enter = Mock(return_value=False)
    s.op_data.overview_rooms.update(targets)
    ui.base.config.conf.test_mood_calculation = True
    order = ui.task(
        time=start + timedelta(seconds=65),
        task_type=ui.task_type.RUN_ORDER,
        task_plan={"room_1_1": ["但书"]},
        meta_data="room_1_1",
    )
    s.tasks.append(order)
    s._defer_arrangement_for_priority_task = Mock(
        wraps=s._defer_arrangement_for_priority_task
    )
    assert s.agent_arrange(task.plan) is False
    checked = [c.args[0] for c in s._defer_arrangement_for_priority_task.call_args_list]
    if retry:
        assert checked == ["room_1_1"]
        assert task.arrangement_retry_room == "room_2_2"
        assert task.arrangement_retry_count == 1
    else:
        assert checked == ["room_2_2", "room_1_1"]
    assert task.time == start and task.plan == targets and task in s.tasks
    s.enter_room.assert_not_called()
    s.tap_confirm.assert_not_called()
    s.tasks.remove(order)
    assert s.agent_arrange(task.plan) is not False
    assert s._overview.enter.call_count == (0 if retry else 2)
    assert [r for event, r, _ in ui.events if event == "staffed"] == list(targets)
    assert not getattr(task, "arrangement_retry_room", None)
    assert not getattr(task, "arrangement_retry_count", None)
    assert task.plan == {} and task.time == start


def test_overview_resumes_in_card_order_after_moving_a_worker_before_refill(
    overview_transfer, monkeypatch
):
    ui, targets, task = overview_transfer
    s = ui.solver
    start = task.time

    def enter(room):
        # B202 和 B101 能从总览进入，后续办公室单独回退。
        if room == "contact":
            return False
        s._page.update(room=room, open=False)
        return True

    monkeypatch.setattr(s._overview, "enter", Mock(side_effect=enter))
    order = ui.task(
        time=start,
        task_type=ui.task_type.RUN_ORDER,
        task_plan={"room_1_1": ["但书"]},
        meta_data="room_1_1",
    )
    confirm = s.tap_confirm.side_effect

    def interrupt(room, new_plan):
        confirm(room, new_plan)
        if room == "room_2_2":
            ui.occupants["room_1_1"] = [""]
            s.tasks.append(order)

    s.tap_confirm.side_effect = interrupt
    for _ in range(2):
        assert s.agent_arrange(task.plan) is False
        assert task.time == start and task in s.tasks
        assert task.plan == {k: v for k, v in targets.items() if k != "room_2_2"}
        assert ui.occupants["room_1_1"] == [""]
    s.tasks.remove(order)
    assert s.agent_arrange(task.plan) is not False
    assert [r for event, r, _ in ui.events if event == "staffed"] == [
        "room_2_2",
        "room_1_1",
        "contact",
        "factory",
    ]
    assert [c.args[0] for c in s._overview.enter.call_args_list] == [
        "room_2_2",
        "room_1_1",
        "contact",
        "factory",
    ]
    assert {room: ui.occupants[room] for room in targets} == targets
    assert task.time == start and task.plan == {}


@pytest.mark.parametrize("retained", [False, True])
def test_real_arrangement_confirms_the_same_rosters_and_keeps_a_retained_route(
    four_workplaces, retained
):
    ui, targets, task = four_workplaces
    task.execution_retained = retained
    start = task.time

    assert ui.solver.agent_arrange(task.plan) is not False
    assert [r for event, r, _ in ui.events if event == "staffed"] == (
        list(targets) if retained else ["room_1_1", "room_2_2", "factory", "contact"]
    )
    assert {room: ui.occupants[room] for room in targets} == targets
    assert task.time == start and task.plan == {}


@pytest.mark.parametrize("read_orders", [False, True])
def test_three_workplaces_leave_the_last_stop_open_only_without_order_reads(
    four_workplaces, read_orders
):
    ui, targets, task = four_workplaces
    del task.plan["contact"]
    if not read_orders:
        ui.solver.op_data.run_order_rooms.clear()
    original = list(task.plan)

    assert ui.solver.agent_arrange(task.plan) is not False
    assert [r for event, r, _ in ui.events if event == "staffed"] == (
        original if read_orders else ["room_1_1", "room_2_2", "factory"]
    )
    assert all(ui.occupants[room] == targets[room] for room in original)


@pytest.mark.parametrize(
    "fast_rate, evidence, fast_first",
    [
        (2, "measured", True),
        (0.5, "measured", False),
        (1, "equal", False),
        (0, "unknown", False),
        (2, "retained", False),
        (2, "special_departure", False),
        (2, "card_only_at_limit", False),
        (2, "displayed_zero_with_countdown", False),
    ],
)
def test_generated_shift_keeps_assignments_and_only_reorders_confirmations(
    staffed_order, fast_rate, evidence, fast_first
):
    ui = staffed_order
    solver = ui.solver
    data = solver.op_data
    slow, fast = (data.operators[name] for name in ("鸿雪", "图耶"))
    fast.room = "room_3_1"
    data.plan[fast.room] = data.plan.pop("room_2_2")
    data.run_order_rooms.clear()
    slow.replacement, fast.replacement = ["孑"], ["锏"]
    for op in data.operators.values():
        op.current_room, op.current_index = op.room, op.index
        op.mood, op.time_stamp = 24, ui.clock.now()
    slow.mood, slow.lower_limit, slow.depletion_rate = 6, 4, 0.5
    fast.mood, fast.lower_limit, fast.depletion_rate = 4, 0, fast_rate
    ui.config.conf.rescue_threshold = 0
    ui.states[fast.room] = "active"
    ui.durations[fast.room] = 20
    for room in (slow.room, fast.room, "dormitory_1"):
        ui.occupants[room] = data.get_current_room(room, bypass=True)

    solver._plan_primary_recovery(scan_moods=False)
    task = next(task for task in solver.tasks if task.type == ui.task_type.SHIFT_OFF)
    solver.task = task
    task.execution_retained = evidence == "retained"
    if evidence == "special_departure":
        task.ordinary_coordination = False
    if evidence == "card_only_at_limit":
        fast.time_stamp = None
        data.dorm_mood_estimates[fast.name] = (0, ui.clock.now())
    elif evidence == "displayed_zero_with_countdown":
        slow.depletion_rate = 8
        fast.mood = 0
        fast.exhaust_time = ui.clock.now() + timedelta(minutes=30)
    plan, scheduled = deepcopy(task.plan), task.time
    assert [room for room in plan if not room.startswith("dorm")] == [
        slow.room,
        fast.room,
    ]
    assert (plan[slow.room], plan[fast.room]) == (["孑"], ["锏"])
    assert set(plan["dormitory_1"]) >= {slow.name, fast.name}

    assert solver.agent_arrange(task.plan) is not False
    order = [room for event, room, _ in ui.events if event == "staffed"]
    work = [fast.room, slow.room] if fast_first else [slow.room, fast.room]
    assert order == [*work, "dormitory_1"]
    assert (
        ui.occupants[slow.room] == plan[slow.room]
        and ui.occupants[fast.room] == plan[fast.room]
    )
    for name in (slow.name, fast.name):
        index = plan["dormitory_1"].index(name)
        assert ui.occupants["dormitory_1"][index] == name
    assert task.plan == {} and task.time == scheduled


def test_generated_shift_uses_observations_from_the_current_workplace(staffed_order):
    from arknights_mower.utils.plan import Plan, PlanConfig, Room

    ui = staffed_order
    left, right, dorm = "room_1_1", "room_3_1", "dormitory_1"
    rows = {
        left: [Room("鸿雪", "自定组", ["孑"])],
        right: [Room("图耶", "自定组", ["锏"])],
        dorm: [Room("杜林", "", []), Room("蜜莓", "", [])]
        + [Room("Free", "", []) for _ in range(3)],
    }
    ui.config.conf.test_mood_calculation = False
    ui.config.conf.rescue_threshold = 0
    ui.solver.op_data = data = ui.operators(
        {"default_plan": Plan(rows, PlanConfig("", "", "")), "backup_plans": []}
    )
    assert data.init_and_validate() is None
    data.run_order_rooms.clear()
    for op in data.operators.values():
        op.current_room, op.current_index = op.room, op.index
        op.mood, op.time_stamp = 24, ui.clock.now()
    data.update_detail("鸿雪", 6, right, 0, True)
    data.update_detail("图耶", 3.5, left, 0, True)
    ui.clock.current += timedelta(hours=1)
    data.update_detail("鸿雪", 1, right, 0, True)
    data.update_detail("图耶", 3, left, 0, True)
    for room in rows:
        ui.occupants[room] = data.get_current_room(room, bypass=True)
    ui.states[right], ui.durations[right] = "active", 20
    ui.solver._plan_primary_recovery(scan_moods=False)
    task = next(t for t in ui.solver.tasks if t.type == ui.task_type.SHIFT_OFF)
    ui.solver.task = task
    assert ui.solver._prepare_ordinary_departure(task)
    start = task.time
    assert ui.solver.agent_arrange(task.plan) is not False
    assert [room for event, room, _ in ui.events if event == "staffed"] == [
        right,
        left,
        dorm,
    ]
    assert (ui.occupants[left], ui.occupants[right]) == (["孑"], ["锏"])
    assert ui.occupants[dorm][2:4] == ["鸿雪", "图耶"]
    assert task.time == start and task.plan == {}


def test_urgent_order_interrupts_the_shorter_route_and_resumes_remaining_rooms(
    four_workplaces,
):
    ui, targets, task = four_workplaces
    start = task.time
    confirm = ui.solver.tap_confirm.side_effect
    order = ui.task(
        time=start,
        task_type=ui.task_type.RUN_ORDER,
        task_plan={"room_1_1": ["但书"]},
        meta_data="room_1_1",
    )

    def confirm_then_queue_order(room, new_plan):
        confirm(room, new_plan)
        if room == "room_2_2":
            ui.solver.tasks.append(order)

    ui.solver.tap_confirm.side_effect = confirm_then_queue_order
    for _ in range(2):
        assert ui.solver.agent_arrange(task.plan) is False
        assert task.time == start and task in ui.solver.tasks
        assert task.plan == {
            "factory": targets["factory"],
            "contact": targets["contact"],
        }
        assert [r for event, r, _ in ui.events if event == "staffed"] == [
            "room_1_1",
            "room_2_2",
        ]
    ui.solver.tasks.remove(order)
    assert ui.solver.agent_arrange(task.plan) is not False
    assert [r for event, r, _ in ui.events if event == "staffed"] == [
        "room_1_1",
        "room_2_2",
        "factory",
        "contact",
    ]
    assert {room: ui.occupants[room] for room in targets} == targets
    assert task.time == start and task.plan == {}


@pytest.mark.parametrize("ordinary", [False, True])
@pytest.mark.parametrize(
    "rooms,hours,interruptions,drags,preferred",
    [
        (
            ["contact", "room_1_3", "recycle", "meeting"],
            [3, 1, 2, 4],
            ["room_2_1"],
            2,
            None,
        ),
        (
            ["contact", "meeting", "recycle"],
            [3, 1, 2],
            ["room_2_1", "room_1_3"],
            3,
            None,
        ),
        (
            ["contact", "recycle", "central"],
            [3, 2, 1],
            [],
            0,
            ["recycle", "contact", "central"],
        ),
    ],
)
def test_priority_visits_during_a_handoff_keep_the_original_drag_budget(
    staffed_order, ordinary, rooms, hours, interruptions, drags, preferred
):
    from arknights_mower.utils.operators import Operator
    from arknights_mower.utils.plan import RIGHT_SIDE_ROOM_CAPACITY, Room

    ui = staffed_order
    solver, data = ui.solver, ui.solver.op_data
    primaries = ["白面鸮", "鸿雪", "红", "图耶"][: len(rooms)]
    replacements = ["孑", "但书", "龙舌兰", "锏"]
    plan = {}
    for room, name, cover, remaining in zip(rooms, primaries, replacements, hours):
        data.plan[room] = [Room(name, "", [cover])]
        data.operators[name] = Operator(
            name,
            room,
            index=0,
            current_room=room,
            current_index=0,
            operator_type="high",
            mood=remaining,
            depletion_rate=1,
            time_stamp=ui.clock.now(),
        )
        ui.occupants[room] = [name] + [""] * (RIGHT_SIDE_ROOM_CAPACITY.get(room, 1) - 1)
        ui.durations[room] = 20
        plan[room] = [cover]
    plan["dormitory_1"] = primaries + ["Free"] * (5 - len(primaries))
    data.run_order_rooms.clear()
    task = ui.task(
        time=ui.clock.now(), task_type=ui.task_type.SHIFT_OFF, task_plan=plan
    )
    task.ordinary_coordination = ordinary
    solver.task = task
    solver.tasks.append(task)
    orders = [
        ui.task(time=task.time, task_type=ui.task_type.RUN_ORDER, meta_data=room)
        for room in interruptions
    ]
    confirm = solver.tap_confirm.side_effect
    visits = []
    confirmed = []

    def confirm_then_queue(room, new_plan):
        confirm(room, new_plan)
        ui.occupants[room].extend(
            [""] * (RIGHT_SIDE_ROOM_CAPACITY.get(room, 1) - len(ui.occupants[room]))
        )
        visits.append(room)
        confirmed.append(room)
        if len(confirmed) <= len(orders):
            solver.tasks.append(orders[len(confirmed) - 1])

    solver.tap_confirm.side_effect = confirm_then_queue
    start = task.time
    for order in orders:
        assert solver.agent_arrange(task.plan) is False
        assert task.retains_execution
        visits.append(order.meta_data)
        solver.tasks.remove(order)
    assert solver.agent_arrange(task.plan) is not False
    expected = preferred if ordinary and preferred else rooms
    assert confirmed == [*expected, "dormitory_1"]
    assert (
        sum(ui.base._needs_map_drag(a, b) for a, b in zip(visits, visits[1:])) == drags
    )
    assert task.time == start and task.plan == {}
