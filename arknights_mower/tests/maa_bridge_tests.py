"""Run the preset commands against offline MuMu frames and input sessions."""

import ctypes
import json
import os
import shlex
import subprocess
import sys
from contextlib import closing
from datetime import datetime
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, call

import cv2
import numpy as np
import pytest

from arknights_mower.tests.device_mumu_app_tests import GAME, profile
from arknights_mower.utils import maa_bridge as bridge
from arknights_mower.utils import maa_bridge_client, maa_check
from arknights_mower.utils.device.capture_time import CaptureRequest
from arknights_mower.utils.device.mumu12ipc import capture, input


@pytest.fixture
def sessions(monkeypatch):
    frames = Mock()
    pixels = np.zeros((1080, 1920, 3), np.uint8)
    pixels[10, 20] = [12, 56, 208]
    frames.capture_frame.side_effect = lambda: CaptureRequest(
        datetime.now(), 37
    ).received(pixels)
    touch = Mock()
    monkeypatch.setattr(capture, "MuMuCaptureSession", Mock(return_value=frames))
    monkeypatch.setattr(input, "MuMuInputSession", Mock(return_value=touch))
    return frames, touch


def command(server, field, *, endpoint=None, **values):
    template = bridge.connection_preset()[field]
    for key, value in values.items():
        template = template.replace(f"[{key}]", str(value))
    # list2cmdline uses Windows quoting. Split the command on POSIX test hosts.
    return subprocess.run(
        template if os.name == "nt" else shlex.split(template),
        env={**os.environ, "MOWER_MAA_BRIDGE": endpoint or server.endpoint},
        capture_output=True,
        timeout=10,
    )


@pytest.mark.parametrize(("index", "user"), [(0, 0), (1, 10)])
def test_preset_isolates_screen_input_and_android_user(index, user, sessions):
    frames, touch = sessions
    client = Mock()
    client.run.side_effect = [
        f"package:{GAME}".encode(),
        *([b"Success"] if user else []),
        b"",
        b"",
    ]
    with closing(bridge.MuMuBridge(profile(index), client)) as server:
        assert command(server, "devices").stdout == b"mower-bridge\tdevice\n"
        assert command(server, "start", PackageName=GAME).returncode == 0
        raw = command(server, "screencapEncode")
        assert raw.returncode == 0, raw.stderr
        image = cv2.imdecode(np.frombuffer(raw.stdout, np.uint8), cv2.IMREAD_COLOR)
        assert image.shape == (1080, 1920, 3)
        assert image[10, 20].tolist() == [208, 56, 12]
        capture.MuMuCaptureSession.assert_called_once_with(profile(index))
        assert command(server, "click", x=20, y=10).returncode == 0
        input.MuMuInputSession.assert_called_once_with(server)
        assert server._mumu_frame.display_id == 37
        touch.tap.assert_called_once_with(20, 10)
        assert (
            command(server, "swipe", x1=4, y1=3, x2=8, y2=9, duration=350).returncode
            == 0
        )
        touch.swipe.assert_called_once_with(4, 3, 8, 9, duration=0.35)
        assert command(server, "pressEsc").returncode == 0
        touch.back.assert_called_once_with()
        assert command(server, "stop", PackageName=GAME).returncode == 0
        assert not server.has_frame
        assert client.run.call_args_list[-2:] == [
            call(f"am start --user {user} -n {GAME}/com.u8.sdk.U8UnityContext"),
            call(f"am force-stop --user {user} {GAME}"),
        ]
    frames.close.assert_called_once()
    touch.close.assert_called_once()
    assert not server._thread.is_alive()


def test_frame_check_reads_one_snapshot_during_capture():
    class RefreshingBridge(bridge.MuMuBridge):
        @property
        def _mumu_frame(self):
            return next(frames)

    frames = iter([SimpleNamespace(display_id=37), None])
    server = object.__new__(RefreshingBridge)
    assert server.has_frame
    assert not server.has_frame


@pytest.mark.parametrize("handle", [None, ctypes.c_void_p(-1).value])
def test_windowed_helper_rejects_missing_stdout(handle, monkeypatch):
    kernel = Mock()
    kernel.GetStdHandle.return_value = handle
    crt = Mock()
    with closing(bridge.MuMuBridge(profile())) as server:
        monkeypatch.setenv("MOWER_MAA_BRIDGE", server.endpoint)
        monkeypatch.setattr(
            ctypes, "windll", SimpleNamespace(kernel32=kernel), raising=False
        )
        monkeypatch.setitem(sys.modules, "msvcrt", crt)
        monkeypatch.setattr(sys, "stdout", None)
        assert maa_bridge_client.main(["devices"]) == 1
    kernel.GetStdHandle.assert_called_once_with(-11)
    crt.open_osfhandle.assert_not_called()


def test_credentials_are_private_and_check_cannot_touch(sessions):
    frames, touch = sessions
    with closing(bridge.MuMuBridge(profile())) as server:
        port = server.endpoint.split(":")[0]
        for key in ("", "another-worker"):
            assert command(
                server, "screencapEncode", endpoint=f"{port}:{key}"
            ).returncode
        frames.capture_frame.assert_not_called()
        assert command(server, "screencapEncode").returncode == 0
        assert command(server, "click", x=1, y=2).returncode
        assert "只允许截图" in server.error
        touch.tap.assert_not_called()


def test_unknown_input_is_never_replayed(sessions):
    _, touch = sessions
    touch.tap.side_effect = TimeoutError("交付未知")
    with closing(bridge.MuMuBridge(profile(), Mock())) as server:
        assert command(server, "screencapEncode").returncode == 0
        assert command(server, "click", x=7, y=8).returncode
        assert command(server, "connect").returncode
        assert command(server, "click", x=7, y=8).returncode
        assert "交付未知" in server.error
        touch.tap.assert_called_once_with(7, 8)


def test_preset_has_no_real_device_fallback(sessions):
    preset = bridge.connection_preset()
    assert "baseConfig" not in preset
    assert "[Adb]" not in json.dumps(preset)
    assert "[text]" not in preset["input"]
    with closing(bridge.MuMuBridge(profile(), Mock())) as server:
        for field in ("screencapRawByNC", "screencapRawWithGzip", "release"):
            assert command(server, field).returncode
        assert command(server, "click", x=1, y=2).returncode
        assert "未获取" in server.error
        input.MuMuInputSession.assert_not_called()


def test_no_display_no_gesture(sessions):
    frames, _ = sessions
    frames.capture_frame.side_effect = lambda: np.zeros((1080, 1920, 3), np.uint8)
    with closing(bridge.MuMuBridge(profile(), Mock())) as server:
        assert command(server, "screencapEncode").returncode
        assert "独立显示屏" in server.error
        assert command(server, "pressEsc").returncode
        input.MuMuInputSession.assert_not_called()


def test_changed_selection_cannot_reuse_active_session():
    for configured, active in [(None, 0), (1, 0), (0, None)]:
        with pytest.raises(RuntimeError, match="重新连接"):
            bridge.selected_profile(
                SimpleNamespace(device=profile(configured)),
                SimpleNamespace(profile=profile(active)),
            )


def test_selected_connection_test_uses_private_overlay(tmp_path, monkeypatch, sessions):
    (tmp_path / "resource").mkdir()
    original = tmp_path / "resource/config.json"
    original.write_text(
        '{"options": {"adbSwipeXDistanceMultiplier": 0.8}, "connection": []}'
    )
    conf = SimpleNamespace(
        device=profile(0),
        maa_path=str(tmp_path),
        maa_adb_path="adb",
        adb="real",
        maa_touch_option="maatouch",
        maa_conn_preset="General",
    )
    monkeypatch.setattr(maa_check.config, "conf", conf)
    monkeypatch.setattr(
        "arknights_mower.utils.maa_storage.load_options",
        lambda target: {"path": tmp_path, "user_dir": tmp_path},
    )
    params = maa_check.maa_check_params()
    assert params["mumu_profile"]["mumu_app_index"] == 0
    assert conf.maa_touch_option == "maatouch" and conf.maa_conn_preset == "General"
    sdk = Mock()
    overlays = []

    def load(path):
        resource = tmp_path / path.decode() / "resource/config.json"
        overlays.append(resource)
        config = json.loads(resource.read_text())
        assert config["connection"][0]["configName"] == "MowerBridge"
        assert config["options"]["adbSwipeXDistanceMultiplier"] == 1.0
        assert config["options"]["adbSwipeDurationMultiplier"] == 1.0
        assert config["options"]["adbExtraSwipeDuration"] == -1
        return True

    sdk._Asst__lib.AsstLoadResource.side_effect = load

    def connect(*args):
        assert args == bridge.CONNECTION
        return (
            command(
                None, "screencapEncode", endpoint=os.environ["MOWER_MAA_BRIDGE"]
            ).returncode
            == 0
        )

    sdk.return_value.connect.side_effect = connect
    monkeypatch.setitem(sys.modules, "asst.asst", SimpleNamespace(Asst=sdk))
    result = maa_check.run_maa_check(params)
    assert result["status"] == "success", result
    assert sdk.return_value.set_instance_option.call_args_list == [
        call(2, "adb"),
        call(4, "0"),
        call(5, "0"),
    ]
    assert len(overlays) == 1 and not overlays[0].exists()
    assert json.loads(original.read_text())["connection"] == []
    assert (
        json.loads(original.read_text())["options"]["adbSwipeXDistanceMultiplier"]
        == 0.8
    )
    sessions[0].close.assert_called_once()


@pytest.mark.parametrize("index", [0, 2])
def test_scheduler_worker_loads_and_uses_preset(tmp_path, sessions, monkeypatch, index):
    from arknights_mower.solvers import base_schedule
    from arknights_mower.tests.maa_process_tests import SDK
    from arknights_mower.utils import maa_runtime

    monkeypatch.setenv("MOWER_ANDROID", "0")
    monkeypatch.setattr("arknights_mower.utils.path._data_dir", tmp_path)
    target = tmp_path / "MAA"
    sdk = target / "Python/asst"
    sdk.mkdir(parents=True)
    (sdk / "__init__.py").write_text("")
    (sdk / "utils.py").write_text(
        "class InstanceOptionType:\n touch_type=2\n adblite_enabled=4\n kill_on_adb_exit=5\n"
    )
    (target / "MaaCore.dll").write_bytes(b"offline")
    (target / "settings.json").write_text('{"version":"v1.test"}')
    (target / "resource").mkdir()
    (target / "resource/config.json").write_text('{"options":{}}')
    (sdk / "asst.py").write_text(
        SDK
        + """
import os, shlex, subprocess

class Overlay:
    def AsstLoadResource(self, path):
        data = json.loads((Path(path.decode()) / "resource/config.json").read_text())
        self.preset, = data["connection"]
        return True

def connect(self, adb, address, name):
    preset = Asst._Asst__lib.preset
    assert preset["configName"] == name == "MowerBridge"
    assert adb != "sdk-adb" and address != "real"
    assert self.options == [(2,"adb"), (4,"0"), (5,"0")]
    def run(cmd):
        return subprocess.check_output(cmd if os.name == "nt" else shlex.split(cmd), timeout=10)
    assert run(preset["devices"]).startswith(address.encode())
    assert run(preset["screencapEncode"]).startswith(b"BM")
    assert run(preset["click"].replace("[x]", "72").replace("[y]", "60")) == b"OK"
    return True

Asst._Asst__lib = Overlay()
Asst.connect = connect
"""
    )
    monkeypatch.setattr(
        maa_runtime, "read_installed_version", lambda *a, **kw: "v1.test"
    )
    monkeypatch.setattr(base_schedule, "guard_adb", Mock())
    monkeypatch.setattr(base_schedule, "battle_inventory_active", Event())
    solver = base_schedule.BaseSchedulerSolver.__new__(
        base_schedule.BaseSchedulerSolver
    )
    solver.device = SimpleNamespace(
        profile=profile(index),
        client=SimpleNamespace(adb_bin="sdk-adb", device_id="real"),
    )
    solver.update_maa_navigation = Mock()
    conf = SimpleNamespace(
        device=profile(index),
        maa_path=str(target),
        maa_growth_enabled=False,
        maa_touch_option="maatouch",
        maa_conn_preset="General",
    )
    monkeypatch.setattr(base_schedule.config, "conf", conf)
    try:
        solver.initialize_maa()
        capture.MuMuCaptureSession.assert_called_once_with(profile(index))
        sessions[1].tap.assert_called_once_with(72, 60)
        assert conf.maa_conn_preset == "General"
    finally:
        if getattr(solver, "MAA", None) is not None:
            solver.MAA.close()
    sessions[0].close.assert_called_once()
    sessions[1].close.assert_called_once()


def test_launcher_handles_binary_output_before_opening_gui(sessions, monkeypatch):
    launcher = Path(__file__).resolve().parents[2] / "webview_ui.py"
    with closing(bridge.MuMuBridge(profile())) as server:
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        assert bridge.connection_preset()["screencapEncode"].endswith(
            "--maa-bridge capture"
        )
        result = subprocess.run(
            [sys.executable, str(launcher), "--maa-bridge", "capture"],
            env={**os.environ, "MOWER_MAA_BRIDGE": server.endpoint},
            capture_output=True,
            timeout=10,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.startswith(b"BM")


@pytest.mark.parametrize("field", ["input", "back_to_home", "stop"])
def test_global_or_wrong_package_command_is_refused(sessions, field):
    client = Mock()
    with closing(bridge.MuMuBridge(profile(1), client)) as server:
        assert command(server, "screencapEncode").returncode == 0
        result = command(server, field, PackageName="wrong.package")
        assert result.returncode != 0
        assert not result.stderr
        assert server.error
        input.MuMuInputSession.assert_not_called()
        client.run.assert_not_called()
