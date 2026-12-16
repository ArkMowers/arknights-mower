"""启动实读完成后先重建普通回班，再从现有队列重新选择任务。"""

import pickle
from datetime import timedelta
from unittest.mock import MagicMock

import pytest

from arknights_mower.solvers import base_schedule, emergency, record
from arknights_mower.tests.calculated_mood_tests import NOW, enable
from arknights_mower.tests.mass_mood_recovery_tests import solver as solver
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.scheduler_task import (
    SchedulerTask,
    TaskScope,
    TaskTypes,
    task_view,
)


@pytest.fixture
def startup(solver, monkeypatch):
    data = enable(solver, monkeypatch)
    monkeypatch.setattr(emergency, "datetime", base_schedule.datetime)
    monkeypatch.setattr(emergency, "save_current_state", lambda: True)
    monkeypatch.setattr(record, "save_agent_action", MagicMock())
    solver.op_data.facility_levels["train"] = 0
    for name in ("冰酿", "闪灵"):
        data.operators[name].current_room = ""
        data.operators[name].current_index = -1
    op = data.operators["伊内丝"]
    data.update_detail(op.name, 20, "dormitory_1", 2, True)
    solver._emergency_startup_pending = True
    solver.defer_backup_plan_until_mood_read = True
    solver._initial_staffing_pending = False
    solver.emergency_state = None
    solver._startup_run_order_check_pending = False
    solver.find = MagicMock(return_value=(1, 1))
    solver.back_to_infrastructure = MagicMock()
    solver.enter_room = MagicMock()
    solver.turn_on_room_detail = MagicMock()
    solver.back = MagicMock()
    solver.skip = MagicMock()
    solver._read_initial_card_mood = MagicMock()
    solver._prepare_group_shift = MagicMock(side_effect=MowerExit)
    reads = []

    def read_room(room, **kwargs):
        reads.append(room)
        if room == "dormitory_1":
            data.update_detail(op.name, 20, room, 2, True)
            solver._recovery_plan_dirty = True

    solver._read_room_mood = MagicMock(side_effect=read_room)
    old = SchedulerTask(
        time=NOW - timedelta(minutes=1),
        task_type=TaskTypes.SHIFT_ON,
        task_plan={op.room: [op.name]},
    )
    solver.task = old
    solver.tasks = [old]
    return solver, op, old, reads


def test_startup_read_replaces_due_ordinary_return_before_any_arrangement(startup):
    solver, op, old, reads = startup
    assert solver.infra_main() is True
    assert "dormitory_1" in reads
    assert not solver._emergency_startup_pending
    assert not solver.defer_backup_plan_until_mood_read
    assert all(task is not old for task in solver.tasks)
    assert solver.task is None
    solver._prepare_group_shift.assert_not_called()
    replacement = next(
        task
        for task in solver.tasks
        if task.type == TaskTypes.SHIFT_ON and op.name in task.plan.get(op.room, [])
    )
    # 无宿管技能的五级宿舍每小时恢复 4；普通回班沿用八分钟提前量。
    assert replacement.time == NOW + timedelta(minutes=52)
    assert replacement.time > NOW
    assert solver.find_next_task() is not old


@pytest.mark.parametrize("protection", ["started", "retained", "explicit", "group"])
def test_startup_read_preserves_protected_arrangements_and_special_tasks(
    startup, protection
):
    solver, op, old, reads = startup
    if protection == "started":
        old.mood_physical_started = True
        old.execution_retained = True
    elif protection == "retained":
        old.execution_retained = True
    elif protection == "explicit":
        old.type = TaskTypes.SELF_CORRECTION
        old.backup_explicit_slots = {(op.room, op.index)}
    else:
        old.group_shift_expected = {"恢复组": True}
    special = SchedulerTask(
        time=NOW + timedelta(hours=3),
        task_type=TaskTypes.SKILL_UPGRADE,
    )
    solver.tasks.append(special)
    original_time, original_plan = old.time, dict(old.plan)
    with pytest.raises(MowerExit):
        solver.infra_main()
    assert "dormitory_1" in reads
    assert any(task is old for task in solver.tasks)
    assert any(task is special for task in solver.tasks)
    assert old.time == original_time and old.plan == original_plan
    solver._prepare_group_shift.assert_called_once_with(old)


def test_unfinished_startup_read_retains_dirty_state_and_original_return(startup):
    solver, op, old, reads = startup
    solver._recovery_plan_dirty = True
    solver._emergency_operation_fits = MagicMock(return_value=False)
    original_time = old.time
    assert solver.infra_main() is True
    assert solver._emergency_startup_pending
    assert solver.defer_backup_plan_until_mood_read
    assert solver._recovery_plan_dirty
    assert any(task is old for task in solver.tasks)
    assert old.time == original_time
    assert not reads
    solver._prepare_group_shift.assert_not_called()


def test_startup_read_keeps_failed_return_object_and_original_time(startup):
    solver, op, old, reads = startup
    solver._retain_failed_task(old, "等待原有安排", [op.room])
    original_time, original_plan = old.time, dict(old.plan)
    solver.planned = solver.todo_task = solver.collect_notification = True
    solver.handle_error = MagicMock(return_value=True)
    assert solver.infra_main() is True
    assert "dormitory_1" in reads
    assert any(task is old for task in solver.tasks)
    assert old.time == original_time and old.plan == original_plan
    assert old.retains_execution
    solver._prepare_group_shift.assert_not_called()


def test_normal_observation_refresh_uses_same_identity_check_before_arrangement(
    startup,
):
    solver, op, old, reads = startup
    solver._emergency_startup_pending = False
    solver.defer_backup_plan_until_mood_read = False
    solver._recovery_plan_dirty = True
    assert solver.infra_main() is True
    assert all(task is not old for task in solver.tasks)
    assert solver.task is None
    assert not reads
    solver._prepare_group_shift.assert_not_called()


@pytest.mark.parametrize("serialized", [False, True])
def test_startup_wait_yields_old_return_until_observation_rebuilds_it(
    startup, serialized
):
    solver, op, old, reads = startup
    solver._recovery_plan_dirty = True
    solver._emergency_operation_fits = MagicMock(return_value=False)
    original_time, original_plan = old.time, dict(old.plan)
    assert solver.infra_main() is True
    assert old not in task_view(solver.tasks, TaskScope.DISPATCH, solver.op_data)
    assert old in task_view(solver.tasks, TaskScope.REPLAN, solver.op_data)
    if serialized:
        solver.tasks = pickle.loads(pickle.dumps(solver.tasks))
        old = next(task for task in solver.tasks if task.type == TaskTypes.SHIFT_ON)
    for _ in range(3):
        solver.task = solver.find_next_task()
        assert solver.task is None
        solver.infra_main()
    assert not reads
    assert old.time == original_time and old.plan == original_plan
    assert not old.retains_execution
    independent = SchedulerTask(NOW, task_type=TaskTypes.CLUE)
    solver.tasks.append(independent)
    solver.task = solver.find_next_task()
    assert solver.task is independent
    solver._run_clue_flow = MagicMock()
    solver.infra_main()
    solver._run_clue_flow.assert_called_once()
    assert independent not in solver.tasks
    assert old in solver.tasks and not reads
    solver._prepare_group_shift.assert_not_called()

    checkpoint = solver._emergency_continuation_checkpoint()
    solver._request_emergency_continuation_observation(checkpoint)
    solver._emergency_operation_fits.return_value = True
    solver.task = None
    solver.planned = solver.todo_task = solver.collect_notification = True
    solver.handle_error = MagicMock(return_value=True)
    solver.infra_main()
    assert "dormitory_1" in reads
    assert not solver._emergency_startup_pending
    assert old not in solver.tasks
    replacement = next(
        task
        for task in solver.tasks
        if task.type == TaskTypes.SHIFT_ON and op.name in task.plan.get(op.room, [])
    )
    assert replacement.time == NOW + timedelta(minutes=52)
    assert replacement in task_view(solver.tasks, TaskScope.DISPATCH, solver.op_data)


def test_startup_wait_clears_dispatch_hold_on_retained_arrangement(startup):
    solver, _, old, reads = startup
    old.execution_retained = True
    solver._emergency_operation_fits = MagicMock(return_value=False)
    solver.infra_main()
    assert old not in task_view(solver.tasks, TaskScope.DISPATCH, solver.op_data)
    checkpoint = solver._emergency_continuation_checkpoint()
    solver._request_emergency_continuation_observation(checkpoint)
    solver._emergency_operation_fits.return_value = True
    solver.task = old
    with pytest.raises(MowerExit):
        solver.infra_main()
    assert reads and not solver._emergency_startup_pending
    assert old in task_view(solver.tasks, TaskScope.DISPATCH, solver.op_data)
    assert old.retains_execution


def test_startup_completion_snapshot_releases_retained_task_hold(startup, monkeypatch):
    solver, _, old, _ = startup
    old.execution_retained = True
    solver._emergency_operation_fits = MagicMock(return_value=False)
    solver.infra_main()
    assert old not in task_view(solver.tasks, TaskScope.DISPATCH, solver.op_data)
    monkeypatch.setattr(emergency.config.conf, "automatic_rescue_enable", False)
    monkeypatch.setattr(emergency.config.conf, "test_mood_calculation", False)
    saved = []

    def save():
        saved.append(
            pickle.loads(
                pickle.dumps((solver._emergency_startup_pending, solver.tasks))
            )
        )
        return True

    monkeypatch.setattr(emergency, "save_current_state", save)
    checkpoint = solver._emergency_continuation_checkpoint()
    solver._request_emergency_continuation_observation(checkpoint)
    solver._emergency_operation_fits.return_value = True
    solver.task = old
    with pytest.raises(MowerExit):
        solver.infra_main()
    pending, tasks = saved[-1]
    assert not pending
    retained = next(task for task in tasks if task.type == TaskTypes.SHIFT_ON)
    assert retained.retains_execution
    assert retained in task_view(tasks, TaskScope.DISPATCH, solver.op_data)


@pytest.mark.parametrize("reliable", [False, True])
@pytest.mark.parametrize("yielding", [False, True])
def test_startup_training_uses_initial_priority_read_once_before_other_facilities(
    startup, monkeypatch, reliable, yielding
):
    from arknights_mower.solvers import mastery_reader

    class Clock(base_schedule.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromisoformat(NOW.isoformat())

    monkeypatch.setattr(base_schedule, "datetime", Clock)
    monkeypatch.setattr(emergency, "datetime", Clock)
    solver, _, _, reads = startup
    solver._state_restore_complete = True
    solver._initial_mood_refresh_rooms = {"train", "dormitory_1"}
    solver.op_data.facility_levels["train"] = 3
    solver.last_train_mood_read = NOW
    solver.last_train_mood_attempt = NOW
    monkeypatch.setattr(emergency.config.conf, "enable_mastery", True)
    observations = []

    def read_room(*args, **kwargs):
        assert solver._state_restore_complete is True
        assert "dormitory_1" not in reads
        reads.append("train")
        observations.append("train")
        return mastery_reader.RoomState(
            "empty" if reliable else "unknown",
            slots_reliable=reliable,
            read_failed=not reliable,
        ), []

    monkeypatch.setattr(mastery_reader, "read_room_state", read_room)
    monkeypatch.setattr(mastery_reader, "reconcile_short", MagicMock())
    if yielding:
        special = SchedulerTask(
            NOW + timedelta(seconds=30), task_type=TaskTypes.SWAP_SUPPORT
        )
        solver.tasks.append(special)
        for _ in range(3):
            assert solver._read_agent_mood() is False
            assert observations == ["train"]
            assert "dormitory_1" in solver._initial_mood_refresh_rooms
        solver.tasks.remove(special)
    assert solver.infra_main() is True
    assert observations == ["train"]
    assert reads.index("train") < reads.index("dormitory_1")
    assert "train" not in solver._initial_mood_refresh_rooms
    assert not solver._emergency_startup_pending


def test_startup_checks_trades_then_reads_training_in_overview_order(
    startup, monkeypatch
):
    from arknights_mower.solvers import mastery_reader, staffing_overview
    from arknights_mower.utils.staffing_overview import Slot

    solver, _, _, _ = startup
    solver.op_data.facility_levels["train"] = 3
    solver.op_data.run_order_rooms = {"room_1_1": {}, "room_1_3": {}}
    solver.op_data.plan["room_1_2"][0].facility = "贸易站"
    solver._startup_mood_observations = {
        "room_1_3": solver._room_mood_signature("room_1_3")
    }
    monkeypatch.setattr(emergency.config.conf, "enable_mastery", True)
    state = mastery_reader.RoomState("empty", slots_reliable=True)
    monkeypatch.setattr(mastery_reader, "read_room_state", lambda *a, **kw: (state, []))
    monkeypatch.setattr(mastery_reader, "reconcile_short", MagicMock())
    entries = []
    solver.enter_room.side_effect = lambda room, **_: entries.append(("room", room))
    solver.recog = MagicMock(spec=staffing_overview.Recognizer)

    def enter_overview(session, room):
        entries.append(("overview", room))
        return True

    monkeypatch.setattr(staffing_overview.StaffingOverview, "enter", enter_overview)
    monkeypatch.setattr(
        staffing_overview.StaffingOverview, "training_idle", lambda session: True
    )

    def training(session, map_idle):
        assert map_idle
        entries.append(("overview", "train"))
        return staffing_overview.OverviewReading((Slot(), Slot()), NOW, None)

    monkeypatch.setattr(
        staffing_overview.StaffingOverview, "read_idle_training", training
    )
    solver.get_agent_from_room = MagicMock(return_value=[])
    solver._initialize_startup_facilities()
    assert entries[:2] == [
        ("room", "room_1_1"),
        ("room", "room_1_2"),
    ]
    assert entries.index(("overview", "train")) < entries.index(
        ("overview", "dormitory_1")
    )
    assert ("overview", "dormitory_1") in entries
    assert all(path == "overview" for path, _ in entries[2:])
    assert all(room != "room_1_3" for _, room in entries)

    solver._initial_mood_refresh_rooms = {"room_1_1", "room_1_2"}
    solver._read_agent_mood()
    assert entries[-2:] == [("overview", "room_1_1"), ("overview", "room_1_2")]


def test_startup_facilities_validate_restored_recovery_before_training_read(
    startup, monkeypatch
):
    from arknights_mower.solvers import mastery_reader

    solver, _, _, _ = startup
    solver._initial_mood_refresh_rooms = {"train", "dormitory_1"}
    solver.op_data.facility_levels["train"] = 3
    solver.emergency_state = {}
    events = []
    solver._emergency_validate_state = MagicMock(
        side_effect=lambda: events.append("validate")
    )
    monkeypatch.setattr(emergency.config.conf, "enable_mastery", True)

    def read_room(*args, **kwargs):
        events.append("train")
        return mastery_reader.RoomState("empty", slots_reliable=True), []

    monkeypatch.setattr(mastery_reader, "read_room_state", read_room)
    monkeypatch.setattr(mastery_reader, "reconcile_short", MagicMock())
    assert solver.infra_main() is True
    assert events == ["validate", "train"]
