"""同刻查询和分段目标到达复用已知速率，保留观测及技能边界。"""

import copy
import json
import pickle
import threading
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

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
    local_json = MagicMock(wraps=json)
    monkeypatch.setattr(calculated_mood, "json", local_json)
    monkeypatch.setattr(
        calculated_mood,
        "bisect_left",
        lambda *args: pytest.fail("心情和阈值未变时不应重复计算区间"),
    )
    assert value.value("worker", NOW) == 24
    local_json.dumps.assert_not_called()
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


def test_idle_target_does_not_forecast_other_rooms_until_exhaustion(monkeypatch):
    monkeypatch.setattr(calculated_mood, "_runtime", threading.local())
    value = calculated_mood.CalculatedMood()
    value.at = NOW
    value.rooms = {
        "central": {"roster": ["阿米娅"], "level": 5},
        "room_1_1": {"roster": ["芬"], "facility": "trade", "level": 3},
        "dormitory_1": {"roster": [], "level": 5},
    }
    value.moods = {"阿米娅": 1, "芬": 22, "令": 11.8, "未知干员": 16}
    before = pickle.dumps(value)
    with monkeypatch.context() as patch:
        patch.setattr(
            calculated_mood.CalculatedMood,
            "_deadline_node",
            lambda *args: pytest.fail("空闲干员的目标不需要推演在岗干员的期限"),
        )
        assert value.deadline("令", 12, NOW) is None
        assert value.deadline("令", 11, NOW) == NOW
        assert value.deadline("未知干员", 12, NOW) is None
    assert pickle.dumps(value) == before
    value.move("令", "dormitory_1", 0, NOW)
    assert value.deadline("令", 12, NOW) > NOW


def test_restored_forecast_skips_idle_mood_bands_before_first_rate(monkeypatch):
    monkeypatch.setattr(calculated_mood, "_runtime", threading.local())
    value = calculated_mood.CalculatedMood()
    value.at = NOW
    value.rooms = {"room_1_1": {"roster": ["芬"], "facility": "trade", "level": 3}}
    value.moods = {"芬": 23, "陈": 8}
    # 恢复已保存的时间线时保留分段阈值，速率缓存则从空开始。
    value.thresholds = [0, 4, 8, 12, 16, 18, 20, 24]
    bands = calculated_mood._rate_bands

    def active_only(source, *args):
        assert "陈" not in source
        return bands(source, *args)

    monkeypatch.setattr(calculated_mood, "_rate_bands", active_only)
    before = pickle.dumps(value)
    for seconds in (0, 1, 2):
        moods, rates = value.snapshot(NOW + timedelta(seconds=seconds))
        assert moods["芬"] == pytest.approx(23 - seconds / 3600)
        assert moods["陈"] == 8 and rates["陈"] == 0
    assert pickle.dumps(value) == before


def test_forecasts_reuse_constant_work_rates_across_unrelated_thresholds(monkeypatch):
    monkeypatch.setattr(calculated_mood, "_runtime", threading.local())
    value = calculated_mood.CalculatedMood()
    value.at = NOW
    value.rooms = {
        "room_1_1": {"roster": ["芬", "香草"], "facility": "trade", "level": 3}
    }
    value.moods = {"芬": 23, "香草": 21, "陈": 8, "未知干员": 10}
    value.stages = {name: (1, 50) for name in value.moods}
    value.versions = dict.fromkeys(value.moods, 1)
    runtime = calculated_mood._shared_runtime()
    calculate = runtime.calculate
    requests = []

    def record(request):
        requests.append(json.loads(request))
        return calculate(request)

    monkeypatch.setattr(runtime, "calculate", record)
    before = pickle.dumps(value)
    # 两人贸易站每小时消耗 0.95，期间没有人耗尽，也没有改变速率的技能。
    for hour in (6, 12, 18):
        moods, rates = value.snapshot(NOW + timedelta(hours=hour))
        assert moods["芬"] == pytest.approx(23 - 0.95 * hour)
        assert moods["陈"] == 8 and rates["陈"] == 0
        assert "未知干员" not in rates
    for delta in (0, 2):
        due = value.deadline("芬", 6, NOW + timedelta(seconds=delta))
        assert due == pytest.approx(
            NOW + timedelta(hours=17 / 0.95), abs=timedelta(microseconds=5)
        )
    assert pickle.dumps(value) == before
    assert len(requests) == 1
    for field in ("moods", "stages", "versions"):
        assert set(requests[0][field]) == {"芬", "香草"}
    value.move("陈", "room_1_1", 2, NOW)
    assert value.value("陈", NOW + timedelta(hours=1)) == pytest.approx(7.1)


@pytest.mark.parametrize(
    "provider,consumption,before,after",
    [("令", 0.95, 0.78, 0.8), ("夕", 1.4, 0.8, 0.78)],
)
def test_work_forecast_keeps_control_skill_boundary(
    provider, consumption, before, after
):
    value = calculated_mood.CalculatedMood()
    value.at = NOW
    value.rooms = {
        "central": {"roster": [provider], "level": 5},
        "room_1_1": {"roster": ["铎铃", "芬"], "facility": "trade", "level": 3},
    }
    value.moods = {provider: 12 + consumption, "铎铃": 23, "芬": 22}
    assert value.value("芬", NOW + timedelta(hours=3)) == pytest.approx(
        22 - before - 2 * after
    )
    assert value.deadline("芬", 22 - before - 2 * after, NOW) == pytest.approx(
        NOW + timedelta(hours=3), abs=timedelta(microseconds=5)
    )


@pytest.mark.parametrize("provider,threshold", [("刺玫", 18), ("撷英调香师", 20)])
def test_recovery_forecast_changes_rate_at_fatigue_boundary(provider, threshold):
    value = calculated_mood.CalculatedMood()
    value.at = NOW
    value.rooms = {"dormitory_1": {"roster": [provider, "芬"], "level": 5}}
    value.moods = {provider: 24, "芬": threshold - 4.25}
    boundary = NOW + timedelta(hours=1)
    assert value.value("芬", boundary) == threshold
    assert value.value("芬", boundary + timedelta(minutes=30)) == pytest.approx(
        threshold + 4.15 / 2
    )
    due = value.deadline("芬", 24, NOW)
    assert due == pytest.approx(
        boundary + timedelta(hours=(24 - threshold) / 4.15),
        abs=timedelta(microseconds=5),
    )
    assert value.value("芬", due) == 24


def test_shifted_forecast_reuses_rates_but_keeps_exact_values_and_horizon(monkeypatch):
    monkeypatch.setattr(calculated_mood, "_runtime", threading.local())
    value = calculated_mood.CalculatedMood()
    value.at = NOW
    value.rooms = {
        "central": {"roster": ["阿米娅"], "level": 5},
        "room_1_1": {"roster": ["桃金娘"], "facility": "trade", "level": 3},
    }
    value.moods = {"阿米娅": 2, "桃金娘": 22}
    expected = NOW + timedelta(hours=2 / 0.95 + (22 - 0.7 * 2 / 0.95) / 0.75)
    assert value.deadline("桃金娘", 0, NOW) == pytest.approx(
        expected, abs=timedelta(microseconds=5)
    )
    runtime = calculated_mood._runtime
    value.observe("桃金娘", 21.75, NOW)
    expected -= timedelta(hours=0.25 / 0.75)
    with monkeypatch.context() as patch:
        patch.setattr(
            runtime,
            "calculate",
            lambda request: pytest.fail("中枢耗尽前后的速率均已计算"),
        )
        later = NOW + timedelta(seconds=2)
        assert value.deadline("桃金娘", 0, later, max_hours=1) is None
        assert value.deadline("桃金娘", 0, later) == pytest.approx(
            expected, abs=timedelta(microseconds=5)
        )
        assert value.value("桃金娘", later) == pytest.approx(21.75 - 0.7 * 2 / 3600)
    value.observe("阿米娅", 0, NOW)
    assert value.value("桃金娘", NOW + timedelta(hours=1)) == pytest.approx(21)


def test_independent_dorm_forecasts_choose_their_own_lowest_recipient(monkeypatch):
    monkeypatch.setattr(calculated_mood, "_runtime", threading.local())
    first = calculated_mood.CalculatedMood()
    first.at = NOW
    first.rooms = {"dormitory_1": {"roster": ["闪灵", "芬", "香草"], "level": 5}}
    first.moods = {"闪灵": 24, "芬": 6, "香草": 7}
    second = copy.deepcopy(first)
    second.moods.update({"芬": 7, "香草": 6})
    assert first.snapshot(NOW)[1]["芬"] == -4.75
    assert second.snapshot(NOW)[1]["香草"] == -4.75
    assert first.snapshot(NOW)[1]["香草"] == -4


def test_exact_zero_stops_a_skill_even_within_the_boundary_tolerance(monkeypatch):
    monkeypatch.setattr(calculated_mood, "_runtime", threading.local())
    value = calculated_mood.CalculatedMood()
    value.at = NOW
    value.rooms = {
        "central": {"roster": ["阿米娅"], "level": 5},
        "room_1_1": {"roster": ["桃金娘"], "facility": "trade", "level": 3},
    }
    value.moods = {"阿米娅": 5e-9, "桃金娘": 23}
    assert value._rates()["桃金娘"] == pytest.approx(0.7)
    value.advance(NOW + timedelta(seconds=1))
    assert value.moods["阿米娅"] == 0
    assert value._rates()["阿米娅"] == 0
    assert value._rates()["桃金娘"] == pytest.approx(0.75)


def test_automatic_recovery_reuses_only_the_same_dorm_mood_order(monkeypatch):
    monkeypatch.setattr(calculated_mood, "_runtime", threading.local())
    runtime = calculated_mood._shared_runtime()
    calculate = MagicMock(wraps=runtime.calculate)
    monkeypatch.setattr(runtime, "calculate", calculate)

    def rates(first, second):
        return calculated_mood.shared_rates(
            {
                "rooms": {
                    "dormitory_1": {"roster": ["闪灵", "芬", "香草"], "level": 5}
                },
                "moods": {"闪灵": 24, "芬": first, "香草": second},
            }
        )["rates"]

    assert rates(6, 7)["芬"] == -4.75
    assert rates(9, 10)["芬"] == -4.75
    assert calculate.call_count == 1
    assert rates(10, 9)["香草"] == -4.75
    assert rates(9, 9)["芬"] == -4.75
    # 技能阈值处的上行微调可能反转极近的两个候选。
    assert rates(8, 8 + 1.5e-8)["香草"] == -4.75
    assert rates(6, 7)["芬"] == -4.75


def test_read_only_forecast_isolates_values_without_copying_history(monkeypatch):
    monkeypatch.setattr(calculated_mood, "_runtime", threading.local())
    value = calculated_mood.CalculatedMood()
    value.at = NOW
    value.rooms = {"dormitory_1": {"roster": ["闪灵", "芬", "香草"], "level": 5}}
    value.moods = {"闪灵": 24, "芬": 23, "香草": 20}
    value.observed = dict.fromkeys(value.moods, NOW)
    value.events = {"past": NOW}
    before = pickle.dumps(value)
    monkeypatch.setattr(
        calculated_mood.CalculatedMood,
        "__deepcopy__",
        lambda *args: pytest.fail("只读查询不应复制观察记录和操作历史"),
    )
    current, _ = value.snapshot(NOW)
    later, rates = value.snapshot(NOW + timedelta(minutes=30))
    assert later["芬"] == 24 and rates["香草"] == -4.75
    assert pickle.dumps(value) == before
    value.observe("芬", 1, NOW)
    value.move("闪灵", "", -1, NOW)
    assert current["芬"] == 23
    assert later["芬"] == 24 and rates["香草"] == -4.75
    assert value.value("芬", NOW + timedelta(minutes=30)) == 3


def test_roster_cache_does_not_share_mutable_thresholds_with_callers(monkeypatch):
    monkeypatch.setattr(calculated_mood, "_runtime", threading.local())
    request = {
        "rooms": {
            "central": {"roster": ["令"], "level": 5},
            "room_1_1": {"roster": ["铎铃", "芬"], "facility": "trade", "level": 3},
        },
        "moods": {"令": 13, "铎铃": 20, "芬": 21},
    }
    first = calculated_mood.shared_rates(request)
    assert first["rates"]["芬"] == pytest.approx(0.78)
    first["rateThresholds"]["令"][0] = 10
    first["rates"]["芬"] = 99
    request["moods"]["令"] = 11
    assert calculated_mood.shared_rates(request)["rates"]["芬"] == pytest.approx(0.8)
    request["moods"]["令"] = 14
    assert calculated_mood.shared_rates(request)["rates"]["芬"] == pytest.approx(0.78)


def test_roster_and_rate_segment_caches_are_bounded(monkeypatch):
    monkeypatch.setattr(calculated_mood, "_runtime", threading.local())
    names = ["芬", "香草", "桃金娘", "黑角", "米格鲁", "夜刀", "克洛丝"]
    rooms = {
        "room_1_1": {"roster": names[:3], "facility": "trade"},
        "room_1_2": {"roster": names[3:6], "facility": "trade"},
        "room_1_3": {"roster": names[6:], "facility": "power"},
    }
    for index in range(65):
        moods = {name: 0 if index & 1 << i else 24 for i, name in enumerate(names)}
        calculated_mood.shared_rates({"moods": moods, "rooms": rooms})
    cache = calculated_mood._runtime.roster_rates
    ((_, segments),) = cache.values()
    assert len(segments) == 64
    for version in range(16):
        calculated_mood.shared_rates(
            {"moods": moods, "rooms": rooms, "versions": {"芬": version}}
        )
    assert len(cache) == 16


def test_idle_mood_keeps_boundary_rounding_during_work_forecast():
    value = calculated_mood.CalculatedMood()
    value.at = NOW
    value.rooms = {"room_1_1": {"roster": ["芬"], "facility": "trade"}}
    value.moods = {"芬": 23, "陈": 24 - 1e-10, "香草": 12 - 1e-5}
    moods, rates = value.snapshot(NOW + timedelta(hours=10))
    assert moods == {"芬": 13, "陈": 24, "香草": 12 - 1e-5}
    assert rates["陈"] == rates["香草"] == 0


def test_single_forecast_before_first_boundary_skips_roster_projection(monkeypatch):
    monkeypatch.setattr(calculated_mood, "_runtime", threading.local())
    value = calculated_mood.CalculatedMood()
    value.at = NOW
    value.rooms = {
        "central": {"roster": ["令"], "level": 5},
        "room_1_1": {"roster": ["铎铃", "芬"], "facility": "trade", "level": 3},
    }
    value.moods = {"令": 12.95, "铎铃": 23, "芬": 22, "陈": 24 - 1e-10}
    value._rates()
    before = pickle.dumps(value)
    with monkeypatch.context() as patch:
        patch.setattr(
            calculated_mood.CalculatedMood,
            "_snapshot",
            lambda *args: pytest.fail("首个边界前只需计算所查干员的心情"),
        )
        for us in (1, 3_500_000, 1_800_000_000):
            when = NOW + timedelta(microseconds=us)
            assert value.value("芬", when) == 22 - 0.78 * (
                (when - NOW).total_seconds() / 3600
            )
            assert value.value("陈", when) == 24
    assert value.value("令", NOW + timedelta(hours=1)) == 12
    assert value.value("芬", NOW + timedelta(hours=3)) == pytest.approx(19.62)
    assert pickle.dumps(value) == before
    value.moods["令"] = 11
    assert value.value("芬", NOW + timedelta(minutes=30)) == pytest.approx(21.6)
    value.rooms["central"]["roster"].clear()
    assert value.value("芬", NOW + timedelta(minutes=30)) == pytest.approx(21.575)


def test_distinct_queries_resume_only_complete_segments_in_order(monkeypatch):
    monkeypatch.setattr(calculated_mood, "_runtime", threading.local())
    value = calculated_mood.CalculatedMood()
    value.at = NOW
    value.rooms = {
        "room_1_1": {"roster": ["芬", "香草"], "facility": "trade", "level": 3},
        "dormitory_1": {"roster": ["闪灵", "陈", "米格鲁"], "level": 5},
    }
    value.moods = {"芬": 23, "香草": 21, "闪灵": 24, "陈": 6, "米格鲁": 7}
    times = [
        NOW + timedelta(hours=h, microseconds=us)
        for h, us in ((3, 19), (4, 37), (2, 71), (7, 59), (4, 36))
    ]
    expected = []
    for when in times:
        independent = copy.deepcopy(value)
        independent.advance(when)
        expected.append((independent.moods, independent._rates()))
    rates = calculated_mood.CalculatedMood._rates
    starts = []

    def count_initial_rates(model, *args):
        if model.moods == value.moods:
            starts.append(model.at)
        return rates(model, *args)

    monkeypatch.setattr(calculated_mood.CalculatedMood, "_rates", count_initial_rates)
    before = pickle.dumps(value)
    for when, snapshot in zip(times, expected, strict=True):
        assert value.snapshot(when) == snapshot
    assert starts == [NOW]
    # 单回对象已经转移。相邻时刻可用当前分段的起点，只计算一个人。
    later = times[1] + timedelta(microseconds=1)
    independent = copy.deepcopy(value)
    independent.advance(later)
    with monkeypatch.context() as patch:
        patch.setattr(
            calculated_mood.CalculatedMood,
            "_snapshot",
            lambda *args: pytest.fail("完整分段之后的查询不应重算整组"),
        )
        for name in value.moods:
            assert value.value(name, later) == independent.moods[name]
    assert pickle.dumps(value) == before
    value.moods["陈"] = 8
    independent = copy.deepcopy(value)
    independent.advance(times[-1])
    starts.clear()
    assert value.snapshot(times[-1]) == (independent.moods, independent._rates())
    assert starts == [NOW]


def test_warm_snapshot_keeps_exact_values_until_control_skill_changes(monkeypatch):
    monkeypatch.setattr(calculated_mood, "_runtime", threading.local())
    value = calculated_mood.CalculatedMood()
    value.at = NOW
    value.rooms = {
        "central": {"roster": ["令"], "level": 5},
        "room_1_1": {"roster": ["铎铃", "芬"], "facility": "trade", "level": 3},
    }
    value.moods = {"令": 12.95, "铎铃": 23, "芬": 22, "陈": 12 + 1e-10}
    before = pickle.dumps(value)
    first, rates = value.snapshot(NOW + timedelta(seconds=1))
    with monkeypatch.context() as patch:
        patch.setattr(
            calculated_mood.CalculatedMood,
            "_rates",
            lambda *args: pytest.fail("同段内的整组查询不应重复匹配速率"),
        )
        second, next_rates = value.snapshot(NOW + timedelta(minutes=30))
        assert next_rates == rates
        assert first["芬"] == 22 - rates["芬"] * (1 / 3600)
        assert second["芬"] == 22 - rates["芬"] / 2
        assert first["陈"] == second["陈"] == 12
    # 一微秒前的数值已进入技能阈值容差，须复查速率。
    near = NOW + timedelta(hours=1, microseconds=-1)
    direct = copy.deepcopy(value)
    direct.advance(near)
    assert value.snapshot(near) == (direct.moods, direct._rates())
    assert value.snapshot(NOW + timedelta(hours=1))[1]["芬"] == pytest.approx(0.8)
    assert pickle.dumps(value) == before


def test_bounded_forecasts_continue_beyond_last_cached_segment(monkeypatch):
    monkeypatch.setattr(calculated_mood, "_runtime", threading.local())
    monkeypatch.setattr(
        calculated_mood,
        "shared_rates",
        lambda payload: {
            "rates": {"芬": 1},
            "thresholds": [i / 8 for i in range(193)],
            "rateThresholds": {},
            "automaticTargets": {},
        },
    )
    value = calculated_mood.CalculatedMood()
    value.at = NOW
    value.rooms = {"room_1_1": {"roster": ["芬"], "facility": "trade"}}
    for i in range(5):
        value.moods["芬"] = 24 - i / 8
        for hours in (20, 19, 21):
            assert value.value("芬", NOW + timedelta(hours=hours)) == 24 - i / 8 - hours
    paths = calculated_mood._runtime.forecasts
    assert len(paths) == 4
    assert all(len(path) == 96 for path in paths.values())
    assert all(path[0].rates is path[-1].rates for path in paths.values())


def test_stop_after_one_boundary_preserves_baseline_and_next_query(monkeypatch):
    from arknights_mower.utils.csleep import MowerExit, cancellation_scope

    monkeypatch.setattr(calculated_mood, "_runtime", threading.local())
    value = calculated_mood.CalculatedMood()
    value.at = NOW
    value.rooms = {"dormitory_1": {"roster": ["闪灵", "芬", "香草"], "level": 5}}
    value.moods = {"闪灵": 24, "芬": 6, "香草": 7}
    target = NOW + timedelta(hours=4)
    before = pickle.dumps(value)
    apply = MagicMock(wraps=calculated_mood._apply_rates)
    monkeypatch.setattr(calculated_mood, "_apply_rates", apply)
    for query in (value.advance, value.snapshot):
        apply.reset_mock()
        with cancellation_scope(lambda: apply.called), pytest.raises(MowerExit):
            query(target)
        assert pickle.dumps(value) == before
    independent = copy.deepcopy(value)
    independent.advance(target)
    assert value.snapshot(target) == (independent.moods, independent._rates())
    assert pickle.dumps(value) == before
