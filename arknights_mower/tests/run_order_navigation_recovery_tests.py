"""读单返回或跑单选人入口失败后，在安全的基建首页核对一次房间。"""

import copy
import pickle
from datetime import timedelta
from unittest.mock import Mock

import pytest

from arknights_mower.tests.run_order_restoration_observation_tests import (
    ROOM,
)
from arknights_mower.tests.run_order_restoration_observation_tests import (
    paused_restoration as paused_restoration,
)
from arknights_mower.tests.scheduler_recovery_preservation_tests import (
    scheduler as scheduler,
)
from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes

RETURN_FAILED = "读单后返回键未生效，保留订单刷新任务"
ENTRY_FAILED = "未成功进入干员选择界面"


@pytest.fixture(params=["refresh", "insert", "restore"])
def navigation_failure(paused_restoration, request, monkeypatch):
    case = paused_restoration
    solver, base = case.solver, case.scheduler.module
    now = case.scheduler.clock.now()
    if request.param == "restore":
        task = case.restore
        del task.execution_failure
    else:
        agents = solver.op_data.operators
        agents["但书"]._current_room, agents["但书"].current_index = "", -1
        agents["图耶"]._current_room, agents["图耶"].current_index = ROOM, 0
        agents["图耶"].time_stamp = now
        solver.read_screen.return_value = "图耶"
        if request.param == "refresh":
            task = SchedulerTask(now, task_type=TaskTypes.REFRESH_TIME, meta_data=ROOM)
        else:
            task = SchedulerTask(now, {ROOM: ["但书"]}, TaskTypes.RUN_ORDER, ROOM)
    case.stage = request.param
    case.task = solver.task = task
    solver.tasks = [task]
    case.plan, case.time = copy.deepcopy(task.plan), task.time
    solver.planned = solver.todo_task = solver.collect_notification = True
    solver.back_to_infrastructure = Mock()
    solver._refresh_observed_recovery_tasks = Mock()
    solver._refresh_workshop_inventory = Mock()
    solver._schedule_maintenance_backup_check = Mock()
    solver._idle_sleep = Mock()
    monkeypatch.setattr(base, "sync_replacement_checks", Mock())
    case.persisted = []

    def save():
        solver.enter_room.assert_not_called()
        case.persisted.append(pickle.loads(pickle.dumps(solver.tasks)))
        return True

    case.save = Mock(side_effect=save)
    monkeypatch.setattr(base, "save_current_state", case.save)
    solver.agent_arrange = Mock(side_effect=Exception(ENTRY_FAILED))

    def countdown(room, **kwargs):
        solver.scene.return_value = base.Scene.ORDER_LIST
        solver._return_after_order_countdown(room)

    elapsed = iter(range(0, 1200, 60))
    monkeypatch.setattr(base, "monotonic", lambda: next(elapsed))
    solver._read_run_order_time = Mock(side_effect=countdown)
    solver.get_agent_from_room = Mock(wraps=solver.get_agent_from_room)
    assert solver.transition() is None
    if request.param == "refresh":
        assert solver._order_return_unresolved == base.Scene.ORDER_LIST
        assert solver._order_return_room == ROOM
        assert solver.back.call_count == 2
        solver.scene.return_value = base.Scene.INFRA_MAIN
        assert not solver._observe_failed_arrangement_confirmation()
        assert solver.transition() is None
        assert "_order_return_unresolved" not in vars(solver)
        assert "_order_return_room" not in vars(solver)

    case.reason = RETURN_FAILED if request.param == "refresh" else ENTRY_FAILED
    assert task.execution_failure["reason"] == case.reason
    assert solver.tasks == [task]
    assert solver.find_next_task() is None
    solver.get_agent_from_room.assert_not_called()
    case.order.plan = {"room_2_1": ["龙舌兰"]}
    solver.tasks.append(case.order)
    assert solver.find_next_task() is case.order
    return case


def test_room_observation_reopens_order_before_idle(navigation_failure):
    case = navigation_failure
    solver, task = case.solver, case.task
    revision = solver.op_data.room_observations[ROOM]

    assert case.scheduler.module.SceneGraphSolver.run(solver) is True

    solver.get_agent_from_room.assert_called_once_with(ROOM, strict_observation=True)
    assert solver.op_data.room_observations[ROOM] == revision + 1
    assert case.persisted[0][0].order_navigation_observations == {ROOM: case.stage}
    assert solver.find_next_task() is task
    assert not getattr(task, "execution_failure", None)
    assert task.time == case.time and task.plan == case.plan
    assert solver.agent_arrange.call_count + solver._read_run_order_time.call_count == 1
    solver.rest_until_next_task()
    solver._idle_sleep.assert_not_called()
    case.scheduler.io.assert_not_called()


@pytest.mark.parametrize("mode", ["partial", "missing_revision", "error"])
def test_consumed_read_survives_restart_until_a_real_observation(
    navigation_failure, mode
):
    case = navigation_failure
    solver, task = case.solver, case.task
    read = solver.get_agent_from_room

    def incomplete(*args, **kwargs):
        resident = solver.read_screen.return_value
        solver.op_data.operators[resident].time_stamp = (
            case.scheduler.clock.now() + timedelta(seconds=1)
        )
        if mode == "error":
            raise RuntimeError("未能读取房间")
        if mode == "partial":
            return [{"agent": "", "observed": False}]
        return [{"agent": resident}]

    solver.get_agent_from_room = Mock(side_effect=incomplete)
    assert solver.infra_main() is True
    assert task.execution_failure
    assert case.save.call_count == 1
    for _ in range(3):
        solver.infra_main()
        assert solver.find_next_task() is case.order
    solver.get_agent_from_room.assert_called_once_with(ROOM, strict_observation=True)
    solver.tasks = case.persisted[-1]
    task, order = solver.tasks
    solver._retain_failed_task(task, case.reason, [ROOM])
    for _ in range(3):
        solver.infra_main()
        assert solver.find_next_task() is order
    solver.get_agent_from_room.assert_called_once()
    assert case.save.call_count == 1

    revision = solver.op_data.room_observations[ROOM]
    rows = read(ROOM, strict_observation=True)
    assert solver.op_data.room_observations[ROOM] > revision, rows
    solver.rest_until_next_task()
    solver._idle_sleep.assert_not_called()
    assert solver.find_next_task() is task
    assert task.time == case.time and task.plan == case.plan
    assert not getattr(task, "execution_failure", None)
    case.scheduler.io.assert_not_called()


def test_unrelated_order_goes_first_and_failed_save_cannot_start_read(
    navigation_failure,
):
    case = navigation_failure
    solver, task = case.solver, case.task
    independent = SchedulerTask(
        case.scheduler.clock.now(),
        {"room_3_1": ["伺夜"]},
        TaskTypes.RUN_ORDER,
        "room_3_1",
    )
    solver.tasks.append(independent)
    solver.task = independent
    solver.agent_arrange = Mock()
    solver.infra_main()
    solver.agent_arrange.assert_called_once()
    assert task.execution_failure
    assert all(t is not independent for t in solver.tasks)
    solver.get_agent_from_room.assert_not_called()
    case.save.assert_not_called()

    case.save.side_effect = None
    case.save.return_value = False
    for _ in range(3):
        solver.infra_main()
    case.save.assert_called_once()
    solver.get_agent_from_room.assert_not_called()
    assert task.execution_failure
    assert solver.find_next_task() is case.order
    assert task.time == case.time and task.plan == case.plan
    case.scheduler.io.assert_not_called()


def test_observation_requires_map_and_room_budget(navigation_failure):
    case = navigation_failure
    solver, task = case.solver, case.task
    solver.scene.return_value = case.scheduler.module.Scene.RIIC_OPERATOR_SELECT
    assert solver._observe_failed_arrangement_confirmation() is False
    solver.scene.return_value = case.scheduler.module.Scene.INFRA_MAIN
    case.order.time = case.scheduler.clock.now() + timedelta(seconds=5)
    assert solver._observe_failed_arrangement_confirmation() is False
    assert task.execution_failure
    solver.get_agent_from_room.assert_not_called()
    case.save.assert_not_called()
    case.order.time += timedelta(minutes=10)
    assert solver.infra_main() is True
    assert solver.find_next_task() is task
    solver.get_agent_from_room.assert_called_once_with(ROOM, strict_observation=True)
    case.scheduler.io.assert_not_called()


def test_navigation_read_does_not_renew_or_consume_confirmation_recovery(
    navigation_failure,
):
    case = navigation_failure
    solver, task = case.solver, case.task
    assert solver.transition() is True
    assert solver.find_next_task() is task
    solver._retain_failed_task(task, case.reason, [ROOM])
    assert not solver._observe_failed_arrangement_confirmation()
    solver.get_agent_from_room.assert_called_once()
    if task is case.restore:
        solver.enter_room.reset_mock()
        solver._retain_failed_task(task, "干员确认点击未生效，返回房间重试", [ROOM])
        assert solver._observe_failed_arrangement_confirmation()
        assert solver.get_agent_from_room.call_count == 2
        assert solver.find_next_task() is task
    case.scheduler.io.assert_not_called()


def test_unknown_errors_do_not_grant_navigation_read(navigation_failure):
    case = navigation_failure
    solver, task = case.solver, case.task
    reason = (
        "读单后未知错误"
        if task.type == TaskTypes.REFRESH_TIME
        else "跑单选人页未知错误"
    )
    solver._retain_failed_task(task, reason, [ROOM])
    assert solver._observe_failed_arrangement_confirmation() is False
    assert task.execution_failure
    solver.get_agent_from_room.assert_not_called()
    case.save.assert_not_called()
    case.scheduler.io.assert_not_called()


@pytest.mark.parametrize("navigation_failure", ["refresh"], indirect=True)
def test_direct_refresh_after_observation_cannot_repeat_same_navigation_error(
    navigation_failure,
):
    case = navigation_failure
    solver, task = case.solver, case.task
    assert solver.transition() is True
    assert solver.find_next_task() is task
    case.scheduler.clock.current += timedelta(seconds=1)
    solver._fill_empty_dorms = Mock()
    solver._read_run_order_time.reset_mock()
    solver._read_run_order_time.side_effect = case.scheduler.module.RecognizeError(
        "未成功进入订单或制造详情界面"
    )
    for _ in range(4):
        solver.run()
        if getattr(task, "execution_failure", None):
            break
        solver.rest_until_next_task()
        if solver.find_next_task() is not task:
            break
    solver._read_run_order_time.assert_called_once()
    solver.get_agent_from_room.assert_called_once()
    assert solver.find_next_task() is case.order
    assert task.time == case.time and task.execution_failure
    case.scheduler.io.assert_not_called()

    case.order.time += timedelta(hours=4)
    case.scheduler.clock.current += timedelta(hours=3)
    solver._resume_failed_tasks()
    assert task.execution_failure
    solver._read_agent_mood(rooms={ROOM})
    assert solver.get_agent_from_room.call_count == 2
    solver.rest_until_next_task()
    assert solver.find_next_task() is task
    assert not getattr(task, "execution_failure", None)
    assert task.time == case.time
    case.scheduler.io.assert_not_called()


@pytest.mark.parametrize("navigation_failure", ["refresh"], indirect=True)
@pytest.mark.parametrize("entry_failed", [True, False])
def test_first_direct_read_only_recovers_order_page_entry(
    navigation_failure, entry_failed
):
    case = navigation_failure
    solver = case.solver
    task = SchedulerTask(case.time, task_type=TaskTypes.REFRESH_TIME, meta_data=ROOM)
    solver.tasks, solver.task = [task, case.order], task
    reason = "未成功进入订单或制造详情界面" if entry_failed else "订单数字未确认"
    solver._read_run_order_time.side_effect = case.scheduler.module.RecognizeError(
        reason
    )
    assert solver.transition() is None
    assert task in solver.tasks
    if entry_failed:
        assert task.execution_failure["reason"] == reason
        assert solver.find_next_task() is case.order
        assert solver.transition() is True
        solver.get_agent_from_room.assert_called_once_with(
            ROOM, strict_observation=True
        )
        assert not getattr(task, "execution_failure", None)
        assert solver.find_next_task() is task
    else:
        assert solver.error
        assert not getattr(task, "execution_failure", None)
        solver.get_agent_from_room.assert_not_called()
    assert task.time == case.time
    case.scheduler.io.assert_not_called()


@pytest.mark.parametrize("navigation_failure", ["refresh"], indirect=True)
@pytest.mark.parametrize("change", ["cleared", "removed", "replaced"])
def test_direct_refresh_discarded_during_read_cannot_retain_failure(
    navigation_failure, change
):
    case = navigation_failure
    solver = case.solver
    task = SchedulerTask(case.time, task_type=TaskTypes.REFRESH_TIME, meta_data=ROOM)
    solver.tasks, solver.task = [task, case.order], task

    def entry_failed(room, **kwargs):
        assert room == ROOM
        if change == "cleared":
            task.meta_data = ""
        elif change == "removed":
            solver.tasks.remove(task)
        else:
            solver.tasks[0] = copy.deepcopy(task)
        raise case.scheduler.module.RecognizeError("未成功进入订单或制造详情界面")

    solver._read_run_order_time.side_effect = entry_failed
    assert solver.transition() is None
    assert not getattr(task, "execution_failure", None)
    assert all(not getattr(t, "execution_failure", None) for t in solver.tasks)
    assert solver.error
    assert not solver._observe_failed_arrangement_confirmation()
    solver.get_agent_from_room.assert_not_called()
    case.save.assert_not_called()
    case.scheduler.io.assert_not_called()


@pytest.mark.parametrize("navigation_failure", ["refresh"], indirect=True)
def test_empty_refresh_cannot_open_an_order_page(navigation_failure):
    case = navigation_failure
    solver = case.solver
    task = SchedulerTask(case.time, task_type=TaskTypes.REFRESH_TIME)
    solver.tasks, solver.task = [task, case.order], task
    solver._read_run_order_time.reset_mock()
    assert solver.transition() is None
    solver._read_run_order_time.assert_not_called()
    assert solver.tasks == [case.order]
    assert not getattr(task, "execution_failure", None)
    case.scheduler.io.assert_not_called()
