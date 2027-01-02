import importlib
import os
import subprocess
import sys
import threading
import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock, patch

from flask import Flask, request

from arknights_mower import utils
from arknights_mower.tests.device_application_tests import ManualAdapter, ManualDevice
from arknights_mower.utils import (
    desktop_process,
    instance_supervisor,
    log,
    network,
    path,
    software_update,
)
from arknights_mower.utils import update_runtime as runtime
from arknights_mower.utils.config.device_profile import DeviceProfile
from arknights_mower.utils.device.application import DeviceControl
from arknights_mower.utils.lifecycle import Phase, Shutdown


class SharedShutdownTests(unittest.TestCase):
    def test_deferred_cleanup_is_retried_once_while_the_session_closes_for_good(self):
        events = []
        hold, entered = threading.Event(), threading.Event()

        class Adapter(ManualAdapter):
            def open(self, configuration, *, connection_retries):
                device = ManualDevice(configuration.adb)
                device.close = lambda: events.append("device released")
                return device

        control = DeviceControl(
            lambda: SimpleNamespace(
                adb="USB-123",
                device=DeviceProfile(
                    preset_id="manual.physical",
                    last_serial="USB-123",
                    adb_path="test-adb",
                ),
            ),
            Adapter(),
            preparation=SimpleNamespace(
                begin=lambda *args, **kwargs: None,
                close=lambda: events.append("restore"),
            ),
        )
        control.start(preparation_serial="USB-123").unwrap()

        def operation(active):
            entered.set()
            hold.wait(2)
            events.append("worker returned")

        worker = threading.Thread(target=lambda: control.execute(operation))
        worker.start()
        try:
            self.assertTrue(entered.wait(1))
            # The gate closes while the worker owns the configuration lock, so
            # the running operation has no chance to compensate on its return.
            control.begin_shutdown()
            began = monotonic()
            outcome = control.close(timeout=0.01)
            self.assertEqual(outcome.error.code, "close_timeout")
            # A deferred close still returns at once instead of waiting for the
            # worker that owns the configuration lock.
            self.assertLess(monotonic() - began, 0.5)
            self.assertEqual(events, [])
        finally:
            hold.set()
            worker.join(2)
            # The exit sequence joins the worker, then retries the deferred
            # release once before the process is allowed to leave.
            outcome = control.final_release()
        self.assertTrue(outcome.ok, outcome.error)
        self.assertEqual(events, ["worker returned", "restore", "device released"])
        self.assertTrue(control.close().ok)
        self.assertEqual(events.count("device released"), 1)

    def test_final_release_keeps_the_record_when_the_owner_never_returns(self):
        entered, release = threading.Event(), threading.Event()
        events = []
        control = DeviceControl(
            lambda: SimpleNamespace(adb="USB-123"),
            ManualAdapter(),
        )
        device = control.start().value
        device.close = lambda: events.append("device released")

        def operation(active):
            entered.set()
            release.wait(3)

        worker = threading.Thread(target=lambda: control.execute(operation))
        worker.start()
        # Cleanups run in reverse registration order: release first, then join.
        self.addCleanup(worker.join, 2)
        self.addCleanup(release.set)
        try:
            self.assertTrue(entered.wait(1))
            control.begin_shutdown()
            self.assertEqual(control.close(timeout=0.01).error.code, "close_timeout")
            began = monotonic()
            outcome = control.final_release()
            self.assertEqual(outcome.error.code, "close_timeout")
            self.assertLess(monotonic() - began, 1.5)
            self.assertEqual(events, [])
        finally:
            release.set()
            worker.join(2)
        # The owner returned, so the record the exit attempt could not consume
        # is still there for the next release.
        self.assertTrue(control.final_release().ok)
        self.assertEqual(events, ["device released"])


class TrayRecoveryTests(unittest.TestCase):
    def test_tray_crash_or_launch_failure_keeps_instance_alive_until_explicit_exit(
        self,
    ):
        import webview_ui

        for fails_to_launch in (False, True):
            with self.subTest(fails_to_launch=fails_to_launch), ExitStack() as stack:
                conf = Mock()
                conf.conf.webview.tray = True
                conf.conf.webview.token = ""
                conf.conf.start_automatically = False
                conf.conf.resource_update.enable = False
                conf.stop_mower = threading.Event()
                server = Mock(app=Flask(__name__))
                exit_events = []
                shutdown = Shutdown()

                def register_shutdown(lifecycle):
                    lifecycle.own("signal", conf.stop_mower.set, Phase.SIGNAL)
                    lifecycle.own(
                        "worker", lambda: server._stop_mower(timeout=10), Phase.WORKER
                    )

                server.register_shutdown.side_effect = register_shutdown

                def stop_worker(timeout):
                    self.assertTrue(conf.stop_mower.is_set())
                    self.assertEqual(timeout, 10)
                    exit_events.append("worker restored")
                    return True

                server._stop_mower.side_effect = stop_worker
                registration = Mock(record={"idle": True})
                registration.shutdown_requested.return_value = False
                registration.take_commands.side_effect = lambda: []
                parent, child = desktop_process.Pipe()
                broken = desktop_process.Channel(parent)
                child.close()
                stack.callback(broken.close)
                clock = [0]
                launches = []
                recovered = Mock()
                recovered.get.return_value = "exit"
                auto_checks = Mock()

                def launch(*args, **kwargs):
                    self.assertFalse(conf.stop_mower.is_set())
                    registration.close.assert_not_called()
                    self.assertEqual(args[0], "tray")
                    launches.append(clock[0])
                    if len(launches) == 1:
                        if fails_to_launch:
                            raise OSError("tray executable unavailable")
                        return Mock(), broken
                    self.assertGreaterEqual(clock[0], 5)
                    return Mock(), recovered

                patches = [
                    patch.dict(
                        os.environ,
                        {
                            "MOWER_BACKGROUND": "1",
                            "MOWER_MANAGED": "0",
                            "MOWER_RESTART_JOB": "",
                            "MOWER_RESTART_PORT": "58100",
                        },
                    ),
                    patch.dict(sys.modules, {"server": server}),
                    patch.object(sys, "argv", ["mower"]),
                    patch.object(sys, "platform", "darwin"),
                    patch.object(utils, "config", conf),
                    patch.object(path, "global_space", ""),
                    patch.object(runtime, "read_json", return_value={}),
                    patch.object(runtime, "active_job", return_value=False),
                    patch.object(
                        runtime, "RuntimeRegistration", return_value=registration
                    ),
                    patch.object(network, "is_port_in_use", side_effect=[False, True]),
                    patch.object(webview_ui, "exit_if_webview_backend_missing"),
                    patch.object(webview_ui, "close_child"),
                    patch.object(webview_ui, "start_http_server"),
                    patch.object(
                        webview_ui, "start_hud_local_server", return_value=Mock()
                    ),
                    patch("arknights_mower.utils.lifecycle.shutdown", shutdown),
                    patch.object(webview_ui, "start_desktop_child", side_effect=launch),
                    patch.object(software_update, "request_auto_check", auto_checks),
                    patch.object(
                        software_update,
                        "instance_idle",
                        side_effect=lambda _: clock[0] >= 1,
                    ),
                    patch.object(desktop_process, "log_channel", return_value=Mock()),
                    patch.multiple(
                        log,
                        init_file_logging=Mock(),
                        start_mp_listener=Mock(),
                        close_logging=Mock(
                            side_effect=lambda: exit_events.append("logging stopped")
                        ),
                        close_mp_logging=Mock(),
                        close_screenshot_store=Mock(
                            side_effect=lambda: exit_events.append("screenshots closed")
                        ),
                        mp_listener=Mock(
                            stop=lambda: exit_events.append("logging stopped")
                        ),
                    ),
                    patch("threading.Thread"),
                    patch("time.monotonic", side_effect=lambda: clock[0]),
                    patch(
                        "time.sleep",
                        side_effect=lambda seconds: clock.__setitem__(
                            0, clock[0] + seconds
                        ),
                    ),
                ]
                for item in patches:
                    stack.enter_context(item)
                webview_ui.run_desktop()
                self.assertTrue(server.app.config["WEBVIEW_LOCAL_ONLY_NO_TOKEN"])
                self.assertTrue(server.app.token)
                self.assertEqual(len(launches), 2)
                recovered.get.assert_called_once()
                self.assertTrue(conf.stop_mower.is_set())
                self.assertEqual(
                    exit_events,
                    ["worker restored", "screenshots closed", "logging stopped"],
                )
                registration.close.assert_called_once()
                self.assertEqual(auto_checks.call_count, 2)


class DesktopStartupTests(unittest.TestCase):
    def launch(
        self,
        *,
        automatic=True,
        resource=False,
        background=False,
        restart=False,
        restart_job="fixture",
        update_task_stopped="",
        update_task_stop_order="",
        resume_run="0",
        resume_mode="",
        resource_result=None,
        existing_install=False,
        cancel=None,
        token="",
        manager_port="0",
        restart_port="58100",
        updates_enabled=True,
        instance_name="",
        managed=True,
        commands=None,
        configuration_change=None,
        configure_startup=None,
        update_replan="",
    ):
        import server as task_server
        import webview_ui

        config_profiles = importlib.import_module(
            "arknights_mower.utils.config_profiles"
        )

        with ExitStack() as stack:
            generation = ["0"]
            # The live server log reader also sees this configuration during startup.
            config = Mock(log_queue=task_server.config.log_queue)
            config.conf.webview.tray = True
            config.conf.webview.token = token
            config.conf.start_automatically = automatic
            config.conf.resource_update.enable = resource
            config.conf.resource_update.auto_update = resource
            config.updates_enabled = updates_enabled
            config.stop_mower = threading.Event()
            server = Mock(app=Flask(__name__))
            server._restore_scheduled_start.return_value = False
            server.maa_maintenance_lock = threading.RLock()
            server.maa_update_job = {"status": "idle", "thread": None}
            server.maa_resource_update_job = {"status": "idle", "thread": None}
            server._job_running = task_server._job_running
            server.http_start = Mock()
            server.hud_service = Mock()
            server.browser_open = Mock()
            tray_channel = Mock()
            commands = (
                ["toggle", "toggle", "browser", "browser", "exit"]
                if commands is None
                else commands
            )
            tray_channel.get.side_effect = commands
            server.desktop_child = Mock(return_value=(Mock(), tray_channel))
            server.start = Mock(wraps=task_server.start)
            stack.enter_context(patch.object(task_server, "app", server.app))
            server.resource_update.running.return_value = existing_install
            server.stop.return_value = "true"
            registration = Mock(record={})
            server.registration = registration
            registration.shutdown_requested.return_value = False
            registration.software_update_shutdown_job.return_value = None
            registration.take_commands.side_effect = (
                [[command] for command in commands] if managed else lambda: []
            )
            shutdown = Shutdown()
            events = []

            def change_configuration():
                generation[0] = "1" * 32
                config.conf = SimpleNamespace(
                    start_automatically=False,
                    resource_update=SimpleNamespace(enable=False, auto_update=False),
                    webview=config.conf.webview,
                )
                events.append("configuration changed")

            if configuration_change == "http_ready":
                server.http_start.side_effect = lambda *args: change_configuration()

            def finish_existing_install():
                events.append("existing install finished")
                server.resource_update.running.return_value = False
                if configuration_change == "existing_install":
                    change_configuration()

            server.resource_update.thread.join.side_effect = finish_existing_install

            def check_resource():
                events.append("check resource")
                if configuration_change == "resource_check":
                    change_configuration()
                if isinstance(resource_result, Exception):
                    raise resource_result
                return {"update_available": True}

            def install_resource():
                self.assertEqual(request.method, "POST")
                self.assertEqual(request.get_json(), {"background": True})
                events.append("install resource")
                if cancel == "stop":
                    config.stop_mower.set()
                elif cancel == "shutdown":
                    shutdown.request("test")
                return resource_result or {"ok": True}

            server.get_resource_version.side_effect = check_resource
            server.install_resource.side_effect = install_resource

            def start_worker(mode, *, automatic=False):
                self.assertTrue(automatic)
                events.append(("start", mode))
                return True

            stack.enter_context(
                patch.object(task_server, "_start_mower", side_effect=start_worker)
            )
            workers = []

            def make_thread(*args, **kwargs):
                target = kwargs["target"]
                workers.append(target)
                return Mock(start=target)

            patches = [
                patch.dict(
                    os.environ,
                    {
                        "MOWER_BACKGROUND": "1" if background else "0",
                        "MOWER_MANAGED": "1" if managed else "0",
                        "MOWER_RESTART_JOB": restart_job if restart else "",
                        "MOWER_UPDATE_TASK_STOPPED": update_task_stopped,
                        "MOWER_UPDATE_TASK_STOP_ORDER": update_task_stop_order,
                        "MOWER_RESTART_PORT": restart_port,
                        "MOWER_MANAGER_PORT": manager_port,
                        "MOWER_RESUME_RUN": resume_run,
                        "MOWER_RESUME_MODE": resume_mode,
                        "MOWER_UPDATE_REPLAN": update_replan,
                    },
                ),
                patch.dict(sys.modules, {"server": server}),
                patch.object(sys, "argv", ["mower", "", instance_name]),
                patch.object(sys, "platform", "darwin"),
                patch.object(utils, "config", config),
                patch.object(
                    config_profiles,
                    "current_generation",
                    side_effect=lambda: generation[0],
                ),
                patch.object(path, "global_space", ""),
                patch.object(runtime, "read_json", return_value={}),
                patch.object(runtime, "active_job", side_effect=[False, True, False]),
                patch.object(runtime, "unified_managers", return_value=[{}]),
                patch.object(runtime, "RuntimeRegistration", return_value=registration),
                patch.object(network, "is_port_in_use", side_effect=[False, True]),
                patch.object(webview_ui, "exit_if_webview_backend_missing"),
                patch.object(webview_ui, "close_child"),
                patch.object(webview_ui, "start_http_server", server.http_start),
                patch.object(
                    webview_ui,
                    "start_hud_local_server",
                    return_value=server.hud_service,
                ),
                patch("arknights_mower.utils.lifecycle.shutdown", shutdown),
                patch.object(webview_ui, "start_desktop_child", server.desktop_child),
                patch.object(webview_ui.mp, "Queue"),
                patch.object(software_update, "request_auto_check"),
                patch.object(desktop_process, "log_channel", return_value=Mock()),
                patch.multiple(
                    log,
                    init_file_logging=Mock(),
                    start_mp_listener=Mock(),
                    close_logging=Mock(),
                    close_mp_logging=Mock(),
                    close_screenshot_store=Mock(),
                ),
                patch("threading.Thread", side_effect=make_thread),
                patch("time.sleep"),
                patch("webbrowser.open", server.browser_open),
            ]
            mocks = [stack.enter_context(item) for item in patches]
            if configure_startup is not None:
                configure_startup(stack, task_server, server, config, events)
            webview_ui.run_desktop()
            webview_ui.start_hud_local_server.assert_called_once()
            self.assertIs(
                webview_ui.start_hud_local_server.call_args.args[0], server.app
            )
            self.assertEqual(
                len(webview_ui.start_hud_local_server.call_args.args[1]), 64
            )
            if webview_ui.start_hud_local_server.side_effect is None:
                server.hud_service.close.assert_called_once()
            else:
                server.hud_service.close.assert_not_called()
            self.assertTrue(server.app.config["DESKTOP_STARTUP_HANDLED"])
            if cancel != "shutdown":
                self.assertEqual(mocks[-1].call_count, commands.count("browser"))
            # Closing/reopening the window and opening browser tabs never queue
            # another worker; shutdown also cancels a delayed worker callback.
            self.assertLessEqual(len(workers), 1)
            for worker in workers:
                worker()
            return events, server

    def test_windows_prepares_one_private_window_before_server_import(self):
        import builtins

        def observe(stack, task_server, server, config, events):
            importer = builtins.__import__
            stack.enter_context(patch.object(sys, "platform", "win32"))
            helper, channel = server.desktop_child.return_value

            def launch(kind, *args, **kwargs):
                if kind == "window":
                    self.assertTrue(kwargs["wait_for_startup"])
                    events.append("prepare")
                return helper, channel

            def on_import(name, *args, **kwargs):
                if name == "server":
                    events.append("import")
                return importer(name, *args, **kwargs)

            def start_http(*args):
                self.assertIsNone(config.parent_conn)
                self.assertIsNone(config.webview_process)
                self.assertTrue(server.app.token)
                events.append("listen")

            server.desktop_child.side_effect = launch
            server.http_start.side_effect = start_http
            stack.enter_context(patch.object(builtins, "__import__", on_import))
            stack.enter_context(
                patch.object(
                    instance_supervisor,
                    "child_ready",
                    side_effect=lambda *a, **k: events.append("ready"),
                )
            )
            channel.send.side_effect = events.append

        events, _ = self.launch(
            automatic=False, commands=["show", "exit"], configure_startup=observe
        )
        self.assertEqual(
            events, ["prepare", "import", "listen", "ready", "open", "show"]
        )

    def test_server_import_failure_reaps_prepared_window_without_opening_it(self):
        import builtins

        import webview_ui

        start_child = webview_ui.start_desktop_child
        process = Mock(pid=321)
        process.is_alive.side_effect = lambda: not process.join.called
        parent, child = Mock(), Mock()

        def fail_import(stack, task_server, server, config, events):
            importer = builtins.__import__

            def import_module(name, *args, **kwargs):
                if name == "server":
                    raise ImportError("server import failed")
                return importer(name, *args, **kwargs)

            def launch(kind, *args, **kwargs):
                if kind == "window":
                    return start_child(kind, *args, **kwargs)
                return Mock(), Mock()

            server.desktop_child.side_effect = launch
            stack.enter_context(patch.object(sys, "platform", "win32"))
            stack.enter_context(
                patch.object(webview_ui.mp, "Process", return_value=process)
            )
            stack.enter_context(
                patch.object(webview_ui.mp, "Pipe", return_value=(parent, child))
            )
            stack.enter_context(patch.object(builtins, "__import__", import_module))

        with self.assertRaisesRegex(ImportError, "server import failed"):
            self.launch(automatic=False, configure_startup=fail_import)

        process.start.assert_called_once()
        parent.send.assert_called_once_with("exit")
        process.close.assert_called_once()
        parent.close.assert_called_once()
        child.close.assert_called_once()

    def test_shutdown_after_http_ready_keeps_the_prepared_window_closed(self):
        from arknights_mower.utils import lifecycle

        def request_exit(stack, task_server, server, config, events):
            stack.enter_context(patch.object(sys, "platform", "win32"))
            stack.enter_context(
                patch.object(
                    instance_supervisor,
                    "child_ready",
                    side_effect=lambda *args, **kwargs: lifecycle.shutdown.request(
                        "runtime_request"
                    ),
                )
            )

        for managed in (False, True):
            with self.subTest(managed=managed):
                _, server = self.launch(
                    automatic=False,
                    managed=managed,
                    commands=[],
                    configure_startup=request_exit,
                )
                self.assertEqual(
                    [call.args[0] for call in server.desktop_child.call_args_list],
                    ["splash", "window"],
                )
                _, pending = server.desktop_child.return_value
                pending.send.assert_not_called()

    def test_closed_preparation_pipe_launches_one_ready_window(self):
        def close_pipe(stack, task_server, server, config, events):
            stack.enter_context(patch.object(sys, "platform", "win32"))
            prepared, ready = (Mock(), Mock()), (Mock(), Mock())
            prepared[1].send.side_effect = BrokenPipeError
            stack.enter_context(patch("webview_ui.close_channel"))

            def launch(kind, *args, **kwargs):
                if kind != "window":
                    return Mock(), Mock()
                if kwargs["wait_for_startup"]:
                    events.append("prepare")
                    return prepared
                server.http_start.assert_called_once()
                prepared[1].send.assert_called_once_with("open")
                events.append("reopen")
                return ready

            server.desktop_child.side_effect = launch
            ready[1].send.side_effect = events.append

        events, _ = self.launch(
            automatic=False, commands=["show", "exit"], configure_startup=close_pipe
        )
        self.assertEqual(events, ["prepare", "reopen", "show"])

    def test_normal_autostart_admits_task_through_the_start_route(self):
        events, server = self.launch()
        self.assertEqual(events, [("start", "0")])
        server.start.assert_called_once_with("0", automatic=True)

    def test_hud_service_startup_failure_does_not_stop_mower(self):
        import webview_ui

        for error in (OSError("bind failed"), RuntimeError("thread failed")):
            with self.subTest(error=type(error).__name__):

                def fail_hud(*_args):
                    webview_ui.start_hud_local_server.side_effect = error

                events, server = self.launch(configure_startup=fail_hud)
                self.assertEqual(events, [("start", "0")])
                server.start.assert_called_once_with("0", automatic=True)

    def launch_during_maintenance(
        self,
        kind,
        *,
        cancel=None,
        handoff=False,
        waits=1,
        result="success",
        rolling=False,
    ):
        import server as task_server
        from arknights_mower.utils import crash_recovery
        from arknights_mower.utils.config_backup import backup_lock
        from arknights_mower.utils.resource_update_job import ResourceUpdateJob

        real_start = task_server._start_mower
        outcome = {}

        def configure(stack, task_server, server, config, events):
            worker = Mock()
            worker.is_alive.return_value = True
            server.resource_update = ResourceUpdateJob()
            jobs = {
                "core": server.maa_update_job,
                "maa_resource": server.maa_resource_update_job,
                "resource": server.resource_update.job,
            }

            def begin_update(selected):
                thread = Mock()
                thread.is_alive.return_value = True
                job = jobs[selected]
                job.update(status="running", thread=thread)
                if selected == "resource":
                    server.resource_update.thread = thread
                remaining = waits

                def finish(timeout=None):
                    nonlocal remaining
                    self.assertIsNotNone(timeout)
                    self.assertFalse(server.maa_maintenance_lock._is_owned())
                    self.assertFalse(backup_lock._is_owned())
                    worker.start.assert_not_called()
                    remaining -= 1
                    events.append(
                        (
                            "update wait" if cancel or remaining else "update finished",
                            selected,
                        )
                    )
                    if not cancel and not remaining:
                        thread.is_alive.return_value = False
                        job["status"] = result
                    if handoff and selected == "core":
                        begin_update("maa_resource")
                    if cancel == "stop":
                        config.stop_mower.set()
                    elif cancel == "shutdown":
                        server.register_shutdown.call_args.args[0].request("test")
                    elif cancel == "configuration":
                        stack.enter_context(
                            patch(
                                "arknights_mower.utils.config_profiles.current_generation",
                                return_value="1" * 32,
                            )
                        )

                thread.join.side_effect = finish
                return thread

            outcome["update"] = begin_update(kind)
            outcome["worker"] = worker
            outcome["start"] = stack.enter_context(
                patch.object(task_server, "_start_mower", wraps=real_start)
            )
            original_route = server.start

            def admit(*args, **kwargs):
                self.assertTrue(server.maa_maintenance_lock._is_owned())
                return original_route(*args, **kwargs)

            server.start = Mock(side_effect=admit)
            for target, name, value in (
                (task_server, "maa_maintenance_lock", server.maa_maintenance_lock),
                (task_server, "maa_update_job", server.maa_update_job),
                (
                    task_server,
                    "maa_resource_update_job",
                    server.maa_resource_update_job,
                ),
                (task_server, "resource_update", server.resource_update),
                (task_server, "config", config),
                (task_server, "mower_thread", None),
                (task_server, "shutdown", SimpleNamespace(closing=False)),
                (task_server, "active_job", lambda: rolling),
                (task_server, "rolling_tasks_allowed", lambda: rolling),
                (task_server, "get_path", Mock()),
                (task_server, "load_state", Mock(return_value={})),
                (task_server, "Thread", Mock(return_value=worker)),
                (task_server, "set_mower_thread", Mock()),
                (task_server, "_cancel_scheduled_start", Mock()),
                (crash_recovery, "cancelled", lambda: False),
                (crash_recovery, "status", lambda: {"active": False}),
                (crash_recovery, "pending_start_type", lambda: None),
                (instance_supervisor, "task_intent", Mock()),
            ):
                stack.enter_context(patch.object(target, name, value))

        events, server = self.launch(
            restart=True,
            resume_run="1",
            resume_mode="0",
            update_replan="1",
            cancel=cancel,
            configure_startup=configure,
        )
        return events, server, outcome

    def test_rolling_restart_admits_real_task_during_update(self):
        with patch.object(
            runtime, "rolling_tasks_allowed", return_value=True
        ) as allowed:
            _, server, outcome = self.launch_during_maintenance("core", rolling=True)
        allowed.assert_called()
        server.start.assert_called_once_with("3", automatic=True)
        outcome["worker"].start.assert_called_once()

    def test_update_restart_waits_for_maintenance_before_real_task_admission(self):
        for kind in ("core", "maa_resource", "resource"):
            with self.subTest(kind=kind):
                events, server, outcome = self.launch_during_maintenance(kind)
                self.assertEqual(events, [("update finished", kind)])
                server.start.assert_called_once_with("3", automatic=True)
                outcome["worker"].start.assert_called_once()
                outcome["start"].assert_called_once_with("3", automatic=True)

    def test_update_restart_restores_reservation_without_starting_stopped_worker(self):
        _, server = self.launch(restart=True, automatic=True, resume_run="0")
        server._restore_scheduled_start.assert_called_once()
        self.assertEqual(server._restore_scheduled_start.call_args.args, ("fixture",))
        self.assertTrue(
            server._restore_scheduled_start.call_args.kwargs["startup_ready"].is_set()
        )
        server.start.assert_not_called()

    def test_update_handoff_preserves_the_last_accepted_appointment_action(self):
        import server as task_server
        from arknights_mower.solvers import record as state_record
        from arknights_mower.utils import crash_recovery
        from arknights_mower.utils.software_update_worker import Worker

        job_id = "a" * 32
        record = {
            "kind": "instance",
            "id": "instance",
            "space": "",
            "name": "",
            "running": True,
            "pid": os.getpid(),
            "executable": sys.executable,
        }
        for action in (
            "running_snapshot",
            "legacy_stop",
            "newer_stop_marker",
            "stop_then_put",
            "put_then_stop",
            "cancel_planned",
            "cancel_then_put",
        ):
            with (
                self.subTest(action=action),
                TemporaryDirectory() as folder,
                patch.object(task_server, "state_dir", return_value=Path(folder)),
                patch.object(runtime, "state_dir", return_value=Path(folder)),
                patch.object(task_server, "Timer"),
                patch.object(task_server, "shutdown", Shutdown()),
                patch.object(task_server, "mower_thread", None),
                patch.object(task_server.config, "stop_mower", threading.Event()),
                patch.object(crash_recovery, "cancel"),
                patch.object(instance_supervisor, "task_intent"),
                patch.object(state_record, "save_state_to_db"),
            ):
                state = Path(folder)
                runtime.write_json(
                    state / "active/owner.json", {"id": job_id, "pid": os.getpid()}
                )
                runtime.write_json(state / "instances/instance.json", record)
                client = task_server.app.test_client()
                headers = {"token": getattr(task_server.app, "token", "")}
                if action == "stop_then_put":
                    self.assertEqual(client.get("/stop", headers=headers).data, b"true")
                    response = client.put(
                        "/scheduled-start",
                        json={"delay_seconds": 3600},
                        headers=headers,
                    )
                    self.assertEqual(response.status_code, 200)
                    expected = response.json["scheduled_start_at"]
                else:
                    expected = task_server._schedule_start(3600, start_type="0")
                if action == "put_then_stop":
                    self.assertEqual(client.get("/stop", headers=headers).data, b"true")
                if action in ("cancel_planned", "cancel_then_put"):
                    self.assertEqual(
                        client.delete("/scheduled-start", headers=headers).status_code,
                        200,
                    )
                    if action == "cancel_then_put":
                        response = client.put(
                            "/scheduled-start",
                            json={"delay_seconds": 900},
                            headers=headers,
                        )
                        self.assertEqual(response.status_code, 200)
                        expected = response.json["scheduled_start_at"]
                self.addCleanup(task_server._cancel_scheduled_start)
                task_server._shutdown_for_software_update(job_id)
                if action == "legacy_stop":
                    runtime.write_json(
                        state / "active/task-stops/instance.json", {"job": job_id}
                    )
                elif action == "newer_stop_marker":
                    runtime.record_task_stop()
                job = state / "jobs" / job_id / "job.json"
                runtime.write_json(
                    job,
                    {
                        "id": job_id,
                        "root": folder,
                        "state_dir": folder,
                        "deployment": "release",
                        "version": "v4.2.0",
                        "background": True,
                    },
                )
                with (
                    patch.object(subprocess, "Popen") as process,
                    patch.dict(
                        os.environ,
                        {
                            "MOWER_UPDATE_TASK_STOPPED": "1",
                            "MOWER_UPDATE_TASK_STOP_ORDER": "99",
                        },
                    ),
                ):
                    Worker(job).restart([record], verify=False)
                env = process.call_args.kwargs["env"]
                if action in ("running_snapshot", "legacy_stop"):
                    self.assertNotIn("MOWER_UPDATE_TASK_STOP_ORDER", env)

                def configure(stack, task_server, server, config, events):
                    server._restore_scheduled_start.side_effect = (
                        task_server._restore_scheduled_start
                    )

                try:
                    _, server = self.launch(
                        restart=True,
                        restart_job=env["MOWER_RESTART_JOB"],
                        resume_run=env["MOWER_RESUME_RUN"],
                        resume_mode=env.get("MOWER_RESUME_MODE", ""),
                        update_replan=env.get("MOWER_UPDATE_REPLAN", ""),
                        update_task_stopped=env.get("MOWER_UPDATE_TASK_STOPPED", ""),
                        update_task_stop_order=env.get(
                            "MOWER_UPDATE_TASK_STOP_ORDER", ""
                        ),
                        configure_startup=configure,
                    )
                    server.start.assert_not_called()
                    self.assertEqual(
                        env["MOWER_RESUME_RUN"],
                        "1" if action == "running_snapshot" else "0",
                    )
                    if action in (
                        "running_snapshot",
                        "stop_then_put",
                        "cancel_then_put",
                    ):
                        self.assertEqual(
                            task_server.scheduled_start_at.isoformat(), expected
                        )
                        self.assertEqual(
                            task_server.scheduled_start_type,
                            "0" if action == "running_snapshot" else "2",
                        )
                    else:
                        self.assertIsNone(task_server.scheduled_start_at)
                finally:
                    task_server._cancel_scheduled_start()

    def test_update_reservation_precedes_http_and_waits_for_startup_resource_check(
        self,
    ):
        def configure(stack, task_server, server, config, events):
            original = server.get_resource_version.side_effect

            def assert_gate_closed():
                server._restore_scheduled_start.assert_called_once()
                ready = server._restore_scheduled_start.call_args.kwargs[
                    "startup_ready"
                ]
                self.assertFalse(ready.is_set())

            def http_started(*_args):
                assert_gate_closed()

            def check_resource():
                assert_gate_closed()
                return original()

            server.http_start.side_effect = http_started
            server.get_resource_version.side_effect = check_resource

        events, server = self.launch(
            restart=True, resume_run="0", resource=True, configure_startup=configure
        )
        self.assertIn("install resource", events)
        self.assertTrue(
            server._restore_scheduled_start.call_args.kwargs["startup_ready"].is_set()
        )
        server.start.assert_not_called()

    def test_update_restart_rechecks_maintenance_started_during_the_previous_update(
        self,
    ):
        events, server, outcome = self.launch_during_maintenance("core", handoff=True)
        self.assertEqual(
            events, [("update finished", "core"), ("update finished", "maa_resource")]
        )
        server.start.assert_called_once_with("3", automatic=True)
        outcome["worker"].start.assert_called_once()

    def test_unchanged_update_does_not_repeat_task_admission(self):
        events, server, outcome = self.launch_during_maintenance("core", waits=2)
        self.assertEqual(events, [("update wait", "core"), ("update finished", "core")])
        self.assertEqual(outcome["update"].join.call_count, 2)
        server.start.assert_called_once_with("3", automatic=True)
        outcome["worker"].start.assert_called_once()

    def test_failed_maintenance_releases_pending_update_restart(self):
        for kind in ("core", "maa_resource", "resource"):
            with self.subTest(kind=kind):
                _, server, outcome = self.launch_during_maintenance(
                    kind, result="error"
                )
                server.start.assert_called_once_with("3", automatic=True)
                outcome["worker"].start.assert_called_once()

    def test_cancellation_while_waiting_prevents_update_restart(self):
        for cancel in ("stop", "shutdown", "configuration"):
            with self.subTest(cancel=cancel):
                events, server, outcome = self.launch_during_maintenance(
                    "core", cancel=cancel
                )
                self.assertEqual(events, [("update wait", "core")])
                server.start.assert_not_called()
                outcome["worker"].start.assert_not_called()
                self.assertTrue(outcome["update"].is_alive())

    def test_managed_background_start_and_browser_access_create_no_desktop_windows(
        self,
    ):
        for automatic in (False, True):
            with self.subTest(automatic=automatic):
                events, server = self.launch(
                    automatic=automatic,
                    background=True,
                    managed=True,
                    commands=["browser", "exit"],
                )
                self.assertEqual(events, [("start", "0")] if automatic else [])
                server.desktop_child.assert_not_called()
                server.http_start.assert_called_once()
                server.browser_open.assert_called_once()

    def test_browser_commands_and_tray_launch_keep_the_session_url_without_instance_name(
        self,
    ):
        instance_name = "测试实例 & + / ?"
        for managed in (False, True):
            for token in ("", "remote-secret"):
                with self.subTest(managed=managed, token=token):
                    _, server = self.launch(
                        automatic=False,
                        background=True,
                        managed=managed,
                        token=token,
                        instance_name=instance_name,
                    )
                    expected_url = f"http://127.0.0.1:58100?token={server.app.token}"
                    self.assertEqual(
                        [call.args for call in server.browser_open.call_args_list],
                        [(expected_url,), (expected_url,)],
                    )
                    launches = server.desktop_child.call_args_list
                    windows = [call for call in launches if call.args[0] == "window"]
                    self.assertEqual(len(windows), 1)
                    self.assertEqual(windows[0].args[2], instance_name)
                    self.assertEqual(windows[0].args[5], expected_url)
                    trays = [call for call in launches if call.args[0] == "tray"]
                    self.assertEqual(len(trays), int(not managed))
                    for call in trays:
                        self.assertEqual(call.args[1], instance_name)
                        self.assertEqual(call.args[3], expected_url)

    def test_show_creates_a_missing_window_and_reuses_the_existing_window(self):
        for background in (False, True):
            with self.subTest(background=background):
                events, server = self.launch(
                    automatic=False,
                    background=background,
                    commands=["show", "show", "exit"],
                )
                self.assertEqual(events, [])
                windows = [
                    call
                    for call in server.desktop_child.call_args_list
                    if call.args[0] == "window"
                ]
                self.assertEqual(len(windows), 1)
                channel = server.desktop_child.return_value[1]
                self.assertEqual(
                    [call.args for call in channel.send.call_args_list],
                    [("show",)] * (1 if background else 2),
                )
                server.browser_open.assert_not_called()

    def test_show_recreates_a_window_after_its_channel_closes(self):
        def close_window_channel(stack, task_server, server, config, events):
            server.desktop_child.return_value[1].send.side_effect = BrokenPipeError

        _, server = self.launch(
            automatic=False,
            background=False,
            commands=["show", "exit"],
            configure_startup=close_window_channel,
        )
        windows = [
            call
            for call in server.desktop_child.call_args_list
            if call.args[0] == "window"
        ]
        self.assertEqual(len(windows), 2)
        server.browser_open.assert_not_called()

    def test_managed_desktop_honors_explicit_and_random_ports_with_or_without_token(
        self,
    ):
        for token in ("", "remote-secret"):
            for manager_port, expected_port in (("58001", 58001), ("0", 32100)):
                with self.subTest(token=token, manager_port=manager_port):
                    with patch.object(network, "get_new_port", return_value=32100):
                        _, server = self.launch(
                            automatic=False,
                            token=token,
                            manager_port=manager_port,
                            restart_port="",
                        )
                    server.http_start.assert_called_once_with(
                        server.app, "0.0.0.0" if token else "127.0.0.1", expected_port
                    )

    def test_desktop_binding_and_credentials_are_independent(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "config").mkdir()
            binding = root / "config/web-bind.txt"
            for token, address, expected in (
                ("", None, ["127.0.0.1"]),
                ("secret", None, ["0.0.0.0"]),
                ("", "0.0.0.0", ["127.0.0.1"]),
                ("", "192.0.2.9", ["127.0.0.1"]),
                ("secret", "", ["127.0.0.1"]),
                ("secret", "bad-address", ["127.0.0.1"]),
                ("secret", "127.0.0.1", ["127.0.0.1"]),
                ("secret", "0.0.0.0", ["0.0.0.0"]),
                ("secret", "192.0.2.9", ["127.0.0.1", "192.0.2.9"]),
            ):
                if address is None:
                    binding.unlink(missing_ok=True)
                else:
                    binding.write_text(f" {address}\n", encoding="utf-8-sig")
                with (
                    self.subTest(token=token, address=address),
                    patch.object(path, "_data_dir", root),
                ):
                    _, server = self.launch(
                        automatic=False, managed=False, restart=True, token=token
                    )
                    self.assertEqual(
                        [call.args for call in server.http_start.call_args_list],
                        [(server.app, host, 58100) for host in expected],
                    )
                    self.assertEqual(
                        server.registration.record["listen_host"], expected[-1]
                    )
                    self.assertTrue(server.app.token)
                    if token:
                        self.assertEqual(server.app.token, token)
                    self.assertIs(
                        server.app.config["WEBVIEW_LOCAL_ONLY_NO_TOKEN"], not token
                    )
                    self.assertEqual(
                        server.browser_open.call_args.args[0],
                        f"http://127.0.0.1:58100?token={server.app.token}",
                    )

    def test_unavailable_extra_address_keeps_only_the_running_loopback_listener(self):
        def disconnect_adapter(stack, task_server, server, config, events):
            server.http_start.side_effect = [None, SystemExit(1)]

        with (
            TemporaryDirectory() as directory,
            patch.object(path, "_data_dir", Path(directory)),
            patch.object(log.logger, "warning") as warning,
        ):
            binding = Path(directory) / "config/web-bind.txt"
            binding.parent.mkdir()
            binding.write_text("192.0.2.9", encoding="utf-8")
            _, server = self.launch(
                automatic=False, token="secret", configure_startup=disconnect_adapter
            )
            self.assertEqual(
                [call.args[1:] for call in server.http_start.call_args_list],
                [("127.0.0.1", 58100), ("192.0.2.9", 58100)],
            )
            self.assertEqual(server.registration.record["listen_host"], "127.0.0.1")
            self.assertTrue(server.registration.record["ready"])
            self.assertFalse(server.app.config["WEBVIEW_LOCAL_ONLY_NO_TOKEN"])
            self.assertTrue(
                any("仅允许本机直连" in call.args[0] for call in warning.call_args_list)
            )
            self.assertEqual(binding.read_text(encoding="utf-8"), "192.0.2.9")

    def test_resource_install_finishes_before_the_single_process_start(self):
        for result in ({"ok": True}, {"ok": False}):
            with self.subTest(result=result):
                events, server = self.launch(resource=True, resource_result=result)
                self.assertEqual(
                    events, ["check resource", "install resource", ("start", "0")]
                )
                server.start.assert_called_once_with("0", automatic=True)

    def test_resource_check_error_keeps_existing_resources_and_starts(self):
        events, server = self.launch(resource=True, resource_result=OSError("offline"))
        self.assertEqual(events, ["check resource", ("start", "0")])
        server.install_resource.assert_not_called()

    def test_cached_page_install_finishes_before_process_task_admission(self):
        events, server = self.launch(
            resource=True, resource_result={"ok": False}, existing_install=True
        )
        self.assertEqual(
            events,
            [
                "check resource",
                "install resource",
                "existing install finished",
                ("start", "0"),
            ],
        )
        server.start.assert_called_once_with("0", automatic=True)

    def test_stop_or_shutdown_during_resource_install_cancels_pending_start(self):
        for cancel in ("stop", "shutdown"):
            with self.subTest(cancel=cancel):
                events, server = self.launch(resource=True, cancel=cancel)
                self.assertEqual(events, ["check resource", "install resource"])
                server.start.assert_not_called()

    def test_http_stop_cancels_startup_while_resource_install_blocks_profile_changes(
        self,
    ):
        from arknights_mower.solvers import record
        from arknights_mower.utils import crash_recovery
        from arknights_mower.utils.resource_update_job import ResourceUpdateJob

        real_thread = threading.Thread
        completed = threading.Event()
        outcome = {}
        request_threads = []

        def configure(stack, task_server, server, config, events):
            job = ResourceUpdateJob()
            server.resource_update = job
            server.install_resource = Mock(wraps=task_server.install_resource)
            server.app.before_request(task_server.serialize_configuration_requests)
            server.app.teardown_request(task_server.release_configuration_lock)
            server.app.add_url_rule("/stop", view_func=task_server.stop)
            server.app.register_blueprint(task_server.config_profiles_bp)
            server.app.config.update(
                CONFIG_PROFILES_LOCKS=task_server.configuration_profile_locks,
                CONFIG_PROFILES_BUSY=task_server.configuration_profiles_busy,
                CONFIG_BACKUP_BUSY=job.running,
            )
            create_profile = stack.enter_context(
                patch(
                    "arknights_mower.utils.config_profiles.create_profile",
                    side_effect=ValueError("activation must wait for installation"),
                )
            )
            outcome["create_profile"] = create_profile

            def requests_during_install():
                try:
                    with server.app.test_client() as client:
                        headers = {
                            "token": "startup-test",
                            "X-Mower-Settings": "1",
                            "X-Mower-Config-Generation": "0",
                        }
                        outcome["profile"] = client.post(
                            "/config-profiles",
                            headers=headers,
                            json={"name": "blocked", "inherit": []},
                        )
                        outcome["stop"] = client.get("/stop", headers=headers)
                        outcome["cancelled"] = config.stop_mower.is_set()
                except Exception as error:
                    outcome["error"] = error
                finally:
                    completed.set()

            def install(_package_path, _expected_version):
                worker = real_thread(target=requests_during_install)
                request_threads.append(worker)
                worker.start()
                outcome["requests_before_finish"] = completed.wait(1)
                events.append("resource finished")

            main = importlib.import_module("arknights_mower.__main__")
            for target, name, value in (
                (job, "_install", install),
                (task_server, "resource_update", job),
                # Avoid importing resource_version in the temporary sys.modules.
                (task_server, "_request_title_refresh", Mock()),
                (task_server, "config", config),
                (task_server, "mower_thread", None),
                (task_server, "shutdown", SimpleNamespace(closing=False)),
                (task_server, "active_job", lambda: False),
                (task_server, "_mower_busy_response", lambda: None),
                (task_server, "_performance_test_status", lambda: {"status": "idle"}),
                (task_server, "maa_check_job", {"status": "idle"}),
                (
                    main,
                    "device_control",
                    SimpleNamespace(active=False, configuration_lock=threading.RLock()),
                ),
                (record, "current_state", lambda: {}),
                (record, "save_state_to_db", Mock(return_value=True)),
                (runtime, "record_task_stop", Mock()),
                (instance_supervisor, "task_intent", Mock()),
                (crash_recovery, "cancel", Mock()),
            ):
                stack.enter_context(patch.object(target, name, value))

        try:
            events, server = self.launch(
                resource=True, token="startup-test", configure_startup=configure
            )
        finally:
            for worker in request_threads:
                worker.join(2)
        self.assertNotIn("error", outcome)
        self.assertTrue(outcome["requests_before_finish"])
        self.assertEqual(outcome["profile"].status_code, 409)
        self.assertEqual(outcome["stop"].status_code, 200)
        self.assertEqual(outcome["stop"].data, b"true")
        self.assertTrue(outcome["cancelled"])
        outcome["create_profile"].assert_not_called()
        self.assertEqual(events, ["check resource", "resource finished"])
        server.start.assert_not_called()

    def test_resource_automation_is_independent_of_task_autostart(self):
        events, server = self.launch(automatic=False, resource=True)
        self.assertEqual(events, ["check resource", "install resource"])
        server.start.assert_not_called()

    def test_configuration_change_during_resource_check_discards_pending_start_and_install(
        self,
    ):
        for automatic in (False, True):
            with self.subTest(automatic=automatic):
                events, server = self.launch(
                    automatic=automatic,
                    resource=True,
                    configuration_change="resource_check",
                )
                self.assertEqual(events, ["check resource", "configuration changed"])
                server.install_resource.assert_not_called()
                server.start.assert_not_called()

    def test_configuration_change_before_startup_worker_cancels_its_original_intent(
        self,
    ):
        events, server = self.launch(
            resource=True,
            configuration_change="http_ready",
        )
        self.assertEqual(events, ["configuration changed"])
        server.get_resource_version.assert_not_called()
        server.install_resource.assert_not_called()
        server.start.assert_not_called()

    def test_configuration_change_before_resource_check_failure_cancels_pending_start(
        self,
    ):
        events, server = self.launch(
            resource=True,
            resource_result=OSError("offline"),
            configuration_change="resource_check",
        )
        self.assertEqual(events, ["check resource", "configuration changed"])
        server.install_resource.assert_not_called()
        server.start.assert_not_called()

    def test_configuration_change_after_existing_install_cancels_pending_start(self):
        events, server = self.launch(
            resource=True,
            existing_install=True,
            configuration_change="existing_install",
        )
        self.assertEqual(
            events,
            [
                "check resource",
                "install resource",
                "existing install finished",
                "configuration changed",
            ],
        )
        server.start.assert_not_called()

    def test_disabled_updates_preserve_automatic_task_start_without_resource_maintenance(
        self,
    ):
        events, server = self.launch(resource=True, updates_enabled=False)
        self.assertEqual(events, [("start", "0")])
        server.get_resource_version.assert_not_called()
        server.install_resource.assert_not_called()

    def test_restart_policy_overrides_the_saved_autostart_option(self):
        for automatic in (False, True):
            for resume_run, mode, expected in (
                ("0", "preserve", None),
                ("1", "preserve", "2"),
                ("1", "", "2"),
                ("0", "", None),
                ("0", "0", "0"),
                ("0", "1", "1"),
            ):
                with self.subTest(
                    automatic=automatic, resume_run=resume_run, mode=mode
                ):
                    events, server = self.launch(
                        automatic=automatic,
                        restart=True,
                        resume_run=resume_run,
                        resume_mode=mode,
                    )
                    self.assertEqual(
                        events, [] if expected is None else [("start", expected)]
                    )
                    self.assertEqual(server.start.call_count, int(expected is not None))

    def test_stopped_instance_stays_stopped_after_software_update(self):
        for automatic in (False, True):
            with self.subTest(automatic=automatic):
                events, server = self.launch(
                    automatic=automatic,
                    restart=True,
                    resource=True,
                )
                expected = ["check resource", "install resource"]
                self.assertEqual(events, expected)
                server.start.assert_not_called()


def test_synchronous_resource_install_allows_http_stop_before_completion(monkeypatch):
    import server
    from arknights_mower.solvers import record
    from arknights_mower.utils import (
        config,
        config_profiles,
        crash_recovery,
    )
    from arknights_mower.utils.resource_update_job import ResourceUpdateJob

    entered, release, stopped = threading.Event(), threading.Event(), threading.Event()
    outcome = {}
    job = ResourceUpdateJob()
    app = Flask(__name__)
    app.token = "resource-test"
    app.before_request(server.serialize_configuration_requests)
    app.teardown_request(server.release_configuration_lock)
    app.add_url_rule(
        "/resource/install", view_func=server.install_resource, methods=["POST"]
    )
    app.add_url_rule("/stop", view_func=server.stop)
    cancelled = threading.Event()

    def install(_package_path, _expected_version):
        entered.set()
        release.wait(3)

    for target, name, value in (
        (job, "_install", install),
        (server, "app", app),
        (server, "resource_update", job),
        (server, "mower_thread", None),
        (server, "active_job", lambda: False),
        (server, "_mower_busy_response", lambda: None),
        (config, "stop_mower", cancelled),
        (config_profiles, "current_generation", lambda: "0"),
        (record, "current_state", lambda: {}),
        (record, "save_state_to_db", Mock(return_value=True)),
        (runtime, "record_task_stop", Mock()),
        (instance_supervisor, "task_intent", Mock()),
        (crash_recovery, "cancel", Mock()),
    ):
        monkeypatch.setattr(target, name, value)

    headers = {"token": "resource-test", "X-Mower-Config-Generation": "0"}

    def install_request():
        with app.test_client() as client:
            outcome["install"] = client.post(
                "/resource/install", headers=headers, json={}
            )

    def stop_request():
        try:
            with app.test_client() as client:
                outcome["stop"] = client.get("/stop", headers=headers)
        finally:
            stopped.set()

    installer = threading.Thread(target=install_request)
    stopper = threading.Thread(target=stop_request)
    installer.start()
    try:
        assert entered.wait(2)
        stopper.start()
        completed_before_release = stopped.wait(1)
        cancelled_before_release = cancelled.is_set()
        assert "install" not in outcome
    finally:
        release.set()
        installer.join(2)
        if stopper.ident is not None:
            stopper.join(2)
        if job.thread is not None:
            job.thread.join(2)
    assert not installer.is_alive()
    assert not stopper.is_alive()
    assert completed_before_release
    assert cancelled_before_release
    assert outcome["stop"].data == b"true"
    assert outcome["install"].json["ok"] is True
