"""Worker cancellation waits for restoration without racing live device I/O."""

import importlib
import unittest
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from arknights_mower.solvers import record
from arknights_mower.utils import config, crash_recovery
from arknights_mower.utils.lifecycle import Shutdown


class DeviceShutdownTests(unittest.TestCase):
    def setUp(self):
        self.server = importlib.import_module("server")
        self.enterContext(patch.object(config, "stop_mower", Event()))
        self.enterContext(patch.object(crash_recovery, "_cancelled", False))
        self.enterContext(patch.object(crash_recovery, "_progress", {}))
        self.enterContext(patch.object(record, "current_state", return_value={}))
        self.enterContext(patch.object(record, "save_state_to_db"))
        self.enterContext(patch.object(self.server, "set_mower_thread"))
        self.enterContext(patch.object(self.server, "mower_thread", None))
        self.client = self.server.app.test_client()
        self.headers = {"token": getattr(self.server.app, "token", "")}

    def test_stopping_without_worker_still_cancels_pending_work(self):
        for _ in range(2):
            response = self.client.get("/stop", headers=self.headers)
            self.assertEqual(response.get_data(as_text=True), "true")
            self.assertTrue(config.stop_mower.is_set())

    def test_stop_requires_instance_token_before_snapshot_or_cancellation(self):
        with patch.object(self.server.app, "token", "current", create=True):
            for headers in ({}, {"token": "other"}):
                self.assertEqual(
                    self.client.get("/stop", headers=headers).status_code, 403
                )
            record.current_state.assert_not_called()
            self.assertFalse(config.stop_mower.is_set())
            response = self.client.get("/stop", headers={"token": "current"})
            self.assertEqual(response.get_data(as_text=True), "true")
            self.assertTrue(config.stop_mower.is_set())

    def test_order_dispatched_after_update_poll_defers_stop_until_restored(self):
        from arknights_mower import __main__ as main
        from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes
        from arknights_mower.utils.software_update import running_trade_order

        order = SchedulerTask(task_type=TaskTypes.RUN_ORDER)
        scheduler = SimpleNamespace(task=order, sleeping=True)
        thread = self.server.mower_thread = Mock(is_alive=lambda: True)
        with (
            patch.object(main, "base_scheduler", scheduler),
            self.server.app.test_request_context(headers=self.headers),
            patch.object(self.server, "_wait_mower_stop", return_value=True) as wait,
            patch.object(self.server, "_cancel_scheduled_start") as cancel,
        ):
            self.assertFalse(running_trade_order(thread))
            scheduler.sleeping = False
            for restoring in (False, True):
                order.run_order_restore_pending = restoring
                self.assertEqual(
                    self.server.stop(user_requested=False, for_update=True), "false"
                )
                self.assertFalse(config.stop_mower.is_set())
                wait.assert_not_called()
            scheduler.task = None
            self.assertEqual(
                self.server.stop(user_requested=False, for_update=True), "true"
            )
            self.assertTrue(config.stop_mower.is_set())
            wait.assert_called_once()
            cancel.assert_not_called()

    def test_legacy_android_update_waits_for_order_and_keeps_reservation(self):
        from arknights_mower import __main__ as main
        from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes

        order = SchedulerTask(task_type=TaskTypes.RUN_ORDER)
        scheduler = SimpleNamespace(task=order, sleeping=False)
        self.server.mower_thread = Mock(is_alive=lambda: True)
        stop = self.server.stop.__wrapped__
        with (
            patch.object(main, "base_scheduler", scheduler),
            patch.object(self.server, "_wait_mower_stop", return_value=True) as wait,
            patch.object(self.server, "_cancel_scheduled_start") as cancel,
        ):
            self.assertEqual(
                stop(user_requested=False, preserve_scheduled_start=True), "false"
            )
            self.assertFalse(config.stop_mower.is_set())
            wait.assert_not_called()
            scheduler.sleeping = True
            self.assertEqual(
                stop(user_requested=False, preserve_scheduled_start=True), "true"
            )
            self.assertTrue(config.stop_mower.is_set())
            wait.assert_called_once()
            cancel.assert_not_called()

    def test_confirmed_restart_stops_active_order_without_cancelling_reservation(self):
        with (
            self.server.app.test_request_context(headers=self.headers),
            patch(
                "arknights_mower.utils.software_update.running_trade_order",
                return_value=True,
            ),
            patch.object(self.server, "_wait_mower_stop", return_value=True) as wait,
            patch.object(self.server, "_cancel_scheduled_start") as cancel,
        ):
            self.assertEqual(
                self.server.stop(
                    user_requested=False, for_update=True, force_restart=True
                ),
                "true",
            )
            self.assertTrue(config.stop_mower.is_set())
            wait.assert_called_once()
            cancel.assert_not_called()

    def test_process_exit_rejects_new_and_scheduled_starts(self):
        shutdown = Shutdown()
        shutdown.request("tray")
        with patch.object(self.server, "shutdown", shutdown):
            response = self.client.get("/start/0", headers=self.headers)
            self.assertEqual(response.get_data(as_text=True), "false")
            response = self.client.put(
                "/scheduled-start", json={"delay_seconds": 60}, headers=self.headers
            )
            self.assertEqual(response.status_code, 409)

    def test_stop_waits_for_worker_restoration_and_leaves_timed_out_worker_owned(self):
        for times_out in (False, True):
            with self.subTest(times_out=times_out):
                config.stop_mower.clear()
                observed = []

                class Worker:
                    alive = True

                    def join(self, timeout):
                        observed.append((config.stop_mower.is_set(), timeout))
                        if not times_out:
                            # The worker's finally restores its display before exit.
                            observed.append("restored")
                            self.alive = False

                    def is_alive(self):
                        return self.alive

                worker = Worker()
                self.server.mower_thread = worker
                response = self.client.get("/stop", headers=self.headers)
                self.assertEqual(
                    response.get_data(as_text=True), str(not times_out).lower()
                )
                self.assertTrue(observed[0][0])
                self.assertGreater(observed[0][1], 0)
                self.assertLessEqual(observed[0][1], 10)
                if times_out:
                    self.assertIs(self.server.mower_thread, worker)
                    self.assertNotIn("restored", observed)
                else:
                    self.assertIsNone(self.server.mower_thread)
                    self.assertIn("restored", observed)

    def test_worker_thread_does_not_die_with_the_device_verdict(self):
        import tempfile
        import threading
        from pathlib import Path

        from arknights_mower import __main__ as mower
        from arknights_mower.utils.device.session import (
            ReadinessResult,
            SessionFailure,
        )

        verdict = SessionFailure(
            ReadinessResult("offline", "USB-A", code="recovery_exhausted"),
            "设备恢复命令失败：模拟器启动命令被拒绝（退出码 -506）",
        )
        unhandled = []
        previous, threading.excepthook = threading.excepthook, unhandled.append
        try:
            with (
                tempfile.TemporaryDirectory() as folder,
                patch.object(self.server, "get_path", return_value=Path(folder)),
                patch.object(self.server, "load_state", return_value={}),
                patch.object(mower, "main", side_effect=verdict),
            ):
                self.assertTrue(self.server._start_mower("2"))
                worker = self.server.mower_thread
                worker.join(5)
                self.assertFalse(worker.is_alive())
        finally:
            threading.excepthook = previous
        # The field report was an unhandled "Exception in thread" traceback that
        # ended the run without a reason the user could act on.
        self.assertEqual(unhandled, [])

    def test_worker_boundary_reports_faults_and_stops_without_process_recovery(self):
        from arknights_mower import __main__ as mower
        from arknights_mower.utils import instance_supervisor
        from arknights_mower.utils.device.session import (
            ReadinessResult,
            SessionFailure,
        )

        verdict = SessionFailure(
            ReadinessResult("offline", "USB-A", code="recovery_exhausted"),
            "设备恢复命令失败：模拟器启动命令被拒绝（退出码 -506）",
        )
        for fault in (verdict, RuntimeError("unrelated"), MemoryError("full")):
            with self.subTest(fault=type(fault).__name__):
                config.stop_mower.clear()
                with (
                    patch.object(mower, "main", side_effect=fault) as run,
                    patch.object(self.server, "shutdown", Shutdown()),
                    patch.object(crash_recovery, "notice_path", return_value=None),
                    patch.object(crash_recovery, "activate") as activate,
                    patch.object(instance_supervisor, "task_intent") as intent,
                    self.assertLogs(self.server.logger, level="ERROR") as logs,
                ):
                    self.server._run_mower_worker({"tasks": []}, "USB-123")
                    self.assertFalse(crash_recovery.status()["active"])
                    self.assertFalse(crash_recovery.status()["automatic"])
                run.assert_called_once_with({"tasks": []}, preparation_serial="USB-123")
                activate.assert_not_called()
                intent.assert_not_called()
                self.assertTrue(config.stop_mower.is_set())
                self.assertTrue(
                    any(
                        entry.exc_info and entry.exc_info[1] is fault
                        for entry in logs.records
                    )
                )
                self.assertTrue(any(str(fault) in line for line in logs.output))


if __name__ == "__main__":
    unittest.main()
