"""前台游戏消失后的只读退出记录查询。"""

import logging
from unittest.mock import MagicMock

import pytest

from arknights_mower.utils import config
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.device.device import Device
from arknights_mower.utils.device.io_budget import device_io_budget, io_timeout

NOW = "2026-12-23 14:29:08.010"
LAUNCHER = "com.mumu.launcher/com.mumu.launcher.Launcher"


def record(package, *, reason=5, user=0, stamp="2026-12-23 14:29:08.010"):
    return (
        "  ApplicationExitInfo #0:\n"
        f"    timestamp={stamp}\n"
        "    pid=1234\n"
        f"    user={user}\n"
        f"    process={package}\n"
        f"    reason={reason} (private text)\n"
        "    status=11\n"
        "    description=private text\n"
        "    trace=/data/private\n"
    )


@pytest.fixture
def game(monkeypatch, caplog):
    device = object.__new__(Device)
    device.client = MagicMock()
    monkeypatch.setattr(Device, "recover", lambda self, action: action())
    monkeypatch.setattr(config.conf.tap_to_launch_game, "mode", "adb")
    package = device.game_package
    game_focus = f"{package}/{config.APP_ACTIVITY_NAME}"
    device.current_focus = MagicMock(return_value=game_focus)
    device.client.run.return_value = b""
    caplog.set_level(logging.DEBUG, logger="arknights_mower.utils.log")
    assert device.check_current_focus() is False
    device.current_focus.side_effect = [LAUNCHER, game_focus, LAUNCHER, game_focus]
    session = device.client.session.return_value.__enter__.return_value
    session.exec.return_value = (NOW + "\n" + record(package)).encode()
    return device, session


def test_game_exit_on_transition_uses_only_current_main_process(game, caplog):
    device, session = game
    package = device.game_package
    session.exec.return_value = (
        NOW
        + "\n"
        + record(package + ":pushcore", reason=6)
        + record(package, user=10, reason=4)
        + record(package)
        + record(package, reason=3, stamp="2026-12-23 14:28:00.000")
    ).encode()
    assert device.check_current_focus() is True
    session.exec.assert_called_once()
    assert f"dumpsys activity exit-info {package} " in session.exec.call_args.args[0]
    device.client.session.return_value.__exit__.assert_called_once()
    assert "原生崩溃" in caplog.text
    assert "14:29:08.010" in caplog.text
    assert "private" not in caplog.text
    assert "内存不足" not in caplog.text
    assert [c.args[0].split()[0] for c in device.client.run.call_args_list] == [
        "ps",
        "am",
    ]


def test_compact_android_exit_history_distinguishes_process_and_subreason(game, caplog):
    device, session = game
    session.exec.return_value = (
        f"{NOW}\nApplicationExitInfo #1:\n"
        f" timestamp={NOW} pid=12345 realUid=10000 user=0\n"
        f" process={device.game_package} reason=3 (LOW_MEMORY) subreason=5 status=9\n"
        " description=private reason=6\n"
    ).encode()
    assert device.check_current_focus() is True
    assert "内存不足" in caplog.text
    assert "private" not in caplog.text


def test_same_second_exit_before_last_focus_is_excluded():
    from arknights_mower.utils.device.game_exit import _recent_exit

    package = "com.hypergryph.arknights"
    data = ("2026-12-23 14:29:08.900\n" + record(package)).encode()
    assert _recent_exit(data, package, 0.02) is None
    assert _recent_exit(data, package, 1)[1] == 5


@pytest.mark.parametrize(
    "case", ["first", "stopped", "main", "query_error", "budget", "rebound"]
)
def test_no_exit_read_for_unconfirmed_loss_or_short_budget(game, case):
    device, session = game
    if case == "first":
        device._last_game_focus = None
    elif case == "stopped":
        device.exit()
    elif case == "rebound":
        device.client = MagicMock()
        device.client.run.return_value = b""
    elif case == "main":
        device.client.run.return_value = (
            f"u0_a12 2345 S {device.game_package}\n".encode()
        )
    elif case == "query_error":
        device.client.run.side_effect = [OSError(), b""]
    with device_io_budget(lambda: 0.1 if case == "budget" else 10):
        assert device.check_current_focus() is True
    session.exec.assert_not_called()
    device.client.session.assert_not_called()


@pytest.mark.parametrize(
    "case", ["old", "future", "unsupported", "timeout", "malformed"]
)
def test_missing_exit_info_never_blocks_launch_or_logs_raw_output(game, case, caplog):
    device, session = game
    observed_budget = []
    if case == "timeout":

        def timeout(cmd):
            observed_budget.append(io_timeout(10))
            raise TimeoutError("private")

        session.exec.side_effect = timeout
    elif case == "unsupported":
        session.exec.return_value = b"Permission Denial: private"
    else:
        stamp = {
            "old": "2020-01-01 14:29:08.000",
            "future": "2030-01-01 14:29:08.000",
            "malformed": "private",
        }[case]
        session.exec.return_value = (
            NOW + "\n" + record(device.game_package, stamp=stamp)
        ).encode()
    assert device.check_current_focus() is True
    session.exec.assert_called_once()
    if case == "timeout":
        assert len(observed_budget) == 1 and 0 < observed_budget[0] <= 1
    assert "原生崩溃" not in caplog.text
    assert "private" not in caplog.text
    assert device.client.run.call_args.args[0].startswith("am start ")


def test_stop_during_diagnostic_prevents_launch(game):
    device, session = game
    session.exec.side_effect = MowerExit
    with pytest.raises(MowerExit):
        device.check_current_focus()
    assert device.client.run.call_count == 1
    device.client.session.return_value.__exit__.assert_called_once()
