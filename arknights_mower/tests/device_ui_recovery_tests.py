"""界面失活恢复的原实例权限、资源释放和不重放行为。"""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from arknights_mower.tests.device_session_tests import ADB, Clock, Preflight, Simulator
from arknights_mower.utils.config.conf import Conf
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.device.application import DeviceControl
from arknights_mower.utils.device.endpoint_identity import CONFIRMED_START_PRESETS
from arknights_mower.utils.device.io_budget import device_io_budget
from arknights_mower.utils.device.preflight import PreflightError, PreflightResult
from arknights_mower.utils.device.recovery import (
    DeviceRecoveryError,
    UIUnresponsiveError,
)
from arknights_mower.utils.device.screenshot import FrameOutputTimeout, FrameWaitLimited
from arknights_mower.utils.device.session import (
    DeviceSession,
    FrameRecoveryExhausted,
    RecoveryPolicy,
)
from arknights_mower.utils.device.touch_backend import TouchFailure


@pytest.fixture
def ui_session(request):
    events = []
    conf = Conf(
        device={
            "preset_id": "windows.mumu12",
            "instance_id": "0",
            "last_serial": "USB-A",
            **getattr(request, "param", {}),
        }
    )
    clock, adb, simulator = Clock(), ADB(), Simulator()
    simulator.state, simulator.serial = "running", "USB-A"
    adb.rows, adb.boot = [("USB-A", "device")], "1"

    class Handle:
        device_id = "USB-A"
        closed = False
        close_error = None
        probe_error = None

        def close(self):
            events.append("close")
            if self.close_error is not None:
                raise self.close_error
            self.closed = True

        def _probe_ui_responsive(self):
            events.append("probe")
            if self.probe_error is not None:
                raise self.probe_error

    handle = Handle()

    class Adapter:
        def open_verified(self, configuration, result):
            return handle

        def rebind(self, device, result, *, standard_capture=False):
            assert device is handle
            assert device.closed
            events.append("rebind_adb" if standard_capture else "rebind")
            device.closed = False
            device.device_id = result.serial

    stop, start = simulator.stop, simulator.start

    def stopping(profile, timeout):
        assert handle.closed
        events.append("stop")
        return stop(profile, timeout)

    def starting(profile, timeout):
        assert simulator.state == "stopped"
        events.append("start")
        return start(profile, timeout)

    def ready():
        simulator.state, simulator.serial = "running", "USB-B"
        adb.rows = [("USB-B", "device")]

    simulator.stop, simulator.start, simulator.on_start = stopping, starting, ready
    session = DeviceSession(
        adb,
        simulator,
        clock=clock,
        policy=RecoveryPolicy(timeout=12, local_wait=1, shutdown_wait=3),
    )
    control = DeviceControl(
        lambda: conf, Adapter(), session=session, preflight=Preflight()
    )
    assert control.start().ok
    yield SimpleNamespace(
        control=control,
        session=session,
        simulator=simulator,
        handle=handle,
        events=events,
        clock=clock,
        conf=conf,
    )
    handle.close_error = None
    control.close()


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
@pytest.mark.parametrize("first_byte_timeout", [True, False])
def test_droidcast_runtime_recovers_bound_instance_once(
    ui_session, monkeypatch, first_byte_timeout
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
    timeout_type = FrameOutputTimeout if first_byte_timeout else TimeoutError

    def standard(adb_path, serial, timeout):
        if serial == "USB-A":
            raise timeout_type("timed out")
        return 1920, 1080

    monkeypatch.setattr(env.session.adb, "standard_frame_size", standard)

    assert not env.control.capture().ok
    assert env.events == []
    if not first_byte_timeout:
        assert not env.control.recover().ok
        assert env.control._restart_failure is None
        assert env.simulator.actions == []
        return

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


def stall_capture(env):
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    env.handle.capture_frame = Mock(
        side_effect=[RuntimeError("HTTP 500"), frame, frame]
    )
    env.session.adb.standard_frame_size = Mock(
        side_effect=FrameOutputTimeout("no frame")
    )
    return frame, env.session.adb.standard_frame_size


def ready_after_restart(adb_path, serial, timeout):
    if serial == "USB-A":
        raise FrameOutputTimeout("no frame")
    return (1920, 1080)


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
@pytest.mark.parametrize("after_launch", ["frame_timeout", "offline", "stopped"])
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
            env.session.adb.rows = [("USB-A", "device")]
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
@pytest.mark.parametrize("response", ["empty", "bad_image", "decoder_error"])
def test_invalid_droidcast_response_after_restart_uses_standard_frame(
    ui_session, monkeypatch, response
):
    import cv2

    env = ui_session
    helper, frame = restarted_droidcast(env)
    helper.http.data = b"" if response == "empty" else b"broken image"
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
        if stage == "preflight" and profile.screenshot_backend == "droidcast":
            return PreflightResult(
                False,
                "windows",
                "failed",
                profile.last_serial,
                error=PreflightError(helper_error.code, str(helper_error)),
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
    assert env.control.settings_status()["error"]["code"] == "droidcast_http_failed"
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
def test_only_full_wait_after_accepted_screencap_can_restart(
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


@droidcast_session
@pytest.mark.parametrize("case", ["short_only", "partial_output", "changed_serial"])
def test_inconclusive_last_probe_cannot_authorize_restart(
    ui_session, monkeypatch, case
):
    env = ui_session
    env.session.policy = RecoveryPolicy(
        timeout=9 if case == "short_only" else 35, local_wait=1
    )
    probes = []

    def standard(adb, serial, timeout):
        probes.append((serial, timeout))
        env.clock.sleep(min(timeout, 10))
        if timeout >= 10:
            raise FrameOutputTimeout("no output")
        if case == "partial_output":
            raise TimeoutError("partial output")
        raise FrameWaitLimited("short")

    def reconnect():
        if case == "changed_serial" and env.clock.now >= 30:
            env.simulator.serial = "USB-C"
            env.session.adb.rows = [("USB-C", "device")]

    env.session.adb.on_recover = reconnect
    monkeypatch.setattr(env.session.adb, "standard_frame_size", standard)
    monkeypatch.setattr(
        env.handle,
        "capture_frame",
        Mock(side_effect=RuntimeError("HTTP 500")),
        raising=False,
    )
    result = env.control.capture()
    assert not result.ok
    assert not isinstance(result.error.cause, FrameRecoveryExhausted)
    assert probes[-1][1] < 10
    if case == "changed_serial":
        assert probes[-1][0] == "USB-C"
    assert env.control._restart_failure is None
    assert not env.simulator.actions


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
    assert failure is not None and not failure.stop_requested
    monkeypatch.setattr(env.simulator, "inspect", inspect)
    env.clock.sleep(30)

    return probe, frame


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
@pytest.mark.parametrize("outcome", ["short_wait", "partial", "changed_endpoint"])
def test_inconclusive_first_restart_recheck_retains_recovery(
    ui_session, monkeypatch, outcome
):
    env = ui_session
    probe, _ = expire_before_first_stop(env, monkeypatch)
    failure = env.control._restart_failure
    with monkeypatch.context() as patch:
        if outcome == "changed_endpoint":
            patch.setattr(env.simulator, "serial", "USB-C")
            patch.setattr(env.session.adb, "rows", [("USB-C", "device")])
            error = FrameOutputTimeout("no output")
        elif outcome == "partial":
            error = TimeoutError("partial output")
        else:
            error = FrameWaitLimited("short wait")
        patch.setattr(env.session.adb, "standard_frame_size", Mock(side_effect=error))
        assert not env.control.recover().ok
    assert env.control._restart_failure is failure
    assert not env.simulator.actions
    probe.frame_delay = 1
    assert env.control.recover().ok
    assert not env.simulator.actions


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
    assert not env.control._restart_failure.stop_requested


@droidcast_session
def test_first_restart_recheck_never_reissues_uncertain_stop(ui_session, monkeypatch):
    env = ui_session
    probe, _ = expire_before_first_stop(env, monkeypatch)

    def uncertain_stop(profile, timeout):
        env.simulator.actions.append("stop")
        raise OSError("lost stop acknowledgement")

    monkeypatch.setattr(env.simulator, "stop", uncertain_stop)
    assert not env.control.recover().ok
    assert not env.control.recover().ok
    assert probe.waits == [10] * 5
    assert env.simulator.actions == ["stop"]


@droidcast_session
def test_unused_repeat_restart_authority_expires_with_cycle(ui_session, monkeypatch):
    env = ui_session
    _, standard = stall_capture(env)
    assert not env.control.capture().ok
    assert not env.control.recover().ok
    assert env.simulator.actions == ["stop", "start"]
    env.clock.sleep(30)
    standard.reset_mock()
    inspect = env.simulator.inspect

    def slow_inspect(profile, timeout):
        if standard.called:
            env.clock.sleep(timeout)
        return inspect(profile, timeout)

    monkeypatch.setattr(env.simulator, "inspect", slow_inspect)
    assert not env.control.recover().ok
    assert env.control._restart_failure.start_requested
    monkeypatch.setattr(env.simulator, "inspect", inspect)
    standard.side_effect = None
    standard.return_value = (1920, 1080)
    assert env.control.recover().ok
    assert env.simulator.actions == ["stop", "start"]


def fail_ui(env):
    operation = Mock(side_effect=UIUnresponsiveError())
    result = env.control.execute(operation)
    assert not result.ok
    return operation


def test_cleanup_reconnect_rejects_changed_endpoint_before_display_reads(
    ui_session, monkeypatch
):
    env = ui_session
    fail_ui(env)
    env.handle.close_error = RuntimeError("retained handle")
    env.simulator.serial = "USB-B"
    env.session.adb.rows = [("USB-B", "device")]
    display, frame = Mock(), Mock()
    monkeypatch.setattr(env.session.adb, "display_size", display)
    monkeypatch.setattr(env.session.adb, "standard_frame_size", frame)

    result = env.control.recover()

    assert not result.ok
    assert env.control._cleanup_device is env.handle
    assert not env.handle.closed
    assert env.events == ["close"]
    assert env.simulator.actions == []
    display.assert_not_called()
    frame.assert_not_called()


def test_ui_restart_prepares_new_endpoint_before_its_first_frame(
    ui_session, monkeypatch, tmp_path
):
    from arknights_mower.tests.device_preparation_tests import DisplayIO, SerialLocks
    from arknights_mower.utils.device.preparation import PreparationSession
    from arknights_mower.utils.device.preparation_store import RecoveryStore

    env = ui_session
    locks = SerialLocks()
    preparation = PreparationSession(DisplayIO(), RecoveryStore(tmp_path), locks)
    env.control._preparation = preparation
    preparation.begin(
        env.conf.device.model_copy(update={"adb_path": env.session.adb_path})
    )
    fail_ui(env)

    def frame(adb_path, serial, timeout):
        assert serial == "USB-B"
        assert locks.held == {serial}
        return (1920, 1080)

    monkeypatch.setattr(env.session.adb, "standard_frame_size", frame)
    result = env.control.recover()
    assert result.ok, result.error
    assert result.serial == "USB-B"
    assert locks.held == {"USB-B"}
    assert env.conf.device.last_serial == "USB-A"


def test_restart_releases_handles_rebinds_same_device_and_preserves_input_pause(
    ui_session,
):
    env = ui_session
    operation = fail_ui(env)
    pause = TouchFailure(
        env.conf.device, "windows", TimeoutError("delivery"), delivery_unknown=True
    )
    env.control.pause_dispatch(pause)
    result = env.control.recover()
    assert result.ok, result.error
    assert result.value is env.handle
    assert result.serial == "USB-B"
    assert result.helpers_rebuilt
    assert result.status == "paused"
    assert env.events == ["close", "stop", "start", "rebind", "probe"]
    assert env.simulator.bindings and set(env.simulator.bindings) == {
        ("windows.mumu12", "0")
    }
    operation.assert_called_once_with(env.handle)
    blocked = env.control.execute(Mock())
    assert not blocked.ok and blocked.error.cause is pause
    assert env.conf.device.last_serial == "USB-A"


def test_dispatch_recovery_retries_preflight_without_restarting_again(
    ui_session, monkeypatch
):
    import sys
    from datetime import datetime
    from threading import Event

    from arknights_mower.utils import config
    from arknights_mower.utils.device import recovery

    monkeypatch.setitem(sys.modules, "arknights_mower.utils.skland", Mock())
    from arknights_mower import __main__ as main

    env = ui_session
    operation = fail_ui(env)
    failure = env.control._restart_failure
    check = env.control._check_profile
    env.control._check_profile = Mock(
        return_value=PreflightResult(
            False,
            "windows",
            "failed",
            "USB-B",
            error=PreflightError("frame_failed", "暂未取得有效截图"),
        )
    )

    first = env.control.recover()

    assert not first.ok and first.error.code == "frame_failed"
    assert env.control._device is env.handle
    assert env.control._restart_failure is failure
    assert failure.stop_requested and failure.start_requested
    assert env.simulator.actions == ["stop", "start"]
    env.control._check_profile = check
    task = SimpleNamespace(time=datetime(2026, 10, 20, 12, 30))
    pending = [task]
    scheduler = SimpleNamespace(
        device=env.handle,
        tasks=pending,
        recog=SimpleNamespace(device=env.handle, update=Mock()),
    )
    monkeypatch.setattr(config, "stop_mower", Event())
    monkeypatch.setattr(main, "device_control", env.control)
    monkeypatch.setattr(main, "csleep", Mock())
    monkeypatch.setattr(recovery, "csleep", Mock())

    assert main._resume_device_dispatch(scheduler, failure) is env.handle

    assert scheduler.tasks is pending and scheduler.tasks == [task]
    assert task.time == datetime(2026, 10, 20, 12, 30)
    scheduler.recog.update.assert_called_once_with()
    assert env.control._restart_failure is None
    assert env.events == ["close", "stop", "start", "close", "rebind", "probe"]
    assert env.simulator.actions == ["stop", "start"]
    operation.assert_called_once_with(env.handle)


def test_cancellation_during_restart_preflight_still_releases_owner(ui_session):
    env = ui_session
    fail_ui(env)
    failure = env.control._restart_failure
    env.control._check_profile = Mock(side_effect=MowerExit("cancelled"))

    result = env.control.recover()

    assert not result.ok and result.error.code == "cancelled"
    assert env.control._device is None
    assert env.control._restart_failure is failure
    assert env.simulator.actions == ["stop", "start"]
    assert env.events == ["close", "stop", "start", "close"]


@pytest.mark.parametrize(
    "preset",
    sorted(CONFIRMED_START_PRESETS)
    + ["manual.other", "manual.physical", "windows.bluestacks5", "macos.mumu_pro"],
)
def test_no_full_restart_authority_preserves_original_target(ui_session, preset):
    env = ui_session
    env.session.profile = env.session.profile.model_copy(update={"preset_id": preset})
    fail_ui(env)
    result = env.control.recover()
    assert not result.ok
    assert "stop" not in env.events and "start" not in env.events
    assert env.control._device is env.handle


def test_changed_binding_never_restarts_another_instance(ui_session):
    env = ui_session
    fail_ui(env)
    env.session.profile = env.session.profile.model_copy(update={"instance_id": "1"})
    assert not env.control.recover().ok
    assert env.simulator.actions == []


def test_unknown_manager_state_requires_a_new_confirmed_observation(ui_session):
    env = ui_session
    fail_ui(env)
    env.simulator.state = "unknown"
    assert not env.control.recover().ok
    assert env.simulator.actions == []
    env.simulator.state = "running"
    assert env.control.recover().ok
    assert env.simulator.actions == ["stop", "start"]


def test_failed_handle_cleanup_blocks_stop_and_retains_owner_for_later_cleanup(
    ui_session,
):
    env = ui_session
    fail_ui(env)
    env.handle.close_error = RuntimeError("owned helper still running")
    first = env.control.recover()
    assert not first.ok
    assert first.error.code == "close_failed"
    assert env.control._device is env.handle
    assert env.simulator.actions == []
    env.handle.close_error = None
    assert env.control.recover().ok
    assert env.simulator.actions == ["stop", "start"]


@pytest.mark.parametrize("target_change", ["binding", "unknown", "serial"])
def test_cleanup_reconnect_rejects_unconfirmed_original_target(
    ui_session, target_change
):
    env = ui_session
    fail_ui(env)
    failure = env.control._restart_failure
    env.handle.close_error = RuntimeError("owned helper needs original transport")
    env.session.adb.rows = [("USB-A", "offline")]
    if target_change == "binding":
        env.session.profile = env.session.profile.model_copy(
            update={"instance_id": "1"}
        )
    elif target_change == "unknown":
        env.simulator.state = "unknown"
    else:
        env.simulator.serial = "USB-B"

    assert not env.control.recover().ok

    assert env.session.adb.actions == []
    assert env.simulator.actions == []
    assert env.control._device is env.handle
    assert env.control._cleanup_device is env.handle
    assert env.control._restart_failure is failure
    assert not failure.stop_requested


def test_cleanup_retry_observes_transport_despite_rejected_reconnect_ack(ui_session):
    env = ui_session
    fail_ui(env)
    env.handle.close_error = RuntimeError("owned helper needs original transport")
    env.session.adb.rows = [("USB-A", "offline")]
    recover = env.session.adb.recover

    def reconnect(adb_path, serial, timeout):
        recover(adb_path, serial, timeout)
        env.session.adb.rows = [("USB-A", "device")]
        env.handle.close_error = None
        return False

    env.session.adb.recover = reconnect
    result = env.control.recover()

    assert result.ok, result.error
    assert result.value is env.handle
    assert env.session.adb.actions == ["USB-A"]
    assert env.simulator.actions == ["stop", "start"]


def test_parent_expiration_during_failed_cleanup_prevents_transport_reconnect(
    ui_session,
):
    env = ui_session
    fail_ui(env)
    failure = env.control._restart_failure

    def slow_close():
        env.clock.sleep(2)
        raise RuntimeError("owned helper needs original transport")

    env.handle.close = slow_close

    def parent_remaining():
        if env.clock.now >= 2:
            raise DeviceRecoveryError("parent budget exhausted")
        return 2 - env.clock.now

    with pytest.raises(DeviceRecoveryError, match="parent budget"):
        with device_io_budget(parent_remaining):
            assert not env.control.recover().ok

    assert env.session.adb.actions == []
    assert env.simulator.actions == []
    assert env.control._restart_failure is failure
    assert env.control._cleanup_device is env.handle


def test_lost_stop_acknowledgement_does_not_repeat_stop_across_recovery_budgets(
    ui_session,
):
    env = ui_session
    fail_ui(env)

    def uncertain_stop(profile, timeout):
        env.simulator.actions.append("stop")
        raise OSError("lost stop acknowledgement")

    env.simulator.stop = uncertain_stop
    assert not env.control.recover().ok
    assert not env.control.recover().ok
    assert env.simulator.actions == ["stop"]
    assert env.clock.now == 3
    env.simulator.state = "stopped"
    assert env.control.recover().ok
    assert env.simulator.actions == ["stop", "start"]


def test_start_waits_for_confirmed_stop_and_does_not_reissue_stop(ui_session):
    env = ui_session
    fail_ui(env)

    def slow_stop(profile, timeout):
        env.simulator.actions.append("stop")
        env.simulator.state = "starting"
        return True

    env.simulator.stop = slow_stop
    assert not env.control.recover().ok
    assert env.clock.now == 3
    assert env.simulator.actions == ["stop"]
    env.simulator.state = "stopped"
    assert env.control.recover().ok
    assert env.simulator.actions == ["stop", "start"]


def test_lost_start_acknowledgement_never_replays_start_or_stop(ui_session):
    env = ui_session
    fail_ui(env)
    start = env.simulator.start

    def uncertain_start(profile, timeout):
        start(profile, timeout)
        raise OSError("lost start acknowledgement")

    env.simulator.start = uncertain_start
    assert not env.control.recover().ok
    assert env.control.recover().ok
    assert env.simulator.actions == ["stop", "start"]


def test_restart_marker_is_released_only_by_a_real_successful_ui_probe(ui_session):
    env = ui_session
    fail_ui(env)
    env.handle.probe_error = UIUnresponsiveError()
    assert not env.control.recover().ok
    assert not env.control.recover().ok
    assert env.simulator.actions == ["stop", "start"]
    env.handle.probe_error = None
    assert env.control.recover().ok
    fail_ui(env)
    assert env.control.recover().ok
    assert env.simulator.actions == ["stop", "start", "stop", "start"]


@pytest.mark.parametrize("changed_target", [False, True])
def test_independent_new_session_does_not_inherit_closed_owner_ui_failure(
    ui_session, changed_target
):
    env = ui_session
    fail_ui(env)
    failure = env.control._restart_failure
    assert env.control.close().ok
    assert env.control._restart_failure is failure
    if changed_target:
        env.conf.device.instance_id = "1"

    assert env.control.start().ok
    assert env.control.recover().ok

    assert env.simulator.actions == []
    assert env.control._restart_failure is None
    assert env.session.profile.instance_id == ("1" if changed_target else "0")


def test_failed_close_does_not_retire_original_ui_failure_or_allow_new_session(
    ui_session,
):
    env = ui_session
    fail_ui(env)
    failure = env.control._restart_failure
    env.handle.close_error = RuntimeError("owned helper still running")

    assert not env.control.close().ok
    assert not env.control.start().ok

    assert env.control._restart_failure is failure
    assert env.simulator.actions == []


def test_failed_independent_start_retains_original_ui_failure(ui_session):
    env = ui_session
    fail_ui(env)
    failure = env.control._restart_failure
    assert env.control.close().ok
    env.control._adapter.open_verified = Mock(
        side_effect=DeviceRecoveryError("new session failed")
    )

    assert not env.control.start().ok

    assert env.control._restart_failure is failure
    assert env.simulator.actions == []


def test_existing_session_start_does_not_retire_ui_failure(ui_session):
    env = ui_session
    fail_ui(env)
    failure = env.control._restart_failure

    assert not env.control.start().ok

    assert env.control._restart_failure is failure
    assert env.control.recover().ok
    assert env.simulator.actions == ["stop", "start"]


def test_dead_rebuilt_input_cannot_report_recovery_or_authorize_another_restart(
    ui_session,
):
    env = ui_session
    fail_ui(env)
    env.handle.input_alive = Mock(return_value=False)
    assert not env.control.recover().ok
    assert "probe" not in env.events
    env.handle.input_alive.return_value = True
    assert env.control.recover().ok
    assert env.simulator.actions == ["stop", "start"]


def test_parent_budget_exhausted_during_cleanup_never_authorizes_stop(ui_session):
    env = ui_session
    fail_ui(env)
    close = env.handle.close

    def slow_close():
        close()
        env.clock.sleep(4)

    env.handle.close = slow_close

    def parent_remaining():
        if env.clock.now >= 3:
            raise DeviceRecoveryError("parent budget exhausted")
        return 3 - env.clock.now

    with pytest.raises(DeviceRecoveryError, match="parent budget"):
        with device_io_budget(parent_remaining):
            assert not env.control.recover().ok
    assert env.simulator.actions == []


def test_stop_confirmation_cannot_outlive_the_parent_budget(ui_session):
    env = ui_session
    fail_ui(env)

    def slow_stop(profile, timeout):
        env.simulator.actions.append("stop")
        env.simulator.state = "starting"
        return True

    def parent_remaining():
        if env.clock.now >= 2:
            raise DeviceRecoveryError("parent budget exhausted")
        return 2 - env.clock.now

    env.simulator.stop = slow_stop
    with pytest.raises(DeviceRecoveryError, match="parent budget"):
        with device_io_budget(parent_remaining):
            assert not env.control.recover().ok
    assert env.clock.now == 2
    assert env.simulator.actions == ["stop"]


def test_unreadable_manager_does_not_restart_or_escape_the_recovery_boundary(
    ui_session,
):
    env = ui_session
    fail_ui(env)
    env.simulator.inspect = Mock(side_effect=OSError("manager unavailable"))
    result = env.control.recover()
    assert not result.ok
    assert isinstance(result.error.cause, DeviceRecoveryError)
    assert env.simulator.actions == []


def test_cancellation_during_stop_confirmation_never_starts(ui_session):
    env = ui_session
    fail_ui(env)

    def slow_stop(profile, timeout):
        env.simulator.actions.append("stop")
        env.simulator.state = "starting"
        return True

    def cancelled_sleep(seconds):
        if seconds:
            raise MowerExit("cancelled")

    env.simulator.stop = slow_stop
    env.clock.sleep = cancelled_sleep
    result = env.control.recover()
    assert not result.ok and result.error.code == "cancelled"
    assert env.simulator.actions == ["stop"]


def test_healthy_transport_or_unchanged_image_does_not_authorize_restart(ui_session):
    env = ui_session
    assert env.control.execute(lambda device: b"same frame").ok
    assert env.control.recover().ok
    assert env.simulator.actions == []
