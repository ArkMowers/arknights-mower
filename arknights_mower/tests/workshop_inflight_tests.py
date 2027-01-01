"""Exercise the real crafting loop while HTTP configuration restores its recipes."""

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from arknights_mower.solvers.base_scheduler import (
    infra_dispatch,
    workshop_batch,
    workshop_execution,
)
from arknights_mower.solvers.cultivate_depot import cultivate
from arknights_mower.tests.workshop_automation_tests import manual_setting
from arknights_mower.tests.workshop_plan_fixtures import next_skill as next_skill
from arknights_mower.utils import config
from arknights_mower.utils import workshop_automation as auto
from arknights_mower.utils import workshop_config as state


@pytest.mark.parametrize("entry", ["workshop", "direct", "furniture-page"])
@pytest.mark.parametrize("cancel_at", [None, "inventory", "selection", "submit"])
@pytest.mark.parametrize("cancel_by", ["disable", "delete"])
def test_restore_during_real_crafting_never_submits_manual_recipe(
    next_skill, monkeypatch, cancel_at, cancel_by, entry
):
    import server
    from arknights_mower.solvers import base_schedule as base
    from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes

    manual = manual_setting()
    manual.operator = "赫拉格"
    config.conf.workshop_settings = [manual]
    auto.update_workshop_config()
    task = SchedulerTask(
        task_type=TaskTypes.WORKSHOP,
        meta_data="赫拉格",
    )
    if entry == "workshop":
        auto.stamp_workshop_task(task)
    solver = object.__new__(base.BaseSchedulerSolver)
    solver._plan_dorm_recovery = MagicMock(return_value=True)
    # 此套件隔离配置取消；卡片观测由加工心情测试覆盖。
    solver._workshop_card_moods_scanned_this_run = True
    solver.task = task
    solver.tasks = [task]
    solver._refresh_deferred_product_reservations = MagicMock()
    solver.recog = MagicMock(w=1920, h=1080)
    solver.op_data = SimpleNamespace(
        plan={},
        refresh_idle_dorm_search=MagicMock(),
        skip_idle_dorm_release=lambda name: False,
        operators={
            "赫拉格": SimpleNamespace(
                current_room="factory",
                current_index=0,
                mood=24,
                time_stamp=datetime.now(),
                current_mood=lambda now=None: 24,
                upper_limit=24,
                is_high=lambda: False,
            )
        },
    )
    for method in [
        "enter_room",
        "agent_arrange",
        "back",
        "back_to_infrastructure",
        "swipe_noinertia",
        "backup_plan_solver",
        "plan_metadata",
    ]:
        setattr(solver, method, MagicMock())
    solver.get_agent_from_room = MagicMock(return_value=[{"agent": "赫拉格"}])
    solver.factory_scene = MagicMock(
        side_effect=([base.Scene.FACTORY_FORMULA] if entry == "furniture-page" else [])
        + [
            base.Scene.FACTORY_DASHBOARD,
            base.Scene.FACTORY_DASHBOARD,
            base.Scene.FACTORY_FORMULA,
            base.Scene.FACTORY_DASHBOARD,
            base.Scene.FACTORY_PRODUCT_COLLECT,
            base.Scene.FACTORY_PRODUCT_COLLECT,
            base.Scene.FACTORY_DASHBOARD,
            base.Scene.FACTORY_FORMULA,
        ]
    )
    submitted = []
    selected = []
    produce_btn = (1920 * 0.88, 1080 * 0.88)
    solver.tap = MagicMock(side_effect=lambda pos, **kw: submitted.append(pos))
    solver.find = lambda name: name == "factory_warning" and produce_btn in submitted

    def cancel(stage):
        if stage != cancel_at:
            return
        if cancel_by == "disable":
            req = state.read_user_config()
            req["enable_crafting"] = False
            assert server.app.test_client().post("/conf", json=req).status_code == 200
        else:
            next_skill.plans.clear()
            auto.restore_if_no_plans()
        if entry == "workshop":
            assert not auto.workshop_task_current(task)
        assert config.conf.workshop_settings == [manual]

    def items():
        cancel("selection")
        selected.append(True)
        return [
            ("技巧概要·卷3", ((10, 10), (20, 20)), True),
            ("碳素组", ((30, 30), (40, 40)), True),
        ]

    def valid():
        cancel("submit")
        return produce_btn not in submitted

    solver.item_list = items
    solver.item_valid = valid
    monkeypatch.setattr(
        cultivate,
        "start",
        MagicMock(side_effect=AssertionError("Unexpected Skland refresh")),
    )
    stock = {"技巧概要·卷3": 0, "技巧概要·卷2": 100, "碳素组": 0, "碳": 100}

    def cached_inventory():
        cancel("inventory")
        return dict(stock)

    errors = MagicMock()
    for module in (workshop_batch, workshop_execution):
        monkeypatch.setattr(module, "get_inventory_counts", cached_inventory)
        monkeypatch.setattr(module, "save_exception", errors)
    monkeypatch.setattr(
        workshop_execution,
        "apply_workshop_inventory",
        lambda delta: stock.update(
            {name: stock.get(name, 0) + n for name, n in delta.items()}
        ),
    )
    if entry == "direct":
        solver.generate_product("赫拉格")
    else:
        monkeypatch.setattr(workshop_batch, "save_current_state", lambda: True)
        solver.craft_material()
    errors.assert_not_called()
    if entry == "furniture-page" and cancel_at is None:
        solver.back.assert_called()
        assert (1920 * 0.1, 1080 * 0.45) in submitted
    assert submitted.count(produce_btn) == (1 if cancel_at is None else 0)
    if cancel_at == "inventory":
        assert selected == []


def test_infra_main_dispatches_verified_release_task(monkeypatch):
    from arknights_mower.solvers import base_schedule as base
    from arknights_mower.utils.operators import Operator, Operators
    from arknights_mower.utils.plan import Plan, PlanConfig, Room
    from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes

    monkeypatch.setattr(config, "conf", config.Conf())
    room = "dormitory_1"
    data = Operators(
        {
            "default_plan": Plan(
                {
                    room: [
                        Room(name, "", [])
                        for name in ["杜林", "闪灵", "爱丽丝", "桃金娘", "Free"]
                    ]
                },
                PlanConfig("", "", "", free_room=True),
            ),
            "backup_plans": [],
        }
    )
    assert data.init_and_validate() is None
    data.add(Operator("赫拉格", ""))
    data.update_detail("赫拉格", 24, room, 4, True)
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.task = SchedulerTask(
        task_type=TaskTypes.RELEASE_DORM,
        meta_data="赫拉格",
        task_plan={room: ["Current"] * 4 + ["Free"]},
    )
    solver.tasks = [solver.task]
    solver._refresh_deferred_product_reservations = MagicMock()
    solver.op_data = data
    solver.agent_arrange = MagicMock(return_value=True)
    solver.craft_material = MagicMock()
    solver.backup_plan_solver = MagicMock(return_value=False)
    solver.plan_metadata = MagicMock()
    solver.planned = True
    solver.todo_task = True
    solver.refresh_connecting = False
    solver.skip = MagicMock()
    solver.recog = MagicMock()
    solver.scene = MagicMock(return_value=base.Scene.INFRA_MAIN)
    solver.find = MagicMock(return_value=True)
    solver.tap = MagicMock()
    solver.back = MagicMock()
    solver.transition = MagicMock()

    errors = MagicMock()
    monkeypatch.setattr(infra_dispatch, "save_exception", errors)
    solver.infra_main()

    errors.assert_not_called()
    solver.agent_arrange.assert_called_once_with(
        {room: ["Current"] * 4 + ["Free"]}, True
    )
    assert solver.task is None
    assert not solver.tasks
    solver.craft_material.assert_not_called()
    solver.backup_plan_solver.assert_called_once()


def test_running_task_uses_a_deep_snapshot(next_skill):
    from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes

    auto.update_workshop_config()
    task = SchedulerTask(task_type=TaskTypes.WORKSHOP, meta_data="赫拉格")
    auto.stamp_workshop_task(task)
    snapshot = auto.workshop_task_snapshot(task)
    original = snapshot.settings[0].items[0].item_names[:]
    config.conf.workshop_settings[0].items[0].item_names[:] = ["碳素组"]
    assert snapshot.settings[0].items[0].item_names == original
