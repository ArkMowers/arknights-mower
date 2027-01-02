"""跑单确认沿用已绑定的联网补偿，迟到的进驻结果不触发重复提交。"""

import copy
import logging
import pickle
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from arknights_mower.solvers import base_schedule
from arknights_mower.solvers.base_scheduler import (
    order_execution,
    staffing_confirmation,
)
from arknights_mower.tests.mass_mood_recovery_tests import NOW
from arknights_mower.tests.run_order_restoration_tests import (
    ORIGINAL,
    ROOM,
    prepare_order,
)
from arknights_mower.tests.run_order_restoration_tests import offline as offline
from arknights_mower.tests.run_order_restoration_tests import solver as solver
from arknights_mower.tests.waiting_network_adaptation_tests import waiting as waiting
from arknights_mower.utils import config, run_order_network, scheduler_task
from arknights_mower.utils import solver as solver_utils
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.dorm_candidates import retained_task_reservations
from arknights_mower.utils.network_adaptation import get_network_adaptation
from arknights_mower.utils.recognize import RecognizeError, Scene
from arknights_mower.utils.run_order_network import (
    begin_run_order_network,
    bind_run_order_network,
)


def _patch_checkpoint(monkeypatch, save):
    for module in (base_schedule, staffing_confirmation):
        monkeypatch.setattr(module, "save_current_state", save)


@pytest.fixture
def confirmation(solver, monkeypatch):
    task, place = prepare_order(solver, monkeypatch, buffer=1, adjusted=False)

    class Clock(datetime):
        seconds = 0.0

        @classmethod
        def now(cls, tz=None):
            return NOW + timedelta(seconds=cls.seconds)

    state = SimpleNamespace(
        solver=solver,
        task=task,
        clock=Clock,
        page="details",
        selected=None,
        physical=ORIGINAL.copy(),
        apply_after=2.4,
        apply_at=None,
        pending_target=None,
        close_on_apply=False,
        hide_after_first_click=False,
        clicks=[],
        click_states=[],
        saved_states=[],
        saved_before_first_click=None,
        reads=[],
        sleeps=[],
        first_submission=None,
        cancel_at=None,
        read_error=None,
        read_transform=None,
    )
    monkeypatch.setattr(base_schedule, "datetime", Clock)
    monkeypatch.setattr(base_schedule, "monotonic", lambda: Clock.seconds)
    monkeypatch.setattr(
        solver_utils, "time", SimpleNamespace(monotonic=lambda: Clock.seconds)
    )
    monkeypatch.setattr(run_order_network, "datetime", Clock)
    monkeypatch.setattr(scheduler_task, "datetime", Clock)
    _patch_checkpoint(
        monkeypatch,
        MagicMock(
            side_effect=lambda: (
                state.saved_states.append(
                    copy.deepcopy(getattr(task, "run_order_confirmation_pending", None))
                )
                or True
            )
        ),
    )
    monkeypatch.setattr(base_schedule, "save_exception", MagicMock())
    monkeypatch.setattr(config, "screenshot_avg", 0)
    config.conf.run_order_network_adaptive = True
    config.conf.selection_poll_interval = 0.1
    solver._selection_profile_snapshot = SimpleNamespace(
        mode="xhigh",
        low_frame_rate=False,
        transition_timeout=2.5,
        screenshot_interval=100,
        poll_interval=0.1,
    )
    get_network_adaptation(solver.recog).record(
        "CONNECTING",
        elapsed_seconds=3,
        base_seconds=30,
        observed_at=Clock.now(),
    )
    bind_run_order_network([task], solver.recog, config.conf, Clock.now())
    begin_run_order_network(task, solver.recog, config.conf, Clock.now())
    task.execution_retained = True
    solver.get_order_remaining_time.return_value = 4
    solver.op_data.run_order_rooms[ROOM] = ["但书"]

    def update():
        if state.apply_at is not None and Clock.seconds >= state.apply_at:
            state.physical = state.pending_target.copy()
            state.pending_target = None
            state.apply_at = None
            if state.close_on_apply:
                state.page = "details"

    def sleep(interval=1):
        state.sleeps.append(interval)
        Clock.seconds += interval
        assert Clock.seconds < 30, "一次确认和恢复必须在有限时间内结束"
        if state.cancel_at is not None and Clock.seconds >= state.cancel_at:
            raise MowerExit()
        update()

    def find(name, *args, **kwargs):
        update()
        if name == "confirm_blue" and state.clicks and state.hide_after_first_click:
            return None
        visible = {"confirm_blue": "selection", "room_detail": "details"}
        return (1768, 1015) if visible.get(name) == state.page else None

    def select(names, room, **kwargs):
        assert room == ROOM and state.page == "selection"
        state.selected = names.copy()

    def tap(position, *args, **kwargs):
        if state.page == "details":
            state.page = "selection"
        else:
            assert state.page == "selection"
            assert position == (1768, 1015)
            state.clicks.append((Clock.seconds, state.selected.copy()))
            state.click_states.append(
                copy.deepcopy(getattr(task, "run_order_confirmation_pending", None))
            )
            if state.first_submission is None:
                state.saved_before_first_click = copy.deepcopy(state.saved_states)
                state.first_submission = Clock.seconds
            if state.pending_target is None:
                state.pending_target = state.selected.copy()
                state.apply_at = Clock.seconds + state.apply_after
        sleep(kwargs.get("interval", 1))

    def back(*args, **kwargs):
        state.page = "details" if state.page == "selection" else "map"
        sleep(kwargs.get("interval", args[0] if args else 1))

    def observe(room, *args, **kwargs):
        assert room == ROOM and state.page == "details"
        update()
        if state.first_submission is not None and state.read_error is not None:
            raise state.read_error
        state.reads.append((Clock.seconds, state.physical.copy()))
        place(state.physical)
        rows = [{"agent": name} for name in state.physical]
        return (
            state.read_transform(rows)
            if state.first_submission is not None and state.read_transform
            else rows
        )

    solver.recog.update.side_effect = update
    solver.scene.side_effect = lambda: (
        Scene.INFRA_MAIN
        if state.page == "map"
        else Scene.INFRA_ARRANGE_ORDER
        if state.page == "selection"
        else Scene.INFRA_DETAILS
    )
    solver.find.side_effect = find
    solver.detect_room = MagicMock(
        side_effect=lambda: ROOM if state.page == "details" else ""
    )
    solver.enter_room.side_effect = lambda room: setattr(state, "page", "details")
    solver.turn_on_room_detail.side_effect = lambda room: setattr(
        state, "page", "details"
    )
    solver.back.side_effect = back
    solver.sleep.side_effect = sleep
    solver.tap.side_effect = tap
    solver.choose_agent.side_effect = select
    solver.get_agent_from_room.side_effect = observe
    solver.tap_confirm = base_schedule.BaseSchedulerSolver.tap_confirm.__get__(solver)
    return state


@pytest.fixture
def timed_selection(confirmation, monkeypatch):
    ui = confirmation
    ui.page = "selection"
    ui.selected = ui.task.plan[ROOM].copy()
    ui.close_on_apply = True
    ui.apply_after = 0
    monkeypatch.setattr(config, "screenshot_avg", 500)
    monkeypatch.setattr(base_schedule, "csleep", ui.solver.sleep)
    monkeypatch.setattr(order_execution, "csleep", ui.solver.sleep)
    run_order_network.finish_run_order_network(ui.task, ui.solver.recog)
    config.conf.run_order_delay = 1
    config.conf.run_order_grandet_mode.buffer_time = 8
    # 距出单 23 秒，预定第 15 秒确认。
    ui.task.run_order_calibrated_time = NOW - timedelta(seconds=37)
    return ui


@pytest.mark.parametrize("slow_frames", [(2.5,), (2, 2, 2)])
def test_slow_selection_frames_cannot_advance_first_confirmation(
    timed_selection, slow_frames
):
    ui = timed_selection
    durations = iter(slow_frames)
    observations = []
    scenes = ui.solver.scene.side_effect

    def observe():
        if ui.first_submission is None:
            observations.append(ui.clock.seconds)
            ui.clock.seconds += next(durations, 0.1)
        return scenes()

    ui.solver.scene.side_effect = observe
    ui.solver.tap_confirm(ROOM, {ROOM: ORIGINAL.copy()})

    assert observations[-2:] == pytest.approx([14.5, 15])
    assert ui.first_submission == pytest.approx(15.1)
    assert len(ui.clicks) == 1


@pytest.mark.parametrize("retained", [True, False])
def test_network_overlay_during_final_wait_requires_fresh_selection(
    timed_selection, monkeypatch, retained
):
    ui = timed_selection
    solver = ui.solver
    # 只有清除缓存后才能看到第 14.8 秒出现的联网遮罩。
    monkeypatch.setattr(solver_utils, "csleep", solver.sleep.side_effect)
    solver.sleep = solver_utils.BaseSolver.sleep.__get__(solver)
    update = solver.recog.update.side_effect
    scene = solver.scene.side_effect
    frames = []

    def refresh():
        update()
        frames.append(ui.clock.seconds)

    def observe():
        if 14.8 <= frames[-1] < 15.5:
            return Scene.CONNECTING
        return scene()

    def reconnect():
        assert ui.first_submission is None
        solver.sleep(0.6)
        return True

    def read_roster(names, *, ordered, slot_numbers, quick_check):
        assert names == ui.selected and not ordered and quick_check
        if retained:
            slot_numbers.update({name: i for i, name in enumerate(ui.selected, 1)})
            return ui.selected
        return None

    solver.recog.update.side_effect = refresh
    solver.scene.side_effect = observe
    solver.waiting_solver = MagicMock(side_effect=reconnect)
    solver.require_agent_selection_page = MagicMock()
    solver.wait_for_arranged_agents = MagicMock(side_effect=read_roster)

    solver.tap_confirm(ROOM, {ROOM: ORIGINAL.copy()})

    solver.waiting_solver.assert_called_once_with()
    solver.wait_for_arranged_agents.assert_called_once()
    assert solver.choose_agent.call_count == int(not retained)
    assert ui.first_submission == pytest.approx(15.6)
    assert len(ui.clicks) == 1


@pytest.mark.parametrize("button", ["visible", "missing"])
def test_stuck_confirmation_reads_late_target_without_more_clicks(confirmation, button):
    ui = confirmation
    ui.hide_after_first_click = button == "missing"
    ui.apply_after = 3 if ui.hide_after_first_click else 2.4
    expected = ui.task.plan[ROOM].copy()

    ui.solver.agent_arrange_room({}, ROOM, ui.task.plan)

    assert ui.task.plan == {}
    assert ui.physical == expected
    assert len(ui.clicks) <= 4
    assert ui.solver.choose_agent.call_count == 1
    if button == "visible":
        assert any(at > ui.first_submission and row == ORIGINAL for at, row in ui.reads)
    else:
        assert ui.clock.seconds - ui.first_submission <= 2.4 + 3 + 0.2 + 1e-6
        deadlines = {
            pending["expires_at"]
            for pending in ui.saved_states
            if pending and pending["expires_at"] is not None
        }
        assert len(deadlines) == 1
    assert ui.reads[-1][1] == expected
    assert not getattr(ui.task, "run_order_confirmation_pending", None)


@pytest.mark.parametrize("wrong_room", [False, True])
def test_failed_room_return_does_not_extend_confirmation_deadline(
    confirmation, wrong_room
):
    ui = confirmation
    solver = ui.solver
    original_scene = solver.scene.side_effect
    original_back = solver.back.side_effect
    original_detect_room = solver.detect_room.side_effect
    original_time = ui.task.time
    returns = []

    def back(interval=1):
        if ui.page == "selection":
            returns.append(ui.clock.seconds)
            if wrong_room:
                ui.page = "details"
            solver.sleep(interval)
        else:
            original_back(interval)

    solver.back.side_effect = back
    solver.scene.side_effect = lambda: (
        Scene.INFRA_ARRANGE_ORDER if ui.page == "selection" else original_scene()
    )
    solver.detect_room.side_effect = lambda: (
        "room_1_2" if wrong_room and returns else original_detect_room()
    )

    with pytest.raises(base_schedule.RunOrderConfirmationUnresolved):
        solver.agent_arrange(ui.task.plan)

    if wrong_room:
        assert len(returns) == 1
    else:
        assert len(returns) == 2
        assert returns[1] - returns[0] == pytest.approx(2.5)
    assert ui.clock.seconds == pytest.approx(returns[0] + 3)
    pending = ui.task.run_order_confirmation_pending
    assert pending["expires_at"] == NOW + timedelta(seconds=returns[0] + 3)
    assert pending["submitted"] and pending["exhausted"]
    assert ui.task.time == original_time
    assert ui.task.plan == {ROOM: ORIGINAL}
    assert ui.task.run_order_restore_pending
    assert len(ui.clicks) == 4
    assert all(at < ui.first_submission for at, _ in ui.reads)
    solver.accept_order.assert_not_called()


def test_insertion_and_restoration_confirm_their_own_target_rosters(
    confirmation, caplog, monkeypatch
):
    ui = confirmation
    inserted = ui.task.plan[ROOM].copy()
    original_time = ui.task.time
    ui.solver.op_data.update_facility_state(ROOM, "trade", "lmd")
    monkeypatch.setattr(base_schedule.logger, "handlers", [caplog.handler])
    monkeypatch.setattr(base_schedule.logger, "propagate", False)
    monkeypatch.setattr(base_schedule.logger, "disabled", False)
    caplog.set_level(logging.INFO, logger=base_schedule.logger.name)

    ui.solver.agent_arrange(ui.task.plan)

    assert ui.task.time == original_time
    assert ui.task.plan == {}
    assert ui.physical == ORIGINAL
    assert ui.solver.choose_agent.call_count == 2
    assert 1 <= sum(row == inserted for _, row in ui.clicks) <= 4
    assert 1 <= sum(row == ORIGINAL for _, row in ui.clicks) <= 4
    assert all(
        pending["restoring"] is (row == ORIGINAL)
        for (_, row), pending in zip(ui.clicks, ui.click_states)
    )
    observed = [row for _, row in ui.reads]
    assert observed[0] == observed[-1] == ORIGINAL
    assert inserted in observed
    assert not getattr(ui.task, "run_order_confirmation_pending", None)
    assert not getattr(ui.task, "run_order_restore_pending", False)
    assert not hasattr(ui.task, "run_order_original_roster")
    deadlines = {
        (tuple(pending["target"]), pending["expires_at"])
        for pending in ui.saved_states
        if pending and pending["expires_at"] is not None
    }
    assert len(deadlines) == 2
    assert dict(deadlines)[tuple(inserted)] < dict(deadlines)[tuple(ORIGINAL)]
    ui.solver.accept_order.assert_called_once_with(verify=True)
    ui.solver.drone.assert_not_called()
    confirmations = [
        record for record in caplog.records if record.getMessage().startswith("已确认 ")
    ]
    assert [record.getMessage() for record in confirmations] == [
        "已确认 [[operator:但书]]、[[operator:槐琥]] 进驻 贸易站 B101",
        "已确认 [[operator:陈]]、[[operator:槐琥]] 进驻 贸易站 B101",
    ]
    assert [record.log_agents for record in confirmations] == [inserted, ORIGINAL]
    assert all(record.log_room == ROOM for record in confirmations)


@pytest.mark.parametrize("restoration_succeeds", [True, False])
@pytest.mark.parametrize("real_sleep", [False, True])
def test_observed_failed_restoration_reselects_same_target_with_one_allowance(
    confirmation, monkeypatch, restoration_succeeds, real_sleep
):
    ui = confirmation
    if real_sleep:
        monkeypatch.setattr(solver_utils, "csleep", ui.solver.sleep.side_effect)
        ui.solver.sleep = solver_utils.BaseSolver.sleep.__get__(ui.solver)
    original_time = ui.task.time
    inserted = ui.task.plan[ROOM].copy()
    shared = scheduler_task.SchedulerTask(
        time=ui.clock.now(),
        task_plan={"room_2_1": ["Current", "但书", "龙舌兰"]},
        task_type=scheduler_task.TaskTypes.RUN_ORDER,
        meta_data="room_2_1",
    )
    independent = scheduler_task.SchedulerTask(
        time=ui.clock.now(), task_type=scheduler_task.TaskTypes.DEPOT
    )
    ui.solver.tasks.extend([shared, independent])
    select = ui.solver.choose_agent.side_effect
    tap = ui.solver.tap.side_effect
    restoration_attempts = []

    def choose(names, room, **kwargs):
        select(names, room, **kwargs)
        if names == ORIGINAL:
            restoration_attempts.append(kwargs["choose_error"])
        ui.apply_after = 0
        ui.close_on_apply = True

    def submit(position, *args, **kwargs):
        lost_restore = (
            ui.page == "selection"
            and ui.selected == ORIGINAL
            and (not restoration_succeeds or len(restoration_attempts) == 1)
        )
        if lost_restore:
            ui.apply_after = 100
            ui.close_on_apply = False
        tap(position, *args, **kwargs)
        if lost_restore:
            # 首次恢复点击未生效，退回设施后仍能完整读到跑单驻员。
            ui.pending_target = ui.apply_at = None

    ui.solver.choose_agent.side_effect = choose
    ui.solver.tap.side_effect = submit

    if restoration_succeeds:
        ui.solver.agent_arrange(ui.task.plan)
        assert ui.physical == ORIGINAL
        assert ui.task.plan == {}
        assert not getattr(ui.task, "run_order_restore_pending", False)
        assert not getattr(ui.task, "run_order_confirmation_pending", None)
        assert restoration_attempts == [0, 1]
        assert ui.solver.find_next_task(meta_data="room_2_1") is shared
    else:
        with pytest.raises(Exception, match="检测到安排干员未成功"):
            ui.solver.agent_arrange(ui.task.plan)
        assert restoration_attempts == [0, 1, 2, 3]
        assert ui.physical == inserted
        assert ui.task.plan == {ROOM: ORIGINAL}
        assert ui.task.run_order_restore_pending
        attempts = ui.solver.choose_agent.call_count
        for persisted in (False, True):
            if persisted:
                ui.solver.tasks = pickle.loads(pickle.dumps(ui.solver.tasks))
                ui.task, shared, independent = ui.solver.tasks
            failure = copy.deepcopy(ui.task.execution_failure)
            for _ in range(3):
                ui.clock.seconds += 60
                ui.solver._resume_failed_tasks()
                assert ui.task.execution_failure == failure
                assert ui.solver.find_next_task() is independent
            assert id(shared) in scheduler_task.blocked_run_order_ids(
                ui.solver.tasks, ui.solver.op_data
            )
        assert ui.solver.choose_agent.call_count == attempts
    assert ui.task.time == original_time
    assert sum(row == inserted for _, row in ui.clicks) == 1
    assert any(row == inserted for _, row in ui.reads)
    restore_deadlines = {
        pending["expires_at"]
        for pending in [*ui.saved_states, *ui.click_states]
        if pending and pending["restoring"] and pending["expires_at"] is not None
    }
    assert len(restore_deadlines) == 1
    ui.solver.accept_order.assert_called_once_with(verify=True)
    ui.solver.drone.assert_not_called()


@pytest.mark.parametrize(
    "observation", ["short", "unobserved", "duplicate", "missing", "placeholder"]
)
def test_incomplete_restoration_read_cannot_authorize_reselection(
    confirmation, observation
):
    ui = confirmation
    ui.physical = ui.task.plan[ROOM].copy()
    ui.task.run_order_original_roster = {ROOM: ORIGINAL.copy()}
    ui.task.run_order_restore_pending = True
    ui.task.prepare_run_order_restoration()
    ui.apply_after = 100

    def incomplete(rows):
        if observation == "short":
            return rows[:-1]
        if observation == "unobserved":
            return [{**row, "observed": False} for row in rows]
        if observation == "duplicate":
            return [rows[0], rows[0]]
        if observation == "missing":
            return [{"agent": None}, rows[1]]
        return [{"agent": "Current"}, rows[1]]

    ui.read_transform = incomplete

    with pytest.raises(base_schedule.RunOrderConfirmationUnresolved):
        ui.solver.agent_arrange(ui.task.plan)

    assert ui.solver.choose_agent.call_count == 1
    assert len(ui.clicks) == 4
    assert ui.task.run_order_confirmation_pending["target"] == ORIGINAL
    assert ui.task.run_order_confirmation_pending["exhausted"]
    assert ui.task.plan == {ROOM: ORIGINAL}
    assert ui.task.run_order_restore_pending
    assert ui.task.execution_failure
    ui.solver.accept_order.assert_not_called()


@pytest.mark.parametrize("interrupted", ["read", "network"])
def test_interrupted_restoration_observation_discards_earlier_complete_roster(
    confirmation, interrupted
):
    ui = confirmation
    ui.physical = ui.task.plan[ROOM].copy()
    ui.task.run_order_original_roster = {ROOM: ORIGINAL.copy()}
    ui.task.run_order_restore_pending = True
    ui.task.prepare_run_order_restoration()
    ui.apply_after = 100
    observed = []

    def read(rows):
        observed.append(rows)
        if len(observed) > 1 and interrupted == "read":
            raise solver_utils.ObservationTimeout("本次驻员实读中断")
        return rows

    find = ui.solver.find.side_effect

    def page(name, *args, **kwargs):
        if name == "connecting" and observed and interrupted == "network":
            return True
        return find(name, *args, **kwargs)

    ui.read_transform = read
    ui.solver.find.side_effect = page
    ui.solver.waiting_solver = MagicMock(
        side_effect=solver_utils.ObservationTimeout("联网观察中断")
    )

    with pytest.raises(base_schedule.RunOrderConfirmationUnresolved):
        ui.solver.agent_arrange(ui.task.plan)

    assert observed[0] == [{"agent": name} for name in ui.physical]
    assert ui.solver.choose_agent.call_count == 1
    assert len(ui.clicks) == 4
    assert ui.task.run_order_confirmation_pending["exhausted"]
    assert ui.task.plan == {ROOM: ORIGINAL}
    assert ui.task.execution_failure
    ui.solver.accept_order.assert_not_called()


def test_refresh_at_deadline_requires_new_complete_roster_before_reselection(
    confirmation, monkeypatch
):
    ui = confirmation
    ui.physical = ui.task.plan[ROOM].copy()
    ui.task.run_order_original_roster = {ROOM: ORIGINAL.copy()}
    ui.task.run_order_restore_pending = True
    ui.task.prepare_run_order_restoration()
    original_time = ui.task.time
    ui.apply_after = 100
    observations = []
    expired_refresh = []
    update = ui.solver.recog.update.side_effect

    def read(rows):
        observations.append(bool(expired_refresh))
        return [{**row, "observed": False} for row in rows] if expired_refresh else rows

    def refresh():
        update()
        deadline = ui.solver.__dict__.get("_observation_deadline")
        if observations and deadline is not None and ui.clock.seconds >= deadline:
            expired_refresh.append(ui.clock.seconds)

    ui.read_transform = read
    ui.solver.recog.update.side_effect = refresh
    monkeypatch.setattr(solver_utils, "csleep", ui.solver.sleep.side_effect)
    ui.solver.sleep = solver_utils.BaseSolver.sleep.__get__(ui.solver)

    with pytest.raises(base_schedule.RunOrderConfirmationUnresolved):
        ui.solver.agent_arrange(ui.task.plan)

    assert observations[0] is False and observations[-1] is True
    assert expired_refresh
    assert ui.solver.choose_agent.call_count == 1
    assert len(ui.clicks) == 4
    assert ui.task.time == original_time
    assert ui.task.plan == {ROOM: ORIGINAL}
    assert ui.task.run_order_restore_pending
    assert ui.task.run_order_confirmation_pending["exhausted"]
    assert ui.task.execution_failure
    ui.solver.accept_order.assert_not_called()
    ui.solver.drone.assert_not_called()


def test_normal_confirmed_target_does_not_wait_out_allowance(confirmation):
    ui = confirmation
    ui.apply_after = 0
    ui.close_on_apply = True
    expected = ui.task.plan[ROOM].copy()

    ui.solver.agent_arrange_room({}, ROOM, ui.task.plan)

    assert ui.task.plan == {}
    assert ui.physical == expected
    assert len(ui.clicks) == 1
    assert ui.clock.seconds - ui.first_submission < 1


def test_actual_click_is_preceded_by_saved_submission_responsibility(confirmation):
    ui = confirmation
    ui.apply_after = 0
    ui.close_on_apply = True
    expected = ui.task.plan[ROOM].copy()

    ui.solver.agent_arrange_room({}, ROOM, ui.task.plan)

    submitted = [
        state for state in ui.saved_before_first_click if state and state["submitted"]
    ]
    assert submitted
    assert submitted[0]["target"] == expected
    assert submitted[0]["expires_at"] is None
    assert ui.click_states[0]["submitted"]


@pytest.mark.parametrize("button", ["visible", "missing"])
def test_unbound_insertion_reads_roster_and_collects_before_restoration(
    confirmation, button
):
    ui = confirmation
    del ui.task.run_order_network_timing
    target = ui.task.plan[ROOM].copy()
    appointment = ui.task.time
    ui.hide_after_first_click = button == "missing"
    ui.close_on_apply = True
    # 按钮持续可见时，返回键发出后才显示实际驻员。过渡帧中按钮消失时，房间稍后自行出现。
    ui.apply_after = 2.6 if ui.hide_after_first_click else 1.7
    ui.solver._wait_for_run_order_completion = (
        base_schedule.BaseSchedulerSolver._wait_for_run_order_completion.__get__(
            ui.solver
        )
    )

    def collect(*, verify):
        assert verify
        assert ui.reads[-1][1] == ui.physical == target
        assert ui.clock.seconds >= ui.reads[-1][0] + 4
        assert ui.task.run_order_original_roster == {ROOM: ORIGINAL}
        assert ui.solver.choose_agent.call_count == 1
        ui.hide_after_first_click = False
        ui.apply_after = 0
        return True

    ui.solver.accept_order.side_effect = collect
    ui.solver.agent_arrange(ui.task.plan)

    ui.solver.accept_order.assert_called_once_with(verify=True)
    assert [row for _, row in ui.clicks] == [target] * (
        4 if button == "visible" else 1
    ) + [ORIGINAL]
    assert not any(ui.click_states)
    assert ui.physical == ORIGINAL
    assert ui.task.time == appointment
    assert ui.task.plan == {}
    assert not getattr(ui.task, "run_order_restore_pending", False)


@pytest.mark.parametrize("failure", ["wrong_room", "partial"])
def test_unbound_insertion_requires_target_room_and_complete_roster(
    confirmation, failure
):
    ui = confirmation
    del ui.task.run_order_network_timing
    ui.apply_after = 1.7
    appointment = ui.task.time
    detect = ui.solver.detect_room.side_effect
    if failure == "wrong_room":
        ui.solver.detect_room.side_effect = lambda: (
            "room_1_2" if ui.clicks else detect()
        )
        message = "提交换人后未确认回到"
    else:
        ui.read_transform = lambda rows: [rows[0], dict(rows[1], observed=False)]
        message = "驻员名单未读全"

    with pytest.raises(RecognizeError, match=message):
        ui.solver.agent_arrange(ui.task.plan)

    assert len(ui.clicks) == 4
    assert len(ui.reads) == (1 if failure == "wrong_room" else 2)
    assert ui.task.time == appointment
    assert ui.task.plan == {ROOM: ORIGINAL}
    assert ui.task.run_order_restore_pending
    ui.solver.accept_order.assert_not_called()
    ui.solver.drone.assert_not_called()


@pytest.mark.parametrize("excluded", ["disabled", "unbound", "drone", "grandet_off"])
def test_unprotected_confirmation_preserves_original_retry_limit(
    confirmation, excluded
):
    ui = confirmation
    ui.apply_after = 100
    if excluded == "disabled":
        config.conf.run_order_network_adaptive = False
    elif excluded == "unbound":
        del ui.task.run_order_network_timing
    elif excluded == "drone":
        ui.task.adjusted = True
    else:
        config.conf.run_order_grandet_mode.enable = False

    if excluded in ("disabled", "unbound"):
        with pytest.raises(Exception, match="检测到安排干员未成功"):
            ui.solver.agent_arrange(ui.task.plan)
        assert ui.reads[-1] == (ui.clock.seconds, ORIGINAL)
        assert ui.task.plan == {ROOM: ORIGINAL}
        assert ui.task.run_order_restore_pending
        ui.solver.accept_order.assert_not_called()
    else:
        with pytest.raises(RecognizeError, match="干员确认"):
            ui.solver.agent_arrange_room({}, ROOM, ui.task.plan)

    assert len(ui.clicks) == 4
    assert ui.clock.seconds - ui.first_submission == pytest.approx(
        1.8 if excluded in ("disabled", "unbound") else 1.6
    )
    assert not getattr(ui.task, "run_order_confirmation_pending", None)


def test_unresolved_original_roster_keeps_task_and_one_deadline(confirmation):
    ui = confirmation
    ui.apply_after = 100
    original_time = ui.task.time

    with pytest.raises(RecognizeError):
        ui.solver.agent_arrange(ui.task.plan)

    assert ui.solver.task is ui.task and ui.solver.tasks == [ui.task]
    assert ui.task.time == original_time
    assert ui.task.plan == {ROOM: ORIGINAL}
    assert ui.task.run_order_original_roster == {ROOM: ORIGINAL}
    assert ui.task.run_order_restore_pending
    pending = copy.deepcopy(ui.task.run_order_confirmation_pending)
    assert pending["target"] != ORIGINAL
    assert pending["submitted"]
    assert pending["expires_at"] <= ui.clock.now()
    assert pending["expires_at"] == NOW + timedelta(
        seconds=ui.first_submission + 1.6 + 3
    )
    restored = pickle.loads(pickle.dumps(ui.task))
    assert type(restored.run_order_confirmation_pending) is dict
    assert restored.run_order_confirmation_pending == pending
    assert len(ui.clicks) == 4
    assert ui.solver.choose_agent.call_count == 1
    deadline = pending["expires_at"]

    with pytest.raises(RecognizeError):
        ui.solver.agent_arrange(ui.task.plan)

    assert ui.task.run_order_confirmation_pending["expires_at"] == deadline
    assert ui.task.time == original_time
    assert ui.task.plan == {ROOM: ORIGINAL}
    assert len(ui.clicks) == 4


def test_cancellation_keeps_submitted_confirmation_and_original_roster(confirmation):
    ui = confirmation
    ui.apply_after = 100
    ui.cancel_at = 2.3
    original_time = ui.task.time

    with pytest.raises(MowerExit):
        ui.solver.agent_arrange(ui.task.plan)

    assert ui.task.time == original_time
    assert ui.task.plan == {ROOM: ORIGINAL}
    assert ui.task.run_order_original_roster == {ROOM: ORIGINAL}
    assert ui.task.run_order_restore_pending
    assert ui.task.run_order_confirmation_pending["submitted"]
    assert len(ui.clicks) <= 4


def test_reloaded_expired_confirmation_does_not_grant_another_allowance(confirmation):
    ui = confirmation
    ui.apply_after = 100
    original_time = ui.task.time
    with pytest.raises(RecognizeError):
        ui.solver.agent_arrange(ui.task.plan)
    pending = copy.deepcopy(ui.task.run_order_confirmation_pending)
    resumed = pickle.loads(pickle.dumps(ui.task))
    ui.solver.task = resumed
    ui.solver.tasks = [resumed]
    ui.solver.__dict__.pop("_run_order_confirmation_clock", None)
    before = ui.clock.seconds

    with pytest.raises(RecognizeError):
        ui.solver.agent_arrange(resumed.plan)

    assert resumed.run_order_confirmation_pending == pending
    assert resumed.time == original_time
    assert resumed.plan == {ROOM: ORIGINAL}
    assert ui.clock.seconds == before
    assert len(ui.clicks) == 4
    ui.solver.accept_order.assert_not_called()


@pytest.mark.parametrize("partial", ["missing_slot", "unobserved_slot"])
def test_partial_target_read_does_not_confirm_submission(confirmation, partial):
    ui = confirmation
    if partial == "missing_slot":
        ui.read_transform = lambda rows: rows[:-1]
    else:
        ui.read_transform = lambda rows: [
            {**row, "observed": index != 1} for index, row in enumerate(rows)
        ]

    with pytest.raises(RecognizeError):
        ui.solver.agent_arrange(ui.task.plan)

    assert ui.task.run_order_confirmation_pending["submitted"]
    assert ui.task.run_order_confirmation_pending["exhausted"]
    assert ui.task.run_order_restore_pending
    assert ui.task.plan == {ROOM: ORIGINAL}
    assert len(ui.clicks) <= 4
    ui.solver.accept_order.assert_not_called()


def test_read_failure_preserves_submitted_target_and_original_roster(confirmation):
    ui = confirmation
    ui.read_error = RuntimeError("实读驻员失败")
    original_time = ui.task.time

    with pytest.raises(RuntimeError, match="实读驻员失败"):
        ui.solver.agent_arrange(ui.task.plan)

    assert ui.task.time == original_time
    assert ui.task.plan == {ROOM: ORIGINAL}
    assert ui.task.run_order_original_roster == {ROOM: ORIGINAL}
    assert ui.task.run_order_restore_pending
    assert ui.task.run_order_confirmation_pending["submitted"]
    assert ui.task.run_order_confirmation_pending["expires_at"] is not None
    assert len(ui.clicks) == 4
    ui.solver.accept_order.assert_not_called()


def test_failed_submission_checkpoint_prevents_the_actual_click(
    confirmation, monkeypatch
):
    ui = confirmation
    _patch_checkpoint(monkeypatch, MagicMock(return_value=False))

    with pytest.raises(RecognizeError, match="无法保存干员确认提交状态"):
        ui.solver.agent_arrange(ui.task.plan)

    assert ui.clicks == []
    assert not getattr(ui.task, "run_order_confirmation_pending", {}).get("submitted")
    assert ui.task.run_order_restore_pending
    assert ui.task.plan == {ROOM: ORIGINAL}


def test_raising_submission_checkpoint_prevents_the_actual_click(
    confirmation, monkeypatch
):
    ui = confirmation
    _patch_checkpoint(
        monkeypatch,
        MagicMock(side_effect=OSError("存档写入失败")),
    )

    with pytest.raises(OSError, match="存档写入失败"):
        ui.solver.agent_arrange(ui.task.plan)

    assert ui.clicks == []
    assert not getattr(ui.task, "run_order_confirmation_pending", {}).get("submitted")
    assert ui.task.run_order_restore_pending
    assert ui.task.plan == {ROOM: ORIGINAL}


def test_failed_deadline_checkpoint_keeps_the_submitted_responsibility(
    confirmation, monkeypatch
):
    ui = confirmation
    _patch_checkpoint(
        monkeypatch,
        lambda: ui.task.run_order_confirmation_pending["expires_at"] is None,
    )

    with pytest.raises(RecognizeError, match="无法保存干员确认观察期限"):
        ui.solver.agent_arrange(ui.task.plan)

    assert len(ui.clicks) == 4
    assert ui.task.run_order_confirmation_pending["submitted"]
    assert ui.task.run_order_confirmation_pending["expires_at"] is not None
    assert ui.task.run_order_restore_pending
    assert ui.task.plan == {ROOM: ORIGINAL}


def test_failed_deadline_checkpoint_cannot_be_bypassed_on_reentry(
    confirmation, monkeypatch
):
    ui = confirmation
    ui.apply_after = 100
    _patch_checkpoint(
        monkeypatch,
        lambda: ui.task.run_order_confirmation_pending["expires_at"] is None,
    )
    with pytest.raises(RecognizeError, match="无法保存干员确认观察期限"):
        ui.solver.agent_arrange(ui.task.plan)
    pending = copy.deepcopy(ui.task.run_order_confirmation_pending)
    original_time = ui.task.time
    before = ui.clock.seconds
    _patch_checkpoint(monkeypatch, MagicMock(return_value=True))

    with pytest.raises(RecognizeError):
        ui.solver.agent_arrange(ui.task.plan)

    assert ui.task.run_order_confirmation_pending == pending
    assert ui.task.run_order_confirmation_pending["exhausted"]
    assert ui.clock.seconds == before
    assert ui.task.time == original_time
    assert ui.task.plan == {ROOM: ORIGINAL}
    assert ui.task.run_order_restore_pending
    assert len(ui.clicks) == 4


def test_current_slot_target_is_fixed_before_late_roster_observations(confirmation):
    ui = confirmation
    ui.task.plan[ROOM] = ["但书", "Current"]
    expected = ["但书", ORIGINAL[1]]
    changed_original = [ORIGINAL[0], "斥罪"]
    original_tap = ui.solver.tap.side_effect

    def tap(*args, **kwargs):
        previously_unsubmitted = ui.first_submission is None
        result = original_tap(*args, **kwargs)
        if previously_unsubmitted and ui.first_submission is not None:
            ui.physical = changed_original.copy()
        return result

    ui.solver.tap.side_effect = tap

    ui.solver.agent_arrange_room({}, ROOM, ui.task.plan)

    assert ui.task.plan == {}
    assert ui.physical == expected
    assert all(pending["target"] == expected for pending in ui.click_states)
    assert changed_original in [row for _, row in ui.reads]
    assert ui.task.run_order_original_roster == {ROOM: ORIGINAL}
    assert len(ui.clicks) <= 4


def test_new_timestamp_does_not_release_unresolved_task_but_target_roster_does(
    confirmation,
):
    ui = confirmation
    ui.apply_after = 100
    with pytest.raises(RecognizeError):
        ui.solver.agent_arrange(ui.task.plan)
    ui.solver._retain_failed_task(ui.task, "干员确认结果未决", [ROOM])
    failure = copy.deepcopy(ui.task.execution_failure)
    original_time = ui.task.time
    independent = scheduler_task.SchedulerTask(
        time=ui.clock.now(), task_type=scheduler_task.TaskTypes.DEPOT
    )
    ui.solver.tasks.append(independent)
    for _ in range(3):
        ui.clock.seconds += 60
        for name in ORIGINAL:
            ui.solver.op_data.operators[name].time_stamp = ui.clock.now()
        ui.solver._resume_failed_tasks()
        assert ui.task.execution_failure == failure
        assert ui.task.time == original_time
        assert scheduler_task.find_next_task(ui.solver.tasks) is independent
    ui.physical = ui.task.run_order_confirmation_pending["target"].copy()
    ui.page = "details"
    ui.solver.get_agent_from_room(ROOM)

    ui.solver._resume_failed_tasks()

    assert not getattr(ui.task, "execution_failure", None)
    assert ui.task.time == original_time
    assert ui.task.run_order_confirmation_pending["target"] == ui.physical
    assert len(ui.clicks) == 4


@pytest.mark.parametrize("action", ["sleep", "find", "tap", "back"])
def test_nested_observation_deadline_bounds_real_solver_actions(monkeypatch, action):
    clock = {"seconds": 0.0}
    subject = object.__new__(solver_utils.BaseSolver)
    subject.device = MagicMock()
    subject.recog = SimpleNamespace(
        update=MagicMock(), find=MagicMock(return_value=True)
    )
    monkeypatch.setattr(
        solver_utils, "time", SimpleNamespace(monotonic=lambda: clock["seconds"])
    )
    monkeypatch.setattr(
        solver_utils,
        "csleep",
        lambda seconds: clock.update(seconds=clock["seconds"] + seconds),
    )

    with subject.observation_deadline(2):
        with subject.observation_deadline(10):
            if action == "find":
                assert subject.find("room_detail") is True
                clock["seconds"] = 2
            operation = {
                "sleep": lambda: subject.sleep(10),
                "find": lambda: subject.find("room_detail"),
                "tap": lambda: subject.tap((20, 30), interval=10),
                "back": lambda: subject.back(interval=10),
            }[action]
            with pytest.raises(solver_utils.ObservationTimeout):
                operation()
            with pytest.raises(solver_utils.ObservationTimeout):
                subject.tap((20, 30))
            with pytest.raises(solver_utils.ObservationTimeout):
                subject.back()

    assert clock["seconds"] == 2
    assert "_observation_deadline" not in subject.__dict__
    assert subject.device.tap.call_count == int(action == "tap")
    assert subject.device.send_keyevent.call_count == int(action == "back")
    assert subject.recog.find.call_count == int(action == "find")


def test_nested_network_wait_records_one_bounded_observation_without_restart(
    waiting, monkeypatch
):
    ui = waiting
    advance = ui.solver.sleep
    ui.solver.sleep = solver_utils.BaseSolver.sleep.__get__(ui.solver)
    ui.recog.update = MagicMock()
    monkeypatch.setattr(solver_utils, "csleep", advance)

    with ui.solver.observation_deadline(2.5):
        with pytest.raises(solver_utils.ObservationTimeout):
            ui.solver.waiting_solver()

    assert ui.clock.seconds == 2.5
    assert ui.delays == [1, 1, 0.5]
    observations = get_network_adaptation(ui.recog).observations
    assert len(observations) == 1
    assert observations[0].duration_seconds == 2.5
    assert observations[0].timed_out
    assert "_network_wait_guard" not in ui.recog.__dict__
    assert "_observation_deadline" not in ui.solver.__dict__
    ui.device.exit.assert_not_called()
    ui.solver.check_current_focus.assert_not_called()


def test_nested_room_read_cannot_overrun_confirmation_allowance(
    confirmation, monkeypatch
):
    ui = confirmation
    advance = ui.solver.sleep.side_effect
    read = ui.solver.get_agent_from_room.side_effect
    ui.solver.sleep = solver_utils.BaseSolver.sleep.__get__(ui.solver)
    monkeypatch.setattr(solver_utils, "csleep", advance)

    def delayed_read(*args, **kwargs):
        if ui.first_submission is not None:
            ui.solver.sleep(10)
        return read(*args, **kwargs)

    ui.solver.get_agent_from_room.side_effect = delayed_read

    with pytest.raises(RecognizeError):
        ui.solver.agent_arrange(ui.task.plan)

    assert ui.clock.seconds == pytest.approx(ui.first_submission + 1.6 + 3)
    assert ui.task.run_order_confirmation_pending["exhausted"]
    assert ui.task.run_order_restore_pending
    assert ui.task.plan == {ROOM: ORIGINAL}
    assert len(ui.clicks) == 4
    assert "_observation_deadline" not in ui.solver.__dict__


def test_outer_deadline_does_not_shorten_the_next_ordinary_network_wait(
    waiting, monkeypatch
):
    ui = waiting
    advance = ui.solver.sleep
    ui.solver.sleep = solver_utils.BaseSolver.sleep.__get__(ui.solver)
    ui.recog.update = MagicMock()
    monkeypatch.setattr(solver_utils, "csleep", advance)
    with ui.solver.observation_deadline(2.5):
        with pytest.raises(solver_utils.ObservationTimeout):
            ui.solver.waiting_solver()
    ui.scene_at = lambda elapsed: Scene.INDEX if elapsed >= 3.5 else Scene.CONNECTING

    assert ui.solver.waiting_solver() is True

    assert ui.clock.seconds == 3.5
    ui.device.exit.assert_not_called()
    ui.solver.check_current_focus.assert_not_called()


def test_secondary_confirmation_appearing_during_allowance_is_not_cancelled(
    confirmation,
):
    ui = confirmation
    target = ui.task.plan[ROOM].copy()
    ui.solver._prepare_run_order_confirmation(ROOM, target)
    ui.page = "selection"
    clicks = []
    advance = ui.solver.sleep.side_effect

    def find(name, *args, **kwargs):
        if not clicks:
            return (1768, 1015) if name == "confirm_blue" else None
        if len(clicks) == 1:
            return (
                (1250, 800)
                if name == "arrange_confirm" and ui.clock.seconds >= 2.7
                else None
            )
        return (100, 100) if name == "room_detail" else None

    def tap(position, *args, **kwargs):
        clicks.append(position)
        advance(kwargs.get("interval", 1))

    ui.solver.find.side_effect = find
    ui.solver.tap.side_effect = tap

    ui.solver.tap_confirm(ROOM, {})

    assert len(clicks) == 2
    assert clicks[0] == (1768, 1015)
    assert ui.clock.seconds >= 2.7
    ui.solver.back.assert_not_called()


@pytest.mark.parametrize("expired_at", ["entry", "scene_read"])
def test_expired_outer_deadline_never_restarts_the_game(waiting, expired_at):
    ui = waiting
    if expired_at == "entry":
        ui.clock.seconds = 2.5
    else:

        def scene():
            ui.clock.seconds = 3
            return Scene.CONNECTING

        ui.solver.scene = scene

    with ui.solver.observation_deadline(2.5):
        with pytest.raises(solver_utils.ObservationTimeout):
            ui.solver.waiting_solver()

    ui.device.exit.assert_not_called()
    ui.solver.check_current_focus.assert_not_called()
    assert ui.delays == []


@pytest.fixture
def unseen_pending_target(confirmation):
    ui = confirmation
    ui.apply_after = 100
    with pytest.raises(RecognizeError):
        ui.solver.agent_arrange(ui.task.plan)
    for slot in ui.solver.op_data.plan[ROOM]:
        slot.replacement = []
        slot.group_bindings = []
    assert ui.solver.op_data.get_current_room(ROOM, True) == ORIGINAL
    assert "但书" in ui.task.run_order_confirmation_pending["target"]
    assert "但书" not in ui.task.plan[ROOM]
    return ui


def test_unseen_submitted_target_is_reserved_after_configuration_changes(
    unseen_pending_target,
):
    ui = unseen_pending_target

    names, slots = retained_task_reservations(ui.solver.op_data, [ui.task])

    assert "但书" in names
    assert set(ORIGINAL).issubset(names)
    assert {(ROOM, 0), (ROOM, 1)}.issubset(slots)


def test_unseen_submitted_target_blocks_only_orders_using_its_operators(
    unseen_pending_target,
):
    ui = unseen_pending_target
    shared = scheduler_task.SchedulerTask(
        time=ui.clock.now(),
        task_type=scheduler_task.TaskTypes.RUN_ORDER,
        task_plan={"room_1_2": ["但书"]},
        meta_data="room_1_2",
    )
    other_order = scheduler_task.SchedulerTask(
        time=ui.clock.now(),
        task_type=scheduler_task.TaskTypes.RUN_ORDER,
        task_plan={"room_1_3": ["龙舌兰"]},
        meta_data="room_1_3",
    )
    independent = scheduler_task.SchedulerTask(
        time=ui.clock.now(), task_type=scheduler_task.TaskTypes.DEPOT
    )

    blocked = scheduler_task.blocked_run_order_ids(
        [ui.task, shared, independent, other_order], ui.solver.op_data
    )

    assert id(shared) in blocked
    assert id(independent) not in blocked
    assert id(other_order) not in blocked


def test_cancelled_submission_keeps_reservations_without_an_earlier_failure(
    confirmation,
):
    ui = confirmation
    ui.task.__dict__.pop("execution_retained", None)
    ui.apply_after = 100
    ui.cancel_at = 2.3

    with pytest.raises(MowerExit):
        ui.solver.agent_arrange(ui.task.plan)

    assert ui.task.run_order_confirmation_pending["submitted"]
    restored = pickle.loads(pickle.dumps(ui.task))
    assert restored.retains_execution
    names, _ = retained_task_reservations(ui.solver.op_data, [restored])
    assert set(restored.run_order_confirmation_pending["target"]) <= names


@pytest.mark.parametrize("crash", [False, True])
@pytest.mark.parametrize("elapsed", [8, 35])
def test_restart_before_confirmation_rechecks_the_order(
    timed_selection, monkeypatch, crash, elapsed
):
    ui = timed_selection
    s, task = ui.solver, ui.task
    task.run_order_restore_pending = True
    task.run_order_original_roster = {ROOM: ORIGINAL.copy()}
    s._prepare_run_order_confirmation(ROOM, task.plan[ROOM])
    snapshots = []
    _patch_checkpoint(
        monkeypatch,
        lambda: snapshots.append(pickle.dumps(task)),
    )
    ui.cancel_at = 2
    with pytest.raises(MowerExit):
        s.tap_confirm(ROOM, {ROOM: ORIGINAL.copy()})
    assert not ui.clicks
    s._retain_run_order_restoration()
    restored = pickle.loads(snapshots[-1] if crash else pickle.dumps(task))
    s.task, s.tasks = restored, [restored]
    ui.clock.seconds = elapsed
    monkeypatch.setattr(s.op_data, "run_order_plan", lambda room: ["但书", "Current"])
    s._resume_waiting_run_orders()
    s._resume_waiting_run_orders()
    assert restored.time == task.time
    assert restored.meta_data == ROOM
    assert not getattr(restored, "run_order_restore_pending", False)
    assert not getattr(restored, "run_order_confirmation_pending", None)
    assert s.tasks == [restored]
    if elapsed > 23:
        assert restored.type == scheduler_task.TaskTypes.REFRESH_TIME
        assert restored.plan == {}
        return
    assert restored.type == scheduler_task.TaskTypes.RUN_ORDER
    assert restored.plan == {ROOM: ["但书", "Current"]}
    ui.cancel_at = None
    ui.page = "details"
    s.get_order_remaining_time.return_value = 13
    s.agent_arrange(restored.plan)
    assert s.get_order_remaining_time.call_count == 2
    s.accept_order.assert_called_once_with(verify=True)
    assert [row for _, row in ui.clicks] == [["但书", ORIGINAL[1]], ORIGINAL]
    assert ui.physical == ORIGINAL


@pytest.mark.parametrize("adaptive", [False, True])
def test_first_submission_removes_saved_wait(timed_selection, monkeypatch, adaptive):
    ui = timed_selection
    s, task = ui.solver, ui.task
    task.run_order_restore_pending = True
    task.run_order_original_roster = {ROOM: ORIGINAL.copy()}
    if adaptive:
        task.run_order_confirmation_pending = {
            "submitted": False,
            "expires_at": None,
            "exhausted": False,
            "room": ROOM,
            "target": ui.selected,
            "restoring": False,
            "allowance": 2,
        }
    snapshots = []
    _patch_checkpoint(
        monkeypatch,
        lambda: snapshots.append(pickle.dumps(task)),
    )
    s.tap_confirm(ROOM, {ROOM: ORIGINAL.copy()})
    assert ui.clicks
    assert pickle.loads(snapshots[0]).run_order_waiting
    restored = pickle.loads(snapshots[-1])
    assert not hasattr(restored, "run_order_waiting")
    s.tasks = [restored]
    s._resume_waiting_run_orders()
    restored.prepare_run_order_restoration()
    assert restored.plan == {ROOM: ORIGINAL}
    assert restored.meta_data == ""


def test_unbound_wait_cannot_submit_until_cleared_on_disk(timed_selection, monkeypatch):
    ui = timed_selection
    ui.task.run_order_restore_pending = True
    ui.task.run_order_original_roster = {ROOM: ORIGINAL.copy()}
    _patch_checkpoint(monkeypatch, MagicMock(side_effect=[True, False]))
    with pytest.raises(RecognizeError, match="无法保存跑单确认提交状态"):
        ui.solver.tap_confirm(ROOM, {ROOM: ORIGINAL.copy()})
    assert not ui.clicks


def test_restart_keeps_submitted_order_in_restoration(timed_selection):
    ui = timed_selection
    task = ui.task
    task.run_order_waiting = (ROOM, NOW + timedelta(seconds=23))
    task.run_order_original_roster = {ROOM: ORIGINAL.copy()}
    task.run_order_restore_pending = True
    task.run_order_confirmation_pending = {"submitted": True}
    ui.solver._resume_waiting_run_orders()
    assert not hasattr(task, "run_order_waiting")
    task.prepare_run_order_restoration()
    assert task.plan == {ROOM: ORIGINAL}
    assert not task.meta_data
    assert task.run_order_confirmation_pending["submitted"]
