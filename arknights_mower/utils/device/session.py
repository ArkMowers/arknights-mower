"""Bounded readiness and recovery for one immutable instance binding."""

import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from threading import Event
from typing import Literal, Protocol

from arknights_mower.utils.config.device_profile import DeviceProfile
from arknights_mower.utils.csleep import MowerExit, csleep
from arknights_mower.utils.device.adb_client.server import (
    SharedADBBudgetExpired,
    SharedADBError,
    SharedADBHandshakeTimeout,
)
from arknights_mower.utils.device.endpoint_identity import (
    CONFIRMED_START_PRESETS,
    VERIFIED_ENDPOINT_PRESETS,
    InstanceBindingError,
    InstanceEndpointPending,
    ManagerQueryTimeout,
)
from arknights_mower.utils.device.io_budget import (
    CaptureBudgetExpired,
    DeviceIOBudgetExhausted,
    device_io_budget,
    io_timeout,
)
from arknights_mower.utils.device.manager_io import ManagerCommandRejected
from arknights_mower.utils.device.preflight import FrameObservation, parse_display_size
from arknights_mower.utils.device.recovery import (
    CaptureUnresponsiveError,
    DeviceRecoveryError,
    InstanceUnresponsiveError,
    RecoveryDeadlineExpired,
    SessionFailure,
)
from arknights_mower.utils.device.screenshot import (
    ADB_DISCONNECT_ERRORS,
    ADBRequestError,
    IncompleteFrameProbe,
)
from arknights_mower.utils.device.screenshot_backend import (
    BLOCKING_BACKEND_CODES,
    FrameSizeMismatch,
)
from arknights_mower.utils.log import logger

# The decoded frame the 1920x1080 templates require.
REQUIRED_DISPLAY_SIZE = [1920, 1080]
# 普通截图的准备时间会缩短首字节等待。只有标准 ADB 复核失败才能确认故障。
FRAME_PROBE_CODES = frozenset({"frame_failed", "frame_wait_limited"})
DISPLAY_WAIT_CODES = frozenset({"frame_unconfirmed", "frame_size_mismatch"})
FRAME_WAIT_CODES = FRAME_PROBE_CODES | DISPLAY_WAIT_CODES | {"frame_disconnected"}
RETRYABLE_WAIT_CODES = FRAME_WAIT_CODES | {"manager_timeout"}
# The one failure that only says the transaction ran out of time; a verdict with
# an observed reason is more useful and replaces it wherever one exists.
BUDGET_EXHAUSTED = "设备恢复时间预算已耗尽"


def _one_line(text) -> str:
    """A verdict reason keeps its signal on one readable log line."""
    return " ".join(str(text).split())


Readiness = Literal["absent", "offline", "booting", "ready"]


@dataclass(frozen=True)
class InstanceObservation:
    state: Literal["unknown", "stopped", "running", "starting"]
    serial: str | None = None
    mumu_created_timestamp: str = ""


@dataclass(frozen=True)
class ReadinessResult:
    state: Readiness
    serial: str
    adb_path: str = ""
    instance_state: str = "unknown"
    code: str = ""
    message: str = ""
    mumu_created_timestamp: str = ""

    def same_endpoint(self, other: "ReadinessResult") -> bool:
        return (
            self.serial == other.serial
            and self.adb_path == other.adb_path
            and self.instance_state == other.instance_state
            and self.mumu_created_timestamp == other.mumu_created_timestamp
        )


DEFAULT_RECOVERY_ATTEMPTS: int = 3
DEFAULT_RECOVERY_TIMEOUT: float = 180.0
DEFAULT_LOCAL_WAIT: float = 10.0
DEFAULT_POLL_INTERVAL: float = 1.0
DEFAULT_SHUTDOWN_WAIT: float = 30.0


@dataclass(frozen=True)
class RecoveryPolicy:
    attempts: int = DEFAULT_RECOVERY_ATTEMPTS
    timeout: float = DEFAULT_RECOVERY_TIMEOUT
    local_wait: float = DEFAULT_LOCAL_WAIT
    poll_interval: float = DEFAULT_POLL_INTERVAL
    # A manager acknowledges a shutdown before the instance is gone. The launch
    # paired with that stop waits for this confirmed stopped state; MuMu's own
    # hung-player handoff outlives a 10 second local wait.
    shutdown_wait: float = DEFAULT_SHUTDOWN_WAIT

    def __post_init__(self):
        if (
            self.attempts < 0
            or self.timeout <= 0
            or self.local_wait < 0
            or self.poll_interval <= 0
            or self.shutdown_wait < 0
        ):
            raise ValueError("恢复次数不能为负，截止时间与轮询间隔必须为正")


class Clock(Protocol):
    def monotonic(self) -> float: ...
    def sleep(self, seconds: float) -> None: ...


class SystemClock:
    monotonic = staticmethod(time.monotonic)
    sleep = staticmethod(csleep)


class SessionADB(Protocol):
    def resolve_adb(self, profile: DeviceProfile, timeout: float) -> str: ...
    def devices(self, adb_path: str, timeout: float) -> list[tuple[str, str]]: ...
    def boot_completed(self, adb_path: str, serial: str, timeout: float) -> str: ...
    def recover(self, adb_path: str, serial: str, timeout: float) -> bool: ...

    # Readiness probes are optional: a reduced adapter still reports transport,
    # boot and recovery, and only skips the display and first-frame conditions.
    def display_size(self, adb_path: str, serial: str, timeout: float) -> str: ...
    def frame_size(
        self, adb_path: str, serial: str, timeout: float
    ) -> tuple[int, int] | FrameObservation | None: ...
    def standard_frame_size(
        self, adb_path: str, serial: str, timeout: float
    ) -> tuple[int, int] | None: ...


class Simulator(Protocol):
    def inspect(
        self, profile: DeviceProfile, timeout: float
    ) -> InstanceObservation: ...
    def start(self, profile: DeviceProfile, timeout: float) -> bool: ...
    def stop(
        self,
        profile: DeviceProfile,
        timeout: float,
        *,
        on_request: Callable[[], None] | None = None,
    ) -> bool: ...


PRESET_NAMES = {
    "windows.mumu12": "MuMu 12",
    "windows.ldplayer9": "雷电模拟器 9",
    "windows.ldplayer14": "雷电模拟器 14",
    "windows.nox": "夜神模拟器",
    "windows.bluestacks5": "BlueStacks 5",
    "macos.bluestacks_air": "BlueStacks Air",
    "macos.avd": "Android Virtual Device",
    "macos.mumu_pro": "MuMu Pro",
    "linux.waydroid": "Waydroid",
    "linux.avd": "Android Virtual Device",
    "linux.redroid": "redroid",
    "linux.genymotion": "Genymotion",
    "manual.other": "其他模拟器",
    "manual.physical": "实体设备",
}

BACKEND_NAMES = {
    "mumu_ipc": "MuMu 截图增强",
    "droidcast": "DroidCast",
    "scrcpy": "scrcpy",
    "maatouch": "MaaTouch",
    "adb_gzip": "ADB gzip",
    "custom": "自定义命令",
}

TOUCH_BACKEND_NAMES = {
    "mumu_ipc": "MuMu 自带触控",
    "scrcpy": "scrcpy",
    "maatouch": "MaaTouch",
}


class FrameRecoveryExhausted(SessionFailure):
    """本轮重连耗尽时，原实例仍未返回标准画面帧。"""

    def __init__(self, observation, binding):
        super().__init__(observation, observation.message)
        self.binding = binding


@dataclass
class InstanceRestart:
    binding: tuple
    failure: InstanceUnresponsiveError | None = None
    phase: Literal["checking", "stopping", "starting"] = "checking"


class DeviceSession:
    def __init__(
        self,
        adb: SessionADB,
        simulator: Simulator,
        *,
        clock: Clock | None = None,
        policy: RecoveryPolicy | None = None,
    ):
        self.adb = adb
        self.simulator = simulator
        self.clock = clock or SystemClock()
        self.default_policy = policy or RecoveryPolicy()
        self._policy = self.default_policy
        self.profile: DeviceProfile | None = None
        self.adb_path = ""
        self.last = ReadinessResult("absent", "")
        self.actions = 0
        # Reported logical size of the last observation; informational only,
        # because the decoded frame is what the templates depend on.
        self._display_size: list[int] | None = None
        self._observation_key = None
        self._deadline: float | None = None
        self._launched_at: float | None = None
        self._startup_wait = 30.0
        self._boot_pending = False
        self.restart_state: InstanceRestart | None = None
        self._shutdown = Event()

    @property
    def policy(self) -> RecoveryPolicy:
        return self._policy

    @policy.setter
    def policy(self, value: RecoveryPolicy) -> None:
        """Replace the current and default budgets; bind overrides only the current one."""
        self._policy = value
        self.default_policy = value

    def begin_shutdown(self) -> None:
        self._shutdown.set()

    def remaining(self) -> float:
        if self._deadline is None:
            raise RuntimeError("设备恢复预算尚未开始")
        return self._remaining(self._deadline)

    def begin_budget(self, *, deadline: float | None = None) -> float:
        """Establish one Recovery Budget before preparation or readiness I/O."""
        if deadline is None:
            deadline = self.clock.monotonic() + self.policy.timeout
        self._deadline = deadline
        self.actions = 0
        return deadline

    def _restart_binding(self, profile=None):
        profile = self.profile if profile is None else profile
        if profile is None:
            return None
        return tuple(
            getattr(profile, field)
            for field in (
                "preset_id",
                "installation_path",
                "manager_path",
                "config_path",
                "instance_id",
                "instance_name",
                "instance_uuid",
                "topology_fingerprint",
                "mumu_created_timestamp",
            )
        )

    def can_restart_instance(self):
        from arknights_mower.utils.device.session_io import MANAGED_INSTANCE_PRESETS

        profile = self.profile
        return (
            profile is not None
            and profile.preset_id in MANAGED_INSTANCE_PRESETS
            and profile.preset_id not in CONFIRMED_START_PRESETS
            and (
                profile.preset_id != "macos.mumu_pro"
                or bool(profile.topology_fingerprint)
            )
        )

    def probe_frame_recovery(
        self, failure: FrameRecoveryExhausted, deadline, prepare_target
    ) -> ReadinessResult | None:
        previous = failure.observation
        if (
            not self.can_restart_instance()
            or not self.policy.attempts
            or previous.code not in FRAME_PROBE_CODES
            or previous.instance_state not in {"running", "starting"}
            or not previous.serial
            or failure.binding != self._restart_binding()
            or self._startup_protected()
        ):
            return None
        observed = self.observe(
            deadline,
            frame_probe=self.adb.standard_frame_size,
            prepare_target=prepare_target,
        )
        self._check_observation(observed)
        if not observed.same_endpoint(previous):
            return None
        if observed.state != "ready" and observed.code != "frame_failed":
            return None
        self._remaining(deadline)
        if observed.code == "frame_failed":
            self.record_restart_failure(CaptureUnresponsiveError(observed))
        return observed

    def record_restart_failure(self, failure: InstanceUnresponsiveError) -> None:
        self.restart_state = InstanceRestart(self._restart_binding(), failure)

    def finish_restart(self) -> None:
        self.restart_state = None

    def recover_transport(self, serial: str, *, deadline: float) -> None:
        """仅重连故障原实例的端点，为保留的资源清理恢复 ADB。"""
        with device_io_budget(lambda: self._remaining(deadline)):
            state = self.restart_state
            if state is None or state.binding != self._restart_binding():
                raise SessionFailure(self.last, "设备绑定已改变，不能重连原故障端点。")

            def confirm_original_target(adb_path, observed_serial):
                if not serial or observed_serial != serial:
                    raise SessionFailure(
                        self.last, "无法确认原实例端点，已拒绝清理前重连。"
                    )

            observation = self.observe(
                deadline,
                frame_probe=getattr(self.adb, "standard_frame_size", None),
                prepare_target=confirm_original_target,
            )
            self._check_observation(observation)
            if (
                observation.instance_state not in {"running", "starting"}
                or not serial
                or observation.serial != serial
            ):
                raise SessionFailure(
                    self.last, "无法确认原实例端点，已拒绝清理前重连。"
                )
            if observation.state != "ready":
                self._action(
                    lambda timeout: self.adb.recover(self.adb_path, serial, timeout),
                    deadline,
                    required=False,
                )

    def restart(
        self,
        *,
        deadline: float,
        frame_probe=None,
        prepare_target=None,
        frame_observation: ReadinessResult | None = None,
    ) -> ReadinessResult:
        """核验故障发生时的实例绑定后执行受控重启。"""

        deadline = min(
            deadline,
            self.clock.monotonic() + io_timeout(self._remaining(deadline)),
        )
        self._deadline = deadline
        self._remaining(deadline)
        state = self.restart_state
        if (
            state is None
            or state.binding != self._restart_binding()
            or not self.can_restart_instance()
        ):
            raise SessionFailure(
                self.last, "无法确认故障原实例的完整重启权限，请手动恢复所选设备。"
            )

        if state.phase == "stopping":
            # 关停回执不确定时只确认退出，不能重发关停。
            action = "start"
        else:
            # 清理期间若有新的观察，关停前必须重新取图。
            observed = frame_observation if frame_observation is self.last else None
            while True:
                if self._startup_protected():
                    observed = self._wait_for_startup(
                        deadline, frame_probe, prepare_target
                    )
                elif observed is None and (
                    state.phase == "starting"
                    or isinstance(state.failure, CaptureUnresponsiveError)
                ):
                    observed = self.observe(
                        deadline, frame_probe=frame_probe, prepare_target=prepare_target
                    )
                if observed is not None:
                    self._check_observation(observed)
                    if observed.state == "ready":
                        return observed

                action = self._restart_action(state, observed, deadline)
                if action != "retry":
                    break
                # 上次观察未能确认故障，重试时重新核对原实例和画面。
                observed = None
                self.clock.sleep(
                    min(self.policy.poll_interval, self._remaining(deadline))
                )

        if action in {"start", "restart"}:
            self._restart_instance(deadline, stop=action == "restart")

        return self._wait_ready(
            deadline,
            frame_probe=frame_probe,
            prepare_target=prepare_target,
        )

    def _startup_protected(self):
        return (
            self._launched_at is not None
            and self.clock.monotonic() < self._launched_at + self._startup_wait
        )

    def _wait_for_startup(self, deadline, frame_probe, prepare_target):
        logger.info("模拟器仍在启动保护时间内，等待设备就绪后再判断是否重启")
        return self._wait_local(
            deadline,
            until=self._launched_at + self._startup_wait,
            frame_probe=frame_probe,
            prepare_target=prepare_target,
        )

    def _restart_action(
        self, state: InstanceRestart, observed: ReadinessResult | None, deadline: float
    ) -> Literal["retry", "wait", "start", "restart"]:
        """在发出命令前核对本次观察和管理器返回的实例状态。"""
        if observed is not None and observed.code == "manager_timeout":
            return "retry"
        if observed is not None and observed.instance_state != "stopped":
            first_capture = state.phase == "checking" and isinstance(
                state.failure, CaptureUnresponsiveError
            )
            if first_capture and not observed.same_endpoint(state.failure.observation):
                raise SessionFailure(
                    observed, "原实例状态或端点已改变，已取消本次关停。"
                )
            if observed.code in {
                "frame_unconfirmed",
                "frame_disconnected",
                "frame_wait_limited",
            }:
                return "retry"
            if first_capture and observed.code != "frame_failed":
                raise SessionFailure(
                    observed, observed.message or "尚未确认原端点持续无法返回有效截图。"
                )
            if observed.instance_state not in {
                "starting",
                "running",
            } or observed.code not in {"", "frame_failed"}:
                return "wait"

        try:
            with device_io_budget(lambda: self._remaining(deadline)):
                instance = self.inspect_instance(
                    self.profile, self._remaining(deadline)
                )
        except (MowerExit, DeviceRecoveryError):
            raise
        except (TimeoutError, subprocess.TimeoutExpired) as exc:
            self.last = ReadinessResult(
                "offline", "", self.adb_path, code="manager_timeout", message=str(exc)
            )
            return "retry"
        except Exception as exc:
            self.last = ReadinessResult(
                "offline",
                self.last.serial,
                self.adb_path,
                code=getattr(exc, "code", "manager_output"),
                message=str(exc),
            )
            raise SessionFailure(self.last, str(exc)) from exc

        if instance.state == "stopped":
            return "start"
        if instance.state not in {"running", "starting"}:
            raise SessionFailure(self.last, "无法确认原实例状态，已拒绝自动重启。")
        if observed is not None:
            if observed.instance_state == "stopped":
                return "wait"
            if (
                instance.state != observed.instance_state
                or (instance.serial or "") != observed.serial
            ):
                raise SessionFailure(
                    observed, "原实例状态或端点已改变，已取消本次关停。"
                )
        return "retry" if self._startup_protected() else "restart"

    def _restart_instance(self, deadline, *, stop):
        """一次关停及配对启动共用一次恢复动作和同一截止时间。"""

        previous = self.restart_state
        failure = previous.failure if previous else None

        def stopping():
            self.restart_state = InstanceRestart(
                self._restart_binding(), failure, "stopping"
            )
            logger.warning("%s，正在关闭已绑定的模拟器实例", failure or "设备无响应")

        def restart(timeout):
            if stop:
                if not self.can_restart_instance() or self._startup_protected():
                    raise SessionFailure(
                        self.last, "当前实例不允许自动关停或仍在启动保护期内。"
                    )
                try:
                    if not self.simulator.stop(
                        self.profile, timeout, on_request=stopping
                    ):
                        return False
                except ManagerCommandRejected:
                    self.restart_state = previous
                    raise
            if not self._await_stopped(deadline):
                raise SessionFailure(
                    self.last,
                    f"实例关停未在 {self.policy.shutdown_wait:g} 秒内确认，"
                    "已取消本次自动重启。",
                )
            timeout = self._remaining(deadline)
            if failure is None:
                self.finish_restart()
            else:
                self.restart_state.phase = "starting"
            logger.info("模拟器已完全退出，正在重新启动原实例")
            return self._launch(timeout)

        self._action(restart, deadline, label="重启实例" if stop else "启动实例")

    def resolve_adb(self, deadline: float) -> str:
        """Resolve the bound transport once within the caller's Recovery Budget."""
        if self.profile is None:
            raise RuntimeError("设备实例尚未绑定")
        remaining = self._remaining(deadline)
        if not self.adb_path:
            resolved = self.adb.resolve_adb(self.profile, remaining)
            self._remaining(deadline)
            self.adb_path = resolved
        return self.adb_path

    def bind(
        self,
        profile: DeviceProfile,
        *,
        resolved_adb: str | None = None,
        policy: RecoveryPolicy | None = None,
        startup_wait: float = 30.0,
        preserve_identity: bool = False,
    ) -> None:
        if self._shutdown.is_set():
            raise MowerExit("设备会话正在关闭")
        if (
            preserve_identity
            and self.profile is not None
            and self.profile.preset_id == "windows.mumu12"
            and self.profile.mumu_created_timestamp
        ):
            created = self.profile.mumu_created_timestamp
            candidate = profile.model_copy(update={"mumu_created_timestamp": created})
            if (
                profile.mumu_created_timestamp not in {"", created}
                or self._restart_binding(candidate) != self._restart_binding()
                or candidate.mumu_manual_serial != self.profile.mumu_manual_serial
            ):
                self.last = ReadinessResult(
                    "offline",
                    "",
                    self.adb_path,
                    code="binding_changed",
                    message="恢复目标与原实例绑定不一致，请重新检测并启动。",
                )
                raise SessionFailure(self.last, self.last.message)
            profile = candidate
        if self.profile is None or any(
            getattr(self.profile, field) != getattr(profile, field)
            for field in (
                "preset_id",
                "installation_path",
                "manager_path",
                "config_path",
                "instance_id",
                "instance_uuid",
                "topology_fingerprint",
            )
        ):
            self._launched_at = None
            self._boot_pending = False
            self.finish_restart()
        self._startup_wait = max(0, startup_wait)
        if policy is not None:
            self.policy = policy
        elif (
            profile.recovery_timeout != DEFAULT_RECOVERY_TIMEOUT
            or profile.recovery_attempts != DEFAULT_RECOVERY_ATTEMPTS
            or profile.recovery_local_wait != DEFAULT_LOCAL_WAIT
            or profile.recovery_shutdown_wait != DEFAULT_SHUTDOWN_WAIT
        ):
            self._policy = RecoveryPolicy(
                attempts=profile.recovery_attempts,
                timeout=profile.recovery_timeout,
                local_wait=profile.recovery_local_wait,
                shutdown_wait=profile.recovery_shutdown_wait,
                poll_interval=self.default_policy.poll_interval,
            )
        else:
            self._policy = self.default_policy
        self.profile = profile.model_copy(deep=True)
        self.adb_path = resolved_adb or ""
        self.last = ReadinessResult("absent", profile.last_serial)
        self._observation_key = None
        # A new binding has observed nothing yet: the previous run's reading
        # must not be reported as this session's display.
        self._display_size = None
        preset_name = PRESET_NAMES.get(profile.preset_id, profile.preset_id)
        screenshot_name = BACKEND_NAMES.get(
            profile.screenshot_backend, profile.screenshot_backend
        )
        touch_name = TOUCH_BACKEND_NAMES.get(
            profile.touch_backend, profile.touch_backend
        )
        instance_desc = f"（{profile.instance_name}）" if profile.instance_name else ""
        target_desc = (
            f"ADB serial {profile.last_serial.strip() or '未填写'}"
            if profile.preset_id == "macos.mumu_pro"
            and not profile.topology_fingerprint
            else f"多开实例 {profile.instance_id}{instance_desc}"
        )
        logger.info(
            f"使用设备：{preset_name} {target_desc}，截图后端 "
            f"{screenshot_name}，触控后端 {touch_name}"
        )
        logger.debug(
            f"设备会话预算：超时保护 {self.policy.timeout:g} 秒，"
            f"最大重试 {self.policy.attempts} 次，重试间隔 {self.policy.local_wait:g} 秒"
        )
        # The first-frame probe reads the selection this session is bound to.
        propagate = getattr(self.adb, "bind", None)
        if propagate is not None:
            propagate(self.profile)

    def _remaining(self, deadline: float) -> float:
        if self._shutdown.is_set():
            raise MowerExit("设备会话正在关闭")
        # The production clock checks the worker's cancellation event.
        self.clock.sleep(0)
        remaining = deadline - self.clock.monotonic()
        if remaining <= 0:
            raise RecoveryDeadlineExpired(self.last, BUDGET_EXHAUSTED)
        return remaining

    def observe(
        self, deadline: float | None = None, *, frame_probe=None, prepare_target=None
    ) -> ReadinessResult:
        if self._shutdown.is_set():
            raise MowerExit("设备会话正在关闭")
        previous = self.last
        try:
            result = self._observe(
                deadline, frame_probe=frame_probe, prepare_target=prepare_target
            )
        except (CaptureBudgetExpired, DeviceIOBudgetExhausted):
            self.last = previous
            raise
        except (MowerExit, SessionFailure):
            raise
        except Exception as exc:
            try:
                self._check_observation_timeout(exc)
            except (CaptureBudgetExpired, DeviceIOBudgetExhausted):
                self.last = previous
                raise
            adb_error = isinstance(exc, SharedADBError)
            self.last = ReadinessResult(
                "offline",
                self.last.serial,
                self.adb_path,
                "unknown" if adb_error else self.last.instance_state,
                code="adb_server_unavailable"
                if adb_error
                else "transport_probe_failed",
                message=str(exc),
            )
            result = self.last
        self._report_observation(result)
        return result

    @staticmethod
    def _check_observation_timeout(exc):
        if not isinstance(
            exc,
            (
                SharedADBBudgetExpired,
                SharedADBHandshakeTimeout,
                TimeoutError,
                subprocess.TimeoutExpired,
            ),
        ):
            return
        if getattr(exc, "cleanup_failed", False) or getattr(
            exc.__cause__, "cleanup_failed", False
        ):
            exc.cleanup_failed = True
            raise exc
        try:
            io_timeout(0)
        except SessionFailure:
            # 会话自己的恢复预算到期时，保留已取得的设备诊断。
            pass

    def _format_human_observation(self, observation: ReadinessResult) -> str:
        """One sentence for what this observation means, empty when it says nothing."""
        state = observation.state
        instance_state = observation.instance_state
        code = observation.code
        reason = _one_line(observation.message)

        if state == "ready":
            if observation.serial:
                return f"设备已连接（{observation.serial}）"
            return "设备已连接就绪"
        if state == "booting":
            if code in FRAME_WAIT_CODES:
                return "设备已连接，正在等待有效画面..."
            return "模拟器正在启动中，等待系统就绪..."
        if state == "offline":
            if code == "manager_timeout":
                return "模拟器管理程序响应超时，正在等待重试..."
            return "设备离线，正在连接设备 ADB 端口..."
        if state == "absent":
            if instance_state == "stopped":
                return "模拟器未启动"
            if code == "missing_adb":
                return f"未找到 ADB 调试工具：{reason or '请检查 ADB 配置'}"
            return "正在连接设备 ADB 端口..."
        if reason:
            return f"设备状态：{state}（{reason}）"
        return f"设备状态：{state}"

    def _flow_names_state(self, observation: ReadinessResult) -> bool:
        """States the connection flow names itself instead of the observation.

        A ready verdict is reported once by ``ensure_ready`` after the display
        gate, and a stopped instance is named by the launch that follows it.
        Printing these here as well is what split one state change into the
        "模拟器未启动" plus "正在尝试恢复设备连接" pair.
        """
        if observation.state == "ready":
            return True
        return observation.state == "absent" and observation.instance_state == "stopped"

    def _report_observation(self, observation):
        """A readiness verdict keeps a reason in the log for every change."""
        key = (observation.state, observation.instance_state, observation.code)
        summary = (
            f"设备观察：state={observation.state} "
            f"实例={observation.instance_state or 'unknown'} "
            f"serial={observation.serial or '-'}"
        )
        if observation.code:
            summary += f" code={observation.code}"
        reason = _one_line(observation.message)
        if reason:
            summary += f"：{reason}"
        display = (
            f" 显示={'x'.join(map(str, self._display_size))}"
            if self._display_size
            else ""
        )
        logger.debug(f"{summary}{display}")
        if key == self._observation_key:
            return
        self._observation_key = key
        if self._flow_names_state(observation):
            return
        human_text = self._format_human_observation(observation)
        if human_text:
            logger.info(human_text)

    def pin_mumu_creation_time(self, profile, created):
        """仅在会话副本中固定已核验的首次创建时间。"""
        if profile.preset_id != "windows.mumu12" or profile.mumu_created_timestamp:
            return profile
        created = self.profile.mumu_created_timestamp or created
        if not created:
            return profile
        if not self.profile.mumu_created_timestamp:
            previous_binding = self._restart_binding()
            self.profile = self.profile.model_copy(
                update={"mumu_created_timestamp": created}
            )
            if self.restart_state and self.restart_state.binding == previous_binding:
                self.restart_state.binding = self._restart_binding()
            propagate = getattr(self.adb, "bind", None)
            if propagate is not None:
                propagate(self.profile)
        return profile.model_copy(update={"mumu_created_timestamp": created})

    def inspect_instance(self, profile, timeout):
        try:
            instance = self.simulator.inspect(profile, timeout)
        except InstanceEndpointPending:
            self._observe_startup()
            raise
        except (TimeoutError, subprocess.TimeoutExpired) as exc:
            self.pin_mumu_creation_time(
                profile, getattr(exc, "mumu_created_timestamp", "")
            )
            raise
        self.pin_mumu_creation_time(profile, instance.mumu_created_timestamp)
        if instance.state == "starting":
            self._observe_startup()
        elif instance.state == "stopped":
            self._boot_pending = False
        return instance

    def _observe_startup(self):
        # 接手外部启动的实例时，从首次确认启动中计时。重复查询不延长保护。
        if not self._boot_pending:
            self._launched_at = self.clock.monotonic()
            self._boot_pending = True

    def _observe(
        self, deadline: float | None = None, *, frame_probe=None, prepare_target=None
    ) -> ReadinessResult:
        if self.profile is None:
            raise RuntimeError("设备实例尚未绑定")
        if deadline is None:
            deadline = self.clock.monotonic() + self.policy.timeout
        profile = self.profile
        # Vendor endpoint identity is checked through this exact ADB client,
        # so resolve it before asking the manager to inspect the binding.
        if profile.preset_id in VERIFIED_ENDPOINT_PRESETS:
            if not self.adb_path:
                try:
                    self.resolve_adb(deadline)
                except (
                    MowerExit,
                    SessionFailure,
                    DeviceIOBudgetExhausted,
                    SharedADBError,
                ):
                    raise
                except Exception as exc:
                    self._check_observation_timeout(exc)
                    self.last = ReadinessResult(
                        "absent", "", code="missing_adb", message=str(exc)
                    )
                    return self.last
            profile = profile.model_copy(update={"adb_path": self.adb_path})
        try:
            instance = self.inspect_instance(profile, self._remaining(deadline))
        except (MowerExit, SessionFailure, DeviceIOBudgetExhausted, SharedADBError):
            raise
        except InstanceEndpointPending as exc:
            # The manager confirmed the VM, but its ADB candidate is not yet
            # verified. Wait within the existing budget without exposing a
            # serial that could connect/recover an unrelated online device.
            self.last = ReadinessResult(
                "offline" if exc.code == "device_offline" else "absent",
                "",
                self.adb_path,
                instance_state="starting",
                message=str(exc),
            )
            return self.last
        except InstanceBindingError as exc:
            self.last = ReadinessResult(
                "offline",
                "",
                self.adb_path,
                code=exc.code,
                message=str(exc),
                mumu_created_timestamp=getattr(exc, "mumu_created_timestamp", ""),
            )
            return self.last
        except (TimeoutError, subprocess.TimeoutExpired) as exc:
            self._check_observation_timeout(exc)
            created = getattr(exc, "mumu_created_timestamp", "")
            self.last = ReadinessResult(
                "offline",
                "",
                self.adb_path,
                code="manager_timeout",
                message=str(exc),
                mumu_created_timestamp=created,
            )
            return self.last
        except Exception as exc:
            self.last = ReadinessResult(
                "offline", "", self.adb_path, code="binding_failed", message=str(exc)
            )
            return self.last
        profile = self.profile
        serial = (
            instance.serial or ""
            if instance.state != "unknown"
            else profile.last_serial.strip()
        )
        if instance.serial:
            serial = instance.serial
        self.last = ReadinessResult("absent", serial, self.adb_path, instance.state)
        if not serial and instance.state == "unknown":
            self.last = ReadinessResult(
                "absent", "", code="target_required", message="请选择明确的设备 serial"
            )
            return self.last
        if not self.adb_path:
            try:
                self.resolve_adb(deadline)
            except (MowerExit, SessionFailure, DeviceIOBudgetExhausted, SharedADBError):
                raise
            except Exception as exc:
                self._check_observation_timeout(exc)
                self.last = ReadinessResult(
                    "absent", serial, code="missing_adb", message=str(exc)
                )
                return self.last
        if not serial:
            if profile.preset_id == "macos.mumu_pro" and instance.state == "starting":
                self.last = ReadinessResult("booting", "", self.adb_path, "starting")
            return self.last
        states = [
            state
            for target, state in self.adb.devices(
                self.adb_path, self._remaining(deadline)
            )
            if target == serial
        ]
        state: Readiness = "absent"
        code = ""
        if states:
            state = "offline"
            if len(states) != 1:
                code = "target_ambiguous"
            elif states[0] == "unauthorized":
                code = "device_unauthorized"
            elif states[0] == "device":
                boot = self.adb.boot_completed(
                    self.adb_path, serial, self._remaining(deadline)
                )
                state = "ready" if boot.strip() == "1" else "booting"
                if state == "booting":
                    self._observe_startup()
                elif state == "ready":
                    if instance.state == "running":
                        self._boot_pending = False
                    if prepare_target is not None:
                        with device_io_budget(lambda: self._remaining(deadline)):
                            prepare_target(self.adb_path, serial)
                        self._remaining(deadline)
                    return self._confirm_display(
                        serial,
                        instance.state,
                        deadline,
                        frame_probe,
                        instance.mumu_created_timestamp,
                    )
        self._remaining(deadline)
        self.last = ReadinessResult(state, serial, self.adb_path, instance.state, code)
        return self.last

    def _confirm_display(
        self,
        serial,
        instance_state,
        deadline,
        frame_probe=None,
        mumu_created_timestamp="",
    ):
        """The decoded frame decides readiness; the reported size only informs.

        A tablet presentation or a not-yet-rotated game can report a portrait
        logical size while it already renders landscape. The 1920x1080 templates
        depend on the frame, so the frame is what is gated here.
        """
        self._observe_display(serial, deadline)
        ok, code, message = self._frame_ready(serial, deadline, frame_probe)
        if self.profile.preset_id == "windows.mumu12":
            mumu_created_timestamp = self.profile.mumu_created_timestamp
        if not ok:
            if code == "manager_timeout":
                self.last = ReadinessResult(
                    "offline",
                    "",
                    self.adb_path,
                    code=code,
                    message=message,
                    mumu_created_timestamp=mumu_created_timestamp,
                )
            else:
                self.last = ReadinessResult(
                    "booting",
                    serial,
                    self.adb_path,
                    instance_state,
                    code,
                    message,
                    mumu_created_timestamp,
                )
            return self.last
        self.last = ReadinessResult(
            "ready",
            serial,
            self.adb_path,
            instance_state,
            "",
            "",
            mumu_created_timestamp,
        )
        return self.last

    def _observe_display(self, serial, deadline):
        """Record the reported logical size; never reject on it alone."""
        # Never keep a previous reading when this observation does not produce one.
        self._display_size = None
        probe = getattr(self.adb, "display_size", None)
        if probe is None:
            return
        try:
            output = probe(self.adb_path, serial, self._remaining(deadline))
        except (MowerExit, SessionFailure, DeviceIOBudgetExhausted):
            raise
        except Exception as exc:
            self._check_observation_timeout(exc)
            return
        if not isinstance(output, str):
            return
        try:
            dimensions = parse_display_size(output)
        except ValueError:
            return
        override = dimensions.get("Override")
        self._display_size = (
            override if override is not None else dimensions["Physical"]
        )

    def _frame_ready(self, serial, deadline, frame_probe=None):
        probe = frame_probe or getattr(self.adb, "frame_size", None)
        if probe is None:
            return False, "frame_failed", "无法取得有效首帧，请确认目标设备画面后重试。"
        try:
            size = probe(self.adb_path, serial, self._remaining(deadline))
        except Exception as exc:
            self.pin_mumu_creation_time(
                self.profile, getattr(exc, "mumu_created_timestamp", "")
            )
            if isinstance(
                exc,
                (MowerExit, SessionFailure, DeviceIOBudgetExhausted, SharedADBError),
            ):
                raise
            self._check_observation_timeout(exc)
            if isinstance(exc, ManagerQueryTimeout):
                return False, "manager_timeout", str(exc)
            if isinstance(exc, (ADBRequestError, PermissionError)):
                return False, "capture_blocked", str(exc)
            if (
                isinstance(exc, InstanceBindingError)
                or getattr(exc, "cleanup_failed", False)
                or getattr(exc, "code", None) in BLOCKING_BACKEND_CODES
            ):
                self.last = ReadinessResult(
                    "offline",
                    "",
                    self.adb_path,
                    code=getattr(exc, "code", "capture_blocked"),
                    message=str(exc),
                )
                raise SessionFailure(self.last, str(exc)) from exc
            if isinstance(exc, IncompleteFrameProbe):
                return False, "frame_wait_limited", str(exc)
            if isinstance(exc, ADB_DISCONNECT_ERRORS):
                return False, "frame_disconnected", str(exc)
            if isinstance(exc, FrameSizeMismatch):
                return self._frame_size_failure(exc.dimensions, str(exc))
            return False, "frame_failed", str(exc) or "无法取得有效首帧。"
        created = ""
        if isinstance(size, FrameObservation):
            created, size = size.mumu_created_timestamp, size.dimensions
        if not isinstance(size, (list, tuple)) or list(size) != REQUIRED_DISPLAY_SIZE:
            return self._frame_size_failure(
                size, "截图实际帧不是横屏 1920×1080，请修正显示设置后重试。"
            )
        self.pin_mumu_creation_time(self.profile, created)
        return True, "", ""

    def _frame_size_failure(self, size, message):
        # Android 可能按竖屏报告设置。仅将设置换算为横屏，保留截图实际方向。
        if not isinstance(size, (list, tuple)) or len(size) != 2:
            return False, "frame_failed", message
        width, height = size
        if not isinstance(width, int) or not isinstance(height, int) or width <= height:
            return False, "frame_failed", message
        if not self._display_size:
            return (
                False,
                "frame_unconfirmed",
                f"当前横屏尺寸为 {width}×{height}，暂时无法读取显示设置。",
            )
        if [width, height] == sorted(self._display_size, reverse=True):
            return (
                False,
                "frame_size_mismatch",
                f"当前横屏尺寸为 {width}×{height}，请将显示设置改为 1920×1080。",
            )
        return False, "frame_failed", message

    def ensure_ready(
        self, *, deadline: float | None = None, frame_probe=None, prepare_target=None
    ) -> ReadinessResult:
        """One transaction; every action and wait uses this single deadline."""
        if deadline is None or deadline != self._deadline:
            deadline = self.begin_budget(deadline=deadline)
        logger.debug(
            f"开始设备就绪检查：超时保护 {self.policy.timeout:g} 秒，"
            f"最大重试 {self.policy.attempts} 次"
        )
        initial = self.last
        try:
            ready = self._ensure_ready(deadline, frame_probe, prepare_target)
        except SessionFailure as exc:
            if (
                isinstance(exc, RecoveryDeadlineExpired)
                and exc.observation is not initial
                and exc.observation.code in FRAME_WAIT_CODES
            ):
                raise FrameRecoveryExhausted(
                    exc.observation, self._restart_binding()
                ) from exc
            logger.error(f"设备未能成功就绪：{exc}")
            raise
        instance_state_label = {
            "running": "运行中",
            "stopped": "已停止",
            "starting": "启动中",
            "unknown": "状态未知",
        }.get(ready.instance_state, ready.instance_state)
        display_str = ""
        if self._display_size:
            w, h = self._display_size
            if (w, h) == (1080, 1920):
                display_str = "，分辨率 1920x1080"
            else:
                display_str = f"，分辨率 {w}x{h}"
        logger.info(
            f"连接成功：{ready.serial}（实例{instance_state_label}{display_str}）"
        )
        return ready

    def _ensure_ready(
        self, deadline: float, frame_probe=None, prepare_target=None
    ) -> ReadinessResult:
        if (
            self.profile.preset_id == "macos.mumu_pro"
            and self.profile.topology_fingerprint
        ):
            prepare = getattr(self.simulator, "prepare_mumu_pro", None)
            if prepare is not None:
                try:
                    prepare(self.profile, self._remaining(deadline))
                except InstanceBindingError as exc:
                    self.last = ReadinessResult(
                        "offline", "", self.adb_path, code=exc.code, message=str(exc)
                    )
                    raise SessionFailure(self.last, str(exc)) from exc
        observation = self.observe(
            deadline, frame_probe=frame_probe, prepare_target=prepare_target
        )
        self._check_observation(observation)
        # No verified manager state means no lifecycle or reconnect authority.
        # Read-only retries use time without spending the recovery action count.
        while observation.code == "manager_timeout":
            self.clock.sleep(min(self.policy.poll_interval, self._remaining(deadline)))
            observation = self.observe(
                deadline, frame_probe=frame_probe, prepare_target=prepare_target
            )
            self._check_observation(observation)
        state = self.restart_state
        if observation.state == "ready":
            if state and state.failure is None:
                self.finish_restart()
            return observation
        if state and state.phase == "stopping":
            return self.restart(
                deadline=deadline,
                frame_probe=frame_probe,
                prepare_target=prepare_target,
            )
        if observation.code in DISPLAY_WAIT_CODES:
            logger.warning(observation.message)
        elif observation.code in FRAME_WAIT_CODES and observation.serial:
            # 本轮先重连原端点，下一轮恢复时用标准 ADB 截图复核。
            logger.warning(
                "设备已连接但未获取到有效画面，先重连设备："
                f"{_one_line(observation.message) or observation.code}"
            )
        if self.profile.preset_id in CONFIRMED_START_PRESETS:
            if observation.instance_state == "stopped":
                self.last = ReadinessResult(
                    "absent",
                    "",
                    self.adb_path,
                    "stopped",
                    "start_confirmation_required",
                    "模拟器未启动，请在设备设置中确认启动已绑定的实例。",
                )
                raise SessionFailure(self.last, self.last.message)
            # Explicit launch consent is never reused for a full restart.
            return self._wait_ready(
                deadline,
                frame_probe=frame_probe,
                prepare_target=prepare_target,
            )
        if observation.instance_state == "stopped":
            return self._start_stopped(
                observation, deadline, frame_probe, prepare_target
            )

        # 连接故障预留关停、启动和重连所需的动作。截图故障留到下一轮复核。
        restartable = (
            observation.instance_state in {"running", "starting"}
            and self.can_restart_instance()
            and observation.code not in FRAME_WAIT_CODES
        )
        local_actions = (
            max(1, self.policy.attempts - 2)
            if restartable and self.policy.attempts
            else self.policy.attempts
        )
        for _ in range(local_actions):
            if observation.code not in DISPLAY_WAIT_CODES:
                self._reconnect_endpoint(observation, deadline)
            observation = self._wait_local(
                deadline, frame_probe=frame_probe, prepare_target=prepare_target
            )
            if observation.state == "ready":
                return observation
        if restartable and self._startup_protected():
            observation = self._wait_for_startup(deadline, frame_probe, prepare_target)
            if observation.state == "ready":
                return observation
        if observation.instance_state == "stopped":
            return self._start_stopped(
                observation, deadline, frame_probe, prepare_target
            )
        if observation.code in FRAME_WAIT_CODES:
            raise FrameRecoveryExhausted(observation, self._restart_binding())
        if restartable and observation.instance_state in {"running", "starting"}:
            self._restart_instance(deadline, stop=True)
            return self._wait_ready(
                deadline,
                frame_probe=frame_probe,
                prepare_target=prepare_target,
            )
        raise SessionFailure(
            observation,
            "设备未能就绪："
            f"{_one_line(observation.message) or observation.code or '恢复次数预算已耗尽'}",
        )

    def _reconnect_endpoint(self, observation, deadline):
        nox_starting = (
            self.profile.preset_id == "windows.nox"
            and observation.instance_state == "starting"
        )
        if (observation.serial or nox_starting) and observation.code not in {
            "transport_probe_failed",
            "manager_timeout",
        }:
            self._action(
                lambda timeout: self.adb.recover(
                    self.adb_path, observation.serial, timeout
                ),
                deadline,
                required=False,
            )
        else:
            # 尚无明确端点时只等待，仍计入本轮重试次数。
            self._action(lambda timeout: True, deadline)

    def _start_stopped(self, observation, deadline, frame_probe, prepare_target):
        if (
            self.profile.preset_id == "macos.mumu_pro"
            and not self.profile.topology_fingerprint
        ):
            raise SessionFailure(
                observation, "MuMu Pro 实例尚未启动，请在模拟器中手动启动后重试。"
            )
        logger.info(f"{self._format_human_observation(observation)}，正在启动模拟器...")
        self._action(self._launch, deadline, label="启动实例")
        return self._wait_ready(
            deadline,
            frame_probe=frame_probe,
            prepare_target=prepare_target,
        )

    def _await_stopped(self, deadline) -> bool:
        """Only the manager's own stopped state authorizes the paired launch."""
        until = min(deadline, self.clock.monotonic() + self.policy.shutdown_wait)
        logger.info(
            f"等待模拟器完全退出（最长等待 {self.policy.shutdown_wait:g} 秒）..."
        )
        while True:
            self._remaining(deadline)
            try:
                state = self.inspect_instance(
                    self.profile, self._remaining(deadline)
                ).state
            except (MowerExit, SessionFailure):
                raise
            except Exception as exc:
                # A transient unreadable state is not a confirmed stop: the
                # manager's own status is incomplete while the instance closes.
                state = "unknown"
                logger.debug(f"关停确认期间无法读取实例状态：{exc}")
            if state == "stopped":
                logger.info("模拟器已完全退出，准备启动")
                return True
            if self.clock.monotonic() >= until:
                logger.warning(
                    f"等待模拟器退出超时（{self.policy.shutdown_wait:g} 秒未响应）"
                )
                return False
            self.clock.sleep(
                min(self.policy.poll_interval, until - self.clock.monotonic())
            )

    def _launch(self, timeout):
        # Record issuance even if the manager's acknowledgement is uncertain.
        self._launched_at = self.clock.monotonic()
        self._boot_pending = True
        return self.simulator.start(self.profile, timeout)

    def _wait_local(
        self, deadline, *, until=None, frame_probe=None, prepare_target=None
    ):
        if until is None:
            until = self.clock.monotonic() + self.policy.local_wait
        until = min(deadline, until)
        while True:
            observation = self.observe(
                deadline, frame_probe=frame_probe, prepare_target=prepare_target
            )
            self._check_observation(observation)
            if observation.state == "ready" or (
                observation.code != "manager_timeout"
                and self.clock.monotonic() >= until
            ):
                return observation
            # A query timeout does not confirm that the reconnect failed.
            # Keep observing within the transaction before another action.
            wait_until = deadline if observation.code == "manager_timeout" else until
            self.clock.sleep(
                min(self.policy.poll_interval, self._remaining(wait_until))
            )

    def _check_observation(self, observation):
        if (
            observation.code
            and observation.code != "transport_probe_failed"
            and observation.code not in RETRYABLE_WAIT_CODES
        ):
            raise SessionFailure(observation, observation.message or observation.code)

    def _action(self, operation, deadline, *, required=True, label="重连设备"):
        self._remaining(deadline)
        if self.actions >= self.policy.attempts:
            raise SessionFailure(self.last, "设备恢复次数预算已耗尽")
        self.actions += 1
        # Attempt counters and budgets are diagnostics. The user-visible flow
        # names each state change once, never per retry.
        logger.debug(f"设备恢复动作 {self.actions}/{self.policy.attempts}：{label}")
        try:
            with device_io_budget(lambda: self._remaining(deadline)):
                succeeded = operation(self._remaining(deadline))
        except (MowerExit, SessionFailure):
            raise
        except InstanceBindingError as exc:
            self.last = ReadinessResult(
                "offline", "", self.adb_path, code=exc.code, message=str(exc)
            )
            raise SessionFailure(self.last, str(exc)) from exc
        except SharedADBError as exc:
            if getattr(exc, "cleanup_failed", False):
                raise
            logger.error(f"设备恢复动作失败（ADB 服务）：{exc}")
            self.last = ReadinessResult(
                "offline",
                self.last.serial,
                self.adb_path,
                code="adb_server_unavailable",
                message=str(exc),
            )
            raise SessionFailure(self.last, str(exc)) from exc
        except Exception as exc:
            logger.warning(f"设备恢复动作出错：{exc}")
            if required:
                raise SessionFailure(self.last, f"设备恢复命令失败：{exc}") from exc
            succeeded = False
        self._remaining(deadline)
        logger.debug(
            f"设备恢复动作 {self.actions}/{self.policy.attempts} 结果：{succeeded}"
        )
        if required and not succeeded:
            raise SessionFailure(self.last, "设备恢复命令失败")
        return succeeded

    def _wait_ready(self, deadline, *, frame_probe=None, prepare_target=None):
        connected = set()
        while True:
            try:
                observation = self.observe(
                    deadline, frame_probe=frame_probe, prepare_target=prepare_target
                )
                self._check_observation(observation)
                if observation.state == "ready":
                    return observation
                if (
                    (
                        observation.serial
                        or (
                            self.profile.preset_id == "windows.nox"
                            and observation.instance_state == "starting"
                        )
                    )
                    and observation.state != "booting"
                    and observation.serial not in connected
                    and self.actions < self.policy.attempts
                ):
                    recovered = self._action(
                        lambda timeout: self.adb.recover(
                            self.adb_path, observation.serial, timeout
                        ),
                        deadline,
                        required=False,
                    )
                    if recovered:
                        connected.add(observation.serial)
                    else:
                        observation = self._wait_local(
                            deadline,
                            frame_probe=frame_probe,
                            prepare_target=prepare_target,
                        )
                        if observation.state == "ready":
                            return observation
                self.clock.sleep(
                    min(self.policy.poll_interval, self._remaining(deadline))
                )
            except RecoveryDeadlineExpired as exc:
                # The reason the target never became ready is the verdict the
                # user has to act on; a bare budget message hides it.
                if exc.observation.code in FRAME_WAIT_CODES:
                    raise
                raise self._not_ready_failure(exc) from exc

    def _not_ready_failure(self, exc):
        # The reason the target never became ready is the verdict the user has
        # to act on. A state that carries no message still carries a sentence.
        detail = (
            _one_line(self.last.message)
            or self.last.code
            or self._format_human_observation(self.last)
        )
        if not detail:
            return exc
        code = f"（{self.last.code}）" if self.last.code else ""
        return SessionFailure(self.last, f"{exc}；最后一次观察：{detail}{code}")
