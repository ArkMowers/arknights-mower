"""从 Device 到 ADB 字节流验证前台观察，替换本地服务端。"""

import json
import logging
import shutil
import socket
import subprocess
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest

from arknights_mower.utils import config
from arknights_mower.utils.config.device_profile import DeviceProfile
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.device.adb_client import focus
from arknights_mower.utils.device.adb_client.core import Client
from arknights_mower.utils.device.device import Device
from arknights_mower.utils.device.io_budget import device_io_budget
from arknights_mower.utils.device.mumu_app import read_mumu_window
from arknights_mower.utils.device.recovery import DeviceRecoveryError
from arknights_mower.utils.operation_timing import timed_room

GAME = b"mCurrentFocus=Window{abc u0 game/Main}\n"
DIALOG = b"mCurrentFocus=Window{def u0 android/Dialog}\n"


class Connection:
    def __init__(self, server):
        self.server = server
        self.output = bytearray()
        self.loop = False
        self.closed = False
        self.sent = []

    def setsockopt(self, *args):
        pass

    def settimeout(self, seconds):
        assert 0 < seconds <= 10

    def sendall(self, data):
        assert not self.closed
        if self.loop:
            assert data.endswith(b"\n")
            self.server.tags.append(data)
            reply = self.server.replies.pop(0)
            if callable(reply):
                reply = reply(data)
            else:
                reply += b"mower-focus:" + data
            self.output.extend(reply)
            return
        assert int(data[:4], 16) == len(data) - 4
        command = data[4:].decode()
        self.sent.append(command)
        self.output.extend(b"OKAY")
        if command == "host:devices":
            devices = b"A\tdevice\nB\tdevice\n"
            self.output.extend(b"%04X" % len(devices) + devices)
        elif command.startswith("host:transport:"):
            return
        elif command.startswith("exec:while read "):
            self.loop = True
        else:
            assert command.startswith("exec:")
            self.output.extend(self.server.once.pop(0))

    def recv(self, size):
        assert not self.closed
        size = min(size, self.server.fragment)
        data = bytes(self.output[:size])
        del self.output[:size]
        return data

    def recv_into(self, buffer, size):
        data = self.recv(size)
        buffer[: len(data)] = data
        return len(data)

    def shutdown(self, how):
        assert how == socket.SHUT_RDWR

    def close(self):
        assert not self.closed
        self.closed = True


@pytest.fixture
def adb(monkeypatch):
    server = SimpleNamespace(replies=[], once=[], tags=[], sockets=[], fragment=4096)

    def connect(address, timeout):
        assert address == ("127.0.0.1", 5037)
        connection = Connection(server)
        server.sockets.append(connection)
        return connection

    monkeypatch.setattr(socket, "create_connection", connect)
    monkeypatch.setattr(config, "stop_mower", Event())
    device = object.__new__(Device)
    device._profile = DeviceProfile(last_serial="A")
    device._recovery_active = True
    device.client = Client(device_id="A", adb_bin="adb", strict_target=True)
    assert server.sockets.pop().closed
    server.device = device
    yield server
    device.client.close()
    assert all(conn.closed for conn in server.sockets)


def test_each_observation_gets_a_new_reply_on_one_pinned_stream(adb):
    adb.fragment = 1
    adb.replies = [GAME, DIALOG, b"mCurrentFocus=null\n"]
    device = adb.device
    assert device.current_focus() == "game/Main"
    assert device.current_focus() == "android/Dialog"
    assert device.current_focus() == ""
    assert len(set(adb.tags)) == 3
    (stream,) = adb.sockets
    transport, command = stream.sent
    assert transport == "host:transport:A"
    assert "dumpsys window displays | grep mCurrentFocus" in command
    assert not stream.closed

    adb.once = [b""]
    assert device.client.run("input keyevent 4") == b""
    assert adb.sockets[1].sent == ["host:transport:A", "exec:input keyevent 4"]
    assert adb.sockets[1].closed
    device.client.interrupt_io()
    assert stream.closed
    with pytest.raises(ConnectionError):
        device.current_focus()
    assert len(adb.sockets) == 2


@pytest.mark.parametrize("disconnect", [False, True])
def test_stable_focus_logs_once_and_counts_every_observation(adb, caplog, disconnect):
    replies = [GAME] * 1000 + [DIALOG, DIALOG, b"mCurrentFocus=null\n", GAME]
    if disconnect:
        adb.replies = [lambda tag: b""]
        adb.once = replies
    else:
        adb.replies = replies
    caplog.set_level(logging.DEBUG, logger="arknights_mower.utils.log")

    @timed_room
    def observe():
        for _ in range(1004):
            adb.device.current_focus()

    observe()
    assert not adb.replies and not adb.once
    assert all(record.levelno == logging.DEBUG for record in caplog.records)
    assert len(caplog.messages) == 6 + int(disconnect)
    assert sum("改用单次 ADB 焦点查询" in m for m in caplog.messages) == int(disconnect)
    assert [m for m in caplog.messages if m.startswith("ADB 焦点查询")] == [
        "ADB 焦点查询（当前窗口）：game/Main",
        "ADB 焦点查询（当前窗口）：android/Dialog",
        "ADB 焦点查询（当前窗口）：未确认",
        "ADB 焦点查询（当前窗口）：game/Main",
    ]
    assert "dumpsys" not in caplog.text and "mCurrentFocus=" not in caplog.text
    report = json.loads(caplog.messages[-1].removeprefix("换班耗时统计 "))
    assert report["steps"]["adb_focus"]["count"] == 1004


def test_mumu_rechecks_omit_raw_dumps_and_preserve_other_command_logs(adb, caplog):
    caplog.set_level(logging.DEBUG, logger="arknights_mower.utils.log")
    adb.device._profile.preset_id = "windows.mumu12"
    adb.replies = [b"", b""]
    adb.once = [DIALOG, DIALOG, GAME, b"ok"]
    for _ in range(2):
        assert adb.device.current_focus() == "android/Dialog"
    assert read_mumu_window(adb.device.run) == GAME.decode()
    assert caplog.messages.count("ADB 焦点查询（置顶显示屏）：android/Dialog") == 1
    assert "dumpsys" not in caplog.text and "mCurrentFocus=" not in caplog.text
    assert adb.device.client.run("echo ok") == b"ok"
    assert caplog.messages[-2:] == ["command: echo ok", "response: b'ok'"]


def focus_issues(caplog):
    return [
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith("ADB 焦点异常")
    ]


def test_ambiguous_window_logs_one_bounded_excerpt_until_recovery(adb, caplog):
    caplog.set_level(logging.DEBUG, logger="arknights_mower.utils.log")
    extra = b"mCurrentFocus=Window{abc u0 \x1b[31m" + b"x" * 1000 + b"private-tail}\r\n"
    bad = GAME + DIALOG + extra
    adb.replies = [bad] * 1000 + [GAME, bad]
    for _ in range(1000):
        assert adb.device.current_focus() == ""
    (issue,) = focus_issues(caplog)
    assert "存在多个焦点窗口" in issue
    sample = issue.split("响应=")[1]
    assert "mCurrentFocus=Window{abc u0 game/Main}" in sample
    assert "android/Dialog" in sample
    assert len(sample) <= 512 and "已截断" in sample
    assert sample.isprintable() and "private-tail" not in caplog.text
    assert all(record.levelno == logging.DEBUG for record in caplog.records)
    assert adb.device.current_focus() == "game/Main"
    assert adb.device.current_focus() == ""
    assert focus_issues(caplog) == [issue, issue]
    assert len(adb.tags) == 1002


def test_input_and_window_problems_do_not_reset_each_other(adb, caplog):
    caplog.set_level(logging.DEBUG, logger="arknights_mower.utils.log")
    device = adb.device
    device._profile.preset_id = "windows.mumu12"
    adb.replies = [b"unknown header\n"] * 3 + [b"\xff\n"]
    adb.once = [GAME + DIALOG] * 4
    for _ in range(4):
        assert device.current_focus() == ""
    header, windows, encoding = focus_issues(caplog)
    assert "INPUT" in header and "unknown header" in header
    assert "TOP_WINDOW" in windows and "android/Dialog" in windows
    assert "UTF-8" in encoding and "xff" in encoding


def test_window_decode_failure_still_propagates(adb, caplog):
    caplog.set_level(logging.DEBUG, logger="arknights_mower.utils.log")
    adb.replies = [GAME.replace(b"game", b"\xff")] * 2
    for _ in range(2):
        with pytest.raises(UnicodeDecodeError):
            adb.device.current_focus()
    (issue,) = focus_issues(caplog)
    assert "UTF-8" in issue and "mCurrentFocus=" in issue


def test_selected_app_only_logs_an_invalid_display(adb, caplog):
    caplog.set_level(logging.DEBUG, logger="arknights_mower.utils.log")
    device = adb.device
    device._profile.preset_id = "windows.mumu12"
    device._profile.mumu_app_index = 1
    app = f"mFocusedApp=ActivityRecord{{abc u10 {device.game_package}/Main t1}}\n".encode()
    adb.replies = [
        b"Display: mDisplayId=3\n" + app.replace(b"u10 ", b"u0 "),
        b"Display: mDisplayId=3\nmFocusedApp=null\n",
        b"Display: mDisplayId=0\n" + app,
    ]
    assert device.current_focus() == ""
    assert device.current_focus() == ""
    assert not focus_issues(caplog)
    with pytest.raises(DeviceRecoveryError, match="独立游戏显示屏"):
        device.current_focus()
    (issue,) = focus_issues(caplog)
    assert "APP" in issue and "mDisplayId=0" in issue


def test_mumu_input_disagreement_requires_full_top_display_query(adb, caplog):
    caplog.set_level(logging.DEBUG, logger="arknights_mower.utils.log")
    device = adb.device
    device._profile.preset_id = "windows.mumu12"
    game = f"{device.game_package}/{config.APP_ACTIVITY_NAME}"
    normal = (
        "  FocusedDisplayId: 0\n  FocusedApplications:\n"
        f"    displayId=0, name='ActivityRecord{{abc u0 {game} t2}}', dispatchingTimeout=5000ms\n"
        f"  FocusedWindows:\n    displayId=0, name='abc {game}'\n  FocusRequests:\n"
    ).encode()
    adb.replies = [
        normal,
        normal.replace(b"abc " + game.encode(), b"abc android/Dialog"),
        normal,
    ]
    adb.once = [
        b"Display: mDisplayId=0\n"
        + GAME
        + b"Display: mDisplayId=2\n"
        + DIALOG
        + b"mTopFocusedDisplayId=2\n"
    ]
    assert device.current_focus() == game
    assert device.current_focus() == "android/Dialog"
    assert device.current_focus() == game
    (issue,) = focus_issues(caplog)
    assert "焦点应用与窗口不一致" in issue
    assert "ActivityRecord{" in issue and "abc android/Dialog" in issue
    assert "mTopFocusedDisplayId=" not in caplog.text
    stream, fallback = adb.sockets
    assert "dumpsys input " in stream.sent[1]
    assert "dumpsys window" not in stream.sent[1]
    assert "dumpsys window |" in fallback.sent[1]
    assert "mTopFocusedDisplayId=" in fallback.sent[1]


def test_guest_loop_runs_one_input_dump_per_request_and_exposes_extra_window(adb):
    shell = shutil.which("bash")
    if shell is None:
        pytest.skip("需要 Bash 执行离线 Android 命令检查")
    adb.device._profile.preset_id = "windows.mumu12"
    adb.replies = [b""]
    adb.once = [DIALOG]
    adb.device.current_focus()
    command = adb.sockets[0].sent[1].removeprefix("exec:")
    # 使用真实查询命令，仅替换 Android 服务。第二次观察中弹窗获得焦点。
    script = (
        r"""
dumpsys() {
    [ "$1" = input ] || exit 1
    echo '  Other heading'
    echo '  FocusedDisplayId: 0'
    echo '  FocusedApplications:'
    echo '    game'
    echo '  FocusedWindows:'
    echo '    game'
    if [ "$tag" = second ]; then echo '    android/Dialog'; fi
    echo '  FocusRequests:'
    echo '  Unrelated data'
}
"""
        + command
    )
    result = subprocess.run(
        [shell, "--noprofile", "--norc", "-c", script],
        input=b"first\nsecond\n",
        capture_output=True,
        check=True,
        timeout=5,
    )
    common = (
        b"  FocusedDisplayId: 0\n  FocusedApplications:\n    game\n"
        b"  FocusedWindows:\n    game\n"
    )
    assert result.stdout == (
        common
        + b"  FocusRequests:\nmower-focus:first\n"
        + common
        + b"    android/Dialog\nmower-focus:second\n"
    )


@pytest.mark.parametrize("unsupported", [b"", DIALOG.replace(b"}", b"")])
def test_unsupported_displays_uses_full_dump_and_never_caches_focus(adb, unsupported):
    adb.replies = [unsupported, DIALOG]
    adb.once = [GAME]
    assert adb.device.current_focus() == "game/Main"
    assert adb.device.current_focus() == "android/Dialog"
    unsupported, once, stream = adb.sockets
    assert unsupported.closed and once.closed
    assert once.sent[1] == "exec:dumpsys window | grep mCurrentFocus"
    assert "dumpsys window | grep mCurrentFocus" in stream.sent[1]


@pytest.mark.parametrize(
    "prefix",
    [b"", b"Display: mDisplayId=0\nDisplay: mDisplayId=3\nmFocusedApp=null\n"],
)
def test_app_query_requires_display_metadata_and_correct_user(adb, prefix):
    device = adb.device
    device._profile.preset_id = "windows.mumu12"
    device._profile.mumu_app_index = 1
    game = f"{device.game_package}/Main"
    app = f"  mFocusedApp=ActivityRecord{{abc u10 {game} t1}}\n".encode()
    adb.replies = [prefix + app, b"Display: mDisplayId=3\n" + app]
    adb.once = [b"Display: mDisplayId=3\n" + app.replace(b"u10 ", b"u0 ")]
    assert device.current_focus() == ""
    assert device.current_focus() == game
    assert "dumpsys window displays" in adb.sockets[0].sent[1]
    assert "dumpsys window |" in adb.sockets[1].sent[1]


def test_incomplete_window_stays_unconfirmed_after_fallback(adb, caplog):
    caplog.set_level(logging.DEBUG, logger="arknights_mower.utils.log")
    partial = GAME.replace(b"}", b"")
    adb.replies = [partial, partial, DIALOG]
    adb.once = [partial]
    assert adb.device.current_focus() == ""
    assert adb.device.current_focus() == ""
    assert adb.device.current_focus() == "android/Dialog"
    (issue,) = focus_issues(caplog)
    assert "无法解析窗口记录" in issue


@pytest.mark.parametrize("broken", ["truncated", "extra_app", "extra_null", "multiple"])
def test_inconsistent_full_dump_cannot_confirm_or_launch_a_clone(adb, broken):
    device = adb.device
    device._profile.preset_id = "windows.mumu12"
    device._profile.mumu_app_index = 1
    app = f"mFocusedApp=ActivityRecord{{abc u10 {device.game_package}/Main t1}}\n".encode()
    display = b"Display: mDisplayId=3\n"
    if broken == "extra_app":
        data = display + b"mFocusedApp=null\n" + app
    elif broken == "extra_null":
        data = display + app + b"mFocusedApp=null\n"
    elif broken == "multiple":
        data = display + app + b"Display: mDisplayId=4\n" + app
    else:
        data = display + app.replace(b"}", b"")
    adb.replies = [b"" if broken == "multiple" else data]
    adb.once = [data]
    with pytest.raises(DeviceRecoveryError):
        device.check_current_focus()
    assert len(adb.sockets) == 2
    assert all("dumpsys window" in conn.sent[1] for conn in adb.sockets)


@pytest.mark.parametrize("duplicate", [True, False])
def test_only_one_identified_top_display_can_confirm_a_window(adb, duplicate):
    adb.device._profile.preset_id = "windows.mumu12"
    adb.replies = [b""]
    window = (
        b"Display: mDisplayId=0\n"
        + DIALOG.replace(b"}", b"")
        + b"Display: mDisplayId=3\n"
        + GAME
        + b"mTopFocusedDisplayId=3\n"
    )
    if duplicate:
        window = b"mTopFocusedDisplayId=0\n" + window
    adb.once = [window]
    assert adb.device.current_focus() == ("" if duplicate else "game/Main")


def test_null_on_other_display_cannot_suppress_a_missing_top_focus(adb, caplog):
    caplog.set_level(logging.DEBUG, logger="arknights_mower.utils.log")
    adb.device._profile.preset_id = "windows.mumu12"
    adb.replies = [b""] * 3
    missing = (
        b"Display: mDisplayId=0\nmCurrentFocus=null\n"
        b"Display: mDisplayId=3\nmTopFocusedDisplayId=3\n"
    )
    adb.once = [missing, missing + b"mCurrentFocus=null\n", missing]
    for _ in range(3):
        assert adb.device.current_focus() == ""
    reports = [m for m in focus_issues(caplog) if "TOP_WINDOW" in m]
    assert len(reports) == 2
    assert all("未找到当前显示屏的焦点字段" in m for m in reports)


@pytest.mark.parametrize("fragment", [1, 4096])
def test_marker_text_in_a_title_does_not_disable_stream(adb, fragment):
    adb.fragment = fragment
    adb.replies = [GAME.replace(b"game/Main", b"mower-focus:menu"), DIALOG]
    adb.once = [DIALOG]
    assert adb.device.current_focus() == "mower-focus:menu"
    assert adb.device.current_focus() == "android/Dialog"
    assert len(adb.sockets) == 1 and len(adb.tags) == 2


@pytest.mark.parametrize("failure", ["eof", "stale", "two_tags", "oversize"])
def test_incomplete_or_mismatched_response_is_discarded_before_fallback(adb, failure):
    adb.replies = [
        GAME,
        lambda tag: {
            "eof": GAME,
            "stale": GAME + b"mower-focus:" + adb.tags[0],
            "two_tags": GAME + b"mower-focus:" + adb.tags[0] + b"mower-focus:" + tag,
            "oversize": GAME + b"x" * 65536 + b"\nmower-focus:" + tag,
        }[failure],
    ]
    adb.once = [DIALOG, b"mCurrentFocus=null\n"]
    assert adb.device.current_focus() == "game/Main"
    assert adb.device.current_focus() == "android/Dialog"
    assert adb.sockets[0].closed
    assert adb.device.current_focus() == ""
    assert len(adb.tags) == 2


def test_reconnect_and_target_change_drop_the_previous_stream(adb):
    client = adb.device.client
    adb.replies = [GAME, DIALOG, GAME]
    assert adb.device.current_focus() == "game/Main"
    client.reconnect()
    assert adb.sockets[0].closed
    assert adb.device.current_focus() == "android/Dialog"
    client.device_id = "B"
    assert adb.device.current_focus() == "game/Main"
    assert adb.sockets[-2].closed
    assert adb.sockets[-1].sent[0] == "host:transport:B"


def test_reconnect_invalidates_inflight_query_before_closing_socket(adb, monkeypatch):
    sending = Event()
    closed = Event()

    def interrupted(tag):
        sending.set()
        assert closed.wait(5)
        raise ConnectionError("stream closed")

    adb.replies = [GAME, interrupted]
    adb.once = [DIALOG]
    assert adb.device.current_focus() == "game/Main"
    (stream,) = adb.sockets
    close = stream.close

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(adb.device.current_focus)
        assert sending.wait(5)

        def close_during_send():
            close()
            closed.set()
            with pytest.raises(ConnectionError, match="设备连接已更换"):
                pending.result(timeout=5)

        monkeypatch.setattr(stream, "close", close_during_send)
        adb.device.client.reconnect()
    assert adb.once == [DIALOG]


def test_no_interactive_reply_uses_one_shot_for_the_rest_of_the_connection(adb):
    def silent(tag):
        raise socket.timeout("no interactive reply")

    adb.replies = [silent]
    adb.once = [DIALOG, GAME]
    assert adb.device.current_focus() == "android/Dialog"
    assert adb.device.current_focus() == "game/Main"
    assert len(adb.tags) == 1
    assert all(s.closed for s in adb.sockets)


@pytest.mark.parametrize("reason", ["cancel", "deadline", "interrupt", "rebind"])
def test_late_response_cannot_trigger_fallback_or_confirm_focus(adb, reason):
    client = adb.device.client
    expired = False

    def remaining():
        if expired:
            raise TimeoutError("expired")
        return 1

    def invalidate(tag):
        nonlocal expired
        if reason == "cancel":
            config.stop_mower.set()
        elif reason == "deadline":
            expired = True
        elif reason == "interrupt":
            client.interrupt_io()
        else:
            client.device_id = "B"
        return GAME + b"mower-focus:" + tag

    adb.replies = [invalidate]
    error = {"cancel": MowerExit, "deadline": TimeoutError}.get(reason, ConnectionError)
    with pytest.raises(error), device_io_budget(remaining):
        adb.device.current_focus()
    (stream,) = adb.sockets
    assert stream.closed


def test_overlapping_observations_use_independent_replies(adb):
    def observe_during_request(tag):
        assert adb.device.current_focus() == "android/Dialog"
        return GAME + b"mower-focus:" + tag

    adb.once = [DIALOG]
    adb.replies = [observe_during_request]
    assert adb.device.current_focus() == "game/Main"
    assert len(adb.tags) == 1 and len(adb.sockets) == 2


def test_reply_fragments_share_one_deadline_without_an_outer_budget(adb, monkeypatch):
    now = 0

    def advance():
        nonlocal now
        now += 0.25
        return now

    adb.replies = [GAME]
    adb.fragment = 1
    monkeypatch.setattr(focus, "monotonic", advance)
    with pytest.raises(TimeoutError):
        adb.device.current_focus()
    (stream,) = adb.sockets
    assert stream.closed


def test_plain_commands_never_enter_the_read_loop(adb):
    adb.once = [b"hello", GAME]
    client = adb.device.client
    assert client.run("echo hello") == b"hello"
    assert client.run("dumpsys window | grep mCurrentFocus") == GAME
    assert not adb.tags
    assert [s.sent for s in adb.sockets] == [
        ["host:transport:A", "exec:echo hello"],
        ["host:transport:A", "exec:dumpsys window | grep mCurrentFocus"],
    ]
    client.device_id = None
    with pytest.raises(ConnectionError) as error:
        client.run("input keyevent 4")
    assert error.value.input_not_sent
    assert len(adb.sockets) == 2
