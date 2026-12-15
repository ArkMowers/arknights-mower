"""DroidCast 截图故障的原实例重启和标准 ADB 截图恢复。"""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from arknights_mower.tests.device_ui_recovery_tests import ui_session as ui_session
from arknights_mower.utils.device.preflight import PreflightError, PreflightResult
from arknights_mower.utils.device.screenshot import ADBRequestError
from arknights_mower.utils.device.session import FrameRecoveryExhausted, RecoveryPolicy


@pytest.mark.parametrize(
    "ui_session",
    [
        {
            "preset_id": "macos.mumu_pro",
            "topology_fingerprint": "captain",
            "screenshot_backend": "droidcast",
        }
    ],
    indirect=True,
)
@pytest.mark.parametrize("failure", [TimeoutError, ValueError, "portrait"])
def test_droidcast_runtime_recovers_bound_instance_once(
    ui_session, monkeypatch, failure
):
    env = ui_session
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    capture = Mock(
        side_effect=[
            RuntimeError("DroidCast HTTP 500"),
            RuntimeError("helper unavailable"),
            frame,
            frame,
        ]
    )
    monkeypatch.setattr(env.handle, "capture_frame", capture, raising=False)

    def standard(adb_path, serial, timeout):
        if serial == "USB-A":
            if failure == "portrait":
                return 1080, 1920
            raise failure("invalid screenshot")
        return 1920, 1080

    monkeypatch.setattr(env.session.adb, "standard_frame_size", standard)

    assert not env.control.capture().ok
    assert env.events == []

    # 第一次重启后的截图仍失败，下一轮只重试验证。
    assert not env.control.recover().ok
    assert env.simulator.actions == ["stop", "start"]
    assert env.control.recover().ok
    assert env.control.capture().value is frame
    assert env.control._restart_failure is None
    assert env.simulator.actions == ["stop", "start"]
    assert env.events[:4] == ["close", "stop", "start", "rebind"]


droidcast_session = pytest.mark.parametrize(
    "ui_session", [{"screenshot_backend": "droidcast"}], indirect=True
)


capture_backends = pytest.mark.parametrize(
    "ui_session",
    [{"screenshot_backend": "adb_gzip"}, {"screenshot_backend": "droidcast"}],
    indirect=True,
)


def stall_capture(env):
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    env.handle.capture_frame = Mock(
        side_effect=[RuntimeError("HTTP 500"), frame, frame]
    )
    env.session.adb.standard_frame_size = Mock(side_effect=TimeoutError("no frame"))
    return frame, env.session.adb.standard_frame_size


def ready_after_restart(adb_path, serial, timeout):
    if serial == "USB-A":
        raise TimeoutError("no frame")
    return (1920, 1080)


@droidcast_session
@pytest.mark.parametrize("dimensions", [(1080, 1920), (960, 540)])
def test_wrong_size_on_both_backends_restarts_only_after_reconnects_fail(
    ui_session, dimensions
):
    env = ui_session
    width, height = dimensions
    invalid = np.zeros((height, width, 3), dtype=np.uint8)
    landscape = np.zeros((1080, 1920, 3), dtype=np.uint8)
    env.handle.capture_frame = Mock(side_effect=[invalid, landscape])
    env.session.adb.standard_frame_size = lambda adb, serial, timeout: (
        dimensions if serial == "USB-A" else (1920, 1080)
    )
    assert env.control.capture().error.code == "frame_failed"
    assert env.session.adb.actions == ["USB-A"] * env.session.policy.attempts
    assert not env.simulator.actions
    result = env.control.recover()
    assert result.ok, result.error
    assert result.serial == "USB-B"
    assert env.events == ["close", "stop", "start", "rebind"]


@droidcast_session
@pytest.mark.parametrize("next_frame", ["failed", "ready", "portrait"])
def test_repeat_restart_uses_launch_wait_not_full_recovery_timeout(
    ui_session, next_frame
):
    env = ui_session
    env.session.policy = RecoveryPolicy(timeout=180, local_wait=1)
    _, standard = stall_capture(env)
    assert not env.control.capture().ok

    def lost_reply(profile, timeout):
        env.simulator.actions.append("start")
        env.simulator.state = "running"
        raise TimeoutError("launch acknowledgement lost")

    start = env.simulator.start
    env.simulator.start = lost_reply
    assert not env.control.recover().ok
    assert env.simulator.actions == ["stop", "start"]
    env.simulator.start = start
    env.clock.sleep(30)
    begin = env.clock.now
    standard.reset_mock()

    def probe(path, serial, timeout):
        if next_frame == "failed":
            return ready_after_restart(path, serial, timeout)
        if standard.call_count == 1:
            raise ConnectionResetError("reset")
        if next_frame == "portrait" and serial == "USB-A":
            return (1080, 1920)
        return (1920, 1080)

    standard.side_effect = probe
    result = env.control.recover()
    assert result.ok, result.error
    assert env.clock.now - begin < env.session.policy.timeout
    assert env.simulator.actions == ["stop", "start"] * (
        1 if next_frame == "ready" else 2
    )


@droidcast_session
def test_capture_permission_failure_blocks_restart(ui_session):
    env = ui_session
    _, standard = stall_capture(env)
    assert not env.control.capture().ok
    standard.side_effect = PermissionError("capture denied")
    assert not env.control.recover().ok
    assert not env.events
    assert not env.simulator.actions


@droidcast_session
def test_standard_frame_recovers_during_cooldown(ui_session):
    env = ui_session
    _, standard = stall_capture(env)
    assert not env.control.capture().ok
    standard.side_effect = None
    standard.return_value = (1920, 1080)
    assert env.control.recover().ok
    assert env.events == []
    assert not env.simulator.actions
    assert env.control._restart_failure is None


@droidcast_session
@pytest.mark.parametrize(
    "after_launch", ["frame_timeout", "offline", "missing_endpoint", "stopped"]
)
def test_persistent_capture_failure_retries_launch_until_frame_returns(
    ui_session, after_launch
):
    env = ui_session
    frame, standard = stall_capture(env)

    def boot():
        env.simulator.state = "running"
        if env.simulator.actions.count("start") == 3:
            standard.side_effect = None
            standard.return_value = (1920, 1080)
            env.simulator.serial = "USB-A"
            env.session.adb.rows = [("USB-A", "device")]
        elif after_launch == "missing_endpoint":
            env.simulator.serial = None
            env.session.adb.rows = []
        elif after_launch == "offline":
            env.session.adb.rows = [("USB-A", "offline")]
        elif after_launch == "stopped":
            env.simulator.state = "stopped"
            env.session.adb.rows = []

    env.simulator.on_start = boot
    assert not env.control.capture().ok
    assert not env.control.recover().ok
    assert env.simulator.actions == ["stop", "start"]
    # 模拟立即重入，仍在启动保护期内。
    assert not env.control.recover().ok
    assert env.simulator.actions == ["stop", "start"]
    env.clock.sleep(30)
    assert not env.control.recover().ok
    assert env.simulator.actions.count("start") == 2
    env.clock.sleep(30)
    assert env.control.recover().ok
    assert env.simulator.actions.count("start") == 3
    assert env.simulator.actions.count("stop") == (
        1 if after_launch == "stopped" else 3
    )
    assert env.control.capture().value is frame
    assert env.control._restart_failure is None


@droidcast_session
@pytest.mark.parametrize(
    ("returned_state", "has_frame"),
    [("running", True), ("starting", True), ("running", False)],
)
def test_stopped_instance_returns_before_launch(
    ui_session, monkeypatch, returned_state, has_frame
):
    env = ui_session
    frame, standard = stall_capture(env)
    assert not env.control.capture().ok
    assert not env.control.recover().ok
    assert env.simulator.actions == ["stop", "start"]
    env.clock.sleep(30)

    inspect = env.simulator.inspect
    states = iter(["stopped", returned_state])

    def self_starting(profile, timeout):
        env.simulator.state = next(states, "running")
        env.session.adb.rows = (
            [] if env.simulator.state == "stopped" else [("USB-B", "device")]
        )
        return inspect(profile, timeout)

    monkeypatch.setattr(env.simulator, "inspect", self_starting)
    if has_frame:
        standard.side_effect = None
        standard.return_value = (1920, 1080)
    recovered = env.control.recover()
    assert recovered.ok == has_frame
    assert env.simulator.actions == ["stop", "start"]
    if not has_frame:
        monkeypatch.setattr(env.simulator, "inspect", inspect)

        def ready_after_restart():
            env.simulator.state = "running"
            standard.side_effect = None
            standard.return_value = (1920, 1080)

        env.simulator.on_start = ready_after_restart
        env.clock.sleep(30)
        assert env.control.recover().ok
        assert env.simulator.actions == ["stop", "start", "stop", "start"]
    assert env.control.capture().value is frame


def restarted_droidcast(env):
    from arknights_mower.tests.device_droidcast_tests import HTTP, Process
    from arknights_mower.utils.device.droidcast import DroidCastSession

    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    helper = DroidCastSession("verified-adb", "USB-B")
    helper.http, helper.process, helper.port = HTTP(), Process(), 50000
    helper._verify_owned_mapping = lambda: None

    def capture():
        if env.simulator.actions:
            return helper.capture_frame()
        raise RuntimeError("HTTP 500")

    env.session.adb.standard_frame_size = ready_after_restart
    env.handle.capture_frame = capture
    env.handle.input_alive = lambda: True
    env.handle.standard_frame = lambda: frame
    return helper, frame


@droidcast_session
@pytest.mark.parametrize(
    "response", ["empty", "bad_image", "decoder_error", "half_size"]
)
def test_invalid_droidcast_response_after_restart_uses_standard_frame(
    ui_session, monkeypatch, response
):
    import cv2

    env = ui_session
    helper, frame = restarted_droidcast(env)
    helper.http.data = b"" if response == "empty" else b"broken image"
    if response == "half_size":
        helper.http.data = cv2.imencode(".png", np.zeros((540, 960, 3), np.uint8))[
            1
        ].tobytes()
    if response == "decoder_error":
        monkeypatch.setattr(
            cv2, "imdecode", Mock(side_effect=cv2.error("decode failed"))
        )

    assert not env.control.capture().ok
    result = env.control.recover()
    assert result.ok, result.error
    status = env.control.settings_status()
    assert status["error"]["code"] == "droidcast_frame_failed"
    assert status["screenshot_backend"]["effective"] == "adb_gzip"
    assert env.control.capture().value is frame
    assert env.simulator.actions == ["stop", "start"]


@droidcast_session
@pytest.mark.parametrize(
    ("seconds", "preflight"), [(9, False), (10, False), (11, False), (9, True)]
)
def test_refused_droidcast_start_keeps_fallback_across_deadline(
    ui_session, monkeypatch, seconds, preflight
):
    import requests

    from arknights_mower.tests.device_preflight_tests import PreflightIO
    from arknights_mower.utils.device import droidcast, io_budget
    from arknights_mower.utils.device.preflight import PreflightService

    env = ui_session
    helper, frame = restarted_droidcast(env)
    helper.starting = True
    helper.http.failure = requests.ConnectionError("connection refused")
    monkeypatch.setattr(
        droidcast, "time", SimpleNamespace(monotonic=env.clock.monotonic)
    )
    monkeypatch.setattr(io_budget, "csleep", env.clock.sleep)

    if preflight:
        io = PreflightIO()
        io.host = "windows"
        io.paths.add("verified-adb")
        io.targets = [("USB-B", "device")]
        io.capture_frame = lambda adb, serial, profile: (
            helper.capture_frame()
            if profile.screenshot_backend == "droidcast"
            else frame
        )
        env.control._preflight = PreflightService(io)
    boot = env.simulator.on_start

    def launch():
        boot()
        env.clock.sleep(env.session.remaining() - seconds)

    env.simulator.on_start = launch
    assert not env.control.capture().ok
    recovered = env.control.recover()
    assert helper.http.calls
    if seconds <= 10:
        assert not recovered.ok
        assert env.clock.now == pytest.approx(env.session._deadline)
        attempts = len(helper.http.calls)
        recovered = env.control.recover()
        assert len(helper.http.calls) == attempts
    assert recovered.ok, recovered.error
    assert env.control.settings_status()["error"]["code"] == "droidcast_start_timeout"
    assert env.control.capture().value is frame
    assert env.simulator.actions == ["stop", "start"]


@droidcast_session
@pytest.mark.parametrize(
    "stage",
    [
        "preflight",
        "preflight_size",
        "rebind",
        "capture",
        "dead_input",
        "invalid_frame",
        "wrong_serial",
        "budget_exhausted",
    ],
)
def test_restart_degrades_only_screenshot_and_retains_input(
    ui_session, monkeypatch, stage
):
    from arknights_mower.utils.device.droidcast import DroidCastError
    from arknights_mower.utils.device.screenshot_backend import SIZE_GUIDANCE

    env = ui_session
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)

    env.session.adb.standard_frame_size = ready_after_restart
    helper_error = DroidCastError("http_failed", "HTTP 500")

    def fail_capture():
        if stage == "budget_exhausted" and env.simulator.actions:
            env.clock.sleep(env.session.remaining())
        raise helper_error

    capture = Mock(side_effect=fail_capture)
    monkeypatch.setattr(env.handle, "capture_frame", capture, raising=False)
    monkeypatch.setattr(
        env.handle,
        "input_alive",
        Mock(return_value=stage != "dead_input"),
        raising=False,
    )
    monkeypatch.setattr(
        env.handle,
        "standard_frame",
        Mock(return_value=None if stage == "invalid_frame" else frame),
        raising=False,
    )
    check = env.control._check_profile

    def preflight(profile):
        if (
            stage in {"preflight", "preflight_size"}
            and profile.screenshot_backend == "droidcast"
        ):
            return PreflightResult(
                False,
                "windows",
                "failed",
                profile.last_serial,
                error=PreflightError("frame_size_mismatch", f"960×540。{SIZE_GUIDANCE}")
                if stage == "preflight_size"
                else PreflightError(helper_error.code, str(helper_error)),
            )
        result = check(profile)
        if stage == "wrong_serial" and profile.screenshot_backend == "adb_gzip":
            return replace(result, serial="OTHER")
        return result

    monkeypatch.setattr(env.control, "_check_profile", preflight)
    rebind = env.control._adapter.rebind

    def bind(device, result, *, standard_capture=False):
        if stage == "rebind" and not standard_capture:
            raise helper_error
        rebind(device, result, standard_capture=standard_capture)

    monkeypatch.setattr(env.control._adapter, "rebind", bind)
    assert not env.control.capture().ok
    recovered = env.control.recover()
    if stage == "budget_exhausted":
        assert not recovered.ok
        recovered = env.control.recover()
    if stage in {"dead_input", "invalid_frame", "wrong_serial"}:
        assert not recovered.ok
        assert env.control._restart_failure is not None
        assert env.control._screenshot is None
        assert env.simulator.actions == ["stop", "start"]
        return
    assert recovered.ok, recovered.error
    assert env.simulator.actions == ["stop", "start"]
    assert (
        env.control.settings_status()["screenshot_backend"]["effective"] == "adb_gzip"
    )
    error = env.control.settings_status()["error"]
    if stage == "preflight_size":
        assert error["code"] == "droidcast_frame_failed"
        assert "960×540" in error["message"]
        assert SIZE_GUIDANCE not in error["message"]
    else:
        assert error["code"] == "droidcast_http_failed"
    assert env.conf.device.screenshot_backend == "droidcast"
    assert env.control.capture().value is frame
    assert env.control.capture_once() is frame
    assert capture.call_count == (2 if stage in {"capture", "budget_exhausted"} else 1)
    assert "rebind_adb" in env.events


@droidcast_session
@pytest.mark.parametrize("verdict", ["unauthorized", "cancelled", "ready"])
def test_repeat_restart_requires_new_evidence_after_protection(ui_session, verdict):
    env = ui_session
    _, standard = stall_capture(env)
    assert not env.control.capture().ok
    assert not env.control.recover().ok
    env.clock.sleep(30)
    if verdict == "cancelled":
        env.session.begin_shutdown()
    elif verdict == "unauthorized":
        env.session.adb.rows = [("USB-B", "unauthorized")]
    else:
        standard.side_effect = None
        standard.return_value = (1920, 1080)
    result = env.control.recover()
    assert result.ok == (verdict == "ready")
    assert env.simulator.actions == ["stop", "start"]


def timed_capture(env, monkeypatch, *, budget, setup=0):
    from arknights_mower.tests.screenshot_adb_tests import CaptureSocket
    from arknights_mower.tests.screenshot_fixtures import gzip_frame, rgba_frame
    from arknights_mower.utils.device import screenshot
    from arknights_mower.utils.device.session_io import ProductionSessionADB

    env.session.policy = RecoveryPolicy(timeout=budget, local_wait=1)
    adb = ProductionSessionADB(monotonic=env.clock.monotonic)
    adb.bind(env.session.profile)
    probe = SimpleNamespace(waits=[], frame_delay=None)

    class DelayedSocket(CaptureSocket):
        def sendall(self, data):
            super().sendall(data)
            if b"getprop" in data:
                self.output.extend(b"27")
                if setup:
                    env.clock.sleep(min(setup - 1, self.timeouts[-1]))
            elif setup and b"screencap" in data:
                env.clock.sleep(1)

        delivered = False

        def recv(self, size):
            if not self.output and not self.delivered and b"screencap" in self.sent[-1]:
                if probe.frame_delay is None or probe.frame_delay >= self.timeouts[-1]:
                    probe.waits.append(self.timeouts[-1])
                    env.clock.sleep(self.timeouts[-1])
                    raise TimeoutError("no output")
                probe.waits.append(probe.frame_delay)
                env.clock.sleep(probe.frame_delay)
                self.output.extend(gzip_frame(rgba_frame(modern=True)))
                self.delivered = True
            return super().recv(size)

    def standard(path, serial, timeout):
        if serial == "USB-B":
            return (1920, 1080)
        assert serial == "USB-A"
        return adb.standard_frame_size(path, serial, timeout)

    monkeypatch.setattr(screenshot, "time", env.clock)
    monkeypatch.setattr(screenshot, "guard_adb", Mock())
    monkeypatch.setattr(
        screenshot.socket, "create_connection", lambda *a, **kw: DelayedSocket(b"")
    )
    env.session.adb.standard_frame_size = standard
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    env.handle.capture_frame = Mock(
        side_effect=[RuntimeError("HTTP 500"), frame, frame]
    )

    env.handle.rebuild_screenshot = Mock()
    return probe, frame


@droidcast_session
def test_ready_standard_frame_still_checks_distinct_probe(ui_session):
    env = ui_session
    _, standard = stall_capture(env)
    assert not env.control.capture().ok
    standard.side_effect = None
    standard.return_value = (1920, 1080)
    selected = Mock(side_effect=PermissionError("capture denied"))
    assert not env.control.recover(frame_probe=selected).ok
    selected.assert_called_once()
    assert not env.simulator.actions


@capture_backends
def test_successful_standard_probe_is_enough_for_same_endpoint(ui_session, monkeypatch):
    env = ui_session
    probe, _ = timed_capture(env, monkeypatch, budget=10)
    env.session.adb.frame_size = env.session.adb.standard_frame_size
    assert not env.control.recover().ok
    env.clock.sleep(30)
    probe.frame_delay = 7
    result = env.control.recover()
    assert result.ok, result.error
    assert probe.waits == [10, 7]
    assert not env.simulator.actions
    assert not env.session.adb.actions


@droidcast_session
@pytest.mark.parametrize(
    ("budget", "setup", "frame_delay", "first_waits"),
    [
        (12, 8, None, [4]),
        (12, 8, 3, [3]),
        (36, 8, None, [10, 10]),
        (30, 0, None, [10, 10, 10]),
        (35, 0, None, [10, 10, 10, 5]),
        (39, 0, None, [10, 10, 10, 9]),
    ],
)
def test_exhausted_recovery_deadline_cannot_authorize_shutdown(
    ui_session, monkeypatch, budget, setup, frame_delay, first_waits
):
    env = ui_session
    probe, frame = timed_capture(env, monkeypatch, budget=budget, setup=setup)
    probe.frame_delay = frame_delay
    waits = probe.waits
    first = env.control.capture()
    assert not env.simulator.actions
    assert env.clock.now <= budget
    assert waits == first_waits
    if frame_delay:
        assert first.ok and first.value is frame
        return
    assert not first.ok
    recovered = env.control.recover()
    assert env.clock.now <= 2 * budget
    if budget == 12:
        assert not recovered.ok
        assert not env.simulator.actions
        assert env.control._restart_failure is None
        assert waits == [4, 4]
    else:
        assert isinstance(first.error.cause, FrameRecoveryExhausted)
        assert recovered.ok, recovered.error
        assert waits == first_waits + [10]
        assert env.simulator.actions == ["stop", "start"]


@capture_backends
@pytest.mark.parametrize(
    "stage", ["transport", "sdk", "request", "output", "short", "partial"]
)
def test_restart_requires_accepted_adb_capture(ui_session, stage, monkeypatch):
    from arknights_mower.tests.screenshot_adb_tests import CaptureSocket
    from arknights_mower.utils.device import screenshot
    from arknights_mower.utils.device.session_io import ProductionSessionADB

    env = ui_session
    env.session.policy = RecoveryPolicy(timeout=60, local_wait=1)
    adb = ProductionSessionADB(monotonic=env.clock.monotonic)
    adb.bind(env.session.profile)
    waits, requests = [], []
    slow_setup = stage in {"short", "partial"}

    class Socket(CaptureSocket):
        def sendall(self, data):
            super().sendall(data)
            if b"host:transport" in data and stage == "transport":
                self.output = bytearray(b"FAIL000edevice offline")
            if b"getprop" in data:
                env.clock.sleep(9 if slow_setup else 0.2)
                self.output.extend(b"invalid" if stage == "sdk" else b"27")
            if b"screencap" in data:
                requests.append(data)
                if slow_setup:
                    env.clock.sleep(9)
                if stage == "partial":
                    self.output.extend(b"partial")
                if stage == "request":
                    self.output = bytearray(b"FAIL0011Permission denied")

        def recv(self, size):
            if not self.output and b"screencap" in self.sent[-1]:
                waits.append(round(self.timeouts[-1], 2))
                env.clock.sleep(self.timeouts[-1])
                raise TimeoutError("no output")
            return super().recv(size)

    monkeypatch.setattr(screenshot, "time", env.clock)
    monkeypatch.setattr(screenshot, "guard_adb", Mock())
    monkeypatch.setattr(
        screenshot.socket, "create_connection", lambda *a, **kw: Socket(b"")
    )
    env.handle.capture_frame = Mock(
        return_value=np.zeros((1080, 1920, 3), dtype=np.uint8)
    )
    if stage == "output" and env.session.profile.screenshot_backend == "adb_gzip":
        # 普通截图包含 SDK 查询时间，持续无输出也必须进入下一轮复核。
        env.session.adb.frame_size = adb.frame_size
    else:
        env.session.adb.frame = (1080, 1920)
    assert not env.control.recover().ok
    assert not env.simulator.actions
    env.session.adb.standard_frame_size = lambda path, serial, timeout: (
        adb.standard_frame_size(path, serial, timeout)
        if serial == "USB-A"
        else (1920, 1080)
    )
    env.session.adb.frame_size = env.session.adb.standard_frame_size
    recovered = env.control.recover()
    assert bool(requests) == (stage in {"request", "output", "short", "partial"})
    if slow_setup:
        assert waits[0] == 2
        if stage == "partial":
            assert recovered.ok
            assert env.simulator.actions == ["stop", "start"]
        else:
            assert not recovered.ok
            assert not env.simulator.actions
            slow_setup = False
            assert env.control.recover().ok
            assert waits[-1] == 10
            assert env.simulator.actions == ["stop", "start"]
    elif stage == "output":
        assert waits == (
            [9.8] * 4 + [10]
            if env.conf.device.screenshot_backend == "adb_gzip"
            else [10]
        )
        assert recovered.ok, recovered.error
        assert env.simulator.actions == ["stop", "start"]
    else:
        assert not recovered.ok
        assert not env.control.recover().ok
        assert not env.simulator.actions
        assert not env.events


def use_adb_sockets(env, monkeypatch, frame_socket):
    from arknights_mower.tests.screenshot_adb_tests import CaptureSocket
    from arknights_mower.utils.device import screenshot
    from arknights_mower.utils.device.session_io import ProductionSessionADB

    def connections():
        while True:
            yield CaptureSocket(b"27")
            yield frame_socket()

    monkeypatch.setattr(screenshot, "guard_adb", Mock())
    monkeypatch.setattr(
        screenshot.socket, "create_connection", Mock(side_effect=connections())
    )
    probe = ProductionSessionADB(monotonic=env.clock.monotonic)
    probe.bind(env.session.profile)
    env.session.adb.frame_size = probe.frame_size
    env.session.adb.standard_frame_size = probe.standard_frame_size
    env.control._adapter.rebind = Mock()
    env.handle.capture_frame = Mock(
        return_value=np.zeros((1080, 1920, 3), dtype=np.uint8)
    )


@capture_backends
@pytest.mark.parametrize(
    "stage", ["send", "read", "request_eof", "confirm", "confirm_eof", "persistent"]
)
def test_capture_disconnect_retries_without_stopping(ui_session, stage, monkeypatch):
    from arknights_mower.tests.screenshot_adb_tests import CaptureSocket
    from arknights_mower.tests.screenshot_fixtures import gzip_frame, rgba_frame

    env = ui_session
    adb = env.session.adb
    confirming = stage in {"confirm", "confirm_eof"}
    if confirming:
        adb.frame = (1080, 1920)
        assert not env.control.recover().ok
        adb.actions.clear()

    def frame_socket():
        sock = CaptureSocket(b"")
        if stage == "send":
            sock.sendall = Mock(side_effect=[None, ConnectionResetError("send")])
        elif stage == "request_eof":
            sock.output = bytearray(b"OKAYOK")
        elif stage in {"read", "confirm", "persistent"}:
            sock.recv = Mock(
                side_effect=[b"OKAY", b"OKAY", ConnectionResetError("read")]
            )
        return sock

    sockets = Mock(side_effect=frame_socket)
    if stage != "persistent":
        sockets.side_effect = [
            frame_socket(),
            CaptureSocket(gzip_frame(rgba_frame(modern=True))),
        ]
    use_adb_sockets(env, monkeypatch, sockets)
    result = env.control.recover()
    if stage == "persistent":
        assert not result.ok
        assert not env.control.recover().ok
    else:
        assert result.ok, result.error
        assert sockets.call_count == 2
        assert adb.actions == ([] if confirming else ["USB-A"])
    assert not env.simulator.actions


@capture_backends
@pytest.mark.parametrize("detail", [[], [b"0007", b"off"]])
def test_adb_rejection_survives_disconnect(ui_session, monkeypatch, detail):
    from arknights_mower.tests.screenshot_adb_tests import CaptureSocket

    def rejected():
        sock = CaptureSocket(b"")
        sock.recv = Mock(
            side_effect=[b"OKAY", b"FAIL", *detail, ConnectionResetError()]
        )
        return sock

    use_adb_sockets(ui_session, monkeypatch, rejected)
    result = ui_session.control.recover()
    assert not result.ok
    assert not ui_session.session.adb.actions
    assert ui_session.session.last.code == "capture_blocked"
    assert not ui_session.simulator.actions


@capture_backends
@pytest.mark.parametrize(
    ("display", "width", "height", "noisy"),
    [
        ("Physical size: 1920x1080\nOverride size: 1280x720", 1280, 720, False),
        ("Physical size: 1440x2560\nOverride size: 720x1280", 1280, 720, False),
        ("Physical size: 2560x1440", 2560, 1440, False),
        ("Physical size: 1440x2560", 2560, 1440, False),
        ("Physical size: 1440x2560", 2560, 1440, True),
    ],
)
def test_matching_wrong_landscape_size_does_not_restart(
    ui_session, monkeypatch, display, width, height, noisy
):
    import struct

    from arknights_mower.tests.screenshot_adb_tests import CaptureSocket
    from arknights_mower.tests.screenshot_fixtures import gzip_frame, rgba_frame
    from arknights_mower.utils.device.screenshot import MAX_COMPRESSED_BYTES

    env = ui_session
    env.session.adb.size = display
    size = width * height * 4
    pixels = np.random.default_rng(0).bytes(size) if noisy else bytes(size)
    output = gzip_frame(struct.pack("<IIII", width, height, 1, 1) + pixels)
    assert (len(output) > MAX_COMPRESSED_BYTES) == noisy
    use_adb_sockets(env, monkeypatch, lambda: CaptureSocket(output))
    for _ in range(4):
        result = env.control.recover()
        assert not result.ok
        env.clock.sleep(30)
    assert not env.simulator.actions
    assert result.error.code == "frame_size_mismatch"
    assert not env.session.adb.actions
    assert f"{width}×{height}" in result.error.message
    output = gzip_frame(rgba_frame(modern=True))
    assert env.control.recover().ok
    assert not env.simulator.actions


@capture_backends
@pytest.mark.parametrize("missing", ["once", "persistent"])
def test_unreadable_display_does_not_turn_landscape_into_restart(ui_session, missing):
    env = ui_session
    adb = env.session.adb
    adb.frame = (1280, 720)
    adb.size = "Physical size: 1280x720"
    assert env.control.recover().error.code == "frame_size_mismatch"

    def display_size(*args):
        if missing == "persistent":
            return ""
        if adb.display_size.call_count == 1:
            raise TimeoutError("wm size")
        return adb.size

    adb.display_size = Mock(side_effect=display_size)
    for _ in range(3):
        env.clock.sleep(30)
        result = env.control.recover()
        assert not result.ok
        assert not env.simulator.actions
    assert adb.display_size.call_count > 3
    assert not adb.actions
    assert env.session.last.code == (
        "frame_size_mismatch" if missing == "once" else "frame_unconfirmed"
    )


@capture_backends
@pytest.mark.parametrize("previous", ["disconnect", "size"])
def test_one_corrupt_frame_after_non_failure_does_not_restart(
    ui_session, monkeypatch, previous
):
    from arknights_mower.tests.screenshot_adb_tests import CaptureSocket
    from arknights_mower.tests.screenshot_fixtures import gzip_frame, rgba_frame

    env = ui_session
    if previous == "disconnect":
        use_adb_sockets(env, monkeypatch, lambda: CaptureSocket(b""))
    else:
        env.session.adb.frame = (1280, 720)
        env.session.adb.size = "Physical size: 1280x720"
    assert not env.control.recover().ok
    env.clock.sleep(30)
    shots = Mock(
        side_effect=[
            CaptureSocket(b"bad frame"),
            CaptureSocket(gzip_frame(rgba_frame(modern=True))),
        ]
    )
    use_adb_sockets(env, monkeypatch, shots)
    assert env.control.recover().ok
    assert shots.call_count == 2
    assert not env.simulator.actions


@capture_backends
@pytest.mark.parametrize("damage", ["gzip", "pixels", "trailing"])
def test_corrupted_landscape_frame_is_not_a_display_setting(
    ui_session, monkeypatch, damage
):
    import struct

    from arknights_mower.tests.screenshot_adb_tests import CaptureSocket
    from arknights_mower.tests.screenshot_fixtures import gzip_frame, rgba_frame

    env = ui_session
    env.session.adb.size = "Physical size: 1280x720"
    raw = struct.pack("<IIII", 1280, 720, 1, 1) + bytes(1280 * 720 * 4)
    if damage == "gzip":
        broken = gzip_frame(raw)[:-8]
    elif damage == "pixels":
        broken = gzip_frame(raw[:-4])
    else:
        broken = gzip_frame(raw) + b"trailing"
    valid = gzip_frame(rgba_frame(modern=True))
    use_adb_sockets(
        env,
        monkeypatch,
        lambda: CaptureSocket(valid if env.simulator.serial == "USB-B" else broken),
    )
    first = env.control.recover()
    assert not first.ok and first.error.code == "frame_failed"
    assert not env.simulator.actions
    assert env.control.recover().ok
    assert env.simulator.actions == ["stop", "start"]


@droidcast_session
@pytest.mark.parametrize(
    ("query_delays", "frame_delay", "waits", "actions"),
    [
        ([3], 1, [1], []),
        ([10], 1, [1], []),
        ([3], None, [10], ["stop", "start"]),
        ([10], None, [9], []),
        ([3, 3], 1, [10, 1], []),
    ],
)
def test_manager_timeout_invalidates_first_stop(
    ui_session, monkeypatch, query_delays, frame_delay, waits, actions
):
    env = ui_session
    probe, frame = timed_capture(env, monkeypatch, budget=30)
    assert not env.control.capture().ok
    env.clock.sleep(30)
    inspect = env.simulator.inspect
    # 前三次探测耗尽第一轮时间，第四次起在每次取图后模拟一次查询超时。
    delays = dict(enumerate(query_delays, start=4))

    def delayed_check(profile, timeout):
        if env.handle.closed and len(probe.waits) in delays:
            env.clock.sleep(delays.pop(len(probe.waits)))
            if not delays:
                probe.frame_delay = frame_delay
            raise TimeoutError("manager unavailable")
        return inspect(profile, timeout)

    monkeypatch.setattr(env.simulator, "inspect", delayed_check)
    recovered = env.control.recover()
    assert env.simulator.actions == actions
    assert not delays
    assert probe.waits == [10] * 4 + waits
    assert env.clock.now <= 90
    if not actions and frame_delay is None:
        assert not recovered.ok
        assert env.session.restart_state.phase == "checking"
        probe.frame_delay = 1
        recovered = env.control.recover()
        assert not env.simulator.actions
    assert recovered.ok, recovered.error
    assert env.control.capture().value is frame


def expire_before_first_stop(env, monkeypatch):
    probe, frame = timed_capture(env, monkeypatch, budget=30)
    assert not env.control.capture().ok
    assert probe.waits == [10, 10, 10]
    env.clock.sleep(30)
    inspect = env.simulator.inspect

    def slow_manager(profile, timeout):
        if env.handle.closed:
            env.clock.sleep(timeout)
            raise TimeoutError("manager unavailable")
        return inspect(profile, timeout)

    monkeypatch.setattr(env.simulator, "inspect", slow_manager)
    assert not env.control.recover().ok
    assert env.clock.now == 90
    assert probe.waits == [10] * 4
    assert not env.simulator.actions
    failure = env.control._restart_failure
    assert failure is not None and env.session.restart_state.phase == "checking"
    monkeypatch.setattr(env.simulator, "inspect", inspect)
    env.clock.sleep(30)

    return probe, frame


@droidcast_session
@pytest.mark.parametrize("stage", ["reset", "eof", "persistent", "changed"])
def test_disconnect_before_pending_stop_retries_in_same_budget(
    ui_session, monkeypatch, stage
):
    from arknights_mower.tests.screenshot_adb_tests import CaptureSocket
    from arknights_mower.tests.screenshot_fixtures import gzip_frame, rgba_frame

    env = ui_session
    expire_before_first_stop(env, monkeypatch)
    interrupted = CaptureSocket(b"")
    if stage == "reset":
        interrupted.recv = Mock(
            side_effect=[b"OKAY", b"OKAY", ConnectionResetError("read")]
        )
    if stage == "changed":
        env.simulator.serial = "USB-C"
        env.session.adb.rows = [("USB-C", "device")]
    shots = Mock(
        side_effect=[interrupted, CaptureSocket(gzip_frame(rgba_frame(modern=True)))]
    )
    if stage == "persistent":
        shots.side_effect = lambda: CaptureSocket(b"")
    use_adb_sockets(env, monkeypatch, shots)
    begin = env.clock.now
    result = env.control.recover()
    assert not env.simulator.actions
    if stage == "persistent":
        assert not result.ok and shots.call_count > 1
        assert env.clock.now - begin == env.session.policy.timeout
        return
    if stage == "changed":
        assert not result.ok and shots.call_count == 1
        return
    assert result.ok and result.serial == "USB-A"
    assert shots.call_count == 2
    assert env.clock.now - begin < env.session.policy.timeout


@droidcast_session
@pytest.mark.parametrize("outcome", ["ready", "timeout", "stopped"])
def test_unused_first_restart_requires_fresh_frame_evidence(
    ui_session, monkeypatch, outcome
):
    env = ui_session
    probe, frame = expire_before_first_stop(env, monkeypatch)
    if outcome == "ready":
        probe.frame_delay = 1
    elif outcome == "stopped":
        env.simulator.state = "stopped"
        env.session.adb.rows = []

    result = env.control.recover()
    assert result.ok, result.error
    if outcome == "ready":
        assert not env.simulator.actions
        assert probe.waits == [10] * 4 + [1]
        assert result.serial == "USB-A"
    elif outcome == "stopped":
        assert env.simulator.actions == ["start"]
    else:
        assert probe.waits == [10] * 5
        assert env.simulator.actions == ["stop", "start"]
    assert env.control._restart_failure is None
    assert env.control.capture().value is frame


@droidcast_session
@pytest.mark.parametrize("outcome", ["rejected", "partial", "changed_endpoint"])
def test_recheck_before_first_stop_requires_current_capture_failure(
    ui_session, monkeypatch, outcome
):
    env = ui_session
    probe, _ = expire_before_first_stop(env, monkeypatch)
    failure = env.control._restart_failure
    with monkeypatch.context() as patch:
        if outcome == "changed_endpoint":
            patch.setattr(env.simulator, "serial", "USB-C")
            patch.setattr(env.session.adb, "rows", [("USB-C", "device")])
            error = TimeoutError("no output")
        elif outcome == "partial":
            error = TimeoutError("partial output")
        else:
            error = ADBRequestError("request rejected")
        patch.setattr(env.session.adb, "standard_frame_size", Mock(side_effect=error))
        assert not env.control.recover().ok
    assert env.control._restart_failure is failure
    expected = ["stop", "start"] if outcome == "partial" else []
    assert env.simulator.actions == expected
    probe.frame_delay = 1
    assert env.control.recover().ok
    assert env.simulator.actions == expected


@droidcast_session
def test_endpoint_changed_before_first_stop_requires_new_observation(
    ui_session, monkeypatch
):
    env = ui_session
    probe, _ = expire_before_first_stop(env, monkeypatch)
    inspect = env.simulator.inspect

    def drift(profile, timeout):
        instance = inspect(profile, timeout)
        if len(probe.waits) == 5:
            return replace(instance, serial="USB-C")
        return instance

    monkeypatch.setattr(env.simulator, "inspect", drift)
    assert not env.control.recover().ok
    assert probe.waits == [10] * 5
    assert not env.simulator.actions
    assert env.session.restart_state.phase == "checking"


@droidcast_session
@pytest.mark.parametrize("error", [OSError, TimeoutError])
def test_first_restart_recheck_never_reissues_uncertain_stop(
    ui_session, monkeypatch, error
):
    env = ui_session
    probe, _ = expire_before_first_stop(env, monkeypatch)

    def uncertain_stop(profile, timeout, *, on_request):
        on_request()
        env.simulator.actions.append("stop")
        raise error("lost stop acknowledgement")

    monkeypatch.setattr(env.simulator, "stop", uncertain_stop)
    assert not env.control.recover().ok
    assert not env.control.recover().ok
    assert probe.waits == [10] * 5
    assert env.simulator.actions == ["stop"]


@droidcast_session
@pytest.mark.parametrize("event", ["manager_timeout", "expired", "changed_endpoint"])
def test_repeat_stop_requires_current_observation(ui_session, monkeypatch, event):
    env = ui_session
    frame, standard = stall_capture(env)
    assert not env.control.capture().ok
    assert not env.control.recover().ok
    assert env.simulator.actions == ["stop", "start"]
    env.clock.sleep(30)
    standard.reset_mock()
    inspect = env.simulator.inspect

    def final_check(profile, timeout):
        instance = inspect(profile, timeout)
        if not standard.called or standard.side_effect is None:
            return instance
        standard.side_effect = None
        standard.return_value = (1920, 1080)
        if event == "manager_timeout":
            env.clock.sleep(3)
            raise TimeoutError("manager unavailable")
        if event == "changed_endpoint":
            return replace(instance, serial="USB-C")
        env.clock.sleep(timeout)
        return instance

    monkeypatch.setattr(env.simulator, "inspect", final_check)
    recovered = env.control.recover()
    if event != "manager_timeout":
        assert not recovered.ok
        assert env.session.restart_state.phase == "starting"
        recovered = env.control.recover()
    assert recovered.ok, recovered.error
    assert env.simulator.actions == ["stop", "start"]
    assert env.control.capture().value is frame
