"""用脱敏的进驻总览实图核对名单、计时及选人前后的房间身份。"""

from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import cv2
import numpy as np
import pytest

from arknights_mower.solvers.staffing_overview import (
    StaffingOverview,
    enter_staffing_room,
)
from arknights_mower.tests.dorm_arrangement_observation_tests import (
    incident as incident,
)
from arknights_mower.utils import config, segment
from arknights_mower.utils import staffing_overview as screen
from arknights_mower.utils.plan import Room
from arknights_mower.utils.recognize import Recognizer, Scene
from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes

SAMPLED = datetime(2026, 12, 14, 10)
FIXTURES = Path(__file__).parent / "fixtures" / "overview"


def frame(name):
    return cv2.cvtColor(cv2.imread(str(FIXTURES / f"{name}.webp")), cv2.COLOR_BGR2RGB)


def show(solver, image):
    solver.recog._install_frame(
        (None, image, cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)), SAMPLED
    )


@pytest.mark.parametrize(
    ("name", "title", "agents", "product"),
    [
        ("records", "制造站1", ["砾", "杰西卡", "白面鸮"], None),
        ("gold", "制造站2", ["香草", "调香师"], "gold"),
        ("trade", "贸易站2", ["慕斯", "夜刀"], "lmd"),
        ("orundum", "贸易站1", [], "orundum"),
        ("dorm", "宿舍2", ["伊桑", "松果", "罗比菈塔", "泡普卡", "远山"], None),
    ],
)
def test_selected_facility(name, title, agents, product):
    image = frame(name)
    tab = screen.overview_tab(image)
    assert tab == ("rest" if name == "dorm" else "work")
    y = screen.cards(image, tab)[title]
    result = screen.read_overview(image, SAMPLED, title, y, 5)
    assert result.product == product
    assert [slot.name for slot in result.slots] == agents + [""] * (5 - len(agents))
    assert [slot.mood for slot in result.slots if slot.name] == [
        24 if tab == "rest" else 0
    ] * len(agents)
    assert all(slot.seconds is None for slot in result.slots)


@pytest.mark.parametrize(
    "bad", ["title", "duplicate", "missing", "clock", "short", "cover"]
)
def test_unverified_reading_is_discarded(bad):
    image = frame("gold")
    if bad == "title":
        image[454:509, 40:247] = 0
    if bad == "duplicate":
        image[799:841, 40:239] = image[751:793, 40:239]
    if bad == "missing":
        image[799:841, 40:239] = 200
    if bad == "clock":
        image[799:841, 430:565] = 200
    if bad == "cover":
        image[150:300, 636:645] = 180
    assert (
        screen.read_overview(image, SAMPLED, "制造站2", 132, 1 if bad == "short" else 2)
        is None
    )


def test_work_room_numbers_stop_at_first_unknown_strip():
    image = np.zeros((1080, 1920, 3), np.uint8)
    rooms = segment.base(image, ((1453, 141), (1713, 301)))
    for room, color in zip(
        sorted(r for r in rooms if r.startswith("room_")),
        [
            (51, 204, 255),
            (255, 204, 0),
            (204, 255, 102),
            (51, 204, 255),
            (120, 120, 120),
            (255, 204, 0),
        ],
    ):
        x, y = rooms[room][0]
        image[y : y + 120, x : x + 30] = color
    assert screen.work_titles(image, rooms) == {
        "room_1_1": "贸易站1",
        "room_1_2": "制造站1",
        "room_1_3": "发电站1",
        "room_2_1": "贸易站2",
    }


@pytest.fixture
def staff(incident):
    s, _, _ = incident
    s.recog = Recognizer(None)
    s.recog.update = Mock()
    s._overview = StaffingOverview(s)
    s.find = Mock(return_value=None)
    s.task = SchedulerTask(task_type=TaskTypes.SELF_CORRECTION, task_plan={})
    s.tasks = [s.task]
    return s


def test_leave_overview_before_training(staff):
    s = staff
    show(s, frame("training"))
    assert s.recog.get_scene() == Scene.INFRA_ARRANGE
    s._overview.room = "central"
    enter_staffing_room(s, "train")
    s.back.assert_called_once()
    s.enter_room.assert_called_once_with("train")
    assert s._overview.room is None


def test_product_fallback_before_writing_roster(staff):
    s = staff
    show(s, frame("records"))
    s._overview.room = "room_1_2"
    s._overview.titles["room_1_2"] = "制造站1"
    assert s._overview.enter("room_1_2")
    assert s._overview.read(3, True) is None
    s.enter_room.assert_called_once_with("room_1_2")
    assert s._overview.room is None
    assert not s.op_data.facility_states


def test_dorm_reading_uses_capture_time_for_recovery(staff, monkeypatch):
    s = staff
    room = "dormitory_2"
    show(s, frame("dorm"))
    s._overview.room = room
    assert s._overview.enter(room)
    text = screen._text

    def timer(crop, *args):
        if crop.shape[:2] == (42, 135):
            return "01:02:03"
        if crop.shape[:2] == (42, 123) and crop.min() == 0:
            return "21/24"
        return text(crop, *args)

    monkeypatch.setattr(screen, "_text", timer)
    s.recog.img[847:889, 239:565] = 0
    rows = s.get_agent_from_room(room, [2], force_mood=True, read_dorm_evidence=True)
    assert rows[2]["agent"] == "罗比菈塔"
    assert rows[2]["measured_mood"] == 21
    assert rows[2]["mood_sampled"]
    assert rows[2]["recovery_seconds"] == 3723
    assert rows[2]["time"] == SAMPLED + timedelta(seconds=3723)
    s.scroll_room_operators.assert_not_called()
    s.read_operator_time.assert_not_called()


def test_arrange_via_avatar_and_read_back_empty_station(staff):
    s = staff
    room = "room_3_2"
    config.conf.product_switching.enable = True
    s.op_data.plan[room].append(Room("芬", "", []))
    s.task.plan = {room: ["", ""]}
    s.task.backup_retention_empty_slots = {(room, 0): "香草", (room, 1): "调香师"}
    s._overview.titles[room] = "制造站2"
    s._overview.room = room
    before = frame("gold")
    after = before.copy()
    after[751:988, :565] = frame("orundum")[751:988, :565]
    show(s, before)
    del s.get_agent_from_room
    s._overview.enter(room)
    s.get_agent_from_room(room, force_mood=True)
    assert s.op_data.facility_product(room) == "gold"
    assert s.op_data.get_current_room(room, True) == ["香草", "调香师"]
    actions = []

    def tap(point, **kwargs):
        actions.append(point)
        image = np.zeros_like(before)
        image[134:202, 40:280] = frame("selection")
        show(s, image)

    def find(key, **kwargs):
        return (
            True
            if key == "confirm_blue" and not screen.overview_tab(s.recog.img)
            else None
        )

    def confirm(*args):
        show(s, after)

    s.tap = tap
    s.find = find
    s.scene.return_value = Scene.INFRA_ARRANGE_ORDER
    s.require_agent_selection_page = Mock()
    s.tap_confirm.side_effect = confirm
    s.agent_arrange_room({}, room, s.task.plan)
    assert actions == [(1020, 227)]
    s.enter_room.assert_not_called()
    s.turn_on_room_detail.assert_not_called()
    s.tap_confirm.assert_called_once()
    assert s.choose_agent.call_args.args[0] == ["", ""]
    assert s.op_data.get_current_room(room, True) == ["", ""]
    assert not s.task.plan


def test_moving_card_cannot_open_queue(staff):
    s = staff
    room = "room_2_2"
    s._overview.room = "central"
    s._overview.titles[room] = "制造站2"
    show(s, frame("work"))
    s.tap = Mock()
    s.swipe_noinertia = Mock(side_effect=lambda *a, **kw: show(s, frame("trade")))
    s.recog.update.side_effect = lambda: show(s, frame("gold"))
    assert not s._overview.enter(room)
    s.swipe_noinertia.assert_called_once()
    s.tap.assert_not_called()
    assert s._overview.room is None


def test_integer_mood_cannot_distinguish_close_recovery_rates():
    from arknights_mower.utils.dorm_recovery import observed_recovery_recipient

    rows = [
        {"agent": "杰克", "measured_mood": 24},
        {"agent": "隐现", "measured_mood": 24},
        {"agent": "星源", "measured_mood": 12, "recovery_seconds": 17280},
        {"agent": "结城理", "measured_mood": 12, "recovery_seconds": 18783},
        {"agent": ""},
    ]
    stages = {"杰克": (1, 1), "隐现": (1, 1)}
    assert observed_recovery_recipient(rows, stages) == "星源"
    assert (
        observed_recovery_recipient([dict(row, mood_error=1) for row in rows], stages)
        is None
    )


def test_selection_title_must_match_room_number(staff):
    from arknights_mower.utils.recognize import RecognizeError

    s = staff
    room = "room_1_2"
    s._overview.room = room
    s._overview.titles[room] = "制造站1"
    show(s, frame("records"))
    assert s._overview.enter(room)
    other = np.zeros_like(s.recog.img)
    other[134:202, 40:280] = frame("selection")
    s.tap = Mock(side_effect=lambda *a, **kw: show(s, other))
    s.scene.return_value = Scene.INFRA_ARRANGE_ORDER
    s.find.side_effect = lambda key, **kw: key == "confirm_blue"
    with pytest.raises(RecognizeError, match="选人页房间"):
        s._open_room_selection(room)
    s.tap.assert_called_once()
    s.choose_agent.assert_not_called()
    s.tap_confirm.assert_not_called()


def test_batch_reuses_overview_then_exits_to_map(staff):
    from arknights_mower.solvers.staffing_overview import staffing_batch

    s = staff
    s._overview = None
    anchor = ((1453, 141), (1713, 301))
    image = np.zeros((1080, 1920, 3), np.uint8)
    rooms = segment.base(image, anchor)
    for room, color in (("room_1_1", (51, 204, 255)), ("room_1_2", (255, 204, 0))):
        x, y = rooms[room][0]
        image[y : y + 120, x : x + 30] = color
    show(s, image)
    button = ((30, 127), (353, 237))
    s.find.side_effect = lambda key: {
        "control_central": anchor,
        "infra_overview": button,
    }.get(key)

    def tap(point, **kwargs):
        state = {button: "work", (720, 815): "records", (1700, 55): "dorm"}[point]
        show(s, frame(state))

    s.tap = Mock(side_effect=tap)

    @staffing_batch
    def visit(solver):
        enter_staffing_room(solver, "room_1_2")
        assert solver._overview.read(3, False).slots[0].name == "砾"
        enter_staffing_room(solver, "dormitory_2")
        assert solver._overview.read(5, False).slots[0].name == "伊桑"

    visit(s)
    s.enter_room.assert_not_called()
    assert s.tap.call_count == 3
    s.back.assert_called_once()
    assert s._overview is None
