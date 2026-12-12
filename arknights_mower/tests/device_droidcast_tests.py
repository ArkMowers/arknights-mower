"""DroidCast lifecycle observed through the device-control capture boundary."""

import gzip
import io
import os
import re
import struct
import subprocess
import unittest
from datetime import datetime
from pathlib import Path
from threading import Event, RLock
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cv2
import numpy as np
import requests
from urllib3.exceptions import ReadTimeoutError

from arknights_mower.tests.device_screenshot_backend_tests import CaptureAdapter
from arknights_mower.tests.device_session_tests import (
    ADB,
    Adapter,
    Clock,
    Preflight,
    Simulator,
)
from arknights_mower.utils import config
from arknights_mower.utils.config.conf import Conf
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.device import droidcast
from arknights_mower.utils.device.adb_client.server import (
    SharedADBBudgetExpired,
    SharedADBError,
)
from arknights_mower.utils.device.adb_client.server import run_adb as guarded_run_adb
from arknights_mower.utils.device.application import DeviceControl, LegacyDeviceAdapter
from arknights_mower.utils.device.device import Device
from arknights_mower.utils.device.io_budget import (
    CaptureBudgetExpired,
    capture_io_budget,
)
from arknights_mower.utils.device.recovery import (
    DeviceRecoveryError,
    UIUnresponsiveError,
)
from arknights_mower.utils.device.screenshot_backend import ScreenshotFailure
from arknights_mower.utils.device.session import DeviceSession, RecoveryPolicy
from arknights_mower.utils.device.touch_backend import TouchFailure

MODULE = "arknights_mower.utils.device.droidcast"
SCREENSHOT_MODULE = "arknights_mower.utils.device.screenshot"


class Process:
    def __init__(self):
        self.exited = False
        self.terminated = 0

    def poll(self):
        return 0 if self.exited else None

    def terminate(self):
        self.terminated += 1
        self.exited = True

    kill = terminate

    def wait(self, timeout):
        if not self.exited:
            raise subprocess.TimeoutExpired("helper", timeout)


class Android:
    def __init__(self, *, adb_path):
        self.adb_path = adb_path
        self.serial = "USB-A"
        self.version = "1.2.1"
        self.install_output = b"Success\n"
        self.commands = []
        self.timeouts = []
        self.forwards = {}
        self.remote = {}
        self.processes = []
        self.spawned = []
        self.spawn_error = None
        self.transport_error = None
        self.whitelist_error = None

    def run(self, argv, **kwargs):
        assert argv[0] == self.adb_path, argv
        self.timeouts.append(kwargs["timeout"])
        if argv[1:] == ["forward", "--list"]:
            serial, args = None, argv[1:]
        else:
            serial, args = argv[2], argv[3:]
            assert serial == self.serial, argv
        self.commands.append(args)
        if serial is not None and self.transport_error:
            raise subprocess.CalledProcessError(
                1, argv, output=b"", stderr=self.transport_error
            )
        output = b""
        if args[:3] == ["shell", "pm", "path"]:
            output = b"package:/data/app/droidcast/base.apk\n" if self.version else b""
        elif args[:3] == ["shell", "dumpsys", "package"]:
            output = f"versionCode={146 if self.version == '1.3.0' else 121}\nversionName={self.version}\n".encode()
        elif args[0] == "install":
            output = self.install_output
            if output.strip() == b"Success":
                self.version = "1.3.0"
        elif args == [
            "shell",
            "dumpsys",
            "deviceidle",
            "whitelist",
            "+com.rayworks.droidcast",
        ]:
            if self.whitelist_error:
                raise subprocess.CalledProcessError(
                    1, argv, stderr=self.whitelist_error
                )
            output = b"Added: com.rayworks.droidcast\n"
        elif args[:2] == ["forward", "--no-rebind"]:
            if args[2] in self.forwards:
                raise subprocess.CalledProcessError(1, argv, b"cannot rebind")
            self.forwards[args[2]] = (serial, args[3])
        elif args == ["forward", "--list"]:
            output = "\n".join(
                f"{s} {p} {r}" for p, (s, r) in self.forwards.items()
            ).encode()
        elif args[:2] == ["forward", "--remove"]:
            del self.forwards[args[2]]
        elif args[:2] == ["shell", "pidof"]:
            output = " ".join(
                str(pid) for pid, name in self.remote.items() if name == args[2]
            ).encode()
        elif args[:2] == ["shell", "cat"]:
            pid = int(args[2].split("/")[2])
            output = self.remote.get(pid, "foreign").encode() + b"\x00"
        elif args[:2] == ["shell", "kill"]:
            self.remote.pop(int(args[-1]), None)
        else:
            raise AssertionError(args)
        return SimpleNamespace(stdout=output, returncode=0)

    def spawn(self, argv, **kwargs):
        assert argv[:4] == [self.adb_path, "-s", self.serial, "shell"]
        if self.spawn_error:
            raise self.spawn_error
        name = next(
            arg.split("=", 1)[1] for arg in argv if arg.startswith("--nice-name=")
        )
        self.spawned.append(list(argv))
        process = Process()
        self.processes.append(process)
        self.remote[100 + len(self.processes)] = name
        return process


class HTTP:
    trust_env = True

    def __init__(self):
        self.failure = None
        self.closed = 0
        self.calls = []
        self.data = cv2.imencode(".png", np.zeros((1080, 1920, 3), np.uint8))[
            1
        ].tobytes()

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.failure:
            raise self.failure
        return SimpleNamespace(
            status_code=200, headers={}, raw=io.BytesIO(self.data), close=lambda: None
        )

    def close(self):
        self.closed += 1


class StandardADB:
    def __init__(self):
        self.frame = np.full((1080, 1920, 3), 123, dtype=np.uint8)
        self.commands = []
        self.guards = []
        self.failure = None

    def guard(self, adb_path, *, timeout):
        assert adb_path == "chosen-adb"
        assert 0 < timeout <= 10
        self.guards.append((adb_path, timeout))

    def output(self, serial, command, limit, remaining, *, on_request=None):
        assert serial == "USB-A"
        timeout = remaining()
        assert 0 < timeout <= 10
        self.commands.append((serial, command, timeout))
        if on_request is not None:
            on_request()
        if self.failure is not None:
            raise self.failure
        if command == "getprop ro.build.version.sdk":
            return b"30\n"
        assert command == "screencap 2>/dev/null | gzip -1"
        height, width, _ = self.frame.shape
        output = gzip.compress(
            struct.pack("<IIII", width, height, 3, 1) + self.frame.tobytes()
        )
        assert len(output) <= limit
        return output


class DroidCastTests(unittest.TestCase):
    def setUp(self):
        self.android, self.http, self.clock = (
            Android(adb_path="chosen-adb"),
            HTTP(),
            Clock(),
        )
        self.standard = StandardADB()
        self.enterContext(patch(f"{SCREENSHOT_MODULE}.guard_adb", self.standard.guard))
        self.enterContext(
            patch(f"{SCREENSHOT_MODULE}._adb_output", self.standard.output)
        )
        for name, value in (
            ("run_adb", self.android.run),
            ("guard_adb", lambda *args, **kwargs: None),
            ("get_new_port", Mock(side_effect=range(50000, 50064))),
            ("subprocess.Popen", self.android.spawn),
            ("requests.Session", lambda: self.http),
            ("time.monotonic", self.clock.monotonic),
            ("budget_sleep", self.clock.sleep),
        ):
            self.enterContext(patch(f"{MODULE}.{name}", value))
        self.conf = Conf(
            device={"last_serial": "USB-A", "screenshot_backend": "droidcast"}
        )
        self.enterContext(patch.object(config, "conf", self.conf))
        self.device = object.__new__(Device)
        self.device.owner_pid = os.getpid()
        self.device._resource_lock = RLock()
        self.device._interrupted = Event()
        self.device._close_error = None
        self.input_control = SimpleNamespace(
            input_alive=Mock(return_value=True), close=Mock(), interrupt=Mock()
        )
        self.device.control = self.input_control
        self.device.device_id = "USB-A"
        self.device.client = SimpleNamespace(adb_bin="chosen-adb", device_id="USB-A")
        self.adb, self.simulator = ADB(), Simulator()
        self.adb.resolve_adb = lambda profile, timeout: "chosen-adb"
        self.adb.rows, self.adb.boot = [("USB-A", "device")], "1"
        self.control = DeviceControl(
            lambda: self.conf,
            CaptureAdapter(self.device),
            preflight=Preflight(),
            session=DeviceSession(self.adb, self.simulator, clock=self.clock),
        )
        self.assertTrue(self.control.start().ok)
        self.addCleanup(self.control.close)
        self.before = self.conf.model_dump()

    def assert_adb_degraded(self, result, code, diagnosis=None):
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.value.shape, (1080, 1920, 3))
        self.assertEqual(result.value.dtype, np.uint8)
        self.assertTrue(np.array_equal(result.value, self.standard.frame))
        self.assertEqual(result.serial, "USB-A")
        self.assertEqual(self.control.serial, "USB-A")
        self.assertEqual(self.conf.model_dump(), self.before)
        status = self.control.settings_status()
        self.assertEqual(status["screenshot_backend"]["selected"], "droidcast")
        self.assertEqual(status["screenshot_backend"]["effective"], "adb_gzip")
        self.assertTrue(status["screenshot_backend"]["degraded"])
        self.assertEqual(status["error"]["code"], code)
        if diagnosis is not None:
            self.assertIn(diagnosis, status["error"]["message"])
        self.assertTrue(self.standard.guards)
        self.assertTrue(self.standard.commands)
        self.assertEqual({serial for serial, _, _ in self.standard.commands}, {"USB-A"})
        self.assertTrue(
            any(
                command.startswith("screencap ")
                for _, command, _ in self.standard.commands
            )
        )
        self.assertEqual(self.simulator.actions, [])
        self.assertEqual(self.adb.actions, [])

    def test_old_version_is_replaced_before_a_real_sized_frame_is_accepted(self):
        result = self.control.capture()
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.value.shape, (1080, 1920, 3))
        self.assertEqual(self.android.version, "1.3.0")
        installs = [args for args in self.android.commands if args[0] == "install"]
        self.assertEqual(len(installs), 1)
        self.assertIn("-r", installs[0])
        self.assertTrue(all(0 < timeout <= 60 for timeout in self.android.timeouts))
        self.assertEqual(self.simulator.actions, [])

    def test_missing_package_installs_and_current_package_is_not_reinstalled(self):
        self.android.version = None
        self.assertTrue(self.control.capture().ok)
        self.assertTrue(self.control.capture().ok)
        self.assertEqual(sum(args[0] == "install" for args in self.android.commands), 1)

    def test_current_package_skips_install(self):
        self.android.version = "1.3.0"
        self.assertTrue(self.control.capture().ok)
        self.assertFalse(any(args[0] == "install" for args in self.android.commands))

    def test_install_and_existing_package_receive_idle_exemption_before_helper_start(
        self,
    ):
        for version in ("1.2.1", "1.3.0"):
            with self.subTest(version=version):
                self.android.version = version
                self.android.commands.clear()
                self.assertTrue(self.control.capture().ok)
                self.device.rebuild_screenshot()
                commands = self.android.commands
                exemption = [
                    "shell",
                    "dumpsys",
                    "deviceidle",
                    "whitelist",
                    "+com.rayworks.droidcast",
                ]
                index = commands.index(exemption)
                forward = next(
                    i
                    for i, cmd in enumerate(commands)
                    if cmd[:2] == ["forward", "--no-rebind"]
                )
                self.assertLess(index, forward)
                installs = [i for i, cmd in enumerate(commands) if cmd[0] == "install"]
                if version == "1.2.1":
                    self.assertEqual(len(installs), 1)
                    self.assertLess(installs[0], index)
                else:
                    self.assertEqual(installs, [])

    def test_idle_exemption_failure_does_not_spawn_helper_or_change_profile(self):
        self.android.whitelist_error = b"Permission denied"
        result = self.control.capture()
        self.assert_adb_degraded(
            result, "droidcast_whitelist_failed", "Permission denied"
        )
        self.assertEqual(self.android.spawned, [])
        self.assertEqual(self.android.forwards, {})

    def test_read_only_version_check_does_not_change_idle_exemption(self):
        self.android.version = "1.3.0"
        capture = droidcast.DroidCastSession("chosen-adb", "USB-A")
        capture.ensure_version()
        self.assertFalse(any("deviceidle" in args for args in self.android.commands))

    def test_signature_conflict_is_actionable_and_never_uninstalls(self):
        self.android.install_output = b"Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE]"
        result = self.control.capture()
        self.assert_adb_degraded(result, "droidcast_signature_conflict", "手动卸载")
        self.assertEqual(self.android.version, "1.2.1")
        self.assertFalse(any(args[0] == "uninstall" for args in self.android.commands))
        self.assertEqual(self.android.processes, [])
        self.assertEqual(self.android.forwards, {})

    def test_failed_helper_start_releases_forward_and_does_not_restart_emulator(self):
        self.android.spawn_error = OSError("spawn failed")
        result = self.control.capture()
        self.assert_adb_degraded(result, "droidcast_start_failed", "spawn failed")
        self.assertEqual(self.android.forwards, {})
        self.assertEqual(self.simulator.actions, [])

    def test_refused_start_accepts_a_frame_when_the_next_request_connects(self):
        self.http.failure = requests.ConnectionError("connection refused")

        def retry(seconds):
            self.clock.sleep(seconds)
            self.http.failure = None

        with patch(f"{MODULE}.budget_sleep", retry):
            result = self.control.capture()
        self.assertTrue(result.ok, result.error)
        self.assertEqual(len(self.http.calls), 2)
        self.assertEqual(
            self.control.settings_status()["screenshot_backend"]["effective"],
            "droidcast",
        )

    def test_cancelled_startup_retry_propagates_cancellation(self):
        self.device.start_droidcast()
        self.http.failure = requests.ConnectionError("connection refused")
        with (
            patch(f"{MODULE}.budget_sleep", side_effect=MowerExit()),
            self.assertRaises(MowerExit),
        ):
            self.device.capture_frame()
        self.assertEqual(len(self.http.calls), 1)

    def test_deadline_before_http_does_not_report_a_refused_connection(self):
        from arknights_mower.utils.device.io_budget import device_io_budget
        from arknights_mower.utils.device.session import SessionFailure

        self.device.start_droidcast()
        session = self.control._session
        session.begin_budget()
        with (
            self.assertRaises(SessionFailure),
            device_io_budget(session.remaining),
            patch.object(
                self.device._droidcast,
                "_verify_owned_mapping",
                side_effect=lambda: self.clock.sleep(session.remaining()),
            ),
        ):
            self.device.capture_frame()
        self.assertFalse(self.http.calls)

    def test_http_timeout_rebuilds_once_and_keeps_selected_backend(self):
        self.http.failure = requests.ReadTimeout("read stalled")
        with patch.object(
            self.control._adapter, "rebind", wraps=self.control._adapter.rebind
        ) as rebind:
            result = self.control.capture()
        rebind.assert_not_called()
        self.input_control.input_alive.assert_called_once_with()
        self.assert_adb_degraded(result, "droidcast_http_timeout", "超时")
        self.assertEqual(len(self.android.processes), 2)
        self.assertEqual(self.android.processes[0].terminated, 1)
        calls = len(self.http.calls)
        self.assert_adb_degraded(
            self.control.capture(), "droidcast_http_timeout", "超时"
        )
        self.assertEqual(len(self.android.processes), 2)
        self.assertEqual(len(self.http.calls), calls)
        self.assertEqual(self.simulator.actions, [])
        self.assertEqual(self.conf.device.screenshot_backend, "droidcast")
        self.assertFalse(self.http.trust_env)
        detail = self.control.settings_status()["error"]["message"]
        self.assertIn("phase=headers", detail)
        self.assertIn("startup=True", detail)
        self.assertIn("received_bytes=0", detail)
        self.assertIn("cause=ReadTimeout: read stalled", detail)
        self.assertTrue(
            all(
                call[1]["timeout"][0] <= 2 and call[1]["timeout"][1] <= 3
                for call in self.http.calls
            )
        )

    def test_repeated_rebuild_and_close_leave_no_owned_resources(self):
        self.assertTrue(self.control.capture().ok)
        foreign = ("OTHER", "tcp:12345")
        self.android.forwards["tcp:23456"] = foreign
        self.android.remote[456] = "other-program"
        for _ in range(3):
            self.device.rebuild_screenshot()
            self.assertTrue(self.control.capture().ok)
            self.assertEqual(len(self.android.forwards), 2)
            self.assertEqual(len(self.android.remote), 2)
        self.assertTrue(self.control.close().ok)
        self.assertTrue(self.control.close().ok)
        self.assertEqual(self.android.forwards, {"tcp:23456": foreign})
        self.assertEqual(self.android.remote, {456: "other-program"})
        self.assertTrue(
            all(process.terminated == 1 for process in self.android.processes)
        )

    def test_changed_forward_and_remote_process_are_preserved_at_close(self):
        self.assertTrue(self.control.capture().ok)
        port = next(iter(self.android.forwards))
        self.android.forwards[port] = ("OTHER", "tcp:23456")
        self.android.remote[101] = "foreign-process"
        self.assertTrue(self.control.close().ok)
        self.assertEqual(self.android.forwards[port], ("OTHER", "tcp:23456"))
        self.assertEqual(self.android.remote, {101: "foreign-process"})

    def test_gone_remote_helper_is_already_clean_and_forward_is_still_removed(self):
        self.assertTrue(self.control.capture().ok)
        self.android.remote.clear()
        run = self.android.run

        def exited(argv, **kwargs):
            if argv[3:5] == ["shell", "pidof"]:
                raise subprocess.CalledProcessError(1, argv, output=b"", stderr=b"")
            return run(argv, **kwargs)

        with patch(f"{MODULE}.run_adb", exited):
            self.assertTrue(self.control.close().ok)
        self.assertEqual(self.android.forwards, {})

    def test_absent_device_cleanup_is_idempotent_and_preserves_foreign_resources(self):
        self.assertTrue(self.control.capture().ok)
        foreign = ("OTHER", "tcp:12345")
        self.android.forwards = {"tcp:23456": foreign}
        self.android.remote.clear()
        self.android.transport_error = b"adb: device 'USB-A' not found\n"
        self.assertTrue(self.control.close().ok)
        self.assertTrue(self.control.close().ok)
        self.assertEqual(self.android.forwards, {"tcp:23456": foreign})
        self.assertEqual(self.android.processes[0].terminated, 1)
        self.assertEqual(self.http.closed, 1)

    def test_absent_device_cleanup_allows_the_next_verified_instance_start(self):
        self.conf.device.preset_id = "windows.mumu12"
        self.conf.device.instance_id = "0"
        before = self.conf.model_dump()
        self.assertTrue(self.control.capture().ok)
        self.android.remote.clear()
        self.android.forwards.clear()
        self.android.transport_error = b"adb: device 'USB-A' not found\n"
        self.assertTrue(self.control.close().ok)
        self.simulator.state = "stopped"
        self.adb.rows = []

        def start_selected():
            self.simulator.state = "running"
            self.simulator.serial = "USB-A"
            self.adb.rows = [("USB-A", "device")]

        self.simulator.on_start = start_selected
        self.control._adapter = Adapter()
        started = self.control.start()
        self.assertTrue(started.ok, started.error)
        self.assertEqual(started.serial, "USB-A")
        self.assertEqual(self.simulator.actions, ["start"])
        self.assertEqual(self.conf.model_dump(), before)

    def test_unreachable_device_with_owned_forward_remains_a_cleanup_failure(self):
        self.assertTrue(self.control.capture().ok)
        self.android.remote.clear()
        self.android.transport_error = b"adb: device 'USB-A' not found\n"
        self.assertFalse(self.control.close().ok)
        self.assertEqual(self.control.start().error.code, "close_failed")
        self.assertEqual(len(self.android.forwards), 1)
        self.assertEqual(self.android.processes[0].terminated, 1)
        self.assertEqual(self.http.closed, 1)

    def test_offline_transport_is_not_assumed_to_have_no_remote_resources(self):
        self.assertTrue(self.control.capture().ok)
        self.android.forwards.clear()
        self.android.transport_error = b"error: device offline\n"
        self.assertFalse(self.control.close().ok)
        self.assertEqual(self.control.start().error.code, "close_failed")
        self.assertEqual(self.android.processes[0].terminated, 1)
        self.assertEqual(self.http.closed, 1)

    def fail_input_after_droidcast_start(self, failure):
        self.assertTrue(self.control.close().ok)
        self.control._adapter = LegacyDeviceAdapter()
        self.conf.droidcast.enable = True
        client = Mock(device_id="USB-A", adb_bin="chosen-adb")
        device_module = "arknights_mower.utils.device.device"
        connect = self.enterContext(
            patch(f"{device_module}.ADBClient", return_value=client)
        )
        self.enterContext(patch.object(Device, "check_resolution", return_value=True))
        self.enterContext(
            patch.object(
                Device,
                "Control",
                side_effect=[
                    failure,
                    self.input_control,
                ],
            )
        )
        self.enterContext(patch(f"{device_module}.atexit.register"))
        self.android.remote[456] = "foreign-process"
        return connect

    def timeout_pidof(self, argv, **options):
        if argv[3:5] == ["shell", "pidof"]:
            raise subprocess.TimeoutExpired(argv, 10)
        return self.android.run(argv, **options)

    def test_startup_cleanup_timeout_recovers_before_opening_another_device(self):
        connect = self.fail_input_after_droidcast_start(
            ConnectionError("input helper unavailable")
        )
        with patch(f"{MODULE}.run_adb", self.timeout_pidof):
            failed = self.control.start()
            self.assertFalse(failed.ok)
            self.assertIn("pidof", failed.error.message)
            self.assertFalse(self.control.recover().ok)
            self.assertFalse(self.control.close().ok)
            self.assertFalse(self.control.start().ok)
            connect.assert_called_once()
            connect.return_value.close.assert_called_once()
            self.assertEqual(self.http.closed, 1)

        recovered = self.control.recover()
        self.assertTrue(recovered.ok, recovered.error)
        self.assertEqual(recovered.serial, "USB-A")
        self.assertEqual(connect.call_count, 2)
        self.assertEqual(
            self.android.remote,
            {456: "foreign-process", 102: recovered.value._droidcast.name},
        )

    def test_startup_cleanup_succeeding_on_first_retry_releases_failure(self):
        connect = self.fail_input_after_droidcast_start(
            ConnectionError("input helper unavailable")
        )
        timed_out = False

        def fail_once(argv, **options):
            nonlocal timed_out
            if not timed_out and argv[3:5] == ["shell", "pidof"]:
                timed_out = True
                return self.timeout_pidof(argv, **options)
            return self.android.run(argv, **options)

        with patch(f"{MODULE}.run_adb", fail_once):
            self.assertFalse(self.control.start().ok)
        self.assertTrue(timed_out)
        self.assertEqual(self.android.remote, {456: "foreign-process"})
        self.assertTrue(self.control.recover().ok)
        self.assertEqual(connect.call_count, 2)

    def test_startup_cleanup_keeps_unowned_input_failure_after_droidcast_release(self):
        cause = OSError("input helper still running")
        cause.cleanup_failed = True
        connect = self.fail_input_after_droidcast_start(
            TouchFailure(self.conf.device, "linux", cause)
        )
        with patch(f"{MODULE}.run_adb", self.timeout_pidof):
            self.assertFalse(self.control.start().ok)
        recovered = self.control.recover()
        self.assertFalse(recovered.ok)
        self.assertIn("input helper still running", recovered.error.message)
        self.assertEqual(self.android.remote, {456: "foreign-process"})
        connect.assert_called_once()

    def test_offline_cleanup_recovery_releases_old_owners_before_new_start(self):
        self.assertTrue(self.control.capture().ok)
        before = self.conf.model_dump()
        helper = self.control._device._droidcast
        old_name, old_port = helper.name, helper.port
        self.android.transport_error = b"adb: device offline\n"
        self.assertFalse(self.control.close().ok)
        self.assertFalse(self.control.close().ok)
        self.assertFalse(self.control.recover().ok)
        self.assertEqual(len(self.android.processes), 1)
        self.assertTrue(helper._remote_cleanup_pending)
        self.assertEqual(helper.port, old_port)
        self.assertEqual(self.http.closed, 1)

        self.android.transport_error = None
        self.android.remote[456] = "foreign-process"
        self.android.forwards["tcp:23456"] = ("OTHER", "tcp:12345")
        self.control._adapter = Adapter()
        recovered = self.control.recover()
        self.assertTrue(recovered.ok, recovered.error)
        self.assertEqual(recovered.serial, "USB-A")
        self.assertNotIn(old_name, self.android.remote.values())
        self.assertNotIn(f"tcp:{old_port}", self.android.forwards)
        self.assertEqual(self.android.remote, {456: "foreign-process"})
        self.assertEqual(self.android.forwards, {"tcp:23456": ("OTHER", "tcp:12345")})
        self.assertFalse(helper._remote_cleanup_pending)
        self.assertIsNone(helper._cleanup_error)
        self.assertIsNone(self.control._helper_cleanup_error)
        self.assertIsNone(self.control._cleanup_device)
        self.assertEqual(self.android.processes[0].terminated, 1)
        self.assertEqual(self.http.closed, 1)
        self.assertEqual(self.conf.model_dump(), before)

    def test_pending_cleanup_recovers_selected_transport_before_replacement(self):
        self.assertTrue(self.control.capture().ok)
        helper = self.control._device._droidcast
        self.android.transport_error = b"adb: device offline\n"
        self.adb.rows = [("USB-A", "offline")]
        self.assertFalse(self.control.close().ok)
        self.android.remote[456] = "foreign-process"
        self.android.forwards["tcp:23456"] = ("OTHER", "tcp:12345")
        pause = TouchFailure(
            self.conf.device,
            "linux",
            ConnectionError("unverified input"),
            delivery_unknown=True,
        )
        self.control.pause_dispatch(pause)

        def reconnect():
            self.android.transport_error = None
            self.adb.rows = [("USB-A", "device")]

        self.adb.on_recover = reconnect
        adapter = Adapter()

        def open_verified(configuration, result):
            self.assertIsNone(self.control._cleanup_device)
            self.assertEqual(self.android.remote, {456: "foreign-process"})
            return adapter.open_verified(configuration, result)

        self.control._adapter = SimpleNamespace(open_verified=open_verified)
        recovered = self.control.recover()

        self.assertTrue(recovered.ok, recovered.error)
        self.assertEqual(self.adb.actions, ["USB-A"])
        self.assertFalse(helper._remote_cleanup_pending)
        self.assertEqual(self.android.remote, {456: "foreign-process"})
        self.assertEqual(self.android.forwards, {"tcp:23456": ("OTHER", "tcp:12345")})
        self.assertEqual(self.http.closed, 1)
        self.assertIsNone(self.control._cleanup_device)
        self.assertEqual(recovered.status, "paused")
        self.assertIs(self.control._dispatch_pause, pause)
        self.assertEqual(self.conf.model_dump(), self.before)

    def test_ui_recovery_reconnects_before_cleanup_and_restarts_after_release(self):
        self.conf.device.preset_id = "windows.mumu12"
        self.conf.device.instance_id = "0"
        session = self.control._session
        session.bind(self.conf.device)
        session.policy = RecoveryPolicy(timeout=12, local_wait=0)
        self.simulator.state, self.simulator.serial = "running", "USB-A"
        self.assertTrue(self.control.capture().ok)
        helper = self.device._droidcast
        failure = UIUnresponsiveError()
        self.assertFalse(self.control.execute(Mock(side_effect=failure)).ok)
        pause = TouchFailure(
            self.conf.device,
            "windows",
            ConnectionError("unverified input"),
            delivery_unknown=True,
        )
        self.control.pause_dispatch(pause)
        self.android.transport_error = b"adb: device offline\n"
        self.adb.rows = [("USB-A", "offline")]
        self.android.remote[456] = "foreign-process"
        self.android.forwards["tcp:23456"] = ("OTHER", "tcp:12345")
        events = []

        def shared_recovery(*args, **kwargs):
            events.append("shared")
            self.assertFalse(failure.stop_requested)
            self.assertTrue(helper._remote_cleanup_pending)
            self.assertEqual(kwargs["timeout"], 12)
            self.clock.sleep(1)

        self.control._adb_recovery = SimpleNamespace(
            generation=1, recover=shared_recovery
        )

        def reconnect():
            events.append("reconnect")
            self.assertTrue(helper._remote_cleanup_pending)
            self.assertFalse(failure.stop_requested)
            self.clock.sleep(4)
            self.android.transport_error = None
            self.adb.rows = [("USB-A", "device")]

        self.adb.on_recover = reconnect
        run = self.android.run

        def cleanup(argv, **options):
            if argv[3:5] == ["shell", "kill"]:
                events.append("cleanup")
                self.clock.sleep(3)
            return run(argv, **options)

        stop, start = self.simulator.stop, self.simulator.start

        def stopping(profile, timeout):
            self.assertFalse(helper._remote_cleanup_pending)
            self.assertIsNone(helper.port)
            self.assertEqual(self.android.remote, {456: "foreign-process"})
            self.assertEqual(
                self.android.forwards, {"tcp:23456": ("OTHER", "tcp:12345")}
            )
            self.assertEqual(self.http.closed, 1)
            self.assertEqual(session.remaining(), 4)
            events.append("stop")
            return stop(profile, timeout)

        def starting(profile, timeout):
            events.append("start")
            return start(profile, timeout)

        def ready():
            self.simulator.state = "running"

        def rebind(device, result):
            self.assertIs(device, self.device)
            self.assertIsNone(self.control._cleanup_device)
            self.assertIsNone(self.control._helper_cleanup_error)
            events.append("rebind")

            def probe(command):
                self.assertEqual(command, "input keyevent 0")
                events.append("probe")
                return b""

            device.client = SimpleNamespace(run=probe, close=Mock())
            device.control = SimpleNamespace(input_alive=lambda: True, close=Mock())

        self.simulator.stop, self.simulator.start = stopping, starting
        self.simulator.on_start = ready
        self.control._adapter = SimpleNamespace(rebind=rebind)
        with patch(f"{MODULE}.run_adb", cleanup):
            recovered = self.control.recover()

        self.assertTrue(recovered.ok, recovered.error)
        self.assertIs(recovered.value, self.device)
        self.assertEqual(recovered.status, "paused")
        self.assertIs(self.control._dispatch_pause, pause)
        self.assertEqual(self.adb.actions, ["USB-A"])
        self.assertEqual(self.simulator.actions, ["stop", "start"])
        self.assertEqual(
            events,
            ["shared", "reconnect", "cleanup", "stop", "start", "rebind", "probe"],
        )
        self.assertIsNone(self.control._restart_failure)
        self.assertEqual(self.control._bound_adb_generation, 1)

    def test_ui_recovery_retains_offline_cleanup_across_recovery_budgets(self):
        self.conf.device.preset_id = "windows.mumu12"
        self.conf.device.instance_id = "0"
        self.control._session.bind(self.conf.device)
        self.simulator.state, self.simulator.serial = "running", "USB-A"
        self.assertTrue(self.control.capture().ok)
        helper = self.device._droidcast
        failure = UIUnresponsiveError()
        self.assertFalse(self.control.execute(Mock(side_effect=failure)).ok)
        self.android.transport_error = b"adb: device offline\n"
        self.adb.rows = [("USB-A", "offline")]
        self.control._adapter = Mock()

        for _ in range(2):
            recovered = self.control.recover()
            self.assertFalse(recovered.ok)
            self.assertEqual(recovered.error.code, "close_failed")
            self.assertIs(self.control._device, self.device)
            self.assertIs(self.control._cleanup_device, self.device)
            self.assertIs(self.control._restart_failure, failure)
            self.assertTrue(helper._remote_cleanup_pending)
            self.assertFalse(failure.stop_requested)
            self.assertFalse(failure.start_requested)

        self.assertEqual(self.adb.actions, ["USB-A", "USB-A"])
        self.assertEqual(self.simulator.actions, [])
        self.control._adapter.rebind.assert_not_called()

    def test_ui_cleanup_reconnect_cancellation_never_restarts_or_replaces(self):
        self.conf.device.preset_id = "windows.mumu12"
        self.conf.device.instance_id = "0"
        self.control._session.bind(self.conf.device)
        self.simulator.state, self.simulator.serial = "running", "USB-A"
        self.assertTrue(self.control.capture().ok)
        helper = self.device._droidcast
        failure = UIUnresponsiveError()
        self.assertFalse(self.control.execute(Mock(side_effect=failure)).ok)
        self.android.transport_error = b"adb: device offline\n"
        self.adb.rows = [("USB-A", "offline")]
        self.control._adapter = Mock()

        def cancelled():
            raise MowerExit("cancelled")

        self.adb.on_recover = cancelled
        recovered = self.control.recover()

        self.assertFalse(recovered.ok)
        self.assertEqual(recovered.error.code, "cancelled")
        self.assertEqual(self.adb.actions, ["USB-A"])
        self.assertEqual(self.simulator.actions, [])
        self.assertIs(self.control._cleanup_device, self.device)
        self.assertIs(self.control._restart_failure, failure)
        self.assertTrue(helper._remote_cleanup_pending)
        self.assertFalse(failure.stop_requested)
        self.control._adapter.rebind.assert_not_called()

    def test_ui_cleanup_reconnect_expiration_never_restarts_or_replaces(self):
        self.conf.device.preset_id = "windows.mumu12"
        self.conf.device.instance_id = "0"
        session = self.control._session
        session.bind(self.conf.device)
        session.policy = RecoveryPolicy(timeout=3, local_wait=0)
        self.simulator.state, self.simulator.serial = "running", "USB-A"
        self.assertTrue(self.control.capture().ok)
        helper = self.device._droidcast
        failure = UIUnresponsiveError()
        self.assertFalse(self.control.execute(Mock(side_effect=failure)).ok)
        self.android.transport_error = b"adb: device offline\n"
        self.adb.rows = [("USB-A", "offline")]
        self.control._adapter = Mock()
        self.adb.on_recover = lambda: self.clock.sleep(3)

        recovered = self.control.recover()

        self.assertFalse(recovered.ok)
        self.assertEqual(self.clock.now, 3)
        self.assertEqual(self.adb.actions, ["USB-A"])
        self.assertEqual(self.simulator.actions, [])
        self.assertIs(self.control._device, self.device)
        self.assertIs(self.control._cleanup_device, self.device)
        self.assertIs(self.control._restart_failure, failure)
        self.assertTrue(helper._remote_cleanup_pending)
        self.assertFalse(failure.stop_requested)
        self.control._adapter.rebind.assert_not_called()

    def test_idle_stop_releases_helpers_before_transport_goes_offline(self):
        self.conf.device.preset_id = "windows.mumu12"
        self.conf.close_simulator_when_idle = True
        self.assertTrue(self.control.capture().ok)

        def stop(profile, timeout):
            self.assertEqual(self.android.remote, {})
            self.assertEqual(self.android.forwards, {})
            self.assertEqual(self.http.closed, 1)
            self.assertEqual(self.android.processes[0].terminated, 1)
            self.input_control.close.assert_called_once_with()
            self.android.transport_error = b"adb: device offline\n"
            return True

        self.simulator.stop = Mock(side_effect=stop)
        self.assertTrue(self.control.stop_bound_simulator())
        self.assertTrue(self.control.close().ok)
        self.simulator.stop.assert_called_once_with(self.conf.device, 10)

    def test_idle_cleanup_failure_prevents_simulator_stop(self):
        self.conf.device.preset_id = "windows.mumu12"
        self.conf.close_simulator_when_idle = True
        self.assertTrue(self.control.capture().ok)
        self.android.transport_error = b"adb: device offline\n"
        self.simulator.stop = Mock()

        with self.assertRaises(DeviceRecoveryError) as raised:
            self.control.stop_bound_simulator()

        self.assertTrue(raised.exception.cleanup_failed)
        self.simulator.stop.assert_not_called()
        self.assertIsNotNone(self.control._cleanup_device)
        self.assertEqual(self.http.closed, 1)

    def test_cleanup_and_replacement_share_one_recovery_budget(self):
        self.assertTrue(self.control.capture().ok)
        self.android.transport_error = b"adb: device offline\n"
        self.adb.rows = [("USB-A", "offline")]
        self.assertFalse(self.control.close().ok)
        session = self.control._session
        session.policy = RecoveryPolicy(timeout=10, local_wait=0)

        def reconnect():
            self.clock.sleep(4)
            self.android.transport_error = None
            self.adb.rows = [("USB-A", "device")]

        run = self.android.run

        def cleanup(argv, **options):
            if argv[3:5] == ["shell", "kill"]:
                self.clock.sleep(3)
            return run(argv, **options)

        adapter = Adapter()

        def open_verified(configuration, result):
            self.assertEqual(session.remaining(), 3)
            self.assertEqual(session.actions, 1)
            return adapter.open_verified(configuration, result)

        self.control._adapter = SimpleNamespace(open_verified=open_verified)
        self.adb.on_recover = reconnect
        with patch(f"{MODULE}.run_adb", cleanup):
            recovered = self.control.recover()

        self.assertTrue(recovered.ok, recovered.error)

    def test_cleanup_recovery_cancellation_retains_owner_and_never_replaces(self):
        self.assertTrue(self.control.capture().ok)
        self.android.transport_error = b"adb: device offline\n"
        self.adb.rows = [("USB-A", "offline")]
        self.assertFalse(self.control.close().ok)
        owner = self.control._cleanup_device

        def reconnect():
            self.adb.rows = [("USB-A", "device")]
            self.android.transport_error = None
            self.control.begin_shutdown()

        self.adb.on_recover = reconnect
        adapter = Mock()
        self.control._adapter = adapter
        recovered = self.control.recover()

        self.assertFalse(recovered.ok)
        self.assertEqual(recovered.status, "cancelled")
        self.assertIs(self.control._cleanup_device, owner)
        adapter.open_verified.assert_not_called()

    def test_failed_idle_stop_restores_a_verified_session(self):
        self.conf.device.preset_id = "windows.mumu12"
        self.conf.close_simulator_when_idle = True
        self.assertTrue(self.control.capture().ok)
        self.simulator.stop = Mock(return_value=False)
        self.control._adapter = Adapter()

        self.assertFalse(self.control.stop_bound_simulator())

        self.assertTrue(self.control.active)
        self.assertIsNot(self.control._device, self.device)
        self.assertEqual(self.android.remote, {})
        self.assertEqual(self.android.forwards, {})
        self.assertEqual(self.http.closed, 1)

    def test_cleanup_recovery_preserves_uncertain_input_pause(self):
        self.assertTrue(self.control.capture().ok)
        self.android.transport_error = b"adb: device offline\n"
        self.assertFalse(self.control.close().ok)
        pause = TouchFailure(
            self.conf.device,
            "linux",
            ConnectionError("unverified input"),
            delivery_unknown=True,
        )
        self.control.pause_dispatch(pause)
        self.android.transport_error = None
        self.control._adapter = Adapter()
        recovered = self.control.recover()
        self.assertTrue(recovered.ok, recovered.error)
        self.assertEqual(recovered.status, "paused")
        self.assertIs(self.control._dispatch_pause, pause)

    def test_cleanup_retry_rechecks_replaced_forward_and_remote_identity(self):
        self.assertTrue(self.control.capture().ok)
        helper = self.control._device._droidcast
        port = f"tcp:{helper.port}"
        self.android.transport_error = b"adb: device offline\n"
        self.assertFalse(self.control.close().ok)
        self.android.transport_error = None
        self.android.remote[101] = "foreign-process"
        self.android.forwards[port] = ("OTHER", "tcp:12345")
        self.assertTrue(self.control.close().ok)
        self.assertEqual(self.android.remote, {101: "foreign-process"})
        self.assertEqual(self.android.forwards[port], ("OTHER", "tcp:12345"))
        self.assertTrue(self.control.close().ok)
        self.assertEqual(self.http.closed, 1)

    def test_forward_disappearance_during_remove_is_confirmed_before_success(self):
        self.assertTrue(self.control.capture().ok)
        run = self.android.run

        def disconnected_during_remove(argv, **options):
            if argv[3:5] == ["forward", "--remove"]:
                self.android.forwards.clear()
                raise subprocess.CalledProcessError(
                    1, argv, output=b"", stderr=b"adb: device 'USB-A' not found\n"
                )
            return run(argv, **options)

        with patch(f"{MODULE}.run_adb", disconnected_during_remove):
            self.assertTrue(self.control.close().ok)
        self.assertEqual(self.android.forwards, {})

    def test_device_disappearance_during_process_identity_check_is_already_clean(self):
        self.assertTrue(self.control.capture().ok)
        run = self.android.run

        def disconnected_during_identity(argv, **options):
            if argv[3:5] == ["shell", "cat"]:
                self.android.remote.clear()
                self.android.forwards.clear()
                self.android.transport_error = b"adb: device 'USB-A' not found\n"
            return run(argv, **options)

        with patch(f"{MODULE}.run_adb", disconnected_during_identity):
            self.assertTrue(self.control.close().ok)
        self.assertEqual(self.http.closed, 1)

    def test_other_device_not_found_error_is_not_ignored(self):
        self.assertTrue(self.control.capture().ok)
        self.android.forwards.clear()
        self.android.transport_error = b"adb: device 'USB-B' not found\n"
        self.assertFalse(self.control.close().ok)
        self.assertEqual(self.control.start().error.code, "close_failed")

    def test_unverified_host_inventory_keeps_cleanup_failed(self):
        self.assertTrue(self.control.capture().ok)
        run = self.android.run
        self.android.forwards.clear()
        self.android.remote.clear()
        self.android.transport_error = b"adb: device 'USB-A' not found\n"

        def unavailable_inventory(argv, **options):
            if "--list" in argv:
                raise SharedADBError("共享 ADB 检查失败")
            return run(argv, **options)

        with patch(f"{MODULE}.run_adb", unavailable_inventory):
            self.assertFalse(self.control.close().ok)
        self.assertEqual(self.control.start().error.code, "close_failed")
        self.assertEqual(self.android.processes[0].terminated, 1)
        self.assertEqual(self.http.closed, 1)

    def test_cleanup_inventory_is_a_guarded_host_read_and_mutations_remain_selected(
        self,
    ):
        self.assertTrue(self.control.capture().ok)
        commands = []

        def run_cli(argv, **options):
            commands.append(argv)
            if argv[1:] == ["version"]:
                return subprocess.CompletedProcess(
                    argv, 0, b"Android Debug Bridge version 1.0.41\n", b""
                )
            return self.android.run(argv, **options)

        with (
            patch(f"{MODULE}.run_adb", guarded_run_adb),
            patch(f"{MODULE}.run_command", run_cli),
            patch(
                "arknights_mower.utils.device.adb_client.server.probe_adb_server",
                return_value=41,
            ) as probe,
        ):
            self.assertTrue(self.control.close().ok)
        self.assertGreater(probe.call_count, 0)
        self.assertIn(["chosen-adb", "forward", "--list"], commands)
        for command in commands:
            if command[1:] not in (["version"], ["forward", "--list"]):
                self.assertEqual(command[:3], ["chosen-adb", "-s", "USB-A"])

    def test_malformed_host_inventory_is_not_evidence_of_completed_cleanup(self):
        self.assertTrue(self.control.capture().ok)
        run = self.android.run

        def malformed_inventory(argv, **options):
            if "--list" in argv:
                return SimpleNamespace(stdout=b"invalid inventory output", returncode=0)
            return run(argv, **options)

        with patch(f"{MODULE}.run_adb", malformed_inventory):
            self.assertFalse(self.control.close().ok)
        self.assertEqual(self.control.start().error.code, "close_failed")
        self.assertEqual(self.android.processes[0].terminated, 1)
        self.assertEqual(self.http.closed, 1)

    def test_absent_device_does_not_suppress_host_cleanup_failure(self):
        self.assertTrue(self.control.capture().ok)
        self.android.remote.clear()
        self.android.forwards.clear()
        self.android.transport_error = b"adb: device 'USB-A' not found\n"
        with patch.object(self.http, "close", side_effect=OSError("HTTP close failed")):
            self.assertFalse(self.control.close().ok)
        self.assertEqual(self.control.start().error.code, "close_failed")
        self.assertEqual(self.android.processes[0].terminated, 1)

    def test_stream_read_timeout_is_structured(self):
        def response(*args, **kwargs):
            def stalled(size):
                raise ReadTimeoutError(None, "/screenshot", "body stalled")

            return SimpleNamespace(
                status_code=200, raw=SimpleNamespace(read1=stalled), close=lambda: None
            )

        self.http.get = response
        result = self.control.capture()
        self.assert_adb_degraded(result, "droidcast_http_timeout", "超时")
        detail = self.control.settings_status()["error"]["message"]
        self.assertIn("phase=body", detail)
        self.assertIn("received_bytes=0", detail)
        self.assertIn("body stalled", detail)

    def test_late_headers_leave_only_the_remaining_budget_for_the_body(self):
        socket = Mock()
        close_response = Mock()

        def delayed_response(url, *, timeout, **kwargs):
            self.clock.sleep(1.6)

            def stalled_read(size):
                allowed = (
                    socket.settimeout.call_args.args[0]
                    if socket.settimeout.called
                    else timeout[1]
                )
                self.clock.sleep(allowed)
                raise ReadTimeoutError(None, "/screenshot", "body stalled")

            raw = SimpleNamespace(
                _fp=SimpleNamespace(
                    fp=SimpleNamespace(raw=SimpleNamespace(_sock=socket))
                ),
                closed=False,
                read1=stalled_read,
            )
            return SimpleNamespace(status_code=200, raw=raw, close=close_response)

        self.clock.sleep(8.2)
        with (
            patch.object(self.http, "get", side_effect=delayed_response),
            patch.object(
                self.control, "recover", wraps=self.control.recover
            ) as recover,
            self.assertRaises(CaptureBudgetExpired),
            capture_io_budget(lambda: 10 - self.clock.now),
        ):
            self.control.capture()

        self.assertAlmostEqual(self.clock.now, 10)
        self.assertAlmostEqual(socket.settimeout.call_args.args[0], 0.2)
        close_response.assert_called_once_with()
        recover.assert_not_called()
        self.assertTrue(self.control.capture().ok)

    def test_body_deadline_retains_partial_byte_count_and_timeout_context(self):
        def response(*args, **kwargs):
            def slow_chunk(size):
                self.clock.sleep(droidcast.START_TIMEOUT + 1)
                return b"partial"

            return SimpleNamespace(
                status_code=200,
                raw=SimpleNamespace(read1=slow_chunk),
                close=Mock(),
            )

        self.http.get = response
        result = self.control.capture()
        self.assert_adb_degraded(result, "droidcast_http_timeout", "超时")
        detail = self.control.settings_status()["error"]["message"]
        self.assertIn("phase=body", detail)
        self.assertIn("received_bytes=7", detail)
        self.assertIn("helper_exit=None", detail)
        self.assertIn("cause=TimeoutError", detail)

    def test_adb_install_timeout_and_install_failure_do_not_start_helpers(self):
        run = self.android.run

        def timed_out(argv, **kwargs):
            if argv[3] == "install":
                self.assertLessEqual(kwargs["timeout"], 60)
                raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
            return run(argv, **kwargs)

        with patch(f"{MODULE}.run_adb", timed_out):
            result = self.control.capture()
        self.assert_adb_degraded(result, "droidcast_install_failed", "超时")
        self.assertEqual(self.android.processes, [])
        self.assertEqual(self.android.forwards, {})

    def test_install_failure_degrades_without_starting_a_helper(self):
        self.android.install_output = b"Failure [INSTALL_FAILED_INSUFFICIENT_STORAGE]"
        result = self.control.capture()
        self.assert_adb_degraded(
            result, "droidcast_install_failed", "INSTALL_FAILED_INSUFFICIENT_STORAGE"
        )
        self.assertEqual(self.android.version, "1.2.1")
        self.assertEqual(self.android.processes, [])
        self.assertEqual(self.android.forwards, {})

    def test_zero_exit_without_install_success_is_rejected(self):
        self.android.install_output = b"Failure [INSTALL_FAILED_INTERNAL_ERROR]"
        result = self.control.capture()
        self.assert_adb_degraded(
            result, "droidcast_install_failed", "INSTALL_FAILED_INTERNAL_ERROR"
        )
        self.assertEqual(self.android.version, "1.2.1")
        self.assertEqual(self.android.processes, [])

    def test_frame_request_keeps_the_helper_default_payload(self):
        # `?format=png` measured 180-290ms per frame more than the default
        # JPEG on the same device, with a decoded frame that stays equivalent
        # for recognition. The default is also what the pre-refactor capture
        # path requested, so the query string is part of the hot path contract.
        self.assertTrue(self.control.capture().ok)
        self.assertEqual(len(self.http.calls), 1)
        url = self.http.calls[0][0]
        self.assertTrue(url.endswith("/screenshot"), url)
        self.assertNotIn("format=png", url)

    def test_capture_keeps_rgb_channel_order_after_rotation(self):
        self.conf.droidcast.rotate = True
        bgr = np.zeros((1080, 1920, 3), dtype=np.uint8)
        bgr[0, 0] = (17, 101, 231)
        bgr[-1, -1] = (197, 83, 29)
        self.http.data = cv2.imencode(".png", bgr)[1].tobytes()

        result = self.control.capture()

        self.assertTrue(result.ok, result.error)
        expected = np.zeros((1080, 1920, 3), dtype=np.uint8)
        expected[0, 0] = (29, 83, 197)
        expected[-1, -1] = (231, 101, 17)
        self.assertTrue(np.array_equal(result.value, expected))

    def test_frame_request_payload_stays_inside_the_vendored_protocol_note(self):
        # The vendored helper's README is the source of truth for this
        # interface: a query parameter it documents that this module also sends
        # is a payload choice, and the default must stay the one it sends. The
        # scan reads code only, so a comment may still name the rejected
        # parameter while explaining why it is rejected.
        note = (
            Path(droidcast.__file__).parent.parent.parent / "vendor/droidcast/README.md"
        )
        documented = set(
            re.findall(r"\?format=([a-z]+)", note.read_text(encoding="utf-8"))
        )
        source = Path(droidcast.__file__).read_text(encoding="utf-8")
        code = "\n".join(
            line.split("#", 1)[0]
            for line in source.splitlines()
            if not line.lstrip().startswith("#")
        )
        used = set(re.findall(r"[?&]format=([a-z]+)", code))
        self.assertIn("png", documented, "README 必须记录 helper 的 PNG 查询参数")
        self.assertEqual(used, set(), "取帧请求只使用 helper 的默认载荷")

    def test_query_failure_never_becomes_an_install_or_uninstall(self):
        self.standard.failure = ConnectionError("device offline")

        def inaccessible(argv, **kwargs):
            self.android.commands.append(argv[3:])
            raise subprocess.CalledProcessError(1, argv, output=b"device offline")

        with patch(f"{MODULE}.run_adb", inaccessible):
            result = self.control.capture()
        self.assertEqual(result.error.code, "droidcast_version_failed")
        self.assertTrue(
            all(args[:3] == ["shell", "pm", "path"] for args in self.android.commands)
        )

    def test_missing_package_exit_one_installs(self):
        self.android.version = None
        run = self.android.run

        def absent(argv, **kwargs):
            if argv[3:6] == ["shell", "pm", "path"] and self.android.version is None:
                raise subprocess.CalledProcessError(1, argv, output=b"", stderr=b"")
            return run(argv, **kwargs)

        with patch(f"{MODULE}.run_adb", absent):
            self.assertTrue(self.control.capture().ok)
        self.assertEqual(self.android.version, "1.3.0")

    def test_matching_foreign_forward_is_not_claimed_or_removed(self):
        self.android.forwards["tcp:54321"] = ("USB-A", "tcp:54321")
        self.android.remote[456] = "foreign-process"
        with patch(f"{MODULE}.get_new_port", return_value=54321):
            result = self.control.capture()
        self.assert_adb_degraded(result, "droidcast_forward_failed", "cannot rebind")
        self.assertEqual(self.android.forwards, {"tcp:54321": ("USB-A", "tcp:54321")})
        self.assertEqual(self.android.remote, {456: "foreign-process"})
        self.assertEqual(self.android.processes, [])

    def test_forward_timeout_does_not_launch_a_helper(self):
        run = self.android.run

        def stalled(argv, **kwargs):
            if argv[3:5] == ["forward", "--no-rebind"]:
                self.assertLessEqual(kwargs["timeout"], 10)
                raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
            return run(argv, **kwargs)

        with patch(f"{MODULE}.run_adb", stalled):
            result = self.control.capture()
        self.assert_adb_degraded(result, "droidcast_forward_failed", "超时")
        self.assertEqual(self.android.processes, [])

    def test_nonzero_install_signature_conflict_keeps_actionable_error(self):
        run = self.android.run

        def incompatible(argv, **kwargs):
            if argv[3] == "install":
                raise subprocess.CalledProcessError(
                    1,
                    argv,
                    output=b"",
                    stderr=b"Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE]",
                )
            return run(argv, **kwargs)

        with patch(f"{MODULE}.run_adb", incompatible):
            result = self.control.capture()
        self.assert_adb_degraded(result, "droidcast_signature_conflict", "手动卸载")
        self.assertEqual(self.android.version, "1.2.1")
        self.assertEqual(self.android.processes, [])
        self.assertEqual(self.android.forwards, {})
        self.assertFalse(any(args[0] == "uninstall" for args in self.android.commands))

    def test_wrong_actual_frame_is_rejected_without_switch_or_restart(self):
        self.http.data = cv2.imencode(".png", np.zeros((540, 960, 3), np.uint8))[
            1
        ].tobytes()
        result = self.control.capture()
        self.assertEqual(result.error.code, "frame_size_mismatch")
        # A deterministic size error is terminal: the first helper answered, so
        # no rebuild and no second helper may follow.
        self.assertEqual(len(self.android.processes), 1)
        self.assertEqual(self.simulator.actions, [])

    def test_cleanup_failure_still_closes_host_process_forward_and_http(self):
        self.assertTrue(self.control.capture().ok)
        run = self.android.run

        def failed_kill(argv, **kwargs):
            if argv[3:5] == ["shell", "kill"]:
                raise subprocess.CalledProcessError(
                    1, argv, output=b"permission denied"
                )
            return run(argv, **kwargs)

        with patch(f"{MODULE}.run_adb", failed_kill):
            self.assertFalse(self.control.close().ok)
        self.assertEqual(self.android.forwards, {})
        self.assertEqual(self.android.processes[0].terminated, 1)
        self.assertEqual(self.http.closed, 1)

    def test_actual_cleanup_failure_never_degrades_to_healthy_adb(self):
        self.assertTrue(self.control.capture().ok)
        self.android.forwards["tcp:23456"] = ("OTHER", "tcp:12345")
        self.android.remote[456] = "foreign-process"
        self.http.failure = requests.ReadTimeout("helper capture failed")
        run = self.android.run

        def failed_kill(argv, **kwargs):
            if argv[3:5] == ["shell", "kill"]:
                raise subprocess.CalledProcessError(
                    1, argv, output=b"permission denied"
                )
            return run(argv, **kwargs)

        with patch(f"{MODULE}.run_adb", failed_kill):
            result = self.control.capture()
            self.assertFalse(result.ok)
            self.assertTrue(result.error.cause.cleanup_failed)
            self.assertIn("permission denied", result.error.message)
            self.assertFalse(self.control.recover().ok)
        self.assertEqual(self.standard.commands, [])
        self.assertEqual(self.standard.guards, [])
        self.assertEqual(len(self.android.processes), 1)
        self.assertEqual(self.android.forwards, {"tcp:23456": ("OTHER", "tcp:12345")})
        self.assertEqual(self.android.remote[456], "foreign-process")
        self.assertEqual(self.simulator.actions, [])
        self.assertEqual(self.conf.model_dump(), self.before)

    def test_foreign_helper_ownership_never_rebuilds_or_degrades(self):
        self.assertTrue(self.control.capture().ok)
        self.device._droidcast.owner = os.getpid() + 1
        forwards = dict(self.android.forwards)
        remote = dict(self.android.remote)
        commands = list(self.android.commands)
        result = self.control.capture()
        self.assertFalse(result.ok)
        self.assertEqual(result.error.code, "droidcast_closed")
        self.assertIn("所有权", result.error.message)
        self.assertEqual(self.standard.commands, [])
        self.assertEqual(self.standard.guards, [])
        self.assertEqual(self.android.forwards, forwards)
        self.assertEqual(self.android.remote, remote)
        self.assertEqual(self.android.commands, commands)
        self.assertEqual(len(self.android.processes), 1)
        self.assertEqual(self.android.processes[0].terminated, 0)
        self.assertEqual(self.http.closed, 0)
        self.assertEqual(self.conf.model_dump(), self.before)

    def test_degraded_capture_does_not_adopt_another_online_target(self):
        self.http.failure = requests.ReadTimeout("helper unavailable")
        self.assert_adb_degraded(self.control.capture(), "droidcast_http_timeout")
        commands = list(self.standard.commands)
        self.adb.rows = [("OTHER", "device")]
        result = self.control.capture()
        self.assertFalse(result.ok)
        self.assertEqual(self.standard.commands, commands)
        self.assertEqual(self.control.serial, "USB-A")
        self.assertEqual(self.control._session.profile.last_serial, "USB-A")
        self.assertEqual(self.conf.model_dump(), self.before)
        self.assertEqual(len(self.android.processes), 2)

    def test_interruption_keeps_helper_and_forward_owned_until_final_close(self):
        self.assertTrue(self.control.capture().ok)
        expected_forwards = dict(self.android.forwards)
        expected_helpers = dict(self.android.remote)
        self.device.interrupt_io()
        self.device.interrupt_io()
        self.assertEqual(self.android.forwards, expected_forwards)
        self.assertEqual(self.android.remote, expected_helpers)
        self.assertIsNone(self.android.processes[0].poll())
        self.assertEqual(self.http.closed, 0)
        self.assertTrue(self.control.close().ok)
        self.assertEqual(self.android.forwards, {})
        self.assertEqual(self.android.remote, {})
        self.assertEqual(self.http.closed, 1)

    def test_closed_device_does_not_reuse_the_previous_serial_on_reopen(self):
        self.assertTrue(self.control.capture().ok)
        self.device.close()
        self.android.serial = self.device.device_id = "USB-B"
        self.device.client = SimpleNamespace(adb_bin="chosen-adb", device_id="USB-B")
        self.assertTrue(self.device.start_droidcast())
        self.assertEqual(
            {mapping[0] for mapping in self.android.forwards.values()}, {"USB-B"}
        )

    def test_forward_success_is_owned_even_if_post_command_deadline_expires(self):
        def postcheck(argv, **kwargs):
            if argv[3:5] == ["forward", "--no-rebind"]:
                runner = kwargs.pop("run")
                runner(argv, **kwargs)
                raise SharedADBError("post-command deadline exhausted")
            return self.android.run(argv, **kwargs)

        with (
            patch(f"{MODULE}.run_adb", postcheck),
            patch(f"{MODULE}.run_command", self.android.run),
        ):
            result = self.control.capture()
        self.assert_adb_degraded(
            result, "droidcast_forward_failed", "post-command deadline exhausted"
        )
        self.assertEqual(self.android.forwards, {})
        self.assertEqual(self.android.processes, [])

    def _rebuild_forward_at_caller_deadline(self, *, cleanup_fails):
        self.assertTrue(self.control.capture().ok)
        self.http.failure = requests.ReadTimeout("helper capture failed")
        deadline = self.clock.now + 10
        self.clock.sleep(9.2)
        new_forward = None

        def create_forward(argv, *, timeout, **kwargs):
            nonlocal new_forward
            result = self.android.run(argv, timeout=timeout, **kwargs)
            new_forward = argv[5]
            self.clock.sleep(timeout)
            return result

        def checked_adb(argv, *, run, **kwargs):
            if argv[3:5] == ["forward", "--no-rebind"]:
                return guarded_run_adb(
                    argv,
                    run=run,
                    probe=lambda timeout: None,
                    monotonic=self.clock.monotonic,
                    **kwargs,
                )
            if (
                cleanup_fails
                and new_forward is not None
                and argv[3:] == ["forward", "--remove", new_forward]
            ):
                raise subprocess.CalledProcessError(
                    1, argv, stderr=b"forward removal denied"
                )
            return self.android.run(argv, **kwargs)

        expected = ScreenshotFailure if cleanup_fails else CaptureBudgetExpired
        with (
            patch(f"{MODULE}.run_adb", checked_adb),
            patch(f"{MODULE}.run_command", create_forward),
            self.assertRaises(expected) as caught,
            capture_io_budget(lambda: deadline - self.clock.now),
        ):
            self.control.capture().unwrap()

        self.assertEqual(self.clock.now, deadline)
        self.assertIsNotNone(new_forward)
        self.assertEqual(len(self.android.processes), 1)
        self.assertEqual(self.standard.commands, [])
        return caught.exception, new_forward

    def test_rebuild_at_deadline_reports_failed_forward_removal(self):
        failure, forward = self._rebuild_forward_at_caller_deadline(cleanup_fails=True)

        self.assertTrue(failure.cleanup_failed)
        self.assertEqual(failure.code, "droidcast_cleanup_failed")
        self.assertIn("forward removal denied", str(failure))
        self.assertIsInstance(failure.cause.__cause__.__cause__, SharedADBBudgetExpired)
        self.assertIn(forward, self.android.forwards)

    def test_rebuild_at_deadline_times_out_after_successful_forward_removal(self):
        self._rebuild_forward_at_caller_deadline(cleanup_fails=False)

        self.assertEqual(self.android.forwards, {})
        self.http.failure = None
        self.assertTrue(self.control.capture().ok)

    # A frame is the hot path: the ownership check runs per frame before, and
    # each run is an `adb forward --list` subprocess. Reading the mapping is
    # counted here so the cadence is asserted instead of assumed.
    def forward_reads(self):
        return sum(args == ["forward", "--list"] for args in self.android.commands)

    def test_steady_capture_reads_the_mapping_once_not_once_per_frame(self):
        self.assertTrue(self.control.capture().ok)
        after_session = self.forward_reads()
        self.assertEqual(after_session, 1)
        for _ in range(5):
            self.assertTrue(self.control.capture().ok)
        self.assertEqual(
            self.forward_reads(),
            after_session,
            "每帧都读转发映射会让一个 adb 子进程进入取帧热路径",
        )

    def test_mapping_is_revalidated_once_per_configured_interval(self):
        with patch.object(droidcast, "MAPPING_CHECK_FRAMES", 5):
            self.assertTrue(self.control.capture().ok)
            self.assertEqual(self.forward_reads(), 1)
            for _ in range(3):
                self.assertTrue(self.control.capture().ok)
            self.assertEqual(self.forward_reads(), 1, "周期检查不得提前触发")
            self.assertTrue(self.control.capture().ok)
            self.assertEqual(self.forward_reads(), 2, "周期检查必须按配置的帧数触发")

    def test_mapping_command_at_caller_deadline_does_not_start_recovery(self):
        self.assertTrue(self.control.capture().ok)
        self.device._droidcast._frames_until_mapping_check = 0
        deadline = self.clock.now + 10
        self.clock.sleep(9.2)

        def checked_adb(argv, *, run, **kwargs):
            if argv[1:] != ["forward", "--list"]:
                return self.android.run(argv, **kwargs)

            def read_mapping(command, *, timeout, **options):
                self.clock.sleep(timeout)
                return self.android.run(command, timeout=timeout, **options)

            return guarded_run_adb(
                argv,
                run=read_mapping,
                probe=lambda timeout: None,
                monotonic=self.clock.monotonic,
                **kwargs,
            )

        with (
            patch(f"{MODULE}.run_adb", checked_adb),
            patch.object(
                self.control, "recover", wraps=self.control.recover
            ) as recover,
            self.assertRaises(CaptureBudgetExpired),
            capture_io_budget(lambda: deadline - self.clock.now),
        ):
            self.control.capture().unwrap()

        self.assertEqual(self.clock.now, deadline)
        recover.assert_not_called()
        self.assertEqual(len(self.http.calls), 1)
        self.assertTrue(self.control.capture().ok)
        self.assertEqual(len(self.android.processes), 1)

    def test_shared_adb_failure_at_caller_deadline_is_reported(self):
        self.assertTrue(self.control.capture().ok)
        self.device._droidcast._frames_until_mapping_check = 0
        failure = SharedADBError("共享 ADB 版本不一致")
        deadline = self.clock.now + 10
        self.clock.sleep(9.2)

        def failed_mapping(argv, *, timeout, **kwargs):
            self.assertEqual(argv[1:], ["forward", "--list"])
            self.clock.sleep(timeout)
            raise failure

        with (
            patch(f"{MODULE}.run_adb", failed_mapping),
            patch.object(
                self.control, "recover", wraps=self.control.recover
            ) as recover,
            self.assertRaises(ScreenshotFailure) as caught,
            capture_io_budget(lambda: deadline - self.clock.now),
        ):
            self.control.capture().unwrap()

        self.assertEqual(self.clock.now, deadline)
        self.assertIs(caught.exception.cause.__cause__, failure)
        recover.assert_not_called()

    def test_changed_mapping_is_recovered_with_one_rebuild(self):
        # The claim is proven by the first frame after the start.
        self.assertTrue(self.control.capture().ok)
        self.assertEqual(len(self.android.processes), 1)
        port = next(iter(self.android.forwards))
        del self.android.forwards[port]
        # Arm the next periodic read: a rebuilt session arms it the same way,
        # and the constant is read when an interval is armed.
        self.device._droidcast._frames_until_mapping_check = 0
        result = self.control.capture()
        # A changed mapping must still be noticed and answered by exactly one
        # rebuild: a check that stopped noticing would be worse than none.
        self.assertTrue(result.ok, result.error)
        self.assertEqual(len(self.android.processes), 2, "映射变化必须触发一次重建")
        self.assertEqual(len(self.android.forwards), 1, "重建后只保留一条自己的转发")
        serial, _ = next(iter(self.android.forwards.values()))
        self.assertEqual(serial, "USB-A")
        self.assertEqual(self.android.processes[0].terminated, 1)

    def test_missing_mapping_and_input_eof_rebuild_capture_before_degradation(self):
        self.assertTrue(self.control.capture().ok)
        helper = self.device._droidcast
        del self.android.forwards[f"tcp:{helper.port}"]
        helper._frames_until_mapping_check = 0
        self.android.forwards["tcp:23456"] = ("OTHER", "tcp:12345")
        self.input_control.input_alive.return_value = False

        def repair_input():
            self.input_control.input_alive.return_value = True

        self.device.rebuild_input = Mock(side_effect=repair_input)
        rebind = self.control._adapter.rebind

        self.control._adapter.rebind = Mock(wraps=rebind)
        result = self.control.capture()
        self.assertTrue(result.ok, result.error)
        self.assertFalse(
            self.control.settings_status()["screenshot_backend"]["degraded"]
        )
        self.assertTrue(np.all(result.value == 0))
        self.assertEqual(len(self.android.processes), 2)
        self.device.rebuild_input.assert_called_once()
        self.control._adapter.rebind.assert_not_called()
        self.assertEqual(self.android.forwards["tcp:23456"], ("OTHER", "tcp:12345"))
        self.assertEqual(self.conf.model_dump(), self.before)
        self.assertEqual(self.simulator.actions, [])

    def test_held_swipe_keeps_degraded_backend_and_releases_once(self):
        self.http.failure = requests.ReadTimeout("read stalled")
        self.assert_adb_degraded(self.control.capture(), "droidcast_http_timeout")
        self.android.forwards.clear()
        self.android.forwards["tcp:23456"] = ("OTHER", "tcp:12345")
        self.device._droidcast._frames_until_mapping_check = 0
        helper_calls = len(self.android.commands), len(self.http.calls)
        events = []

        def swipe(*args, before_release, **kwargs):
            events.append("down")
            before_release()
            events.append("up")

        self.input_control.swipe_ext = swipe
        for name, value in (
            ("screenshot_time", datetime.min),
            ("screenshot_avg", None),
            ("screenshot_count", 0),
        ):
            self.enterContext(patch.object(config, name, value))
        self.conf.screenshot_interval = 0
        before = self.conf.model_dump()
        with (
            patch("arknights_mower.utils.device.device.budget_sleep", self.clock.sleep),
            patch("arknights_mower.utils.device.device.save_screenshot_frame"),
        ):
            result = self.control.execute(
                lambda device: device.swipe_ext(
                    [(900, 970), (800, 970)], [0], up_wait=400, capture=True
                )
            )
        self.assertTrue(result.ok, result.error)
        self.assertTrue(np.array_equal(result.value[1], self.standard.frame))
        self.assertEqual(events, ["down", "up"])
        self.assertEqual(
            (len(self.android.commands), len(self.http.calls)), helper_calls
        )
        self.assertEqual(self.conf.model_dump(), before)
        self.assertEqual(self.simulator.actions, [])
        self.assertEqual(self.adb.actions, [])
        self.assertEqual(self.android.forwards, {"tcp:23456": ("OTHER", "tcp:12345")})

    def test_held_degraded_capture_failure_releases_without_helper_recovery(self):
        self.http.failure = requests.ReadTimeout("read stalled")
        self.assert_adb_degraded(self.control.capture(), "droidcast_http_timeout")
        self.standard.failure = OSError("ADB capture unavailable")
        helper_calls = len(self.android.commands), len(self.http.calls)
        events = []

        def swipe(*args, before_release, **kwargs):
            before_release()
            events.append("up")

        self.input_control.swipe_ext = swipe
        self.conf.screenshot_interval = 0
        with patch(
            "arknights_mower.utils.device.device.budget_sleep", self.clock.sleep
        ):
            result = self.control.execute(
                lambda device: device.swipe_ext(
                    [(900, 970), (800, 970)], [0], up_wait=400, capture=True
                )
            )
        self.assertFalse(result.ok)
        self.assertEqual(result.error.code, "screenshot_failed")
        self.assertEqual(events, ["up"])
        self.assertIsNone(getattr(self.device, "_recovery_error", None))
        self.assertEqual(
            (len(self.android.commands), len(self.http.calls)), helper_calls
        )
        self.assertEqual(self.simulator.actions, [])

    def test_held_capture_cancellation_does_not_close_resources_before_release(self):
        self.assertTrue(self.control.capture().ok)
        helper_calls = len(self.android.commands), len(self.http.calls)
        events = []

        def swipe(*args, before_release, **kwargs):
            self.control._pending_close.set()
            self.control._deferred_close = True
            before_release()
            self.input_control.close.assert_not_called()
            self.assertEqual(
                (len(self.android.commands), len(self.http.calls)), helper_calls
            )
            events.append("up")

        self.input_control.swipe_ext = swipe
        self.conf.screenshot_interval = 0
        with patch(
            "arknights_mower.utils.device.device.budget_sleep", self.clock.sleep
        ):
            result = self.control.execute(
                lambda device: device.swipe_ext(
                    [(900, 970), (800, 970)], [0], up_wait=400, capture=True
                )
            )
        self.assertFalse(result.ok)
        self.assertEqual(events, ["up"])
        self.assertIsNone(self.control._device)
        self.assertEqual(self.simulator.actions, [])


if __name__ == "__main__":
    unittest.main()
