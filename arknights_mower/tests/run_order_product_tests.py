"""测试订单准入、精零孑收单及卖玉贸易站的无人机加速限制。"""

import pickle
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, call

import cv2
import numpy as np
import pytest

from arknights_mower.solvers import base_schedule, mastery_reader
from arknights_mower.solvers.base_schedule import BaseSchedulerSolver
from arknights_mower.solvers.base_scheduler import (
    facility_observation,
    order_execution,
    rest_planning,
    room_observation,
)
from arknights_mower.tests.product_recognition_tests import FIXTURES, card
from arknights_mower.tests.room_occupancy_tests import atlas as atlas
from arknights_mower.tests.room_occupancy_tests import frame as frame
from arknights_mower.utils import (
    config,
    mastery_recommendation,  # noqa: E402
    scheduler_task,
)
from arknights_mower.utils.device.touch_backend import TouchFailure
from arknights_mower.utils.image import bytes2img
from arknights_mower.utils.logic_expression import LogicExpression
from arknights_mower.utils.operators import Operators
from arknights_mower.utils.plan import Plan, PlanConfig, Room
from arknights_mower.utils.recognize import RecognizeError, Scene
from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes


@pytest.fixture
def solver(monkeypatch):
    monkeypatch.setattr(mastery_recommendation, "get_cultivate_characters", lambda: {})
    monkeypatch.setattr(config, "conf", config.Conf(product_switching={"enable": True}))
    monkeypatch.setattr(config, "operation_feedback_mode", None)
    config.conf.enable_mastery = False
    monkeypatch.setattr(
        scheduler_task.NewsChecker, "get_update_time", lambda: (None, None)
    )
    monkeypatch.setattr(Operators, "current_room_changed_callback", None)
    data = Operators(
        {
            "default_plan": Plan(
                {
                    "room_1_1": [Room("鸿雪", "", ["但书", "孑"])],
                    "room_2_2": [Room("图耶", "", ["龙舌兰", "锏"])],
                    "dormitory_1": [Room("杜林", "", []), Room("蜜莓", "", [])]
                    + [Room("Free", "", []) for _ in range(3)],
                },
                PlanConfig("", "", ""),
                products={"room_1_1": "lmd", "room_2_2": "lmd"},
            ),
            "backup_plans": [
                Plan(
                    {"room_1_1": [Room("鸿雪", "", ["孑"])]},
                    PlanConfig("", "", ""),
                    trigger=LogicExpression("1", "==", "1"),
                    products={"room_1_1": "orundum"},
                )
            ],
        }
    )
    assert data.init_and_validate() is None
    for op in data.operators.values():
        op.current_room, op.current_index = op.room, op.index
        op.time_stamp = datetime.now()
    instance = object.__new__(BaseSchedulerSolver)
    instance.op_data = data
    instance.tasks = []
    instance.task = None
    instance.get_run_order_time = MagicMock(
        return_value=datetime.now() + timedelta(hours=1)
    )
    instance.queue_product_switches = MagicMock()
    instance._suppress_train_correction = MagicMock()
    return instance


def place_jaye(solver, monkeypatch, phase=0, product="orundum"):
    data = solver.op_data
    data.operators["鸿雪"].current_room = ""
    data.operators["孑"].current_room = "room_1_1"
    data.operators["孑"].current_index = 0
    data.products["room_1_1"] = product
    data.plan["room_1_1"][0].replacement = []
    monkeypatch.setattr(
        mastery_recommendation,
        "get_cultivate_characters",
        lambda: {"char_272_strong": {"evolvePhase": phase}},
    )


@pytest.mark.parametrize("phase", [0, 1, 2, None, False])
@pytest.mark.parametrize("product", ["lmd", "orundum"])
@pytest.mark.parametrize("with_replacements", [False, True])
@pytest.mark.parametrize("source", ["plan", "observed"])
def test_only_observed_elite_zero_jaye_creates_collection(
    solver, monkeypatch, phase, product, with_replacements, source
):
    place_jaye(solver, monkeypatch, phase, product if source == "plan" else "lmd")
    if source == "observed":
        solver.op_data.update_facility_state("room_1_1", "trade", product)
    if with_replacements:
        solver.op_data.plan["room_1_1"][0].replacement = ["但书"]
    solver.plan_run_order("room_1_1")
    if product == "orundum" and type(phase) is int and phase == 0:
        assert len(solver.tasks) == 1
        task = solver.tasks[0]
        assert task.type == TaskTypes.RUN_ORDER
        assert task.run_order_collect_only
        assert task.plan == {"room_1_1": ["Current"]}
        assert task.time == solver.get_run_order_time.return_value
        solver.plan_run_order("room_1_1")
        assert solver.tasks == [task]
    elif product == "lmd" and with_replacements:
        assert len(solver.tasks) == 1
        task = solver.tasks[0]
        assert task.type == TaskTypes.RUN_ORDER
        assert not task.run_order_collect_only
        assert task.plan == {"room_1_1": ["但书"]}
    else:
        assert solver.tasks == []
        solver.get_run_order_time.assert_not_called()


def test_collection_requires_actual_jaye_and_stops_when_he_leaves(solver, monkeypatch):
    place_jaye(solver, monkeypatch)
    solver.plan_run_order("room_1_1")
    assert len(solver.tasks) == 1
    solver.op_data.operators["孑"].current_room = "dormitory_1"
    solver._sync_run_order_tasks()
    assert solver.tasks == []
    solver.plan_run_order("room_1_1")
    assert solver.tasks == []


@pytest.mark.parametrize("source", ["plan", "observed"])
@pytest.mark.parametrize("order", ["first", "second", "both"])
def test_conflict_adjustment_never_accelerates_orundum(solver, source, order):
    rooms = ("room_1_1", "room_2_2")
    excluded = rooms if order == "both" else (rooms[order == "second"],)
    for room in excluded:
        if source == "plan":
            solver.op_data.products[room] = "orundum"
        else:
            solver.op_data.update_facility_state(room, "trade", "orundum")
    solver.drone_room = excluded[0]
    tasks = [
        SchedulerTask(task_type=TaskTypes.RUN_ORDER, meta_data=room) for room in rooms
    ]
    expected = next((room for room in rooms if room not in excluded), None)
    assert solver.get_run_order_adjust_room(tasks) == expected


@pytest.mark.parametrize("adjust_time", [True, False])
def test_drone_entry_rejects_orundum_without_navigation(solver, adjust_time):
    solver.op_data.products["room_1_1"] = "orundum"
    solver.enter_room = MagicMock()
    solver.tap = MagicMock()
    assert solver.drone("room_1_1", adjust_time=adjust_time) is False
    solver.enter_room.assert_not_called()
    solver.tap.assert_not_called()


@pytest.mark.parametrize("buffer", [0, 1])
def test_jaye_order_runs_at_completion_and_collects_without_staffing_or_drones(
    solver, monkeypatch, buffer
):
    place_jaye(solver, monkeypatch)
    use_order_pages(solver, {"room_1_1": "active"})
    use_mood_pages(solver, monkeypatch, {"room_1_1": ["孑"]})
    config.conf.run_order_grandet_mode.enable = bool(buffer)
    config.conf.run_order_grandet_mode.buffer_time = buffer
    before = datetime.now()
    solver.plan_run_order("room_1_1")
    after = datetime.now()
    task = solver.tasks[0]
    assert before + timedelta(hours=1) <= task.time <= after + timedelta(hours=1)
    solver.task = task
    solver.accept_order = MagicMock()
    solver.agent_arrange_room = MagicMock(side_effect=AssertionError("收单不能换人"))
    solver.drone = MagicMock(side_effect=AssertionError("收单不能加速"))

    assert solver.agent_arrange(task.plan)

    solver.accept_order.assert_called_once_with()
    solver.agent_arrange_room.assert_not_called()
    solver.drone.assert_not_called()
    assert solver.op_data.get_current_room("room_1_1", True) == ["孑"]
    assert task.plan == {}
    assert not hasattr(task, "run_order_original_roster")


@pytest.mark.parametrize("buffer", [0, 1])
def test_elite_zero_jaye_in_lmd_room_keeps_run_order_entry_delay(
    solver, monkeypatch, buffer
):
    place_jaye(solver, monkeypatch, product="lmd")
    solver.op_data.plan["room_1_1"][0].replacement = ["但书"]
    use_order_pages(solver, {"room_1_1": "active"})
    config.conf.run_order_grandet_mode.enable = bool(buffer)
    before = datetime.now()
    solver.plan_run_order("room_1_1")
    after = datetime.now()
    task = solver.tasks[0]
    expected = timedelta(hours=1, minutes=-config.conf.run_order_delay)
    assert before + expected <= task.time <= after + expected
    assert not task.run_order_collect_only
    assert task.plan == {"room_1_1": ["但书"]}


@pytest.mark.parametrize("product", ["lmd", "orundum"])
@pytest.mark.parametrize("persisted", [False, True])
def test_jaye_product_change_rebuilds_order_task_mode(
    solver, monkeypatch, product, persisted
):
    previous = "orundum" if product == "lmd" else "lmd"
    place_jaye(solver, monkeypatch, product=previous)
    solver.op_data.plan["room_1_1"][0].replacement = ["但书"]
    solver.plan_run_order("room_1_1")
    if persisted:
        solver.tasks = pickle.loads(pickle.dumps(solver.tasks))
    old = solver.tasks[0]
    solver.op_data.products["room_1_1"] = product
    solver.op_data.update_facility_state("room_1_1", "trade", product)
    solver.plan_run_order("room_1_1")
    assert len(solver.tasks) == 1
    task = solver.tasks[0]
    assert task is not old
    assert task.run_order_collect_only == (product == "orundum")
    assert task.plan == {"room_1_1": ["Current"] if product == "orundum" else ["但书"]}


def test_saved_lmd_collection_task_does_not_collect_and_replans_normal_order(
    solver, monkeypatch
):
    place_jaye(solver, monkeypatch, product="lmd")
    solver.op_data.plan["room_1_1"][0].replacement = ["但书"]
    task = SchedulerTask(
        task_plan={"room_1_1": ["Current"]},
        task_type=TaskTypes.RUN_ORDER,
        meta_data="room_1_1",
    )
    task.run_order_collect_only = True
    solver.task = pickle.loads(pickle.dumps(task))
    use_order_pages(solver, {"room_1_1": "active"})
    use_mood_pages(solver, monkeypatch, {"room_1_1": ["孑"]})
    solver.accept_order = MagicMock()
    assert solver.agent_arrange(solver.task.plan)
    solver.accept_order.assert_not_called()
    assert solver.task.plan == {}
    solver.task = None
    solver.plan_run_order("room_1_1")
    assert len(solver.tasks) == 1
    assert not solver.tasks[0].run_order_collect_only
    assert solver.tasks[0].plan == {"room_1_1": ["但书"]}


@pytest.mark.parametrize("phase", [1, 2, None])
def test_jaye_collection_rechecks_progression_at_execution(solver, monkeypatch, phase):
    place_jaye(solver, monkeypatch)
    solver.plan_run_order("room_1_1")
    solver.task = solver.tasks[0]
    place_jaye(solver, monkeypatch, phase=phase)
    use_order_pages(solver, {"room_1_1": "active"})
    use_mood_pages(solver, monkeypatch, {"room_1_1": ["孑"]})
    solver.accept_order = MagicMock()
    solver.agent_arrange_room = MagicMock()
    solver.drone = MagicMock()
    assert solver.agent_arrange(solver.task.plan)
    solver.accept_order.assert_not_called()
    solver.agent_arrange_room.assert_not_called()
    solver.drone.assert_not_called()


def test_startup_publishes_jaye_collection_without_advancing_for_maintenance(
    solver, monkeypatch
):
    place_jaye(solver, monkeypatch)
    use_order_pages(solver, {"room_1_1": "active", "room_2_2": "active"})
    solver.read_time.return_value = 120
    solver._startup_run_order_check_pending = True
    solver._check_startup_run_orders()
    task = next(task for task in solver.tasks if task.meta_data == "room_1_1")
    assert task.run_order_collect_only
    assert task.plan == {"room_1_1": ["Current"]}
    original_time = task.time
    monkeypatch.setattr(
        scheduler_task.NewsChecker,
        "get_update_time",
        lambda: (
            original_time + timedelta(minutes=1),
            original_time + timedelta(hours=1),
        ),
    )
    assert scheduler_task.adjust_run_order_for_maintenance([task]) == []
    assert task.time == original_time
    assert not task.adjusted


def test_drone_rejects_actual_orundum_discovered_on_order_page(solver):
    use_order_pages(solver, {"room_1_1": "active"})
    config.conf.product_switching.enable = False
    solver._read_trade_product_card = MagicMock(return_value=("orundum", True))
    solver._tap_drone_accelerate = MagicMock()
    solver.adjust_order_time = MagicMock()
    assert solver.drone("room_1_1", adjust_time=True) is False
    solver._tap_drone_accelerate.assert_not_called()
    solver.adjust_order_time.assert_not_called()


def test_trade_drone_acceleration_continues_with_201_drones_above_threshold(solver):
    room = "room_1_1"
    use_order_pages(solver, {room: "active"})
    config.conf.drone_count_limit = 100
    solver._read_trade_product_card = MagicMock(return_value=("lmd", True))
    solver._tap_drone_accelerate = MagicMock()
    solver.accept_order = MagicMock()
    solver.scene = MagicMock(return_value=Scene.INFRA_DETAILS)
    solver.recog.gray = object()
    solver.recog.update = MagicMock()
    solver.digit_reader = SimpleNamespace(get_drone=MagicMock(side_effect=[201, 99]))

    solver.drone(room, not_customize=True)

    assert solver._tap_drone_accelerate.call_args_list == [
        call("bill_accelerate", "all_in"),
        call("bill_accelerate", "all_in"),
    ]
    assert solver.accept_order.call_args_list == [call(room=room), call(room=room)]
    solver.scene_graph_navigation.assert_called_once_with(Scene.INFRA_MAIN)


def test_jaye_collection_survives_saved_queue_and_rechecks_actual_occupants(
    solver, monkeypatch
):
    place_jaye(solver, monkeypatch)
    solver.plan_run_order("room_1_1")
    task = pickle.loads(pickle.dumps(solver.tasks[0]))
    assert task.run_order_collect_only
    assert task.plan == {"room_1_1": ["Current"]}
    use_order_pages(solver, {"room_1_1": "active"})
    use_mood_pages(solver, monkeypatch, {"room_1_1": ["鸿雪"]})
    solver.task = task
    solver.accept_order = MagicMock()
    solver.agent_arrange_room = MagicMock()
    solver.drone = MagicMock()
    assert solver.agent_arrange(task.plan)
    solver.accept_order.assert_not_called()
    solver.agent_arrange_room.assert_not_called()
    solver.drone.assert_not_called()
    assert task.plan == {}


def test_collection_does_not_advance_for_network_adaptation(solver, monkeypatch):
    from arknights_mower.utils.network_adaptation import get_network_adaptation
    from arknights_mower.utils.run_order_network import (
        bind_run_order_network,
        run_order_buffer_seconds,
        run_order_entry_seconds,
    )

    place_jaye(solver, monkeypatch)
    solver.plan_run_order("room_1_1")
    task = solver.tasks[0]
    config.conf.run_order_network_adaptive = True
    config.conf.run_order_grandet_mode.enable = True
    config.conf.run_order_grandet_mode.buffer_time = 15
    now = datetime.now()
    task.time = now + timedelta(minutes=2)
    original_time = task.time
    owner = SimpleNamespace()
    get_network_adaptation(owner).record(
        "CONNECTING",
        elapsed_seconds=30,
        base_seconds=30,
        observed_at=now,
        timed_out=True,
    )
    # 复用正常绑定入口；收单任务不能获得临时提前时间。
    bind_run_order_network([task], owner, config.conf, now, op_data=solver.op_data)
    assert task.time == original_time
    assert not hasattr(task, "run_order_network_timing")
    assert run_order_entry_seconds(task, config.conf) == 0
    assert run_order_buffer_seconds(task, config.conf) == 0


def test_jaye_collection_keeps_maintenance_pause(solver, monkeypatch):
    place_jaye(solver, monkeypatch)
    solver.op_data.maintenance_primary_slots = {("room_1_1", 0)}
    solver.plan_run_order("room_1_1")
    assert solver.tasks == []
    solver.get_run_order_time.assert_not_called()


def test_collection_respects_pending_original_roster_restoration(solver, monkeypatch):
    place_jaye(solver, monkeypatch)
    solver.plan_run_order("room_1_1")
    collection = solver.tasks[0]
    restoration = SchedulerTask(
        task_type=TaskTypes.RUN_ORDER, task_plan={"room_1_1": ["鸿雪"]}
    )
    restoration.run_order_original_roster = {"room_1_1": ["鸿雪"]}
    restoration.run_order_restore_pending = True
    solver.tasks.append(restoration)
    solver.task = collection
    solver.enter_room = MagicMock()
    original_time = collection.time
    assert solver.agent_arrange(collection.plan) is False
    solver.enter_room.assert_not_called()
    assert collection.time == original_time
    assert collection.plan == {"room_1_1": ["Current"]}
    assert solver.tasks == [collection, restoration]


def test_drone_unreadable_trade_type_cannot_open_acceleration(solver):
    use_order_pages(solver, {"room_1_1": "active"})
    solver._read_trade_product_card = MagicMock(
        side_effect=RecognizeError("订单类型未确认")
    )
    solver._tap_drone_accelerate = MagicMock()
    with pytest.raises(RecognizeError, match="订单类型未确认"):
        solver.drone("room_1_1")
    solver._tap_drone_accelerate.assert_not_called()


def test_collection_accepts_ready_order_without_run_order_buff_or_missed_report(
    solver, monkeypatch
):
    place_jaye(solver, monkeypatch)
    solver.plan_run_order("room_1_1")
    solver.task = solver.tasks[0]
    solver.recog = SimpleNamespace(
        w=1920, h=1080, update=MagicMock(), save_screencap=MagicMock()
    )
    solver._cache_facility_state_from_current_page = MagicMock()
    solver.find = MagicMock(side_effect=[True, True, None])
    solver.tap = MagicMock()
    solver.order_reader = MagicMock()

    solver.accept_order()

    solver.tap.assert_called_once_with((480, 270), interval=0.5)
    solver.order_reader.get_buff_scores.assert_not_called()
    solver.order_reader.save.assert_not_called()
    solver.recog.save_screencap.assert_not_called()


@pytest.mark.parametrize("source", ["plan", "observed"])
def test_orundum_does_not_create_run_order_even_with_trade_agents(solver, source):
    if source == "plan":
        solver.op_data.products["room_1_1"] = "orundum"
    else:
        solver.op_data.update_facility_state("room_1_1", "trade", "orundum")
    solver.plan_run_order("room_1_1")
    assert solver.tasks == []
    solver.get_run_order_time.assert_not_called()
    assert set(solver.op_data.run_order_rooms) == {"room_2_2"}


@pytest.mark.parametrize("has_order", [True, False])
def test_reading_actual_orundum_cancels_new_run_order(solver, has_order):
    def read_order(room):
        solver.op_data.update_facility_state(room, "trade", "orundum")
        return datetime.now() - timedelta(minutes=1) if has_order else None

    solver.get_run_order_time.side_effect = read_order
    solver.plan_run_order("room_1_1")
    assert solver.tasks == []
    assert "room_1_1" not in solver.op_data.run_order_rooms


def test_swap_rebuilds_rooms_after_removing_trade_replacements(solver):
    data = solver.op_data
    backup = data.backup_plans[0]
    backup.products = {}
    backup.plan = {"room_1_1": [Room("鸿雪", "", ["孑"])]}
    assert data.swap_plan([True], refresh=True) is None
    assert set(data.run_order_rooms) == {"room_2_2"}
    solver.plan_run_order("room_1_1")
    assert solver.tasks == []
    solver.get_run_order_time.assert_not_called()
    assert data.swap_plan([False], refresh=True) is None
    assert set(data.run_order_rooms) == {"room_1_1", "room_2_2"}


def test_sync_removes_only_invalid_order_and_order_refresh_tasks(solver):
    removed = [
        SchedulerTask(task_type=kind, meta_data="room_1_1")
        for kind in (TaskTypes.RUN_ORDER, TaskTypes.REFRESH_TIME)
    ]
    kept = [
        SchedulerTask(task_type=TaskTypes.RUN_ORDER, meta_data="room_2_2"),
        SchedulerTask(task_type=TaskTypes.REFRESH_TIME, meta_data="room_2_2"),
        SchedulerTask(task_type=TaskTypes.RUN_ORDER, task_plan={"room_1_1": ["鸿雪"]}),
        *[
            SchedulerTask(task_type=kind, meta_data="room_1_1")
            for kind in (
                TaskTypes.SHIFT_ON,
                TaskTypes.SHIFT_OFF,
                TaskTypes.EXHAUST_OFF,
                TaskTypes.SELF_CORRECTION,
                TaskTypes.NOT_SPECIFIC,
            )
        ],
    ]
    solver.tasks = removed + kept
    solver.op_data.products["room_1_1"] = "orundum"
    timestamps = {name: op.time_stamp for name, op in solver.op_data.operators.items()}

    solver._sync_run_order_tasks()

    assert solver.tasks == kept
    assert {
        name: op.time_stamp for name, op in solver.op_data.operators.items()
    } == timestamps


def test_backup_convergence_removes_queued_orders_immediately(solver):
    stale = SchedulerTask(task_type=TaskTypes.RUN_ORDER, meta_data="room_1_1")
    other = SchedulerTask(task_type=TaskTypes.RUN_ORDER, meta_data="room_2_2")
    solver.tasks = [stale, other]
    solver.backup_plan_solver()
    assert solver.op_data.plan_condition == [True]
    assert all(task is not stale for task in solver.tasks)
    assert any(task is other for task in solver.tasks)
    assert set(solver.op_data.run_order_rooms) == {"room_2_2"}


def test_returning_to_lmd_waits_for_actual_product_and_resumes(solver):
    data = solver.op_data
    data.update_facility_state("room_1_1", "trade", "orundum")
    assert data.swap_plan([True], refresh=True) is None
    assert data.swap_plan([False], refresh=True) is None
    solver.plan_run_order("room_1_1")
    assert solver.tasks == []
    data.update_facility_state("room_1_1", "trade", "lmd")
    solver.plan_run_order("room_1_1")
    assert len(solver.tasks) == 1
    assert solver.tasks[0].plan == {"room_1_1": ["但书"]}
    assert solver.tasks[0].time == solver.get_run_order_time.return_value


def test_orundum_room_still_gets_normal_mood_scan(solver, monkeypatch):
    monkeypatch.setattr(
        mastery_reader,
        "read_room_state",
        lambda *args, **kwargs: mastery_reader.RoomState(state="empty"),
    )
    data = solver.op_data
    data.products["room_1_1"] = "orundum"
    target = data.operators["鸿雪"]
    target.time_stamp = datetime.now() - timedelta(hours=3)
    solver._sync_run_order_tasks()
    solver.enter_room = MagicMock()
    solver.back = MagicMock()
    solver.get_agent_from_room = MagicMock(return_value=[{"agent": "鸿雪", "mood": 10}])

    solver.agent_get_mood(return_plan=True)

    # 常规巡检还会检查训练室；这里约束卖玉房间仍被正常扫描一次。
    assert solver.enter_room.call_args_list.count(call("room_1_1")) == 1
    read_args = [entry.args for entry in solver.get_agent_from_room.call_args_list]
    assert read_args.count(("room_1_1", None)) == 1


def use_order_pages(solver, order_states):
    page = {"room": None, "open": False}
    marker = ((404, 137), (556, 195))

    def enter_room(room):
        page.update(room=room, open=False)

    def open_orders(*args, **kwargs):
        page["open"] = True

    def return_to_base(scene):
        if scene == Scene.INFRA_DETAILS:
            page["open"] = False
            return
        assert scene == Scene.INFRA_MAIN
        page.update(room=None, open=False)

    def current_scene():
        if page["open"]:
            return Scene.ORDER_LIST
        return Scene.INFRA_DETAILS if page["room"] is not None else Scene.INFRA_MAIN

    def back(interval=1):
        return_to_base(Scene.INFRA_DETAILS if page["open"] else Scene.INFRA_MAIN)

    def find(resource):
        if resource == "control_central" and page["room"] is None:
            return marker
        if not page["open"]:
            return None
        state = order_states[page["room"]]
        if resource == "order_label" and state != "unrecognized":
            return marker
        if resource == "bill_accelerate" and state == "active":
            return marker
        return None

    def get_agent(room, *args, **kwargs):
        assert not page["open"], (
            "进入房间读取干员心情前，必须先退出订单详情界面返回房间视图"
        )
        return [
            {"agent": name, "mood": 24}
            for name in solver.op_data.get_current_room(room, True)
        ]

    solver._page = page
    solver.get_run_order_time = BaseSchedulerSolver.get_run_order_time.__get__(solver)
    solver.recog = SimpleNamespace(w=1920, h=1080)
    solver.enter_room = MagicMock(side_effect=enter_room)
    solver.tap = MagicMock(side_effect=open_orders)
    solver.sleep = MagicMock()
    solver.find = MagicMock(side_effect=find)
    solver.scene_graph_navigation = MagicMock(side_effect=return_to_base)
    solver.scene = MagicMock(side_effect=current_scene)
    solver.back = MagicMock(side_effect=back)
    solver._cache_facility_state_from_current_page = MagicMock(return_value=None)
    solver._product_ocr_text = MagicMock(
        side_effect=lambda scope: (
            "订单暂停获取中"
            if order_states[page["room"]] in ("empty", "paused")
            else "获取订单中..."
            if order_states[page["room"]] in ("active", "active_without_button")
            else ""
        )
    )
    solver.read_time = MagicMock(
        return_value=3600,
        side_effect=lambda *args, **kwargs: (
            None
            if order_states[page["room"]] in ("empty", "paused")
            else solver.read_time.return_value
        ),
    )
    solver.double_read_time = MagicMock(
        return_value=datetime.now() + timedelta(hours=1)
    )
    solver.get_agent_from_room = MagicMock(side_effect=get_agent)


def use_trade_frames(
    solver, room, order_frame, *, panel_gray=None, first_slot_occupied=False
):
    use_order_pages(solver, {room: "active"})
    del solver._cache_facility_state_from_current_page
    del solver.get_agent_from_room
    solver.detect_room = MagicMock(return_value=room)
    solver.detect_room_type = MagicMock(return_value="贸易站")
    solver._can_refresh_idle_dorm_search = MagicMock(return_value=False)
    solver.turn_on_room_detail = MagicMock()
    solver.wait_product_complete = MagicMock()
    solver.recog.update = MagicMock()
    solver._read_trade_product_card = MagicMock(wraps=solver._read_trade_product_card)

    closed_frame = np.zeros_like(order_frame)
    open_button = ((1560, 1020), (1590, 1050))
    closed_button = ((1530, 1020), (1560, 1050))
    enter_room, find_order_marker, open_orders = (
        solver.enter_room,
        solver.find,
        solver.tap,
    )
    panel_open = False

    def show_frame(rgb):
        solver.recog._img = solver.recog.img = rgb
        solver.recog.gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)

    def enter(target):
        nonlocal panel_open
        enter_room(target)
        panel_open = panel_gray is not None
        show_frame(
            cv2.cvtColor(panel_gray, cv2.COLOR_GRAY2RGB) if panel_open else closed_frame
        )

    def find(resource, **kwargs):
        if solver.scene() == Scene.INFRA_DETAILS:
            if panel_open and resource == "arrange_check_in_on":
                return open_button
            if panel_open and resource == "infra_no_operator":
                scope = kwargs.get("scope")
                if first_slot_occupied and scope and scope[0][1] == 135:
                    return None
                return open_button
            if not panel_open and resource == "arrange_check_in":
                return closed_button
        return find_order_marker(resource)

    def tap(position, **kwargs):
        nonlocal panel_open
        if position == open_button:
            assert panel_open
            panel_open = False
            show_frame(closed_frame)
            return
        assert not panel_open
        open_orders(position, **kwargs)
        show_frame(order_frame)

    solver.enter_room = MagicMock(side_effect=enter)
    solver.find = MagicMock(side_effect=find)
    solver.tap = MagicMock(side_effect=tap)


def test_stale_trade_level_does_not_admit_run_order(solver):
    room = "room_1_1"
    solver.op_data.facility_levels[room] = 1
    use_trade_frames(solver, room, card(2))

    solver.plan_run_order(room)

    assert not solver.tasks
    assert room not in solver.op_data.run_order_rooms
    assert solver.op_data.facility_product(room) == "orundum"


def test_stale_trade_level_preserves_observed_order_and_queued_switch(solver):
    room = "room_1_1"
    solver.op_data.facility_levels[room] = 1
    solver.op_data.plan[room][0].facility = "贸易站"
    solver.op_data.update_facility_state(room, "trade", "orundum")
    del solver.queue_product_switches
    use_trade_frames(solver, room, card(2))
    solver.queue_product_switches()
    (pending,) = solver.tasks
    assert pending.type == TaskTypes.SWITCH_PRODUCT

    assert solver.get_run_order_time(room) is not None
    solver.queue_product_switches()

    assert len(solver.tasks) == 1
    assert solver.tasks[0] is pending
    assert solver.op_data.facility_product(room) == "orundum"


def test_countdown_uses_open_panel_capacity_without_mood(solver, frame):
    room = "room_1_1"
    solver.op_data.facility_levels.pop(room, None)
    use_trade_frames(solver, room, card(1), panel_gray=frame("m302-empty2"))

    assert solver.get_run_order_time(room) is not None

    assert solver.op_data.facility_product(room) == "lmd"
    solver._read_trade_product_card.assert_not_called()


@pytest.mark.parametrize("read_mood", [False, True])
def test_three_slot_panel_requires_strategy_card_with_low_order_page_title(
    solver, frame, read_mood
):
    room = "room_1_1"
    solver.op_data.facility_levels.pop(room, None)
    order_frame = card(2)
    marks = bytes2img((FIXTURES / "trade_level_marks.png").read_bytes())
    order_frame[28:86, 876:944] = marks[116:174]
    use_trade_frames(
        solver,
        room,
        order_frame,
        panel_gray=frame("b102-empty2"),
        first_slot_occupied=True,
    )
    solver.read_screen = MagicMock(return_value="鸿雪")
    solver.read_accurate_mood = MagicMock(return_value=24)

    assert solver.get_run_order_time(room, read_mood=read_mood) is not None

    assert solver.op_data.facility_product(room) == "orundum"
    solver._read_trade_product_card.assert_called_once()


def use_mood_pages(solver, monkeypatch, occupants):
    solver.op_data.facility_levels["train"] = 0
    workshop = MagicMock()
    monkeypatch.setattr(base_schedule, "try_workshop_tasks", workshop)
    monkeypatch.setattr(rest_planning, "try_workshop_tasks", workshop)
    if not hasattr(solver, "_page"):
        solver.back = MagicMock()
    solver._plan_dorm_recovery = MagicMock(return_value=True)

    def read_room(room, *args, **kwargs):
        if hasattr(solver, "_page"):
            assert not solver._page["open"], (
                "进入房间读取干员心情前，必须先退出订单详情界面返回房间视图"
            )
        result = []
        for index, name in enumerate(occupants[room]):
            if name:
                operator = solver.op_data.operators[name]
                operator.current_room, operator.current_index = room, index
                operator.mood, operator.time_stamp = 24, datetime.now()
            result.append({"agent": name, "mood": 24 if name else -1})
        solver._reconcile_room_observation(room, result)
        return result

    solver.get_agent_from_room = MagicMock(side_effect=read_room)
    solver.planned = False
    solver.error = False


@pytest.mark.parametrize("state", ["empty", "paused"])
def test_inactive_order_page_returns_no_run_order_time(solver, state):
    use_order_pages(solver, {"room_1_1": state})

    assert solver.get_run_order_time("room_1_1") is None

    solver.read_time.assert_called_once_with(
        solver._run_order_time_region(), None, use_digit_reader=True
    )
    solver._product_ocr_text.assert_called_once()
    solver.double_read_time.assert_not_called()
    assert solver.scene_graph_navigation.call_args_list == [
        call(Scene.INFRA_DETAILS),
        call(Scene.INFRA_MAIN),
    ]


def test_no_run_order_time_does_not_create_an_immediate_task(solver):
    shift = SchedulerTask(
        time=datetime.now() + timedelta(hours=2), task_type=TaskTypes.SHIFT_ON
    )
    solver.tasks = [shift]
    solver.get_run_order_time.return_value = None

    solver.plan_run_order("room_1_1")

    assert solver.tasks == [shift]


@pytest.mark.parametrize("mode", ["xhigh", "low"])
@pytest.mark.parametrize(
    "feedback", ["ready", "delayed", "dropped", "stuck", "network", "network_timeout"]
)
def test_order_countdown_exit_waits_for_each_back_action(
    solver, monkeypatch, mode, feedback
):
    room = "room_1_1"
    use_order_pages(solver, {room: "active"})
    config.conf.performance_mode = mode
    profile = solver.performance_profile
    now = 0.0
    page = Scene.ORDER_LIST
    due = None
    sends = []

    def observe():
        nonlocal due, page
        if due is not None and now >= due:
            page = Scene.INFRA_DETAILS if page == Scene.ORDER_LIST else Scene.INFRA_MAIN
            due = None
        return page

    def sleep(interval):
        nonlocal now
        now += interval

    def back(interval=1):
        nonlocal due, page
        assert page in (Scene.ORDER_LIST, Scene.INFRA_DETAILS)
        assert due is None, "上次返回的画面尚未变化就重复发送了按键"
        sends.append((page, now, interval))
        if feedback.startswith("network") and len(sends) == 1:
            page = Scene.CONNECTING
        elif feedback != "stuck" and (feedback != "dropped" or len(sends) != 1):
            due = now + (
                profile.transition_timeout * 0.7 if feedback == "delayed" else 0
            )
        sleep(interval)

    def network_completed(**kwargs):
        nonlocal page
        assert page == Scene.CONNECTING
        if feedback == "network_timeout":
            return False
        page = Scene.INFRA_DETAILS
        return True

    solver.scene = observe
    solver.sleep = sleep
    solver.back = back
    solver.waiting_solver = MagicMock(side_effect=network_completed)
    solver.scene_graph_navigation.side_effect = AssertionError(
        "正常订单返回不需要通用场景恢复"
    )
    monkeypatch.setattr(base_schedule, "monotonic", lambda: now)

    if feedback == "network_timeout":
        with pytest.raises(RecognizeError, match="联网等待超时"):
            solver.get_run_order_time(room)
        assert [stage for stage, _, _ in sends] == [Scene.ORDER_LIST]
        solver.waiting_solver.assert_called_once()
    elif feedback == "stuck":
        with pytest.raises(RecognizeError, match="返回"):
            solver.get_run_order_time(room)
        assert [stage for stage, _, _ in sends] == [Scene.ORDER_LIST] * 2
    else:
        assert isinstance(solver.get_run_order_time(room), datetime)
        assert page == Scene.INFRA_MAIN
        assert [stage for stage, _, _ in sends] == (
            [Scene.ORDER_LIST] * (2 if feedback == "dropped" else 1)
            + [Scene.INFRA_DETAILS]
        )
        if feedback == "network":
            solver.waiting_solver.assert_called_once()
    if feedback in ("dropped", "stuck"):
        assert sends[1][1] - sends[0][1] >= profile.transition_timeout
    assert all(interval == profile.poll_interval for _, _, interval in sends)
    solver.read_time.assert_called_once()


@pytest.mark.parametrize("cleanup_failed", [True, False])
def test_order_exit_reconciles_uncertain_back_before_next_key(
    solver, monkeypatch, cleanup_failed
):
    room = "room_1_1"
    use_order_pages(solver, {room: "active"})
    confirmed_back = solver.back
    solver.device = MagicMock()
    solver.recog.update = MagicMock()
    monkeypatch.setattr(order_execution, "csleep", MagicMock())
    pressed = []

    def uncertain_back(interval):
        pressed.append(solver.scene())
        confirmed_back(interval=interval)
        if len(pressed) == 1:
            cause = ConnectionError("返回键发送后断线")
            cause.cleanup_failed = cleanup_failed
            raise TouchFailure(
                SimpleNamespace(touch_backend="adb"),
                "windows",
                cause,
                delivery_unknown=True,
                transport="adb",
            )

    solver.back = uncertain_back
    if cleanup_failed:
        with pytest.raises(TouchFailure):
            solver.get_run_order_time(room)
        assert pressed == [Scene.ORDER_LIST]
        solver.device.reconnect.assert_not_called()
    else:
        assert isinstance(solver.get_run_order_time(room), datetime)
        assert pressed == [Scene.ORDER_LIST, Scene.INFRA_DETAILS]
        assert solver.scene() == Scene.INFRA_MAIN
        solver.device.reconnect.assert_called_once_with()
        solver.recog.update.assert_called_once_with()
    solver.read_time.assert_called_once()


@pytest.mark.parametrize("recovered", [True, False])
def test_order_exit_confirms_map_after_unexpected_scene(solver, recovered):
    room = "room_1_1"
    use_order_pages(solver, {room: "active"})
    scenes = [Scene.ORDER_LIST, Scene.INDEX]
    scenes.append(Scene.INFRA_MAIN if recovered else Scene.OPERATOR_SELECT)
    solver.scene = MagicMock(side_effect=scenes)
    solver.tap_index_element = MagicMock()
    if recovered:
        assert isinstance(solver.get_run_order_time(room), datetime)
    else:
        with pytest.raises(RecognizeError, match="未确认返回基建地图"):
            solver.get_run_order_time(room)
    solver.scene_graph_navigation.assert_not_called()
    solver.tap_index_element.assert_called_once_with("infrastructure")
    solver.back.assert_called_once()
    solver.read_time.assert_called_once()


def test_order_return_after_network_restart_can_log_in_and_reach_map(solver):
    room = "room_1_1"
    use_order_pages(solver, {room: "active"})
    solver.scene = MagicMock(
        side_effect=[
            Scene.ORDER_LIST,
            Scene.CONNECTING,
            Scene.LOGIN_QUICKLY,
            Scene.INDEX,
            Scene.INFRA_MAIN,
        ]
    )
    solver.waiting_solver = MagicMock(return_value=False)
    solver.login = MagicMock()
    solver.tap_index_element = MagicMock()
    with pytest.raises(base_schedule.OrderReturnUnresolved, match="联网"):
        solver.get_run_order_time(room)
    solver.transition()
    solver.login.assert_called_once_with()
    solver.tap_index_element.assert_called_once_with("infrastructure")
    solver.scene_graph_navigation.assert_not_called()
    solver.read_time.assert_called_once()


@pytest.mark.parametrize("mode", ["xhigh", "low"])
@pytest.mark.parametrize("recovery", ["immediate", "transition", "graph"])
def test_unknown_order_exit_cancels_late_staffing_without_confirming(
    solver, monkeypatch, mode, recovery
):
    room = "room_1_1"
    use_order_pages(solver, {room: "active"})
    config.conf.performance_mode = mode
    profile = solver.performance_profile
    refresh = solver._queue_order_refresh(room)
    original_time = refresh.time
    page = Scene.UNKNOWN
    now = 0.0
    actions = []

    def wait(interval):
        nonlocal page, now
        now += interval
        if (
            recovery == "immediate"
            and page == Scene.UNKNOWN
            and now >= profile.poll_interval * 2
        ):
            page = Scene.INFRA_ARRANGE_CONFIRM

    def cancel(pos, interval):
        nonlocal page
        assert page == Scene.INFRA_ARRANGE_CONFIRM and pos == (640, 1070)
        actions.append(("cancel", page))
        page = Scene.RIIC_OPERATOR_SELECT

    def back(interval):
        nonlocal page
        actions.append(("back", page))
        page = {
            Scene.RIIC_OPERATOR_SELECT: Scene.INFRA_DETAILS,
            Scene.INFRA_DETAILS: Scene.INFRA_MAIN,
        }[page]

    def read(*args, **kwargs):
        solver.tap = cancel
        return 3600

    solver.scene = lambda: page
    solver.sleep = wait
    solver.back = back
    solver.read_time.side_effect = read
    solver.tap_element = MagicMock(side_effect=AssertionError("读单恢复不能提交排班"))
    monkeypatch.setattr(base_schedule, "monotonic", lambda: now)
    if recovery != "immediate":
        solver._read_pending_order_times(room)
        assert refresh in solver.tasks and refresh.time == original_time
        assert refresh.execution_failure
        assert actions == [] and now == pytest.approx(profile.transition_timeout)
        page = Scene.INFRA_ARRANGE_CONFIRM
        if recovery == "transition":
            solver.transition()
        else:
            BaseSchedulerSolver.scene_graph_navigation(solver, Scene.INFRA_MAIN)
    else:
        assert isinstance(solver.get_run_order_time(room), datetime)
    assert page == Scene.INFRA_MAIN
    assert actions == [
        ("cancel", Scene.INFRA_ARRANGE_CONFIRM),
        ("back", Scene.RIIC_OPERATOR_SELECT),
        ("back", Scene.INFRA_DETAILS),
    ]
    assert not getattr(solver, "_order_return_unresolved", False)
    solver.scene_graph_navigation.assert_not_called()
    solver.read_time.assert_called_once()


@pytest.mark.parametrize("state", ["empty", "paused"])
def test_inactive_order_does_not_block_other_orders_or_normal_planning(solver, state):
    use_order_pages(solver, {"room_1_1": state, "room_2_2": "active"})
    shift = SchedulerTask(
        time=datetime.now() + timedelta(hours=2), task_type=TaskTypes.SHIFT_ON
    )
    solver.tasks = [shift]
    solver.planned = False
    solver.error = False
    solver.agent_get_mood = MagicMock(return_value=None)
    solver.plan_solver = MagicMock()

    solver.infra_main()

    orders = [task for task in solver.tasks if task.type == TaskTypes.RUN_ORDER]
    assert len(orders) == 1
    assert orders[0].meta_data == "room_2_2"
    assert shift in solver.tasks
    assert solver.read_time.call_count == 2
    solver._product_ocr_text.assert_called_once()
    solver.double_read_time.assert_not_called()
    solver.plan_solver.assert_called_once()
    assert solver.planned
    assert not solver.error


def test_order_resumes_after_an_inactive_page_without_losing_room_eligibility(solver):
    states = {"room_1_1": "paused"}
    use_order_pages(solver, states)

    solver.plan_run_order("room_1_1")

    assert solver.tasks == []
    assert "room_1_1" in solver.op_data.run_order_rooms
    solver.read_time.assert_called_once()
    solver._product_ocr_text.assert_called_once()
    solver.double_read_time.assert_not_called()

    states["room_1_1"] = "active"
    before = datetime.now()
    solver.plan_run_order("room_1_1")
    after = datetime.now()

    assert len(solver.tasks) == 1
    assert solver.tasks[0].meta_data == "room_1_1"
    offset = timedelta(seconds=3600, minutes=-config.conf.run_order_delay)
    assert before + offset <= solver.tasks[0].time <= after + offset
    assert solver.read_time.call_count == 2
    solver._product_ocr_text.assert_called_once()
    solver.double_read_time.assert_not_called()


def test_confirmed_pause_skips_digit_retries_and_reuses_order_observation(
    solver, monkeypatch
):
    from arknights_mower.utils import product_recognition

    room = "room_1_1"
    use_order_pages(solver, {room: "paused"})
    solver._cache_facility_state_from_current_page.return_value = (
        "龙门商法",
        "已确认订单类型",
    )
    monkeypatch.setattr(
        product_recognition, "trade_order_is_paused", lambda frame: True, raising=False
    )
    assert solver.get_run_order_time(room) is None

    solver.read_time.assert_not_called()
    solver._product_ocr_text.assert_not_called()
    solver.tap.assert_called_once()
    assert solver.get_agent_from_room.call_args.kwargs["observed_facilities"] == {room}
    assert solver.scene() == Scene.INFRA_MAIN


@pytest.mark.parametrize("capacity", [2, None])
@pytest.mark.parametrize("staffed", [False, True])
def test_confirmed_pause_checks_staff_before_retrying_order_type(
    solver, monkeypatch, capacity, staffed
):
    from arknights_mower.utils import product_recognition

    room = "room_1_1"
    use_order_pages(solver, {room: "empty"})
    del solver.get_agent_from_room
    del solver._cache_facility_state_from_current_page
    solver.op_data.update_facility_state(room, "trade", "orundum")
    monkeypatch.setattr(product_recognition, "trade_order_is_paused", lambda _: True)
    occupancy = None if capacity is None else (int(staffed), capacity)
    for module in (facility_observation, room_observation):
        monkeypatch.setattr(module, "read_room_occupancy", lambda _: occupancy)
    solver._work_room_panel = MagicMock(return_value="open")
    solver.detect_room_type = MagicMock(return_value="贸易站")
    solver._can_refresh_idle_dorm_search = MagicMock(return_value=False)
    solver.turn_on_room_detail = MagicMock()
    solver.wait_product_complete = MagicMock()
    solver.recog.gray = np.zeros((1080, 1920), dtype=np.uint8)
    solver.read_screen = MagicMock(return_value="鸿雪")
    solver.read_accurate_mood = MagicMock(return_value=18)
    find_order_marker = solver.find
    roster_read = False

    def find(resource, **kwargs):
        nonlocal roster_read
        if resource == "infra_no_operator":
            assert solver.scene() == Scene.INFRA_DETAILS
            vacant = roster_read or not staffed
            roster_read = True
            return vacant
        return find_order_marker(resource)

    def read_card():
        if not roster_read:
            raise RecognizeError("未读到订单类型")
        assert solver.scene() == Scene.ORDER_LIST
        return "lmd", True

    solver.find = MagicMock(side_effect=find)
    solver._read_trade_product_card = MagicMock(side_effect=read_card)

    assert solver.get_run_order_time(room) is None

    assert roster_read
    assert solver.op_data.operators["鸿雪"].current_room == (room if staffed else "")
    assert solver.op_data.facility_product(room) == ("lmd" if staffed else "orundum")
    order_page_visits = 2 if staffed and capacity is None else 1
    assert solver._read_trade_product_card.call_count == order_page_visits
    assert solver.tap.call_count == order_page_visits
    solver.read_time.assert_not_called()
    solver._product_ocr_text.assert_not_called()
    assert solver.scene() == Scene.INFRA_MAIN


@pytest.mark.parametrize("state", ["active", "active_without_button", "unknown"])
def test_valid_countdown_admits_order_without_requiring_accelerate_button(
    solver, state
):
    use_order_pages(solver, {"room_1_1": state})
    before = datetime.now()

    solver.plan_run_order("room_1_1")

    after = datetime.now()
    assert len(solver.tasks) == 1
    assert solver.tasks[0].meta_data == "room_1_1"
    offset = timedelta(seconds=3600, minutes=-config.conf.run_order_delay)
    assert before + offset <= solver.tasks[0].time <= after + offset
    solver.read_time.assert_called_once_with(
        solver._run_order_time_region(), None, use_digit_reader=True
    )
    solver._product_ocr_text.assert_not_called()
    solver.double_read_time.assert_not_called()


@pytest.mark.parametrize("state", ["active", "active_without_button", "unknown"])
def test_unreadable_countdown_is_not_inactivity_or_an_immediate_order(solver, state):
    use_order_pages(solver, {"room_1_1": state})
    solver.read_time.return_value = None
    shift = SchedulerTask(
        time=datetime.now() + timedelta(hours=2), task_type=TaskTypes.SHIFT_ON
    )
    solver.tasks = [shift]

    with pytest.raises(RecognizeError, match="无法读取贸易站订单倒计时"):
        solver.plan_run_order("room_1_1")

    assert solver.tasks == [shift]
    assert "room_1_1" in solver.op_data.run_order_rooms
    solver._product_ocr_text.assert_called_once()
    solver.double_read_time.assert_not_called()


@pytest.mark.parametrize(
    "collect_only,remaining,expected",
    [
        (False, 120, datetime(2026, 10, 14, 23, 58, 30, 250000)),
        (True, 120, datetime(2026, 10, 15, 0, 1, 30, 250000)),
        (True, 0, datetime(2026, 10, 14, 23, 59, 30, 250000)),
    ],
)
def test_order_task_time_uses_the_observed_countdown(
    solver, monkeypatch, collect_only, remaining, expected
):
    room = "room_1_1"
    if collect_only:
        place_jaye(solver, monkeypatch)
    use_order_pages(solver, {room: "active"})
    config.conf.run_order_delay = 3
    solver.recog.capture_started_at = datetime(2026, 10, 14, 23, 59, 30, 250000)
    solver.read_time.return_value = remaining

    solver.plan_run_order(room)

    (task,) = solver.tasks
    assert task.run_order_collect_only is collect_only
    assert task.time == expected


def test_confirmed_zero_countdown_can_still_create_a_due_order(solver):
    use_order_pages(solver, {"room_1_1": "active_without_button"})
    solver.read_time.return_value = 0

    solver.plan_run_order("room_1_1")

    assert len(solver.tasks) == 1
    assert solver.tasks[0].meta_data == "room_1_1"
    assert solver.tasks[0].time <= datetime.now()
    solver.read_time.assert_called_once()
    solver._product_ocr_text.assert_not_called()
    solver.double_read_time.assert_not_called()


def use_delayed_order_page(solver, monkeypatch, *, label_on_tap=None, label_delay=0):
    from arknights_mower.utils import solver as runtime

    states = {"room_1_1": "unrecognized"}
    use_order_pages(solver, states)
    find, open_orders = solver.find, solver.tap
    clock = SimpleNamespace(now=0.0, taps=[], checked=False)

    def advance(seconds):
        assert seconds > 0
        clock.now += seconds
        assert clock.now <= 6.0, "重试不得延长订单页的观察期限"

    def tap(point):
        assert point == (96, 1026)
        clock.taps.append(clock.now)
        open_orders(point)

    def update():
        clock.checked = False
        if (
            clock.taps
            and len(clock.taps) == label_on_tap
            and clock.now - clock.taps[-1] >= label_delay
        ):
            states["room_1_1"] = "active_without_button"

    def observe(resource, *_):
        if resource == "order_label":
            assert not clock.checked, "等待订单页时不得原地反复检查同一帧"
            clock.checked = True
        return find(resource)

    # 调度和读屏共用时钟，保留真实点击、等待和观察期限检查。
    monkeypatch.setattr(base_schedule, "monotonic", lambda: clock.now)
    monkeypatch.setattr(runtime, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(runtime, "csleep", advance)
    solver.device = SimpleNamespace(tap=tap)
    solver.recog.find = observe
    solver.recog.update = update
    del solver.find, solver.tap, solver.sleep
    return clock


@pytest.mark.parametrize(
    "timeout,retry_at,deadline", [(2.5, 2.5, 5.0), (6.0, 3.0, 6.0)]
)
def test_missing_order_page_still_raises_and_preserves_existing_tasks(
    solver, monkeypatch, timeout, retry_at, deadline
):
    config.conf.selection_transition_timeout = timeout
    clock = use_delayed_order_page(solver, monkeypatch)
    shift = SchedulerTask(
        time=datetime.now() + timedelta(hours=2), task_type=TaskTypes.SHIFT_ON
    )
    solver.tasks = [shift]
    original_time = shift.time

    with pytest.raises(RecognizeError, match="未成功进入订单或制造详情界面"):
        solver.plan_run_order("room_1_1")

    assert clock.taps == pytest.approx([0, retry_at])
    assert clock.now == pytest.approx(deadline)
    assert solver.tasks == [shift]
    assert solver.tasks[0] is shift and shift.time == original_time
    solver.read_time.assert_not_called()
    solver.double_read_time.assert_not_called()
    solver._product_ocr_text.assert_not_called()


def test_order_page_observes_delayed_label_before_retry(solver, monkeypatch):
    config.conf.selection_transition_timeout = 2.5
    clock = use_delayed_order_page(solver, monkeypatch, label_on_tap=1, label_delay=0.4)

    solver.plan_run_order("room_1_1")

    assert clock.taps == [0]
    assert clock.now == pytest.approx(0.4)
    solver.read_time.assert_called_once_with(
        solver._run_order_time_region(), None, use_digit_reader=True
    )
    (task,) = solver.tasks
    assert task.type == TaskTypes.RUN_ORDER
    assert task.meta_data == "room_1_1"


def test_order_page_recovers_after_one_retry_without_accelerate_button(
    solver, monkeypatch
):
    config.conf.selection_transition_timeout = 2.5
    clock = use_delayed_order_page(solver, monkeypatch, label_on_tap=2)

    solver.plan_run_order("room_1_1")

    assert clock.taps == pytest.approx([0, 2.5])
    # 第二次点击后 0.2 秒的第一帧就有订单标签。
    assert clock.now == pytest.approx(2.7)
    solver.read_time.assert_called_once_with(
        solver._run_order_time_region(), None, use_digit_reader=True
    )
    (task,) = solver.tasks
    assert task.type == TaskTypes.RUN_ORDER
    assert task.meta_data == "room_1_1"


def test_cleared_cache_startup_corrects_empty_trade_room_before_reading_orders(
    solver, monkeypatch
):
    use_order_pages(solver, {"room_1_1": "empty", "room_2_2": "active"})
    use_mood_pages(
        solver,
        monkeypatch,
        {
            "room_1_1": [""],
            "room_2_2": ["图耶"],
            "dormitory_1": ["杜林", "蜜莓", "", "", ""],
        },
    )
    for operator in solver.op_data.operators.values():
        operator.current_room, operator.current_index = "", -1
        operator.time_stamp = None
    solver.defer_backup_plan_until_mood_read = True
    solver._read_initial_card_mood = MagicMock()
    solver._queue_initial_fia = MagicMock(return_value=False)
    solver.backup_plan_solver = MagicMock()

    solver.infra_main()

    corrections = [
        task for task in solver.tasks if task.type == TaskTypes.SELF_CORRECTION
    ]
    assert len(corrections) == 1
    assert corrections[0].plan["room_1_1"] == ["鸿雪"]
    assert solver.op_data.get_current_room("room_1_1", True) == [""]
    solver._product_ocr_text.assert_not_called()
    solver.read_time.assert_not_called()
    assert not solver.error


@pytest.mark.parametrize("trigger", ["planning", "refresh"])
def test_paused_order_reconciles_empty_room_despite_recent_occupancy_cache(
    solver, monkeypatch, trigger
):
    states = {"room_1_1": "paused", "room_2_2": "active"}
    occupants = {"room_1_1": [""]}
    use_order_pages(solver, states)
    use_mood_pages(solver, monkeypatch, occupants)
    assert solver.op_data.get_current_room("room_1_1", True) == ["鸿雪"]
    assert not solver.op_data.operators["鸿雪"].need_to_refresh()

    refresh = None
    if trigger == "refresh":
        refresh = SchedulerTask(task_type=TaskTypes.REFRESH_TIME, meta_data="room_1_1")
        solver.tasks = [refresh]
        solver.task = refresh
        solver.infra_main()
        assert any(task is refresh for task in solver.tasks)
        assert refresh.execution_failure
        assert not solver.planned

    solver.infra_main()

    assert solver.op_data.get_current_room("room_1_1", True) == [""]
    corrections = [
        task for task in solver.tasks if task.type == TaskTypes.SELF_CORRECTION
    ]
    assert len(corrections) == 1
    assert corrections[0].plan["room_1_1"] == ["鸿雪"]
    waiting = [
        task
        for task in solver.tasks
        if task.type == TaskTypes.REFRESH_TIME and task.meta_data == "room_1_1"
    ]
    if refresh is None:
        assert not waiting
    else:
        assert len(waiting) == 1 and waiting[0] is refresh
        assert refresh.execution_failure
        original_time = refresh.time
    assert not any(
        task.type == TaskTypes.RUN_ORDER and task.meta_data == "room_1_1"
        for task in solver.tasks
    )
    assert not solver.error

    # 通过真实房间安排执行纠错，确认入驻后立即读取订单。
    correction = corrections[0]
    solver.task = correction
    solver.waiting_scene = []
    order_find = solver.find
    with monkeypatch.context() as arrangement:
        for name in (
            "turn_on_room_detail",
            "record_selection_success",
            "_track_idle_dorm_shift",
            "_finish_idle_dorm_shift",
        ):
            arrangement.setattr(solver, name, MagicMock(), raising=False)
        arrangement.setattr(
            solver, "ensure_dorm_recovery_order", MagicMock(return_value=False)
        )
        arrangement.setattr(
            solver, "_can_refresh_idle_dorm_search", MagicMock(return_value=False)
        )
        arrangement.setattr(
            solver,
            "find",
            MagicMock(
                side_effect=lambda resource: (
                    True if resource == "confirm_blue" else order_find(resource)
                )
            ),
        )
        arrangement.setattr(solver, "scene", MagicMock(return_value=Scene.INFRA_MAIN))
        arrangement.setattr(solver.recog, "update", MagicMock(), raising=False)
        arrangement.setattr(solver, "choose_agent", MagicMock())

        def confirm_staffing(room, new_plan):
            occupants[room] = solver.choose_agent.call_args.args[0].copy()
            states[room] = "active"

        arrangement.setattr(
            solver, "tap_confirm", MagicMock(side_effect=confirm_staffing)
        )
        solver.agent_arrange(correction.plan)

    assert solver.op_data.get_current_room("room_1_1", True) == ["鸿雪"]
    assert correction.plan == {}
    solver.tasks.remove(correction)
    if refresh is not None:
        assert refresh.time == original_time
        assert all(task is not refresh for task in solver.tasks)
    assert any(
        task.type == TaskTypes.RUN_ORDER and task.meta_data == "room_1_1"
        for task in solver.tasks
    )
    assert not solver.error


def test_paused_order_with_observed_staff_does_not_force_an_empty_room_correction(
    solver,
):
    use_order_pages(solver, {"room_1_1": "paused"})

    solver.plan_run_order("room_1_1")

    assert solver.tasks == []
    assert solver.op_data.get_current_room("room_1_1", True) == ["鸿雪"]
    solver.get_agent_from_room.assert_called_once()
    read = solver.get_agent_from_room.call_args
    assert read.args == ("room_1_1", None)
    assert read.kwargs["force_mood"] is True
    assert solver.scene_graph_navigation.call_args_list == [
        call(Scene.INFRA_DETAILS),
        call(Scene.INFRA_MAIN),
    ]


def test_failed_paused_room_read_preserves_cache_and_existing_tasks(solver):
    use_order_pages(solver, {"room_1_1": "paused"})
    solver.get_agent_from_room.side_effect = RecognizeError("驻员读取失败")
    shift = SchedulerTask(task_type=TaskTypes.SHIFT_ON)
    solver.tasks = [shift]
    timestamp = solver.op_data.operators["鸿雪"].time_stamp

    with pytest.raises(RecognizeError, match="驻员读取失败"):
        solver.plan_run_order("room_1_1")

    assert solver.tasks == [shift]
    assert solver.op_data.get_current_room("room_1_1", True) == ["鸿雪"]
    assert solver.op_data.operators["鸿雪"].time_stamp == timestamp


def test_wrong_room_after_paused_order_keeps_roster_and_refresh(solver, monkeypatch):
    from arknights_mower.utils import product_recognition

    room = "room_1_1"
    use_order_pages(solver, {room: "paused"})
    monkeypatch.setattr(product_recognition, "trade_order_is_paused", lambda _: True)
    solver._cache_facility_state_from_current_page.return_value = ("龙门商法", "读单")
    solver.get_agent_from_room = BaseSchedulerSolver.get_agent_from_room.__get__(solver)
    solver._can_refresh_idle_dorm_search = MagicMock(return_value=False)
    solver.turn_on_room_detail = MagicMock()
    solver.wait_product_complete = MagicMock()
    solver._work_room_panel = MagicMock(side_effect=RecognizeError("返回了 B202"))
    refresh = SchedulerTask(task_type=TaskTypes.REFRESH_TIME, meta_data=room)
    solver.tasks = [refresh]
    due = refresh.time
    operator = solver.op_data.operators["鸿雪"]
    timestamp = operator.time_stamp

    with pytest.raises(RecognizeError, match="返回了 B202"):
        solver.plan_run_order(room)

    assert solver.op_data.get_current_room(room, True) == ["鸿雪"]
    assert operator.time_stamp == timestamp
    assert solver.tasks == [refresh]
    assert refresh.time == due
    solver._cache_facility_state_from_current_page.assert_called_once()


def test_two_paused_empty_rooms_keep_independent_refresh_responsibilities(
    solver, monkeypatch
):
    rooms = ("room_1_1", "room_2_2")
    use_order_pages(solver, dict.fromkeys(rooms, "paused"))
    use_mood_pages(solver, monkeypatch, {room: [""] for room in rooms})
    for room in rooms:
        solver._queue_order_refresh(room)
        solver.plan_run_order(room)
    waiting = {
        task.meta_data: task
        for task in solver.tasks
        if task.type == TaskTypes.REFRESH_TIME
    }
    assert set(waiting) == set(rooms)
    original_times = {room: task.time for room, task in waiting.items()}
    assert all(task.execution_failure for task in waiting.values())
    assert any(task.type == TaskTypes.SELF_CORRECTION for task in solver.tasks)
    for _ in range(3):
        solver._resume_failed_tasks()
        solver._queue_missing_run_order_reads()
        for room in rooms:
            solver.plan_run_order(room)
        pending = [task for task in solver.tasks if task.type == TaskTypes.REFRESH_TIME]
        assert len(pending) == 2
        assert all(task is waiting[task.meta_data] for task in pending)
        assert all(task.time == original_times[task.meta_data] for task in pending)
        assert all(task.execution_failure for task in pending)
    assert solver.read_time.call_count == 2
