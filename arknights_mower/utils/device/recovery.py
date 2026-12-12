from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, TypeVar

from arknights_mower.utils import config
from arknights_mower.utils.csleep import MowerExit, csleep
from arknights_mower.utils.device.io_budget import io_timeout
from arknights_mower.utils.log import logger

if TYPE_CHECKING:
    from arknights_mower.utils.device.session import ReadinessResult

T = TypeVar("T")


class DeviceRecoveryError(ConnectionError):
    """当前设备恢复预算耗尽；任务保留意图并在冷却后建立新的有限预算。"""


class SessionFailure(DeviceRecoveryError):
    def __init__(self, observation: "ReadinessResult", message: str):
        super().__init__(message)
        self.observation = observation


class RecoveryDeadlineExpired(SessionFailure):
    """本轮设备恢复时间已用尽。"""


class InstanceStartupDeadlineExpired(TimeoutError):
    """本次启动与检测时间已用尽。"""


class DeviceStartupCleanupError(DeviceRecoveryError):
    """Carry the unfinished device through a failed constructor."""

    def __init__(self, device, error):
        super().__init__(str(error))
        self.device = device


class InstanceUnresponsiveError(DeviceRecoveryError):
    """同一次故障保留原实例及已发出的重启动作。"""

    def __init__(self, message):
        super().__init__(message)
        self.restart_binding = None
        self.stop_requested = False
        self.start_requested = False


class UIUnresponsiveError(InstanceUnresponsiveError):
    def __init__(self, message="设备界面未响应输入投递"):
        super().__init__(message)


class CaptureUnresponsiveError(InstanceUnresponsiveError):
    """运行中的原实例连续两轮无法返回标准 ADB 截图。"""

    def __init__(self, observation: "ReadinessResult"):
        super().__init__("运行中的设备连续两轮未返回标准 ADB 截图")
        self.observation = observation
        self.droidcast_error = None


_input_reconciliation = ContextVar("input_reconciliation", default="task")


def input_reconciliation():
    return _input_reconciliation.get()


@contextmanager
def input_reconciliation_scope(mode):
    token = _input_reconciliation.set(mode)
    try:
        yield
    finally:
        _input_reconciliation.reset(token)


def wait_for_recovery(recover_once, *, retry_errors, cooldown=30.0):
    """Retain run intent while each recovery cycle has its own finite budget."""
    while not config.stop_mower.is_set():
        io_timeout(0)
        try:
            result = recover_once()
            if config.stop_mower.is_set():
                raise MowerExit
            io_timeout(0)
            return result
        except retry_errors as exc:
            delay = io_timeout(max(1.0, cooldown))
            logger.warning("设备恢复暂停，%.0f 秒后重新检查所选目标：%s", delay, exc)
            csleep(delay)
    raise MowerExit


DEFAULT_RECOVERY_RETRIES: int = 3


def recover_connection(
    connect_once: Callable[..., T],
    *,
    retries: int = DEFAULT_RECOVERY_RETRIES,
    restarts: int = 0,
    first_attempts: int | None = None,
    wait_for_device: bool = True,
) -> T:
    """Compatibility helper for bounded local connections only.

    Full simulator recovery belongs to the application session. ``restarts``
    remains accepted for old callers but never grants a new restart budget.
    """
    if (
        retries < 1
        or restarts < 0
        or (first_attempts is not None and first_attempts < 1)
    ):
        raise ValueError("连接尝试次数必须为正数，重启次数不能为负数")
    last_exc = None
    attempts = first_attempts or retries
    for attempt in range(1, attempts + 1):
        if config.stop_mower.is_set():
            raise MowerExit
        # The attempt counter is a diagnostic: a bounded retry that succeeds is
        # normal operation, and the failure warning below already names it.
        logger.debug(f"正在尝试重连设备 ({attempt}/{attempts})...")
        try:
            return connect_once(wait_for_device=wait_for_device)
        except (MowerExit, DeviceRecoveryError):
            raise
        except Exception as e:
            last_exc = e
            logger.warning(f"设备重连 ({attempt}/{attempts}) 失败：{e}")
        if config.stop_mower.is_set():
            raise MowerExit
        if attempt < attempts:
            csleep(1)
    raise DeviceRecoveryError(f"设备局部连接预算耗尽（{attempts} 次）") from last_exc
