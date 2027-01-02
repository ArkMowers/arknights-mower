import gc
import io
import json
import shlex
import subprocess
import sys
import tempfile
import unittest
import weakref
from concurrent.futures import Future
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

from arknights_mower.utils.maa_check import (
    MAA_CHECK_SCRIPT,
    maa_check_command,
    maa_check_params,
    maa_check_timeout_result,
    parse_maa_check_output,
    run_maa_check,
    worker_main,
)
from arknights_mower.utils.maa_storage import storage_root


def run_worker(mode, params):
    if mode == "frozen":
        return run_maa_check(params)
    output = io.StringIO()
    with (
        patch.object(sys, "argv", ["-c", json.dumps(params)]),
        patch.object(sys, "path", list(sys.path)),
        redirect_stdout(output),
    ):
        exec(MAA_CHECK_SCRIPT, {})
    return json.loads(output.getvalue())


class TestMaaCheck(unittest.TestCase):
    def test_frozen_version_probe_never_imports_sdk_or_connects(self):
        with patch(
            "arknights_mower.utils.maa_update.read_installed_version",
            return_value="v6.test",
        ) as probe:
            self.assertEqual(
                run_maa_check({"version_only": True, "maa_path": "/MAA"}),
                {"status": "success", "message": "v6.test"},
            )
        probe.assert_called_once_with("/MAA")

    def test_source_version_probe_only_calls_native_version_function(self):
        version = MagicMock(return_value=b"v6.test")
        params = {"version_only": True, "core_path": "/MAA/core"}
        output = io.StringIO()
        with (
            patch(
                "ctypes.CDLL", return_value=SimpleNamespace(AsstGetVersion=version)
            ) as load,
            patch.object(sys, "argv", ["-c", json.dumps(params)]),
            redirect_stdout(output),
            self.assertRaises(SystemExit),
        ):
            exec(MAA_CHECK_SCRIPT, {})
        self.assertEqual(
            json.loads(output.getvalue()), {"status": "success", "message": "v6.test"}
        )
        load.assert_called_once_with("/MAA/core")
        version.assert_called_once_with()

    def test_resource_load_failure_prevents_connection_in_both_worker_modes(self):
        asst = MagicMock()
        asst.load.return_value = False
        params = {
            "maa_path": "/MAA",
            "adb": "device",
            "maa_adb_path": "adb",
            "maa_conn_preset": "General",
            "maa_touch_option": "maatouch",
        }
        for mode in ("source", "frozen"):
            with (
                self.subTest(mode=mode),
                patch.dict(
                    sys.modules,
                    {
                        "asst": SimpleNamespace(),
                        "asst.asst": SimpleNamespace(Asst=asst),
                    },
                ),
            ):
                result = run_worker(mode, params)
                self.assertEqual(result["status"], "error")
                self.assertIn("资源加载失败", result["message"])
                asst.assert_not_called()

    def test_check_route_keeps_the_active_application_sessions_transport(self):
        import server
        from arknights_mower.utils.device.application import DeviceControl

        conf = SimpleNamespace(
            maa_path="/maa",
            maa_adb_path="missing-manual-adb",
            adb="stale-device",
            maa_conn_preset="General",
            maa_touch_option="maatouch",
        )
        device = SimpleNamespace(
            device_id="USB-123",
            client=SimpleNamespace(adb_bin="sdk-adb", device_id="USB-123"),
            close=lambda: None,
        )
        adapter = SimpleNamespace(open=lambda conf, **kwargs: device)
        control = DeviceControl(lambda: conf, adapter)
        self.assertTrue(control.start().ok)
        self.addCleanup(control.close)
        with (
            patch.dict(
                sys.modules,
                {"arknights_mower.__main__": SimpleNamespace(device_control=control)},
            ),
            patch.object(server.config, "conf", conf),
            patch.object(server.app, "token", "maa-test-token", create=True),
            patch.dict(server.maa_check_job, {"status": "idle", "result": None}),
            patch.object(server, "Thread") as worker,
        ):
            response = server.app.test_client().get(
                "/check-maa", headers={"token": "maa-test-token"}
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["status"], "running")
        worker.return_value.start.assert_called_once_with()
        command = worker.call_args.kwargs["args"][0]
        params = json.loads(command[-1])
        self.assertEqual(params["maa_adb_path"], "sdk-adb")
        self.assertEqual(params["adb"], "USB-123")

    def test_failed_session_does_not_retain_maa_check_requests(self):
        import server
        from arknights_mower.utils.device.application import DeviceControl
        from arknights_mower.utils.device.recovery import DeviceRecoveryError

        device = SimpleNamespace(device_id="USB-A", close=lambda: None)
        adapter = SimpleNamespace(open=lambda conf, **kwargs: device)
        control = DeviceControl(lambda: SimpleNamespace(adb="USB-A"), adapter)
        self.assertTrue(control.start().ok)
        self.addCleanup(control.close)

        def fail(_):
            raise DeviceRecoveryError("设备离线")

        self.assertFalse(control.execute(fail).ok)
        requests = weakref.WeakSet()

        class TrackedRequest(server.app.request_class):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                requests.add(self)

        with (
            patch.dict(
                sys.modules,
                {"arknights_mower.__main__": SimpleNamespace(device_control=control)},
            ),
            patch.object(server.app, "request_class", TrackedRequest),
            patch.object(server.app, "token", "maa-test-token", create=True),
            patch.dict(server.maa_check_job, {"status": "idle", "result": None}),
            patch.object(server, "Thread") as worker,
            patch.object(control, "execute", wraps=control.execute) as execute,
        ):
            client = server.app.test_client()
            for headers in ({}, {"token": "wrong"}):
                self.assertEqual(
                    client.get("/check-maa", headers=headers).status_code, 403
                )
            execute.assert_not_called()
            for _ in range(5):
                with client.get(
                    "/check-maa", headers={"token": "maa-test-token"}
                ) as response:
                    self.assertEqual(
                        response.json,
                        {"status": "error", "message": "MAA测试启动失败：设备离线"},
                    )
            del response
            worker.assert_not_called()
        gc.collect()
        self.assertFalse(requests)

    def test_session_check_uses_verified_adb_and_serial(self):
        for configured_adb in ("", "missing-manual-adb"):
            with self.subTest(configured_adb=configured_adb):
                conf = SimpleNamespace(
                    maa_path="/maa",
                    maa_adb_path=configured_adb,
                    adb="stale-device",
                    maa_conn_preset="General",
                    maa_touch_option="maatouch",
                )
                device = SimpleNamespace(
                    client=SimpleNamespace(adb_bin="sdk-adb", device_id="USB-123")
                )
                with patch("arknights_mower.utils.maa_check.config.conf", conf):
                    command = maa_check_command(maa_check_params(device=device))
                params = json.loads(command[-1])
                self.assertEqual(params["maa_adb_path"], "sdk-adb")
                self.assertEqual(params["adb"], "USB-123")

    def test_check_uses_configured_device(self):
        mock_conf = MagicMock(
            maa_path="/maa",
            maa_adb_path="adb",
            adb="configured-device",
            maa_conn_preset="CompatMac",
            maa_touch_option="maatouch",
        )

        with patch("arknights_mower.utils.maa_check.config.conf", mock_conf):
            params = maa_check_params()

        self.assertEqual(params["adb"], "configured-device")
        self.assertEqual(json.loads(maa_check_command(params)[-1]), params)

    def test_workers_load_incremental_resources_and_report_connection_outcomes(self):
        params = {
            "maa_path": "/MAA",
            "maa_adb_path": "sdk-adb",
            "adb": "bound-device",
            "maa_conn_preset": "General",
            "maa_touch_option": "maatouch",
        }
        outcomes = (
            (True, None, {"status": "success", "message": "MAA v6.test 连接成功"}),
            (
                False,
                None,
                {
                    "status": "connection_failed",
                    "message": "MAA 连接失败，请检查设备连接和 MAA 连接配置。",
                },
            ),
            (
                None,
                RuntimeError("SDK failure"),
                {"status": "error", "message": "MAA测试异常：SDK failure"},
            ),
        )
        for mode in ("source", "frozen"):
            for connected, error, expected in outcomes:
                with self.subTest(mode=mode, status=expected["status"]):
                    asst = MagicMock()
                    asst.load.return_value = True
                    instance = asst.return_value
                    instance.get_version.return_value = "v6.test"
                    instance.connect.return_value = connected
                    instance.connect.side_effect = error
                    with (
                        patch(
                            "arknights_mower.utils.device.adb_client.server.guard_adb"
                        ) as guard,
                        patch.dict(
                            sys.modules,
                            {
                                "asst": SimpleNamespace(),
                                "asst.asst": SimpleNamespace(Asst=asst),
                            },
                        ),
                    ):
                        self.assertEqual(run_worker(mode, params), expected)
                    asst.load.assert_called_once_with(
                        path=Path("/MAA"),
                        incremental_path=storage_root("/MAA") / "cache",
                        user_dir=storage_root("/MAA") / "user",
                    )
                    guard.assert_called_once_with("sdk-adb", timeout=10)
                    self.assertEqual(
                        instance.set_instance_option.call_args_list,
                        [call(2, "maatouch"), call(4, "0"), call(5, "0")],
                    )
                    instance.connect.assert_called_once_with(
                        "sdk-adb", "bound-device", "General"
                    )

    def test_idle_mumu_pro_check_follows_only_the_bound_vm_and_current_adb(self):
        from arknights_mower.utils.config.conf import Conf
        from arknights_mower.utils.device.mumu_pro import MuMuProController
        from arknights_mower.utils.device.preflight_io import ProductionPreflightIO
        from arknights_mower.utils.device.session import InstanceObservation

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            app = root / "MuMuPlayer.app"
            adb = app / "Contents/MacOS/MuMuEmulator.app/Contents/MacOS/tools/adb"
            conf = Conf(
                maa_conn_preset="CompatMac",
                device={
                    "preset_id": "macos.mumu_pro",
                    "installation_path": str(app),
                    "instance_id": "2",
                    "topology_fingerprint": "bound-vm",
                    "last_serial": "127.0.0.1:1111",
                    "adb_path": str(root / "old/adb"),
                },
            )
            sdk = MagicMock()
            sdk.return_value.get_version.return_value = "v6.test"
            with (
                patch("arknights_mower.utils.path._data_dir", root),
                patch("arknights_mower.utils.maa_check.config.conf", conf),
                patch.dict(sys.modules, {"asst.asst": SimpleNamespace(Asst=sdk)}),
                patch.object(MuMuProController, "inspect", autospec=True) as inspect,
                patch.object(
                    ProductionPreflightIO,
                    "validate_adb",
                    side_effect=lambda path: path == str(adb),
                ),
                patch(
                    "arknights_mower.utils.device.adb_client.server.guard_adb"
                ) as guard,
            ):
                params = json.loads(maa_check_command(maa_check_params())[-1])
                inspect.return_value = InstanceObservation("running", "127.0.0.1:2222")
                self.assertEqual(run_maa_check(params)["status"], "success")
                self.assertEqual(inspect.call_args.args[1].instance_id, "2")
                self.assertEqual(
                    inspect.call_args.args[1].topology_fingerprint, "bound-vm"
                )
                guard.assert_called_once_with(str(adb), timeout=10)
                sdk.return_value.connect.assert_called_once_with(
                    str(adb), "127.0.0.1:2222", "CompatMac"
                )
                inspect.return_value = InstanceObservation("stopped")
                self.assertEqual(run_maa_check(params)["status"], "error")
                inspect.side_effect = ValueError("实例文件已变化")
                self.assertIn("实例文件已变化", run_maa_check(params)["message"])
                self.assertEqual(sdk.return_value.connect.call_count, 1)
                self.assertEqual(conf.adb, "127.0.0.1:1111")
                conf.device.topology_fingerprint = ""
                manual = maa_check_params()
                self.assertEqual(run_maa_check(manual)["status"], "success")
                sdk.return_value.connect.assert_called_with(
                    str(adb), "127.0.0.1:1111", "CompatMac"
                )
                device = SimpleNamespace(
                    client=SimpleNamespace(device_id="active", adb_bin="active-adb")
                )
                self.assertNotIn("mumu_pro", maa_check_params(device=device))

    def test_mumu_pro_path_is_quoted_only_for_maacore(self):
        from arknights_mower.utils.config.conf import Conf
        from arknights_mower.utils.device.preflight_io import ProductionPreflightIO

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            app = root / "MuMuPlayer Pro.app"
            adb = str(
                app / "Contents/MacOS/MuMu Android Device.app/Contents/MacOS/tools/adb"
            )
            conf = Conf(
                maa_conn_preset="CompatMac",
                device={
                    "preset_id": "macos.mumu_pro",
                    "installation_path": str(app),
                    "last_serial": "127.0.0.1:26656",
                },
            )
            sdk = MagicMock()
            with (
                patch("arknights_mower.utils.path._data_dir", root),
                patch("arknights_mower.utils.maa_check.config.conf", conf),
                patch.dict(sys.modules, {"asst.asst": SimpleNamespace(Asst=sdk)}),
                patch.object(
                    ProductionPreflightIO,
                    "validate_adb",
                    side_effect=lambda p: p == adb,
                ),
                patch(
                    "arknights_mower.utils.device.adb_client.server.guard_adb"
                ) as guard,
            ):
                result = run_maa_check(maa_check_params())
                self.assertEqual(result["status"], "success", result)
                guard.assert_called_once_with(adb, timeout=10)
                sdk.return_value.connect.assert_called_once()
                command, serial, preset = sdk.return_value.connect.call_args.args
                if sys.platform == "win32":
                    self.assertEqual(command, adb)
                else:
                    self.assertEqual(
                        shlex.split(f"{command} devices"), [adb, "devices"]
                    )
                self.assertEqual((serial, preset), ("127.0.0.1:26656", "CompatMac"))

    def test_failed_check_reports_core_reason_and_existing_log(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "Application Support"
            log = root / "user/debug/asst.log"
            log.parent.mkdir(parents=True)
            log.touch()
            params = {
                "maa_path": str(root / "MAA"),
                "load_options": {"user_dir": str(root / "user")},
                "maa_adb_path": "sdk-adb",
                "adb": "bound-device",
                "maa_conn_preset": "CompatMac",
                "maa_touch_option": "maatouch",
            }
            sdk = MagicMock()
            sdk.CallBackType.side_effect = lambda callback: callback

            def reject(*args):
                send = sdk.call_args.kwargs["callback"]
                send(2, b'{"what":"ConnectFailed","why":"device not found"}', None)
                return False

            sdk.return_value.connect.side_effect = reject
            with (
                patch.dict(sys.modules, {"asst.asst": SimpleNamespace(Asst=sdk)}),
                patch(
                    "arknights_mower.utils.device.adb_client.server.guard_adb"
                ) as guard,
            ):
                result = run_maa_check(params)
                self.assertEqual(result["status"], "connection_failed")
                self.assertIn("device not found", result["message"])
                self.assertIn(str(log), result["message"])
                guard.side_effect = RuntimeError("ADB 版本不一致")
                self.assertIn("ADB 版本不一致", run_maa_check(params)["message"])
                sdk.return_value.connect.assert_called_once()

    def test_check_logs_outcome_once_in_parent(self):
        import server

        for status in ("success", "connection_failed", "timeout"):
            result = Future()
            output = json.dumps({"status": status, "message": "MAA 测试结果"})
            with (
                self.subTest(status=status),
                patch.object(server, "run_command") as run,
                self.assertLogs(server.logger, level="INFO") as logs,
            ):
                if status == "timeout":
                    run.side_effect = subprocess.TimeoutExpired("mower", 30)
                else:
                    run.return_value = subprocess.CompletedProcess([], 0, output, "")
                server._run_maa_connectivity_check(["mower"], result)
            self.assertEqual(result.result()["status"], status)
            self.assertEqual(len(logs.records), 1)
            self.assertEqual(logs.records[0].log_group, "maa-runtime")
            self.assertIn(result.result()["message"], logs.output[0])

    def test_manager_uses_sibling_mower_for_frozen_version_check(self):
        with (
            patch("arknights_mower.utils.maa_check.frozen", return_value=True),
            patch.object(sys, "executable", str(Path("Contents/MacOS/manager"))),
        ):
            command = maa_check_command({"version_only": True})
        self.assertEqual(
            command[:2], [str(Path("Contents/MacOS/mower")), "--maa-check-worker"]
        )

    def test_abnormal_process_exit_is_not_reported_as_connection_failure(self):
        result = parse_maa_check_output("", "  <no Python frame>\n", 1)

        self.assertEqual(result["status"], "error")
        self.assertIn("MAA测试进程异常退出：1", result["message"])

    def test_timeout_has_distinct_status(self):
        self.assertEqual(
            maa_check_timeout_result(5),
            {
                "status": "timeout",
                "message": "MAA连通性测试超时（5秒），已终止测试进程",
            },
        )

    def test_check_params_are_json_serializable(self):
        conf = SimpleNamespace(
            maa_path="@app/测试目录",
            maa_adb_path="custom-adb",
            adb="configured-device",
            maa_conn_preset="CompatMac",
            maa_touch_option="maatouch",
        )
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.dict("os.environ", {"MOWER_ANDROID": "0"}),
            patch("arknights_mower.utils.path._data_dir", Path(directory)),
            patch("arknights_mower.utils.maa_check.config.conf", conf),
        ):
            target = Path(directory) / "测试目录"
            root = storage_root(target)
            params = maa_check_params("explicit-device")

        self.assertEqual(
            json.loads(maa_check_command(params)[-1]),
            {
                "maa_path": str(target),
                "load_options": {
                    "path": str(target),
                    "incremental_path": str(root / "cache"),
                    "user_dir": str(root / "user"),
                },
                "maa_adb_path": "custom-adb",
                "adb": "explicit-device",
                "maa_conn_preset": "CompatMac",
                "maa_touch_option": "maatouch",
            },
        )

    def test_command_uses_c_for_source_mode(self):
        with patch("arknights_mower.utils.maa_check.frozen", return_value=False):
            command = maa_check_command({"adb": "device"})
        self.assertEqual(command[0], sys.executable)
        self.assertEqual(command[1], "-c")
        self.assertEqual(command[2], MAA_CHECK_SCRIPT)
        self.assertEqual(command[3], json.dumps({"adb": "device"}, ensure_ascii=False))

    def test_command_routes_frozen_to_worker_subcommand(self):
        with patch("arknights_mower.utils.maa_check.frozen", return_value=True):
            command = maa_check_command({"adb": "device"})
        self.assertEqual(
            command,
            [
                sys.executable,
                "--maa-check-worker",
                json.dumps({"adb": "device"}, ensure_ascii=False),
            ],
        )

    def test_run_maa_check_reports_error_when_asst_missing(self):
        # run_maa_check must load `asst` from maa_path/Python; a bogus path makes
        # the import fail, and the en-route exception becomes an "error" result.
        before = list(sys.path)
        result = run_maa_check(
            {
                "maa_path": "/missing",
                "maa_adb_path": "adb",
                "adb": "device",
                "maa_conn_preset": "CompatMac",
                "maa_touch_option": "maatouch",
            }
        )
        self.assertEqual(result["status"], "error")
        self.assertIn("Python", result["message"])
        self.assertIn("安装", result["message"])
        # The MAA dir is only needed to load `asst`; it must not leak onto the
        # shared sys.path of a process that keeps running (e.g. the test runner).
        self.assertEqual(sys.path, before)

    def test_run_maa_check_tolerates_missing_maa_path(self):
        # A payload lacking "maa_path" must surface as an "error" result, not a
        # NameError from the sys.path cleanup in the finally block.
        result = run_maa_check({"adb": "device"})
        self.assertEqual(result["status"], "error")

    def test_worker_main_prints_json_result(self):
        payload = json.dumps(
            {
                "maa_path": "/missing",
                "maa_adb_path": "adb",
                "adb": "device",
                "maa_conn_preset": "CompatMac",
                "maa_touch_option": "maatouch",
            }
        )
        with patch("builtins.print") as mock_print:
            worker_main(payload)
        text = mock_print.call_args.args[0]
        self.assertEqual(json.loads(text)["status"], "error")
        # ensure_ascii keeps the payload pure-ASCII so a windowed frozen launcher
        # with a locale-dependent (e.g. GBK) console still round-trips.
        self.assertTrue(text.isascii())


if __name__ == "__main__":
    unittest.main()
