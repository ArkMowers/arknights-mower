import unittest
from contextlib import ExitStack
from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

import pytest

from arknights_mower.utils import config
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.device.device import Device
from arknights_mower.utils.device.io_budget import device_io_budget
from arknights_mower.utils.device.recovery import DeviceRecoveryError
from arknights_mower.utils.recognize import Recognizer

FOCUS_COMMAND = "dumpsys window | grep mCurrentFocus"


def _device() -> Device:
    device = object.__new__(Device)
    device.client = MagicMock()
    return device


class TestIsAppRunningInBackground(unittest.TestCase):
    """is_app_running_in_background 走持久 adb 会话检查进程存活。"""

    def setUp(self):
        self.enterContext(patch.object(Device, "recover", lambda self, func: func()))

    def test_ps_found_process_returns_true(self):
        device = _device()
        device.client.run.return_value = (
            f"u0_a123  456  789  1234  5678  ...  {config.conf.APPNAME}\n".encode()
        )
        self.assertTrue(device.is_app_running_in_background())
        device.client.run.assert_called_once_with(
            f"ps -A | grep {config.conf.APPNAME} | grep -v grep"
        )

    def test_ps_empty_returns_false(self):
        device = _device()
        device.client.run.return_value = b""
        self.assertFalse(device.is_app_running_in_background())

    def test_query_error_returns_false(self):
        device = _device()
        device.client.run.side_effect = RuntimeError("adb server is not working")
        self.assertFalse(device.is_app_running_in_background())

    def test_bring_to_foreground_uses_persistent_session(self):
        device = _device()
        device.bring_to_foreground()
        device.client.run.assert_called_once_with(
            f"am start -n {config.conf.APPNAME}/{config.APP_ACTIVITY_NAME}"
        )


class TestCheckCurrentFocus(unittest.TestCase):
    """check_current_focus 状态与重连重试。

    前台→无动作；后台→bring_to_foreground；进程停止→launch；
    瞬时错误→重连重试；设备无法连接→自动重启模拟器（重启有上限）。
    """

    GAME_FOCUS = f"{config.conf.APPNAME}/{config.APP_ACTIVITY_NAME}"
    LAUNCHER_FOCUS = "com.mumu.launcher/com.mumu.launcher.Launcher"

    def setUp(self):
        self.device = _device()
        self.device.control = MagicMock()
        self.device.is_app_running_in_background = MagicMock(return_value=True)
        self.device.bring_to_foreground = MagicMock()
        self.device.launch = MagicMock()
        self.device.start_droidcast = MagicMock()
        self.restart_mock = self.enterContext(
            patch(
                "arknights_mower.utils.simulator.restart_simulator",
                return_value=True,
            )
        )

        self.reconnect_once = self.enterContext(
            patch.object(self.device, "_connect_once")
        )
        self.enterContext(patch("arknights_mower.utils.device.recovery.csleep"))

    def _patchers(self) -> ExitStack:
        stack = ExitStack()
        stack.enter_context(patch("arknights_mower.utils.device.device.Scrcpy"))
        stack.enter_context(patch("arknights_mower.utils.device.device.csleep"))
        stack.enter_context(
            patch("arknights_mower.utils.device.device.logger.exception")
        )
        return stack

    def test_focus_is_game_no_update(self):
        self.device.current_focus = MagicMock(return_value=self.GAME_FOCUS)
        with self._patchers():
            result = self.device.check_current_focus()
        self.assertFalse(result)
        self.device.bring_to_foreground.assert_not_called()
        self.device.launch.assert_not_called()

    def test_focus_other_game_in_background_brings_to_foreground(self):
        self.device.current_focus = MagicMock(
            side_effect=[self.LAUNCHER_FOCUS, self.GAME_FOCUS]
        )
        with self._patchers():
            with self.assertLogs("arknights_mower.utils.log", level="INFO") as logs:
                result = self.device.check_current_focus()
        self.assertTrue(result)
        self.device.bring_to_foreground.assert_called_once_with()
        self.device.launch.assert_not_called()
        self.assertIn("游戏不在前台，正在把游戏调到前台", "\n".join(logs.output))

    def test_launch_reports_the_game_start(self):
        device = _device()
        with self._patchers():
            with self.assertLogs("arknights_mower.utils.log", level="INFO") as logs:
                device.launch()
        self.assertIn("明日方舟，启动！", "\n".join(logs.output))

    def test_focus_other_game_not_running_launches(self):
        self.device.current_focus = MagicMock(
            side_effect=[self.LAUNCHER_FOCUS, self.GAME_FOCUS]
        )
        self.device.is_app_running_in_background = MagicMock(return_value=False)
        with self._patchers():
            result = self.device.check_current_focus()
        self.assertTrue(result)
        self.device.launch.assert_called_once_with()
        self.device.bring_to_foreground.assert_not_called()

    def test_transient_error_recovers_and_retries(self):
        self.device.current_focus = MagicMock(
            side_effect=[
                ConnectionError(b"closed"),
                self.LAUNCHER_FOCUS,
                self.GAME_FOCUS,
            ]
        )
        with self._patchers():
            result = self.device.check_current_focus()
        self.assertTrue(result)
        self.assertEqual(self.device.current_focus.call_count, 3)
        self.reconnect_once.assert_called_once_with(wait_for_device=True)
        self.device.bring_to_foreground.assert_called_once_with()

    def test_confirmed_dead_exhausts_local_budget(self):
        self.device.current_focus = MagicMock(side_effect=ConnectionError(b"closed"))
        with self._patchers():
            with self.assertRaisesRegex(ConnectionError, "局部连接预算耗尽"):
                self.device.check_current_focus()
        self.assertEqual(self.device.current_focus.call_count, 4)
        self.restart_mock.assert_not_called()
        self.device.launch.assert_not_called()

    def test_last_local_attempt_can_recover(self):
        self.device.current_focus = MagicMock(
            side_effect=[ConnectionError(b"closed")] * 3
            + [self.LAUNCHER_FOCUS, self.GAME_FOCUS]
        )
        with self._patchers():
            result = self.device.check_current_focus()
        self.assertTrue(result)
        self.restart_mock.assert_not_called()
        self.device.bring_to_foreground.assert_called_once_with()

    def test_mower_exit_propagates_immediately(self):
        self.device.current_focus = MagicMock(side_effect=MowerExit())
        with self._patchers():
            with self.assertRaises(MowerExit):
                self.device.check_current_focus()
        self.assertEqual(self.device.current_focus.call_count, 1)

    def test_reconnect_failure_does_not_escape_recover(self):
        # A failed reconnect consumes the same local budget.
        self.device.current_focus = MagicMock(side_effect=ConnectionError(b"closed"))
        self.reconnect_once.side_effect = RuntimeError("adb server 挂了")
        with self._patchers():
            with self.assertRaisesRegex(ConnectionError, "局部连接预算耗尽"):
                self.device.check_current_focus()
        self.assertEqual(self.device.current_focus.call_count, 1)
        self.assertEqual(self.reconnect_once.call_count, 3)
        self.restart_mock.assert_not_called()
        self.device.launch.assert_not_called()

    def test_runtime_local_recovery_is_independent_of_idle_option(self):
        for close_when_idle in (False, True):
            with (
                self.subTest(close_when_idle=close_when_idle),
                patch.object(config.conf, "close_simulator_when_idle", close_when_idle),
            ):
                operation = MagicMock(
                    side_effect=[ConnectionError("offline"), "connected"]
                )
                self.reconnect_once.side_effect = [ConnectionError("offline")] * 2 + [
                    None
                ]
                actions = MagicMock()
                actions.attach_mock(operation, "operation")
                actions.attach_mock(self.reconnect_once, "reconnect")
                actions.attach_mock(self.restart_mock, "restart")
                self.assertEqual(self.device.recover(operation), "connected")
                self.assertEqual(
                    actions.mock_calls,
                    [call.operation()]
                    + [call.reconnect(wait_for_device=True)] * 2
                    + [
                        call.reconnect(wait_for_device=True),
                        call.operation(),
                    ],
                )


@pytest.fixture
def foreground_device(monkeypatch):
    device = _device()
    device._profile = config.conf.device.model_copy(
        update={"game_package": "com.hypergryph.arknights.bilibili"}
    )
    device._connect_once = MagicMock(side_effect=AssertionError("Unexpected reconnect"))
    monkeypatch.setattr(config, "stop_mower", Event())
    monkeypatch.setattr(config.conf.tap_to_launch_game, "mode", "adb")
    clock = [0.0]

    def sleep(seconds):
        if config.stop_mower.is_set():
            raise MowerExit
        clock[0] += seconds

    monkeypatch.setattr(
        "arknights_mower.utils.device.device.time",
        SimpleNamespace(monotonic=lambda: clock[0]),
    )
    monkeypatch.setattr("arknights_mower.utils.device.device.csleep", sleep)
    monkeypatch.setattr("arknights_mower.utils.device.io_budget.csleep", sleep)
    return device, clock


def mumu_input_focus(game):
    return (
        "  FocusedDisplayId: 0\n"
        "  FocusedApplications:\n"
        f"    displayId=0, name='ActivityRecord{{123 u0 {game} t42}}', dispatchingTimeout=5000ms\n"
        "  FocusedWindows:\n"
        f"    displayId=0, name='abc {game}'\n"
        "  FocusRequests:\n"
    )


def test_mumu_game_focus_does_not_dump_window_hierarchy(foreground_device):
    device, _ = foreground_device
    device._profile.preset_id = "windows.mumu12"
    game = f"{device.game_package}/{config.APP_ACTIVITY_NAME}"
    device.client.run.return_value = mumu_input_focus(game).encode()

    assert device.check_current_focus() is False
    (entry,) = device.client.run.call_args_list
    assert entry.args[0].startswith("dumpsys input ")
    assert "dumpsys window" not in entry.args[0]


@pytest.mark.parametrize(
    "change",
    [
        ("FocusedDisplayId: 0", "FocusedDisplayId: 2"),
        ("displayId=0, name='abc", "displayId=2, name='abc"),
        ("u0 ", "u10 "),
        ("u0 ", "u0 other."),
        ("name='abc ", "name='abc Application Error: "),
        (
            "  FocusRequests:",
            "    displayId=0, name='def android/Dialog'\n  FocusRequests:",
        ),
        ("  FocusRequests:", ""),
        ("  FocusedApplications:", "  Unrecognized:"),
    ],
)
def test_uncertain_input_focus_rechecks_window(foreground_device, change):
    device, _ = foreground_device
    device._profile.preset_id = "windows.mumu12"
    game = f"{device.game_package}/{config.APP_ACTIVITY_NAME}"
    device.client.run.side_effect = [
        mumu_input_focus(game).replace(*change).encode(),
        b"Display: mDisplayId=0\nmCurrentFocus=Window{def u0 android/Dialog}\nmTopFocusedDisplayId=0\n",
    ]

    assert device.current_focus() == "android/Dialog"
    first, second = device.client.run.call_args_list
    assert first.args[0].startswith("dumpsys input ")
    assert second.args[0].startswith("dumpsys window ")


@pytest.mark.parametrize("top", [2, 0, 3])
def test_mumu_foreground_follows_top_display(foreground_device, top):
    device, _ = foreground_device
    device._profile.preset_id = "windows.mumu12"
    game = f"{device.game_package}/Main"
    launcher = "app.lawnchair/.LawnchairLauncher"
    device.client.run.return_value = (
        "  Display: mDisplayId=2 rootTasks=1\n"
        f"  mCurrentFocus=Window{{abc u0 {game}}}\n"
        "  Display: mDisplayId=0 rootTasks=4\n"
        f"  mCurrentFocus=Window{{def u0 {launcher}}}\n"
        "  Display: mDisplayId=3 rootTasks=0\n"
        "  mCurrentFocus=null\n"
        f"  mTopFocusedDisplayId={top}\n"
    ).encode()
    assert device.current_focus() == {0: launcher, 2: game, 3: ""}[top]
    if top == 2:
        assert device.check_current_focus() is False
    commands = [entry.args[0] for entry in device.client.run.call_args_list]
    assert commands[0].startswith("dumpsys input ")
    assert len(commands) == (4 if top == 2 else 2)
    for command in commands[1::2]:
        assert "mDisplayId" in command and "mTopFocusedDisplayId" in command


def test_unfocused_displays_do_not_hide_game_window(foreground_device):
    device, _ = foreground_device
    game = f"{device.game_package}/Main"
    device.client.run.return_value = (
        "  mCurrentFocus=null\n"
        f"  mCurrentFocus=Window{{abc u0 {game}}}\n"
        "  mCurrentFocus=null\n"
    ).encode()
    assert device.check_current_focus() is False
    device.client.run.assert_called_once_with(FOCUS_COMMAND)


@pytest.mark.parametrize("main_running", [True, False])
def test_mumu_restore_requires_more_than_residual_services(
    foreground_device, monkeypatch, main_running
):
    device, _ = foreground_device
    package = device.game_package
    game = f"{package}/{config.APP_ACTIVITY_NAME}"
    launch = config.conf.tap_to_launch_game
    monkeypatch.setattr(launch, "mode", "custom")
    monkeypatch.setattr(launch, "command", "monkey -p {package} 1")
    processes = (
        f"u0_a40 111 1 S {package}:GP7Service\nu0_a40 222 1 S {package}:GP7Worker\n"
        f"u0_a40 444 1 S {package}:pushcore\n"
    )
    if main_running:
        processes += f"u0_a40 333 1 S {package}\n"
    device.client.run.side_effect = [
        b"mCurrentFocus=Window{foo u0 com.mumu.launcher/.Launcher}\n",
        processes.encode(),
        b"",
        f"mCurrentFocus=Window{{abc u0 {game}}}\n".encode(),
    ]
    assert device.check_current_focus() is True
    expected = f"am start -n {game}" if main_running else f"monkey -p {package} 1"
    assert device.client.run.call_args_list[2] == call(expected)


def test_waits_for_launcher_before_starting_after_bilibili_login(foreground_device):
    device, clock = foreground_device
    app = device.game_package
    game_focus = f"{app}/{config.APP_ACTIVITY_NAME}"
    start_times = []
    launcher_at = 4.2

    def run(command):
        if command == FOCUS_COMMAND:
            if clock[0] < launcher_at:
                return b"  mCurrentFocus=null\n"
            if start_times and launcher_at <= start_times[-1] <= clock[0] - 14:
                return f"  mCurrentFocus=Window{{123 u0 {game_focus}}}\n".encode()
            return b"  mCurrentFocus=Window{123 u0 com.mumu.launcher/.Launcher}\n"
        if command == f"ps -A | grep {app} | grep -v grep":
            if clock[0] < launcher_at:
                return f"u0_a34 27881 1087 0 0 0 0 S {app}\n".encode()
            return b""
        if command == f"am start -n {game_focus}":
            start_times.append(clock[0])
            if clock[0] < launcher_at:
                return (
                    b"Warning: Activity not started, intent has been delivered "
                    b"to currently running top-most instance.\n"
                )
            return b"Starting: Intent\n"
        raise AssertionError(f"Unexpected Android command: {command}")

    device.client.run.side_effect = run

    assert device.check_current_focus() is True
    assert start_times == [pytest.approx(launcher_at, abs=0.2)]
    assert start_times[0] >= launcher_at
    assert clock[0] >= start_times[0] + 14
    device._connect_once.assert_not_called()


@pytest.mark.parametrize("missing_focus", [b"  mCurrentFocus=null\n", b""])
def test_window_returning_on_its_own_needs_only_focus_reads(
    foreground_device, missing_focus
):
    device, clock = foreground_device
    game_focus = f"{device.game_package}/{config.APP_ACTIVITY_NAME}"

    def run(command):
        if command != FOCUS_COMMAND:
            return b""
        if clock[0] < 1:
            return missing_focus
        return f"  mCurrentFocus=Window{{123 u0 {game_focus}}}\n".encode()

    device.client.run.side_effect = run

    assert device.check_current_focus() is True
    assert clock[0] >= 1
    assert {entry.args[0] for entry in device.client.run.call_args_list} == {
        FOCUS_COMMAND
    }
    device._connect_once.assert_not_called()


def test_unresolved_window_times_out_without_starting(foreground_device):
    device, clock = foreground_device
    device.client.run.return_value = b"  mCurrentFocus=null\n"

    with pytest.raises(DeviceRecoveryError):
        device.check_current_focus()

    assert clock[0] == pytest.approx(30)
    assert {entry.args[0] for entry in device.client.run.call_args_list} == {
        FOCUS_COMMAND
    }
    device._connect_once.assert_not_called()


MUMU_NULL_FOCUS = (
    b"  Display: mDisplayId=0 rootTasks=5\n"
    b"  mCurrentFocus=null\n"
    b"  mTopFocusedDisplayId=0\n"
)
MUMU_HOME = b"ActivityRecord{123 u0 com.mumu.launcher/.Launcher t4}"


@pytest.fixture
def mumu_desktop(foreground_device):
    device, clock = foreground_device
    device._profile.preset_id = "windows.mumu12"
    state = SimpleNamespace(
        window=MUMU_NULL_FOCUS + b"  mFocusedApp=" + MUMU_HOME + b"\n",
        activity=b"  mResumedActivity: " + MUMU_HOME + b"\n",
        processes=b"",
        starts=[],
        game_visible=True,
    )

    def run(command):
        if command.startswith("dumpsys input "):
            return b""
        if command.startswith("dumpsys activity activities"):
            return state.activity
        if command.startswith("dumpsys window"):
            if "mFocusedApp" in command:
                return state.window
            if state.starts and state.game_visible:
                return f"mCurrentFocus=Window{{abc u0 {device.game_package}/Main}}\n".encode()
            return MUMU_NULL_FOCUS
        if command.startswith("ps -A"):
            return state.processes
        if command == f"am start -n {device.game_package}/{config.APP_ACTIVITY_NAME}":
            state.starts.append(clock[0])
            return b"Starting: Intent\n"
        raise AssertionError(command)

    device.client.run.side_effect = run
    return device, state


@pytest.mark.parametrize("running", [False, True])
def test_mumu_recovers_from_persistent_null_focus(mumu_desktop, running):
    device, state = mumu_desktop
    if running:
        state.processes = f"u0_a40 333 1 S {device.game_package}\n".encode()
        state.window = MUMU_NULL_FOCUS + b"  mFocusedApp=null\n"
        state.activity = b"  topResumedActivity=" + MUMU_HOME + b"\n"
    else:
        state.activity = state.activity.replace(
            b"/.Launcher", b"/com.mumu.launcher.Launcher"
        )

    assert device.check_current_focus() is True
    assert state.starts == [pytest.approx(15, abs=0.2)]
    assert device.check_current_focus() is False
    assert len(state.starts) == 1


@pytest.mark.parametrize("change", ["game", "dialog", "display", "activity"])
def test_mumu_rechecks_after_process_query(mumu_desktop, change):
    device, state = mumu_desktop
    run = device.client.run.side_effect
    queried = False

    def change_during_ps(command):
        nonlocal queried
        if command.startswith("ps -A"):
            queried = True
        if queried and command.startswith("dumpsys window"):
            if change == "game":
                return state.window.replace(
                    b"mCurrentFocus=null",
                    f"mCurrentFocus=Window{{abc u0 {device.game_package}/Main}}".encode(),
                )
            if change == "dialog":
                return state.window.replace(
                    b"null", b"Window{abc u0 Application Error: com.android.systemui}"
                )
            if change == "display":
                return state.window + b"Display: mDisplayId=2 rootTasks=1\n"
        if queried and change == "activity" and command.startswith("dumpsys activity"):
            return b"mResumedActivity: ActivityRecord{a u0 other/.App t2}\n"
        return run(command)

    device.client.run.side_effect = change_during_ps
    if change == "game":
        assert device.check_current_focus() is True
    else:
        with pytest.raises(DeviceRecoveryError):
            device.check_current_focus()
    assert queried
    assert state.starts == []
    assert all(
        c.args[0].startswith(("dumpsys ", "ps -A"))
        for c in device.client.run.call_args_list
    )


@pytest.mark.parametrize("running", [False, True])
@pytest.mark.parametrize("stop_during", ["ps -A", "dumpsys activity", "dumpsys window"])
def test_mumu_stop_during_recheck_prevents_game_start(
    mumu_desktop, running, stop_during
):
    device, state = mumu_desktop
    if running:
        state.processes = f"u0_a40 333 1 S {device.game_package}\n".encode()
    run = device.client.run.side_effect
    queried = False

    def stop_during_recheck(command):
        nonlocal queried
        result = run(command)
        if command.startswith("ps -A"):
            queried = True
        if queried and command.startswith(stop_during):
            config.stop_mower.set()
        return result

    device.client.run.side_effect = stop_during_recheck
    with pytest.raises(MowerExit):
        device.check_current_focus()
    assert state.starts == []
    assert device.client.run.call_args.args[0].startswith(stop_during)
    device._connect_once.assert_not_called()


@pytest.mark.parametrize("regains_focus", [True, False])
@pytest.mark.parametrize("focused_app", [True, False])
def test_mumu_first_capture_after_external_control(
    mumu_desktop, regains_focus, focused_app
):
    device, state = mumu_desktop
    game = f"{device.game_package}/{config.APP_ACTIVITY_NAME}"
    record = f"ActivityRecord{{abc u0 {game} t4}}".encode()
    state.activity = b"  mResumedActivity: " + record + b"\n"
    if focused_app:
        state.window = MUMU_NULL_FOCUS + b"  mFocusedApp=" + record + b"\n"
    else:
        state.window = (
            MUMU_NULL_FOCUS + b"mFocusedApp=null\n" + _fullscreen_window(game)
        )
    state.processes = f"u0_a40 333 1 S {device.game_package}\n".encode()
    state.game_visible = regains_focus
    device.check_ui_responsive = MagicMock()
    device.screencap = MagicMock(return_value=(b"fresh", object(), object()))
    recog = Recognizer(device)
    recog.set_frame((b"old", object(), object()))
    recog.reset_after_external_control()

    if regains_focus:
        assert recog.screencap == b"fresh"
        device.screencap.assert_called_once()
    else:
        with pytest.raises(DeviceRecoveryError, match="游戏窗口恢复前台超时"):
            _ = recog.screencap
        device.screencap.assert_not_called()
    assert state.starts == [pytest.approx(15, abs=0.2)]
    if not focused_app:
        assert (
            sum(
                "mTopFullscreenOpaque" in c.args[0]
                for c in device.client.run.call_args_list
            )
            == 2
        )


@pytest.mark.parametrize("focused_app", ["null", "other", "clone"])
def test_mumu_game_activity_alone_cannot_trigger_start(mumu_desktop, focused_app):
    device, state = mumu_desktop
    game = f"{device.game_package}/{config.APP_ACTIVITY_NAME}"
    record = f"ActivityRecord{{abc u0 {game} t4}}".encode()
    state.activity = b"  mResumedActivity: " + record + b"\n"
    app = {
        "null": b"null",
        "other": MUMU_HOME,
        "clone": record.replace(b" u0 ", b" u10 "),
    }[focused_app]
    state.window = MUMU_NULL_FOCUS + b"  mFocusedApp=" + app + b"\n"
    with pytest.raises(DeviceRecoveryError, match="窗口获得焦点超时"):
        device.check_current_focus()
    assert state.starts == []


@pytest.mark.parametrize("fullscreen_first", [False, True])
def test_mumu_focused_app_recovers_during_existing_wait(
    mumu_desktop, foreground_device, fullscreen_first
):
    device, state = mumu_desktop
    _, clock = foreground_device
    game = f"{device.game_package}/{config.APP_ACTIVITY_NAME}"
    record = f"ActivityRecord{{abc u0 {game} t4}}".encode()
    run = device.client.run.side_effect

    def respond(command):
        app = b"null" if clock[0] < 17 else record
        state.window = MUMU_NULL_FOCUS + b"mFocusedApp=" + app + b"\n"
        state.activity = b"mResumedActivity: " + record + b"\n"
        if fullscreen_first:
            state.window += _fullscreen_window(game)
            if clock[0] < 17:
                state.activity = b""
        return run(command)

    device.client.run.side_effect = respond
    assert device.check_current_focus() is True
    assert state.starts == [pytest.approx(17, abs=0.2)]
    assert (
        sum(
            c.args[0].startswith("dumpsys activity")
            for c in device.client.run.call_args_list
        )
        == 3
    )


@pytest.mark.parametrize("activity_returns", [True, False])
def test_mumu_window_after_dialog_can_be_checked_once_more(
    mumu_desktop, foreground_device, activity_returns
):
    device, state = mumu_desktop
    _, clock = foreground_device
    game = f"{device.game_package}/{config.APP_ACTIVITY_NAME}"
    record = f"ActivityRecord{{abc u0 {game} t4}}".encode()
    run = device.client.run.side_effect
    checks = []

    def respond(command):
        if "mFocusedApp=" in command:
            state.window = MUMU_NULL_FOCUS + b"mFocusedApp=" + record + b"\n"
            if int(clock[0]) % 2 == 0:
                state.window += (
                    b"mTopFullscreenOpaqueOrDimmingWindowState=Window{def u0 Dialog}\n"
                )
        if command.startswith("dumpsys activity"):
            checks.append(clock[0])
            state.activity = b""
            if activity_returns and clock[0] >= 17:
                state.activity = b"mResumedActivity: " + record + b"\n"
        return run(command)

    device.client.run.side_effect = respond
    if activity_returns:
        assert device.check_current_focus() is True
        assert state.starts == [pytest.approx(17, abs=0.2)]
        assert checks == pytest.approx([15, 17, 17], abs=0.21)
    else:
        with pytest.raises(DeviceRecoveryError, match="窗口获得焦点超时"):
            device.check_current_focus()
        assert clock[0] == pytest.approx(30)
        assert checks == pytest.approx([15, 17], abs=0.21)
        assert state.starts == []


def _fullscreen_window(component):
    window = f"Window{{abc u0 {component}}}"
    return (
        f"mTopFullscreenOpaqueWindowState={window}\n"
        f"mTopFullscreenOpaqueOrDimmingWindowState={window}\n"
    ).encode()


@pytest.mark.parametrize("app", [b"null", MUMU_HOME])
def test_mumu_launcher_short_name_is_accepted(mumu_desktop, app):
    device, state = mumu_desktop
    state.window = MUMU_NULL_FOCUS + b"mFocusedApp=" + app + b"\n"
    state.window += _fullscreen_window("com.mumu.launcher/.Launcher")
    assert device.check_current_focus() is True
    assert len(state.starts) == 1


@pytest.mark.parametrize(
    "change",
    [
        "dialog",
        "focused_dialog",
        "user",
        "component",
        "missing",
        "duplicate",
        "during_ps",
        "display",
        "unknown",
    ],
)
def test_mumu_conflicting_fullscreen_window_blocks_restore(
    mumu_desktop, change, caplog
):
    device, state = mumu_desktop
    game = f"{device.game_package}/{config.APP_ACTIVITY_NAME}"
    state.processes = f"u0_a40 333 1 S {device.game_package}\n".encode()
    state.activity = f"mResumedActivity: ActivityRecord{{abc u0 {game} t4}}\n".encode()
    app = (
        f"ActivityRecord{{abc u0 {game} t4}}" if change == "focused_dialog" else "null"
    )
    state.window = MUMU_NULL_FOCUS + f"mFocusedApp={app}\n".encode()
    fullscreen = _fullscreen_window(game)
    opaque, dimming = fullscreen.splitlines(keepends=True)
    if change in {"dialog", "focused_dialog"}:
        fullscreen = (
            opaque + b"mTopFullscreenOpaqueOrDimmingWindowState=Window{def u0 Dialog}\n"
        )
    if change == "user":
        fullscreen = fullscreen.replace(b"u0", b"u10")
    if change == "component":
        fullscreen = _fullscreen_window(f"{device.game_package}/.Other")
    if change == "missing":
        fullscreen = opaque
    if change == "duplicate":
        fullscreen += opaque
    state.window += fullscreen
    if change == "display":
        state.window += b"Display: mDisplayId=2 rootTasks=1\n"
    if change == "unknown":
        state.window += b"unexpected=1\n"
    run = device.client.run.side_effect

    def respond(command):
        if change == "during_ps" and command.startswith("ps -A"):
            state.window = state.window.replace(dimming, b"")
        return run(command)

    device.client.run.side_effect = respond
    error = "前台信息已变化" if change == "during_ps" else "窗口获得焦点超时"
    caplog.set_level("DEBUG", logger="arknights_mower.utils.log")
    with pytest.raises(DeviceRecoveryError, match=error):
        device.check_current_focus()
    assert state.starts == []
    (diagnostic,) = [m for m in caplog.messages if "ADB 焦点异常（RESTORE）" in m]
    assert "mTopFullscreenOpaqueWindowState=" in diagnostic
    assert any(
        c.args[0].startswith("ps -A") for c in device.client.run.call_args_list
    ) is (change == "during_ps")


def test_mumu_desktop_does_not_confirm_game_or_repeat_start(mumu_desktop):
    device, state = mumu_desktop
    state.game_visible = False

    with pytest.raises(DeviceRecoveryError, match="游戏窗口恢复前台超时"):
        device.check_current_focus()
    assert state.starts == [pytest.approx(15, abs=0.2)]


@pytest.mark.parametrize(
    "activity,window",
    [
        (b"", None),
        (
            b"mResumedActivity: "
            + MUMU_HOME
            + b"\ntopResumedActivity=ActivityRecord{abc u0 other/.App t4}",
            None,
        ),
        (
            b"mResumedActivity: ActivityRecord{123 u10 com.mumu.launcher/.Launcher t4}",
            None,
        ),
        (
            b"mResumedActivity: ActivityRecord{123 u0 com.android.settings/.Settings t4}",
            None,
        ),
        (None, MUMU_NULL_FOCUS + b"mFocusedApp=ActivityRecord{12 u0 other/.App t1}\n"),
        (None, MUMU_NULL_FOCUS + b"mFocusedApp=null\nDisplay: mDisplayId=2\n"),
        (
            None,
            MUMU_NULL_FOCUS.replace(b"DisplayId=0\n", b"DisplayId=2\n")
            + b"mFocusedApp=null\n",
        ),
        (
            None,
            MUMU_NULL_FOCUS.replace(
                b"null", b"Window{ab u0 Application Error: com.android.systemui}"
            )
            + b"mFocusedApp=null\n",
        ),
        (None, b""),
    ],
)
def test_mumu_unconfirmed_desktop_blocks_launch(mumu_desktop, activity, window):
    device, state = mumu_desktop
    if activity is not None:
        state.activity = activity
    if window is not None:
        state.window = window
    error = (
        "错误弹窗" if window and b"Application Error" in window else "窗口获得焦点超时"
    )
    with pytest.raises(DeviceRecoveryError, match=error):
        device.check_current_focus()
    assert state.starts == []
    assert sum(
        c.args[0].startswith("dumpsys activity")
        for c in device.client.run.call_args_list
    ) == (1 if window is None else 0)
    assert all(
        c.args[0].startswith("dumpsys ") for c in device.client.run.call_args_list
    )


@pytest.mark.parametrize("mode", ["custom", "tap"])
def test_mumu_null_focus_never_runs_custom_command_or_tap(
    mumu_desktop, monkeypatch, mode
):
    device, state = mumu_desktop
    monkeypatch.setattr(config.conf.tap_to_launch_game, "mode", mode)
    with pytest.raises(DeviceRecoveryError, match="窗口获得焦点超时"):
        device.check_current_focus()
    assert state.starts == []
    assert all(
        c.args[0].startswith(("dumpsys input ", "dumpsys window "))
        for c in device.client.run.call_args_list
    )


def test_mumu_shorter_caller_deadline_blocks_desktop_recovery(
    mumu_desktop, foreground_device
):
    device, state = mumu_desktop
    _, clock = foreground_device

    def remaining():
        if clock[0] >= 10:
            raise DeviceRecoveryError("调用方超时")
        return 10 - clock[0]

    with (
        pytest.raises(DeviceRecoveryError, match="调用方超时"),
        device_io_budget(remaining),
    ):
        device.check_current_focus()
    assert clock[0] == pytest.approx(10)
    assert state.starts == []
    assert all(
        c.args[0].startswith(("dumpsys input ", "dumpsys window "))
        for c in device.client.run.call_args_list
    )


class TestDroidCastConnectionOrdering(unittest.TestCase):
    def test_reconnect_failure_does_not_start_touch_service(self):
        self.device = _device()
        self.device.control = None
        self.device.start_droidcast = MagicMock(return_value=False)
        with (
            patch.object(config.conf.droidcast, "enable", True),
            patch.object(config.conf, "touch_method", "scrcpy"),
            patch.object(self.device, "check_resolution", return_value=True),
            patch("arknights_mower.utils.device.device.Scrcpy") as scrcpy,
        ):
            with self.assertRaisesRegex(ConnectionError, "DroidCast启动失败"):
                self.device._connect_once()
        scrcpy.assert_not_called()


if __name__ == "__main__":
    unittest.main()
