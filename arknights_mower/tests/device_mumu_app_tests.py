"""MuMu 应用分身的目标选择与输入隔离。"""

import ctypes
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import pytest

from arknights_mower.tests.device_mumu_frame_tests import NativeRenderer
from arknights_mower.tests.device_preflight_io_tests import configure_mumu_capture
from arknights_mower.tests.device_preflight_tests import PreflightIO
from arknights_mower.utils import config
from arknights_mower.utils.config.conf import Conf
from arknights_mower.utils.config.device_profile import DeviceProfile
from arknights_mower.utils.device.device import Device
from arknights_mower.utils.device.endpoint_identity import InstanceBindingError
from arknights_mower.utils.device.mumu12ipc.capture import _capture_worker
from arknights_mower.utils.device.mumu12ipc.core import MuMu12IPC
from arknights_mower.utils.device.mumu12ipc.input import _input_worker
from arknights_mower.utils.device.mumu_app import MuMuApp
from arknights_mower.utils.device.preflight import PreflightService
from arknights_mower.utils.device.preflight_io import ProductionPreflightIO
from arknights_mower.utils.device.recovery import DeviceRecoveryError
from arknights_mower.utils.device.session import DeviceSession

GAME = "com.hypergryph.arknights"


def profile(index=1):
    return DeviceProfile(
        preset_id="windows.mumu12",
        screenshot_backend="mumu_ipc",
        touch_backend="mumu_ipc",
        instance_id="0",
        last_serial="127.0.0.1:16384",
        mumu_app_index=index,
        game_package_confirmed=True,
    )


def device(index):
    d = object.__new__(Device)
    d._profile = profile(index)
    d._recovery_active = True
    d.client = SimpleNamespace(run=Mock())
    return d


@pytest.mark.parametrize("invalid", [-1, True, "2", 1.5, 2147483640])
def test_reject_invalid_app_index(invalid):
    with pytest.raises(ValueError):
        profile(invalid)


def test_binding_requires_paired_ipc_and_resets_on_instance_change():
    with pytest.raises(ValueError, match="MuMu IPC"):
        DeviceProfile(preset_id="windows.mumu12", mumu_app_index=0)
    conf = Conf(device=profile())
    changed = conf.updated({"device": {"mumu_app_index": 0}})
    assert changed.device.mumu_app_index == 0
    assert not changed.device.game_package_confirmed
    assert changed.device.last_serial == conf.device.last_serial
    assert conf.updated({"device": {"instance_id": "1"}}).device.mumu_app_index is None
    assert not DeviceSession.can_restart_instance(SimpleNamespace(profile=profile(0)))


def window(user, display):
    return (
        f"  Display: mDisplayId={display} rootTasks=1\n"
        "  mCurrentFocus=null\n"
        f"  mFocusedApp=ActivityRecord{{a12 u{user} {GAME}/.Game t3}}\n"
    ).encode()


@pytest.mark.parametrize(("index", "user"), [(0, 0), (1, 10), (2, 11), (3, 12)])
def test_launch_focus_and_stop_are_limited_to_one_user(index, user):
    d = device(index)
    other = window(100, 3) + window(12 if user != 12 else 10, 4)
    observed = other + window(user, 7)
    run = d.client.run
    run.side_effect = [
        other,
        other,
        other,
        f"package:{GAME}\n".encode(),
        *([b"Success"] if user else []),
        b"Starting",
        observed,
        observed,
        b"",
        b"",
    ]
    with patch("arknights_mower.utils.device.device.budget_sleep") as sleep:
        assert d.check_current_focus()
        assert sleep.call_count == 2
    assert not d.check_current_focus()
    d.exit()
    d.exit_after_task_stop()
    actions = [c.args[0] for c in run.call_args_list if c.args[0].startswith("am ")]
    assert actions == [
        *([f"am start-user {user}"] if user else []),
        f"am start --user {user} -n {GAME}/{config.APP_ACTIVITY_NAME}",
        *[f"am force-stop --user {user} {GAME}"] * 2,
    ]


@pytest.mark.parametrize(("index", "user"), [(0, 0), (2, 11)])
def test_transient_app_focus_gap_is_rechecked_without_launching(index, user):
    d = device(index)
    run = d.client.run
    run.side_effect = [window(10, 2), window(user, 5)]
    with patch("arknights_mower.utils.device.device.budget_sleep") as sleep:
        assert d.check_current_focus()
        sleep.assert_called_once_with(0.2)
    assert len(run.call_args_list) == 2
    assert all(c.args[0].startswith("dumpsys window") for c in run.call_args_list)


def test_single_display_or_missing_clone_never_targets_another_app():
    d = device(1)
    d.client.run.return_value = window(10, 0)
    with pytest.raises(DeviceRecoveryError, match="保活"):
        d.check_current_focus()
    d.client.run.return_value = b""
    with pytest.raises(DeviceRecoveryError, match="未找到"):
        d.launch()
    d.client.run.reset_mock()
    d.return_home()
    d.check_ui_responsive()
    with pytest.raises(DeviceRecoveryError):
        d.send_text("a")
    d.client.run.assert_not_called()


@pytest.mark.parametrize(("index", "user"), [(0, 0), (3, 12)])
def test_preflight_probes_only_the_selected_user_and_package(index, user):
    io = PreflightIO()
    io.host = "windows"
    io.targets = [(profile().last_serial, "device")]
    io.packages = Mock(return_value=[GAME + ".bilibili"])
    service = PreflightService(io)
    assert service.check(profile(index)).error.code == "mumu_app_missing"
    io.packages.return_value = [GAME]
    assert service.check(profile(index)).ok
    assert io.packages.call_args.kwargs == {"user": user}
    io = ProductionPreflightIO()
    with patch.object(io, "_adb", return_value=f"package:{GAME}\n".encode()) as adb:
        assert io.packages("adb", "target", user=10) == [GAME]
        adb.assert_called_once_with(
            "adb", "target", ["shell", "pm", "list", "packages", "--user", "10"]
        )


@pytest.mark.parametrize("enabled", [True, False])
def test_read_only_preflight_checks_keep_alive_before_the_instance_frame(enabled):
    io = ProductionPreflightIO()
    with (
        patch.object(io, "host_platform", return_value="windows"),
        patch.object(
            io,
            "_run",
            side_effect=[
                b'{"0":{"adb_port":16384}}',
                b'{"app_keptlive":true}' if enabled else b'{"app_keptlive":false}',
            ],
        ) as run,
        patch(
            "arknights_mower.utils.device.preflight_io.multiprocessing.get_context"
        ) as context,
    ):
        if enabled:
            configure_mumu_capture(context.return_value)
            io.capture_frame("adb", profile().last_serial, profile())
            assert context.return_value.Process.call_args.kwargs["args"][3] == ""
        else:
            with pytest.raises(InstanceBindingError, match="后台保活"):
                io.capture_frame("adb", profile().last_serial, profile())
            context.assert_not_called()
        assert run.call_count == 2
        assert run.call_args.args[0][1:] == ["setting", "-v", "0", "-a"]


def test_capture_follows_reopened_clone_and_rejects_instance_display(monkeypatch):
    renderer = NativeRenderer()
    renderer.nemu_get_display_id = Mock(side_effect=[2, 5, 0])
    renderer.nemu_capture_display = Mock(wraps=renderer.nemu_capture_display)
    monkeypatch.setattr(
        MuMu12IPC, "_load_renderer", lambda ipc: setattr(ipc, "_dll", renderer)
    )
    channel = Mock()
    channel.recv.side_effect = ["capture"] * 3
    buffer = (ctypes.c_ubyte * (1920 * 1080 * 3))()
    _capture_worker("root", "0", MuMuApp.selected(profile(2)), buffer, channel)
    assert (
        renderer.nemu_get_display_id.call_args_list == [call(7, GAME.encode(), 2)] * 3
    )
    assert [c.args[1] for c in renderer.nemu_capture_display.call_args_list] == [2, 5]
    assert channel.send.call_args.args[0][0] == "error"


def test_input_rebinds_between_gestures_and_never_falls_back(monkeypatch):
    renderer = Mock()
    renderer.nemu_connect.return_value = 7
    renderer.nemu_get_display_id.side_effect = [-1, 4, 8]
    for event in ("touch_down", "touch_up", "key_down", "key_up"):
        getattr(renderer, "nemu_input_event_" + event).return_value = 0
    monkeypatch.setattr(
        MuMu12IPC, "_load_renderer", lambda ipc: setattr(ipc, "_dll", renderer)
    )
    channel = Mock()
    channel.recv.side_effect = [
        ("touch_down", (1, 1)),
        ("touch_down", (2, 2)),
        ("touch_down", (3, 3)),
        ("touch_up", ()),
        ("key_down", (1,)),
        ("key_up", (1,)),
        EOFError(),
    ]
    _input_worker("root", "0", MuMuApp.selected(profile(3)), True, channel)
    assert channel.send.call_args_list[1].args[0][0] == "not_sent"
    assert (
        renderer.nemu_get_display_id.call_args_list == [call(7, GAME.encode(), 3)] * 3
    )
    assert renderer.nemu_input_event_touch_down.call_args_list == [
        call(7, 4, 2, 2),
        call(7, 4, 3, 3),
    ]
    renderer.nemu_input_event_touch_up.assert_called_once_with(7, 4)
    renderer.nemu_input_event_key_down.assert_called_once_with(7, 8, 1)
    renderer.nemu_input_event_key_up.assert_called_once_with(7, 8, 1)
