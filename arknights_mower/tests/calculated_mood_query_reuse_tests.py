"""同刻查询和分段目标到达复用已知速率，保留观测及技能边界。"""

import copy
import json
import pickle
import threading
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from arknights_mower.utils import calculated_mood
from arknights_mower.utils.resting_priority import has_resting_mood, resting_mood

NOW = datetime(2026, 10, 25, 3)


def model(monkeypatch):
    monkeypatch.setattr(calculated_mood, "_runtime", threading.local())
    calls = []

    def rates(payload):
        calls.append(dict(payload["moods"]))
        return {
            "rates": {
                "worker": 1 if payload["moods"]["provider"] > 0 else 2,
                "provider": 1,
            },
            "thresholds": [0, 12, 24],
            "automaticTargets": {},
        }

    monkeypatch.setattr(calculated_mood, "shared_rates", rates)
    value = calculated_mood.CalculatedMood()
    value.at = NOW
    value.moods = {"worker": 24, "provider": 4}
    return value, calls


def test_current_value_reuses_valid_rates_without_copy_or_mutation(monkeypatch):
    value, calls = model(monkeypatch)
    value._rates()
    before = pickle.dumps(value)
    monkeypatch.setattr(
        calculated_mood.CalculatedMood,
        "__deepcopy__",
        lambda *args: pytest.fail("同刻已知速率不应复制模型"),
    )
    monkeypatch.setattr(
        calculated_mood.json,
        "dumps",
        lambda *args, **kwargs: pytest.fail("输入未变时不应重复序列化"),
    )
    monkeypatch.setattr(
        calculated_mood,
        "bisect_left",
        lambda *args: pytest.fail("心情和阈值未变时不应重复计算区间"),
    )
    assert value.value("worker", NOW) == 24
    assert len(calls) == 1
    assert pickle.dumps(value) == before


def test_target_deadline_stops_before_calculating_post_target_rates(monkeypatch):
    value, calls = model(monkeypatch)
    before = pickle.dumps(value)
    # 前四小时消耗 4，提供技能者耗尽后以每小时 2 到达目标 12。
    assert value.deadline("worker", 12, NOW) == NOW + timedelta(hours=8)
    assert len(calls) == 2
    assert pickle.dumps(value) == before
    # 后续目标仍须跨过 12 的边界，不把较早目标当作最终轨迹。
    assert value.deadline("worker", 0, NOW) == NOW + timedelta(hours=14)
    assert len(calls) == 3
    assert value.deadline("worker", 0, NOW, max_hours=13) is None
    assert value.deadline("worker", -1, NOW) is None


def test_unknown_name_does_not_construct_a_forecast(monkeypatch):
    value, calls = model(monkeypatch)
    assert value.value("unknown", NOW + timedelta(hours=2)) is None
    assert value.deadline("unknown", 0, NOW) is None
    assert calls == []


def test_recovery_helpers_read_the_projection_clock_without_advancing_live_time(
    monkeypatch,
):
    value, _ = model(monkeypatch)
    value.enabled = True
    value._rates()
    op = SimpleNamespace(
        name="worker",
        current_room="dormitory_1",
        _mood_model=value,
        _mood_conf=SimpleNamespace(test_mood_calculation=True),
        _projection_now=NOW,
    )

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW + timedelta(hours=20)

    monkeypatch.setattr(calculated_mood, "datetime", Clock)
    before = pickle.dumps(value)
    assert has_resting_mood(op)
    assert resting_mood(op) == 24
    assert pickle.dumps(value) == before


@pytest.mark.parametrize(
    "field, path, replacement",
    [
        ("rooms", ("central", "roster"), []),
        ("stages", ("provider", 0), 0),
        ("single_targets", ("provider",), "other"),
        ("versions", ("provider",), 1),
        ("automatic_targets", ("provider", "target"), "other"),
    ],
)
def test_input_signature_detects_mutation_without_changing_saved_model(
    monkeypatch, field, path, replacement
):
    monkeypatch.setattr(calculated_mood, "_runtime", threading.local())
    value = calculated_mood.CalculatedMood()
    value.rooms = {"central": {"roster": ["provider"], "level": 5}}
    value.stages = {"provider": [2, 80]}
    value.single_targets = {"provider": "worker"}
    value.versions = {"provider": 0}
    value.automatic_targets = {"provider": {"target": "worker"}}
    before = pickle.dumps(value)
    original = value._input_signature()
    assert value._input_signature() == original
    assert pickle.dumps(value) == before
    changed = getattr(value, field)
    for key in path[:-1]:
        changed = changed[key]
    changed[path[-1]] = replacement
    mutated = pickle.dumps(value)
    expected = json.dumps(
        [
            value.rooms,
            value.stages,
            value.single_targets,
            value.versions,
            value.automatic_targets,
        ],
        sort_keys=True,
    )
    assert value._input_signature() == expected
    assert expected != original
    assert pickle.dumps(value) == mutated


def test_forecast_input_cache_keeps_live_and_projected_rosters_independent(monkeypatch):
    monkeypatch.setattr(calculated_mood, "_runtime", threading.local())
    value = calculated_mood.CalculatedMood()
    value.at = NOW
    value.moods = {"阿米娅": 24, "桃金娘": 24}
    value.rooms = {
        "central": {"roster": ["阿米娅"], "level": 5},
        "room_1_1": {"roster": ["桃金娘"], "facility": "trade", "level": 3},
    }
    value.stages = {"阿米娅": (2, 80), "桃金娘": (2, 70)}
    future = NOW + timedelta(hours=1)
    before = pickle.dumps(value)
    assert value.value("桃金娘", future) == pytest.approx(23.3)
    assert pickle.dumps(value) == before
    projected = copy.deepcopy(value)
    projected.rooms["central"]["roster"].clear()
    projected_before = pickle.dumps(projected)
    assert projected.value("桃金娘", future) == pytest.approx(23.25)
    assert pickle.dumps(projected) == projected_before
    assert value.value("桃金娘", future) == pytest.approx(23.3)
    assert pickle.dumps(value) == before
    value.rooms["central"]["roster"].clear()
    mutated = pickle.dumps(value)
    assert value.value("桃金娘", future) == pytest.approx(23.25)
    assert pickle.dumps(value) == mutated


def test_deadlines_skip_idle_baselines_but_keep_all_room_skill_inputs(monkeypatch):
    monkeypatch.setattr(calculated_mood, "_runtime", threading.local())
    value = calculated_mood.CalculatedMood()
    value.at = NOW
    value.rooms = {
        "central": {"roster": ["阿米娅"], "level": 5},
        "room_1_1": {"roster": ["桃金娘"], "facility": "trade", "level": 3},
        "dormitory_1": {"roster": ["闪灵", "芬", "香草"], "level": 5},
    }
    value.moods = {"阿米娅": 1, "桃金娘": 20, "闪灵": 24, "芬": 6, "香草": 7, "陈": 8}
    value.stages = {name: (1, 50) for name in value.moods}
    value.versions = dict.fromkeys(value.moods, 1)
    calls = []
    rates = calculated_mood.shared_rates

    def record(payload):
        calls.append(payload)
        return rates(payload)

    monkeypatch.setattr(calculated_mood, "shared_rates", record)
    before = pickle.dumps(value)
    work = value.deadline("桃金娘", 0, NOW)
    rest = value.deadline("香草", 24, NOW)
    assert calls and all(
        "陈" not in payload[field]
        for payload in calls
        for field in ("moods", "stages", "versions")
    )
    assert value.value("桃金娘", work) <= 1e-7
    assert value.value("香草", rest) == 24
    assert value.deadline("陈", 8, NOW) == NOW
    assert value.deadline("陈", 24, NOW) is None
    assert pickle.dumps(value) == before
    value.move("陈", "dormitory_1", 3, NOW)
    due = value.deadline("陈", 24, NOW)
    assert due > NOW and value.value("陈", due) == 24
