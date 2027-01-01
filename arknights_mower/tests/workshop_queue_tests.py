"""Delayed workshop tasks must not be regenerated on every planning pass."""

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from arknights_mower.tests.workshop_fixtures import isolate_workshop_inventory
from arknights_mower.utils import (
    config,
    operation_timing,
    scheduler_task,
    workshop_automation,
)
from arknights_mower.utils.config.conf import RIICPart, WorkShopItem
from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes


@pytest.fixture
def queue(monkeypatch):
    isolate_workshop_inventory(monkeypatch)
    monkeypatch.setattr(config, "conf", config.Conf())
    monkeypatch.setattr(operation_timing, "_work_durations", {})
    monkeypatch.setattr(operation_timing, "_dorm_durations", {})
    monkeypatch.setattr(config.conf, "workshop_auto_active", False)
    monkeypatch.setattr(workshop_automation, "restore_if_no_plans", lambda: None)
    settings = [
        RIICPart.WorkShopSetting(
            operator=name,
            items=[WorkShopItem(item_names=["双极纳米片"], upper_limit=10)],
        )
        for name in ("年", "泥岩")
    ]
    monkeypatch.setattr(config.conf, "workshop_settings", settings)
    monkeypatch.setattr(scheduler_task, "get_inventory_counts", lambda: {"糖": 100})
    from arknights_mower.utils import workshop_limits, workshop_recommendation

    monkeypatch.setattr(workshop_limits, "batch_limit", lambda *args, **kwargs: 1)
    monkeypatch.setattr(
        workshop_recommendation, "prioritize_workshop_settings", lambda items: items
    )
    data = SimpleNamespace(
        operators={item.operator: SimpleNamespace(mood=24) for item in settings},
        is_standby=lambda name: False,
    )
    return data, []


def test_repeated_planning_after_run_order_delay_keeps_one_task_per_operator(queue):
    data, tasks = queue
    scheduler_task.try_workshop_tasks(data, tasks)
    original = list(tasks)
    for _ in range(5):
        # 跑单把加工延至五分钟之后，plan_solver 会再次进入加工任务生成。
        for task in tasks:
            task.time = datetime.now() + timedelta(minutes=8)
        scheduler_task.try_workshop_tasks(data, tasks)
    assert len(tasks) == 2
    assert all(task is expected for task, expected in zip(tasks, original))


def test_real_run_order_scheduler_does_not_cause_repeated_workshop_batches(
    queue, monkeypatch
):
    data, tasks = queue
    names = [
        "谬因",
        "蜜莓",
        "缇缇",
        "凯尔希·思衡托",
        "空爆",
        "苏苏洛",
        "莱伊",
        "锡兰",
        "陨星",
    ]
    template = config.conf.workshop_settings[0]
    for name in names:
        config.conf.workshop_settings.append(
            template.model_copy(update={"operator": name})
        )
        data.operators[name] = SimpleNamespace(mood=24)
    now = datetime(2026, 10, 8, 10, 36, 9)

    class FixedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(scheduler_task, "datetime", FixedClock)
    tasks.append(
        SchedulerTask(
            time=now + timedelta(minutes=8),
            task_type=TaskTypes.RUN_ORDER,
            task_plan={"room_2_1": ["但书"]},
            meta_data="room_2_1",
        )
    )
    monkeypatch.setattr(config.conf, "enable_mastery", False)
    monkeypatch.setattr(
        scheduler_task.NewsChecker, "get_update_time", lambda: (None, None)
    )
    order = tasks[0]
    assert scheduler_task.find_next_task(tasks, now + timedelta(minutes=5)) is None
    scheduler_task.try_workshop_tasks(data, tasks)
    original = [task for task in tasks if task.type == TaskTypes.WORKSHOP]
    original_ids = [id(task) for task in original]
    original_names = [task.meta_data for task in original]
    admitted_times = None
    for _ in range(3):
        # 加工批次无法全部完成时，整批延期；重复规划保留同一批待办。
        scheduler_task.try_workshop_tasks(data, tasks)
        scheduler_task.scheduling(tasks, time_now=now)
        pending = [task for task in tasks if task.type == TaskTypes.WORKSHOP]
        assert [id(task) for task in pending] == original_ids
        assert [task.meta_data for task in pending] == original_names
        assert len(set(original_names)) == 11
        assert tasks == [order, *original]
        assert scheduler_task.find_next_task(tasks, now + timedelta(minutes=5)) is None
        assert all(task.time > now + timedelta(minutes=5) for task in pending)
        assert [task.time for task in original] == [
            order.time + timedelta(seconds=offset) for offset in range(1, 12)
        ]
        assert order.time == now + timedelta(minutes=8)
        times = [task.time for task in pending]
        if admitted_times is None:
            admitted_times = times
        assert times == admitted_times


def test_pending_task_only_blocks_same_operator_and_completion_allows_next_run(queue):
    data, tasks = queue
    scheduler_task.try_workshop_tasks(data, tasks)
    remaining = tasks.pop()
    tasks[:] = [remaining]
    scheduler_task.try_workshop_tasks(data, tasks)
    assert [task.meta_data for task in tasks] == ["泥岩", "年"]
    assert tasks[0] is remaining


def test_duplicate_settings_do_not_create_duplicate_tasks(queue):
    data, tasks = queue
    config.conf.workshop_settings *= 2
    scheduler_task.try_workshop_tasks(data, tasks)
    assert [task.meta_data for task in tasks] == ["年", "泥岩"]


@pytest.mark.parametrize("stale", [False, True])
def test_only_current_generation_blocks_new_automatic_work(queue, stale):
    data, tasks = queue
    config.conf.workshop_auto_active = True
    config.conf.workshop_generation = 10
    old = SchedulerTask(task_type=TaskTypes.WORKSHOP, meta_data="年")
    old.workshop_generation = 9 if stale else 10
    tasks.append(old)
    scheduler_task.try_workshop_tasks(data, tasks)
    assert [t.meta_data for t in tasks] == (
        ["年", "年", "泥岩"] if stale else ["年", "泥岩"]
    )


def test_non_workshop_task_for_same_operator_does_not_block(queue):
    data, tasks = queue
    tasks.append(SchedulerTask(task_type=TaskTypes.RELEASE_DORM, meta_data="年"))
    scheduler_task.try_workshop_tasks(data, tasks)
    assert [t.meta_data for t in tasks if t.type == TaskTypes.WORKSHOP] == [
        "年",
        "泥岩",
    ]


def test_growth_continuation_uses_remaining_mood_without_duplicate_tasks(queue):
    data, tasks = queue
    config.conf.workshop_auto_active = True
    config.conf.workshop_generation = 12
    for operator in data.operators.values():
        operator.mood = 16
    old = SchedulerTask(task_type=TaskTypes.WORKSHOP, meta_data="年")
    old.workshop_generation = 11
    tasks.append(old)
    scheduler_task.try_workshop_tasks(data, tasks)
    assert tasks == [old]
    scheduler_task.try_workshop_tasks(data, tasks, minimum_mood=0)
    assert len(tasks) == 3
    assert all(task.workshop_generation == 12 for task in tasks[1:])
    scheduler_task.try_workshop_tasks(data, tasks, minimum_mood=0)
    assert len(tasks) == 3


@pytest.mark.usefixtures("offline_maintenance")
@pytest.mark.parametrize("order_seconds, deferred", [(134, True), (135, False)])
def test_workshop_batch_admission_boundary(queue, order_seconds, deferred):
    _, tasks = queue
    now = datetime(2026, 10, 8, 10, 36, 9)
    batch = [
        SchedulerTask(time=now, task_type=TaskTypes.WORKSHOP, meta_data=name)
        for name in ("年", "泥岩")
    ]
    order = SchedulerTask(
        time=now + timedelta(seconds=order_seconds), task_type=TaskTypes.RUN_ORDER
    )
    tasks[:] = [*batch, order]
    scheduler_task.scheduling(tasks, time_now=now)
    assert tasks == ([order, *batch] if deferred else [*batch, order])
    assert all((task.time > order.time) == deferred for task in batch)


@pytest.mark.usefixtures("offline_maintenance")
@pytest.mark.parametrize(
    "future_second, intervening_work, order_seconds, deferred",
    [(True, False, 160, True), (False, True, 189, True), (False, True, 190, False)],
)
def test_workshop_batch_counts_future_wait_and_intervening_work(
    queue, future_second, intervening_work, order_seconds, deferred
):
    _, tasks = queue
    now = datetime(2026, 10, 8, 10, 36, 9)
    first = SchedulerTask(time=now, task_type=TaskTypes.WORKSHOP, meta_data="年")
    second = SchedulerTask(
        time=now + timedelta(seconds=100 if future_second else 2),
        task_type=TaskTypes.WORKSHOP,
        meta_data="泥岩",
    )
    order = SchedulerTask(
        time=now + timedelta(seconds=order_seconds), task_type=TaskTypes.RUN_ORDER
    )
    tasks[:] = [first, second, order]
    if intervening_work:
        between = SchedulerTask(
            time=now + timedelta(seconds=1),
            task_plan={"room_1_1": ["阿米娅"]},
            task_type=TaskTypes.SHIFT_ON,
        )
        tasks.insert(1, between)
    scheduler_task.scheduling(tasks, time_now=now)
    assert (first.time > order.time) == deferred
    assert (second.time > order.time) == deferred
    if intervening_work:
        assert tasks == (
            [order, first, between, second]
            if deferred
            else [first, between, second, order]
        )
    else:
        assert tasks == [order, first, second]


@pytest.mark.usefixtures("offline_maintenance")
def test_workshop_batch_deferral_preserves_preceding_staffing_prefix(queue):
    _, tasks = queue
    now = datetime(2026, 10, 8, 10, 36, 9)
    shift = SchedulerTask(
        time=now, task_type=TaskTypes.SHIFT_ON, task_plan={"room_1_1": ["阿米娅"]}
    )
    batch = [
        SchedulerTask(
            time=now + timedelta(seconds=i + 1),
            task_type=TaskTypes.WORKSHOP,
            meta_data=name,
        )
        for i, name in enumerate(("年", "泥岩"))
    ]
    order = SchedulerTask(
        time=now + timedelta(seconds=180), task_type=TaskTypes.RUN_ORDER
    )
    tasks[:] = [shift, *batch, order]
    scheduler_task.scheduling(tasks, time_now=now)
    assert tasks == [shift, order, *batch]
    assert shift.time == now
    assert all(task.time > order.time for task in batch)


@pytest.mark.usefixtures("offline_maintenance")
def test_deferred_workshop_batch_is_rechecked_before_later_order(queue, monkeypatch):
    _, tasks = queue
    monkeypatch.setattr(config.conf.run_order_grandet_mode, "enable", False)
    now = datetime(2026, 10, 8, 10, 36, 9)
    batch = [
        SchedulerTask(time=now, task_type=TaskTypes.WORKSHOP, meta_data=name)
        for name in ("年", "泥岩")
    ]
    first = SchedulerTask(
        time=now + timedelta(seconds=70), task_type=TaskTypes.RUN_ORDER
    )
    second = SchedulerTask(
        time=now + timedelta(seconds=285), task_type=TaskTypes.RUN_ORDER
    )
    tasks[:] = [*batch, first, second]
    scheduler_task.scheduling(tasks, time_now=now)
    assert tasks == [first, second, *batch]
    assert all(task.time > second.time for task in batch)
    assert [task.meta_data for task in batch] == ["年", "泥岩"]
