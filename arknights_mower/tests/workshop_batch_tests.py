"""Consecutive workshop tasks share one staff restoration."""

import pickle
from copy import deepcopy
from datetime import datetime, timedelta
from types import MethodType, SimpleNamespace
from unittest.mock import MagicMock

import pytest

from arknights_mower.solvers import base_schedule as base
from arknights_mower.solvers.base_scheduler import infra_dispatch, workshop_batch
from arknights_mower.utils import config, scheduler_task, workshop_automation
from arknights_mower.utils.device.adb_client.server import SharedADBError
from arknights_mower.utils.device.recovery import DeviceRecoveryError
from arknights_mower.utils.operators import Operators
from arknights_mower.utils.plan import Room
from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes


@pytest.fixture
def batch(monkeypatch, offline_maintenance):
    class Clock(datetime):
        current = datetime(2026, 9, 10, 10)

        @classmethod
        def now(cls):
            return cls.current

    monkeypatch.setattr(base, "datetime", Clock)
    monkeypatch.setattr(config.conf, "enable_mastery", False)
    snapshot = SimpleNamespace(
        settings=[
            SimpleNamespace(operator=name, enabled=True, items=[], source="manual")
            for name in ("蜜莓", "年", "空爆", "特克诺")
        ]
    )
    snapshots = MagicMock(return_value=snapshot)
    monkeypatch.setattr(workshop_automation, "workshop_task_snapshot", snapshots)
    # 此套件隔离连续加工的恢复边界；材料真实性由调人前检查套件覆盖。
    monkeypatch.setattr(
        "arknights_mower.utils.workshop_limits.workshop_material_block_reason",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(workshop_batch, "get_inventory_counts", lambda: {})
    save = MagicMock(return_value=True)
    monkeypatch.setattr(workshop_batch, "save_current_state", save)
    errors = MagicMock()
    monkeypatch.setattr(workshop_batch, "save_exception", errors)
    monkeypatch.setattr(infra_dispatch, "save_exception", errors)
    solver = object.__new__(base.BaseSchedulerSolver)
    solver._plan_dorm_recovery = MagicMock(return_value=True)
    rooms = {
        "factory": ["特克诺"],
        "dormitory_1": ["蜜莓", "年", "空爆", "同寝干员", "宿管"],
    }
    solver.op_data = SimpleNamespace(
        refresh_idle_dorm_search=MagicMock(),
        plan=deepcopy(rooms),
        operators={
            name: SimpleNamespace(current_room=room, current_index=i, mood=24)
            for room, names in rooms.items()
            for i, name in enumerate(names)
        },
    )
    solver.tasks = [
        SchedulerTask(
            time=Clock.now() + timedelta(seconds=i * 2),
            task_type=TaskTypes.WORKSHOP,
            meta_data=name,
        )
        for i, name in enumerate(["蜜莓", "年", "空爆"])
    ]
    solver.task = solver.tasks[0]
    solver.back_to_infrastructure = MagicMock()
    solver.enter_room = MagicMock()

    def read_room(room, *args, **kwargs):
        slots = [{"agent": "", "observed": True} for _ in rooms[room]]
        for name, operator in solver.op_data.operators.items():
            if operator.current_room == room:
                slots[operator.current_index]["agent"] = name
        return slots

    solver.get_agent_from_room = MagicMock(side_effect=read_room)
    solver.find = MagicMock(return_value=True)
    solver.backup_plan_solver = MagicMock()
    arrangements = []
    crafts = []

    def arrange(plan, get_time=False):
        if plan == {"factory": [solver.task.meta_data]} and not get_time:
            assert solver._workshop_room_handoff is True
        else:
            assert not getattr(solver, "_workshop_room_handoff", False)
        arrangements.append(deepcopy(plan))
        for room, names in plan.items():
            for i, name in enumerate(names):
                if name == "Current":
                    continue
                for op in solver.op_data.operators.values():
                    if op.current_room == room and op.current_index == i:
                        op.current_room, op.current_index = "", -1
                op = solver.op_data.operators[name]
                op.current_room, op.current_index = room, i

    def craft(name, snapshot):
        assert solver.task.meta_data == name
        assert solver.op_data.operators[name].current_room == "factory"
        crafts.append(name)
        solver.op_data.operators[name].mood = 0
        Clock.current += timedelta(seconds=30)

    solver.agent_arrange = MagicMock(side_effect=arrange)
    solver.generate_product = MagicMock(side_effect=craft)
    return SimpleNamespace(
        solver=solver,
        clock=Clock,
        crafts=crafts,
        arrangements=arrangements,
        errors=errors,
        save=save,
        snapshots=snapshots,
    )


def test_consecutive_operators_restore_factory_and_shared_dorm_only_once(batch):
    batch.solver.infra_main()
    assert batch.crafts == ["蜜莓", "年", "空爆"]
    assert batch.arrangements == [
        {"factory": ["蜜莓"]},
        {"factory": ["年"]},
        {"factory": ["空爆"]},
        {
            "factory": ["特克诺"],
            "dormitory_1": ["蜜莓", "年", "空爆", "Current", "Current"],
        },
    ]
    assert batch.solver.tasks == []
    batch.solver.get_agent_from_room.assert_called_once_with("factory")
    assert batch.solver.task is None
    assert not batch.solver._workshop_room_handoff
    for room, names in batch.solver.op_data.plan.items():
        for i, name in enumerate(names):
            op = batch.solver.op_data.operators[name]
            assert (op.current_room, op.current_index) == (room, i)
    batch.errors.assert_not_called()


@pytest.mark.parametrize("factory_plan", [None, []])
def test_batch_restores_actual_staff_without_static_factory_staff(batch, factory_plan):
    solver = batch.solver
    if factory_plan is None:
        del solver.op_data.plan["factory"]
    else:
        solver.op_data.plan["factory"] = factory_plan
    original = deepcopy(solver.op_data.plan)
    for name, operator in solver.op_data.operators.items():
        operator.name = name
    arrange = solver.agent_arrange.side_effect

    def arrange_without_static_staff(plan, get_time=False):
        cached = Operators.get_current_room(solver.op_data, "factory", True)
        assert len(cached) == 1
        return arrange(plan, get_time)

    solver.agent_arrange.side_effect = arrange_without_static_staff
    solver.infra_main()

    assert batch.crafts == ["蜜莓", "年", "空爆"]
    assert batch.arrangements[-1] == {
        "factory": ["特克诺"],
        "dormitory_1": ["蜜莓", "年", "空爆", "Current", "Current"],
    }
    assert solver.op_data.plan == original
    assert solver.tasks == []
    batch.errors.assert_not_called()


@pytest.mark.parametrize("boundary", ["other", "future", "plan", "release"])
def test_batch_stops_at_task_boundary(batch, boundary):
    solver = batch.solver
    if boundary == "other":
        solver.tasks.insert(
            1,
            SchedulerTask(
                time=batch.clock.now() + timedelta(seconds=1),
                task_type=TaskTypes.SHIFT_ON,
            ),
        )
    elif boundary == "future":
        for task in solver.tasks[1:]:
            task.time += timedelta(hours=1)
    elif boundary == "plan":
        solver.tasks[1].plan = {"factory": ["年"]}
    else:
        solver.task.type = TaskTypes.RELEASE_DORM
    pending = solver.tasks[1:]
    solver.craft_material()
    assert batch.crafts == ["蜜莓"]
    assert len(batch.arrangements) == 2
    assert batch.arrangements[-1]["factory"] == ["特克诺"]
    assert all(any(t is task for t in solver.tasks) for task in pending)
    batch.errors.assert_not_called()


@pytest.mark.parametrize("skip", ["stale", "exhausted"])
def test_skipped_middle_task_does_not_restore_early(batch, skip):
    if skip == "stale":
        snapshot = batch.snapshots.return_value
        batch.snapshots.side_effect = [snapshot, None, snapshot]
    else:
        op = batch.solver.op_data.operators["年"]
        op.mood, op.current_room, op.current_index = 0, "", -1
    batch.solver.infra_main()
    assert batch.crafts == ["蜜莓", "空爆"]
    assert len(batch.arrangements) == 3
    assert batch.arrangements[-1]["dormitory_1"] == [
        "蜜莓",
        "Current",
        "空爆",
        "Current",
        "Current",
    ]
    assert batch.solver.tasks == []
    batch.errors.assert_not_called()


def test_original_factory_operator_can_also_craft_in_the_batch(batch):
    batch.solver.tasks[1].meta_data = "特克诺"
    batch.solver.infra_main()
    assert batch.crafts == ["蜜莓", "特克诺", "空爆"]
    assert len(batch.arrangements) == 4
    assert batch.arrangements[-1]["factory"] == ["特克诺"]
    batch.errors.assert_not_called()


@pytest.mark.parametrize("empty_factory", [False, True])
def test_single_resident_operator_does_not_need_restoration(batch, empty_factory):
    solver = batch.solver
    if empty_factory:
        resident = solver.op_data.operators["特克诺"]
        resident.current_room, resident.current_index = "", -1
    else:
        solver.task.meta_data = "特克诺"
    solver.tasks[:] = solver.tasks[:1]
    solver.infra_main()
    assert len(batch.arrangements) == 1
    batch.errors.assert_not_called()


def test_empty_factory_keeps_first_operator_and_restores_other_borrowed_staff(batch):
    resident = batch.solver.op_data.operators["特克诺"]
    resident.current_room, resident.current_index = "", -1
    batch.solver.infra_main()
    assert batch.crafts == ["蜜莓", "年", "空爆"]
    assert batch.arrangements[-1] == {
        "factory": ["蜜莓"],
        "dormitory_1": ["Current", "年", "空爆", "Current", "Current"],
    }
    batch.errors.assert_not_called()


@pytest.mark.parametrize("change", ["remove", "postpone", "insert", "handoff"])
def test_batch_rechecks_live_queue_before_switching(batch, monkeypatch, change):
    solver = batch.solver
    craft = solver.generate_product.side_effect

    def update_queue(name, snapshot):
        craft(name, snapshot)
        if change == "remove":
            solver.tasks[:] = solver.tasks[:1]
        elif change == "postpone":
            for task in solver.tasks[1:]:
                task.time += timedelta(hours=1)
        else:
            solver.tasks.append(
                SchedulerTask(
                    time=batch.clock.now()
                    + timedelta(seconds=60 if change == "handoff" else -60),
                    task_type=TaskTypes.SWAP_SUPPORT
                    if change == "handoff"
                    else TaskTypes.SHIFT_ON,
                )
            )

    if change == "handoff":
        monkeypatch.setattr(config.conf, "enable_mastery", True)
    solver.generate_product.side_effect = update_queue
    solver.craft_material()
    assert batch.crafts == ["蜜莓"]
    assert len(batch.arrangements) == 2
    batch.errors.assert_not_called()


def test_failure_restores_all_borrowed_operators_and_keeps_unfinished_tasks(batch):
    solver = batch.solver
    craft = solver.generate_product.side_effect

    def fail_second(name, snapshot):
        if name == "年":
            raise RuntimeError("加工失败")
        craft(name, snapshot)

    solver.generate_product.side_effect = fail_second
    pending = solver.tasks[1:]
    solver.infra_main()
    assert batch.crafts == ["蜜莓"]
    assert batch.arrangements[-1] == {
        "factory": ["特克诺"],
        "dormitory_1": ["蜜莓", "年", "Current", "Current", "Current"],
    }
    assert all(any(t is task for t in solver.tasks) for task in pending)
    batch.errors.assert_called_once()


def interrupt_second_operator(batch, failure):
    solver = batch.solver
    first = solver.task
    original_time = first.time
    del solver.op_data.plan["factory"]
    solver.op_data.plan["dormitory_1"] = [
        Room(name, "", []) for name in solver.op_data.plan["dormitory_1"]
    ]
    for name, operator in solver.op_data.operators.items():
        operator.name = name
        operator.time_stamp = batch.clock.now()
    solver.op_data.get_current_room = MethodType(
        Operators.get_current_room, solver.op_data
    )
    saved = []
    before_borrow = []
    arrange = solver.agent_arrange.side_effect
    craft = solver.generate_product.side_effect

    def save():
        saved.append(pickle.dumps(solver.tasks))
        return True

    def borrow(plan, get_time=False):
        before_borrow.append(saved[-1] if saved else None)
        return arrange(plan, get_time)

    def disconnect(name, snapshot):
        if name == "年":
            raise failure
        craft(name, snapshot)

    batch.save.side_effect = save
    solver.agent_arrange.side_effect = borrow
    solver.generate_product.side_effect = disconnect
    with pytest.raises(type(failure)) as raised:
        solver.infra_main()

    assert raised.value is failure
    assert solver.task is first and solver.tasks[0] is first
    assert first.time == original_time
    assert batch.arrangements == [{"factory": ["蜜莓"]}, {"factory": ["年"]}]
    assert [c.args[0] for c in solver.generate_product.call_args_list] == ["蜜莓", "年"]
    assert all(before_borrow)
    initial, handed_off = map(pickle.loads, before_borrow)
    assert initial[0].time == handed_off[0].time == original_time
    assert initial[0].workshop_restore["plan"] == {
        "factory": ["特克诺"],
        "dormitory_1": ["蜜莓", "Current", "Current", "Current", "Current"],
    }
    batch.errors.assert_not_called()
    solver.agent_arrange.side_effect = arrange
    # 只保留已参与交接的两项，验证第二次借人前已持久化两名干员的原槽。
    solver.tasks = handed_off[:2]
    solver.task = solver.tasks[0]
    solver.generate_product.reset_mock()
    solver.get_agent_from_room.reset_mock()
    return solver


@pytest.mark.parametrize("error_type", [DeviceRecoveryError, SharedADBError])
def test_restart_after_second_crafter_disconnect_only_restores_borrowed_slots(
    batch, error_type
):
    solver = interrupt_second_operator(batch, error_type("加工时断线"))
    first = solver.task
    interrupted = error_type("恢复时再次断线")
    arrange = solver.agent_arrange.side_effect
    solver.agent_arrange.side_effect = interrupted
    with pytest.raises(error_type) as raised:
        solver.infra_main()

    assert raised.value is interrupted
    assert solver.task is first and solver.tasks[0] is first
    solver.generate_product.assert_not_called()
    solver._plan_dorm_recovery.assert_not_called()
    batch.errors.assert_not_called()
    solver.tasks = pickle.loads(pickle.dumps(solver.tasks))
    solver.task = solver.tasks[0]

    def restore(plan, get_time=False):
        arrange(plan, get_time)
        solver.get_agent_from_room.reset_mock()

    solver.agent_arrange.side_effect = restore
    solver.infra_main()

    assert batch.arrangements[2:] == [
        {
            "factory": ["特克诺"],
            "dormitory_1": ["蜜莓", "年", "Current", "Current", "Current"],
        }
    ]
    assert {c.args[0] for c in solver.get_agent_from_room.call_args_list} == {
        "factory",
        "dormitory_1",
    }
    assert solver.tasks == []
    assert "factory" not in solver.op_data.plan
    assert solver.op_data.get_current_room("factory", True) == ["特克诺"]
    assert solver.op_data.get_current_room("dormitory_1", True) == [
        "蜜莓",
        "年",
        "空爆",
        "同寝干员",
        "宿管",
    ]
    solver.generate_product.assert_not_called()
    batch.errors.assert_not_called()


def test_restart_never_overwrites_new_dorm_occupant(batch):
    solver = interrupt_second_operator(batch, SharedADBError("共享服务中断"))
    solver.op_data.operators["新入住干员"] = newcomer = SimpleNamespace(
        name="新入住干员",
        current_room="dormitory_1",
        current_index=0,
        mood=10,
        time_stamp=batch.clock.now(),
    )
    solver.infra_main()

    assert any(
        c.args[0] == "dormitory_1" for c in solver.get_agent_from_room.call_args_list
    )
    assert (newcomer.current_room, newcomer.current_index) == ("dormitory_1", 0)
    assert batch.arrangements[2:] == [
        {
            "factory": ["特克诺"],
            "dormitory_1": ["Current", "年", "Current", "Current", "Current"],
        }
    ]
    assert solver.tasks == []
    solver.generate_product.assert_not_called()
    batch.errors.assert_not_called()


def test_unconfirmed_restoration_yields_until_related_room_is_observed(
    batch, monkeypatch
):
    solver = interrupt_second_operator(batch, DeviceRecoveryError("加工时断线"))
    first = solver.task
    original_time = first.time
    monkeypatch.setattr(scheduler_task, "datetime", batch.clock)
    solver.op_data.room_observations = {}
    arrange = solver.agent_arrange
    # 提交成功返回，但现场仍是借调后的名单。
    solver.agent_arrange = MagicMock(return_value=None)
    solver.infra_main()

    solver.agent_arrange.assert_called_once()
    assert solver.tasks and solver.tasks[0] is first
    assert first.time == original_time
    solver.generate_product.assert_not_called()
    solver._plan_dorm_recovery.assert_not_called()

    def next_task():
        solver._resume_failed_tasks()
        solver._protect_priority_tasks()
        return solver.find_next_task()

    # 加工恢复等待新观测时，其他房间的跑单与换班正常派发。
    solver._prepare_shift_cycle = MagicMock()
    solver._prepare_group_shift = MagicMock()
    solver.get_agent_from_room.reset_mock()
    for kind, name in (
        (TaskTypes.RUN_ORDER, "但书"),
        (TaskTypes.SHIFT_OFF, "银灰"),
        (TaskTypes.SHIFT_ON, "陈"),
    ):
        batch.clock.current += timedelta(minutes=5)
        solver.op_data.room_observations["room_1_1"] = batch.clock.now()
        assert next_task() is None
        work = SchedulerTask(
            batch.clock.now(),
            {"room_1_1": [name]},
            kind,
            meta_data="room_1_1" if kind == TaskTypes.RUN_ORDER else "",
        )
        solver.tasks.append(work)
        solver.task = next_task()
        assert solver.task is work
        solver.agent_arrange.reset_mock()
        solver.infra_main()
        solver.agent_arrange.assert_called_once_with(
            work.plan, kind == TaskTypes.SHIFT_OFF
        )
        assert all(task is not work for task in solver.tasks)
        assert next_task() is None
        assert any(task is first for task in solver.tasks)
        assert first.time == original_time
        solver.get_agent_from_room.assert_not_called()

    solver.op_data.room_observations["dormitory_1"] = batch.clock.now()
    solver.task = next_task()
    assert solver.task is first and first.time == original_time
    assert first.retains_execution
    assert all(
        t is not first
        for t in scheduler_task.task_view(solver.tasks, scheduler_task.TaskScope.REPLAN)
    )
    solver.agent_arrange = arrange
    solver.infra_main()
    assert solver.tasks == []
    solver.generate_product.assert_not_called()
    batch.errors.assert_not_called()


@pytest.mark.parametrize("failure", ["save", "unknown"])
def test_borrowing_requires_observed_and_saved_original_roster(batch, failure, caplog):
    solver = batch.solver
    task = solver.task
    when = task.time
    read = solver.get_agent_from_room.side_effect
    solver.op_data.room_observations = {}
    if failure == "save":
        batch.save.return_value = False
    else:
        solver.get_agent_from_room.side_effect = lambda room: [
            {"agent": "", "observed": False}
        ]
    solver.infra_main()

    assert any(t is task for t in solver.tasks)
    assert not getattr(task, "workshop_restore", None)
    assert batch.save.called == (failure == "save")
    solver.agent_arrange.assert_not_called()
    solver.generate_product.assert_not_called()
    for _ in range(3):
        solver._resume_failed_tasks()
        assert solver.find_next_task() is None
    assert task.time == when
    assert (
        len(
            [
                r
                for r in caplog.records
                if r.levelname == "WARNING" and "原班" in r.getMessage()
            ]
        )
        == 1
    )
    assert not any(r.levelname == "ERROR" for r in caplog.records)

    solver.get_agent_from_room.side_effect = read
    batch.save.return_value = True
    solver.op_data.room_observations["factory"] = 1
    solver._resume_failed_tasks()
    solver.task = solver.find_next_task()
    assert solver.task is task and task.time == when
    assert not task.retains_execution
    assert any(
        t is task
        for t in scheduler_task.task_view(solver.tasks, scheduler_task.TaskScope.REPLAN)
    )
    solver.infra_main()
    assert batch.crafts == ["蜜莓", "年", "空爆"]


def test_order_becomes_due_while_reading_workshop_roster(batch, monkeypatch):
    solver = interrupt_second_operator(batch, DeviceRecoveryError("加工时断线"))
    first = solver.task
    monkeypatch.setattr(scheduler_task, "datetime", batch.clock)
    read = solver.get_agent_from_room.side_effect
    order = SchedulerTask(
        batch.clock.now(), {"room_1_1": ["但书"]}, TaskTypes.RUN_ORDER, "room_1_1"
    )

    def read_and_enqueue(room, *args, **kwargs):
        solver.tasks.append(order)
        return read(room, *args, **kwargs)

    solver.get_agent_from_room.side_effect = read_and_enqueue
    solver.agent_arrange.reset_mock()
    solver.infra_main()
    solver.agent_arrange.assert_not_called()
    assert solver.find_next_task() is order
    assert not getattr(first, "execution_failure", None)
    assert first.workshop_restore
    solver.generate_product.assert_not_called()


def test_equal_task_objects_are_consumed_by_identity(batch):
    for task in batch.solver.tasks:
        task.time = batch.clock.now()
    assert batch.solver.tasks[0] == batch.solver.tasks[1]
    batch.solver.infra_main()
    assert batch.crafts == ["蜜莓", "年", "空爆"]
    assert batch.solver.tasks == []


def test_stop_signal_does_not_switch_to_another_operator(batch):
    first = batch.solver.task
    batch.solver.generate_product.side_effect = base.MowerExit()
    with pytest.raises(base.MowerExit):
        batch.solver.craft_material()
    assert batch.solver.task is first
    assert len(batch.solver.tasks) == 3
    assert batch.arrangements == [{"factory": ["蜜莓"]}]
    batch.errors.assert_not_called()


@pytest.mark.parametrize("nearby", [False, True])
@pytest.mark.parametrize("scanned", [False, True])
def test_completed_workshop_refreshes_only_crafters_without_rescanning(
    batch, nearby, scanned
):
    solver = batch.solver
    completed = solver.task
    solver.tasks[:] = [completed]
    pending = SchedulerTask(
        time=batch.clock.now() + timedelta(seconds=45),
        task_type=TaskTypes.REFRESH_TIME,
    )
    if nearby:
        solver.tasks.append(pending)
    solver.op_data.plan["meeting"] = ["同寝干员"]
    unrelated = (6, batch.clock.now())
    solver.op_data.dorm_mood_estimates = {
        "蜜莓": (24, batch.clock.now()),
        "同寝干员": unrelated,
    }
    solver.op_data.operators["同寝干员"].idle_rest_check = "unchanged"
    solver._card_moods_scanned_this_run = scanned
    solver.op_data.refresh_idle_dorm_search = MethodType(
        Operators.refresh_idle_dorm_search, solver.op_data
    )

    def replan(*, scan_moods):
        assert not scan_moods
        assert all(task is not completed for task in solver.tasks)
        assert batch.arrangements[-1]["factory"] == ["特克诺"]
        assert solver.op_data.dorm_mood_estimates == {"同寝干员": unrelated}
        assert solver.op_data.operators["同寝干员"].idle_rest_check == "unchanged"
        return True

    solver._plan_dorm_recovery.side_effect = replan
    solver.craft_material()
    assert solver._card_moods_scanned_this_run == scanned
    assert solver.tasks == ([pending] if nearby else [])
    batch.errors.assert_not_called()


def test_growth_recipe_advance_queues_followup_after_confirmed_inventory(
    batch, monkeypatch
):
    monkeypatch.setattr(config.conf, "workshop_auto_active", True)
    batch.snapshots.return_value.is_current = lambda: False
    enqueue = MagicMock()
    monkeypatch.setattr(workshop_batch, "try_workshop_tasks", enqueue)
    batch.solver._craft_material({})
    enqueue.assert_called_once_with(
        batch.solver.op_data, batch.solver.tasks, minimum_mood=0
    )


def test_workshop_restart_keeps_new_assignment_and_changed_plan(batch):
    solver = interrupt_second_operator(batch, DeviceRecoveryError("加工时断线"))
    solver.op_data.plan["dormitory_1"][0] = "新排班"
    assigned = solver.op_data.operators["年"]
    assigned.current_room, assigned.current_index = "room_1_1", 0
    solver.infra_main()
    assert batch.arrangements[2:] == [{"factory": ["特克诺"]}]
    assert (assigned.current_room, assigned.current_index) == ("room_1_1", 0)
    assert solver.tasks == []
    solver.generate_product.assert_not_called()


def test_workshop_restart_keeps_new_factory_resident_out_of_old_bed(batch):
    solver = interrupt_second_operator(batch, DeviceRecoveryError("加工时断线"))
    # 断线后新排班让第二名借调干员常驻加工站，旧宿舍仍有空位。
    solver.op_data.plan["factory"] = [Room("年", "", [])]
    solver.infra_main()

    assert batch.arrangements[2:] == [
        {"dormitory_1": ["蜜莓", "Current", "Current", "Current", "Current"]}
    ]
    assert solver.op_data.get_current_room("factory", True) == ["年"]
    assert solver.tasks == []
    solver.generate_product.assert_not_called()


def test_workshop_restoration_uses_later_room_observations_before_moving_staff(batch):
    solver = interrupt_second_operator(batch, DeviceRecoveryError("加工时断线"))
    read = solver.get_agent_from_room.side_effect
    resident = solver.op_data.operators["特克诺"]

    def observe(room):
        if room == "dormitory_1":
            resident.current_room, resident.current_index = room, 0
        return read(room)

    solver.get_agent_from_room.side_effect = observe
    solver.infra_main()

    assert batch.arrangements[2:] == [
        {"dormitory_1": ["Current", "年", "Current", "Current", "Current"]}
    ]
    assert (resident.current_room, resident.current_index) == ("dormitory_1", 0)
    assert solver.tasks == []
    solver.generate_product.assert_not_called()


def test_repeated_unreadable_workshop_does_not_replay_or_repeat_warning(batch, caplog):
    solver = interrupt_second_operator(batch, DeviceRecoveryError("加工时断线"))
    first = solver.task
    solver.agent_arrange.reset_mock()
    solver.get_agent_from_room.side_effect = lambda room: [
        {"agent": "", "observed": False}
    ]
    for revision in range(2):
        solver.op_data.room_observations = {"factory": revision}
        solver._resume_failed_tasks()
        solver.task = solver.find_next_task()
        assert solver.task is first
        solver.infra_main()
        assert solver.find_next_task() is None
        assert first.workshop_restore
    solver.agent_arrange.assert_not_called()
    solver.generate_product.assert_not_called()
    assert (
        len(
            [
                r
                for r in caplog.records
                if r.levelname == "WARNING" and "加工原班" in r.getMessage()
            ]
        )
        == 1
    )
    assert not any(r.levelname == "ERROR" for r in caplog.records)


def test_unstarted_workshop_yields_its_time_to_nearby_order_after_readback(
    batch, monkeypatch
):
    solver = batch.solver
    monkeypatch.setattr(scheduler_task, "datetime", batch.clock)
    task = solver.task
    solver.tasks[:] = [task]
    batch.save.return_value = False
    solver.infra_main()
    assert solver.find_next_task() is None
    order = SchedulerTask(
        batch.clock.now() + timedelta(seconds=30),
        {"room_1_1": ["但书"]},
        TaskTypes.RUN_ORDER,
        "room_1_1",
    )
    solver.tasks.append(order)
    solver.op_data.room_observations = {"factory": 1}
    solver._resume_failed_tasks()
    for _ in range(3):
        solver._protect_priority_tasks()
        assert solver.find_next_task() is order
        assert task.time > order.time
    solver.agent_arrange.assert_not_called()
    solver.generate_product.assert_not_called()
