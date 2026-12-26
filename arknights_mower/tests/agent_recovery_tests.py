"""画面无进展交给有界恢复；用户停止仍立即结束，不重放输入。"""

import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest

sys.modules.setdefault("arknights_mower.utils.skland", MagicMock())

from arknights_mower.solvers import base_mixin, base_schedule  # noqa: E402
from arknights_mower.solvers.base_mixin import (  # noqa: E402
    AgentSelectionNotReady,
    BaseMixin,
)
from arknights_mower.solvers.base_schedule import BaseSchedulerSolver  # noqa: E402
from arknights_mower.utils import config  # noqa: E402
from arknights_mower.utils.csleep import MowerExit  # noqa: E402
from arknights_mower.utils.scene import Scene  # noqa: E402


def test_unready_verification_does_not_sort_again_on_uncertain_page():
    solver = BaseMixin()
    solver.wait_for_arranged_agents = MagicMock(
        side_effect=AgentSelectionNotReady("移动中")
    )
    solver.switch_arrange_order = MagicMock()
    with pytest.raises(AgentSelectionNotReady):
        solver.verify_agent(["梅尔"], "room_1_1")
    solver.wait_for_arranged_agents.assert_called_once()
    solver.switch_arrange_order.assert_not_called()


@pytest.mark.parametrize("stopped", [False, True])
def test_room_recovery_is_bounded_and_user_stop_is_not_retried(monkeypatch, stopped):
    solver = MagicMock()
    solver._arrange_room = base_schedule.BaseSchedulerSolver._arrange_room.__get__(
        solver
    )
    # 没有排班任务时直接进房，不能让替身自动生成可用的总览会话。
    solver._arrangement_overview = BaseSchedulerSolver._arrangement_overview.__get__(
        solver
    )
    solver.task = None
    solver.scene.return_value = Scene.INFRA_MAIN
    attempts = [AgentSelectionNotReady("排序未变化")] * 4
    if stopped:
        attempts = [attempts[0], MowerExit()]
    solver.enter_room.side_effect = attempts
    monkeypatch.setattr(base_schedule, "save_exception", MagicMock())
    plan = {"room_1_1": ["梅尔"]}
    error = MowerExit if stopped else AgentSelectionNotReady
    with pytest.raises(error):
        BaseSchedulerSolver.agent_arrange_room(solver, {}, "room_1_1", plan)
    solver._overview.enter.assert_not_called()
    assert solver.enter_room.call_count == (2 if stopped else 4)
    solver.record_selection_failure.assert_not_called()
    assert plan == {"room_1_1": ["梅尔"]}
    solver.tap_confirm.assert_not_called()
    solver.device.exit.assert_not_called()


def room_solver(monkeypatch, *, enter_on=None, enter_after_reset=False):
    monkeypatch.setattr(config.conf, "screenshot_interval", 100)
    monkeypatch.setattr(config.conf, "selection_transition_timeout", 2.0)
    solver = BaseMixin()
    solver.recog = SimpleNamespace(img=None)
    state = {"room": "main", "taps": 0}
    solver.find = MagicMock(
        side_effect=lambda name: (
            ((10, 10), (30, 30))
            if name == "control_central" and state["room"] == "main"
            else None
        )
    )
    solver.detect_room = MagicMock(side_effect=lambda: state["room"])
    solver.scene = MagicMock(return_value=Scene.INFRA_MAIN)
    polygon = np.array([[400, 550], [400, 680], [700, 680], [700, 550]])
    monkeypatch.setattr(
        base_mixin.segment,
        "base",
        lambda *_, **_kwargs: {"room_1_1": polygon},
    )
    solver.adjust_room = MagicMock(side_effect=lambda p: p)

    def tap(*args, **kwargs):
        state["taps"] += 1
        if state["taps"] == enter_on or (
            enter_after_reset and solver.back_to_index.called
        ):
            state["room"] = "room_1_1"

    solver.tap = MagicMock(side_effect=tap)
    solver.sleep = MagicMock()
    monkeypatch.setattr(
        base_mixin,
        "perf_counter",
        lambda: round(
            sum(
                call.args[0] if call.args else 1 for call in solver.sleep.call_args_list
            ),
            6,
        ),
    )
    solver.back_to_index = MagicMock()
    solver.back_to_infrastructure = MagicMock()
    return solver


def test_room_entered_by_final_click_is_not_reported_failed(monkeypatch):
    solver = room_solver(monkeypatch, enter_on=5)
    solver.enter_room("room_1_1")
    assert solver.tap.call_count == 5
    solver.back_to_index.assert_not_called()


def test_delayed_map_frame_is_not_clicked_again(monkeypatch):
    solver = room_solver(monkeypatch)
    solver.sleep.side_effect = lambda *_: setattr(
        solver.detect_room, "side_effect", lambda: "room_1_1"
    )
    find = solver.find.side_effect
    solver.find.side_effect = lambda name: None if solver.sleep.called else find(name)
    solver.enter_room("room_1_1")
    solver.tap.assert_called_once()
    solver.sleep.assert_called_once_with(0.1)
    solver.back_to_index.assert_not_called()


@pytest.mark.parametrize(
    "previous_room,previous_scene",
    [("central", Scene.CTRLCENTER_ASSISTANT), ("room_1_2", Scene.INFRA_DETAILS)],
)
def test_enter_room_recovers_from_previous_room_without_home_relocation(
    monkeypatch, previous_room, previous_scene
):
    solver = room_solver(monkeypatch)
    state = {"room": previous_room}
    solver.find.side_effect = lambda name: (
        ((10, 10), (30, 30))
        if name == "control_central" and state["room"] == "main"
        else None
    )
    solver.detect_room.side_effect = lambda: state["room"]
    solver.scene = MagicMock(
        side_effect=lambda: (
            previous_scene if state["room"] == previous_room else Scene.INFRA_MAIN
        )
    )
    solver.back_to_infrastructure.side_effect = lambda: state.update(room="main")
    solver.tap.side_effect = lambda *_, **__: state.update(room="room_1_1")

    solver.enter_room("room_1_1")

    solver.back_to_infrastructure.assert_called_once()
    solver.tap.assert_called_once()
    solver.back_to_index.assert_not_called()


def test_unchanged_overview_is_reentered_before_more_room_clicks(monkeypatch):
    solver = room_solver(monkeypatch, enter_after_reset=True)
    solver.enter_room("room_1_1")
    assert solver.tap.call_count == 6
    solver.back_to_index.assert_called_once()
    solver.back_to_infrastructure.assert_called_once()


def test_failed_room_navigation_has_limit_and_identifies_target(monkeypatch):
    solver = room_solver(monkeypatch)
    with pytest.raises(RuntimeError, match="未成功进入房间 room_1_1"):
        solver.enter_room("room_1_1")
    assert solver.tap.call_count == 15
    assert solver.back_to_index.call_count == 2
    assert solver.back_to_infrastructure.call_count == 2


def test_stop_during_room_navigation_does_not_reenter_map(monkeypatch):
    solver = room_solver(monkeypatch)
    solver.tap.side_effect = MowerExit
    with pytest.raises(MowerExit):
        solver.enter_room("room_1_1")
    solver.tap.assert_called_once()
    solver.back_to_index.assert_not_called()


def test_connection_overlay_does_not_receive_room_taps(monkeypatch):
    solver = room_solver(monkeypatch)
    solver.find.side_effect = lambda name: name == "connecting"
    with pytest.raises(RuntimeError):
        solver.enter_room("room_1_1")
    solver.tap.assert_not_called()
