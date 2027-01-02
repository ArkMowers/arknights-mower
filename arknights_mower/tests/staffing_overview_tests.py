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
from arknights_mower.utils.recognize import RecognizeError, Recognizer, Scene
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
        ("records", "制造站1", ["砾", "杰西卡", "白面鸮"], "exp3"),
        ("gold", "制造站2", ["香草", "调香师"], "gold"),
        ("trade", "贸易站2", ["慕斯", "夜刀"], "lmd"),
        ("orundum", "贸易站1", [], "orundum"),
        ("dorm", "宿舍2", ["伊桑", "松果", "罗比菈塔", "泡普卡", "远山"], None),
    ],
)
def test_selected_facility(name, title, agents, product, monkeypatch):
    from arknights_mower.utils import rapidocr

    monkeypatch.setattr(
        rapidocr, "engine", Mock(side_effect=AssertionError("总览调用了 OCR"))
    )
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
    config.conf.test_mood_calculation = True
    s.recog = Recognizer(None)
    s.recog.update = Mock()
    s.sleep = Mock(side_effect=lambda _: s.recog.update())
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


@pytest.mark.parametrize("kind", [TaskTypes.RUN_ORDER, TaskTypes.SWAP_SUPPORT])
@pytest.mark.parametrize("failed", ["locate", "read"])
def test_overview_failure_yields_before_full_room_entry(
    staff, monkeypatch, kind, failed
):
    from arknights_mower.utils import operation_timing

    s = staff
    config.conf.enable_mastery = True
    room = "contact"
    monkeypatch.setattr(operation_timing, "_work_durations", {})
    s.op_data.plan[room] = [Room("陈", "", [])]
    s.task.plan = {room: ["陈"]}
    s.task.time = datetime.now()
    priority = SchedulerTask(
        task_type=kind, time=s.task.time + timedelta(seconds=65), meta_data="room_1_1"
    )
    s.tasks.append(priority)
    session = s._overview
    s.op_data.overview_rooms.add(room)
    show(s, frame("training"))
    assert s._arrangement_room_budget(room, s.task.plan) == timedelta(seconds=40)
    assert not s._defer_arrangement_for_priority_task(room, s.task.plan)

    if failed == "locate":
        session.enter = Mock(return_value=False)
        assert s._arrange_room({}, room, s.task.plan) is False
    else:
        from arknights_mower.solvers.staffing_overview import OverviewFallbackDeferred

        session.room = room
        session.locate = Mock(return_value=None)
        session.pending_plan = s.task.plan
        with pytest.raises(OverviewFallbackDeferred):
            session.read(1, False)
    assert s._arrangement_room_budget(room, s.task.plan) == timedelta(seconds=55)
    assert s.tasks == [priority, s.task]
    assert s.task.plan == {room: ["陈"]}
    assert s.task.execution_retained
    s.enter_room.assert_not_called()
    s.choose_agent.assert_not_called()


@pytest.mark.parametrize("kind", [TaskTypes.RUN_ORDER, TaskTypes.SWAP_SUPPORT])
@pytest.mark.parametrize("failure", ["open", "choose", "confirm"])
def test_overview_selection_retry_checks_room_time_before_submission(
    staff, monkeypatch, kind, failure
):
    from arknights_mower.solvers import base_schedule
    from arknights_mower.utils import operation_timing
    from arknights_mower.utils.csleep import MowerExit
    from arknights_mower.utils.recognize import RecognizeError

    s = staff
    config.conf.enable_mastery = True
    room = "contact"
    monkeypatch.setattr(operation_timing, "_work_durations", {})
    monkeypatch.setattr(base_schedule, "save_exception", Mock())
    s.op_data.plan[room] = [Room("陈", "", [])]
    s.task.plan = {room: ["陈"]}
    s.task.time = datetime.now()
    priority = SchedulerTask(
        task_type=kind, time=s.task.time + timedelta(seconds=65), meta_data="room_1_1"
    )
    s.tasks.append(priority)
    s.op_data.overview_rooms.add(room)
    s._overview.room = room
    s._overview.enter = Mock(return_value=True)
    show(s, frame("training"))
    s.get_agent_from_room = Mock(return_value=[{"agent": "絮雨"}])
    s._open_room_selection = Mock()
    s.find = Mock(
        side_effect=lambda key, **kwargs: (
            True if key == "confirm_blue" and s._open_room_selection.called else None
        )
    )
    s.record_selection_failure = Mock()
    s.enter_room.side_effect = MowerExit()
    action = {
        "open": s._open_room_selection,
        "choose": s.choose_agent,
        "confirm": s.tap_confirm,
    }[failure]
    action.side_effect = RecognizeError("未核实选人页或确认结果")
    if failure == "confirm":
        with pytest.raises(MowerExit):
            s._arrange_room({}, room, s.task.plan)
        s.enter_room.assert_called_once_with(room)
    else:
        assert s._arrange_room({}, room, s.task.plan) is False
        assert s.tasks == [priority, s.task]
        assert room not in s.op_data.overview_rooms
        s.enter_room.assert_not_called()
        s.tap_confirm.assert_not_called()
    action.assert_called_once()
    assert s.task.plan == {room: ["陈"]}


@pytest.mark.parametrize("submitted,seconds", [(False, 90), (True, 30)])
def test_fallback_with_enough_time_or_after_submission_enters_room(
    staff, submitted, seconds, monkeypatch
):
    from arknights_mower.utils import operation_timing

    monkeypatch.setattr(operation_timing, "_work_durations", {})
    s = staff
    room = "contact"
    s.op_data.plan[room] = [Room("陈", "", [])]
    s.task.plan = {room: ["陈"]}
    s.op_data.overview_rooms.add(room)
    s.tasks.append(
        SchedulerTask(
            task_type=TaskTypes.RUN_ORDER,
            time=datetime.now() + timedelta(seconds=seconds),
            meta_data="room_1_1",
        )
    )
    session = s._overview
    session.pending_plan = None if submitted else s.task.plan
    session.room = room
    session.locate = Mock(return_value=None)
    show(s, frame("training"))
    assert session.read(1, False) is None
    s.enter_room.assert_called_once_with(room)
    assert room not in s.op_data.overview_rooms


def test_unknown_product_fallback_before_writing_roster(staff):
    s = staff
    image = frame("records")
    y = screen.cards(image, "work")["制造站1"]
    image[y + 61 : y + 105, 656:789] = 0
    show(s, image)
    s._overview.room = "room_1_2"
    s._overview.titles["room_1_2"] = "制造站1"
    assert s._overview.enter("room_1_2")
    assert s._overview.read(3, True) is None
    s.enter_room.assert_called_once_with("room_1_2")
    assert s._overview.room is None
    assert not s.op_data.facility_states


def mock_overview_mood(monkeypatch, mood, seconds):
    read = screen.read_overview_mood
    monkeypatch.setattr(
        screen, "read_overview_mood", lambda crop: read(crop) if crop.any() else mood
    )
    monkeypatch.setattr(screen, "read_overview_timer", lambda _: seconds)


def test_dorm_reading_uses_capture_time_for_recovery(staff, monkeypatch):
    s = staff
    room = "dormitory_2"
    show(s, frame("dorm"))
    s._overview.room = room
    assert s._overview.enter(room)
    mock_overview_mood(monkeypatch, 21, 3723)
    s.recog.img[620:662, 370:557] = frame("recovery")[:42]
    s.recog.img[847:889, 239:565] = 0
    rows = s.get_agent_from_room(room, [2], force_mood=True, read_dorm_evidence=True)
    assert rows[2]["agent"] == "罗比菈塔"
    assert rows[2]["measured_mood"] == 21
    assert rows[2]["mood_sampled"]
    assert rows[2]["room_recovery_rate"] == 2.4
    assert rows[2]["recovery_seconds"] == 3723
    assert rows[2]["time"] == SAMPLED + timedelta(seconds=3723)
    s.scroll_room_operators.assert_not_called()
    s.read_operator_time.assert_not_called()


@pytest.mark.parametrize("second_timer", [False, True])
def test_dorm_countdown_prevents_repeated_empty_bed_corrections(staff, second_timer):
    s = staff
    room = "dormitory_1"
    data = s.op_data
    data._mood_frozen_inputs = True
    data.mood_model.stages["闪灵"] = (2, 1)
    data.plan["room_3_2"][0].facility = "manufacture"
    s._overview.room = room
    now = datetime.now()
    for op in data.operators.values():
        data.mood_model.observe(op.name, op.mood, now)
    # 琴柳和闪灵的单回加成不同。第三床的旧期限已到，仍有实读倒计时。
    for seconds in (8439, 8432):
        sampled = datetime.now()
        slots = (
            screen.Slot("杜林", 24),
            screen.Slot("琴柳", 24),
            screen.Slot("斯卡蒂", 16, seconds),
            screen.Slot("芬", 12, 18000) if second_timer else screen.Slot("芬", 24),
            screen.Slot("闪灵", 24),
        )
        s._overview.read = Mock(
            return_value=screen.OverviewReading(slots, sampled, None, 2.4)
        )
        s.get_agent_from_room(room, force_mood=True, read_dorm_evidence=True)
        due = sampled + timedelta(seconds=seconds)
        assert data.calculated_mood_deadline("斯卡蒂", 24, sampled) == due
        assert data.calculated_mood("斯卡蒂", due - timedelta(seconds=1)) < 24
        assert data.calculated_mood("斯卡蒂", due) == 24
        if second_timer:
            assert data.calculated_mood("芬", due) == pytest.approx(12 + seconds / 1500)
            assert data.calculated_mood_deadline("芬", 24, due) == sampled + timedelta(
                hours=5
            )
        assert s.agent_get_mood(read_rooms=False, return_plan=True) == {}
    assert s.tasks == [s.task]
    s.enter_room.assert_not_called()
    s.choose_agent.assert_not_called()


@pytest.mark.parametrize("seconds", [3064, 2700])
def test_ordinary_bonus_transfers_between_two_timed_beds(staff, seconds):
    room = "dormitory_1"
    data = staff.op_data
    data._mood_frozen_inputs = True
    data.mood_model.stages = {"琴柳": (2, 90), "芬": (1, 55), "香草": (1, 55)}
    data.facility_levels[room] = 5
    staff._overview.room = room
    at = datetime.now()
    slots = (
        screen.Slot("琴柳", 24),
        screen.Slot("芬", 20, seconds),
        screen.Slot("香草", 12, 10800),
        screen.Slot(),
        screen.Slot(),
    )
    staff._overview.read = Mock(
        return_value=screen.OverviewReading(slots, at, None, 4.0)
    )
    rows = staff.get_agent_from_room(room, force_mood=True, read_dorm_evidence=True)
    assert data.mood_model.rooms[room]["singleRecipient"] == "芬"
    assert rows[1]["measured_mood"] == data.operators["芬"].mood == 20
    assert data.calculated_mood("芬", at) == pytest.approx(
        max(20, 24 - seconds * 4.7 / 3600)
    )
    assert data.calculated_mood_rate("香草", at) == -4
    transfer = at + timedelta(seconds=seconds)
    assert data.calculated_mood_rate("香草", transfer) == pytest.approx(-4.7)
    due = transfer + timedelta(seconds=(10800 - seconds) * 4 / 4.7)
    assert abs(data.calculated_mood_deadline("香草", 24, at) - due) <= timedelta(
        microseconds=5
    )
    data.mood_model.advance(transfer)
    data.mood_model.observe("香草", data.mood_model.moods["香草"], transfer)
    assert data.calculated_mood_rate("香草", transfer) == pytest.approx(-4.7)
    staff._overview.read.assert_called_once()
    staff.enter_room.assert_not_called()


def test_bottom_dorm_ignores_controls_without_losing_left_panel_or_clear_beds(
    monkeypatch,
):
    image = frame("dorm")
    y = 850
    image[y + 20 : y + 180, 636:645] = 255
    slots = iter(
        [
            screen.Slot("芬", 19, 3750),
            screen.Slot("琴柳", 24),
            screen.Slot("香草", 19, 3750),
            screen.Slot("黑角", 24),
            screen.Slot("夜刀", 1, 20000),
        ]
    )
    monkeypatch.setattr(screen, "_slot", lambda *args: next(slots))
    monkeypatch.setattr(screen, "read_overview_recovery_rate", lambda _: 4)
    # 末床的休整按钮图标在第 1025 行留下五个白像素，后方是青色底。
    for index, width in [(0, 90), (2, 90), (4, 5)]:
        x = 981 + index * 168
        image[y + 175, x : x + 112] = (0, 125, 125) if index == 4 else 137
        image[y + 175, x : x + width] = 255
    reading = screen.read_overview(image, SAMPLED, "宿舍4", y, 5)
    assert reading.slots[0].bar_mood is not None
    assert reading.slots[2].bar_mood is None
    assert reading.slots[4].bar_mood is None
    assert reading.slots[4] == screen.Slot("夜刀", 1, 20000)
    assert reading.recovery_rate == 4


def test_overview_bar_rejects_obstructions_and_uniform_backgrounds():
    image = frame("dorm")
    y, index = 420, 3
    x = 979 + 168 * index
    line = image[y + 175, x : x + 116]
    line[:] = 137
    assert screen._bar_mood(image, y, index) is None
    line[:79] = 255
    assert screen._bar_mood(image, y, index) == pytest.approx(81 * 24 / 118)
    line[97:110] = 245
    assert screen._bar_mood(image, y, index) is None
    line[:] = 255
    assert screen._bar_mood(image, y, index) is None


def test_ice_share_follows_pending_charge_without_changing_fiammetta_clock(staff):
    from arknights_mower.utils.scheduler_task import plan_metadata

    s = staff
    room = "dormitory_1"
    data = s.op_data
    data._mood_frozen_inputs = True
    data.facility_levels[room] = 1
    s._overview.room = room
    at = datetime.now()
    slots = (
        screen.Slot("冰酿", 24),
        screen.Slot("闪灵", 24),
        screen.Slot("刺玫", 24),
        screen.Slot("菲亚梅塔", 20, 6362),
        screen.Slot("阿罗玛", 0, 26436),
    )
    s._overview.read = Mock(return_value=screen.OverviewReading(slots, at, None, 2.4))
    s.get_agent_from_room(room, force_mood=True, read_dorm_evidence=True)
    ready = at + timedelta(seconds=6362)
    charge = SchedulerTask(time=ready, task_type=TaskTypes.FIAMMETTA)
    plan_metadata(data, [charge], now=at)
    assert data.operators["菲亚梅塔"].mood == 20
    assert data.calculated_mood_deadline("菲亚梅塔", 24, at) == ready
    assert data.calculated_mood_rate("菲亚梅塔", at) == -2
    assert data.calculated_mood("菲亚梅塔", ready) == 24
    initial = -24 * 3600 / 26436
    after = ready + timedelta(seconds=1)
    assert data.calculated_mood_rate("阿罗玛", after) == pytest.approx(initial)
    # 临时满心情不改变分摊，超过 18 点后只失去刺玫的低心情加成。
    assert data.calculated_mood_rate(
        "阿罗玛", at + timedelta(hours=6)
    ) == pytest.approx(initial + 0.1)
    scheduled = data.calculated_mood_deadline("阿罗玛", 24, at)
    for flag in ("fia_retry_after", "fia_charge_confirmed", "execution_failure"):
        setattr(charge, flag, ready)
        plan_metadata(data, [charge], now=at)
        assert data.calculated_mood_rate("阿罗玛", after) == pytest.approx(
            initial + 0.2
        )
        delattr(charge, flag)
        plan_metadata(data, [charge], now=at)
        assert data.calculated_mood_deadline("阿罗玛", 24, at) == scheduled
    plan_metadata(data, [], now=at)
    # 没有预约时，群回 0.4 和单回 0.75 变为群回 0.15 和单回 0.8。
    assert data.calculated_mood_rate("阿罗玛", after) == pytest.approx(initial + 0.2)
    assert data.calculated_mood_deadline("阿罗玛", 24, at) > scheduled
    assert data.calculated_mood_deadline("菲亚梅塔", 24, at) == ready
    s.enter_room.assert_not_called()


def test_fiammetta_restore_uses_complete_plan_without_map_lookup(work_layout):
    s = work_layout
    room = "room_1_2"
    s.task = SchedulerTask(task_type=TaskTypes.FIAMMETTA, task_plan={room: ["芬"]})
    s._overview.room = "central"
    show(s, frame("records"))

    enter_staffing_room(s, room)

    s.back.assert_not_called()
    s.find.assert_not_called()
    s.enter_room.assert_not_called()
    assert s._overview.room == room and s._overview.title == "制造站1"


@pytest.mark.parametrize("calculated", [False, True])
def test_fiammetta_charge_and_restore_from_overview(staff, monkeypatch, calculated):
    from arknights_mower.solvers.base_scheduler import room_observation
    from arknights_mower.utils.operators import Operator

    config.conf.test_mood_calculation = calculated
    s = staff
    room = "dormitory_2"
    target = "歌蕾蒂娅"
    original = ["梓兰", "安赛尔", "菲亚梅塔", "芬", "夜刀"]
    charge = [target, "菲亚梅塔"]
    s.op_data.add(Operator("菲亚梅塔", room, index=2))
    s.op_data.plan[room][2] = Room("菲亚梅塔", "", [target])
    s.op_data.operators["黑角"]._current_room = ""
    op = s.op_data.operators[target]
    op._current_room, op.current_index, op.depletion_rate = "central", 0, 1.5
    for i, name in enumerate(original):
        resident = s.op_data.operators[name]
        resident._current_room, resident.current_index = room, i
    monkeypatch.setattr(room_observation, "save_agent_action", Mock())
    del s.get_agent_from_room
    s._overview.room = room
    show(s, frame("dorm"))
    s.require_agent_selection_page = Mock()
    s.scene.return_value = Scene.INFRA_ARRANGE_ORDER
    s.find = lambda key, **kw: (
        True if key == "confirm_blue" and not screen.overview_tab(s.recog.img) else None
    )

    def tap(point, **kwargs):
        assert point == (1020, 515)
        page = np.zeros_like(s.recog.img)
        page[134:202, 40:220] = title_samples()[9, :, :180]
        show(s, page)

    sampled = []

    def read(length, need_product):
        assert screen.overview_tab(s.recog.img) == "rest"
        slots = [screen.Slot(n, 24) for n in occupants]
        if s.tap_confirm.called:
            seconds = 238 if occupants == charge else 187
            slots[occupants.index("菲亚梅塔")] = screen.Slot("菲亚梅塔", 23, seconds)
        slots.extend([screen.Slot()] * (length - len(slots)))
        sampled.append(datetime.now())
        return screen.OverviewReading(tuple(slots), sampled[-1], None)

    def confirm(name, previous):
        assert name == room
        occupants[:] = s.choose_agent.call_args.args[0]
        show(s, frame("dorm"))

    occupants = original.copy()
    s.tap = tap
    s._overview.read = read
    s.tap_confirm.side_effect = confirm
    s.task = SchedulerTask(
        task_type=TaskTypes.FIAMMETTA, task_plan={room: charge.copy()}, meta_data=target
    )
    s.tasks = [s.task]
    restore = s.agent_arrange_room({}, room, s.task.plan)
    assert restore == {room: original, "central": [target]}
    assert occupants == charge
    assert s.task.fia_charge_confirmed
    fia = s.op_data.operators["菲亚梅塔"]
    assert fia.dorm_recovery_observation == (
        (room, 1),
        sampled[-1],
        sampled[-1] + timedelta(seconds=238),
    )
    assert op.mood == 24 and op.depletion_rate == 1.5
    s.task = SchedulerTask(task_type=TaskTypes.FIAMMETTA, task_plan=restore)
    s.tasks = [s.task]
    s.agent_arrange_room({}, room, s.task.plan)
    assert occupants == original
    assert fia.dorm_recovery_observation == (
        (room, 2),
        sampled[-1],
        sampled[-1] + timedelta(seconds=187),
    )
    assert s.op_data.get_current_room(room) == original
    assert s.require_agent_selection_page.call_count == 2
    s.enter_room.assert_not_called()
    s.turn_on_room_detail.assert_not_called()
    s.read_operator_time.assert_not_called()


@pytest.mark.parametrize("calculated", [False, True])
@pytest.mark.parametrize("rescue", [False, True])
def test_arrange_from_overview_and_read_back_empty_station(staff, calculated, rescue):
    config.conf.test_mood_calculation = calculated
    s = staff
    room = "room_3_2"
    config.conf.product_switching.enable = True
    s.op_data.plan[room].append(Room("芬", "", []))
    s.task.plan = {room: ["", ""]}
    if rescue:
        s.task = SchedulerTask(task_plan=s.task.plan)
        s.task.emergency_staffing = True
        s.emergency_state = {"phase": "staffing", "staffing_plan": {room: ["", ""]}}
    else:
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


def title_samples():
    # 总览卡片只保留标题。最后两行是制造站左栏和宿舍选人页。
    return frame("facility_titles").reshape(-1, 68, 207, 3)


def dorm_overview():
    img = frame("dorm")
    img[120:, 636:645] = 190
    img[454:509, 40:247] = 190
    img[751:988, :565] = 190
    # 休息区文字边缘的压缩偏色。第四张卡片下缘尚未进入画面。
    img[50, 1800] = (29, 94, 86)
    for y, sample in zip((659, 897), title_samples()[:2]):
        img[y : y + 201, 651:660] = 64
        img[y + 10 : y + 62, 656:816] = sample[:52, :160]
    return img


@pytest.mark.parametrize("number", [3, 4])
def test_dorm_three_does_not_block_scrolling_to_four(staff, number):
    s = staff
    img = dorm_overview()
    assert screen.cards(img, "rest") == {"宿舍1": 182, "宿舍2": 420, "宿舍3": 659}
    show(s, img)
    s._overview.room = "dormitory_1"

    def scroll(*args, **kwargs):
        moved = img.copy()
        moved[120:1040, 636:] = img[160:, 636:]
        moved[1040:, 636:] = 190
        moved[1040:1058, 651:660] = 64
        show(s, moved)

    def tap(point, **kwargs):
        updated = s.recog.img.copy()
        y = point[1] - 36
        updated[y + 20 : y + 180, 636:645] = 255
        updated[454:509, 40:247] = frame("dorm")[454:509, 40:247]
        show(s, updated)

    s.swipe_noinertia = Mock(side_effect=scroll)
    s.tap = Mock(side_effect=tap)
    enter_staffing_room(s, f"dormitory_{number}")
    if number == 4:
        s.swipe_noinertia.assert_called_once_with((1250, 820), (0, -460), interval=0.35)
        s.recog.update.assert_called_once()
    else:
        s.swipe_noinertia.assert_not_called()
    s.tap.assert_called_once_with((720, 695 if number == 3 else 893), interval=0.4)
    s.enter_room.assert_not_called()


@pytest.mark.parametrize(
    "bad", ["missing", "clipped", "duplicate", "out_of_range", "missing_templates"]
)
def test_unverified_dorm_number_is_not_a_navigation_target(monkeypatch, bad):
    from arknights_mower.utils import manufacture_digits

    img = dorm_overview()
    number = img[669:721, 735:770]
    if bad == "missing":
        number[:] = 64
    elif bad == "clipped":
        number[:25] = 64
    elif bad == "duplicate":
        number[:] = img[430:482, 735:770]
    elif bad == "out_of_range":
        number[:, :29] = title_samples()[4, :52, 117:146]
    else:
        monkeypatch.setattr(manufacture_digits, "_digit_templates", lambda: None)
    rows = screen.cards(img, "rest")
    if bad in ("duplicate", "missing_templates"):
        assert not rows
    else:
        assert rows == {"宿舍1": 182, "宿舍2": 420}


def test_facility_names_and_numbers_do_not_use_ocr(monkeypatch):
    from arknights_mower.utils import rapidocr

    monkeypatch.setattr(
        rapidocr, "engine", Mock(side_effect=AssertionError("总览调用了 OCR"))
    )
    samples = title_samples()
    img = frame("gold")
    for y, sample in zip((132, 431, 669), samples[2:5]):
        img[y + 10 : y + 62, 656:816] = sample[:52, :160]
    assert screen.cards(img, "work") == {"制造站3": 132, "制造站4": 431, "制造站5": 669}
    assert not screen.selected(img, "制造站3", 132)
    img[454:509, 40:247] = samples[8, :55]
    assert screen.selected(img, "制造站3", 132)
    for y, sample in zip((132, 431, 669), samples[5:8]):
        img[y + 10 : y + 62, 656:816] = sample[:52, :160]
    assert screen.cards(img, "work") == {"发电站1": 132, "发电站2": 431, "办公室": 669}
    img[134:202, 40:220] = samples[9, :, :180]
    assert screen.selection_title(img) == "宿舍2"


def test_missing_facility_name_does_not_leave_a_number_to_click(monkeypatch):
    img = dorm_overview()
    img[669:721, 656:735] = 64
    assert screen.cards(img, "rest") == {"宿舍1": 182, "宿舍2": 420}
    monkeypatch.setattr(screen, "_facility_templates", lambda: {})
    assert not screen.cards(img, "rest")
    assert not screen.selected(frame("gold"), "制造站2", 132)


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


@pytest.mark.parametrize("timeout", [False, True])
def test_selection_waits_for_sliding_title_without_repeating_tap(
    staff, monkeypatch, timeout
):
    from arknights_mower.solvers import base_schedule

    s = staff
    before, page = right_room("meeting")
    show(s, before)
    s._overview.room = "meeting"
    assert s._overview.enter("meeting")
    moving = np.roll(page, -32, axis=1)
    assert not screen.selection_title(moving)
    now = 0
    monkeypatch.setattr(base_schedule, "monotonic", lambda: now)
    s.scene.return_value = Scene.INFRA_ARRANGE_ORDER
    s.find.side_effect = lambda key, **kw: key == "confirm_blue"
    s.tap = Mock(side_effect=lambda *a, **kw: show(s, moving))

    def advance(seconds):
        nonlocal now
        now += seconds
        if not timeout:
            show(s, page)

    s.sleep.side_effect = advance
    if timeout:
        with pytest.raises(RecognizeError, match="标题未就绪"):
            s._open_room_selection("meeting")
    else:
        s._open_room_selection("meeting")
        assert screen.selection_title(s.recog.img) == "会客室"
    s.tap.assert_called_once()
    s.tap_confirm.assert_not_called()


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


@pytest.mark.parametrize("calculated", [False, True])
@pytest.mark.parametrize("action", ["read", "arrange"])
def test_both_mood_modes_try_overview(staff, calculated, action):
    from unittest.mock import call

    from arknights_mower.utils.csleep import MowerExit

    s = staff
    s._overview = None
    config.conf.test_mood_calculation = calculated
    config.conf.product_switching.enable = True
    s._initial_mood_refresh_rooms = {"central"}
    s.enter_room.side_effect = MowerExit()
    s.task.plan = {"central": ["歌蕾蒂娅"]}
    # 模拟总览入口不可见，两种模式都应进入房间。
    with pytest.raises(MowerExit):
        if action == "read":
            s._read_agent_mood(rooms={"central"})
        else:
            s.agent_arrange(s.task.plan)
    assert call("infra_overview") in s.find.call_args_list
    s.enter_room.assert_called_once_with("central")
    assert s._overview is None


@pytest.fixture
def work_layout(staff):
    facilities = (
        ("贸易站", "制造站", "发电站"),
        ("制造站", "制造站", "发电站"),
        ("贸易站", "制造站", "制造站"),
    )
    for floor, row in enumerate(facilities, 1):
        for position, facility in enumerate(row, 1):
            room = f"room_{floor}_{position}"
            staff.op_data.plan[room] = [Room("Free", "", [], facility=facility)]
    return staff


@pytest.fixture
def startup_trade(work_layout, incident):
    s = work_layout
    room = "room_1_1"
    s.defer_backup_plan_until_mood_read = True
    s.op_data.plan[room] = [Room("陈", "", ["但书"], "贸易站")]
    s.op_data.global_plan["default_plan"].plan[room] = s.op_data.plan[room]
    s.op_data.facility_levels[room] = 3
    s.op_data.products[room] = "lmd"
    s.op_data.update_facility_state(room, "trade", "lmd")
    s.op_data.refresh_run_order_rooms()
    order = SchedulerTask(
        task_type=TaskTypes.RUN_ORDER,
        time=datetime.now() + timedelta(hours=1),
        task_plan={room: ["但书"]},
        meta_data=room,
    )
    s.tasks.append(order)
    incident[1][room] = ["陈"]
    s.read_screen = Mock(return_value="陈")
    s.read_accurate_mood = Mock(return_value=18)
    del s.find_next_task
    del s.refresh_facility_state
    s.detect_room_type = Mock(return_value="贸易站")
    s._work_room_panel = Mock(return_value="open")
    s._observed_trade_level = Mock(return_value=3)
    s._wait_drone_interface = Mock()
    s._read_trade_product_card = Mock(return_value=("lmd", True))
    s.scene_graph_navigation = Mock()
    s._can_refresh_idle_dorm_search = Mock(return_value=False)
    s.swipe_noinertia = Mock()
    s.tap = Mock()
    show(s, frame("trade"))
    return s, room, order


@pytest.mark.parametrize("card", ["trade", "orundum", "unreadable"])
@pytest.mark.parametrize("rescue", [False, True])
def test_startup_reuses_order_then_checks_unselected_trade_card(
    startup_trade, card, rescue
):
    s, room, order = startup_trade
    if rescue:
        config.conf.automatic_rescue_enable = True
        s._emergency_startup_pending = True
        s._emergency_operation_fits = Mock(return_value=True)
        s._emergency_replan_releases = Mock()
        s._emergency_save = Mock()
    start = order.time
    s._read_agent_mood(rooms={room})
    s.enter_room.assert_called_once_with(room)
    s.read_accurate_mood.assert_called_once()
    s._wait_drone_interface.assert_not_called()
    s._read_trade_product_card.assert_not_called()
    assert s.op_data.get_current_room(room, True) == ["陈"]
    assert s.op_data.facility_product(room) == "lmd"
    assert order in s.tasks and order.time == start
    # 另一间设施已选中。只从同一帧可见的贸易站卡片读取订单，不点击或滚动。
    img = frame("trade")
    y = screen.cards(img, "work")["贸易站1"]
    label = img[y + 61 : y + 105, 656:789]
    if card == "unreadable":
        label[:] = 0
    if card == "orundum":
        other = frame("orundum")
        top = screen.cards(other, "work")["贸易站1"]
        label[:] = other[top + 61 : top + 105, 656:789]
    show(s, img)
    session = s._overview
    session.room = "room_3_1"
    session.title, session.tab = "贸易站2", "work"
    assert session.locate() is not None
    assert s.op_data.facility_product(room) == (
        "orundum" if card == "orundum" else "lmd"
    )
    assert (order in s.tasks) == (card != "orundum")
    s.tap.assert_not_called()
    s.swipe_noinertia.assert_not_called()
    s.recog.update.assert_not_called()
    s.enter_room.assert_called_once_with(room)


def test_overview_does_not_overwrite_newer_trade_switch(startup_trade):
    s, room, _ = startup_trade
    s._read_agent_mood(rooms={room})
    s.op_data.update_facility_state(room, "trade", "orundum")
    session = s._overview
    session.room = "room_3_1"
    session.title, session.tab = "贸易站2", "work"
    show(s, frame("trade"))
    assert session.locate() is not None
    assert s.op_data.facility_product(room) == "orundum"


@pytest.mark.parametrize(
    "case", ["other", "missing", "restoring", "target", "pending", "switch"]
)
def test_startup_checks_trade_detail_without_reusable_order(startup_trade, case):
    s, room, order = startup_trade
    config.conf.product_switching.enable = True
    if case == "other":
        order.meta_data = "room_3_1"
    elif case == "missing":
        s.op_data.facility_states.pop(room)
    elif case == "restoring":
        order.run_order_restore_pending = True
    elif case == "target":
        s.op_data.products[room] = "orundum"
    elif case == "pending":
        order.pending_product_targets = {room: "orundum"}
    else:
        s.tasks.append(
            SchedulerTask(
                task_type=TaskTypes.SWITCH_PRODUCT, meta_data=f"{room},orundum"
            )
        )
    s._read_agent_mood(rooms={room})
    s._read_trade_product_card.assert_called_once()
    assert s.op_data.facility_product(room) == "lmd"


@pytest.mark.parametrize("active", [False, True])
def test_mood_scan_follows_overview_after_startup_checks(
    work_layout, monkeypatch, active
):
    from arknights_mower.solvers import mastery_reader

    s = work_layout
    del s.get_agent_from_room
    config.conf.enable_mastery = True
    s.op_data.run_order_rooms = {"room_1_1": {}}
    s.defer_backup_plan_until_mood_read = True
    s._yield_initial_mood_to_priority_task = Mock(return_value=False)
    s._read_room_mood = Mock(return_value=[])
    s.last_train_mood_read = None
    direct, overview = [], []
    s.enter_room.side_effect = lambda room, **kw: direct.append(room)
    state = mastery_reader.RoomState("empty", slots_read=True)
    monkeypatch.setattr(
        mastery_reader, "read_room_state", Mock(return_value=(state, []))
    )
    monkeypatch.setattr(mastery_reader, "reconcile_short", Mock())

    def enter(session, room):
        expected = ["room_1_1", "room_3_1"]
        if active and room.startswith("dormitory_"):
            expected.append("train")
        assert direct == expected
        session.room = room
        session.title, session.tab = session.titles[room], "work"
        overview.append(session.titles[room])
        return True

    monkeypatch.setattr(StaffingOverview, "enter", enter)
    monkeypatch.setattr(
        StaffingOverview, "leave", lambda session: setattr(session, "room", None)
    )
    map_rooms = Mock()
    monkeypatch.setattr(StaffingOverview, "_map_work_rooms", map_rooms)
    monkeypatch.setattr(StaffingOverview, "training_idle", lambda session: True)
    image = idle_training_frame()
    if active:
        image[525:636, 1114] = 123
    show(s, image)
    s.recog.capture_started_at = datetime.now()
    assert s._read_agent_mood() is None
    assert mastery_reader.read_room_state.call_count == int(active)
    mastery_reader.reconcile_short.assert_called_once()
    map_rooms.assert_not_called()
    assert overview == [
        "控制中枢",
        "会客室",
        "制造站1",
        "制造站2",
        "制造站3",
        "制造站4",
        "制造站5",
        "发电站1",
        "发电站2",
        "办公室",
        "回收站",
        "训练室",
        "加工站",
        "宿舍1",
        "宿舍2",
        "宿舍3",
        "宿舍4",
    ]
    assert s._read_room_mood.call_count == 18


@pytest.mark.parametrize(
    "kind", [TaskTypes.SHIFT_ON, TaskTypes.SHIFT_OFF, TaskTypes.RE_ORDER]
)
def test_arrangement_follows_overview_even_when_taking_a_later_worker(
    work_layout, kind
):
    s = work_layout
    s.task.type = kind
    s.task.ordinary_coordination = True
    s.task.plan = {
        "factory": ["陈"],
        "dormitory_2": ["Current"],
        "room_1_1": ["Current", "Free"],
        "room_1_3": ["Current"],
        "central": ["米格鲁"],  # 当前在制造站4，按总览顺序先调往中枢。
        "room_3_1": ["Current"],
        "room_3_2": ["Current"],
        "meeting": ["Current"],
        "train": ["Current", "Current"],
        "room_2_3": ["Current"],
        "contact": ["Current"],
        "room_2_2": ["Current"],
        "recycle": ["Current"],
        "room_3_3": ["Current"],
        "room_1_2": ["Current"],
        "room_2_1": ["Current"],
        "dormitory_1": ["Current"],
    }
    s.agent_arrange_room = Mock(return_value={})
    s._read_arrangement_order_times = Mock()
    s._overview._map_work_rooms = Mock()

    s.agent_arrange(s.task.plan)

    assert [call.args[1] for call in s.agent_arrange_room.call_args_list] == [
        "central",
        "meeting",
        "room_1_2",
        "room_2_1",
        "room_2_2",
        "room_3_2",
        "room_3_3",
        "room_1_1",
        "room_3_1",
        "room_1_3",
        "room_2_3",
        "contact",
        "recycle",
        "train",
        "factory",
        "dormitory_1",
        "dormitory_2",
    ]
    s._overview._map_work_rooms.assert_not_called()


def test_incomplete_layout_waits_for_admission_before_checking_map(staff):
    s = staff
    s.task.plan = {"dormitory_1": ["Current"], "room_3_1": ["陈"], "meeting": ["芬"]}
    s._overview._map_work_rooms = Mock()
    s._defer_arrangement_for_priority_task = Mock(side_effect=[False, True])
    s.agent_arrange_room = Mock(return_value={})

    assert s.agent_arrange(s.task.plan) is False
    assert [
        c.args[0] for c in s._defer_arrangement_for_priority_task.call_args_list
    ] == ["meeting", "room_3_1"]
    s._overview._map_work_rooms.assert_not_called()


def test_partial_scan_keeps_numbers_of_skipped_facilities(work_layout):
    session = work_layout._overview
    session._map_work_rooms = Mock()
    pending = ["dormitory_2", "room_2_3", "contact", "room_3_1", "room_3_3", "room_2_1"]
    order = session.read_order(pending, set())
    assert [session.titles[r] for r in order] == [
        "制造站2",
        "制造站5",
        "贸易站2",
        "发电站2",
        "办公室",
        "宿舍2",
    ]
    session._map_work_rooms.assert_not_called()


def test_numbering_uses_plan_even_for_empty_rosters_and_stale_observations(work_layout):
    s = work_layout
    s.op_data.facility_states = {
        "room_1_1": {"facility": "manufacture"},
        "room_1_2": {"facility": "trade"},
    }
    s.op_data.plan["room_1_2"] = []
    s.source_plan = {
        "default": "plan1",
        "plan1": {"room_1_2": {"name": "制造站", "plans": []}},
    }
    s._overview._map_work_rooms = Mock()
    s._overview.read_order(["room_3_3"], set())
    assert s._overview.titles["room_1_1"] == "贸易站1"
    assert s._overview.titles["room_1_2"] == "制造站1"
    assert s._overview.titles["room_2_1"] == "制造站2"
    assert s._overview.titles["room_3_3"] == "制造站5"
    s._overview._map_work_rooms.assert_not_called()


def test_map_only_fills_gaps_in_plan():
    image = np.zeros((1080, 1920, 3), np.uint8)
    rooms = segment.base(image, ((1453, 141), (1713, 301)))
    x, y = rooms["room_1_2"][0]
    image[y : y + 120, x : x + 30] = (255, 204, 0)
    planned = {"room_1_1": "制造站", "room_1_2": "", "room_1_3": "制造站"}
    assert screen.work_titles(image, rooms, planned=planned) == {
        "room_1_1": "制造站1",
        "room_1_2": "制造站2",
        "room_1_3": "制造站3",
    }


def test_unbuilt_rooms_do_not_take_a_number(work_layout):
    s = work_layout
    s.op_data.facility_levels = {"room_1_2": 0}
    s._overview.read_order(["room_3_3"], set())
    assert "room_1_2" not in s._overview.titles
    assert s._overview.titles["room_3_3"] == "制造站4"


@pytest.mark.parametrize("error", [None, RecognizeError("未识别地图")])
def test_missing_work_type_checks_map_once_before_reading(staff, error):
    session = staff._overview
    session._map_work_rooms = Mock(side_effect=error)
    order = session.read_order(["room_3_1", "central", "room_3_2"], set())
    assert order[0] == "central"
    assert not session.enter("room_3_1")
    assert not session.enter("room_3_2")
    session._map_work_rooms.assert_called_once()


@pytest.mark.parametrize("phase", ["recovering", "returning"])
@pytest.mark.parametrize("interrupt", [False, True])
def test_rescue_scan_saves_only_unread_rooms_and_leaves_overview(
    work_layout, phase, interrupt
):
    s = work_layout
    s._overview = None
    room, dorm = "room_1_2", "dormitory_2"
    s.op_data.plan[room] = [Room("Free", "", [], facility="制造站")] * 3
    s.op_data.plan[dorm] = [Room("Free", "", [])] * 5
    s.tasks = []
    state = s.emergency_state = {"phase": phase, "pending_read_rooms": [dorm, room]}
    s._emergency_operation_fits = Mock(side_effect=[True, not interrupt, True])
    s._emergency_replan_releases = Mock()
    saved = []
    s._emergency_save = lambda: saved.append(state["pending_read_rooms"].copy())
    button = (178, 181)
    s.find.side_effect = lambda key: button if key == "infra_overview" else None

    def tap(point, **kw):
        if point == button:
            show(s, frame("records"))
        elif point == (1700, 55):
            image = frame("dorm")
            image[440:600, 636:645] = 210
            image[751:988, :565] = 190
            show(s, image)
        else:
            assert point == (720, 456)
            show(s, frame("dorm"))

    s.tap = Mock(side_effect=tap)
    del s.get_agent_from_room
    assert (
        s._emergency_read_rooms([dorm, room], yield_to_releases=True) is not interrupt
    )
    if interrupt:
        assert state["pending_read_rooms"] == [dorm]
        assert s._overview is None
        assert s._emergency_read_rooms([dorm, room], yield_to_releases=True)
    assert s.op_data.get_current_room(room, True) == ["砾", "杰西卡", "白面鸮"]
    assert s.op_data.get_current_room(dorm, True) == [
        "伊桑",
        "松果",
        "罗比菈塔",
        "泡普卡",
        "远山",
    ]
    assert saved == [[dorm], []]
    assert "pending_read_rooms" not in state
    assert s._emergency_replan_releases.call_count == 2
    assert s.back.call_count == 1 + int(interrupt)
    assert s._overview is None
    s.enter_room.assert_not_called()


def test_rescue_recheck_protects_training_and_falls_back_for_unreadable_room(staff):
    s = staff
    s._overview = None
    s.tasks = []
    s.emergency_state = {"phase": "recovering", "training_recheck_pending": True}
    s._emergency_training_recheck_needed = Mock(return_value=True)
    s._emergency_recheck_training = Mock()
    s.back_to_infrastructure = Mock()
    room = "dormitory_2"
    s.op_data.plan[room] = [Room("Free", "", [])] * 5
    s.get_agent_from_room = Mock()
    assert s._emergency_read_rooms([room, "train"])
    s._emergency_recheck_training.assert_called_once()
    s.enter_room.assert_called_once_with(room)
    s.get_agent_from_room.assert_called_once_with(room, None, force_mood=True)
    s.back.assert_called_once()
    assert s._overview is None


@pytest.mark.parametrize("release", [False, True])
def test_rescue_staffing_uses_card_order(work_layout, release):
    s = work_layout
    plan = {"dormitory_2": ["Current"], "room_1_1": ["Current"], "meeting": ["Current"]}
    s.task = SchedulerTask(task_plan=plan)
    s.task.emergency_staffing = True
    s.task.emergency_recovery_release = release
    s.task.emergency_takeover = not release
    s.emergency_state = {"phase": "recovering" if release else "staffing"}
    s.agent_arrange_room = Mock(return_value={})
    s._read_arrangement_order_times = Mock()
    assert s._arrangement_overview() is s._overview
    s.agent_arrange(plan)
    assert [c.args[1] for c in s.agent_arrange_room.call_args_list] == [
        "meeting",
        "room_1_1",
        "dormitory_2",
    ]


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
        state = {
            button: "work",
            (720, 815): "records",
            (1700, 55): "dorm",
            (720, 456): "dorm",
        }[point]
        image = frame(state)
        if point == (1700, 55):
            image[440:600, 636:645] = 210
            image[751:988, :565] = 190
        show(s, image)

    s.tap = Mock(side_effect=tap)

    @staffing_batch
    def visit(solver):
        enter_staffing_room(solver, "room_1_2")
        assert solver._overview.read(3, False).slots[0].name == "砾"
        enter_staffing_room(solver, "dormitory_2")
        assert solver._overview.read(5, False).slots[0].name == "伊桑"

    visit(s)
    s.enter_room.assert_not_called()
    assert s.tap.call_count == 4
    s.back.assert_called_once()
    assert s._overview is None


def dorm_one(*, occupied):
    image = frame("dorm")
    image[202:362, 636:645] = 255
    image[440:600, 636:645] = 210
    if occupied:
        image[182:383, 946:] = image[420:621, 946:]
    return image


def test_dispatch_reuses_page_but_rechecks_dorm_after_planning_wake(staff):
    s = staff
    s._overview = None
    button = ((30, 127), (353, 237))
    target = dorm_one(occupied=True)
    target[751:895, 40:239] = frame("records")[751:895, 40:239]
    target[895:985, 40:239] = frame("gold")[751:841, 40:239]
    screens = {button: frame("work"), (1700, 55): frame("dorm"), (720, 218): target}
    s.tap = Mock(side_effect=lambda point, **kw: show(s, screens[point]))
    visits = []

    def arrange(task, get_time):
        assert s._overview.room is None
        room = next(iter(task.plan))
        enter_staffing_room(s, room)
        assert s._overview.room == room
        visits.append((room, s._overview.read(5, False).slots[0].name))
        task.plan.clear()

    s._arrange_with_shift_refresh_rules = arrange
    s._prepare_shift_cycle = Mock()
    s.backup_plan_solver = Mock(return_value=False)
    s.plan_metadata = Mock()
    s.scene_graph_navigation = Mock()
    for kind, room in [
        (TaskTypes.NOT_SPECIFIC, "dormitory_2"),
        (TaskTypes.NOT_SPECIFIC, None),
        (TaskTypes.RE_ORDER, "dormitory_1"),
    ]:
        s.task = SchedulerTask(
            task_type=kind, task_plan={room: ["Current"] * 4 + ["芬"]} if room else {}
        )
        s.tasks = [s.task]
        s.planned = s.todo_task = s.collect_notification = False
        if not visits:
            s.find.side_effect = lambda key: button if key == "infra_overview" else True
        else:
            s.scene.return_value = Scene.INFRA_ARRANGE
            s.find.side_effect = AssertionError("不应查找地图锚点")
        s.transition()
        assert s.task is None
        assert s._overview is None
        s.back.assert_not_called()
        s.scene_graph_navigation.assert_not_called()
    assert visits == [("dormitory_2", "伊桑"), ("dormitory_1", "砾")]
    assert [call.args[0] for call in s.tap.call_args_list] == [
        button,
        (1700, 55),
        (720, 218),
    ]
    s.enter_room.assert_not_called()


@pytest.mark.parametrize("reason", ["order", "startup", "wrong_page", "notification"])
def test_dispatch_requires_map_for_non_staffing_work(staff, reason):
    s = staff
    s._overview = None
    s.task.plan = {"central": ["黑角"]}
    s.scene.return_value = Scene.INFRA_ARRANGE
    show(s, frame("dorm") if reason != "wrong_page" else frame("selection"))
    if reason == "order":
        s.task.type = TaskTypes.RUN_ORDER
    elif reason == "startup":
        s._startup_run_order_check_pending = True
    elif reason == "notification":
        s.task = None
        s.planned = s.todo_task = True
        s.collect_notification = False
    s.infra_main = Mock()
    s.scene_graph_navigation = Mock()
    s.transition()
    s.infra_main.assert_not_called()
    s.scene_graph_navigation.assert_called_once_with(Scene.INFRA_MAIN)


@pytest.mark.parametrize("occupied", [True, False])
def test_dorm_switch_rejects_old_residents_before_writing(staff, occupied):
    s = staff
    room = "dormitory_1"
    show(s, frame("dorm"))
    s._overview.room = "dormitory_2"
    old = s.op_data.get_current_room(room, True)
    s.tap = Mock(side_effect=lambda *a, **kw: show(s, dorm_one(occupied=occupied)))
    s.enter_room.side_effect = RuntimeError("改为进房核对")
    with pytest.raises(RuntimeError, match="改为进房核对"):
        enter_staffing_room(s, room)
        s.get_agent_from_room(room, force_mood=True)
    s.tap.assert_called_once_with((720, 218), interval=0.4)
    s.enter_room.assert_called_once_with(room)
    assert s.op_data.get_current_room(room, True) == old
    assert s._overview.room is None


def test_dorm_selection_avoids_lock_editor_even_with_several_locked_beds():
    image = frame("dorm")
    for i in range(5):
        x = 1020 + i * 168
        image[444:448, x - 74 : x + 75] = (239, 114, 32)
        assert screen.dorm_selection_x(image, 420) == x
        image[448:560, x - 74 : x - 70] = (239, 114, 32)
    assert screen.dorm_selection_x(image, 420) is None


def test_dorm_white_border_identifies_the_room_and_left_panel_identifies_beds():
    image = dorm_one(occupied=False)
    assert screen.read_overview(image, SAMPLED, "宿舍2", 420, 5) is None
    # 列表底部的按钮可以遮住右栏床位，左栏姓名和心情仍完整可读。
    image[182:383, 946:] = 0
    result = screen.read_overview(image, SAMPLED, "宿舍1", 182, 5)
    assert result.slots[-1] == screen.Slot("远山", 24)
    image[751:988, :565] = frame("orundum")[751:988, :565]
    assert all(
        not slot.name
        for slot in screen.read_overview(image, SAMPLED, "宿舍1", 182, 5).slots
    )
    image[943:985, :565] = 190
    assert screen.read_overview(image, SAMPLED, "宿舍1", 182, 5) is None


@pytest.mark.parametrize("delayed", [False, True])
def test_dorm_switch_accepts_other_five_residents(staff, delayed):
    s = staff
    show(s, frame("dorm"))
    s._overview.room = "dormitory_2"
    target = dorm_one(occupied=True)
    target[751:895, 40:239] = frame("records")[751:895, 40:239]
    target[895:985, 40:239] = frame("gold")[751:841, 40:239]
    first = dorm_one(occupied=True) if delayed else target
    s.tap = Mock(side_effect=lambda *a, **kw: show(s, first))
    s.recog.update.side_effect = lambda: show(s, target)
    enter_staffing_room(s, "dormitory_1")
    assert s.recog.update.call_count == int(delayed)
    rows = s.get_agent_from_room("dormitory_1", force_mood=True)
    s.tap.assert_called_once()
    assert [r["agent"] for r in rows] == ["砾", "杰西卡", "白面鸮", "香草", "调香师"]
    s.enter_room.assert_not_called()


def test_empty_manufacture_without_facility_in_plan_skips_routine_drone(staff):
    s = staff
    room = "room_3_2"
    config.conf.product_switching.enable = False
    s.op_data.config.drone_room = room
    assert s.op_data.mood_calculation_enabled
    assert s._work_room_facility(room) is None
    image = frame("gold")
    image[751:988, :565] = frame("orundum")[751:988, :565]
    s._overview.room = room
    s._overview.titles[room] = "制造站2"
    show(s, image)
    assert s._overview.enter(room)
    s.get_agent_from_room(room)
    assert s._confirmed_empty_manufacture_room(room)
    assert s.op_data.facility_product(room) is None
    s.refresh_facility_state.assert_not_called()


@pytest.mark.parametrize("calculated", [False, True])
def test_overview_mood_cannot_end_or_start_work_rate_sample(
    staff, monkeypatch, calculated
):
    config.conf.test_mood_calculation = calculated
    s = staff
    room = "room_3_2"
    s.op_data.plan[room].append(Room("芬", "", []))
    s._overview.room = room
    s._overview.titles[room] = "制造站2"
    show(s, frame("gold"))
    assert s._overview.enter(room)
    s.get_agent_from_room(room, force_mood=True)
    op = s.op_data.operators["香草"]
    start = datetime.now() - timedelta(minutes=30)
    op.mood, op.time_stamp, op.work_rate_sample_eligible = 19, start, True
    op.depletion_rate = 0.8
    op.recall_work_rate = (0.8, start)
    s.recog.capture_started_at = start + timedelta(minutes=30)
    s.recog.img[751:793, 239:565] = 0
    mock_overview_mood(monkeypatch, 18, 9 * 3600)
    rows = s.get_agent_from_room(room, read_time_index=[0], force_mood=True)
    assert rows[0]["time"] == s.recog.capture_started_at + timedelta(hours=9)
    assert op.mood == 18
    assert op.depletion_rate == 0.8
    assert op.recall_work_rate == (0.8, start)
    assert not op.work_rate_sample_eligible
    later = op.time_stamp + timedelta(hours=1)
    s.op_data.update_detail(op.name, 16, room, 0, True, sampled_at=later)
    assert op.depletion_rate == 0.8
    assert op.recall_work_rate == (0.8, start)
    s.op_data.update_detail(
        op.name, 15, room, 0, True, sampled_at=later + timedelta(hours=1)
    )
    assert op.depletion_rate == 1
    assert op.recall_work_rate[0] == 1


@pytest.mark.parametrize(
    "observing,handoff,threshold,coarse,detail",
    [
        (True, True, 19.2, 19, 19.9),
        (True, True, 19.2, 19, 19.1),
        (False, True, 19.2, 19, None),
        (True, False, 19.2, 19, None),
        (True, True, 19.2, 18, None),
        (True, True, 19.2, 20, None),
        (True, True, 19, 19, None),
        (True, True, 20, 19, None),
    ],
)
def test_handoff_checks_detail_only_when_overview_straddles_resting_threshold(
    staff, observing, handoff, threshold, coarse, detail
):
    s = staff
    room, name = "room_3_2", "斯卡蒂"
    s.emergency_state = {
        "phase": "returning",
        "handoff_observing": observing,
        "targets": {name: 21},
    }
    s._emergency_handoff = handoff
    s.op_data.resting_mood_threshold = Mock(return_value=threshold)
    s._overview.room = room
    s._overview.title = "制造站2"
    show(s, frame("gold"))
    s._overview._read_selected = Mock(
        return_value=screen.OverviewReading(
            (screen.Slot(name, coarse),), SAMPLED, "gold"
        )
    )
    s.read_screen = Mock(return_value=name)
    s.read_accurate_mood = Mock(return_value=detail)

    s.get_agent_from_room(room, force_mood=True)

    op = s.op_data.operators[name]
    if detail is None:
        s.enter_room.assert_not_called()
        assert op.mood == coarse
    else:
        s.enter_room.assert_called_once_with(room)
        s.read_accurate_mood.assert_called_once()
        assert op.mood == detail
        assert room not in s.op_data.overview_rooms


def test_empirical_work_bars_learn_without_countdown(staff, monkeypatch):
    s = staff
    config.conf.test_mood_calculation = False
    s.defer_backup_plan_until_mood_read = True
    room = "room_3_2"
    s.op_data.plan[room].append(Room("芬", "", []))
    s._overview.titles[room] = "制造站2"
    s._overview.room = room
    image = frame("gold")
    image[751:793, 239:362] = 0
    show(s, image)
    assert s._overview.enter(room)
    for hour, mood, width in [(0, 19, 94), (2, 17, 84)]:
        mock_overview_mood(monkeypatch, mood, None)
        image[307, 979:1095] = 182
        image[307, 979 : 979 + width] = 255
        sampled = SAMPLED + timedelta(hours=hour)
        s.recog.capture_started_at = sampled
        s.get_agent_from_room(room, force_mood=True)
        op = s.op_data.operators["香草"]
        assert op.mood == pytest.approx((width + 2) * 24 / 118)
        assert op.time_stamp == sampled
        assert op.work_rate_sample_eligible
    assert op.depletion_rate == pytest.approx(5 * 24 / 118)
    assert not s.op_data.mood_model.enabled
    assert getattr(s, "_initial_overview_moods", None) is None
    s.enter_room.assert_not_called()


@pytest.mark.parametrize("width", [0, 12, 115, 116])
def test_empirical_partial_mood_never_needs_a_second_frame(staff, monkeypatch, width):
    s = staff
    config.conf.test_mood_calculation = False
    room = "room_3_2"
    s.op_data.plan[room].append(Room("芬", "", []))
    s._overview.titles[room] = "制造站2"
    s._overview.room = room
    image = frame("gold")
    image[751:793, 239:362] = 0
    mock_overview_mood(monkeypatch, 23, None)
    image[307, 979:1095] = 137
    image[307, 979 : 979 + width] = 255
    show(s, image)
    assert s._overview.enter(room)
    s.get_agent_from_room(room, force_mood=True)
    op = s.op_data.operators["香草"]
    assert op.mood == pytest.approx(117 * 24 / 118 if width in (115, 116) else 23)
    assert op.work_rate_sample_eligible == (width == 115)
    assert room in s.op_data.overview_rooms
    s.enter_room.assert_not_called()
    s.recog.update.assert_not_called()


def test_work_bar_above_bottom_controls_remains_visible():
    img = frame("records")
    for y in (779, 830):
        img[y + 175, 1315:1431] = 182
        img[y + 175, 1315:1409] = 255
    assert screen._bar_mood(img, 779, 2, work=True) == pytest.approx(96 * 24 / 118)
    assert screen._bar_mood(img, 830, 2, work=True) is None


def test_empirical_exhaustion_uses_work_bar_without_skill_model(staff, monkeypatch):
    s = staff
    config.conf.test_mood_calculation = False
    room = "room_3_2"
    s.op_data.plan[room].append(Room("芬", "", []))
    s._overview.titles[room] = "制造站2"
    s._overview.room = room
    image = frame("gold")
    show(s, image)
    assert s._overview.enter(room)
    s.get_agent_from_room(room, force_mood=True)
    op = s.op_data.operators["香草"]
    op.lower_limit = 1
    s.op_data.exhaust_agent = {op.name}
    image[751:793, 239:565] = 0
    mock_overview_mood(monkeypatch, 1, 7200)
    image[307, 979:1095] = 137
    image[307, 979:986] = 255
    snapshot = Mock(side_effect=AssertionError("未开启实时心情计算"))
    monkeypatch.setattr(s.op_data.mood_model, "snapshot", snapshot)
    rows = s.get_agent_from_room(room, read_time_index=[0])
    assert rows[0]["time"] == SAMPLED + timedelta(hours=2)
    assert op.mood == pytest.approx(9 * 24 / 118)
    snapshot.assert_not_called()
    s.enter_room.assert_not_called()


def test_overview_inputs_invalidate_frame_with_real_solver_methods(monkeypatch):
    from arknights_mower.utils import solver

    monkeypatch.setattr(solver, "csleep", lambda _: None)
    s = object.__new__(solver.BaseSolver)
    s.device = Mock()
    s.recog = Recognizer(s.device)
    s.recog.check_current_focus = Mock()
    for action in (
        lambda: s.tap((720, 456), interval=0.4),
        lambda: s.swipe_noinertia((1250, 820), (0, -460), interval=0.35),
        lambda: s.swipe_noinertia((750, 540), (360, 0), interval=0.5),
        lambda: s.back(0.4),
    ):
        show(s, frame("work"))
        s.recog.scene = Scene.INFRA_ARRANGE
        new = frame("dorm")
        s.device.screencap.return_value = (
            None,
            new,
            cv2.cvtColor(new, cv2.COLOR_RGB2GRAY),
        )
        action()
        assert s.recog.scene == Scene.UNDEFINED
        assert s.recog.img is new
    assert s.device.screencap.call_count == 4


@pytest.mark.parametrize("case", ["running", "full", "moved", "reread"])
def test_initial_cards_refine_only_observed_overview_residents(
    staff, monkeypatch, case
):
    from types import SimpleNamespace
    from unittest.mock import call

    from arknights_mower.solvers.base_scheduler import mood_reading

    s = staff
    s.defer_backup_plan_until_mood_read = True
    room = "dormitory_2"
    show(s, frame("dorm"))
    s.recog.capture_started_at = datetime.now() - timedelta(seconds=10)
    s._overview.room = room
    assert s._overview.enter(room)
    mock_overview_mood(monkeypatch, 21, 3723)
    if case != "full":
        for i in range(2, 5):
            s.recog.img[751 + i * 48 : 793 + i * 48, 239:565] = 0
    rows = s.get_agent_from_room(room, [2, 3, 4], force_mood=True)
    names = [row["agent"] for row in rows]
    data = s.op_data
    s._initial_mood_room_observations = set(names)
    op = data.operators[names[2]]
    if case == "moved":
        op.current_index = 1
    elif case == "reread":
        op.time_stamp += timedelta(seconds=1)
    measured = (op.mood, op.time_stamp, op.current_room, op.current_index)
    beds = [(bed.name, bed.time) for bed in data.all_dorms()]
    s._overview = None
    s.recog = SimpleNamespace(img={0: 21.4, 1: None, 2: 24, 3: 14.6}, w=1920, h=1080)
    s.find = Mock(side_effect=lambda key: key == "confirm_blue")
    s.clear_agent_selection = Mock()
    s.agent_station_filter = Mock(return_value="宿舍锁定")
    s.back_to_infrastructure = Mock()
    s.wait_for_agent_page = Mock(
        return_value=[("黑角", 3), (names[2], 0), (names[3], 1), ("陈", 2)]
    )
    monkeypatch.setattr(mood_reading, "agent_card_selected", lambda *_: False)
    monkeypatch.setattr(
        mood_reading, "estimate_agent_mood", lambda img, scope: img[scope]
    )

    s._read_initial_card_mood()

    assert s.agent_station_filter.call_args_list == [
        call(),
        call("全部"),
        call("宿舍锁定"),
    ]
    assert (op.mood, op.time_stamp, op.current_room, op.current_index) == measured
    assert [(bed.name, bed.time) for bed in data.all_dorms()] == beds
    assert "黑角" not in data.dorm_mood_estimates
    for name in names[3:]:
        assert name not in data.dorm_mood_estimates
    if case == "running":
        assert data.dorm_mood_estimates[op.name][0] == 21.4
        assert data.mood_model.moods[op.name] == pytest.approx(21.4)
        assert all(data.mood_model.moods[name] < 22 for name in names[3:])
    else:
        assert op.name not in data.dorm_mood_estimates
        assert data.mood_model.moods[op.name] == pytest.approx(op.mood, abs=0.05)
    s.wait_for_agent_page.assert_called_once()
    s.back_to_infrastructure.assert_called_once()


@pytest.mark.parametrize(
    "card",
    [
        "working",
        "cached",
        "idle",
        "unreadable",
        "second_row_working",
        "second_row_idle",
        "exhausted_working",
        "exhausted_idle",
    ],
)
def test_all_cards_require_idle_evidence_before_filling_beds(staff, card):
    from arknights_mower.utils.character_recognize import operator_list
    from arknights_mower.utils.scheduler_task import try_add_release_dorm

    s = staff
    data = s.op_data
    assert not data.operators["陈"].current_room
    s.defer_backup_plan_until_mood_read = True
    s._initial_overview_moods = {}
    image = cv2.cvtColor(
        cv2.imread(str(FIXTURES.parent / "selection/dorm4_mood_20261123.jpg")),
        cv2.COLOR_BGR2RGB,
    )
    cards = dict(operator_list(image))
    scope = cards[
        {
            "working": "砾",
            "cached": "砾",
            "second_row_working": "森蚺",
            "second_row_idle": "虎狼丸",
            "exhausted_working": "Lancet-2",
            "exhausted_idle": "黍",
        }.get(card, "结城理")
    ]
    if card == "cached":
        data.mood_model.observe("陈", 6.5, datetime.now())
    if card == "unreadable":
        x, y = scope[0]
        image[y - 375 : y - 320, x : x + 120] = 110
    show(s, image)
    s.find = Mock(side_effect=lambda key: key == "confirm_blue")
    s.clear_agent_selection = Mock()
    s.agent_station_filter = Mock(return_value="宿舍锁定")
    s.back_to_infrastructure = Mock()
    s.wait_for_agent_page = Mock(return_value=[("陈", scope)])
    s.swipe_agent_page = Mock(return_value=(1, None))
    s.same_agent_page = Mock(return_value=True)
    s._read_initial_card_mood()
    s.agent_station_filter.assert_any_call("全部")
    tasks = []
    try_add_release_dorm({}, None, data, tasks)
    planned = {name for task in tasks for row in task.plan.values() for name in row}
    assert ("陈" in planned) is card.endswith("idle")
    assert ("陈" in data.dorm_mood_estimates) is card.endswith("idle")
    assert ("陈" in data.mood_model.moods) is (
        card.endswith("idle") or card == "cached"
    )


@pytest.mark.parametrize("case", ["incomplete", "complete", "stationed", "idle_filter"])
def test_first_green_card_preserves_occupancy(staff, monkeypatch, case):
    from arknights_mower.solvers.base_scheduler import mood_reading
    from arknights_mower.utils.scheduler_task import try_add_release_dorm

    s = staff
    data = s.op_data
    assert not data.operators["陈"].current_room
    s.defer_backup_plan_until_mood_read = True
    overview = case != "idle_filter"
    if overview:
        s._initial_overview_moods = {}
    if case == "complete":
        for room in mood_reading.base_room_list:
            if not room.startswith("gaming_"):
                row = data.get_current_room(room, True) if room in data.plan else [""]
                s._reconcile_room_observation(room, [{"agent": name} for name in row])
    if case == "stationed":
        data.operators["陈"].current_room = "room_1_3"
        data.mood_model.observe("陈", 24, datetime.now())
    show(s, frame("dorm"))
    s.find = Mock(side_effect=lambda key: key == "confirm_blue")
    s.clear_agent_selection = Mock()
    s.agent_station_filter = Mock(return_value="宿舍锁定")
    s.back_to_infrastructure = Mock()
    s.wait_for_agent_page = Mock(return_value=[("砾", None)])
    monkeypatch.setattr(mood_reading, "agent_card_selected", lambda *_: False)
    monkeypatch.setattr(mood_reading, "estimate_agent_mood", lambda *_: 24)

    s._read_initial_card_mood()

    s.agent_station_filter.assert_any_call("全部" if overview else "未进驻")
    s.wait_for_agent_page.assert_called_once()
    tasks = []
    reserved = set(mood_reading.agent_list) - {"陈"}
    try_add_release_dorm({}, None, data, tasks, reserved_names=reserved)
    planned = {name for task in tasks for row in task.plan.values() for name in row}
    if case == "stationed":
        assert "陈" not in data.dorm_mood_estimates
        assert "陈" not in planned
        assert data.operators["陈"].current_room == "room_1_3"
        return
    assert data.dorm_mood_estimates["陈"][0] == 24
    assert data.mood_model.moods["陈"] == 24
    if case == "incomplete":
        assert "Free" in planned
        assert "陈" not in planned
    else:
        assert "陈" in planned


@pytest.mark.parametrize("rescue", ["off", "enabled", "resuming"])
def test_startup_dispatch_gate_allows_overview(staff, rescue):
    from unittest.mock import call

    from arknights_mower.utils.csleep import MowerExit

    s = staff
    config.conf.automatic_rescue_enable = rescue == "enabled"
    s.emergency_state = {"phase": "recovering"} if rescue == "resuming" else None
    s._overview = None
    s._emergency_startup_pending = True
    s.defer_backup_plan_until_mood_read = True
    s._initial_mood_refresh_rooms = {"central"}
    s._emergency_operation_fits = Mock(return_value=True)
    s._yield_initial_mood_to_priority_task = Mock(return_value=False)
    s.enter_room.side_effect = MowerExit()
    with pytest.raises(MowerExit):
        s._read_agent_mood(rooms={"central"})
    assert call("infra_overview") in s.find.call_args_list
    s.enter_room.assert_called_once_with("central")


@pytest.mark.parametrize(
    "fixture, working, idle",
    [
        ("dorm4_mood_20261123.jpg", "砾", "结城理"),
        ("dorm4_mood_20261123.jpg", "Lancet-2", "黍"),
        ("dorm4_selected_durin_20261123.jpg", "Lancet-2", "黍"),
    ],
)
@pytest.mark.parametrize("slow", [True, False])
def test_free_bed_selection_confirms_idle_before_clicking(
    staff, monkeypatch, slow, fixture, working, idle
):
    from arknights_mower.solvers import base_mixin

    s = staff
    show(
        s,
        cv2.cvtColor(
            cv2.imread(str(FIXTURES.parent / "selection" / fixture)),
            cv2.COLOR_BGR2RGB,
        ),
    )
    names = [working, idle]
    s.op_data.unverified_idle.update(names)
    page = base_mixin.operator_list(s.recog.img)
    s.wait_for_agent_page = Mock(return_value=page)
    s.check_agent_page = Mock(return_value=True)
    s._select_named_card = Mock()
    monkeypatch.setattr(type(s), "low_frame_rate_mode", slow)
    chosen, _ = base_mixin.BaseMixin.scan_agent(
        s,
        names,
        max_agent_count=1,
        mood_estimates=s.op_data.dorm_mood_estimates,
        verify_idle=True,
    )
    assert chosen == [idle]
    assert s.op_data.unverified_idle == {working}
    s._select_named_card.assert_called_once()
    assert s._select_named_card.call_args.args[0] == idle


def test_short_name_keeps_dorm_reading_after_pixel_alignment():
    image = frame("dorm")
    # 总览实图中“闪灵”占 59 × 28 像素，缩放到选人页字模大小后笔画偏移一行。
    image[799:841, 40:239] = frame("shining_name")
    assert screen.switch_names(image, "宿舍") == {
        "伊桑",
        "闪灵",
        "罗比菈塔",
        "泡普卡",
        "远山",
    }
    reading = screen.read_overview(image, SAMPLED, "宿舍2", 420, 5)
    assert reading.slots[1] == screen.Slot("闪灵", 24)


def test_faded_short_name_on_shaded_background_needs_no_refresh():
    name = screen._resident_name(frame("faded_name"))
    assert name == "斯卡蒂"
    image = frame("dorm")
    image[751:793, 40:239] = frame("faded_name")
    assert not screen.needs_name_refresh(image, "宿舍2")
    assert not screen._resident_name(scrolling_row(4)[:, :199])


def test_pixel_alignment_does_not_accept_a_name_at_the_scroll_edge():
    field = frame("shining_name")
    field[:, 5:146] = field[:, 7:148].copy()
    assert screen._resident_name(field) == ""


def scrolling_row(index):
    # 模拟器同一岗位的开头、中段、末尾、淡出和消失帧。
    rows = frame("scrolling_names")
    return rows[index * 42 : (index + 1) * 42]


@pytest.mark.parametrize("index", range(4))
def test_scrolling_name_matches_the_same_operator_in_both_lists(index):
    image = frame("orundum")
    image[751:793, 40:565] = scrolling_row(index)
    y = screen.cards(image, "work")["贸易站1"]
    result = screen.read_overview(image, SAMPLED, "贸易站1", y, 3)
    assert result.slots[0].name == "纯烬艾雅法拉"
    assert result.slots[0].mood == 23
    assert result.slots[0].seconds > 0
    assert screen.switch_names(image, "宿舍") == {"纯烬艾雅法拉"}
    assert bool(screen.switch_snapshot(image, "宿舍")[1]) is (index >= 2)


@pytest.mark.parametrize("second", ["clear", "changed", "invisible"])
def test_invisible_name_is_not_a_vacancy_and_refresh_rechecks_room(staff, second):
    image = frame("orundum")
    image[751:793, 40:565] = scrolling_row(4)
    assert screen.switch_names(image, "宿舍") is None
    s = staff
    show(s, image)
    session = s._overview
    session.room = "room_1_1"
    session.titles[session.room] = "贸易站1"
    assert session.enter(session.room)
    later = SAMPLED + timedelta(seconds=1)

    def refresh():
        updated = frame("gold") if second == "changed" else frame("orundum")
        updated[751:793, 40:565] = scrolling_row(4 if second == "invisible" else 2)
        show(s, updated)
        s.recog.capture_started_at = later

    s.recog.update.side_effect = refresh
    result = session.read(3, False)
    s.recog.update.assert_called_once()
    if second != "clear":
        assert result is None
        s.enter_room.assert_called_once_with("room_1_1")
    else:
        assert result.captured_at == later
        assert result.slots[0].name == "纯烬艾雅法拉"
        s.enter_room.assert_not_called()


def test_overview_reuses_only_identical_glyphs_and_clears_on_resource_reload(
    monkeypatch,
):
    screen.clear_overview_templates()
    match = Mock(wraps=cv2.matchTemplate)
    monkeypatch.setattr(cv2, "matchTemplate", match)
    image = frame("gold")
    for _ in range(2):
        assert screen.detail_title(image) == "制造站2"
        assert screen._resident_name(frame("shining_name")) == "闪灵"
        assert screen._resident_name(scrolling_row(0)[:, :199]) == "纯烬艾雅法拉"
        assert match.called
        match.reset_mock()
        assert screen.detail_title(image) == "制造站2"
        assert screen._resident_name(frame("shining_name")) == "闪灵"
        assert screen._resident_name(scrolling_row(0)[:, :199]) == "纯烬艾雅法拉"
        match.assert_not_called()
        assert screen._resident_name(scrolling_row(2)[:, :199]) == "纯烬艾雅法拉"
        assert match.called
        match.reset_mock()
        screen.clear_overview_templates()


@pytest.mark.parametrize(
    "name,height",
    [
        ("泰拉大陆调查团", 29),
        ("凯尔希·思衡托", 29),
        ("维娜·维多利亚", 29),
        ("Miss.Christine", 23),
        ("CONFESS-47", 23),
        ("缄默德克萨斯", 29),
        ("德克萨斯", 29),
        ("艾雅法拉", 29),
    ],
)
def test_name_window_handles_different_font_sizes_and_full_suffixes(name, height):
    for field in name_windows(name, height):
        assert screen._resident_name(field) == name


def name_windows(name, height):
    from arknights_mower.utils.character_recognize import OP_SELECT

    template = OP_SELECT[name]
    x, y, w, h = cv2.boundingRect(template)
    text = cv2.resize(
        template[y : y + h, x : x + w], None, fx=height / h, fy=height / h
    )
    end = max(0, text.shape[1] - 141)
    for left in (0, end // 2, end):
        field = np.full((42, 199, 3), 200, dtype=np.uint8)
        visible = text[:, left : left + 141]
        x0 = 5 if end else 7
        field[10 : 10 + height, x0 : x0 + visible.shape[1]][visible > 128] = 51
        yield field


def test_indistinguishable_short_names_reject_the_reading(monkeypatch):
    from arknights_mower.utils import character_recognize

    field = short_name_frame("艾雅法拉")[751:793, 40:239]
    template = character_recognize.OP_SELECT["艾雅法拉"]
    monkeypatch.setattr(
        character_recognize, "OP_SELECT", {"甲": template, "乙": template}
    )
    assert screen._resident_name(field) == ""


def test_indistinguishable_scrolling_names_require_room_readback(monkeypatch):
    from arknights_mower.utils import character_recognize

    template = character_recognize.OP_SELECT["纯烬艾雅法拉"]
    # 两份模板只有滚出窗口的首字不同。
    other = template.copy()
    other[:, :30] = np.flip(other[:, :30], axis=1)
    monkeypatch.setattr(character_recognize, "OP_SELECT", {"甲": template, "乙": other})
    assert screen._resident_name(scrolling_row(2)[:, :199]) == ""


def test_scrolling_does_not_count_as_a_dorm_change(staff):
    s = staff
    source = frame("dorm")
    target = dorm_one(occupied=True)
    target[751:895, 40:239] = frame("records")[751:895, 40:239]
    target[895:985, 40:239] = frame("gold")[751:841, 40:239]
    source[751:793, 40:239] = scrolling_row(0)[:, :199]
    target[751:793, 40:239] = scrolling_row(2)[:, :199]
    show(s, source)
    s._overview.room = "dormitory_2"
    s.tap = Mock(side_effect=lambda *a, **kw: show(s, target))
    enter_staffing_room(s, "dormitory_1")
    s.enter_room.assert_called_once_with("dormitory_1")


@pytest.mark.parametrize("index,shift", [(1, -33), (1, 45), (2, -21), (2, -15)])
def test_cropped_scroll_cannot_supply_a_short_name(index, shift):
    image = frame("orundum")
    row = scrolling_row(index)
    view = row[:, 5:146].copy()
    row[:, 5:146] = 199
    start, offset = max(0, shift), max(0, -shift)
    row[:, 5 + start : 146 - offset] = view[:, offset : 141 - start]
    image[751:793, 40:565] = row
    y = screen.cards(image, "work")["贸易站1"]
    assert screen.read_overview(image, SAMPLED, "贸易站1", y, 3) is None
    possibles = screen.switch_names(image, "宿舍")
    assert possibles is None or "纯烬艾雅法拉" in possibles


def test_clean_suffix_without_any_remaining_stroke_matches_the_short_name():
    # 人工移除“烬”的最后一列后，窗口内只剩完整的“艾雅法拉”。
    field = scrolling_row(2)[:, :199]
    field[:, 5:130] = field[:, 21:146].copy()
    field[:, 130:146] = 199
    assert screen._resident_name(field) == "艾雅法拉"


def short_name_frame(name):
    from arknights_mower.utils.character_recognize import OP_SELECT

    image = frame("orundum")
    image[751:793, 40:565] = scrolling_row(2)
    field = image[751:793, 40:239]
    field[:] = 199
    template = OP_SELECT[name]
    x, y, w, h = cv2.boundingRect(template)
    field[10 : 10 + h, 7 : 7 + w][template[y : y + h, x : x + w] > 0] = 51
    assert screen._resident_name(field) == name
    return image


@pytest.mark.parametrize("name", ["凯尔希", "艾雅法拉", "斯卡蒂", "诗怀雅", "幽灵鲨"])
def test_complete_short_name_needs_only_the_overview_frame(staff, name):
    image = short_name_frame(name)
    y = screen.cards(image, "work")["贸易站1"]
    staff.tap = Mock()
    image[y + 44 : y + 122, 946:1096] = 0
    show(staff, image)
    session = staff._overview
    session.room = "room_1_1"
    session.titles[session.room] = "贸易站1"
    assert session.enter(session.room)
    result = session.read(3, False)
    assert result.captured_at == SAMPLED
    assert result.slots[0].name == name
    assert result.slots[0].mood == 23
    assert result.slots[0].seconds > 0
    staff.tap.assert_not_called()
    staff.recog.update.assert_not_called()
    staff.enter_room.assert_not_called()


@pytest.mark.parametrize("edge", [5, 145])
def test_extra_stroke_at_either_edge_rules_out_short_name(edge):
    image = short_name_frame("艾雅法拉")
    image[765:773, 40 + edge] = 51
    y = screen.cards(image, "work")["贸易站1"]
    assert screen.read_overview(image, SAMPLED, "贸易站1", y, 3) is None


def test_duplicate_short_name_rejects_the_entire_reading():
    image = frame("gold")
    image[751:793, 40:239] = image[799:841, 40:239]
    assert screen.read_overview(image, SAMPLED, "制造站2", 132, 3) is None


def _single_scrolling_resident(source, stale, reverse):
    # 点击前用长名开头，切房后的旧名单仍覆盖滚到末尾的短名歧义。
    long = scrolling_row(2 if reverse else 0)[:, :199]
    short = short_name_frame("艾雅法拉")[751:793, 40:239]
    if reverse:
        long, short = short, long
    for image, name in ((source, long), (stale, short)):
        image[799:988, :565] = frame("orundum")[799:988, :565]
        image[751:793, 40:239] = name


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("updated", [False, True])
def test_dorm_switch_waits_for_long_name_and_short_suffix(staff, reverse, updated):
    source = frame("dorm")
    stale = dorm_one(occupied=True)
    _single_scrolling_resident(source, stale, reverse)
    show(staff, source)
    staff._overview.room = "dormitory_2"
    staff.tap = Mock(side_effect=lambda *a, **kw: show(staff, stale))
    if updated:
        staff.recog.update.side_effect = lambda: show(staff, dorm_one(occupied=True))
    assert staff._overview.enter("dormitory_1") is updated
    staff.tap.assert_called_once_with((720, 218), interval=0.4)
    if updated:
        staff.recog.update.assert_called_once()
        assert staff._overview.read(5, False).slots[0].name == "伊桑"


def _work_switch_frames():
    target = frame("gold")
    source = target.copy()
    source[440:990, :565] = frame("records")[440:990, :565]
    source[152:312, 636:645] = 210
    stale = target.copy()
    stale[751:988, :565] = source[751:988, :565]
    return source, stale, target


@pytest.mark.parametrize("mode", ["xhigh", "high", "medium", "low", "auto"])
@pytest.mark.parametrize("updated", [False, True])
@pytest.mark.parametrize("scroll", [None, "long_to_short", "short_to_long"])
def test_work_switch_waits_for_residents_after_title_change(
    staff, mode, updated, scroll
):
    config.conf.performance_mode = mode
    source, stale, target = _work_switch_frames()
    if scroll:
        _single_scrolling_resident(source, stale, reverse=scroll == "short_to_long")
    assert screen.selected(stale, "制造站2", 132)
    show(staff, source)
    session = staff._overview
    session.room = "room_1_2"
    session.titles["room_2_2"] = "制造站2"
    staff.tap = Mock(side_effect=lambda *a, **kw: show(staff, stale))
    if updated:
        staff.recog.update.side_effect = lambda: show(staff, target)
    assert session.enter("room_2_2") is updated
    staff.tap.assert_called_once_with((720, 168), interval=0.4)
    if updated:
        staff.recog.update.assert_called_once()
        assert session.read(2, True).slots[0].name == "香草"


@pytest.mark.parametrize(
    "previous", ["clear", "blank", "fading", "moved", "persistent", "still_fading"]
)
def test_dorm_waits_for_previous_name_before_tapping(staff, monkeypatch, previous):
    source = frame("dorm")
    first = source.copy()
    if previous in ("fading", "still_fading"):
        first[943:985, 40:239] = frame("fading_scroll")
        assert screen.switch_names(first, "宿舍") is None
    elif previous != "clear":
        first[751:793, 40:239] = 200
    show(staff, first)
    session = staff._overview
    session.room = "dormitory_2"
    target = dorm_one(occupied=True)
    target[751:895, 40:239] = frame("records")[751:895, 40:239]
    target[895:985, 40:239] = frame("gold")[751:841, 40:239]
    if previous == "moved":
        source[120:390, 630:] = 190
    staff.recog.update.side_effect = lambda: show(
        staff, first if previous in ("persistent", "still_fading") else source
    )

    def tap(point, **kwargs):
        assert screen.switch_names(staff.recog.img, "宿舍")
        show(staff, target)

    staff.tap = Mock(side_effect=tap)
    if previous == "clear":
        from arknights_mower.solvers import staffing_overview

        monkeypatch.setattr(
            staffing_overview, "needs_name_refresh", Mock(side_effect=AssertionError)
        )
    allowed = previous in ("clear", "blank", "fading")
    assert session.enter("dormitory_1") is allowed
    assert staff.recog.update.call_count == int(previous != "clear")
    if not allowed:
        staff.tap.assert_not_called()
    else:
        staff.tap.assert_called_once_with((720, 218), interval=0.4)
        assert session.read(5, False).slots[0].name == "砾"


@pytest.mark.parametrize("readback", [False, True])
@pytest.mark.parametrize(
    "phase", ["restart", "blank", "stuck", "moved", "drift", "shift"]
)
def test_dorm_waits_for_scroll_restart_before_switching(staff, readback, phase):
    from arknights_mower.utils.performance import PERFORMANCE_PRESETS

    profile = PERFORMANCE_PRESETS["medium"]
    staff._selection_profile_snapshot = profile
    session = staff._overview
    session.room, session.title, session.tab = "dormitory_1", "宿舍1", "rest"

    def source(index):
        image = frame("dorm")
        image[847:889, 40:565] = scrolling_row(index)
        return image

    end = source(2)
    ready = source(0)
    frames = [end, source(4) if phase == "blank" else source(3)]
    if phase in ("drift", "shift"):
        ready[:, 630:] = np.roll(ready[:, 630:], 1 if phase == "drift" else 2, axis=0)
    if phase == "moved":
        ready[120:390, 630:] = 190
    if readback:
        initial = end.copy()
        initial[440:600, 636:645] = 222
        frames.insert(0, end)
    else:
        initial = end
    show(staff, initial)
    target = dorm_one(occupied=True)
    target[751:895, 40:239] = frame("records")[751:895, 40:239]
    target[895:985, 40:239] = frame("gold")[751:841, 40:239]

    def tap(*args, **kwargs):
        assert staff.recog.img is ready
        show(staff, target)

    staff.tap = Mock(side_effect=tap)
    pending = iter(frames)
    staff.recog.update.side_effect = lambda: show(
        staff,
        target
        if staff.tap.called
        else next(pending, end if phase == "stuck" else ready),
    )
    y = session.locate(readback=readback)
    if phase in ("restart", "blank", "drift"):
        assert y == 182
        staff.tap.assert_called_once_with((720, 218), interval=0 if readback else 0.4)
        assert session.read(5, False).slots[0].name == "砾"
    else:
        assert y is None
        staff.tap.assert_not_called()
    assert staff.recog.update.call_count < profile.transition_attempts


def test_dorm_refresh_checks_white_border_at_current_position(staff):
    source = frame("dorm")
    source[847:889, 40:565] = scrolling_row(2)
    ready = frame("dorm")
    ready[:, 630:] = np.roll(ready[:, 630:], 1, axis=0)
    ready[202, 636:645] = 0
    ready[203:363, 636:645] = 251
    assert screen.cards(ready, "rest")["宿舍1"] == 183
    assert not screen.selected(ready, "宿舍1", 182)
    assert screen.selected(ready, "宿舍1", 183)
    show(staff, source)
    staff.recog.update.side_effect = lambda: show(staff, ready)
    session = staff._overview
    session.room, session.title, session.tab = "dormitory_1", "宿舍1", "rest"
    staff.tap = Mock()
    assert session.locate() is None
    staff.tap.assert_not_called()
    staff.recog.update.assert_called_once()


@pytest.mark.parametrize("elapsed", [2.49, 2.55])
def test_active_switch_includes_name_matching_in_deadline(staff, monkeypatch, elapsed):
    from arknights_mower.solvers import staffing_overview
    from arknights_mower.utils.performance import PERFORMANCE_PRESETS

    staff._selection_profile_snapshot = PERFORMANCE_PRESETS["medium"]
    monkeypatch.setattr(config, "screenshot_avg", 0)
    clock = [0.0]
    monkeypatch.setattr(staffing_overview, "monotonic", lambda: clock[0])
    source, _, target = _work_switch_frames()
    source[751:793, 40:565] = scrolling_row(2)
    ready = source.copy()
    ready[751:793, 40:565] = scrolling_row(0)
    show(staff, source)

    def capture():
        clock[0] = 2.45
        show(staff, ready)

    def match(img, title, *, target):
        if img is ready:
            clock[0] = elapsed
        return screen.switch_snapshot(img, title, target=target)

    monkeypatch.setattr(staffing_overview, "switch_snapshot", match)
    staff.recog.update.side_effect = capture
    staff.tap = Mock(side_effect=lambda *a, **kw: show(staff, target))
    session = staff._overview
    session.room, session.title, session.tab = "room_2_2", "制造站2", "work"
    assert session.locate() == (132 if elapsed < 2.5 else None)
    assert staff.tap.call_count == int(elapsed < 2.5)


@pytest.mark.parametrize("submitted", [False, True])
def test_scroll_restart_rechecks_priority_only_before_submission(
    staff, monkeypatch, submitted
):
    from arknights_mower.solvers import base_schedule
    from arknights_mower.utils import operation_timing, scheduler_task

    now = datetime.now()

    class Clock(datetime):
        @classmethod
        def now(cls):
            return now

    monkeypatch.setattr(base_schedule, "datetime", Clock)
    monkeypatch.setattr(scheduler_task, "datetime", Clock)
    monkeypatch.setattr(operation_timing, "_work_durations", {})
    room = "room_3_2"
    staff.task.plan = {room: ["斯卡蒂"]}
    staff.task.time = now
    staff.op_data.overview_rooms.add(room)
    budget = staff._arrangement_room_budget(room, staff.task.plan)
    priority = SchedulerTask(
        task_type=TaskTypes.RUN_ORDER,
        time=now + budget + timedelta(seconds=16),
        meta_data="room_1_1",
    )
    staff.tasks.append(priority)
    assert not staff._defer_arrangement_for_priority_task(room, staff.task.plan)
    source, _, target = _work_switch_frames()
    source[751:793, 40:565] = scrolling_row(2)
    ready = source.copy()
    ready[751:793, 40:565] = scrolling_row(0)
    show(staff, source)

    def capture():
        nonlocal now
        now += timedelta(seconds=2)
        show(staff, ready)

    session = staff._overview
    session.room = "room_1_2"
    session.titles[room] = "制造站2"
    staff.recog.update.side_effect = capture
    staff.tap = Mock(side_effect=lambda *a, **kw: show(staff, target))
    if submitted:
        assert session.enter(room)
        staff.tap.assert_called_once()
    else:
        assert staff._arrange_room({}, room, staff.task.plan) is False
        staff.tap.assert_not_called()
        staff.choose_agent.assert_not_called()
        staff.enter_room.assert_not_called()
        assert staff.tasks == [priority, staff.task]
        assert staff.task.execution_retained
        assert staff.task.plan == {room: ["斯卡蒂"]}
        assert room in staff.op_data.overview_rooms


@pytest.mark.parametrize(
    "title,position,wait",
    [("贸易站1", 3, True), ("贸易站1", 4, False), ("宿舍4", 4, True)],
)
def test_switch_waits_only_for_scroll_in_target_slots(staff, title, position, wait):
    image = frame("dorm")
    image[751:793, 40:239] = next(name_windows("麒麟R夜刀", 29))
    top = 751 + (position - 1) * 48
    image[top : top + 42, 40:565] = scrolling_row(2)
    session = staff._overview
    session.title = title
    before = session._before_switch("控制中枢", {}, [(image, float("inf"))])
    if wait:
        assert before is None
    else:
        # 仍用上一间的完整名单排除尚未刷新的左栏。
        assert before == screen.switch_names(image, "控制中枢")
        assert {"麒麟R夜刀", "纯烬艾雅法拉"} <= before


@pytest.mark.parametrize("phase", ["new", "held", "fading", "old", "other", "blank"])
def test_alternating_long_names_only_allow_a_fresh_scroll_end(
    staff, phase, monkeypatch
):
    from arknights_mower.solvers import staffing_overview

    class Clock(datetime):
        @classmethod
        def now(cls):
            return SAMPLED

    monkeypatch.setattr(staffing_overview, "datetime", Clock)
    source, _, target = _work_switch_frames()
    source[751:793, 40:239] = list(name_windows("缄默德克萨斯", 29))[-1]
    source[799:841, 40:239] = next(name_windows("麒麟R夜刀", 29))
    source[847:889, 40:565] = scrolling_row(1)
    if phase == "held":
        source[847:889, 40:565] = scrolling_row(2)
    if phase == "other":
        source[847:889, 40:239] = next(name_windows("焰狐龙梓兰", 29))
    current = source.copy()
    current[751:793, 40:239] = next(name_windows("缄默德克萨斯", 29))
    current[847:889, 40:565] = scrolling_row(3 if phase == "fading" else 2)
    if phase == "blank":
        source[799:841, 40:239] = 200
    assert screen._name_position(source[751:793, 40:239])[1]
    show(staff, source)
    staff.recog.capture_started_at = SAMPLED - timedelta(
        seconds=0.8 if phase == "old" else 0.55
    )

    def capture():
        show(staff, current)

    staff.recog.update.side_effect = capture
    staff.tap = Mock(side_effect=lambda *a, **kw: show(staff, target))
    session = staff._overview
    session.room, session.title, session.tab = "room_2_2", "制造站2", "work"
    if phase in ("new", "blank"):
        assert session.locate() == 132
        staff.tap.assert_called_once_with((720, 168), interval=0.4)
        staff.recog.update.assert_called_once()
    else:
        assert session.locate() is None
        staff.tap.assert_not_called()


@pytest.mark.parametrize("phase", [0, 1, 2])
def test_work_switch_refreshes_only_at_scroll_end(staff, phase):
    source, _, target = _work_switch_frames()
    source[751:793, 40:565] = scrolling_row(phase)
    show(staff, source)
    ready = source.copy()
    ready[751:793, 40:565] = scrolling_row(0)
    staff.recog.update.side_effect = lambda: show(staff, ready)
    staff.tap = Mock(side_effect=lambda *a, **kw: show(staff, target))
    session = staff._overview
    session.room = "room_1_2"
    session.titles["room_2_2"] = "制造站2"
    assert session.enter("room_2_2")
    staff.tap.assert_called_once_with((720, 168), interval=0.4)
    assert staff.recog.update.call_count == int(phase == 2)
    assert session.read(2, True).slots[0].name == "香草"


def test_work_switch_does_not_drop_unreadable_previous_resident(staff):
    staff.tap = Mock()
    source, _, _ = _work_switch_frames()
    source[751:793, 40:565] = scrolling_row(4)
    show(staff, source)
    session = staff._overview
    session.room = "room_1_2"
    session.titles["room_2_2"] = "制造站2"
    assert not session.enter("room_2_2")
    staff.tap.assert_not_called()


@pytest.mark.parametrize("result", ["fresh", "empty", "stale"])
def test_work_switch_waits_through_faded_name_before_short_suffix(staff, result):
    source, stale, target = _work_switch_frames()
    _single_scrolling_resident(source, stale, reverse=False)
    faded = stale.copy()
    faded[751:793, 40:565] = scrolling_row(4)
    assert screen.needs_name_refresh(faded, "制造站2")
    if result == "empty":
        target[751:988, :565] = frame("orundum")[751:988, :565]
    show(staff, source)
    session = staff._overview
    session.room = "room_1_2"
    session.titles["room_2_2"] = "制造站2"
    staff.tap = Mock(side_effect=lambda *a, **kw: show(staff, faded))
    frames = iter([stale])
    last = stale if result == "stale" else target
    staff.recog.update.side_effect = lambda: show(staff, next(frames, last))

    assert session.enter("room_2_2") is (result != "stale")
    if result != "stale":
        slots = session.read(2, True).slots
        assert [slot.name for slot in slots] == (
            ["", ""] if result == "empty" else ["香草", "调香师"]
        )
        assert staff.recog.update.call_count == 2
        staff.enter_room.assert_not_called()


def _show_slot_centers(image, y, symbols):
    # 实机总览截取的加号、锁和斜线。被遮住的岗位没有可用图标。
    icons = dict(zip("+L/", np.hsplit(frame("slot_centers"), 3), strict=True))
    icons["?"] = 0
    icons["O"] = frame("dorm")[460:585, 960:1080]
    for i, symbol in enumerate(symbols):
        left = 960 + i * 168
        image[y + 40 : y + 165, left : left + 120] = icons[symbol]


@pytest.mark.parametrize(
    "title,symbols,empty",
    [
        ("控制中枢", "++++L", True),
        ("制造站1", "+LL//", True),
        ("贸易站2", "++L//", True),
        ("发电站1", "+////", True),
        ("回收站", "+L///", True),
        ("加工站", "+////", True),
        ("训练室", "++///", True),
        ("训练室", "+O///", False),
        ("训练室", "O+///", False),
        ("训练室", "+?///", False),
        ("训练室", "+L///", False),
        ("办公室", "+////", True),
        ("办公室", "O////", False),
        ("制造站1", "+L+//", False),
        ("制造站1", "+?L//", False),
        ("制造站1", "LLL//", False),
        ("会客室", "+////", False),
        ("宿舍1", "++++?", False),
        ("宿舍1", "++++O", False),
    ],
)
def test_empty_room_requires_all_open_slots_to_show_plus(title, symbols, empty):
    image = frame("work")
    _show_slot_centers(image, 182, symbols)
    assert screen.empty_room_card(image, title, 182) is empty


@pytest.mark.parametrize("dorm", [False, True])
def test_two_empty_rooms_confirmed_on_same_overview_frame(staff, dorm):
    if dorm:
        source, target = dorm_one(occupied=False), frame("dorm")
        source_room, room = "dormitory_1", "dormitory_2"
        y, symbols = 420, "+++++"
    else:
        source, _, target = _work_switch_frames()
        source_room, room = "room_1_2", "room_2_2"
        staff._overview.titles[room] = "制造站2"
        y, symbols = 132, "++L//"
    source[751:988, :565] = target[751:988, :565] = frame("orundum")[751:988, :565]
    _show_slot_centers(target, y, symbols)
    staff._overview.room = source_room
    show(staff, source)
    staff.tap = Mock(side_effect=lambda *a, **kw: show(staff, target))

    assert staff._overview.enter(room)
    reading = staff._overview.read(5 if dorm else 2, False)
    assert all(not slot.name for slot in reading.slots)
    staff.tap.assert_called_once_with((720, y + 36), interval=0.4)
    staff.recog.update.assert_not_called()
    staff.enter_room.assert_not_called()


@pytest.mark.parametrize("refresh", ["immediate", "late", "never"])
@pytest.mark.parametrize("symbols", ["+OL//", "??L//"])
def test_work_switch_from_empty_waits_for_new_roster(staff, refresh, symbols):
    source, stale, target = _work_switch_frames()
    source[751:988, :565] = stale[751:988, :565] = frame("orundum")[751:988, :565]
    _show_slot_centers(stale, 132, symbols)
    assert screen.switch_names(source, "制造站1") == set()
    assert screen.switch_names(stale, "制造站2") == set()
    show(staff, source)
    session = staff._overview
    session.room = "room_1_2"
    session.titles["room_2_2"] = "制造站2"
    first = target if refresh == "immediate" else stale
    staff.tap = Mock(side_effect=lambda *a, **kw: show(staff, first))
    if refresh == "late":
        staff.recog.update.side_effect = lambda: show(staff, target)

    assert session.enter("room_2_2") is (refresh != "never")
    staff.tap.assert_called_once()
    if refresh != "never":
        assert [slot.name for slot in session.read(2, True).slots] == ["香草", "调香师"]
        assert staff.recog.update.call_count == int(refresh == "late")
        staff.enter_room.assert_not_called()


@pytest.mark.parametrize("offset", [90, 91, 92])
def test_unrelated_short_name_cannot_bypass_dorm_switch(staff, offset):
    from arknights_mower.utils.character_recognize import OP_SELECT

    s = staff
    source = frame("dorm")
    target = dorm_one(occupied=True)
    target[751:895, 40:239] = frame("records")[751:895, 40:239]
    target[895:985, 40:239] = frame("gold")[751:841, 40:239]
    template = OP_SELECT["寒芒克洛丝"]
    x, y, w, h = cv2.boundingRect(template)
    for image, left in [(source, 0), (target, offset)]:
        field = image[751:793, 40:239]
        field[:] = 199
        text = template[y : y + h, x + left : x + w][:, :141]
        field[10 : 10 + h, 5 : 5 + text.shape[1]][text > 0] = 51
    assert screen.switch_names(source, "宿舍") == {
        "寒芒克洛丝",
        "松果",
        "罗比菈塔",
        "泡普卡",
        "远山",
    }
    s._overview.room = "dormitory_2"
    show(s, source)
    s.tap = Mock(side_effect=lambda *a, **kw: show(s, target))
    s.enter_room.side_effect = RuntimeError("改为进房核对")
    old = s.op_data.get_current_room("dormitory_1", True)
    with pytest.raises(RuntimeError, match="改为进房核对"):
        enter_staffing_room(s, "dormitory_1")
        s.get_agent_from_room("dormitory_1", force_mood=True)
    assert s.op_data.get_current_room("dormitory_1", True) == old


@pytest.mark.parametrize(
    ("title", "panel", "expected"),
    [
        ("办公室", "office_roster", screen.Slot("絮雨", 20, 25628)),
        ("加工站", "workshop_roster", screen.Slot("莱恩哈特", 0)),
    ],
)
def test_short_detail_panel_keeps_the_first_resident(staff, title, panel, expected):
    image = frame("training")
    y = screen.cards(image, "work")["加工站"]
    if title == "办公室":
        image[y + 10 : y + 62, 656:816] = title_samples()[7, :52, :160]
    image[y + 20 : y + 180, 636:645] = 255
    image[454:787, 40:565] = frame(panel)
    assert screen.cards(image, "work")[title] == y
    show(staff, image)
    staff._overview.room = "central"
    enter_staffing_room(staff, "contact" if title == "办公室" else "factory")
    assert staff._overview.read(1, False).slots == (expected,)
    assert staff._overview.room in staff.op_data.overview_rooms
    staff.enter_room.assert_not_called()
    assert not screen.needs_name_refresh(image, title)
    image[553:595, 40:239] = 200
    assert screen.needs_name_refresh(image, title)
    assert screen.read_overview(image, SAMPLED, title, y, 1) is None


def test_delayed_overview_and_tab_do_not_send_map_or_repeated_taps(staff):
    from unittest.mock import call

    button = ((30, 127), (353, 237))
    staff.find.return_value = button
    show(staff, np.zeros((1080, 1920, 3), np.uint8))
    # 每次点击后的第一帧仍是旧画面，下一帧才显示新页面。
    frames = iter([frame("work"), dorm_overview(), frame("dorm")])
    staff.recog.update.side_effect = lambda: show(staff, next(frames))
    staff.tap = Mock()
    enter_staffing_room(staff, "dormitory_2")
    assert staff.tap.call_args_list == [
        call(button, interval=0.5),
        call((1700, 55), interval=0.4),
        call((720, 456), interval=0.4),
    ]
    staff.enter_room.assert_not_called()
    assert staff._overview.read(5, False).slots[0].name == "伊桑"


def test_moving_list_finishes_before_retrying_ignored_tab_tap(staff):
    s = staff
    show(s, frame("work"))
    s._overview.tab = "rest"
    frames = iter([frame("records"), frame("dorm")])
    s.tap = Mock(side_effect=lambda *a, **kw: show(s, next(frames)))
    s.recog.update.side_effect = lambda: show(s, frame("records"))
    assert s._overview._open_tab()
    assert [call.args[0] for call in s.tap.call_args_list] == [(1700, 55)] * 2


@pytest.mark.parametrize("accepted", [True, False])
@pytest.mark.parametrize(
    "old,new,target,x", [("work", "dorm", "rest", 1700), ("dorm", "work", "work", 1450)]
)
def test_ignored_tab_tap_retries_once_on_fresh_stationary_frames(
    staff, accepted, old, new, target, x
):
    show(staff, frame(old))
    staff._overview.tab = target
    staff.recog.update.side_effect = lambda: show(staff, frame(old))

    def switch(point, **kwargs):
        assert point == (x, 55)
        if staff.tap.call_count == 2:
            assert staff.recog.update.called
        show(staff, frame(new if accepted and staff.tap.call_count == 2 else old))

    staff.tap = Mock(side_effect=switch)
    assert staff._overview._open_tab() is accepted
    assert staff.tap.call_count == 2
    staff.enter_room.assert_not_called()


def test_unconfirmed_tab_cannot_authorize_a_second_tap(staff):
    show(staff, frame("work"))
    staff._overview.tab = "rest"
    frames = iter([np.zeros_like(staff.recog.img), frame("work"), frame("dorm")])
    staff.tap = Mock(side_effect=lambda *a, **kw: show(staff, frame("work")))
    staff.recog.update.side_effect = lambda: show(staff, next(frames))
    assert staff._overview._open_tab()
    staff.tap.assert_called_once_with((1700, 55), interval=0.4)


def test_tab_timeout_releases_overview_without_repeat_input(staff, monkeypatch):
    from arknights_mower.solvers import staffing_overview

    show(staff, frame("work"))
    staff._overview.room = "central"
    staff.tap = Mock()
    monkeypatch.setattr(staffing_overview, "monotonic", lambda: 1.0)
    enter_staffing_room(staff, "dormitory_1")
    assert (
        staff.recog.update.call_count
        == staff.performance_profile.transition_attempts - 1
    )
    staff.tap.assert_called_once_with((1700, 55), interval=0.4)
    staff.back.assert_called_once()
    staff.enter_room.assert_called_once_with("dormitory_1")
    assert staff._overview.room is None


def test_scroll_observes_old_frame_and_one_pixel_drift_before_tapping(staff):
    image = dorm_overview()
    show(staff, image)
    staff._overview.room = "dormitory_1"

    def moved(shift):
        img = image.copy()
        img[120 : 1080 - shift, 636:] = image[120 + shift :, 636:]
        img[1080 - shift :, 636:] = 190
        img[1080 - shift : 1098 - shift, 651:660] = 64
        return img

    frames = iter([moved(81), moved(108), moved(109)])
    staff.recog.update.side_effect = lambda: show(staff, next(frames))
    staff.swipe_noinertia = Mock()

    def select(point, **kwargs):
        assert point == (720, 824)
        img = staff.recog.img
        img[808:968, 636:645] = 255
        img[454:509, 40:247] = frame("dorm")[454:509, 40:247]

    staff.tap = Mock(side_effect=select)
    enter_staffing_room(staff, "dormitory_4")
    staff.tap.assert_called_once()
    staff.swipe_noinertia.assert_called_once()
    staff.enter_room.assert_not_called()


@pytest.mark.parametrize("case", ["fresh", "stale", "held", "fading", "other"])
def test_dorm_scroll_uses_adjacent_settled_frame_only(staff, monkeypatch, case):
    from arknights_mower.solvers import staffing_overview

    class Clock(datetime):
        @classmethod
        def now(cls):
            return SAMPLED

    monkeypatch.setattr(staffing_overview, "datetime", Clock)
    image = dorm_overview()
    show(staff, image)
    session = staff._overview
    session.room, session.title, session.tab = "dormitory_4", "宿舍4", "rest"
    first = image.copy()
    first[120:1040, 636:] = image[160:, 636:]
    first[1040:, 636:] = 190
    first[1040:1058, 651:660] = 64
    first[:, :565] = frame("dorm")[:, :565]
    first[847:889, 40:565] = scrolling_row(2 if case == "held" else 1)
    if case == "other":
        first[847:889, 40:239] = next(name_windows("焰狐龙梓兰", 29))
    last = first.copy()
    last[847:889, 40:565] = scrolling_row(3 if case == "fading" else 2)

    def scroll(*args, **kwargs):
        show(staff, first)
        staff.recog.capture_started_at = SAMPLED - timedelta(
            seconds=0.8 if case == "stale" else 0.5
        )

    staff.swipe_noinertia = Mock(side_effect=scroll)
    staff.recog.update.side_effect = lambda: show(staff, last)
    staff.tap = Mock()
    session._wait_selected = Mock(return_value=857)
    if case == "fresh":
        assert session.locate() == 857
        staff.tap.assert_called_once_with((720, 893), interval=0.4)
        staff.recog.update.assert_called_once()
    else:
        assert session.locate() is None
        staff.tap.assert_not_called()


def test_expired_map_capture_cannot_supply_room_coordinates(staff, monkeypatch):
    from arknights_mower.solvers import staffing_overview

    clock = [0.0]
    monkeypatch.setattr(staffing_overview, "monotonic", lambda: clock[0])
    staff.find.return_value = ((30, 127), (353, 237))
    staff.tap = Mock()
    # 第一帧返回前就已超过切页预算。复核时才看见总览，先退出再进房。
    base = np.zeros((1080, 1920, 3), np.uint8)
    images = iter([base, frame("work"), base])

    def capture():
        clock[0] += 10
        show(staff, next(images))

    staff.recog.start = capture
    staff.recog.update.side_effect = staff.recog.clear
    staff.back.side_effect = lambda _: staff.recog.clear()
    actions = Mock()
    actions.attach_mock(staff.back, "back")
    actions.attach_mock(staff.enter_room, "room")
    enter_staffing_room(staff, "central")
    assert [call[0] for call in actions.mock_calls] == ["back", "room"]
    staff.tap.assert_called_once()
    staff.sleep.assert_not_called()


@pytest.mark.parametrize("late_capture", [False, True])
def test_overview_deadline_excludes_new_and_late_frames(
    staff, monkeypatch, late_capture
):
    from arknights_mower.solvers import staffing_overview
    from arknights_mower.utils.performance import PERFORMANCE_PRESETS

    staff._selection_profile_snapshot = PERFORMANCE_PRESETS["medium"]
    staff._overview.tab = "work"
    clock = [0.0]
    starts = []
    monkeypatch.setattr(staffing_overview, "monotonic", lambda: clock[0])
    base = np.zeros((1080, 1920, 3), np.uint8)

    def capture():
        starts.append(clock[0])
        if clock[0] >= (2.0 if late_capture else 2.5):
            clock[0] += 10
            show(staff, frame("work"))
        else:
            show(staff, base)

    def sleep(interval):
        clock[0] += interval
        staff.recog.update()

    staff.recog.start = capture
    staff.recog.update.side_effect = staff.recog.clear
    staff.sleep.side_effect = sleep
    assert not staff._overview._open_tab()
    assert starts == [0.0, 0.5, 1.0, 1.5, 2.0]


@pytest.mark.parametrize(
    "result", ["updated", "stale", "no_blue", "unreadable", "immediate", "offscreen"]
)
def test_dorm_switch_never_writes_two_stale_empty_lists(staff, monkeypatch, result):
    from unittest.mock import call

    from arknights_mower.solvers import staffing_overview

    room = "dormitory_2"
    source = dorm_one(occupied=False)
    source[751:988, :565] = frame("orundum")[751:988, :565]
    show(staff, source)
    staff._overview.room = "dormitory_1"
    old = staff.op_data.get_current_room(room, True)
    assert any(old)
    stale = frame("dorm")
    stale[751:988, :565] = source[751:988, :565]
    # 只有目标白框可用，右侧床位全部遮住。
    stale[420:621, 946:] = 0
    page = np.zeros_like(stale)
    page[134:202, 40:220] = title_samples()[9, :, :180]
    names = ["伊桑", "松果", "罗比菈塔", "泡普卡", "远山"]
    if result == "offscreen":
        # 列表末尾的可见卡都没有蓝框，左侧也显示“点击干员以查看详情”。
        tail = cv2.imread(str(FIXTURES.parent / "selection/tail_held_20261010.jpg"))
        page[202:] = cv2.cvtColor(tail[202:], cv2.COLOR_BGR2RGB)
        cards = staffing_overview.operator_list(page)
        assert cards and all(
            name and staffing_overview.agent_card_selected(page, scope) is False
            for name, scope in cards
        )
    else:
        cards = list(zip(names, range(1, 6))) if result != "unreadable" else []
        monkeypatch.setattr(staffing_overview, "operator_list", lambda img: cards)
        monkeypatch.setattr(
            staffing_overview,
            "agent_card_selected",
            lambda img, i, **kwargs: result != "no_blue",
        )
        monkeypatch.setattr(staffing_overview, "selection_slot", lambda img, i: i)
    staff.scene.return_value = Scene.INFRA_ARRANGE_ORDER
    staff.find.side_effect = lambda key, **kw: key == "confirm_blue"
    staff.back_to_infrastructure = Mock()
    staff.tap = Mock(
        side_effect=lambda point, **kw: show(staff, page if point[0] == 1020 else stale)
    )
    staff.recog.update.side_effect = lambda: (
        show(staff, frame("dorm")) if result == "immediate" else None
    )
    staff.back.side_effect = lambda *a, **kw: show(
        staff, frame("dorm") if result == "updated" else stale
    )
    staff.enter_room.side_effect = RuntimeError("进房复核")
    if result in ("stale", "unreadable", "no_blue", "offscreen"):
        with pytest.raises(RuntimeError, match="进房复核"):
            enter_staffing_room(staff, room)
            staff.get_agent_from_room(room, force_mood=True)
        assert staff.op_data.get_current_room(room, True) == old
    else:
        enter_staffing_room(staff, room)
        rows = staff.get_agent_from_room(room, force_mood=True)
        assert [row["agent"] for row in rows] == names
        staff.enter_room.assert_not_called()
    taps = [call((720, 456), interval=0.4)]
    if result != "immediate":
        taps.append(call((1020, 515), interval=0))
    assert staff.tap.call_args_list == taps
    staff.choose_agent.assert_not_called()
    staff.tap_confirm.assert_not_called()


@pytest.mark.parametrize("empty", [False, True])
def test_already_selected_dorm_confirms_white_border_on_fresh_frame(staff, empty):
    target = frame("dorm")
    if empty:
        target[751:988, :565] = frame("orundum")[751:988, :565]
        _show_slot_centers(target, 420, "+++++")
    show(staff, target)
    staff._overview.room = "central"
    staff.tap = Mock()
    staff.recog.update.side_effect = lambda: show(staff, target.copy())
    enter_staffing_room(staff, "dormitory_2")
    staff.recog.update.assert_called_once()
    staff.tap.assert_not_called()
    staff.enter_room.assert_not_called()


@pytest.mark.parametrize("late", [False, True])
def test_scroll_deadline_allows_two_slow_frames_but_never_renews(
    staff, monkeypatch, late
):
    from arknights_mower.solvers import staffing_overview
    from arknights_mower.utils.performance import PERFORMANCE_PRESETS

    staff._selection_profile_snapshot = PERFORMANCE_PRESETS["xhigh"]
    session = staff._overview
    session.title, session.tab = "办公室", "work"
    clock = [0.0]
    monkeypatch.setattr(staffing_overview, "monotonic", lambda: clock[0])
    times = iter([1.7, 3.5 if late else 1.5])

    def capture():
        clock[0] += next(times)
        show(staff, frame("gold"))

    staff.recog.start = capture
    staff.recog.update.side_effect = staff.recog.clear
    rows, _ = session._after_scroll(screen.cards(frame("work"), "work"))
    assert rows == ({} if late else screen.cards(frame("gold"), "work"))
    staff.recog.update.assert_called_once()


def test_slow_tab_capture_uses_recent_screenshot_cost(staff, monkeypatch):
    from arknights_mower.solvers import staffing_overview
    from arknights_mower.utils.performance import PERFORMANCE_PRESETS

    staff._selection_profile_snapshot = PERFORMANCE_PRESETS["xhigh"]
    staff._overview.tab = "rest"
    show(staff, frame("work"))
    clock = [0.0]
    monkeypatch.setattr(config, "screenshot_avg", 820)
    monkeypatch.setattr(staffing_overview, "monotonic", lambda: clock[0])

    def capture():
        clock[0] += 2.8
        show(staff, dorm_overview())

    staff.recog.start = capture
    staff.tap = Mock(side_effect=lambda *a, **kw: staff.recog.clear())
    assert staff._overview._open_tab()
    staff.tap.assert_called_once_with((1700, 55), interval=0.4)


@pytest.mark.parametrize(
    "switching,product", [(False, "exp3"), (True, "exp3"), (False, "gold")]
)
def test_record_category_confirms_medium_record_from_overview(
    staff, switching, product
):
    del staff.get_agent_from_room
    room = "room_1_2"
    config.conf.product_switching.enable = switching
    staff.op_data.products[room] = product
    staff.op_data.global_plan["default_plan"].products[room] = product
    show(staff, frame("records"))
    staff._overview.room = room
    staff._overview.titles[room] = "制造站1"
    assert staff._overview.enter(room)
    observed = set()
    observation = {}
    rows = staff.get_agent_from_room(
        room, observed_facilities=observed, facility_observation=observation
    )
    assert [row["agent"] for row in rows] == ["砾", "杰西卡", "白面鸮"]
    assert observation["state_summary"] == "产物为中级作战记录"
    assert staff.op_data.facility_states[room]["product"] == "exp3"
    staff.enter_room.assert_not_called()
    assert observed == {room}


def test_missing_templates_never_confirm_a_vacancy_or_product(monkeypatch):
    monkeypatch.setattr(screen, "_label_templates", lambda: {})
    image = frame("orundum")
    assert screen._slot(image[751:793], False) is None
    image = frame("records")
    assert (
        screen.read_overview(
            image,
            SAMPLED,
            "制造站1",
            487,
            3,
            need_product=True,
        )
        is None
    )


def right_room(room):
    # 每间只保留总览的左栏文字、设施名称、等级和选人页标题。
    index = ("meeting", "recycle", "factory", "train").index(room)
    samples = frame("right_panels")
    panel = samples[299 * index : 299 * (index + 1)]
    image = frame("training")
    image[120:, 630:850] = 210
    image[490:691, 630:850] = 50
    image[490:691, 636:645] = 255
    image[500:552, 630:850] = panel[:52, 257:477]
    image[454:509, 40:247] = panel[:55, 40:247]
    top = 751 if room == "recycle" else 553
    image[top : top + 240, :565] = panel[59:]
    page = np.zeros_like(image)
    page[134:202, 40:220] = samples[-272:].reshape(4, 68, 565, 3)[index, :, 40:220]
    return image, page


def idle_map():
    image = np.zeros((1080, 1920, 3), np.uint8)
    image[711:845, 1772:] = frame("right_panels")[-272:-138, 280:428]
    return image


@pytest.mark.parametrize(
    "room, names, moods",
    [
        ("meeting", ["信仰搅拌机", "跃跃"], [19, 19]),
        ("recycle", ["国度", "旅骨"], [20, 17]),
        ("factory", ["特克诺"], [24]),
        ("train", ["桃金娘", "褐果"], [24, 24]),
    ],
)
def test_right_room_observation(staff, room, names, moods):
    s = staff
    image, page = right_room(room)
    show(s, image)
    s._overview.room = "central"
    assert s._overview.enter(room)
    assert screen.selection_title(page) == s._overview.title
    del s.get_agent_from_room
    s.leifeng_mode = False
    s.clue_count = 6
    s.read_screen = Mock(side_effect=AssertionError("总览不能读房内线索数"))
    s.defer_backup_plan_until_mood_read = True
    result = s.get_agent_from_room(room, force_mood=True)
    assert s.op_data.get_current_room(room, True) == names
    assert [r["mood"] for r in result] == moods
    assert all("time" not in r for r in result)
    if room == "recycle":
        assert set(s._initial_overview_moods) == set(names)
    assert s.clue_count == 6
    s.enter_room.assert_not_called()
    s.turn_on_room_detail.assert_not_called()


@pytest.mark.parametrize("fresh", [True, False])
def test_overview_rechecks_frame_older_than_mood_model(staff, fresh):
    s = staff
    room = "meeting"
    image, _ = right_room(room)
    show(s, image)
    s._overview.room = "central"
    assert s._overview.enter(room)
    del s.get_agent_from_room
    model = s.op_data.mood_model
    names = ["信仰搅拌机", "跃跃"]
    for name in names:
        model.observe(name, 3, SAMPLED)
    model.advance(SAMPLED + timedelta(seconds=1))
    later = SAMPLED + timedelta(seconds=2)

    def refresh():
        if fresh:
            show(s, image)
            s.recog.capture_started_at = later

    s.recog.update.side_effect = refresh
    if fresh:
        rows = s.get_agent_from_room(room, force_mood=True)
        assert [r["agent"] for r in rows] == names
        for name in names:
            assert model.observed[name] == s.op_data.operators[name].time_stamp == later
            assert model.moods[name] == s.op_data.operators[name].mood == 19
    else:
        with pytest.raises(RecognizeError, match="总览截图早于"):
            s.get_agent_from_room(room, force_mood=True)
        assert room not in s.op_data.room_observations
        assert all(model.observed[name] == SAMPLED for name in names)
        assert all(s.op_data.operators[name].current_room != room for name in names)
    s.recog.update.assert_called_once_with()
    s.enter_room.assert_not_called()


def test_empty_second_recycling_slot_requires_unlocked_position():
    image, _ = right_room("recycle")
    image[799:841, :565] = image[847:889, :565]
    assert (
        screen.read_overview(image, SAMPLED, "回收站", 490, 2).slots[1] == screen.Slot()
    )
    image[500:552, 805:850] = 50
    assert screen.read_overview(image, SAMPLED, "回收站", 490, 2) is None
    assert (
        screen.read_overview(image, SAMPLED, "回收站", 490, 1).slots[0].name == "国度"
    )


def test_blank_clock_does_not_replace_unknown_digits():
    image, _ = right_room("factory")
    image[553:595, 430:565] = 200
    assert screen.read_overview(image, SAMPLED, "加工站", 490, 1) is None
    image, _ = right_room("meeting")
    factory, _ = right_room("factory")
    image[553:595, 430:565] = factory[553:595, 430:565]
    reading = screen.read_overview(image, SAMPLED, "会客室", 490, 2)
    assert reading.slots[0].mood == 19
    assert reading.slots[0].seconds is None


@pytest.fixture
def occupied_training(staff):
    from arknights_mower.solvers.mastery_reader import RoomState
    from arknights_mower.utils.operators import Operator

    s = staff
    del s.get_agent_from_room
    config.conf.enable_crafting = config.conf.enable_mastery = True
    s.train_room_state = RoomState(
        "empty",
        support_slot="桃金娘",
        train_slot="褐果",
        slots_read=True,
        slots_reliable=True,
    )
    s._train_mastery_active = Mock(return_value=False)
    for index, name in enumerate(("桃金娘", "褐果")):
        s.op_data.add(Operator(name, ""))
        op = s.op_data.operators[name]
        op._current_room, op.current_index = "train", index
    s.op_data.operators["褐果"].mood = 3
    s._overview.room = "contact"
    show(s, right_room("train")[0])
    return s


@pytest.mark.parametrize("mastery", [True, False])
@pytest.mark.parametrize(
    "targets", [["桃金娘", "褐果"], ["Current", "褐果"], ["桃金娘", "Free"]]
)
@pytest.mark.parametrize("rescue", [False, True])
def test_matching_training_slots_reuse_one_overview_read(
    occupied_training, mastery, targets, monkeypatch, rescue
):
    from arknights_mower.solvers import mastery_reader

    s = occupied_training
    config.conf.enable_mastery = mastery
    if rescue:
        s.task = SchedulerTask()
        s.task.emergency_staffing = True
        s.emergency_state = {"phase": "staffing"}
        show(s, idle_training_frame())
    s.task.plan = {"train": targets.copy()}
    s._read_arrangement_order_times = Mock()
    s.recog.update.side_effect = lambda: setattr(
        s.recog, "capture_started_at", datetime.now()
    )
    s._overview.training_idle = Mock(side_effect=AssertionError("重复检查地图"))
    s._overview._read_selected = Mock(wraps=s._overview._read_selected)
    s._overview.leave = Mock()
    s.choose_train = Mock()
    monkeypatch.setattr(
        mastery_reader, "read_room_state", Mock(side_effect=AssertionError("重复进房"))
    )
    assert s.agent_arrange(s.task.plan) is not False
    assert not s.task.plan
    assert s.op_data.get_current_room("train", True) == ["桃金娘", "褐果"]
    assert s.op_data.operators["褐果"].mood == 24
    s._overview._read_selected.assert_called_once_with(2, False)
    s._overview.leave.assert_not_called()  # 外层调度器接手当前页。
    s.enter_room.assert_not_called()
    s.choose_train.assert_not_called()
    s.tap_confirm.assert_not_called()


@pytest.mark.parametrize("switched", [False, True])
def test_moving_training_occupant_to_another_room_still_reads_source(
    occupied_training, monkeypatch, switched
):
    from arknights_mower.solvers import mastery_reader
    from arknights_mower.utils.csleep import MowerExit

    s = occupied_training
    s.task.plan = {"train": ["Current", "褐果"], "central": ["桃金娘"]}
    s.task.product_switched_before_arrangement = switched
    s._overview.room = None
    s.back_to_infrastructure = Mock()
    read = Mock(side_effect=MowerExit())
    monkeypatch.setattr(mastery_reader, "read_room_state", read)
    with pytest.raises(MowerExit):
        s.agent_arrange(s.task.plan)
    read.assert_called_once_with(s)
    assert s.back_to_infrastructure.call_count == int(switched)
    s.tap_confirm.assert_not_called()


@pytest.mark.parametrize("mastery", [True, False])
def test_training_change_checks_map_before_selection(occupied_training, mastery):
    s = occupied_training
    config.conf.enable_mastery = mastery
    s._overview.training_idle = Mock(return_value=False)
    s._overview.read = Mock(side_effect=AssertionError("不能以名单代替空闲检查"))
    enter_staffing_room(s, "train", training_plan=["Current", "余"])
    s._overview.training_idle.assert_called_once_with()
    s.enter_room.assert_called_once_with("train")
    s.tap_confirm.assert_not_called()


@pytest.mark.parametrize("changed", ["support", "trainee", "unreadable", "protected"])
def test_training_overview_never_authorizes_a_change(occupied_training, changed):
    s = occupied_training
    image = right_room("train")[0]
    if changed == "protected":
        s.train_room_state.protected = True
    elif changed == "unreadable":
        image[553:595, 40:239] = 0
    else:
        top = 553 if changed == "support" else 601
        image[top : top + 42, 40:239] = right_room("factory")[0][553:595, 40:239]
    show(s, image)
    s._overview.training_idle = Mock(return_value=False)
    assert enter_staffing_room(s, "train", training_plan=["桃金娘", "褐果"]) is None
    s.enter_room.assert_called_once_with("train")
    assert s._overview.room is None
    s.tap_confirm.assert_not_called()


@pytest.mark.parametrize("missing", ["title", "idle", "protected", "changed", "none"])
def test_training_uses_only_confirmed_idle_roster(occupied_training, missing):
    s = occupied_training
    s._overview.room = None
    image = idle_map()
    if missing == "title":
        image[722:766, 1772:] = 0
    if missing == "idle":
        image[766:840, 1772:] = 0
    show(s, image)
    s.train_room_state.protected = missing == "protected"
    target, _ = right_room("train")
    if missing == "changed":
        target[553:595, 40:239] = right_room("factory")[0][553:595, 40:239]
    s.find = Mock(
        side_effect=lambda key: (180, 180) if key == "infra_overview" else None
    )
    s.tap = Mock(side_effect=lambda *a, **kw: show(s, target))
    enter_staffing_room(s, "train", training_plan=["Current", "余"])
    if missing == "none":
        assert s._overview.room == "train"
        s.enter_room.assert_not_called()
    else:
        assert s._overview.room is None
        s.enter_room.assert_called_once_with("train")
    s.tap_confirm.assert_not_called()


@pytest.mark.parametrize("rescue", [False, True])
@pytest.mark.parametrize("slot", [0, 1])
def test_training_shift_selects_and_verifies_each_physical_slot(staff, slot, rescue):
    from arknights_mower.tests.training_selection_identity_tests import selection_frame

    s = staff
    del s.get_agent_from_room
    before, page = right_room("train")
    if rescue:
        s.task = SchedulerTask()
        s.task.emergency_staffing = True
        s.emergency_state = {"phase": "staffing"}
        before = idle_training_frame()
    after = before.copy()
    top = 553 + 48 * slot
    after[top : top + 42, 40:239] = right_room("factory")[0][553:595, 40:239]
    selection = selection_frame("trainee_open" if slot else "support_open")
    if not slot:
        selection[134:202, 40:220] = page[134:202, 40:220]
    show(s, idle_map())
    targets = ["Current", "Current"]
    targets[slot] = "特克诺"
    s.task.plan = {"train": targets}
    s.choose_train_ope = Mock()
    s.scene.side_effect = lambda: (
        Scene.INFRA_MAIN
        if s.recog.img is start
        else Scene.INFRA_ARRANGE_ORDER
        if s.recog.img is selection
        else Scene.INFRA_ARRANGE
    )
    start = s.recog.img

    def tap(point, **kwargs):
        if point == (180, 180):
            show(s, before)
        else:
            assert point == (1188 if slot else 1020, 585)
            show(s, selection)

    s.tap = Mock(side_effect=tap)
    s.find.side_effect = lambda key, **kwargs: (
        (180, 180) if key == "infra_overview" else s.recog.find(key, **kwargs)
    )
    s.tap_confirm.side_effect = lambda *args, **kw: show(s, after)
    s.agent_arrange_room({}, "train", s.task.plan)
    assert (s.choose_agent.call_count, s.choose_train_ope.call_count) == (
        1 - slot,
        slot,
    )
    s.tap_confirm.assert_called_once_with("train", training_slot=slot)
    assert s.op_data.get_current_room("train", True) == (
        ["桃金娘", "特克诺"] if slot else ["特克诺", "褐果"]
    )
    s.enter_room.assert_not_called()
    s.turn_on_room_detail.assert_not_called()


def test_training_submission_still_requires_fresh_occupant(staff):
    from arknights_mower.solvers.base_schedule import TrainingSubmissionUnconfirmed

    s = staff
    del s.get_agent_from_room
    show(s, right_room("train")[0])
    s._overview.room = "train"
    assert s._overview.enter("train")
    s.selection_transition_timing = Mock(return_value=(0.05, 2))
    with pytest.raises(TrainingSubmissionUnconfirmed):
        s.get_agent_from_room("train", submitted_training_slot=(1, "余"))
    assert s.op_data.get_current_room("train", True) == ["", ""]
    s.tap_confirm.assert_not_called()


@pytest.mark.parametrize(
    "case", ["ok", "wrong_room", "timeout", "expired", "cancel", "device"]
)
def test_card_scan_opens_overview_and_clears_the_selected_room(
    staff, monkeypatch, case
):
    from arknights_mower.solvers import base_schedule
    from arknights_mower.solvers.base_mixin import AgentSelectionNotReady
    from arknights_mower.utils.csleep import MowerExit
    from arknights_mower.utils.device.recovery import DeviceRecoveryError

    s = staff
    before, page = right_room("factory")
    wrong = right_room("meeting")[1]
    show(s, idle_map())
    now = 0
    monkeypatch.setattr(base_schedule, "monotonic", lambda: now)
    s.scene.side_effect = lambda: (
        Scene.INFRA_ARRANGE_ORDER
        if s.recog.img is page or s.recog.img is wrong
        else Scene.INFRA_MAIN
    )
    s.find.side_effect = lambda key, **kw: {
        "infra_overview": (181, 186),
        "confirm_blue": True,
    }.get(key)

    def tap(point, **kw):
        nonlocal now
        if point == (181, 186):
            show(s, before)
            return
        if case == "expired":
            now = 46
        if case == "timeout":
            raise AgentSelectionNotReady()
        if case == "cancel":
            raise MowerExit()
        if case == "device":
            raise DeviceRecoveryError()
        show(s, page if case == "ok" else wrong)

    s.tap = Mock(side_effect=tap)
    cleared = []
    s.clear_agent_selection = Mock(
        side_effect=lambda room: cleared.append((room, s.recog.img is page))
    )
    s.agent_station_filter = Mock(return_value="全部")
    s.wait_for_agent_page = Mock(return_value=[])
    s.back_to_infrastructure = Mock(side_effect=lambda: show(s, idle_map()))
    s.enter_room.side_effect = lambda *a, **kw: show(s, page)
    if case in ("cancel", "device"):
        with pytest.raises(MowerExit if case == "cancel" else DeviceRecoveryError):
            s._scan_card_moods(initial=True, workshop=True)
    else:
        s._scan_card_moods(initial=True, workshop=True)
    assert [call.args[0] for call in s.tap.call_args_list] == [(181, 186), (1020, 585)]
    if case in ("wrong_room", "timeout"):
        s.enter_room.assert_called_once_with("factory", max_attempts=1)
    else:
        s.enter_room.assert_not_called()
    if case in ("ok", "wrong_room", "timeout"):
        assert cleared == [("factory", True)]
        s.wait_for_agent_page.assert_called()
    else:
        assert not cleared
        s.wait_for_agent_page.assert_not_called()
    s.tap_confirm.assert_not_called()


@pytest.mark.parametrize("emergency", [False, True])
@pytest.mark.parametrize("calculated", [False, True])
def test_startup_card_scan_stays_in_last_dorm(staff, emergency, calculated):
    config.conf.test_mood_calculation = calculated
    s = staff
    s._overview = None
    room = "dormitory_2"
    s._initial_mood_refresh_rooms = {room}
    s.op_data.plan[room] = [Room("Free", "", [])] * 5
    if calculated:
        s._initial_overview_moods = {}
    s._emergency_operation_fits = Mock(return_value=True)
    s._read_room_mood = Mock()
    show(s, idle_map())
    page = np.zeros_like(s.recog.img)
    page[134:202, 40:220] = title_samples()[9, :, :180]
    s.scene.side_effect = lambda: (
        Scene.INFRA_ARRANGE_ORDER if s.recog.img is page else Scene.INFRA_MAIN
    )
    s.find.side_effect = lambda key, **kw: {
        "infra_overview": (181, 186),
        "confirm_blue": True,
    }.get(key)
    dorm = frame("dorm")
    if emergency:
        dorm[444:448, 946:1095] = (239, 114, 32)
        dorm[448:560, 946:950] = (239, 114, 32)
    taps = {(181, 186): dorm, (1188 if emergency else 1020, 515): page}
    s.tap = Mock(side_effect=lambda point, **kw: show(s, taps[point]))
    s.clear_agent_selection = Mock()
    s.agent_station_filter = Mock(return_value="全部")
    s.wait_for_agent_page = Mock(return_value=[])
    s.back_to_infrastructure = Mock(side_effect=lambda: show(s, idle_map()))
    assert s._read_startup_moods(emergency=emergency)
    assert [call.args[0] for call in s.tap.call_args_list] == list(taps)
    s.clear_agent_selection.assert_called_once_with(room)
    s.agent_station_filter.assert_any_call("全部" if calculated else "未进驻")
    s.switch_arrange_order.assert_called_once_with("心情", room, True, refresh=False)
    s.enter_room.assert_not_called()
    s.tap_confirm.assert_not_called()
    assert s._overview is None


@pytest.mark.parametrize("seconds", [None, 0, 1, 2, 3601])
def test_full_dorm_after_selection_accepts_only_last_second(
    staff, monkeypatch, seconds
):
    s = staff
    room = "dormitory_2"
    show(s, frame("dorm"))
    s._overview.room = room
    assert s._overview.enter(room)
    mock_overview_mood(monkeypatch, 24, seconds)
    s.recog.img[847:889, 239:565] = 0
    result = s._overview.read(5, False)
    if seconds == 1:
        assert result.slots[2] == screen.Slot("罗比菈塔", 24)
        s.enter_room.assert_not_called()
    else:
        assert result is None
        s.enter_room.assert_called_once_with(room)


@pytest.mark.parametrize("mood", [1, 11, 24])
def test_work_dashes_keep_roster_but_do_not_invent_deadline(staff, monkeypatch, mood):
    del staff.get_agent_from_room
    room = "room_1_2"
    image = frame("records")
    image[847:889, 239:362] = 0
    mock_overview_mood(monkeypatch, mood, None)
    show(staff, image)
    staff._overview.room = room
    staff._overview.titles[room] = "制造站1"
    assert staff._overview.enter(room)
    rows = staff.get_agent_from_room(room, force_mood=True)
    assert rows[2]["mood"] == mood and "time" not in rows[2]
    staff.enter_room.assert_not_called()
    staff.enter_room.side_effect = RecognizeError("进房核对期限")
    with pytest.raises(RecognizeError, match="进房核对期限"):
        staff.get_agent_from_room(room, read_time_index=[2], force_mood=True)
    staff.enter_room.assert_called_once_with(room)


@pytest.mark.parametrize("result", ["updated", "stale", "wrong_room", "readback"])
def test_late_capture_can_confirm_switch_without_another_tap(
    staff, monkeypatch, result
):
    from arknights_mower.solvers import staffing_overview

    session = staff._overview
    session.title, session.tab = "制造站2", "work"
    source, stale, target = _work_switch_frames()
    before = screen.switch_names(source, "制造站1")
    clock = [0.0]
    monkeypatch.setattr(staffing_overview, "monotonic", lambda: clock[0])

    def capture():
        assert clock[0] == 0
        clock[0] = 15
        show(
            staff,
            {"updated": target, "stale": stale, "readback": frame("dorm")}.get(
                result, source
            ),
        )

    staff.recog.start = capture
    staff.tap = Mock()
    if result == "readback":
        session.title, session.tab = "宿舍1", "rest"
        assert session._wait_selected(readback=True) is None
    else:
        assert session._wait_selected(before) == (132 if result == "updated" else None)
    staff.tap.assert_not_called()
    staff.recog.update.assert_not_called()


def test_empty_dorm_verification_cannot_start_after_matching_deadline(
    staff, monkeypatch
):
    from arknights_mower.solvers import staffing_overview

    session = staff._overview
    session.title, session.tab = "宿舍2", "rest"
    img = frame("dorm")
    clock = [0.0]
    monkeypatch.setattr(staffing_overview, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        session, "_transition_observations", lambda **kw: iter([(img, 5.0), (img, 5.0)])
    )
    monkeypatch.setattr(staffing_overview, "switch_names", lambda *a: set())

    def empty(*args):
        clock[0] += 2.55
        return False

    monkeypatch.setattr(staffing_overview, "empty_room_card", empty)
    session._verify_dorm_switch = Mock(return_value=420)
    assert session._wait_selected(set()) is None
    session._verify_dorm_switch.assert_not_called()


def test_dorm_switch_allows_slow_roster_after_border_change(staff, monkeypatch):
    from arknights_mower.solvers import staffing_overview
    from arknights_mower.utils.performance import PERFORMANCE_PRESETS

    staff._selection_profile_snapshot = PERFORMANCE_PRESETS["xhigh"]
    session = staff._overview
    session.title, session.tab = "宿舍2", "rest"
    clock = [0.0]
    monkeypatch.setattr(staffing_overview, "monotonic", lambda: clock[0])
    monkeypatch.setattr(config, "screenshot_avg", 600)

    def capture():
        clock[0] += 2.2
        img = frame("dorm")
        if clock[0] < 3:
            img[751:793, 40:239] = frame("shining_name")
        show(staff, img)

    staff.recog.start = capture
    staff.recog.update.side_effect = staff.recog.clear
    assert session._wait_selected({"闪灵"}) == 420
    assert clock[0] == 4.4


@pytest.mark.parametrize("accepted", [True, False])
def test_ignored_overview_scroll_retries_once_before_leaving(staff, accepted):
    show(staff, frame("work"))
    staff._overview.room = "central"
    room = "room_2_2"
    staff._overview.titles[room] = "制造站2"

    def swipe(*args, **kwargs):
        if accepted and staff.swipe_noinertia.call_count == 2:
            show(staff, frame("gold"))

    staff.swipe_noinertia = Mock(side_effect=swipe)
    staff.tap = Mock()
    assert staff._overview.enter(room) is accepted
    assert staff.swipe_noinertia.call_count == 2
    first, retry = staff.swipe_noinertia.call_args_list
    assert retry.args == first.args
    assert not first.kwargs.get("retry", False)
    assert retry.kwargs["retry"]
    staff.tap.assert_not_called()


@pytest.mark.parametrize("mode", ["xhigh", "high", "medium", "low", "auto"])
@pytest.mark.parametrize(
    "source,destination,title,direction",
    [
        ("work", "gold", "制造站2", -1),
        ("gold", "records", "制造站1", 1),
        ("training", "trade", "贸易站2", 1),
    ],
)
def test_work_scroll_reaches_target_without_skipping_a_card(
    staff, source, destination, title, direction, mode
):
    config.conf.performance_mode = mode
    show(staff, frame(source))
    session = staff._overview
    session.title, session.tab = title, "work"
    previous = screen.cards(staff.recog.img, "work")
    target = frame(destination)
    staff.tap = Mock()
    staff.swipe_noinertia = Mock(side_effect=lambda *a, **kw: show(staff, target))
    assert session.locate() == screen.cards(target, "work")[title]
    staff.tap.assert_not_called()
    staff.swipe_noinertia.assert_called_once()
    start, movement = staff.swipe_noinertia.call_args.args
    assert movement[0] == 0
    assert 460 < movement[1] * direction <= 720
    assert all(160 <= y <= 940 for y in (start[1], start[1] + movement[1]))
    # 相邻设施顶沿最少间隔 238 像素。最靠近屏外的下一张卡应能完整显示。
    edge = min(previous.values()) if direction > 0 else max(previous.values())
    adjacent = edge - 238 * direction + movement[1]
    assert 120 <= adjacent and adjacent + 204 < 1080
    assert staff.swipe_noinertia.call_args.kwargs["interval"] == 0.35


def test_work_scroll_uses_shorter_correction_after_overshoot(staff):
    show(staff, frame("work"))
    session = staff._overview
    session.title, session.tab = "制造站2", "work"
    # 首次滑过目标，反向时不再跨过一整屏。
    past = frame("training")
    pages = iter((past, frame("gold")))
    staff.swipe_noinertia = Mock(side_effect=lambda *a, **kw: show(staff, next(pages)))
    staff.tap = Mock()
    assert session.locate() == 132
    assert [call.args[1][1] for call in staff.swipe_noinertia.call_args_list] == [
        -720,
        460,
    ]
    staff.tap.assert_not_called()


def test_work_scroll_follows_actual_position_after_short_drag(staff):
    show(staff, frame("work"))
    session = staff._overview
    session.title, session.tab = "贸易站2", "work"
    # 首次只滑出一部分，制造站 2 顶沿停在 665。第二次应按新位置缩短距离。
    partial = frame("records")
    partial[120:1020, 630:] = partial[180:1080, 630:].copy()
    partial[1020:, 630:] = 190
    assert screen.cards(partial, "work")["制造站2"] == 665
    pages = iter((partial, frame("trade")))
    staff.swipe_noinertia = Mock(side_effect=lambda *a, **kw: show(staff, next(pages)))
    staff.tap = Mock()
    assert session.locate() == 767
    first, second = staff.swipe_noinertia.call_args_list
    assert first.args[1][1] < second.args[1][1] < -460
    staff.tap.assert_not_called()


@pytest.mark.parametrize("mode", ["xhigh", "high", "medium", "low"])
@pytest.mark.parametrize(
    "sample,room,title,agent",
    [
        ("dorm", "dormitory_2", "宿舍2", "伊桑"),
        ("gold", "room_2_2", "制造站2", "香草"),
    ],
)
@pytest.mark.parametrize("cards_delayed", [False, True])
def test_overview_read_waits_for_same_room_border(
    staff, monkeypatch, mode, sample, room, title, agent, cards_delayed
):
    from arknights_mower.solvers import staffing_overview
    from arknights_mower.utils.performance import PERFORMANCE_PRESETS

    profile = PERFORMANCE_PRESETS[mode]
    staff._selection_profile_snapshot = profile
    session = staff._overview
    session.room, session.title = room, title
    ready = frame(sample)
    session.tab = screen.overview_tab(ready)
    y = screen.cards(ready, session.tab)[title]
    faded = ready.copy()
    faded[y + 20 : y + 180, 636:645] = 222
    initial = faded.copy()
    if cards_delayed:
        initial[120:, 636:] = 190
    show(staff, initial)
    staff.tap = Mock()
    monkeypatch.setattr(staffing_overview, "monotonic", lambda: 0)
    frames = iter([faded, ready])
    staff.recog.update.side_effect = lambda: show(staff, next(frames, ready))
    result = session.read(5, False)
    assert result.slots[0].name == agent
    assert [c.args[0] for c in staff.sleep.call_args_list] == [
        profile.poll_interval
    ] * 2
    # 白框已就绪，直接复用当前帧。
    assert session.read(5, False) == result
    assert staff.recog.update.call_count == 2
    staff.tap.assert_not_called()
    staff.enter_room.assert_not_called()


@pytest.mark.parametrize("delayed", [False, True])
def test_readback_from_other_dorm_still_waits_for_new_residents(staff, delayed):
    session = staff._overview
    session.room, session.title, session.tab = "dormitory_1", "宿舍1", "rest"
    other = frame("dorm")
    initial = other.copy()
    if delayed:
        initial[440:600, 636:645] = 222
    show(staff, initial)
    stale = dorm_one(occupied=True)
    ready = stale.copy()
    ready[751:895, 40:239] = frame("records")[751:895, 40:239]
    ready[895:985, 40:239] = frame("gold")[751:841, 40:239]

    # 另一间的白框亮起后才允许点目标。白框切换后，左栏仍有一帧旧名单。
    def tap(point, **kwargs):
        assert screen.selected(staff.recog.img, "宿舍2", 420)
        assert point == (720, 218)
        show(staff, stale)

    staff.tap = Mock(side_effect=tap)
    frames = iter([stale, ready])
    staff.recog.update.side_effect = lambda: show(
        staff, next(frames, ready) if staff.tap.called else other
    )
    assert session.read(5, False).slots[0].name == "砾"
    staff.tap.assert_called_once()
    staff.enter_room.assert_not_called()


@pytest.mark.parametrize("recovered", [True, False])
def test_late_other_dorm_waits_one_frame_for_faded_name(staff, recovered):
    session = staff._overview
    session.room, session.title, session.tab = "dormitory_1", "宿舍1", "rest"
    other = frame("dorm")
    blank = other.copy()
    blank[751:793, 40:239] = 200
    initial = blank.copy()
    initial[440:600, 636:645] = 222
    show(staff, initial)
    target = dorm_one(occupied=True)
    target[751:895, 40:239] = frame("records")[751:895, 40:239]
    target[895:985, 40:239] = frame("gold")[751:841, 40:239]
    frames = iter([blank, other if recovered else blank, target])
    staff.recog.update.side_effect = lambda: show(staff, next(frames))
    staff.tap = Mock()
    result = session.read(5, False)
    if recovered:
        assert result.slots[0].name == "砾"
        staff.tap.assert_called_once_with((720, 218), interval=0)
        staff.enter_room.assert_not_called()
    else:
        assert result is None
        staff.tap.assert_not_called()
        staff.enter_room.assert_called_once_with("dormitory_1")


@pytest.mark.parametrize("limit", ["attempts", "deadline"])
def test_late_other_dorm_needs_time_for_readback(staff, monkeypatch, limit):
    from arknights_mower.solvers import staffing_overview
    from arknights_mower.utils.performance import PERFORMANCE_PRESETS

    profile = PERFORMANCE_PRESETS["high"]
    staff._selection_profile_snapshot = profile
    monkeypatch.setattr(config, "screenshot_avg", 0)
    clock = [0.0]
    monkeypatch.setattr(staffing_overview, "monotonic", lambda: clock[0])
    other = frame("dorm")
    initial = other.copy()
    initial[440:600, 636:645] = 222
    show(staff, initial)
    session = staff._overview
    session.room, session.title, session.tab = "dormitory_1", "宿舍1", "rest"

    def advance():
        if limit == "deadline":
            clock[0] = profile.transition_timeout - profile.poll_interval / 2
        elif staff.recog.update.call_count < profile.transition_attempts - 1:
            return
        show(staff, other)

    staff.tap = Mock()
    staff.recog.update.side_effect = advance
    assert session.read(5, False) is None
    assert staff.recog.update.call_count == (
        1 if limit == "deadline" else profile.transition_attempts - 1
    )
    staff.tap.assert_not_called()
    staff.enter_room.assert_called_once_with("dormitory_1")


def test_missing_border_never_authorizes_same_room_read(staff, monkeypatch):
    from arknights_mower.solvers import staffing_overview

    session = staff._overview
    session.room, session.title, session.tab = "dormitory_2", "宿舍2", "rest"
    image = frame("dorm")
    image[440:600, 636:645] = 222
    show(staff, image)
    staff.tap = Mock()
    monkeypatch.setattr(staffing_overview, "monotonic", lambda: 0)
    staff.back.side_effect = lambda *a, **kw: show(staff, np.zeros_like(image))
    assert session.read(5, False) is None
    assert (
        staff.recog.update.call_count
        == staff.performance_profile.transition_attempts - 1
    )
    staff.tap.assert_not_called()
    staff.enter_room.assert_called_once_with("dormitory_2")


@pytest.mark.parametrize(
    "room,slot", [("dormitory_2", None), ("room_1_2", None), ("train", 0), ("train", 1)]
)
@pytest.mark.parametrize(
    "state", ["fading", "retry", "returned", "popup", "wrong_role"]
)
def test_overview_confirmation_follows_current_page(staff, room, slot, state):
    from arknights_mower.tests.training_selection_identity_tests import selection_frame

    del staff.tap_confirm
    session = staff._overview
    session.room = room
    session.title, overview, count = {
        "train": ("训练室", right_room("train")[0], 2),
        "room_1_2": ("制造站1", frame("records"), 3),
        "dormitory_2": ("宿舍2", frame("dorm"), 5),
    }[room]
    session.tab = "rest" if room == "dormitory_2" else "work"
    staff.task.mood_physical_started = True
    button = "confirm_train" if slot == 1 else "confirm_blue"
    selection = selection_frame("trainee_open" if slot == 1 else "support_open")
    # 普通模板连续两帧命中。只有确认按钮仍静止且岗位一致时才补点。
    transition = {
        "fading": selection_frame("blurred"),
        "retry": selection,
        "returned": overview,
        "popup": selection_frame("popup"),
        "wrong_role": selection_frame("support_open" if slot == 1 else "trainee_open"),
    }[state]
    frames = iter([selection, transition, transition, overview])

    def advance(*args, **kwargs):
        show(staff, next(frames, overview))

    def find(key, **kwargs):
        if state == "wrong_role" and staff.recog.img is transition:
            return (1653, 1015) if key in ("confirm_blue", "confirm_train") else None
        if (
            key == "arrange_confirm"
            and state == "popup"
            and staff.recog.img is transition
        ):
            return (1280, 1070)
        if key == button and (staff.recog.img is not overview or state == "returned"):
            return (1653, 1015)
        return None

    staff.recog.update.side_effect = advance
    staff.tap = Mock(side_effect=advance)
    staff.find.side_effect = find
    clicked = staff.tap_confirm(room, training_slot=slot)
    assert clicked and staff.recog.img is overview
    assert staff.tap.call_count == 1 + int(state in ("retry", "popup"))
    if state == "popup":
        assert staff.tap.call_args.args[0] == (1280, 1070)
    if state == "returned":
        staff.sleep.assert_not_called()
    assert session.read(count, False)
    staff.enter_room.assert_not_called()
    staff.back.assert_not_called()


@pytest.mark.parametrize("delay", [0, 1, 3, None])
def test_overview_waits_for_return_after_secondary_confirmation(staff, delay):
    s = staff
    del s.tap_confirm
    room = "dormitory_2"
    s._overview.room = room
    s._overview.tab = "rest"
    s._overview.title = "宿舍2"
    overview = frame("dorm")
    selection = np.zeros_like(overview)
    frames = iter(
        ["confirm_blue", "arrange_confirm"]
        + ["confirm_blue"] * (delay if delay is not None else 12)
    )

    def advance():
        nonlocal button
        button = next(frames, None)
        show(s, selection if button else overview)

    button = None
    s.recog.update.side_effect = advance
    clicks = []

    def tap(pos, **kw):
        clicks.append(datetime.now())
        advance()

    s.tap = Mock(side_effect=tap)
    s.find.side_effect = lambda key, **kw: (1653, 1015) if key == button else None
    s.task.mood_physical_started = True
    if delay is None:
        with pytest.raises(RecognizeError):
            s.tap_confirm(room)
    else:
        clicked_at = s.tap_confirm(room)
        assert clicks[0] <= clicked_at <= clicks[1]
        assert s._overview.read(5, False).slots[0].name == "伊桑"
        assert s.sleep.call_count == delay
    assert [c.args[0] for c in s.tap.call_args_list] == [(1653, 1015), (1280, 1070)]
    s.enter_room.assert_not_called()


@pytest.mark.parametrize(
    "lower,peers,rate,expected",
    [
        (0, (33459, 33459), 0.65, 1),
        (1, (33459, 33459), 0.65, 1.625),
        (1, (6000, 7200), 0.65, 1.625),
        (1, (7200, 33459), 0.65, 1.625),
        (1, (7200, 9000), 0.65, None),
        (0, (9000, 33459), 0.65, 1),
        (1, (9000, 33459), 0.65, None),
        (1, (33459, 33459), None, None),
        (1, (33459, 33459), 0.9, None),
    ],
)
def test_exhaust_shift_checks_other_timers_and_mood_range(
    work_layout, monkeypatch, lower, peers, rate, expected
):
    from arknights_mower.utils.operators import Operator

    s = work_layout
    room = "room_1_2"
    names = ["砾", "杰西卡", "白面鸮"]
    s.op_data.plan[room] = [Room(n, "", [], facility="制造站") for n in names]
    now = datetime.now()
    for index, name in enumerate(names):
        op = Operator(
            name,
            room,
            operator_type="high",
            current_room=room,
            current_index=index,
            time_stamp=now,
            mood=1,
        )
        s.op_data.add(op)
    op.lower_limit = lower
    op.exhaust_require = True
    s.op_data.exhaust_agent = {op.name}
    s._sync_run_order_tasks = Mock()
    s.check_fia = Mock(return_value=(None, None))
    s._overview = None
    s.find.side_effect = lambda key: (181, 186) if key == "infra_overview" else None
    image = frame("records")
    image[751:793, 239:565] = 0
    image[799:841, 239:565] = 0
    image[847:889, 239:565] = 0
    monkeypatch.setattr(screen, "read_overview_mood", Mock(side_effect=[22, 20, 1]))
    monkeypatch.setattr(screen, "read_overview_timer", Mock(side_effect=[*peers, 9000]))
    monkeypatch.setattr(
        s.op_data.mood_model,
        "snapshot",
        Mock(return_value=({op.name: 1}, {op.name: rate})),
    )
    s.tap = Mock(
        side_effect=lambda *a, **kw: s.recog._install_frame(
            (None, image, cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)), now
        )
    )
    del s.get_agent_from_room
    s.enter_room.side_effect = RecognizeError("进房精读心情")
    if expected is None:
        with pytest.raises(RecognizeError, match="进房精读心情"):
            s.run_order_solver()
        s.enter_room.assert_called_once_with(room)
        assert not any(t.type == TaskTypes.EXHAUST_OFF for t in s.tasks)
        return
    s.run_order_solver()
    s.enter_room.assert_not_called()
    s.read_operator_time.assert_not_called()
    s.back.assert_called_once()
    assert s._overview is None
    assert op.mood == expected and not op.work_rate_sample_eligible
    if lower == 0:
        s.op_data.mood_model.snapshot.assert_not_called()
    (task,) = [t for t in s.tasks if t.type == TaskTypes.EXHAUST_OFF]
    assert task.meta_data == op.name
    # 9000 秒归零。下限为 1 时还有 0.625 点可用，再提前 30 分钟下班。
    assert (task.time - now).total_seconds() == pytest.approx(
        7200 if not lower else 9000 * 0.625 / 1.625 - 1800, abs=1
    )


def test_overview_skips_exhaust_shift_when_fresh_mood_is_above_threshold(work_layout):
    s = work_layout
    room = "room_1_2"
    op = s.op_data.operators["斯卡蒂"]
    op.current_room, op.current_index = room, 0
    op.lower_limit, op.mood = 1, 2
    op.group = ""
    s.op_data.exhaust_agent = {op.name}
    s._sync_run_order_tasks = Mock()
    s.check_fia = Mock(return_value=(None, None))
    s._overview_exhaust_mood = Mock(side_effect=AssertionError("未接近下限"))
    s._overview.room = room
    s._overview.enter = Mock(return_value=True)
    s._overview.title = "制造站1"
    s._overview.read = Mock(
        return_value=screen.OverviewReading(
            (screen.Slot(op.name, 4, 27138),), datetime.now(), "exp3"
        )
    )
    del s.get_agent_from_room
    s.run_order_solver()
    assert op.mood == 4
    assert not any(t.type == TaskTypes.EXHAUST_OFF for t in s.tasks)
    s.enter_room.assert_not_called()


def idle_training_frame():
    image = right_room("train")[0]
    for x in (1020, 1188):
        for edge in (x - 74, x + 74):
            image[525:636, edge] = 255
    return image


@pytest.mark.parametrize("mastery", [True, False])
@pytest.mark.parametrize(
    "case",
    ["idle", "dark", "unconfirmed", "unreadable", "pending", "protected", "stale"],
)
@pytest.mark.parametrize("calculated", [False, True])
@pytest.mark.parametrize("rescue", [False, True])
def test_initial_training_overview_preserves_detailed_checks(
    occupied_training, monkeypatch, mastery, case, calculated, rescue
):
    from arknights_mower.solvers import mastery_reader

    s = occupied_training
    config.conf.enable_mastery = mastery
    config.conf.test_mood_calculation = calculated
    config.conf.automatic_rescue_enable = rescue
    s._emergency_startup_pending = rescue
    s._emergency_save = Mock()
    s.defer_backup_plan_until_mood_read = True
    s._initial_mood_refresh_rooms = {"train"}
    s.op_data.facility_levels["train"] = 3
    s._overview.training_idle = Mock(return_value=case != "unconfirmed")
    s._yield_initial_mood_to_priority_task = Mock(return_value=False)
    s._overview.leave = Mock(side_effect=lambda: setattr(s._overview, "room", None))
    image = idle_training_frame()
    if case == "dark":
        image[525:636, 1114] = 123
    if case == "unreadable":
        image[601:643, 40:239] = 200
    if case == "pending":
        s.amiya_pending_plan_id = 123
    if case == "protected":
        monkeypatch.setattr(mastery_reader, "PROTECT_OPERATORS", ("桃金娘",))
    show(s, image)
    if case == "stale":
        if not calculated:
            s.op_data.mood_model = Mock(at=SAMPLED + timedelta(seconds=2))
        else:
            s.op_data.mood_model.observe("褐果", 3, SAMPLED + timedelta(seconds=2))
    else:
        s.recog.capture_started_at = datetime.now()
    detailed = mastery_reader.RoomState("waiting_collect", slots_reliable=True)
    panel = Mock(return_value=(detailed, []) if mastery else detailed)
    reconcile = Mock()
    monkeypatch.setattr(mastery_reader, "read_room_state", panel)
    monkeypatch.setattr(mastery_reader, "reconcile_short", reconcile)
    direct = (
        case in ("dark", "unreadable", "stale")
        or rescue
        and case == "unconfirmed"
        or mastery
        and case in ("unconfirmed", "pending", "protected")
    )
    if direct:
        s.get_agent_from_room = Mock(return_value=[{}, {}])
    s._read_agent_mood(rooms={"train"})
    assert "train" not in s._initial_mood_refresh_rooms
    assert s.last_train_mood_attempt
    if direct:
        s.enter_room.assert_called_once_with("train", max_attempts=1)
        panel.assert_called_once()
    else:
        panel.assert_not_called()
        s.enter_room.assert_not_called()
        assert s.op_data.get_current_room("train", True) == ["桃金娘", "褐果"]
        assert s.op_data.operators["褐果"].mood == 24
        assert s.last_train_mood_read
    if rescue and not direct:
        assert s.train_room_state.slots_reliable
    if mastery:
        reconcile.assert_called_once_with(s, s.train_room_state, defer_collect=False)
        assert s.train_room_state.state == ("waiting_collect" if direct else "empty")
    else:
        reconcile.assert_not_called()


@pytest.mark.parametrize(
    "symbols,occupied,valid",
    [
        ("++", (False, False), True),
        ("+O", (False, True), True),
        ("O+", (True, False), True),
        ("+L", (False, False), False),
        ("++", (True, False), False),
        ("O?", (True, False), False),
    ],
)
def test_overview_idle_training_checks_both_fixed_slots(symbols, occupied, valid):
    image = idle_training_frame()
    _show_slot_centers(image, 490, symbols)
    slots = tuple(screen.Slot("桃金娘" if named else "") for named in occupied)
    assert screen.training_slots_match(image, 490, slots) is valid


def test_overview_yield_keeps_pending_training_and_reuses_confirmed_read(
    occupied_training, monkeypatch
):
    from arknights_mower.solvers import mastery_reader

    s = occupied_training
    s.defer_backup_plan_until_mood_read = True
    s._initial_mood_refresh_rooms = {"train"}
    s.op_data.facility_levels["train"] = 3
    s._overview.training_idle = Mock(return_value=True)
    s._yield_initial_mood_to_priority_task = Mock(
        side_effect=[True, True, False, True, False, False]
    )
    reconcile = Mock()
    monkeypatch.setattr(mastery_reader, "reconcile_short", reconcile)
    show(s, idle_training_frame())
    s.recog.capture_started_at = datetime.now()
    for _ in range(2):
        assert s._read_agent_mood(rooms={"train"}) is False
        assert "train" in s._initial_mood_refresh_rooms
    s._overview.training_idle.assert_not_called()
    assert s._read_agent_mood(rooms={"train"}) is False
    assert "train" not in s._initial_mood_refresh_rooms
    assert s._read_agent_mood(rooms={"train"}) is None
    reconcile.assert_called_once()
    s.enter_room.assert_not_called()


@pytest.mark.parametrize("rescue", [False, True])
def test_initial_overview_yields_when_order_approaches_between_rooms(
    work_layout, monkeypatch, rescue
):
    from arknights_mower.solvers import base_schedule

    s = work_layout
    if rescue:
        config.conf.automatic_rescue_enable = True
        s._emergency_startup_pending = True
        s._emergency_save = Mock()
    rooms = {"central", "meeting"} if rescue else {"central", "meeting", "train"}

    class Clock(datetime):
        at = SAMPLED

        @classmethod
        def now(cls, tz=None):
            return cls.at

    monkeypatch.setattr(base_schedule, "datetime", Clock)
    s.defer_backup_plan_until_mood_read = True
    s._initial_mood_refresh_rooms = {"train", "central", "meeting"}
    s.op_data.facility_levels["train"] = 3
    order = SchedulerTask(
        time=SAMPLED + timedelta(seconds=70),
        task_type=TaskTypes.RUN_ORDER,
        meta_data="room_1_1",
    )
    s.tasks = [order]
    s._overview.training_idle = Mock(return_value=True)
    s._overview.enter = Mock(return_value=True)
    s._overview.read_training = Mock(return_value=None)
    s.back_to_infrastructure = Mock()
    reads = []

    def read(room, **kwargs):
        reads.append(room)
        Clock.at += timedelta(seconds=12)
        return [{"agent": "黑角", "mood": 24}]

    s._read_room_mood = read
    for _ in range(2):
        assert s._read_agent_mood(rooms=rooms.copy()) is False
        assert reads == ["central"]
        assert "train" in s._initial_mood_refresh_rooms
        assert s.tasks == [order] and order.time == SAMPLED + timedelta(seconds=70)
    s._overview.read_training.assert_not_called()
    s.tasks.clear()
    assert s._read_agent_mood(rooms={"central", "meeting"}) is None
    assert reads == ["central", "meeting"]
    if rescue:
        assert s._emergency_save.call_count == 2


def active_training_frame():
    from arknights_mower.utils.image import loadres

    img = idle_training_frame()
    for x in (1020, 1188):
        img[525:636, x - 85 : x + 85] = 124
    label = loadres("training_active", gray=True)
    img[624:653, 1153:1241] = label[:, :, None]
    return img


@pytest.mark.parametrize("active", [False, True])
@pytest.mark.parametrize("calculated", [False, True])
def test_rescue_training_recheck_holds_both_slots_until_idle(
    occupied_training, active, calculated, monkeypatch
):
    from arknights_mower.solvers import mastery_reader

    s = occupied_training
    config.conf.test_mood_calculation = calculated
    s.emergency_state = {"phase": "recovering", "training_recheck_pending": True}
    s._overview.training_idle = Mock(return_value=not active)
    show(s, active_training_frame() if active else idle_training_frame())
    s.recog.capture_started_at = datetime.now()
    panel = Mock(side_effect=AssertionError("救急复查无需进房"))
    monkeypatch.setattr(mastery_reader, "read_room_state", panel)
    s._emergency_recheck_training(s._overview)
    assert s.train_room_state.locked is active
    assert s.train_room_state.slots_reliable
    assert ("training_recheck_pending" in s.emergency_state) is active
    assert s.op_data.get_current_room("train", True) == ["桃金娘", "褐果"]
    panel.assert_not_called()
    s.enter_room.assert_not_called()


@pytest.mark.parametrize("target", ["train", "central"])
@pytest.mark.parametrize("mastery", [True, False])
def test_rescue_never_moves_active_training_occupants(
    occupied_training, target, mastery
):
    s = occupied_training
    config.conf.enable_mastery = mastery
    plan = {target: ["桃金娘", "余"] if target == "train" else ["褐果"]}
    s.task = SchedulerTask(task_plan=plan)
    s.task.emergency_staffing = True
    s.tasks = [s.task]
    s.emergency_state = {"phase": "staffing", "staffing_plan": {}}
    s._overview.training_idle = Mock(return_value=False)
    s._overview.leave = Mock()
    s._read_arrangement_order_times = Mock()
    s.choose_train = Mock()
    show(s, active_training_frame())
    s.recog.capture_started_at = datetime.now()
    s.agent_arrange(plan)
    assert s.train_room_state.locked
    assert s.emergency_state["training_recheck_pending"] == (
        {("train", 1): "余"} if target == "train" else {("central", 0): "褐果"}
    )
    s.enter_room.assert_not_called()
    s.choose_train.assert_not_called()
    s.choose_agent.assert_not_called()
    s.tap_confirm.assert_not_called()


@pytest.mark.parametrize("conflict", [False, True])
def test_manual_rescue_checks_real_timer_for_scheduled_trainee(
    occupied_training, monkeypatch, conflict
):
    from arknights_mower.utils import mastery_support_data

    s = occupied_training
    config.conf.enable_mastery = False
    check = Mock(return_value="冲突" if conflict else None)
    monkeypatch.setattr(mastery_support_data, "trainee_schedule_conflict", check)
    show(s, active_training_frame())
    s.recog.capture_started_at = datetime.now()
    result = s._overview.read_training(False, rescue=True)
    check.assert_called_once_with("褐果", allow_replacements=False)
    if conflict:
        assert result is None
    else:
        assert result[0].locked and result[0].train_slot == "褐果"


def test_recent_training_read_does_not_move_map(occupied_training):
    s = occupied_training
    config.conf.test_mood_calculation = False
    s.last_train_mood_read = datetime.now()
    s._overview.training_idle = Mock()
    s._read_agent_mood(rooms={"train"})
    s._overview.training_idle.assert_not_called()
    s.enter_room.assert_not_called()


@pytest.mark.parametrize("mastery", [True, False])
@pytest.mark.parametrize("case", ["unchanged", "changed", "unreadable"])
def test_rescue_training_retention_requires_both_live_slots(
    occupied_training, mastery, case
):
    s = occupied_training
    config.conf.enable_mastery = mastery
    image = idle_training_frame()
    if case == "changed":
        image[601:643, 40:239] = right_room("factory")[0][553:595, 40:239]
    elif case == "unreadable":
        image[525:636, 1114] = 123
    show(s, image)
    s.recog.capture_started_at = datetime.now()
    s._overview.training_idle = Mock(
        side_effect=AssertionError("原位核对不应重复查看地图")
    )
    s._overview.leave = Mock()
    result, _ = s._overview.rescue_training(["Current", "褐果"])
    if case == "unchanged":
        assert result.state == "empty"
        s._overview.leave.assert_not_called()
    else:
        assert result is None
        s._overview.leave.assert_called_once()
    s.tap_confirm.assert_not_called()


@pytest.mark.parametrize("missing", ["label", "edge", "mastery", "conflict"])
def test_rescue_rechecks_incomplete_training_on_panel(
    occupied_training, missing, monkeypatch
):
    from arknights_mower.solvers import mastery_reader

    s = occupied_training
    s._overview.training_idle = Mock(return_value=False)
    s._overview.leave = Mock(side_effect=lambda: setattr(s._overview, "room", None))
    s.back_to_infrastructure = Mock()
    s.emergency_state = {"phase": "recovering", "training_recheck_pending": True}
    image = active_training_frame()
    if missing == "label":
        image[624:653, 1153:1241] = 100
    elif missing == "edge":
        image[525:636, 1114] = 255
    elif missing == "conflict":
        image[601:643, 40:239] = 200
    show(s, image)
    s.recog.capture_started_at = datetime.now()
    if missing == "mastery":
        assert s._overview.read_training(False, rescue=True) is None
        return
    panel = Mock(return_value=mastery_reader.RoomState("waiting_collect"))
    monkeypatch.setattr(mastery_reader, "read_room_state", panel)
    s._emergency_recheck_training(s._overview)
    panel.assert_called_once_with(s, observe_only=True)
    assert s.emergency_state["training_recheck_pending"]
    s.enter_room.assert_called_once_with("train", max_attempts=1)
