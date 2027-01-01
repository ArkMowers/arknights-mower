"""独立保存计算心情，复用收益演算中的技能规则。"""

import copy
import hashlib
import json
import math
import threading
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from contextlib import contextmanager
from datetime import datetime, timedelta
from functools import wraps
from itertools import chain, pairwise
from pathlib import Path
from time import perf_counter
from types import MappingProxyType
from uuid import uuid4

_runtime = threading.local()
_DATA = Path(__file__).parents[1] / "data" / "mood"
_MOOD_INPUTS = "更新设施和基建技能资料"
_EVENT_LIMIT = 2048
MOOD_ESTIMATE = "推算心情和变化速度"
MOOD_DEADLINE = "推算达到目标心情的时间"


def _rules_hash():
    return json.loads((_DATA / "source.json").read_text("utf-8"))["rules_sha256"]


def _log_mood_timing(timing, phase, status):
    from arknights_mower.utils.log import logger

    message = f"{timing['label']}：{status}"
    parent = timing["parent"]
    event = {
        **parent,
        "label": timing["label"],
        "phase": phase,
        "anchor": phase == "started",
        "summary": message,
    }
    if phase != "started":
        event["elapsed_us"] = round(sum(timing["elapsed"].values()) * 1_000_000)
    logger.info(
        message,
        extra={"log_parent": parent, "log_event": event},
    )


def _duration(seconds):
    if 0 < seconds < 0.001:
        return f"{round(seconds * 1_000_000)} 微秒"
    return f"{seconds:.3f} 秒"


def _finish_mood_timing(timing, *, failed=False):
    elapsed = timing["elapsed"]
    if not elapsed or timing["measuring"]:
        return
    from arknights_mower.utils.log import logger

    logger.debug(
        "心情推算统计：计时调用 %d 次，调用技能引擎 %d 次",
        timing["calls"],
        timing["evaluations"],
        extra={"log_parent": timing["parent"]},
    )
    if len(elapsed) > 1:
        logger.info(
            "分项耗时：%s",
            "、".join(
                f"{work} {_duration(duration)}" for work, duration in elapsed.items()
            ),
            extra={"log_parent": timing["parent"]},
        )
    result = "中断" if failed else "完成"
    _log_mood_timing(
        timing,
        "failed" if failed else "completed",
        f"心情推算{result}，耗时 {_duration(sum(elapsed.values()))}",
    )
    elapsed.clear()
    timing["calls"] = timing["evaluations"] = 0
    timing["reported_warnings"].clear()
    timing["parent"] = None


def finish_mood_calculation():
    """进入独立的设备操作前结束当前心情推算。"""
    if (timing := getattr(_runtime, "timing", None)) is not None:
        _finish_mood_timing(timing)


def log_mood_calculation(label):
    """按调度批次汇总模型同步与预测耗时，嵌套批次共用外层统计。"""

    def decorate(function):
        @wraps(function)
        def wrapped(self, *args, **kwargs):
            if (
                not getattr(
                    getattr(self, "op_data", None), "mood_calculation_enabled", False
                )
                or getattr(_runtime, "timing", None) is not None
            ):
                return function(self, *args, **kwargs)
            timing = {
                "parent": None,
                "label": label,
                "elapsed": {},
                "calls": 0,
                "evaluations": 0,
                "reported_warnings": set(),
                "measuring": False,
            }
            _runtime.timing = timing
            try:
                return function(self, *args, **kwargs)
            finally:
                _runtime.timing = None
                _finish_mood_timing(timing)

        return wrapped

    return decorate


def measure_mood_calculation(work):
    def decorate(function):
        @wraps(function)
        def wrapped(*args, **kwargs):
            timing = getattr(_runtime, "timing", None)
            if timing is None or timing["measuring"]:
                return function(*args, **kwargs)
            from arknights_mower.utils.log import log_parent_context, logger

            timing["measuring"] = True
            elapsed = timing["elapsed"]
            failed = False
            try:
                first = timing["parent"] is None
                if first:
                    timing["parent"] = {"type": "mood-calculation", "id": uuid4().hex}
                    _log_mood_timing(
                        timing, "started", "正在推算干员工作或休息时的心情变化"
                    )
                with log_parent_context(timing["parent"]):
                    if work not in elapsed:
                        logger.info(
                            "%s%s",
                            work,
                            "（推算从已有心情读数开始）" if first else "",
                        )
                        elapsed[work] = 0.0
                    timing["calls"] += 1
                    started = perf_counter()
                    try:
                        return function(*args, **kwargs)
                    except BaseException:
                        failed = True
                        raise
                    finally:
                        elapsed[work] += perf_counter() - started
            finally:
                timing["measuring"] = False
                if failed:
                    _finish_mood_timing(timing, failed=True)

        return wrapped

    return decorate


def _shared_runtime():
    import quickjs

    if not hasattr(_runtime, "context"):
        source = (_DATA / "runtime.js").read_text("utf-8").encode("utf-8")
        catalog = (_DATA.parent / "riic" / "operators.json").read_text("utf-8")
        catalog_bytes = catalog.encode("utf-8")
        manifest = json.loads((_DATA / "source.json").read_text("utf-8"))
        if (
            hashlib.sha256(source).hexdigest() != manifest["sha256"]
            or hashlib.sha256(catalog_bytes).hexdigest() != manifest["catalog_sha256"]
            or hashlib.sha256(source + catalog_bytes).hexdigest()
            != manifest["rules_sha256"]
        ):
            raise RuntimeError("心情计算资源校验失败，请重新安装当前版本")
        context = quickjs.Context()
        context.set_memory_limit(128 * 1024 * 1024)
        context.set_max_stack_size(1024 * 1024)
        context.set_time_limit(2)
        context.set("__mowerOperatorCatalogJson", catalog)
        context.eval(
            "globalThis.__mowerOperatorCatalog = JSON.parse(__mowerOperatorCatalogJson);"
            "delete globalThis.__mowerOperatorCatalogJson;"
        )
        context.eval(source.decode("utf-8"))
        context.eval("delete globalThis.__mowerOperatorCatalog;")
        _runtime.operator_names = frozenset(
            operator["name"] for operator in json.loads(catalog)["operators"]
        )
        _runtime.context = context
        _runtime.calculate = context.get("mowerMoodRates")
        _runtime.rate_results = OrderedDict()
        _runtime.roster_rates = OrderedDict()
        _runtime.facility_levels = context.get("mowerFacilityLevels")
        _runtime.facility_level_results = OrderedDict()
    return _runtime


def _exact_rate_json(runtime, payload):
    request = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    key = request.encode("utf-8", errors="surrogatepass")
    cached = runtime.rate_results
    if key in cached:
        cached.move_to_end(key)
        return cached[key]
    runtime.context.set_time_limit(2)
    if (timing := getattr(runtime, "timing", None)) and timing["measuring"]:
        timing["evaluations"] += 1
    result = runtime.calculate(request)
    cached[key] = result
    if len(cached) > 256:
        cached.popitem(last=False)
    return result


def _rate_band(value, boundaries):
    # 归零会停工，接近回满时单回转移，实读倒计时则一直生效到 24。
    state = (value <= 0, value >= 24 - 1e-8, value >= 24)
    if boundaries:
        index = bisect_left(boundaries, value)
        near = next((t for t in boundaries if abs(value - t) < 1e-8), None)
        state += (index, near)
    return state


def _rate_bands(source, thresholds, default=()):
    return tuple(
        (name, _rate_band(value, thresholds.get(name, default)))
        for name, value in sorted(source.items())
    )


def _dorm_mood_order(rooms, moods):
    """单回转移到最低心情的候选，心情相同则保留床位顺序。"""
    order = []
    for room in sorted(rooms):
        if not room.startswith("dormitory_"):
            continue
        roster = rooms[room]["roster"]
        ranked = tuple(sorted((n for n in roster if n in moods), key=moods.get))
        # 技能阈值处的心情会向上微调 2e-8。可能改变排序时交给引擎比较原值。
        if any(0 < moods[b] - moods[a] <= 1e-7 for a, b in pairwise(ranked)):
            return None
        order.append(ranked)
    return tuple(order)


def shared_rates(payload):
    """同一阵容跨预演复用速率，实际心情、查询时刻和期限仍分别计算。"""
    runtime = _shared_runtime()
    moods = payload["moods"]
    if not payload["rooms"] or any(type(v) not in (int, float) for v in moods.values()):
        return json.loads(_exact_rate_json(runtime, payload))
    order = _dorm_mood_order(payload["rooms"], moods)
    if order is None:
        return json.loads(_exact_rate_json(runtime, payload))
    cache = runtime.roster_rates
    inputs = json.dumps(
        {k: v for k, v in payload.items() if k != "moods"},
        ensure_ascii=False,
        sort_keys=True,
    )
    if inputs in cache:
        cache.move_to_end(inputs)
        thresholds, segments = cache[inputs]
        bands = (_rate_bands(moods, thresholds), order)
        if bands in segments:
            segments.move_to_end(bands)
            return json.loads(segments[bands])
    raw = _exact_rate_json(runtime, payload)
    result = json.loads(raw)
    if "rateThresholds" not in result:
        return result
    if inputs not in cache:
        thresholds = {
            name: tuple(points) for name, points in result["rateThresholds"].items()
        }
        segments = OrderedDict()
        cache[inputs] = thresholds, segments
        if len(cache) > 16:
            cache.popitem(last=False)
        bands = (_rate_bands(moods, thresholds), order)
    segments[bands] = raw
    if len(segments) > 64:
        segments.popitem(last=False)
    return result


def _roster_values(values, roster):
    return {name: values[name] for name in roster if name in values}


def _roster_rates(payload):
    """空闲干员没有设施技能。保留目录内的零速率和目录外的未知状态。"""
    roster = {name for room in payload["rooms"].values() for name in room["roster"]}
    if not roster:
        return shared_rates(payload)
    request = payload.copy()
    for field in ("moods", "stages", "versions"):
        request[field] = _roster_values(payload[field], roster)
    result = shared_rates(request)
    idle = payload["moods"].keys() - roster
    if idle:
        result["rates"].update(
            dict.fromkeys(idle & _shared_runtime().operator_names, 0)
        )
    return result


def _facility_inputs(owner):
    primary = owner.global_plan.get(owner.global_plan.get("default"))
    if primary is None:
        primary = {
            room: {
                "name": slots[0].facility if slots else "",
                "plans": [{"agent": slot.agent} for slot in slots],
            }
            for room, slots in owner.global_plan["default_plan"].plan.items()
        }
    return primary, owner.facility_levels


def _facility_levels(owner):
    runtime = _shared_runtime()
    inputs = _facility_inputs(owner)
    previous = getattr(runtime, "last_facility_levels", None)
    if previous is not None and previous[0] == inputs:
        return previous[1]
    payload = json.dumps(
        {
            "default": "plan1",
            "plan1": inputs[0],
            "facility_levels": inputs[1],
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    cached = runtime.facility_level_results
    if payload not in cached:
        runtime.context.set_time_limit(2)
        cached[payload] = runtime.facility_levels(payload)
        if len(cached) > 32:
            cached.popitem(last=False)
    cached.move_to_end(payload)
    levels = json.loads(cached[payload])
    runtime.last_facility_levels = (copy.deepcopy(inputs), levels)
    return levels


def _mood_after(value, rate, hours, thresholds):
    """单人查询和整组推演使用相同的钳制与边界舍入顺序。"""
    updated = max(0, min(24, value - rate * hours))
    index = bisect_left(thresholds, updated)
    if index and abs(updated - thresholds[index - 1]) <= 1e-9:
        return thresholds[index - 1]
    if index < len(thresholds) and abs(updated - thresholds[index]) <= 1e-9:
        return thresholds[index]
    return updated


def _active_rates(moods, rates):
    return {name: rate for name, rate in rates.items() if rate and name in moods}


def _apply_rates(moods, active, hours, thresholds, overrides, *, first):
    """推进一段。速率分区变化或缺少阈值信息时，下一段须重新匹配速率。"""
    refresh = overrides is None
    changes = active.items()
    if first:
        # 零速率只需在首段将观测值对齐到边界。
        idle = (
            (name, 0)
            for name, value in moods.items()
            if value not in (0, 24) and name not in active
        )
        changes = chain(idle, changes)
    for name, rate in changes:
        value = moods[name]
        if (value == 24 and rate < 0) or (value == 0 and rate > 0):
            continue
        updated = _mood_after(value, rate, hours, thresholds)
        moods[name] = updated
        if not refresh and value != updated:
            limits = overrides.get(name)
            refresh = _rate_band(value, limits) != _rate_band(updated, limits)
    return refresh


class _ForecastSegment:
    """只读预演的起点。首段沿用实际读数，后续各段保存上一个边界的结果。"""

    def __init__(self, model=None):
        self.moods = None if model is None else model.moods.copy()
        self.targets = None if model is None else copy.deepcopy(model.automatic_targets)
        self.rates = None

    def set_rates(self, model, rates, active, boundary, previous=None):
        # 同一份速率表可跨越多个普通边界，只在首次使用或速率变化时复制。
        self.rates = (
            previous.rates
            if previous is not None and previous.rates == rates
            else rates.copy()
        )
        self.active = active
        self.boundary = boundary
        self.thresholds = tuple(model.thresholds)
        self.overrides = {k: tuple(v) for k, v in model._rate_thresholds.items()}

    def snapshot(self, model, hours):
        if self.rates is None or not 1e-12 < hours < self.boundary:
            return None
        first = self.moods is None
        moods = (model.moods if first else self.moods).copy()
        if _apply_rates(
            moods, self.active, hours, self.thresholds, self.overrides, first=first
        ):
            return None
        return moods, self.rates


def _segment_at(path, hours):
    # 逐段扣减原始小时数。先合计或转为时间戳会改变最后一段的舍入。
    index = 0
    while index + 1 < len(path) and hours > 1e-12 and hours >= path[index].boundary:
        hours -= path[index].boundary
        index += 1
    return index, hours


class CalculatedMood:
    def __init__(self):
        self.schema = 1
        self.rules_hash = _rules_hash()
        self.at = None
        self.enabled = False
        self.moods = {}
        self.uncertain_recovery = frozenset()
        self.observed = {}
        self.barriers = {}
        self.positions = {}
        self.rooms = {}
        self.stages = {}
        self.single_targets = {}
        self.automatic_targets = {}
        self.versions = {}
        self.metadata_loaded = False
        self.events = {}
        self.pending_events = {}
        self.event_watermark = None
        self.revision = 0

    def __deepcopy__(self, memo):
        projected = type(self).__new__(type(self))
        memo[id(self)] = projected
        signature = getattr(self, "_rate_signature", None)
        if signature is not None:
            memo[id(signature)] = signature
        projected.__dict__.update(copy.deepcopy(self.__dict__, memo))
        return projected

    def _input_signature(self):
        inputs = (
            self.rooms,
            self.stages,
            self.single_targets,
            self.versions,
            self.automatic_targets,
        )
        # 真实阵容、期限推算和换班预演交替查询，保留最近几份独立快照。
        if not hasattr(_runtime, "input_signatures"):
            _runtime.input_signatures = []
        cached = _runtime.input_signatures
        for index, (previous, signature) in enumerate(cached):
            if inputs == previous:
                if index:
                    cached.insert(0, cached.pop(index))
                return signature
        signature = json.dumps(inputs, sort_keys=True)
        # 单回对象变化时仍可沿用相同的设施和练度副本。缓存中的副本只读。
        snapshot = []
        for index, field in enumerate(inputs):
            for previous, _ in cached:
                if field == previous[index]:
                    snapshot.append(previous[index])
                    break
            else:
                snapshot.append(copy.deepcopy(field))
        cached.insert(0, (tuple(snapshot), signature))
        del cached[8:]
        return signature

    def _signature(self, source):
        inputs = self._input_signature()
        thresholds = tuple(getattr(self, "thresholds", ()))
        overrides = getattr(self, "_rate_thresholds", None)
        cached = getattr(_runtime, "mood_bands", None)
        if (
            cached is not None
            and cached[0] == thresholds
            and cached[1] == overrides
            and cached[2] == source
            and cached[3] == inputs
        ):
            return inputs, cached[4]
        roster = {name for room in self.rooms.values() for name in room["roster"]}
        if roster and overrides is not None:
            # 空闲干员只有名单增减会改变速率表；心情分段只检查设施内的干员。
            bands = (
                frozenset(source),
                _rate_bands(_roster_values(source, roster), overrides),
            )
        else:
            bands = _rate_bands(
                source, overrides or {}, thresholds if overrides is None else ()
            )
        _runtime.mood_bands = (thresholds, overrides, source.copy(), inputs, bands)
        return inputs, bands

    def _known_moods(self):
        if not self.uncertain_recovery:
            return self.moods
        return {
            name: mood
            for name, mood in self.moods.items()
            if name not in self.uncertain_recovery
        }

    def _in_dorm(self, name):
        return any(
            key.startswith("dormitory_") and name in room["roster"]
            for key, room in self.rooms.items()
        )

    def _rates(self, moods=None):
        source = self._known_moods() if moods is None else moods
        # 刚恢复的模型没有缓存可查。等技能引擎给出速率阈值后再计算分段。
        signature = None
        if hasattr(self, "_rate_signature"):
            signature = self._signature(source)
            if signature == self._rate_signature:
                return self._cached_rates
        result = _roster_rates(
            {
                "moods": source,
                "rooms": self.rooms,
                "stages": self.stages,
                "singleTargets": self.single_targets,
                "automaticTargets": self.automatic_targets,
                "versions": self.versions,
            }
        )
        warnings = tuple(sorted(set(result.get("unquantified", []))))
        timing = getattr(_runtime, "timing", None)
        if timing is not None:
            reported = timing["reported_warnings"]
            new_warnings = [warning for warning in warnings if warning not in reported]
            reported.update(new_warnings)
        else:
            new_warnings = (
                warnings if warnings != getattr(self, "_warnings", ()) else ()
            )
        if new_warnings:
            from arknights_mower.utils.log import logger

            logger.warning("心情演算含未量化技能：" + "；".join(new_warnings))
        self._warnings = warnings
        inputs_changed = (
            signature is None
            or self.automatic_targets != result["automaticTargets"]
            or getattr(self, "thresholds", ()) != result["thresholds"]
            or getattr(self, "_rate_thresholds", None) != result.get("rateThresholds")
        )
        self.automatic_targets = result["automaticTargets"]
        self.thresholds = result["thresholds"]
        self._rate_thresholds = result.get("rateThresholds")
        self._rate_signature = self._signature(source) if inputs_changed else signature
        self._cached_rates = result["rates"]
        return result["rates"]

    @measure_mood_calculation(MOOD_ESTIMATE)
    def advance(self, now=None, *, _forecast=None):
        from arknights_mower.utils.csleep import MowerExit, check_cancelled

        check_cancelled()
        now = now or datetime.now()
        if self.at is None:
            self.at = now
            return
        if now <= self.at:
            return
        previous = self.__dict__.copy()
        try:
            remaining = (now - self.at).total_seconds() / 3600
            self._advance_hours(remaining, _forecast)
            self.at = now
        except MowerExit:
            # 取消不能留下已推进的心情与旧时间，重启仍从完整模型继续。
            self.__dict__.clear()
            self.__dict__.update(previous)
            raise

    def _advance_hours(self, remaining, forecast):
        from arknights_mower.utils.csleep import check_cancelled

        start = 0
        if forecast is not None:
            start, remaining = _segment_at(forecast, remaining)
        if start:
            self.moods = forecast[start].moods.copy()
            self.automatic_targets = forecast[start].targets
        else:
            self.moods = self.moods.copy()
        refresh = True
        for segment in range(start, 4096):
            check_cancelled()
            if remaining <= 1e-12 or not self.moods:
                return
            if refresh:
                rates = self._rates()
                unknown = None in rates.values()
                if unknown:
                    # 保留上次读数，一段未知恢复经过后只能用新读数继续推算。
                    self.uncertain_recovery |= {
                        name
                        for name, rate in rates.items()
                        if rate is None and self._in_dorm(name)
                    }
                active = _active_rates(self.moods, rates)
                overrides = getattr(self, "_rate_thresholds", None)
                if unknown or overrides is None or self._warnings:
                    forecast = None
            boundary = self._boundary_hours(active)
            if forecast is not None and forecast[segment].rates is None:
                previous = forecast[segment - 1] if segment else None
                forecast[segment].set_rates(self, rates, active, boundary, previous)
            step = min(remaining, boundary)
            refresh = _apply_rates(
                self.moods,
                active,
                step,
                self.thresholds,
                overrides if step < remaining and not unknown else None,
                first=segment == 0,
            )
            remaining -= step
            if forecast is not None and step == boundary:
                if segment + 1 >= 96:
                    forecast = None
                elif segment + 1 == len(forecast):
                    forecast.append(_ForecastSegment(self))
        raise RuntimeError("心情计算分段超过上限")

    def _projection_state(self):
        moods = self._known_moods()
        cached = getattr(_runtime, "projection_moods", None)
        if cached is None or cached[0] != moods:
            cached = _runtime.projection_moods = (
                moods.copy(),
                frozenset(moods.items()),
            )
        return (
            self.rules_hash,
            self.at,
            self._input_signature(),
            cached[1],
            self.uncertain_recovery,
            tuple(getattr(self, "thresholds", ())),
        )

    def _forecast(self, state):
        if not self.rooms or self.uncertain_recovery:
            return None
        if not hasattr(_runtime, "forecasts"):
            _runtime.forecasts = OrderedDict()
        cache = _runtime.forecasts
        if state not in cache:
            cache[state] = [_ForecastSegment()]
            if len(cache) > 4:
                cache.popitem(last=False)
        cache.move_to_end(state)
        return cache[state]

    def _boundary_hours(self, rates):
        boundary_hours = float("inf")
        for name, rate in rates.items():
            if not rate or name not in self.moods:
                continue
            mood = self.moods[name]
            # 阈值从小到大排列，沿变化方向只需检查下一个边界。
            index = (
                bisect_left(self.thresholds, mood) - 1
                if rate > 0
                else bisect_right(self.thresholds, mood)
            )
            while 0 <= index < len(self.thresholds):
                distance = (mood - self.thresholds[index]) / rate
                if distance > 1e-9:
                    boundary_hours = min(boundary_hours, distance)
                    break
                index += -1 if rate > 0 else 1
        return boundary_hours

    @staticmethod
    def _deadline_node(projected):
        rates = projected._rates()
        return projected, rates, projected._boundary_hours(rates)

    @classmethod
    def _next_deadline_node(cls, node, future):
        projected = copy.copy(node[0])
        projected.advance(future)
        return cls._deadline_node(projected)

    def _segment_value(self, name, hours, forecast):
        index, hours = _segment_at(forecast, hours)
        segment = forecast[index]
        if (
            not index
            and segment.rates is None
            and getattr(self, "_rate_thresholds", None) is not None
            and not self._warnings
            and None not in self._cached_rates.values()
            and self._signature(self.moods) == self._rate_signature
        ):
            rates = self._cached_rates
            active = _active_rates(self.moods, rates)
            segment.set_rates(self, rates, active, self._boundary_hours(active))
        if (
            segment.rates is None
            or name not in segment.rates
            or not 1e-12 < hours < segment.boundary
        ):
            return None
        moods = segment.moods if index else self.moods
        return _mood_after(moods[name], segment.rates[name], hours, segment.thresholds)

    @measure_mood_calculation(MOOD_ESTIMATE)
    def value(self, name, now=None):
        from arknights_mower.utils.csleep import check_cancelled

        check_cancelled()
        if name not in self.moods:
            return None
        state = None
        if now is not None and self.at is not None and now > self.at:
            state = self._projection_state()
            forecast = self._forecast(state)
            if forecast is not None:
                hours = (now - self.at).total_seconds() / 3600
                value = self._segment_value(name, hours, forecast)
                if value is not None:
                    return value
        return self.value_from_snapshot(name, *self._snapshot(now, state))

    def value_from_snapshot(self, name, moods, rates):
        if name in rates and (rates[name] is not None or self._in_dorm(name)):
            return moods.get(name)
        return None

    def snapshot(self, now=None):
        from arknights_mower.utils.csleep import check_cancelled

        check_cancelled()
        moods, rates = self._snapshot(now)
        return MappingProxyType(moods), MappingProxyType(rates)

    def _snapshot(self, now=None, state=None):
        if now is None and getattr(_runtime, "reading_model", None) is self:
            now = self.at
        if now is None:
            self.advance(max(datetime.now(), self.at or datetime.min))
            moods = self._known_moods()
            return moods, self._rates(moods)
        if now == self.at and hasattr(self, "_rate_signature"):
            moods = self._known_moods()
            if self._signature(moods) == self._rate_signature:
                return moods, self._cached_rates
        if not hasattr(_runtime, "future_values"):
            _runtime.future_values = OrderedDict()
        cached = _runtime.future_values
        state = state or self._projection_state()
        key = state, now
        if key not in cached:
            cached[key] = self._future_snapshot(now, state)
            if len(cached) > 32:
                cached.popitem(last=False)
        cached.move_to_end(key)
        return cached[key]

    def _future_snapshot(self, now, state):
        forecast = self._forecast(state)
        if forecast is not None and self.at is not None and now > self.at:
            index, hours = _segment_at(forecast, (now - self.at).total_seconds() / 3600)
            result = forecast[index].snapshot(self, hours)
            if result is not None:
                return result
        # advance 写入前复制心情，速率与单回目标整份替换。查询不修改阵容和操作记录。
        projected = copy.copy(self)
        projected.advance(now, _forecast=forecast)
        moods = projected._known_moods()
        return moods.copy(), projected._rates(moods).copy()

    @contextmanager
    def apply_room_readings(
        self,
        owner,
        observed_at,
        *,
        recovery_deadlines=None,
        confirmed_at=None,
    ):
        """用旧阵容结算到核实的确认时刻，再按新阵容推进至实读时刻。"""
        from arknights_mower.utils.csleep import cancellation_scope, check_cancelled

        at = max(min(confirmed_at or observed_at, observed_at), self.at or datetime.min)
        self.advance(at)
        # 首笔岗位写入后，先让名单、活动记录和心情样本一致，再响应停止。
        check_cancelled()
        with cancellation_scope(lambda: False):
            previous_positions = self.positions
            samples = []
            _runtime.reading_model = self
            _runtime.room_samples = samples
            # 批量写入完成后才有本帧的单回判定。小数估算只用于校准演算。
            recovery_moods = {}
            try:
                yield recovery_moods
            finally:
                del _runtime.reading_model, _runtime.room_samples
            sync_model(owner, at, advance_clock=False)
            for name, position in self.positions.items():
                if previous_positions.get(name, ("", -1)) != position:
                    self.barriers[name] = at
                    self.revision += 1
            if at < observed_at:
                self.advance(observed_at)
            if recovery_moods:
                samples = [
                    (name, recovery_moods.get(name, value), sampled_at)
                    for name, value, sampled_at in samples
                ]
            room_moods = (
                {name: value for name, value, _ in samples}
                if recovery_deadlines
                else None
            )
            for name, value, sampled_at in samples:
                self.observe(
                    name,
                    value,
                    sampled_at,
                    recovery_deadlines=recovery_deadlines,
                    room_moods=room_moods,
                )
        check_cancelled()

    def observe(
        self, name, value, observed_at=None, *, recovery_deadlines=None, room_moods=None
    ):
        observed_at = observed_at or datetime.now()
        if (
            not isinstance(value, (float, int))
            or not math.isfinite(value)
            or not 0 <= value <= 24
        ):
            return False
        if getattr(_runtime, "reading_model", None) is self:
            _runtime.room_samples.append((name, value, observed_at))
            return True
        barrier = max(
            (
                stamp
                for stamp in (self.observed.get(name), self.barriers.get(name))
                if stamp is not None
            ),
            default=None,
        )
        if barrier is not None and observed_at < barrier:
            return False
        if (
            self.at is not None
            and observed_at < self.at
            and self.positions.get(name, ("", -1))[0]
        ):
            return False
        self.advance(observed_at)
        room = self.positions.get(name, ("", -1))[0]
        if room.startswith("dorm") and room in self.rooms:
            value = self._observe_recovery_timer(
                self.rooms[room],
                name,
                value,
                observed_at,
                recovery_deadlines,
                room_moods,
            )
        self.moods[name] = float(value)
        if name in self.uncertain_recovery:
            self.uncertain_recovery -= {name}
        self.observed[name] = observed_at
        for key, pending in tuple(self.pending_events.items()):
            if name in pending["changes"] and pending["started_at"] <= observed_at:
                self.events[key] = observed_at
                del self.pending_events[key]
        self._trim_events()
        self.revision += 1
        return True

    def _observe_recovery_timer(self, room, name, value, at, deadlines, room_moods):
        from arknights_mower.utils.dorm_skills import has_dynamic_recovery

        timers = room.get("recoveryTimers", {})
        previous = timers.get(name)
        due = deadlines.get(name) if deadlines is not None else None
        if previous and deadlines is None:
            # 选人页细化心情时保留原床位的倒计时和当时的技能基准。
            if value < 24 and "baseline" in previous:
                # 跨段后原期限已失效。新心情只校准当前位置，保留采样速率和技能基准。
                rate = self._rates().get(name)
                if rate is not None and not math.isclose(-rate, previous["rate"]):
                    return value
            due = datetime.fromisoformat(previous["due"])
        if (
            not due
            or due <= at
            or value >= 24
            or (name == "菲亚梅塔" and due - at > timedelta(hours=12))
        ):
            timers.pop(name, None)
            if not timers:
                room.pop("recoveryTimers", None)
            return value

        hours = (due - at).total_seconds() / 3600
        if name == "菲亚梅塔":
            # 由固定的每小时两点和倒计时细化整数心情，保留干员的原始读数。
            value = 24 - 2 * hours
        timer = {
            "due": due.isoformat(),
            "rate": 2 if name == "菲亚梅塔" else (24 - value) / hours,
        }
        if previous and deadlines is None and "baseline" in previous:
            timer["baseline"] = previous["baseline"]
        elif name != "菲亚梅塔" and (
            room.get("singleRecipient") not in (None, name)
            or any(has_dynamic_recovery(n, self.stages.get(n)) for n in room["roster"])
        ):
            # 倒计时已包含采样时的加成。跨过阈值或有人回满时只补算差额。
            readings = room_moods or {name: value}
            timer["baseline"] = {
                n: readings.get(n, self.moods.get(n))
                for n in room["roster"]
                if n in readings or n in self.moods and n not in self.uncertain_recovery
            }
        timers[name] = timer
        room["recoveryTimers"] = timers
        return value

    def move(self, name, room, index, now=None):
        position = (room, index)
        if (
            getattr(_runtime, "reading_model", None) is self
            or self.positions.get(name) == position
        ):
            return
        now = max(now or datetime.now(), self.at or datetime.min)
        self.advance(now)
        self.positions[name] = position
        self.versions[name] = self.versions.get(name, 0) + 1
        for key, data in self.rooms.items():
            if key.startswith("dormitory_") and (key == room or name in data["roster"]):
                data.pop("singleRecipient", None)
                if name in ("菲亚梅塔", "冰酿"):
                    data.pop("pendingCharge", None)
                data.pop("recoveryTimers", None)
                for resident in data["roster"]:
                    self.single_targets.pop(resident, None)
            data["roster"] = [
                occupant for occupant in data["roster"] if occupant != name
            ]
        if room in self.rooms:
            roster = self.rooms[room]["roster"]
            roster.insert(max(0, index), name)
        self.barriers[name] = now
        self.revision += 1

    def _discard_recovery_timer(self, name):
        room = self.positions.get(name, ("", -1))[0]
        self.rooms.get(room, {}).get("recoveryTimers", {}).pop(name, None)

    def _trim_events(self):
        excess = len(self.events) - _EVENT_LIMIT
        if excess <= 0:
            return
        if excess == 1:
            cutoff = self.events.pop(min(self.events, key=self.events.get))
        else:
            # 一次读房可能确认多批加工，旧存档也可能已经超出上限。
            ordered = sorted(self.events, key=self.events.get)
            cutoff = self.events[ordered[excess - 1]]
            self.events = {key: self.events[key] for key in ordered[excess:]}
        if self.event_watermark is None or cutoff > self.event_watermark:
            self.event_watermark = cutoff

    def begin_event(self, event_id, changes, started_at=None):
        if event_id in self.events or event_id in self.pending_events:
            return False
        self.pending_events[event_id] = {
            "changes": dict(changes),
            "started_at": started_at or datetime.now(),
        }
        return True

    def event(self, event_id, changes, confirmed_at=None):
        now = confirmed_at or datetime.now()
        if (
            event_id in self.events
            or self.event_watermark is not None
            and now <= self.event_watermark
        ):
            return False
        self.advance(now)
        pending = self.pending_events.pop(event_id, None)
        effect_after = pending["started_at"] if pending is not None else now
        for name, delta in changes.items():
            if (
                name in self.moods
                and self.observed.get(name, datetime.min) < effect_after
            ):
                self.moods[name] = max(0, min(24, self.moods[name] + delta))
                self.barriers[name] = now
                self._discard_recovery_timer(name)
        self.events[event_id] = now
        self._trim_events()
        self.revision += 1
        return True

    def invalidate_prediction(self, name):
        """局部事件处理失败时等待读回实值，避免重放已生效的扣减。"""
        self.moods.pop(name, None)
        self._discard_recovery_timer(name)
        self.revision += 1

    def restore(self):
        current_hash = _rules_hash()
        if (
            getattr(self, "schema", None) != 1
            or getattr(self, "rules_hash", None) != current_hash
        ):
            return CalculatedMood()
        self._trim_events()
        for pending in self.pending_events.values():
            for name in pending["changes"]:
                self.moods.pop(name, None)
                self._discard_recovery_timer(name)
        return self

    def _deadline_model(self, name):
        # 与 _roster_rates 使用相同的阵容范围，尚无驻员时仍由技能引擎确定速率。
        roster = {member for room in self.rooms.values() for member in room["roster"]}
        if not roster:
            return self
        if name not in roster:
            return None
        model = copy.copy(self)
        model.moods = _roster_values(self.moods, roster)
        model.stages = _roster_values(self.stages, roster)
        model.versions = _roster_values(self.versions, roster)
        return model

    @measure_mood_calculation(MOOD_DEADLINE)
    def deadline(self, name, target, now=None, max_hours=240, *, exhaustion=False):
        from arknights_mower.utils.csleep import check_cancelled

        check_cancelled()
        now = now or datetime.now()
        if name not in self.moods:
            return None
        if not exhaustion and target == 24:
            room = self.positions.get(name, ("", -1))[0]
            timer = self.rooms.get(room, {}).get("recoveryTimers", {}).get(name)
            if timer and "baseline" not in timer:
                due = max(now, datetime.fromisoformat(timer["due"]))
                return due if due <= now + timedelta(hours=max_hours) else None
        model = self._deadline_model(name)
        if model is None:
            # 固定阵容下空闲干员的速率恒为零，未知心情不能确认达标。
            value = self.value(name, now)
            if value is None:
                return None
            reached = value <= target if exhaustion else value >= target
            return now if reached else None
        if not hasattr(_runtime, "deadline_trajectories"):
            _runtime.deadline_trajectories = OrderedDict()
        cached = _runtime.deadline_trajectories
        state = model._projection_state()
        key = state, now
        if key not in cached:
            projected = copy.deepcopy(model)
            projected.advance(now, _forecast=model._forecast(state))
            if name not in projected.moods:
                return None
            while cached and (
                len(cached) >= 16
                or sum(len(trajectory) for trajectory in cached.values()) >= 256
            ):
                cached.popitem(last=False)
            cached[key] = [self._deadline_node(projected)]
        cached.move_to_end(key)
        nodes = cached[key]
        projected, rates, _ = nodes[0]
        value = projected.moods.get(name)
        initial_rate = rates.get(name)
        if value is None:
            return None
        if initial_rate is None:
            if (
                not exhaustion
                and name in rates
                and 0 <= target <= value
                and projected._in_dorm(name)
            ):
                return now
            return None
        # 在岗时可能暂不消耗心情，后续技能变化仍可能使心情降至下限。
        recovering = not exhaustion and initial_rate <= 0
        if (
            recovering
            and value >= target
            or not recovering
            and (value <= target or abs(value - target) <= 1e-7)
        ):
            return now
        if not 0 <= target <= 24:
            return None
        end = now + timedelta(hours=max_hours)
        node = nodes[0]
        shared = True
        for index in range(4096):
            check_cancelled()
            projected, rates, boundary_hours = node
            rate = rates.get(name)
            if rate is None:
                return None
            target_hours = (
                (projected.moods[name] - target) / rate
                if rate and recovering != (rate > 0)
                else float("inf")
            )
            hours = min(target_hours, boundary_hours)
            if not math.isfinite(hours):
                return None
            if recovering and target_hours <= boundary_hours:
                # 恢复目标须落在可达的整数微秒，不能由最近舍入提前回满。
                step = timedelta(
                    microseconds=math.ceil(max(0, target_hours) * 3_600_000_000)
                )
            else:
                step = timedelta(hours=max(hours, 1e-8))
            future = projected.at + step
            if future > end:
                return None
            # 本段速率已知；到达查询目标后无需再演算目标之后的技能。
            # 后续查询若需要越过此边界，仍从共享轨迹继续求值。
            if target_hours <= boundary_hours:
                if recovering:
                    actual = model.value(name, future)
                    if actual is None:
                        return None
                    if actual < target:
                        # 共享边界轨迹可能累计微秒舍入；从同一实际增量继续求解。
                        corrected = copy.deepcopy(model)
                        corrected.advance(future, _forecast=model._forecast(state))
                        node = self._deadline_node(corrected)
                        shared = False
                        continue
                return future
            if shared and hours == boundary_hours:
                if index + 1 == len(nodes):
                    node = self._next_deadline_node(node, future)
                    while (
                        sum(len(trajectory) for trajectory in cached.values()) >= 256
                        and len(cached) > 1
                    ):
                        cached.popitem(last=False)
                    if len(nodes) < 256:
                        nodes.append(node)
                    else:
                        shared = False
                else:
                    node = nodes[index + 1]
            else:
                node = self._next_deadline_node(node, future)
                shared = False
            mood = node[0].moods[name]
            if not recovering and mood <= target + 1e-7:
                return future
        return None


def known_operator_stages(owner=None):
    """宿舍读房和心情推算共用本地练度，未同步的干员保留未知。"""
    from arknights_mower.utils.building_skills import load_skill_snapshot
    from arknights_mower.utils.dorm_skills import resource_generation
    from arknights_mower.utils.mastery_recommendation import get_cultivate_snapshot

    if owner is not None and getattr(owner, "_mood_frozen_inputs", False):
        return owner.mood_model.stages
    payload = get_cultivate_snapshot()
    if (
        not hasattr(_runtime, "growth_payload")
        or _runtime.growth_payload is not payload
        or _runtime.growth_generation != resource_generation
    ):
        cached = load_skill_snapshot(payload or {})
        _runtime.growth_payload = payload
        _runtime.growth_generation = resource_generation
        _runtime.growth_stages = {
            entry["name"]: (entry["phase"], entry["level"])
            for entry in cached["operators"]
            if entry["owned"]
            and type(entry["phase"]) is int
            and type(entry["level"]) is int
        }
    return _runtime.growth_stages


def _dispatch_inputs(owner):
    from arknights_mower.utils import config
    from arknights_mower.utils.dorm_skills import resource_generation

    model = owner.mood_model
    conf = getattr(owner, "runtime_conf", None) or config.conf
    return (
        model.revision,
        resource_generation,
        getattr(owner, "_fia_charge_room", None),
        owner.products.copy(),
        tuple(
            (room, len(slots), slots[0].facility if slots else None)
            for room, slots in owner.plan.items()
        ),
        tuple(
            (room, state.get("facility"), state.get("product"))
            for room, state in owner.facility_states.items()
        ),
        tuple(
            (
                op.name,
                op.current_room,
                op.current_index,
                getattr(op, "dorm_position_version", 0),
                getattr(op, "dorm_recipient_roster", ()),
                getattr(op, "_mood_model", None) is model,
                getattr(op, "_mood_conf", None) is conf,
            )
            for op in owner.operators.values()
        ),
    )


class _SyncInputs:
    """记录上次同步的来源和结果，检测预演对任一侧的原地修改。"""

    def __init__(self, owner):
        model = owner.mood_model
        inputs = _facility_inputs(owner)
        cached = getattr(_runtime, "last_facility_levels", None)
        self.facilities = (
            cached[0]
            if cached is not None and cached[0] == inputs
            else copy.deepcopy(inputs)
        )
        self.assignment = _dispatch_inputs(owner)
        self.room_table = model.rooms
        self.rooms = copy.deepcopy(model.rooms)
        self.versions = model.versions.copy()
        # 实读分配参与同步。自动转移是推演结果，随心情变化，无需重建设施。
        self.single_targets = model.single_targets.copy()
        self.positions = model.positions.copy()

    def matches(self, owner):
        model = owner.mood_model
        return (
            model.enabled
            and model.metadata_loaded
            and self.room_table is model.rooms
            and self.facilities == _facility_inputs(owner)
            and self.assignment == _dispatch_inputs(owner)
            and model.stages == known_operator_stages(owner)
            and self.positions == model.positions
            and self.rooms == model.rooms
            and self.versions == model.versions
            and self.single_targets == model.single_targets
        )


def sync_dispatch_model(owner, *, already_synced=False):
    """重复返回首页时复用上次同步，实际查询仍按所需时刻推进心情。"""
    from arknights_mower.utils.csleep import check_cancelled

    check_cancelled()
    if not already_synced:
        previous = getattr(_runtime, "dispatch", None)
        if previous is not None and previous.matches(owner):
            return
        sync_model(owner)
    _runtime.dispatch = _runtime.read_sync = _SyncInputs(owner)


@measure_mood_calculation(_MOOD_INPUTS)
def sync_model(owner, now=None, *, advance_clock=True):
    from arknights_mower.utils.csleep import check_cancelled

    check_cancelled()
    from arknights_mower.utils import config

    model = owner.mood_model
    if getattr(_runtime, "reading_model", None) is model:
        return model
    # 只读查询共用输入。首页派发与主动推进时钟仍各自执行同步。
    if not advance_clock:
        previous = getattr(_runtime, "read_sync", None)
        if previous is not None and previous.matches(owner):
            return model
    now = now or getattr(owner, "_projection_now", None) or datetime.now()
    stages = dict(known_operator_stages(owner))
    levels = _facility_levels(owner)
    observed_rooms = (
        set(owner.plan)
        | set(owner.facility_states)
        | {op.current_room for op in owner.operators.values() if op.current_room}
    )
    rosters = {room: [] for room in observed_rooms}
    for op in sorted(owner.operators.values(), key=lambda op: op.current_index):
        if op.current_room in rosters:
            rosters[op.current_room].append(op.name)
    rooms = {
        room: {
            "roster": rosters[room],
            "facility": owner.facility_states.get(room, {}).get("facility")
            or (slots[0].facility if slots else None),
            "product": owner.facility_states.get(room, {}).get("product")
            or owner.products.get(room),
            "level": levels.get(room, 0),
        }
        for room in observed_rooms
        for slots in [owner.plan.get(room, [])]
    }
    positions = {
        op.name: (op.current_room, op.current_index) for op in owner.operators.values()
    }
    versions = {
        op.name: getattr(op, "dorm_position_version", 0)
        for op in owner.operators.values()
    }
    from arknights_mower.utils.dorm_recovery import recovery_managers, recovery_roster

    for room, previous in model.rooms.items():
        timers = previous.get("recoveryTimers")
        if (
            timers
            and room in rooms
            and previous["roster"] == rosters[room]
            and all(model.versions.get(n) == versions[n] for n in rosters[room])
        ):
            rooms[room]["recoveryTimers"] = timers
    charge_room = getattr(owner, "_fia_charge_room", None)
    if charge_room and {"冰酿", "菲亚梅塔"}.issubset(rosters.get(charge_room, ())):
        rooms[charge_room]["pendingCharge"] = True
    single_targets = {}
    for op in owner.operators.values():
        room = op.current_room
        reading = getattr(op, "dorm_recipient_roster", ())
        if not reading or room not in owner.plan or not room.startswith("dorm"):
            continue
        names = owner.get_current_room(room, True)
        if reading != recovery_roster(owner, names, stages):
            continue
        managers = recovery_managers(
            owner, room, names, update_cache=False, stages=stages
        )
        if managers:
            rooms[room]["singleRecipient"] = op.name
            if len(managers) == 1:
                single_targets[managers[0][0]] = op.name
    changed = (
        model.stages != stages
        or model.rooms != rooms
        or model.versions != versions
        or model.single_targets != single_targets
    )
    if advance_clock or changed:
        model.advance(now)
    model.enabled = True
    model.metadata_loaded = True
    model.stages = stages
    # 预演查询若没有改动输入，保留首页派发所用的房间表。
    if changed or model.positions != positions:
        model.rooms = rooms
    model.positions = positions
    model.versions = versions
    model.single_targets = single_targets
    for op in owner.operators.values():
        op._mood_model = model
        op._mood_conf = getattr(owner, "runtime_conf", None) or config.conf
    if not advance_clock:
        _runtime.read_sync = _SyncInputs(owner)
    return model
