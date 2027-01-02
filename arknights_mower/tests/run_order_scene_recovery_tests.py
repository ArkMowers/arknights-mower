from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from arknights_mower.solvers import base_schedule as base
from arknights_mower.solvers.base_scheduler import staffing_confirmation
from arknights_mower.utils import solver as solver_utils
from arknights_mower.utils.recognize import Recognizer, Scene
from arknights_mower.utils.scheduler_task import TaskTypes

ROOM = "room_2_1"


@pytest.fixture
def trade(monkeypatch):
    solver = object.__new__(base.BaseSchedulerSolver)
    state = SimpleNamespace(now=0.0, scene=Scene.INFRA_DETAILS, room=ROOM, ready=False)
    solver._selection_profile_snapshot = SimpleNamespace(
        transition_timeout=2.5, poll_interval=0.25
    )
    solver.task = SimpleNamespace(
        type=TaskTypes.RUN_ORDER, meta_data=ROOM, plan={ROOM: ["但书"]}
    )
    solver.recog = Mock(w=1920, h=1080)
    solver.op_data = None
    solver._cache_facility_state_from_current_page = Mock()
    solver.order_reader = Mock()
    solver.scene = lambda: state.scene
    solver.detect_room = lambda: state.room

    def sleep(seconds=1):
        state.now += seconds
        solver._observation_remaining()

    def find(name, **kwargs):
        visible = {
            "control_central": Scene.INFRA_MAIN,
            "confirm_blue": Scene.INFRA_ARRANGE_ORDER,
        }
        if name == "nav_button" and state.scene == Scene.ORDER_LIST:
            return ((26, 20), (559, 93))
        if name == "order_ready":
            return (
                (500, 700) if state.scene == Scene.ORDER_LIST and state.ready else None
            )
        return (42, 20) if visible.get(name) == state.scene else None

    def enter_room(room, *, max_attempts):
        assert room == ROOM and state.scene == Scene.INFRA_MAIN and max_attempts == 1
        state.scene = Scene.INFRA_DETAILS
        state.room = room

    solver.find = find
    solver.sleep = sleep
    solver.enter_room = Mock(side_effect=enter_room)
    solver.back = Mock()
    # 模拟场景切换不消耗截图时间，确认前无需提前取帧。
    monkeypatch.setattr(base.config, "screenshot_avg", None)
    monkeypatch.setattr(base, "monotonic", lambda: state.now)
    monkeypatch.setattr(
        solver_utils, "time", SimpleNamespace(monotonic=lambda: state.now)
    )
    return solver, state


@pytest.mark.parametrize(
    "scene", [Scene.INFRA_ARRANGE_ORDER, Scene.RIIC_OPERATOR_SELECT]
)
def test_long_selection_countdown_only_excludes_planned_wait_from_freeze(
    trade, monkeypatch, scene
):
    solver, state = trade
    monkeypatch.setattr(base.config.conf, "run_order_delay", 3)
    monkeypatch.setattr(base.config, "screenshot_avg", 0)
    started = datetime(2026, 1, 1)
    clock = SimpleNamespace(now=lambda: started + timedelta(seconds=state.now))
    monkeypatch.setattr(base, "datetime", clock)
    solver.recog = Recognizer(Mock())
    exits = []
    solver.recog.device.exit.side_effect = lambda: exits.append(state.now)

    def observe():
        solver.recog.scene = scene
        solver.recog.check_freeze(clock.now())
        return solver.recog.scene

    solver.scene = observe
    solver.find = lambda name: name == "confirm_blue"
    solver.wait_for_arranged_agents = Mock(return_value=["但书"])
    solver.choose_agent = Mock()

    solver._wait_for_run_order_selection(ROOM, 358.7)

    assert state.now == pytest.approx(358.7)
    assert not exits
    solver.choose_agent.assert_not_called()
    assert solver.wait_for_arranged_agents.call_count > 1
    state.now += 271
    observe()
    assert exits == [state.now]


def test_long_selection_wait_restores_changed_roster_without_delaying_confirm(
    trade, monkeypatch
):
    solver, state = trade
    state.scene = Scene.INFRA_ARRANGE_ORDER
    monkeypatch.setattr(base.config, "screenshot_avg", 0)
    solver.wait_for_arranged_agents = Mock(side_effect=[None, ["但书"]])
    solver.choose_agent = Mock(side_effect=lambda *args, **kwargs: solver.sleep(2))

    solver._wait_for_run_order_selection(ROOM, 150)

    solver.wait_for_arranged_agents.assert_called_with(
        ["但书"], quick_check=True, interrupt_on_connecting=True
    )
    solver.choose_agent.assert_called_once_with(["但书"], ROOM, fast_mode=False)
    assert state.now == 150


def test_network_during_periodic_roster_check_resumes_with_original_deadline(
    trade, monkeypatch
):
    solver, state = trade
    state.scene = Scene.INFRA_ARRANGE_ORDER
    monkeypatch.setattr(base.config, "screenshot_avg", 0)

    def read_roster(*args, **kwargs):
        if state.scene == Scene.INFRA_ARRANGE_ORDER and state.now == 60:
            state.scene = Scene.CONNECTING
            raise base.AgentSelectionNotReady()
        return ["但书"]

    def reconnect():
        solver.sleep(4)
        state.scene = Scene.INFRA_ARRANGE_ORDER
        return True

    solver.wait_for_arranged_agents = Mock(side_effect=read_roster)
    solver.waiting_solver = Mock(side_effect=reconnect)
    solver.choose_agent = Mock()

    solver._wait_for_run_order_selection(ROOM, 126)

    assert state.now == 126
    solver.waiting_solver.assert_called_once_with()
    # 恢复后立即复核，距确认仅剩 2 秒时不再启动下一轮。
    assert solver.wait_for_arranged_agents.call_count == 2
    solver.choose_agent.assert_not_called()


@pytest.mark.parametrize(
    "slots,reselect",
    [
        ({"但书": 1, "龙舌兰": 2, "深巡": 3}, False),
        ({"深巡": 3}, False),
        ({"深巡": 1, "龙舌兰": 2, "但书": 3}, True),
    ],
)
def test_periodic_check_uses_slot_numbers_instead_of_card_order(
    trade, monkeypatch, slots, reselect
):
    solver, state = trade
    state.scene = Scene.INFRA_ARRANGE_ORDER
    monkeypatch.setattr(base.config, "screenshot_avg", 0)
    target = ["但书", "龙舌兰", "深巡"]
    solver.task.plan[ROOM] = target

    def read_roster(
        names, *, ordered, slot_numbers, quick_check, interrupt_on_connecting
    ):
        assert names == target and not ordered and quick_check
        assert interrupt_on_connecting
        slot_numbers.update(slots)
        return ["深巡", "龙舌兰", "但书"]

    solver.wait_for_arranged_agents = Mock(side_effect=read_roster)
    solver.choose_agent = Mock()
    solver._wait_for_run_order_selection(ROOM, 90)

    solver.wait_for_arranged_agents.assert_called_once()
    if reselect:
        solver.choose_agent.assert_called_once_with(target, ROOM, fast_mode=False)
    else:
        solver.choose_agent.assert_not_called()
    assert state.now == 90


@pytest.mark.parametrize(
    "failures,slots,interrupted,reselect",
    [
        (1, {"但书": 1}, False, False),
        (1, {}, False, False),
        (2, {}, False, False),
        (1, {"但书": 2}, False, True),
        (1, {"但书": 1}, True, True),
    ],
)
def test_unstable_periodic_read_keeps_original_page_rules(
    trade, monkeypatch, failures, slots, interrupted, reselect
):
    solver, state = trade
    state.scene = Scene.INFRA_ARRANGE_ORDER
    monkeypatch.setattr(base.config, "screenshot_avg", 0)
    target = ["但书", "龙舌兰", "深巡"]
    solver.task.plan[ROOM] = target
    deadlines = []

    def read_roster(
        names, *, ordered, slot_numbers, quick_check, interrupt_on_connecting=False
    ):
        assert interrupt_on_connecting == (not deadlines or not interrupted)
        deadlines.append(solver._observation_deadline)
        if len(deadlines) <= failures:
            solver.sleep(0.25)
            if interrupted:
                state.scene = Scene.CONNECTING
            raise base.AgentSelectionNotReady()
        slot_numbers.update(slots)
        return target[::-1]

    def reconnect():
        state.scene = Scene.INFRA_ARRANGE_ORDER
        return True

    solver.waiting_solver = Mock(side_effect=reconnect)
    solver.wait_for_arranged_agents = read_roster
    solver.choose_agent = Mock()
    solver._wait_for_run_order_selection(ROOM, 90)

    assert deadlines == [67.5, 67.5]
    assert state.now == 90
    assert solver.waiting_solver.call_count == int(interrupted)
    if reselect:
        solver.choose_agent.assert_called_once_with(target, ROOM, fast_mode=False)
    else:
        solver.choose_agent.assert_not_called()


def test_periodic_read_exhausts_its_own_budget_without_moving_confirm(
    trade, monkeypatch
):
    solver, state = trade
    state.scene = Scene.INFRA_ARRANGE_ORDER
    monkeypatch.setattr(base.config, "screenshot_avg", 0)
    solver.wait_for_arranged_agents = Mock(
        side_effect=lambda *a, **kw: solver.sleep(7.5)
    )
    solver.choose_agent = Mock()

    solver._wait_for_run_order_selection(ROOM, 90)

    solver.wait_for_arranged_agents.assert_called_once()
    solver.choose_agent.assert_not_called()
    assert state.now == 90


@pytest.mark.parametrize(
    "interrupted,complete,reselect",
    [(False, False, False), (True, False, True), (True, True, False)],
)
def test_inner_network_frame_requires_fresh_slot_numbers(
    trade, monkeypatch, interrupted, complete, reselect
):
    from arknights_mower.solvers import base_mixin

    solver, state = trade
    state.scene = Scene.INFRA_ARRANGE_ORDER
    target = ["但书", "龙舌兰", "深巡"]
    solver.task.plan[ROOM] = target
    solver._selection_profile_snapshot.low_frame_rate = False
    solver._selection_profile_snapshot.stable_page_matches = 1
    cards = [
        (name, ((400 + i * 100, 100), (490 + i * 100, 300)))
        for i, name in enumerate(target)
    ]
    solver.agent_page_reader = Mock(return_value=lambda image: cards)
    solver.choose_agent = Mock()
    find = solver.find
    deadlines = []

    def observe(name, **kwargs):
        if name == "connecting":
            deadlines.append(solver._observation_deadline)
            return interrupted and len(deadlines) == 1
        return find(name, **kwargs)

    solver.find = observe
    monkeypatch.setattr(
        base_mixin,
        "selection_slot",
        lambda image, scope: (scope[0][0] - 400) // 100 + 1 if complete else None,
    )

    solver._wait_for_run_order_selection(ROOM, 90)

    assert deadlines == [67.5] * (2 if interrupted else 1)
    if reselect:
        solver.choose_agent.assert_called_once_with(target, ROOM, fast_mode=False)
    else:
        solver.choose_agent.assert_not_called()
    assert state.now == 90


def test_interrupted_selection_requires_all_slot_numbers(trade):
    solver, _ = trade
    target = ["但书", "龙舌兰", "深巡"]
    solver.wait_for_arranged_agents = Mock(return_value=target)
    assert not solver._run_order_selection_matches(target, periodic=False)


def test_selection_wait_reenters_and_reselects_with_original_confirmation_time(
    trade, monkeypatch
):
    solver, state = trade
    state.scene = Scene.INFRA_ARRANGE_ORDER
    sleep = solver.sleep

    def change_scene(seconds=1):
        sleep(seconds)
        if state.now == 3:
            state.scene = Scene.INFRA_MAIN

    def open_selection(room):
        assert state.scene == Scene.INFRA_DETAILS and room == ROOM
        state.scene = Scene.INFRA_ARRANGE_ORDER

    solver.sleep = change_scene
    solver.turn_on_room_detail = Mock()
    solver._open_room_selection = Mock(side_effect=open_selection)
    solver.choose_agent = Mock()
    monkeypatch.setattr(
        staffing_confirmation, "run_order_buffer_seconds", lambda *args: 30
    )

    solver._wait_for_run_order_selection(ROOM, 9)

    solver.enter_room.assert_called_once_with(ROOM, max_attempts=1)
    solver.choose_agent.assert_called_once_with(
        ["但书"], ROOM, fast_mode=False, fresh_room_entry=True
    )
    solver.back.assert_not_called()
    assert state.now == 9


@pytest.mark.parametrize("retained", [True, False])
def test_selection_wait_rechecks_tentative_roster_after_network(
    trade, monkeypatch, retained
):
    solver, state = trade
    state.scene = Scene.INFRA_ARRANGE_ORDER
    sleep = solver.sleep

    def connect_during_wait(seconds):
        sleep(seconds)
        if state.now == 3:
            state.scene = Scene.CONNECTING

    def resume_after_connection():
        sleep(10)
        state.scene = Scene.INFRA_ARRANGE_ORDER
        return True

    solver.sleep = connect_during_wait
    solver.waiting_solver = Mock(side_effect=resume_after_connection)
    solver.wait_for_arranged_agents = Mock(return_value=["但书"] if retained else None)
    solver.choose_agent = Mock()
    monkeypatch.setattr(
        staffing_confirmation, "run_order_buffer_seconds", lambda *args: 30
    )

    solver._wait_for_run_order_selection(ROOM, 10)

    solver.waiting_solver.assert_called_once_with()
    solver.wait_for_arranged_agents.assert_called_once_with(["但书"], quick_check=True)
    if retained:
        solver.choose_agent.assert_not_called()
    else:
        solver.choose_agent.assert_called_once_with(["但书"], ROOM, fast_mode=False)
    solver.enter_room.assert_not_called()
    solver.back.assert_not_called()
    assert state.now == 13


@pytest.mark.parametrize(
    ("interruption", "checks"), [("button", 1), ("unknown", 3), ("network", 2)]
)
def test_selection_wait_resumes_after_each_interruption(
    trade, monkeypatch, interruption, checks
):
    solver, state = trade
    selection = Scene.INFRA_ARRANGE_ORDER
    state.scene = selection
    monkeypatch.setattr(
        staffing_confirmation, "run_order_buffer_seconds", lambda *args: 8
    )
    monkeypatch.setattr(
        base.config,
        "conf",
        SimpleNamespace(
            waiting_scene=SimpleNamespace(CONNECTING=(1, 10), LOADING=(2, 30)),
            waiting_scene_network_adaptive=False,
            run_order_network_adaptive=False,
        ),
    )
    sleep, find = solver.sleep, solver.find

    def advance(seconds):
        sleep(seconds)
        state.scene = selection
        if interruption == "unknown" and state.now in (3, 6.25, 9.5):
            state.scene = Scene.UNKNOWN
        if interruption == "network" and (3 <= state.now < 4 or 7 <= state.now < 15):
            state.scene = Scene.CONNECTING

    def visible(name, **kwargs):
        if interruption == "button" and name == "confirm_blue" and state.now == 3:
            return None
        return find(name, **kwargs)

    solver.sleep = advance
    solver.find = visible
    solver.wait_for_arranged_agents = Mock(return_value=["但书"])
    solver.choose_agent = Mock()
    solver._wait_for_run_order_selection(ROOM, 30)
    assert state.now == 30
    assert solver.wait_for_arranged_agents.call_count == checks
    solver.enter_room.assert_not_called()
    solver.choose_agent.assert_not_called()


@pytest.mark.parametrize(
    "blocked", ["confirm_blue", "double_confirm/main", "arrange_confirm"]
)
def test_selection_wait_stops_if_page_stays_unusable(trade, monkeypatch, blocked):
    solver, state = trade
    state.scene = Scene.INFRA_ARRANGE_ORDER
    monkeypatch.setattr(
        staffing_confirmation, "run_order_buffer_seconds", lambda *args: 8
    )
    find = solver.find
    solver.find = lambda name: (
        (name != "confirm_blue") if name == blocked else find(name)
    )
    solver.choose_agent = Mock()
    solver.tap = Mock()
    with pytest.raises(solver_utils.ObservationTimeout):
        solver._wait_for_run_order_selection(ROOM, 30)
    assert state.now == 7.5
    solver.tap.assert_not_called()
    solver.choose_agent.assert_not_called()


def test_order_wait_reopens_after_late_map_and_during_countdown_then_collects(trade):
    solver, state = trade
    sleep = solver.sleep
    opens = []
    collects = []

    def tap(pos, *, interval):
        if state.scene == Scene.INFRA_DETAILS:
            assert pos == (96, 1026)
            opens.append(state.now)
            state.scene = Scene.INFRA_MAIN if len(opens) == 1 else Scene.ORDER_LIST
        else:
            assert state.scene == Scene.ORDER_LIST and pos == (480, 270)
            collects.append(state.now)
            state.scene = Scene.INFRA_MAIN
            state.ready = False
        sleep(interval)

    def leave_during_wait(seconds=1):
        sleep(seconds)
        if seconds == 3 and len(opens) == 2:
            state.scene = Scene.INFRA_MAIN

    solver.tap = tap
    solver.sleep = leave_during_wait
    solver._wait_for_run_order_completion(ROOM, 9)
    assert state.now == 9
    assert len(opens) == 3
    state.ready = True

    assert solver.accept_order(verify=True) is True

    assert collects == [9]
    assert solver.enter_room.call_count == 3
    assert state.scene == Scene.ORDER_LIST


@pytest.mark.parametrize("stabilizes", [True, False])
def test_order_collection_rechecks_flickering_ready_before_recording(trade, stabilizes):
    solver, state = trade
    state.scene = Scene.ORDER_LIST
    solver.recog.gray = Mock(shape=(1080, 1920))
    solver.digit_reader = Mock()
    solver.digit_reader.get_time.return_value = "00:00:05"
    find = solver.find
    frames = []

    def observe(name, **kwargs):
        if name == "order_ready":
            if solver.tap.called:
                return None
            frames.append(solver.recog.update.call_count)
            state.ready = len(frames) % 2 == 1 or (stabilizes and state.now >= 1)
        return find(name, **kwargs)

    solver.find = observe
    solver.tap = Mock()
    solver.order_reader.has_distinct_buff.return_value = True

    assert solver.accept_order(verify=True) is stabilizes

    if stabilizes:
        assert state.now == 1
        solver.tap.assert_called_once_with((480, 270), interval=0.5)
        solver.recog.save_screencap.assert_called_once_with("run_order")
        solver.order_reader.save.assert_called_once()
        solver.digit_reader.get_time.assert_not_called()
    else:
        assert state.now == 3.5
        solver.tap.assert_not_called()
        solver.recog.save_screencap.assert_not_called()
        solver.order_reader.save.assert_not_called()
        solver.digit_reader.get_time.assert_called_once()
    assert frames[0] < frames[1]


def test_order_collection_does_not_click_an_unverified_room(trade):
    solver, state = trade
    state.scene = Scene.ORDER_LIST
    state.room = "room_1_1"
    state.ready = True
    solver.tap = Mock()

    with pytest.raises(solver_utils.ObservationTimeout):
        solver.accept_order(verify=True)

    solver.tap.assert_not_called()


def test_return_from_order_page_uses_the_arrow_in_the_combined_navigation_bar(trade):
    solver, state = trade
    state.scene = Scene.ORDER_LIST
    solver.tap = Mock(
        side_effect=lambda *args, **kwargs: setattr(state, "scene", Scene.INFRA_DETAILS)
    )

    solver._reach_run_order_trade_page(ROOM, order_list=False)

    solver.tap.assert_called_once_with((68, 56), interval=0.25)
    solver.back.assert_not_called()


@pytest.mark.parametrize("page", ["roster", "room", "orders"])
@pytest.mark.parametrize("effective_tap", [2, 3])
def test_navigation_rechecks_the_target_page_before_retry(trade, page, effective_tap):
    solver, state = trade
    returning = page == "orders"
    state.scene = Scene.ORDER_LIST if returning else Scene.INFRA_DETAILS
    panel_open = page == "roster"
    find = solver.find
    sleep = solver.sleep
    clicks = []

    def visible(name, **kwargs):
        if name == "arrange_check_in_on" and panel_open:
            return (100, 410)
        return find(name, **kwargs)

    def tap(pos, *, interval):
        nonlocal panel_open
        clicks.append((pos, state.now))
        if len(clicks) == effective_tap:
            if panel_open:
                panel_open = False
            else:
                state.scene = Scene.INFRA_DETAILS if returning else Scene.ORDER_LIST
        if len(clicks) == effective_tap + 1:
            state.scene = Scene.ORDER_LIST
        sleep(interval)

    solver.find = visible
    solver.tap = tap
    solver._reach_run_order_trade_page(ROOM, order_list=not returning)

    assert len(clicks) == effective_tap + (page == "roster")
    for previous, current in zip(clicks, clicks[1:effective_tap]):
        assert previous[0] == current[0]
        assert current[1] - previous[1] >= 1
    if page == "roster":
        assert clicks[-1][0] == (96, 1026)


def test_countdown_opens_after_two_ineffective_panel_taps(trade, monkeypatch):
    solver, state = trade
    now = base.datetime(2026, 1, 1)
    monkeypatch.setattr(base, "datetime", SimpleNamespace(now=lambda: now))
    panel = (101, 441)
    taps = []
    find = solver.find

    def visible(name, **kwargs):
        if name == "arrange_check_in_on" and len(taps) < 3:
            return panel
        return find(name, **kwargs)

    def tap(pos, *, interval):
        taps.append(pos)
        if pos == (96, 1026):
            state.scene = Scene.ORDER_LIST
        solver.sleep(2.25 if len(taps) == 1 else interval)

    def read_time(*args, **kwargs):
        assert state.scene == Scene.ORDER_LIST
        return now + base.timedelta(seconds=4)

    solver.find = visible
    solver.tap = tap
    solver.double_read_time = read_time

    assert solver.get_order_remaining_time() == 4
    assert taps == [panel, panel, panel, (96, 1026)]
    assert state.now < 7.5


@pytest.mark.parametrize("after_second", ["open", "other_room", "confirmation"])
def test_panel_retry_requires_same_room_and_shares_navigation_deadline(
    trade, after_second
):
    solver, state = trade
    taps = []
    find = solver.find

    def visible(name, **kwargs):
        if name == "arrange_check_in_on":
            return (101, 441)
        if (
            name == "double_confirm/main"
            and len(taps) >= 2
            and after_second == "confirmation"
        ):
            return (500, 500)
        return find(name, **kwargs)

    def tap(pos, *, interval):
        assert pos == (101, 441)
        taps.append(state.now)
        if len(taps) == 2 and after_second == "other_room":
            state.room = "room_1_1"
        solver.sleep(interval)

    solver.find = visible
    solver.tap = tap
    with pytest.raises(solver_utils.ObservationTimeout):
        solver.get_order_remaining_time()

    assert state.now == 7.5
    if after_second == "open":
        assert taps == list(range(8))
    else:
        assert taps == [0, 1]


def test_order_wait_keeps_the_network_budget_and_original_completion_time(trade):
    solver, state = trade
    state.scene = Scene.ORDER_LIST
    sleep = solver.sleep

    def connect_during_wait(seconds):
        sleep(seconds)
        if state.now == 3:
            state.scene = Scene.CONNECTING

    def resume_after_connection():
        sleep(10)
        state.scene = Scene.ORDER_LIST
        state.ready = True
        return True

    solver.sleep = connect_during_wait
    solver.waiting_solver = Mock(side_effect=resume_after_connection)
    solver.tap = Mock()

    solver._wait_for_run_order_completion(ROOM, 10)

    solver.waiting_solver.assert_called_once_with()
    solver.tap.assert_not_called()
    assert state.ready and state.now == 13


def test_zero_countdown_refresh_waits_for_network_before_reopening(trade):
    solver, state = trade
    state.scene = Scene.ORDER_LIST
    solver.digit_reader = Mock()
    solver.digit_reader.get_time.return_value = "00:00:00"
    solver.recog.gray.shape = (1080, 1920)

    def wait_for_network():
        solver.sleep(9)
        if solver.waiting_solver.call_count == 1:
            state.scene = Scene.INFRA_DETAILS
        else:
            state.scene = Scene.ORDER_LIST
            state.ready = True
        return True

    def tap(pos, *, interval):
        if pos == (68, 56):
            state.scene = Scene.CONNECTING
        elif pos == (96, 1026):
            assert state.scene == Scene.INFRA_DETAILS
            state.scene = Scene.CONNECTING
        else:
            assert pos == (480, 270) and state.ready
            state.ready = False
        solver.sleep(interval)

    solver.waiting_solver = Mock(side_effect=wait_for_network)
    solver.tap = Mock(side_effect=tap)

    assert solver.accept_order(verify=True) is True

    assert solver.waiting_solver.call_count == 2
    assert [click.args[0] for click in solver.tap.call_args_list] == [
        (68, 56),
        (96, 1026),
        (480, 270),
    ]


def test_continuous_network_transitions_cannot_renew_the_navigation_deadline(trade):
    solver, state = trade
    state.scene = Scene.CONNECTING

    def switch():
        solver.sleep(1)
        state.scene = (
            Scene.LOADING if state.scene == Scene.CONNECTING else Scene.CONNECTING
        )
        return True

    solver.waiting_solver = Mock(side_effect=switch)
    with pytest.raises(solver_utils.ObservationTimeout):
        solver._reach_run_order_trade_page(ROOM, order_list=True)
    assert state.now == 9.5
    assert solver.waiting_solver.call_count == 2


@pytest.mark.parametrize("collect", [False, True])
def test_repeated_network_on_unchanged_page_cannot_extend_one_operation(trade, collect):
    solver, state = trade
    page = Scene.ORDER_LIST if collect else Scene.INFRA_DETAILS
    state.scene = page
    state.ready = True
    sleep = solver.sleep

    def advance(seconds):
        sleep(seconds)
        state.scene = Scene.CONNECTING if state.scene == page else page

    def reconnect():
        sleep(2)
        state.scene = page
        return True

    solver.waiting_solver = Mock(side_effect=reconnect)
    solver.sleep = advance
    solver.tap = Mock(side_effect=lambda pos, *, interval: advance(interval))
    with pytest.raises(solver_utils.ObservationTimeout):
        if collect:
            solver.accept_order(verify=True)
        else:
            solver._reach_run_order_trade_page(ROOM, order_list=True)
    assert state.now == (10 if collect else 9.5)
    solver.waiting_solver.assert_called_once_with()
    if collect:
        solver.tap.assert_called_once_with((480, 270), interval=0.5)


def test_single_collection_click_waits_for_network_to_confirm_result(trade):
    solver, state = trade
    state.scene = Scene.ORDER_LIST
    state.ready = True

    def tap(pos, *, interval):
        state.scene = Scene.CONNECTING
        solver.sleep(interval)

    def wait_for_network():
        solver.sleep(9)
        state.scene = Scene.ORDER_LIST
        state.ready = False
        return True

    solver.tap = Mock(side_effect=tap)
    solver.waiting_solver = Mock(side_effect=wait_for_network)

    assert solver.accept_order(verify=True) is True

    solver.tap.assert_called_once_with((480, 270), interval=0.5)
    solver.waiting_solver.assert_called_once_with()
    assert state.now == 9.5


def test_order_collection_stops_after_a_single_unconfirmed_click(trade):
    solver, state = trade
    state.scene = Scene.ORDER_LIST
    state.ready = True
    solver.tap = Mock()

    with pytest.raises(solver_utils.ObservationTimeout):
        solver.accept_order(verify=True)

    solver.tap.assert_called_once_with((480, 270), interval=0.5)


@pytest.mark.parametrize(
    ("countdown", "ready_after_reopen"),
    [("00:00:00", True), ("00:00:00", False), ("00:00:05", False), (None, False)],
)
def test_order_collection_refreshes_the_stale_zero_countdown_once(
    trade, countdown, ready_after_reopen
):
    solver, state = trade
    state.scene = Scene.ORDER_LIST
    solver.recog.gray = Mock(shape=(1080, 1920))
    solver.digit_reader = Mock()
    solver.digit_reader.get_time.return_value = countdown
    if countdown is None:
        solver.digit_reader.get_time.side_effect = IndexError

    def tap(pos, *, interval):
        if pos == (68, 56):
            assert state.scene == Scene.ORDER_LIST and not state.ready
            state.scene = Scene.INFRA_DETAILS
        elif pos == (96, 1026):
            assert state.scene == Scene.INFRA_DETAILS
            state.scene = Scene.ORDER_LIST
            state.ready = ready_after_reopen
        else:
            assert pos == (480, 270) and state.scene == Scene.ORDER_LIST and state.ready
            state.ready = False

    solver.tap = Mock(side_effect=tap)

    assert solver.accept_order(verify=True) is ready_after_reopen

    positions = [call.args[0] for call in solver.tap.call_args_list]
    expected = [(68, 56), (96, 1026)] if countdown == "00:00:00" else []
    if ready_after_reopen:
        expected.append((480, 270))
    assert positions == expected
    assert state.now <= 7
    solver.digit_reader.get_time.assert_called_once()
