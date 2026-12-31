import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import arknights_mower.solvers.base_schedule as base_schedule
from arknights_mower.solvers import local_operation_execution
from arknights_mower.solvers.base_schedule import BaseSchedulerSolver
from arknights_mower.solvers.base_scheduler import (
    maa_execution,
    maa_parameters,
    maa_session,
)
from arknights_mower.tests.maa_process_helpers import fake_sdk_worker
from arknights_mower.utils.config.device_profile import DeviceProfile
from arknights_mower.utils.device.recovery import DeviceRecoveryError
from arknights_mower.utils.device.session import (
    ReadinessResult,
    SessionFailure,
)
from arknights_mower.utils.device.touch_backend import TouchFailure
from arknights_mower.utils.scheduler_task import SchedulerTask


class TestSchedulerTerminalDeviceFailures(unittest.TestCase):
    def test_recovered_idle_failure_returns_to_device_recovery_without_maa_mail(self):
        from arknights_mower.tests import device_session_tests as device_fakes

        harness = device_fakes.DeviceSessionTests()
        harness.setUp()
        harness.adb.rows, harness.adb.boot = [("USB-A", "device")], "1"
        self.assertTrue(harness.control.start().ok)
        self.addCleanup(harness.control.close)
        failure = ConnectionError(b"device 'USB-A' not found")
        query = MagicMock(side_effect=failure)
        solver = self.make_solver()
        solver.rest_until_next_task = MagicMock(
            side_effect=lambda: harness.control.execute(query).unwrap()
        )
        conf = SimpleNamespace(
            maa_gap=4,
            RG=False,
            SSS=False,
            RCL=False,
            RA=False,
            SF=False,
            maa_rg_sleep_min="12:00",
            maa_rg_sleep_max="12:00",
        )
        with (
            patch.object(base_schedule.config, "conf", conf),
            patch.object(maa_execution, "send_message") as notify,
            patch.object(maa_execution, "save_exception") as archive,
        ):
            with self.assertRaises(ConnectionError) as raised:
                solver.maa_plan_solver()
        self.assertIs(raised.exception, failure)
        self.assertEqual(harness.control._readiness.state, "ready")
        query.assert_called_once()
        notify.assert_not_called()
        archive.assert_not_called()
        solver._idle_sleep.assert_not_called()

    def failures(self):
        return (
            DeviceRecoveryError("recovery exhausted"),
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
        solver.MAA = None
        solver.device = MagicMock()
        solver.recog = MagicMock()
        solver.last_execution = {"maa": datetime.now()}
        solver.tasks = [SimpleNamespace(time=datetime.now() + timedelta(hours=1))]
        solver.local_operation_followup_time = None
        solver._idle_sleep = MagicMock()
        solver.check_current_focus = MagicMock()
        return solver

    def test_terminal_failure_after_idle_is_not_reported_as_maa_error(self):
        for failure in self.failures():
            with self.subTest(failure=type(failure).__name__):
                solver = self.make_solver()
                solver.rest_until_next_task = MagicMock(side_effect=failure)
                conf = SimpleNamespace(
                    maa_gap=4,
                    RG=False,
                    SSS=False,
                    RCL=False,
                    RA=False,
                    SF=False,
                    maa_rg_sleep_min="12:00",
                    maa_rg_sleep_max="12:00",
                )
                with (
                    patch.object(base_schedule.config, "conf", conf),
                    patch.object(maa_execution, "send_message") as notify,
                    patch.object(maa_execution, "save_exception") as archive,
                ):
                    with self.assertRaises(type(failure)) as raised:
                        solver.maa_plan_solver()
                self.assertIs(raised.exception, failure)
                solver.rest_until_next_task.assert_called_once_with()
                solver._idle_sleep.assert_not_called()
                solver.device.exit.assert_not_called()
                solver.check_current_focus.assert_not_called()
                notify.assert_not_called()
                archive.assert_not_called()

    def test_terminal_failure_in_local_solver_does_not_exit_or_relaunch_game(self):
        for failure in self.failures():
            with self.subTest(failure=type(failure).__name__):
                solver = self.make_solver()
                solver.mower_stage_plan = MagicMock(side_effect=failure)
                with (
                    patch.object(local_operation_execution, "send_message") as notify,
                    patch.object(
                        local_operation_execution, "save_exception"
                    ) as archive,
                ):
                    with self.assertRaises(type(failure)) as raised:
                        solver.mower_plan_solver(one_time=True)
                self.assertIs(raised.exception, failure)
                solver.device.exit.assert_not_called()
                solver.check_current_focus.assert_not_called()
                notify.assert_not_called()
                archive.assert_not_called()


class MaaErrorNoExitTests(unittest.TestCase):
    """MAA 异常清理不额外关闭游戏，清理后由统一收尾执行用户的空闲设置。"""

    def setUp(self):
        # 未预期的异常必须使测试失败，不能进入真实休眠或被吞掉后假通过。
        # 检查预期异常的用例在自己的 with 中覆盖这两个 mock。
        self.unexpected_idle = self.enterContext(
            patch.object(BaseSchedulerSolver, "_idle_sleep")
        )
        self.unexpected_error = self.enterContext(
            patch.object(maa_execution, "save_exception")
        )
        self.enterContext(
            patch.object(maa_session, "save_exception", self.unexpected_error)
        )
        self.enterContext(patch.object(maa_session, "battle_inventory_active"))
        self.addCleanup(self.unexpected_idle.assert_not_called)
        self.addCleanup(self.unexpected_error.assert_not_called)

    def test_initialize_maa_uses_the_sessions_verified_adb(self):
        for configured_adb in ("", "missing-manual-adb"):
            with (
                self.subTest(configured_adb=configured_adb),
                tempfile.TemporaryDirectory() as maa_path,
            ):
                solver = BaseSchedulerSolver.__new__(BaseSchedulerSolver)
                solver.device = SimpleNamespace(
                    client=SimpleNamespace(adb_bin="sdk-adb", device_id="USB-123")
                )
                asst = MagicMock()
                asst.return_value.connect.return_value = True
                asst.return_value.get_version.return_value = "v6.19.0-beta.1"
                Path(maa_path, "MaaCore.dll").write_bytes(b"offline core")
                response = MagicMock()
                response.__enter__.return_value.content = (
                    b'{"YW-8": {"algorithm": "JustReturn"}}'
                )
                conf = SimpleNamespace(
                    maa_path=maa_path,
                    maa_adb_path=configured_adb,
                    maa_touch_option="maatouch",
                    maa_conn_preset="General",
                )
                # 先载入工作进程模块，再保存模块快照，避免后续用例使用旧模块引用。
                with (
                    patch.object(base_schedule.config, "conf", conf),
                    patch.dict(maa_session.os.environ, {"MOWER_ANDROID": "0"}),
                    patch.object(sys, "path", list(sys.path)),
                    patch(
                        "arknights_mower.utils.maa_process.MaaProcess", fake_sdk_worker
                    ),
                    patch.dict(
                        sys.modules,
                        {
                            "asst": MagicMock(),
                            "asst.asst": SimpleNamespace(Asst=asst),
                            "asst.utils": SimpleNamespace(
                                InstanceOptionType=SimpleNamespace(touch_type=2),
                                Message=int,
                            ),
                        },
                    ),
                    patch.object(maa_session.requests, "get", return_value=response),
                    patch.object(maa_session, "guard_adb") as guard,
                    patch(
                        "arknights_mower.utils.maa_runtime.read_installed_version",
                        return_value="v6.19.0-beta.1",
                    ),
                ):
                    solver.initialize_maa()
                    solver.MAA.stop()
                guard.assert_called_once_with("sdk-adb", timeout=10)
                asst.return_value.connect.assert_called_once_with(
                    "sdk-adb", "USB-123", "General"
                )

    @patch.object(BaseSchedulerSolver, "__init__", lambda self: None)
    def test_initialize_maa_failure_does_not_exit_game(self):
        # 初始化失败只清理和通知；空闲动作交给统一收尾。
        solver = BaseSchedulerSolver()
        solver.device = MagicMock()
        solver.recog = MagicMock()
        solver.last_execution = {"maa": None}
        solver.tasks = [SimpleNamespace(time=datetime.now() + timedelta(hours=1))]
        with (
            patch.object(base_schedule.config, "conf", SimpleNamespace(maa_gap=4)),
            patch.object(solver, "back_to_index"),
            patch.object(
                solver, "initialize_maa", side_effect=RuntimeError("MAA 连接失败")
            ),
            patch.object(solver, "rest_until_next_task") as rest,
            patch.object(maa_execution, "send_message") as send_message,
            patch.object(maa_execution, "save_exception"),
        ):
            solver.maa_plan_solver()

        solver.device.exit.assert_not_called()
        solver.device.check_current_focus.assert_not_called()
        rest.assert_called_once_with()
        # 出错的 MAA 实例被释放
        self.assertIsNone(solver.MAA)
        # 仍然通知用户（原有错误通知保留）
        send_message.assert_any_call("MAA 连接失败", "MAA 调用出错", level="ERROR")

    @patch.object(BaseSchedulerSolver, "__init__", lambda self: None)
    def test_task_dispatch_failure_does_not_exit_game(self):
        # 下发失败同样不在异常清理中重启游戏。
        solver = BaseSchedulerSolver()
        solver.device = MagicMock()
        solver.recog = MagicMock()
        solver.last_execution = {"maa": None}
        solver.tasks = [SimpleNamespace(time=datetime.now() + timedelta(hours=1))]
        with (
            patch.object(base_schedule.config, "conf", SimpleNamespace(maa_gap=4)),
            patch.object(solver, "back_to_index"),
            patch.object(solver, "initialize_maa"),
            patch.object(
                solver, "append_maa_task", side_effect=RuntimeError("任务下发失败")
            ),
            patch.object(solver, "rest_until_next_task") as rest,
            patch.object(maa_execution, "send_message") as send_message,
            patch.object(maa_execution, "save_exception"),
        ):
            solver.maa_plan_solver()

        solver.device.exit.assert_not_called()
        solver.device.check_current_focus.assert_not_called()
        rest.assert_called_once_with()
        send_message.assert_any_call("任务下发失败", "MAA 调用出错", level="ERROR")

    @patch.object(BaseSchedulerSolver, "__init__", lambda self: None)
    def test_error_path_resets_scene_timer_before_idle_handoff(self):
        # 旧场景观测在异常收尾前失效，空闲期间不沿用旧场景计时。
        solver = BaseSchedulerSolver()
        solver.device = MagicMock()
        solver.recog = MagicMock()
        solver.recog.last_scene = "previous-scene"
        solver.last_execution = {"maa": None}
        solver.tasks = [SimpleNamespace(time=datetime.now() + timedelta(hours=1))]
        captured = {}

        def _capture():
            captured["last_scene"] = solver.recog.last_scene

        with (
            patch.object(base_schedule.config, "conf", SimpleNamespace(maa_gap=4)),
            patch.object(solver, "back_to_index"),
            patch.object(
                solver, "initialize_maa", side_effect=RuntimeError("MAA 连接失败")
            ),
            patch.object(solver, "rest_until_next_task", side_effect=_capture),
            patch.object(maa_execution, "send_message"),
            patch.object(maa_execution, "save_exception"),
        ):
            solver.maa_plan_solver()

        self.assertIsNone(captured["last_scene"])
        solver.device.exit.assert_not_called()

    @patch.object(BaseSchedulerSolver, "__init__", lambda self: None)
    def test_long_task_completion_does_not_report_error_or_retry(self):
        # 长任务自行结束不构成故障；调度器不追加错误日志或错误通知。
        solver = BaseSchedulerSolver()
        solver.device = MagicMock()
        solver.recog = MagicMock()
        solver.last_execution = {"maa": None}
        solver.credit_fight = None
        solver.tasks = [SchedulerTask(time=datetime.now() + timedelta(days=1))]
        conf = SimpleNamespace(
            RG=True,
            SSS=False,
            RCL=False,
            RA=False,
            SF=False,
            maa_rg_sleep_min="12:00",
            maa_rg_sleep_max="12:00",
            maa_rg_theme="Sami",
            maa_restore_theme_enable=False,
            rogue=SimpleNamespace(
                squad="",
                roles="",
                core_char="",
                use_support=False,
                use_nonfriend_support=False,
                mode=0,
                refresh_trader_with_dice=False,
                expected_collapsal_paradigms=[],
                difficulty=-1,
                stop_at_final_boss=False,
                stop_at_max_level=False,
                investment_enabled=True,
                stop_when_investment_full=False,
                investment_with_more_score=False,
                collectible_mode_shopping=False,
                collectible_mode_squad="",
            ),
        )
        mock_maa = MagicMock()
        # 核心结束任务后，running() 返回 False。
        mock_maa.running.return_value = False

        def _init_maa():
            solver.MAA = mock_maa

        with (
            patch.object(base_schedule.config, "conf", conf),
            patch.object(solver, "back_to_index"),
            patch.object(solver, "scene_graph_navigation"),
            patch.object(
                solver, "scene", return_value=base_schedule.Scene.TERMINAL_MAIN
            ),
            patch.object(solver, "initialize_maa", side_effect=_init_maa) as init_maa,
            patch.object(solver, "append_maa_task"),
            patch.object(solver, "rest_until_next_task") as rest,
            patch.object(maa_parameters, "get_server_weekday", return_value=1),
            patch.object(maa_execution, "send_message") as send_message,
            patch.object(maa_execution, "logger") as logger,
        ):
            solver.maa_plan_solver()

        solver.device.exit.assert_not_called()
        solver.device.check_current_focus.assert_not_called()
        logger.error.assert_not_called()
        logger.exception.assert_not_called()
        self.assertFalse(
            any(
                call.kwargs.get("level") == "ERROR"
                for call in send_message.call_args_list
            )
        )
        rest.assert_called_once_with()
        self.assertIsNone(solver.MAA)
        solver.recog.reset_after_external_control.assert_called()
        # 不原地重试：initialize_maa 只被调两次（日常一次 + 长任务一次），无第三次
        self.assertEqual(init_maa.call_count, 2)

    @patch.object(BaseSchedulerSolver, "__init__", lambda self: None)
    def test_normal_completion_does_not_exit_game(self):
        # MAA 正常完成的路径不受影响：运行结束后不新增任何退出逻辑
        solver = BaseSchedulerSolver()
        solver.device = MagicMock()
        solver.recog = MagicMock()
        solver.last_execution = {"maa": None}
        solver.credit_fight = None
        solver.tasks = [SimpleNamespace(time=datetime.now() + timedelta(days=1))]
        mock_maa = MagicMock()
        # 先运行一轮再正常结束（running True → False），不触发 maa_crash
        mock_maa.running.side_effect = [True, False]

        def _init_maa():
            solver.MAA = mock_maa

        with (
            patch.object(
                base_schedule.config,
                "conf",
                SimpleNamespace(
                    maa_gap=4,
                    maa_restore_theme_enable=False,
                    RG=False,
                    SSS=False,
                    RCL=False,
                    RA=False,
                    SF=False,
                    maa_rg_sleep_min="12:00",
                    maa_rg_sleep_max="12:00",
                ),
            ),
            patch.object(solver, "back_to_index"),
            patch.object(solver, "initialize_maa", side_effect=_init_maa),
            patch.object(solver, "append_maa_task"),
            patch.object(solver, "sleep"),
            patch.object(solver, "rest_until_next_task") as rest,
            patch.object(maa_parameters, "get_server_weekday", return_value=1),
            patch.object(maa_execution, "send_message"),
        ):
            solver.maa_plan_solver()

        solver.device.exit.assert_not_called()
        solver.device.check_current_focus.assert_not_called()
        rest.assert_called_once()


if __name__ == "__main__":
    unittest.main()
