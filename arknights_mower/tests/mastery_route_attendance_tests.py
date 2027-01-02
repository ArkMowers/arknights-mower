"""通用专精路线按训练室实读的连续出勤判断下一阶段的减半。"""

import json
import sqlite3
from contextlib import closing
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
from arknights_mower.utils.mastery_mood import SupportMoodWait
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


@pytest.mark.parametrize(
    "first, second, level, frozen, expected",
    [
        ("维伊", None, 2, False, "维伊"),
        ("维伊", None, None, True, "维伊"),
        ("逻各斯", "维伊", None, False, "维伊"),
        (None, None, 2, False, "逻各斯"),
        (None, None, None, True, "逻各斯"),
    ],
)
def test_confirmed_interruption_resets_work_before_next_mood_check(
    route, monkeypatch, first, second, level, frozen, expected
):
    start(route)
    trainee = route.panel.operator_name
    db.update_plan_status(route.read()["id"], "training", swap_frozen=int(frozen))
    route.clock.now.return_value = route.now + timedelta(hours=2)
    route.panel.mastery_tier = level
    room = mastery_reader.RoomState(
        "training",
        route.panel,
        support_slot=first or "",
        train_slot=trainee,
        slots_reliable=first is not None,
    )
    monkeypatch.setattr(
        mastery_reader,
        "_read_slots_checked",
        lambda _: (second or "", trainee, [], second is not None),
    )
    mastery_reader.reconcile_short(route.solver, room)
    route.clock.now.return_value = route.now + timedelta(hours=3)
    room.slots_reliable = True
    room.support_slot = "逻各斯"
    route.panel.mastery_tier = 2
    monkeypatch.setattr(
        mastery_reader, "_read_slots_checked", lambda _: ("逻各斯", trainee, [], True)
    )
    mastery_reader.reconcile_short(route.solver, room)
    route.clock.now.return_value = route.panel.countdown + timedelta(seconds=15)
    route.solver.op_data.dorm_mood_estimates["逻各斯"] = (14.7, datetime.now())
    mastery_reader._reconcile_after_collect(route.solver, route.read(), route.panel)
    runtime.prepare_legacy_support_mood(route.solver, route.read(), 3)
    assert mastery._get_plan_route(route.read(), 3)["operator"] == expected


@pytest.mark.parametrize("room_state", ["empty", "waiting_collect"])
def test_interruption_clears_all_copies_before_dispatch(route, room_state):
    start(route)
    active, hit, scan = route.read(), route.read(), route.read()
    room = mastery_reader.RoomState(
        room_state,
        route.panel,
        support_slot="维伊",
        train_slot=route.panel.operator_name,
        slots_reliable=True,
    )
    mastery_reader._reconcile(
        route.solver, room, active, [hit], scan_plan=scan, defer_collect=True
    )
    assert all(
        not plan["support_runtime"] for plan in (active, hit, scan, route.read())
    )


@pytest.mark.parametrize("handoff", [False, True])
def test_idle_interruption_invalidates_carried_work_but_keeps_support_plan(
    route, handoff
):
    start(route)
    plan = route.read()
    mastery_reader._reconcile_after_collect(route.solver, plan, route.panel)
    if handoff:
        saved = {"stages": [{"level": 2, "operator": "逻各斯"}]}
        assert db.save_support_plan(plan["id"], saved)
        carry = dict(decode_json(plan["support_runtime"]), carry_from_skill=1)
        assert db.save_support_plan(plan["id"], carry, runtime=True)
    room = mastery_reader.RoomState(
        "empty",
        support_slot="维伊",
        train_slot=route.panel.operator_name,
        slots_reliable=True,
    )
    mastery_reader.reconcile_short(route.solver, room)
    assert not route.read()["support_runtime"]
    if handoff:
        assert decode_json(route.read()["support_plan"]) == saved


def test_locked_database_cannot_restore_interrupted_work(
    route, database, tmp_path, monkeypatch
):
    start(route)
    old = route.read()
    other = str(tmp_path / "other.db")
    with (
        closing(sqlite3.connect(database)) as writer,
        closing(sqlite3.connect(other)) as copy,
    ):
        writer.backup(copy)
        connect = db._db

        def immediate(path):
            conn = connect(path)
            conn.execute("PRAGMA busy_timeout=0")
            return conn

        monkeypatch.setattr(db, "_db", immediate)
        monkeypatch.setattr(data, "has_halving_skill", lambda _: True)
        writer.execute("BEGIN IMMEDIATE")
        route.clock.now.return_value = route.now + timedelta(hours=4)
        state.record_route_work(
            route.read(), 2, ("艾丽妮", old["char_name"]), arranged=True
        )
        writer.rollback()
    assert (
        db.get_plan_by_id(old["id"], other)["support_runtime"] == old["support_runtime"]
    )
    restored = route.read()
    assert restored["support_runtime"] is None
    assert db.get_active_plan()["support_runtime"] is None
    assert db.get_reconcile_plans()[0]["support_runtime"] is None
    slots = ("逻各斯", old["char_name"])
    state.record_route_work(restored, 2, slots, route.panel.countdown)
    state.discard_route_work(old)
    assert (
        decode_json(route.read()["support_runtime"])["working_since"]
        == route.clock.now().isoformat()
    )
    route.clock.now.return_value = route.panel.countdown
    assert runtime._carried_halving(route.read(), 3, slots) is None


def test_edit_after_write_lock_clears_only_the_interrupted_record(route, database):
    start(route)
    plan = route.read()
    mastery_reader._reconcile_after_collect(route.solver, plan, route.panel)
    saved = {"stages": [{"level": 3, "operator": "逻各斯"}]}
    assert db.save_support_plan(plan["id"], saved)
    carry = dict(decode_json(plan["support_runtime"]), carry_from_skill=1)
    assert db.save_support_plan(plan["id"], carry, runtime=True)
    with closing(sqlite3.connect(database)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        state.discard_interrupted_route_work(("维伊", plan["char_name"]), route.read())
        assert route.read()["support_runtime"] is None
        writer.rollback()
    refreshed = route.read()
    assert refreshed["support_runtime"] is None
    assert decode_json(refreshed["support_plan"]) == saved
    edited = {"stages": [{"level": 3, "operator": "维伊"}]}
    assert db.save_support_plan(plan["id"], edited, expected=refreshed)


@pytest.mark.parametrize("saved", [False, True])
def test_observed_interruption_survives_mood_wait(route, monkeypatch, saved):
    start(route)
    plan = route.read()
    mastery_reader._reconcile_after_collect(route.solver, plan, route.panel)
    if saved:
        assert db.save_support_plan(
            plan["id"], {"stages": [{"level": 3, "operator": "逻各斯"}]}
        )
        assert db.save_support_plan(
            plan["id"],
            dict(decode_json(plan["support_runtime"]), carry_from_skill=1),
            runtime=True,
        )
    route.clock.now.return_value = route.panel.countdown + timedelta(seconds=15)
    route.solver.op_data.dorm_mood_estimates.update(
        {"逻各斯": (14.7, datetime.now()), "维伊": (1, datetime.now())}
    )
    observed = Mock(
        side_effect=[("维伊", plan["char_name"]), ("逻各斯", plan["char_name"])]
    )
    monkeypatch.setattr(runtime, "_observed_support", observed)
    prepare = (
        runtime.prepare_plan_supports if saved else runtime.prepare_legacy_support_mood
    )
    with pytest.raises(SupportMoodWait):
        prepare(route.solver, route.read(), 3)
    assert not route.read()["support_runtime"]
    route.solver.op_data.dorm_mood_estimates["维伊"] = (24, datetime.now())
    prepare(route.solver, route.read(), 3)
    assert mastery._get_plan_route(route.read(), 3)["operator"] == "维伊"


@pytest.mark.parametrize("cached", [False, True])
def test_start_checks_work_before_correcting_the_trainee(route, monkeypatch, cached):
    start(route)
    plan = route.read()
    mastery_reader._reconcile_after_collect(route.solver, plan, route.panel)
    route.clock.now.return_value = route.panel.countdown + timedelta(seconds=15)
    route.solver.op_data.dorm_mood_estimates["逻各斯"] = (14.7, datetime.now())
    room = mastery_reader.RoomState(
        "empty",
        support_slot="逻各斯",
        train_slot="能天使" if cached else "",
        slots_reliable=cached,
    )
    monkeypatch.setattr(
        "arknights_mower.utils.mastery_recommendation.get_mastery_requirement_error",
        lambda _: None,
    )
    monkeypatch.setattr(mastery, "_read_train_countdown3", lambda _: ("failed", None))
    monkeypatch.setattr(
        mastery, "_read_slots_checked", lambda _: ("逻各斯", "能天使", [], True)
    )
    monkeypatch.setattr(mastery_reader, "_read_slot_mastery_tier", lambda *_: 2)
    monkeypatch.setattr(
        mastery, "_confirm_training_started", Mock(return_value="started")
    )
    solver = route.solver
    solver.choose_train = Mock()
    solver.train_scene.side_effect = [
        Scene.TRAIN_MAIN,
        Scene.TRAIN_MAIN,
        Scene.TRAIN_SKILL_SELECT,
        Scene.TRAIN_MAIN,
        Scene.TRAIN_SKILL_SELECT,
        Scene.TRAIN_SKILL_UPGRADE,
    ]
    mastery._start_new_training(solver, route.read(), room=room)
    solver.choose_train.assert_called_once_with(["Current", plan["char_name"]])
    assert mastery._get_plan_route(route.read(), 3)["operator"] == "维伊"


@pytest.mark.parametrize("saved", [True, False])
@pytest.mark.parametrize("support", ["逻各斯", "维伊"])
def test_missing_countdown_only_invalidates_interrupted_route(route, saved, support):
    start(route)
    plan = route.read()
    plan["swap_frozen"] = 1
    old = plan["support_runtime"]
    if saved:
        plan["support_plan"] = {"stages": [{"level": 2, "operator": "逻各斯"}]}
    route.clock.now.return_value = route.now + timedelta(hours=2)
    route.panel.countdown = None
    route.panel.countdown_state = "failed"
    room = mastery_reader.RoomState(
        "training",
        route.panel,
        support_slot=support,
        train_slot=route.panel.operator_name,
        slots_reliable=True,
    )
    mastery_reader._refresh_training_plan(route.solver, plan, room)
    assert route.read()["support_runtime"] == (
        old if saved or support == "逻各斯" else None
    )


@pytest.mark.parametrize("invalid", ["{", "[1]"])
def test_corrupt_legacy_work_does_not_prevent_freezing_confirmed_swap(route, invalid):
    plan = route.read()
    plan["support_runtime"] = invalid
    assert mastery._try_swap(route.solver, plan, "逻各斯", 2)
    assert route.read()["swap_frozen"] == 1
    assert not runtime._carried_halving(plan, 3, ("逻各斯", route.panel.operator_name))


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
    state.record_route_work(
        plan, 2, ("艾丽妮", route.panel.operator_name), arranged=True
    )
    assert not plan["support_runtime"]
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
