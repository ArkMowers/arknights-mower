from __future__ import annotations

import atexit
import json
import os
import re
import subprocess
import time
import weakref
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta
from functools import cached_property
from math import isfinite
from threading import Event, Lock, RLock
from typing import NamedTuple, Optional

import cv2

from arknights_mower import __system__
from arknights_mower.utils import config
from arknights_mower.utils.config.conf import DEFAULT_LAUNCH_COMMAND
from arknights_mower.utils.config.device_profile import capture_compatibility_error
from arknights_mower.utils.csleep import MowerExit, cancellation_scope, csleep
from arknights_mower.utils.device.adb_client.core import Client as ADBClient
from arknights_mower.utils.device.adb_client.focus import FocusDiagnostics, FocusQuery
from arknights_mower.utils.device.adb_client.server import guard_adb
from arknights_mower.utils.device.capture_time import CaptureRequest, with_capture_time
from arknights_mower.utils.device.droidcast import DroidCastSession
from arknights_mower.utils.device.game_exit import report_game_exit
from arknights_mower.utils.device.io_budget import (
    budget_sleep,
    device_io_budget,
    io_timeout,
)
from arknights_mower.utils.device.ldplayer_capture import LDCaptureSession
from arknights_mower.utils.device.maatouch import MaaTouch
from arknights_mower.utils.device.manager_io import run_command
from arknights_mower.utils.device.mumu12ipc.capture import MuMuCaptureSession
from arknights_mower.utils.device.mumu12ipc.input import MuMuInputSession as MuMu12IPC
from arknights_mower.utils.device.mumu_app import (
    MuMuApp,
    can_restore_mumu_game,
    mumu_game_has_input_focus,
    mumu_restore_candidate,
    read_mumu_window,
)
from arknights_mower.utils.device.mumu_popup import (
    MUMU_UI_DUMP_COMMAND,
    UI_DUMP_COMMAND,
    UIHierarchyError,
    is_mumu_launcher,
    startup_ad_close_point,
)
from arknights_mower.utils.device.recovery import (
    DeviceRecoveryError,
    DeviceStartupCleanupError,
    UIUnresponsiveError,
    recover_connection,
)
from arknights_mower.utils.device.scrcpy import Scrcpy
from arknights_mower.utils.device.screenshot import ADBCaptureSession
from arknights_mower.utils.device.screenshot_backend import (
    ScreenshotFailure,
    ScreenshotSession,
    validate_frame,
)
from arknights_mower.utils.device.system_ui import (
    system_ui_error_close_point,
    wallpaper_color_state,
)
from arknights_mower.utils.device.touch_backend import TouchFailure, touch_backends
from arknights_mower.utils.image import bytes2img
from arknights_mower.utils.log import (
    logger,
    save_screenshot_frame,
)
from arknights_mower.utils.operation_timing import timed_step


class _PreparedTouch(NamedTuple):
    points: list[tuple[int, int]]
    durations: list[int]
    up_wait: int
    display_frames: tuple[int, int, int] | None


class Device:
    """Android Device"""

    _last_game_focus = None

    class Control:
        """Android Device Control"""

        def __init__(
            self, device: Device, client: ADBClient = None, touch_device: str = None
        ) -> None:
            self.device = device
            self.owner_pid = os.getpid()
            self.maatouch = None
            self.mumu12IPC = None
            self.scrcpy = None
            self._close_lock = Lock()
            self._close_error = None
            self._interrupted = False
            self.profile = device.profile.model_copy(deep=True)
            backend = self.profile.touch_backend
            try:
                capability = next(
                    item
                    for item in touch_backends(self.profile, __system__)
                    if item["backend"] == backend
                )
                if not capability["available"]:
                    raise ValueError(capability["reason"])
                if backend == "mumu_ipc":
                    self.mumu12IPC = MuMu12IPC(device)
                elif backend == "maatouch":
                    self.maatouch = MaaTouch(client)
                else:
                    self.scrcpy = Scrcpy(client)
            except MowerExit:
                raise
            except Exception as exc:
                raise TouchFailure(self.profile, __system__, exc) from exc

        def close(self):
            if self.owner_pid != os.getpid():
                return
            with self._close_lock:
                if self._close_error is not None:
                    raise self._close_error

                errors = []
                resources = (
                    (self.scrcpy, "stop"),
                    (self.maatouch, "close"),
                    (self.mumu12IPC, "disconnect"),
                )
                self.scrcpy = self.maatouch = self.mumu12IPC = None
                for resource, method in resources:
                    if resource is not None:
                        try:
                            getattr(resource, method)()
                        except Exception as exc:
                            errors.append(exc)
                if errors:
                    for error in errors[1:]:
                        errors[0].add_note(str(error))
                    self._close_error = errors[0]
                    self._close_error.cleanup_failed = True
                    raise self._close_error

        def interrupt(self):
            if self.owner_pid != os.getpid():
                return
            with self._close_lock:
                if self._interrupted:
                    return
                self._interrupted = True
                helpers = self.scrcpy, self.maatouch, self.mumu12IPC
            errors = []
            for helper in helpers:
                if interrupt := getattr(helper, "interrupt", None):
                    try:
                        interrupt()
                    except Exception as exc:
                        errors.append(exc)
            if errors:
                for error in errors[1:]:
                    errors[0].add_note(str(error))
                raise errors[0]

        def tap(self, point: tuple[int, int], *, display_frames=None) -> None:
            if self.mumu12IPC:
                self.mumu12IPC.tap(point[0], point[1])
            elif self.maatouch:
                self.maatouch.tap([point], display_frames)
            elif self.scrcpy:
                self.scrcpy.tap(point[0], point[1])

            else:
                raise NotImplementedError

        def input_alive(self) -> bool:
            if self.scrcpy is not None:
                probe = getattr(self.scrcpy, "check_control_alive", None)
                return probe() if probe is not None else True
            return self.maatouch is not None or self.mumu12IPC is not None

        def swipe(
            self,
            start: tuple[int, int],
            end: tuple[int, int],
            duration: int,
            *,
            display_frames=None,
        ) -> None:
            if self.mumu12IPC:
                self.mumu12IPC.swipe(
                    start[0], start[1], end[0], end[1], duration=duration / 1000
                )
            elif self.maatouch:
                self.maatouch.swipe([start, end], display_frames, duration=duration)
            elif self.scrcpy:
                self.scrcpy.swipe(start[0], start[1], end[0], end[1], duration / 1000)

            else:
                raise NotImplementedError

        def swipe_ext(
            self,
            points: list[tuple[int, int]],
            durations: list[int],
            up_wait: int,
            *,
            display_frames=None,
            before_release=None,
        ) -> None:
            if self.mumu12IPC:
                total = len(durations)
                for idx, (S, E, D) in enumerate(
                    zip(points[:-1], points[1:], durations)
                ):
                    self.mumu12IPC.swipe(
                        S[0],
                        S[1],
                        E[0],
                        E[1],
                        D / 1000,
                        fall=idx == 0,
                        lift=idx == total - 1,
                        interval=up_wait / 1000 if idx == total - 1 else 0,
                        **(
                            {"before_release": before_release}
                            if before_release is not None and idx == total - 1
                            else {}
                        ),
                    )
            elif self.maatouch:
                self.maatouch.swipe(
                    points,
                    display_frames,
                    duration=durations,
                    up_wait=up_wait,
                    **(
                        {"before_release": before_release}
                        if before_release is not None
                        else {}
                    ),
                )
            elif self.scrcpy:
                sender = getattr(self.scrcpy, "control", None)
                with getattr(sender, "input_operation", nullcontext)():
                    total = len(durations)
                    for index, (start, end, duration) in enumerate(
                        zip(points[:-1], points[1:], durations)
                    ):
                        self.scrcpy.swipe(
                            start[0],
                            start[1],
                            end[0],
                            end[1],
                            duration / 1000,
                            up_wait / 1000 if index == total - 1 else 0,
                            fall=index == 0,
                            lift=index == total - 1,
                            **(
                                {"before_release": before_release}
                                if before_release is not None and index == total - 1
                                else {}
                            ),
                        )
            else:
                raise NotImplementedError

    def __init__(
        self,
        device_id: str = None,
        connect: str = None,
        touch_device: str = None,
        *,
        wait_for_device: bool = True,
        adb_bin: str = None,
        strict_target: bool = False,
        profile=None,
    ) -> None:
        if strict_target and (not device_id or not device_id.strip()):
            raise ValueError("设备 serial 不能为空")
        self.device_id = device_id
        self.adb_bin = adb_bin
        self.strict_target = strict_target
        self._profile = profile.model_copy(deep=True) if profile is not None else None
        self.connect = connect
        self.touch_device = touch_device
        self.client = None
        self.control = None
        self.owner_pid = os.getpid()
        self._screenshot_owner = object()
        self._resource_lock = RLock()
        self._interrupted = Event()
        self._close_error = None
        self._pending_cleanup = []
        self._interrupt_error = None
        self._recovery_active = False
        self._recovery_error = None
        self._adb_capture = None
        try:
            self.start(wait_for_device=wait_for_device)
        except Exception as exc:
            if self._pending_cleanup:
                raise DeviceStartupCleanupError(self, exc) from exc
            self.close()
            raise

    @property
    def profile(self):
        return getattr(self, "_profile", None) or config.conf.device

    @property
    def game_package(self):
        profile = getattr(self, "_profile", None)
        return profile.game_package if profile is not None else config.conf.APPNAME

    @classmethod
    def create(cls, *, connection_retries: int = 3) -> Device:
        """Legacy construction permits bounded local attempts only."""
        return recover_connection(
            lambda *, wait_for_device: cls(wait_for_device=wait_for_device),
            first_attempts=connection_retries,
            wait_for_device=connection_retries > 1,
        )

    @contextmanager
    def _recovery_scope(self):
        self._check_open()
        if config.stop_mower.is_set() or (
            getattr(self, "_interrupted", None) is not None
            and self._interrupted.is_set()
        ):
            raise MowerExit
        # 某些业务层会捕获 Exception；同一设备恢复耗尽后不能被它们重新开启恢复。
        if error := getattr(self, "_recovery_error", None):
            raise error
        previous = getattr(self, "_recovery_active", False)
        self._recovery_active = True
        try:
            yield
        except DeviceRecoveryError as e:
            self._recovery_error = e
            raise
        finally:
            self._recovery_active = previous

    def _check_open(self):
        owner = getattr(self, "owner_pid", os.getpid())
        interrupted = getattr(self, "_interrupted", None)
        if owner != os.getpid() or (interrupted is not None and interrupted.is_set()):
            raise MowerExit("设备会话已关闭或所有权不匹配")
        if error := getattr(self, "_close_error", None):
            raise error

    def _stop_control(self):
        control = getattr(self, "control", None)
        if control is None:
            return
        control.close()
        # Keep cleanup visible to a concurrent rebind until it has completed.
        # A failed cleanup also remains latched and cannot authorize replacement.
        if self.control is control:
            self.control = None

    def interrupt_input(self):
        """Unblock an owned input process before application close takes its lock."""
        self._stop_control()

    def interrupt_io(self):
        """Cancel I/O; retain helper ownership for cleanup after restoration."""
        if getattr(self, "owner_pid", None) != os.getpid():
            return
        with self._resource_lock:
            if self._interrupted.is_set():
                return
            self._interrupted.set()
            self._adb_capture = None
            resources = (
                (self.control, "interrupt"),
                (getattr(self, "_mumu_capture", None), "interrupt"),
                (getattr(self, "_ld_capture", None), "interrupt"),
                (getattr(self, "_droidcast", None), "interrupt"),
                (self.client, "interrupt_io"),
            )
        errors = []
        for resource, method in resources:
            if interrupt := getattr(resource, method, None):
                try:
                    interrupt()
                except Exception as exc:
                    errors.append(exc)
        if errors:
            for error in errors[1:]:
                errors[0].add_note(str(error))
            self._interrupt_error = errors[0]
            raise errors[0]

    def _connect_once(
        self, *, wait_for_device: bool = True, standard_capture=False
    ) -> None:
        """一次完整连接：先确认 ADB 在线，再初始化截图和触控，各执行一次。"""
        with self._recovery_scope():
            try:
                self.close()
                # 连接中途失败也可能留下需要在退出时重试清理的资源。
                atexit.register(self._close_helpers)
                if self.client is None:
                    options = {"wait_for_device": wait_for_device}
                    if getattr(self, "strict_target", False):
                        options.update(adb_bin=self.adb_bin, strict_target=True)
                    self.client = ADBClient(self.device_id, self.connect, **options)
                else:
                    self.client.reconnect(wait_for_device=wait_for_device)
                self._focus_diagnostics = FocusDiagnostics()
                self.device_id = self.client.device_id
                if not self.check_resolution():
                    raise MowerExit
                if config.conf.droidcast.enable and not standard_capture:
                    try:
                        if not self.start_droidcast():
                            raise ConnectionError("DroidCast启动失败")
                    except Exception as exc:
                        if getattr(self, "strict_target", False):
                            raise ScreenshotFailure(
                                config.conf.device, __system__, exc
                            ) from exc
                        raise
                if self.control is None:
                    self.control = Device.Control(self, self.client)
                self._check_open()
            except Exception as exc:
                if (
                    isinstance(exc, TouchFailure)
                    and exc.cleanup_failed
                    and self.control is None
                ):
                    # The failed control constructor never handed us its helper.
                    self._unowned_cleanup_error = exc
                self.close()
                raise

    def start(self, *, wait_for_device: bool = True) -> None:
        self._connect_once(wait_for_device=wait_for_device)

    def rebind_target(
        self, serial: str, adb_path: str, *, game_package=None, standard_capture=False
    ) -> None:
        """Rebuild this handle only after its application verified the endpoint."""
        self._check_open()
        if not serial.strip():
            raise ValueError("设备 serial 不能为空")
        if getattr(getattr(self, "_recovery_error", None), "cleanup_failed", False):
            raise self._recovery_error
        self.close()
        self._recovery_error = None
        self.control = None
        self.client = None
        self.device_id = serial
        self.adb_bin = adb_path
        self._profile = self.profile.model_copy(
            update={
                "last_serial": serial,
                "adb_path": adb_path,
                "game_package": game_package or self.game_package,
            }
        )
        self.strict_target = True
        self._connect_once(wait_for_device=False, standard_capture=standard_capture)

    def run(self, cmd: str) -> Optional[bytes]:
        return self.recover(lambda: self.client.run(cmd))

    def _read_ui_hierarchy(self, *, command: str = UI_DUMP_COMMAND) -> bytes:
        return self.recover(lambda: self.client.cmd(["shell", command]))

    def check_ui_responsive(self) -> None:
        if MuMuApp.selected(self.profile):
            # 全局按键只能探测当前置顶的应用。
            return
        self.recover(self._probe_ui_responsive)
        control = getattr(self, "session_control", None)
        confirm = getattr(control, "confirm_ui_responsive", None)
        if confirm is not None:
            confirm()

    def _probe_ui_responsive(self) -> None:
        def run(command, seconds):
            csleep(0)
            if io_timeout(seconds) < seconds:
                raise DeviceRecoveryError("剩余设备预算不足，尚未确认 Android 输入响应")
            deadline = time.monotonic() + seconds

            def remaining():
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError("Android 输入响应检查超时")
                return left

            with device_io_budget(remaining):
                return self.client.run(command)

        try:
            for attempt in range(2):
                try:
                    output = run("input keyevent 0", 3)
                except TimeoutError as exc:
                    if getattr(exc, "input_not_sent", False):
                        raise DeviceRecoveryError(
                            "输入检查命令尚未发送，不能据此重启模拟器"
                        ) from exc
                    stalled = True
                else:
                    text = (output or b"").decode("utf8", "replace").lower()
                    stalled = "injection failed" in text or "failed to inject" in text
                    if text.strip() and not stalled:
                        raise DeviceRecoveryError(
                            "Android 输入响应检查未成功，尚未确认设备卡死"
                        )
                csleep(0)
                io_timeout(0)
                if not stalled:
                    return
                if (run("echo mower-ui-probe", 1) or b"").strip() != b"mower-ui-probe":
                    raise DeviceRecoveryError("ADB 响应尚未确认，不能据此重启模拟器")
            raise UIUnresponsiveError("ADB 正常但 Android 输入分发连续失败")
        except (MowerExit, DeviceRecoveryError):
            raise
        except Exception as exc:
            raise DeviceRecoveryError("无法确认 Android 输入响应") from exc

    def launch(self) -> None:
        """launch the application"""
        logger.info("明日方舟，启动！")

        if MuMuApp.selected(self.profile):
            self.bring_to_foreground()
            return

        launch_conf = config.conf.tap_to_launch_game
        mode = launch_conf.mode or ("tap" if launch_conf.enable else "adb")

        if mode == "tap":
            focus = self.current_focus()
            if focus.startswith(self.game_package + "/"):
                return
            if is_mumu_launcher(focus):
                if self.recover(lambda: self._prepare_mumu_tap_launch(focus)):
                    return
                focus = self.current_focus()
                if focus.startswith(self.game_package + "/"):
                    return
                if not is_mumu_launcher(focus):
                    raise DeviceRecoveryError(
                        "MuMu 广告检查后的前台已变化，尚未点击游戏图标"
                    )
            self._input_once(
                lambda: self.client.run(f"input tap {launch_conf.x} {launch_conf.y}"),
                transport="adb",
            )
        elif mode == "custom":
            command = launch_conf.command or DEFAULT_LAUNCH_COMMAND
            command = command.replace("{package}", self.game_package).replace(
                "{activity}", config.APP_ACTIVITY_NAME
            )
            logger.info("执行自定义启动命令")
            self.run(command)
        else:
            self.run(f"am start -n {self.game_package}/{config.APP_ACTIVITY_NAME}")

    def _prepare_mumu_tap_launch(self, focus: str) -> bool:
        """Prepare an icon tap, or return True after confirming the game foreground."""
        if not is_mumu_launcher(focus):
            return False
        deadline = time.monotonic() + 10

        def remaining():
            seconds = deadline - time.monotonic()
            if seconds <= 0:
                raise DeviceRecoveryError("MuMu 广告检查超时，尚未继续游戏操作")
            return seconds

        def close_point():
            try:
                data = self._read_ui_hierarchy(command=MUMU_UI_DUMP_COMMAND)
            except (MowerExit, DeviceRecoveryError):
                raise
            except Exception as exc:
                if getattr(exc, "cleanup_failed", False):
                    raise
                logger.warning(
                    "MuMu 控件采集命令失败（退出码 %s），输出：%r",
                    getattr(exc, "returncode", "未知"),
                    (getattr(exc, "output", None) or b"")[:2048],
                )
                raise UIHierarchyError("MuMu 控件采集命令失败") from exc
            try:
                return startup_ad_close_point(data)
            except UIHierarchyError:
                raise
            except ValueError as exc:
                raise DeviceRecoveryError(str(exc)) from exc

        try:
            with device_io_budget(remaining):
                try:
                    point = close_point()
                    if point is None:
                        return False
                    if config.stop_mower.is_set():
                        raise MowerExit
                    if not is_mumu_launcher(self.current_focus()):
                        raise DeviceRecoveryError(
                            "MuMu 广告检查期间前台已变化，尚未发送关闭点击"
                        )
                    logger.info("关闭已确认的 MuMu 桌面广告")
                    self._input_once(
                        lambda: self.client.run(f"input tap {point[0]} {point[1]}"),
                        transport="adb",
                    )
                    focus = self.current_focus()
                    if focus.startswith(self.game_package + "/"):
                        return True
                    if not is_mumu_launcher(focus):
                        raise DeviceRecoveryError(
                            "MuMu 广告关闭后的前台已变化，尚未继续游戏操作"
                        )
                    if close_point() is not None:
                        raise DeviceRecoveryError(
                            "MuMu 广告关闭后仍然显示，尚未继续游戏操作"
                        )
                    return False
                except UIHierarchyError as exc:
                    self._check_open()
                    csleep(0)
                    if config.stop_mower.is_set():
                        raise MowerExit
                    focus = self.current_focus()
                    if focus.startswith(self.game_package + "/"):
                        return True
                    if not is_mumu_launcher(focus):
                        raise DeviceRecoveryError(
                            "MuMu 控件读取失败后的前台已变化，尚未启动游戏"
                        ) from exc
                    raise DeviceRecoveryError(
                        "MuMu 控件读取失败，尚未确认广告状态，未继续游戏操作"
                    ) from exc
        except (MowerExit, DeviceRecoveryError):
            raise
        except Exception as exc:
            raise DeviceRecoveryError(
                "MuMu 广告状态检查失败，尚未继续游戏操作"
            ) from exc

    def exit(self) -> None:
        """exit the application"""
        import traceback

        logger.info("退出游戏")
        logger.debug("device.exit 调用来源:\n" + "".join(traceback.format_stack()[:-1]))
        self._stop_game(self.run)

    def _stop_game(self, run):
        self._last_game_focus = None
        if app := MuMuApp.selected(self.profile):
            app.stop(run)
        else:
            run(f"am force-stop {self.game_package}")

    def exit_after_task_stop(self) -> None:
        """停止大型任务后关闭当前游戏，不重连或重新启动设备。"""
        self._check_open()
        deadline = time.monotonic() + 5

        def remaining():
            seconds = deadline - time.monotonic()
            if seconds <= 0:
                raise TimeoutError("停止大型任务后关闭游戏超时")
            return seconds

        with cancellation_scope(lambda: False), device_io_budget(remaining):
            logger.info("大型任务已停止，立即退出游戏")
            self._stop_game(self.client.run)

    def return_home(self) -> None:
        """按 Android Home 键返回设备桌面。"""
        if MuMuApp.selected(self.profile):
            return
        logger.info("返回设备桌面")
        self.send_keyevent(3)

    def send_keyevent(self, keycode: int) -> None:
        """send a key event"""
        logger.debug(f"keyevent: {keycode}")
        if keycode == 4 and self.profile.touch_backend == "mumu_ipc":
            # Android BACK (4) maps to MuMu's native BACK (1) in back().
            self._input_once(lambda: self.control.mumu12IPC.back())
            return
        self._require_global_input()
        command = f"input keyevent {keycode}"
        self._input_once(lambda: self.client.run(command), transport="adb")

    def _require_global_input(self):
        if MuMuApp.selected(self.profile):
            raise DeviceRecoveryError(
                "当前输入方式无法指定 MuMu 应用分身，未发送输入。"
            )

    def motion_events(self, kind, points):
        """Send Android pointer events on the current device while a drag is held."""
        self._require_global_input()
        if kind not in {"DOWN", "MOVE", "UP"} or not points:
            raise ValueError("无效的触控事件")
        command = "; ".join(
            f"input motionevent {kind} {int(x)} {int(y)}" for x, y in points
        )
        self._input_once(lambda: self.client.run(command), transport="adb")

    def send_text(self, text: str) -> None:
        """send a text"""
        self._require_global_input()
        logger.debug(f"text: {repr(text)}")
        text = text.replace('"', '\\"')
        command = f'input text "{text}"'
        self._input_once(lambda: self.client.run(command), transport="adb")

    def is_app_running_in_background(self) -> bool:
        """判断是否沿用已有游戏的前台恢复路径。"""
        try:
            package = self.game_package
            output = self.run(f"ps -A | grep {package} | grep -v grep")
            # 主进程退出后，推送等辅助进程仍可能存活。
            main_process = package.encode()
            return any(
                line.split()[-1] == main_process
                for line in output.splitlines()
                if line.strip()
            )
        except (MowerExit, DeviceRecoveryError):
            raise
        except Exception as e:
            self._last_game_focus = None
            logger.debug(f"检查应用是否在后台运行时出错：{e}")
            return False

    def bring_to_foreground(self):
        if app := MuMuApp.selected(self.profile):
            app.launch(self.run, config.APP_ACTIVITY_NAME)
            return
        self.run(f"am start -n {self.game_package}/{config.APP_ACTIVITY_NAME}")

    def start_droidcast(self) -> bool:
        with getattr(self, "_resource_lock", nullcontext()):
            self._check_open()
            capture = getattr(self, "_droidcast", None)
            if capture is None:
                capture = DroidCastSession(
                    self.client.adb_bin,
                    self.device_id,
                    rotate=config.conf.droidcast.rotate,
                )
                self._droidcast = capture
        capture.start(install=True)
        if (
            getattr(self, "_interrupted", None) is not None
            and self._interrupted.is_set()
        ):
            capture.interrupt()
            self._check_open()
        return True

    def capture_frame(self):
        """One acquisition; the application owns retries and frame validation."""
        self._check_open()
        backend = self.profile.screenshot_backend
        if reason := capture_compatibility_error(
            self.profile.preset_id, backend, __system__
        ):
            raise ValueError(reason)
        if backend == "ld_native":
            with getattr(self, "_resource_lock", nullcontext()):
                self._check_open()
                if getattr(self, "_ld_capture", None) is None:
                    self._ld_capture = LDCaptureSession(
                        self.profile, self.client.adb_bin, self.device_id
                    )
                capture = self._ld_capture
            return validate_frame(capture.capture_frame())
        if backend == "mumu_ipc":
            with getattr(self, "_resource_lock", nullcontext()):
                self._check_open()
                if getattr(self, "_mumu_capture", None) is None:
                    self._mumu_capture = MuMuCaptureSession(self.profile)
                capture = self._mumu_capture
            return validate_frame(capture.capture_frame())
        if backend == "adb_gzip":
            return self._capture_adb_frame()
        if backend == "droidcast":
            if getattr(self, "_droidcast", None) is None:
                self.start_droidcast()
            return validate_frame(self._droidcast.capture_frame())
        if backend == "custom":
            from arknights_mower.utils.device.preflight_io import custom_capture_argv

            argv = custom_capture_argv(
                config.conf.custom_screenshot.command,
                self.client.adb_bin,
                self.device_id,
            )
            timeout = io_timeout(10)
            if argv[0] == self.client.adb_bin:
                timeout = guard_adb(argv[0], timeout=timeout, run=run_command)
            request = CaptureRequest()
            data = run_command(
                argv,
                before_spawn=request.start,
                stdout=subprocess.PIPE,
                check=True,
                timeout=timeout,
                stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW
                if __system__ == "windows"
                else 0,
            ).stdout
            return request.received(bytes2img(data))
        raise ValueError(f"不支持的截图后端：{backend}")

    def standard_frame(self):
        """The plain ADB screencap used for degradation, on the same target."""
        self._check_open()
        return self._capture_adb_frame()

    def _capture_adb_frame(self):
        with getattr(self, "_resource_lock", nullcontext()):
            self._check_open()
            capture = getattr(self, "_adb_capture", None)
            if (
                capture is None
                or capture.serial != self.device_id
                or capture.adb_path != self.client.adb_bin
            ):
                capture = self._adb_capture = ADBCaptureSession(
                    self.client.adb_bin, self.device_id
                )
        return capture.capture_frame()

    def rebuild_screenshot(self):
        """Release/recreate only resources belonging to the selected capture."""
        self._check_open()
        self._adb_capture = None
        backend = self.profile.screenshot_backend
        if backend == "ld_native":
            capture = getattr(self, "_ld_capture", None)
            if capture is not None:
                capture.close()
                self._ld_capture = None
        if backend == "mumu_ipc":
            capture = getattr(self, "_mumu_capture", None)
            if capture is not None:
                capture.close()
                self._mumu_capture = None
        elif backend == "droidcast":
            self.start_droidcast()
        # ADB and custom captures own only the bounded per-call connection or
        # process. A new acquisition naturally creates their next resource.

    @with_capture_time
    def screencap(self, *, recover=True):
        """Return current RGB/gray frames; persistence owns JPEG encoding."""
        from arknights_mower.utils.performance import effective_performance_profile

        start_time = datetime.now()
        screenshot_interval = config.conf.screenshot_interval
        if getattr(config.conf, "performance_mode", None) == "auto":
            screenshot_interval = effective_performance_profile(
                config.conf, config.screenshot_avg, config.screenshot_count
            ).screenshot_interval
        min_time = config.screenshot_time + timedelta(milliseconds=screenshot_interval)
        delta = (min_time - start_time).total_seconds()
        if delta > 0:
            if recover:
                time.sleep(io_timeout(delta))
                io_timeout(0)
            else:
                budget_sleep(delta)
            start_time = min_time

        capture_owner = getattr(self, "_screenshot_owner", None)
        try:
            configuration_ref = weakref.ref(config.conf)
        except TypeError:
            configuration_ref = None
        capture_started_at = time.monotonic()
        capture_wall_ns = time.time_ns()
        if not recover:
            # 手指仍按下时只读当前后端一次，禁止恢复或重建输入资源。
            budget_sleep(0)
            try:
                control = getattr(self, "session_control", None)
                img = validate_frame(
                    control.capture_once()
                    if control is not None
                    else self.capture_frame()
                )
            except (MowerExit, DeviceRecoveryError):
                raise
            except Exception as exc:
                raise ScreenshotFailure(self.profile, __system__, exc) from exc
        elif control := getattr(self, "session_control", None):
            img = control.capture().unwrap()
        elif (
            hasattr(self, "control")
            and hasattr(self.control, "mumu12IPC")
            and hasattr(self.control.mumu12IPC, "capture_display")
        ):
            img = self.control.mumu12IPC.capture_display()
        else:
            if not hasattr(self, "_screenshot"):
                self._screenshot = ScreenshotSession(config.conf.device, __system__)
            img = self._screenshot.capture(
                self.capture_frame, self.rebuild_screenshot, lambda: None
            )
        gray = cv2.cvtColor(img, cv2.COLOR_RGB2GRAY)

        stop_time = datetime.now()
        config.screenshot_time = stop_time
        interval = (stop_time - start_time).total_seconds() * 1000
        if config.screenshot_avg is None:
            config.screenshot_avg = interval
        else:
            config.screenshot_avg = config.screenshot_avg * 0.9 + interval * 0.1
        config.screenshot_count += 1
        if config.screenshot_count % 100 == 0:
            logger.debug(
                f"截图用时{interval:.0f}ms 平均用时{config.screenshot_avg:.0f}ms"
            )

        save_screenshot_frame(
            img,
            capture_ms=interval,
            capture_owner=capture_owner,
            configuration_ref=configuration_ref,
            capture_started_at=capture_started_at,
            capture_wall_ns=capture_wall_ns,
        )
        # 恢复探针也会截图，只有交给识别器的画面能确定下一次手势的显示屏。
        request = CaptureRequest.for_frame(img)
        if request is not None and request.display_id is not None:
            self._mumu_frame = request
        return None, img, gray

    @cached_property
    def _focus_diagnostics(self) -> FocusDiagnostics:
        return FocusDiagnostics()

    @timed_step("adb_focus")
    def current_focus(self) -> str:
        """按指定的分身或当前获得焦点的显示屏读取窗口。"""
        diagnostics = self._focus_diagnostics
        if app := MuMuApp.selected(self.profile):
            return diagnostics.result("MuMu 应用", app.focus(self.run, diagnostics))
        if self.profile.preset_id == "windows.mumu12":
            game = f"{self.game_package}/{config.APP_ACTIVITY_NAME}"
            if mumu_game_has_input_focus(self.run, game, diagnostics):
                return diagnostics.result("输入焦点", game)
            command, source = FocusQuery.TOP_WINDOW, "置顶显示屏"
        else:
            command, source = FocusQuery.WINDOW, "当前窗口"
        output = diagnostics.decode(command, self.run(command))
        return diagnostics.result(source, self._window_focus(output, command))

    def _window_focus(self, output: str, query: FocusQuery = FocusQuery.WINDOW) -> str:
        display = top = None
        windows = []
        reason = None
        for line in output.splitlines():
            line = line.strip()
            if line.startswith("Display: mDisplayId="):
                display = line.partition("=")[2].partition(" ")[0]
            elif line.startswith("mTopFocusedDisplayId="):
                if top is not None:
                    reason = "重复的置顶显示屏字段"
                top = line.partition("=")[2]
            elif line.startswith("mCurrentFocus="):
                windows.append((display, line))
        if top is not None and display is not None:
            windows = [entry for entry in windows if entry[0] == top]
        if not windows:
            reason = reason or "未找到当前显示屏的焦点字段"
        windows = [entry for entry in windows if entry[1] != "mCurrentFocus=null"]
        if len(windows) > 1:
            reason = "存在多个焦点窗口"
        elif windows:
            line = windows[0][1]
            if not line.startswith("mCurrentFocus=Window{") or not line.endswith("}"):
                reason = "无法解析窗口记录"
        self._focus_diagnostics.record(query, reason, output)
        if reason is not None or not windows:
            return ""
        focus = windows[0][1].removesuffix("}")
        for marker in ("Application Not Responding: ", "Application Error: "):
            _, error_marker, package = focus.partition(marker)
            if error_marker:
                # 控件读取和关闭点击都没有指定显示屏，只能在唯一的默认屏上操作。
                if (
                    package == "com.android.systemui"
                    and self.profile.preset_id == "windows.mumu12"
                    and (
                        windows[0][0] != "0"
                        or output.count("Display: mDisplayId=") != 1
                        or output.count("mCurrentFocus=") != 1
                        or output.count("mTopFocusedDisplayId=") > 1
                    )
                ):
                    raise DeviceRecoveryError(
                        "无法确认 MuMu 只有默认显示屏，尚未发送系统界面错误弹窗的关闭点击"
                    )
                return error_marker + package
        return focus.split(" ")[-1]

    def display_frames(self) -> tuple[int, int, int]:
        """get display frames if in compatibility mode"""
        if not config.MNT_COMPATIBILITY_MODE:
            return None

        command = "dumpsys window | grep DisplayFrames"
        line = self.run(command).decode("utf8")
        """ eg. DisplayFrames w=1920 h=1080 r=3 """
        res = line.strip().replace("=", " ").split(" ")
        return int(res[2]), int(res[4]), int(res[6])

    def tap(self, point: tuple[int, int]) -> None:
        """tap"""
        logger.debug(f"tap: {point}")
        self._input_once(
            lambda prepared: self.control.tap(
                prepared.points[0], display_frames=prepared.display_frames
            ),
            prepare=lambda: self._prepare_touch([point]),
        )

    def swipe(
        self, start: tuple[int, int], end: tuple[int, int], duration: int = 100
    ) -> None:
        """swipe"""
        logger.debug(f"swipe: {start} -> {end}, duration={duration}")
        self._input_once(
            lambda prepared: self.control.swipe(
                prepared.points[0],
                prepared.points[1],
                prepared.durations[0],
                display_frames=prepared.display_frames,
            ),
            prepare=lambda: self._prepare_touch([start, end], [duration]),
        )

    def swipe_ext(
        self,
        points: list[tuple[int, int]],
        durations: list[int],
        up_wait: int = 200,
        *,
        capture=False,
    ):
        """swipe_ext"""
        logger.debug(
            f"swipe_ext: points={points}, durations={durations}, up_wait={up_wait}"
        )
        frame = None
        capture_error = None

        def observe():
            nonlocal frame, capture_error
            started = time.monotonic()
            try:
                hold = int(float(up_wait)) / 1000
                budget_sleep(min(0.1, hold))
                frame = self.screencap(recover=False)
                budget_sleep(max(0, hold - (time.monotonic() - started)))
            except BaseException as exc:
                # 抬手成功后单独传播截图错误，不将它当作输入投递未知。
                capture_error = exc

        self._input_once(
            lambda prepared: self.control.swipe_ext(
                prepared.points,
                prepared.durations,
                prepared.up_wait,
                display_frames=prepared.display_frames,
                **({"before_release": observe} if capture else {}),
            ),
            prepare=lambda: self._prepare_touch(points, durations, up_wait),
        )
        if capture_error is not None:
            raise capture_error
        return frame

    def _prepare_touch(self, points, durations=None, up_wait=0):
        prepared_points = []
        for point in points:
            horizontal, vertical = point
            coordinates = int(horizontal), int(vertical)
            if any(not -(2**31) <= value < 2**31 for value in coordinates):
                raise ValueError("输入坐标超出有效范围")
            prepared_points.append(coordinates)
        if not prepared_points or (
            durations is not None and len(durations) + 1 != len(points)
        ):
            raise ValueError("输入路径与时长数量不匹配")
        prepared_durations = [float(duration) for duration in durations or []]
        prepared_wait = float(up_wait)
        if any(
            not isfinite(value) or value < 0
            for value in [*prepared_durations, prepared_wait]
        ):
            raise ValueError("输入时长必须为有限非负数")
        frames = None
        if self.profile.touch_backend == "maatouch":
            try:
                frames = self.display_frames()
            except MowerExit:
                raise
            except Exception as exc:
                raise TouchFailure(
                    self.profile,
                    __system__,
                    exc,
                    transport="adb",
                    phase="preparation",
                    retryable=isinstance(exc, (ConnectionError, TimeoutError)),
                ) from exc
        if frames is not None:
            width, height, rotation = frames
            if width <= 0 or height <= 0 or rotation not in (0, 1, 2, 3):
                raise ValueError("输入显示尺寸或旋转无效")
        elif self.profile.touch_backend == "maatouch" and config.MNT_COMPATIBILITY_MODE:
            raise ValueError("输入显示尺寸尚未确认")
        return _PreparedTouch(
            prepared_points,
            [int(duration) for duration in prepared_durations],
            int(prepared_wait),
            frames,
        )

    @contextmanager
    def _input_budget(self):
        deadline = time.monotonic() + self.profile.recovery_timeout

        def remaining():
            self._check_open()
            csleep(0)
            seconds = deadline - time.monotonic()
            if seconds <= 0:
                raise TimeoutError("输入恢复时间预算已耗尽")
            return seconds

        with device_io_budget(remaining):
            yield

    def _input_once(self, operation, *, transport=None, prepare=None):
        """A transport error cannot tell us whether Android received the input."""

        def send():
            with self._recovery_scope():
                input_started = False
                try:
                    with self._input_budget():
                        if transport != "adb":
                            try:
                                needs_recovery = not self.input_alive()
                            except TouchFailure as probe_error:
                                if not probe_error.retryable:
                                    raise
                                needs_recovery = True
                            if needs_recovery:
                                control = getattr(self, "session_control", None)
                                if control is not None:
                                    control.recover().unwrap()
                                if not self.input_alive():
                                    raise TouchFailure(
                                        self.profile,
                                        __system__,
                                        ConnectionError("触控连接已断开，尚未发送输入"),
                                    )
                        prepared = prepare() if prepare is not None else None
                        input_started = True
                        return (
                            operation(prepared) if prepare is not None else operation()
                        )
                except (MowerExit, TouchFailure):
                    raise
                except Exception as exc:
                    if not input_started and isinstance(exc, DeviceRecoveryError):
                        raise
                    delivery_unknown = input_started and (
                        getattr(
                            exc,
                            "delivery_unknown",
                            getattr(exc, "input_not_sent", False) is not True,
                        )
                        is not False
                    )
                    failure = TouchFailure(
                        config.conf.device,
                        __system__,
                        exc,
                        delivery_unknown=delivery_unknown,
                        transport=transport,
                        phase="preparation",
                        retryable=not delivery_unknown
                        and isinstance(exc, (ConnectionError, TimeoutError)),
                    )
                    if delivery_unknown:
                        try:
                            self._stop_control()
                        except Exception as cleanup_error:
                            failure.cleanup_failed = True
                            failure.add_note(f"关闭触控后端失败：{cleanup_error}")
                    raise failure from exc

        control = getattr(self, "session_control", None)
        if control is not None and not control.executing:
            return control.execute(lambda device: send()).unwrap()
        return send()

    def input_alive(self) -> bool:
        self._check_open()
        try:
            with self._input_budget():
                for attempt in range(self.profile.recovery_attempts + 1):
                    budget_sleep(0)
                    if self.control is None:
                        return False
                    probe = getattr(self.control, "input_alive", None)
                    try:
                        return probe() if probe is not None else True
                    except TimeoutError:
                        if attempt >= self.profile.recovery_attempts:
                            raise
                        budget_sleep(min(0.1, self.profile.recovery_local_wait))
        except (MowerExit, TouchFailure):
            raise
        except Exception as exc:
            raise TouchFailure(
                self.profile,
                __system__,
                exc,
                phase="probe",
                retryable=isinstance(exc, TimeoutError),
            ) from exc

    def rebuild_input(self) -> bool:
        """Replace an independent input helper after Instance Binding verification."""
        self._check_open()
        if self.profile.touch_backend == "mumu_ipc":
            return False
        failure = getattr(self, "_recovery_error", None)
        if getattr(failure, "cleanup_failed", False):
            raise failure
        replacement = None
        try:
            with self._input_budget():
                if self.client is None or self.client.device_id != self.device_id:
                    raise ConnectionError("输入辅助连接缺少已验证的 ADB 目标")
                self._stop_control()
                budget_sleep(0)
                replacement = Device.Control(self, self.client)
                budget_sleep(0)
                with self._resource_lock:
                    self._check_open()
                    self.control = replacement
            if failure is not None:
                self._recovery_error = None
            return True
        except Exception as exc:
            if replacement is not None and self.control is not replacement:
                try:
                    replacement.close()
                except Exception as cleanup_error:
                    exc.cleanup_failed = True
                    exc.add_note(f"关闭未注册的触控后端失败：{cleanup_error}")
            if getattr(exc, "cleanup_failed", False):
                self._close_error = exc
            if isinstance(exc, (MowerExit, TouchFailure)):
                raise
            raise TouchFailure(self.profile, __system__, exc) from exc

    def resume_verified(self) -> None:
        """Release a failure only after application verifies the bound target."""
        with self._input_budget():
            failure = getattr(self, "_recovery_error", None)
            if getattr(failure, "cleanup_failed", False):
                raise failure
            self._adb_capture = None
            self._recovery_error = None

    def close(self) -> None:
        if getattr(self, "owner_pid", None) != os.getpid():
            return
        try:
            self._close_helpers()
        finally:
            if not self._pending_cleanup:
                atexit.unregister(self._close_helpers)

    def _close_helpers(self) -> None:
        """Release completed resources once and retain failed cleanup owners."""
        if getattr(self, "owner_pid", None) != os.getpid():
            return
        with self._resource_lock:
            self._screenshot_owner = object()
            self._adb_capture = None
            resources = (
                *getattr(self, "_pending_cleanup", ()),
                (getattr(self, "_mumu_capture", None), "close"),
                (getattr(self, "_ld_capture", None), "close"),
                (getattr(self, "_droidcast", None), "close"),
                (self.control, "close"),
                (self.client, "close"),
            )
            self._mumu_capture = self._droidcast = self.control = self.client = None
            self._ld_capture = None
            # Failures outside close may lack a retained resource; they cannot
            # be cleared by successfully closing unrelated resources.
            if self._close_error is not None and not getattr(
                self, "_pending_cleanup", ()
            ):
                self._unowned_cleanup_error = self._close_error
            unowned_error = getattr(self, "_unowned_cleanup_error", None)
            errors = [unowned_error] if unowned_error is not None else []
            self._pending_cleanup = []
            for resource, method in resources:
                operation = getattr(resource, method, None)
                if operation is not None:
                    try:
                        operation()
                    except Exception as exc:
                        self._pending_cleanup.append((resource, method))
                        if exc not in errors:
                            errors.append(exc)
            if errors:
                if interrupt_error := getattr(self, "_interrupt_error", None):
                    errors[0].add_note(f"清理前中断 I/O 也失败：{interrupt_error}")
                for error in errors[1:]:
                    errors[0].add_note(str(error))
                self._close_error = errors[0]
                self._close_error.cleanup_failed = True
                raise self._close_error
            self._close_error = None
            self._interrupt_error = None

    def reconnect(self, *, retries: int = 3, restarts: int = 0) -> None:
        """Delegate lifecycle policy to the owning application session."""
        self._adb_capture = None
        if control := getattr(self, "session_control", None):
            control.recover().unwrap()
            return
        if getattr(self, "_recovery_active", False):
            return self._connect_once()
        with self._recovery_scope():
            return recover_connection(
                self._connect_once,
                retries=retries,
                restarts=0 if getattr(self, "strict_target", False) else restarts,
            )

    def recover(self, func, retries: int = 3, restarts: int = 0):
        """正常操作失败后进入统一恢复；嵌套设备操作不再扩增重试次数。"""
        if control := getattr(self, "session_control", None):
            if control.executing or getattr(self, "_recovery_active", False):
                return func()
            return control.execute(lambda device: func()).unwrap()
        if getattr(self, "_recovery_active", False):
            return func()
        with self._recovery_scope():
            try:
                return func()
            except (MowerExit, DeviceRecoveryError):
                raise
            except Exception as e:
                logger.warning(f"设备操作失败，开始重连：{e}")

            def retry_operation(*, wait_for_device):
                self._connect_once(wait_for_device=wait_for_device)
                # 连接失败不会继续访问设备；第三次重连成功也先验证操作再决定是否重启。
                return func()

            return recover_connection(
                retry_operation,
                retries=retries,
                restarts=0 if getattr(self, "strict_target", False) else restarts,
            )

    def _close_system_ui_error(self) -> None:
        started = time.monotonic()
        profile = self.profile.model_copy()
        client = self.client
        serial = getattr(self, "device_id", None)
        recovery_deadline = started + profile.recovery_timeout
        deadline = min(started + 15, recovery_deadline)

        def remaining():
            csleep(0)
            seconds = deadline - time.monotonic()
            if seconds <= 0:
                raise DeviceRecoveryError("等待系统界面重新启动超时，尚未恢复游戏前台")
            return seconds

        def process_ids():
            values = self.run("pidof com.android.systemui").split()
            if any(not value.isdigit() for value in values):
                raise DeviceRecoveryError("无法确认系统界面进程，尚未恢复游戏前台")
            return set(values)

        pending_theme = set()

        def assets_sequence():
            output = self.run(
                "dumpsys activity activities 2>/dev/null | grep mGlobalConfig"
            ).decode("utf8")
            configs = re.findall(
                r"^\s*mGlobalConfig(?:uration)?=([^\r\n]*)$",
                output,
                re.M,
            )
            if len(configs) != 1:
                return None
            configuration = configs[0].strip()
            if not configuration.startswith("{") or not configuration.endswith("}"):
                return None
            depth = 0
            fields = []
            for index, character in enumerate(configuration):
                if character == "{":
                    depth += 1
                    fields.append(" ")
                elif character == "}":
                    depth -= 1
                    if depth < 0 or (depth == 0 and index != len(configuration) - 1):
                        return None
                    fields.append(" ")
                elif depth == 1:
                    fields.append(character)
            if depth != 0 or not "".join(fields).strip():
                return None
            tokens = [
                token for token in "".join(fields).split() if token.startswith("as.")
            ]
            if not tokens:
                return 0
            if len(tokens) != 1 or not re.fullmatch(r"as\.[0-9]+", tokens[0]):
                return None
            return int(tokens[0][3:])

        def theme_ready():
            if sdk < 31:
                return True
            output = self.run(
                "dumpsys activity service "
                "com.android.systemui/.SystemUIService ThemeOverlayController"
            ).decode("utf8")

            def field(name):
                values = re.findall(rf"^\s*{name}=(.+)$", output, re.M)
                return values[0].strip() if len(values) == 1 else None

            if field("mIsMonetEnabled") == "false":
                return True
            colors = (
                wallpaper_color_state(field("mSystemColors"), current_user)
                if sdk >= 32
                else None
            )
            if colors == "unread":
                pending_theme.add("mSystemColors")
            elif colors in {"absent", "present"}:
                pending_theme.discard("mSystemColors")
            for name in ("mNeedsOverlayCreation", "mDeferredThemeEvaluation"):
                value = field(name)
                if value == "true":
                    pending_theme.add(name)
                elif value == "false":
                    pending_theme.discard(name)
            scheme = field("mColorScheme")
            if sdk >= 32 and scheme == "null" and colors == "present":
                pending_theme.add("mColorScheme")
            elif (scheme is not None and scheme != "null") or colors == "absent":
                pending_theme.discard("mColorScheme")
            if (
                default_palette
                and field("mIsMonetEnabled") == "true"
                and colors == "present"
                and all(
                    re.fullmatch(
                        r"android\.content\.om\.FabricatedOverlay@[0-9a-fA-F]+",
                        field(name) or "",
                    )
                    for name in ("mSecondaryOverlay", "mNeutralOverlay")
                )
            ):
                pending_theme.add("assets_sequence")
            if "assets_sequence" in pending_theme:
                sequence = assets_sequence()
                if previous_assets is None:
                    raise DeviceRecoveryError(
                        "无法确认主题应用前的系统资源配置，尚未恢复游戏前台"
                    )
                if sequence is not None and sequence > previous_assets:
                    pending_theme.discard("assets_sequence")
            return not pending_theme

        try:
            with device_io_budget(remaining):
                error_focus = self.current_focus()
                if error_focus not in {
                    "Application Error: com.android.systemui",
                    "Application Not Responding: com.android.systemui",
                }:
                    raise DeviceRecoveryError(
                        "系统界面错误弹窗已变化，尚未发送关闭点击"
                    )
                old_pids = process_ids()
                if not old_pids:
                    raise DeviceRecoveryError("系统界面进程尚未确认，尚未关闭错误弹窗")
                version = self.run("getprop ro.build.version.sdk").strip()
                if not version.isdigit():
                    raise DeviceRecoveryError("无法确认 Android 版本，尚未关闭错误弹窗")
                sdk = int(version)
                current_user = None
                previous_assets = None
                default_palette = False
                if sdk >= 32:
                    user = self.run("am get-current-user").strip()
                    if not user.isdigit():
                        raise DeviceRecoveryError(
                            "无法确认 Android 当前用户，尚未关闭错误弹窗"
                        )
                    current_user = int(user)
                    previous_assets = assets_sequence()
                    value = (
                        self.run(
                            f"settings --user {current_user} get secure "
                            "theme_customization_overlay_packages"
                        )
                        .decode("utf8")
                        .strip()
                    )
                    try:
                        settings = {} if value == "null" else json.loads(value)
                    except ValueError:
                        settings = None
                    default_palette = isinstance(settings, dict) and not any(
                        name in settings
                        for name in (
                            "android.theme.customization.system_palette",
                            "android.theme.customization.accent_color",
                        )
                    )

                def confirm_error_focus():
                    if self.current_focus() != error_focus:
                        raise DeviceRecoveryError(
                            "系统界面错误弹窗已变化，尚未发送关闭点击"
                        )

                while True:
                    confirm_error_focus()
                    point = system_ui_error_close_point(
                        self._read_ui_hierarchy(),
                        anr=error_focus.startswith("Application Not Responding: "),
                    )
                    if point is not None:
                        break
                    budget_sleep(0.2)
                logger.warning("系统界面异常，关闭错误弹窗并等待系统界面重新启动")
                self._input_once(
                    lambda _: self.client.run(f"input tap {point[0]} {point[1]}"),
                    transport="adb",
                    prepare=confirm_error_focus,
                )
                while True:
                    new_pids = process_ids()
                    if new_pids and new_pids.isdisjoint(old_pids):
                        focus = self.current_focus()
                        if (
                            re.fullmatch(r"[A-Za-z0-9_.]+/[A-Za-z0-9_.$]+", focus)
                            and theme_ready()
                        ):
                            return
                        if focus.startswith(
                            ("Application Error: ", "Application Not Responding: ")
                        ) and focus not in {
                            "Application Error: com.android.systemui",
                            "Application Not Responding: com.android.systemui",
                        }:
                            raise DeviceRecoveryError(
                                "系统界面恢复期间出现其他错误弹窗，尚未恢复游戏前台"
                            )
                    budget_sleep(0.2)
        except (MowerExit, DeviceRecoveryError):
            raise
        except Exception as exc:
            if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)):

                def diagnosis_remaining():
                    self._check_open()
                    csleep(0)
                    if (
                        not serial
                        or self.client is not client
                        or self.device_id != serial
                        or client.device_id != serial
                        or self.profile != profile
                    ):
                        raise DeviceRecoveryError(
                            "设备目标已变化，不能确认原设备界面故障"
                        )
                    seconds = recovery_deadline - time.monotonic()
                    if seconds <= 0:
                        raise DeviceRecoveryError("设备恢复预算不足，尚未确认界面失活")
                    return seconds

                try:
                    # The UI deadline has ended; diagnosis retains the original
                    # recovery deadline and the caller's enclosing I/O budget.
                    with device_io_budget(diagnosis_remaining):
                        self._probe_ui_responsive()
                except (MowerExit, UIUnresponsiveError):
                    raise
                except Exception:
                    pass
            raise DeviceRecoveryError(
                "系统界面错误弹窗恢复失败，尚未恢复游戏前台"
            ) from exc

    def _wait_window_focus(self, *, require_game: bool) -> str:
        deadline = time.monotonic() + 30
        target = "游戏窗口恢复前台" if require_game else "窗口获得焦点"
        probe_mumu = (
            not require_game
            and self.profile.preset_id == "windows.mumu12"
            and config.conf.tap_to_launch_game.mode == "adb"
        )
        checks = {}
        previous = None

        def can_restore(window):
            nonlocal previous
            game = f"{self.game_package}/{config.APP_ACTIVITY_NAME}"
            candidate = mumu_restore_candidate(window, game)
            changed = previous != candidate
            previous = candidate
            count = checks.get(candidate, 0)
            # 弹窗消失后可重新核对原窗口。每种组合在等待期间最多查两次。
            if count >= 2 or (count and (not changed or candidate is None)):
                return False
            checks[candidate] = count + 1
            if candidate is not None:
                focused, fullscreen = candidate
                logger.debug(
                    "MuMu 单屏无焦点：mFocusedApp=%s，全屏窗口=%s",
                    focused or "null",
                    fullscreen or "未报告",
                )
                if can_restore_mumu_game(self.run, game, candidate=candidate):
                    logger.info("MuMu 窗口持续无焦点，尝试通过 ADB 恢复游戏前台")
                    return True
            elif "mCurrentFocus=null" in window:
                self._focus_diagnostics.record(
                    FocusQuery.RESTORE, "无法确认焦点应用与全屏窗口", window
                )
            logger.warning("MuMu 窗口持续无焦点，无法确认前台应用，继续等待窗口恢复")
            return False

        def remaining():
            csleep(0)
            seconds = deadline - time.monotonic()
            if seconds <= 0:
                raise DeviceRecoveryError(f"等待{target}超时，停止本次画面识别")
            return seconds

        try:
            with device_io_budget(remaining):
                while True:
                    if probe_mumu and remaining() <= 15:
                        window = read_mumu_window(self.run, self._focus_diagnostics)
                        focus = self._focus_diagnostics.result(
                            "无焦点复核", self._window_focus(window, FocusQuery.RESTORE)
                        )
                        if not focus and can_restore(window):
                            return ""
                    else:
                        focus = self.current_focus()
                    if focus and (
                        not require_game or focus.startswith(self.game_package + "/")
                    ):
                        return focus
                    if focus.startswith(
                        ("Application Error: ", "Application Not Responding: ")
                    ):
                        raise DeviceRecoveryError(
                            "等待游戏前台期间出现错误弹窗，停止本次画面识别"
                        )
                    budget_sleep(0.2)
        except (MowerExit, DeviceRecoveryError):
            raise
        except Exception as exc:
            raise DeviceRecoveryError(f"等待{target}失败，停止本次画面识别") from exc

    def check_current_focus(self) -> bool:
        """检查游戏前台状态，设备故障交回所属应用会话。"""
        update = False

        def check() -> bool:
            nonlocal update
            focus = self.current_focus()
            if MuMuApp.selected(self.profile):
                if focus:
                    return False
                # Activity 切换期间 mFocusedApp 可暂时为空。复查仍限定同一用户和游戏包。
                for _ in range(2):
                    budget_sleep(0.2)
                    if self.current_focus():
                        return True
                self.launch()
                self._wait_window_focus(require_game=True)
                return True
            if not focus:
                focus = self._wait_window_focus(require_game=False)
                update = True
            if focus in {
                "Application Not Responding: com.android.systemui",
                "Application Error: com.android.systemui",
            }:
                self._close_system_ui_error()
                update = True
                focus = self.current_focus() or self._wait_window_focus(
                    require_game=False
                )
                if focus.startswith(
                    ("Application Error: ", "Application Not Responding: ")
                ):
                    raise DeviceRecoveryError(
                        "系统界面恢复后出现错误弹窗，尚未恢复游戏前台"
                    )
            if focus == "Application Not Responding: com.mumu.acc":
                logger.warning("MuMu 加速服务没有响应，关闭该服务后恢复游戏前台")
                self.run("am force-stop com.mumu.acc")
                update = True
            # 前台判定：package 前缀匹配（游戏包下任何界面都算前台，免疫新 activity）
            if focus.startswith(self.game_package + "/"):
                return update
            running = self.is_app_running_in_background()
            previous = self._last_game_focus
            if not running and previous is not None:
                self._last_game_focus = None
                client, package, seen_at = previous
                if client is self.client and package == self.game_package:
                    report_game_exit(client, package, seen_at)
            if not focus:
                # 查询进程期间，游戏可能自行恢复，也可能有弹窗或其他显示屏置顶。
                game = f"{self.game_package}/{config.APP_ACTIVITY_NAME}"
                if not can_restore_mumu_game(self.run, game):
                    if self.current_focus().startswith(self.game_package + "/"):
                        return True
                    raise DeviceRecoveryError("MuMu 前台信息已变化，取消本次游戏启动")
            if running:
                if focus:
                    logger.info("游戏不在前台，正在把游戏调到前台...")
                self.bring_to_foreground()
            else:
                self.launch()
            self._wait_window_focus(require_game=True)
            return True

        changed = self.recover(check)
        if not MuMuApp.selected(self.profile):
            self._last_game_focus = (self.client, self.game_package, time.monotonic())
        return changed

    def check_resolution(self) -> bool:
        """检查分辨率"""

        good_resolution = ["1920x1080", "1080x1920"]

        def match_resolution(resolution):
            return any(g in resolution for g in good_resolution)

        def show_error(resolution):
            logger.error(
                f"Mower仅支持模拟器1920x1080分辨率，当前模拟器分辨率为{resolution}，请调整模拟器的分辨率"
            )

        def extract_resolution(output_str):
            return output_str.partition("size:")[2].strip()

        output = self.client.cmd_shell("wm size", True)
        logger.debug(output.strip())

        physical_str, _, override_str = output.partition("Override")

        if override_str:
            if match_resolution(override_str):
                return True
            show_error(extract_resolution(override_str))
            return False
        if match_resolution(physical_str):
            return True
        show_error(extract_resolution(physical_str))
        return False


# Android owns capture and input through the background display service.
if os.environ.get("MOWER_ANDROID") == "1":
    from mower_android.device import AndroidDevice as Device
