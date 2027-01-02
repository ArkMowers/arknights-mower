"""共享心情引擎的边界、持久化和首次确认离线验证。"""

import copy
import hashlib
import json
import logging
import os
import pickle
import shutil
import subprocess
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from arknights_mower.solvers.base_scheduler import mood_reading, staffing_confirmation
from arknights_mower.tests import dorm_recovery_tests
from arknights_mower.tests.mass_mood_recovery_tests import solver as solver
from arknights_mower.tests.room_scroll_recovery_tests import (
    five_slot_room as five_slot_room,
)
from arknights_mower.utils import calculated_mood, config
from arknights_mower.utils.calculated_mood import CalculatedMood, sync_model

NOW = datetime(2026, 9, 30, 8)
dorm_solver = dorm_recovery_tests.solver


def model(moods=None, rooms=None):
    value = CalculatedMood()
    value.at = NOW
    value.moods = dict(moods or {})
    value.rooms = rooms or {}
    value.enabled = True
    value.observed = {name: NOW for name in value.moods}
    return value


def central_model():
    value = model(
        {"阿米娅": 1, "桃金娘": 24},
        {
            "central": {"roster": ["阿米娅"], "level": 5},
            "room_1_1": {"roster": ["桃金娘"], "facility": "trade", "level": 3},
        },
    )
    value.stages = {"阿米娅": (2, 80), "桃金娘": (2, 70)}
    return value


def test_exhausted_global_skill_stops_at_exact_zero_and_query_splits_agree():
    direct = central_model()
    split = copy.deepcopy(direct)
    direct.advance(NOW + timedelta(hours=20))
    for seconds in (107, 1568, 3599, 3600, 6500, 13511, 30002, 72000):
        split.advance(NOW + timedelta(seconds=seconds))
    exhaustion = 1 / 0.95
    expected = 24 - exhaustion * 0.7 - (20 - exhaustion) * 0.75
    assert direct.moods["阿米娅"] == 0
    assert direct.moods["桃金娘"] == pytest.approx(expected, abs=1e-10)
    assert split.moods == pytest.approx(direct.moods, abs=1e-10)


@pytest.mark.parametrize("hours", [0, 1])
def test_mood_snapshot_protects_shared_moods_and_rates(hours):
    value = central_model()
    now = NOW + timedelta(hours=hours)
    previous = value.value("阿米娅", now)
    moods, rates = value.snapshot(now)
    for values in (moods, rates):
        with pytest.raises(TypeError):
            values["阿米娅"] = 42
    assert value.value("阿米娅", now) == previous


def test_future_queries_and_deadlines_leave_live_state_unchanged():
    value = central_model()
    old = pickle.dumps(value)
    assert value.value("桃金娘", NOW + timedelta(hours=20)) < 10
    assert value.deadline("阿米娅", 0, NOW) == pytest.approx(
        NOW + timedelta(hours=1 / 0.95), abs=timedelta(microseconds=5)
    )
    assert pickle.dumps(value) == old


def test_recovery_deadline_accepts_already_reached_personal_upper_limit():
    value = model({"桃金娘": 23}, {"dormitory_1": {"roster": ["桃金娘"], "level": 5}})
    assert value.deadline("桃金娘", 20, NOW) == NOW
    assert value.deadline("桃金娘", 24, NOW) == NOW + timedelta(hours=1 / 4.15)


def test_success_event_once_and_readback_before_delayed_event_is_not_deducted_twice():
    value = model({"桃金娘": 20})
    start = NOW + timedelta(minutes=1)
    assert value.begin_event("batch", {"桃金娘": -4}, start)
    assert value.observe("桃金娘", 16, start + timedelta(seconds=2))
    assert not value.event("batch", {"桃金娘": -4}, start + timedelta(seconds=3))
    assert value.moods["桃金娘"] == 16
    assert value.event("second", {"桃金娘": -2}, start + timedelta(seconds=4))
    assert not value.event("second", {"桃金娘": -2}, start + timedelta(seconds=5))
    assert value.moods["桃金娘"] == 14
    assert not value.observe("桃金娘", 20, start)
    assert value.moods["桃金娘"] == 14


def test_one_readback_bounds_completed_batches_and_preserves_pending_ones():
    value = model({"桃金娘": 20, "阿米娅": 19})
    changes = {"桃金娘": -1}
    for index in range(2050):
        assert value.begin_event(str(index), changes, NOW)
    later = NOW + timedelta(minutes=1)
    assert value.begin_event("other", {"阿米娅": -1}, NOW)
    assert value.begin_event("later", changes, later)
    assert value.observe("桃金娘", 16, NOW)
    assert len(value.events) == 2048
    assert set(value.pending_events) == {"other", "later"}
    assert value.event_watermark == NOW
    assert "0" not in value.events
    assert not value.event("0", changes, NOW)
    assert not value.event("2049", changes, later)
    assert value.event("later", changes, later)
    assert value.moods["桃金娘"] == 15
    assert len(value.events) == 2048


def test_restore_bounds_event_history_and_late_readback_keeps_the_watermark():
    value = model({"桃金娘": 20})
    value.events = {
        str(index): NOW + timedelta(seconds=index) for index in reversed(range(4096))
    }
    assert value.begin_event("pending", {"桃金娘": -1}, NOW)
    restored = pickle.loads(pickle.dumps(value)).restore()
    assert len(restored.events) == 2048
    assert "2047" not in restored.events and "2048" in restored.events
    cutoff = NOW + timedelta(seconds=2047)
    assert restored.event_watermark == cutoff
    assert "桃金娘" not in restored.moods
    assert restored.observe("桃金娘", 19, NOW + timedelta(seconds=1))
    assert not restored.pending_events
    assert len(restored.events) == 2048
    assert restored.event_watermark == cutoff
    assert not restored.event("2047", {"桃金娘": -1}, cutoff)
    assert restored.moods["桃金娘"] == 19


def test_uncertain_restart_requires_observation_and_hash_mismatch_discards_state():
    value = model({"桃金娘": 20, "阿米娅": 19})
    value.begin_event("uncertain", {"桃金娘": -4}, NOW)
    restored = pickle.loads(pickle.dumps(value)).restore()
    assert "桃金娘" not in restored.moods
    assert restored.moods["阿米娅"] == 19
    assert restored.observe("桃金娘", 16, NOW + timedelta(seconds=1))
    assert not restored.event("uncertain", {"桃金娘": -4}, NOW + timedelta(seconds=2))
    value.rules_hash = "old"
    assert value.restore().moods == {}


@pytest.mark.parametrize("invalid", [-1, 25, float("nan"), float("inf"), None])
def test_invalid_observation_preserves_previous_value(invalid):
    value = model({"桃金娘": 12})
    assert not value.observe("桃金娘", invalid, NOW)
    assert value.moods["桃金娘"] == 12


def enable(solver, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(calculated_mood, "datetime", Clock)
    monkeypatch.setattr(
        "arknights_mower.utils.mastery_recommendation.get_cultivate_snapshot",
        lambda: None,
    )
    config.conf.test_mood_calculation = True
    data = solver.op_data
    for room, slots in data.plan.items():
        if room.startswith("room_"):
            for slot in slots:
                slot.facility = "manufacture"
    for op in data.operators.values():
        data.mood_model.observe(op.name, 12, NOW)
    sync_model(data, NOW)
    return data


def observed_single_room(solver, monkeypatch, second, *, growth=None):
    from arknights_mower.utils.dorm_recovery import (
        record_recovery_target,
        recovery_managers,
    )
    from arknights_mower.utils.operators import Operator

    data = enable(solver, monkeypatch)
    if growth is not None:
        monkeypatch.setattr(
            "arknights_mower.utils.mastery_recommendation.get_cultivate_snapshot",
            lambda: growth,
        )
    room = "dormitory_1"
    data.facility_levels[room] = 5
    for name in data.get_current_room(room, True):
        if name:
            data.operators[name].current_room = ""
    names = ["安赛尔", second, "芬", "香草", "黑角"]
    for index, (name, mood) in enumerate(zip(names, (24, 24, 12, 4, 24), strict=True)):
        data.add(
            Operator(
                name,
                "",
                current_room=room,
                current_index=index,
                mood=mood,
                time_stamp=NOW,
            )
        )
        data.mood_model.observe(name, mood, NOW)
    assert data.get_current_room(room, True) == names
    stages = calculated_mood.known_operator_stages(data)
    managers = recovery_managers(data, room, names, stages=stages)
    record_recovery_target(data, room, data.operators["芬"], 2, managers, names, stages)
    return data


@pytest.mark.parametrize(
    "second,expected_rate,targets",
    [("夜刀", -4.55, {"安赛尔": "芬"}), ("芙蓉", -4.55, {}), ("琴柳", -4.7, {})],
)
def test_sync_model_forecasts_one_observed_recipient(
    solver, monkeypatch, second, expected_rate, targets
):
    data = observed_single_room(solver, monkeypatch, second)
    value = sync_model(data, NOW)
    assert value.rooms["dormitory_1"]["singleRecipient"] == "芬"
    assert value.single_targets == targets
    assert data.calculated_mood("芬", NOW) == 12
    assert data.calculated_mood_rate("芬", NOW) == expected_rate
    assert data.calculated_mood_rate("香草", NOW) == -4
    assert data.calculated_mood_deadline("芬", 12, NOW) == NOW
    assert data.calculated_mood_deadline("香草", 8, NOW) == NOW + timedelta(hours=1)
    deadline = data.calculated_mood_deadline("芬", 16, NOW)
    expected = NOW + timedelta(hours=4 / -expected_rate)
    assert abs(deadline - expected) <= timedelta(microseconds=1)
    assert value.automatic_targets == {}
    assert data.operators["芬"].mood == 12 and data.operators["香草"].mood == 4


def test_confirmed_move_settles_each_roster_for_its_own_duration(solver, monkeypatch):
    data = observed_single_room(solver, monkeypatch, "夜刀")
    value = sync_model(data, NOW)
    click = NOW + timedelta(minutes=15)
    read = click + timedelta(minutes=5)
    with value.apply_room_readings(data, read, confirmed_at=click):
        data.operators["安赛尔"].current_room = ""
    assert value.barriers["安赛尔"] == click
    assert value.at == read
    assert value.moods["芬"] == pytest.approx(12 + 4.55 / 4 + 4 / 12)
    assert value.moods["香草"] == pytest.approx(4 + 4 / 3)


def test_dorm_timer_refines_mood_until_a_roommate_moves(solver, monkeypatch):
    data = observed_single_room(solver, monkeypatch, "琴柳")
    value = sync_model(data, NOW)
    room = "dormitory_1"
    due = NOW + timedelta(hours=3)
    with value.apply_room_readings(data, NOW, recovery_deadlines={"芬": due}):
        value.observe("芬", 12, NOW)
    assert data.calculated_mood_deadline("芬", 24, NOW, max_hours=2) is None
    assert data.calculated_mood_deadline("芬", 18, NOW) == NOW + timedelta(minutes=90)
    assert data.calculated_mood("芬", NOW + timedelta(hours=1)) == 16
    at = NOW + timedelta(hours=1)
    value.observe("芬", 16.5, at)
    assert data.calculated_mood_rate("芬", at) == -3.75
    assert data.calculated_mood_deadline("芬", 24, at) == due
    assert data.calculated_mood_deadline("芬", 24, due) == due
    assert data.calculated_mood_deadline(
        "芬", 24, due + timedelta(minutes=1)
    ) == due + timedelta(minutes=1)
    projected = data.project_arrangements(
        [{room: ["安赛尔", "黑角", "芬", "香草", "琴柳"]}], now=at
    )
    assert "recoveryTimers" not in projected.mood_model.rooms[room]
    assert data.calculated_mood_deadline("芬", 24, at) == due
    data.operators["琴柳"].current_room = ""
    assert "recoveryTimers" not in value.rooms[room]
    assert data.calculated_mood_rate("芬", at) == -4


@pytest.mark.parametrize(
    "change", ["missing", "expired", "full", "invalidated", "event"]
)
def test_recovery_timer_requires_current_evidence(solver, monkeypatch, change):
    data = observed_single_room(solver, monkeypatch, "琴柳")
    value = sync_model(data, NOW)
    due = NOW + timedelta(hours=3)
    with value.apply_room_readings(data, NOW, recovery_deadlines={"芬": due}):
        value.observe("芬", 12, NOW)
    assert value.deadline("芬", 24, NOW) == due
    at = NOW + timedelta(minutes=1)
    if change == "invalidated":
        data.invalidate_dorm_time("dormitory_1")
    elif change == "event":
        value.event("charge", {"芬": 10}, at)
    else:
        times = {"expired": {"芬": NOW}, "full": {"芬": due}}.get(change, {})
        with value.apply_room_readings(data, at, recovery_deadlines=times):
            value.observe("芬", 24 if change == "full" else 13, at)
    assert value.deadline("芬", 24, at) != due
    assert "芬" not in value.rooms["dormitory_1"].get("recoveryTimers", {})


@pytest.mark.parametrize(
    "manager,before,after",
    [("冰酿", 4.4, 4.8), ("波卜", 4.22, 4.21), ("冻河", 4.12, 4.11)],
)
def test_measured_dorm_rate_tracks_unfinished_roommates(manager, before, after):
    room = "dormitory_1"
    # 加入实测速率相对配置的偏差，验证跨段后只计算技能差额。
    measured = before + 0.1
    moods = {manager: 24, "芬": 24 - measured, "香草": 24 - measured * 3}
    value = model(moods, {room: {"level": 5, "roster": list(moods)}})
    value.positions = {name: (room, i) for i, name in enumerate(moods)}
    first = NOW + timedelta(hours=1)
    deadlines = {"芬": first, "香草": NOW + timedelta(hours=3)}
    for name in deadlines:
        value.observe(name, moods[name], NOW, recovery_deadlines=deadlines)
    assert value.snapshot(NOW)[1]["香草"] == pytest.approx(-measured)
    assert value.snapshot(first)[1]["香草"] == pytest.approx(-(after + 0.1))
    due = first + timedelta(hours=2 * measured / (after + 0.1))
    assert abs(value.deadline("香草", 24, NOW) - due) <= timedelta(microseconds=5)
    assert value.value("香草", due - timedelta(seconds=1)) < 24
    assert value.value("香草", due + timedelta(seconds=1)) == 24


@pytest.mark.parametrize("manager,limit", [("刺玫", 18), ("撷英调香师", 20)])
@pytest.mark.parametrize("phase", [0, 2])
def test_measured_dorm_rate_loses_only_unlocked_fatigue_bonus(manager, limit, phase):
    room = "dormitory_1"
    moods = {manager: 24, "芬": limit - 4}
    value = model(moods, {room: {"level": 5, "roster": list(moods)}})
    value.positions = {name: (room, i) for i, name in enumerate(moods)}
    value.stages = {manager: (phase, 1)}
    original = NOW + timedelta(hours=(24 - moods["芬"]) / 4)
    value.observe("芬", moods["芬"], NOW, recovery_deadlines={"芬": original})
    at = NOW + timedelta(hours=1)
    assert value.snapshot(NOW)[1]["芬"] == -4
    rate = 3.9 if phase == 2 else 4
    assert value.snapshot(at)[1]["芬"] == pytest.approx(-rate)
    due = at + timedelta(hours=(24 - limit) / rate)
    assert abs(value.deadline("芬", 24, NOW) - due) <= timedelta(microseconds=5)

    # 读到完全相同的心情时，不能按跨段前的倒计时再次扣减技能差额。
    later = value.deadline("芬", 23, NOW)
    value.advance(later)
    assert value.observe("芬", value.moods["芬"], later)
    assert value.snapshot(later)[1]["芬"] == pytest.approx(-rate)
    assert abs(value.deadline("芬", 24, later) - due) <= timedelta(microseconds=5)


@pytest.fixture
def multi_source_room(dorm_solver, monkeypatch):
    from arknights_mower.utils.operators import Operator
    from arknights_mower.utils.plan import Plan, PlanConfig, Room

    room = "dormitory_1"
    moods = {"安赛尔": 24, "芙蓉": 24, "香草": 4, "芬": 12, "黑角": 24}
    names = list(moods)
    slots = [Room(n, "", []) for n in names[:2] + ["Free"] * 3]
    dorm_solver.global_plan["default_plan"] = Plan(
        {room: slots}, PlanConfig("", "", "", ope_resting_priority="香草")
    )
    assert dorm_solver.initialize_operators() is None
    monkeypatch.setattr(calculated_mood, "_runtime", threading.local())
    data = enable(dorm_solver, monkeypatch)
    monkeypatch.setattr(
        "arknights_mower.utils.dorm_candidates.datetime", calculated_mood.datetime
    )
    data.facility_levels[room] = 5
    for index, (name, mood) in enumerate(moods.items()):
        if name not in data.operators:
            data.add(Operator(name, ""))
        op = data.operators[name]
        op.current_room, op.current_index = room, index
        op.mood, op.time_stamp = mood, NOW
        data.mood_model.observe(name, mood, NOW)
    runtime = calculated_mood._shared_runtime()
    calculate = MagicMock(wraps=runtime.calculate)
    monkeypatch.setattr(runtime, "calculate", calculate)

    def runtime_result():
        rates = data.calculated_mood_rates(NOW)
        payload = json.loads(calculate.call_args.args[0])
        dorm = payload["rooms"][room]
        assert dorm["roster"] == names and payload["singleTargets"] == {}
        return dorm.get("singleRecipient"), rates["香草"], rates["芬"]

    return room, names, moods, runtime_result


def test_multi_source_final_arrangement_uses_measured_recipient(
    dorm_solver, multi_source_room
):
    room, names, moods, runtime_result = multi_source_room
    dorm_solver.task.plan = {room: names.copy()}
    # 香草距满 20 点，芬距满 12 点；两份倒计时分别对应每小时 4 和 4.55 点。
    seconds = {"香草": 18000, "芬": 9495}
    rows = [
        dict(agent=n, measured_mood=moods[n], recovery_seconds=seconds.get(n))
        for n in names
    ]
    dorm_solver.get_agent_from_room = MagicMock(return_value=rows)

    dorm_solver.agent_arrange_room({}, room, dorm_solver.task.plan)

    assert not dorm_solver.task.plan and dorm_solver.tasks == [dorm_solver.task]
    dorm_solver.get_agent_from_room.assert_called_once()
    assert dorm_solver.get_agent_from_room.call_args.kwargs["read_dorm_evidence"]
    dorm_solver.choose_agent.assert_not_called()
    dorm_solver.tap_confirm.assert_not_called()
    assert runtime_result() == ("芬", -4, -4.55)


@pytest.mark.parametrize("readable", [False, True])
def test_final_read_retires_old_protection_without_a_scheduling_target(
    dorm_solver, multi_source_room, readable
):
    from arknights_mower.utils.dorm_recovery import (
        active_recovery_position,
        record_recovery_target,
        recovery_managers,
        verify_final_recovery,
    )

    room, names, moods, runtime_result = multi_source_room
    data = dorm_solver.op_data
    old = data.operators["香草"]
    managers = recovery_managers(data, room, names, stages={})
    record_recovery_target(data, room, old, 2, managers, names, {})
    assert runtime_result() == ("香草", -4.55, -4)
    data.config.free_room_exclusions.append(old.name)
    seconds = {"香草": 18000, "芬": 9495} if readable else {}
    rows = [
        dict(agent=n, measured_mood=moods[n], recovery_seconds=seconds.get(n))
        for n in names
    ]
    assert not verify_final_recovery(
        data, room, names, rows, group_transitions={}, can_repair=True
    )
    assert active_recovery_position(data, old) is None
    result = runtime_result()
    assert result[0] == ("芬" if readable else None)
    if readable:
        assert result[1:] == (-4, -4.55)


def test_multi_source_ordinary_read_tracks_measured_recipient(
    dorm_solver, multi_source_room, five_slot_room, monkeypatch
):
    from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes

    room, names, moods, runtime_result = multi_source_room
    data = dorm_solver.op_data
    reader, _, _, screen_names, _ = five_slot_room(False)
    screen_names[:] = names
    reader.op_data = data
    reader.task = SchedulerTask(task_type=TaskTypes.SHIFT_ON)
    reader.tasks = [reader.task]
    reader.detect_room.return_value = room
    reader.choose_agent, reader.tap_confirm = MagicMock(), MagicMock()
    reader.sleep = lambda _: reader.recog.update()
    monkeypatch.setattr("arknights_mower.solvers.record.save_agent_action", MagicMock())
    read_name = reader.read_screen.side_effect
    resident = None

    def read(image, *, type, cord=None):
        nonlocal resident
        if type == "name":
            resident = read_name(image, type=type)
            return resident
        assert type == "time"
        return str(timedelta(seconds=seconds[resident]))

    reader.read_screen.side_effect = read
    reader.read_accurate_mood = lambda image: moods[resident]
    assert all(not op.dorm_recovery_room for op in data.operators.values())
    results = []
    for seconds in ({"香草": 18000, "芬": 9495}, {"香草": 15824, "芬": 10800}):
        data.invalidate_dorm_time(room)
        rows = reader.get_agent_from_room(room)
        assert {
            r["agent"]: r["recovery_seconds"] for r in rows if r.get("recovery_seconds")
        } == seconds
        results.append(runtime_result())

    reader.choose_agent.assert_not_called()
    reader.tap_confirm.assert_not_called()
    assert reader.tasks == [reader.task] and not reader.task.plan
    assert results == [("芬", -4, -4.55), ("香草", -4.55, -4)]


@pytest.fixture
def changed_dorm_reader(dorm_solver, five_slot_room, monkeypatch):
    from arknights_mower.utils.operators import Operator

    room = dorm_recovery_tests.ROOM
    old_names = ["杜林", "车尔尼", "爱丽丝", "岳羽由加莉"]
    for op in dorm_solver.op_data.operators.values():
        if op.current_room == room:
            op.current_room, op.current_index = "", -1
    data = enable(dorm_solver, monkeypatch)
    for index, name in enumerate(old_names):
        if name not in data.operators:
            data.add(Operator(name, ""))
        op = data.operators[name]
        op.current_room, op.current_index = room, index
        data.mood_model.observe(name, 24, NOW)
    sync_model(data, NOW)
    reader, _, _, names, _ = five_slot_room(False, empty=(4,))
    names[:] = ["杜林", "聆音", "黑键", "岳羽由加莉", ""]
    reader.op_data = data
    reader.detect_room.return_value = room
    reader.sleep = lambda _: reader.recog.update()

    monkeypatch.setattr(calculated_mood, "datetime", datetime)
    data.mood_model.at = datetime.now()
    return reader, room, old_names, names


@pytest.mark.parametrize("matched", [False, True])
def test_confirmation_time_requires_the_submitted_roster(
    changed_dorm_reader, matched, monkeypatch
):
    from arknights_mower.solvers import base_schedule
    from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes

    reader, room, old, names = changed_dorm_reader
    reader.task = SchedulerTask(task_type=TaskTypes.SELF_CORRECTION)
    model = reader.op_data.mood_model
    reader.read_accurate_mood = lambda _: 19
    clicked = model.at

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clicked + timedelta(seconds=2)

    monkeypatch.setattr(base_schedule, "datetime", Clock)
    submitted = names if matched else [*old, ""]
    reader.get_agent_from_room(room, confirmation=(clicked, submitted))
    assert model.observed["黑键"] == Clock.now()
    assert model.barriers["黑键"] == (clicked if matched else Clock.now())


@pytest.mark.parametrize("interrupt", [False, True])
def test_dorm_read_calculates_only_observed_rosters(
    changed_dorm_reader, monkeypatch, interrupt, caplog
):
    reader, room, old_names, names = changed_dorm_reader
    data = reader.op_data

    def read_mood(image):
        if interrupt and image[0, 0] == 14:
            raise RuntimeError("宿舍读房中断")
        return 19 if image[0, 0] == 13 else 24

    reader.read_accurate_mood = read_mood
    save = MagicMock()
    monkeypatch.setattr("arknights_mower.solvers.record.save_agent_action", save)
    seen = []
    rates = calculated_mood.shared_rates

    def record(payload):
        seen.append(payload["rooms"][room]["roster"].copy())
        return rates(payload)

    monkeypatch.setattr(calculated_mood, "shared_rates", record)
    if interrupt:
        with pytest.raises(RuntimeError, match="宿舍读房中断"):
            reader.get_agent_from_room(room)
        assert data.get_current_room(room, True) == [*old_names, ""]
        assert data.mood_model.rooms[room]["roster"] == old_names
        save.assert_not_called()
        interrupt = False

    rows = reader.get_agent_from_room(room)
    assert [row["agent"] for row in rows] == names
    assert data.calculated_mood_rate("黑键") is not None
    assert names[:-1] in seen
    assert all(roster in (old_names, names[:-1]) for roster in seen), seen
    assert "黑键的单回来源尚未确定" not in caplog.text
    stamp = data.mood_model.observed["黑键"]
    assert data.operators["黑键"].time_stamp == stamp
    stored = next(call for call in save.call_args_list if call.args[0] == "黑键")
    assert stored.kwargs["current_time"] == stamp


@pytest.mark.parametrize("stop_at", ["before_write", "after_sqlite"])
def test_dorm_read_stop_keeps_sqlite_and_model_together(
    changed_dorm_reader, income_db, monkeypatch, stop_at
):
    from arknights_mower.solvers import record
    from arknights_mower.utils.csleep import MowerExit, cancellation_scope

    reader, room, old_names, names = changed_dorm_reader
    data = reader.op_data
    stopped = threading.Event()

    def read_mood(image):
        if stop_at == "before_write" and image[0, 0] == 14:
            stopped.set()
        return 19 if image[0, 0] == 13 else 24

    reader.read_accurate_mood = read_mood
    save = record.save_agent_action

    def save_and_stop(name, *args, **kwargs):
        save(name, *args, **kwargs)
        if stop_at == "after_sqlite" and name == "黑键":
            stopped.set()

    monkeypatch.setattr(record, "save_agent_action", save_and_stop)
    with cancellation_scope(stopped.is_set), pytest.raises(MowerExit):
        reader.get_agent_from_room(room)

    rows = record._fetchall(
        'SELECT name, current_index, mood, "current_time" FROM agent_action ORDER BY rowid'
    )
    if stop_at == "before_write":
        assert rows == []
        assert data.get_current_room(room, True) == [*old_names, ""]
        assert data.mood_model.rooms[room]["roster"] == old_names
        return

    assert [name for name, *_ in rows] == names[:-1]
    assert data.get_current_room(room, True) == names
    assert data.mood_model.rooms[room]["roster"] == names[:-1]
    assert rows[2][2] == 19
    assert 19 <= data.mood_model.moods["黑键"] < 24
    for index, (name, bed, mood, stamp) in enumerate(rows):
        op = data.operators[name]
        assert data.mood_model.positions[name] == (room, index)
        assert (op.current_room, op.current_index, op.mood) == (room, bed, mood)
        assert (
            data.mood_model.observed[name]
            == op.time_stamp
            == datetime.fromisoformat(stamp)
        )


def test_new_room_read_overrides_a_cached_recipient_after_promotion(
    solver, monkeypatch
):
    from arknights_mower.utils.dorm_recovery import (
        record_recovery_target,
        recovery_managers,
    )
    from arknights_mower.utils.schedule_roster import _operator_ids_by_name

    operator_id = next(iter(_operator_ids_by_name()["波登可"]))
    growth = {
        "data": {"characters": [{"id": operator_id, "evolvePhase": 0, "level": 1}]}
    }
    data = observed_single_room(solver, monkeypatch, "波登可", growth=growth)
    room = "dormitory_1"
    assert data.calculated_mood_rate("芬", NOW) == pytest.approx(-4.55)
    assert data.calculated_mood_rate("香草", NOW) == -4
    assert data.mood_model.single_targets == {}

    promoted = {
        "data": {"characters": [{"id": operator_id, "evolvePhase": 1, "level": 1}]}
    }
    monkeypatch.setattr(
        "arknights_mower.utils.mastery_recommendation.get_cultivate_snapshot",
        lambda: promoted,
    )
    assert data.calculated_mood_rates()["香草"] == pytest.approx(-4.8)
    assert data.mood_model.automatic_targets
    assert "singleRecipient" not in data.mood_model.rooms[room]

    stages = calculated_mood.known_operator_stages(data)
    names = data.get_current_room(room, True)
    record_recovery_target(
        data,
        room,
        data.operators["芬"],
        2,
        recovery_managers(data, room, names, stages=stages),
        names,
        stages,
    )
    rates = data.calculated_mood_rates()
    assert rates["芬"] == pytest.approx(-4.8)
    assert rates["香草"] == pytest.approx(-4.15)
    assert data.mood_model.rooms[room]["singleRecipient"] == "芬"
    assert data.mood_model.single_targets == data.mood_model.automatic_targets == {}


@pytest.fixture
def unquantified_dorm_recovery(monkeypatch):
    """单独模拟运行时缺失速率，避免用已可计算的单回组合触发未知状态。"""
    calculate = calculated_mood.shared_rates

    def install(*names):
        def with_missing_rates(payload):
            result = calculate(payload)
            for name in names:
                if name in result["rates"]:
                    result["rates"][name] = None
                    result["unquantified"].append(f"{name}的恢复技能未量化")
            return result

        monkeypatch.setattr(calculated_mood, "shared_rates", with_missing_rates)

    return install


@pytest.mark.parametrize("minutes", [0, 30])
def test_dorm_move_does_not_reuse_a_baseline_after_unknown_recovery(
    solver, monkeypatch, minutes, unquantified_dorm_recovery
):
    unquantified_dorm_recovery("芬")
    data = observed_single_room(solver, monkeypatch, "琴柳")
    value = sync_model(data, NOW)
    assert data.calculated_mood_rate("芬", NOW) is None
    at = NOW + timedelta(minutes=minutes)
    sync_model(data, at)
    data.operators["琴柳"].current_index = 4
    data.operators["黑角"].current_index = 1
    assert "singleRecipient" not in value.rooms["dormitory_1"]
    assert "singleRecipient" not in sync_model(data, at).rooms["dormitory_1"]
    assert data.calculated_mood("芬", at) == (None if minutes else 12)
    if minutes:
        assert data.calculated_mood_deadline("芬", 20, at) is None
        assert (data.operators["芬"].mood, data.operators["芬"].time_stamp) == (12, NOW)
        restored = pickle.loads(pickle.dumps(value)).restore()
        assert restored.value("芬", at) is None
        assert restored.observed["芬"] == NOW
        assert value.observe("芬", 14.3, at)
        assert data.calculated_mood("芬", at) == 14.3


def test_automatic_recipient_gets_highest_bonus_until_full(solver, monkeypatch):
    data = observed_single_room(solver, monkeypatch, "琴柳")
    data.operators["芬"].clear_dorm_recovery()
    value = sync_model(data, NOW)
    assert data.calculated_mood_rate("香草", NOW) == -4.7
    at = NOW + timedelta(hours=1)
    assert data.calculated_mood("芬", at) == 16
    assert data.calculated_mood_rate("芬", at) == -4
    assert data.calculated_mood("香草", at) == pytest.approx(8.7)
    assert data.calculated_mood_deadline("芬", 16, NOW) == at
    assert value.at == NOW and value.moods["芬"] == 12
    assert (
        value.single_targets == {}
        and "singleRecipient" not in value.rooms["dormitory_1"]
    )
    sync_model(data, at)
    assert data.calculated_mood("芬", at) == 16
    assert value.observe("香草", 24, at)
    assert data.calculated_mood_rate("芬", at) == -4.7
    assert data.calculated_mood("香草", at) == 24


def test_projection_moves_same_index_between_rooms_and_keeps_live_roster(
    solver, monkeypatch
):
    data = enable(solver, monkeypatch)
    original = copy.deepcopy(data.mood_model.positions)
    projected = data.project_arrangements(
        [{"dormitory_1": ["伊内丝", "Current", "Current", "Current", "Current"]}]
    )
    assert projected.mood_model.positions["伊内丝"] == ("dormitory_1", 0)
    future = NOW + timedelta(hours=1)
    assert projected.operators["伊内丝"].current_mood(
        future
    ) == projected.calculated_mood("伊内丝", future)
    assert data.mood_model.positions == original
    projected.mood_model.observe("伊内丝", 1, NOW)
    assert data.mood_model.moods["伊内丝"] == 12


@pytest.mark.parametrize("facility", ["制造站", "贸易站", "发电站"])
def test_default_disabled_product_switching_uses_plan_facility_rate(
    solver, monkeypatch, facility
):
    data = enable(solver, monkeypatch)
    assert not config.conf.product_switching.enable
    data.plan["room_1_1"][0].facility = facility
    data.plan["room_1_1"][0].agent = "伊内丝"
    sync_model(data, NOW)
    assert data.calculated_mood("伊内丝", NOW + timedelta(hours=1)) < 12


def test_toggle_off_uses_original_observation_and_exhaust_exemptions(
    solver, monkeypatch
):
    data = enable(solver, monkeypatch)
    op = data.operators["伊内丝"]
    assert op.current_mood(NOW) == 12
    config.conf.test_mood_calculation = False
    assert op.current_mood(NOW) == 24
    config.conf.test_mood_calculation = True
    for attr in ("workaholic", "exhaust_require"):
        setattr(op, attr, True)
        assert op.predict_exhaust() == NOW + timedelta(hours=24)
        setattr(op, attr, False)


def confirm_solver(solver, monkeypatch, task_type=None):
    from arknights_mower.solvers import base_schedule
    from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes

    data = enable(solver, monkeypatch)
    op = data.operators["伊内丝"]
    op.current_room, op.current_index = "dormitory_1", 2
    op.rest_in_full = True
    data.mood_model.observe(op.name, 24, NOW)
    solver.task = SchedulerTask(
        task_type=task_type or TaskTypes.SHIFT_ON,
        task_plan={op.room: [op.name]},
        time=NOW,
    )
    solver.tasks = [solver.task]
    solver.recog = SimpleNamespace(w=1920, h=1080, update=MagicMock())
    solver.tap = MagicMock()
    solver.sleep = MagicMock()
    solver.back = MagicMock()
    solver.find = MagicMock(return_value=None)
    monkeypatch.setattr(
        staffing_confirmation, "save_current_state", MagicMock(return_value=True)
    )
    return op, base_schedule


def test_real_confirmation_cancels_predicted_full_return_after_room_readback(
    solver, monkeypatch
):
    op, base = confirm_solver(solver, monkeypatch)
    # The normal room visit finds less mood than the forecast used to schedule.
    solver.op_data.mood_model.observe(op.name, 23.99, NOW)
    with pytest.raises(base.MoodArrangementChanged):
        solver.tap_confirm(op.room)
    solver.tap.assert_not_called()
    # A later normal visit proves recovery, then the same intent may be confirmed.
    solver.op_data.mood_model.observe(op.name, 24, NOW)
    solver.tap_confirm(op.room)


@pytest.mark.parametrize(
    "protection",
    [
        "execution_retained",
        "mood_physical_started",
        "backup_shift_active",
        "dorm_recovery_restore",
    ],
)
def test_confirmation_preserves_started_or_explicit_arrangements(
    solver, monkeypatch, protection
):
    op, base = confirm_solver(solver, monkeypatch)
    solver.op_data.mood_model.observe(op.name, 20, NOW)
    setattr(solver.task, protection, True)
    solver.tap_confirm(op.room)
    assert solver.task.plan == {op.room: [op.name]}


def test_real_confirmation_storage_failure_prevents_first_physical_tap(
    solver, monkeypatch
):
    op, base = confirm_solver(solver, monkeypatch)
    save = MagicMock(return_value=False)
    monkeypatch.setattr(staffing_confirmation, "save_current_state", save)
    solver.find = lambda template, **kwargs: (
        (100, 200) if template == "confirm_blue" else None
    )
    with pytest.raises(base.RecognizeError, match="无法保存"):
        solver.tap_confirm(op.room)
    save.assert_called_once_with()
    solver.tap.assert_not_called()
    assert not solver.task.mood_physical_started
    assert not solver.task.execution_retained


def test_collected_package_resources_run_with_crlf_without_node(tmp_path):
    import build_assets

    collected = build_assets._collect_arknights_mower_datas()
    package = tmp_path / "arknights_mower"
    for source, destination in collected:
        if destination != "arknights_mower/data/mood" and not (
            destination == "arknights_mower/data/riic"
            and Path(source).name == "operators.json"
        ):
            continue
        target = tmp_path / destination / Path(source).name
        target.parent.mkdir(parents=True, exist_ok=True)
        text = Path(source).read_text("utf-8")
        target.write_bytes(text.replace("\n", "\r\n").encode("utf-8"))
    runtime = package / "utils" / "calculated_mood.py"
    runtime.parent.mkdir()
    shutil.copyfile(calculated_mood.__file__, runtime)
    script = """import importlib.util,json,sys
spec=importlib.util.spec_from_file_location('shipped_mood',sys.argv[1]); module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
print(json.dumps(module.shared_rates({'moods':{'能天使':24},'rooms':{'room_1_1':{'roster':['能天使'],'facility':'manufacture','level':3}}})['rates']))
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(runtime)],
        cwd=tmp_path,
        env={
            key: value
            for key, value in {**os.environ, "PATH": ""}.items()
            if key != "PYTHONPATH"
        },
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(result.stdout)["能天使"] == 1


def test_changed_bundled_catalog_is_rejected_before_runtime_initialization(
    tmp_path, monkeypatch
):
    mood = tmp_path / "mood"
    shutil.copytree(calculated_mood._DATA, mood)
    catalog = tmp_path / "riic/operators.json"
    catalog.parent.mkdir()
    source = calculated_mood._DATA.parent / "riic/operators.json"
    catalog.write_text(source.read_text("utf-8") + " ", encoding="utf-8")
    monkeypatch.setattr(calculated_mood, "_DATA", mood)
    monkeypatch.setattr(calculated_mood, "_runtime", threading.local())
    with pytest.raises(RuntimeError, match="心情计算资源校验失败"):
        calculated_mood._shared_runtime()
    assert not hasattr(calculated_mood._runtime, "context")


def test_catalog_change_alone_invalidates_saved_calculated_mood(tmp_path, monkeypatch):
    value = model({"桃金娘": 20})
    manifest = json.loads((calculated_mood._DATA / "source.json").read_text("utf-8"))
    code = (calculated_mood._DATA / "runtime.js").read_text("utf-8").encode("utf-8")
    changed_catalog = b'{"operators":[]}'
    manifest["catalog_sha256"] = hashlib.sha256(changed_catalog).hexdigest()
    manifest["rules_sha256"] = hashlib.sha256(code + changed_catalog).hexdigest()
    (tmp_path / "source.json").write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setattr(calculated_mood, "_DATA", tmp_path)
    assert value.restore().moods == {}


@pytest.mark.parametrize(
    ("case", "visited", "drags"),
    [
        ("all", ["factory", "recycle", "meeting", "room_1_3", "room_1_1"], 0),
        ("unavailable_recycle", ["factory", "meeting", "room_1_3", "room_1_1"], 0),
        ("cached_meeting", ["factory", "recycle", "room_1_1", "room_1_3"], 1),
        (
            "moved_occupant",
            ["factory", "recycle", "meeting", "room_1_3", "room_1_1"],
            0,
        ),
        (
            "gaming_room",
            ["factory", "gaming_1", "meeting", "recycle", "room_1_1", "room_1_3"],
            1,
        ),
    ],
)
def test_mood_patrol_reads_each_room_with_fewer_map_drags(solver, case, visited, drags):
    from arknights_mower.utils import segment
    from arknights_mower.utils.operators import Operator
    from arknights_mower.utils.scene import Scene

    dorms = ["dormitory_1", "dormitory_2"]
    rooms = {*dorms, "factory", "meeting", "recycle", "room_1_1", "room_1_3"}
    if case == "gaming_room":
        rooms.add("gaming_1")
    solver.op_data.facility_levels["train"] = 0
    solver._recycle_unavailable = case == "unavailable_recycle"
    solver.op_data.operators = {
        room: Operator(room, room, current_room=room) for room in rooms
    }
    if case == "cached_meeting":
        # 两小时后进入巡检候选，房内心情缓存仍在两小时半的复用窗口内。
        solver.op_data.operators["meeting"].time_stamp = NOW - timedelta(minutes=135)
    if case == "moved_occupant":
        solver.op_data.operators["银灰"] = Operator(
            "银灰", "room_1_1", current_room="room_1_1", time_stamp=NOW
        )

    anchor_x = 1030
    current_room = None
    swipes = []
    entries = []
    solver.recog = SimpleNamespace(img=None, w=1920, h=1080)
    del solver.enter_room

    def anchor():
        return ((anchor_x, 150), (anchor_x + 100, 262))

    def tap(rectangle, **_):
        nonlocal current_room
        x, y = rectangle.mean(axis=0)
        (current_room,) = (
            room
            for room, bounds in segment.base(None, anchor()).items()
            if room in rooms
            and bounds[0][0] < x < bounds[2][0]
            and bounds[0][1] < y < bounds[2][1]
        )
        entries.append(current_room)

    def back():
        nonlocal anchor_x, current_room
        # 模拟房间返回后地图保留的可见范围。会客室返回时能看到 B103。
        if current_room == "meeting":
            anchor_x = 260
        elif current_room in ("factory", "recycle"):
            anchor_x = 150
        elif current_room in ("room_1_1", "room_1_3"):
            anchor_x = 1630
        current_room = None

    def swipe(_start, offset, **_):
        nonlocal anchor_x
        swipes.append(offset)
        anchor_x = 1030

    def unexpected_device_action(*args, **kwargs):
        pytest.fail("离线巡检不应等待画面或恢复基建入口")

    solver.scene = lambda: (
        Scene.INFRA_MAIN if current_room is None else Scene.INFRA_DETAILS
    )
    solver.find = lambda name: (
        anchor() if name == "control_central" and current_room is None else None
    )
    solver.detect_room = lambda: current_room
    solver.tap, solver.back, solver.swipe_noinertia = tap, back, swipe
    solver.sleep = solver.back_to_index = solver.back_to_infrastructure = (
        unexpected_device_action
    )

    def read_room(room, **_):
        if case == "moved_occupant" and room == "room_1_3":
            solver.op_data.operators["room_1_1"].current_room = "room_1_3"

    solver._read_room_mood = MagicMock(side_effect=read_room)

    assert solver._read_agent_mood() is None
    assert len(swipes) == drags
    assert entries == dorms + visited
    assert [call.args[0] for call in solver._read_room_mood.call_args_list] == entries
    assert all(
        not call.kwargs["force_mood"] for call in solver._read_room_mood.call_args_list
    )
    assert current_room is None


def test_initialization_reads_all_staffed_facilities_once_despite_recent_cache(
    solver, monkeypatch
):
    from arknights_mower.data import base_room_list
    from arknights_mower.solvers import base_schedule, mastery_reader

    enable(solver, monkeypatch)
    config.conf.enable_mastery = True
    solver.defer_backup_plan_until_mood_read = True
    solver._initial_mood_refresh_rooms = {
        room for room in base_room_list if not room.startswith("gaming_")
    }
    solver.op_data.run_order_rooms = {"room_1_1": {}}
    read_order = []

    def read_room(room, **kwargs):
        read_order.append(room)

    solver._read_room_mood = MagicMock(side_effect=read_room)
    solver.enter_room = MagicMock()
    solver.back = MagicMock()
    solver.back_to_infrastructure = MagicMock()
    solver.last_train_mood_read = base_schedule.datetime(2026, 9, 30, 8)
    state = mastery_reader.RoomState("empty", slots_read=True)
    read_train = MagicMock(
        side_effect=lambda *args, **kwargs: (read_order.append("train"), (state, []))[1]
    )
    monkeypatch.setattr(mastery_reader, "read_room_state", read_train)
    monkeypatch.setattr(mastery_reader, "reconcile_short", MagicMock())
    solver._read_agent_mood()
    expected = set(base_room_list) - {"train", "gaming_1", "gaming_2", "gaming_3"}
    assert {call.args[0] for call in solver._read_room_mood.call_args_list} == expected
    assert all(
        call.kwargs["force_mood"] for call in solver._read_room_mood.call_args_list
    )
    read_train.assert_called_once()
    assert read_order[:2] == ["room_1_1", "train"]
    assert "factory" not in solver.op_data.plan
    assert "factory" in expected
    solver.defer_backup_plan_until_mood_read = False
    solver._read_room_mood.reset_mock()
    read_train.reset_mock()
    solver._read_agent_mood()
    solver._read_room_mood.assert_not_called()
    read_train.assert_not_called()


@pytest.mark.parametrize("train_level", [0, 3])
def test_initialization_finishes_priority_reads_before_imminent_task_yield(
    solver, monkeypatch, train_level
):
    from arknights_mower.solvers import mastery_reader
    from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes

    enable(solver, monkeypatch)
    config.conf.enable_mastery = True
    solver.defer_backup_plan_until_mood_read = True
    solver._initial_mood_refresh_rooms = set()
    solver.op_data.run_order_rooms = {"room_1_1": {}}
    solver.op_data.facility_levels["train"] = train_level
    read_order = []
    solver._read_room_mood = MagicMock(
        side_effect=lambda room, **_: read_order.append(room)
    )
    solver.enter_room = MagicMock()
    solver.back = MagicMock()
    solver.back_to_infrastructure = MagicMock()
    state = mastery_reader.RoomState("empty", slots_read=True)
    monkeypatch.setattr(
        mastery_reader,
        "read_room_state",
        MagicMock(
            side_effect=lambda *args, **kwargs: (
                read_order.append("train"),
                (state, []),
            )[1]
        ),
    )
    monkeypatch.setattr(mastery_reader, "reconcile_short", MagicMock())
    solver.tasks = [
        SchedulerTask(
            time=NOW + timedelta(seconds=30),
            task_type=TaskTypes.RUN_ORDER,
            meta_data="room_1_1",
        )
    ]

    assert solver._read_agent_mood() is False
    assert read_order == (["room_1_1", "train"] if train_level else ["room_1_1"])
    read_train = mastery_reader.read_room_state
    if train_level:
        read_train.assert_called_once()
    else:
        read_train.assert_not_called()
        assert all(call.args[0] != "train" for call in solver.enter_room.call_args_list)
    assert "factory" not in read_order
    assert solver.defer_backup_plan_until_mood_read


@pytest.fixture
def cached_priority_reader(solver, monkeypatch):
    from arknights_mower.solvers import base_schedule

    monkeypatch.setattr(config.conf, "enable_mastery", True)
    solver.defer_backup_plan_until_mood_read = True
    solver._initial_mood_refresh_rooms = {"room_1_1", "room_1_2"}
    solver.op_data.run_order_rooms = {"room_1_1": {}}
    solver.op_data.facility_levels["train"] = 3
    solver.last_train_mood_read = base_schedule.datetime(2026, 9, 30, 7, 50)
    solver._read_room_mood = MagicMock()
    solver.enter_room = MagicMock()
    solver.back = MagicMock()
    solver.back_to_infrastructure = MagicMock()
    return solver


def set_priority_cache(solver, cache):
    if cache == "attempt":
        solver.last_train_mood_attempt = solver.last_train_mood_read
        solver.last_train_mood_read = None
    elif cache == "occupants":
        solver.last_train_mood_read = None
        operator = solver.op_data.operators["陈"]
        operator._current_room, operator.current_index = "train", 0
    elif cache == "run_order_occupants":
        solver._initial_mood_refresh_rooms.discard("room_1_1")
        solver.op_data.operators["伊内丝"].time_stamp = NOW - timedelta(
            hours=2, minutes=10
        )
        solver.op_data.facility_levels["train"] = 0


@pytest.mark.parametrize(
    "cache", ["read", "attempt", "occupants", "run_order_occupants"]
)
@pytest.mark.parametrize("task_type", ["RUN_ORDER", "SKILL_UPGRADE", "SWAP_SUPPORT"])
@pytest.mark.parametrize("current_task", [False, True])
def test_cached_priority_rooms_yield_before_other_initial_reads(
    cached_priority_reader, cache, task_type, current_task
):
    from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes

    solver = cached_priority_reader
    set_priority_cache(solver, cache)
    task = SchedulerTask(NOW + timedelta(seconds=30), task_type=TaskTypes[task_type])
    if current_task:
        solver.task = task
    else:
        solver.tasks = [task]

    assert solver._read_agent_mood() is False

    assert [call.args[0] for call in solver._read_room_mood.call_args_list] == (
        [] if cache == "run_order_occupants" else ["room_1_1"]
    )
    assert all(call.args[0] != "train" for call in solver.enter_room.call_args_list)
    assert solver._initial_mood_refresh_rooms == {"room_1_2"}
    assert solver.defer_backup_plan_until_mood_read
    assert solver.task is (task if current_task else None)
    assert solver.tasks == ([] if current_task else [task])
    assert task.time == NOW + timedelta(seconds=30)
    solver.back_to_infrastructure.assert_called_once()


@pytest.mark.parametrize(
    "case", ["none", "later", "failed", "ordinary", "normal_refresh"]
)
def test_cached_priority_rooms_continue_without_imminent_initial_work(
    cached_priority_reader, case
):
    from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes

    solver = cached_priority_reader
    if case != "none":
        task = SchedulerTask(
            NOW + timedelta(seconds=61 if case == "later" else 30),
            task_type=TaskTypes.WORKSHOP if case == "ordinary" else TaskTypes.RUN_ORDER,
        )
        if case == "failed":
            task.execution_failure = {"reason": "unresolved"}
        if case == "normal_refresh":
            solver.defer_backup_plan_until_mood_read = False
        solver.tasks = [task]

    assert solver._read_agent_mood() is None

    assert [call.args[0] for call in solver._read_room_mood.call_args_list] == [
        "room_1_1",
        "room_1_2",
    ]
    assert solver._initial_mood_refresh_rooms == set()
    solver.back_to_infrastructure.assert_not_called()


@pytest.mark.parametrize("task_type", ["RUN_ORDER", "SKILL_UPGRADE", "SWAP_SUPPORT"])
def test_cached_priority_yield_retains_unfinished_reads_until_task_finishes(
    cached_priority_reader, task_type
):
    from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes

    solver = cached_priority_reader
    pending = {"factory", "meeting", "recycle", "room_1_2", "room_1_3"}
    for room in pending:
        solver.op_data.plan.setdefault(room, [])
    solver._initial_mood_refresh_rooms.update(pending)
    task = SchedulerTask(NOW + timedelta(seconds=30), task_type=TaskTypes[task_type])
    solver.tasks = [task]
    for _ in range(2):
        assert solver._read_agent_mood() is False
        assert solver._initial_mood_refresh_rooms == pending
        assert len(solver.tasks) == 1 and solver.tasks[0] is task
        assert task.time == NOW + timedelta(seconds=30)
    solver._read_room_mood.assert_called_once_with("room_1_1", force_mood=True)

    solver.tasks.remove(task)
    assert solver._read_agent_mood() is None
    assert solver._initial_mood_refresh_rooms == set()
    assert [call.args[0] for call in solver._read_room_mood.call_args_list] == [
        "room_1_1",
        "factory",
        "recycle",
        "meeting",
        "room_1_3",
        "room_1_2",
    ]
    assert all(
        call.kwargs["force_mood"] for call in solver._read_room_mood.call_args_list
    )


def test_cached_last_priority_room_yields_even_without_other_rooms_to_read(
    cached_priority_reader,
):
    from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes

    solver = cached_priority_reader
    solver._initial_mood_refresh_rooms.discard("room_1_2")
    solver.tasks = [
        SchedulerTask(NOW + timedelta(minutes=1), task_type=TaskTypes.RUN_ORDER)
    ]

    assert solver._read_agent_mood() is False

    solver._read_room_mood.assert_called_once_with("room_1_1", force_mood=True)
    assert solver._initial_mood_refresh_rooms == set()
    assert solver.defer_backup_plan_until_mood_read
    solver.back_to_infrastructure.assert_called_once()


def test_startup_training_read_leaves_other_pending_facilities_untouched(
    cached_priority_reader, monkeypatch
):
    from arknights_mower.solvers import mastery_reader

    solver = cached_priority_reader
    solver._initial_mood_refresh_rooms.add("train")
    state = mastery_reader.RoomState("empty", slots_read=True, slots_reliable=True)
    read = MagicMock(return_value=(state, []))
    monkeypatch.setattr(config.conf, "enable_mastery", True)
    monkeypatch.setattr(mastery_reader, "read_room_state", read)
    monkeypatch.setattr(mastery_reader, "reconcile_short", MagicMock())

    assert solver._read_agent_mood(rooms={"train"}) is None

    solver.enter_room.assert_called_once_with("train", max_attempts=1)
    solver._read_room_mood.assert_not_called()
    assert solver._initial_mood_refresh_rooms == {"room_1_1", "room_1_2"}


def test_initial_cards_seed_multiple_pages_without_overwriting_actual_room_mood(
    solver, monkeypatch
):
    from arknights_mower.solvers import base_schedule as base

    data = enable(solver, monkeypatch)
    data.mood_model.moods = {"伊内丝": 7}
    data.mood_model.observed = {"伊内丝": NOW}
    solver._initial_mood_room_observations = {"伊内丝"}
    data.mood_model.moods["银灰"] = 20
    data.mood_model.observed["银灰"] = NOW - timedelta(days=1)
    solver.defer_backup_plan_until_mood_read = True
    solver.recog = SimpleNamespace(img={0: 3, 1: None, 2: 24}, w=1920, h=1080)
    for method in (
        "enter_room",
        "turn_on_room_detail",
        "clear_agent_selection",
        "swipe_left",
        "switch_arrange_order",
        "agent_station_filter",
        "back_to_infrastructure",
    ):
        setattr(solver, method, MagicMock())
    solver.find = MagicMock(return_value=True)
    solver.no_pending_task = MagicMock(return_value=True)
    solver.wait_for_agent_page = MagicMock(
        side_effect=[[("银灰", 0), ("能天使", 1)], [("伊内丝", 2)]]
    )
    solver.swipe_agent_page = MagicMock(return_value=(1, None))
    monkeypatch.setattr(base, "monotonic", lambda: 0)
    monkeypatch.setattr(mood_reading, "agent_card_selected", lambda *args: False)
    monkeypatch.setattr(
        mood_reading, "estimate_agent_mood", lambda img, scope: img[scope]
    )
    solver._read_initial_card_mood()
    assert data.mood_model.moods["银灰"] == 3
    assert data.mood_model.moods["伊内丝"] == 7
    assert "能天使" not in data.mood_model.moods
    assert "讯使" not in data.mood_model.moods
    assert data.mood_model.moods["迷迭香"] == 24
    assert solver.wait_for_agent_page.call_count == 2
    solver.defer_backup_plan_until_mood_read = False
    solver._card_moods_scanned_this_run = False
    solver.enter_room.reset_mock()
    solver._scan_card_moods()
    solver.enter_room.assert_not_called()


def test_every_normal_training_visit_reads_both_slots_without_age_requirement(
    solver, monkeypatch
):
    import numpy as np

    from arknights_mower.solvers import base_schedule as base
    from arknights_mower.utils.scene import Scene

    data = enable(solver, monkeypatch)
    solver.recog = SimpleNamespace(gray=np.zeros((1080, 1920), dtype=np.uint8))
    solver.train_scene = MagicMock(return_value=Scene.INFRA_DETAILS)
    solver.detect_room = MagicMock(return_value="train")
    solver.wait_product_complete = MagicMock()
    solver.find = MagicMock(return_value=None)
    solver.read_screen = MagicMock(side_effect=["伊内丝", "银灰", "伊内丝", "银灰"])
    solver.read_accurate_mood = MagicMock(side_effect=[17, 18, 16, 19])
    for index, name in enumerate(("伊内丝", "银灰")):
        op = data.operators[name]
        op.current_room, op.current_index = "train", index
        op.time_stamp, op.mood = NOW, 20
    first = base.BaseSchedulerSolver._observe_training_room(solver, [], None, False)
    second = base.BaseSchedulerSolver._observe_training_room(solver, [], None, False)
    assert [entry["mood"] for entry in first] == [17, 18]
    assert [entry["mood"] for entry in second] == [16, 19]
    assert all(entry["update_time"] for entry in first + second)
    assert solver.read_accurate_mood.call_count == 4


def test_box_cache_change_updates_unlocked_skills_without_restarting(
    solver, monkeypatch
):
    from arknights_mower.utils.schedule_roster import _operator_ids_by_name

    data = enable(solver, monkeypatch)
    op = data.operators["伊内丝"]
    op.current_room, op.current_index = "central", 0
    data.plan["central"] = []
    cid = next(iter(_operator_ids_by_name()["伊内丝"]))
    payload = {"data": {"characters": [{"id": cid, "evolvePhase": 0, "level": 1}]}}
    monkeypatch.setattr(
        "arknights_mower.utils.mastery_recommendation.get_cultivate_snapshot",
        lambda: payload,
    )
    sync_model(data, NOW)
    assert data.mood_model.stages[op.name] == (0, 1)
    replacement = {"data": {"characters": [{"id": cid, "evolvePhase": 2, "level": 90}]}}
    monkeypatch.setattr(
        "arknights_mower.utils.mastery_recommendation.get_cultivate_snapshot",
        lambda: replacement,
    )
    sync_model(data, NOW)
    assert data.mood_model.stages[op.name] == (2, 90)


def test_facility_level_uses_startup_snapshot_during_live_plan_edit(
    solver, monkeypatch
):
    data = enable(solver, monkeypatch)
    data.facility_levels = {"dormitory_1": 2}
    sync_model(data, NOW)
    monkeypatch.setattr(config.plan, "facility_levels", {"dormitory_1": 5})
    sync_model(data, NOW)
    assert data.mood_model.rooms["dormitory_1"]["level"] == 2
    projected = data.project_arrangements([])
    assert projected.mood_model.rooms["dormitory_1"]["level"] == 2


@pytest.mark.parametrize("bottom", [False, True])
def test_work_room_commits_one_verified_roster(
    solver, five_slot_room, monkeypatch, bottom
):
    from arknights_mower.solvers import base_schedule
    from arknights_mower.utils.plan import Room

    monkeypatch.setattr(calculated_mood, "_runtime", threading.local())
    reader, _, _, names, _ = five_slot_room(bottom)
    solver.op_data.plan["central"] = [Room(n, "", []) for n in names]
    data = reader.op_data = enable(solver, monkeypatch)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW + timedelta(seconds=10)

    monkeypatch.setattr(base_schedule, "datetime", Clock)
    monkeypatch.setattr(calculated_mood, "datetime", Clock)
    save = MagicMock()
    monkeypatch.setattr("arknights_mower.solvers.record.save_agent_action", save)
    read = reader.read_accurate_mood

    def fail_last(image):
        if read(image) == 15:
            raise RuntimeError("末岗读取中断")
        return read(image)

    reader.read_accurate_mood = fail_last
    with pytest.raises(RuntimeError, match="末岗读取中断"):
        reader.get_agent_from_room("central")
    assert data.get_current_room("central", True) == [""] * 5
    assert data.mood_model.rooms["central"]["roster"] == []
    save.assert_not_called()

    reader.read_accurate_mood = read
    calls = []
    rates = calculated_mood.shared_rates

    def record(payload):
        calls.append(payload["rooms"]["central"]["roster"].copy())
        return rates(payload)

    monkeypatch.setattr(calculated_mood, "shared_rates", record)
    reader.get_agent_from_room("central")
    model = data.mood_model
    assert data.get_current_room("central") == model.rooms["central"]["roster"] == names
    assert {model.observed[n] for n in names} == {Clock.now()}
    assert all(model.observed[n] == data.operators[n].time_stamp for n in names)
    assert [model.moods[n] for n in names] == [11, 12, 13, 14, 15]
    assert all(roster == [] for roster in calls)
    data.calculated_mood_rates(model.at)
    assert calls[-1] == names


def test_candidate_batch_shares_snapshot_until_next_observation(solver, monkeypatch):
    data = enable(solver, monkeypatch)
    data.plan["room_1_1"][0].facility = ""
    names = [*data.operators, "未观测"]
    now = NOW + timedelta(minutes=1)
    expected = {name: data.calculated_mood(name, now) for name in names}
    assert expected["伊内丝"] is expected["未观测"] is None
    snapshot = MagicMock(wraps=data.mood_model.snapshot)
    monkeypatch.setattr(data.mood_model, "snapshot", snapshot)
    assert data.calculated_moods(iter(names), now) == expected
    snapshot.assert_called_once_with(now)
    data.mood_model.observe("银灰", 6, now)
    assert data.calculated_moods(names, now)["银灰"] == 6


def test_unregistered_candidates_use_one_snapshot_per_scan(solver, monkeypatch):
    from arknights_mower.utils import dorm_candidates

    data = enable(solver, monkeypatch)
    names = ["桃金娘", "香草", "芬"]
    monkeypatch.setattr(
        dorm_candidates, "unregistered_idle_candidates", lambda *_: names
    )
    data.mood_model.observe("桃金娘", 24, NOW)
    data.mood_model.observe("香草", 12, NOW)
    batch = MagicMock(wraps=data.calculated_moods)
    monkeypatch.setattr(data, "calculated_moods", batch)
    first = dorm_candidates.dorm_candidates(data, now=NOW)
    batch.assert_called_once_with(names, NOW)
    assert "桃金娘" not in first.unknown
    assert "香草" in first.estimated_recovering
    assert "芬" in first.unknown
    data.mood_model.observe("香草", 24, NOW)
    second = dorm_candidates.dorm_candidates(data, now=NOW)
    assert "香草" not in second.unknown
    assert batch.call_count == 2


def test_shift_rate_batch_uses_the_mood_query_clock_and_only_observed_operators(
    solver, monkeypatch
):
    data = enable(solver, monkeypatch)
    del data.mood_model.moods["伊内丝"]
    now = NOW + timedelta(hours=2)
    before = data.mood_model.moods.copy()
    name = next(name for name in before if data.calculated_mood(name, now) is not None)
    _, expected = data.mood_model.snapshot(now)
    rates = data.calculated_mood_rates(now)
    assert name in rates and rates[name] == expected[name]
    assert "伊内丝" not in rates and data.calculated_mood_rate("伊内丝", now) is None
    assert (data.mood_model.at, data.mood_model.moods) == (NOW, before)
    rates[name] = 999
    assert data.calculated_mood_rate(name, now) == expected[name]


def test_unrecognized_occupied_facility_keeps_rate_and_scheduling_mood_unknown(
    solver, monkeypatch
):
    data = enable(solver, monkeypatch)
    data.plan["room_1_1"][0].facility = ""
    assert data.calculated_mood("伊内丝", NOW) is None
    assert data.calculated_mood_rate("伊内丝", NOW) is None
    assert data.calculated_mood_deadline("伊内丝", 0, NOW) is None
    assert data.mood_model.moods["伊内丝"] == 12


@pytest.fixture
def workshop_batch(solver, monkeypatch):
    from arknights_mower.solvers.base_scheduler import workshop_execution
    from arknights_mower.utils import workshop_automation
    from arknights_mower.utils.config.conf import RIICPart, WorkShopItem
    from arknights_mower.utils.operators import Operator
    from arknights_mower.utils.scene import Scene

    data = enable(solver, monkeypatch)
    config.conf.enable_mastery = False
    setting = RIICPart.WorkShopSetting(
        operator="泥岩",
        items=[
            WorkShopItem(
                item_names=["固源岩"], self_upper_limit=3, children_lower_limit=0
            )
        ],
    )
    config.conf.workshop_settings = [setting]
    data.add(
        Operator(
            "泥岩", "", current_room="factory", current_index=0, mood=24, time_stamp=NOW
        )
    )
    data.mood_model.observe("泥岩", 24, NOW - timedelta(microseconds=1))
    sync_model(data, NOW)
    snapshot = SimpleNamespace(settings=[setting], is_current=lambda: True)
    monkeypatch.setattr(workshop_automation, "restore_if_no_plans", lambda: None)
    solver.recog = MagicMock(w=1920, h=1080)
    solver.factory_scene = MagicMock(
        side_effect=[
            Scene.FACTORY_DASHBOARD,
            Scene.FACTORY_DASHBOARD,
            Scene.FACTORY_FORMULA,
            Scene.FACTORY_DASHBOARD,
            Scene.FACTORY_PRODUCT_COLLECT,
        ]
    )
    solver.tap = MagicMock()
    solver.back = MagicMock()
    solver.back_to_infrastructure = MagicMock()
    solver.swipe_noinertia = MagicMock()
    solver.turn_on_room_detail = MagicMock()
    solver.find = MagicMock(return_value=False)
    solver.item_list = lambda: [("固源岩", ((10, 10), (20, 20)), True)]
    solver.item_valid = lambda: True
    solver.sleep = MagicMock()
    stock = {"固源岩": 0, "源岩": 109, "龙门币": 500}
    monkeypatch.setattr(workshop_execution, "get_inventory_counts", lambda: dict(stock))
    monkeypatch.setattr(
        workshop_execution,
        "apply_workshop_inventory",
        lambda delta: stock.update(
            {name: stock.get(name, 0) + count for name, count in delta.items()}
        ),
    )
    monkeypatch.setattr(
        workshop_execution, "invalidate_workshop_inventory", MagicMock()
    )
    monkeypatch.setattr(workshop_execution, "send_message", MagicMock())
    monkeypatch.setattr(workshop_execution, "save_exception", MagicMock())
    solver.get_agent_from_room = MagicMock()
    return data, snapshot, stock


@pytest.mark.parametrize("readback", [22, None])
@pytest.mark.parametrize("save_ok", [True, False])
def test_real_workshop_batch_persists_conservative_budget_until_normal_observation(
    solver, monkeypatch, workshop_batch, readback, save_ok
):
    from arknights_mower.solvers.base_scheduler import workshop_execution
    from arknights_mower.utils import workshop_mood

    data, snapshot, stock = workshop_batch
    saved = []

    def persist():
        saved.append(copy.deepcopy(data.mood_model))
        return save_ok

    monkeypatch.setattr(workshop_execution, "save_current_state", persist)
    original_event = data.mood_model.event
    data.mood_model.event = MagicMock(wraps=original_event)
    costs = MagicMock(wraps=workshop_mood.operator_mood_rules)
    monkeypatch.setattr(workshop_mood, "operator_mood_rules", costs)

    solver.generate_product("泥岩", snapshot=snapshot)
    produce = (1920 * 0.88, 1080 * 0.88)
    submissions = [
        call for call in solver.tap.call_args_list if call.args[0] == produce
    ]
    assert len(submissions) == int(save_ok)
    costs.assert_called_once_with("泥岩", assume_maximum=True)
    assert saved[0].pending_events
    assert saved[0].moods["泥岩"] == 24
    if not save_ok:
        assert not data.mood_model.pending_events
        workshop_execution.invalidate_workshop_inventory.assert_not_called()
        solver.get_agent_from_room.assert_not_called()
        data.mood_model.event.assert_not_called()
        return
    workshop_execution.save_exception.assert_not_called()
    data.mood_model.event.assert_called_once()
    assert data.mood_model.event.call_args.args[1] == {"泥岩": -6}
    assert len(data.mood_model.events) == 1
    assert not data.mood_model.pending_events
    assert saved[1].moods["泥岩"] == 18
    assert stock["固源岩"] == 3
    assert stock["源岩"] == 100
    solver.get_agent_from_room.assert_not_called()
    solver.turn_on_room_detail.assert_not_called()
    assert data.calculated_mood("泥岩", NOW) == 18
    assert data.operators["泥岩"].mood == 24
    if readback is not None:
        data.update_detail("泥岩", readback, "factory", 0, True)
    if readback is None:
        assert data.calculated_mood("泥岩", NOW) == 18
        assert data.operators["泥岩"].mood == 24
    else:
        assert data.calculated_mood("泥岩", NOW) == 22
        assert data.operators["泥岩"].mood == 22


@pytest.mark.parametrize("failure", ["before", "after", "save_false", "event"])
def test_real_workshop_batch_mood_failure_preserves_confirmed_inventory(
    solver, monkeypatch, workshop_batch, caplog, failure
):
    from arknights_mower.solvers.base_scheduler import workshop_execution

    data, snapshot, stock = workshop_batch
    saved = []
    error = RuntimeError("模拟心情写入失败")

    def persist():
        if failure == "before" or (saved and failure == "after"):
            raise error
        if saved and failure == "save_false":
            return False
        saved.append(pickle.dumps(data.mood_model))
        return True

    def fail_during_event(model, event_id, changes):
        model.pending_events.pop(event_id)
        model.moods["泥岩"] += changes["泥岩"]
        raise error

    caplog.set_level(logging.DEBUG, logger="arknights_mower.utils.log")
    monkeypatch.setattr(workshop_execution, "save_current_state", persist)
    with monkeypatch.context() as patch:
        if failure == "event":
            patch.setattr(CalculatedMood, "event", fail_during_event)
        solver.generate_product("泥岩", snapshot=snapshot)

    produce = (1920 * 0.88, 1080 * 0.88)
    submissions = [c for c in solver.tap.call_args_list if c.args[0] == produce]
    workshop_execution.invalidate_workshop_inventory.assert_not_called()
    workshop_execution.send_message.assert_not_called()
    workshop_execution.save_exception.assert_not_called()
    warnings = [
        r
        for r in caplog.records
        if r.levelno == logging.WARNING and "心情" in r.getMessage()
    ]
    assert len(warnings) == 1
    assert "泥岩" in warnings[0].getMessage()
    assert not warnings[0].exc_info
    if failure != "save_false":
        assert any(
            r.levelno == logging.DEBUG and r.exc_info and r.exc_info[1] is error
            for r in caplog.records
        )
    if failure == "before":
        assert not submissions
        assert not data.mood_model.pending_events
        assert data.calculated_mood("泥岩", NOW) == 24
        assert stock == {"固源岩": 0, "源岩": 109, "龙门币": 500}
        return

    assert len(submissions) == 1
    assert stock == {"固源岩": 3, "源岩": 100, "龙门币": 200}
    if failure == "event":
        assert data.calculated_mood("泥岩", NOW) is None
        assert data.calculated_mood("伊内丝", NOW) == 12
        data.update_detail("泥岩", 22, "factory", 0, True)
        assert data.calculated_mood("泥岩", NOW) == 22
    else:
        assert data.calculated_mood("泥岩", NOW) == 18
    assert len(saved) == 1
    restored = pickle.loads(saved[0]).restore()
    assert "泥岩" not in restored.moods
    (event_id,) = restored.pending_events
    read_at = NOW + timedelta(seconds=1)
    assert restored.observe("泥岩", 22, read_at)
    assert not restored.pending_events
    assert not restored.event(event_id, {"泥岩": -6}, read_at + timedelta(seconds=1))
    assert restored.moods["泥岩"] == 22


def test_training_entry_stops_old_work_rate_and_departure_uses_new_room_rate(
    solver, monkeypatch
):
    data = enable(solver, monkeypatch)
    op = data.operators["伊内丝"]
    op.depletion_rate = 1.5
    data.update_detail(op.name, 17, "train", 0, True)
    assert op.depletion_rate == 0
    assert op.current_mood(NOW + timedelta(hours=1)) == 17
    assert data.calculated_mood(op.name, NOW + timedelta(hours=1)) == 17
    data.update_detail(op.name, 17, op.room, op.index, True)
    assert data.calculated_mood(op.name, NOW + timedelta(hours=1)) < 17


def test_personal_release_target_is_rechecked_before_actual_confirmation(
    solver, monkeypatch
):
    from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes

    op, base = confirm_solver(solver, monkeypatch)
    solver.task = SchedulerTask(
        task_type=TaskTypes.RELEASE_DORM,
        task_plan={"dormitory_1": ["Current", "Current", "Free", "Current", "Current"]},
        meta_data=op.name,
        mood_limit=20,
    )
    solver.op_data.mood_model.observe(op.name, 19.99, NOW)
    with pytest.raises(base.MoodArrangementChanged):
        solver.tap_confirm("dormitory_1")
    solver.tap.assert_not_called()
    solver.op_data.mood_model.observe(op.name, 20, NOW)
    solver.tap_confirm("dormitory_1")


def test_group_gap_cap_allows_ordinary_return_without_an_extra_full_mood_rule(
    solver, monkeypatch
):
    op, base = confirm_solver(solver, monkeypatch)
    op.rest_in_full = False
    op.group = "恢复组"
    data = solver.op_data
    data.groups[op.group] = [op.name]
    data.group_shift_state[op.group] = True
    data.group_recovery_full_members[op.group] = [op.name]
    data.group_recovery_return_time[op.group] = NOW
    config.conf.group_mood_gap_max_extra_wait_hours = 1
    data.mood_model.observe(op.name, 12, NOW)
    with pytest.raises(base.MoodArrangementChanged):
        solver.tap_confirm(op.room)
    data.group_recovery_return_time[op.group] = NOW - timedelta(hours=2)
    solver.tap_confirm(op.room)
    solver.tap.assert_not_called()


def test_identical_forecasts_reuse_rates_without_sharing_mutable_results(monkeypatch):
    import threading

    monkeypatch.setattr(calculated_mood, "_runtime", threading.local())
    value = central_model()
    before = pickle.dumps(value)
    expected = value.value("桃金娘", NOW + timedelta(hours=20))
    calculate = MagicMock(wraps=calculated_mood._runtime.calculate)
    monkeypatch.setattr(calculated_mood._runtime, "calculate", calculate)
    assert value.value("桃金娘", NOW + timedelta(hours=20)) == expected
    calculate.assert_not_called()
    assert pickle.dumps(value) == before
    payload = {"moods": {"桃金娘": 12}, "rooms": {}}
    first = calculated_mood.shared_rates(payload)
    first["rates"]["桃金娘"] = 99
    first["thresholds"].clear()
    second = calculated_mood.shared_rates(payload)
    assert second["rates"]["桃金娘"] == 0
    assert second["thresholds"] == [0, 4, 8, 12, 16, 18, 20, 24]


def test_shared_rate_cache_is_bounded_and_preserves_exact_mood_inputs(monkeypatch):
    import threading

    monkeypatch.setattr(calculated_mood, "_runtime", threading.local())
    for index in range(257):
        calculated_mood.shared_rates({"moods": {"桃金娘": index / 100}, "rooms": {}})
    assert len(calculated_mood._runtime.rate_results) == 256
    calculate = MagicMock(wraps=calculated_mood._runtime.calculate)
    monkeypatch.setattr(calculated_mood._runtime, "calculate", calculate)
    calculated_mood.shared_rates({"moods": {"桃金娘": 2.56}, "rooms": {}})
    calculate.assert_not_called()
    calculated_mood.shared_rates({"moods": {"桃金娘": 0}, "rooms": {}})
    calculate.assert_called_once()


def test_same_roster_keeps_rate_cache_after_discovering_skill_thresholds(monkeypatch):
    value = central_model()
    shared = MagicMock(wraps=calculated_mood.shared_rates)
    monkeypatch.setattr(calculated_mood, "shared_rates", shared)
    assert value._rates()["桃金娘"] == pytest.approx(0.7)
    assert value._rates()["桃金娘"] == pytest.approx(0.7)
    assert shared.call_count == 1
    value.observe("阿米娅", 0, NOW)
    assert value._rates()["桃金娘"] == pytest.approx(0.75)
    assert shared.call_count == 2


def test_same_future_roster_query_advances_once_and_observation_invalidates(
    monkeypatch,
):
    import threading

    monkeypatch.setattr(calculated_mood, "_runtime", threading.local())
    value = central_model()
    advance = CalculatedMood.advance
    projected_advances = []

    def counted(model, now=None, **kwargs):
        if model is not value:
            projected_advances.append(now)
        return advance(model, now, **kwargs)

    monkeypatch.setattr(CalculatedMood, "advance", counted)
    future = NOW + timedelta(hours=20)
    assert value.value("阿米娅", future) == 0
    expected = 24 - (1 / 0.95) * 0.7 - (20 - 1 / 0.95) * 0.75
    assert value.value("桃金娘", future) == pytest.approx(expected)
    assert projected_advances == [future]
    value.observe("阿米娅", 0, NOW)
    assert value.value("桃金娘", future) == pytest.approx(9)
    assert projected_advances == [future, future]


def test_automatic_target_survives_crossing_then_changes_at_full_mood(monkeypatch):
    value = model(
        {"闪灵": 12, "芬": 5, "香草": 6},
        {"dormitory_1": {"roster": ["闪灵", "芬", "香草"], "level": 5}},
    )
    shared = MagicMock(wraps=calculated_mood.shared_rates)
    monkeypatch.setattr(calculated_mood, "shared_rates", shared)
    assert value._rates()["芬"] == pytest.approx(-4.75)
    assert value._rates()["芬"] == pytest.approx(-4.75)
    assert shared.call_count == 1
    value.observe("芬", 7, NOW)
    assert value._rates()["芬"] == pytest.approx(-4.75)
    value.observe("芬", 24, NOW)
    assert value._rates()["芬"] == pytest.approx(-4)
    assert value._rates()["香草"] == pytest.approx(-4.75)
    assert shared.call_count == 2


def test_unobserved_occupied_global_provider_does_not_gain_default_full_mood():
    value = central_model()
    del value.moods["阿米娅"]
    assert value.value("桃金娘", NOW + timedelta(hours=1)) == pytest.approx(23.25)
    assert value.value("阿米娅", NOW + timedelta(hours=1)) is None


def test_future_cache_is_bounded(monkeypatch):
    import threading

    monkeypatch.setattr(calculated_mood, "_runtime", threading.local())
    value = model({"桃金娘": 12})
    for seconds in range(33):
        assert value.value("桃金娘", NOW + timedelta(seconds=seconds)) == 12
    assert len(calculated_mood._runtime.future_values) == 32


def test_deadlines_reuse_identical_boundary_steps_and_calibrate_after_observation(
    monkeypatch,
):
    import threading

    monkeypatch.setattr(calculated_mood, "_runtime", threading.local())
    value = central_model()
    value.moods = {"阿米娅": 1, "芬": 24, "香草": 24}
    value.rooms["room_1_1"]["roster"] = ["芬", "香草"]
    advance = CalculatedMood.advance
    advances = []

    def counted(model, now=None, **kwargs):
        advances.append(now)
        return advance(model, now, **kwargs)

    monkeypatch.setattr(CalculatedMood, "advance", counted)
    before = pickle.dumps(value)
    exhaustion = 1 / 0.95
    expected = NOW + timedelta(hours=exhaustion + (24 - exhaustion * 0.9) / 0.95)
    first = value.deadline("芬", 0, NOW)
    first_steps = len(advances)
    assert first == pytest.approx(expected, abs=timedelta(microseconds=5))
    assert value.deadline("香草", 0, NOW) == first
    assert len(advances) == first_steps
    assert pickle.dumps(value) == before
    value.observe("阿米娅", 0, NOW)
    assert value.deadline("香草", 0, NOW) == pytest.approx(
        NOW + timedelta(hours=24 / 0.95), abs=timedelta(microseconds=5)
    )
    assert value.moods["香草"] == 24


def test_deadline_step_cache_keeps_horizon_and_target_limits(monkeypatch):
    import threading

    monkeypatch.setattr(calculated_mood, "_runtime", threading.local())
    value = central_model()
    full = value.deadline("桃金娘", 0, NOW)
    assert full is not None
    assert value.deadline("桃金娘", 0, NOW, max_hours=1) is None
    earlier = value.deadline("桃金娘", 12, NOW)
    assert earlier is not None and NOW < earlier < full
    assert value.deadline("桃金娘", 24, NOW) == NOW


def test_owner_deadline_queries_share_baseline_while_wall_clock_advances(
    solver,
    monkeypatch,
):
    import threading

    monkeypatch.setattr(calculated_mood, "_runtime", threading.local())
    data = enable(solver, monkeypatch)

    class AdvancingClock(datetime):
        seconds = 0

        @classmethod
        def now(cls, tz=None):
            cls.seconds += 1
            return NOW + timedelta(seconds=cls.seconds)

    monkeypatch.setattr(calculated_mood, "datetime", AdvancingClock)
    before = pickle.dumps(data.mood_model)
    target_time = NOW + timedelta(minutes=30)
    first = data.calculated_mood_deadline("伊内丝", 0, target_time)
    assert first is not None and first > target_time
    original = CalculatedMood.advance
    advances = []

    def counted(model, now=None, **kwargs):
        advances.append(now)
        return original(model, now, **kwargs)

    monkeypatch.setattr(CalculatedMood, "advance", counted)
    assert data.calculated_mood_deadline("伊内丝", 0, target_time) == first
    assert not advances
    count = len(next(iter(calculated_mood._runtime.deadline_trajectories.values())))
    for name in ("银灰", "讯使", "能天使"):
        assert data.calculated_mood_deadline(name, 0, target_time) is not None
    assert len(calculated_mood._runtime.deadline_trajectories) == 1
    assert (
        len(next(iter(calculated_mood._runtime.deadline_trajectories.values())))
        >= count
    )
    assert pickle.dumps(data.mood_model) == before
    sync_model(data, target_time)
    assert data.mood_model.at == target_time


def test_owner_query_advances_old_inputs_before_applying_changed_room_level(
    solver,
    monkeypatch,
):
    data = enable(solver, monkeypatch)
    op = data.operators["伊内丝"]
    op.current_room, op.current_index = "dormitory_1", 2
    sync_model(data, NOW)
    old_rate = data.mood_model._rates()[op.name]
    assert old_rate < 0

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW + timedelta(hours=1)

    monkeypatch.setattr(calculated_mood, "datetime", Clock)
    data.facility_levels["dormitory_1"] = 1
    data.calculated_mood_deadline(op.name, 24, NOW + timedelta(hours=2))
    assert data.mood_model.at == NOW + timedelta(hours=1)
    assert data.mood_model.moods[op.name] == pytest.approx(12 - old_rate)
    assert data.mood_model.rooms["dormitory_1"]["level"] == 1


@pytest.mark.parametrize("source", ["observed", "cached"])
def test_reused_deadline_does_not_report_a_prediction(
    solver, monkeypatch, caplog, source
):
    data = enable(solver, monkeypatch)
    name = "伊内丝"
    deadline = NOW + timedelta(hours=1)
    calculate = MagicMock()
    monkeypatch.setattr(data.mood_model, "deadline", calculate)
    caplog.set_level(logging.INFO, logger="arknights_mower.utils.log")
    if source == "observed":
        target = 0
        operator = data.operators[name]
        operator.current_room = "room_1_1"
        operator.mood = 0
        operator.time_stamp = NOW
        operator.exhaust_time = deadline
        operator.mood_is_prediction = False
    else:
        target = 24
        data._projection_deadlines = {(name, target, 240, NOW): deadline}

    @calculated_mood.log_mood_calculation("普通换班规划")
    def read_deadline(solver):
        return solver.op_data.calculated_mood_deadline(name, target, NOW)

    assert read_deadline(solver) == deadline
    calculate.assert_not_called()
    details = [record.getMessage() for record in mood_timing_details(caplog)]
    if source == "observed":
        assert mood_timing_events(caplog) == []
        assert details == []
    else:
        assert [event["phase"] for event in mood_timing_events(caplog)] == [
            "started",
            "completed",
        ]
        assert details == ["更新设施和基建技能资料（推算从已有心情读数开始）"]


def mood_timing_events(caplog):
    events = []
    for record in caplog.records:
        event = getattr(record, "log_event", None)
        if isinstance(event, dict) and event.get("type") == "mood-calculation":
            assert record.levelno == logging.INFO
            assert event["summary"] == record.getMessage()
            assert event["anchor"] == (event["phase"] == "started")
            assert record.log_parent == {"type": "mood-calculation", "id": event["id"]}
            events.append(event)
    return events


def mood_timing_details(caplog):
    return [
        record
        for record in caplog.records
        if getattr(record, "log_parent", {}).get("type") == "mood-calculation"
        and not hasattr(record, "log_event")
        and record.levelno == logging.INFO
    ]


def test_batch_counts_actual_skill_evaluations_separately_from_queries(
    monkeypatch, caplog
):
    monkeypatch.setattr(calculated_mood, "_runtime", threading.local())
    caplog.set_level(logging.DEBUG, logger="arknights_mower.utils.log")
    solver = SimpleNamespace(op_data=SimpleNamespace(mood_calculation_enabled=True))
    value = model({"芬": 23}, {"room_1_1": {"roster": ["芬"], "facility": "trade"}})

    @calculated_mood.log_mood_calculation("基建调度")
    def forecast(solver):
        for _ in range(2):
            for hours in (2, 4, 6):
                assert value.value("芬", NOW + timedelta(hours=hours)) == 23 - hours
                assert value.deadline("芬", 23 - hours, NOW) == NOW + timedelta(
                    hours=hours
                )
            calculated_mood.finish_mood_calculation()

    forecast(solver)
    stats = [
        record
        for record in caplog.records
        if record.getMessage().startswith("心情推算统计")
    ]
    assert [record.getMessage() for record in stats] == [
        "心情推算统计：计时调用 6 次，调用技能引擎 1 次",
        "心情推算统计：计时调用 6 次，调用技能引擎 0 次",
    ]
    assert all(record.levelno == logging.DEBUG for record in stats)
    assert [record.log_parent["id"] for record in stats] == [
        event["id"] for event in mood_timing_events(caplog) if event["anchor"]
    ]
    for batch in stats:
        estimate, deadline, breakdown = [
            record.getMessage()
            for record in mood_timing_details(caplog)
            if record.log_parent == batch.log_parent
        ]
        assert estimate == "推算心情和变化速度（推算从已有心情读数开始）"
        assert deadline == "推算达到目标心情的时间"
        assert breakdown.startswith("分项耗时：")


def test_dorm_forecasts_report_each_warning_once_per_calculation_batch(
    caplog, monkeypatch, unquantified_dorm_recovery
):
    unquantified_dorm_recovery("槐琥")
    monkeypatch.setattr(calculated_mood, "_runtime", threading.local())
    residents = {"流明": 24, "闪灵": 24, "断罪者": 20.20645, "槐琥": 21.36774}
    dorm = {"roster": list(residents), "level": 5}
    value = model(residents, {"dormitory_1": dorm})
    solver = SimpleNamespace(op_data=SimpleNamespace(mood_calculation_enabled=True))

    @calculated_mood.log_mood_calculation("普通换班规划")
    def forecast(solver, index):
        future = NOW + timedelta(milliseconds=index * 8)
        assert value.value("槐琥", future) is None

    @calculated_mood.log_mood_calculation("基建调度")
    def dispatch(solver):
        for index in range(1, 73):
            forecast(solver, index)
        calculated_mood.finish_mood_calculation()
        forecast(solver, 73)

    caplog.set_level(logging.INFO, logger="arknights_mower.utils.log")
    dispatch(solver)

    starts = [event for event in mood_timing_events(caplog) if event["anchor"]]
    assert len(starts) == 2
    warnings = [
        record for record in caplog.records if record.levelno == logging.WARNING
    ]
    assert [record.getMessage() for record in warnings] == [
        "心情演算含未量化技能：槐琥的恢复技能未量化"
    ] * 2
    assert [record.log_parent["id"] for record in warnings] == [
        event["id"] for event in starts
    ]
    assert value.moods == residents and value.at == NOW


def test_mood_batch_reports_only_new_reasons_when_warning_sets_overlap(
    caplog, unquantified_dorm_recovery
):
    unquantified_dorm_recovery("槐琥", "图耶")
    first = {"流明": 24, "闪灵": 24, "断罪者": 20, "槐琥": 21}
    second = {"安赛尔": 24, "琴柳": 24, "图耶": 6}
    rooms = {"dormitory_1": {"roster": list(first), "level": 5}}
    solver = SimpleNamespace(op_data=SimpleNamespace(mood_calculation_enabled=True))

    @calculated_mood.log_mood_calculation("基建调度")
    def dispatch(solver):
        model(first, rooms).advance(NOW + timedelta(seconds=1))
        both = {**rooms, "dormitory_2": {"roster": list(second), "level": 5}}
        value = model({**first, **second}, both)
        value.advance(NOW + timedelta(seconds=2))
        assert value.uncertain_recovery == {"槐琥", "图耶"}

    dispatch(solver)
    messages = [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.WARNING
    ]
    assert len(messages) == 2
    assert "槐琥" in messages[0]
    assert "图耶" in messages[1] and "槐琥" not in messages[1]


@pytest.mark.parametrize(
    ("elapsed", "info_duration"),
    [
        (0.0, "0.000 秒"),
        (0.000123, "123 微秒"),
        (0.002, "0.002 秒"),
        (8.754, "8.754 秒"),
    ],
)
def test_infra_mood_timing_excludes_device_work_and_nested_model_calls(
    solver, monkeypatch, caplog, elapsed, info_duration
):
    from arknights_mower.utils.log import logger

    enable(solver, monkeypatch)
    ticks = iter([0.0, elapsed])

    def measure_time():
        assert [event["phase"] for event in mood_timing_events(caplog)] == ["started"]
        assert len(mood_timing_details(caplog)) == 1
        return next(ticks)

    clock = MagicMock(side_effect=measure_time)
    monkeypatch.setattr(calculated_mood, "perf_counter", clock)
    caplog.set_level(logging.DEBUG, logger=logger.name)
    solver.find = MagicMock(return_value=None)
    solver.back = MagicMock()

    solver.infra_main()

    solver.back.assert_called_once()
    assert clock.call_count == 2
    start, completed = mood_timing_events(caplog)
    assert start["phase"] == "started" and completed["phase"] == "completed"
    assert start["id"] == completed["id"]
    assert start["label"] == completed["label"] == "基建调度"
    assert start["summary"] == "基建调度：正在推算干员工作或休息时的心情变化"
    assert completed["summary"] == f"基建调度：心情推算完成，耗时 {info_duration}"
    assert "elapsed_us" not in start
    assert completed["elapsed_us"] == round(elapsed * 1_000_000)
    (detail,) = mood_timing_details(caplog)
    assert detail.getMessage() == "更新设施和基建技能资料（推算从已有心情读数开始）"
    assert detail.log_parent == {"type": "mood-calculation", "id": start["id"]}
    assert "实时心情计算耗时：" not in caplog.text
    assert calculated_mood._runtime.timing is None


def test_unchanged_home_visits_share_inputs_until_observation_or_plan_changes(
    solver, monkeypatch, caplog
):
    data = enable(solver, monkeypatch)
    caplog.set_level(logging.INFO, logger="arknights_mower.utils.log")
    solver.find = MagicMock(return_value=None)
    solver.back = MagicMock()
    sync = MagicMock(wraps=sync_model)
    monkeypatch.setattr(calculated_mood, "sync_model", sync)
    for _ in range(8):
        solver.infra_main()
    assert solver.back.call_count == 8
    assert sync.call_count == 1
    data.calculated_mood("伊内丝", NOW + timedelta(seconds=1))
    solver.infra_main()
    assert [event["phase"] for event in mood_timing_events(caplog)] == [
        "started",
        "completed",
    ]
    data.mood_model.observe("伊内丝", 10, NOW)
    solver.infra_main()
    solver.infra_main()
    assert data.mood_model.moods["伊内丝"] == 10
    assert data.operators["伊内丝"].current_mood(NOW + timedelta(hours=1)) < 10
    data.facility_states.setdefault("room_1_1", {})["product"] = "gold"
    solver.infra_main()
    solver.infra_main()
    assert data.mood_model.rooms["room_1_1"]["product"] == "gold"
    assert [event["phase"] for event in mood_timing_events(caplog)] == [
        "started",
        "completed",
    ] * 3


def test_dispatch_after_external_sync_can_start_without_facility_cache(
    solver, monkeypatch
):
    data = enable(solver, monkeypatch)
    monkeypatch.delattr(calculated_mood._runtime, "last_facility_levels")
    sync = MagicMock(wraps=sync_model)
    monkeypatch.setattr(calculated_mood, "sync_model", sync)
    calculated_mood.sync_dispatch_model(data, already_synced=True)
    calculated_mood.sync_dispatch_model(data)
    sync.assert_not_called()
    levels = MagicMock(wraps=calculated_mood._facility_levels)
    monkeypatch.setattr(calculated_mood, "_facility_levels", levels)
    assert data.calculated_mood("伊内丝", NOW) == 12
    levels.assert_not_called()
    sync.reset_mock()
    data.facility_levels["dormitory_1"] = 1
    calculated_mood.sync_dispatch_model(data)
    sync.assert_called_once_with(data)
    assert data.mood_model.rooms["dormitory_1"]["level"] == 1


def test_read_queries_reuse_inputs_until_model_or_owner_changes(solver, monkeypatch):
    data = enable(solver, monkeypatch)
    model = data.mood_model
    levels = MagicMock(wraps=calculated_mood._facility_levels)
    monkeypatch.setattr(calculated_mood, "_facility_levels", levels)
    first = data.calculated_mood("伊内丝", NOW + timedelta(minutes=1))
    later = data.calculated_mood("伊内丝", NOW + timedelta(minutes=2))
    assert later < first
    assert levels.call_count <= 1
    assert model.at == NOW
    op = data.operators["伊内丝"]
    original = model.positions[op.name]
    model.positions[op.name] = ("", -1)
    sync_model(data, NOW, advance_clock=False)
    assert model.positions[op.name] == original
    model.rooms[original[0]]["roster"].clear()
    sync_model(data, NOW, advance_clock=False)
    assert op.name in model.rooms[original[0]]["roster"]
    op.current_room, op.current_index = "dormitory_1", 2
    sync_model(data, NOW, advance_clock=False)
    assert model.positions[op.name] == ("dormitory_1", 2)
    assert data.calculated_mood(op.name, NOW + timedelta(minutes=1)) > 12
    data.facility_levels["dormitory_1"] = 1
    sync_model(data, NOW, advance_clock=False)
    assert model.rooms["dormitory_1"]["level"] == 1
    sync_model(data, NOW + timedelta(minutes=1))
    assert model.at == NOW + timedelta(minutes=1)


def test_automatic_transfer_does_not_resync_unchanged_home_inputs(solver, monkeypatch):
    data = observed_single_room(solver, monkeypatch, "夜刀")
    calculated_mood.sync_dispatch_model(data)
    model = data.mood_model
    model.advance(NOW + timedelta(hours=3))
    assert model._rates()["香草"] == pytest.approx(-4.55)
    assert model.automatic_targets
    sync = MagicMock(wraps=sync_model)
    monkeypatch.setattr(calculated_mood, "sync_model", sync)
    calculated_mood.sync_dispatch_model(data)
    sync.assert_not_called()
    data.operators["芬"].dorm_recipient_roster = ()
    calculated_mood.sync_dispatch_model(data)
    sync.assert_called_once_with(data)
    assert not model.single_targets


def test_home_visits_refresh_changed_skill_and_recipient_inputs(solver, monkeypatch):
    data = enable(solver, monkeypatch)
    solver.find = MagicMock(return_value=None)
    solver.back = MagicMock()
    solver.infra_main()
    stages = {"伊内丝": (2, 75)}
    monkeypatch.setattr(calculated_mood, "known_operator_stages", lambda owner: stages)
    solver.infra_main()
    assert data.mood_model.stages == stages
    stages["伊内丝"] = (2, 90)
    solver.infra_main()
    assert data.mood_model.stages == stages
    op = data.operators["伊内丝"]
    op.dorm_position_version += 1
    solver.infra_main()
    assert data.mood_model.versions[op.name] == op.dorm_position_version


def test_disabled_mood_timing_does_not_sample_clock_or_sync_model(
    solver, monkeypatch, caplog
):
    from arknights_mower.utils.log import logger

    clock, sync = MagicMock(), MagicMock()
    monkeypatch.setattr(calculated_mood, "perf_counter", clock)
    monkeypatch.setattr(calculated_mood, "sync_model", sync)
    caplog.set_level(logging.DEBUG, logger=logger.name)
    solver.find = MagicMock(return_value=None)
    solver.back = MagicMock()

    solver.infra_main()

    clock.assert_not_called()
    sync.assert_not_called()
    assert mood_timing_events(caplog) == []


def test_enabled_mood_timing_skips_batches_without_measurements(
    solver, monkeypatch, caplog
):
    enable(solver, monkeypatch)
    caplog.set_level(logging.INFO)
    clock = MagicMock()
    monkeypatch.setattr(calculated_mood, "perf_counter", clock)
    solver._plan_dorm_recovery = MagicMock(return_value=False)

    solver.plan_solver()

    clock.assert_not_called()
    assert mood_timing_events(caplog) == []
    assert calculated_mood._runtime.timing is None


def test_mood_timing_reports_failure_and_releases_batch(solver, monkeypatch, caplog):
    from arknights_mower.utils.log import logger

    enable(solver, monkeypatch)
    failure = RuntimeError("snapshot unavailable")
    monkeypatch.setattr(
        "arknights_mower.utils.mastery_recommendation.get_cultivate_snapshot",
        MagicMock(side_effect=failure),
    )
    ticks = iter([0.0, 0.002])
    monkeypatch.setattr(calculated_mood, "perf_counter", lambda: next(ticks))
    caplog.set_level(logging.DEBUG, logger=logger.name)

    with pytest.raises(RuntimeError) as raised:
        solver.infra_main()

    assert raised.value is failure
    start, failed = mood_timing_events(caplog)
    assert start["phase"] == "started" and failed["phase"] == "failed"
    assert start["id"] == failed["id"]
    assert failed["summary"] == "基建调度：心情推算中断，耗时 0.002 秒"
    assert calculated_mood._runtime.timing is None


def test_infra_mood_summary_finishes_before_scene_read_fails(
    solver, monkeypatch, caplog
):
    from arknights_mower.utils.log import logger

    enable(solver, monkeypatch)
    ticks = iter([0.0, 0.5])
    monkeypatch.setattr(calculated_mood, "perf_counter", lambda: next(ticks))
    caplog.set_level(logging.INFO, logger=logger.name)
    failure = ConnectionError("device read failed")

    def find_scene(element):
        assert element == "control_central"
        start, completed = mood_timing_events(caplog)
        assert [start["phase"], completed["phase"]] == ["started", "completed"]
        assert start["id"] == completed["id"]
        assert completed["summary"] == "基建调度：心情推算完成，耗时 0.500 秒"
        raise failure

    solver.find = find_scene
    with pytest.raises(ConnectionError) as raised:
        solver.infra_main()

    assert raised.value is failure
    assert [event["phase"] for event in mood_timing_events(caplog)] == [
        "started",
        "completed",
    ]
    assert calculated_mood._runtime.timing is None


def test_planning_timing_includes_projection_queries_without_between_call_work(
    solver, monkeypatch, caplog
):
    from arknights_mower.utils.log import logger

    data = enable(solver, monkeypatch)
    ticks = iter(
        [10.0, 10.125, 20.0, 20.625, 30.0, 30.75, 40.0, 40.25, 50.0, 51.0, 60.0, 60.375]
    )
    expected_details = iter([1, 1, 2, 2, 2, 2, 2, 2, 3, 3, 3, 3])

    def measure_time():
        assert sum(
            record.getMessage() != "当前模型计算"
            for record in mood_timing_details(caplog)
        ) == next(expected_details)
        logger.info("当前模型计算")
        return next(ticks)

    clock = MagicMock(side_effect=measure_time)
    monkeypatch.setattr(calculated_mood, "perf_counter", clock)
    caplog.set_level(logging.DEBUG, logger=logger.name)

    def plan_recovery():
        sync_model(data, NOW)
        logger.info("继续换班规划")
        assert data.calculated_mood_rate("伊内丝", NOW + timedelta(hours=1)) > 0
        assert data.operators["伊内丝"].current_mood(NOW + timedelta(hours=1)) < 12
        assert data.calculated_mood_deadline("伊内丝", 6, NOW) > NOW
        assert data.calculated_mood_rate("伊内丝", NOW + timedelta(hours=1)) > 0
        return False

    solver._plan_dorm_recovery = plan_recovery
    solver.plan_solver()

    assert clock.call_count == 12
    events = mood_timing_events(caplog)
    assert [event["phase"] for event in events] == ["started", "completed"]
    assert len({event["id"] for event in events}) == 1
    parent = {"type": "mood-calculation", "id": events[0]["id"]}
    for record in caplog.records:
        if record.getMessage() == "当前模型计算":
            assert record.log_parent == parent
        if record.getMessage() == "继续换班规划":
            assert not hasattr(record, "log_parent")
    assert all(event["label"] == "普通换班规划" for event in events)
    assert events[-1]["summary"] == "普通换班规划：心情推算完成，耗时 3.125 秒"
    details = [
        record
        for record in mood_timing_details(caplog)
        if record.getMessage() != "当前模型计算"
    ]
    assert [record.getMessage() for record in details] == [
        "更新设施和基建技能资料（推算从已有心情读数开始）",
        "推算心情和变化速度",
        "推算达到目标心情的时间",
        "分项耗时：更新设施和基建技能资料 0.375 秒、推算心情和变化速度 1.750 秒、"
        "推算达到目标心情的时间 1.000 秒",
    ]
    assert all(record.log_parent == parent for record in details)
    assert data.mood_model.at == NOW
    assert data.mood_model.moods["伊内丝"] == 12
