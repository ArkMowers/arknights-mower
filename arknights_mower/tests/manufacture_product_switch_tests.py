import pickle
import sys
from datetime import datetime, timedelta
from itertools import cycle
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import cv2
import numpy as np
import pytest

sys.modules.setdefault("arknights_mower.utils.skland", MagicMock())

from arknights_mower.solvers import base_schedule as base  # noqa: E402
from arknights_mower.utils import config  # noqa: E402
from arknights_mower.utils.config.plan import PlanModel  # noqa: E402
from arknights_mower.utils.logic_expression import LogicExpression  # noqa: E402
from arknights_mower.utils.manufacture_product import (  # noqa: E402
    MANUFACTURE_PRODUCTS,
    drone_plan,
    parse_product_task_meta,
    product_task_meta,
)
from arknights_mower.utils.operators import (  # noqa: E402
    Operator,
    Operators,
    build_global_plan,
)
from arknights_mower.utils.plan import Plan, PlanConfig, Room  # noqa: E402
from arknights_mower.utils.resting_priority import RestingTier  # noqa: E402
from arknights_mower.utils.scheduler_task import (  # noqa: E402
    SchedulerTask,
    TaskTypes,
)


@pytest.fixture(autouse=True)
def enabled_product_switching(monkeypatch):
    monkeypatch.setattr(config, "conf", config.Conf(product_switching={"enable": True}))


def product_plan(default="gold", backup="exp3"):
    room = "room_1_2"
    conf = PlanConfig("", "", "")
    return room, {
        "default_plan": Plan(
            {room: [Room("Lancet-2", "", [], "制造站", default)]},
            conf,
            products={room: default},
        ),
        "backup_plans": [
            Plan(
                {room: [Room("Current", "", [], "制造站", backup)]},
                conf,
                products={room: backup},
            )
        ],
    }


def trade_plan(default="lmd"):
    room = "room_1_1"
    conf = PlanConfig("", "", "")
    return room, {
        "default_plan": Plan(
            {room: [Room("Lancet-2", "", [], "贸易站", default)]},
            conf,
            products={room: default},
        ),
        "backup_plans": [],
    }


@pytest.mark.parametrize("facility", ["manufacture", "trade"])
@pytest.mark.parametrize("grandet", [True, False])
def test_disabled_product_switching_skips_facility_reads(
    monkeypatch, facility, grandet
):
    monkeypatch.setattr(config, "conf", config.Conf(product_switching={"enable": True}))
    config.conf.product_switching.enable = False
    config.conf.product_switching.grandet_mode = grandet
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = SimpleNamespace()
    solver._wait_drone_interface = MagicMock()
    solver.detect_room_type = MagicMock()
    solver.scene_graph_navigation = MagicMock()
    solver.read_manufacture_product = MagicMock()
    solver._read_trade_product_card = MagicMock()
    solver._cache_facility_state = MagicMock()

    solver.refresh_facility_state("room_1_2")
    solver._cache_facility_state_from_current_page("room_1_2", facility)

    solver._wait_drone_interface.assert_not_called()
    solver.detect_room_type.assert_not_called()
    solver.scene_graph_navigation.assert_not_called()
    solver.read_manufacture_product.assert_not_called()
    solver._read_trade_product_card.assert_not_called()
    solver._cache_facility_state.assert_not_called()
    assert config.conf.run_order_grandet_mode.enable is True


@pytest.mark.parametrize("facility", ["manufacture", "trade", "power", "factory"])
def test_facility_state_refresh_uses_title_over_conflicting_icon(facility):
    titles = Path(__file__).parent / "fixtures/room_titles"
    filename = (
        "factory_entry_20261013.png"
        if facility == "factory"
        else f"{facility}_20261013.png"
    )
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    frame[18:95, 568:957] = cv2.cvtColor(
        cv2.imread(str(titles / filename)), cv2.COLOR_BGR2RGB
    )
    frame[20:92, 570:642] = cv2.cvtColor(
        np.full((72, 72, 3), (25, 230, 220), dtype=np.uint8), cv2.COLOR_HSV2RGB
    )
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.recog = SimpleNamespace(
        img=frame, gray=cv2.cvtColor(frame, cv2.COLOR_RGB2GRAY)
    )
    solver.op_data = MagicMock()
    solver._wait_drone_interface = MagicMock()
    solver._cache_facility_state_from_current_page = MagicMock()
    solver.scene_graph_navigation = MagicMock()
    solver.back = MagicMock()
    solver.find = MagicMock(side_effect=lambda name: name == "arrange_check_in")
    solver.detect_room = MagicMock(return_value="room_1_3")
    solver.refresh_facility_state("room_1_3")
    if facility == "factory":
        solver.op_data.update_facility_state.assert_not_called()
        solver._wait_drone_interface.assert_not_called()
    else:
        solver.op_data.update_facility_state.assert_called_once_with(
            "room_1_3", facility
        )
        if facility == "power":
            solver._wait_drone_interface.assert_not_called()
        elif facility == "trade":
            solver._wait_drone_interface.assert_not_called()
            solver._cache_facility_state_from_current_page.assert_called_once_with(
                "room_1_3", facility, defer_log=True, room_product="lmd"
            )
        else:
            solver._cache_facility_state_from_current_page.assert_called_once_with(
                "room_1_3", facility, defer_log=True
            )


def test_product_switching_defaults_off_and_preserves_explicit_configuration():
    legacy = config.Conf(product_switching={"grandet_mode": False})
    assert config.Conf().product_switching.enable is False
    assert legacy.product_switching.enable is False
    enabled = config.Conf(product_switching={"enable": True})
    assert (
        config.Conf.model_validate_json(
            enabled.model_dump_json()
        ).product_switching.enable
        is True
    )
    assert legacy.product_switching.grandet_mode is False
    disabled = config.Conf(
        product_switching={"enable": False, "grandet_mode": True},
        run_order_grandet_mode={"enable": True},
    )
    restored = config.Conf.model_validate(disabled.model_dump())
    assert restored.product_switching.enable is False
    assert restored.product_switching.grandet_mode is True
    assert restored.run_order_grandet_mode.enable is True


@pytest.mark.parametrize("setting", [None, SimpleNamespace()])
def test_missing_product_switching_setting_defaults_off(monkeypatch, setting):
    monkeypatch.setattr(config, "conf", SimpleNamespace(product_switching=setting))
    assert base.BaseSchedulerSolver._product_switching_enabled() is False


@pytest.mark.parametrize("entry", ["queue", "backup", "arrangement", "batch"])
def test_disabled_product_switching_removes_pending_tasks_and_locks(monkeypatch, entry):
    monkeypatch.setattr(config, "conf", config.Conf(product_switching={"enable": True}))
    config.conf.product_switching.enable = False
    solver = object.__new__(base.BaseSchedulerSolver)
    product_task = SchedulerTask(
        task_type=TaskTypes.SWITCH_PRODUCT,
        meta_data="room_1_2,exp3",
    )
    shift = SchedulerTask(
        time=datetime.now() + timedelta(hours=1),
        task_type=TaskTypes.SHIFT_OFF,
        task_plan={"room_1_2": ["Free"], "dormitory_1": ["Lancet-2"]},
    )
    shift.product_shift_locked = True
    shift.product_lock_names = {"Lancet-2"}
    shift.product_lock_slots = {("room_1_2", 0), ("dormitory_1", 0)}
    shift.pending_product_targets = {"room_1_2": "exp3"}
    shift.product_switched_before_arrangement = True
    order = SchedulerTask(task_type=TaskTypes.RUN_ORDER, meta_data="room_1_1")
    solver.tasks = [product_task, shift, order]
    solver.task = product_task if entry in ("queue", "batch") else shift
    solver.op_data = SimpleNamespace(
        reserved_product_beds={("dormitory_1", 0): "Lancet-2"},
        reserved_product_replacements={"Lancet-2"},
    )
    solver._products_after_arrangement = MagicMock()
    solver._survey_manufacture_switch = MagicMock()
    solver._survey_trade_switch = MagicMock()
    original_plan = dict(shift.plan)
    due = shift.time
    order_due = order.time

    if entry == "queue":
        solver.queue_product_switches()
    elif entry == "backup":
        assert solver._switch_products_before_backup_plan() is True
    elif entry == "arrangement":
        solver._switch_products_before_arrangement(shift)
    else:
        solver.switch_base_products([product_task])

    assert len(solver.tasks) == 2
    assert shift in solver.tasks
    assert order in solver.tasks
    assert solver.tasks == sorted(solver.tasks, key=lambda task: task.time)
    assert shift.plan == original_plan
    assert shift.time < due
    assert order.time == order_due
    assert not hasattr(shift, "product_shift_locked")
    assert not hasattr(shift, "pending_product_targets")
    assert not hasattr(shift, "product_switched_before_arrangement")
    assert solver.op_data.reserved_product_beds == {}
    assert solver.op_data.reserved_product_replacements == set()
    solver._products_after_arrangement.assert_not_called()
    solver._survey_manufacture_switch.assert_not_called()
    solver._survey_trade_switch.assert_not_called()
    assert solver.task is (None if entry in ("queue", "batch") else shift)
    assert config.conf.run_order_grandet_mode.enable is True


def test_build_global_plan_keeps_products_separate_from_operator_slots(monkeypatch):
    configured = PlanModel(
        plan1={
            "room_1_2": {
                "name": "制造站",
                "product": "gold",
                "plans": [{"agent": "Lancet-2"}],
            }
        },
        backup_plans=[
            {
                "conf": {
                    "rest_in_full": "",
                    "exhaust_require": "",
                    "resting_priority": "",
                    "resting_standby": "",
                    "ling_xi": 1,
                    "workaholic": "",
                    "free_blacklist": "",
                    "ope_resting_priority": "",
                    "refresh_trading": "",
                    "refresh_drained": "",
                },
                "plan": {
                    "room_1_2": {
                        "name": "制造站",
                        "product": "orirock",
                        "plans": [{"agent": "Current"}],
                    }
                },
                "task": {},
                "trigger": {"left": "", "operator": "", "right": ""},
            }
        ],
    )
    monkeypatch.setattr(config, "plan", configured)
    monkeypatch.setattr(config, "conf", config.Conf(product_switching={"enable": True}))
    monkeypatch.setattr(
        "arknights_mower.utils.logic_expression.get_logic_exp", lambda _: None
    )

    global_plan = build_global_plan()

    assert global_plan["default_plan"].products == {"room_1_2": "gold"}
    assert global_plan["backup_plans"][0].products == {"room_1_2": "orirock"}


def test_legacy_orirock_means_rock_recipe_and_device_is_separate():
    assert MANUFACTURE_PRODUCTS["orirock"].name == "源石碎片（固源岩）"
    assert MANUFACTURE_PRODUCTS["orirock"].recipe == (500, 250)
    assert MANUFACTURE_PRODUCTS["orirock_device"].name == "源石碎片（装置）"
    assert MANUFACTURE_PRODUCTS["orirock_device"].recipe == (1240, 250)
    assert parse_product_task_meta("room_1_2,orirock_device") == (
        "room_1_2",
        "orirock_device",
    )


def test_device_recipe_is_kept_in_backup_plan(monkeypatch):
    configured = PlanModel(
        plan1={
            "room_1_2": {
                "name": "制造站",
                "product": "orirock",
                "plans": [{"agent": "Lancet-2"}],
            }
        },
        backup_plans=[
            {
                "conf": {
                    "rest_in_full": "",
                    "exhaust_require": "",
                    "resting_priority": "",
                    "resting_standby": "",
                    "ling_xi": 1,
                    "workaholic": "",
                    "free_blacklist": "",
                    "ope_resting_priority": "",
                    "refresh_trading": "",
                    "refresh_drained": "",
                },
                "plan": {
                    "room_1_2": {
                        "name": "制造站",
                        "product": "orirock_device",
                        "plans": [{"agent": "Current"}],
                    }
                },
                "task": {},
                "trigger": {"left": "True", "operator": "==", "right": "True"},
            }
        ],
    )
    monkeypatch.setattr(config, "plan", configured)
    monkeypatch.setattr(config, "conf", config.Conf(product_switching={"enable": True}))

    global_plan = build_global_plan()

    assert global_plan["default_plan"].products == {"room_1_2": "orirock"}
    assert global_plan["backup_plans"][0].products == {"room_1_2": "orirock_device"}


def test_product_mapping_overrides_current_slots_and_restores_default():
    room, plan = product_plan()
    operators = Operators(plan)
    assert operators.products == {room: "gold"}

    operators.swap_plan([True])
    assert operators.products == {room: "exp3"}
    assert operators.plan[room][0].agent == "Lancet-2"

    operators.swap_plan([False])
    assert operators.products == {room: "gold"}


def test_shift_projection_sees_hongxue_leaving_before_changing_real_staff(monkeypatch):
    monkeypatch.setattr(
        "arknights_mower.utils.mastery_db.get_active_plan", lambda: None
    )
    conf = PlanConfig("", "", "")
    plan = {
        "default_plan": Plan(
            {
                "room_1_1": [Room("鸿雪", "", [], "贸易站", "lmd")],
                "room_3_1": [Room("Lancet-2", "", [], "制造站", "gold")],
            },
            conf,
            products={"room_3_1": "gold"},
        ),
        "backup_plans": [
            Plan(
                {"room_3_1": [Room("Current", "", [], "制造站", "exp3")]},
                conf,
                trigger=LogicExpression(
                    "op_data.operators['鸿雪'].is_working()", "==", "False"
                ),
                products={"room_3_1": "exp3"},
            )
        ],
    }
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = Operators(plan)
    solver.tasks = []
    solver.op_data.init_and_validate()
    hongxue = solver.op_data.operators["鸿雪"]
    hongxue._current_room = "room_1_1"
    hongxue.current_index = 0

    products, _ = solver._products_after_arrangement(
        {"room_1_1": ["Free"], "dormitory_1": ["鸿雪"]}
    )

    assert products["room_3_1"] == "exp3"
    assert hongxue.is_working()
    assert solver.op_data.products["room_3_1"] == "gold"


def test_adjusted_manufacture_timer_reads_real_screenshot():
    fixture = Path(__file__).parent / "fixtures/manufacture/adjusted_total.jpg"
    screenshot = cv2.cvtColor(cv2.imread(str(fixture)), cv2.COLOR_BGR2RGB)
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.recog = SimpleNamespace(img=screenshot, h=1080, w=1920)

    assert solver._read_manufacture_adjusted_total_seconds() == 72 * 3600 + 46 * 60 + 52
    assert solver._read_manufacture_speed() == pytest.approx(1.63)


@pytest.mark.parametrize(
    "name, expected",
    [
        ("adjusted_total.jpg", 72 * 3600 + 46 * 60 + 52),
        ("b303_product_settled_20261123.jpg", 118 * 3600 + 21 * 60 + 30),
    ],
)
def test_adjusted_manufacture_timer_matches_without_ocr(name, expected):
    screenshot = cv2.imread(str(Path(__file__).parent / "fixtures/manufacture" / name))
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.recog = SimpleNamespace(
        img=cv2.cvtColor(screenshot, cv2.COLOR_BGR2RGB), h=1080, w=1920
    )
    solver._product_ocr_text = MagicMock(side_effect=AssertionError("unexpected OCR"))

    assert solver._read_manufacture_adjusted_total_seconds() == expected


@pytest.mark.parametrize("case", ["paused", "zero", "clipped_hours"])
def test_adjusted_manufacture_timer_preserves_zero_and_validates_hours(case):
    fixtures = Path(__file__).parent / "fixtures/manufacture"
    paused = cv2.imread(str(fixtures / "adjusted_time_paused.png"))
    if case == "zero":
        # 两位小时的布局来自正常截图，数字 0 来自暂停时的计时器。
        normal = cv2.imread(str(fixtures / "adjusted_total.jpg"))[615:680, 1580:1790]
        crop = np.zeros_like(paused)
        for start in (27, 51, 83, 107, 139, 163):
            crop[22:55, start : start + 22] = paused[22:55, 164:186]
        crop[:, 73:81] = normal[:, 73:81]
        crop[:, 130:137] = normal[:, 130:137]
    else:
        crop = paused.copy()
        if case == "clipped_hours":
            crop[:, :50] = 0
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    frame[615:680, 1580:1790] = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.recog = SimpleNamespace(img=frame, h=1080, w=1920)
    solver._product_ocr_text = MagicMock(return_value="94:47:07")

    if case == "clipped_hours":
        with pytest.raises(base.RecognizeError, match="制造站实际剩余时间"):
            solver._read_manufacture_adjusted_total_seconds()
        solver._product_ocr_text.assert_not_called()
    else:
        expected = 0 if case == "zero" else 294 * 3600 + 47 * 60 + 7
        assert solver._read_manufacture_adjusted_total_seconds() == expected
        solver._product_ocr_text.assert_not_called()


@pytest.mark.parametrize(
    "text, expected",
    [
        ("时间118：21：30", 118 * 3600 + 21 * 60 + 30),
        ("18:21:30", None),
        ("1118:21:30", None),
        ("118:60:01", None),
        ("", None),
    ],
)
def test_adjusted_manufacture_timer_falls_back_on_opening_frame(text, expected):
    fixture = (
        Path(__file__).parent / "fixtures/manufacture/b303_product_opening_20261123.jpg"
    )
    screenshot = cv2.cvtColor(cv2.imread(str(fixture)), cv2.COLOR_BGR2RGB)
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.recog = SimpleNamespace(img=screenshot, h=1080, w=1920)
    solver._product_ocr_text = MagicMock(return_value=text)

    if expected is None:
        with pytest.raises(base.RecognizeError, match="制造站实际剩余时间"):
            solver._read_manufacture_adjusted_total_seconds()
    else:
        assert solver._read_manufacture_adjusted_total_seconds() == expected
    solver._product_ocr_text.assert_called_once_with(((1580, 615), (1790, 680)))


def test_manufacture_survey_uses_operator_speed_with_base_countdown():
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = SimpleNamespace()
    solver._open_manufacture_product_detail = MagicMock()
    solver.read_manufacture_product = MagicMock(return_value="gold")
    solver._cache_facility_state = MagicMock()
    solver._manufacture_is_idle = MagicMock(return_value=False)
    solver._read_manufacture_speed = MagicMock(return_value=1.63)
    solver._read_manufacture_total_seconds = MagicMock(return_value=36 * 60)
    solver._tap_drone_accelerate = MagicMock()
    solver._tap_product_point = MagicMock()
    solver.digit_reader = SimpleNamespace(get_drone=MagicMock(return_value=3))
    solver.recog = SimpleNamespace(gray=None, h=1080, w=1920)

    observation = solver._survey_manufacture_switch("room_1_2", "exp3")

    assert observation["current_remaining"] == 36 * 60
    assert observation["production_rate"] == pytest.approx(1.63)
    assert observation["drone_count"] == 12


def test_manufacture_survey_does_not_treat_fallback_speed_as_timing_evidence():
    solver = acceleration_solver(available_drones=1, current_total=600)
    solver._cache_facility_state = MagicMock()
    solver._read_manufacture_speed = MagicMock(
        side_effect=base.RecognizeError("生产力不明")
    )
    solver._read_manufacture_adjusted_total_seconds = MagicMock(
        side_effect=base.RecognizeError("倒计时不明")
    )

    observation = solver._survey_manufacture_switch("room_1_2", "exp3")

    assert observation["production_rate_observed"] is False
    assert solver._estimate_product_switch_ready_at([observation], 1) is None


@pytest.mark.parametrize("source", ["orirock", "orirock_device"])
def test_grandet_can_wait_for_orirock_without_using_drones(monkeypatch, source):
    monkeypatch.setattr(config, "conf", config.Conf(product_switching={"enable": True}))
    config.conf.product_switching.use_drones_when_leaving_orirock = False
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = SimpleNamespace()
    solver._open_manufacture_product_detail = MagicMock()
    solver.read_manufacture_product = MagicMock(return_value=source)
    solver._cache_facility_state = MagicMock()
    solver._manufacture_is_idle = MagicMock(return_value=False)
    solver._read_manufacture_speed = MagicMock(return_value=1.5)
    solver._read_manufacture_total_seconds = MagicMock(return_value=30 * 60)
    solver._tap_drone_accelerate = MagicMock()
    solver._tap_product_point = MagicMock()
    solver.digit_reader = SimpleNamespace(get_drone=MagicMock(return_value=100))
    solver.recog = SimpleNamespace(gray=None, h=1080, w=1920)

    observation = solver._survey_manufacture_switch("room_1_2", "gold")

    assert observation["natural_only"] is True
    assert observation["drone_count"] == 0
    assert observation["current_remaining"] == 30 * 60


def test_orirock_no_drone_option_does_not_apply_when_grandet_disabled(monkeypatch):
    monkeypatch.setattr(config, "conf", config.Conf(product_switching={"enable": True}))
    config.conf.product_switching.grandet_mode = False
    config.conf.product_switching.use_drones_when_leaving_orirock = False
    solver = object.__new__(base.BaseSchedulerSolver)
    solver._open_manufacture_product_detail = MagicMock()
    solver.read_manufacture_product = MagicMock(return_value="orirock")
    solver._cache_facility_state = MagicMock()
    solver._manufacture_is_idle = MagicMock(return_value=False)
    solver._read_manufacture_speed = MagicMock(return_value=1.5)
    solver._read_manufacture_total_seconds = MagicMock(return_value=30 * 60)
    solver._tap_drone_accelerate = MagicMock()
    solver._tap_product_point = MagicMock()
    solver.digit_reader = SimpleNamespace(get_drone=MagicMock(return_value=100))
    solver.recog = SimpleNamespace(gray=None, h=1080, w=1920)

    observation = solver._survey_manufacture_switch("room_1_2", "gold")

    assert observation["natural_only"] is False
    assert observation["drone_count"] == 10


def test_shift_product_switch_invalidates_old_order_estimate():
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = SimpleNamespace(run_order_rooms={"room_2_2": {}})
    old_order = SchedulerTask(task_type=TaskTypes.RUN_ORDER, meta_data="room_2_2")
    solver.tasks = [old_order]

    solver._refresh_orders_after_product_switch()

    assert len(solver.tasks) == 1
    assert solver.tasks[0].type == TaskTypes.REFRESH_TIME
    assert solver.tasks[0].meta_data == "room_2_2"


def test_infra_main_switches_before_shift_off_arrangement():
    solver = object.__new__(base.BaseSchedulerSolver)
    task = SchedulerTask(
        time=datetime.now() - timedelta(seconds=1),
        task_plan={"room_1_1": ["Free"]},
        task_type=TaskTypes.SHIFT_OFF,
    )
    solver.task = task
    solver.tasks = [task]
    solver.op_data = SimpleNamespace(run_order_rooms={}, operators={})
    solver._prepare_group_shift = MagicMock()
    solver._complete_group_shift = MagicMock(return_value=True)
    solver.find = MagicMock(return_value=(1, 1))
    solver.refresh_connecting = False
    solver._prepare_shift_cycle = MagicMock()
    solver._switch_products_before_arrangement = MagicMock()
    solver.agent_arrange = MagicMock(return_value=True)
    solver.backup_plan_solver = MagicMock(return_value=False)
    solver.plan_metadata = MagicMock()
    sequence = MagicMock()
    sequence.attach_mock(solver._prepare_group_shift, "group")
    sequence.attach_mock(solver._complete_group_shift, "confirm")
    sequence.attach_mock(solver._prepare_shift_cycle, "prepare")
    sequence.attach_mock(solver._switch_products_before_arrangement, "switch")
    sequence.attach_mock(solver.agent_arrange, "arrange")

    with patch.object(base, "protect_priority_tasks"):
        solver.infra_main()

    assert [call[0] for call in sequence.mock_calls] == (
        ["group", "prepare", "switch", "group", "arrange", "confirm"]
    )


def test_infra_main_keeps_shift_off_pending_when_product_switch_waits():
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = SimpleNamespace(operators={})
    solver._prepare_group_shift = MagicMock()
    solver._complete_group_shift = MagicMock(return_value=True)
    task = SchedulerTask(
        time=datetime.now() - timedelta(seconds=1),
        task_plan={"room_1_1": ["Free"]},
        task_type=TaskTypes.SHIFT_OFF,
    )
    solver.task = task
    solver.tasks = [task]
    solver.find = MagicMock(return_value=(1, 1))
    solver.refresh_connecting = False
    solver._prepare_shift_cycle = MagicMock()
    solver._switch_products_before_arrangement = MagicMock(
        side_effect=base.ProductSwitchDeferred(
            "无人机不足", ready_at=datetime.now() + timedelta(minutes=7)
        )
    )
    solver.agent_arrange = MagicMock()
    solver.skip = MagicMock()

    with patch.object(base, "protect_priority_tasks"):
        solver.infra_main()

    assert task in solver.tasks
    assert task.time >= datetime.now() + timedelta(minutes=6)
    solver.agent_arrange.assert_not_called()


def test_product_task_deduplicates_by_room_and_keeps_latest(monkeypatch):
    room, plan = product_plan()
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = Operators(plan)
    solver.op_data.update_facility_state(room, "manufacture", "gold")
    solver.op_data.swap_plan([True])
    solver.tasks = [
        SchedulerTask(
            task_type=TaskTypes.SWITCH_PRODUCT,
            meta_data=product_task_meta(room, "gold"),
        )
    ]
    monkeypatch.setattr(config, "conf", config.Conf(product_switching={"enable": True}))

    solver.queue_product_switches()

    tasks = [task for task in solver.tasks if task.type == TaskTypes.SWITCH_PRODUCT]
    assert len(tasks) == 1
    assert tasks[0].meta_data == product_task_meta(room, "exp3")


def test_deferred_shift_does_not_queue_switch_back_to_old_product():
    room, plan = product_plan(default="gold", backup="exp3")
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = Operators(plan)
    solver.op_data.update_facility_state(room, "manufacture", "exp3")
    shift = SchedulerTask(
        time=datetime.now() + timedelta(hours=1),
        task_type=TaskTypes.SHIFT_OFF,
        task_plan={"dormitory_1": ["Lancet-2"]},
    )
    shift.pending_product_targets = {room: "exp3"}
    stale = SchedulerTask(
        task_type=TaskTypes.SWITCH_PRODUCT,
        meta_data=product_task_meta(room, "gold"),
    )
    solver.tasks = [stale, shift]

    solver.queue_product_switches()

    assert solver.tasks == [shift]


def test_trade_product_also_generates_a_switch_task(monkeypatch):
    room = "room_1_1"
    conf = PlanConfig("", "", "")
    plan = {
        "default_plan": Plan(
            {room: [Room("但书", "", [], "贸易站", "lmd")]},
            conf,
            products={room: "lmd"},
        ),
        "backup_plans": [],
    }
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = Operators(plan)
    solver.op_data.update_facility_state(room, "trade", "orundum")
    solver.tasks = []
    monkeypatch.setattr(config, "conf", config.Conf(product_switching={"enable": True}))

    solver.queue_product_switches()

    assert solver.tasks[0].meta_data == product_task_meta(room, "lmd")


def test_product_task_is_not_generated_before_facility_state_is_read():
    room, plan = product_plan()
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = Operators(plan)
    stale_task = SchedulerTask(
        task_type=TaskTypes.SWITCH_PRODUCT,
        meta_data=product_task_meta(room, "exp3"),
    )
    unrelated_task = SchedulerTask(task_type=TaskTypes.NOT_SPECIFIC)
    solver.tasks = [stale_task, unrelated_task]
    solver.task = stale_task

    solver.queue_product_switches()

    assert solver.tasks == [unrelated_task]
    assert solver.task is None


def test_matching_facility_state_removes_stale_product_task():
    room, plan = product_plan()
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = Operators(plan)
    solver.op_data.update_facility_state(room, "manufacture", "gold")
    stale_task = SchedulerTask(
        task_type=TaskTypes.SWITCH_PRODUCT,
        meta_data=product_task_meta(room, "exp3"),
    )
    unrelated_task = SchedulerTask(task_type=TaskTypes.NOT_SPECIFIC)
    solver.tasks = [stale_task, unrelated_task]

    solver.queue_product_switches()

    assert solver.tasks == [unrelated_task]


@pytest.mark.parametrize(
    ("total_seconds", "unit_seconds", "expected"),
    [
        (72 * 60, 72 * 60, (24, 0)),
        (72 * 60 + 100, 72 * 60, (0, 100)),
        (180 * 60 + 149, 180 * 60, (0, 149)),
        (180 * 60 + 150, 180 * 60, (1, 0)),
        (180 * 60 + 179, 180 * 60, (1, 0)),
        (180 * 60 + 181, 180 * 60, (1, 1)),
        (0, 72 * 60, (0, 0)),
    ],
)
def test_drone_plan_boundaries(total_seconds, unit_seconds, expected):
    assert drone_plan(total_seconds, unit_seconds) == expected


def test_drone_plan_respects_configured_loss_tolerance():
    total_seconds = 180 * 60 + 179
    assert drone_plan(total_seconds, 180 * 60, max_loss_seconds=0) == (0, 179)
    assert drone_plan(total_seconds, 180 * 60, max_loss_seconds=1) == (1, 0)


def acceleration_solver(*, available_drones, current_total):
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.recog = SimpleNamespace(gray=MagicMock(), h=1080, w=1920)
    solver.digit_reader = MagicMock()
    solver.digit_reader.get_drone.return_value = available_drones
    solver._open_manufacture_product_detail = MagicMock()
    solver.read_manufacture_product = MagicMock(return_value="gold")
    solver._manufacture_is_idle = MagicMock(return_value=False)
    solver._tap_drone_accelerate = MagicMock()
    solver._read_manufacture_total_seconds = MagicMock(return_value=current_total)
    solver._confirm_drone_count = MagicMock()
    solver._tap_product_point = MagicMock()
    solver.translate_room = MagicMock(return_value="制造站")
    return solver


def test_manufacture_execution_rechecks_progress_before_spending_drones():
    solver = acceleration_solver(available_drones=10, current_total=4640)
    observation = {
        "room": "room_1_2",
        "target_product": "exp3",
        "current_product": "gold",
        "total_seconds": 5000,
        "current_remaining": 1000,
        "drone_count": 5,
    }

    with pytest.raises(base.ProductSwitchDeferred) as deferred:
        solver._execute_manufacture_acceleration(observation)

    assert deferred.value.ready_at is None
    solver._confirm_drone_count.assert_not_called()


def test_manufacture_execution_below_loss_threshold_uses_no_drone():
    solver = acceleration_solver(available_drones=10, current_total=4149)
    observation = {
        "room": "room_1_2",
        "target_product": "exp3",
        "current_product": "gold",
        "total_seconds": 5000,
        "current_remaining": 1000,
        "drone_count": 0,
    }

    with pytest.raises(base.ProductSwitchDeferred) as deferred:
        solver._execute_manufacture_acceleration(observation)

    assert deferred.value.ready_at is None
    solver._confirm_drone_count.assert_not_called()
    solver._tap_product_point.assert_called_once_with((480, 864))


def test_execution_recheck_accelerates_before_yielding_natural_remainder():
    solver = acceleration_solver(available_drones=10, current_total=4640)
    observation = {
        "room": "room_1_2",
        "target_product": "exp3",
        "current_product": "gold",
        "total_seconds": 5000,
        "current_remaining": 1000,
        "drone_count": 5,
        "production_rate": 2.0,
        "production_rate_observed": True,
    }

    remaining = solver._execute_manufacture_acceleration(observation)

    assert remaining == 100
    assert observation["remaining_after_acceleration"] == 100
    solver._confirm_drone_count.assert_called_once_with(3)
    solver._tap_product_point.assert_not_called()


def test_manufacture_execution_at_loss_threshold_uses_one_drone():
    solver = acceleration_solver(available_drones=10, current_total=4150)
    observation = {
        "room": "room_1_2",
        "target_product": "exp3",
        "current_product": "gold",
        "total_seconds": 5000,
        "current_remaining": 1000,
        "drone_count": 1,
    }

    wait_seconds = solver._execute_manufacture_acceleration(observation)

    solver._confirm_drone_count.assert_called_once_with(1)
    assert wait_seconds == 0


@pytest.mark.parametrize("timing_observed", [False, True])
def test_acceleration_rechecks_shortage_before_deferring(timing_observed):
    solver = acceleration_solver(available_drones=1, current_total=4500)
    observation = {
        "room": "room_1_2",
        "target_product": "exp3",
        "current_product": "gold",
        "total_seconds": 5000,
        "current_remaining": 1000,
        "drone_count": 5,
        "production_rate": 1.0,
        "production_rate_observed": timing_observed,
    }

    with pytest.raises(base.ProductSwitchDeferred) as deferred:
        solver._execute_manufacture_acceleration(observation)

    expected = (
        observation["observed_at"] + timedelta(seconds=171) if timing_observed else None
    )
    assert deferred.value.ready_at == expected
    assert deferred.value.rooms == ("room_1_2",)
    assert observation["available_drones"] == 1
    assert observation["current_remaining"] == 500
    solver._confirm_drone_count.assert_not_called()
    solver._tap_product_point.assert_called_once_with((480, 864))


def test_idle_manufacture_execution_skips_drone_panel():
    solver = acceleration_solver(available_drones=10, current_total=5000)
    solver._manufacture_is_idle.return_value = True
    observation = {
        "room": "room_1_2",
        "target_product": "exp3",
        "current_product": "gold",
        "total_seconds": 0,
        "current_remaining": 0,
        "drone_count": 0,
    }

    wait_seconds = solver._execute_manufacture_acceleration(observation)

    assert wait_seconds == 0
    solver._tap_drone_accelerate.assert_not_called()
    solver._read_manufacture_total_seconds.assert_not_called()


def test_manufacture_execution_without_grandet_mode_finishes_immediately(monkeypatch):
    monkeypatch.setattr(config, "conf", config.Conf(product_switching={"enable": True}))
    config.conf.product_switching.grandet_mode = False
    solver = acceleration_solver(available_drones=10, current_total=4149)
    observation = {
        "room": "room_1_2",
        "target_product": "exp3",
        "current_product": "gold",
        "total_seconds": 5000,
        "current_remaining": 1000,
        "drone_count": 1,
    }

    wait_seconds = solver._execute_manufacture_acceleration(observation)

    solver._confirm_drone_count.assert_called_once_with(1)
    assert wait_seconds == 0


def test_manufacture_product_change_handles_both_confirms_and_fills_queue():
    solver = object.__new__(base.BaseSchedulerSolver)
    solver._tap_product_point = MagicMock()
    solver._wait_product_resource = MagicMock()
    solver.find = MagicMock(
        side_effect=lambda resource: resource == "manufacture_product_change_confirm"
    )

    solver._read_manufacture_queue_count = MagicMock(return_value=99)
    solver.recog = SimpleNamespace(update=MagicMock())
    solver._select_manufacture_product("exp3")

    assert [item.args for item in solver._tap_product_point.call_args_list] == [
        ((1680, 500),),
        ((180, 195),),
        ((500, 525),),
        ((1425, 895),),
        ((1440, 742),),
        ((1450, 305),),
        ((1425, 895),),
    ]
    solver._wait_product_resource.assert_any_call("manufacture_product_cancel_confirm")
    solver._wait_product_resource.assert_any_call(
        "manufacture_product_cancel_confirm", present=False
    )


def test_unified_product_change_waits_on_second_confirmation():
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.find = MagicMock(return_value=(1, 1))
    solver._tap_product_point = MagicMock()
    solver._wait_product_resource = MagicMock()
    solver.sleep = MagicMock()
    solver.recog = SimpleNamespace(update=MagicMock())
    sequence = MagicMock()
    sequence.attach_mock(solver._wait_product_resource, "wait")
    sequence.attach_mock(solver.sleep, "sleep")
    sequence.attach_mock(solver._tap_product_point, "tap")

    solver._read_manufacture_queue_count = MagicMock(return_value=99)
    solver.recog = SimpleNamespace(update=MagicMock())
    solver._select_manufacture_product("exp3", datetime.now() + timedelta(seconds=3))

    names = [call[0] for call in sequence.mock_calls]
    cancel_wait = next(
        i
        for i, call in enumerate(sequence.mock_calls)
        if call[0] == "wait" and call.args == ("manufacture_product_cancel_confirm",)
    )
    sleep_index = names.index("sleep")
    red_confirm = next(
        i
        for i, call in enumerate(sequence.mock_calls)
        if call[0] == "tap" and call.args == ((1440, 742),)
    )
    assert cancel_wait < sleep_index < red_confirm
    assert 0 < solver.sleep.call_args.args[0] <= 3
    solver._wait_product_resource.assert_any_call(
        "manufacture_product_cancel_confirm", present=False
    )


def test_unified_product_change_uses_speed_and_configured_buffer(monkeypatch):
    monkeypatch.setattr(config, "conf", config.Conf(product_switching={"enable": True}))
    config.conf.product_switching.waiting_seconds = 4
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = SimpleNamespace()
    solver._open_manufacture_product_detail = MagicMock()
    solver.read_manufacture_product = MagicMock(side_effect=["gold", "exp3"])
    solver._cache_facility_state = MagicMock()
    solver._manufacture_is_idle = MagicMock(return_value=False)
    solver._read_manufacture_speed = MagicMock(return_value=2.0)
    solver._tap_drone_accelerate = MagicMock()
    solver._read_manufacture_total_seconds = MagicMock(return_value=4180)
    solver._tap_product_point = MagicMock()
    solver._select_manufacture_product = MagicMock()
    solver.recog = SimpleNamespace(update=MagicMock())
    observation = {
        "room": "room_1_2",
        "current_product": "gold",
        "target_product": "exp3",
        "total_seconds": 5000,
        "current_remaining": 1000,
    }

    with pytest.raises(base.ProductSwitchDeferred) as deferred:
        solver._change_manufacture_product(observation)

    assert 90 <= (deferred.value.ready_at - datetime.now()).total_seconds() <= 91
    solver._select_manufacture_product.assert_not_called()
    solver._tap_product_point.assert_called_once_with((480, 864))


@pytest.mark.parametrize(
    "current_product, target_product, current_remaining, drones, elapsed_seconds",
    [
        ("gold", "exp3", 150, 1, 0),
        ("gold", "exp3", 3602, 20, 10),
        ("exp3", "gold", 9900, 55, 0),
    ],
)
def test_accelerated_unit_rollover_does_not_defer_next_product(
    monkeypatch,
    current_product,
    target_product,
    current_remaining,
    drones,
    elapsed_seconds,
):
    monkeypatch.setattr(config, "conf", config.Conf(product_switching={"enable": True}))
    total_seconds = 5000 + current_remaining
    solver = acceleration_solver(available_drones=100, current_total=total_seconds)
    solver.op_data = SimpleNamespace()
    solver.read_manufacture_product.side_effect = [
        current_product,
        current_product,
        target_product,
    ]
    solver._cache_facility_state = MagicMock()
    solver._read_manufacture_speed = MagicMock(return_value=2.0)
    solver._select_manufacture_product = MagicMock()
    solver.recog.update = MagicMock()
    observation = {
        "room": "room_1_2",
        "current_product": current_product,
        "target_product": target_product,
        "total_seconds": total_seconds,
        "current_remaining": current_remaining,
        "drone_count": drones,
        "production_rate": 2.0,
    }

    solver._execute_manufacture_acceleration(observation)
    solver._confirm_drone_count.assert_called_once_with(drones)
    observation["accelerated_at"] -= timedelta(seconds=elapsed_seconds)
    # The panel includes a full new unit after the accelerated unit ends.
    solver._read_manufacture_total_seconds.return_value = (
        total_seconds
        - current_remaining
        + MANUFACTURE_PRODUCTS[current_product].unit_seconds
    )

    solver._change_manufacture_product(observation)

    solver._select_manufacture_product.assert_called_once()
    assert solver._select_manufacture_product.call_args.args == (target_product,)
    assert solver._read_manufacture_total_seconds.call_count == 1


def test_accelerated_unit_with_remaining_work_still_defers(monkeypatch):
    monkeypatch.setattr(config, "conf", config.Conf(product_switching={"enable": True}))
    solver = acceleration_solver(available_drones=100, current_total=5000)
    solver.op_data = SimpleNamespace()
    solver._cache_facility_state = MagicMock()
    solver._read_manufacture_speed = MagicMock(return_value=2.0)
    solver._select_manufacture_product = MagicMock()
    observation = {
        "room": "room_1_2",
        "current_product": "gold",
        "target_product": "exp3",
        "production_rate": 2.0,
        "total_seconds": 5000,
        "current_remaining": 600,
        "remaining_after_acceleration": 600,
        "accelerated_at": datetime.now(),
    }

    with pytest.raises(base.ProductSwitchDeferred):
        solver._change_manufacture_product(observation)

    solver._select_manufacture_product.assert_not_called()


def test_drone_cap_applies_to_product_switch(monkeypatch):
    monkeypatch.setattr(config, "conf", config.Conf(product_switching={"enable": True}))
    config.conf.product_switching.max_drones_per_switch = 3
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = SimpleNamespace()
    assert solver._product_switch_drone_plan(2160, 4320, 30) == (3, 1620)


def test_backup_run_order_conflict_is_checked_before_scheduling(monkeypatch):
    trade, switch = "room_1_1", "room_1_2"
    conf = PlanConfig("", "", "")
    conf.workaholic = ["巫恋", "柏喙", "能天使", "银灰", "陈"]
    primary = Plan(
        {
            trade: [
                Room("巫恋", "", ["但书"], "贸易站"),
                Room("柏喙", "", [], "贸易站"),
            ],
            switch: [Room(name, "", [], "贸易站") for name in ("能天使", "银灰", "陈")],
        },
        conf,
        products={trade: "lmd", switch: "lmd"},
    )
    backup = Plan(
        {
            trade: [
                Room("Current", "", [], "贸易站"),
                Room("柏喙", "", ["但书"], "贸易站"),
            ]
        },
        conf,
        trigger=LogicExpression("True", "==", "True"),
        products={switch: "orundum"},
    )
    solver = object.__new__(base.BaseSchedulerSolver)
    data = solver.op_data = Operators(
        {"default_plan": primary, "backup_plans": [backup]}
    )
    assert data.init_and_validate() is None
    data.update_facility_state(switch, "trade", "lmd")
    unrelated = SchedulerTask(task_type=TaskTypes.SKILL_UPGRADE)
    solver.tasks = [unrelated]
    result = data.validate_backup_plans(check_owned=False)
    assert not result["success"]
    assert f"{trade} 的第 1、2 个工位同时选择了跑单干员但书" in result["message"]
    assert solver.tasks == [unrelated]
    assert data.plan_condition == [False]

    backup.plan[trade][1].replacement = ["龙舌兰"]
    assert data.validate_backup_plans(check_owned=False)["success"]
    recheck = MagicMock(side_effect=AssertionError("运行时重复校验跑单人选"))
    monkeypatch.setattr(
        "arknights_mower.utils.operators.trade_run_order_roster_error", recheck
    )
    solver.backup_plan_solver()
    retained, queued = solver.tasks
    assert retained is unrelated
    assert queued.type == TaskTypes.SWITCH_PRODUCT
    assert queued.pending_product_targets == {switch: "orundum"}
    assert data.swap_plan([True], refresh=True) is None
    assert data.run_order_plan(trade) == ["但书", "龙舌兰"]
    recheck.assert_not_called()


def test_startup_order_reuse_does_not_skip_backup_trade_switch():
    from arknights_mower.solvers.staffing_overview import StaffingOverview
    from arknights_mower.tests.backup_validation_tests import trade_schedule

    room = "room_1_1"
    plan = trade_schedule(3, backup="orundum")
    plan["default_plan"].plan[room][0].replacement.insert(0, "但书")
    backup = plan["backup_plans"][0]
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = Operators(plan)
    assert solver.op_data.init_and_validate() is None
    solver.op_data.update_facility_state(room, "trade", "lmd")
    order = SchedulerTask(
        task_type=TaskTypes.RUN_ORDER,
        meta_data=room,
        time=datetime.now() + timedelta(hours=1),
    )
    solver.tasks = [order]
    solver.task = None
    solver._overview = StaffingOverview(solver)
    solver.defer_backup_plan_until_mood_read = True
    observation = {"state_summary": ""}
    solver._open_trade_product_detail = MagicMock()
    solver._fixed_trade_product = MagicMock(return_value=None)
    solver._tap_product_point = MagicMock()
    solver._wait_product_resource = MagicMock()
    solver.recog = SimpleNamespace(update=MagicMock())
    solver._read_trade_product_card = MagicMock()
    assert solver._read_room_trade_strategy(room, "open", observation, None)
    assert "沿用" in observation["state_summary"]
    solver._read_trade_product_card.assert_not_called()
    solver.defer_backup_plan_until_mood_read = False

    for enabled, old, new in [(True, "lmd", "orundum"), (False, "orundum", "lmd")]:
        backup.trigger = LogicExpression("1", "==", "1" if enabled else "0")
        assert solver.backup_plan_solver() is False
        (switch,) = [t for t in solver.tasks if t.type == TaskTypes.SWITCH_PRODUCT]
        assert switch.pending_product_targets == {room: new}
        assert solver.op_data.products[room] == old
        solver._read_trade_product_card.side_effect = [
            (old, True),
            (old, True),
            (new, True),
        ]
        solver.switch_base_products([switch])
        assert solver.op_data.facility_product(room) == new
        solver.backup_plan_solver()
        assert solver.op_data.plan_condition == [enabled]
        assert solver.op_data.products[room] == new
        assert order not in solver.tasks
        assert (room in solver.op_data.run_order_rooms) is not enabled
    assert solver._read_trade_product_card.call_count == 6


def test_independent_backup_keeps_old_table_until_product_switch_succeeds(
    monkeypatch,
):
    monkeypatch.setattr(config, "conf", config.Conf(product_switching={"enable": True}))
    room, plan = product_plan()
    plan["default_plan"].plan[room] = [Room("陈", "", ["红"], "制造站", "gold")]
    plan["backup_plans"][0].trigger = LogicExpression("True", "==", "True")
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = Operators(plan)
    assert solver.op_data.init_and_validate() is None
    solver.op_data.update_facility_state(room, "manufacture", "gold")
    solver.tasks = []
    solver.switch_base_products = MagicMock()

    assert solver.backup_plan_solver() is False
    assert solver.op_data.plan_condition == [False]
    retry = next(
        task
        for task in solver.tasks
        if getattr(task, "pending_backup_product_switch", False)
    )
    assert retry.type == TaskTypes.SWITCH_PRODUCT
    assert retry.pending_product_targets == {room: "exp3"}
    solver.queue_product_switches()
    assert any(task is retry for task in solver.tasks)
    solver.switch_base_products.assert_not_called()
    assert solver.backup_plan_solver() is False
    assert solver.op_data.plan_condition == [False]

    solver.op_data.update_facility_state(room, "manufacture", "exp3")
    solver.tasks.remove(retry)
    solver.backup_plan_solver()
    assert solver.op_data.plan_condition == [True]
    assert all(task is not retry for task in solver.tasks)


def test_unverified_independent_product_switch_schedules_retry(monkeypatch):
    monkeypatch.setattr(config, "conf", config.Conf(product_switching={"enable": True}))
    room, plan = product_plan()
    plan["default_plan"].plan[room] = [Room("陈", "", ["红"], "制造站", "gold")]
    plan["backup_plans"][0].trigger = LogicExpression("True", "==", "True")
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = Operators(plan)
    assert solver.op_data.init_and_validate() is None
    solver.op_data.update_facility_state(room, "manufacture", "gold")
    solver.tasks = []
    solver.switch_base_products = MagicMock()

    assert solver.backup_plan_solver() is False
    assert solver.op_data.plan_condition == [False]
    assert any(
        getattr(task, "pending_backup_product_switch", False) for task in solver.tasks
    )


def test_deferred_product_shift_keeps_related_bed_and_splits_other_room():
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = SimpleNamespace(
        products={"room_1_2": "gold"},
        backup_plans=[],
        facility_states={"room_1_2": {"product": "gold"}},
        operators={
            "鸿雪": SimpleNamespace(
                name="鸿雪", current_room="room_1_1", current_index=0
            ),
            "红": SimpleNamespace(name="红", current_room="", current_index=-1),
            "陈": SimpleNamespace(name="陈", current_room="", current_index=-1),
        },
        get_current_operator=lambda room, index: (
            SimpleNamespace(name="鸿雪") if (room, index) == ("room_1_1", 0) else None
        ),
    )
    task = SchedulerTask(
        task_type=TaskTypes.SHIFT_OFF,
        task_plan={
            "room_1_1": ["红"],
            "dormitory_1": ["鸿雪"],
            "central": ["陈"],
        },
    )
    solver.tasks = [task]

    def projected(plan):
        changed = {
            (room, index)
            for room, names in plan.items()
            for index, name in enumerate(names)
            if name != "Current"
        }
        return (
            {"room_1_2": "exp3" if ("room_1_1", 0) in changed else "gold"},
            {"room_1_2": [SimpleNamespace(facility="制造站")]},
        )

    solver._products_after_arrangement = projected
    solver.switch_base_products = MagicMock(
        side_effect=base.ProductSwitchDeferred(
            "等待当前一份完成", ready_at=datetime.now() + timedelta(minutes=2)
        )
    )
    with pytest.raises(base.ProductSwitchDeferred):
        solver._switch_products_before_arrangement(task)

    assert task.plan == {"room_1_1": ["红"], "dormitory_1": ["鸿雪"]}
    assert task.product_lock_names == {"红", "鸿雪"}
    assert solver.op_data.reserved_product_beds == {("dormitory_1", 0): "鸿雪"}
    assert any(
        other.plan == {"central": ["陈"]} for other in solver.tasks if other is not task
    )


def test_reserved_product_bed_accepts_only_temporary_low_priority(monkeypatch):
    operators = Operators(product_plan()[1])
    operators.config = PlanConfig("", "", "")
    operators.is_effective_free_slot = MagicMock(return_value=True)
    operators.reserved_product_beds = {("dormitory_1", 0): "鸿雪"}
    operators.operators = {}

    def tier(data, name, now=None):
        return {
            "鸿雪": RestingTier.MAIN,
            "陈": RestingTier.MAIN,
            "红": RestingTier.STANDBY,
            "Lancet-2": RestingTier.REPLACEMENT,
            "城墙": RestingTier.IDLE,
        }[name]

    for module in ("operators", "resting_priority"):
        monkeypatch.setattr(f"arknights_mower.utils.{module}.resting_tier", tier)
    bed = SimpleNamespace(position=("dormitory_1", 0), name="")

    assert operators._slot_takable(bed, requester="鸿雪")
    assert not operators._slot_takable(bed, requester="陈")
    assert not operators._slot_takable(bed, requester="红")
    assert operators._slot_takable(bed, requester="Lancet-2")
    assert operators._slot_takable(bed, requester="城墙")
    bed.name = "Lancet-2"
    operators.operators["Lancet-2"] = Operator("Lancet-2", "")
    operators.operators["Lancet-2"].current_room = "dormitory_1"
    operators.operators["Lancet-2"].current_index = 0
    assert operators._slot_takable(bed, requester="鸿雪")


def test_deferred_shift_blocks_shared_replacement_and_releases_reservation():
    solver = object.__new__(base.BaseSchedulerSolver)
    locked = SchedulerTask(
        time=datetime.now() + timedelta(minutes=5),
        task_type=TaskTypes.SHIFT_OFF,
        task_plan={"room_1_1": ["红"], "dormitory_1": ["鸿雪"]},
    )
    locked.product_shift_locked = True
    locked.product_lock_slots = {("room_1_1", 0), ("dormitory_1", 0)}
    locked.product_lock_names = {"鸿雪", "红"}
    other = SchedulerTask(
        task_type=TaskTypes.SHIFT_OFF,
        task_plan={"room_1_1": ["陈"], "central": ["Lancet-2"]},
    )
    solver.tasks = [locked, other]
    solver.op_data = SimpleNamespace(
        operators={"鸿雪": object(), "红": object(), "陈": object()},
        get_current_operator=lambda room, index: (
            SimpleNamespace(name="鸿雪") if room == "room_1_1" else None
        ),
    )

    solver._refresh_deferred_product_reservations()
    assert solver.op_data.reserved_product_beds == {("dormitory_1", 0): "鸿雪"}
    assert solver.op_data.reserved_product_replacements == {"鸿雪", "红"}
    original_time = other.time
    with pytest.raises(base.ProductSwitchDeferred) as deferred:
        solver._defer_conflicting_product_shift_slots(other)
    assert deferred.value.dependencies == (locked,)
    assert deferred.value.ready_at is None
    assert other.plan == {"room_1_1": ["陈"]}
    independent = next(task for task in solver.tasks if task not in (locked, other))
    assert independent.plan == {"central": ["Lancet-2"]}
    assert other.time == independent.time == original_time

    solver.tasks.remove(locked)
    solver._refresh_deferred_product_reservations()
    assert solver.op_data.reserved_product_beds == {}
    assert solver.op_data.reserved_product_replacements == set()


def test_manufacture_product_change_accepts_return_to_factory_list():
    solver = object.__new__(base.BaseSchedulerSolver)
    solver._tap_product_point = MagicMock()
    solver._wait_product_resource = MagicMock()
    solver.find = MagicMock(side_effect=lambda resource: resource == "factory_collect")

    solver._read_manufacture_queue_count = MagicMock(return_value=99)
    solver.recog = SimpleNamespace(update=MagicMock())
    solver._select_manufacture_product("exp3")

    taps = [item.args[0] for item in solver._tap_product_point.call_args_list]
    assert taps[-2:] == [(1440, 742), (1450, 305)]
    assert (
        sum(
            item.args == ("manufacture_product_change_confirm",)
            and item.kwargs == {"present": False}
            for item in solver._wait_product_resource.call_args_list
        )
        == 1
    )


def test_manufacture_product_change_fails_when_neither_result_appears():
    solver = object.__new__(base.BaseSchedulerSolver)
    solver._tap_product_point = MagicMock()
    solver._wait_product_resource = MagicMock()
    solver.find = MagicMock(return_value=None)
    solver.sleep = MagicMock()

    solver._read_manufacture_queue_count = MagicMock(
        side_effect=base.RecognizeError("无法识别制造站生产份数")
    )
    solver.recog = SimpleNamespace(update=MagicMock())
    with pytest.raises(base.RecognizeError, match="制造站生产份数验证失败"):
        solver._select_manufacture_product("exp3")


@pytest.mark.parametrize(
    ("product_id", "recipe"),
    [("orirock", (500, 250)), ("orirock_device", (1240, 250))],
)
def test_manufacture_product_change_selects_each_orundum_recipe(product_id, recipe):
    solver = object.__new__(base.BaseSchedulerSolver)
    solver._tap_product_point = MagicMock()
    solver._wait_product_resource = MagicMock()
    solver.find = MagicMock(return_value="confirmed")

    solver._read_manufacture_queue_count = MagicMock(return_value=99)
    solver.recog = SimpleNamespace(update=MagicMock())
    solver._select_manufacture_product(product_id)

    taps = [item.args[0] for item in solver._tap_product_point.call_args_list]
    assert taps[:3] == [(1680, 500), (180, 620), recipe]


@pytest.mark.parametrize(
    ("material_text", "expected"),
    [("固源岩", "orirock"), ("装置", "orirock_device")],
)
def test_read_manufacture_product_distinguishes_orundum_material(
    material_text, expected
):
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.recog = SimpleNamespace(w=1920, h=1080)
    solver._product_ocr_text = MagicMock(side_effect=["", material_text])

    assert solver.read_manufacture_product() == expected
    assert solver._product_ocr_text.call_count == 2


def reload_test_solver(op_data):
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.tasks = []
    solver.op_data = op_data
    solver.enter_room = MagicMock()
    solver._wait_drone_interface = MagicMock()
    solver.read_manufacture_product = MagicMock()
    solver.scene_graph_navigation = MagicMock()
    solver.tap = MagicMock()
    solver.scene = MagicMock(return_value=base.Scene.INFRA_MAIN)
    solver.waiting_scene = []
    solver.recog = SimpleNamespace(w=1920, h=1080, update=MagicMock())
    solver.find = MagicMock(return_value=True)
    solver._wait_product_resource = MagicMock()
    solver._read_manufacture_queue_count = MagicMock(return_value=99)
    solver.reload_time = None
    return solver


def test_reload_uses_both_shard_labels_and_skips_other_products():
    solver = reload_test_solver(
        SimpleNamespace(
            products={
                "room_1_1": "gold",
                "room_1_2": "orirock",
                "room_1_3": "orirock_device",
                "room_2_1": "orundum",
            }
        )
    )

    solver.reload()

    assert [call.args[0] for call in solver.enter_room.call_args_list] == [
        "room_1_2",
        "room_1_3",
    ]
    solver.read_manufacture_product.assert_not_called()
    assert solver.tap.call_count == 4
    assert solver.scene_graph_navigation.call_count == 2
    assert solver.reload_time is not None


@pytest.mark.parametrize("owner_type", ["product", "arrangement"])
def test_reload_preserves_waiting_product_boundary_without_blocking_other_rooms(
    owner_type,
):
    solver = reload_test_solver(
        SimpleNamespace(products={"room_1_2": "orirock", "room_1_3": "orirock_device"})
    )
    if owner_type == "product":
        owner = SchedulerTask(
            task_type=TaskTypes.SWITCH_PRODUCT,
            meta_data=product_task_meta("room_1_2", "gold"),
        )
    else:
        owner = SchedulerTask(task_type=TaskTypes.SHIFT_OFF)
        owner.pending_product_targets = {"room_1_2": "gold"}
    solver.tasks = [owner]

    solver.reload()

    solver.enter_room.assert_called_once_with("room_1_3")
    assert solver.reload_time is not None
    assert solver.tap.call_count == 2
    solver.scene_graph_navigation.assert_called_once_with(base.Scene.INFRA_MAIN)


@pytest.mark.parametrize("product", ["orirock", "orirock_device"])
@pytest.mark.parametrize("grandet", [True, False])
def test_disabled_switching_rejects_product_backup_and_reloads_primary_product(
    monkeypatch, product, grandet
):
    monkeypatch.setattr(config, "conf", config.Conf(product_switching={"enable": True}))
    config.conf.product_switching.enable = False
    config.conf.product_switching.grandet_mode = grandet
    room, plan = product_plan(default=product, backup="gold")
    solver = reload_test_solver(Operators(plan))
    solver.refresh_facility_state = MagicMock()
    solver._cache_facility_state_from_current_page = MagicMock()
    solver.switch_base_products = MagicMock()

    solver.op_data.update_facility_state(room, "manufacture", "gold")
    solver.reload()
    solver.enter_room.assert_called_once_with(room)

    error = solver.op_data.swap_plan([True])
    assert "未开启自动切换产物与订单" in error
    assert solver.op_data.plan_condition == [False]
    assert solver.op_data.products == {room: product}
    solver.op_data.update_facility_state(room, "manufacture", product)
    solver.reload()
    assert solver.enter_room.call_count == 2

    solver.op_data.swap_plan([False])
    solver.op_data.update_facility_state(room, "manufacture", "gold")
    solver.reload()
    assert solver.enter_room.call_count == 3
    assert solver.tap.call_count == 6
    solver.read_manufacture_product.assert_not_called()
    solver.refresh_facility_state.assert_not_called()
    solver._cache_facility_state_from_current_page.assert_not_called()
    solver.switch_base_products.assert_not_called()
    assert solver.reload_time is not None


@pytest.mark.parametrize(
    ("default", "backup", "before", "after"),
    [
        ("gold", "orirock", 0, 1),
        ("gold", "orirock_device", 0, 1),
        ("orirock", "gold", 1, 1),
    ],
)
def test_reload_follows_active_backup_plan_product(default, backup, before, after):
    room, plan = product_plan(default=default, backup=backup)
    solver = reload_test_solver(Operators(plan))

    solver.reload()
    assert solver.enter_room.call_count == before

    solver.op_data.swap_plan([True])
    solver.reload()
    assert solver.enter_room.call_count == after

    solver.op_data.swap_plan([False])
    solver.reload()
    assert solver.enter_room.call_count == after + before
    assert all(call.args[0] == room for call in solver.enter_room.call_args_list)


@pytest.mark.parametrize("product", ["orirock", "orirock_device"])
@pytest.mark.parametrize("quantity", [2, 54, 99])
def test_activated_shard_backup_replenishes_depleted_queue(product, quantity):
    room, plan = product_plan(default="gold", backup=product)
    plan["default_plan"].plan[room] = [Room("陈", "", ["红"], "制造站", "gold")]
    plan["backup_plans"][0].trigger = LogicExpression("True", "==", "True")
    solver = reload_test_solver(Operators(plan))
    assert solver.op_data.init_and_validate() is None
    solver.op_data.update_facility_state(room, "manufacture", "gold")
    solver.tasks = []
    solver.backup_plan_solver()
    pending = next(
        task
        for task in solver.tasks
        if getattr(task, "pending_backup_product_switch", False)
    )
    solver.op_data.update_facility_state(room, "manufacture", product)
    solver.tasks.remove(pending)
    solver.backup_plan_solver()
    assert solver.op_data.plan_condition == [True]
    assert solver.op_data.products == {room: product}

    del solver._read_manufacture_queue_count
    solver._product_ocr_text = MagicMock(
        side_effect=lambda scope: str(quantity) if solver.tap.called else "0"
    )
    solver.sleep = MagicMock()
    solver.find = MagicMock(return_value=True)
    solver.tasks, solver.task = [], None
    solver.planned, solver.todo_task = True, False
    solver.enable_party = False
    config.conf.maa_mall_enable = False
    solver.drone_room = solver.drone_time = None
    solver.no_pending_task = MagicMock(return_value=True)
    solver.reload_time = datetime.now() - timedelta(hours=config.conf.maa_gap + 1)
    started_at = datetime.now()

    solver.infra_main()

    solver.enter_room.assert_called_once_with(room)
    assert [call.args[0] for call in solver.tap.call_args_list] == [
        (1450, 305),
        (1425, 895),
    ]
    assert solver._product_ocr_text.call_count == 2
    assert solver.reload_time >= started_at
    solver.sleep.assert_not_called()
    assert solver.todo_task is True


def test_manufacture_idle_state_is_read_from_status_text():
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.recog = SimpleNamespace(w=1920, h=1080)
    solver._product_ocr_text = MagicMock(return_value="已完成总剩余时间00:00:00")

    assert solver._manufacture_is_idle()
    solver._product_ocr_text.assert_called_once_with(((1540, 430), (1835, 700)))


def test_orundum_recipes_require_switching_between_each_other():
    solver = object.__new__(base.BaseSchedulerSolver)
    solver._open_manufacture_product_detail = MagicMock()
    solver.read_manufacture_product = MagicMock(return_value="orirock")
    solver.digit_reader = MagicMock()
    solver.digit_reader.get_drone.return_value = 100
    solver.recog = SimpleNamespace(gray=MagicMock(), h=1080, w=1920)
    solver._manufacture_is_idle = MagicMock(return_value=False)
    solver._tap_drone_accelerate = MagicMock()
    solver._read_manufacture_total_seconds = MagicMock(return_value=3600)
    solver._tap_product_point = MagicMock()

    observation = solver._survey_manufacture_switch("room_1_2", "orirock_device")

    assert observation["needs_switch"] is True
    assert observation["current_product"] == "orirock"


def test_idle_manufacture_survey_skips_drone_panel_and_waiting():
    solver = object.__new__(base.BaseSchedulerSolver)
    solver._open_manufacture_product_detail = MagicMock()
    solver.read_manufacture_product = MagicMock(return_value="orirock_device")
    solver.digit_reader = MagicMock()
    solver.digit_reader.get_drone.return_value = 540
    solver.recog = SimpleNamespace(gray=MagicMock(), h=1080, w=1920)
    solver._manufacture_is_idle = MagicMock(return_value=True)
    solver._tap_drone_accelerate = MagicMock()
    solver._read_manufacture_total_seconds = MagicMock()
    solver._tap_product_point = MagicMock()
    solver.translate_room = MagicMock(return_value="B303")

    observation = solver._survey_manufacture_switch("room_3_3", "orirock")

    assert observation == {
        "room": "room_3_3",
        "facility": "manufacture",
        "target_product": "orirock",
        "current_product": "orirock_device",
        "needs_switch": True,
        "available_drones": 540,
        "total_seconds": 0,
        "current_remaining": 0,
        "drone_count": 0,
        "wait_seconds": 0,
    }
    solver._tap_drone_accelerate.assert_not_called()
    solver._read_manufacture_total_seconds.assert_not_called()
    solver._tap_product_point.assert_not_called()


def test_inventory_count_supports_selected_materials_and_total_exp(monkeypatch):
    counts = {
        "赤金": 123,
        "基础作战记录": 1,
        "初级作战记录": 2,
        "中级作战记录": 3,
        "高级作战记录": 4,
    }
    monkeypatch.setattr(
        base.Operators.__module__ + ".get_inventory_counts",
        lambda names=None: {name: counts[name] for name in names if name in counts},
    )
    operators = object.__new__(Operators)

    assert operators.inventory_count("赤金") == 123
    assert operators.inventory_count("装置") == 0
    assert operators.inventory_count("全部经验（计算）") == 12_000


def test_inventory_count_can_be_used_in_backup_expression(monkeypatch):
    room, plan = product_plan()
    monkeypatch.setattr(
        base.Operators.__module__ + ".get_inventory_counts",
        lambda names=None: {"固源岩": 80},
    )
    operators = Operators(plan)

    assert operators.evaluate_expression("op_data.inventory_count('固源岩') >= 60")


def test_facility_state_is_cached_and_available_to_backup_expression():
    room, plan = product_plan()
    operators = Operators(plan)

    operators.update_facility_state(
        room, "manufacture", "exp3", updated_at="2026-09-20T12:00:00"
    )

    assert operators.facility_states[room] == {
        "facility": "manufacture",
        "product": "exp3",
        "updated_at": "2026-09-20T12:00:00",
    }
    assert operators.facility_product(room) == "exp3"
    assert operators.evaluate_expression("op_data.facility_product('room_1_2') == exp3")


@pytest.fixture
def product_condition_room():
    room, plan = product_plan()
    plan["default_plan"].plan[room] = [Room("陈", "", ["红"], "制造站", "gold")]
    plan["backup_plans"][0].trigger = LogicExpression(
        f"op_data.facility_product('{room}')", "==", "exp3"
    )
    solver = reload_test_solver(Operators(plan))
    assert solver.op_data.init_and_validate() is None
    solver.task = None
    solver.op_data.update_facility_state(room, "manufacture", "gold")
    solver._work_room_panel = MagicMock(return_value="open")
    solver.detect_room_type = MagicMock(return_value="制造站")
    solver.detect_room = MagicMock(return_value=room)
    solver._visible_manufacture_product = MagicMock(return_value=None)
    solver._can_refresh_idle_dorm_search = MagicMock(return_value=False)
    solver.turn_on_room_detail = MagicMock()
    solver.wait_product_complete = MagicMock()
    solver.back = MagicMock()
    solver.recog.img = np.zeros((1080, 1920, 3), np.uint8)
    solver.recog.gray = np.zeros((1080, 1920), np.uint8)
    solver.read_screen = MagicMock(return_value="陈")
    solver.read_accurate_mood = MagicMock(return_value=24)
    solver.find = MagicMock(
        side_effect=lambda resource, **kwargs: resource == "arrange_check_in"
    )
    return room, solver


@pytest.mark.parametrize("source", ["room_label", "recipe_detail", "unreadable"])
def test_patrol_product_reaches_next_backup_check(product_condition_room, source):
    room, solver = product_condition_room
    solver._visible_manufacture_product.return_value = (
        "exp3" if source == "room_label" else None
    )
    solver.read_manufacture_product.return_value = "exp3"
    if source == "unreadable":
        solver.read_manufacture_product.side_effect = base.RecognizeError("配方未确认")

    def read_name(*args, **kwargs):
        assert solver.op_data.plan_condition == [False]
        assert solver.op_data.evaluate_backup_selection().conditions == [False]
        return "陈"

    solver.read_screen.side_effect = read_name
    solver._read_room_mood(room)
    assert solver.op_data.plan_condition == [False]
    solver.backup_plan_solver()
    assert solver.op_data.plan_condition == [source != "unreadable"]
    assert solver.op_data.products[room] == (
        "gold" if source == "unreadable" else "exp3"
    )
    solver.queue_product_switches()
    assert not any(task.type == TaskTypes.SWITCH_PRODUCT for task in solver.tasks)


def test_staffing_retries_unreadable_product_and_scopes_success_to_one_visit(
    product_condition_room,
):
    room, solver = product_condition_room
    solver.task = SchedulerTask(task_type=TaskTypes.SELF_CORRECTION)
    solver.read_manufacture_product.side_effect = [
        base.RecognizeError("配方未确认"),
        "exp3",
    ]
    visit = set()
    solver.get_agent_from_room(room, observed_facilities=visit)
    assert not visit and solver.op_data.facility_product(room) == "gold"
    solver.get_agent_from_room(room, observed_facilities=visit)
    assert visit == {room} and solver.op_data.facility_product(room) == "exp3"
    solver.get_agent_from_room(room, observed_facilities=visit)
    assert solver.read_manufacture_product.call_count == 2
    assert solver._visible_manufacture_product.call_count == 2

    solver._visible_manufacture_product.return_value = "gold"
    solver.get_agent_from_room(room, observed_facilities=set())
    assert solver.op_data.facility_product(room) == "gold"
    assert solver._visible_manufacture_product.call_count == 3


def test_facility_product_conditions_fall_back_to_main_plan_until_cached():
    room, plan = product_plan(default="gold")
    operators = Operators(plan)

    assert operators.facility_product(room) == "gold"
    assert operators.facility_product_count("gold") == 1
    assert operators.facility_product_type_count() == 1

    operators.update_facility_state(room, "manufacture", "exp3")

    assert operators.facility_product(room) == "exp3"
    assert operators.facility_product_count("gold") == 0
    assert operators.facility_product_count("exp3") == 1
    assert operators.facility_product_type_count() == 1


def test_facility_operator_count_supports_all_base_rooms():
    room, plan = product_plan()
    operators = Operators(plan)
    operators.operators["测试干员"] = SimpleNamespace(current_room="central")

    assert operators.facility_operator_count("central") == 1
    assert operators.facility_operator_count(room) == 0
    assert operators.evaluate_expression(
        "op_data.facility_operator_count('central') >= 1"
    )


def test_training_room_conditions_reuse_mastery_plan_state(monkeypatch):
    _, plan = product_plan()
    operators = Operators(plan)
    mastery_db = "arknights_mower.utils.mastery_db"

    monkeypatch.setattr(f"{mastery_db}.get_reconcile_plans", lambda: [{"id": 1}])
    monkeypatch.setattr(
        f"{mastery_db}.get_active_plan", lambda: {"id": 1, "status": "training"}
    )

    assert operators.evaluate_expression(
        "op_data.facility_has_mastery_plan('train') == True"
    )
    assert operators.evaluate_expression(
        "op_data.facility_is_training('train') == True"
    )

    monkeypatch.setattr(f"{mastery_db}.get_reconcile_plans", lambda: [])
    monkeypatch.setattr(
        f"{mastery_db}.get_active_plan",
        lambda: {"id": 1, "status": "waiting_collect"},
    )

    assert not operators.facility_has_mastery_plan("train")
    assert not operators.facility_is_training("train")


def test_training_room_conditions_reject_other_rooms():
    _, plan = product_plan()
    operators = Operators(plan)

    with pytest.raises(ValueError, match="训练室位置"):
        operators.facility_has_mastery_plan("room_1_1")


def test_facility_type_is_unknown_until_observed():
    room, plan = product_plan()
    operators = Operators(plan)

    assert operators.facility_type(room) is None
    assert not operators.evaluate_expression(
        "op_data.facility_type('room_1_2') == manufacture"
    )


def test_facility_type_uses_observation_instead_of_plan():
    room, plan = trade_plan()
    operators = Operators(plan)
    operators.update_facility_state(room, "manufacture", "gold")

    assert operators.facility_type(room) == "manufacture"
    assert operators.evaluate_expression(
        "op_data.facility_type('room_1_1') == manufacture"
    )
    operators.update_facility_state(room, "trade", "lmd")
    assert operators.facility_type(room) == "trade"


def test_facility_type_observation_survives_backup_activation():
    room, plan = product_plan()
    operators = Operators(plan)
    operators.update_facility_state(room, "power")
    operators.swap_plan([True])

    assert operators.facility_type(room) == "power"
    assert operators.evaluate_expression("op_data.facility_type('room_1_2') == power")


def test_type_only_observation_retains_product_only_for_same_facility():
    room, plan = product_plan()
    operators = Operators(plan)
    operators.update_facility_state(room, "manufacture", "gold")
    operators.update_facility_state(room, "manufacture")
    assert operators.facility_states[room]["product"] == "gold"

    operators.update_facility_state(room, "power")
    assert operators.facility_states[room]["product"] is None


def test_trade_facility_type_expression_is_true():
    room = "room_1_1"
    conf = PlanConfig("", "", "")
    plan = {
        "default_plan": Plan(
            {room: [Room("但书", "", [], "贸易站", "lmd")]},
            conf,
            products={room: "lmd"},
        ),
        "backup_plans": [],
    }
    operators = Operators(plan)
    operators.update_facility_state(room, "trade", "lmd")

    assert operators.facility_type(room) == "trade"
    assert operators.evaluate_expression("op_data.facility_type('room_1_1') == trade")


def test_product_constant_is_valid_in_expression():
    _, plan = product_plan()
    operators = Operators(plan)

    assert operators.evaluate_expression("gold == 'gold'")
    assert operators.evaluate_expression("gold != True")


def test_facility_product_statistics_are_available_to_expression():
    room, plan = product_plan()
    operators = Operators(plan)
    operators.update_facility_state(room, "manufacture", "gold")
    operators.update_facility_state("room_1_1", "trade", "lmd")
    operators.update_facility_state("room_2_1", "manufacture", "gold")

    assert operators.facility_product_count("gold") == 2
    assert operators.facility_product_type_count() == 2
    assert operators.evaluate_expression("op_data.facility_product_count('gold') == 2")
    assert operators.evaluate_expression("op_data.facility_product_type_count() == 2")


def test_facility_state_can_hold_inventory_backup_until_lower_threshold(monkeypatch):
    room, plan = product_plan()
    inventory = {"赤金": 6_000}
    monkeypatch.setattr(
        base.Operators.__module__ + ".get_inventory_counts",
        lambda names=None: {name: inventory.get(name, 0) for name in names},
    )
    operators = Operators(plan)
    operators.update_facility_state(room, "manufacture", "exp3")
    expression = (
        "op_data.inventory_count('赤金') >= 7000 or "
        "(op_data.inventory_count('赤金') > 200 and "
        "op_data.facility_product('room_1_2') == exp3)"
    )

    assert operators.evaluate_expression(expression)
    inventory["赤金"] = 200
    assert not operators.evaluate_expression(expression)


@pytest.mark.parametrize(
    ("room", "product", "filename"),
    [
        ("room_3_3", "gold", "b303_room_20261123.jpg"),
        ("room_1_2", "exp3", "b102_check_in_exp_20261123.jpg"),
    ],
)
def test_room_product_label_preserves_check_in_panel(room, product, filename):
    from arknights_mower.utils.recognize import Recognizer

    _, plan = product_plan()
    fixtures = Path(__file__).parent / "fixtures/manufacture"
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = Operators(plan)
    solver.recog = Recognizer(None, (fixtures / filename).read_bytes())
    solver._wait_drone_interface = MagicMock()
    solver.back = MagicMock()
    solver.scene_graph_navigation = MagicMock()

    assert solver.refresh_facility_state(room)
    assert solver.op_data.facility_product(room) == product
    solver._wait_drone_interface.assert_not_called()
    solver.back.assert_not_called()
    solver.scene_graph_navigation.assert_not_called()


def test_work_room_waits_for_check_in_button_during_entry():
    from arknights_mower.utils.recognize import Recognizer

    _, plan = product_plan()
    fixtures = Path(__file__).parent / "fixtures/manufacture"
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = Operators(plan)
    solver.recog = Recognizer(
        None, (fixtures / "b102_room_zoom_20261123.jpg").read_bytes()
    )
    settled = (fixtures / "b102_check_in_exp_20261123.jpg").read_bytes()
    solver.sleep = MagicMock(
        side_effect=lambda _: setattr(solver, "recog", Recognizer(None, settled))
    )
    solver._wait_drone_interface = MagicMock()
    solver.back = MagicMock()

    assert solver.detect_room() == "room_1_2"
    assert not solver.find("arrange_check_in") and not solver.find(
        "arrange_check_in_on"
    )
    assert solver.refresh_facility_state("room_1_2")
    assert solver.op_data.facility_product("room_1_2") == "exp3"
    solver.sleep.assert_called_once()
    solver._wait_drone_interface.assert_not_called()
    solver.back.assert_not_called()


@pytest.mark.parametrize(
    "line", [["赤金", 0.8], ["源石碎片", 1.0], ["初级作战记录", 1.0]]
)
def test_ambiguous_room_product_requires_recipe_detail(monkeypatch, line):
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.recog = SimpleNamespace(gray=np.zeros((1080, 1920), np.uint8))
    monkeypatch.setattr(base.rapidocr, "engine", MagicMock(return_value=([line], [])))

    assert solver._visible_manufacture_product() is None


@pytest.mark.parametrize(
    "feedback", ["delayed", "dropped", "unknown", "wrong_room", "wrong_detail"]
)
def test_mood_room_visit_returns_from_recognized_product_to_the_same_facility(
    feedback, monkeypatch
):
    from arknights_mower.utils.recognize import RecognizeError, Recognizer

    _, plan = product_plan()
    room = "room_3_3"
    fixtures = Path(__file__).parent / "fixtures/manufacture"
    opening = (fixtures / "b303_product_opening_20261123.jpg").read_bytes()
    settled = (fixtures / "b303_product_settled_20261123.jpg").read_bytes()
    returned = (fixtures / "b303_room_20261123.jpg").read_bytes()
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = Operators(plan)
    solver.recog = Recognizer(None, returned)
    solver.recog.gray[925:975, 225:478] = 0
    detail = (
        (fixtures / "adjusted_total.jpg").read_bytes()
        if feedback == "wrong_detail"
        else opening
    )
    solver.tap = MagicMock(side_effect=lambda *_args, **_kwargs: install(detail))
    solver.read_manufacture_product = MagicMock(return_value="gold")
    solver.scene_graph_navigation = MagicMock()
    solver.selection_transition_timing = MagicMock(return_value=(0.1, 3))
    pending = []
    now = 0.0
    monkeypatch.setattr(base, "monotonic", lambda: now)

    def install(frame):
        solver.recog = Recognizer(None, frame)

    def back(**_):
        retry = solver.back.call_count > 1
        assert solver.recog.screencap == (settled if retry else opening)
        if feedback == "unknown":
            blank = np.zeros((1080, 1920, 3), np.uint8)
            install(cv2.imencode(".png", blank)[1].tobytes())
        elif feedback == "dropped" and not retry:
            # 首次返回丢失后，制造页淡入完成，才有同一房间仍未退出的证据。
            pending.append(settled)
        else:
            destination = (
                (fixtures / "b102_check_in_exp_20261123.jpg").read_bytes()
                if feedback == "wrong_room"
                else returned
            )
            pending.extend([solver.recog.screencap, destination])

    solver.back = MagicMock(side_effect=back)

    def sleep(seconds):
        nonlocal now
        now += seconds
        if pending:
            install(pending.pop(0))

    solver.sleep = MagicMock(side_effect=sleep)
    if feedback == "wrong_detail":
        pause = base._RoutineDronePause()
        solver._routine_drone_pauses = {room: pause}
        assert not solver.refresh_facility_state(room)
        assert solver.op_data.facility_product(room) is None
        assert solver._routine_drone_pauses[room] is pause
        solver.read_manufacture_product.assert_not_called()
        solver.back.assert_not_called()
        solver.scene_graph_navigation.assert_called_once()
        return
    if feedback in ("unknown", "wrong_room"):
        with pytest.raises(RecognizeError, match="返回"):
            solver.refresh_facility_state(room)
    else:
        assert solver.refresh_facility_state(room)
        assert solver.detect_room() == room
        assert solver.op_data.facility_product(room) == "gold"
    assert solver.back.call_count == (2 if feedback == "dropped" else 1)
    solver.tap.assert_called_once()
    solver.scene_graph_navigation.assert_not_called()


def test_mood_room_visit_refreshes_trade_order_state():
    room, plan = trade_plan()
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = Operators(plan)
    solver.detect_room_type = MagicMock(return_value="贸易站")
    solver._wait_drone_interface = MagicMock()
    solver._read_trade_product_card = MagicMock(return_value=("orundum", True))
    solver.scene_graph_navigation = MagicMock()
    solver.translate_room = MagicMock(return_value="B101")

    solver.refresh_facility_state(room)

    assert solver.op_data.facility_product(room) == "orundum"
    solver._wait_drone_interface.assert_called_once_with(
        accelerate_template="bill_accelerate",
        page_template="order_label",
        retry_after=3,
    )
    solver.scene_graph_navigation.assert_called_once_with(base.Scene.INFRA_DETAILS)


@pytest.mark.parametrize(
    ("observed", "expected"),
    [("贸易站", "trade"), ("发电站", "power"), (None, None)],
)
def test_room_observation_uses_actual_facility_instead_of_plan(observed, expected):
    room, plan = product_plan()
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = Operators(plan)
    solver.detect_room_type = MagicMock(return_value=observed)
    solver._wait_drone_interface = MagicMock()
    solver.read_manufacture_product = MagicMock()
    solver._read_trade_product_card = MagicMock(return_value=("lmd", True))
    solver.scene_graph_navigation = MagicMock()
    solver.translate_room = MagicMock(return_value="B102")

    solver.refresh_facility_state(room)

    assert solver.op_data.facility_type(room) == expected
    solver.read_manufacture_product.assert_not_called()
    if expected == "trade":
        solver._read_trade_product_card.assert_called_once_with()
    else:
        solver._wait_drone_interface.assert_not_called()
        solver._read_trade_product_card.assert_not_called()
        solver.scene_graph_navigation.assert_not_called()


def test_run_order_mood_read_skips_trade_order_refresh():
    room, plan = trade_plan()
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = Operators(plan)
    solver.detect_room_type = MagicMock(return_value="贸易站")
    solver.task = SchedulerTask(
        task_plan={room: ["Lancet-2"]},
        task_type=TaskTypes.RUN_ORDER,
        meta_data=room,
    )
    solver._wait_drone_interface = MagicMock()
    solver._read_trade_product_card = MagicMock(return_value=("orundum", True))
    solver.scene_graph_navigation = MagicMock()

    solver.refresh_facility_state(room)

    assert solver.op_data.facility_product(room) == "lmd"
    solver._wait_drone_interface.assert_not_called()
    solver._read_trade_product_card.assert_not_called()
    solver.scene_graph_navigation.assert_not_called()


def test_run_order_accept_caches_trade_type_on_current_order_page():
    room, plan = trade_plan()
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = Operators(plan)
    solver.task = SchedulerTask(
        task_plan={room: ["Lancet-2"]},
        task_type=TaskTypes.RUN_ORDER,
        meta_data=room,
    )
    solver._read_trade_product_card = MagicMock(return_value=("orundum", True))
    solver.find = MagicMock(return_value=None)
    solver.recog = SimpleNamespace(update=MagicMock())
    solver.sleep = MagicMock()
    solver.translate_room = MagicMock(return_value="B101")

    solver.accept_order()

    assert solver.op_data.facility_product(room) == "orundum"
    solver._read_trade_product_card.assert_called_once_with()


def test_current_manufacture_page_caches_product_without_navigation():
    room, plan = product_plan()
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = Operators(plan)
    solver.read_manufacture_product = MagicMock(return_value="exp3")
    solver.translate_room = MagicMock(return_value="B102")
    solver.scene_graph_navigation = MagicMock()

    result = solver._cache_facility_state_from_current_page(room, "manufacture")

    assert result is None
    assert solver.op_data.facility_product(room) == "exp3"
    solver.scene_graph_navigation.assert_not_called()


def test_current_page_refresh_rejects_unknown_facility():
    solver = object.__new__(base.BaseSchedulerSolver)

    with pytest.raises(ValueError, match="未知设施类型"):
        solver._cache_facility_state_from_current_page("room_1_1", "unknown")


def test_trade_order_page_can_open_without_drone_button():
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.recog = SimpleNamespace(w=1920, h=1080)
    phase = {"value": 0}

    def find(resource):
        if resource == "arrange_check_in_on" and phase["value"] == 0:
            return (100, 100)
        if resource == "order_label" and phase["value"] >= 2:
            return (400, 137)
        return None

    def tap(*args, **kwargs):
        phase["value"] += 1

    solver.find = MagicMock(side_effect=find)
    solver.tap = MagicMock(side_effect=tap)
    solver.sleep = MagicMock()

    solver._wait_drone_interface(
        interval=0,
        accelerate_template="bill_accelerate",
        page_template="order_label",
    )

    assert solver.tap.call_count == 2


def test_mood_room_visit_caches_locked_trade_as_lmd_without_opening_selector():
    room, plan = trade_plan()
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = Operators(plan)
    solver.detect_room_type = MagicMock(return_value="贸易站")
    solver._wait_drone_interface = MagicMock()
    solver._read_trade_product_card = MagicMock(return_value=("lmd", False))
    solver.scene_graph_navigation = MagicMock()
    solver.translate_room = MagicMock(return_value="B101")

    solver.refresh_facility_state(room)

    assert solver.op_data.facility_product(room) == "lmd"
    solver._wait_drone_interface.assert_called_once_with(
        accelerate_template="bill_accelerate",
        page_template="order_label",
        retry_after=3,
    )
    solver.scene_graph_navigation.assert_called_once_with(base.Scene.INFRA_DETAILS)


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("6 * 7", 42),
        ("8 / 4", 2),
        ("8 // 3", 2),
        ("8 % 3", 2),
        ("2 ** 3", 8),
    ],
)
def test_backup_expression_supports_common_arithmetic(expression, expected):
    _, plan = product_plan()
    operators = Operators(plan)

    assert operators.evaluate_expression(expression) == expected


@pytest.mark.parametrize(
    "expression",
    [
        "10 ** 1000000000",
        "10 ** op_data.inventory_count('赤金')",
        "(10 ** 64) ** 64",
        "'x' * 1000000000",
        "room_1_1 * 1000000000",
    ],
)
def test_backup_expression_rejects_unbounded_arithmetic(expression):
    _, plan = product_plan()
    operators = Operators(plan)

    assert operators.evaluate_expression(expression) is None


def test_batch_surveys_every_station_before_spending_drones():
    tasks = [
        SchedulerTask(
            task_type=TaskTypes.SWITCH_PRODUCT,
            meta_data=product_task_meta("room_1_2", "gold"),
        ),
        SchedulerTask(
            task_type=TaskTypes.SWITCH_PRODUCT,
            meta_data=product_task_meta("room_2_2", "exp3"),
        ),
        SchedulerTask(
            task_type=TaskTypes.SWITCH_PRODUCT,
            meta_data=product_task_meta("room_1_1", "orundum"),
        ),
    ]
    events = []
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.tasks = list(tasks)
    solver.recog = SimpleNamespace(update=MagicMock())
    solver.sleep = MagicMock()

    manufacture_observations = {
        "room_1_2": {
            "room": "room_1_2",
            "facility": "manufacture",
            "target_product": "gold",
            "needs_switch": True,
            "drone_count": 4,
            "wait_seconds": 150,
            "available_drones": 20,
        },
        "room_2_2": {
            "room": "room_2_2",
            "facility": "manufacture",
            "target_product": "exp3",
            "needs_switch": True,
            "drone_count": 3,
            "wait_seconds": 20,
            "available_drones": 20,
        },
    }

    def survey_manufacture(room, target):
        events.append(("survey", room))
        return manufacture_observations[room]

    solver._survey_manufacture_switch = MagicMock(side_effect=survey_manufacture)
    solver._survey_trade_switch = MagicMock(
        side_effect=lambda room, target: (
            events.append(("survey", room))
            or {
                "room": room,
                "facility": "trade",
                "target_product": target,
                "needs_switch": True,
            }
        )
    )
    solver._execute_manufacture_acceleration = MagicMock(
        side_effect=lambda item: events.append(("accelerate", item["room"])) or 10
    )
    solver._change_manufacture_product = MagicMock(
        side_effect=lambda item: events.append(("change", item["room"]))
    )
    solver._change_trade_product = MagicMock(
        side_effect=lambda item: events.append(("change", item["room"]))
    )

    solver.switch_base_products(tasks)

    assert events[:3] == [
        ("survey", "room_1_2"),
        ("survey", "room_2_2"),
        ("survey", "room_1_1"),
    ]
    assert events[3:] == [
        ("change", "room_1_1"),
        ("accelerate", "room_2_2"),
        ("change", "room_2_2"),
        ("accelerate", "room_1_2"),
        ("change", "room_1_2"),
    ]
    assert solver.tasks == []


def test_batch_with_insufficient_drones_does_not_accelerate_any_station():
    tasks = [
        SchedulerTask(
            task_type=TaskTypes.SWITCH_PRODUCT,
            meta_data=product_task_meta("room_1_2", "gold"),
        ),
        SchedulerTask(
            task_type=TaskTypes.SWITCH_PRODUCT,
            meta_data=product_task_meta("room_2_2", "exp3"),
        ),
    ]
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.tasks = list(tasks)
    solver._survey_manufacture_switch = MagicMock(
        side_effect=cycle(
            [
                {
                    "room": "room_1_2",
                    "facility": "manufacture",
                    "target_product": "gold",
                    "needs_switch": True,
                    "drone_count": 4,
                    "wait_seconds": 100,
                    "available_drones": 6,
                },
                {
                    "room": "room_2_2",
                    "facility": "manufacture",
                    "target_product": "exp3",
                    "needs_switch": True,
                    "drone_count": 3,
                    "wait_seconds": 50,
                    "available_drones": 6,
                },
            ]
        )
    )
    solver._execute_manufacture_acceleration = MagicMock()
    solver._change_manufacture_product = MagicMock()

    with pytest.raises(base.ProductSwitchDeferred):
        solver.switch_base_products(tasks)

    assert solver._survey_manufacture_switch.call_count == 4
    solver._execute_manufacture_acceleration.assert_not_called()
    solver._change_manufacture_product.assert_not_called()
    assert solver.tasks == tasks


def test_insufficient_manufacture_drones_do_not_block_direct_trade_switch():
    manufacture_task = SchedulerTask(
        task_type=TaskTypes.SWITCH_PRODUCT,
        meta_data=product_task_meta("room_1_2", "gold"),
    )
    trade_task = SchedulerTask(
        task_type=TaskTypes.SWITCH_PRODUCT,
        meta_data=product_task_meta("room_1_1", "orundum"),
    )
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.tasks = [manufacture_task, trade_task]
    solver._survey_manufacture_switch = MagicMock(
        return_value={
            "room": "room_1_2",
            "facility": "manufacture",
            "target_product": "gold",
            "needs_switch": True,
            "drone_count": 7,
            "wait_seconds": 50,
            "available_drones": 6,
        }
    )
    trade_observation = {
        "room": "room_1_1",
        "facility": "trade",
        "target_product": "orundum",
        "needs_switch": True,
    }
    solver._survey_trade_switch = MagicMock(return_value=trade_observation)
    solver._change_trade_product = MagicMock()
    solver._execute_manufacture_acceleration = MagicMock()

    with pytest.raises(base.ProductSwitchDeferred):
        solver.switch_base_products([manufacture_task, trade_task])

    solver._change_trade_product.assert_called_once_with(trade_observation)
    solver._execute_manufacture_acceleration.assert_not_called()
    assert solver.tasks == [manufacture_task]


def test_shift_waits_before_any_switch_when_drones_are_insufficient(monkeypatch):
    monkeypatch.setattr(config, "conf", config.Conf(product_switching={"enable": True}))
    manufacture_task = SchedulerTask(
        task_type=TaskTypes.SWITCH_PRODUCT,
        meta_data=product_task_meta("room_1_2", "gold"),
    )
    trade_task = SchedulerTask(
        task_type=TaskTypes.SWITCH_PRODUCT,
        meta_data=product_task_meta("room_1_1", "orundum"),
    )
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = SimpleNamespace()
    solver.tasks = [manufacture_task, trade_task]
    solver._survey_manufacture_switch = MagicMock(
        return_value={
            "room": "room_1_2",
            "facility": "manufacture",
            "target_product": "gold",
            "current_product": "exp3",
            "needs_switch": True,
            "drone_count": 8,
            "available_drones": 3,
            "current_remaining": 1500,
            "production_rate": 2.0,
            "observed_at": datetime.now(),
        }
    )
    solver._survey_trade_switch = MagicMock(
        return_value={
            "room": "room_1_1",
            "facility": "trade",
            "target_product": "orundum",
            "needs_switch": True,
            "switchable": True,
        }
    )
    solver._change_trade_product = MagicMock()
    solver._change_manufacture_product = MagicMock()
    solver._execute_manufacture_acceleration = MagicMock()

    with pytest.raises(base.ProductSwitchDeferred) as deferred:
        solver.switch_base_products(
            [manufacture_task, trade_task], before_arrangement=True
        )

    assert deferred.value.ready_at > datetime.now()
    solver._change_trade_product.assert_not_called()
    solver._change_manufacture_product.assert_not_called()
    solver._execute_manufacture_acceleration.assert_not_called()


@pytest.mark.parametrize("recovered", [False, True])
def test_shift_enters_early_and_rechecks_drones(monkeypatch, recovered):
    monkeypatch.setattr(config, "conf", config.Conf(product_switching={"enable": True}))
    task = SchedulerTask(
        task_type=TaskTypes.SWITCH_PRODUCT,
        meta_data=product_task_meta("room_1_2", "gold"),
    )
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = SimpleNamespace()
    solver.tasks = [task]
    first = {
        "room": "room_1_2",
        "facility": "manufacture",
        "target_product": "gold",
        "current_product": "orirock",
        "needs_switch": True,
        "drone_count": 2,
        "available_drones": 1,
        "current_remaining": 360,
        "production_rate": 1.0,
        "observed_at": datetime.now(),
        "wait_seconds": 0,
    }
    second = {**first, "available_drones": 2 if recovered else 1}
    solver._survey_manufacture_switch = MagicMock(side_effect=[first, second])
    solver._execute_manufacture_acceleration = MagicMock(return_value=0)
    solver._change_manufacture_product = MagicMock()
    solver.sleep = MagicMock()
    solver.recog = SimpleNamespace(update=MagicMock())

    if recovered:
        solver.switch_base_products([task], before_arrangement=True)
        solver._execute_manufacture_acceleration.assert_called_once_with(second)
        solver._change_manufacture_product.assert_called_once_with(second)
        assert solver.tasks == []
    else:
        with pytest.raises(base.ProductSwitchDeferred) as deferred:
            solver.switch_base_products([task], before_arrangement=True)
        assert deferred.value.ready_at == first["observed_at"] + timedelta(seconds=31)
        solver._execute_manufacture_acceleration.assert_not_called()
        solver._change_manufacture_product.assert_not_called()
        assert solver.tasks == [task]
    assert solver._survey_manufacture_switch.call_count == 2
    solver.sleep.assert_not_called()


def test_shift_keeps_trade_product_if_manufacture_completion_is_unconfirmed(
    monkeypatch,
):
    monkeypatch.setattr(config, "conf", config.Conf(product_switching={"enable": True}))
    manufacture_task = SchedulerTask(
        task_type=TaskTypes.SWITCH_PRODUCT,
        meta_data=product_task_meta("room_1_2", "gold"),
    )
    trade_task = SchedulerTask(
        task_type=TaskTypes.SWITCH_PRODUCT,
        meta_data=product_task_meta("room_1_1", "orundum"),
    )
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = SimpleNamespace()
    solver.tasks = [manufacture_task, trade_task]
    solver._survey_manufacture_switch = MagicMock(
        return_value={
            "room": "room_1_2",
            "facility": "manufacture",
            "target_product": "gold",
            "needs_switch": True,
            "drone_count": 1,
            "wait_seconds": 0,
            "available_drones": 10,
        }
    )
    solver._survey_trade_switch = MagicMock(
        return_value={
            "room": "room_1_1",
            "facility": "trade",
            "target_product": "orundum",
            "needs_switch": True,
        }
    )
    solver._execute_manufacture_acceleration = MagicMock(return_value=0)
    # 测试模式在切换确认页复核；延期须保留整批任务并阻止后续贸易站切换。
    solver._change_manufacture_product = MagicMock(
        side_effect=base.ProductSwitchDeferred("当前一份尚未完成")
    )
    solver._change_trade_product = MagicMock()
    solver.sleep = MagicMock()
    solver.recog = SimpleNamespace(update=MagicMock())

    with pytest.raises(base.ProductSwitchDeferred):
        solver.switch_base_products(
            [manufacture_task, trade_task], before_arrangement=True
        )

    solver._change_manufacture_product.assert_called_once_with(
        solver._survey_manufacture_switch.return_value
    )
    solver._change_trade_product.assert_not_called()
    assert solver.tasks == [manufacture_task, trade_task]


@pytest.mark.parametrize("timing_observed", [False, True])
def test_manufacture_deferral_uses_observed_deadline_without_blocking_trade(
    timing_observed,
):
    manufacture_task = SchedulerTask(
        task_type=TaskTypes.SWITCH_PRODUCT,
        meta_data=product_task_meta("room_1_2", "gold"),
    )
    trade_task = SchedulerTask(
        task_type=TaskTypes.SWITCH_PRODUCT,
        meta_data=product_task_meta("room_1_1", "orundum"),
    )
    original_time = manufacture_task.time
    observed_at = datetime.now()
    observation = {
        "room": "room_1_2",
        "facility": "manufacture",
        "current_product": "orirock",
        "target_product": "gold",
        "needs_switch": True,
        "natural_only": True,
        "current_remaining": 600,
        "production_rate": 2.0,
        "production_rate_observed": timing_observed,
        "observed_at": observed_at,
        "available_drones": 0,
        "drone_count": 0,
    }
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.tasks = [manufacture_task, trade_task]
    solver._survey_manufacture_switch = MagicMock(return_value=observation)
    solver._survey_trade_switch = MagicMock(
        return_value={
            "room": "room_1_1",
            "facility": "trade",
            "target_product": "orundum",
            "needs_switch": True,
        }
    )
    solver._change_trade_product = MagicMock()
    solver._execute_manufacture_acceleration = MagicMock()
    solver._change_manufacture_product = MagicMock()
    solver.sleep = MagicMock()

    if timing_observed:
        solver.switch_base_products([manufacture_task, trade_task])
        assert solver.tasks == []
        assert manufacture_task.time == original_time
        solver._change_manufacture_product.assert_called_once_with(observation)
        solver._change_trade_product.assert_called_once()
        solver._execute_manufacture_acceleration.assert_not_called()
        return

    deadlines = []
    for pending in ([manufacture_task, trade_task], [manufacture_task]):
        with pytest.raises(base.ProductSwitchDeferred) as deferred:
            solver.switch_base_products(pending)
        deadlines.append(deferred.value.ready_at)

    expected = observed_at + timedelta(seconds=299) if timing_observed else None
    assert deadlines == [expected, expected]
    assert solver.tasks == [manufacture_task]
    assert manufacture_task.time == original_time
    solver._change_trade_product.assert_called_once()
    solver._execute_manufacture_acceleration.assert_not_called()
    solver._change_manufacture_product.assert_not_called()
    solver.sleep.assert_not_called()

    observation["current_remaining"] = 0
    solver.switch_base_products([manufacture_task])
    solver._change_manufacture_product.assert_called_once_with(observation)
    assert solver.tasks == []


@pytest.mark.parametrize("before_arrangement", [False, True])
@pytest.mark.parametrize("timing_observed", [False, True])
def test_product_retry_after_unit_rollover_retains_original_boundary(
    before_arrangement, timing_observed
):
    task = SchedulerTask(
        task_type=TaskTypes.SWITCH_PRODUCT,
        meta_data=product_task_meta("room_1_2", "gold"),
    )
    owner = (
        SchedulerTask(
            task_type=TaskTypes.SHIFT_OFF, task_plan={"room_1_2": ["Current"]}
        )
        if before_arrangement
        else task
    )
    original_time = owner.time
    first = {
        "room": "room_1_2",
        "facility": "manufacture",
        "current_product": "orirock",
        "target_product": "gold",
        "needs_switch": True,
        "natural_only": True,
        "total_seconds": 4200,
        "current_remaining": 600,
        "production_rate": 2.0,
        "production_rate_observed": timing_observed,
        "observed_at": datetime.now(),
        "available_drones": 0,
        "drone_count": 0,
    }
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.tasks = [owner]
    solver.task = owner
    solver._survey_manufacture_switch = MagicMock(return_value=first)
    solver._change_manufacture_product = MagicMock(
        wraps=solver._change_manufacture_product
    )
    solver._open_manufacture_product_detail = MagicMock()
    solver.read_manufacture_product = MagicMock(side_effect=["orirock", "gold"])
    solver._cache_facility_state = MagicMock()
    solver._manufacture_is_idle = MagicMock(return_value=False)
    solver._read_manufacture_speed = MagicMock(
        side_effect=base.RecognizeError("生产力不明")
    )
    solver._tap_drone_accelerate = MagicMock()
    solver._read_manufacture_total_seconds = MagicMock(return_value=3597)
    solver._tap_product_point = MagicMock()
    solver._select_manufacture_product = MagicMock()
    solver.recog = SimpleNamespace(update=MagicMock())
    solver._execute_manufacture_acceleration = MagicMock()
    solver.sleep = MagicMock()
    if timing_observed:
        solver._change_manufacture_product.side_effect = base.MowerExit()
        interruption = base.MowerExit
    else:
        interruption = base.ProductSwitchDeferred
    with pytest.raises(interruption):
        solver.switch_base_products([task], before_arrangement=before_arrangement)
    if timing_observed:
        solver._change_manufacture_product.side_effect = None
        solver._change_manufacture_product.reset_mock()

    restored = pickle.loads(pickle.dumps(owner))
    solver.tasks = [restored]
    solver.task = restored
    solver._survey_manufacture_switch.return_value = {
        **first,
        "total_seconds": 3598,
        "current_remaining": 3598,
        "observed_at": datetime.now(),
    }
    resumed_product = (
        SchedulerTask(task_type=TaskTypes.SWITCH_PRODUCT, meta_data=task.meta_data)
        if before_arrangement
        else restored
    )
    solver.switch_base_products(
        [resumed_product], before_arrangement=before_arrangement
    )

    solver._change_manufacture_product.assert_called_once()
    solver._select_manufacture_product.assert_called_once()
    solver._execute_manufacture_acceleration.assert_not_called()
    solver._read_manufacture_speed.assert_not_called()
    solver.sleep.assert_not_called()
    assert restored.time == original_time
    assert solver.tasks == ([restored] if before_arrangement else [])
    assert restored.product_switch_progress == {}


@pytest.mark.parametrize("buffer_seconds", [5, 10, 60])
def test_completed_product_confirmation_keeps_absolute_buffer_after_restart(
    monkeypatch, buffer_seconds
):
    now = [datetime(2026, 10, 27, 10)]

    class Clock(datetime):
        @classmethod
        def now(cls):
            return now[0]

    monkeypatch.setattr(base, "datetime", Clock)
    config.conf.product_switching.waiting_seconds = buffer_seconds
    task = SchedulerTask(task_type=TaskTypes.SWITCH_PRODUCT, meta_data="room_1_2,gold")
    task.product_switch_progress = {"room_1_2": {"boundary_total": 3600}}
    observation = {
        "room": "room_1_2",
        "current_product": "orirock",
        "target_product": "gold",
        "total_seconds": 3590,
        "current_remaining": 0,
        "production_rate_observed": False,
        "switch_progress": task.product_switch_progress["room_1_2"],
    }
    solver = object.__new__(base.BaseSchedulerSolver)
    solver._open_manufacture_product_detail = MagicMock()
    solver._cache_facility_state = MagicMock()
    solver._manufacture_is_idle = MagicMock(return_value=False)
    solver._tap_drone_accelerate = MagicMock()
    solver._tap_product_point = MagicMock()
    solver._read_manufacture_total_seconds = MagicMock(return_value=3590)
    solver._read_manufacture_speed = MagicMock(
        side_effect=base.RecognizeError("生产力不明")
    )
    solver._select_manufacture_product = MagicMock()
    solver.read_manufacture_product = MagicMock(
        side_effect=lambda: (
            "gold" if solver._select_manufacture_product.called else "orirock"
        )
    )
    solver.recog = SimpleNamespace(update=MagicMock())
    expected = now[0] + timedelta(seconds=buffer_seconds - 3)
    for elapsed in (0, 1):
        now[0] = datetime(2026, 10, 27, 10) + timedelta(seconds=elapsed)
        task = pickle.loads(pickle.dumps(task))
        observation["switch_progress"] = task.product_switch_progress["room_1_2"]
        with pytest.raises(base.ProductSwitchDeferred) as deferred:
            solver._change_manufacture_product(observation)
        assert deferred.value.ready_at == expected
        assert deferred.value.log_reason == "confirmation"
    now[0] = expected
    solver._change_manufacture_product(observation)

    solver._select_manufacture_product.assert_called_once_with(
        "gold",
        confirm_after=datetime(2026, 10, 27, 10) + timedelta(seconds=buffer_seconds),
    )
    solver._read_manufacture_speed.assert_not_called()


def test_completed_room_stays_finished_after_later_room_failure_and_restart():
    tasks = [
        SchedulerTask(
            task_type=TaskTypes.SWITCH_PRODUCT,
            meta_data=product_task_meta(room, "exp3"),
        )
        for room in ("room_1_2", "room_2_2")
    ]
    first_task, second_task = tasks
    solver = acceleration_solver(available_drones=100, current_total=3780)
    solver.tasks = tasks
    solver._survey_manufacture_switch = MagicMock(
        side_effect=lambda room, target: {
            "room": room,
            "facility": "manufacture",
            "current_product": "gold",
            "target_product": target,
            "needs_switch": True,
            "total_seconds": 3780,
            "current_remaining": 180,
            "production_rate": 1.0,
            "observed_at": datetime.now(),
            "available_drones": 100,
            "drone_count": 1,
            "wait_seconds": 0,
        }
    )
    execute = solver._execute_manufacture_acceleration

    def execute_first_only(observation):
        if observation["room"] == "room_2_2":
            raise base.RecognizeError("后站识别失败")
        return execute(observation)

    solver._execute_manufacture_acceleration = MagicMock(side_effect=execute_first_only)
    solver._change_manufacture_product = MagicMock()
    with pytest.raises(base.ProductSwitchFailed) as failed:
        solver.switch_base_products(tasks)
    assert failed.value.rooms == ("room_2_2",)
    assert first_task.product_switch_progress == {}
    assert solver.tasks == [second_task]

    restored = pickle.loads(pickle.dumps(solver.tasks))
    solver.tasks = restored
    survey = solver._survey_manufacture_switch.side_effect
    solver._survey_manufacture_switch.side_effect = lambda room, target: {
        **survey(room, target),
        **(
            {"total_seconds": 3590, "current_remaining": 3590}
            if room == "room_1_2"
            else {}
        ),
    }
    solver._execute_manufacture_acceleration = MagicMock(side_effect=execute)
    solver.switch_base_products(restored)

    solver._execute_manufacture_acceleration.assert_called_once()
    assert (
        solver._execute_manufacture_acceleration.call_args.args[0]["room"] == "room_2_2"
    )
    assert solver._confirm_drone_count.call_count == 2
    assert solver._change_manufacture_product.call_count == 2
    assert solver.tasks == []


def test_direct_switch_on_insufficient_drones_requires_explicit_option(monkeypatch):
    monkeypatch.setattr(config, "conf", config.Conf(product_switching={"enable": True}))
    config.conf.product_switching.direct_when_drones_insufficient = True
    task = SchedulerTask(
        task_type=TaskTypes.SWITCH_PRODUCT,
        meta_data=product_task_meta("room_1_2", "gold"),
    )
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = SimpleNamespace()
    solver.tasks = [task]
    observation = {
        "room": "room_1_2",
        "facility": "manufacture",
        "target_product": "gold",
        "needs_switch": True,
        "drone_count": 8,
        "available_drones": 3,
    }
    solver._survey_manufacture_switch = MagicMock(return_value=observation)
    solver._execute_manufacture_acceleration = MagicMock()
    solver._change_manufacture_product = MagicMock()

    solver.switch_base_products([task])

    solver._execute_manufacture_acceleration.assert_not_called()
    solver._change_manufacture_product.assert_called_once_with(observation, direct=True)
    assert solver.tasks == []


def test_direct_option_still_checks_completion_when_drones_are_sufficient(monkeypatch):
    monkeypatch.setattr(config, "conf", config.Conf(product_switching={"enable": True}))
    config.conf.product_switching.direct_when_drones_insufficient = True
    task = SchedulerTask(
        task_type=TaskTypes.SWITCH_PRODUCT,
        meta_data=product_task_meta("room_1_2", "gold"),
    )
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = SimpleNamespace()
    solver.tasks = [task]
    solver._survey_manufacture_switch = MagicMock(
        return_value={
            "room": "room_1_2",
            "facility": "manufacture",
            "target_product": "gold",
            "needs_switch": True,
            "drone_count": 1,
            "wait_seconds": 0,
            "available_drones": 10,
        }
    )
    solver._execute_manufacture_acceleration = MagicMock(return_value=0)
    # 测试模式在切换确认页复核；延期须保留整批任务并阻止后续贸易站切换。
    solver._change_manufacture_product = MagicMock(
        side_effect=base.ProductSwitchDeferred("当前一份尚未完成")
    )
    solver.sleep = MagicMock()
    solver.recog = SimpleNamespace(update=MagicMock())

    with pytest.raises(base.ProductSwitchDeferred):
        solver.switch_base_products([task], before_arrangement=True)

    solver._change_manufacture_product.assert_called_once_with(
        solver._survey_manufacture_switch.return_value
    )
    assert solver.tasks == [task]


def test_orirock_natural_wait_budget_defers_before_any_change(monkeypatch):
    monkeypatch.setattr(config, "conf", config.Conf(product_switching={"enable": True}))
    task = SchedulerTask(
        task_type=TaskTypes.SWITCH_PRODUCT,
        meta_data=product_task_meta("room_1_2", "gold"),
    )
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = SimpleNamespace()
    solver.tasks = [task]
    solver._survey_manufacture_switch = MagicMock(
        return_value={
            "room": "room_1_2",
            "facility": "manufacture",
            "current_product": "orirock",
            "target_product": "gold",
            "needs_switch": True,
            "natural_only": True,
            "current_remaining": 30 * 60,
            "total_seconds": 90 * 60,
            "production_rate": 1.5,
            "observed_at": datetime.now(),
            "available_drones": 100,
            "drone_count": 0,
        }
    )
    solver._execute_manufacture_acceleration = MagicMock()
    solver._change_manufacture_product = MagicMock()

    deadline = SchedulerTask(
        time=datetime.now() + timedelta(minutes=10),
        task_type=TaskTypes.RUN_ORDER,
        meta_data="room_1_1",
    )
    solver.tasks.append(deadline)
    with pytest.raises(base.ProductSwitchPriorityDeferred):
        solver.switch_base_products([task], before_arrangement=True)

    assert task.product_switch_budget_seconds == 1322
    solver._execute_manufacture_acceleration.assert_not_called()
    solver._change_manufacture_product.assert_not_called()
    assert solver.tasks == [task, deadline]


def test_orirock_natural_wait_only_enters_for_short_confirmation(monkeypatch):
    monkeypatch.setattr(config, "conf", config.Conf(product_switching={"enable": True}))
    task = SchedulerTask(
        task_type=TaskTypes.SWITCH_PRODUCT,
        meta_data=product_task_meta("room_1_2", "gold"),
    )
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = SimpleNamespace()
    solver.tasks = [task]
    observation = {
        "room": "room_1_2",
        "facility": "manufacture",
        "current_product": "orirock",
        "target_product": "gold",
        "needs_switch": True,
        "natural_only": True,
        "current_remaining": 1,
        "total_seconds": 3601,
        "production_rate": 1.0,
        "observed_at": datetime.now(),
        "available_drones": 0,
        "drone_count": 0,
    }
    solver._survey_manufacture_switch = MagicMock(return_value=observation)
    solver._execute_manufacture_acceleration = MagicMock()
    solver._open_manufacture_product_detail = MagicMock()
    solver.read_manufacture_product = MagicMock(side_effect=["orirock", "gold"])
    solver._cache_facility_state = MagicMock()
    solver._manufacture_is_idle = MagicMock(return_value=False)
    solver._read_manufacture_speed = MagicMock(return_value=1.0)
    solver._tap_drone_accelerate = MagicMock()
    solver._read_manufacture_total_seconds = MagicMock(return_value=3601)
    solver._tap_product_point = MagicMock()
    solver._select_manufacture_product = MagicMock()
    solver.recog = SimpleNamespace(update=MagicMock())
    solver.sleep = MagicMock()

    solver.switch_base_products([task], before_arrangement=True)

    solver.sleep.assert_not_called()
    confirm_after = solver._select_manufacture_product.call_args.kwargs["confirm_after"]
    assert 2 <= (confirm_after - datetime.now()).total_seconds() <= 3
    solver._select_manufacture_product.assert_called_once_with(
        "gold", confirm_after=confirm_after
    )
    solver._execute_manufacture_acceleration.assert_not_called()
    assert solver.tasks == []


def test_orirock_is_not_switched_if_current_unit_has_not_finished(monkeypatch):
    monkeypatch.setattr(config, "conf", config.Conf(product_switching={"enable": True}))
    task = SchedulerTask(
        task_type=TaskTypes.SWITCH_PRODUCT,
        meta_data=product_task_meta("room_1_2", "gold"),
    )
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = SimpleNamespace()
    solver.tasks = [task]
    solver._survey_manufacture_switch = MagicMock(
        return_value={
            "room": "room_1_2",
            "facility": "manufacture",
            "current_product": "orirock",
            "target_product": "gold",
            "needs_switch": True,
            "natural_only": True,
            "current_remaining": 0,
            "total_seconds": 60 * 60,
            "production_rate": 1.0,
            "available_drones": 0,
            "drone_count": 0,
        }
    )
    # 测试模式在切换确认页复核；延期须保留整批任务并阻止后续贸易站切换。
    solver._change_manufacture_product = MagicMock(
        side_effect=base.ProductSwitchDeferred("当前一份尚未完成")
    )
    solver.sleep = MagicMock()

    with pytest.raises(base.ProductSwitchDeferred):
        solver.switch_base_products([task], before_arrangement=True)

    solver._change_manufacture_product.assert_called_once_with(
        solver._survey_manufacture_switch.return_value
    )
    solver.sleep.assert_not_called()
    assert solver.tasks == [task]


@pytest.mark.parametrize(
    "current_total, wait_seconds", [(3601, 3), (3600, 2), (3599, 2)]
)
def test_orirock_confirmation_waits_for_original_unit_boundary(
    monkeypatch, current_total, wait_seconds
):
    monkeypatch.setattr(config, "conf", config.Conf(product_switching={"enable": True}))
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.op_data = SimpleNamespace()
    solver._open_manufacture_product_detail = MagicMock()
    solver.read_manufacture_product = MagicMock(side_effect=["orirock", "gold"])
    solver._cache_facility_state = MagicMock()
    solver._manufacture_is_idle = MagicMock(return_value=False)
    solver._read_manufacture_speed = MagicMock(return_value=1.0)
    solver._tap_drone_accelerate = MagicMock()
    solver._tap_product_point = MagicMock()
    solver._read_manufacture_total_seconds = MagicMock(return_value=current_total)
    solver._select_manufacture_product = MagicMock()
    solver.recog = SimpleNamespace(update=MagicMock())
    observation = {
        "room": "room_1_2",
        "current_product": "orirock",
        "target_product": "gold",
        "total_seconds": 4200,
        "current_remaining": 600,
    }
    before = datetime.now()

    solver._change_manufacture_product(observation)

    deadline = solver._select_manufacture_product.call_args.kwargs["confirm_after"]
    assert before + timedelta(seconds=wait_seconds) <= deadline
    assert deadline <= datetime.now() + timedelta(seconds=wait_seconds)
    solver._select_manufacture_product.assert_called_once_with(
        "gold", confirm_after=deadline
    )


def test_trade_only_batch_never_enters_manufacture_drone_flow():
    task = SchedulerTask(
        task_type=TaskTypes.SWITCH_PRODUCT,
        meta_data=product_task_meta("room_1_1", "orundum"),
    )
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.tasks = [task]
    solver._survey_trade_switch = MagicMock(
        return_value={
            "room": "room_1_1",
            "facility": "trade",
            "target_product": "orundum",
            "needs_switch": True,
        }
    )
    solver._survey_manufacture_switch = MagicMock()
    solver._execute_manufacture_acceleration = MagicMock()
    solver._change_manufacture_product = MagicMock()
    solver._change_trade_product = MagicMock()

    solver.switch_base_products([task])

    solver._survey_manufacture_switch.assert_not_called()
    solver._execute_manufacture_acceleration.assert_not_called()
    solver._change_manufacture_product.assert_not_called()
    solver._change_trade_product.assert_called_once()
    assert solver.tasks == []


def test_mixed_batch_accelerates_manufacture_and_switches_both_facilities(
    monkeypatch,
):
    manufacture_task = SchedulerTask(
        task_type=TaskTypes.SWITCH_PRODUCT,
        meta_data=product_task_meta("room_1_2", "exp3"),
    )
    trade_task = SchedulerTask(
        task_type=TaskTypes.SWITCH_PRODUCT,
        meta_data=product_task_meta("room_1_1", "orundum"),
    )
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.tasks = [manufacture_task, trade_task]
    solver.recog = SimpleNamespace(update=MagicMock())
    solver.sleep = MagicMock()
    manufacture_observation = {
        "room": "room_1_2",
        "facility": "manufacture",
        "target_product": "exp3",
        "needs_switch": True,
        "drone_count": 2,
        "wait_seconds": 90,
        "available_drones": 10,
    }
    trade_observation = {
        "room": "room_1_1",
        "facility": "trade",
        "target_product": "orundum",
        "needs_switch": True,
    }
    solver._survey_manufacture_switch = MagicMock(return_value=manufacture_observation)
    solver._survey_trade_switch = MagicMock(return_value=trade_observation)
    solver._execute_manufacture_acceleration = MagicMock(return_value=30)
    solver._change_manufacture_product = MagicMock()
    solver._change_trade_product = MagicMock()
    monkeypatch.setattr(config, "conf", config.Conf(product_switching={"enable": True}))
    config.conf.product_switching.waiting_seconds = 5

    solver.switch_base_products([manufacture_task, trade_task])

    solver._execute_manufacture_acceleration.assert_called_once_with(
        manufacture_observation
    )
    solver._change_manufacture_product.assert_called_once_with(manufacture_observation)
    solver._change_trade_product.assert_called_once_with(trade_observation)
    # The remaining-unit deadline is handled inside product confirmation.
    solver.sleep.assert_not_called()
    assert solver.tasks == []


def test_non_grandet_batch_switches_immediately_without_buffer(monkeypatch):
    task = SchedulerTask(
        task_type=TaskTypes.SWITCH_PRODUCT,
        meta_data=product_task_meta("room_1_2", "exp3"),
    )
    observation = {
        "room": "room_1_2",
        "facility": "manufacture",
        "target_product": "exp3",
        "needs_switch": True,
        "drone_count": 1,
        "wait_seconds": 0,
        "available_drones": 10,
    }
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.tasks = [task]
    solver.recog = SimpleNamespace(update=MagicMock())
    solver.sleep = MagicMock()
    solver._survey_manufacture_switch = MagicMock(return_value=observation)
    solver._execute_manufacture_acceleration = MagicMock(return_value=0)
    solver._change_manufacture_product = MagicMock()
    monkeypatch.setattr(config, "conf", config.Conf(product_switching={"enable": True}))
    config.conf.product_switching.grandet_mode = False

    solver.switch_base_products([task])

    solver.sleep.assert_not_called()
    solver.recog.update.assert_not_called()
    solver._change_manufacture_product.assert_called_once_with(observation)
    assert solver.tasks == []


def test_trade_verification_failure_keeps_batch_tasks():
    task = SchedulerTask(
        task_type=TaskTypes.SWITCH_PRODUCT,
        meta_data=product_task_meta("room_1_1", "orundum"),
    )
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.tasks = [task]
    solver._survey_trade_switch = MagicMock(
        return_value={
            "room": "room_1_1",
            "facility": "trade",
            "target_product": "orundum",
            "needs_switch": True,
        }
    )
    solver._change_trade_product = MagicMock(
        side_effect=base.RecognizeError("订单切换校验失败")
    )

    with pytest.raises(base.ProductSwitchFailed):
        solver.switch_base_products([task])

    assert solver.tasks == [task]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("龙门商法", ("lmd", True)),
        ("开采协力", ("orundum", True)),
        ("贸易站3级后可切换", ("lmd", False)),
    ],
)
def test_trade_product_is_read_from_order_list_card(text, expected):
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.recog = SimpleNamespace(w=1920, h=1080)
    solver._product_ocr_text = MagicMock(return_value=text)

    assert solver._read_trade_product_card() == expected
    solver._product_ocr_text.assert_called_once_with(((1400, 840), (1810, 1040)))


def test_locked_trade_survey_only_caches_fixed_lmd_order():
    solver = object.__new__(base.BaseSchedulerSolver)
    solver._open_trade_product_detail = MagicMock()
    solver._read_trade_product_card = MagicMock(return_value=("lmd", False))
    solver._tap_product_point = MagicMock()
    solver._cache_facility_state = MagicMock()

    observation = solver._survey_trade_switch("room_1_1", "lmd")

    assert observation == {
        "room": "room_1_1",
        "facility": "trade",
        "target_product": "lmd",
        "current_product": "lmd",
        "needs_switch": False,
        "switchable": False,
    }
    solver._cache_facility_state.assert_called_once_with("room_1_1", "trade", "lmd")
    solver._tap_product_point.assert_not_called()


@pytest.mark.parametrize("before_arrangement", [False, True])
def test_locked_trade_with_incompatible_target_stops_without_rescheduling(
    monkeypatch,
    before_arrangement,
):
    task = SchedulerTask(
        task_type=TaskTypes.SWITCH_PRODUCT,
        meta_data=product_task_meta("room_1_1", "orundum"),
    )
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.tasks = [task]
    solver.translate_room = MagicMock(return_value="B101")
    solver._survey_trade_switch = MagicMock(
        return_value={
            "room": "room_1_1",
            "facility": "trade",
            "target_product": "orundum",
            "current_product": "lmd",
            "needs_switch": True,
            "switchable": False,
        }
    )
    solver._change_trade_product = MagicMock()
    report = MagicMock()
    monkeypatch.setattr(base.logger, "error", report)

    original_time = task.time
    with pytest.raises(base.ProductSwitchFailed, match="3级.*排班表"):
        solver.switch_base_products([task], before_arrangement=before_arrangement)

    solver._change_trade_product.assert_not_called()
    assert solver.tasks == [task]
    assert task.time == original_time
    report.assert_called_once()
    assert "排班表" in report.call_args.args[0]


def test_locked_trade_reports_error_before_any_batch_changes(monkeypatch):
    locked_task = SchedulerTask(
        task_type=TaskTypes.SWITCH_PRODUCT,
        meta_data=product_task_meta("room_1_1", "orundum"),
    )
    trade_task = SchedulerTask(
        task_type=TaskTypes.SWITCH_PRODUCT,
        meta_data=product_task_meta("room_2_1", "orundum"),
    )
    manufacture_task = SchedulerTask(
        task_type=TaskTypes.SWITCH_PRODUCT,
        meta_data=product_task_meta("room_1_2", "exp3"),
    )
    locked_observation = {
        "room": "room_1_1",
        "facility": "trade",
        "target_product": "orundum",
        "current_product": "lmd",
        "needs_switch": True,
        "switchable": False,
    }
    trade_observation = {
        "room": "room_2_1",
        "facility": "trade",
        "target_product": "orundum",
        "current_product": "lmd",
        "needs_switch": True,
        "switchable": True,
    }
    manufacture_observation = {
        "room": "room_1_2",
        "facility": "manufacture",
        "target_product": "exp3",
        "needs_switch": True,
        "drone_count": 2,
        "wait_seconds": 0,
        "available_drones": 10,
    }
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.tasks = [locked_task, trade_task, manufacture_task]
    solver.translate_room = MagicMock(return_value="B101")
    solver.recog = SimpleNamespace(update=MagicMock())
    solver.sleep = MagicMock()
    solver._survey_trade_switch = MagicMock(
        side_effect=[locked_observation, trade_observation]
    )
    solver._survey_manufacture_switch = MagicMock(return_value=manufacture_observation)
    solver._change_trade_product = MagicMock()
    solver._execute_manufacture_acceleration = MagicMock(return_value=0)
    solver._change_manufacture_product = MagicMock()
    monkeypatch.setattr(config, "conf", config.Conf(product_switching={"enable": True}))
    config.conf.product_switching.grandet_mode = False

    original_times = [task.time for task in solver.tasks]
    with pytest.raises(base.ProductSwitchFailed, match="3级.*排班表"):
        solver.switch_base_products([locked_task, trade_task, manufacture_task])

    solver._change_trade_product.assert_not_called()
    solver._execute_manufacture_acceleration.assert_not_called()
    solver._change_manufacture_product.assert_not_called()
    assert solver.tasks == [locked_task, trade_task, manufacture_task]
    assert [task.time for task in solver.tasks] == original_times


def test_trade_lock_observed_at_execution_stops_before_selector_input(monkeypatch):
    solver = object.__new__(base.BaseSchedulerSolver)
    solver._open_trade_product_detail = MagicMock()
    solver._read_trade_product_card = MagicMock(return_value=("lmd", False))
    solver._cache_facility_state = MagicMock()
    solver._tap_product_point = MagicMock()
    solver.translate_room = MagicMock(return_value="B101")
    report = MagicMock()
    monkeypatch.setattr(base.logger, "error", report)
    with pytest.raises(base.ProductSwitchFailed, match="3级.*排班表"):
        solver._change_trade_product({"room": "room_1_1", "target_product": "orundum"})
    solver._tap_product_point.assert_not_called()
    report.assert_called_once()


def test_trade_switch_opens_selector_only_when_needed_and_verifies_card():
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.recog = SimpleNamespace(update=MagicMock())
    solver._open_trade_product_detail = MagicMock()
    solver._tap_product_point = MagicMock()
    solver._wait_product_resource = MagicMock()
    solver._read_trade_product_card = MagicMock(
        side_effect=[("lmd", True), ("orundum", True)]
    )
    solver._cache_facility_state = MagicMock()

    solver._change_trade_product(
        {
            "room": "room_1_1",
            "target_product": "orundum",
        }
    )

    assert [item.args for item in solver._tap_product_point.call_args_list] == [
        ((1580, 955),),
        ((1140, 530),),
        ((1600, 200),),
    ]
    assert solver._read_trade_product_card.call_count == 2


def test_matching_trade_order_never_opens_strategy_selector():
    solver = object.__new__(base.BaseSchedulerSolver)
    solver._open_trade_product_detail = MagicMock()
    solver._read_trade_product_card = MagicMock(return_value=("lmd", True))
    solver._cache_facility_state = MagicMock()
    solver._tap_product_point = MagicMock()
    solver._wait_product_resource = MagicMock()

    solver._change_trade_product(
        {
            "room": "room_1_1",
            "target_product": "lmd",
        }
    )

    solver._tap_product_point.assert_not_called()
    solver._wait_product_resource.assert_not_called()


def test_stable_shift_never_projects_or_switches_products():
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.tasks = []
    solver.op_data = SimpleNamespace()
    solver._products_after_arrangement = MagicMock()
    solver.switch_base_products = MagicMock()
    task = SchedulerTask(task_type=TaskTypes.SHIFT_OFF, task_plan={"room_1_1": ["红"]})

    solver._switch_products_before_arrangement(task)

    solver._products_after_arrangement.assert_not_called()
    solver.switch_base_products.assert_not_called()


@pytest.mark.parametrize(
    "text, expected",
    [
        ("0", 0),
        ("00", 0),
        ("01", 1),
        ("99", 99),
        ("54", 54),
        ("01N", 1),
        ("01A", 1),
        ("99N", 99),
        ("9x", 9),
        ("生产份数99", 99),
    ],
)
def test_read_manufacture_queue_count(text, expected):
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.recog = SimpleNamespace(w=1920, h=1080)
    solver._product_ocr_text = MagicMock(return_value=text)
    assert solver._read_manufacture_queue_count() == expected
    solver._product_ocr_text.assert_called_once_with(((1280, 450), (1415, 530)))


@pytest.mark.parametrize("text", ["", "N", "OI", "100", "100N"])
def test_read_manufacture_queue_count_rejects_unknown(text):
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.recog = SimpleNamespace(w=1920, h=1080)
    solver._product_ocr_text = MagicMock(return_value=text)
    with pytest.raises(base.RecognizeError, match="生产份数"):
        solver._read_manufacture_queue_count()


@pytest.mark.parametrize("failure", ["missed_max", "unreadable", "uncommitted"])
def test_manufacture_product_change_retries_unverified_queue(failure):
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.recog = SimpleNamespace(update=MagicMock())
    solver.sleep = MagicMock()
    solver._tap_product_point = MagicMock()
    solver._wait_product_resource = MagicMock()
    solver.find = MagicMock(return_value=True)
    readings = {
        "missed_max": [1, 99, 99],
        "unreadable": [base.RecognizeError("未知份数"), 99, 99],
        "uncommitted": [99, 1, 99, 99],
    }
    solver._read_manufacture_queue_count = MagicMock(side_effect=readings[failure])

    solver._select_manufacture_product("gold")

    max_clicks = [
        c for c in solver._tap_product_point.call_args_list if c.args == ((1450, 305),)
    ]
    assert len(max_clicks) == 2
    assert solver._read_manufacture_queue_count.call_count == len(readings[failure])


def test_manufacture_product_change_never_accepts_one_unit_on_factory_page():
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.recog = SimpleNamespace(update=MagicMock())
    solver.sleep = MagicMock()
    solver._tap_product_point = MagicMock()
    solver._wait_product_resource = MagicMock()
    solver.find = MagicMock(side_effect=lambda resource: resource == "factory_collect")
    solver._read_manufacture_queue_count = MagicMock(return_value=1)

    with pytest.raises(base.RecognizeError, match="制造站生产份数验证失败"):
        solver._select_manufacture_product("exp3")

    taps = [c.args[0] for c in solver._tap_product_point.call_args_list]
    assert taps.count((1450, 305)) == 3
    # Only the recipe confirmation is submitted; a one-unit quantity is never accepted.
    assert taps.count((1425, 895)) == 1


@pytest.mark.parametrize("verified", [False, True])
def test_product_switch_retry_verifies_queue_when_recipe_already_matches(verified):
    solver = object.__new__(base.BaseSchedulerSolver)
    room, plan = product_plan()
    task = SchedulerTask(
        task_type=TaskTypes.SWITCH_PRODUCT,
        meta_data=product_task_meta(room, "gold"),
    )
    solver.tasks = [task]
    solver.op_data = Operators(plan)
    solver.op_data.update_facility_state(room, "manufacture", "gold")
    solver.recog = SimpleNamespace(update=MagicMock())
    solver._open_manufacture_product_detail = MagicMock()
    solver.read_manufacture_product = MagicMock(return_value="gold")
    solver._select_manufacture_product = MagicMock()
    solver.sleep = MagicMock()
    solver.find = MagicMock(return_value=False)
    solver._tap_product_point = MagicMock()
    solver._read_manufacture_queue_count = MagicMock(return_value=99 if verified else 1)

    if verified:
        solver.switch_base_products([task])
        assert solver.tasks == []
    else:
        with pytest.raises(
            base.ProductSwitchFailed, match="制造站生产份数验证失败"
        ) as failure:
            solver.switch_base_products([task])
        solver._retain_failed_task(task, str(failure.value), failure.value.rooms)
        original_time = task.time
        for _ in range(3):
            solver._resume_failed_tasks()
            solver.queue_product_switches()
            assert len(solver.tasks) == 1 and solver.tasks[0] is task
            assert task.time is original_time
            assert task.execution_failure

        solver.op_data.room_observations[room] = 1
        solver._resume_failed_tasks()
        assert not hasattr(task, "execution_failure")
        solver.queue_product_switches()
        assert len(solver.tasks) == 1 and solver.tasks[0] is task
        solver._read_manufacture_queue_count.return_value = 99
        solver.switch_base_products([task])
        assert solver.tasks == []
    solver._select_manufacture_product.assert_not_called()
    assert solver._read_manufacture_queue_count.called


@pytest.fixture(scope="module")
def queue_ocr_engine():
    from arknights_mower.utils.rapidocr import create_engine

    return create_engine()


@pytest.mark.parametrize(
    "name, expected", [("queue_one", 1), ("queue_max", 99), ("queue_one_suffix", 1)]
)
def test_read_manufacture_queue_count_from_capture(
    monkeypatch, queue_ocr_engine, name, expected
):
    # Quantity pixels: B301, 2026-10-13; suffix case: B201, 2026-10-19 17:19:37.
    crop = cv2.imread(
        str(Path(__file__).parent / "fixtures" / "manufacture" / f"{name}.png")
    )
    assert crop is not None
    frame = cv2.copyMakeBorder(crop, 450, 550, 1280, 505, cv2.BORDER_CONSTANT)
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.recog = SimpleNamespace(w=1920, h=1080, img=frame)
    monkeypatch.setattr(base.rapidocr, "engine", queue_ocr_engine)

    assert solver._read_manufacture_queue_count() == expected


@pytest.mark.parametrize(
    "name, expected",
    [
        ("queue_one", 1),
        ("queue_max", 99),
        ("queue_one_suffix", 1),
        ("dualchip_queue_1", 1),
        ("dualchip_queue_2", 2),
        ("dualchip_queue_3", 3),
        ("dualchip_queue_4", 4),
    ],
)
def test_read_manufacture_queue_count_matches_without_ocr(name, expected):
    crop = cv2.imread(
        str(Path(__file__).parent / "fixtures/manufacture" / f"{name}.png")
    )
    frame = cv2.copyMakeBorder(crop, 450, 550, 1280, 505, cv2.BORDER_CONSTANT)
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.recog = SimpleNamespace(w=1920, h=1080, img=frame)
    solver._product_ocr_text = MagicMock(side_effect=AssertionError("unexpected OCR"))

    assert solver._read_manufacture_queue_count() == expected


def test_read_manufacture_queue_count_matches_zero_without_ocr():
    crop = cv2.imread(str(Path(__file__).parent / "fixtures/manufacture/queue_one.png"))
    crop[12:72, 70:115] = crop[12:72, 27:72].copy()
    frame = cv2.copyMakeBorder(crop, 450, 550, 1280, 505, cv2.BORDER_CONSTANT)
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.recog = SimpleNamespace(w=1920, h=1080, img=frame)
    solver._product_ocr_text = MagicMock(side_effect=AssertionError("unexpected OCR"))

    assert solver._read_manufacture_queue_count() == 0


@pytest.mark.parametrize("kind", ["blank", "one_digit", "three_digits"])
def test_read_manufacture_queue_count_rejects_incomplete_layout(kind):
    fixture = Path(__file__).parent / "fixtures/manufacture/queue_max.png"
    crop = cv2.imread(str(fixture))
    if kind == "blank":
        crop[:] = 0
    elif kind == "one_digit":
        crop[:, :70] = 0
    else:
        crop[:, :38] = crop[:, 73:111]
    frame = cv2.copyMakeBorder(crop, 450, 550, 1280, 505, cv2.BORDER_CONSTANT)
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.recog = SimpleNamespace(w=1920, h=1080, img=frame)
    solver._product_ocr_text = MagicMock(return_value="9")

    with pytest.raises(base.RecognizeError, match="生产份数"):
        solver._read_manufacture_queue_count()
    solver._product_ocr_text.assert_not_called()


@pytest.mark.parametrize("text, expected", [("99", 99), ("9", None)])
def test_read_manufacture_queue_ocr_requires_both_digits(monkeypatch, text, expected):
    from arknights_mower.utils import manufacture_digits

    fixture = Path(__file__).parent / "fixtures/manufacture/queue_max.png"
    crop = cv2.imread(str(fixture))
    frame = cv2.copyMakeBorder(crop, 450, 550, 1280, 505, cv2.BORDER_CONSTANT)
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.recog = SimpleNamespace(w=1920, h=1080, img=frame)
    solver._product_ocr_text = MagicMock(return_value=text)
    monkeypatch.setattr(manufacture_digits, "_digit_templates", lambda: None)

    if expected is None:
        with pytest.raises(base.RecognizeError, match="生产份数"):
            solver._read_manufacture_queue_count()
    else:
        assert solver._read_manufacture_queue_count() == expected
    solver._product_ocr_text.assert_called_once_with(((1280, 450), (1415, 530)))


@pytest.mark.parametrize("product", ["orirock", "orirock_device"])
@pytest.mark.parametrize("quantity", [2, 54, 98, 99])
def test_shard_switch_confirms_material_limited_maximum(product, quantity):
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.recog = SimpleNamespace(update=MagicMock())
    solver.sleep = MagicMock()
    solver._tap_product_point = MagicMock()
    solver._wait_product_resource = MagicMock()
    solver.find = MagicMock(return_value=True)
    readings = [quantity, quantity]
    solver._read_manufacture_queue_count = MagicMock(side_effect=cycle(readings))

    solver._select_manufacture_product(product)

    taps = [c.args[0] for c in solver._tap_product_point.call_args_list]
    assert taps.count((1450, 305)) == 1
    assert taps.count((1295, 305)) == 0
    assert taps.count((1425, 895)) == 2
    assert solver._read_manufacture_queue_count.call_count == len(readings)


@pytest.mark.parametrize("failure", ["missed_max", "uncommitted", "cleared", "unknown"])
def test_shard_switch_retries_unverified_material_limit(failure):
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.recog = SimpleNamespace(update=MagicMock())
    solver.sleep = MagicMock()
    solver._tap_product_point = MagicMock()
    solver._wait_product_resource = MagicMock()
    solver.find = MagicMock(return_value=True)
    first = {
        "missed_max": [1],
        "uncommitted": [54, 1],
        "cleared": [54, 0],
        "unknown": [base.RecognizeError("未知份数")],
    }[failure]
    solver._read_manufacture_queue_count = MagicMock(side_effect=first + [54, 54])

    solver._select_manufacture_product("orirock")

    taps = [c.args[0] for c in solver._tap_product_point.call_args_list]
    assert taps.count((1450, 305)) == 2


@pytest.mark.parametrize("product", ["orirock", "orirock_device"])
@pytest.mark.parametrize("quantity", [2, 54])
def test_shard_switch_retry_with_matching_recipe_verifies_material_limit(
    product, quantity
):
    solver = object.__new__(base.BaseSchedulerSolver)
    task = SchedulerTask(
        task_type=TaskTypes.SWITCH_PRODUCT,
        meta_data=product_task_meta("room_3_1", product),
    )
    solver.tasks = [task]
    solver.op_data = SimpleNamespace()
    solver.recog = SimpleNamespace(update=MagicMock())
    solver._open_manufacture_product_detail = MagicMock()
    solver.read_manufacture_product = MagicMock(return_value=product)
    solver._cache_facility_state = MagicMock()
    solver._select_manufacture_product = MagicMock()
    solver.sleep = MagicMock()
    solver.find = MagicMock(return_value=False)
    solver._tap_product_point = MagicMock()
    solver._read_manufacture_queue_count = MagicMock(return_value=quantity)

    solver.switch_base_products([task])

    assert solver.tasks == []
    solver._select_manufacture_product.assert_not_called()
    assert [c.args[0] for c in solver._tap_product_point.call_args_list] == [
        (1450, 305),
    ]


@pytest.mark.parametrize("product", ["orirock", "orirock_device"])
@pytest.mark.parametrize("quantity", [2, 54, 99])
def test_reload_verifies_material_limited_quantity(product, quantity):
    solver = reload_test_solver(SimpleNamespace(products={"room_1_2": product}))
    solver.find.return_value = False
    solver._read_manufacture_queue_count = MagicMock(return_value=quantity)

    solver.reload()

    assert solver.reload_time is not None
    solver.read_manufacture_product.assert_not_called()
    assert solver._read_manufacture_queue_count.call_count == 2
    assert [c.args[0] for c in solver.tap.call_args_list] == [(1450, 305)]


@pytest.mark.parametrize(
    "product, quantity",
    [
        ("orirock", 0),
        ("orirock_device", 0),
        ("gold", 0),
        ("exp3", 0),
        ("orirock", 1),
        ("orirock_device", 1),
        ("gold", 54),
        ("exp3", 54),
    ],
)
def test_manufacture_switch_rejects_unverified_queue(product, quantity):
    solver = object.__new__(base.BaseSchedulerSolver)
    solver.recog = SimpleNamespace(update=MagicMock())
    solver.sleep = MagicMock()
    solver._tap_product_point = MagicMock()
    solver._wait_product_resource = MagicMock()
    solver.find = MagicMock(return_value=True)
    solver._read_manufacture_queue_count = MagicMock(return_value=quantity)

    with pytest.raises(base.RecognizeError, match="制造站生产份数验证失败"):
        solver._select_manufacture_product(product)

    taps = [c.args[0] for c in solver._tap_product_point.call_args_list]
    assert taps.count((1450, 305)) == 3
    assert taps.count((1425, 895)) == 1


def test_reload_preserves_failure_time_and_continues_other_rooms(monkeypatch):
    solver = reload_test_solver(
        SimpleNamespace(products={"room_1_2": "orirock", "room_1_3": "orirock_device"})
    )
    solver.sleep = MagicMock()
    original_time = datetime(2026, 10, 18, 8)
    solver.reload_time = original_time
    solver._read_manufacture_queue_count = MagicMock(
        side_effect=[base.RecognizeError("未知份数")] * 3 + [54, 54]
    )
    monkeypatch.setattr(base, "save_exception", MagicMock())

    solver.reload()

    assert solver.reload_time == original_time
    assert [c.args[0] for c in solver.enter_room.call_args_list] == [
        "room_1_2",
        "room_1_3",
    ]
    assert solver._read_manufacture_queue_count.call_count == 5


@pytest.mark.parametrize("entry", ["switch", "reload"])
def test_manufacture_max_precedes_quantity_read_from_capture(monkeypatch, entry):
    solver = reload_test_solver(SimpleNamespace(products={"room_1_2": "orirock"}))
    del solver._read_manufacture_queue_count
    fixtures = Path(__file__).parent / "fixtures" / "manufacture"

    def frame(name):
        crop = cv2.imread(str(fixtures / f"{name}.png"))
        assert crop is not None
        return cv2.copyMakeBorder(crop, 450, 550, 1280, 505, cv2.BORDER_CONSTANT)

    solver.recog.img = frame("queue_one_suffix")
    solver.sleep = MagicMock()
    monkeypatch.setattr(base, "save_exception", MagicMock())
    events = []
    pending = False

    def tap(point, **kwargs):
        nonlocal pending
        if point == (1450, 305):
            events.append("max")
            solver.recog.img = frame("queue_max")
            pending = True
        elif point == (1425, 895) and pending:
            events.append("confirm")
            pending = False

    read_quantity = solver._read_manufacture_queue_count

    def quantity_read():
        events.append("read")
        return read_quantity()

    solver.tap.side_effect = tap
    solver._read_manufacture_queue_count = quantity_read
    solver._product_ocr_text = MagicMock(side_effect=AssertionError("unexpected OCR"))
    solver.find.side_effect = lambda resource: (
        resource == "manufacture_product_change_confirm" and pending
    )
    if entry == "switch":
        solver._select_manufacture_product("exp3")
    else:
        solver.reload()
        assert solver.reload_time is not None
    assert events == ["max", "read", "confirm", "read"]
    solver._product_ocr_text.assert_not_called()
