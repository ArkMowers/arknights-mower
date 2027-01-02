"""队列按宿舍合并清退：保留身份、任务边界和失败重试。"""

import copy
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from arknights_mower.tests import dorm_empty_release_tests
from arknights_mower.utils import config, resting_priority
from arknights_mower.utils.operators import Dormitory, Operator
from arknights_mower.utils.plan import Room
from arknights_mower.utils.scene import Scene
from arknights_mower.utils.scheduler_task import (
    SchedulerTask,
    TaskTypes,
    merge_release_dorm,
    plan_metadata,
)

solver = dorm_empty_release_tests.solver
op_data = dorm_empty_release_tests.op_data
ROOM = dorm_empty_release_tests.ROOM


@pytest.fixture
def batch_solver(solver):
    instance, selected = solver
    data = instance.op_data
    data.plan[ROOM][3] = Room("Free", "", [])
    data.dorm.insert(
        0, Dormitory((ROOM, 3), "桃金娘", datetime.now() - timedelta(minutes=3))
    )
    data.dorm[1].time = datetime.now() - timedelta(minutes=2)
    start = datetime.now() - timedelta(seconds=2)
    tasks = []
    for i, name in ((3, "桃金娘"), (4, "空爆")):
        plan = ["Current"] * 5
        plan[i] = "Free"
        tasks.append(
            SchedulerTask(
                time=start,
                task_plan={ROOM: plan},
                task_type=TaskTypes.RELEASE_DORM,
                meta_data=name,
            )
        )
    instance.task, instance.tasks = tasks[0], tasks
    return instance, selected


def run_batch(instance, action=None):
    merge_release_dorm(instance.tasks, 10)
    instance.task = instance.tasks[0]
    plans = []

    def arrange(plan, get_time):
        plans.append(copy.deepcopy(plan))
        return action(plan) if action else None

    instance.agent_arrange = MagicMock(side_effect=arrange)
    result, get_time = instance.arrange_release_dorm()
    assert get_time
    instance.agent_arrange.assert_called_once()
    return plans[0], result


@pytest.mark.parametrize("case", ["retained", "replacement", "retry"])
def test_skip_only_fully_retained_release_before_navigation(batch_solver, case):
    s, _ = batch_solver
    merge_release_dorm(s.tasks, 10)
    s.task = s.tasks[0]
    if case == "replacement":
        s.op_data.operators["红"].mood = 10
    if case == "retry":
        s.task.execution_retained = True
    assert s.prepare_release_dorm(s.task)
    s._resolve_dorm_arrangement(s.task.plan, ROOM)
    if case == "retained":
        assert not s.task.plan
        assert all(s.op_data.is_full_dorm_fallback(n) for n in ("桃金娘", "空爆"))
    elif case == "replacement":
        assert "红" in s.task.plan[ROOM]
    else:
        assert ROOM in s.task.plan


def test_same_room_release_executes_one_arrangement(batch_solver):
    instance, _ = batch_solver
    merge_release_dorm(instance.tasks, 10)
    assert len(instance.tasks) == 1
    instance.task = instance.tasks[0]
    instance.find = MagicMock(return_value=True)
    instance.agent_arrange = MagicMock()
    instance.backup_plan_solver = MagicMock(return_value=False)
    instance.plan_metadata = MagicMock()
    instance.skip = MagicMock()
    instance.infra_main()
    instance.agent_arrange.assert_called_once_with(
        {ROOM: ["Current"] * 3 + ["Free", "Free"]}, True
    )
    assert instance.tasks == []


@pytest.mark.parametrize("change", ["moved", "protected", "retained", "unknown"])
def test_batch_ignores_invalid_person_without_cancelling_other(batch_solver, change):
    instance, _ = batch_solver
    data = instance.op_data
    if change == "moved":
        data.operators["空爆"].current_room = "meeting"
    elif change == "protected":
        data.config.free_room_exclusions = ["空爆"]
    elif change == "retained":
        data.operators["空爆"].dorm_mood_fallback = ROOM
    else:
        instance.tasks[1].meta_data = "不存在的干员"

    def depart(plan):
        op = data.operators["桃金娘"]
        op._current_room, op.current_index = "", -1
        data.dorm[0].reset()

    plan, _ = run_batch(instance, depart)
    assert plan == {ROOM: ["Current"] * 3 + ["Free", "Current"]}
    if change == "protected":
        assert len(instance.tasks) == 2
        reorder = instance.tasks[1]
        assert reorder.type == TaskTypes.RE_ORDER
        assert reorder.plan == {ROOM: ["Current"] * 3 + ["空爆", "Free"]}
        after = data.project_arrangements([plan, reorder.plan])
        assert after.operators["空爆"].current_room == ROOM
    else:
        assert instance.tasks == [instance.task]


@pytest.mark.parametrize(
    "barrier", [TaskTypes.RUN_ORDER, TaskTypes.SHIFT_ON, TaskTypes.FIAMMETTA]
)
def test_batch_does_not_cross_another_task(batch_solver, barrier):
    instance, _ = batch_solver
    middle = SchedulerTask(time=instance.task.time, task_type=barrier)
    instance.tasks.insert(1, middle)
    plan, _ = run_batch(instance)
    assert len(instance.tasks) == 3
    assert plan[ROOM].count("Free") == 1


@pytest.mark.parametrize("boundary", ["strict", "other_room", "future"])
def test_batch_preserves_special_release_boundaries(
    batch_solver, boundary, monkeypatch
):
    instance, _ = batch_solver
    second = instance.tasks[1]
    if boundary == "strict":
        second.strict_mood_limit = True
    elif boundary == "other_room":
        second.plan = {"dormitory_2": second.plan[ROOM]}
    else:
        second.time = datetime.now() + timedelta(minutes=11)
    plan, _ = run_batch(instance)
    assert len(instance.tasks) == 2
    assert plan[ROOM].count("Free") == 1


def test_workshop_setting_does_not_split_dorm_release(batch_solver, monkeypatch):
    instance, _ = batch_solver
    monkeypatch.setattr(
        config.conf, "workshop_settings", [SimpleNamespace(operator="空爆")]
    )
    instance.craft_material = MagicMock()
    plan, _ = run_batch(instance)
    assert plan[ROOM].count("Free") == 2
    assert len(instance.tasks) == 1
    instance.craft_material.assert_not_called()


@pytest.mark.parametrize("gap,merged", [(8, True), (11, False)])
def test_exhausted_main_does_not_advance_individual_release_batch(
    batch_solver, gap, merged
):
    instance, _ = batch_solver
    data = instance.op_data
    now = datetime.now()
    main = data.operators["银灰"]
    main.current_room, main.current_index = "meeting", 0
    main.mood, main.depletion_rate, main.time_stamp = 0, 1, now
    data.operators["桃金娘"].operator_type = "low"
    due = {
        "桃金娘": now + timedelta(hours=3),
        "空爆": now + timedelta(hours=3, minutes=gap),
    }
    for bed in data.dorm:
        data.operators[bed.name].mood = 10
        data.operators[bed.name].time_stamp = now
        bed.time = due[bed.name]

    tasks = plan_metadata(data, [])

    releases = [task for task in tasks if task.type == TaskTypes.RELEASE_DORM]
    assert len(releases) == (1 if merged else 2)
    for task in releases:
        targets = task.release_dorm_targets()
        assert task.time == max(due[name] for name in targets)
        assert all(task.time >= due[name] for name in targets)
    if merged:
        assert set(releases[0].release_dorm_targets()) == set(due)


@pytest.mark.parametrize("already_full", [True, False])
def test_original_ten_minute_alignment_only_batches_finished_recovery(
    batch_solver, already_full, monkeypatch
):
    instance, _ = batch_solver
    now = datetime.now()
    clock = MagicMock()
    clock.now.return_value = now
    monkeypatch.setattr("arknights_mower.solvers.base_schedule.datetime", clock)
    first, second = instance.tasks
    first.time, second.time = now - timedelta(minutes=5), now
    merge_release_dorm(instance.tasks, 10)
    instance.task = instance.tasks[0]
    assert len(instance.tasks) == 1
    assert instance.task.time == now
    if not already_full:
        _, bed = instance.op_data.get_dorm_by_name("桃金娘")
        bed.time = now + timedelta(minutes=1)
        instance.op_data.operators["桃金娘"].mood = 10
    plan, _ = run_batch(instance)
    assert plan[ROOM].count("Free") == (2 if already_full else 1)
    assert len(instance.tasks) == (1 if already_full else 2)


@pytest.mark.parametrize("failed", [False, True])
def test_retry_keeps_merged_task_and_rechecks_identity(batch_solver, failed):
    instance, _ = batch_solver
    merge_release_dorm(instance.tasks, 10)
    instance.task = instance.tasks[0]
    originals = [(t, t.meta_data, copy.deepcopy(t.plan)) for t in instance.tasks]

    def stop(plan):
        # 点击前失败，或因跑单延期；名单在选人过程中可能已被解析。
        plan[ROOM][-1] = "红"
        if failed:
            raise RuntimeError("选人失败")
        instance.task.time = datetime.now() + timedelta(minutes=10)
        return False

    if failed:
        with pytest.raises(RuntimeError, match="选人失败"):
            run_batch(instance, stop)
    else:
        _, result = run_batch(instance, stop)
        assert result is False
        assert len(instance.tasks) == 1
    for task, name, plan in originals:
        assert task in instance.tasks
        assert task.meta_data == name
        assert task.plan == plan
    instance.op_data.config.free_room_exclusions = ["空爆"]
    plan, _ = run_batch(instance)
    assert plan == {ROOM: ["Current"] * 3 + ["Free", "Current"]}


@pytest.mark.parametrize("tired", [False, True])
def test_batch_fills_beds_without_duplicate_people_or_empty_beds(batch_solver, tired):
    instance, selected = batch_solver
    expected = selected.copy()
    if tired:
        instance.op_data.operators["红"].mood = 10

    def arrange(plan):
        plan[ROOM][:3] = expected[:3]
        instance.choose_agent(plan[ROOM], ROOM)

    run_batch(instance, arrange)
    assert len(set(selected)) == len(selected) == 5
    if tired:
        assert "红" in selected
        assert len({"桃金娘", "空爆"} & set(selected)) == 1
    else:
        assert selected == expected
        assert all(
            instance.op_data.is_full_dorm_fallback(name) for name in expected[3:]
        )


def test_arrange_room_resolves_selection_before_recovery_and_after_observation(solver):
    instance, selected = solver
    instance.op_data.operators["红"].mood = 10
    instance.enter_room = MagicMock()
    instance.back = MagicMock(
        side_effect=lambda *args, **kwargs: setattr(
            instance.scene, "return_value", Scene.INFRA_MAIN
        )
    )
    instance.turn_on_room_detail = MagicMock()
    instance.refresh_current_room = MagicMock()
    instance.find = MagicMock(
        side_effect=lambda name, *args, **kwargs: name == "confirm_blue"
    )
    instance.scene = MagicMock(return_value=Scene.INFRA_ARRANGE_ORDER)
    instance.tap_confirm = MagicMock()
    instance.get_agent_from_room = MagicMock(
        side_effect=lambda *args, **kwargs: [{"agent": name} for name in selected]
    )
    resolve = instance.prepare_dorm_selection
    events = []

    def prepare(*args, **kwargs):
        events.append("prepare")
        return resolve(*args, **kwargs)

    instance.prepare_dorm_selection = MagicMock(side_effect=prepare)
    seen = []

    def recovery(room, agents, **kwargs):
        events.append("recovery")
        seen.append(agents.copy())
        return False

    instance.ensure_dorm_recovery_order = MagicMock(side_effect=recovery)
    instance.agent_arrange_room({}, ROOM, instance.task.plan, get_time=True)
    assert events == ["prepare", "recovery", "prepare"]
    assert not instance.prepare_dorm_selection.call_args.kwargs[
        "preserve_dorm_occupants"
    ]
    assert instance.prepare_dorm_selection.call_args.kwargs["review"] is not None
    assert seen == [selected]
    assert selected[-1] == "红"
    instance.tap_confirm.assert_called_once()


def test_global_cap_batch_compares_all_residents_and_keeps_full_beds(batch_solver):
    instance, selected = batch_solver
    data = instance.op_data
    data.operators["桃金娘"].operator_type = "low"
    data.operators["桃金娘"].room = ""
    data.plan["meeting"][0].replacement.extend(["桃金娘", "空爆"])
    data.config.mood_limits = {"lower": 0, "upper": 20}
    for name, mood in (("红", 21), ("桃金娘", 23), ("空爆", 24)):
        data.apply_custom_mood_limits(data.operators[name])
        data.operators[name].mood = mood
    fixed = selected[:3]

    def arrange(plan):
        plan[ROOM][:3] = fixed
        instance.choose_agent(plan[ROOM], ROOM)

    run_batch(instance, arrange)
    assert len(selected) == 5
    assert set(selected[3:]) == {"红", "桃金娘"}
    for index, name in enumerate(selected[3:], 3):
        data.update_detail(name, 24, ROOM, index, True)
        assert data.is_full_dorm_fallback(name)


def test_planner_and_selection_share_mood_gap_and_exclusion_rules(solver):
    from arknights_mower.utils.operators import Operator
    from arknights_mower.utils.scheduler_task import try_add_release_dorm

    instance, _ = solver
    data = instance.op_data
    data.add(Operator("陈", "", mood=12, time_stamp=datetime.now()))
    data.plan["meeting"][0].replacement.append("陈")
    red = data.operators["红"]
    red.mood, red.upper_limit = 9, 12
    data.operators["陈"].lower_limit = 10
    # 相同层级，陈缺12点、红缺3点；不能用原始心情或下限比例决定补床顺序。
    assert instance.get_free_list([]) == ["陈", "红"]
    tasks = []
    try_add_release_dorm({}, None, data, tasks)
    assert tasks[0].plan[ROOM][-1] == "陈"
    # 已排好任务后才加入黑名单，最终解析也必须重新应用相同过滤规则。
    data.config.free_blacklist = ["陈"]
    instance.task = tasks[0]
    agents = tasks[0].plan[ROOM]
    instance.prepare_dorm_selection(agents, ROOM)
    assert agents[-1] == "红"


def release(name, room, index, time):
    row = ["Current"] * 5
    row[index] = "Free"
    return SchedulerTask(
        time=time,
        task_plan={room: row},
        task_type=TaskTypes.RELEASE_DORM,
        meta_data=name,
    )


def test_screenshot_queue_merges_by_room_and_sorts():
    now = datetime.now()
    tasks = [
        release(name, room, index, now + timedelta(seconds=offset))
        for name, room, index, offset in (
            ("甲", "dormitory_4", 4, 0),
            ("乙", "dormitory_2", 2, 1),
            ("丙", "dormitory_2", 3, 1),
            ("丁", "dormitory_2", 4, 1),
            ("戊", "dormitory_3", 3, 1),
            ("己", "dormitory_4", 3, 1),
        )
    ]
    merge_release_dorm(tasks, 10)
    assert [list(task.plan) for task in tasks] == [
        ["dormitory_2"],
        ["dormitory_3"],
        ["dormitory_4"],
    ]
    assert [next(iter(task.plan.values())).count("Free") for task in tasks] == [3, 1, 2]
    assert all(task.time == now + timedelta(seconds=1) for task in tasks)
    assert tasks[2].release_dorm_targets() == {
        "甲": ("dormitory_4", 4),
        "己": ("dormitory_4", 3),
    }
    snapshot = copy.deepcopy([task.__dict__ for task in tasks])
    merge_release_dorm(tasks, 10)
    assert [task.__dict__ for task in tasks] == snapshot


def test_merged_release_cancels_only_departed_operator(batch_solver):
    instance, _ = batch_solver
    merge_release_dorm(instance.tasks, 10)
    task = instance.tasks[0]
    task.remove_release_dorm_operator("空爆")
    assert task.meta_data == "桃金娘"
    assert task.plan == {ROOM: ["Current"] * 3 + ["Free", "Current"]}
    task.remove_release_dorm_operator("桃金娘")
    assert task.plan == {}


def test_queue_merge_does_not_extend_window_on_repeated_scheduling():
    now = datetime.now()
    tasks = [
        release("甲", ROOM, 2, now),
        release("乙", ROOM, 3, now + timedelta(minutes=9)),
    ]
    merge_release_dorm(tasks, 10)
    tasks.append(release("丙", ROOM, 4, now + timedelta(minutes=18)))
    merge_release_dorm(tasks, 10)
    assert len(tasks) == 2
    assert tasks[0].time == now + timedelta(minutes=9)


def test_queue_merge_preserves_conflicting_bed_identities():
    now = datetime.now()
    tasks = [release("甲", ROOM, 3, now), release("乙", ROOM, 3, now)]
    merge_release_dorm(tasks, 10)
    assert len(tasks) == 2
    assert {task.meta_data for task in tasks} == {"甲", "乙"}


def test_merged_release_preserves_identity_after_cache_roundtrip(batch_solver):
    import pickle

    instance, _ = batch_solver
    merge_release_dorm(instance.tasks, 10)
    instance.tasks = pickle.loads(pickle.dumps(instance.tasks))
    instance.op_data.operators["空爆"].current_index = 2
    plan, _ = run_batch(instance)
    assert plan == {ROOM: ["Current"] * 3 + ["Free", "Current"]}


@pytest.mark.parametrize(
    "barrier",
    [
        TaskTypes.RUN_ORDER,
        TaskTypes.SWAP_SUPPORT,
        TaskTypes.SHIFT_ON,
        TaskTypes.FIAMMETTA,
    ],
)
def test_queue_merge_keeps_intervening_task_order(barrier):
    now = datetime.now()
    tasks = [
        release("甲", "dormitory_4", 2, now),
        SchedulerTask(time=now + timedelta(minutes=1), task_type=barrier),
        release("乙", "dormitory_4", 3, now + timedelta(minutes=2)),
    ]
    original = tasks.copy()
    merge_release_dorm(tasks, 10)
    assert all(task is before for task, before in zip(tasks, original))
    assert len(tasks) == 3
    assert tasks[0].time == now


def test_rescue_and_ordinary_release_do_not_share_batch():
    now = datetime.now()
    ordinary = release("甲", ROOM, 2, now)
    rescue = release("乙", ROOM, 3, now + timedelta(seconds=20))
    rescue.emergency_recovery_release = True
    tasks = [ordinary, rescue]
    merge_release_dorm(tasks, 10)
    assert len(tasks) == 2
    assert ordinary.time == now
    assert ordinary.release_dorm_targets() == {"甲": (ROOM, 2)}
    assert rescue.release_dorm_targets() == {"乙": (ROOM, 3)}


def test_merge_logs_one_final_summary_per_room_and_skips_unchanged_rebuild(monkeypatch):
    from arknights_mower.utils import scheduler_task

    log = MagicMock()
    monkeypatch.setattr(scheduler_task.logger, "info", log)
    now = datetime.now().replace(microsecond=0)

    def queue():
        return [
            release(name, ROOM, index, now + timedelta(seconds=offset))
            for name, index, offset in (("甲", 2, 0), ("乙", 3, 20), ("丙", 4, 30))
        ]

    tasks = queue()
    merge_release_dorm(tasks, 10)
    log.assert_called_once()
    assert log.call_args.args[1] == ROOM
    assert "甲、乙、丙" in log.call_args.args[2]
    log.reset_mock()
    rebuilt = queue()
    merge_release_dorm(rebuilt, 10, previous_tasks=tasks)
    log.assert_not_called()


@pytest.fixture
def due_rooms(solver, monkeypatch):
    instance, _ = solver
    data = instance.op_data
    second = "dormitory_2"
    now = datetime.now() - timedelta(seconds=5)
    data.plan[second] = [Room("Free", "", []) for _ in range(5)]
    for name, mood in [("芬", 24), ("陈", 6), ("夜刀", 8)]:
        data.add(Operator(name, "", mood=mood, time_stamp=now))
    data.operators["红"].mood = 10
    for index, name in enumerate(["芬", "红"]):
        op = data.operators[name]
        op._current_room, op.current_index = second, index
        data.dorm.append(
            Dormitory(
                (second, index), name, now if not index else now + timedelta(hours=3)
            )
        )
    monkeypatch.setattr(resting_priority, "agent_list", list(data.operators))
    instance.tasks = [release("空爆", ROOM, 4, now), release("芬", second, 0, now)]
    merge_release_dorm(instance.tasks, 10)
    instance.task = instance.tasks[0]
    return instance


def test_due_rooms_allocate_before_first_visit(due_rooms):
    instance = due_rooms
    visits = {}

    def arrange(new_plan, room, plan, **kwargs):
        visits[room] = plan.pop(room)
        instance.op_data = instance.op_data.project_arrangements([{room: visits[room]}])
        return new_plan

    instance.agent_arrange_room = arrange
    instance._read_arrangement_order_times = MagicMock()
    instance.arrange_release_dorm()
    assert visits == {
        ROOM: ["Current"] * 4 + ["红"],
        "dormitory_2": ["陈", "夜刀"] + ["Current"] * 3,
    }
    assert instance.tasks == [instance.task]


@pytest.mark.parametrize("legacy", [False, True])
def test_release_uses_final_single_recipient_before_visiting_other_room(
    due_rooms, legacy
):
    instance = due_rooms
    if legacy:
        instance.task = release("空爆", ROOM, 4, instance.task.time)
    instance.tasks = [instance.task]
    visits = {}

    def arrange(new_plan, room, plan, **kwargs):
        visits[room] = plan.pop(room)
        instance.op_data = instance.op_data.project_arrangements([{room: visits[room]}])
        return new_plan

    instance.agent_arrange_room = arrange
    instance._read_arrangement_order_times = MagicMock()
    instance.arrange_release_dorm()
    assert visits == {ROOM: ["Current"] * 4 + ["红"]}
    assert len(instance.tasks) == 2
    assert instance.tasks[1].type == TaskTypes.RE_ORDER
    assert instance.tasks[1].plan == {"dormitory_2": ["陈", "芬"] + ["Current"] * 3}


@pytest.mark.parametrize("block", ["vacancy", "reserved", "isolation", "retry"])
def test_release_keeps_unavailable_rooms_out_of_first_assignment(due_rooms, block):
    instance = due_rooms
    instance.tasks = [instance.task]
    other = "dormitory_2"
    if block == "vacancy":
        instance.op_data.dorm.append(Dormitory((other, 2)))
    elif block == "reserved":
        instance.op_data.reserved_product_beds[(other, 0)] = "夜刀"
    elif block == "isolation":
        config.conf.dorm_isolation = [["红", "杜林"]]
    else:
        instance.task.execution_retained = True

    def arrange(new_plan, room, plan, **kwargs):
        assert plan == {ROOM: ["Current"] * 4 + ["陈"]}
        return False

    instance.agent_arrange_room = arrange
    assert instance.arrange_release_dorm()[0] is False
    assert instance.task.release_dorm_targets() == {"空爆": (ROOM, 4)}


@pytest.mark.parametrize(
    "change", ["observed", "reserved", "working", "interrupted", "new_resident"]
)
def test_release_discards_stale_moves_for_other_rooms(due_rooms, change):
    instance = due_rooms
    instance.tasks = [instance.task]
    original = copy.deepcopy(instance.task.plan)
    other = "dormitory_2"

    def arrange(new_plan, room, plan, **kwargs):
        assert plan == {ROOM: ["Current"] * 4 + ["红"]}
        if change == "interrupted":
            return False
        row = plan.pop(room)
        if change == "observed":
            row[4] = "夜刀"
        instance.op_data = instance.op_data.project_arrangements([{room: row}])
        if change == "reserved":
            instance.op_data.reserved_product_beds[(other, 0)] = "夜刀"
        elif change == "working":
            instance.op_data.operators["陈"]._current_room = "central"
        elif change == "new_resident":
            instance.op_data = instance.op_data.project_arrangements(
                [{other: ["夜刀"] + ["Current"] * 4}]
            )
        return new_plan

    instance.agent_arrange_room = arrange
    instance._read_arrangement_order_times = MagicMock()
    instance.arrange_release_dorm()
    assert not hasattr(instance, "_release_allocation")
    assert instance.task.plan == (original if change == "interrupted" else {})
    for pending in instance.tasks[1:]:
        assert "陈" not in pending.plan.get(other, ())
    if change == "interrupted":
        assert instance.tasks == [instance.task]
        assert instance.task.release_dorm_targets() == {"空爆": (ROOM, 4)}


def test_dispatch_combines_due_rooms(due_rooms):
    instance = due_rooms
    instance.find = MagicMock(return_value=True)
    instance.agent_arrange = MagicMock()
    instance.backup_plan_solver = MagicMock(return_value=False)
    instance.plan_metadata = MagicMock()
    instance.skip = MagicMock()
    instance.infra_main()
    instance.agent_arrange.assert_called_once_with(
        {ROOM: ["Current"] * 4 + ["Free"], "dormitory_2": ["Free"] + ["Current"] * 4},
        True,
    )
    assert not instance.tasks


@pytest.mark.parametrize(
    "barrier", ["retry", "strict", "rescue", "future", "run_order", "reservation"]
)
def test_due_rooms_respect_release_boundaries(due_rooms, barrier):
    instance = due_rooms
    second = instance.tasks[1]
    if barrier == "retry":
        second.execution_retained = True
    elif barrier == "strict":
        second.strict_mood_limit = True
    elif barrier == "rescue":
        second.emergency_recovery_release = True
    elif barrier == "future":
        second.time += timedelta(minutes=1)
    elif barrier == "run_order":
        instance.tasks.append(
            SchedulerTask(
                time=datetime.now() + timedelta(seconds=20),
                task_type=TaskTypes.RUN_ORDER,
                task_plan={"room_1_1": ["但书"]},
            )
        )
    else:
        second.dorm_recovery_restore = ["dormitory_2"]
    instance.agent_arrange = MagicMock()
    instance.arrange_release_dorm()
    assert instance.tasks[1] is second
    assert list(instance.agent_arrange.call_args.args[0]) == [ROOM]


def test_interrupted_batch_retries_only_unfinished_identity(due_rooms):
    instance = due_rooms

    def arrange(new_plan, room, plan, **kwargs):
        if room != ROOM:
            return False
        instance.op_data = instance.op_data.project_arrangements(
            [{room: plan.pop(room)}]
        )
        return new_plan

    instance.agent_arrange_room = arrange
    result, _ = instance.arrange_release_dorm()
    assert result is False
    assert instance.task.plan == {"dormitory_2": ["Free"] + ["Current"] * 4}
    assert instance.task.release_dorm_targets() == {"芬": ("dormitory_2", 0)}


def test_batch_rechecks_observed_arrival_before_reordering(due_rooms):
    instance = due_rooms

    def arrange(new_plan, room, plan, **kwargs):
        row = plan.pop(room)
        if room == ROOM:
            row[4] = "陈"
        else:
            row[:2] = ["夜刀", "红"]
        instance.op_data = instance.op_data.project_arrangements([{room: row}])
        return new_plan

    instance.agent_arrange_room = arrange
    instance._read_arrangement_order_times = MagicMock()
    instance.arrange_release_dorm()
    assert len(instance.tasks) == 2
    assert instance.tasks[1].type == TaskTypes.RE_ORDER
    assert instance.tasks[1].plan[ROOM][4] == "红"


@pytest.mark.parametrize(
    "block", ["none", "reserved", "product", "claimed", "isolated", "unknown", "retry"]
)
def test_release_fills_only_an_available_vacancy_in_the_same_visit(
    batch_solver, monkeypatch, block
):
    instance, _ = batch_solver
    data = instance.op_data
    task = instance.task
    instance.tasks = [task]
    original = task.time
    data.update_detail("空爆", 24, "", -1, True)
    data.operators["红"].mood = 5
    data.add(Operator("陈", "", mood=10, time_stamp=datetime.now()))
    monkeypatch.setattr(resting_priority, "agent_list", list(data.operators))
    if block == "reserved":
        instance.tasks.append(
            SchedulerTask(task_plan={ROOM: ["Current"] * 4 + ["Free"]})
        )
    elif block == "product":
        data.reserved_product_beds[ROOM, 4] = "陈"
    elif block == "claimed":
        instance.tasks.append(SchedulerTask(task_plan={"meeting": ["陈"]}))
    elif block == "isolated":
        config.conf.dorm_isolation = [["陈", "红"]]
    elif block == "unknown":
        data.operators["陈"].time_stamp = None
    elif block == "retry":
        task.execution_retained = True
    visits = []

    def visit(new_plan, room, plan, **kwargs):
        row = plan.pop(room)
        visits.append((room, row))
        instance.op_data = data.project_arrangements([{room: row}])
        return new_plan

    instance.agent_arrange_room = visit
    instance._read_arrangement_order_times = MagicMock()
    instance.arrange_release_dorm()
    expected = ["红", "陈" if block == "none" else "Current"]
    assert visits == [(ROOM, ["Current"] * 3 + expected)]
    assert instance.task is task and task.time == original
    assert all(t.type != TaskTypes.RE_ORDER for t in instance.tasks)
