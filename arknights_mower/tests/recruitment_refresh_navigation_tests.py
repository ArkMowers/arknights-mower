"""办公室换班完成后读取刷新恢复信息，采集失败不重复换班。"""

import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest

from arknights_mower.solvers import base_schedule as base
from arknights_mower.solvers import recruit
from arknights_mower.tests import dorm_recovery_tests
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.device.recovery import DeviceRecoveryError
from arknights_mower.utils.image import bytes2img
from arknights_mower.utils.plan import Room
from arknights_mower.utils.scene import Scene
from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes

solver = dorm_recovery_tests.solver


@pytest.fixture
def refresh_io(monkeypatch):
    reader = ModuleType("arknights_mower.utils.recruitment_refresh_reader")
    reader.read_office_refresh = Mock(
        return_value={
            "available": 0,
            "remaining_seconds": 19063,
            "progress_percent": 44,
            "observed_at": 1793102400,
            "source": "office",
        }
    )
    reader.read_recruit_refresh = Mock(
        return_value={
            "available": 2,
            "remaining_seconds": None,
            "progress_percent": None,
            "observed_at": 1793102400,
            "source": "recruit",
        }
    )
    storage = ModuleType("arknights_mower.utils.recruitment_refresh")
    storage.save_refresh_observation = Mock(return_value=1)
    monkeypatch.setitem(sys.modules, reader.__name__, reader)
    monkeypatch.setitem(sys.modules, storage.__name__, storage)
    return reader, storage


@pytest.fixture
def office(solver, refresh_io):
    solver.task = SchedulerTask(
        task_plan={"contact": ["银灰"]}, task_type=TaskTypes.SELF_CORRECTION
    )
    solver.tasks = [solver.task]
    solver.op_data.plan["contact"] = [Room("银灰", "", ["黑角"])]
    solver.physical = ["黑角"]
    solver.trace = []
    panel = {"open": True}

    def observe(room, *args, **kwargs):
        assert panel["open"]
        solver.trace.append("residents")
        for operator in solver.op_data.operators.values():
            if operator.current_room == room:
                operator._current_room, operator.current_index = "", -1
        for index, name in enumerate(solver.physical):
            operator = solver.op_data.operators[name]
            operator._current_room, operator.current_index = room, index
            operator.time_stamp = datetime.now()
        return [{"agent": name, "mood": 20} for name in solver.physical]

    observe("contact")
    solver.trace.clear()
    solver.get_agent_from_room = Mock(side_effect=observe)

    def enter(room, **kwargs):
        panel["open"] = True
        solver.trace.append("enter")

    def detail(room):
        panel["open"] = True

    def choose(agents, room, **kwargs):
        assert panel["open"]
        solver.trace.append("choose")
        solver.selected = list(agents)

    def confirm(room, new_plan):
        solver.trace.append("staffing")
        solver.physical = solver.selected.copy()

    def leave(*args, **kwargs):
        panel["open"] = False
        solver.trace.append("exit")

    def read(owner):
        assert owner is solver
        assert panel["open"] is True
        solver.trace.append("refresh")
        return refresh_io[0].read_office_refresh.return_value

    solver.enter_room = Mock(side_effect=enter)
    solver.turn_on_room_detail = Mock(side_effect=detail)
    solver.choose_agent = Mock(side_effect=choose)
    solver.tap_confirm = Mock(side_effect=confirm)
    solver.tap = Mock()
    solver.back = Mock(side_effect=leave)
    solver.sleep = Mock()
    solver.scene = Mock(
        side_effect=lambda: Scene.INFRA_DETAILS if panel["open"] else Scene.INFRA_MAIN
    )
    solver.detect_room = Mock(side_effect=lambda: "contact" if panel["open"] else "")
    solver.find = Mock(
        side_effect=lambda name, **kwargs: (
            ((20, 20), (30, 30))
            if name == "arrange_check_in_on" and panel["open"]
            else ((10, 10), (15, 15))
            if name == "confirm_blue" or name == "room_detail" and panel["open"]
            else None
        )
    )
    refresh_io[0].read_office_refresh.side_effect = read
    solver.panel = panel
    return solver


def test_staffing_and_readback_precede_refresh_panel(office, refresh_io):
    office.agent_arrange_room({}, "contact", office.task.plan)

    assert office.trace == [
        "enter",
        "residents",
        "choose",
        "staffing",
        "residents",
        "refresh",
        "exit",
    ]
    assert office.task.plan == {}
    assert office.physical == ["银灰"]
    assert refresh_io[1].save_refresh_observation.call_args.kwargs == {
        **refresh_io[0].read_office_refresh.return_value,
        "operators": ["银灰"],
        "staffing_changed": True,
    }
    office.tap.assert_not_called()
    office.back.assert_called_once()
    office.sleep.assert_not_called()


@pytest.mark.parametrize("failure", ["reading", "storage"])
def test_refresh_failure_keeps_successful_staffing(office, refresh_io, failure):
    if failure == "reading":
        refresh_io[0].read_office_refresh.side_effect = ValueError("unreadable")
    else:
        refresh_io[1].save_refresh_observation.side_effect = OSError("storage")

    office.agent_arrange_room({}, "contact", office.task.plan)

    assert office.task.plan == {}
    assert office.physical == ["银灰"]
    office.choose_agent.assert_called_once()
    office.tap_confirm.assert_called_once()
    office.enter_room.assert_called_once_with("contact")
    office.back.assert_called_once()
    office.tap.assert_not_called()
    office.sleep.assert_not_called()


@pytest.mark.parametrize("planned", [False, True])
def test_patrol_reads_current_office_only_without_planned_staffing(
    office, refresh_io, planned
):
    for operator in office.op_data.operators.values():
        operator.time_stamp = datetime.now()
    office.op_data.operators["黑角"].time_stamp = datetime.now() - timedelta(hours=3)
    office._initial_mood_refresh_rooms = {"contact"}
    if not planned:
        office.task.plan.clear()

    office._read_agent_mood(rooms={"contact"})

    assert office.trace == (
        ["enter", "residents", "exit"]
        if planned
        else ["enter", "residents", "refresh", "exit"]
    )
    assert refresh_io[0].read_office_refresh.call_count == int(not planned)
    if not planned:
        assert (
            refresh_io[1].save_refresh_observation.call_args.kwargs["staffing_changed"]
            is False
        )
    office.choose_agent.assert_not_called()
    office.tap.assert_not_called()
    office.back.assert_called_once_with()
    office.sleep.assert_not_called()


@pytest.mark.parametrize("failure", [MowerExit(), DeviceRecoveryError("device")])
def test_office_cancellation_propagates_without_extra_navigation(
    office, refresh_io, failure
):
    refresh_io[0].read_office_refresh.side_effect = failure

    with pytest.raises(type(failure)):
        office._observe_office_refresh()

    office.back.assert_not_called()
    office.tap.assert_not_called()
    office.sleep.assert_not_called()
    refresh_io[1].save_refresh_observation.assert_not_called()


@pytest.mark.parametrize(
    "failure", [None, ValueError("unreadable"), OSError("storage")]
)
def test_recruit_main_reads_refresh_count_without_game_input(refresh_io, failure):
    instance = object.__new__(recruit.RecruitSolver)
    instance.recruit_index = 5
    instance.scene = Mock(return_value=Scene.RECRUIT_MAIN)
    instance.tap = Mock()
    instance.sleep = Mock()
    if isinstance(failure, ValueError):
        refresh_io[0].read_recruit_refresh.side_effect = failure
    elif failure is not None:
        refresh_io[1].save_refresh_observation.side_effect = failure

    assert instance.transition() is True

    refresh_io[0].read_recruit_refresh.assert_called_once_with(instance)
    if failure is None:
        refresh_io[1].save_refresh_observation.assert_called_once_with(
            **refresh_io[0].read_recruit_refresh.return_value
        )
    instance.tap.assert_not_called()
    instance.sleep.assert_not_called()


@pytest.mark.parametrize("source", ["office", "recruit"])
def test_current_frame_observation_reaches_saved_refresh_history(
    income_db, monkeypatch, source
):
    import socket
    import subprocess

    from arknights_mower.solvers import record
    from arknights_mower.utils import recruitment_refresh_reader as reader

    forbidden = Mock(side_effect=AssertionError("external I/O or game input"))
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(
        reader.rapidocr, "engine", reader.rapidocr.create_engine(threads=2)
    )
    monkeypatch.setattr(reader, "time", lambda: 1793430000.0)
    filename = (
        "office_refresh_detail_20261031.png"
        if source == "office"
        else "recruit_refresh_20261031.png"
    )
    frame = bytes2img((Path(__file__).with_name("fixtures") / filename).read_bytes())
    owner = object.__new__(
        base.BaseSchedulerSolver if source == "office" else recruit.RecruitSolver
    )
    owner.recog = SimpleNamespace(img=frame, update=forbidden)
    owner.tap, owner.back, owner.sleep = forbidden, forbidden, forbidden
    if source == "office":
        assert owner.detect_room() == "contact"
        owner.op_data = SimpleNamespace(get_current_room=Mock(return_value=["银灰"]))
        owner._observe_office_refresh(staffing_changed=True)
    else:
        owner.scene = Mock(return_value=Scene.RECRUIT_MAIN)
        owner.recruit_index = 5
        assert owner.transition() is True

    with record._conn() as connection:
        saved = connection.execute(
            "SELECT source,available,remaining_seconds,progress_percent,staffing_changed "
            "FROM recruitment_refresh_observation"
        ).fetchall()
    assert saved == [
        ("office", 0, 18691, 45, 1)
        if source == "office"
        else ("recruit", 0, 19096, None, 0)
    ]
    forbidden.assert_not_called()
