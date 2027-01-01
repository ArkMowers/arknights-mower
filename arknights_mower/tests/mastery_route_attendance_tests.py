"""通用专精路线按训练室实读的连续出勤判断下一阶段的减半。"""

import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from arknights_mower.solvers import mastery, mastery_reader, record
from arknights_mower.solvers import mastery_support_runtime as runtime
from arknights_mower.solvers import mastery_support_state as state
from arknights_mower.solvers.base_schedule import BaseSchedulerSolver
from arknights_mower.tests.mastery_choose_train_tests import make_solver
from arknights_mower.tests.mastery_support_fixtures import database as database
from arknights_mower.tests.mastery_support_fixtures import game as game
from arknights_mower.tests.mastery_support_fixtures import owned
from arknights_mower.utils import config, email
from arknights_mower.utils import mastery_db as db
from arknights_mower.utils import mastery_support_data as data
from arknights_mower.utils.mastery_support_types import (
    TrainingObservationError,
    decode_json,
    has_planned_supports,
)
from arknights_mower.utils.scene import Scene


@pytest.fixture
def route(database, game, monkeypatch):
    metadata, ids = game
    trainee = "荒芜拉普兰德"
    roster = [owned(ids[trainee]), owned(ids["逻各斯"]), owned(ids["维伊"], 0)]
    monkeypatch.setattr(config.conf, "enable_mastery", True)
    monkeypatch.setattr(config.conf, "assistant_follows_schedule", False)
    monkeypatch.setattr(config, "plan", {})
    monkeypatch.setattr(data, "owned_roster", lambda: roster)
    monkeypatch.setattr(data, "training_data", lambda: metadata)
    monkeypatch.setattr(record, "apply_mastery_inventory", Mock())
    monkeypatch.setattr(email, "send_message", Mock())
    db.save_route(
        "术师",
        json.dumps(
            [
                dict(name="逻各斯", skill_level=i, efficiency=30, swap=False)
                for i in (1, 2, 3)
            ]
        ),
        half_off=False,
    )
    pid = db.insert_plan(ids[trainee], 2, 3, "三技能·终幕·浩劫", trainee)
    now = datetime.now()
    panel = mastery_reader.RoomPanel(
        operator_name=trainee,
        skill_name="终幕·浩劫",
        mastery_tier=2,
        countdown_state="active",
        countdown=now + timedelta(hours=5, minutes=55, seconds=22),
    )
    clock = Mock()
    clock.now.return_value = now
    monkeypatch.setattr(state, "datetime", clock)
    monkeypatch.setattr(runtime, "datetime", clock)
    clock.fromisoformat = datetime.fromisoformat
    slots = [dict(agent="逻各斯"), dict(agent=trainee)]
    solver = make_solver([Scene.INFRA_DETAILS], [slots])
    solver.choose_train = BaseSchedulerSolver.choose_train.__get__(solver)
    solver.op_data = SimpleNamespace(
        operators={},
        dorm_mood_estimates={
            "逻各斯": (19.2, now),
            "维伊": (24, now),
        },
    )
    monkeypatch.setattr(
        mastery, "_read_train_countdown", lambda _: now + timedelta(hours=7)
    )
    monkeypatch.setattr(mastery, "_read_panel_text", lambda _: panel)
    monkeypatch.setattr(mastery, "_count_lit_mastery_icons", lambda _: 2)
    monkeypatch.setattr(mastery, "_re_read_train_countdown", lambda _: panel.countdown)
    monkeypatch.setattr(
        mastery_reader, "_read_slots_checked", lambda _: ("逻各斯", trainee, [], True)
    )
    return SimpleNamespace(
        solver=solver,
        panel=panel,
        slots=slots,
        roster=roster,
        clock=clock,
        now=now,
        read=lambda: db.get_plan_by_id(pid),
    )


def start(route):
    plan = route.read()
    runtime.prepare_legacy_support_mood(route.solver, plan, 2)
    assert (
        mastery._confirm_training_started(
            route.solver, plan, route.now + timedelta(minutes=1), step_level=2
        )
        == "started"
    )
    assert route.read()["status"] == "training"


@pytest.mark.parametrize("mood, expected", [(14.7, "逻各斯"), (8.5, "维伊")])
def test_route_checks_mood_after_confirmed_stage(route, mood, expected, caplog):
    start(route)
    route.clock.now.return_value = route.panel.countdown + timedelta(seconds=15)
    route.solver.op_data.dorm_mood_estimates["逻各斯"] = (mood, datetime.now())
    mastery_reader._reconcile_after_collect(route.solver, route.read(), route.panel)
    plan = route.read()
    runtime.prepare_legacy_support_mood(route.solver, plan, 3)
    assert mastery._get_plan_route(route.read(), 3)["operator"] == expected
    assert has_planned_supports(route.read()) == (expected == "维伊")
    changes = [line for line in caplog.messages if "当前阶段改用" in line]
    if expected == "维伊":
        assert len(changes) == 1
        assert "心情不足" in changes[0]
        assert "逻各斯（需要 8.89，当前约 8.50）" in changes[0]
        assert "当前阶段改用 维伊" in changes[0]
        assert "等待" not in changes[0]
    else:
        assert not changes


@pytest.mark.parametrize("reason", ["wrong_trainee", "locked", "five_hours"])
def test_route_requires_confirmed_eligible_work(route, reason):
    if reason == "wrong_trainee":
        route.slots[1]["agent"] = "能天使"
    elif reason == "locked":
        route.roster[1]["evolvePhase"] = 1
    else:
        route.panel.countdown = route.now + timedelta(hours=5)
    start(route)
    route.clock.now.return_value = route.now + timedelta(hours=7)
    assert (
        runtime._carried_halving(route.read(), 3, ("逻各斯", route.panel.operator_name))
        is None
    )


def test_route_recovery_preserves_start_and_resets_after_interruption(route):
    start(route)
    panel = route.panel
    panel.countdown += timedelta(minutes=2)
    room = mastery_reader.RoomState("training", panel)
    route.clock.now.return_value = route.now + timedelta(hours=2)
    mastery_reader._refresh_training_plan(route.solver, route.read(), room)
    work = decode_json(route.read()["support_runtime"])
    assert work["working_since"] == route.now.isoformat()
    assert work["working_until"] == panel.countdown.isoformat()
    room.slots_reliable = True
    room.train_slot = panel.operator_name
    room.support_slot = "维伊"
    db.update_plan_status(route.read()["id"], "training", swap_frozen=1)
    mastery_reader._refresh_training_plan(route.solver, route.read(), room)
    room.support_slot = "逻各斯"
    mastery_reader._refresh_training_plan(route.solver, route.read(), room)
    work = decode_json(route.read()["support_runtime"])
    assert work["working_since"] == route.clock.now().isoformat()
    route.clock.now.return_value = panel.countdown
    assert (
        runtime._carried_halving(route.read(), 3, ("逻各斯", panel.operator_name))
        is None
    )


def test_route_recovery_without_prior_work_starts_at_observation(route):
    db.update_plan_status(route.read()["id"], "training")
    room = mastery_reader.RoomState("training", route.panel)
    route.clock.now.return_value = route.now + timedelta(hours=3)
    mastery_reader._refresh_training_plan(route.solver, route.read(), room)
    work = decode_json(route.read()["support_runtime"])
    assert work["working_since"] == route.clock.now().isoformat()
    route.clock.now.return_value = route.panel.countdown
    assert (
        runtime._carried_halving(route.read(), 3, ("逻各斯", route.panel.operator_name))
        is None
    )


def test_route_verified_other_training_ends_previous_attendance(route):
    start(route)
    room = mastery_reader.RoomState(
        "training",
        mastery_reader.RoomPanel(
            operator_name="能天使",
            skill_name="过载模式",
            mastery_tier=2,
            countdown_state="active",
            countdown=route.panel.countdown,
        ),
    )
    active = route.read()
    mastery_reader._reconcile_training(route.solver, room, active, [active])
    assert route.read()["status"] == "idle"
    assert not route.read()["support_runtime"]


def test_route_attendance_failure_does_not_repeat_training(route, monkeypatch):
    monkeypatch.setattr(
        db, "save_support_plan", Mock(side_effect=OSError("write failed"))
    )
    start(route)
    assert not route.read()["support_runtime"]
    assert [task.time for task in route.solver.tasks] == [route.panel.countdown]


def test_route_missing_countdown_cannot_earn_credit_by_waiting(route, monkeypatch):
    monkeypatch.setattr(mastery, "_re_read_train_countdown", lambda _: None)
    start(route)
    route.clock.now.return_value = route.now + timedelta(hours=6)
    assert (
        runtime._carried_halving(route.read(), 3, ("逻各斯", route.panel.operator_name))
        is None
    )
    assert len(route.solver.tasks) == 1
    assert route.solver.tasks[0].mastery_swap_verify_only
    state.refresh_end(route.read(), 2, route.clock.now())
    assert (
        runtime._carried_halving(route.read(), 3, ("逻各斯", route.panel.operator_name))
        is None
    )


def test_failed_handoff_record_invalidates_earlier_reducer(route, monkeypatch):
    start(route)
    plan = route.read()
    assert plan["support_runtime"]
    save = db.save_support_plan

    def fail_new_work(pid, value, **kwargs):
        if value and value.get("working_operator") == "艾丽妮":
            return False
        return save(pid, value, **kwargs)

    monkeypatch.setattr(db, "save_support_plan", fail_new_work)
    monkeypatch.setattr(data, "has_halving_skill", lambda _: True)
    state.record_route_work(plan, 2, ("艾丽妮", route.panel.operator_name))
    state.refresh_end(plan, 2, route.panel.countdown)
    assert not route.read()["support_runtime"]


def test_failed_countdown_after_correction_cannot_extend_previous_work(
    route, monkeypatch
):
    start(route)
    db.save_route("术师", json.dumps([dict(name="维伊", skill_level=2, efficiency=30)]))
    solver = route.solver
    solver.scene.side_effect = [Scene.INFRA_DETAILS]
    solver.get_agent_from_room.side_effect = [
        [dict(agent="维伊"), dict(agent=route.panel.operator_name)]
    ]
    monkeypatch.setattr(
        mastery, "_read_slots_checked", mastery_reader._read_slots_checked
    )
    monkeypatch.setattr(
        mastery, "read_main_panel", Mock(side_effect=[route.panel, None])
    )
    with pytest.raises(TrainingObservationError):
        mastery.run_swap_support(solver)
    assert not route.read()["support_runtime"]


def test_route_handoff_uses_time_after_confirmed_swap(route, monkeypatch):
    db.save_route(
        "术师",
        json.dumps(
            [
                dict(
                    name="夜半",
                    skill_level=2,
                    efficiency=75,
                    swap=True,
                    swap_name="逻各斯",
                    match=True,
                )
            ]
        ),
    )
    plan = route.read()
    db.update_plan_status(plan["id"], "training")
    route.panel.countdown = route.now + timedelta(minutes=240)
    after_swap = route.now + timedelta(minutes=310)
    monkeypatch.setattr(
        mastery,
        "_read_slots_checked",
        lambda _: ("夜半", route.panel.operator_name, [], True),
    )
    monkeypatch.setattr(mastery, "read_main_panel", lambda _: route.panel)
    monkeypatch.setattr(
        mastery, "_read_train_countdown3", lambda _: ("active", after_swap)
    )
    mastery.run_swap_support(route.solver)
    saved = route.read()
    assert saved["swap_frozen"]
    assert not has_planned_supports(saved)
    work = decode_json(saved["support_runtime"])
    assert work["working_since"] == route.now.isoformat()
    assert work["working_until"] == after_swap.isoformat()
    route.clock.now.return_value = after_swap
    assert (
        runtime._carried_halving(saved, 3, ("逻各斯", route.panel.operator_name))
        == "逻各斯"
    )
