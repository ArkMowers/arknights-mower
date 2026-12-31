"""普通换班只把最终名单的核验帧交给紧邻的首次确认。"""

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import cv2
import pytest

from arknights_mower.solvers.base_scheduler import (
    operator_selection,
    staffing_confirmation,
)
from arknights_mower.tests.trade_restore_selection_tests import (
    ORIGINAL,
    ROOM,
    load_frame,
)
from arknights_mower.tests.trade_restore_selection_tests import (
    selection_modules as selection_modules,
)
from arknights_mower.utils import config, recognize
from arknights_mower.utils.scene import Scene
from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes


@pytest.fixture
def selection(monkeypatch, selection_modules):
    _, schedule = selection_modules

    class Clock(datetime):
        elapsed = timedelta()

        @classmethod
        def now(cls, tz=None):
            return cls(2026, 10, 29, 15) + cls.elapsed

    monkeypatch.setattr(schedule, "datetime", Clock)
    monkeypatch.setattr(recognize, "datetime", Clock)
    monkeypatch.setattr(config, "conf", config.Conf(performance_mode="xhigh"))
    solver = object.__new__(schedule.BaseSchedulerSolver)
    solver.task = SchedulerTask(
        time=Clock.now(),
        task_plan={ROOM: ORIGINAL.copy()},
        task_type=TaskTypes.SHIFT_ON,
    )
    solver.op_data = SimpleNamespace(
        operators={},
        profession_filter=set(),
        get_current_room=lambda *_: ORIGINAL.copy(),
    )
    solver.last_room = ROOM
    solver._prepare_named_station_filter = Mock(return_value=None)
    solver._check_group_shift_targets = Mock(return_value=False)
    solver._validate_coordination_commit = Mock()
    solver.detect_arrange_order = Mock(return_value=("技能", False))
    img = load_frame("original")
    gray = cv2.cvtColor(img, cv2.COLOR_RGB2GRAY)
    solver.device = Mock()
    solver.device.check_current_focus.return_value = False
    solver.device.screencap.side_effect = lambda: (None, img.copy(), gray.copy())
    solver.recog = recognize.Recognizer(solver.device)
    solver.tap = Mock(side_effect=lambda *args, **kwargs: solver.recog.update())
    solver.sleep = Mock(side_effect=lambda *_: solver.recog.update())

    def find(name, *args, **kwargs):
        if solver.tap.called:
            # 提交后必须取新帧才能读到已返回的房间。
            _ = solver.recog.img
            return True if name == "room_detail" else None
        return solver.recog.find(name, *args, **kwargs)

    solver.find = find
    return solver


def choose(solver, **options):
    return solver.choose_agent(
        ORIGINAL.copy(), ROOM, fresh_room_entry=True, dorm_mood_candidates=[], **options
    )


@pytest.mark.parametrize(
    "case",
    [
        "current",
        "stale",
        "changed",
        "low_fps",
        "run_order",
        "no_slot",
        "focus",
        "incomplete",
    ],
)
def test_departing_worker_requires_current_numbered_entry_page(
    selection, selection_modules, monkeypatch, case
):
    solver = selection
    _, schedule = selection_modules
    # 房间缓存的排列和屏幕不同，撤下蕾缪安必须用姓名对应的第二列上方卡片。
    solver.op_data.get_current_room = lambda *_: list(reversed(ORIGINAL))
    target = ORIGINAL[:2] + ["但书"]
    solver.task.plan[ROOM] = target.copy()
    if case == "incomplete":
        img = load_frame("cancel_missed")
        capture = solver.device.screencap.side_effect
        solver.device.screencap.side_effect = [
            (None, img, cv2.cvtColor(img, cv2.COLOR_RGB2GRAY)),
            capture(),
        ]
    assert solver.scene() == Scene.INFRA_ARRANGE_ORDER
    if case == "stale":
        schedule.datetime.elapsed = timedelta(
            milliseconds=solver.performance_profile.screenshot_interval
        )
    elif case == "changed":
        solver._prepare_named_station_filter.side_effect = solver.recog.update
    elif case == "low_fps":
        monkeypatch.setattr(config, "conf", config.Conf(performance_mode="low"))
    elif case == "run_order":
        solver.task.type = TaskTypes.RUN_ORDER
    elif case == "no_slot":
        monkeypatch.setattr(operator_selection, "selection_slot", lambda *_: None)
    elif case == "focus":
        solver.device.check_current_focus.side_effect = [True, False, False]

    class FirstTap(Exception):
        pass

    solver.tap.side_effect = FirstTap
    with pytest.raises(FirstTap):
        solver.choose_agent(
            target, ROOM, fresh_room_entry=True, dorm_mood_candidates=[]
        )
    assert solver.tap.call_args.args[0] == ((847, 488), (1036, 520))
    if case == "current":
        assert solver.device.screencap.call_count == 1
        assert solver.recog._matcher is None
    else:
        assert solver.device.screencap.call_count >= 2


def test_first_confirmation_reuses_only_the_final_verified_roster(selection):
    solver = selection
    entry = solver.recog.img
    # 第一帧只有两张蓝框，保留原有的下一帧复核。
    changing = load_frame("cancel_missed")
    final = solver.device.screencap.side_effect
    solver.device.screencap.side_effect = [
        (None, changing, cv2.cvtColor(changing, cv2.COLOR_RGB2GRAY)),
        final(),
        final(),
    ]
    frame = choose(solver)
    assert frame.image is solver.recog.img
    assert frame.image is not entry and frame.image is not changing
    assert solver.device.screencap.call_count == 3
    solver.tap.assert_not_called()
    before = solver.device.screencap.call_count
    solver.device.check_current_focus.reset_mock()
    solver.tap_confirm(ROOM, {}, selection_frame=frame)
    solver._validate_coordination_commit.assert_called_once()
    solver.tap.assert_called_once_with(((1724, 990), (1813, 1041)), interval=0.2)
    assert frame.image is None
    assert solver.device.screencap.call_count == before + 1
    # 未存档时只检查一次复用帧前台，另一次来自提交后实读。
    assert solver.device.check_current_focus.call_count == 2


def test_stop_still_prevents_input_on_a_verified_frame(selection, monkeypatch):
    frame = choose(selection)
    monkeypatch.setattr(config, "stop_mower", Mock(is_set=lambda: True))
    with pytest.raises(recognize.MowerExit):
        selection.tap_confirm(ROOM, {}, selection_frame=frame)
    selection.tap.assert_not_called()
    selection._validate_coordination_commit.assert_not_called()


@pytest.mark.parametrize(
    "save_ms, change, refresh",
    [
        (100, None, False),
        (150, None, True),
        (200, None, True),
        (100, "control", True),
        (100, "image", True),
        (100, "focus", True),
        (100, "slow_focus", True),
    ],
)
def test_first_confirmation_rechecks_frame_after_saving(
    selection, selection_modules, monkeypatch, save_ms, change, refresh
):
    _, schedule = selection_modules
    solver = selection
    solver.op_data.mood_calculation_enabled = True
    config.conf.screenshot_interval = 500
    frame = choose(solver)
    schedule.datetime.elapsed = timedelta(milliseconds=350)
    before = solver.device.screencap.call_count
    new_button = ((1609, 990), (1698, 1041))
    find = solver.find

    def locate(name, *args, **kwargs):
        if name == "confirm_blue" and not solver.tap.called:
            assert solver.device.screencap.call_count == before + 1
            return new_button
        return find(name, *args, **kwargs)

    def slow_focus():
        schedule.datetime.elapsed += timedelta(milliseconds=50)
        return False

    def save():
        assert solver.task.mood_physical_started and solver.task.execution_retained
        solver.tap.assert_not_called()
        schedule.datetime.elapsed += timedelta(milliseconds=save_ms)
        if change == "control":
            solver.device.control = object()
        elif change == "image":
            solver.recog._img = solver.recog.img.copy()
        elif change == "focus":
            solver.device.check_current_focus.side_effect = [True, False, False]
        elif change == "slow_focus":
            solver.device.check_current_focus.side_effect = slow_focus
        return True

    solver.find = locate
    persist = Mock(side_effect=save)
    monkeypatch.setattr(staffing_confirmation, "save_current_state", persist)
    solver.tap_confirm(ROOM, {}, selection_frame=frame)
    persist.assert_called_once()
    assert solver.device.screencap.call_count == before + 1 + int(refresh)
    expected = new_button if refresh else ((1724, 990), (1813, 1041))
    solver.tap.assert_called_once_with(expected, interval=0.2)


@pytest.mark.parametrize(
    "change",
    [
        "expired",
        "focus",
        "replaced",
        "control",
        "moving",
        "popup",
        "consumed",
        "low_fps",
    ],
)
def test_changed_frame_or_page_requires_new_capture_before_confirmation(
    selection, change
):
    solver = selection
    frame = choose(solver)
    if change == "expired":
        frame.capture_started_at -= timedelta(
            milliseconds=config.conf.screenshot_interval
        )
        solver.recog.capture_started_at = frame.capture_started_at
    elif change == "focus":
        solver.device.check_current_focus.side_effect = [True, False, False]
    elif change == "replaced":
        solver.recog._img = frame.image.copy()
    elif change == "control":
        solver.device.control = object()
    elif change == "moving":
        frame.image[985:1050, 1700:1840] = 0
    elif change == "popup":
        find = solver.find
        solver.find = lambda key, **kw: (
            True if key == "double_confirm/main" else find(key, **kw)
        )
    elif change == "consumed":
        assert solver._verified_selection_button(ROOM, frame)
    else:
        config.conf.performance_mode = "low"
    before = solver.device.screencap.call_count
    solver.tap_confirm(ROOM, {}, selection_frame=frame)
    solver.tap.assert_called_once()
    assert frame.image is None
    assert solver.device.screencap.call_count == before + 2


@pytest.mark.parametrize("case", ["run_order", "retry", "low_fps", "different_plan"])
def test_only_matching_ordinary_first_attempt_offers_a_frame(selection, case):
    solver = selection
    if case == "run_order":
        solver.task.type = TaskTypes.RUN_ORDER
    elif case == "low_fps":
        config.conf.performance_mode = "medium"
    elif case == "different_plan":
        solver.task.plan[ROOM].reverse()
    assert choose(solver, choose_error=int(case == "retry")) is None
    solver.tap.assert_not_called()
