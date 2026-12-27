import itertools
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

import arknights_mower.solvers.base_schedule as base_schedule
from arknights_mower.solvers import mastery_reader
from arknights_mower.solvers.base_mixin import (
    AgentSelectionNotReady,
    BaseMixin,
)
from arknights_mower.solvers.base_schedule import (
    BaseSchedulerSolver,
    _add_group_to_fix_plan,
)
from arknights_mower.utils.config.device_profile import DeviceProfile
from arknights_mower.utils.device.recovery import DeviceRecoveryError
from arknights_mower.utils.device.session import (
    ReadinessResult,
    SessionFailure,
)
from arknights_mower.utils.device.touch_backend import TouchFailure
from arknights_mower.utils.logic_expression import LogicExpression
from arknights_mower.utils.operators import Operator, Operators
from arknights_mower.utils.plan import Plan, PlanConfig, Room
from arknights_mower.utils.recognize import (
    RecognizeError,
    Recognizer,
    Scene,
)
from arknights_mower.utils.scheduler_task import (
    SchedulerTask,
    TaskTypes,
    find_next_task,
    set_type_enum,
)

with patch.dict("sys.modules", {"RecruitSolver": MagicMock()}):
    pass


def test_navigation_leaves_home_while_monthly_card_ocr_is_pending(
    income_db, monkeypatch
):
    import numpy as np

    from arknights_mower.solvers import monthly_card

    ocr_started, release_ocr, navigated = Event(), Event(), Event()
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    frame[530, 900] = (10, 20, 30)
    seen = []
    reminder_workers = []

    def make_reminder_worker(*args, **kwargs):
        worker = Thread(*args, **kwargs)
        reminder_workers.append(worker)
        return worker

    def blocked_ocr(image):
        seen.append(image)
        ocr_started.set()
        release_ocr.wait(5)
        return False

    monkeypatch.setattr(monthly_card, "expiry_visible", blocked_ocr)
    monkeypatch.setattr(monthly_card.config, "stop_mower", Event())
    monkeypatch.setattr(monthly_card, "Thread", make_reminder_worker)
    scheduler = object.__new__(BaseSchedulerSolver)
    scheduler._monthly_card_reminder = monthly_card.MonthlyCardReminder()
    scheduler.recog = MagicMock(img=frame)
    scheduler.recog.get_scene.side_effect = [Scene.INDEX, Scene.INFRA_MAIN]
    scheduler.tap_index_element = MagicMock()

    def navigate():
        scheduler.scene_graph_navigation(Scene.INFRA_MAIN)
        navigated.set()
        release_ocr.wait(5)

    worker = Thread(target=navigate, daemon=True)
    worker.start()
    try:
        assert ocr_started.wait(2)
        assert navigated.wait(1), "首页 OCR 阻塞了进入基建"
        scheduler.tap_index_element.assert_called_once_with("infrastructure")
        assert seen[0].shape == (320, 600, 3)
        assert tuple(seen[0][0, 0]) == (10, 20, 30)
        assert not np.shares_memory(seen[0], frame)
    finally:
        release_ocr.set()
        worker.join(5)
        for reminder_worker in reminder_workers:
            reminder_worker.join(5)


class TestSklandLogPrivacy(unittest.TestCase):
    def test_scheduled_sign_failure_does_not_log_raw_exception(self):
        solver = object.__new__(BaseSchedulerSolver)
        secret = "账号 13800138000，令牌 secret-token"
        with (
            patch.object(base_schedule, "SKLand") as skland_solver,
            patch.object(base_schedule, "save_log") as save_log,
            patch.object(base_schedule, "save_exception") as save_exception,
            patch.object(base_schedule, "send_message") as send_message,
            patch.object(base_schedule.logger, "error") as error,
        ):
            skland_solver.return_value.start.side_effect = RuntimeError(secret)
            skland_solver.return_value._log_secrets = {"secret-token"}
            solver.skland_plan_solver()
        save_exception.assert_not_called()
        for output in (save_log, send_message, error):
            logged = str(output.call_args_list)
            self.assertNotIn("13800138000", logged)
            self.assertNotIn("secret-token", logged)
            self.assertIn("138****8000", logged)
            self.assertIn("se********en", logged)
            self.assertIn("RuntimeError", logged)
            self.assertIn("账号", logged)


class TestIdleSimulatorWake(unittest.TestCase):
    def setUp(self):
        self.solver = object.__new__(BaseSchedulerSolver)
        self.solver._simulator_closed_for_idle = False
        self.solver.device = MagicMock()
        self.solver.device.session_control = None
        self.solver.recog = MagicMock()
        self.now = datetime(2026, 9, 5, 13, 0)
        self.wake = Event()
        self.stop = Event()
        self.conf = SimpleNamespace(
            close_simulator_when_idle=True,
            exit_game_when_idle=False,
            return_home_when_idle=False,
        )
        self.enterContext(patch.object(base_schedule.config, "conf", self.conf))
        self.enterContext(
            patch.object(base_schedule.config, "wake_scheduler", self.wake)
        )
        self.enterContext(patch.object(base_schedule.config, "stop_mower", self.stop))
        clock = self.enterContext(patch.object(base_schedule, "datetime"))
        clock.now.side_effect = lambda: self.now
        self.sleep = self.enterContext(
            patch.object(base_schedule, "csleep", side_effect=self.advance)
        )
        self.restart = self.enterContext(
            patch.object(base_schedule, "restart_simulator", return_value=True)
        )
        self.actions = MagicMock()
        self.actions.attach_mock(self.restart, "simulator")
        self.actions.attach_mock(self.solver.device.reconnect, "reconnect")
        self.actions.attach_mock(
            self.solver.recog.reset_after_external_control, "reset"
        )

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)

    def test_deadline_starts_closed_simulator_before_device_use(self):
        self.solver.handle_idle_action(600)
        self.solver._idle_sleep(2)
        self.assertEqual(self.now, datetime(2026, 9, 5, 13, 0, 2))
        self.assertEqual(
            self.actions.mock_calls,
            [
                call.simulator(start=False),
                call.simulator(stop=False, start=True),
                call.reconnect(),
                call.reset(),
            ],
        )
        self.assertFalse(self.solver._simulator_closed_for_idle)
        self.assertFalse(self.solver.sleeping)
        self.solver._idle_sleep(0)
        self.assertEqual(self.restart.call_count, 2)

    def test_early_wake_restores_closed_simulator(self):
        self.solver.handle_idle_action(600)
        self.wake.set()
        self.solver._idle_sleep(600)
        self.sleep.assert_not_called()
        self.restart.assert_called_with(stop=False, start=True)
        self.solver.device.reconnect.assert_called_once_with()
        self.assertFalse(self.wake.is_set())

    def test_disabling_setting_during_sleep_skips_automatic_start(self):
        self.solver.handle_idle_action(600)
        self.conf.close_simulator_when_idle = False
        self.solver._idle_sleep(0)
        self.restart.assert_called_once_with(start=False)
        self.solver.device.reconnect.assert_not_called()

    def test_short_idle_does_not_start_simulator(self):
        self.solver.handle_idle_action(300)
        self.solver._idle_sleep(0)
        self.restart.assert_not_called()
        self.solver.device.reconnect.assert_not_called()

    def test_disabled_setting_does_not_start_simulator(self):
        self.conf.close_simulator_when_idle = False
        self.solver.handle_idle_action(600)
        self.solver._idle_sleep(0)
        self.restart.assert_not_called()
        self.solver.recog.reset_after_external_control.assert_called_once_with()

    def test_stop_during_sleep_does_not_start_simulator(self):
        self.solver.handle_idle_action(600)
        self.sleep.side_effect = base_schedule.MowerExit
        with self.assertRaises(base_schedule.MowerExit):
            self.solver._idle_sleep(600)
        self.restart.assert_called_once_with(start=False)
        self.solver.recog.reset_after_external_control.assert_not_called()
        self.assertFalse(self.solver.sleeping)

    def test_stop_at_deadline_does_not_start_simulator(self):
        self.solver.handle_idle_action(600)
        self.stop.set()
        with self.assertRaises(base_schedule.MowerExit):
            self.solver._idle_sleep(0)
        self.restart.assert_called_once_with(start=False)
        self.solver.device.reconnect.assert_not_called()

    def test_start_failure_does_not_use_device(self):
        self.solver.handle_idle_action(600)
        self.restart.return_value = False
        with self.assertRaisesRegex(ConnectionError, "模拟器启动失败"):
            self.solver._idle_sleep(0)
        self.solver.device.reconnect.assert_not_called()
        self.solver.recog.reset_after_external_control.assert_not_called()
        self.assertTrue(self.solver._simulator_closed_for_idle)
        self.assertFalse(self.solver.sleeping)

    def test_failed_idle_shutdown_is_visible_without_false_wake_start(self):
        self.restart.return_value = False
        with patch.object(base_schedule.logger, "warning") as warning:
            self.solver.handle_idle_action(600)
        warning.assert_called_once()
        self.assertFalse(self.solver._simulator_closed_for_idle)
        self.solver._idle_sleep(0)
        self.restart.assert_called_once_with(start=False)

    def test_reconnect_failure_does_not_repeat_direct_start(self):
        self.solver.handle_idle_action(600)
        self.solver.device.reconnect.side_effect = ConnectionError("offline")
        with self.assertRaises(ConnectionError):
            self.solver._idle_sleep(0)
        self.solver.recog.reset_after_external_control.assert_not_called()
        self.assertFalse(self.solver._simulator_closed_for_idle)
        self.solver._idle_sleep(0)
        self.assertEqual(
            self.restart.call_args_list,
            [call(start=False), call(stop=False, start=True)],
        )
        self.solver.device.reconnect.assert_called_once_with()
        self.solver.recog.reset_after_external_control.assert_called_once_with()
        self.assertFalse(self.solver.sleeping)


class TestMoodInitialization(unittest.TestCase):
    def setUp(self):
        import arknights_mower.__main__ as main

        self.main = main
        self.enterContext(
            patch.object(main.NewsChecker, "get_maintenance", return_value=None)
        )
        self.enterContext(patch.object(base_schedule.config, "stop_mower", Event()))
        self.enterContext(patch.object(main, "base_scheduler", None))
        self.initialize = self.enterContext(patch.object(main, "initialize"))

    def test_rescue_runs_daily_tasks_during_available_time(self):
        scheduler = MagicMock()
        scheduler.initialize_operators.return_value = None
        scheduler.op_data.validate_backup_plans.return_value = {"success": True}
        scheduler.emergency_state = {"phase": "recovering"}
        scheduler._emergency_active.return_value = True
        scheduler.tasks = []
        scheduler.daily_visit_friend = scheduler.daily_report = date.min
        scheduler.daily_skland = scheduler.daily_mail = date.min
        scheduler.find_next_task.return_value = None
        scheduler.run.side_effect = lambda: scheduler.tasks.__setitem__(
            slice(None),
            [base_schedule.SchedulerTask(time=datetime.now() + timedelta(hours=1))],
        )
        scheduler.rest_until_next_task.side_effect = base_schedule.MowerExit
        self.initialize.return_value = scheduler
        with (
            patch(
                "arknights_mower.solvers.trust_rotation.run_trust_rotation"
            ) as trust_rotation,
            patch.object(self.main.NewsChecker, "get_maintenance", return_value=None),
            patch.object(self.main, "refresh_resource_at_boundary"),
            patch.object(
                base_schedule.config,
                "conf",
                base_schedule.config.Conf(
                    skland_enable=True,
                    skland_info=[{"account": "test-account", "sign_in_official": True}],
                    check_mail_enable=True,
                    recruit_enable=True,
                    maa_depot_enable=False,
                    stage_plan_enable=True,
                    stage_plan_runner="mower",
                ),
            ),
        ):
            self.main.simulate(None)
        scheduler.visit_friend_plan_solver.assert_called_once()
        scheduler.report_plan_solver.assert_called_once()
        scheduler.skland_plan_solver.assert_called_once()
        scheduler.mail_plan_solver.assert_called_once()
        scheduler.recruit_plan_solver.assert_called_once()
        scheduler.mower_plan_solver.assert_called_once()
        scheduler.maa_plan_solver.assert_called_once()
        trust_rotation.assert_called_once_with(
            scheduler.device, scheduler.recog, scheduler.tasks[0].time
        )

    def test_skland_has_one_automatic_attempt_per_game_day_with_enabled_accounts(self):
        scheduler = MagicMock()
        scheduler.initialize_operators.return_value = None
        scheduler.op_data.validate_backup_plans.return_value = {"success": True}
        scheduler.tasks = []
        scheduler.daily_skland = scheduler.daily_mail = date.min
        scheduler.daily_visit_friend = scheduler.daily_report = date.min
        scheduler.daily_skland_attempt = None
        scheduler.find_next_task.return_value = None
        scheduler.skland_plan_solver = BaseSchedulerSolver.skland_plan_solver.__get__(
            scheduler
        )
        signer = MagicMock()
        signer.start.side_effect = [False, True]
        scheduler.run.side_effect = lambda: scheduler.tasks.__setitem__(
            slice(None),
            [base_schedule.SchedulerTask(time=datetime.now() + timedelta(hours=1))],
        )
        conf = base_schedule.config.Conf(
            skland_enable=True,
            skland_info=[{"account": "test-account"}],
            recruit_enable=True,
            maa_depot_enable=False,
        )
        today = datetime(2026, 11, 14, 13)
        dates = []

        def finish_pass():
            nonlocal today
            dates.append((scheduler.daily_skland_attempt, scheduler.daily_skland))
            if len(dates) == 1:
                conf.skland_info[0].sign_in_official = True
            if len(dates) == 3:
                today += timedelta(days=1)
            if len(dates) == 4:
                raise base_schedule.MowerExit

        scheduler.rest_until_next_task.side_effect = finish_pass
        self.initialize.return_value = scheduler
        with (
            patch("arknights_mower.solvers.trust_rotation.run_trust_rotation"),
            patch.object(self.main, "refresh_resource_at_boundary"),
            patch.object(self.main, "get_server_time", side_effect=lambda: today),
            patch.object(base_schedule, "get_server_time", side_effect=lambda: today),
            patch.object(base_schedule.config, "conf", conf),
            patch.object(base_schedule, "SKLand", return_value=signer),
            patch.object(base_schedule, "save_current_state") as save,
        ):
            self.main.simulate(None)
        self.assertEqual(
            dates,
            [
                (None, date.min),
                (date(2026, 11, 14), date.min),
                (date(2026, 11, 14), date.min),
                (date(2026, 11, 15), date(2026, 11, 15)),
            ],
        )
        self.assertEqual(signer.start.call_count, 2)
        self.assertEqual(save.call_count, 2)
        self.assertEqual(scheduler.recruit_plan_solver.call_count, 4)

    def test_fresh_start_defers_backup_plan_until_mood_read(self):
        scheduler = MagicMock()
        scheduler.initialize_operators.return_value = "测试完成"
        self.initialize.return_value = scheduler
        self.main.simulate(None)
        self.assertTrue(scheduler.defer_backup_plan_until_mood_read)
        self.assertTrue(scheduler._initial_staffing_pending)

    def test_saved_state_does_not_defer_backup_plan(self):
        scheduler = MagicMock()
        scheduler.initialize_operators.return_value = "测试完成"
        self.initialize.return_value = scheduler
        self.main.simulate({"tasks": []})
        self.assertFalse(scheduler.defer_backup_plan_until_mood_read)
        self.assertFalse(scheduler._initial_staffing_pending)

    def test_crash_without_snapshot_reconciles_as_fresh_start(self):
        from arknights_mower.utils.crash_recovery import prepare_resume

        scheduler = MagicMock()
        scheduler.initialize_operators.return_value = "测试完成"
        self.initialize.return_value = scheduler
        with patch("arknights_mower.utils.crash_recovery.status", return_value={}):
            saved = prepare_resume(None)
        self.main.simulate(saved)
        self.assertTrue(scheduler.defer_backup_plan_until_mood_read)
        self.assertTrue(scheduler._initial_staffing_pending)

    def test_saved_unfinished_mood_read_still_defers_backup_plan(self):
        scheduler = MagicMock()
        scheduler.initialize_operators.return_value = "测试完成"
        self.initialize.return_value = scheduler
        layout = {"dormitory_1": ["陈", "", "", "", ""]}
        self.main.simulate(
            {
                "tasks": [],
                "initial_mood_pending": True,
                "initial_mood_probe_layout": layout,
            }
        )
        self.assertTrue(scheduler.defer_backup_plan_until_mood_read)
        self.assertEqual(scheduler._initial_mood_refresh_rooms, set(layout))

    def test_saved_initial_staffing_is_resumed_without_resetting_observations(self):
        scheduler = MagicMock()
        scheduler.initialize_operators.return_value = "测试完成"
        self.initialize.return_value = scheduler
        self.main.simulate({"tasks": [], "initial_staffing_pending": True})
        self.assertTrue(scheduler._initial_staffing_pending)
        self.assertFalse(scheduler.defer_backup_plan_until_mood_read)

    def test_unified_initialization_never_requests_mood_reload(self):
        scheduler = MagicMock()
        scheduler.initialize_operators.return_value = "测试完成"
        self.initialize.return_value = scheduler
        self.main.simulate(None)
        self.assertTrue(scheduler.defer_backup_plan_until_mood_read)

    def test_incomplete_validation_warns_and_enters_scheduler(self):
        scheduler = MagicMock()
        scheduler.initialize_operators.return_value = None
        scheduler.op_data.validate_backup_plans.return_value = {
            "success": False,
            "status": "incomplete",
            "message": "组合校验超出预算，允许启动",
        }
        scheduler.run.side_effect = base_schedule.MowerExit
        self.initialize.return_value = scheduler
        with (
            patch.object(self.main.NewsChecker, "get_maintenance", return_value=None),
            patch.object(self.main.logger, "warning") as warning,
        ):
            self.main.simulate(None)
        scheduler.run.assert_called_once_with()
        scheduler.op_data.validate_backup_plans.assert_called_once_with(max_seconds=5)
        warning.assert_called_once()
        self.assertIn("允许启动", warning.call_args.args[0])

    def test_roster_warnings_do_not_open_ui_log_notify_or_stop(self):
        scheduler = MagicMock()
        scheduler.initialize_operators.return_value = None
        warnings = ["未持有干员；训练位条件不足，可能会导致 Mower 无法正常运行"]
        scheduler.op_data.validate_backup_plans.return_value = {
            "success": True,
            "status": "passed",
            "warnings": warnings,
        }
        scheduler.run.side_effect = base_schedule.MowerExit
        self.initialize.return_value = scheduler
        with (
            patch("arknights_mower.utils.log_stream.LogStream.broadcast") as broadcast,
            patch.object(self.main.logger, "warning") as warning,
            patch.object(self.main.logger, "error") as error,
            patch.object(base_schedule, "send_message") as send_message,
        ):
            self.main.simulate(None)
        scheduler.run.assert_called_once_with()
        broadcast.assert_not_called()
        warning.assert_not_called()
        error.assert_not_called()
        send_message.assert_not_called()

    def test_failed_and_legacy_failed_validation_block_scheduler(self):
        for status in ("failed", None):
            with self.subTest(status=status):
                scheduler = MagicMock()
                scheduler.initialize_operators.return_value = None
                result = {"success": False, "message": "已确认排班冲突"}
                if status:
                    result["status"] = status
                scheduler.op_data.validate_backup_plans.return_value = result
                self.initialize.return_value = scheduler
                with patch.object(self.main.logger, "error") as error:
                    self.main.simulate(None)
                scheduler.run.assert_not_called()
                error.assert_called_once()
                self.assertIn("已确认排班冲突", error.call_args.args[0])

    def test_saved_mood_state_refreshes_backup_plan_before_run(self):
        scheduler = MagicMock()
        scheduler.initialize_operators.return_value = None
        scheduler.op_data.validate_backup_plans.return_value = {"success": True}
        scheduler.op_data.backup_plans = [SimpleNamespace(name="backup")]
        scheduler.run.side_effect = base_schedule.MowerExit
        self.initialize.return_value = scheduler
        saved = {
            "tasks": [],
            "operators": {},
            "dorm": [],
            "facility_states": {},
            "room_observations": {"room_1_1": 3},
            "party_time": None,
            "daily_visit_friend": date.min,
            "daily_report": date.min,
            "daily_skland": date.min,
            "daily_mail": date.min,
            "task_count": 0,
        }
        self.main.simulate(saved)
        self.assertEqual(scheduler.op_data.room_observations, {"room_1_1": 3})
        self.assertIsNot(
            scheduler.op_data.room_observations, saved["room_observations"]
        )
        scheduler.backup_plan_solver.assert_called_once_with()
        scheduler.run.assert_called_once_with()


class TestBaseScheduler(unittest.TestCase):
    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_rescue_keeps_clues_drones_and_replenishment(self):
        solver = BaseSchedulerSolver()
        solver.find = MagicMock(return_value=True)
        solver.emergency_state = {"phase": "recovering"}
        solver.tasks, solver.task = [], None
        solver.planned, solver.todo_task = True, False
        solver.enable_party = True
        solver.last_clue = solver.drone_time = solver.reload_time = None
        solver.drone_room = "room_1_1"
        solver.op_data = SimpleNamespace(run_order_rooms={})
        solver.no_pending_task = MagicMock(return_value=True)
        solver.clue_new = MagicMock()
        solver.drone = MagicMock()
        solver.reload = MagicMock()
        solver.infra_main()
        solver.clue_new.assert_called_once()
        solver.drone.assert_called_once_with("room_1_1", routine=True)
        solver.reload.assert_called_once()
        self.assertTrue(solver.todo_task)

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_wait_drone_interface_can_require_bill_accelerate(self):
        solver = BaseSchedulerSolver()
        solver.recog = MagicMock(w=1920, h=1080)
        bill_results = iter((None, object()))
        solver.find = MagicMock(
            side_effect=lambda template: (
                next(bill_results) if template == "bill_accelerate" else None
            )
        )
        solver.tap = MagicMock()

        solver._wait_drone_interface(interval=1, accelerate_template="bill_accelerate")

        self.assertEqual(
            solver.find.call_args_list,
            [
                call("connecting"),
                call("bill_accelerate"),
                call("arrange_check_in_on"),
                call("connecting"),
                call("bill_accelerate"),
            ],
        )
        solver.tap.assert_called_once_with((96, 1026), interval=1)

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_wait_drone_interface_accepts_either_button_by_default(self):
        solver = BaseSchedulerSolver()
        solver.recog = MagicMock(w=1920, h=1080)
        solver.find = MagicMock(
            side_effect=lambda template: (
                object() if template == "manufacture_accelerate" else None
            )
        )
        solver.tap = MagicMock()

        solver._wait_drone_interface()

        self.assertEqual(
            solver.find.call_args_list,
            [call("connecting"), call("manufacture_accelerate")],
        )
        solver.tap.assert_not_called()

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_run_order_solver_uses_current_time_for_expired_exhaust_task(self):
        solver = BaseSchedulerSolver()
        solver._training_sm = MagicMock()
        solver._training_sm.is_operator_protected.return_value = False
        solver.tasks = []
        solver.drone_room = None
        solver.op_data = MagicMock()
        solver.op_data.mood_calculation_enabled = False
        solver.op_data.exhaust_agent = ["伊内丝"]
        solver.op_data.rest_in_full_group = set()
        solver.op_data.groups = {}
        solver.op_data.operators = {
            "伊内丝": Operator(
                "伊内丝",
                "meeting",
                group="",
                current_room="meeting",
                current_index=0,
                exhaust_require=True,
                mood=1,
                lower_limit=0,
                operator_type="high",
                depletion_rate=1,
            )
        }
        start_time = datetime(2026, 5, 2, 15, 19, 33)

        class FixedDateTime(datetime):
            now_value = start_time

            @classmethod
            def now(cls, tz=None):
                if tz is not None:
                    return cls.now_value.replace(tzinfo=tz)
                return cls.now_value

        with (
            patch.object(base_schedule, "datetime", FixedDateTime),
            patch.object(BaseSchedulerSolver, "plan_run_order"),
            patch.object(BaseSchedulerSolver, "check_fia", return_value=(None, None)),
            patch.object(BaseSchedulerSolver, "enter_room"),
            patch.object(
                BaseSchedulerSolver,
                "get_agent_from_room",
                return_value=[
                    {
                        "agent": "伊内丝",
                        "time": FixedDateTime.fromtimestamp(
                            (start_time + timedelta(minutes=10)).timestamp()
                        ),
                    }
                ],
            ),
            patch.object(BaseSchedulerSolver, "back"),
        ):
            solver.run_order_solver()

        self.assertEqual(len(solver.tasks), 1)
        self.assertEqual(solver.tasks[0].type, TaskTypes.EXHAUST_OFF)
        self.assertEqual(solver.tasks[0].time, start_time)
        self.assertIsNone(
            find_next_task(solver.tasks, start_time - timedelta(seconds=900))
        )

        solver.error = True
        FixedDateTime.now_value = start_time + timedelta(seconds=1)
        with (
            patch.object(base_schedule, "datetime", FixedDateTime),
            patch.object(BaseSchedulerSolver, "scene", return_value=Scene.INDEX),
        ):
            solver.handle_error(force=True)

        self.assertEqual(len(solver.tasks), 1)
        self.assertEqual(solver.tasks[0].type, TaskTypes.EXHAUST_OFF)

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_run_order_solver_reads_with_open_experimental_dorm_beds(self):
        solver = BaseSchedulerSolver()
        solver.tasks = []
        solver.drone_room = None
        solver.op_data = MagicMock(
            mood_calculation_enabled=True, operators={}, _fia_charge_room=None
        )
        solver.op_data.plan = {
            "dormitory_1": [Room("Free", "", []) for _ in range(5)],
            "meeting": [Room("但书", "", [])],
        }
        solver.op_data.run_order_rooms = {"meeting": "但书"}
        solver.plan_run_order = MagicMock()
        solver.check_fia = MagicMock(return_value=(None, None))

        solver.run_order_solver()

        solver.plan_run_order.assert_called_once_with("meeting")
        solver.op_data.get_current_room.assert_not_called()

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_handle_error_appends_immediate_empty_task_after_clearing(self):
        # 错误分支「检测到超过15分钟的任务」清空非专精任务后，补一条立即
        # 空任务，让下一次 run() 走正常 planned 分支重读心情/换班/跑单，而不是
        # rest_until_next_task 睡到远期专精重检开始（队列只剩远期专精时睡死）。
        import arknights_mower.utils.scheduler_task as st

        solver = BaseSchedulerSolver()
        solver.error = True
        now = datetime(2026, 8, 19, 12, 0, 0)
        solver.tasks = [
            st.SchedulerTask(
                time=now - timedelta(minutes=20),
                task_type=TaskTypes.RUN_ORDER,
                task_plan={"meeting": ["伊内丝"]},
            ),
            st.SchedulerTask(
                time=now + timedelta(hours=5),
                task_type=TaskTypes.SKILL_UPGRADE,
                task_plan={"train": ["Current", "泥岩"]},
            ),
        ]

        class FixedDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                if tz is not None:
                    return cls.now_value.replace(tzinfo=tz)
                return cls.now_value

        FixedDateTime.now_value = now

        with (
            patch.object(base_schedule, "datetime", FixedDateTime),
            patch.object(st, "datetime", FixedDateTime),
            patch.object(BaseSchedulerSolver, "scene", return_value=Scene.INDEX),
        ):
            solver.handle_error(force=True)

        # 超时的非专精任务被清掉
        self.assertIsNone(find_next_task(solver.tasks, task_type=TaskTypes.RUN_ORDER))
        # 远期专精重检保留
        self.assertIsNotNone(
            find_next_task(solver.tasks, task_type=TaskTypes.SKILL_UPGRADE)
        )
        # 补了一条立即空任务（NOT_SPECIFIC，time=now）
        empty = find_next_task(solver.tasks, task_type=TaskTypes.NOT_SPECIFIC)
        self.assertIsNotNone(empty)
        self.assertEqual(empty.time, now)
        # 队列里有 time <= now 的任务 → __main__ 主循环不会 rest_until_next_task 睡满
        self.assertIsNotNone(find_next_task(solver.tasks, now + timedelta(seconds=1)))

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_handle_error_keeps_skill_upgrade_gate_when_nothing_overdue(self):
        # 负向对照：没有超时任务时（不触发清队），即使存在远期专精任务，
        # 第一个分支的 SKILL_UPGRADE 门也不应被放宽——不补空任务、任务列表不变。
        import arknights_mower.utils.scheduler_task as st

        solver = BaseSchedulerSolver()
        solver.error = True
        now = datetime(2026, 8, 19, 12, 0, 0)
        solver.tasks = [
            st.SchedulerTask(
                time=now + timedelta(hours=5),
                task_type=TaskTypes.SKILL_UPGRADE,
                task_plan={"train": ["Current", "泥岩"]},
            ),
        ]

        class FixedDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                if tz is not None:
                    return cls.now_value.replace(tzinfo=tz)
                return cls.now_value

        FixedDateTime.now_value = now

        with (
            patch.object(base_schedule, "datetime", FixedDateTime),
            patch.object(st, "datetime", FixedDateTime),
            patch.object(BaseSchedulerSolver, "scene", return_value=Scene.INDEX),
        ):
            solver.handle_error(force=True)

        self.assertEqual(len(solver.tasks), 1)
        self.assertEqual(solver.tasks[0].type, TaskTypes.SKILL_UPGRADE)
        self.assertIsNone(
            find_next_task(solver.tasks, task_type=TaskTypes.NOT_SPECIFIC)
        )

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_idle_sleep_wakes_on_wake_event(self):
        # web 一键专精派发后设 wake_scheduler → 休息被唤醒（不再睡满剩余时长），
        # 事件被消费（clear）；结束时照常刷新场景缓存
        from arknights_mower.utils import config as cfg

        solver = MagicMock()
        solver._simulator_closed_for_idle = False
        cfg.wake_scheduler.clear()
        cfg.wake_scheduler.set()
        BaseSchedulerSolver._idle_sleep(solver, 3600)
        self.assertFalse(cfg.wake_scheduler.is_set(), "唤醒事件应被消费（clear）")
        self.assertFalse(solver.sleeping, "try/finally 应复位 sleeping")
        solver.recog.reset_after_external_control.assert_called_once()

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_backup_plan_solver_Caper(self):
        plan_config = {
            "meeting": [
                Room("伊内丝", "", ["见行者", "陈"]),
                Room("跃跃", "", ["见行者", "陈"]),
            ]
        }
        plan_config1 = {
            "meeting": [
                Room("伊内丝", "", ["陈", "红"]),
                Room("见行者", "", ["陈", "红"]),
            ]
        }
        agent_base_config = PlanConfig("稀音", "稀音", "伺夜")
        plan = {
            # 阶段 1
            "default_plan": Plan(plan_config, agent_base_config),
            "backup_plans": [
                Plan(
                    plan_config1,
                    agent_base_config,
                    trigger=LogicExpression(
                        "op_data.party_time is None", "and", " True "
                    ),
                    task={"meeting": ["Current", "见行者"]},
                )
            ],
        }

        solver = BaseSchedulerSolver()
        solver.global_plan = plan
        solver.initialize_operators()
        solver.tasks = []
        with patch.object(BaseSchedulerSolver, "agent_get_mood") as mock_agent_get_mood:
            mock_agent_get_mood.return_value = None
            solver.backup_plan_solver()
            self.assertEqual(solver.op_data.plan_condition, [True])
            self.assertEqual(sum(bool(task.plan) for task in solver.tasks), 1)
            solver.party_time = datetime.now()
            solver.backup_plan_solver()
            self.assertTrue(
                all(not condition for condition in solver.op_data.plan_condition)
            )

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_detected_party_end_overwrites_unexpired_prediction(self):
        solver = BaseSchedulerSolver()
        predicted_end = datetime.now() + timedelta(hours=1)
        solver._party_time = predicted_end
        solver.op_data = MagicMock()
        solver.op_data.party_time = predicted_end

        # 刷新前的临时清空仍保留旧预测，维持原有的防抖语义。
        solver.party_time = None
        self.assertEqual(solver.op_data.party_time, predicted_end)

        # 会客室界面确认无倒计时后，旧预测必须被清掉。
        solver.set_detected_party_time(None)
        self.assertIsNone(solver.party_time)
        self.assertIsNone(solver.op_data.party_time)

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_party_time_read_failure_means_party_ended(self):
        solver = BaseSchedulerSolver()
        solver.read_time = MagicMock(return_value=None)

        self.assertIsNone(solver.read_party_time())
        solver.read_time.assert_called_once_with(((1768, 438), (1902, 480)), None)

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_operator_time_read_failure_means_not_working_or_depleted(self):
        solver = BaseSchedulerSolver()
        solver.read_time = MagicMock(return_value=None)
        room = "room_2_3"
        solver.op_data = SimpleNamespace(facility_states={room: {"facility": "power"}})
        before = datetime.now()

        with patch.object(base_schedule.logger, "info") as log_info:
            result = solver.read_operator_time(room, 0, ((1, 2), (3, 4)))

        self.assertGreaterEqual(result, before)
        self.assertLessEqual(result, datetime.now())
        solver.read_time.assert_called_once_with(((1, 2), (3, 4)), None)
        log_info.assert_called_once_with(
            "发电站 B203 1号位未显示干员倒计时，按非工作状态或心情耗尽处理",
            extra={"log_room": room},
        )

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_backup_plan_solver_GreyytheLightningbearer(self):
        plan_config = {
            "room_2_3": [Room("雷蛇", "澄闪", ["炎狱炎熔", "格雷伊"])],
            "room_1_3": [Room("承曦格雷伊", "自动化", ["炎狱炎熔"])],
            "room_2_1": [
                Room("温蒂", "自动化", ["泡泡"]),
                Room("森蚺", "自动化", ["火神"]),
                Room("清流", "自动化", ["贝娜"]),
            ],
            "room_2_2": [Room("澄闪", "澄闪", ["炎狱炎熔", "格雷伊"])],
            "central": [
                Room("阿米娅", "", ["诗怀雅"]),
                Room("琴柳", "乌有", ["清道夫"]),
                Room("重岳", "乌有", ["杜宾"]),
                Room("夕", "乌有", ["玛恩纳"]),
                Room("令", "乌有", ["凯尔希"]),
            ],
            "contact": [Room("桑葚", "乌有", ["絮雨"])],
        }
        for i, managers in enumerate(
            (
                ("杜林", "闪灵"),
                ("冰酿", "塑心"),
                ("波登可", "流明"),
                ("桃金娘", "夜莺"),
            ),
            1,
        ):
            plan_config[f"dormitory_{i}"] = [
                Room(name, "", []) for name in managers
            ] + [Room("Free", "", []) for _ in range(3)]
        backup_plan1_config = {
            "central": [
                Room("阿米娅", "", ["诗怀雅"]),
                Room("清道夫", "", ["诗怀雅"]),
                Room("杜宾", "", ["泡泡"]),
                Room("玛恩纳", "", ["火神"]),
                Room("森蚺", "", ["诗怀雅"]),
            ],
            "room_2_1": [
                Room("温蒂", "", ["泡泡"]),
                Room("掠风", "", ["贝娜"]),
                Room("清流", "", ["火神"]),
            ],
            "room_1_3": [Room("Lancet-2", "", ["承曦格雷伊"])],
            "room_2_2": [Room("澄闪", "", ["承曦格雷伊", "格雷伊"])],
            "room_2_3": [Room("雷蛇", "", ["承曦格雷伊", "格雷伊"])],
            "contact": [Room("絮雨", "", ["桑葚"])],
        }
        agent_base_config0 = PlanConfig(
            "稀音,黑键,焰尾,伊内丝",
            "稀音,柏喙,伊内丝",
            "伺夜,帕拉斯,雷蛇,澄闪,红云,乌有,年,远牙,阿米娅,桑葚,截云,掠风",
            ling_xi=2,
            resting_threshold=0.1,
        )
        agent_base_config = PlanConfig(
            "稀音,黑键,焰尾,伊内丝",
            "稀音,柏喙,伊内丝",
            "伺夜,帕拉斯,雷蛇,澄闪,红云,乌有,年,远牙,阿米娅,桑葚,截云",
            ling_xi=2,
            free_blacklist="艾丽妮,但书,龙舌兰",
        )
        plan = {
            # 阶段 1
            "default_plan": Plan(plan_config, agent_base_config),
            "backup_plans": [
                Plan(
                    backup_plan1_config,
                    agent_base_config0,
                    trigger=LogicExpression(
                        "op_data.operators['令'].is_resting()",
                        "and",
                        LogicExpression(
                            "op_data.operators['温蒂'].current_mood() - op_data.operators['承曦格雷伊'].current_mood()",
                            ">",
                            "4",
                        ),
                    ),
                    task={
                        "dormitory_2": [
                            "Current",
                            "Current",
                            "Current",
                            "Current",
                            "承曦格雷伊",
                        ]
                    },
                )
            ],
        }

        solver = BaseSchedulerSolver()
        solver.global_plan = plan
        assert solver.initialize_operators() is None
        solver.tasks = []
        with patch.object(BaseSchedulerSolver, "agent_get_mood") as mock_agent_get_mood:
            mock_agent_get_mood.return_value = None
            solver.op_data.operators["令"].current_room = "dorm"
            solver.op_data.operators["温蒂"].mood = 12
            solver.op_data.operators["承曦格雷伊"].mood = 7
            solver.backup_plan_solver()
            self.assertEqual(solver.op_data.plan_condition, [True])
            solver.op_data.operators["承曦格雷伊"].mood = 12
            solver.backup_plan_solver()
            self.assertTrue(
                all(not condition for condition in solver.op_data.plan_condition)
            )

    def _create_backup_refresh_solver(self):
        agent_base_config = PlanConfig("", "", "")
        default_plan = {"meeting": [Room("伊内丝", "", ["陈"])]}
        backup_plan = {"meeting": [Room("见行者", "", ["陈"])]}
        plan = {
            "default_plan": Plan(default_plan, agent_base_config),
            "backup_plans": [
                Plan(
                    backup_plan,
                    agent_base_config,
                    trigger=LogicExpression(
                        "op_data.operators['见行者'].current_room", "==", "meeting"
                    ),
                )
            ],
        }

        solver = BaseSchedulerSolver()
        solver.global_plan = plan
        solver.initialize_operators()
        solver.op_data.add(Operator("见行者", ""))
        solver.tasks = []
        solver._training_sm = MagicMock()

        def read_meeting(room, read_time_index):
            if room == "train":
                return []
            op = solver.op_data.operators["见行者"]
            op.current_room = "meeting"
            op.current_index = 0
            op.mood = 5
            op.time_stamp = datetime.now()
            return [{"agent": "见行者", "mood": 5}]

        return solver, read_meeting

    def _create_no_train_plan_solver(self):
        agent_base_config = PlanConfig("", "", "")
        plan = {
            "default_plan": Plan(
                {"meeting": [Room("伊内丝", "", ["陈"])]},
                agent_base_config,
            ),
            "backup_plans": [],
        }

        solver = BaseSchedulerSolver()
        solver.global_plan = plan
        solver.initialize_operators()
        solver.tasks = []
        solver._training_sm = MagicMock()
        return solver

    def _read_no_train_meeting(self, solver):
        def read_room(room, read_time_index):
            if room == "train":
                self.fail("训练室不应被读取")
            op = solver.op_data.operators["伊内丝"]
            op.current_room = "meeting"
            op.current_index = 0
            op.mood = 5
            op.time_stamp = datetime.now()
            return [{"agent": "伊内丝", "mood": 5}]

        return read_room

    def _build_resting_solver(self):
        for field in (
            "fodder_operators",
            "t5_operators",
            "book_operators",
            "workshop_settings",
        ):
            self.enterContext(patch.object(base_schedule.config.conf, field, []))
        self.enterContext(
            patch.object(base_schedule.config.conf, "workshop_manual_backup", None)
        )
        plan_config = {
            # 会客室真实容量为 2，办公室为 1。大组 = 会客室 2 名主力 + 办公室 1 名主力。
            "meeting": [Room("伊内丝", "大组", ["陈"]), Room("银灰", "大组", ["初雪"])],
            "contact": [Room("讯使", "大组", ["红"])],
            "dormitory_1": [
                Room("塑心", "", []),
                Room("冰酿", "", []),
                Room("Free", "", []),
                Room("Free", "", []),
                Room("Free", "", []),
            ],
        }
        plan = {
            "default_plan": Plan(plan_config, PlanConfig("", "", "")),
            "backup_plans": [],
        }
        solver = BaseSchedulerSolver()
        solver.global_plan = plan
        solver.initialize_operators()
        solver.tasks = []
        return solver

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_low_resting_occupants_do_not_block_takable_group_beds(self):
        """低优占床消耗低优配额，但可被接管的床不能挡住主力大组下班。"""
        solver = self._build_resting_solver()
        for name, index in [("泥岩", 3), ("能天使", 4)]:
            solver.op_data.add(Operator(name, ""))
            op = solver.op_data.operators[name]
            op.current_room = "dormitory_1"
            op.current_index = index
            dorm = next(
                d for d in solver.op_data.dorm if d.position == ("dormitory_1", index)
            )
            dorm.name = name

        current_resting = (
            len(solver.op_data.dorm)
            - solver.op_data.available_free()
            - solver.op_data.available_free("low")
        )
        self.assertEqual(2, current_resting)
        self.assertEqual(0, solver.op_data.available_free("low"))

        plan = {}
        solver.get_resting_plan(
            solver.op_data.groups["大组"], [], plan, current_resting
        )

        self.assertEqual(["陈", "初雪"], plan["meeting"])
        self.assertEqual(["红"], plan["contact"])
        resting_names = {d.name for d in solver.op_data.dorm}
        self.assertIn("伊内丝", resting_names)
        self.assertIn("银灰", resting_names)
        self.assertIn("讯使", resting_names)

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_assign_dorm_returns_none_when_low_beds_are_occupied(self):
        solver = self._build_resting_solver()
        for name, index in [("陈", 3), ("红", 4)]:
            op = solver.op_data.operators[name]
            op.current_room = "dormitory_1"
            op.current_index = index
            next(
                d for d in solver.op_data.dorm if d.position == ("dormitory_1", index)
            ).name = name
        high = solver.op_data.operators["伊内丝"]
        high.current_room = "dormitory_1"
        high.current_index = 2
        next(
            d for d in solver.op_data.dorm if d.position == ("dormitory_1", 2)
        ).name = "伊内丝"

        self.assertIsNone(solver.op_data.assign_dorm("红", True))

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_group_dorm_assignment_rolls_back_when_capacity_is_insufficient(self):
        solver = self._build_resting_solver()
        for name, index in [("泥岩", 3), ("能天使", 4)]:
            solver.op_data.add(
                Operator(name, "room_3_1", index=index - 3, operator_type="high")
            )
            op = solver.op_data.operators[name]
            op.current_room = "dormitory_1"
            op.current_index = index
            next(
                d for d in solver.op_data.dorm if d.position == ("dormitory_1", index)
            ).name = name
        high = solver.op_data.operators["伊内丝"]
        high.current_room = "dormitory_1"
        high.current_index = 2
        next(
            d for d in solver.op_data.dorm if d.position == ("dormitory_1", 2)
        ).name = "伊内丝"
        before = [(d.name, d.time) for d in solver.op_data.dorm]

        plan = {}
        solver.get_resting_plan(solver.op_data.groups["大组"], [], plan, 3)

        self.assertEqual({}, plan)
        self.assertEqual(before, [(d.name, d.time) for d in solver.op_data.dorm])

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_get_agent_from_room_uses_train_slots_without_train_plan(self):
        solver = self._create_no_train_plan_solver()
        solver.task = None
        solver.recog = SimpleNamespace(gray=object())
        solver.train_scene = MagicMock(return_value=base_schedule.Scene.INFRA_DETAILS)
        solver.detect_room = MagicMock(return_value="train")

        with (
            patch.object(BaseSchedulerSolver, "turn_on_room_detail"),
            patch.object(
                BaseSchedulerSolver,
                "detect_product_complete",
                return_value=False,
            ),
            patch.object(BaseSchedulerSolver, "find", return_value=True) as find,
        ):
            result = solver.get_agent_from_room("train")

        find.assert_has_calls(
            [
                call("infra_no_operator", scope=((1288, 135), (1869, 326))),
                call("infra_no_operator", scope=((1288, 344), (1869, 535))),
            ]
        )
        self.assertEqual(len(result), 2)
        self.assertEqual([item["agent"] for item in result], ["", ""])

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_run_defers_beginning_backup_plan_before_initial_mood_read(self):
        plan_config = PlanConfig("", "", "")
        solver = BaseSchedulerSolver()
        solver.global_plan = {
            "default_plan": Plan(
                {"meeting": [Room("能天使", "", ["陈"])]}, plan_config
            ),
            "backup_plans": [
                Plan(
                    {},
                    plan_config,
                    trigger=LogicExpression(
                        "op_data.operators['能天使'].is_working()", "==", "False"
                    ),
                    task={"meeting": ["Current"]},
                )
            ],
        }
        with patch.object(base_schedule.config, "save_conf"):
            solver.initialize_operators()
        solver.tasks = []
        solver._party_time = None
        solver.free_clue = None
        solver.credit_fight = None
        solver.defer_backup_plan_until_mood_read = True
        solver.handle_error = MagicMock()

        with (
            patch.object(base_schedule.SceneGraphSolver, "run", return_value=True),
            patch.object(base_schedule, "save_log"),
        ):
            self.assertTrue(solver.run())

        # current_room 仍为空（未知），但负向工作条件没有被误判为已满足。
        self.assertEqual(solver.op_data.plan_condition, [False])
        self.assertEqual(solver.tasks, [])

        # 完成首次读取后，实际确认在岗；任务开始判定仍不应触发副表。
        operator = solver.op_data.operators["能天使"]
        operator.current_room = "meeting"
        operator.current_index = 0
        solver.defer_backup_plan_until_mood_read = False
        with (
            patch.object(base_schedule.SceneGraphSolver, "run", return_value=True),
            patch.object(base_schedule, "save_log"),
        ):
            self.assertTrue(solver.run())

        self.assertEqual(solver.op_data.plan_condition, [False])
        self.assertEqual(solver.tasks, [])

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_replan_scans_stale_mood_before_calculating_tasks(self):
        solver = BaseSchedulerSolver()
        solver.op_data = SimpleNamespace(operators={})
        solver.task = None
        solver.planned = False
        solver.tasks = []
        solver.defer_backup_plan_until_mood_read = False

        with (
            patch.object(BaseSchedulerSolver, "find", return_value=True),
            patch.object(BaseSchedulerSolver, "no_pending_task", return_value=True),
            patch.object(
                BaseSchedulerSolver, "agent_get_mood", return_value=None
            ) as read_mood,
            patch.object(BaseSchedulerSolver, "run_order_solver") as run_order,
            patch.object(BaseSchedulerSolver, "plan_solver") as plan,
        ):
            solver.infra_main()

        read_mood.assert_called_once_with(skip_dorm=True)
        run_order.assert_called_once_with()
        plan.assert_called_once_with()
        self.assertTrue(solver.planned)

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_unified_first_scan_applies_backup_before_correction(self):
        # 当前会客室里是副表干员，主表纠错不应先将其换回伊内丝。
        solver, read_meeting = self._create_backup_refresh_solver()
        solver.task = None
        solver.planned = False
        solver.defer_backup_plan_until_mood_read = True
        with (
            patch.dict(solver.op_data.facility_levels, {"train": 0}),
            patch.object(BaseSchedulerSolver, "_read_initial_card_mood"),
            patch.object(BaseSchedulerSolver, "find", return_value=True),
            patch.object(BaseSchedulerSolver, "enter_room") as enter,
            patch.object(
                BaseSchedulerSolver, "get_agent_from_room", side_effect=read_meeting
            ),
            patch.object(BaseSchedulerSolver, "back"),
            patch.object(BaseSchedulerSolver, "plan_solver") as plan,
            patch.object(BaseSchedulerSolver, "run_order_solver") as run_order,
        ):
            self.assertNotEqual(solver.infra_main(), "restart_after_mood_read")
            self.assertEqual(solver.op_data.plan_condition, [True])
            self.assertEqual(solver.op_data.plan["meeting"][0].agent, "见行者")
            self.assertFalse(solver.defer_backup_plan_until_mood_read)
            self.assertFalse(
                any(
                    "伊内丝" in names
                    for task in solver.tasks
                    for names in task.plan.values()
                )
            )
            enter.assert_called_once_with("meeting")
            # 副表唤醒任务消费后，只凭同一份缓存纠错即可，实际房间无须再读。
            solver.tasks.clear()
            self.assertIsNone(solver.agent_get_mood(skip_dorm=True, read_rooms=False))
            enter.assert_called_once_with("meeting")
            plan.assert_not_called()
            run_order.assert_not_called()

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_unified_initial_scan_without_backup_plans_normally(self):
        solver = self._create_no_train_plan_solver()
        solver.task = None
        solver.planned = False
        solver.defer_backup_plan_until_mood_read = True
        with (
            patch.dict(solver.op_data.facility_levels, {"train": 0}),
            patch.object(BaseSchedulerSolver, "_read_initial_card_mood"),
            patch.object(BaseSchedulerSolver, "find", return_value=True),
            patch.object(BaseSchedulerSolver, "enter_room") as enter,
            patch.object(
                BaseSchedulerSolver,
                "get_agent_from_room",
                side_effect=self._read_no_train_meeting(solver),
            ),
            patch.object(BaseSchedulerSolver, "back"),
            patch.object(BaseSchedulerSolver, "plan_solver") as plan,
            patch.object(BaseSchedulerSolver, "run_order_solver") as run_order,
        ):
            solver.infra_main()
        enter.assert_called_once_with("meeting")
        plan.assert_called_once_with()
        run_order.assert_called_once_with()
        self.assertTrue(solver.planned)
        self.assertEqual(solver.tasks, [])

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_initial_card_scan_finishes_before_backup_and_normal_planning(self):
        for completed in (False, True):
            with self.subTest(completed=completed):
                solver = self._create_no_train_plan_solver()
                solver.task = None
                solver.planned = False
                solver.defer_backup_plan_until_mood_read = True
                events = []
                with (
                    patch.object(BaseSchedulerSolver, "find", return_value=True),
                    patch.object(
                        solver,
                        "_read_agent_mood",
                        side_effect=lambda: events.append("scan"),
                    ),
                    patch.object(
                        solver,
                        "_read_initial_card_mood",
                        side_effect=lambda: (events.append("sample"), completed)[1],
                    ),
                    patch.object(
                        solver,
                        "backup_plan_solver",
                        side_effect=lambda **kwargs: events.append("backup"),
                    ),
                    patch.object(
                        solver,
                        "agent_get_mood",
                        side_effect=lambda **kwargs: events.append("correct"),
                    ),
                    patch.object(solver, "plan_solver") as plan,
                    patch.object(solver, "run_order_solver"),
                ):
                    solver.infra_main()
                self.assertEqual(
                    events,
                    ["scan", "sample", "backup", "correct"],
                )
                self.assertEqual(solver.defer_backup_plan_until_mood_read, False)
                self.assertEqual(plan.call_count, 1)

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_unified_initial_scan_keeps_recovered_training_tasks(self):
        for task_type in (TaskTypes.SKILL_UPGRADE, TaskTypes.SWAP_SUPPORT):
            with self.subTest(task_type=task_type):
                solver = self._create_no_train_plan_solver()
                solver.task = None
                solver.planned = False
                solver.defer_backup_plan_until_mood_read = True
                task = SchedulerTask(task_type=task_type)
                with (
                    patch.object(BaseSchedulerSolver, "find", return_value=True),
                    patch.object(
                        BaseSchedulerSolver,
                        "_read_agent_mood",
                        side_effect=lambda: solver.tasks.append(task),
                    ),
                    patch.object(BaseSchedulerSolver, "agent_get_mood") as correction,
                    patch.object(BaseSchedulerSolver, "plan_solver") as plan,
                    patch.object(BaseSchedulerSolver, "run_order_solver") as run_order,
                ):
                    self.assertTrue(solver.infra_main())
                self.assertEqual(solver.tasks, [task])
                correction.assert_not_called()
                plan.assert_not_called()
                run_order.assert_not_called()

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_agent_get_mood_defers_backup_refresh_to_restart(self):
        solver, read_meeting = self._create_backup_refresh_solver()

        with (
            patch.object(base_schedule.config.conf, "enable_mastery", True),
            patch.object(
                mastery_reader,
                "read_room_state",
                return_value=(
                    mastery_reader.RoomState("empty", mastery_reader.RoomPanel()),
                    [],
                ),
            ),
            patch.object(mastery_reader, "reconcile_short"),
            patch.object(BaseSchedulerSolver, "enter_room"),
            patch.object(
                BaseSchedulerSolver,
                "get_agent_from_room",
                side_effect=read_meeting,
            ),
            patch.object(BaseSchedulerSolver, "back"),
        ):
            result = solver.agent_get_mood(skip_dorm=True)

        self.assertEqual(result, "self_correction")
        self.assertEqual(solver.op_data.plan_condition, [False])
        self.assertEqual(solver.op_data.plan["meeting"][0].agent, "伊内丝")
        self.assertTrue(
            any(task.type == TaskTypes.SELF_CORRECTION for task in solver.tasks)
        )

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_agent_get_mood_train_branch_unified_reader(self):
        # 训练室分支统一走 read_room_state(want_mood=True) 一次读全（含心情）
        # + reconcile_short，不再 get_agent_from_room 与 read_room_state 各开一次浮窗。
        solver = BaseSchedulerSolver()
        solver.global_plan = MagicMock()
        solver.initialize_operators()
        solver.op_data.add(Operator("艾雅法拉", "train"))
        solver.tasks = []
        solver._training_sm = MagicMock()

        room_state = MagicMock()
        mood_data = [{"agent": "艾雅法拉", "mood": 20.1234}]
        with (
            patch.object(base_schedule.config.conf, "enable_mastery", True),
            patch.object(BaseSchedulerSolver, "enter_room"),
            patch.object(BaseSchedulerSolver, "back"),
            patch.object(
                mastery_reader,
                "read_room_state",
                return_value=(room_state, mood_data),
            ) as mock_read,
            patch.object(mastery_reader, "reconcile_short") as mock_reconcile,
        ):
            result = solver.agent_get_mood()

        self.assertIsNone(result)
        mock_read.assert_called_once_with(solver, enter=False, want_mood=True)
        mock_reconcile.assert_called_once_with(solver, room_state, defer_collect=False)

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_agent_get_mood_train_skips_when_occupants_fresh(self):
        # 审计修正（2026-08-16）：训练室与其他房间一致——当前房内干员都近期读过则跳过，
        # 不再被「计划在训练室但未进驻（等待中）的陈旧干员」每轮循环强制进房读心情
        # （10+ 次/2h 根因：get_agent_from_room 只刷房里干员的 time_stamp，等位干员
        # 永远陈旧 → 训练室永远在待读集合 → 原 room != "train" 免除永不跳过）。
        solver = BaseSchedulerSolver()
        solver.global_plan = MagicMock()
        solver.initialize_operators()
        solver.op_data.add(
            Operator(
                "艾雅法拉", "train", current_room="train", time_stamp=datetime.now()
            )
        )
        solver.op_data.add(
            Operator("能天使", "train", time_stamp=datetime.now() - timedelta(hours=3))
        )
        solver.tasks = []
        solver._training_sm = MagicMock()
        with (
            patch.object(BaseSchedulerSolver, "enter_room"),
            patch.object(BaseSchedulerSolver, "back"),
            patch.object(mastery_reader, "read_room_state") as mock_read,
            patch.object(mastery_reader, "reconcile_short"),
        ):
            result = solver.agent_get_mood()
        self.assertIsNone(result)
        mock_read.assert_not_called()  # 占用者新鲜 → 跳过，不进训练室

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_agent_get_mood_train_reads_when_occupant_stale(self):
        # 对照：当前房内占用者心情陈旧 → 不跳过，照常进房读 + reconcile（死锁兜底保留）
        solver = BaseSchedulerSolver()
        solver.global_plan = MagicMock()
        solver.initialize_operators()
        solver.op_data.add(
            Operator(
                "艾雅法拉",
                "train",
                current_room="train",
                time_stamp=datetime.now() - timedelta(hours=3),
            )
        )
        solver.tasks = []
        solver._training_sm = MagicMock()
        room_state = MagicMock()
        mood_data = [{"agent": "艾雅法拉", "mood": 20.0}]
        with (
            patch.object(base_schedule.config.conf, "enable_mastery", True),
            patch.object(BaseSchedulerSolver, "enter_room"),
            patch.object(BaseSchedulerSolver, "back"),
            patch.object(
                mastery_reader,
                "read_room_state",
                return_value=(room_state, mood_data),
            ) as mock_read,
            patch.object(mastery_reader, "reconcile_short") as mock_reconcile,
        ):
            result = solver.agent_get_mood()
        self.assertIsNone(result)
        mock_read.assert_called_once_with(solver, enter=False, want_mood=True)
        mock_reconcile.assert_called_once_with(solver, room_state, defer_collect=False)

    def _train_mismatch_solver(self, plan_agents, extra=None):
        """构造训练室缓存与静态计划错位的 solver（绕过 init_and_validate 的宿舍校验）。

        仅含训练室计划；训练室干员 current_room 留空 → get_current_room("train") 与
        计划错位 → fix_plan["train"] 会被生成。守卫测试用。
        """
        from arknights_mower.utils.operators import Operators
        from arknights_mower.utils.plan import Plan, PlanConfig, Room

        self.enterContext(
            patch.object(
                mastery_reader,
                "read_room_state",
                side_effect=lambda *args, **kwargs: (
                    (mastery_reader.RoomState(state="empty"), [])
                    if kwargs.get("want_mood")
                    else mastery_reader.RoomState(state="empty")
                ),
            )
        )
        plan_config = {"train": [Room(a, "", []) for a in plan_agents]}
        plan = {
            "default_plan": Plan(plan_config, PlanConfig("稀音", "稀音", "伺夜")),
            "backup_plans": [],
        }
        solver = BaseSchedulerSolver()
        solver.global_plan = plan
        solver.tasks = []
        solver._training_sm = MagicMock()
        op_data = Operators(plan)
        op_data.operators = {
            name: Operator(name, "train", idx, "", [], "high", operator_type="high")
            for idx, name in enumerate(plan_agents)
        }
        op_data.groups = {}
        if extra:
            op_data.operators.update(extra)
        solver.op_data = op_data
        return solver

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_agent_get_mood_generates_train_correction_when_unmanaged(self):
        # 训练室缓存与计划错位（无专精活跃/无保护）→ 纠错任务含训练室。
        solver = self._train_mismatch_solver(["褐果", "桃金娘"])
        with (
            patch.object(base_schedule.config.conf, "enable_mastery", False),
            patch.object(BaseSchedulerSolver, "enter_room"),
            patch.object(BaseSchedulerSolver, "back"),
            patch.object(BaseSchedulerSolver, "get_agent_from_room", return_value=[]),
        ):
            solver.agent_get_mood()
        task = next(
            (t for t in solver.tasks if t.type == TaskTypes.SELF_CORRECTION), None
        )
        self.assertIsNotNone(task)
        self.assertIn("train", task.plan)
        self.assertEqual(task.plan["train"], ["褐果", "桃金娘"])

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_agent_get_mood_train_correction_not_suppressed_when_mastery_off(self):
        # 守卫·铁律 10/§7.3：enable_mastery OFF 保护全停、排班照常排训练室——
        # 即使协助位是逻各斯，训练室纠错也不被弹掉、不发邮件。
        solver = self._train_mismatch_solver(
            ["褐果", "桃金娘"],
            extra={
                "逻各斯": Operator(
                    "逻各斯", "train", current_room="train", current_index=0
                )
            },
        )
        with (
            patch.object(base_schedule.config.conf, "enable_mastery", False),
            patch.object(BaseSchedulerSolver, "enter_room"),
            patch.object(BaseSchedulerSolver, "back"),
            patch.object(BaseSchedulerSolver, "get_agent_from_room", return_value=[]),
            patch("arknights_mower.utils.email.send_message") as mock_send,
        ):
            solver.agent_get_mood()
        task = next(
            (t for t in solver.tasks if t.type == TaskTypes.SELF_CORRECTION), None
        )
        self.assertIsNotNone(task)
        self.assertIn("train", task.plan)
        mock_send.assert_not_called()

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_stale_protected_keeps_train_correction_when_mastery_off(self):
        """开关关闭后，陈年 protected 缓存不得再挡掉训练室心情纠错。

        训练室干员要走进 `miss_list` 的 `train_blocked` 过滤，得是「真登记在训练室、
        且 not_valid() 为真」——所以这里让两人都坐在自己的训练位上、心情记录过期。
        `train_room_state` 的 protected 只有开关打开的那一轮会写，开关关掉后它是陈年
        结论；按 §7.3「关闭时保护完全停用」不得再据此排除训练室干员。
        """
        from arknights_mower.utils.operators import Operators

        plan_agents = ["褐果", "桃金娘"]
        plan_config = {"train": [Room(a, "", []) for a in plan_agents]}
        plan = {
            "default_plan": Plan(plan_config, PlanConfig("稀音", "稀音", "伺夜")),
            "backup_plans": [],
        }
        solver = BaseSchedulerSolver()
        solver.global_plan = plan
        solver.tasks = []
        solver._training_sm = MagicMock()
        op_data = Operators(plan)
        op_data.operators = {}
        for idx, name in enumerate(plan_agents):
            op = Operator(name, "train", idx, "", [], "high", operator_type="high")
            op.current_room = "train"
            op.current_index = idx
            op.mood = 8
            op.time_stamp = datetime.now() - timedelta(hours=8)
            op_data.operators[name] = op
        op_data.groups = {}
        solver.op_data = op_data
        # 上一轮开关打开时读到的「受保护」快照
        solver.train_room_state = SimpleNamespace(
            state="empty", locked=False, protected=True
        )
        with (
            patch.object(
                mastery_reader,
                "read_room_state",
                return_value=mastery_reader.RoomState(state="empty"),
            ),
            patch.object(base_schedule.config.conf, "enable_mastery", False),
            patch.object(BaseSchedulerSolver, "enter_room"),
            patch.object(BaseSchedulerSolver, "back"),
            patch.object(BaseSchedulerSolver, "get_agent_from_room", return_value=[]),
            patch("arknights_mower.utils.email.send_message") as mock_send,
        ):
            solver.agent_get_mood()
        task = next(
            (t for t in solver.tasks if t.type == TaskTypes.SELF_CORRECTION), None
        )
        self.assertIsNotNone(task, "陈年 protected 缓存把训练室心情纠错吞掉了")
        self.assertEqual(task.plan.get("train"), plan_agents)
        mock_send.assert_not_called()

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_agent_get_mood_ignores_stale_protected_when_mastery_off(self):
        # 守卫·铁律 10/§7.3：开关关闭后，上一轮读到的「受保护」缓存不得再弹
        # 训练室纠错（缓存本身没有门控，靠 _suppress_train_correction 按开关拦）。
        solver = self._train_mismatch_solver(["褐果", "桃金娘"])
        stale = MagicMock()
        # 空闲房也不会命中后面的 train_locked 分支（那条只看训练中/待收取），
        # 于是唯一能弹掉纠错的就剩陈年 protected——正是本条要盯的那一行。
        stale.state = "empty"
        stale.protected = True
        solver.train_room_state = stale
        with (
            patch.object(base_schedule.config.conf, "enable_mastery", False),
            patch.object(BaseSchedulerSolver, "enter_room"),
            patch.object(BaseSchedulerSolver, "back"),
            patch.object(BaseSchedulerSolver, "get_agent_from_room", return_value=[]),
            patch("arknights_mower.utils.email.send_message") as mock_send,
        ):
            solver.agent_get_mood()
        task = next(
            (t for t in solver.tasks if t.type == TaskTypes.SELF_CORRECTION), None
        )
        self.assertIsNotNone(task)
        self.assertIn("train", task.plan)
        mock_send.assert_not_called()

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_stale_locked_keeps_train_correction_when_mastery_off(self):
        """开关关闭后，陈年 locked/training 缓存不得再挡掉训练室心情纠错。"""
        from arknights_mower.utils.operators import Operators

        plan_agents = ["褐果", "桃金娘"]
        plan_config = {"train": [Room(a, "", []) for a in plan_agents]}
        plan = {
            "default_plan": Plan(plan_config, PlanConfig("稀音", "稀音", "伺夜")),
            "backup_plans": [],
        }
        solver = BaseSchedulerSolver()
        solver.global_plan = plan
        solver.tasks = []
        solver._training_sm = MagicMock()
        op_data = Operators(plan)
        op_data.operators = {}
        for idx, name in enumerate(plan_agents):
            op = Operator(name, "train", idx, "", [], "high", operator_type="high")
            op.current_room = "train"
            op.current_index = idx
            op.mood = 8
            op.time_stamp = datetime.now() - timedelta(hours=8)
            op_data.operators[name] = op
        op_data.groups = {}
        solver.op_data = op_data
        solver.train_room_state = SimpleNamespace(
            state="training", locked=True, protected=False
        )
        with (
            patch.object(
                mastery_reader,
                "read_room_state",
                return_value=mastery_reader.RoomState(state="empty"),
            ),
            patch.object(base_schedule.config.conf, "enable_mastery", False),
            patch.object(BaseSchedulerSolver, "enter_room"),
            patch.object(BaseSchedulerSolver, "back"),
            patch.object(BaseSchedulerSolver, "get_agent_from_room", return_value=[]),
            patch("arknights_mower.utils.email.send_message") as mock_send,
        ):
            solver.agent_get_mood()
        task = next(
            (t for t in solver.tasks if t.type == TaskTypes.SELF_CORRECTION), None
        )
        self.assertIsNotNone(task, "陈年 locked 缓存把训练室心情纠错吞掉了")
        self.assertEqual(task.plan.get("train"), plan_agents)
        mock_send.assert_not_called()

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_agent_get_mood_ignores_stale_locked_when_mastery_off(self):
        """开关关闭后，上一轮读到的锁定/训练中缓存不得再抑制训练室纠错。"""
        solver = self._train_mismatch_solver(["褐果", "桃金娘"])
        stale = MagicMock()
        stale.state = "training"
        stale.locked = True
        stale.protected = False
        solver.train_room_state = stale
        with (
            patch.object(base_schedule.config.conf, "enable_mastery", False),
            patch.object(
                base_schedule.config.conf, "assistant_follows_schedule", False
            ),
            patch.object(BaseSchedulerSolver, "enter_room"),
            patch.object(BaseSchedulerSolver, "back"),
            patch.object(BaseSchedulerSolver, "get_agent_from_room", return_value=[]),
            patch("arknights_mower.utils.email.send_message") as mock_send,
        ):
            solver.agent_get_mood()
        task = next(
            (t for t in solver.tasks if t.type == TaskTypes.SELF_CORRECTION), None
        )
        self.assertIsNotNone(task)
        self.assertIn("train", task.plan)
        mock_send.assert_not_called()

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_agent_get_mood_clears_train_room_state_when_mastery_off(self):
        """开关关闭后，读取训练室普通心情应清空陈旧的 train_room_state 缓存。"""
        solver = self._train_mismatch_solver(["褐果", "桃金娘"])
        solver.train_room_state = SimpleNamespace(
            state="training", locked=True, protected=True
        )
        with (
            patch.object(base_schedule.config.conf, "enable_mastery", False),
            patch.object(BaseSchedulerSolver, "enter_room"),
            patch.object(BaseSchedulerSolver, "back"),
            patch.object(BaseSchedulerSolver, "get_agent_from_room", return_value=[]),
        ):
            solver.agent_get_mood()
        self.assertIsNone(solver.train_room_state)

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_agent_get_mood_skips_occupied_training_room_correction(self):
        """外部手动开训 + 缓存里训练室两格是空的 + 计划配着别人 → 不得生成 train 纠错。

        缓存里的训练室两格来自干员表（`op_data`，重启后由本地库恢复），不是刚读到的
        槽位；房间被外人占着时它就是错的。本条盯的是「刚读到的房间状态优先于陈年缓存」
        这个口径——生成纠错时缓存确实会把计划干员写进 train 项（探针实测：锁定分支前
        `fix_plan` 是 `{'train': ['褐果', '桃金娘']}`），但必须由
        `_suppress_train_correction` 的锁定分支弹掉（`85b0d9bd` 落地）。

        断言写成「一条任务都没有」而不是「循环里没有 task 含 train」：后者在任务为空时
        空跑也过（原来那句注释自己承认了）。锁定分支一旦失效，train 项会真的生成出
        SELF_CORRECTION 任务，这条断言就会红。
        """
        solver = self._train_mismatch_solver(["褐果", "桃金娘"])
        # 手动开训的人不在计划里，也不在干员缓存的训练室两格中（缓存是陈年数据）
        solver.op_data.operators["真言"] = Operator(
            "真言", "", current_room="train", current_index=1
        )
        observed = SimpleNamespace(
            state="training",
            panel=mastery_reader.RoomPanel(countdown_state="active"),
            read_failed=False,
            slots_reliable=True,
            locked=True,
            support_slot="艾丽妮",
            train_slot="真言",
        )
        with (
            patch.object(base_schedule.config.conf, "enable_mastery", True),
            patch.object(
                base_schedule.config.conf, "assistant_follows_schedule", False
            ),
            patch.object(BaseSchedulerSolver, "enter_room"),
            patch.object(BaseSchedulerSolver, "back"),
            patch.object(
                mastery_reader,
                "read_room_state",
                return_value=(observed, []),
            ),
            patch.object(mastery_reader, "reconcile_short"),
            patch(
                "arknights_mower.utils.mastery_db.get_reconcile_plans",
                return_value=[{"id": 1, "status": "idle"}],
            ),
            patch("arknights_mower.utils.email.send_message") as mock_send,
        ):
            solver.agent_get_mood()
        self.assertEqual(solver.tasks, [])
        mock_send.assert_not_called()

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_agent_get_mood_suppresses_train_correction_when_mastery_active(self):
        # 守卫·专精活跃：DB 有 active 计划 → 训练室纠错被弹出，不生成纠错任务。
        # 即便协助位同时是逻各斯（受保护），mastery 分支先行 → 不发提醒邮件。
        solver = self._train_mismatch_solver(
            ["褐果", "桃金娘"],
            extra={
                "逻各斯": Operator(
                    "逻各斯", "train", current_room="train", current_index=0
                )
            },
        )
        with (
            patch.object(base_schedule.config.conf, "enable_mastery", True),
            patch.object(BaseSchedulerSolver, "enter_room"),
            patch.object(BaseSchedulerSolver, "back"),
            patch.object(mastery_reader, "reconcile_short"),
            patch.object(
                mastery_reader, "read_room_state", return_value=(MagicMock(), [])
            ),
            patch(
                "arknights_mower.utils.mastery_db.get_active_plan",
                return_value={"id": 1, "status": "training"},
            ),
            patch("arknights_mower.utils.email.send_message") as mock_send,
        ):
            result = solver.agent_get_mood()
        self.assertIsNone(result)
        self.assertEqual(solver.tasks, [])
        mock_send.assert_not_called()

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_agent_get_mood_suppresses_train_correction_when_protected_and_emails(self):
        # 守卫·受保护：协助位是逻各斯（缓存）→ 训练室纠错弹出 + 节流提醒邮件。
        solver = self._train_mismatch_solver(
            ["褐果", "桃金娘"],
            extra={
                "逻各斯": Operator(
                    "逻各斯", "train", current_room="train", current_index=0
                )
            },
        )
        with (
            patch.object(base_schedule.config.conf, "enable_mastery", True),
            patch.object(BaseSchedulerSolver, "enter_room"),
            patch.object(BaseSchedulerSolver, "back"),
            patch.object(mastery_reader, "reconcile_short"),
            patch.object(
                mastery_reader, "read_room_state", return_value=(MagicMock(), [])
            ),
            patch(
                "arknights_mower.utils.mastery_db.get_active_plan", return_value=None
            ),
            patch("arknights_mower.utils.mastery_db.should_notify", return_value=True),
            patch("arknights_mower.utils.email.send_message") as mock_send,
        ):
            result = solver.agent_get_mood()
        self.assertIsNone(result)
        self.assertEqual(solver.tasks, [])
        mock_send.assert_called_once()
        self.assertIn("受保护", mock_send.call_args[0][0])

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_agent_get_mood_suppresses_train_correction_when_train_room_locked(self):
        # 异常二修复：训练室处于锁定状态（训练中/待收取）时跳过训练室纠错，防止无限进退
        solver = self._train_mismatch_solver(["褐果", "桃金娘"])
        locked_room = mastery_reader.RoomState(
            "training", mastery_reader.RoomPanel(countdown_state="active")
        )
        with (
            patch.object(base_schedule.config.conf, "enable_mastery", True),
            patch.object(
                base_schedule.config.conf, "assistant_follows_schedule", False
            ),
            patch.object(BaseSchedulerSolver, "enter_room"),
            patch.object(BaseSchedulerSolver, "back"),
            patch.object(mastery_reader, "reconcile_short"),
            patch.object(
                mastery_reader, "read_room_state", return_value=(locked_room, [])
            ),
            patch(
                "arknights_mower.utils.mastery_db.get_active_plan", return_value=None
            ),
        ):
            result = solver.agent_get_mood()
        self.assertIsNone(result)
        self.assertEqual(solver.tasks, [])
        self.assertEqual(solver.train_room_state, locked_room)

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_agent_get_mood_freezes_trainee_slot_when_locked_and_following_schedule(
        self,
    ):
        # 开启跟随后，协助位保留纠错目标，训练位仍跳过。
        solver = self._train_mismatch_solver(["褐果", "桃金娘"])
        locked_room = mastery_reader.RoomState(
            "training", mastery_reader.RoomPanel(countdown_state="active")
        )
        with (
            patch.object(base_schedule.config.conf, "enable_mastery", True),
            patch.object(base_schedule.config.conf, "assistant_follows_schedule", True),
            patch.object(BaseSchedulerSolver, "enter_room"),
            patch.object(BaseSchedulerSolver, "back"),
            patch.object(mastery_reader, "reconcile_short"),
            patch.object(
                mastery_reader, "read_room_state", return_value=(locked_room, [])
            ),
            patch(
                "arknights_mower.utils.mastery_db.get_active_plan", return_value=None
            ),
        ):
            solver.agent_get_mood()
        task = next(
            (t for t in solver.tasks if t.type == TaskTypes.SELF_CORRECTION), None
        )
        self.assertIsNotNone(task)
        self.assertEqual(task.plan, {"train": ["褐果", "Current"]})

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_train_mastery_active_signals(self):
        # 守卫·专精活跃信号：enable_mastery 门 + DB active + 队列 SKILL_UPGRADE/SWAP_SUPPORT。
        import arknights_mower.utils.scheduler_task as st

        solver = BaseSchedulerSolver()
        solver.tasks = []
        # OFF → 恒 False（残留 DB 计划不误伤，§9 OFF 语义）
        with patch.object(base_schedule.config.conf, "enable_mastery", False):
            self.assertFalse(solver._train_mastery_active())
        # ON + 无 DB active + 空队列 → False
        with (
            patch.object(base_schedule.config.conf, "enable_mastery", True),
            patch(
                "arknights_mower.utils.mastery_db.get_active_plan", return_value=None
            ),
        ):
            self.assertFalse(solver._train_mastery_active())
        # ON + DB active → True
        with (
            patch.object(base_schedule.config.conf, "enable_mastery", True),
            patch(
                "arknights_mower.utils.mastery_db.get_active_plan",
                return_value={"id": 1},
            ),
        ):
            self.assertTrue(solver._train_mastery_active())
        # ON + 无 DB + 队列 SKILL_UPGRADE → True
        solver.tasks = [st.SchedulerTask(task_type=TaskTypes.SKILL_UPGRADE)]
        with (
            patch.object(base_schedule.config.conf, "enable_mastery", True),
            patch(
                "arknights_mower.utils.mastery_db.get_active_plan", return_value=None
            ),
        ):
            self.assertTrue(solver._train_mastery_active())
        # ON + 无 DB + 队列 SWAP_SUPPORT → True
        solver.tasks = [st.SchedulerTask(task_type=TaskTypes.SWAP_SUPPORT)]
        with (
            patch.object(base_schedule.config.conf, "enable_mastery", True),
            patch(
                "arknights_mower.utils.mastery_db.get_active_plan", return_value=None
            ),
        ):
            self.assertTrue(solver._train_mastery_active())

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_not_valid_train_operator_misplaced(self):
        # 训练室高优干员错位 → not_valid() 不再恒 False。
        op = Operator(
            "艾雅法拉",
            "train",
            index=0,
            current_room="",
            current_index=-1,
            operator_type="high",
            time_stamp=datetime.now(),
        )
        self.assertTrue(op.not_valid())
        # 对照：就位 + 心情新鲜 → False
        op.current_room = "train"
        op.current_index = 0
        self.assertFalse(op.not_valid())

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_handle_error_keeps_swap_support_when_clearing(self):
        # 清队保留列表加 SWAP_SUPPORT——待执行的协助位换位任务不被清空。
        import arknights_mower.utils.scheduler_task as st

        solver = BaseSchedulerSolver()
        solver.error = True
        now = datetime(2026, 8, 19, 12, 0, 0)
        solver.tasks = [
            st.SchedulerTask(
                time=now - timedelta(minutes=20),
                task_type=TaskTypes.RUN_ORDER,
                task_plan={"meeting": ["伊内丝"]},
            ),
            st.SchedulerTask(
                time=now + timedelta(hours=5),
                task_type=TaskTypes.SWAP_SUPPORT,
                task_plan={"train": ["Current", "泥岩"]},
            ),
        ]

        class FixedDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                if tz is not None:
                    return cls.now_value.replace(tzinfo=tz)
                return cls.now_value

        FixedDateTime.now_value = now

        with (
            patch.object(base_schedule, "datetime", FixedDateTime),
            patch.object(st, "datetime", FixedDateTime),
            patch.object(BaseSchedulerSolver, "scene", return_value=Scene.INDEX),
        ):
            solver.handle_error(force=True)

        # 超时的非专精任务被清掉
        self.assertIsNone(find_next_task(solver.tasks, task_type=TaskTypes.RUN_ORDER))
        # 远期 SWAP_SUPPORT 保留
        self.assertIsNotNone(
            find_next_task(solver.tasks, task_type=TaskTypes.SWAP_SUPPORT)
        )
        # 补了一条立即空任务（NOT_SPECIFIC，time=now）
        empty = find_next_task(solver.tasks, task_type=TaskTypes.NOT_SPECIFIC)
        self.assertIsNotNone(empty)
        self.assertEqual(empty.time, now)

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_no_keepalive_enqueue_for_idle_plan(self):
        # keepalive 完全删除——DB 有 idle 计划也不再每轮补 now-task
        # SKILL_UPGRADE（开始训练只由扫描派发；重启恢复靠 gate 顺路重读 + 扫描派发兜底）。
        solver = self._empty_infra_solver()
        with (
            patch.object(base_schedule.config.conf, "enable_mastery", True),
            patch.object(BaseSchedulerSolver, "find", return_value=True),
            patch(
                "arknights_mower.utils.mastery_db.get_active_plan", return_value=None
            ),
            patch(
                "arknights_mower.utils.mastery_db.get_next_idle_plan",
                return_value={"id": 1},
            ),
        ):
            solver.infra_main()
        self.assertEqual(
            len(solver.tasks), 0, "keepalive 已删：有 idle 计划也不再每轮补 now-task"
        )

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_no_keepalive_enqueue_for_active_plan(self):
        # 同上：active 计划也不再触发 keepalive（重启恢复改由 gate 顺路重读收取任务）
        solver = self._empty_infra_solver()
        with (
            patch.object(base_schedule.config.conf, "enable_mastery", True),
            patch.object(BaseSchedulerSolver, "find", return_value=True),
            patch(
                "arknights_mower.utils.mastery_db.get_active_plan",
                return_value={"id": 2, "status": "training"},
            ),
            patch(
                "arknights_mower.utils.mastery_db.get_next_idle_plan", return_value=None
            ),
        ):
            solver.infra_main()
        self.assertEqual(len(solver.tasks), 0)

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_occupied_recheck_converges_one_future_task(self):
        # B1 验收（keepalive 已删）：占用训练 × 无 active × 不匹配 →
        # 读取器排未来重检（倒计时结束 + 缓冲），队列收敛为恰好一条未来 SKILL_UPGRADE，
        # 不再每 ~4s 进出训练室（keepalive 已删，队列空也不会每轮补 now-task）。
        from arknights_mower.solvers.mastery_reader import (
            ARRANGING_RETRY_BUFFER,
            _upsert_skill_upgrade_task,
        )
        from arknights_mower.utils.scheduler_task import SchedulerTask

        solver = self._empty_infra_solver()
        solver.task = None
        # 初始入队一条到期 SKILL_UPGRADE（模拟扫描/派发后的入口；keepalive 已删，
        # 没有「每轮补 now-task」来造首条）
        solver.tasks = [
            SchedulerTask(time=datetime.now(), task_type=TaskTypes.SKILL_UPGRADE)
        ]
        countdown_end = datetime.now() + timedelta(hours=2)

        def reader_occupied_blocked(s):
            # 模拟读取器占用路径：排一条未来重检（倒计时结束 + 缓冲）
            _upsert_skill_upgrade_task(s, countdown_end + ARRANGING_RETRY_BUFFER)

        with (
            patch.object(base_schedule.config.conf, "enable_mastery", True),
            patch(
                "arknights_mower.utils.mastery_db.get_active_plan", return_value=None
            ),
            patch(
                "arknights_mower.utils.mastery_db.get_next_idle_plan",
                return_value={"id": 1},
            ),
            patch(
                "arknights_mower.solvers.mastery.run_mastery_task",
                side_effect=reader_occupied_blocked,
            ) as rmt,
        ):
            for _ in range(20):
                # 与 mower 主循环一致：先 dispatch 到期的 SKILL_UPGRADE；keepalive 已删，
                # 队列空也不会补 now-task，收敛只靠读取器排的未来重检。
                due = [
                    t
                    for t in solver.tasks
                    if t.type == TaskTypes.SKILL_UPGRADE
                    and t.time <= datetime.now() + timedelta(seconds=1)
                ]
                if due:
                    task = min(due, key=lambda t: t.time)
                    solver.task = task
                    rmt(solver)
                    solver.tasks.remove(task)
                    solver.task = None

        upgrades = [t for t in solver.tasks if t.type == TaskTypes.SKILL_UPGRADE]
        self.assertEqual(len(upgrades), 1)
        self.assertEqual(upgrades[0].time, countdown_end + ARRANGING_RETRY_BUFFER)

    def _empty_infra_solver(self):
        """构造进入 infra_main 的 `elif not self.todo_task` 分支所需的空状态。

        __init__ 已由调用方 patch 掉；keepalive 已删，该分支现在只做
        无人机/补货检查和 todo_task 置位。
        """
        solver = BaseSchedulerSolver()
        solver.task = None
        solver.tasks = []
        solver.planned = True
        solver.todo_task = False
        solver.collect_notification = True
        solver.enable_party = False
        solver.last_clue = None
        solver.drone_room = None
        solver.drone_time = None
        solver.reload_time = datetime.now()
        solver.op_data = MagicMock()
        solver.op_data.mood_calculation_enabled = False
        solver.op_data.run_order_rooms = []
        return solver


class TestTrainGateReadThenJudge(unittest.TestCase):
    """训练室排班按岗位保护决定是否进房、核对专精状态和换班。

    已受保护的岗位先从普通排班中排除。进房后按实读房态再次过滤，
    启用自动专精且仍有可排岗位时才核对专精记录。
    """

    @staticmethod
    def _make_solver(plan):
        """可跑 agent_arrange_room("train") 的 solver：当前房间=计划 → 排班直接收尾。"""
        solver = BaseSchedulerSolver()
        solver.task = SchedulerTask(task_type=TaskTypes.SELF_CORRECTION, task_plan=plan)
        solver._can_refresh_idle_dorm_search = lambda: False
        solver.choose_train = MagicMock()
        solver.record_selection_success = MagicMock()
        solver.get_agent_from_room = MagicMock(
            return_value=[{"agent": name} for name in plan["train"]]
        )
        solver.tasks = []
        solver.waiting_scene = []
        solver.scene = MagicMock(return_value=Scene.INDEX)
        solver.op_data = MagicMock()
        solver.op_data.run_order_rooms = set()
        solver.op_data.operators = {}
        solver.op_data.get_current_room.return_value = plan["train"][:]
        solver.refresh_current_room = MagicMock()
        solver.turn_on_room_detail = MagicMock()
        solver.enter_room = MagicMock()
        solver.back = MagicMock(
            side_effect=lambda *args, **kwargs: setattr(
                solver.scene, "return_value", Scene.INFRA_MAIN
            )
        )
        solver.recog = MagicMock()
        return solver

    @staticmethod
    def _empty_room():
        return mastery_reader.RoomState("empty", mastery_reader.RoomPanel())

    @staticmethod
    def _training_room():
        return mastery_reader.RoomState(
            "training", mastery_reader.RoomPanel(countdown_state="active")
        )

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_active_mastery_defers_room_reconciliation_to_mastery(self):
        """活跃专精的状态校正交由专精流程，排班不进入受保护房间。"""
        plan = {"train": ["干员A", "干员B"]}
        solver = self._make_solver(plan)
        stale = {"id": 7, "status": "training"}
        with (
            patch.object(base_schedule.config.conf, "enable_mastery", True),
            patch.object(
                base_schedule.config.conf, "assistant_follows_schedule", False
            ),
            patch(
                "arknights_mower.solvers.mastery_reader.read_room_state",
                return_value=self._empty_room(),
            ),
            patch(
                "arknights_mower.utils.mastery_db.get_active_plan", return_value=stale
            ),
            patch("arknights_mower.utils.mastery_db.get_all_plans", return_value=[]),
            patch("arknights_mower.utils.mastery_db.update_plan_status") as upd,
            patch(
                "arknights_mower.utils.mastery_db.get_next_idle_plan", return_value=None
            ),
        ):
            result = solver.agent_arrange_room({}, "train", plan)
        solver.enter_room.assert_not_called()
        upd.assert_not_called()
        solver.turn_on_room_detail.assert_not_called()
        self.assertEqual(result, {})
        self.assertNotIn("train", plan)  # 排班正常完成

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_locked_room_skips_when_not_following_schedule(self):
        plan = {"train": ["干员A", "干员B"]}
        solver = self._make_solver(plan)
        with (
            patch.object(base_schedule.config.conf, "enable_mastery", True),
            patch.object(
                base_schedule.config.conf, "assistant_follows_schedule", False
            ),
            patch(
                "arknights_mower.solvers.mastery_reader.read_room_state",
                return_value=self._training_room(),
            ),
            patch("arknights_mower.solvers.mastery_reader.reconcile_short"),
        ):
            result = solver.agent_arrange_room({}, "train", plan)
        solver.turn_on_room_detail.assert_not_called()
        solver.back.assert_called_once_with()
        self.assertNotIn("train", plan)
        self.assertEqual(result, {})

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_locked_room_keeps_assistant_following_schedule(self):
        plan = {"train": ["干员A", "干员B"]}
        solver = self._make_solver(plan)
        with (
            patch.object(base_schedule.config.conf, "enable_mastery", True),
            patch.object(base_schedule.config.conf, "assistant_follows_schedule", True),
            patch(
                "arknights_mower.solvers.mastery_reader.read_room_state",
                return_value=self._training_room(),
            ),
            patch("arknights_mower.solvers.mastery_reader.reconcile_short"),
        ):
            result = solver.agent_arrange_room({}, "train", plan)
        solver.refresh_current_room.assert_not_called()
        solver.choose_train.assert_called_once_with(
            ["干员A", "Current"], fast_mode=True, choose_error=0
        )
        solver.turn_on_room_detail.assert_called_once_with("train")
        self.assertEqual(solver.task.training_skipped_slots, {1})
        self.assertEqual(plan, {})
        self.assertEqual(result, {})

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_protected_room_skips(self):
        plan = {"train": ["干员A", "干员B"]}
        solver = self._make_solver(plan)
        room = self._empty_room()
        room.protected = True
        with (
            patch.object(base_schedule.config.conf, "enable_mastery", True),
            patch.object(
                base_schedule.config.conf, "assistant_follows_schedule", False
            ),
            patch(
                "arknights_mower.solvers.mastery_reader.read_room_state",
                return_value=room,
            ),
            patch("arknights_mower.solvers.mastery_reader.reconcile_short"),
        ):
            solver.agent_arrange_room({}, "train", plan)
        solver.turn_on_room_detail.assert_not_called()
        solver.back.assert_called_once_with()
        self.assertNotIn("train", plan)

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_enable_mastery_off_keeps_busy_trainee_and_arranges_assistant(self):
        """自动专精关闭时仅跳过训练位，协助位正常换班且不执行专精核对。"""
        plan = {"train": ["干员A", "干员B"]}
        solver = self._make_solver(plan)
        with (
            patch.object(base_schedule.config.conf, "enable_mastery", False),
            patch.object(
                base_schedule.config.conf, "assistant_follows_schedule", False
            ),
            patch(
                "arknights_mower.solvers.mastery_reader.read_room_state",
                return_value=self._training_room(),
            ),
            patch("arknights_mower.solvers.mastery_reader.reconcile_short") as rec,
        ):
            solver.agent_arrange_room({}, "train", plan)
        rec.assert_not_called()
        solver.turn_on_room_detail.assert_called_once_with("train")
        solver.choose_train.assert_called_once_with(
            ["干员A", "Current"], fast_mode=True, choose_error=0
        )
        self.assertNotIn("train", plan)

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_enable_mastery_off_empty_room_proceeds(self):
        plan = {"train": ["干员A", "干员B"]}
        solver = self._make_solver(plan)
        with (
            patch.object(base_schedule.config.conf, "enable_mastery", False),
            patch.object(
                base_schedule.config.conf, "assistant_follows_schedule", False
            ),
            patch(
                "arknights_mower.solvers.mastery_reader.read_room_state",
                return_value=self._empty_room(),
            ),
            patch("arknights_mower.solvers.mastery_reader.reconcile_short") as rec,
        ):
            result = solver.agent_arrange_room({}, "train", plan)
        rec.assert_not_called()
        solver.turn_on_room_detail.assert_called_with("train")
        self.assertEqual(result, {})

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_gate_no_second_read_for_training_state(self):
        # 审计修复：training/空闲态 reconcile 只改 DB，物理房间不变——不二次读
        # read_room_state（面板 OCR + 可能重开进驻浮窗/技能页深读是纯浪费）。
        plan = {"train": ["干员A", "干员B"]}
        solver = self._make_solver(plan)
        with (
            patch.object(base_schedule.config.conf, "enable_mastery", True),
            patch.object(
                base_schedule.config.conf, "assistant_follows_schedule", False
            ),
            patch(
                "arknights_mower.solvers.mastery_reader.read_room_state",
                return_value=self._training_room(),
            ) as mock_read,
            patch("arknights_mower.solvers.mastery_reader.reconcile_short"),
        ):
            solver.agent_arrange_room({}, "train", plan)
        self.assertEqual(mock_read.call_count, 1)
        self.assertNotIn("train", plan)  # 锁定 → 跳过

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def _prepare_waiting_collect(self, *, follow):
        from arknights_mower.utils import mastery_db

        self.plan = {"train": ["干员A", "干员B"]}
        self.solver = self._make_solver(self.plan)
        self.room = mastery_reader.RoomState(
            "waiting_collect",
            mastery_reader.RoomPanel(
                operator_name="干员B", mastery_tier=3, countdown_state="zero"
            ),
        )
        self.enterContext(
            patch.multiple(
                base_schedule.config.conf,
                enable_crafting=True,
                enable_mastery=True,
                assistant_follows_schedule=follow,
            )
        )
        self.enterContext(
            patch.object(mastery_db, "get_active_plan", return_value=None)
        )
        self.plans = self.enterContext(
            patch.object(mastery_db, "get_reconcile_plans", return_value=[])
        )
        self.read = self.enterContext(
            patch.object(mastery_reader, "read_room_state", return_value=self.room)
        )
        self.reconcile = self.enterContext(
            patch.object(
                mastery_reader, "reconcile_short", wraps=mastery_reader.reconcile_short
            )
        )
        self.collect = self.enterContext(patch.object(mastery_reader, "collect_flow"))
        self.confirm = self.enterContext(
            patch.object(mastery_reader, "_tap_collect_confirm")
        )
        self.enterContext(patch.object(mastery_reader, "_dispatch_after_collect"))

    def _arrange_waiting_collect_with_assistant(self):
        result = self.solver.agent_arrange_room({}, "train", self.plan)
        self.reconcile.assert_called_once_with(
            self.solver, self.room, defer_collect=True
        )
        self.solver.choose_train.assert_called_once_with(
            ["干员A", "Current"], fast_mode=True, choose_error=0
        )
        self.assertEqual(self.solver.task.training_skipped_slots, {1})
        self.assertEqual(self.plan, {})
        self.assertEqual(result, {})

    def _assert_waiting_collect_skipped(self, *, slots_read):
        self._prepare_waiting_collect(follow=False)
        self.room.slots_read = self.room.slots_reliable = slots_read
        result = self.solver.agent_arrange_room({}, "train", self.plan)
        self.read.assert_called_once_with(self.solver, enter=False)
        self.reconcile.assert_not_called()
        self.collect.assert_not_called()
        self.solver.turn_on_room_detail.assert_not_called()
        self.solver.choose_train.assert_not_called()
        self.solver.back.assert_called_once_with()
        self.assertEqual(self.solver.task.training_skipped_slots, {0, 1})
        self.assertEqual(self.plan, {})
        self.assertEqual(result, {})

    def test_gate_waiting_collect_skips_without_collecting(self):
        """协助位不跟随排班时，已读槽位也要跳过整房。"""
        self._assert_waiting_collect_skipped(slots_read=True)

    def test_gate_waiting_collect_without_slots_skips(self):
        """协助位不跟随排班时，完成横幅页不收取也不重读。"""
        self._assert_waiting_collect_skipped(slots_read=False)

    def test_gate_waiting_collect_defers_to_queued_mastery(self):
        """命中计划且队列已有专精任务时，不抢收、不重读，只排协助位。"""
        self._prepare_waiting_collect(follow=True)
        self.plans.return_value = [{"id": 7, "char_name": "干员B", "status": "idle"}]
        task = SchedulerTask(task_type=TaskTypes.SKILL_UPGRADE)
        self.solver.tasks.append(task)
        with (
            patch.object(
                mastery_reader,
                "_queue_has_mastery_task",
                wraps=mastery_reader._queue_has_mastery_task,
            ) as check_queue,
            patch.object(mastery_reader, "_collect_plan") as collect_plan,
        ):
            self._arrange_waiting_collect_with_assistant()
        check_queue.assert_called_once_with(self.solver)
        collect_plan.assert_not_called()
        self.collect.assert_not_called()
        self.read.assert_called_once_with(self.solver, enter=False)
        self.assertFalse(self.room.collected)
        self.assertIs(self.solver.train_room_state, self.room)
        self.assertEqual(self.room.state, "waiting_collect")
        self.assertEqual(self.solver.tasks, [task])

    def test_gate_reconcile_error_no_crash_stays_locked(self):
        """收取过程抛错时，不能把尝试收取当成收取成功。"""
        self._prepare_waiting_collect(follow=True)
        self.collect.side_effect = RuntimeError("收取失败")
        self._arrange_waiting_collect_with_assistant()
        self.collect.assert_called_once_with(self.solver, None, self.room.panel)
        self.confirm.assert_not_called()
        self.read.assert_called_once_with(self.solver, enter=False)
        self.assertIs(self.solver.train_room_state, self.room)
        self.assertEqual(self.room.state, "waiting_collect")

    def test_gate_waiting_collect_rereads_missing_slots(self):
        """完成横幅页没有槽位信息，成功收取后重读主页面。"""
        self._prepare_waiting_collect(follow=True)
        empty = mastery_reader.RoomState("empty", slots_read=True, slots_reliable=True)
        self.read.side_effect = [self.room, empty]
        self._arrange_waiting_collect_with_assistant()
        self.collect.assert_called_once_with(self.solver, None, self.room.panel)
        self.confirm.assert_called_once_with(self.solver)
        self.assertEqual(self.read.call_args_list, [call(self.solver, enter=False)] * 2)
        self.assertIs(self.solver.train_room_state, empty)

    def test_gate_waiting_collect_reuses_read_slots(self):
        """主页面已读槽位时，收取后按空闲房态重算保护。"""
        self._prepare_waiting_collect(follow=True)
        self.room.slots_read = self.room.slots_reliable = True
        self.room.support_slot, self.room.train_slot = "逻各斯", "干员B"
        with patch.object(
            mastery_reader, "_train_slot_has_mastery", return_value=True
        ) as inspect_skill:
            self._arrange_waiting_collect_with_assistant()
        self.collect.assert_called_once_with(self.solver, None, self.room.panel)
        self.confirm.assert_called_once_with(self.solver)
        self.read.assert_called_once_with(self.solver, enter=False)
        self.assertIs(self.solver.train_room_state, self.room)
        self.assertEqual(self.room.state, "empty")
        inspect_skill.assert_called_once_with(self.solver, "干员B")
        self.assertTrue(self.room.protected)

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_gate_read_failure_keeps_assistant_following(self):
        """训练室读取失败时保留协助位跟随，跳过训练位。"""
        plan = {"train": ["干员A", "干员B"]}
        solver = self._make_solver(plan)
        with (
            patch.object(base_schedule.config.conf, "enable_mastery", True),
            patch.object(base_schedule.config.conf, "assistant_follows_schedule", True),
            patch(
                "arknights_mower.solvers.mastery_reader.read_room_state",
                side_effect=RuntimeError("读失败"),
            ),
        ):
            result = solver.agent_arrange_room({}, "train", plan)
        solver.refresh_current_room.assert_not_called()
        solver.choose_train.assert_called_once_with(
            ["干员A", "Current"], fast_mode=True, choose_error=0
        )
        self.assertEqual(solver.task.training_skipped_slots, {1})
        self.assertEqual(plan, {})
        self.assertEqual(result, {})

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_gate_read_failure_skips_when_not_following(self):
        """读失败且不跟随排班 → 跳过训练室，不盲目安排。"""
        plan = {"train": ["干员A", "干员B"]}
        solver = self._make_solver(plan)
        with (
            patch.object(base_schedule.config.conf, "enable_mastery", True),
            patch.object(
                base_schedule.config.conf, "assistant_follows_schedule", False
            ),
            patch(
                "arknights_mower.solvers.mastery_reader.read_room_state",
                side_effect=RuntimeError("读失败"),
            ),
        ):
            result = solver.agent_arrange_room({}, "train", plan)
        solver.turn_on_room_detail.assert_not_called()
        solver.back.assert_called_once_with()
        self.assertNotIn("train", plan)
        self.assertEqual(result, {})


class TestScanDispatchMastery(unittest.TestCase):
    """材料确认后只为首个就绪计划派发开始任务，已有训练时保留原任务。"""

    def _solver(self):
        solver = base_schedule.BaseSchedulerSolver()
        solver.task = None
        solver.tasks = []
        return solver

    def _idle_plan(self, pid=3, char_id="char_a", skill_index=1):
        return {
            "id": pid,
            "char_id": char_id,
            "char_name": "测试干员",
            "skill_index": skill_index,
            "skill_name": "二技能·测试技能",
            "target_level": 3,
            "status": "idle",
            "priority": 1,
        }

    @patch.object(base_schedule.BaseSchedulerSolver, "__init__", lambda x: None)
    def test_dispatch_scan_start_tasks_enqueues_for_idle_sufficient(self):
        solver = self._solver()
        idle = self._idle_plan()
        with (
            patch(
                "arknights_mower.utils.mastery_db.get_all_plans", return_value=[idle]
            ),
            patch.object(base_schedule.config.conf, "enable_mastery", True),
        ):
            base_schedule.BaseSchedulerSolver._dispatch_scan_start_tasks(
                solver,
                [{"char_id": "char_a", "skill_index": 1, "achievable": True}],
            )
        self.assertEqual(len(solver.tasks), 1)
        task = solver.tasks[0]
        self.assertEqual(task.type, TaskTypes.SKILL_UPGRADE)
        self.assertEqual(task.plan_key, "3")
        self.assertIn("开始训练", task.meta_data, "meta_data 是描述性标签，非逻辑标记")
        self.assertLessEqual(task.time, datetime.now() + timedelta(seconds=1))

    @patch.object(base_schedule.BaseSchedulerSolver, "__init__", lambda x: None)
    def test_dispatch_scan_start_tasks_skips_when_other_skill_is_training(self):
        solver = self._solver()
        idle_ok = self._idle_plan(pid=3, char_id="char_a", skill_index=1)
        idle_no_material = self._idle_plan(pid=4, char_id="char_b", skill_index=1)
        training = self._idle_plan(pid=5, char_id="char_c", skill_index=0)
        training["status"] = "training"
        with (
            patch(
                "arknights_mower.utils.mastery_db.get_all_plans",
                return_value=[idle_ok, idle_no_material, training],
            ),
        ):
            base_schedule.BaseSchedulerSolver._dispatch_scan_start_tasks(
                solver, [{"char_id": "char_a", "skill_index": 1}]
            )
        self.assertEqual(solver.tasks, [], "其他技能正在训练时不派发开始任务")

    @patch.object(base_schedule.BaseSchedulerSolver, "__init__", lambda x: None)
    def test_dispatch_scan_start_tasks_dedup_same_plan(self):
        # TASK-01：同计划恒 ≤1 条 SKILL_UPGRADE（按 plan_key 去重，重复扫描原地刷新）
        solver = self._solver()
        idle = self._idle_plan()
        with (
            patch(
                "arknights_mower.utils.mastery_db.get_all_plans", return_value=[idle]
            ),
        ):
            for _ in range(3):
                base_schedule.BaseSchedulerSolver._dispatch_scan_start_tasks(
                    solver, [{"char_id": "char_a", "skill_index": 1}]
                )
        upgrades = [t for t in solver.tasks if t.type == TaskTypes.SKILL_UPGRADE]
        self.assertEqual(len(upgrades), 1)

    @patch.object(base_schedule.BaseSchedulerSolver, "__init__", lambda x: None)
    def test_dispatch_scan_start_tasks_only_first_skill_despite_duplicate_rows(self):
        solver = self._solver()
        rows = [
            self._idle_plan(pid=1, char_id="char_a", skill_index=1),
            self._idle_plan(pid=2, char_id="char_a", skill_index=1),
            self._idle_plan(pid=3, char_id="char_a", skill_index=1),
            self._idle_plan(pid=4, char_id="char_b", skill_index=1),
        ]
        with (
            patch("arknights_mower.utils.mastery_db.get_all_plans", return_value=rows),
            patch.object(base_schedule.logger, "info") as info,
        ):
            base_schedule.BaseSchedulerSolver._dispatch_scan_start_tasks(
                solver,
                [
                    {"char_id": "char_a", "skill_index": 1},
                    {"char_id": "char_b", "skill_index": 1},
                ],
            )
        self.assertEqual(
            [t.plan_key for t in solver.tasks],
            ["1"],
            "重复行及其他技能均不增加开始任务",
        )
        self.assertTrue(
            any("已为 1 个" in c.args[0] for c in info.call_args_list),
            "日志里的 N 要与实际入队数一致",
        )

    @patch.object(base_schedule.BaseSchedulerSolver, "__init__", lambda x: None)
    def test_dispatch_scan_start_tasks_skips_key_managed_by_reconcile(self):
        # 同键已有 arranging/training/waiting_collect 的行（正被 reconcile 管着）→
        # 同键的重复 idle 行不该再去开训练
        solver = self._solver()
        managed = self._idle_plan(pid=1, char_id="char_a", skill_index=1)
        managed["status"] = "training"
        duplicate = self._idle_plan(pid=2, char_id="char_a", skill_index=1)
        with (
            patch(
                "arknights_mower.utils.mastery_db.get_all_plans",
                return_value=[managed, duplicate],
            ),
        ):
            base_schedule.BaseSchedulerSolver._dispatch_scan_start_tasks(
                solver, [{"char_id": "char_a", "skill_index": 1}]
            )
        self.assertEqual(solver.tasks, [], "该键已被 reconcile 管着，不再派发")

    @patch.object(base_schedule.BaseSchedulerSolver, "__init__", lambda x: None)
    def test_auto_schedule_mastery_after_scan_gates_on_enable_mastery(self):
        # §7.3 铁律 10「留」半边：OFF 时仓库扫描钩子（retry/auto_schedule/workshop）
        # 照跑；加工配置钩子在 OFF 时仅恢复手动配置。三个钩子被调 + dispatch 不被调
        # 钉死结构——把门误提到钩子前（failed 计划永不重置、idle 永不重排）套件会红。
        solver = self._solver()
        with (
            patch(
                "arknights_mower.utils.mastery_db.retry_failed_plans",
                return_value=0,
            ) as mock_retry,
            patch(
                "arknights_mower.utils.mastery_recommendation.auto_schedule_mastery_tasks",
                return_value={
                    "scheduled": [{"char_id": "char_a", "skill_index": 1}],
                    "skipped": [],
                },
            ) as mock_auto,
            patch(
                "arknights_mower.utils.workshop_automation.update_workshop_config",
                return_value=None,
            ) as mock_workshop,
            patch.object(
                base_schedule.BaseSchedulerSolver, "_dispatch_scan_start_tasks"
            ) as mock_dispatch,
            patch.object(base_schedule.config.conf, "enable_mastery", False),
        ):
            solver._auto_schedule_mastery_after_scan()
        self.assertEqual(solver.tasks, [], "OFF 时不入队开始训练任务")
        mock_retry.assert_called()
        mock_auto.assert_called()
        mock_workshop.assert_called()
        mock_dispatch.assert_not_called()

    @patch.object(base_schedule.BaseSchedulerSolver, "__init__", lambda x: None)
    def test_auto_schedule_mastery_after_scan_enqueues_when_on(self):
        solver = self._solver()
        idle = self._idle_plan()
        with (
            patch(
                "arknights_mower.utils.mastery_db.retry_failed_plans", return_value=0
            ),
            patch(
                "arknights_mower.utils.mastery_recommendation.auto_schedule_mastery_tasks",
                return_value={
                    "scheduled": [{"char_id": "char_a", "skill_index": 1}],
                    "skipped": [],
                },
            ),
            patch(
                "arknights_mower.utils.workshop_automation.update_workshop_config",
                return_value=None,
            ),
            patch(
                "arknights_mower.utils.mastery_db.get_all_plans", return_value=[idle]
            ),
            patch.object(base_schedule.config.conf, "enable_mastery", True),
        ):
            solver._auto_schedule_mastery_after_scan()
        self.assertEqual(len(solver.tasks), 1)
        self.assertEqual(solver.tasks[0].type, TaskTypes.SKILL_UPGRADE)


class TestGroupToFixPlan(unittest.TestCase):
    """组逻辑把已在岗成员塞进 fix_plan 是 no-op；叠加训练室纠错被抑制时
    fix_plan 永不收敛 → 排班死循环。已在岗成员应跳过，只写真正缺位的。"""

    @staticmethod
    def _op(room, index, current_room=None, current_index=None):
        o = MagicMock()
        o.room = room
        o.index = index
        o.current_room = current_room if current_room is not None else room
        o.current_index = current_index if current_index is not None else index
        return o

    def test_skips_members_already_in_static_slot(self):
        # 自动化组：褐果/桃金娘 被专精拉走（current_room=''），森蚺已在岗
        op_data = MagicMock()
        op_data.groups = {"自动化": ["褐果", "桃金娘", "森蚺"]}
        op_data.operators = {
            "褐果": self._op("train", 0, current_room="", current_index=-1),
            "桃金娘": self._op("train", 1, current_room="", current_index=-1),
            "森蚺": self._op("central", 2),
        }
        op_data.plan = {
            "train": [MagicMock(), MagicMock()],
            "central": [MagicMock(), MagicMock(), MagicMock()],
        }
        fix_plan = {}
        _add_group_to_fix_plan(fix_plan, op_data, "自动化")
        # 森蚺已在岗 → 不写进 fix_plan；缺位的训练室成员写入
        self.assertEqual(fix_plan, {"train": ["褐果", "桃金娘"]})

    def test_adds_member_not_in_static_slot(self):
        # 不在静态槽位（如在宿舍）的成员仍被拉回
        op_data = MagicMock()
        op_data.groups = {"自动化": ["褐果", "森蚺"]}
        op_data.operators = {
            "褐果": self._op("train", 0, current_room="dormitory_1", current_index=2),
            "森蚺": self._op("central", 2),
        }
        op_data.plan = {
            "train": [MagicMock()],
            "central": [MagicMock(), MagicMock(), MagicMock()],
        }
        fix_plan = {}
        _add_group_to_fix_plan(fix_plan, op_data, "自动化")
        self.assertIn("train", fix_plan)
        self.assertEqual(fix_plan["train"][0], "褐果")
        self.assertNotIn("central", fix_plan)


class TestDormShiftOffMerge(unittest.TestCase):
    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_plan_solver_keeps_work_and_dorm_in_one_shift_off_task(self):
        solver = BaseSchedulerSolver()
        solver._protected_training_slots = lambda: set()
        solver.op_data = SimpleNamespace(
            config=SimpleNamespace(free_room=False),
            operators={},
            dorm=[],
            print=lambda: "{}",
        )
        solver._prepare_shift_cycle = MagicMock()
        solver._refresh_deferred_product_reservations = MagicMock()
        solver._scan_card_moods = MagicMock()
        solver.task = None
        solver.tasks = []
        solver.find_next_task = MagicMock(return_value=None)
        solver.plan_metadata = MagicMock()
        solver.agent_get_mood = MagicMock(return_value="done")
        solver.backup_plan_solver = MagicMock()
        work_plan = {
            "meeting": ["陈", "初雪"],
            "dormitory_1": ["Current", "Current", "Free", "Current", "Current"],
        }

        def resting():
            solver.tasks.append(
                SchedulerTask(task_plan=work_plan, task_type=TaskTypes.SHIFT_OFF)
            )
            return work_plan

        solver.resting = resting
        dorm_plan = {"dormitory_1": ["Current", "Current", "银灰", "讯使", "Current"]}
        with (
            patch.object(base_schedule, "try_reorder", return_value=dorm_plan),
            patch.object(
                base_schedule,
                "dorm_candidates",
                return_value=SimpleNamespace(recovering=[], estimated_recovering=[]),
            ),
            patch.object(base_schedule, "try_workshop_tasks"),
            patch.object(base_schedule, "try_add_release_dorm"),
        ):
            solver.plan_solver()

        shift_off = [task for task in solver.tasks if task.type == TaskTypes.SHIFT_OFF]
        solver._scan_card_moods.assert_called_once()
        self.assertEqual(len(shift_off), 1)
        self.assertEqual(shift_off[0].plan["meeting"], ["陈", "初雪"])
        self.assertEqual(
            shift_off[0].plan["dormitory_1"],
            ["Current", "Current", "银灰", "讯使", "Current"],
        )

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_empty_dorm_fill_does_not_require_run_order_deferral(self):
        solver = BaseSchedulerSolver()
        solver.op_data = SimpleNamespace(
            config=SimpleNamespace(free_room=True),
        )
        order = SchedulerTask(task_type=TaskTypes.RUN_ORDER)
        solver.tasks = [order]
        fill_task = SchedulerTask(
            task_plan={
                "dormitory_1": ["Current", "Idle", "Current", "Current", "Current"]
            },
            task_type=TaskTypes.FILL_DORM,
        )
        with (
            patch.object(solver, "_prepare_shift_cycle"),
            patch.object(solver, "_plan_primary_recovery", return_value=True),
            patch.object(
                base_schedule, "vacant_dorm_slots", return_value={("dormitory_1", 1)}
            ),
            patch.object(
                base_schedule,
                "try_add_release_dorm",
                side_effect=lambda plan, time, op_data, tasks, **kwargs: tasks.append(
                    fill_task
                ),
            ) as fill,
        ):
            self.assertTrue(solver._fill_empty_dorms())
        fill.assert_called_once_with(
            {},
            None,
            solver.op_data,
            [order, fill_task],
            empty_only=True,
            reserved_names=set(),
            reserved_slots=set(),
        )


class TestDroneAccelerate(unittest.TestCase):
    """无人机加速面板首次点击未生效时不应误消费跑单任务。

    复现点：BaseSchedulerSolver.drone() 点击 bill_accelerate 后未确认加速面板
    打开就继续操作 all_in，首次点击未生效时会在详情页误触，甚至把未执行的跑单
    当成已完成。修复后由 _tap_drone_accelerate 先确认面板出现（有界重试）再操作，
    持续失败则抛异常，上层据此保留任务并按既有策略退避。
    """

    def test_factory_reserves_threshold_without_selecting_maximum(self):
        cases = [
            ("reserve", 250, 20, 0, True, False, 230),
            ("surplus", 71, 30, 0, True, False, 41),
            ("at_threshold", 20, 20, 0, True, False, None),
            ("below_threshold", 19, 20, 0, True, False, None),
            ("zero_threshold", 250, 0, 0, True, False, 250),
            ("no_run_orders", 250, 20, 0, False, False, 230),
            ("no_run_orders_surplus", 71, 30, 0, False, False, 41),
            ("no_run_orders_below", 29, 30, 0, False, False, None),
            ("not_customize", 250, 20, 7, True, True, 250),
            ("no_run_orders_at_threshold", 20, 20, 0, False, False, None),
            ("specialized_at_threshold", 20, 20, 7, False, True, 20),
        ]
        for (
            name,
            available,
            threshold,
            initial_selected,
            has_run_orders,
            not_customize,
            expected_spend,
        ) in cases:
            with self.subTest(name=name):
                solver = object.__new__(BaseSchedulerSolver)
                solver.recog = SimpleNamespace(w=1920, h=1080, gray="gray")
                solver.op_data = SimpleNamespace(
                    run_order_rooms=["room_1_1"] if has_run_orders else [],
                    is_orundum_trade_room=lambda room: False,
                )
                solver.digit_reader = MagicMock()
                solver.digit_reader.get_drone.return_value = available
                accelerate_scope = ((100, 100), (200, 200))
                maximum_scope = ((300, 300), (400, 400))
                selected = initial_selected
                spent = None
                operations = []

                def tap(poly, **kwargs):
                    nonlocal selected, spent
                    if poly == maximum_scope:
                        selected = available
                        operations.append("maximum")
                    elif poly in ((1320, 502), (1920 * 0.7, 1080 * 0.5)):
                        selected = min(available, selected + 1)
                        operations.append("increase")
                    elif poly == (1440, 864) or poly == accelerate_scope:
                        spent = selected
                        operations.append("confirm")

                with (
                    patch.object(
                        base_schedule.config,
                        "conf",
                        SimpleNamespace(drone_count_limit=threshold),
                    ),
                    patch.object(solver, "enter_room"),
                    patch.object(solver, "_wait_drone_interface"),
                    patch.object(solver, "_cache_facility_state_from_current_page"),
                    patch.object(solver, "find", return_value=accelerate_scope),
                    patch.object(solver, "tap", side_effect=tap),
                    patch.object(solver, "scene", return_value=Scene.INFRA_DETAILS),
                    patch.object(
                        solver, "_tap_drone_accelerate", return_value=maximum_scope
                    ) as open_panel,
                ):
                    solver.drone(
                        "room_1_2", not_customize=not_customize, not_return=True
                    )

                self.assertEqual(spent, expected_spend)
                if expected_spend is None:
                    self.assertEqual(operations, [])
                    open_panel.assert_not_called()
                else:
                    self.assertEqual(
                        operations,
                        (
                            ["increase"] * expected_spend
                            if not not_customize
                            else ["maximum"]
                        )
                        + ["confirm"],
                    )
                    open_panel.assert_called_once_with(
                        "manufacture_accelerate", "all_in"
                    )

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_tap_drone_accelerate_retries_when_first_attempt_fails(self):
        """首次点击 bill_accelerate 未打开面板时，重试后成功。"""
        solver = BaseSchedulerSolver()
        solver.recog = MagicMock()
        solver.recog.w = 1920
        solver.recog.h = 1080
        accelerate_scope = ((100, 100), (200, 200))
        all_in_scope = ((300, 300), (400, 400))

        find_results = [
            accelerate_scope,  # find(bill_accelerate)
            None,  # find(all_in) -> 面板未打开
            accelerate_scope,  # 重试前重新识别 bill_accelerate
            all_in_scope,  # find(all_in) -> 面板已打开
        ]
        taps = []

        with patch.object(solver, "find", side_effect=find_results):
            with patch.object(
                solver, "tap", side_effect=lambda poly, **kw: taps.append(poly)
            ):
                result = solver._tap_drone_accelerate("bill_accelerate", "all_in")

        self.assertEqual(result, all_in_scope)
        # 两次点击都是加速按钮：一次首次、一次重试
        self.assertEqual(taps, [accelerate_scope, accelerate_scope])

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_tap_drone_accelerate_raises_after_bounded_retries(self):
        """持续无法打开面板时，重试有界且抛出异常，上层据此保留任务。"""
        solver = BaseSchedulerSolver()
        solver.recog = MagicMock()
        accelerate_scope = ((100, 100), (200, 200))
        taps = []

        def fake_find(res, *args, **kwargs):
            return accelerate_scope if res == "bill_accelerate" else None

        with patch.object(solver, "find", side_effect=fake_find):
            with patch.object(
                solver, "tap", side_effect=lambda poly, **kw: taps.append(poly)
            ):
                with self.assertRaises(RecognizeError):
                    solver._tap_drone_accelerate(
                        "bill_accelerate", "all_in", max_retry=3
                    )

        # 有界重试：加速按钮只被点击 max_retry 次
        self.assertEqual(len(taps), 3)

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_tap_drone_accelerate_confirms_all_in_when_button_disappears(self):
        """加速按钮消失（面板已打开）时，确认 all_in 而非直接判失败。

        面板打开后加速按钮会被遮挡，此时不应把「识别不到按钮」当作失败，
        而是再确认一次 all_in。
        """
        solver = BaseSchedulerSolver()
        solver.recog = MagicMock()
        accelerate_scope = ((100, 100), (200, 200))
        all_in_scope = ((300, 300), (400, 400))

        find_sequence = [
            accelerate_scope,  # find(bill_accelerate) 初始命中
            None,  # find(all_in) -> 面板瞬时未识别到
            None,  # find(bill_accelerate) -> 按钮消失（面板已打开）
            all_in_scope,  # 再确认 find(all_in) -> 面板已打开
        ]
        taps = []

        with patch.object(solver, "find", side_effect=find_sequence):
            with patch.object(solver, "sleep"):
                with patch.object(
                    solver, "tap", side_effect=lambda poly, **kw: taps.append(poly)
                ):
                    result = solver._tap_drone_accelerate("bill_accelerate", "all_in")

        self.assertEqual(result, all_in_scope)
        self.assertEqual(taps, [accelerate_scope])

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_drone_factory_route_confirms_panel_before_accelerate(self):
        """制造站加速前同样确认加速面板打开。"""
        solver = BaseSchedulerSolver()
        solver.recog = MagicMock()
        solver.recog.w = 1920
        solver.recog.h = 1080
        solver.recog.gray = "gray"
        solver.op_data = MagicMock()
        solver.op_data.config = SimpleNamespace(drone_room=None, drone_count_limit=None)
        solver.op_data.run_order_rooms = []
        solver.op_data.is_orundum_trade_room.return_value = False
        solver.digit_reader = MagicMock()
        solver.digit_reader.get_drone.return_value = 150
        accelerate_scope = ((100, 100), (200, 200))
        all_in_scope = ((300, 300), (400, 400))

        with (
            patch.object(solver, "enter_room"),
            patch.object(
                solver,
                "find",
                side_effect=lambda res, **kw: (
                    accelerate_scope if res == "manufacture_accelerate" else None
                ),
            ),
            patch.object(solver, "_wait_drone_interface"),
            patch.object(solver, "tap"),
            patch.object(
                solver, "_tap_drone_accelerate", return_value=all_in_scope
            ) as mock_helper,
            patch.object(solver, "scene_graph_navigation"),
        ):
            solver.drone("factory", not_customize=True)

        # 制造站走确认面板的 helper，避免在详情页误触
        mock_helper.assert_called_once_with("manufacture_accelerate", "all_in")

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_infra_main_keeps_run_order_task_alive_across_two_passes(self):
        """无人机失败保留同一任务，下一轮只恢复实测原班后消费。"""
        room = "room_1_1"
        original = ["干员"]
        task = SchedulerTask(
            time=datetime.now(),
            task_plan={room: ["但书"]},
            task_type=TaskTypes.RUN_ORDER,
            meta_data=room,
            adjusted=True,  # 强制走「开始插拔」无人机跑单分支
        )
        solver = BaseSchedulerSolver()
        solver._protected_training_slots = lambda: set()
        solver.error = False
        solver.tasks = [task]
        solver.op_data = SimpleNamespace(
            dorm=[], operators={}, plan={}, all_dorms=lambda: []
        )
        solver.op_data.arrangement_group_transitions = (
            Operators.arrangement_group_transitions.__get__(solver.op_data)
        )
        arrangements = []
        original_time = task.time

        def fake_arrange_room(new_plan, room, plan, get_time=False):
            arrangements.append(plan[room].copy())
            inserting = bool(task.meta_data)
            if inserting:
                task.run_order_original_roster = {room: original.copy()}
                task.run_order_restore_pending = True
            del plan[room]  # 与真实 agent_arrange_room 一致：清空 self.task.plan
            return {room: original.copy()} if inserting else {}

        with (
            patch.object(solver, "find", return_value=((0, 0), (10, 10))),
            patch.object(
                solver, "agent_arrange_room", side_effect=fake_arrange_room
            ) as arrange_room,
            patch.object(solver, "drone", side_effect=RecognizeError("boom")) as drone,
            patch.object(base_schedule, "save_exception"),
        ):
            solver.task = task
            solver.refresh_connecting = True  # 跳过 run_order_grandet_mode 提前返回
            solver.infra_main()
            arrange_room.assert_called_once()
            drone.assert_called_once_with(room, not_customize=True)
            self.assertEqual(solver.tasks, [task])
            self.assertEqual(task.plan, {room: original})
            self.assertEqual(task.meta_data, "")
            self.assertTrue(task.run_order_restore_pending)
            self.assertFalse(solver.error)
            self.assertFalse(hasattr(task, "execution_failure"))
            self.assertEqual(task.time, original_time)
            self.assertIs(find_next_task(solver.tasks), task)

            solver.task = task
            solver.infra_main()

            self.assertEqual(arrange_room.call_count, 2)
            drone.assert_called_once_with(room, not_customize=True)
        self.assertEqual(arrangements, [["但书"], original])
        self.assertEqual(solver.tasks, [])
        self.assertEqual(task.plan, {})
        self.assertFalse(getattr(task, "run_order_restore_pending", False))
        self.assertFalse(hasattr(task, "run_order_original_roster"))
        self.assertFalse(solver.error)


if __name__ == "__main__":
    unittest.main()


class TestWorkshopMaterialScope(unittest.TestCase):
    def test_stale_queued_tasks_do_not_enter_processing_for_forbidden_recipes(self):
        from arknights_mower.utils.config.conf import RIICPart, WorkShopItem

        for name, material in [
            ("九色鹿", "双极纳米片"),
            ("蚀清", "双极纳米片"),
            ("莱伊", "糖聚块"),
        ]:
            with self.subTest(operator=name):
                solver = object.__new__(BaseSchedulerSolver)
                settings = [
                    RIICPart.WorkShopSetting(
                        operator=name, items=[WorkShopItem(item_names=[material])]
                    )
                ]
                # 库存变更可能让加工计划重算并替换整个配置，退出时恢复原对象。
                with (
                    patch.object(
                        base_schedule.config,
                        "conf",
                        base_schedule.config.Conf(workshop_settings=settings),
                    ),
                    patch.object(base_schedule.config, "save_conf"),
                    patch.object(base_schedule, "cultivateDepotSolver"),
                    patch.object(
                        base_schedule, "get_inventory_counts", return_value={}
                    ),
                    patch.object(base_schedule, "save_exception") as errors,
                    patch.object(solver, "factory_scene") as scene,
                ):
                    solver.generate_product(name)
                scene.assert_not_called()
                errors.assert_not_called()
                self.assertEqual(settings[0].items[0].item_names, [material])


class TestManualClueTask(unittest.TestCase):
    """手动「线索任务」由 infra_main 派发，与定时触发共用 clue_new()。

    前端下拉提交的是显示名，set_type_enum 只按 display_value 匹配、对不上会静默
    退化成空任务，所以名字契约和派发一起钉住。
    """

    def test_display_name_resolves_to_clue(self):
        self.assertIs(set_type_enum("线索任务"), TaskTypes.CLUE)

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_infra_main_dispatches_clue_task(self):
        task = SchedulerTask(
            time=datetime.now(), task_plan={}, task_type=TaskTypes.CLUE
        )
        solver = BaseSchedulerSolver()
        solver.task = task
        solver.tasks = [task]
        # __init__ 被 stub 掉，party_time 的 setter 需要 op_data 存在才能走下去
        solver.op_data = None
        solver._refresh_deferred_product_reservations = MagicMock()
        with (
            patch.object(solver, "find", return_value=((0, 0), (10, 10))),
            patch.object(solver, "clue_new") as clue_new,
            patch.object(solver, "skip") as skip,
        ):
            solver.infra_main()
        clue_new.assert_called_once_with()
        self.assertIsNotNone(solver.last_clue)  # 手动触发同样刷新定时器
        # 与定时触发共用同一条路径，收尾也要一致
        skip.assert_any_call(["collect_notification"])
        self.assertEqual(solver.tasks, [])  # 任务已消费


class TestSchedulerDispatchDeviceFailure(unittest.TestCase):
    def failures(self):
        return (
            SessionFailure(ReadinessResult("offline", "selected"), "offline"),
            TouchFailure(
                DeviceProfile(),
                "windows",
                BrokenPipeError("ACTION_UP"),
                delivery_unknown=True,
            ),
        )

    def make_solver(self):
        solver = object.__new__(BaseSchedulerSolver)
        solver.op_data = SimpleNamespace(operators={})
        solver.find = MagicMock(return_value=True)
        solver.skip = MagicMock()
        solver.tasks = []
        solver.error = False
        return solver

    def test_terminal_failure_preserves_current_task_and_stops_dispatch(self):
        for failure in self.failures():
            with self.subTest(failure=type(failure).__name__):
                solver = self.make_solver()
                task = SchedulerTask(
                    time=datetime.now(), task_plan={}, task_type=TaskTypes.CLUE
                )
                solver.task = task
                solver.tasks = [task]
                solver._run_clue_flow = MagicMock(side_effect=failure)
                with patch.object(base_schedule, "save_exception") as archive:
                    with self.assertRaises(type(failure)) as raised:
                        solver.infra_main()
                self.assertIs(raised.exception, failure)
                solver._run_clue_flow.assert_called_once_with()
                solver.skip.assert_not_called()
                archive.assert_not_called()
                self.assertEqual(solver.tasks, [task])
                self.assertIs(solver.task, task)

    def test_terminal_failure_in_planning_does_not_mark_plan_complete(self):
        for failure in self.failures():
            with self.subTest(failure=type(failure).__name__):
                solver = self.make_solver()
                solver.task = None
                solver.planned = False
                solver.no_pending_task = MagicMock(return_value=True)
                solver.agent_get_mood = MagicMock(side_effect=failure)
                solver.run_order_solver = MagicMock()
                solver.plan_solver = MagicMock()
                with patch.object(base_schedule, "save_exception") as archive:
                    with self.assertRaises(type(failure)) as raised:
                        solver.infra_main()
                self.assertIs(raised.exception, failure)
                solver.agent_get_mood.assert_called_once_with(skip_dorm=True)
                solver.run_order_solver.assert_not_called()
                solver.plan_solver.assert_not_called()
                solver.skip.assert_not_called()
                archive.assert_not_called()
                self.assertFalse(solver.planned)


class TestRunOrderCountdownTiming(unittest.TestCase):
    def setUp(self):
        self.conf = base_schedule.config.Conf(
            enable_mastery=False,
            run_order_grandet_mode={"enable": True, "buffer_time": 30},
            run_order_delay=1,
        )
        self.conf_patch = patch.object(base_schedule.config, "conf", self.conf)
        self.conf_patch.start()
        self.addCleanup(self.conf_patch.stop)
        self.capture_patch = patch.object(base_schedule.config, "screenshot_avg", None)
        self.capture_patch.start()
        self.addCleanup(self.capture_patch.stop)

    def make_solver(self, target="但书"):
        room = "room_1_1"
        solver = object.__new__(BaseSchedulerSolver)
        solver.task = SchedulerTask(
            time=datetime.now(),
            task_plan={room: [target]},
            task_type=TaskTypes.RUN_ORDER,
            meta_data=room,
        )
        solver.tasks = [solver.task]
        solver.op_data = MagicMock()
        solver.op_data.mood_calculation_enabled = False
        solver.op_data.run_order_rooms = {room: ["但书"]}
        solver.op_data.get_current_room.return_value = ["旧干员"]
        solver.recog = MagicMock()
        solver.recog.w = 1920
        solver.recog.h = 1080
        solver.waiting_scene = []
        solver._selection_profile_snapshot = SimpleNamespace(
            mode="xhigh",
            low_frame_rate=False,
            transition_timeout=2,
            screenshot_interval=100,
            poll_interval=0.1,
        )
        solver.enter_room = MagicMock()
        solver.back_to_infrastructure = MagicMock()
        solver.turn_on_room_detail = MagicMock()
        solver.refresh_current_room = MagicMock(return_value=["旧干员"])
        solver.ensure_dorm_recovery_order = MagicMock(return_value=False)
        solver.find = MagicMock(return_value=(100, 100))
        events = []
        solver.choose_agent = MagicMock(
            side_effect=lambda *_args, **_kw: events.append("choose")
        )
        solver.tap_confirm = MagicMock(side_effect=lambda *_: events.append("confirm"))

        def read_room(*_, observed_facilities=None):
            if not solver.choose_agent.call_count:
                events.append("roster")
                return [{"agent": "旧干员"}]
            events.append("verify")
            return [{"agent": target}]

        solver.get_agent_from_room = MagicMock(side_effect=read_room)
        solver.get_order_remaining_time = MagicMock(
            side_effect=lambda: events.append("countdown") or 120
        )
        solver.scene = MagicMock(return_value=Scene.INFRA_DETAILS)
        solver._reach_run_order_trade_page = MagicMock()
        solver.back = MagicMock(
            side_effect=lambda *args, **kwargs: setattr(
                solver.scene, "return_value", Scene.INFRA_MAIN
            )
        )
        solver.reset_room_time = MagicMock()
        return solver, room, events

    def test_agent_arrange_room_calibrates_time_before_check_in(self):
        """换人前重读并校准 task.time，确认入驻沿用校准后的倒计时。"""
        solver, room, events = self.make_solver()
        now = datetime(2026, 9, 26, 12)
        solver.turn_on_room_detail.side_effect = lambda *_: events.append("detail")
        solver._reach_run_order_trade_page.side_effect = lambda *_args, **_kwargs: (
            events.append("back")
        )
        solver._wait_for_run_order_selection = MagicMock()
        with patch.object(base_schedule, "datetime") as clock:
            clock.now.return_value = now
            result = solver.agent_arrange_room({}, room, solver.task.plan)
            self.assertEqual(solver.task.time, now + timedelta(seconds=60))
            # 使用实际确认逻辑，校准后应等到完成前 30 秒才确认。
            solver.sleep = MagicMock()
            solver.find.return_value = None
            BaseSchedulerSolver.tap_confirm(solver, room, result)

        self.assertEqual(
            events,
            [
                "detail",
                "roster",
                "countdown",
                "back",
                "detail",
                "choose",
                "confirm",
                "verify",
            ],
        )
        solver.get_order_remaining_time.assert_called_once_with()
        solver._wait_for_run_order_selection.assert_called_once_with(room, 90.0)
        self.assertEqual(result, {room: ["旧干员"]})

    def test_extra_room_target_stops_without_modifying_task(self):
        for cached, extra in itertools.product(
            (True, False), ("Current", "Free", "", "安哲拉")
        ):
            with self.subTest(cached=cached, extra=extra):
                solver, room, _ = self.make_solver(target="乌尔比安")
                solver.task.type = TaskTypes.SHIFT_ON
                original = ["乌尔比安", "幽灵鲨", extra]
                solver.task.plan = {room: original.copy()}
                solver.op_data.run_order_rooms = {}
                solver.tasks = []
                solver._can_refresh_idle_dorm_search = MagicMock(return_value=False)
                current = ["斑点", "夜烟"]
                solver.op_data.get_current_room.side_effect = (
                    lambda _room, bypass=False, current_index=None: (
                        current if cached or bypass else None
                    )
                )
                solver.refresh_current_room = (
                    BaseSchedulerSolver.refresh_current_room.__get__(solver)
                )
                with (
                    patch.object(base_schedule.config, "stop_mower") as stop,
                    patch.object(base_schedule.logger, "error") as error,
                ):
                    with self.assertRaisesRegex(
                        base_schedule.MowerExit, "排班超出当前设施的 2 个岗位"
                    ):
                        solver.agent_arrange_room({}, room, solver.task.plan)
                    stop.set.assert_called_once_with()
                    error.assert_called_once()
                self.assertEqual(solver.task.plan, {room: original})
                solver.enter_room.assert_called_once_with(room)
                solver.choose_agent.assert_not_called()
                solver.get_agent_from_room.assert_not_called()
                solver.recog.update.assert_not_called()
                solver.get_order_remaining_time.assert_not_called()

    def test_slow_confirmation_capture_preserves_configured_advance(self):
        solver, room, _ = self.make_solver()

        class Clock(datetime):
            @classmethod
            def now(cls):
                return cls.current

        Clock.current = Clock(2026, 10, 15, 9, 20)
        confirm_at = Clock.current + timedelta(seconds=90)
        solver.task.time = Clock.current + timedelta(seconds=60)
        state = {"captured": False, "confirmed": False}
        taps = []

        def invalidate():
            state["captured"] = False

        def find(name, **_kwargs):
            if not state["captured"]:
                Clock.current += timedelta(seconds=2)
                state["captured"] = True
            if name == ("room_detail" if state["confirmed"] else "confirm_blue"):
                return (100, 100)
            return None

        def sleep(seconds):
            Clock.current += timedelta(seconds=seconds)
            invalidate()

        def tap(*_args, **_kwargs):
            taps.append(Clock.current)
            state["confirmed"] = True
            invalidate()

        solver.recog.update.side_effect = invalidate
        solver.scene.return_value = Scene.INFRA_ARRANGE_ORDER
        solver.find.side_effect = find
        solver.sleep = MagicMock(side_effect=sleep)
        solver.tap = MagicMock(side_effect=tap)
        with (
            patch.object(base_schedule, "datetime", Clock),
            patch.object(base_schedule, "monotonic", lambda: Clock.now().timestamp()),
            patch.object(base_schedule.config, "screenshot_avg", 2000),
        ):
            BaseSchedulerSolver.tap_confirm(solver, room, {room: ["旧干员"]})

        self.assertEqual(taps, [confirm_at])
        self.assertGreater(solver.sleep.call_count, 1)
        self.assertTrue(all(call.args[0] <= 3 for call in solver.sleep.call_args_list))

    def make_order_with_retained_selection(self, submitted_agent="但书"):
        solver, room, _ = self.make_solver()
        self.enterContext(
            patch.object(base_schedule, "save_current_state", return_value=True)
        )
        solver.task.time -= timedelta(minutes=5)
        state = {"page": "selection", "physical": "旧干员"}
        observations = []
        confirmations = []

        def read_room(*_args, **_kwargs):
            self.assertNotEqual(state["page"], "connecting")
            observations.append(state["physical"])
            return [{"agent": state["physical"]}]

        def find(name, **_kwargs):
            if name == "connecting" and state["page"] == "connecting":
                return (100, 100)
            if name == "confirm_blue" and state["page"] == "selection":
                return (1768, 1015)
            if name == "room_detail" and state["page"] == "details":
                return (100, 100)
            return None

        def tap(*_args, **_kwargs):
            if state["page"] == "details":
                state["page"] = "selection"
                return
            self.assertEqual(state["page"], "selection")
            confirmations.append(state["physical"])
            state.update(page="connecting", physical=submitted_agent)

        def finish_submission():
            self.assertEqual(state["page"], "connecting")
            state["page"] = "selection"
            return True

        solver.get_agent_from_room.side_effect = read_room
        solver.find.side_effect = find
        solver.tap = MagicMock(side_effect=tap)
        solver.sleep = MagicMock()
        solver._wait_for_run_order_selection = MagicMock()
        solver.waiting_solver = MagicMock(side_effect=finish_submission)
        solver.scene.side_effect = lambda: {
            "selection": Scene.INFRA_ARRANGE_ORDER,
            "connecting": Scene.CONNECTING,
            "details": Scene.INFRA_DETAILS,
        }[state["page"]]
        solver.back.side_effect = lambda *_args, **_kwargs: state.update(page="details")
        solver.detect_room = MagicMock(return_value=room)
        solver.tap_confirm = BaseSchedulerSolver.tap_confirm.__get__(solver)
        return solver, room, observations, confirmations

    def test_submitted_order_still_showing_selection_is_verified_in_room(self):
        solver, room, observations, confirmations = (
            self.make_order_with_retained_selection()
        )

        with patch.object(base_schedule, "save_exception"):
            original = solver.agent_arrange_room({}, room, solver.task.plan)

        self.assertEqual(original, {room: ["旧干员"]})
        self.assertEqual(observations, ["旧干员", "但书"])
        self.assertEqual(confirmations, ["旧干员"])
        self.assertEqual(solver.task.plan, {})
        self.assertTrue(solver.task.run_order_restore_pending)
        solver.waiting_solver.assert_called_once_with()
        solver.choose_agent.assert_called_once()

    def test_submission_feedback_without_matching_roster_retains_restoration(self):
        for actual in ("旧干员", None):
            with self.subTest(actual=actual):
                solver, room, observations, confirmations = (
                    self.make_order_with_retained_selection(actual)
                )
                with patch.object(base_schedule, "save_exception"):
                    with self.assertRaisesRegex(Exception, "检测到安排干员未成功"):
                        solver.agent_arrange_room({}, room, solver.task.plan)

                self.assertEqual(observations, ["旧干员", actual])
                self.assertEqual(confirmations, ["旧干员"])
                self.assertEqual(solver.task.plan, {room: ["但书"]})
                self.assertEqual(
                    solver.task.run_order_original_roster, {room: ["旧干员"]}
                )
                self.assertTrue(solver.task.run_order_restore_pending)
                solver.choose_agent.assert_called_once()

    def test_two_slot_task_runs_after_extra_target_is_removed(self):
        solver, room, _ = self.make_solver(target="乌尔比安")
        solver.task.type = TaskTypes.SHIFT_ON
        solver.task.plan = {room: ["乌尔比安", "幽灵鲨"]}
        solver.op_data.run_order_rooms = {}
        solver.op_data.get_current_room.return_value = ["斑点", "夜烟"]
        solver.tasks = []
        solver._can_refresh_idle_dorm_search = MagicMock(return_value=False)
        solver.get_agent_from_room.side_effect = None
        solver.get_agent_from_room.return_value = [
            {"agent": name} for name in ["乌尔比安", "幽灵鲨"]
        ]
        result = solver.agent_arrange_room({}, room, solver.task.plan)
        self.assertEqual(result, {})
        self.assertEqual(solver.task.plan, {})
        solver.enter_room.assert_called_once_with(room)
        solver.choose_agent.assert_called_once()
        self.assertEqual(solver.choose_agent.call_args.args[0], ["乌尔比安", "幽灵鲨"])

    def test_terminal_device_failure_stops_arrangement_without_retry(self):
        for failure in (
            DeviceRecoveryError("recovery exhausted"),
            SessionFailure(ReadinessResult("offline", "selected"), "offline"),
            TouchFailure(
                DeviceProfile(),
                "windows",
                BrokenPipeError("ACTION_UP"),
                delivery_unknown=True,
            ),
        ):
            with self.subTest(failure=type(failure).__name__):
                solver, room, _ = self.make_solver()
                solver.choose_agent.side_effect = failure
                with patch.object(base_schedule, "save_exception"):
                    with self.assertRaises(type(failure)) as raised:
                        solver.agent_arrange_room({}, room, solver.task.plan)
                self.assertIs(raised.exception, failure)
                solver.choose_agent.assert_called_once()
                solver.tap_confirm.assert_not_called()
                solver.recog.update.assert_not_called()
                solver._reach_run_order_trade_page.assert_called_once_with(
                    room, order_list=False
                )
                solver.back.assert_not_called()
                self.assertIn(room, solver.task.plan)

    def test_outside_countdown_reports_miss_before_selection(self):
        for remaining in (0, -1, 660, 900):
            with self.subTest(remaining=remaining):
                solver, room, _ = self.make_solver()
                solver.get_order_remaining_time.side_effect = None
                solver.get_order_remaining_time.return_value = remaining
                original_time = solver.task.time
                original_plan = {
                    name: list(row) for name, row in solver.task.plan.items()
                }
                with (
                    patch.object(base_schedule, "send_message") as notify,
                    patch.object(base_schedule, "save_exception"),
                ):
                    with self.assertRaises(base_schedule.RunOrderMissed):
                        solver.agent_arrange_room({}, room, solver.task.plan)
                self.assertEqual(solver.task.time, original_time)
                self.assertEqual(solver.task.plan, original_plan)
                self.assertEqual(solver.tasks, [solver.task])
                solver.choose_agent.assert_not_called()
                solver.tap_confirm.assert_not_called()
                solver.reset_room_time.assert_called_once_with(room)
                notify.assert_called_once_with(
                    "检测到漏单：B101。",
                    subject="贸易站漏单提醒",
                    level="WARNING",
                    archive_screenshots=True,
                    screenshot_source=getattr(solver, "device", None),
                )

    def test_adjusted_order_can_continue_with_out_of_range_countdown(self):
        solver, room, events = self.make_solver()
        solver.task.adjusted = True
        solver.get_order_remaining_time.side_effect = lambda: (
            events.append("countdown") or 900
        )
        solver.agent_arrange_room({}, room, solver.task.plan)
        self.assertEqual(events, ["roster", "choose", "confirm", "verify"])
        solver.get_order_remaining_time.assert_not_called()
        self.assertEqual(solver.turn_on_room_detail.call_count, 1)
        solver.reset_room_time.assert_not_called()

    def test_resumed_arrangement_rechecks_countdown_before_selection(self):
        solver, room, events = self.make_solver()
        solver.task.arrangement_retry_room = room
        solver.task.arrangement_retry_count = 1
        original = solver.task.time
        result = solver.agent_arrange_room({}, room, solver.task.plan)
        self.assertEqual(result, {room: ["旧干员"]})
        self.assertIn("countdown", events)
        self.assertLess(events.index("countdown"), events.index("choose"))
        self.assertGreater(solver.task.time, original)
        solver.get_order_remaining_time.assert_called_once_with()

    def test_maintenance_order_keeps_advanced_time_with_nearby_countdown(self):
        solver, room, _ = self.make_solver()
        solver.task.adjusted = True
        solver.task.maintenance_advance_before_backup = True
        original_time = solver.task.time
        solver.get_order_remaining_time.side_effect = None
        solver.get_order_remaining_time.return_value = 453

        result = solver.agent_arrange_room({}, room, solver.task.plan)

        self.assertEqual(result, {room: ["旧干员"]})
        self.assertEqual(solver.task.time, original_time)
        solver.get_order_remaining_time.assert_not_called()
        solver.sleep = MagicMock()
        solver.find.return_value = None
        with patch.object(base_schedule, "datetime") as clock:
            clock.now.return_value = original_time
            BaseSchedulerSolver.tap_confirm(solver, room, result)
        solver.sleep.assert_not_called()

    def test_maintenance_primary_arrangement_does_not_run_order_countdown(self):
        for kind, target, remaining in itertools.product(
            (TaskTypes.SHIFT_ON, TaskTypes.SHIFT_OFF, TaskTypes.NOT_SPECIFIC),
            ("但书", "龙舌兰", "可露希尔"),
            (0, 453),
        ):
            with self.subTest(kind=kind, target=target, remaining=remaining):
                solver, room, _ = self.make_solver(target=target)
                solver.task.type = kind
                solver.op_data.run_order_rooms = {}
                solver._can_refresh_idle_dorm_search = MagicMock(return_value=False)
                solver.get_order_remaining_time.side_effect = None
                solver.get_order_remaining_time.return_value = remaining
                original_time = solver.task.time

                result = solver.agent_arrange_room({}, room, solver.task.plan)

                self.assertEqual(result, {})
                self.assertEqual(solver.task.plan, {})
                self.assertEqual(solver.task.time, original_time)
                solver.choose_agent.assert_called_once()
                solver.get_order_remaining_time.assert_not_called()
                solver.reset_room_time.assert_not_called()

    def test_ordinary_arrangement_confirms_without_order_wait(self):
        solver, room, _ = self.make_solver()
        solver.task.type = TaskTypes.SHIFT_ON
        solver.sleep = MagicMock()
        solver.find.return_value = None
        with patch.object(base_schedule, "datetime") as clock:
            clock.now.return_value = solver.task.time
            BaseSchedulerSolver.tap_confirm(solver, room, {room: ["旧干员"]})
        solver.sleep.assert_not_called()

    def test_non_buffer_mode_does_not_read_before_check_in(self):
        self.conf.run_order_grandet_mode.buffer_time = 0
        solver, room, events = self.make_solver()
        solver.agent_arrange_room({}, room, solver.task.plan)
        self.assertEqual(events, ["roster", "choose", "confirm", "verify"])
        solver.get_order_remaining_time.assert_not_called()

    def test_restoring_original_operators_does_not_read_before_check_in(self):
        solver, room, _ = self.make_solver(target="旧干员")
        solver.op_data.get_current_room.return_value = ["但书"]
        result = solver.agent_arrange_room({}, room, solver.task.plan, skip_enter=True)
        self.assertEqual(result, {})
        solver.choose_agent.assert_called_once()
        solver.get_order_remaining_time.assert_not_called()

    def test_observed_target_roster_skips_selection_and_countdown_calibration(self):
        solver, room, _ = self.make_solver()
        solver.op_data.get_current_room.return_value = ["但书"]
        solver.get_agent_from_room.side_effect = None
        solver.get_agent_from_room.return_value = [{"agent": "但书"}]
        original_time = solver.task.time

        result = solver.agent_arrange_room({}, room, solver.task.plan)

        self.assertEqual(result, {})
        self.assertEqual(solver.task.plan, {room: ["但书"]})
        self.assertEqual(solver.task.time, original_time)
        self.assertEqual(solver.tasks, [solver.task])
        self.assertFalse(getattr(solver.task, "run_order_restore_pending", False))
        solver.get_agent_from_room.assert_called_once_with(room)
        solver.choose_agent.assert_not_called()
        solver.tap_confirm.assert_not_called()
        solver.get_order_remaining_time.assert_not_called()
        solver.reset_room_time.assert_not_called()

    def test_other_trade_operators_cancel_stale_insertion_before_countdown(self):
        solver, room, _ = self.make_solver()
        solver.op_data.get_current_room.return_value = ["龙舌兰"]
        solver.get_agent_from_room.side_effect = None
        solver.get_agent_from_room.return_value = [{"agent": "龙舌兰"}]
        result = solver.agent_arrange_room({}, room, solver.task.plan)
        self.assertIs(result, False)
        self.assertEqual(solver.task.plan, {room: ["但书"]})
        self.assertTrue(solver.task.execution_failure)
        self.assertTrue(solver.task.run_order_staffing_wait)
        self.assertEqual(solver.tasks, [solver.task])
        solver.get_agent_from_room.assert_called_once_with(room)
        solver.choose_agent.assert_not_called()
        solver.get_order_remaining_time.assert_not_called()

    def test_selection_failure_preserves_roster_without_repeated_insertion(self):
        solver, room, _ = self.make_solver()
        solver.choose_agent.side_effect = RuntimeError("选人失败")
        with patch.object(base_schedule, "save_exception"):
            with self.assertRaisesRegex(RuntimeError, "选人失败"):
                solver.agent_arrange_room({}, room, solver.task.plan)
        solver.choose_agent.assert_called_once()
        solver.tap_confirm.assert_not_called()
        solver.get_agent_from_room.assert_called_once_with(room)
        solver.get_order_remaining_time.assert_called_once_with()
        self.assertEqual(solver.task.run_order_original_roster, {room: ["旧干员"]})
        self.assertTrue(solver.task.run_order_restore_pending)

    def test_order_selection_feedback_error_is_counted_without_retry(self):
        solver, room, _ = self.make_solver()
        solver.choose_agent.side_effect = AgentSelectionNotReady("排序反馈未到")
        with (
            patch.object(base_schedule, "save_exception"),
            patch.object(BaseSchedulerSolver, "record_selection_failure") as failure,
            patch.object(BaseSchedulerSolver, "record_selection_success") as success,
        ):
            with self.assertRaisesRegex(AgentSelectionNotReady, "排序反馈未到"):
                solver.agent_arrange_room({}, room, solver.task.plan)
        failure.assert_called_once_with()
        success.assert_not_called()
        solver.choose_agent.assert_called_once()
        solver.tap_confirm.assert_not_called()
        self.assertTrue(solver.task.run_order_restore_pending)

    def test_order_confirm_error_is_counted_without_repeated_insertion(self):
        solver, room, _ = self.make_solver()
        solver.tap_confirm.side_effect = RecognizeError(
            "干员确认点击未生效，返回房间重试"
        )
        with (
            patch.object(base_schedule, "save_exception"),
            patch.object(BaseSchedulerSolver, "record_selection_failure") as failure,
            patch.object(BaseSchedulerSolver, "record_selection_success") as success,
        ):
            with self.assertRaisesRegex(RecognizeError, "干员确认点击未生效"):
                solver.agent_arrange_room({}, room, solver.task.plan)

        failure.assert_called_once_with()
        success.assert_not_called()
        solver.choose_agent.assert_called_once()
        solver.tap_confirm.assert_called_once()
        solver.get_agent_from_room.assert_called_once_with(room)
        self.assertEqual(solver.task.run_order_original_roster, {room: ["旧干员"]})
        self.assertTrue(solver.task.run_order_restore_pending)

    def test_confirm_error_reconciled_as_success_clears_selection_failure(self):
        solver, room, _ = self.make_solver(target="目标干员")
        solver.task.type = TaskTypes.SHIFT_ON
        solver.task.meta_data = ""
        solver.op_data.run_order_rooms = {}
        solver._can_refresh_idle_dorm_search = MagicMock(return_value=False)
        solver.tap_confirm.side_effect = RecognizeError(
            "干员确认点击未生效，返回房间重试"
        )
        solver.scene.return_value = Scene.INFRA_MAIN
        solver.get_agent_from_room.side_effect = [
            [{"agent": "目标干员"}],
        ]

        with (
            patch.object(base_schedule, "save_exception"),
            patch.object(BaseSchedulerSolver, "record_selection_failure") as failure,
            patch.object(BaseSchedulerSolver, "record_selection_success") as success,
        ):
            solver.agent_arrange_room({}, room, solver.task.plan)

        failure.assert_called_once_with()
        success.assert_called_once_with()
        solver.choose_agent.assert_called_once()

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_agent_arrange_reads_countdown_after_arrangement_verification(self):
        """换人前校时不替代进驻校验后读取，接单仍使用新的倒计时。"""
        room = "room_1_1"
        task = SchedulerTask(
            time=datetime.now(),
            task_plan={room: ["Lancet-2"]},
            task_type=TaskTypes.RUN_ORDER,
            meta_data=room,
        )
        solver = BaseSchedulerSolver()
        solver.task = task
        solver.tasks = [task]
        solver.op_data = MagicMock()
        solver.op_data.run_order_rooms = {room: ["Lancet-2"]}
        solver.drone_room = "room_1_2"
        solver.waiting_scene = []
        solver.backup_plan_solver = MagicMock(return_value=False)
        events = []

        def arrange_room(_new_plan, _room, _plan, skip_enter=False, **_kwargs):
            events.append("restore" if skip_enter else "arranged_and_verified")
            return {room: ["Lancet-2"]}

        solver.agent_arrange_room = MagicMock(side_effect=arrange_room)
        solver.get_order_remaining_time = MagicMock(
            side_effect=lambda: events.append("countdown") or 5
        )
        solver.accept_order = MagicMock(
            side_effect=lambda *, verify: events.append("accept_order") or True
        )
        solver._wait_for_run_order_completion = MagicMock()
        solver._reach_run_order_trade_page = MagicMock()
        solver.sleep = MagicMock()
        solver.scene = MagicMock(return_value=Scene.INFRA_DETAILS)
        solver.find = MagicMock(return_value=None)

        with patch(
            "arknights_mower.solvers.mastery_support_runtime.refresh_after_central_change",
            side_effect=lambda *_: events.append("refresh"),
        ):
            solver.agent_arrange(task.plan)

        self.assertEqual(
            events,
            [
                "arranged_and_verified",
                "countdown",
                "accept_order",
                "restore",
                "refresh",
            ],
        )
        solver.get_order_remaining_time.assert_called_once_with()

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_changed_countdown_reports_miss_and_restores_original_roster(self):
        room = "room_1_1"
        task = SchedulerTask(
            time=datetime.now(),
            task_plan={room: ["Lancet-2"]},
            task_type=TaskTypes.RUN_ORDER,
            meta_data=room,
        )
        solver = BaseSchedulerSolver()
        solver.task = task
        solver.tasks = [task]
        solver.op_data = MagicMock()
        solver.op_data.run_order_rooms = {room: ["Lancet-2"]}
        solver.drone_room = "room_1_2"
        solver.waiting_scene = []
        solver.backup_plan_solver = MagicMock(return_value=False)
        solver.agent_arrange_room = MagicMock(return_value={room: ["Lancet-2"]})
        solver.get_order_remaining_time = MagicMock(return_value=120)
        solver.accept_order = MagicMock()
        solver._reach_run_order_trade_page = MagicMock()
        solver.find = MagicMock(return_value=None)

        with (
            patch.object(base_schedule.logger, "error") as error,
            patch.object(base_schedule, "save_exception") as save_exception,
            patch.object(base_schedule, "send_message") as send_message,
        ):
            with self.assertRaises(base_schedule.RunOrderMissed):
                solver.agent_arrange(task.plan)

        error.assert_called_once()
        save_exception.assert_called_once()
        send_message.assert_called_once_with(
            "检测到漏单：B101。",
            subject="贸易站漏单提醒",
            level="WARNING",
            archive_screenshots=True,
            screenshot_source=getattr(solver, "device", None),
        )
        solver.accept_order.assert_called_once_with(verify=True)
        self.assertEqual(solver.agent_arrange_room.call_count, 2)


class TestClueProductCompleteWait(unittest.TestCase):
    """测试会客室处理线索流程中等待产物收取提示消失的逻辑。"""

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_detect_product_complete_searches_credit_and_info(self):
        solver = BaseSchedulerSolver()
        queried = []

        def mock_find(res, **kwargs):
            queried.append(res)
            return None

        solver.find = mock_find
        solver.detect_product_complete()
        self.assertIn("infra_credit_complete", queried)
        self.assertIn("infra_info_complete", queried)

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_wait_product_complete_stops_on_timeout(self):
        solver = BaseSchedulerSolver()
        solver.sleep = MagicMock()
        solver.detect_product_complete = MagicMock(
            return_value=((1400, 100), (1500, 200))
        )

        # 验证有产物提示但持续存在时，达到 max_retries 后返回 False 并退出，不会死循环
        result = solver.wait_product_complete(max_retries=3)
        self.assertFalse(result)
        self.assertEqual(solver.sleep.call_count, 3)

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_wait_product_complete_succeeds_when_cleared(self):
        solver = BaseSchedulerSolver()
        solver.sleep = MagicMock()
        # 第一次有提示，第二次消失
        solver.detect_product_complete = MagicMock(
            side_effect=[((1400, 100), (1500, 200)), None]
        )

        result = solver.wait_product_complete(max_retries=5)
        self.assertTrue(result)
        self.assertEqual(solver.sleep.call_count, 1)

    def test_detect_product_complete_with_actual_fixtures(self):
        """用真实截图分别验证新增的信用与情报模板。"""
        fixtures_dir = Path(__file__).parent / "fixtures" / "clue"
        credit_fixture = fixtures_dir / "clue_credit_prompt.png"
        info_fixture = fixtures_dir / "clue_info_prompt.png"

        self.assertTrue(credit_fixture.exists())
        self.assertTrue(info_fixture.exists())

        mixin = BaseMixin()
        dummy_device = MagicMock()
        scope = ((1230, 0), (1920, 1080))

        # 测试 credit 提示截图
        with open(credit_fixture, "rb") as f:
            recog_credit = Recognizer(dummy_device, f.read())
        mixin.find = recog_credit.find
        self.assertIsNotNone(
            recog_credit.find("infra_credit_complete", scope=scope, score=0.1)
        )
        self.assertIsNotNone(mixin.detect_product_complete())

        # 测试 info 提示截图
        with open(info_fixture, "rb") as f:
            recog_info = Recognizer(dummy_device, f.read())
        mixin.find = recog_info.find
        self.assertIsNotNone(
            recog_info.find("infra_info_complete", scope=scope, score=0.1)
        )
        self.assertIsNotNone(mixin.detect_product_complete())

    def test_product_wait_rejects_archived_room_edges_and_accepts_collection(self):
        from arknights_mower.utils.matcher import Matcher

        fixtures = Path(__file__).parent / "fixtures"
        frame = (
            fixtures / "recycling" / "reward_notifications_20261018.jpg"
        ).read_bytes()
        solver = object.__new__(BaseSchedulerSolver)
        solver.recog = Recognizer(MagicMock(), frame)
        self.assertIsNotNone(solver.detect_product_complete())
        solver.sleep = MagicMock()
        # 归档 JPEG 有损；回放 B302 和宿舍1原始帧在日志中记录的匹配分数。
        for rect, scores in (
            (
                [[1242, 372], [1365, 462]],
                (0.14511041009463724, 0, 0.25, 0.13121952540904308),
            ),
            (
                [[1492, 1000], [1641, 1056]],
                (0.15748031496062992, 0, -0.5625, 0.1427088705081985),
            ),
        ):
            with (
                self.subTest(rect=rect),
                patch.object(Matcher, "score", return_value=(rect, scores)),
            ):
                self.assertTrue(solver.wait_product_complete())
                solver.sleep.assert_not_called()

    def test_live_credit_prompt_appears_and_clears(self):
        """实机截图：接收线索后提示出现，消失后才能继续。"""
        fixtures_dir = Path(__file__).parent / "fixtures" / "clue"
        scope = ((1230, 0), (1920, 1080))
        dummy_device = MagicMock()

        def recog(name):
            screenshot = (fixtures_dir / name).read_bytes()
            return Recognizer(dummy_device, screenshot)

        room = recog("clue_live_room_details.png")
        before = recog("clue_live_receive_before.png")
        prompt = recog("clue_live_credit_prompt.png")
        after = recog("clue_live_receive_after.png")
        mixin = BaseMixin()

        for frame in (room, before, after):
            mixin.find = frame.find
            self.assertIsNone(mixin.detect_product_complete())

        mixin.find = prompt.find
        self.assertIsNotNone(
            prompt.find("infra_credit_complete", scope=scope, score=0.1)
        )
        mixin.sleep = MagicMock(
            side_effect=lambda _: setattr(mixin, "find", after.find)
        )
        self.assertTrue(mixin.wait_product_complete())
        mixin.sleep.assert_called_once_with(1)

    def test_live_party_time_read_from_adb_screenshot(self):
        """实机截图：展开交流详情后读取真实倒计时。"""
        from arknights_mower.utils import rapidocr
        from arknights_mower.utils.image import bytes2img
        from arknights_mower.utils.rapidocr import create_engine

        fixtures_dir = Path(__file__).parent / "fixtures" / "clue"
        before_data = (fixtures_dir / "clue_live_party_before.png").read_bytes()
        time_data = (fixtures_dir / "clue_live_party_time.png").read_bytes()
        device = MagicMock()
        before = Recognizer(device, before_data)
        self.assertIsNotNone(before.find("clue/check_party"))

        device.screencap.return_value = (
            time_data,
            bytes2img(time_data),
            bytes2img(time_data, True),
        )
        solver = BaseSchedulerSolver(device=device, recog=Recognizer(device, time_data))
        with patch.object(rapidocr, "engine", create_engine()):
            start = datetime.now()
            end = solver.read_party_time()

        self.assertIsNotNone(end)
        self.assertAlmostEqual(
            (end - start).total_seconds(),
            18 * 3600 + 46 * 60 + 14,
            delta=2,
        )
        device.screencap.assert_called_once()

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_clue_new_waits_for_product_complete(self):
        solver = BaseSchedulerSolver()
        solver.tasks = []
        solver.leifeng_mode = False
        solver.clue_count = 0
        solver.clue_count_limit = 0
        solver._run_clue_shop = MagicMock()
        solver.scene_graph_navigation = MagicMock()
        solver.enter_room = MagicMock()
        solver.recog = MagicMock()
        solver.tap_element = MagicMock()
        solver.sleep = MagicMock()
        solver.backup_plan_solver = MagicMock()
        solver.set_detected_party_time = MagicMock()
        solver._read_placed_clue_numbers = MagicMock(return_value=frozenset())
        solver._clue_credit_enabled = MagicMock(return_value=False)
        solver._clue_access_record_visible = MagicMock(return_value=False)

        # 画面随点击切换；重复识别当前画面不能推进流程。
        ui = SimpleNamespace(scene=Scene.INFRA_DETAILS, entry_visible=False)
        board_pos = (500, 500)
        solver.scene = MagicMock(side_effect=lambda: ui.scene)
        events = []

        def mock_find(name, **kwargs):
            if (
                name == "clue/message_board"
                and ui.scene == Scene.INFRA_DETAILS
                and ui.entry_visible
            ):
                return board_pos
            return None

        def mock_tap(pos, **kwargs):
            if pos == (680, 1000):
                self.assertEqual(ui.scene, Scene.INFRA_DETAILS)
                ui.entry_visible = True
            elif pos == board_pos:
                self.assertEqual(ui.scene, Scene.INFRA_DETAILS)
                self.assertTrue(ui.entry_visible)
                events.append("open_message_board")
                ui.scene = Scene.CLUE_MESSAGE_BOARD
            elif pos == (330, 1000):
                ui.scene = Scene.INFRA_CONFIDENTIAL
            elif pos == (1799, 578):
                ui.scene = Scene.CLUE_GIVE_AWAY
            elif pos == (1868, 54):
                ui.scene = Scene.INFRA_CONFIDENTIAL
            else:
                self.fail(f"出现未预期的点击：{pos}")

        solver.find = MagicMock(side_effect=mock_find)
        solver.tap = MagicMock(side_effect=mock_tap)
        solver.ctap = MagicMock(side_effect=mock_tap)
        solver.back = MagicMock(
            side_effect=lambda: setattr(ui, "scene", Scene.INFRA_DETAILS)
        )
        solver.read_party_time = MagicMock(
            side_effect=lambda: events.append("read_party_time")
        )

        wait_calls = []

        def mock_wait_product(*, log_group=None):
            self.assertEqual(log_group, "clue")
            wait_calls.append("wait_product_complete")
            events.append("wait_product_complete")
            return True

        def read_inventory():
            self.assertEqual(ui.scene, Scene.CLUE_GIVE_AWAY)
            events.append("read_inventory")
            return 0, 10

        solver._read_clue_gift_capacity = read_inventory
        solver.wait_product_complete = MagicMock(side_effect=mock_wait_product)

        with patch.object(base_schedule, "save_exception") as save_exception:
            solver.clue_new()

        save_exception.assert_not_called()
        self.assertEqual(len(wait_calls), 3)
        self.assertEqual(
            events,
            [
                "wait_product_complete",
                "open_message_board",
                "wait_product_complete",
                "read_inventory",
                "wait_product_complete",
                "read_party_time",
            ],
        )
        solver._run_clue_shop.assert_called_once_with()

    @patch.object(BaseSchedulerSolver, "__init__", lambda x: None)
    def test_clue_new_logs_scene_identifiers_at_debug(self):
        solver = BaseSchedulerSolver()
        solver.tasks = []
        solver.leifeng_mode = False
        solver.clue_count = 0
        solver.clue_count_limit = 0
        solver._run_clue_shop = MagicMock()
        solver.scene_graph_navigation = MagicMock()
        solver.enter_room = MagicMock()
        solver.recog = MagicMock()
        solver.tap = MagicMock()
        solver.ctap = MagicMock()
        solver.back = MagicMock()
        solver.sleep = MagicMock()
        solver.waiting_solver = MagicMock()
        solver.wait_product_complete = MagicMock(return_value=True)
        solver.backup_plan_solver = MagicMock()
        solver.set_detected_party_time = MagicMock()
        solver.read_party_time = MagicMock(return_value=None)
        solver._read_placed_clue_numbers = MagicMock(return_value=frozenset())
        solver._read_clue_gift_capacity = MagicMock(return_value=(0, 10))
        solver._give_one_placed_clue = MagicMock()
        solver._open_clue_message_board = MagicMock(return_value=False)
        solver._clue_credit_enabled = MagicMock(return_value=False)
        visible = {"clue/icon_notification", "clue/check_party"}
        solver.find = MagicMock(
            side_effect=lambda name, **kwargs: (0, 0) if name in visible else None
        )
        # 依次经过每个只记录场景标识的分支，最后完成全部线索任务。
        solver.scene = MagicMock(
            side_effect=[
                Scene.INFRA_DETAILS,  # 信息板未打开，完成信息板任务
                Scene.CLUE_MESSAGE_BOARD,
                Scene.CLUE_DAILY,  # 今日线索已领取，点 X 退出
                Scene.CLUE_RECEIVE,  # 当前任务不是接收，退出
                Scene.CLUE_PLACE,  # 没有可摆放的线索，完成摆放
                Scene.CLUE_SUMMARY,
                Scene.LOADING,
                Scene.INFRA_DETAILS,
                Scene.INFRA_CONFIDENTIAL,  # 没有新的每日线索
                Scene.INFRA_CONFIDENTIAL,  # 没有新的好友线索
                Scene.INFRA_CONFIDENTIAL,  # 读取板上编号后打开赠送页
                Scene.CLUE_GIVE_AWAY,
                Scene.INFRA_CONFIDENTIAL,
                Scene.INFRA_DETAILS,  # 线索交流未开启
            ]
        )

        with (
            patch.object(base_schedule, "save_exception") as save_exception,
            self.assertLogs(base_schedule.logger, "DEBUG") as captured,
        ):
            solver.clue_new()

        save_exception.assert_not_called()
        levels = {}
        for record in captured.records:
            levels.setdefault(record.getMessage(), set()).add(record.levelname)
        for identifier in (
            "INFRA_DETAILS",
            "tap",
            "CLUE_MESSAGE_BOARD",
            "INFRA_CONFIDENTIAL",
            "CLUE_DAILY",
            "CLUE_RECEIVE",
            "CLUE_PLACE",
            "CLUE_SUMMARY",
            "waiting_scene",
        ):
            self.assertEqual(levels.get(identifier), {"DEBUG"}, identifier)
        for message in ("基建：线索", "线索交流未开启或已结束"):
            self.assertEqual(levels[message], {"INFO"}, message)
