"""跑单提交后仍显示选人页时，核验实际驻员并完成订单与原班恢复。"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from arknights_mower.solvers import base_schedule
from arknights_mower.tests.run_order_restoration_tests import (
    ORIGINAL,
    ROOM,
    prepare_order,
)
from arknights_mower.tests.run_order_restoration_tests import offline as offline
from arknights_mower.tests.run_order_restoration_tests import solver as solver
from arknights_mower.utils import solver as solver_utils
from arknights_mower.utils.performance import PERFORMANCE_PRESETS
from arknights_mower.utils.recognize import RecognizeError, Scene
from arknights_mower.utils.scheduler_task import SchedulerTask


@pytest.mark.parametrize(
    "room_return",
    [
        "immediate",
        "delayed",
        "retry",
        "map_after_retry",
        "map_after_submission",
        "stuck",
        "wrong_room",
        "secondary",
        "reconnecting",
    ],
)
def test_retained_selection_after_submission_verifies_room_before_reading_roster(
    solver, monkeypatch, room_return
):
    task, place = prepare_order(solver, monkeypatch, adjusted=False)
    target = task.plan[ROOM].copy()
    state = {"page": "details", "selected": None, "now": 0.0, "room_at": None}
    solver._selection_profile_snapshot = PERFORMANCE_PRESETS["xhigh"]
    monkeypatch.setattr(base_schedule, "monotonic", lambda: state["now"])
    monkeypatch.setattr(
        solver_utils, "time", SimpleNamespace(monotonic=lambda: state["now"])
    )
    confirmations = []
    observed = []
    returns = []
    secondary_clicks = []
    network_waits = []
    reentries = []

    def sleep(seconds=1):
        state["now"] += seconds
        assert state["now"] < 200
        if state["room_at"] is not None and state["now"] >= state["room_at"]:
            state["page"] = "secondary" if room_return == "secondary" else "details"
            state["room_at"] = None

    def find(name, *args, **kwargs):
        visible = {
            "connecting": "connecting",
            "confirm_blue": "selection",
            "arrange_confirm": "secondary",
            "control_central": "map",
            "room_detail": "details",
            "nav_button": "order",
        }
        page = "details" if state["page"] == "wrong_room" else state["page"]
        return (1768, 1015) if visible.get(name) == page else None

    def scene():
        return {
            "map": Scene.INFRA_MAIN,
            "details": Scene.INFRA_DETAILS,
            "wrong_room": Scene.INFRA_DETAILS,
            "selection": Scene.INFRA_ARRANGE_ORDER,
            "connecting": Scene.CONNECTING,
            "secondary": Scene.INFRA_ARRANGE_CONFIRM,
            "order": Scene.ORDER_LIST,
        }[state["page"]]

    def choose(names, room, **kwargs):
        assert room == ROOM
        assert state["page"] == "selection"
        state["selected"] = names.copy()

    def tap(*args, **kwargs):
        if state["page"] == "details":
            state["page"] = "order" if args[0][0] < 200 else "selection"
            return
        if state["page"] == "order":
            state["page"] = "details"
            return
        if state["page"] == "secondary":
            secondary_clicks.append(state["now"])
            state["page"] = "details"
            return
        assert state["page"] == "selection"
        state["appointment"] = task.time
        confirmations.append(state["selected"].copy())
        place(state["selected"])
        state["page"] = "connecting"

    def finish_submission(**options):
        assert state["page"] == "connecting"
        network_waits.append(options)
        if options.get("restart_on_timeout") is False:
            assert solver._observation_deadline == pytest.approx(
                returns[0] + solver.performance_profile.transition_timeout
            )
            sleep(0.5)
            state["page"] = "details"
        else:
            state["page"] = (
                "map"
                if room_return == "map_after_submission" and confirmations == [target]
                else "selection"
            )
        return True

    def back(interval=1):
        if state["page"] == "selection" and confirmations == [target]:
            returns.append(state["now"])
            if room_return == "reconnecting":
                state["page"] = "connecting"
            elif room_return == "wrong_room":
                state["page"] = "wrong_room"
            elif room_return in ("delayed", "secondary"):
                state["room_at"] = state["now"] + 1.5
            elif room_return == "map_after_retry" and len(returns) == 2:
                state["page"] = "map"
            elif room_return == "immediate" or (
                room_return == "retry" and len(returns) == 2
            ):
                state["page"] = "details"
        elif confirmations == [target, ORIGINAL] and state["page"] == "details":
            state["page"] = "map"
        else:
            state["page"] = "details"
        sleep(interval)

    read = solver.get_agent_from_room.side_effect

    def observe(*args, **kwargs):
        assert state["page"] == "details"
        result = read(*args, **kwargs)
        observed.append([slot["agent"] for slot in result])
        return result

    enter_room = solver.enter_room.side_effect

    def enter(room, **kwargs):
        if state["page"] == "map":
            assert room == ROOM and kwargs == {"max_attempts": 1}
            reentries.append(solver._observation_deadline)
            state["page"] = "details"
            return
        if enter_room is not None:
            enter_room(room, **kwargs)

    solver.find = MagicMock(side_effect=find)
    solver.enter_room.side_effect = enter
    solver.choose_agent = MagicMock(side_effect=choose)
    solver.tap = MagicMock(side_effect=tap)
    solver.back.side_effect = back
    solver.sleep.side_effect = sleep
    solver.scene.side_effect = scene
    solver.detect_room = MagicMock(
        side_effect=lambda: "room_1_2" if state["page"] == "wrong_room" else ROOM
    )
    solver.waiting_solver = MagicMock(side_effect=finish_submission)
    solver.tap_confirm = base_schedule.BaseSchedulerSolver.tap_confirm.__get__(solver)
    solver._reach_run_order_trade_page = (
        base_schedule.BaseSchedulerSolver._reach_run_order_trade_page.__get__(solver)
    )
    solver._wait_for_run_order_completion = (
        base_schedule.BaseSchedulerSolver._wait_for_run_order_completion.__get__(solver)
    )
    solver.get_agent_from_room.side_effect = observe

    if room_return in ("stuck", "wrong_room"):
        with pytest.raises(RecognizeError, match="提交换人后未确认回到B101"):
            solver.agent_arrange(task.plan)

        assert confirmations == [target]
        assert observed == [ORIGINAL]
        assert task.plan == {ROOM: ORIGINAL}
        assert task.run_order_restore_pending
        assert task.time == state["appointment"]
        solver.accept_order.assert_not_called()
        assert len(returns) == (2 if room_return == "stuck" else 1)
        transition = solver.performance_profile.transition_timeout
        assert state["now"] - returns[0] == pytest.approx(len(returns) * transition)
        return

    solver.agent_arrange(task.plan)

    assert confirmations == [target, ORIGINAL]
    expected_returns = {"retry": 2, "map_after_retry": 2, "map_after_submission": 0}
    assert len(returns) == expected_returns.get(room_return, 1)
    if len(returns) == 2:
        assert returns[1] - returns[0] == pytest.approx(
            solver.performance_profile.transition_timeout
        )
    if room_return == "map_after_retry":
        assert reentries == [
            pytest.approx(returns[1] + solver.performance_profile.transition_timeout)
        ]
    elif room_return == "map_after_submission":
        assert len(reentries) == 1
    else:
        assert reentries == []
    assert len(secondary_clicks) == int(room_return == "secondary")
    assert network_waits == (
        [{}, {"restart_on_timeout": False}, {}]
        if room_return == "reconnecting"
        else [{}, {}]
    )
    assert observed[0] == observed[-1] == ORIGINAL
    assert observed[1:-1] and all(row == target for row in observed[1:-1])
    solver.accept_order.assert_called_once_with(verify=True)
    solver.drone.assert_not_called()
    solver.record_selection_failure.assert_not_called()
    assert solver.op_data.get_current_room(ROOM, True) == ORIGINAL
    assert task.plan == {}
    assert not hasattr(task, "run_order_restore_pending")
    assert not hasattr(task, "run_order_original_roster")


def test_submission_feedback_preserves_a_new_secondary_confirmation():
    solver = object.__new__(base_schedule.BaseSchedulerSolver)
    solver.task = SchedulerTask()
    solver.op_data = SimpleNamespace(mood_calculation_enabled=False)
    solver.recog = SimpleNamespace(w=1920, h=1080, update=MagicMock())
    state = {"page": "selection"}
    confirmed = []

    def find(name, **kwargs):
        visible = {
            "confirm_blue": "selection",
            "connecting": "connecting",
            "arrange_confirm": "secondary",
            "room_detail": "details",
        }
        return (1768, 1015) if visible.get(name) == state["page"] else None

    def tap(*args, **kwargs):
        confirmed.append(state["page"])
        state["page"] = "connecting" if state["page"] == "selection" else "details"

    solver.find = MagicMock(side_effect=find)
    solver.tap = MagicMock(side_effect=tap)
    solver.sleep = MagicMock()
    solver.back = MagicMock()
    solver.waiting_solver = MagicMock(
        side_effect=lambda **_: state.update(page="secondary") or True
    )

    solver.tap_confirm(ROOM)

    assert confirmed == ["selection", "secondary"]
    assert state["page"] == "details"
    solver.back.assert_not_called()
