import time
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta

from arknights_mower.utils.operation_timing import timed_step


class MowerExit(Exception):
    pass


_cancelled: ContextVar[Callable[[], bool] | None] = ContextVar(
    "sleep_cancelled", default=None
)


@contextmanager
def cancellation_scope(cancelled: Callable[[], bool]):
    token = _cancelled.set(cancelled)
    try:
        yield
    finally:
        _cancelled.reset(token)


def check_cancelled():
    cancelled = _cancelled.get()
    if not cancelled:
        # 仅默认停止信号依赖配置，避免计算设备超时时触发配置迁移。
        from arknights_mower.utils import config

        cancelled = config.stop_mower.is_set
    if cancelled():
        raise MowerExit


@timed_step("sleep")
def csleep(interval: float = 1):
    """check and sleep"""
    stop_time = datetime.now() + timedelta(seconds=interval)
    while True:
        check_cancelled()
        remaining = stop_time - datetime.now()
        if remaining > timedelta(seconds=1):
            time.sleep(1)
        elif remaining > timedelta():
            time.sleep(remaining.total_seconds())
        else:
            return
