"""验证定期无人机加速在制造暂停后让出派发，并按实际观测恢复。"""

from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import cv2
import pytest

from arknights_mower.solvers import base_mixin, growth
from arknights_mower.solvers import base_schedule as base
from arknights_mower.solvers.base_mixin import RoomEntryUnconfirmed
from arknights_mower.tests import device_screenshot_backend_tests as screenshot_tests
from arknights_mower.utils import config, scheduler_task
from arknights_mower.utils import solver as solver_utils
from arknights_mower.utils.device.adb_client import socket as adb_socket
from arknights_mower.utils.device.adb_client.core import Client
from arknights_mower.utils.device.application import DeviceControl
from arknights_mower.utils.device.device import Device
from arknights_mower.utils.device.droidcast import DroidCastError
from arknights_mower.utils.device.io_budget import io_timeout
from arknights_mower.utils.device.screenshot_backend import ScreenshotSession
from arknights_mower.utils.image import bytes2img
from arknights_mower.utils.manufacture_product import product_task_meta
from arknights_mower.utils.operators import Operators
from arknights_mower.utils.plan import Plan, PlanConfig, Room
from arknights_mower.utils.product_recognition import manufacture_detail_pause_state
from arknights_mower.utils.recognize import RecognizeError, Scene
from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes

ROOM = "room_1_2"
WORKER = "鸿雪"
MANUFACTURE_FIXTURES = Path(__file__).parent / "fixtures" / "manufacture"


@pytest.fixture
def routine_drone(monkeypatch, offline_maintenance, request):
    room = getattr(request, "param", ROOM)

    class Clock(datetime):
        current = datetime(2026, 11, 26, 19, 15, 10)

        @classmethod
        def now(cls, tz=None):
            return cls.current

    monkeypatch.setattr(base, "datetime", Clock)
    monkeypatch.setattr(scheduler_task, "datetime", Clock)
    monkeypatch.setattr(
        config, "conf", config.Conf(drone_interval=1, maa_mall_enable=False)
    )
    monkeypatch.setattr(Operators, "current_room_changed_callback", None)
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = Operators(
        {
            "default_plan": Plan(
                {room: [Room(WORKER, "", ["图耶"], "制造站")]},
                PlanConfig("", "", ""),
            ),
            "backup_plans": [],
        }
    )
    assert solver.op_data.init_and_validate() is None
    soldier = solver.op_data.operators[WORKER]
    soldier.current_room, soldier.current_index = "", -1
    solver.tasks, solver.task = [], None
    solver.planned, solver.todo_task = True, False
    solver.enable_party = False
    solver.drone_room = room
    solver.drone_time = Clock.current - timedelta(hours=2)
    solver._routine_drone_pauses = {}
    solver.reload_time = None

    def reload():
        solver.reload_time = Clock.current

    solver.reload = Mock(side_effect=reload)
    solver.digit_reader = Mock()
    solver.digit_reader.get_drone.return_value = 199
    solver._confirm_drone_count = Mock()
    solver.sleep = Mock()
    state = SimpleNamespace(paused=True, page="overview")
    frames = {
        True: bytes2img(
            (MANUFACTURE_FIXTURES / "b303_product_settled_20261123.jpg").read_bytes()
        ),
        False: bytes2img((MANUFACTURE_FIXTURES / "adjusted_total.jpg").read_bytes()),
    }
    solver.recog = SimpleNamespace(w=1920, h=1080, img=None, gray=None)
    accelerate = ((1300, 900), (1350, 950))

    def enter(target_room):
        assert target_room == room and state.page == "overview"
        state.page = "room"

    def find(resource):
        return {
            ("overview", "control_central"): ((960, 540), (1000, 580)),
            ("room", "arrange_check_in"): ((960, 540), (1000, 580)),
            ("product", "manufacture_accelerate"): accelerate,
            ("acceleration", "all_in"): ((1400, 900), (1450, 950)),
        }.get((state.page, resource))

    def tap(where, **kwargs):
        if state.page == "room":
            state.page = "product"
            solver.recog.img = frames[state.paused]
            solver.recog.gray = cv2.cvtColor(solver.recog.img, cv2.COLOR_RGB2GRAY)
        else:
            assert state.page == "product" and where == accelerate
            if not state.paused:
                state.page = "acceleration"

    def navigate(scene):
        assert scene == Scene.INFRA_MAIN
        state.page = "overview"

    def back(*, interval):
        assert state.page == "product"
        state.page = "room"

    solver.enter_room = Mock(side_effect=enter)
    solver.detect_room = Mock(return_value=room)
    solver.back = Mock(side_effect=back)
    solver.find = Mock(side_effect=find)
    solver.tap = Mock(side_effect=tap)
    solver.scene_graph_navigation = Mock(side_effect=navigate)
    return solver, state, frames, Clock, accelerate


def test_routine_drone_releases_dispatch_until_actual_staffing_changes(routine_drone):
    solver, state, _, clock, accelerate = routine_drone
    previous_drone_time = solver.drone_time

    solver.infra_main()

    assert solver.todo_task and state.page == "overview"
    solver.reload.assert_called_once()
    assert solver.enter_room.call_count == 1
    assert all(call.args[0] != accelerate for call in solver.tap.call_args_list)
    solver.digit_reader.get_drone.assert_not_called()
    assert solver.drone_time is previous_drone_time
    assert solver.tasks == []
    assert solver.op_data.get_current_room(ROOM, bypass=True) == [""]
    for _ in range(3):
        clock.current += timedelta(minutes=30)
        solver._reconcile_room_observation(ROOM, [{"agent": "", "mood": -1}])
        solver.todo_task = False
        solver.infra_main()
    assert solver.enter_room.call_count == 1
    assert solver.drone_time is previous_drone_time

    worker = solver.op_data.operators[WORKER]
    worker.current_room, worker.current_index = ROOM, 0
    solver._reconcile_room_observation(
        ROOM, [{"agent": WORKER, "mood": -1, "observed": False}]
    )
    solver.todo_task = False
    solver.infra_main()
    assert solver.enter_room.call_count == 1
    assert solver.drone_time is previous_drone_time

    state.paused = False
    solver._reconcile_room_observation(ROOM, [{"agent": WORKER, "mood": 24}])
    solver.todo_task = False
    solver.infra_main()

    assert solver.enter_room.call_count == 2
    assert sum(call.args[0] == accelerate for call in solver.tap.call_args_list) == 1
    solver._confirm_drone_count.assert_called_once()
    assert solver.drone_time == clock.current

    solver.todo_task = False
    solver.infra_main()
    assert solver.enter_room.call_count == 2


@pytest.mark.parametrize("production", ["resumed", "paused", "unreadable"])
def test_routine_drone_rechecks_same_roster_after_fresh_read(routine_drone, production):
    solver, state, frames, clock, accelerate = routine_drone
    assert not solver._product_switching_enabled()
    assert not solver.op_data.mood_calculation_enabled
    roster = [{"agent": WORKER, "mood": 24}]
    worker = solver.op_data.operators[WORKER]
    worker.current_room, worker.current_index = ROOM, 0
    solver._reconcile_room_observation(ROOM, roster)
    previous_drone_time = solver.drone_time

    # 实际已离岗，暂停画面与上次读到的驻员名单不再一致。
    solver.infra_main()
    assert solver.enter_room.call_count == 1
    assert solver.drone_time is previous_drone_time
    solver.todo_task = False
    solver.infra_main()
    assert solver.enter_room.call_count == 1

    # 再次观测时已经有人进驻，期间没有读到空房。
    state.paused = production != "resumed"
    if production == "unreadable":
        frames[True][480:511, 1615:1755] = (255, 121, 0)
    for _ in range(3):
        solver._reconcile_room_observation(ROOM, roster)
        solver.todo_task = False
        solver.infra_main()

    assert solver.enter_room.call_count == 2
    assert sum(call.args[0] == accelerate for call in solver.tap.call_args_list) == (
        production == "resumed"
    )
    assert solver.sleep.call_count == (2 if production == "unreadable" else 0)
    if production == "resumed":
        solver._confirm_drone_count.assert_called_once()
        assert solver.drone_time == clock.current
    else:
        solver._confirm_drone_count.assert_not_called()
        assert solver.drone_time is previous_drone_time


@pytest.mark.parametrize("first_resample_has_accelerate", [True, False])
def test_routine_drone_resamples_uncertain_detail_during_recheck(
    routine_drone, first_resample_has_accelerate
):
    solver, state, frames, clock, accelerate = routine_drone
    soldier = solver.op_data.operators[WORKER]
    soldier.current_room, soldier.current_index = ROOM, 0
    roster = [{"agent": WORKER, "mood": 24}]
    solver._reconcile_room_observation(ROOM, roster)
    solver.infra_main()

    state.paused = False
    resumed_frame = frames[False]
    unsettled_frame = resumed_frame.copy()
    unsettled_frame[483:502, 1560:1584] = (255, 255, 255)
    frames[False] = unsettled_frame
    assert manufacture_detail_pause_state(unsettled_frame) is None

    find = solver.find.side_effect

    def find_in_frame(resource):
        if (
            resource == "manufacture_accelerate"
            and solver.sleep.call_count == 1
            and not first_resample_has_accelerate
        ):
            return None
        return find(resource)

    def read_resumed_frame(_interval):
        assert state.page == "product"
        solver.recog.img = resumed_frame
        solver.recog.gray = cv2.cvtColor(resumed_frame, cv2.COLOR_RGB2GRAY)

    solver.find.side_effect = find_in_frame
    solver.sleep.side_effect = read_resumed_frame
    solver._reconcile_room_observation(ROOM, roster)
    solver.todo_task = False
    solver.infra_main()

    assert solver.enter_room.call_count == 2
    assert solver.sleep.call_count == (1 if first_resample_has_accelerate else 2)
    assert sum(call.args[0] == accelerate for call in solver.tap.call_args_list) == 1
    solver._confirm_drone_count.assert_called_once()
    assert solver.drone_time == clock.current


@pytest.mark.parametrize("routine_drone", ["room_3_3"], indirect=True)
def test_routine_drone_ignores_wrong_room_during_pause_recheck(routine_drone):
    solver, state, frames, _, accelerate = routine_drone
    room = solver.drone_room
    original_time = solver.drone_time
    solver.detect_room = base.BaseSchedulerSolver.detect_room.__get__(solver)

    solver.infra_main()
    assert solver.detect_room() == room
    pause = solver._routine_drone_pauses[room]

    unsettled_frame = frames[True].copy()
    unsettled_frame[480:511, 1615:1755] = (255, 121, 0)
    assert manufacture_detail_pause_state(unsettled_frame) is None
    frames[True] = unsettled_frame
    wrong_room_frame = frames[False]
    assert manufacture_detail_pause_state(wrong_room_frame) is False

    def read_other_room(_interval):
        assert state.page == "product"
        solver.recog.img = wrong_room_frame
        solver.recog.gray = cv2.cvtColor(wrong_room_frame, cv2.COLOR_RGB2GRAY)
        state.paused = False
        assert solver.detect_room() == ROOM

    solver.sleep.side_effect = read_other_room
    worker = solver.op_data.operators[WORKER]
    worker.current_room, worker.current_index = room, 0
    solver._reconcile_room_observation(room, [{"agent": WORKER, "mood": 24}])
    solver.todo_task = False
    solver.infra_main()

    assert all(call.args[0] != accelerate for call in solver.tap.call_args_list)
    solver._confirm_drone_count.assert_not_called()
    assert solver.enter_room.call_count == 2
    assert solver.sleep.call_count == 2
    assert solver._routine_drone_pauses[room] is pause
    assert solver.drone_time is original_time
    assert solver.todo_task and state.page == "overview"


@pytest.fixture
def idle_drone(routine_drone, monkeypatch):
    solver, state, _, clock, _ = routine_drone
    solver.skip()
    solver.task_count = 0
    solver._refresh_workshop_inventory = Mock()
    solver._schedule_maintenance_backup_check = Mock()
    solver.handle_idle_action = Mock()
    solver._idle_sleep = Mock()
    solver.check_current_focus = Mock()
    monkeypatch.setattr(growth, "run_growth", Mock())
    monkeypatch.setattr(base, "send_message", Mock())
    monkeypatch.setattr(base.task_template, "render", Mock(return_value=""))
    return solver, state, clock


@pytest.mark.parametrize(
    "minutes_until_run_order, room_in_rotation", [(1, True), (30, True), (30, False)]
)
def test_routine_drone_before_sleep_after_skipping_todo(
    idle_drone, minutes_until_run_order, room_in_rotation
):
    solver, state, clock = idle_drone
    state.paused = False
    if not room_in_rotation:
        del solver.op_data.plan[ROOM]
    task = SchedulerTask(
        time=clock.current + timedelta(minutes=minutes_until_run_order),
        task_type=TaskTypes.RUN_ORDER,
        meta_data="room_2_1",
    )
    solver.tasks.append(task)

    solver.rest_until_next_task()

    if minutes_until_run_order == 1:
        solver.enter_room.assert_not_called()
    else:
        solver.enter_room.assert_called_once_with(ROOM)
        solver._confirm_drone_count.assert_called_once_with(
            199 - solver.drone_count_limit
        )
        assert solver.drone_time == clock.current
        assert state.page == "overview"
    solver._idle_sleep.assert_called_once_with(
        minutes_until_run_order * 60, round_end=True
    )
    assert solver.tasks == [task]


def test_zero_interval_checks_reserved_stock_only_once_per_round(idle_drone):
    solver, state, clock = idle_drone
    state.paused = False
    config.conf.drone_interval = 0
    config.conf.drone_count_limit = 100
    solver.digit_reader.get_drone.return_value = 100
    task = SchedulerTask(
        time=clock.current + timedelta(minutes=30),
        task_type=TaskTypes.RUN_ORDER,
        meta_data="room_2_1",
    )
    solver.tasks.append(task)

    solver.todo_task = False
    solver.infra_main()
    solver.enter_room.assert_called_once_with(ROOM)
    clock.current += timedelta(seconds=2)
    solver.rest_until_next_task()

    solver.enter_room.assert_called_once_with(ROOM)
    solver.digit_reader.get_drone.assert_called_once()
    solver._confirm_drone_count.assert_not_called()
    solver._idle_sleep.assert_called_once_with(1798, round_end=True)
    assert solver.tasks == [task]

    # 下一轮跳过待办时仍应补检。
    clock.current += timedelta(minutes=1)
    solver.skip()
    solver.rest_until_next_task()
    assert solver.digit_reader.get_drone.call_count == 2
    solver._confirm_drone_count.assert_not_called()
    solver._idle_sleep.assert_called_with(1738, round_end=True)


def test_zero_interval_checks_new_drone_target_before_sleep(idle_drone):
    solver, state, clock = idle_drone
    state.paused = False
    config.conf.drone_interval = 0
    solver.tasks.append(
        SchedulerTask(
            time=clock.current + timedelta(minutes=30),
            task_type=TaskTypes.RUN_ORDER,
            meta_data="room_2_1",
        )
    )
    solver.todo_task = False
    solver.infra_main()
    solver.enter_room.assert_called_once_with(ROOM)

    solver.drone_room = "room_3_3"
    solver.drone = Mock()
    clock.current += timedelta(seconds=2)
    solver.rest_until_next_task()

    solver.drone.assert_called_once_with("room_3_3", routine=True)
    solver._idle_sleep.assert_called_once_with(1798, round_end=True)


@pytest.mark.parametrize("action_seconds, expected_sleep", [(10, 170), (185, 0)])
def test_idle_action_uses_remaining_time_until_run_order(
    idle_drone, action_seconds, expected_sleep
):
    solver, _, clock = idle_drone
    solver.drone_room = None
    task = SchedulerTask(
        time=clock.current + timedelta(seconds=180),
        task_type=TaskTypes.RUN_ORDER,
        meta_data="room_2_1",
    )
    solver.tasks.append(task)

    def idle_action(_):
        clock.current += timedelta(seconds=action_seconds)

    solver.handle_idle_action.side_effect = idle_action
    solver.rest_until_next_task()

    solver._idle_sleep.assert_called_once_with(expected_sleep, round_end=True)
    assert solver.tasks == [task]


@pytest.mark.parametrize("drone_count", [99, 100])
def test_routine_drone_with_zero_interval_sleeps_when_stock_is_reserved(
    idle_drone, drone_count
):
    solver, state, clock = idle_drone
    state.paused = False
    config.conf.drone_interval = 0
    config.conf.drone_count_limit = 100
    task = SchedulerTask(
        time=clock.current + timedelta(minutes=30),
        task_type=TaskTypes.RUN_ORDER,
        meta_data="room_2_1",
    )
    solver.tasks.append(task)

    def read_stock(_):
        clock.current += timedelta(seconds=10)
        return drone_count

    solver.digit_reader.get_drone.side_effect = read_stock

    solver.rest_until_next_task()

    solver.enter_room.assert_called_once_with(ROOM)
    solver._confirm_drone_count.assert_not_called()
    solver._idle_sleep.assert_called_once_with(1790, round_end=True)
    assert solver.tasks == [task]


@pytest.mark.parametrize(
    "seconds_until_run_order, navigation_seconds, expected_sleep",
    [(180, 30, 150), (125, 130, None)],
)
def test_routine_drone_navigation_failure_keeps_original_wake_time(
    idle_drone,
    seconds_until_run_order,
    navigation_seconds,
    expected_sleep,
):
    solver, _, clock = idle_drone
    task = SchedulerTask(
        time=clock.current + timedelta(seconds=seconds_until_run_order),
        task_type=TaskTypes.RUN_ORDER,
        meta_data="room_2_1",
    )
    solver.tasks.append(task)

    def fail_navigation(scene):
        assert scene == Scene.INFRA_MAIN
        clock.current += timedelta(seconds=navigation_seconds)
        raise RecognizeError("未能返回基建全局视角")

    solver.scene_graph_navigation.side_effect = fail_navigation

    solver.rest_until_next_task()

    solver.scene_graph_navigation.assert_called_once_with(Scene.INFRA_MAIN)
    solver.enter_room.assert_not_called()
    assert solver.tasks == [task]
    if expected_sleep is None:
        solver.handle_idle_action.assert_not_called()
        solver._idle_sleep.assert_not_called()
    else:
        solver.handle_idle_action.assert_called_once_with(expected_sleep)
        solver._idle_sleep.assert_called_once_with(expected_sleep, round_end=True)


def test_routine_drone_returns_to_dispatch_when_next_task_time_changes(idle_drone):
    solver, state, clock = idle_drone
    state.paused = False
    task = SchedulerTask(
        time=clock.current + timedelta(minutes=30),
        task_type=TaskTypes.RUN_ORDER,
        meta_data="room_2_1",
    )
    solver.tasks.append(task)
    earlier_time = clock.current + timedelta(minutes=5)

    def advance_order(_):
        task.time = earlier_time

    solver._confirm_drone_count.side_effect = advance_order

    solver.rest_until_next_task()

    solver._confirm_drone_count.assert_called_once()
    assert task.time == earlier_time
    solver.handle_idle_action.assert_not_called()
    solver._idle_sleep.assert_not_called()


@pytest.mark.parametrize(
    "seconds_until_run_order, entry_seconds, expected_sleep",
    [(1800, 20, 1780), (125, 130, None)],
)
def test_routine_drone_room_entry_failure_keeps_original_wake_time(
    idle_drone, seconds_until_run_order, entry_seconds, expected_sleep
):
    solver, _, clock = idle_drone
    task = SchedulerTask(
        time=clock.current + timedelta(seconds=seconds_until_run_order),
        task_type=TaskTypes.RUN_ORDER,
        meta_data="room_2_1",
    )
    solver.tasks.append(task)

    def fail_entry(room):
        assert room == ROOM
        clock.current += timedelta(seconds=entry_seconds)
        raise RoomEntryUnconfirmed("未能确认制造站画面")

    solver.enter_room.side_effect = fail_entry

    solver.rest_until_next_task()

    solver.enter_room.assert_called_once_with(ROOM)
    solver._confirm_drone_count.assert_not_called()
    assert solver.tasks == [task]
    if expected_sleep is None:
        solver.handle_idle_action.assert_not_called()
        solver._idle_sleep.assert_not_called()
    else:
        solver.handle_idle_action.assert_called_once_with(expected_sleep)
        solver._idle_sleep.assert_called_once_with(expected_sleep, round_end=True)


@pytest.mark.parametrize(
    "step",
    [
        "room_entry",
        "confirm",
        "capture",
        "capture_timeout",
        "capture_http_timeout",
        "capture_adb_handshake",
        "touch_display",
        "touch_adb_response",
    ],
)
def test_routine_drone_honors_deadline_before_run_order(idle_drone, monkeypatch, step):
    solver, _, clock = idle_drone
    started = clock.current
    task = SchedulerTask(
        time=started + timedelta(seconds=121),
        task_type=TaskTypes.RUN_ORDER,
        meta_data="room_2_1",
    )
    solver.tasks.append(task)

    def monotonic():
        return (clock.current - started).total_seconds()

    def sleep(seconds):
        clock.current += timedelta(seconds=seconds)

    monkeypatch.setattr(base, "monotonic", monotonic)
    monkeypatch.setattr(base_mixin, "perf_counter", monotonic)
    monkeypatch.setattr(solver_utils, "time", SimpleNamespace(monotonic=monotonic))
    monkeypatch.setattr(solver_utils, "csleep", sleep)
    taps = []
    solver.device = SimpleNamespace(tap=lambda point: taps.append((monotonic(), point)))
    solver.recog.update = Mock()
    solver.tap = solver_utils.BaseSolver.tap.__get__(solver)
    solver.sleep = solver_utils.BaseSolver.sleep.__get__(solver)

    if step == "room_entry":
        solver.enter_room = type(solver).enter_room.__get__(solver)
        solver.scene = Mock(return_value=Scene.INFRA_MAIN)
        solver.detect_room.return_value = None
        solver.find.side_effect = lambda resource: (
            ((960, 540), (1000, 580)) if resource == "control_central" else None
        )
        solver.adjust_room = Mock(return_value=((100, 100), (200, 200)))
        solver.back_to_index = Mock()
        solver.back_to_infrastructure = Mock()
        monkeypatch.setattr(base_mixin.segment, "base", lambda *a, **kw: {ROOM: (0, 0)})
    elif step == "confirm":
        solver.scene = Mock(return_value=Scene.INFRA_DETAILS)

        def confirm(room, *, routine):
            assert room == ROOM and routine
            solver.sleep(0.8)
            type(solver)._confirm_drone_count(solver, 5)

        solver.drone = Mock(side_effect=confirm)
    elif step in {"touch_display", "touch_adb_response"}:
        monkeypatch.setattr(config, "MNT_COMPATIBILITY_MODE", True)
        control = DeviceControl(lambda: config.conf, Mock(), session=Mock())
        control._state = "connected"
        control.recover = Mock(side_effect=AssertionError("触控准备不应触发设备恢复"))
        device = Device.__new__(Device)
        device.device_id = "device"
        device._profile = config.conf.device.model_copy(
            update={"touch_backend": "maatouch"}
        )
        device.control = Mock()
        device.control.input_alive.return_value = True
        device.session_control = control

        def read_display(command):
            assert "DisplayFrames" in command
            sleep(io_timeout(1.25))
            io_timeout(0)

        if step == "touch_adb_response":
            connection = Mock()
            chunks = iter((b"OKAY", b"0004"))

            def read_response(buffer, size):
                chunk = next(chunks, None)
                if chunk is None:
                    sleep(connection.settimeout.call_args.args[0])
                    raise TimeoutError("ADB 主机版本应答读取超时")
                assert size == len(chunk)
                buffer[:size] = chunk
                return size

            connection.recv_into.side_effect = read_response
            monkeypatch.setattr(
                adb_socket.socket, "create_connection", Mock(return_value=connection)
            )
            device.client = Client.__new__(Client)
            device.client.device_id = "device"
        else:
            device.client = SimpleNamespace(run=Mock(side_effect=read_display))
        control._device = device
        solver.drone = Mock(side_effect=lambda *a, **kw: device.tap((1440, 864)))
    else:
        control = DeviceControl(lambda: config.conf, Mock(), session=Mock())
        control._screenshot = ScreenshotSession(config.conf.device, "windows")
        control._state = "connected"
        control.recover = Mock(side_effect=RuntimeError("设备未发生故障"))

        def capture():
            if step == "capture_adb_handshake":
                screenshot_tests.time_out_shared_adb_handshake(1.25, monotonic, sleep)
            sleep(io_timeout(1.25))
            if step == "capture_timeout":
                raise TimeoutError("截图后端达到读图时限")
            if step == "capture_http_timeout":
                raise DroidCastError("http_timeout", "截图后端达到读图时限")
            io_timeout(0)
            return solver.recog.img

        control._device = SimpleNamespace(
            device_id="device", capture_frame=Mock(side_effect=capture)
        )
        solver.drone = Mock(side_effect=lambda *a, **kw: control.capture().unwrap())

    solver.rest_until_next_task()

    if step.startswith("capture"):
        control._device.capture_frame.assert_called_once()
        control.recover.assert_not_called()
        assert control._session_error is None
        assert control._last_error is None
        assert control._state == "connected"
    elif step in {"touch_display", "touch_adb_response"}:
        if step == "touch_adb_response":
            assert connection.recv_into.call_count == 3
            connection.sendall.assert_called_once_with(b"000Chost:version")
            connection.close.assert_called_once()
        else:
            device.client.run.assert_called_once()
        device.control.tap.assert_not_called()
        control.recover.assert_not_called()
        assert control._state == "connected"
        assert control._session_error is None
        assert control.execute(lambda target: None).ok
    else:
        assert taps
        assert all(elapsed < 1 for elapsed, _ in taps)
        assert (1440, 864) not in [point for _, point in taps]
    solver._idle_sleep.assert_called_once_with(120, round_end=True)
    assert solver.tasks == [task]


@pytest.mark.parametrize(
    "time_out",
    [
        screenshot_tests.time_out_shared_adb_handshake,
        screenshot_tests.time_out_adb_devices,
        screenshot_tests.time_out_mumu_port_query,
    ],
)
def test_degraded_adb_timeout_at_idle_deadline_keeps_wake_time(
    idle_drone, monkeypatch, time_out
):
    solver, _, clock = idle_drone
    start = clock.current
    task = SchedulerTask(
        time=start + timedelta(seconds=121),
        task_type=TaskTypes.RUN_ORDER,
        meta_data="room_2_1",
    )
    solver.tasks.append(task)

    def monotonic():
        return (clock.current - start).total_seconds()

    def sleep(seconds):
        clock.current += timedelta(seconds=seconds)

    monkeypatch.setattr(base, "monotonic", monotonic)
    monkeypatch.setattr(solver_utils, "time", SimpleNamespace(monotonic=monotonic))
    device = screenshot_tests.ScreenshotBackendTests()
    device.setUp()
    device.conf.device.screenshot_backend = "droidcast"
    assert device.control.capture().ok
    assert device.control._screenshot.degraded
    device.session.clock.monotonic = monotonic
    device.session.clock.sleep = sleep
    recover = Mock(wraps=device.control.recover)
    monkeypatch.setattr(device.control, "recover", recover)
    mumu = time_out is screenshot_tests.time_out_mumu_port_query
    original_probe = device.simulator.inspect if mumu else device.adb.devices
    attempts = []

    def read_ready(target, timeout):
        if not attempts:
            attempts.append(monotonic())
            time_out(timeout, monotonic, sleep)
        return original_probe(target, timeout)

    if mumu:
        device.simulator.inspect = read_ready
    else:
        device.adb.devices = read_ready
    solver.drone = Mock(side_effect=lambda *a, **kw: device.control.capture().unwrap())

    solver.rest_until_next_task()

    assert attempts == [0]
    assert monotonic() == 1
    assert device.control._state == "connected"
    assert device.session.last.state == "ready"
    assert device.control.capture().ok
    recover.assert_not_called()
    solver._idle_sleep.assert_called_once_with(120, round_end=True)
    assert solver.tasks == [task]


@pytest.mark.parametrize("future_return", [False, True])
def test_routine_drone_skips_confirmed_empty_room_before_entering(
    routine_drone, future_return
):
    solver, state, _, clock, accelerate = routine_drone
    previous_drone_time = solver.drone_time
    if future_return:
        returning = SchedulerTask(
            time=clock.current + timedelta(hours=5),
            task_type=TaskTypes.SHIFT_ON,
            task_plan={ROOM: [WORKER]},
        )
        solver.tasks.append(returning)
        original_return_time = returning.time
    for _ in range(3):
        solver._reconcile_room_observation(ROOM, [{"agent": "", "mood": -1}])
        solver.todo_task = False
        solver.infra_main()
        clock.current += timedelta(minutes=30)

    solver.enter_room.assert_not_called()
    solver.tap.assert_not_called()
    solver.reload.assert_called_once()
    assert solver.drone_time is previous_drone_time
    assert len(solver.tasks) == int(future_return)
    if future_return:
        assert solver.tasks[0] is returning
        assert returning.time is original_return_time
        assert returning.plan == {ROOM: [WORKER]}
    solver._reconcile_room_observation(
        ROOM, [{"agent": WORKER, "mood": -1, "observed": False}]
    )
    solver._reconcile_room_observation("room_1_1", [{"agent": WORKER, "mood": 24}])
    solver.todo_task = False
    solver.infra_main()
    solver.enter_room.assert_not_called()

    state.paused = False
    worker = solver.op_data.operators[WORKER]
    worker.current_room, worker.current_index = ROOM, 0
    solver._reconcile_room_observation(ROOM, [{"agent": WORKER, "mood": 24}])
    solver.todo_task = False
    solver.infra_main()

    solver.enter_room.assert_called_once_with(ROOM)
    assert sum(call.args[0] == accelerate for call in solver.tap.call_args_list) == 1
    assert solver.drone_time == clock.current


@pytest.mark.parametrize("has_pending_switch", [False, True])
def test_unknown_product_of_empty_room_does_not_generate_a_switch(
    routine_drone, monkeypatch, has_pending_switch
):
    solver, _, _, _, _ = routine_drone
    monkeypatch.setattr(config, "conf", config.Conf(product_switching={"enable": True}))
    solver.op_data.products[ROOM] = "exp3"
    solver.op_data.update_facility_state(ROOM, "manufacture")
    solver._reconcile_room_observation(ROOM, [{"agent": "", "mood": -1}])
    switch = SchedulerTask(
        task_type=TaskTypes.SWITCH_PRODUCT, meta_data=product_task_meta(ROOM, "exp3")
    )
    original_time = switch.time
    if has_pending_switch:
        solver.tasks.append(switch)
    for _ in range(3):
        solver.queue_product_switches()
    assert len(solver.tasks) == int(has_pending_switch)
    if has_pending_switch:
        assert solver.tasks[0] is switch and switch.time is original_time

    worker = solver.op_data.operators[WORKER]
    worker.current_room, worker.current_index = ROOM, 0
    solver._reconcile_room_observation(ROOM, [{"agent": WORKER, "mood": 24}])
    solver.op_data.update_facility_state(ROOM, "manufacture", "gold")
    solver.queue_product_switches()
    (selected,) = solver.tasks
    assert selected.meta_data == switch.meta_data
    if has_pending_switch:
        assert selected is switch and selected.time is original_time


@pytest.mark.parametrize("startup", [True, False])
def test_existing_staffing_repair_unblocks_product_switch_in_empty_room(
    routine_drone, monkeypatch, startup
):
    solver, _, _, clock, _ = routine_drone
    monkeypatch.setattr(config, "conf", config.Conf(product_switching={"enable": True}))
    solver.op_data.update_facility_state(ROOM, "manufacture", "gold")
    solver.op_data.products[ROOM] = "exp3"
    solver._initial_staffing_pending = startup
    solver.refresh_connecting = False
    solver._complete_group_shift = Mock(return_value=True)
    solver.plan_metadata = Mock()
    vacancy = [{"agent": "", "mood": -1}]
    solver._read_agent_mood = Mock(
        side_effect=lambda: solver._reconcile_room_observation(ROOM, vacancy)
    )
    if startup:
        solver._reconcile_room_observation(ROOM, vacancy)
        assert solver._reconcile_initial_staffing()
    else:
        assert solver.agent_get_mood() == "self_correction"
    (correction,) = solver.tasks
    assert correction.type == TaskTypes.SELF_CORRECTION
    assert correction.plan[ROOM] == [WORKER]
    assert correction.initial_staffing is startup
    solver.agent_get_mood(force=True, read_rooms=False)
    assert len(solver.tasks) == 1 and solver.tasks[0] is correction

    switch = SchedulerTask(
        time=clock.current - timedelta(minutes=1),
        task_type=TaskTypes.SWITCH_PRODUCT,
        meta_data=product_task_meta(ROOM, "exp3"),
    )
    solver.tasks.insert(0, switch)
    solver.task = switch
    original_time = switch.time
    sequence = []

    def arrange(plan, *args, **kwargs):
        sequence.append("staffing")
        assert plan[ROOM] == [WORKER]
        worker = solver.op_data.operators[WORKER]
        worker.current_room, worker.current_index = ROOM, 0
        solver._reconcile_room_observation(ROOM, [{"agent": WORKER, "mood": 24}])
        return True

    def switch_products(tasks, *, before_arrangement=False):
        if before_arrangement:
            raise base.ProductSwitchFailed("制造暂停，无法加速当前队列", [ROOM])
        sequence.append("product")
        assert solver.op_data.get_current_room(ROOM) == [WORKER]
        assert len(tasks) == 1 and tasks[0] is switch
        solver.op_data.update_facility_state(ROOM, "manufacture", "exp3")
        solver.tasks.remove(switch)

    solver.agent_arrange = Mock(side_effect=arrange)
    solver.switch_base_products = Mock(side_effect=switch_products)
    solver.infra_main()

    assert sequence == ["staffing"]
    assert len(solver.tasks) == 1 and solver.tasks[0] is switch
    assert switch.time is original_time
    assert solver.op_data.facility_states[ROOM]["product"] == "gold"

    solver.task = switch
    solver.infra_main()

    assert sequence == ["staffing", "product"]
    assert solver.tasks == []
    assert switch.time is original_time


def test_confirmed_product_page_can_release_routine_drone_without_staffing_change(
    routine_drone,
):
    solver, state, frames, clock, accelerate = routine_drone
    previous_drone_time = solver.drone_time
    solver.infra_main()

    # 只有同一制造站原有的产物页读取才能带来这项新证据。
    solver._product_switching_enabled = Mock(return_value=True)
    state.page = "room"
    assert solver._read_room_facility_product(ROOM, "manufacture", None, None, None)
    assert solver.op_data.facility_states[ROOM]["product"] == "gold"
    solver.scene_graph_navigation(Scene.INFRA_MAIN)
    solver.todo_task = False
    solver.infra_main()
    assert solver.enter_room.call_count == 1
    assert solver.drone_time is previous_drone_time

    unclear = frames[True].copy()
    unclear[480:511, 1615:1755] = (255, 121, 0)
    frames[True] = unclear
    state.page = "room"
    assert solver._read_room_facility_product(ROOM, "manufacture", None, None, None)
    solver.scene_graph_navigation(Scene.INFRA_MAIN)
    solver.todo_task = False
    solver.infra_main()
    assert solver.enter_room.call_count == 1
    assert solver.drone_time is previous_drone_time

    state.paused = False
    state.page = "room"
    assert solver._read_room_facility_product(ROOM, "manufacture", None, None, None)
    assert solver.op_data.get_current_room(ROOM, bypass=True) == [""]
    assert solver.drone_time is previous_drone_time
    solver.scene_graph_navigation(Scene.INFRA_MAIN)
    solver.todo_task = False
    solver.infra_main()

    assert solver.enter_room.call_count == 2
    assert sum(call.args[0] == accelerate for call in solver.tap.call_args_list) == 1
    solver._confirm_drone_count.assert_called_once()
    assert solver.drone_time == clock.current


def test_routine_drone_keeps_bounded_panel_failure_without_pause_text(routine_drone):
    solver, _, frames, _, accelerate = routine_drone
    previous_drone_time = solver.drone_time
    frames[True][480:511, 1615:1755] = (255, 121, 0)

    with pytest.raises(RecognizeError, match="all_in"):
        solver.infra_main()

    assert sum(call.args[0] == accelerate for call in solver.tap.call_args_list) == 3
    assert solver.drone_time is previous_drone_time
    assert not solver.todo_task
    assert not solver._routine_drone_pauses


@pytest.mark.parametrize(
    ("image", "status"),
    [
        ("b303_product_opening_20261123.jpg", True),
        ("b303_product_settled_20261123.jpg", True),
        ("adjusted_total.jpg", False),
        ("b303_room_20261123.jpg", None),
    ],
)
def test_manufacture_pause_status_from_capture(image, status):
    frame = bytes2img((MANUFACTURE_FIXTURES / image).read_bytes())
    assert manufacture_detail_pause_state(frame) is status


@pytest.mark.parametrize("step", ["survey", "accelerate", "switch", "direct"])
def test_product_switch_preserves_paused_queue_before_acceleration(routine_drone, step):
    solver, _, frames, _, _ = routine_drone
    solver.recog.img = frames[True]
    solver._open_manufacture_product_detail = Mock()
    solver._manufacture_is_idle = Mock(return_value=True)
    solver._start_product_switch_log = Mock()
    solver._tap_drone_accelerate = Mock()
    solver._select_manufacture_product = Mock(
        side_effect=AssertionError("制造暂停时切换了尚未完成的队列")
    )
    observation = {"room": ROOM, "current_product": "gold", "target_product": "exp3"}

    with pytest.raises(RecognizeError, match="制造暂停，无法加速当前制造队列"):
        if step == "survey":
            solver._survey_manufacture_switch(ROOM, "exp3")
        elif step == "accelerate":
            solver._execute_manufacture_acceleration(observation)
        else:
            solver._change_manufacture_product(observation, direct=step == "direct")

    solver._manufacture_is_idle.assert_not_called()
    solver._tap_drone_accelerate.assert_not_called()
    solver._select_manufacture_product.assert_not_called()
