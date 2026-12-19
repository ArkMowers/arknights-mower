"""独立保存计算心情，复用收益演算中的技能规则。"""

import copy
import hashlib
import json
import math
import threading
from bisect import bisect_left
from collections import OrderedDict
from contextlib import contextmanager
from datetime import datetime, timedelta
from functools import wraps
from pathlib import Path
from time import perf_counter
from types import MappingProxyType
from uuid import uuid4

_runtime = threading.local()
_DATA = Path(__file__).parents[1] / "data" / "mood"
_MOOD_INPUTS = "更新设施和基建技能资料"
MOOD_ESTIMATE = "推算心情和变化速度"
MOOD_DEADLINE = "推算达到目标心情的时间"


def _rules_hash():
    return json.loads((_DATA / "source.json").read_text("utf-8"))["rules_sha256"]


def _log_mood_timing(timing, phase, status):
    from arknights_mower.utils.log import logger

    message = f"{timing['label']}：{status}"
    parent = timing["parent"]
    logger.info(
        message,
        extra={
            "log_parent": parent,
            "log_event": {
                **parent,
                "label": timing["label"],
                "phase": phase,
                "anchor": phase == "started",
                "summary": message,
            },
        },
    )


def _finish_mood_timing(timing, *, failed=False):
    elapsed = timing["elapsed"]
    if not elapsed or timing["measuring"]:
        return
    from arknights_mower.utils.log import logger

    if len(elapsed) > 1:
        logger.info(
            "分项耗时：%s",
            "、".join(
                f"{work} {duration:.3f} 秒" for work, duration in elapsed.items()
            ),
            extra={"log_parent": timing["parent"]},
        )
    result = "中断" if failed else "完成"
    _log_mood_timing(
        timing,
        "failed" if failed else "completed",
        f"心情推算{result}，耗时 {sum(elapsed.values()):.3f} 秒",
    )
    elapsed.clear()
    timing["reported_warnings"].clear()
    timing["parent"] = None
    timing["last_work"] = None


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
                "reported_warnings": set(),
                "last_work": None,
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
                    if work != timing["last_work"]:
                        timing["last_work"] = work
                        logger.info(
                            "%s%s",
                            work,
                            "（推算从已有心情读数开始）" if first else "",
                        )
                    elapsed.setdefault(work, 0.0)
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
        _runtime.context = context
        _runtime.calculate = context.get("mowerMoodRates")
        _runtime.rate_results = OrderedDict()
        _runtime.facility_levels = context.get("mowerFacilityLevels")
        _runtime.facility_level_results = OrderedDict()
    return _runtime


def shared_rates(payload):
    _shared_runtime()
    request = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    key = request.encode("utf-8", errors="surrogatepass")
    cached = _runtime.rate_results
    if key in cached:
        cached.move_to_end(key)
        return json.loads(cached[key])
    _runtime.context.set_time_limit(2)
    result = _runtime.calculate(request)
    cached[key] = result
    if len(cached) > 256:
        cached.popitem(last=False)
    return json.loads(result)


def _facility_levels(owner):
    primary = owner.global_plan.get(owner.global_plan.get("default"))
    if primary is None:
        primary = {
            room: {
                "name": slots[0].facility if slots else "",
                "plans": [{"agent": slot.agent} for slot in slots],
            }
            for room, slots in owner.global_plan["default_plan"].plan.items()
        }
    payload = json.dumps(
        {
            "default": "plan1",
            "plan1": primary,
            "facility_levels": owner.facility_levels,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    runtime = _shared_runtime()
    cached = runtime.facility_level_results
    if payload not in cached:
        runtime.context.set_time_limit(2)
        cached[payload] = runtime.facility_levels(payload)
        if len(cached) > 32:
            cached.popitem(last=False)
    cached.move_to_end(payload)
    return json.loads(cached[payload])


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
        cached = getattr(_runtime, "input_signature", None)
        if cached is not None and inputs == cached[0]:
            return cached[1]
        signature = json.dumps(inputs, sort_keys=True)
        _runtime.input_signature = (copy.deepcopy(inputs), signature)
        return signature

    def _signature(self, source):
        inputs = self._input_signature()
        thresholds = tuple(getattr(self, "thresholds", ()))
        cached = getattr(_runtime, "mood_bands", None)
        if cached is not None and cached[0] == thresholds and cached[1] == source:
            return inputs, cached[2]
        upper = tuple(threshold + 1e-8 for threshold in thresholds)
        bands = []
        for name, value in sorted(source.items()):
            index = bisect_left(thresholds, value)
            near = -1
            if index < len(thresholds) and abs(value - thresholds[index]) <= 1e-8:
                near = index
            elif index and abs(value - thresholds[index - 1]) <= 1e-8:
                near = index - 1
            bands.append((name, bisect_left(upper, value), near))
        bands = tuple(bands)
        _runtime.mood_bands = (thresholds, source.copy(), bands)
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
        signature = self._signature(source)
        if signature == getattr(self, "_rate_signature", None):
            return self._cached_rates
        result = shared_rates(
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
            self.automatic_targets != result["automaticTargets"]
            or getattr(self, "thresholds", ()) != result["thresholds"]
        )
        self.automatic_targets = result["automaticTargets"]
        self.thresholds = result["thresholds"]
        self._rate_signature = self._signature(source) if inputs_changed else signature
        self._cached_rates = result["rates"]
        return result["rates"]

    @measure_mood_calculation(MOOD_ESTIMATE)
    def advance(self, now=None):
        from arknights_mower.utils.csleep import MowerExit, check_cancelled

        check_cancelled()
        now = now or datetime.now()
        if self.at is None:
            self.at = now
            return
        if now <= self.at:
            return
        previous = self.__dict__.copy()
        self.moods = self.moods.copy()
        try:
            remaining = (now - self.at).total_seconds() / 3600
            # 技能只在心情跨过这些边界时改变；每段重新调用同一个演算引擎。
            for _ in range(4096):
                check_cancelled()
                if remaining <= 1e-12 or not self.moods:
                    break
                rates = self._rates()
                if None in rates.values():
                    # 保留上次读数，一段未知恢复经过后只能用新读数继续推算。
                    self.uncertain_recovery |= {
                        name
                        for name, rate in rates.items()
                        if rate is None and self._in_dorm(name)
                    }
                step = remaining
                for name, value in self.moods.items():
                    rate = rates.get(name) or 0
                    if rate == 0:
                        continue
                    for boundary in self.thresholds:
                        distance = (value - boundary) / rate
                        if distance > 1e-9:
                            step = min(step, distance)
                for name, value in self.moods.items():
                    rate = rates.get(name) or 0
                    updated = max(0, min(24, value - rate * step))
                    index = bisect_left(self.thresholds, updated)
                    if index and abs(updated - self.thresholds[index - 1]) <= 1e-9:
                        updated = self.thresholds[index - 1]
                    elif (
                        index < len(self.thresholds)
                        and abs(updated - self.thresholds[index]) <= 1e-9
                    ):
                        updated = self.thresholds[index]
                    self.moods[name] = updated
                remaining -= step
            else:
                raise RuntimeError("心情计算分段超过上限")
            self.at = now
        except MowerExit:
            # 取消不能留下已推进的心情与旧时间，重启仍从完整模型继续。
            self.__dict__.clear()
            self.__dict__.update(previous)
            raise

    def _projection_key(self, now):
        return (
            self.rules_hash,
            self.at,
            now,
            self._input_signature(),
            tuple(sorted(self._known_moods().items())),
            tuple(getattr(self, "thresholds", ())),
        )

    @staticmethod
    def _deadline_node(projected):
        rates = projected._rates()
        boundary_hours = float("inf")
        for member, mood in projected.moods.items():
            rate = rates.get(member) or 0
            if rate:
                for boundary in projected.thresholds:
                    distance = (mood - boundary) / rate
                    if distance > 1e-9:
                        boundary_hours = min(boundary_hours, distance)
        return projected, rates, boundary_hours

    @classmethod
    def _next_deadline_node(cls, node, future):
        projected = copy.copy(node[0])
        projected.moods = node[0].moods.copy()
        projected.advance(future)
        return cls._deadline_node(projected)

    @measure_mood_calculation(MOOD_ESTIMATE)
    def value(self, name, now=None):
        from arknights_mower.utils.csleep import check_cancelled

        check_cancelled()
        if name not in self.moods:
            return None
        return self.value_from_snapshot(name, *self._snapshot(now))

    def value_from_snapshot(self, name, moods, rates):
        if name in rates and (rates[name] is not None or self._in_dorm(name)):
            return moods.get(name)
        return None

    def snapshot(self, now=None):
        moods, rates = self._snapshot(now)
        return MappingProxyType(moods), MappingProxyType(rates)

    def _snapshot(self, now=None):
        if now is None and getattr(_runtime, "reading_model", None) is self:
            now = self.at
        if now is None:
            self.advance(max(datetime.now(), self.at or datetime.min))
            moods = self._known_moods()
            return moods, self._rates(moods)
        if now == self.at:
            moods = self._known_moods()
            if self._signature(moods) == getattr(self, "_rate_signature", None):
                return moods, self._cached_rates
        if not hasattr(_runtime, "future_values"):
            _runtime.future_values = OrderedDict()
        cached = _runtime.future_values
        key = self._projection_key(now)
        if key not in cached:
            projected = copy.deepcopy(self)
            projected.advance(now)
            moods = projected._known_moods()
            cached[key] = (moods, projected._rates(moods))
            if len(cached) > 32:
                cached.popitem(last=False)
        cached.move_to_end(key)
        return cached[key]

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
        if len(self.events) > 2048:
            oldest = min(self.events, key=self.events.get)
            self.event_watermark = self.events.pop(oldest)
        self.revision += 1
        return True

    def restore(self):
        current_hash = _rules_hash()
        if (
            getattr(self, "schema", None) != 1
            or getattr(self, "rules_hash", None) != current_hash
        ):
            return CalculatedMood()
        for pending in self.pending_events.values():
            for name in pending["changes"]:
                self.moods.pop(name, None)
                self._discard_recovery_timer(name)
        return self

    def _deadline_model(self, name):
        # 预测期间阵容固定。空闲干员不参与设施技能，查询其本人时保留完整模型。
        roster = {member for room in self.rooms.values() for member in room["roster"]}
        if name not in roster:
            return self
        model = copy.copy(self)
        model.moods = {
            member: self.moods[member] for member in roster if member in self.moods
        }
        model.stages = {
            member: self.stages[member] for member in roster if member in self.stages
        }
        model.versions = {
            member: self.versions[member]
            for member in roster
            if member in self.versions
        }
        return model

    @measure_mood_calculation(MOOD_DEADLINE)
    def deadline(self, name, target, now=None, max_hours=240):
        from arknights_mower.utils.csleep import check_cancelled

        check_cancelled()
        now = now or datetime.now()
        if name not in self.moods:
            return None
        if target == 24:
            room = self.positions.get(name, ("", -1))[0]
            timer = self.rooms.get(room, {}).get("recoveryTimers", {}).get(name)
            if timer and "baseline" not in timer:
                due = max(now, datetime.fromisoformat(timer["due"]))
                return due if due <= now + timedelta(hours=max_hours) else None
        if not hasattr(_runtime, "deadline_trajectories"):
            _runtime.deadline_trajectories = OrderedDict()
        cached = _runtime.deadline_trajectories
        model = self._deadline_model(name)
        key = model._projection_key(now)
        if key not in cached:
            projected = copy.deepcopy(model)
            projected.advance(now)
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
            if name in rates and 0 <= target <= value and projected._in_dorm(name):
                return now
            return None
        recovering = initial_rate <= 0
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
                        corrected.advance(future)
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


@measure_mood_calculation(_MOOD_INPUTS)
def sync_model(owner, now=None, *, advance_clock=True):
    from arknights_mower.utils.csleep import check_cancelled

    check_cancelled()
    from arknights_mower.utils import config

    model = owner.mood_model
    if getattr(_runtime, "reading_model", None) is model:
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
    if advance_clock or any(
        (
            model.stages != stages,
            model.rooms != rooms,
            model.versions != versions,
            model.single_targets != single_targets,
        )
    ):
        model.advance(now)
    model.enabled = True
    model.metadata_loaded = True
    model.stages = stages
    model.rooms = rooms
    model.positions = positions
    model.versions = versions
    model.single_targets = single_targets
    for op in owner.operators.values():
        op._mood_model = model
        op._mood_conf = getattr(owner, "runtime_conf", None) or config.conf
    return model
