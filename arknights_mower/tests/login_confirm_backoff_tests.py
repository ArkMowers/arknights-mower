"""Offline regression tests for bounded retries on repeated login CONFIRM dialogs."""

from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from arknights_mower.utils import config
from arknights_mower.utils.graph import SceneGraphSolver
from arknights_mower.utils.scene import Scene
from arknights_mower.utils.solver import LOGIN_CONFIRM_BACKOFF, StrategyError


def _make_solver(scenes, *, advance_on="tap"):
    state = SimpleNamespace(index=0)
    solver = object.__new__(SceneGraphSolver)
    solver.device = Mock()
    solver.recog = SimpleNamespace(update=Mock(), img=None)
    solver.find = Mock(return_value=((928, 708), (992, 772)))

    def current_scene():
        return scenes[min(state.index, len(scenes) - 1)]

    def advance(*_args, **_kwargs):
        state.index += 1

    if advance_on == "tap":
        solver.device.tap.side_effect = advance
    solver.scene = Mock(side_effect=current_scene)
    solver.sleep_calls = []
    solver.sleep = Mock(
        side_effect=lambda interval=1: solver.sleep_calls.append(interval)
    )
    solver.waiting_solver = Mock(side_effect=advance)
    return solver


@pytest.mark.parametrize("caller", ["login", "graph"])
def test_repeated_confirm_dialog_backs_off_and_aborts(caller, monkeypatch):
    monkeypatch.setattr(config, "MAX_RETRYTIME", 3)
    solver = _make_solver([Scene.CONFIRM])
    with patch("arknights_mower.utils.solver.send_message") as notify:
        with pytest.raises(StrategyError, match="连续 6 次遇到确认框"):
            if caller == "login":
                solver.login()
            else:
                solver.scene_graph_navigation(Scene.INDEX)
    # Each tap() also sleeps for its default 1s post-tap interval.
    assert solver.sleep_calls == [1, 1, 15, 1, 30, 1, 60, 1, 60, 1]
    assert solver.device.tap.call_count == len(LOGIN_CONFIRM_BACKOFF)
    notify.assert_called_once()
    assert notify.call_args.kwargs["archive_screenshots"] is True


@pytest.mark.parametrize("caller", ["login", "graph"])
def test_confirm_interleaved_with_login_start_does_not_reset_backoff(
    caller, monkeypatch
):
    monkeypatch.setattr(config, "MAX_RETRYTIME", 3)
    sequence = [Scene.CONFIRM, Scene.LOGIN_START, Scene.LOADING] * 7 + [Scene.CONFIRM]
    solver = _make_solver(sequence)
    with patch("arknights_mower.utils.solver.send_message") as notify:
        with pytest.raises(StrategyError, match="连续 6 次遇到确认框"):
            if caller == "login":
                solver.login()
            else:
                solver.scene_graph_navigation(Scene.INDEX)
    assert [d for d in solver.sleep_calls if d > 1] == [15, 30, 60, 60]
    notify.assert_called_once()


@pytest.mark.parametrize("caller", ["login", "graph"])
def test_transient_confirm_dialog_proceeds_without_backoff_or_alert(
    caller, monkeypatch
):
    monkeypatch.setattr(config, "MAX_RETRYTIME", 3)
    solver = _make_solver([Scene.CONFIRM, Scene.CONFIRM, Scene.INDEX])
    with patch("arknights_mower.utils.solver.send_message") as notify:
        if caller == "login":
            solver.login()
        else:
            solver.scene_graph_navigation(Scene.INDEX)
    assert [d for d in solver.sleep_calls if d > 1] == []
    assert solver.device.tap.call_count == 2
    notify.assert_not_called()
