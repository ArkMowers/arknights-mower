"""按房间统计同步操作的墙钟耗时，不保存截图或逐帧数据。"""

from __future__ import annotations

import json
from collections import defaultdict, deque
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps
from inspect import signature
from time import perf_counter
from typing import ParamSpec, TypedDict, TypeVar

P = ParamSpec("P")
R = TypeVar("R")


@dataclass
class TimingFrame:
    name: str
    started: float
    child_seconds: float = 0.0


class StepTiming(TypedDict):
    count: int
    total_s: float
    own_s: float


class TimingReport(TypedDict):
    room: str
    outcome: str
    total_s: float
    other_s: float
    retries: int
    single_recovery: bool
    task_type: str | None
    steps: dict[str, StepTiming]


_current: ContextVar[OperationTiming | None] = ContextVar(
    "operation_timing", default=None
)

# 只保留本进程最近几次的房间操作，包含进房、选人、确认和读时间。
_dorm_durations: dict[tuple[str, bool], deque[float]] = defaultdict(
    lambda: deque(maxlen=8)
)


_work_durations: dict[str, deque[float]] = defaultdict(lambda: deque(maxlen=8))


def estimate_work_minutes(room: str, *, overview: bool = False) -> float:
    samples = _work_durations.get(room, ())
    # 总览只缩短起算时间，慢操作和进房复核仍按实际耗时留足余量。
    return max(30 if overview else 45, max(samples, default=0) * 1.2 + 15) / 60


def estimate_dorm_minutes(
    room: str,
    default_minutes: float = 0,
    *,
    single_recovery: bool = False,
    overview: bool = False,
) -> float:
    samples = _dorm_durations.get((room, single_recovery), ())
    if single_recovery:
        minimum = 50 if overview else 75
    else:
        minimum = 35 if overview else 60
    return (
        max(
            minimum,
            default_minutes * 60,
            max(samples, default=0) * 1.2 + 15,
        )
        / 60
    )


class OperationTiming:
    def __init__(self) -> None:
        self.started = perf_counter()
        self.stack: list[TimingFrame] = []
        self.steps: dict[str, StepTiming] = {}
        self.retries = 0
        self.single_recovery = False

    def enter(self, name: str) -> TimingFrame:
        frame = TimingFrame(name, perf_counter())
        self.stack.append(frame)
        return frame

    def leave(self, frame: TimingFrame) -> None:
        elapsed = perf_counter() - frame.started
        self.stack.pop()
        if self.stack:
            self.stack[-1].child_seconds += elapsed
        step = self.steps.setdefault(frame.name, {"count": 0, "total_s": 0, "own_s": 0})
        step["count"] += 1
        step["total_s"] += elapsed
        step["own_s"] += max(0, elapsed - frame.child_seconds)

    def report(self, room: str, outcome: str) -> TimingReport:
        total = perf_counter() - self.started
        own = sum(step["own_s"] for step in self.steps.values())
        return {
            "room": room,
            "outcome": outcome,
            "total_s": round(total, 3),
            "other_s": round(max(0, total - own), 3),
            "retries": self.retries,
            "single_recovery": self.single_recovery,
            "task_type": None,
            "steps": {
                key: {
                    "count": value["count"],
                    "total_s": round(value["total_s"], 3),
                    "own_s": round(value["own_s"], 3),
                }
                for key, value in self.steps.items()
            },
        }


def timed_step(name: str) -> Callable[[Callable[P, R]], Callable[P, R]]:
    def decorate(function: Callable[P, R]) -> Callable[P, R]:
        @wraps(function)
        def wrapped(*args: P.args, **kwargs: P.kwargs) -> R:
            timing = _current.get()
            if timing is None:
                return function(*args, **kwargs)
            frame = timing.enter(name)
            try:
                return function(*args, **kwargs)
            finally:
                timing.leave(frame)

        return wrapped

    return decorate


def record_selection_retry() -> None:
    timing = _current.get()
    if timing is not None:
        timing.retries += 1


def record_dorm_recovery() -> None:
    """完整单回排序与普通安排分别采样，恢复阶段不重复记录排序。"""
    timing = _current.get()
    if timing is not None:
        timing.single_recovery = True


def timed_room(function: Callable[P, R]) -> Callable[P, R]:
    parameters = signature(function)

    @wraps(function)
    def wrapped(*args: P.args, **kwargs: P.kwargs) -> R:
        if _current.get() is not None:
            return function(*args, **kwargs)
        bound = parameters.bind(*args, **kwargs).arguments
        room = bound.get("room", "")
        task = getattr(bound.get("self"), "task", None)
        task_type = getattr(getattr(task, "type", None), "name", None)
        timing = OperationTiming()
        token = _current.set(timing)
        outcome = "returned"
        result = None
        try:
            result = function(*args, **kwargs)
            return result
        except BaseException as error:
            outcome = type(error).__name__
            raise
        finally:
            _current.reset(token)
            from arknights_mower.utils.log import logger

            # 保留后台诊断数据，不推送到 INFO 级别的前端运行日志。
            report = timing.report(room, outcome)
            report["task_type"] = task_type
            completed = outcome == "returned" and result is not False
            if task is not None:
                completed = completed and result is not None
            ordinary = task_type not in {
                "RUN_ORDER",
                "FIAMMETTA",
                "WORKSHOP",
                "SKILL_UPGRADE",
                "SWAP_SUPPORT",
            }
            if completed and ordinary:
                if room.startswith("dormitory_"):
                    _dorm_durations[(room, timing.single_recovery)].append(
                        report["total_s"]
                    )
                elif room:
                    _work_durations[room].append(report["total_s"])
            logger.debug("换班耗时统计 " + json.dumps(report, ensure_ascii=False))

    return wrapped
