"""Capture incidents use one owned rebuild and verified same-target ADB degradation."""

import subprocess
import time

import numpy as np

from arknights_mower.utils.config.device_profile import capture_compatibility_error
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.device.adb_client.server import (
    SharedADBBudgetExpired,
    SharedADBError,
    SharedADBHandshakeTimeout,
)
from arknights_mower.utils.device.droidcast import DroidCastError
from arknights_mower.utils.device.endpoint_identity import (
    InstanceBindingError,
    ManagerQueryTimeout,
)
from arknights_mower.utils.device.io_budget import (
    CaptureBudgetExpired,
    DeviceIOBudgetExhausted,
    check_capture_budget,
    io_timeout,
)
from arknights_mower.utils.device.recovery import (
    DeviceRecoveryError,
    InstanceStartupDeadlineExpired,
    RecoveryDeadlineExpired,
)
from arknights_mower.utils.log import logger

BACKEND_LABELS = {
    "adb_gzip": "ADB gzip",
    "droidcast": "DroidCast",
    "mumu_ipc": "MuMu IPC",
    "ld_native": "LD 截图增强",
    "custom": "自定义命令",
}

# The minimum degradation rung always ends on the same plain ADB screencap.
STANDARD_ADB_BACKEND = "adb_gzip"
# Only a capture failure of a helper backend can be answered by the plain ADB
# path; the plain path itself has no lower rung.
DEGRADABLE_BACKEND = "droidcast"
BLOCKING_BACKEND_CODES = frozenset(
    {
        "droidcast_closed",
        "droidcast_cleanup_failed",
        "droidcast_ownership_conflict",
    }
)
SIZE_GUIDANCE = (
    "请在设备或模拟器设置中把有效逻辑尺寸改为横屏 1920×1080，"
    "重启目标设备后重试；只读检查不会修改设备尺寸。"
)
RETRY_GUIDANCE = "请检查所选后端后重试，或手动选择其他兼容截图后端。"
TIMEOUT_GUIDANCE = (
    "设备命令未在限时内返回，请确认目标实例与管理器响应正常后重试；"
    "也可改选其他兼容截图后端绕过该命令。"
)


def screenshot_alternatives(profile, host):
    return [
        {"backend": backend, "label": label}
        for backend, label in BACKEND_LABELS.items()
        if backend != profile.screenshot_backend
        and not capture_compatibility_error(profile.preset_id, backend, host)
    ]


class FrameSizeMismatch(ValueError):
    code = "frame_size_mismatch"

    def __init__(self, message, *, dimensions=None):
        super().__init__(message)
        self.dimensions = dimensions


def validate_frame(frame):
    if (
        not isinstance(frame, np.ndarray)
        or frame.dtype != np.uint8
        or frame.ndim != 3
        or frame.shape[2] != 3
        or frame.size == 0
    ):
        raise ValueError("截图后端未返回有效的 uint8 RGB 实际帧")
    if frame.shape != (1080, 1920, 3):
        raise FrameSizeMismatch(
            f"截图实际帧尺寸为 {frame.shape[1]}×{frame.shape[0]}，必须为横屏 1920×1080",
            dimensions=(frame.shape[1], frame.shape[0]),
        )
    # A successful, correctly sized black frame is legitimate. Pixel color alone
    # says nothing about capture health or whether the game is loading.
    return frame


def runtime_capture_error(backend: str | None, cause: Exception) -> Exception:
    """DroidCast 返回的尺寸不能单独证明设备显示设置有误。"""
    if (
        backend == DEGRADABLE_BACKEND
        and getattr(cause, "code", None) == "frame_size_mismatch"
    ):
        return DroidCastError(
            "frame_failed", str(cause).removesuffix(f"。{SIZE_GUIDANCE}")
        )
    return cause


class ScreenshotFailure(DeviceRecoveryError):
    def __init__(self, profile, host, cause, *, degraded=False, fallback=None):
        self.backend = profile.screenshot_backend
        self.alternatives = screenshot_alternatives(profile, host)
        self.degraded = degraded
        self.cause = cause
        self.fallback = fallback
        self.cleanup_failed = (
            getattr(cause, "cleanup_failed", False)
            or getattr(fallback, "cleanup_failed", False)
            or getattr(cause, "code", None) == "droidcast_cleanup_failed"
            or getattr(fallback, "code", None) == "droidcast_cleanup_failed"
        )
        # Report the wrong dimensions immediately. Device recovery checks
        # whether the bound instance continues to render an invalid frame.
        self.size_mismatch = isinstance(cause, FrameSizeMismatch) or isinstance(
            fallback, FrameSizeMismatch
        )
        self.code = (
            "frame_size_mismatch"
            if self.size_mismatch
            else cause.code
            if isinstance(cause, DroidCastError)
            else "screenshot_failed"
        )
        cause_text = str(cause).rstrip("。")
        if self.size_mismatch:
            message = f"{cause_text}。{SIZE_GUIDANCE}"
        elif isinstance(cause, subprocess.TimeoutExpired):
            # A command that ran out of its own deadline says nothing about the
            # selected backend, so it names the command instead.
            message = (
                f"{BACKEND_LABELS[self.backend]} 截图命令超时：{cause_text}。"
                f"{TIMEOUT_GUIDANCE}"
            )
        else:
            message = f"{BACKEND_LABELS[self.backend]} 截图失败：{cause_text}。{RETRY_GUIDANCE}"
        if fallback is not None:
            message += f" 标准 ADB 截图也失败：{fallback}"
        super().__init__(message)

    def to_dict(self):
        # The keys map onto the structured preflight error and the settings UI
        # knows them, so only the repair action changes for a size mismatch.
        return {
            "code": self.code,
            "message": str(self),
            "action": "fix_size" if self.size_mismatch else "retry",
            "fields": ["screenshot_backend"],
            "backend": self.backend,
            "alternatives": self.alternatives,
        }


class ScreenshotSession:
    """Each capture incident permits one rebuild; failures remain diagnostic only."""

    def __init__(self, profile, host):
        self.profile = profile.model_copy(deep=True)
        self.host = host
        self.backend = profile.screenshot_backend
        self.rebuilt = False
        self.degraded = False
        self.failure = None

    def _check_caller_timeout(self, cause, *, check_device_budget=True):
        if self._blocks_recovery(cause):
            return
        timeout_codes = {"droidcast_http_timeout", "droidcast_start_timeout"}
        if isinstance(cause, DroidCastError) and cause.code not in timeout_codes:
            cause = cause.__cause__
        if self._blocks_recovery(cause):
            return
        if (
            isinstance(
                cause,
                (
                    TimeoutError,
                    subprocess.TimeoutExpired,
                    SharedADBBudgetExpired,
                    SharedADBHandshakeTimeout,
                    DeviceIOBudgetExhausted,
                ),
            )
            or isinstance(cause, DroidCastError)
            and cause.code in timeout_codes
        ):
            check_capture_budget()
            if check_device_budget:
                try:
                    io_timeout(0)
                except (InstanceStartupDeadlineExpired, RecoveryDeadlineExpired):
                    # Keep the original I/O error when the local deadline expires.
                    pass

    def capture(self, capture, rebuild, recover, standard_adb=None):
        self.rebuilt = False
        if self.degraded:
            return self.standard_frame(standard_adb)
        # 只读预检不提供标准 ADB 降级，保留实际尺寸错误。
        runtime_backend = self.backend if standard_adb is not None else None
        started = time.monotonic()
        try:
            frame = validate_frame(capture())
        except (
            MowerExit,
            DeviceIOBudgetExhausted,
            DeviceRecoveryError,
            InstanceBindingError,
            ManagerQueryTimeout,
            SharedADBError,
        ) as exc:
            self._check_caller_timeout(exc)
            raise
        except Exception as exc:
            self._check_caller_timeout(exc)
            cause = runtime_capture_error(runtime_backend, exc)
        else:
            self.failure = None
            return frame
        self._report_failure("capture", cause, started)
        if self._blocks_recovery(cause):
            self._raise_failure(cause)
        try:
            check_capture_budget()
        except CaptureBudgetExpired:
            self._raise_failure(cause)
        self.rebuilt = True
        stage = "recover"
        try:
            rebuilt_by_recovery = recover()
            if not rebuilt_by_recovery:
                stage = "rebuild"
                rebuild()
            stage = "capture_after_rebuild"
            frame = validate_frame(capture())
        except (MowerExit, DeviceIOBudgetExhausted):
            raise
        except (
            DeviceRecoveryError,
            InstanceBindingError,
            ManagerQueryTimeout,
            SharedADBError,
        ) as exc:
            self._check_caller_timeout(exc)
            self._report_failure(stage, exc, started)
            raise
        except Exception as exc:
            self._check_caller_timeout(
                exc, check_device_budget=stage == "capture_after_rebuild"
            )
            cause = runtime_capture_error(runtime_backend, exc)
            self._report_failure(stage, cause, started)
        else:
            self.rebuilt = False
            self.failure = None
            return frame
        if self._blocks_recovery(cause):
            self._raise_failure(cause)
        if self.backend != DEGRADABLE_BACKEND or standard_adb is None:
            self._raise_failure(cause)
        return self.standard_frame(standard_adb, cause)

    def _report_failure(self, stage, cause, started):
        logger.warning(
            "%s 截图阶段失败：stage=%s code=%s elapsed_ms=%.1f detail=%s",
            BACKEND_LABELS[self.profile.screenshot_backend],
            stage,
            # A session failure carries its verdict on the observation; naming the
            # class would hide the code the user has to act on.
            getattr(cause, "code", None)
            or getattr(getattr(cause, "observation", None), "code", None)
            or type(cause).__name__,
            (time.monotonic() - started) * 1000,
            str(cause)[:1000],
        )

    def standard_frame(self, standard_adb, cause=None):
        """One plain ADB screencap, recorded as this session's degradation."""
        if cause is None and self.degraded and self.failure is not None:
            cause = self.failure.cause
        if standard_adb is None:
            self._raise_failure(cause or RuntimeError("无法降级到标准 ADB 截图"))
        try:
            frame = validate_frame(standard_adb())
        except (
            MowerExit,
            DeviceIOBudgetExhausted,
            DeviceRecoveryError,
            InstanceBindingError,
            ManagerQueryTimeout,
            SharedADBError,
        ) as exc:
            if self._blocks_recovery(exc):
                self._raise_failure(cause or exc, exc if cause is not None else None)
            self._check_caller_timeout(exc)
            raise
        except Exception as exc:
            self._check_caller_timeout(exc)
            self._raise_failure(cause or exc, exc if cause is not None else None)
        self.backend = STANDARD_ADB_BACKEND
        self.degraded = True
        self.rebuilt = False
        if cause is not None:
            self.failure = ScreenshotFailure(
                self.profile, self.host, cause, degraded=True
            )
        return frame

    @staticmethod
    def _blocks_recovery(cause):
        return (
            isinstance(cause, FrameSizeMismatch)
            or (isinstance(cause, DroidCastError) and cause.budget_expired)
            or getattr(cause, "cleanup_failed", False)
            or getattr(cause, "code", None) in BLOCKING_BACKEND_CODES
        )

    def _raise_failure(self, cause, fallback=None):
        """Report this capture's failure without disabling subsequent captures."""
        failure = ScreenshotFailure(
            self.profile, self.host, cause, degraded=self.degraded, fallback=fallback
        )
        self.failure = failure
        raise failure from cause
