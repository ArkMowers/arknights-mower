"""An isolated MaaCore command preset for one desktop device."""

import hashlib
import hmac
import json
import os
import secrets
import shlex
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import ExitStack
from pathlib import Path

from arknights_mower.utils.device.capture_time import CaptureRequest, with_capture_time
from arknights_mower.utils.device.io_budget import device_io_budget, io_timeout
from arknights_mower.utils.device.mumu_app import MuMuApp

PRESET = "MowerBridge"
# If an older core silently selects General, it must have neither an ADB
# executable nor an address usable by a real device.
CONNECTION = (r"?:\MowerBridge\no-adb.exe", "mower-bridge", PRESET)


def _same_adb(left, right):
    if left == right:
        return True
    if not left or not right:
        return False
    from arknights_mower.utils.path import resolve_config_path

    return (
        Path(resolve_config_path(left)).resolve()
        == Path(resolve_config_path(right)).resolve()
    )


def selected_profile(conf, device=None):
    profile = getattr(conf, "device", None)
    active = getattr(device, "profile", None)
    if not isinstance(getattr(profile, "mumu_app_index", None), int):
        if isinstance(getattr(active, "mumu_app_index", None), int):
            raise RuntimeError("设备选择已变化，请重新连接设备。")
        if getattr(conf, "maa_conn_preset", None) != PRESET:
            return None
        if profile is None:
            raise RuntimeError("请先配置 Mower 设备。")
    if device is None:
        return profile
    if active is None:
        raise RuntimeError("设备选择已变化，请重新连接设备。")

    # Preflight can resolve a portable ADB path or discover a new serial.
    # Compare the user's selections separately from the verified transport.
    control = getattr(device, "session_control", None)
    if control is not None:
        adb_path, serial = control.bound_transport(device)
        if device.client.device_id != active.last_serial or not _same_adb(
            device.client.adb_bin, active.adb_path
        ):
            raise RuntimeError("设备会话已变化，请重新连接设备。")
    else:
        adb_path, serial = active.adb_path, active.last_serial
    if (
        profile.last_serial.strip() != serial.strip()
        or not _same_adb(profile.adb_path, adb_path)
        or any(
            getattr(active, key) != getattr(profile, key)
            for key in (
                "preset_id",
                "instance_id",
                "installation_path",
                "manager_path",
                "instance_uuid",
                "config_path",
                "topology_fingerprint",
                "mumu_manual_serial",
                "game_package",
                "mumu_app_index",
                "screenshot_backend",
                "touch_backend",
            )
        )
    ):
        raise RuntimeError("设备选择已变化，请重新连接设备。")
    return active


def helper_command():
    frozen = getattr(sys, "frozen", False)
    root = (
        Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
        if frozen
        else Path(__file__).resolve().parents[2] / "build"
    )
    native = root / ("mower-bridge.exe" if os.name == "nt" else "mower-bridge")
    if native.is_file() and os.access(native, os.X_OK):
        return [str(native)]
    if frozen:
        return [sys.executable, "--maa-bridge"]
    return [
        sys.executable,
        "-IS",
        str(Path(__file__).with_name("maa_bridge_client.py")),
    ]


def connection_preset():
    command = helper_command()
    prefix = (
        subprocess.list2cmdline(command) if os.name == "nt" else shlex.join(command)
    ) + " "
    # Do not inherit General. Every executable command must target the helper.
    return {
        "configName": PRESET,
        "devices": prefix + "devices",
        "addressRegex": "(.+)\tdevice",
        "connect": prefix + "disabled",
        "uuid": prefix + "uuid",
        "version": prefix + "version",
        "display": prefix + "display",
        "displayFormat": "%d%d",
        "ncAddress": prefix + "disabled",
        "screencapRawByNC": prefix + "disabled",
        "screencapRawWithGzip": prefix + "disabled",
        "screencapEncode": prefix + "capture",
        "click": prefix + "tap [x] [y]",
        "swipe": prefix + "swipe [x1] [y1] [x2] [y2] [duration]",
        "pressEsc": prefix + "back",
        "start": prefix + "start [PackageName]",
        "stop": prefix + "stop [PackageName]",
        "input": prefix + "unsupported",
        "back_to_home": prefix + "unsupported",
        "release": prefix + "disabled",
    }


def load_preset(asst_type, paths):
    """Load the private overlay last, before creating the native instance."""
    resource = Path(paths["path"]) / "resource" / "config.json"
    config = json.loads(resource.read_text(encoding="utf-8-sig"))
    config["connection"] = [connection_preset()]
    # Device backends accept the original swipe coordinates and duration.
    config["options"]["adbSwipeXDistanceMultiplier"] = 1.0
    config["options"]["adbSwipeDurationMultiplier"] = 1.0
    config["options"]["adbExtraSwipeDuration"] = -1
    with tempfile.TemporaryDirectory(dir=paths["user_dir"]) as directory:
        overlay = Path(directory) / "resource"
        overlay.mkdir()
        (overlay / "config.json").write_text(json.dumps(config), encoding="utf-8")
        if not asst_type._Asst__lib.AsstLoadResource(directory.encode("utf-8")):
            raise RuntimeError("MAA 无法加载 MowerBridge 连接预设。")


class MowerBridge:
    """Own a single display history and command channel for one MaaCore worker."""

    def __init__(self, profile, *, device=None, preview=None):
        self.profile = profile.model_copy(deep=True)
        self.app = MuMuApp.selected(self.profile)
        if self.app and (
            self.profile.preset_id != "windows.mumu12"
            or self.profile.screenshot_backend != "mumu_ipc"
            or self.profile.touch_backend != "mumu_ipc"
        ):
            raise ValueError("MAA 分身连接需要 Windows MuMu 12 和 MuMu IPC。")
        self.device = device
        self._preview = preview
        self._ready = False
        self._mumu_frame = None
        self._input = None
        self._capture = None
        self.error = None
        self._closed = threading.Event()
        self._resources = ExitStack()
        self._token = secrets.token_hex(32)
        self._listener = self._resources.enter_context(socket.socket())
        try:
            self._listener.bind(("127.0.0.1", 0))
            self._listener.listen(4)
            self._listener.settimeout(0.2)
            self.endpoint = f"{self._listener.getsockname()[1]}:{self._token}"
            self._thread = threading.Thread(
                target=self._serve, daemon=True, name="maa-bridge"
            )
            self._thread.start()
        except BaseException:
            self._resources.close()
            raise

    @property
    def has_frame(self):
        if not self.app:
            return self._ready
        frame = self._mumu_frame
        return frame is not None and bool(frame.display_id)

    def close(self):
        self._closed.set()
        self._listener.close()
        self._thread.join(15)
        if self._thread.is_alive():
            raise TimeoutError("MowerBridge 未能按时关闭")

    def _serve(self):
        with self._resources:
            while not self._closed.is_set():
                try:
                    channel, _ = self._listener.accept()
                except TimeoutError:
                    continue
                except OSError:
                    return
                with channel:
                    try:
                        self._request(channel)
                    except (OSError, ValueError):
                        continue

    def _request(self, channel):
        deadline = time.monotonic() + 1
        data = bytearray()
        while len(data) < 256 and not data.endswith(b"\n"):
            channel.settimeout(max(0.001, deadline - time.monotonic()))
            chunk = channel.recv(256 - len(data))
            if not chunk or time.monotonic() >= deadline:
                return
            data.extend(chunk)
        token, _, command = data.partition(b" ")
        if not data.endswith(b"\n") or not hmac.compare_digest(
            token, self._token.encode()
        ):
            return
        if self.error or self._closed.is_set():
            return
        deadline = time.monotonic() + 12

        def remaining():
            seconds = deadline - time.monotonic()
            if self._closed.is_set() or seconds <= 0:
                raise TimeoutError("MowerBridge 已关闭或超时")
            return seconds

        try:
            with device_io_budget(remaining):
                result = self._dispatch(command.decode("ascii").split())
                channel.settimeout(remaining())
                channel.sendall(struct.pack("!I", len(result)))
                channel.sendall(result)
        except Exception as exc:
            # A disconnected command may already have delivered its input.
            self.error = f"MowerBridge 操作失败：{exc}"

    @with_capture_time
    def _read_frame(self):
        frame = self._capture.capture_frame()
        request = CaptureRequest.for_frame(frame)
        if request is None or not request.display_id or frame.shape != (1080, 1920, 3):
            raise RuntimeError("请先启动所选游戏并确认 MuMu 后台保活和独立显示屏。")
        self._mumu_frame = request
        return None, frame, None

    def _dispatch(self, args):
        if args == ["devices"]:
            return f"{CONNECTION[1]}\tdevice\n".encode()
        if args == ["uuid"]:
            identity = (
                self.profile.preset_id,
                self.profile.installation_path,
                self.profile.instance_id,
                self.profile.last_serial,
                self.profile.game_package,
                self.profile.mumu_app_index,
            )
            return (
                hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:16].encode()
            )
        if args == ["version"]:
            return b"12"
        if args == ["display"]:
            return b"1920 1080"

        if self.device is None and args != ["capture"]:
            raise RuntimeError("MAA 连接测试只允许截图。")
        if args == ["capture"]:
            import cv2

            from arknights_mower.utils.device.screenshot_backend import validate_frame

            self._ready = False
            self._mumu_frame = None
            if self.app:
                from arknights_mower.utils.device.mumu12ipc.capture import (
                    MuMuCaptureSession,
                )

                if self._capture is None:
                    self._capture = MuMuCaptureSession(self.profile)
                    self._resources.callback(self._capture.close)
                _, frame, _ = self._read_frame()
            elif self._preview is not None:
                frame = self._preview()
            else:
                owner = getattr(self.device, "session_control", None)
                frame = self._execute(
                    lambda device: (
                        owner.capture_once() if owner else device.capture_frame()
                    )
                )
            ok, encoded = cv2.imencode(
                ".bmp", cv2.cvtColor(validate_frame(frame), cv2.COLOR_RGB2BGR)
            )
            if not ok:
                raise RuntimeError("设备截图编码失败")
            self._ready = True
            return memoryview(encoded)

        if args in (
            ["start", self.profile.game_package],
            ["stop", self.profile.game_package],
        ):
            self._ready = False
            self._mumu_frame = None
            if self.app:
                from arknights_mower.utils import config

                if args[0] == "start":
                    self.app.launch(self.device.client.run, config.APP_ACTIVITY_NAME)
                else:
                    self.app.stop(self.device.client.run)
            else:
                self._execute(
                    lambda device: (
                        device.launch() if args[0] == "start" else device.exit()
                    )
                )
            return b"OK"
        if not self.has_frame:
            raise RuntimeError("尚未获取所选设备的画面。")
        if args == ["back"]:
            if self.app:
                self._touch().back()
            else:
                self._execute(lambda device: device.send_keyevent(4))
        elif args[:1] == ["tap"] and len(args) == 3:
            x, y = map(int, args[1:])
            if not (0 <= x < 1920 and 0 <= y < 1080):
                raise ValueError("点击坐标超出画面")
            if self.app:
                self._touch().tap(x, y)
            else:
                self._execute(lambda device: device.tap((x, y)))
        elif args[:1] == ["swipe"] and len(args) in (5, 6):
            x, y, end_x, end_y = map(int, args[1:5])
            duration = int(args[5]) if len(args) == 6 else 200
            if not (0 <= x < 1920 and 0 <= y < 1080 and 0 <= duration <= 10000):
                raise ValueError("滑动起点或时长无效")
            end = min(1919, max(0, end_x)), min(1079, max(0, end_y))
            if self.app:
                self._touch().swipe(x, y, *end, duration=duration / 1000)
            else:
                self._execute(lambda device: device.swipe((x, y), end, duration))
        else:
            raise RuntimeError("MowerBridge 不支持该操作。")
        return b"OK"

    def _execute(self, operation):
        def dispatch(device):
            io_timeout(0)
            if device is not self.device or device.profile != self.profile:
                raise RuntimeError("设备会话已变化，请重新连接。")
            return operation(device)

        control = getattr(self.device, "session_control", None)
        if control is None:
            return dispatch(self.device)
        return control.execute(dispatch).unwrap()

    def _touch(self):
        from arknights_mower.utils.device.mumu12ipc.input import MuMuInputSession

        if self._input is None:
            self._input = MuMuInputSession(self)
            self._resources.callback(self._input.close)
        return self._input
