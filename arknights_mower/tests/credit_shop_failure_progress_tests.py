"""购物观测失败保留原流程，只在相关成功观测后继续剩余购物。"""

import pickle
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, call

import pytest

from arknights_mower.solvers import clue_credit
from arknights_mower.solvers.base_scheduler import clue_flow
from arknights_mower.solvers.shop import CreditShop, CreditShopIncomplete
from arknights_mower.tests.clue_credit_tests import (
    prepare_clue_dispatch,
    prepare_empty_clue_workflow,
)
from arknights_mower.tests.clue_credit_tests import shopping as shopping
from arknights_mower.utils import config
from arknights_mower.utils.datetime import get_server_time
from arknights_mower.utils.recognize import Recognizer
from arknights_mower.utils.scene import Scene
from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes

FIXTURES = Path(__file__).parent / "fixtures" / "credit_shop"


def shop_frame(filename, scene=Scene.SHOP_CREDIT):
    recog = Recognizer(None, (FIXTURES / filename).read_bytes())
    recog.get_scene = MagicMock(return_value=scene)
    return recog


def incomplete():
    return CreditShopIncomplete(
        "信用商店物资领取尚未确认完成",
        pending_reward={
            "kind": "collect",
            "dismissed": True,
            "touch": None,
            "before_balance": 490,
            "price": None,
        },
        observation={
            "scene": Scene.SHOP_CREDIT,
            "balance": 582,
            "products": None,
            "collectable": False,
        },
    )


@pytest.fixture
def dispatch(shopping, monkeypatch):
    scheduler, shop, state = shopping
    clock = prepare_clue_dispatch(scheduler, state, monkeypatch)
    monkeypatch.setattr(clue_flow, "CreditShop", CreditShop)
    config.conf.clue_credit_on_demand = False
    scheduler.task = None
    scheduler.tasks = []
    scheduler.skip = MagicMock()
    scheduler.handle_error = MagicMock()
    scheduler.planned = True
    scheduler.todo_task = True
    scheduler.collect_notification = True
    scheduler.last_clue = clock.now() - timedelta(hours=2)
    scheduler.recog = shop_frame("shop_particles_20261031_071524.jpg")
    return scheduler, shop, state, clock


@pytest.mark.parametrize("kind", [TaskTypes.CLUE, TaskTypes.CLUE_PARTY])
def test_dispatch_retains_original_clue_work_and_releases_only_for_readable_shop(
    dispatch, monkeypatch, kind
):
    scheduler, _, state, clock = dispatch
    task = SchedulerTask(time=clock.now() - timedelta(minutes=20), task_type=kind)
    original_time = task.time
    checked_at = clock.now()
    scheduler.task = task
    scheduler.tasks = [task]
    scheduler.clue_new = MagicMock(side_effect=incomplete())
    run_shop = MagicMock(return_value=True)
    monkeypatch.setattr(CreditShop, "run", run_shop)

    scheduler.infra_main()

    assert scheduler.tasks == [task]
    assert scheduler.tasks[0] is task
    assert task.time == original_time
    assert scheduler.last_clue == checked_at
    assert task.execution_failure["dependency"] is True
    assert not getattr(task, "clue_access_record_pending", False)
    assert task.credit_shop_continuation["reward"] is task.credit_shop_pending["reward"]
    run_shop.assert_not_called()

    for _ in range(2):
        state.now += timedelta(minutes=5)
        scheduler.task = task
        scheduler.infra_main()
        assert task.execution_failure
        assert task.time == original_time
        assert scheduler.last_clue == checked_at
        assert scheduler.tasks == [task]
    scheduler.clue_new.assert_called_once_with()
    run_shop.assert_not_called()

    independent = SchedulerTask(time=clock.now(), task_type=TaskTypes.NOT_SPECIFIC)
    scheduler.tasks.append(independent)
    scheduler.task = independent
    scheduler.infra_main()
    assert scheduler.tasks == [task]
    assert task.execution_failure

    scheduler.recog = shop_frame("shop_ready_20261031_071521.jpg")
    scheduler._resume_failed_tasks()
    assert not getattr(task, "execution_failure", None)
    assert scheduler.tasks[0] is task
    assert task.time == original_time
    reward = task.credit_shop_continuation["reward"]
    scheduler.task = task
    scheduler.infra_main()

    run_shop.assert_called_once_with(resume=reward)
    scheduler.clue_new.assert_called_once_with()
    assert scheduler.tasks == []
    assert scheduler.last_clue == checked_at
    assert not hasattr(task, "credit_shop_pending")
    assert not hasattr(task, "credit_shop_continuation")
    assert not config.stop_mower.is_set()


def test_retained_shop_context_survives_task_persistence(dispatch):
    scheduler, _, _, clock = dispatch
    task = SchedulerTask(time=clock.now(), task_type=TaskTypes.DAILY)
    task.manual_steps = [
        TaskTypes.CREDIT_SHOP.display_value,
        TaskTypes.MISSION.display_value,
    ]
    scheduler._retain_credit_shop_failure(task, incomplete())

    restored = pickle.loads(pickle.dumps(task))
    scheduler.tasks = [restored]
    scheduler._resume_failed_tasks()

    assert restored.time == task.time
    assert restored.manual_steps == task.manual_steps
    assert restored.execution_failure == task.execution_failure
    assert restored.credit_shop_pending == task.credit_shop_pending
    assert (
        restored.credit_shop_continuation["reward"]
        is restored.credit_shop_pending["reward"]
    )
    scheduler.recog = shop_frame("shop_ready_20261031_071521.jpg")
    scheduler._resume_failed_tasks()
    assert not getattr(restored, "execution_failure", None)
    assert restored.manual_steps == task.manual_steps


def test_initial_clue_flow_rethrows_shop_failure(dispatch):
    scheduler, _, _, _ = dispatch
    prepare_empty_clue_workflow(scheduler)
    scheduler._run_clue_shop = MagicMock(side_effect=incomplete())
    with pytest.raises(CreditShopIncomplete):
        scheduler.clue_new()


@pytest.mark.parametrize("clues_enabled", [False, True])
def test_periodic_clue_keeps_one_original_shopping_continuation(
    dispatch, monkeypatch, clues_enabled
):
    scheduler, _, state, clock = dispatch
    scheduler.op_data = SimpleNamespace(run_order_rooms={})
    scheduler.enable_party = clues_enabled
    scheduler.todo_task = False
    scheduler.drone_room = None
    scheduler.drone_time = None
    scheduler.reload_time = clock.now()
    scheduler.no_pending_task = MagicMock(return_value=True)
    scheduler._clue_flow_resume_time = MagicMock(return_value=None)
    scheduler.clue_new = MagicMock(side_effect=incomplete())
    run_shop = MagicMock(side_effect=incomplete())
    monkeypatch.setattr(CreditShop, "run", run_shop)
    started_at = clock.now()

    scheduler.infra_main()

    assert len(scheduler.tasks) == 1
    task = scheduler.tasks[0]
    assert task.type == TaskTypes.CLUE
    assert task.time == started_at
    assert task.credit_shop_continuation["on_demand"] is False
    assert task.execution_failure
    assert scheduler.last_clue == started_at

    for _ in range(2):
        state.now += timedelta(minutes=5)
        scheduler.todo_task = False
        scheduler.reload_time = clock.now()
        scheduler.infra_main()
    assert scheduler.clue_new.call_count == int(clues_enabled)
    assert run_shop.call_count == int(not clues_enabled)
    assert scheduler.tasks == [task]
    assert task.time == started_at
    assert scheduler.last_clue == started_at

    independent = SchedulerTask(time=clock.now(), task_type=TaskTypes.NOT_SPECIFIC)
    scheduler.tasks.append(independent)
    scheduler.task = independent
    scheduler.infra_main()
    assert scheduler.tasks == [task]
    assert task.execution_failure

    scheduler.recog = shop_frame("shop_ready_20261031_071521.jpg")
    scheduler._resume_failed_tasks()
    assert not getattr(task, "execution_failure", None)
    reward = task.credit_shop_continuation["reward"]
    scheduler.task = task
    run_shop.side_effect = None
    scheduler.infra_main()

    run_shop.assert_called_with(resume=reward)
    assert run_shop.call_count == 1 + int(not clues_enabled)
    assert scheduler.clue_new.call_count == int(clues_enabled)
    assert task.time == started_at
    assert scheduler.tasks == []
    assert scheduler.last_clue == started_at


@pytest.mark.parametrize("on_demand", [False, True])
def test_periodic_clue_observes_and_resumes_restored_shopping(
    dispatch, monkeypatch, on_demand
):
    scheduler, _, state, clock = dispatch
    task = SchedulerTask(time=clock.now() - timedelta(days=4), task_type=TaskTypes.CLUE)
    error = incomplete()
    if on_demand:
        error.continuation = {"on_demand": True, "stage": 2, "settlement_checked": True}
        config.conf.clue_credit_on_demand = True
        monkeypatch.setattr(clue_credit, "CreditShop", CreditShop)
    scheduler._retain_credit_shop_failure(task, error)
    restored = pickle.loads(pickle.dumps(task))
    scheduler.tasks = [restored]
    scheduler.enable_party = True
    scheduler.drone_room = None
    scheduler.drone_time = None
    frame_name = "shop_particles_20261031_071524.jpg"

    def navigate(scene):
        if scene == Scene.SHOP_CREDIT:
            scheduler.recog = shop_frame(frame_name)

    scheduler.scene_graph_navigation.side_effect = navigate

    def run_shop(*, resume, on_demand=False):
        assert scheduler.recog.get_scene() == Scene.SHOP_CREDIT
        assert resume is restored.credit_shop_continuation["reward"]
        assert resume["dismissed"]
        assert on_demand is config.conf.clue_credit_on_demand
        return True

    shop_run = MagicMock(side_effect=run_shop)
    monkeypatch.setattr(CreditShop, "run", shop_run)

    def check():
        queued = scheduler.tasks
        prepare_empty_clue_workflow(scheduler)
        scheduler.tasks = queued
        scheduler.op_data.run_order_rooms = {}
        scheduler.find = lambda name, **_: True if name == "control_central" else None
        room_scene = scheduler.scene

        def scene():
            try:
                return room_scene()
            except StopIteration:
                return scheduler.recog.get_scene()

        scheduler.scene = scene
        scheduler.recog = shop_frame(frame_name, scene=Scene.INFRA_MAIN)
        scheduler.daily_visit_friend_attempt = get_server_time().date()
        scheduler.todo_task = False
        scheduler.reload_time = clock.now()
        scheduler.infra_main()

    check()

    scheduler.read_party_time.assert_called_once_with()
    assert scheduler.last_clue == clock.now()
    assert scheduler.tasks[0] is restored
    assert restored.time == task.time
    assert restored.execution_failure == task.execution_failure
    shop_run.assert_not_called()
    assert (
        scheduler.scene_graph_navigation.call_args_list.count(call(Scene.SHOP_CREDIT))
        == 1
    )

    state.now += timedelta(minutes=5)
    check()

    scheduler.enter_room.assert_not_called()
    shop_run.assert_not_called()
    assert len(scheduler.tasks) == 1
    assert scheduler.tasks[0] is restored
    assert restored.execution_failure == task.execution_failure
    assert (
        scheduler.scene_graph_navigation.call_args_list.count(call(Scene.SHOP_CREDIT))
        == 1
    )

    state.now += timedelta(hours=1)
    frame_name = "shop_ready_20261031_071521.jpg"
    check()

    scheduler.read_party_time.assert_called_once_with()
    assert scheduler.last_clue == clock.now()
    shop_run.assert_called_once()
    assert restored.time == task.time
    assert scheduler.tasks == []
    assert state.visits == []


def test_started_shop_continuation_keeps_time_during_new_flow_exclusion(
    dispatch, monkeypatch
):
    scheduler, _, _, clock = dispatch
    task = SchedulerTask(
        time=clock.now() - timedelta(minutes=20), task_type=TaskTypes.CLUE
    )
    scheduler._retain_credit_shop_failure(task, incomplete())
    scheduler.tasks = [task]
    scheduler.recog = shop_frame("shop_ready_20261031_071521.jpg")
    scheduler._resume_failed_tasks()
    original_time = task.time
    scheduler.task = task
    scheduler._clue_flow_resume_time = MagicMock(
        return_value=clock.now() + timedelta(minutes=15)
    )
    run_shop = MagicMock(return_value=True)
    monkeypatch.setattr(CreditShop, "run", run_shop)

    scheduler.infra_main()

    run_shop.assert_called_once()
    assert task.time == original_time
    assert scheduler.tasks == []
    scheduler._clue_flow_resume_time.assert_not_called()


@pytest.mark.parametrize(
    "change",
    [
        "credit",
        "renewed",
        "same",
        "clock",
        "incomplete",
        "dismissed",
        "other_slot",
        "debit",
        "short",
        "unread",
        "sold_elsewhere",
        "previous_day",
        "unread_name",
        "recovered_name",
        "recovered_name_and_renewal",
    ],
)
def test_periodic_shop_rechecks_unconfirmed_purchase_against_current_stock(
    dispatch, monkeypatch, change
):
    scheduler, _, state, clock = dispatch
    at = clock.now()
    task = SchedulerTask(time=at, task_type=TaskTypes.CLUE)
    catalog = [{"name": "赤金", "price": 100, "discount": 50} for _ in range(10)]
    catalog[4] = {"name": "酮凝集", "price": 120, "discount": 50}
    if change in ("recovered_name", "recovered_name_and_renewal"):
        # 旧版本可能保留价格可读、商品名称缺失的货架。
        catalog[3]["name"] = None
    reward = {
        "kind": "purchase",
        "dismissed": change == "dismissed",
        "slot": 4,
        "before_balance": 254,
        "price": 120,
        "game_day": "2026-10-30",
        "catalog": catalog,
    }
    error = CreditShopIncomplete(
        "信用商店物资领取尚未确认完成", reward, {"scene": Scene.UNKNOWN}
    )
    error.continuation = {"stage": 2, "settlement_checked": True, "on_demand": True}
    scheduler._retain_credit_shop_failure(task, error)
    restored = pickle.loads(pickle.dumps(task))
    scheduler.tasks = [restored]
    run = MagicMock(return_value=True)
    monkeypatch.setattr(CreditShop, "run", run)
    monkeypatch.setattr(clue_credit, "CreditShop", CreditShop)
    scheduler._visit_clue_message_board = MagicMock()
    scheduler.scene = MagicMock(return_value=Scene.SHOP_CREDIT)
    observation = {
        "scene": Scene.SHOP_CREDIT,
        "game_day": "2026-10-30",
        "balance": 254,
        "products": [dict(product) for product in catalog],
        "collectable": False,
    }
    monkeypatch.setattr(CreditShop, "_shop_observation", lambda _: observation)

    for _ in range(2):
        assert scheduler._resume_queued_clue_shop()
        assert scheduler.tasks[0] is restored and restored.time == at
        assert restored.execution_failure
    run.assert_not_called()
    independent = SchedulerTask(time=clock.now(), task_type=TaskTypes.NOT_SPECIFIC)
    scheduler.tasks.append(independent)
    scheduler.task = independent
    scheduler.infra_main()
    assert scheduler.tasks == [restored]

    state.now += timedelta(hours=2)
    if change in ("clock", "renewed", "sold_elsewhere", "unread_name"):
        observation["game_day"] = "2026-10-31"
    if change in ("recovered_name", "recovered_name_and_renewal"):
        observation["game_day"] = "2026-10-31"
        observation["products"][3]["name"] = "赤金"
    if change in ("renewed", "recovered_name_and_renewal"):
        observation["products"][4]["name"] = "龙门币"
    elif change == "previous_day":
        observation["game_day"] = "2026-10-29"
        observation["products"][4]["name"] = "龙门币"
    elif change == "sold_elsewhere":
        observation["products"][3] = None
    elif change == "unread_name":
        observation["products"][3]["name"] = None
    elif change == "debit":
        observation["balance"] = 134
    elif change == "unread":
        observation["balance"] = None
    elif change in ("credit", "incomplete", "dismissed", "other_slot", "short"):
        observation["balance"] = 274
        if change == "incomplete":
            observation["products"] = None
        if change == "short":
            observation["products"].pop()
        if change == "other_slot":
            observation["products"][2]["name"] = "糖"

    # 普通派发检查不能代替下一次购物机会。
    scheduler._resume_failed_tasks()
    assert restored.execution_failure
    scheduler.task = SchedulerTask(time=clock.now(), task_type=TaskTypes.CLUE_PARTY)
    assert scheduler._resume_queued_clue_shop()
    assert restored.execution_failure
    run.assert_not_called()
    scheduler.task = None
    assert scheduler._resume_queued_clue_shop()
    if change in ("credit", "renewed", "recovered_name_and_renewal"):
        run.assert_called_once_with(on_demand=True)
        assert scheduler.tasks == []
        assert not scheduler._resume_queued_clue_shop()
    else:
        run.assert_not_called()
        assert scheduler.tasks[0] is restored
        assert restored.credit_shop_continuation["reward"] == reward
        assert restored.execution_failure
    assert restored.time == at
    scheduler._visit_clue_message_board.assert_not_called()


@pytest.mark.parametrize("readable", [True, False])
def test_hourly_shop_reselects_from_current_balance_and_policy(
    dispatch, monkeypatch, readable
):
    scheduler, shop, state, clock = dispatch
    scheduler.recog = shop_frame("shop_ready_20261031_071521.jpg")
    scheduler.scene = scheduler.recog.get_scene
    stock = CreditShop(scheduler.device, scheduler.recog)._shop_observation()
    assert stock["balance"] == 632
    state.products = stock["products"]
    sugar, rock = state.products[0], state.products[3]
    assert sugar["name"] == "糖" and rock["name"] == "固源岩"
    reward = {
        "kind": "purchase",
        "dismissed": False,
        "slot": 0,
        "before_balance": 612,
        "price": sugar["price"],
        "game_day": stock["game_day"],
        "catalog": CreditShop._catalog(state.products),
    }
    error = CreditShopIncomplete("购物结果未确认", reward, {"scene": Scene.UNKNOWN})
    error.continuation = {"stage": 2, "settlement_checked": True, "on_demand": True}
    at = clock.now() - timedelta(hours=2)
    task = SchedulerTask(time=at, task_type=TaskTypes.CLUE)
    scheduler._retain_credit_shop_failure(task, error)
    scheduler.tasks = [task]
    scheduler.enable_party = False
    scheduler.op_data = SimpleNamespace(run_order_rooms={})
    scheduler.todo_task = False
    scheduler.drone_room = scheduler.drone_time = None
    scheduler.reload_time = clock.now()
    scheduler.no_pending_task = MagicMock(return_value=True)
    config.conf.clue_credit_on_demand = True
    config.conf.credit_shop_by_value = True
    config.conf.maa_mall_buy = "固源岩"
    monkeypatch.setattr(
        "arknights_mower.solvers.shop.price_catalog",
        lambda: {"items": {"30022": {"value": 100}}},
    )
    shop.tap = MagicMock(wraps=shop.tap)
    shop.tap_element = MagicMock(wraps=shop.tap_element)
    shop.sleep = MagicMock(side_effect=AssertionError("不能再次等待旧交易"))
    if readable:
        state.daily = rock["price"]
    else:
        shop.credit_remain = lambda: None

    scheduler.infra_main()

    assert task.time == at and state.visits == []
    if readable:
        assert scheduler.tasks == []
        assert state.purchased == ["固源岩"] and state.balance == 0
        assert shop.tap.call_args_list == [
            call((1, 1), interval=0),
            call((960, 960)),
            call(rock["touch"]),
            call((960, 960)),
        ]
        shop.tap_element.assert_called_once_with("shop_cart", interval=0)
        assert shop.credit_deficit > 0
    else:
        shop.tap.assert_not_called()
        shop.tap_element.assert_not_called()
        assert scheduler.tasks == [task] and task.execution_failure
        assert task.credit_shop_pending["reward"] is None
        assert task.credit_shop_continuation == {
            "stage": 2,
            "settlement_checked": True,
            "on_demand": True,
            "reward": None,
        }


@pytest.mark.parametrize("kind", [TaskTypes.CREDIT_SHOP, TaskTypes.DAILY])
def test_manual_dispatch_does_not_consume_unfinished_shopping_step(
    dispatch, monkeypatch, kind
):
    scheduler, _, _, clock = dispatch
    task = SchedulerTask(time=clock.now() - timedelta(minutes=20), task_type=kind)
    task.manual_steps = [
        TaskTypes.CREDIT_SHOP.display_value,
        TaskTypes.MISSION.display_value,
    ]
    original_steps = list(task.manual_steps)
    original_time = task.time
    scheduler.task = task
    scheduler.tasks = [task]
    previous_check = scheduler.last_clue
    monkeypatch.setattr(CreditShop, "run", MagicMock(side_effect=incomplete()))

    scheduler.infra_main()

    assert scheduler.tasks == [task]
    assert task.time == original_time
    assert task.manual_steps == original_steps
    assert task.execution_failure["dependency"] is True
    assert task.credit_shop_continuation["on_demand"] is False
    assert not getattr(task, "clue_access_record_pending", False)
    assert scheduler.last_clue == previous_check
    assert not config.stop_mower.is_set()


def test_resumed_shop_board_failure_uses_access_record_dependency(dispatch):
    scheduler, _, _, clock = dispatch
    task = SchedulerTask(time=clock.now(), task_type=TaskTypes.CLUE)
    error = incomplete()
    error.continuation = {"on_demand": True, "stage": 1, "settlement_checked": True}
    scheduler._retain_credit_shop_failure(task, error)
    del task.execution_failure
    scheduler.task = task
    scheduler.tasks = [task]
    scheduler._run_clue_shop = MagicMock(return_value=False)
    scheduler._clue_access_record_visible = MagicMock(return_value=True)
    scheduler._clue_access_record_cleared = MagicMock(return_value=False)
    previous_check = scheduler.last_clue

    assert scheduler._run_clue_flow() is False

    assert task.clue_access_record_pending is True
    assert not hasattr(task, "credit_shop_pending")
    assert task.credit_shop_continuation["stage"] == 1
    assert task.execution_failure["snapshot"] == {"access_record_visible": True}
    scheduler._resume_failed_tasks()
    assert task.execution_failure

    scheduler._clue_access_record_cleared.return_value = True
    scheduler._resume_failed_tasks()
    assert not getattr(task, "execution_failure", None)
    assert not getattr(task, "clue_access_record_pending", False)
    assert task.credit_shop_continuation["stage"] == 1
    assert scheduler.last_clue == previous_check
