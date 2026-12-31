"""Cross-platform update coordination; all processes and files are test-owned."""

import errno
import gc
import io
import json
import logging
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import weakref
from contextlib import closing, contextmanager
from pathlib import Path
from queue import Queue
from types import SimpleNamespace
from unittest.mock import Mock, call, patch
from urllib.request import getproxies_environment

from arknights_mower.utils import path as mower_path
from arknights_mower.utils import update_runtime as runtime


def permission_error_saying(text):
    """A ``PermissionError(13)`` whose ``str()`` is exactly ``text``."""
    return type(
        "LabelledPermissionError",
        (PermissionError,),
        {"__str__": lambda self: text},
    )(13, "denied")


class SubmissionLockTests(unittest.TestCase):
    def test_only_native_lock_contention_becomes_a_busy_verdict(self):
        windows_lock = OSError(errno.EACCES, "locked")
        windows_lock.winerror = 33
        windows_permission = OSError(errno.EACCES, "access denied")
        windows_permission.winerror = 5
        cases = (
            ("linux", OSError(errno.EAGAIN, "locked"), True),
            ("darwin", OSError(errno.EWOULDBLOCK, "locked"), True),
            ("linux", PermissionError(errno.EACCES, "access denied"), False),
            ("linux", OSError(errno.EBADF, "bad descriptor"), False),
            ("win32", OSError(errno.EACCES, "CRT locking violation"), True),
            ("win32", windows_lock, True),
            ("win32", windows_permission, False),
            ("win32", OSError(errno.EBADF, "bad descriptor"), False),
        )
        for platform, error, busy in cases:
            with (
                self.subTest(platform=platform, error=error),
                tempfile.TemporaryDirectory() as folder,
            ):
                acquire = Mock(side_effect=error)
                backend = (
                    SimpleNamespace(locking=acquire, LK_NBLCK=1, LK_UNLCK=0)
                    if platform == "win32"
                    else SimpleNamespace(flock=acquire, LOCK_EX=2, LOCK_NB=4, LOCK_UN=8)
                )
                module = "msvcrt" if platform == "win32" else "fcntl"
                with (
                    patch.object(runtime.sys, "platform", platform),
                    patch.dict(sys.modules, {module: backend}),
                ):
                    if busy:
                        with self.assertRaisesRegex(
                            runtime.LockBusyError, "其他实例正在提交更新任务"
                        ) as caught:
                            with runtime.submission_lock(folder):
                                self.fail("contended lock entered its body")
                        self.assertIsInstance(caught.exception, ValueError)
                        self.assertIs(caught.exception.__cause__, error)
                    else:
                        with self.assertRaises(OSError) as caught:
                            with runtime.submission_lock(folder):
                                self.fail("failed lock entered its body")
                        self.assertIs(caught.exception, error)
                acquire.assert_called_once()

    def test_body_failure_releases_the_native_lock(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(RuntimeError, "body failed"):
                with runtime.submission_lock(folder):
                    raise RuntimeError("body failed")
            with runtime.submission_lock(folder):
                self.assertTrue((Path(folder) / "submission.lock").is_file())


class UpdateStorageTests(unittest.TestCase):
    def test_explicit_launch_does_not_inherit_automatic_recovery_permission(self):
        for previous in ("0", "1", "unknown"):
            with (
                self.subTest(previous=previous),
                patch.dict(
                    os.environ,
                    {"MOWER_RECOVERY_RUN": previous, "MOWER_UPDATE_REPLAN": "1"},
                ),
            ):
                result = runtime.launch_environment({"running": False}, "new-restart")
                self.assertNotIn("MOWER_RECOVERY_RUN", result)
                self.assertNotIn("MOWER_UPDATE_REPLAN", result)
                self.assertEqual(result["MOWER_RESUME_RUN"], "0")

    def test_shared_tmp_storage_preserves_installation_isolation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch.object(mower_path, "_data_dir", root / "data"):
                with patch.object(mower_path, "global_space", "first"):
                    first = runtime.state_dir(root / "install")
                with patch.object(mower_path, "global_space", "second"):
                    second = runtime.state_dir(root / "install")
                other = runtime.state_dir(root / "another-install")
            self.assertEqual(first.parent, root / "data/tmp/updates")
            self.assertEqual(first, second)
            self.assertNotEqual(first, other)

    def test_dmg_inspection_uses_tmp_and_removes_failed_mount_workspace(self):
        from arknights_mower.utils import software_update_package as package

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            mounts = []

            def fail_mount(arguments, **kwargs):
                mount = Path(arguments[arguments.index("-mountpoint") + 1])
                self.assertEqual(mount.parent.parent, root / "tmp/updates")
                self.assertTrue(mount.is_dir())
                mounts.append(mount)
                raise OSError("mount failed")

            with (
                patch.object(mower_path, "_data_dir", root),
                patch.object(package.subprocess, "run", side_effect=fail_mount),
                self.assertRaisesRegex(ValueError, "无法只读挂载"),
            ):
                package._dmg_version(root / "release.dmg")
            self.assertEqual(len(mounts), 1)
            self.assertFalse(mounts[0].parent.exists())


class ProxyEnvironmentTests(unittest.TestCase):
    def test_lowercase_wins_even_when_empty_regardless_of_insertion_order(self):
        for name in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
            for value in ("socks5h://127.0.0.1:7897", ""):
                for reverse in (False, True):
                    items = [(name.upper(), "old"), (name, value)]
                    if reverse:
                        items.reverse()
                    # A plain mapping deliberately models POSIX duplicate keys,
                    # even when this regression test runs on Windows.
                    with self.subTest(name=name, value=value, reverse=reverse):
                        with patch.object(runtime.os, "environ", dict(items)):
                            result = runtime.launch_environment({})
                        self.assertEqual(result[name], value)
                        self.assertNotIn(name.upper(), result)

    def test_only_uppercase_and_absent_variables(self):
        with patch.object(runtime.os, "environ", {"HTTPS_PROXY": "https://proxy:7897"}):
            result = runtime.launch_environment({})
        self.assertEqual(result["https_proxy"], "https://proxy:7897")
        self.assertNotIn("http_proxy", result)
        self.assertNotIn("HTTPS_PROXY", result)

    def test_real_environment_keeps_platform_proxy_semantics(self):
        with patch.dict(os.environ, {}, clear=True):
            os.environ["HTTP_PROXY"] = "http://127.0.0.1:18080"
            os.environ["http_proxy"] = "http://127.0.0.1:17897"
            before = getproxies_environment()
            result = runtime.launch_environment({})
            if os.name == "nt":
                self.assertEqual(os.environ["HTTP_PROXY"], os.environ["http_proxy"])
            else:
                self.assertNotEqual(os.environ["HTTP_PROXY"], os.environ["http_proxy"])
        with patch.dict(os.environ, result, clear=True):
            self.assertEqual(getproxies_environment(), before)

    def test_saved_proxy_override_and_clearing_restore_inherited_environment(self):
        from arknights_mower.utils import network_settings as network

        for proxy in (
            "http://127.0.0.1:7897",
            "socks5://127.0.0.1:7897",
            "socks5h://127.0.0.1:7897",
        ):
            with (
                self.subTest(proxy=proxy),
                patch.dict(
                    os.environ,
                    {
                        "HTTPS_PROXY": "http://inherited:7897",
                        "NO_PROXY": "internal.example",
                    },
                    clear=True,
                ),
                patch.object(network, "_base_environment", None),
                patch.object(network, "_effective_settings", None),
                patch.object(
                    network,
                    "get_settings",
                    return_value={"http_proxy": proxy, "github_proxy": ""},
                ) as settings,
            ):
                network.apply_http_proxy()
                result = runtime.launch_environment({})
                for name in ("http_proxy", "https_proxy", "all_proxy"):
                    self.assertEqual(result[name], proxy)
                self.assertIn("127.0.0.1", result["no_proxy"])
                settings.return_value = {"http_proxy": "", "github_proxy": ""}
                network.apply_http_proxy()
                result = runtime.launch_environment({})
                self.assertEqual(result["https_proxy"], "http://inherited:7897")
                self.assertNotIn("all_proxy", result)
                self.assertIn("internal.example", result["no_proxy"])


class ProcessAliveTests(unittest.TestCase):
    class _Call:
        def __init__(self, result):
            self.result = result

        def __call__(self, *args):
            return self.result

    class _Kernel:
        def __init__(self, wait_result):
            self.OpenProcess = ProcessAliveTests._Call(1)
            self.WaitForSingleObject = ProcessAliveTests._Call(wait_result)
            self.CloseHandle = ProcessAliveTests._Call(True)

    def test_windows_wait_timeout_is_still_alive(self):
        import ctypes

        kernel = self._Kernel(258)  # WAIT_TIMEOUT
        with (
            patch.object(runtime.sys, "platform", "win32"),
            patch.object(ctypes, "WinDLL", return_value=kernel, create=True),
        ):
            self.assertTrue(runtime.process_alive(1234))

    def test_windows_signaled_process_is_dead(self):
        import ctypes

        kernel = self._Kernel(0)  # WAIT_OBJECT_0
        with (
            patch.object(runtime.sys, "platform", "win32"),
            patch.object(ctypes, "WinDLL", return_value=kernel, create=True),
        ):
            self.assertFalse(runtime.process_alive(1234))

    def test_windows_wait_failure_is_conservatively_alive(self):
        import ctypes

        kernel = self._Kernel(0xFFFFFFFF)  # WAIT_FAILED
        with (
            patch.object(runtime.sys, "platform", "win32"),
            patch.object(ctypes, "WinDLL", return_value=kernel, create=True),
        ):
            self.assertTrue(runtime.process_alive(1234))


class RegistrationIdentityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.state = Path(temporary.name)
        self.path = self.state / "instances/launch.json"
        self.record = {
            "id": "launch",
            "pid": 1234,
            "kind": "instance",
            "executable": r"C:\Mower\mower.exe",
        }

    def test_software_update_shutdown_matches_only_the_active_installation_job(self):
        registration = object.__new__(runtime.RuntimeRegistration)
        registration.directory = self.state
        registration.request = self.state / "shutdown" / "launch.json"
        job = "a" * 32
        runtime.write_json(self.state / "active/owner.json", {"id": job})
        runtime.write_json(registration.request, {"manager": True})
        self.assertIsNone(registration.software_update_shutdown_job())
        runtime.write_json(registration.request, {"job": job})
        self.assertIsNone(registration.software_update_shutdown_job())
        runtime.write_json(self.state / "jobs" / job / "job.json", {"id": job})
        self.assertEqual(registration.software_update_shutdown_job(), job)
        runtime.write_json(self.state / "active/owner.json", {"id": "b" * 32})
        self.assertIsNone(registration.software_update_shutdown_job())

    @unittest.skipUnless(sys.platform == "win32", "Windows process snapshot")
    def test_legacy_scans_reuse_process_entry_type_and_close_each_snapshot(self):
        import ctypes

        kernel = Mock()
        kernel.CreateToolhelp32Snapshot.side_effect = [11, 12]
        kernel.Process32FirstW.return_value = False
        with (
            patch.object(runtime, "process_alive", return_value=True),
            patch.object(ctypes, "WinDLL", return_value=kernel),
        ):
            self.assertTrue(runtime.registered_process_alive(self.record))
            pointer = kernel.Process32FirstW.argtypes[1]
            self.assertTrue(runtime.registered_process_alive(self.record))
            self.assertIs(kernel.Process32FirstW.argtypes[1], pointer)
            self.assertIs(kernel.Process32NextW.argtypes[1], pointer)
        self.assertEqual(kernel.CloseHandle.call_args_list, [call(11), call(12)])

    @unittest.skipUnless(sys.platform == "win32", "Windows manager registration")
    def test_manager_can_start_after_legacy_registration_pid_is_reused(self):
        from arknights_mower.utils.manager_instances import InstanceController

        storage = self.state / "saved-instances.json"
        manager = InstanceController(storage)
        space = str(self.state / "instance-data")
        record = {**self.record, "space": space, "managed": True, "ready": True}
        runtime.write_json(storage, [{"name": "fixture", "path": space}])
        runtime.write_json(self.path, record)
        stop = self.state / "shutdown/launch.json"
        runtime.write_json(stop, {"manager": True})
        with (
            patch.object(runtime, "state_dir", return_value=self.state),
            patch.object(runtime, "process_alive", return_value=True),
            patch.object(
                runtime, "_windows_process_name", return_value="MOWER.EXE"
            ) as process_name,
        ):
            item = manager.get_instances()[0]
            self.assertEqual(item["state"], "stopping")
            self.assertFalse(item["can_start"])
            process_name.return_value = "svchost.exe"
            item = manager.get_instances()[0]
        self.assertEqual(item["state"], "stopped")
        self.assertTrue(item["can_start"])
        self.assertTrue(item["editable"])
        self.assertTrue(stop.exists())  # A supervised replacement can reuse the ID.

    @unittest.skipUnless(sys.platform == "win32", "Windows manager reservation")
    def test_manager_releases_startup_reservation_after_launcher_pid_is_reused(self):
        from arknights_mower.utils.manager_instances import InstanceController

        storage = self.state / "saved-instances.json"
        space = str(self.state / "instance-data")
        runtime.write_json(storage, [{"name": "fixture", "path": space}])
        manager = InstanceController(storage)
        launch_id = "a" * 32
        reservation = self.state / "manager-controls/reserved.json"
        request = self.state / "shutdown" / f"{launch_id}.json"
        runtime.write_json(
            reservation,
            {
                **self.record,
                "id": launch_id,
                "space": space,
                "managed": True,
                "ready": False,
                "process_created_at": 100,
            },
        )
        runtime.write_json(request, {"manager": True})
        with (
            patch.object(runtime, "state_dir", return_value=self.state),
            patch.object(runtime, "process_alive", return_value=True),
            patch.object(runtime, "process_creation_time", side_effect=(100, 200)),
        ):
            self.assertEqual(manager.get_instances()[0]["state"], "stopping")
            item = manager.get_instances()[0]
        self.assertEqual(item["state"], "stopped")
        self.assertTrue(item["can_start"])
        self.assertFalse(reservation.exists())
        self.assertFalse(request.exists())

    def test_creation_time_identifies_reuse_by_another_mower(self):
        record = {**self.record, "process_created_at": 100}
        runtime.write_json(self.path, record)
        with (
            patch.object(runtime.sys, "platform", "win32"),
            patch.object(runtime, "process_alive", return_value=True),
            patch.object(
                runtime, "process_creation_time", return_value=100
            ) as creation_time,
            patch.object(runtime, "_windows_process_name", return_value="mower.exe"),
        ):
            self.assertEqual(runtime.instances(self.state, timeout=0), [record])
            creation_time.return_value = 200
            self.assertEqual(runtime.instances(self.state, timeout=0), [])
        self.assertEqual(runtime.read_json(self.path), record)

    def test_unavailable_identity_leaves_possibly_live_record_in_scan(self):
        record = {**self.record, "process_created_at": 100}
        runtime.write_json(self.path, record)
        with (
            patch.object(runtime.sys, "platform", "win32"),
            patch.object(runtime, "process_alive", return_value=True),
            patch.object(runtime, "process_creation_time", return_value=None),
            patch.object(runtime, "_windows_process_name", return_value=None),
        ):
            self.assertEqual(runtime.instances(self.state, timeout=0), [record])
        self.assertTrue(self.path.exists())

    def test_shutdown_wait_uses_original_registration_after_pid_reuse(self):
        from arknights_mower.utils import software_update_worker

        record = {**self.record, "process_created_at": 100}
        runtime.write_json(self.path, record)
        worker = object.__new__(software_update_worker.Worker)
        worker.state = self.state
        worker.work = self.state / "job"
        worker.job = {"id": "update"}
        worker.report = Mock()
        worker_clock = SimpleNamespace(
            monotonic=Mock(side_effect=(0, 0, 91)), sleep=Mock()
        )
        with (
            patch.object(runtime.sys, "platform", "win32"),
            patch.object(runtime, "process_alive", return_value=True),
            patch.object(runtime, "process_creation_time", side_effect=(100, 200)),
            patch.object(software_update_worker, "time", worker_clock),
            patch.object(
                software_update_worker, "wait_for_supervisor_release"
            ) as release,
        ):
            worker.stop_instances()
        self.assertEqual(worker.stopped, [record])
        release.assert_called_once_with(record, 90)
        worker_clock.sleep.assert_not_called()

    @unittest.skipUnless(
        sys.platform in {"win32", "darwin", "linux"}, "Native process creation time"
    )
    def test_published_creation_time_identifies_the_real_process(self):
        registration = runtime.RuntimeRegistration(
            "instance", directory=self.state, maintenance=False
        )
        self.addCleanup(registration.close)
        record = runtime.read_json(registration.path)
        self.assertGreater(record["process_created_at"], 0)
        self.assertEqual(
            [owner["id"] for owner in runtime.instances(self.state, timeout=0)],
            [record["id"]],
        )
        self.assertFalse(
            runtime.registered_process_alive(
                {**record, "process_created_at": record["process_created_at"] - 1}
            )
        )

    @unittest.skipUnless(sys.platform in {"darwin", "linux"}, "POSIX manager")
    def test_manager_releases_stale_registration_and_startup_reservation(self):
        from arknights_mower.utils.manager_instances import InstanceController

        storage = self.state / "saved-instances.json"
        space = str(self.state / "instance-data")
        runtime.write_json(storage, [{"name": "fixture", "path": space}])
        manager = InstanceController(storage)
        launch_id = "a" * 32
        registration = self.state / "instances" / f"{launch_id}.json"
        reservation = self.state / "manager-controls/reserved.json"
        request = self.state / "shutdown" / f"{launch_id}.json"
        identity = runtime.process_identity(os.getpid())
        live = {
            **self.record,
            **identity,
            "id": launch_id,
            "pid": os.getpid(),
            "space": space,
            "managed": True,
            "ready": True,
        }
        stale = {**live, "process_created_at": live["process_created_at"] - 1}
        with patch.object(runtime, "state_dir", return_value=self.state):
            for path in (registration, reservation):
                with self.subTest(path=path.parent.name):
                    runtime.write_json(path, live)
                    runtime.write_json(request, {"manager": True})
                    self.assertEqual(manager.get_instances()[0]["state"], "stopping")
                    runtime.write_json(path, stale)
                    item = manager.get_instances()[0]
                    self.assertEqual(item["state"], "stopped")
                    self.assertTrue(item["can_start"])
                    self.assertEqual(path.exists(), path == registration)
                    self.assertEqual(request.exists(), path == registration)
                    path.unlink(missing_ok=True)
                    request.unlink(missing_ok=True)

    def test_linux_different_boot_identifies_reuse_even_at_the_same_tick(self):
        record = {
            **self.record,
            "process_created_at": 100,
            "process_boot_id": "previous-boot",
        }
        runtime.write_json(self.path, record)
        with (
            patch.object(runtime.sys, "platform", "linux"),
            patch.object(runtime, "process_alive", return_value=True),
            patch.object(runtime, "process_creation_time", return_value=100),
            patch.object(
                runtime, "_linux_boot_id", return_value="current-boot"
            ) as boot,
        ):
            self.assertEqual(runtime.instances(self.state, timeout=0), [])
            self.assertTrue(self.path.exists())
            boot.return_value = None
            self.assertEqual(runtime.instances(self.state, timeout=0), [record])
            boot.return_value = "current-boot"
            del record["process_boot_id"]
            runtime.write_json(self.path, record)
            self.assertEqual(runtime.instances(self.state, timeout=0), [record])

    def test_linux_start_time_parses_process_name_with_spaces_and_parentheses(self):
        stat = b"123 (name with ) parentheses) S " + b"1 " * 18 + b"765 42"
        with patch.object(Path, "read_bytes", return_value=stat):
            self.assertEqual(runtime._linux_process_creation_time(123), 765)


class InstanceScanTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="mower 登记 ")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.path = self.directory / "instances/live.json"
        self.record = {"id": "live", "pid": os.getpid(), "kind": "instance"}
        runtime.write_json(self.path, self.record)

    def test_transient_read_error_recovers_without_deleting_live_record(self):
        read_text = Path.read_text
        calls = []

        def read(path, *args, **kwargs):
            if path == self.path:
                calls.append(path)
                if len(calls) == 1:
                    raise PermissionError("temporarily locked")
            return read_text(path, *args, **kwargs)

        with patch.object(Path, "read_text", read):
            self.assertEqual(runtime.instances(self.directory), [self.record])
        self.assertEqual(len(calls), 2)
        self.assertTrue(self.path.exists())

    def test_read_failures_share_one_scan_budget_and_preserve_all_files(self):
        other = self.path.with_name("second.json")
        runtime.write_json(other, self.record)
        clock = [0.0]
        fake_time = SimpleNamespace(
            monotonic=lambda: clock[0],
            sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds),
        )
        with (
            patch.object(Path, "read_text", side_effect=PermissionError("locked")),
            patch.object(runtime, "time", fake_time),
        ):
            with self.assertRaisesRegex(
                runtime.InstanceScanError, "无法完整读取实例登记"
            ):
                runtime.instances(self.directory)
        self.assertAlmostEqual(clock[0], 5)
        self.assertTrue(self.path.exists())
        self.assertTrue(other.exists())

    def test_invalid_content_is_preserved(self):
        for value in (
            "",
            "not-json",
            "{",
            "[]",
            "{}",
            '{"pid":true}',
            '{"pid":0}',
            '{"pid":"123"}',
        ):
            with self.subTest(value=value):
                self.path.write_text(value, encoding="utf-8")
                with self.assertRaises(runtime.InstanceScanError):
                    runtime.instances(self.directory, timeout=0)
                self.assertEqual(self.path.read_text(encoding="utf-8"), value)

    def test_file_removed_by_exiting_instance_is_ignored(self):
        with patch.object(Path, "read_text", side_effect=FileNotFoundError):
            self.assertEqual(runtime.instances(self.directory), [])
        self.assertTrue(self.path.exists())  # The scanner did not delete it.

    def test_only_confirmed_dead_process_is_cleaned_up(self):
        with patch.object(runtime, "process_alive", return_value=False):
            self.assertEqual(runtime.instances(self.directory), [])
        self.assertFalse(self.path.exists())

    def test_unreadable_directory_is_not_an_empty_snapshot(self):
        with patch.object(
            Path, "iterdir", side_effect=PermissionError("directory locked")
        ):
            with self.assertRaises(runtime.InstanceScanError):
                runtime.instances(self.directory, timeout=0)

    def test_permission_error_quotes_errno_size_and_likely_causes(self):
        with patch.object(Path, "read_text", side_effect=PermissionError(13, "denied")):
            with self.assertRaises(runtime.InstanceScanError) as caught:
                runtime.instances(self.directory, timeout=0)
        message = str(caught.exception)
        self.assertIn("无法完整读取实例登记，请稍后重试或检查文件权限", message)
        self.assertIn(str(self.path), message)
        self.assertIn("[Errno 13]", message)
        # 异常串已经带了错误码，这里不得再重复写一遍 errno=13。
        self.assertNotIn("errno=", message)
        self.assertIn("文件大小", message)
        self.assertIn("常见原因", message)

    def test_errno_is_only_spelled_out_when_the_message_hides_it(self):
        cases = {
            "半角括号": ("[Errno 13] denied", False),
            "全角括号": ("【Errno 13】拒绝访问", False),
            "大写": ("[ERRNO 13] denied", False),
            "未携带": ("登记文件被占用", True),
        }
        for name, (text, explicit) in cases.items():
            with self.subTest(name):
                with patch.object(
                    Path, "read_text", side_effect=permission_error_saying(text)
                ):
                    with self.assertRaises(runtime.InstanceScanError) as caught:
                        runtime.instances(self.directory, timeout=0)
                message = str(caught.exception)
                self.assertIn("13", message)
                self.assertEqual("errno=13" in message, explicit)
                # 无论哪种写法，errno 都只出现一次（不重复渲染同一个错误码）。
                self.assertEqual(message.lower().count("errno"), 1)

    def test_every_scan_failure_is_kept_in_details_and_counted(self):
        other = self.path.with_name("another.json")
        runtime.write_json(other, self.record)
        with patch.object(Path, "read_text", side_effect=PermissionError(13, "denied")):
            with self.assertRaises(runtime.InstanceScanError) as caught:
                runtime.instances(self.directory, timeout=0)
        error = caught.exception
        self.assertIn("另有 1 个登记读取失败", str(error))
        self.assertEqual(len(error.details), 2)
        # 登记按文件名排序扫描，another.json 排在 live.json 之前。
        self.assertEqual(error.details[0]["path"], str(other))
        self.assertEqual(error.details[0]["kind"], "file")
        self.assertEqual(error.details[0]["errno"], 13)
        for detail in error.details:
            self.assertEqual(
                set(detail), {"path", "kind", "errno", "winerror", "size", "error"}
            )

    def test_unlistable_directory_is_reported_as_a_directory(self):
        with patch.object(Path, "iterdir", side_effect=PermissionError(13, "denied")):
            with self.assertRaises(runtime.InstanceScanError) as caught:
                runtime.instances(self.directory, timeout=0)
        message = str(caught.exception)
        self.assertIn("目录", message)
        self.assertIn("无法列举", message)
        self.assertNotIn("另有", message)
        detail = caught.exception.details[0]
        self.assertEqual(detail["kind"], "directory")
        self.assertEqual(detail["path"], str(self.directory / "instances"))
        self.assertIsNone(detail["size"])

    def test_invalid_content_detail_omits_platform_codes(self):
        self.path.write_text("{", encoding="utf-8")
        with self.assertRaises(runtime.InstanceScanError) as caught:
            runtime.instances(self.directory, timeout=0)
        detail = caught.exception.details[0]
        self.assertEqual(detail["path"], str(self.path))
        self.assertIsNone(detail["errno"])
        self.assertIsNone(detail["winerror"])
        self.assertNotIn("errno=", str(caught.exception))

    def test_scan_error_stays_constructible_with_a_plain_message(self):
        error = runtime.InstanceScanError("unreadable")
        self.assertEqual(str(error), "unreadable")
        self.assertEqual(error.details, [])

    def test_tray_best_effort_scan_does_not_delete_unknown_registrations(self):
        self.path.write_text("{", encoding="utf-8")
        self.assertEqual(runtime.managed_instances(self.directory), [])
        self.assertEqual(runtime.unified_managers(self.directory), [])
        self.assertTrue(self.path.exists())


class OcrWorkerScanCleanupTests(unittest.TestCase):
    """A dead model worker leaves registration and shutdown request to clean."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="mower ocr worker ")
        self.addCleanup(temporary.cleanup)
        self.state = Path(temporary.name)
        (self.state / "instances").mkdir()
        self.requests = self.state / "shutdown"

    def register(self, record):
        runtime.write_json(self.state / "instances" / f"{record['id']}.json", record)
        runtime.write_json(self.requests / f"{record['id']}.json", {})

    def test_dead_worker_removes_registration_and_shutdown_request(self):
        record = {"id": "worker", "pid": 2**31 - 1, "kind": "ocr-worker"}
        self.register(record)
        with patch.object(runtime, "process_alive", return_value=False):
            self.assertEqual(runtime.instances(self.state), [])
        self.assertFalse((self.state / "instances/worker.json").exists())
        self.assertFalse((self.requests / "worker.json").exists())

    def test_dead_other_kind_keeps_its_shutdown_request(self):
        record = {"id": "instance", "pid": 2**31 - 1, "kind": "instance"}
        self.register(record)
        with patch.object(runtime, "process_alive", return_value=False):
            self.assertEqual(runtime.instances(self.state), [])
        self.assertTrue((self.requests / "instance.json").exists())

    def test_live_worker_keeps_pending_shutdown_request(self):
        # A concurrent scan must not cancel the request update shutdown waits on.
        record = {"id": "worker", "pid": os.getpid(), "kind": "ocr-worker"}
        self.register(record)
        self.assertEqual(runtime.instances(self.state), [record])
        self.assertTrue((self.requests / "worker.json").exists())


@contextmanager
def windows_read_handle(path):
    """Hold a real Windows handle which allows reads but denies replacement."""
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateFileW(str(path), 0x80000000, 1, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        kernel.CloseHandle(handle)


class AtomicJsonTests(unittest.TestCase):
    def test_nonsharing_errors_are_not_retried_on_any_platform(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "index.json"
            runtime.write_json(path, {"packages": ["old"]})
            with patch.object(
                runtime.os, "replace", side_effect=OSError("disk error")
            ) as replace:
                with self.assertRaises(OSError):
                    runtime.write_json(path, {"packages": ["new"]})
            self.assertEqual(replace.call_count, 1)
            self.assertEqual(runtime.read_json(path), {"packages": ["old"]})
            self.assertEqual(list(Path(folder).iterdir()), [path])

    @unittest.skipIf(os.name == "nt", "POSIX open-file replacement semantics")
    def test_posix_can_replace_file_while_reader_keeps_old_handle(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "index.json"
            runtime.write_json(path, {"version": "old"})
            with path.open(encoding="utf-8") as old:
                runtime.write_json(path, {"version": "new"})
                self.assertEqual(json.load(old), {"version": "old"})
            self.assertEqual(runtime.read_json(path), {"version": "new"})

    @unittest.skipUnless(os.name == "nt", "Windows native sharing locks")
    def test_windows_retries_until_reader_releases_handle(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "index.json"
            runtime.write_json(path, {"version": "old"})
            attempted = threading.Event()
            errors = []
            replace = os.replace

            def observed_replace(source, destination):
                try:
                    return replace(source, destination)
                except OSError:
                    attempted.set()
                    raise

            def publish():
                try:
                    runtime.write_json(path, {"version": "new"})
                except Exception as exc:
                    errors.append(exc)

            with patch.object(runtime.os, "replace", side_effect=observed_replace):
                with windows_read_handle(path):
                    thread = threading.Thread(target=publish)
                    thread.start()
                    seen = attempted.wait(3)
                thread.join(10)
            self.assertTrue(seen, "writer never encountered the real sharing lock")
            self.assertFalse(thread.is_alive())
            self.assertEqual(errors, [])
            self.assertEqual(runtime.read_json(path), {"version": "new"})

    @unittest.skipUnless(os.name == "nt", "Windows native sharing locks")
    def test_windows_persistent_lock_keeps_old_json_and_cleans_temporary(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "index.json"
            runtime.write_json(path, {"version": "old"})
            with windows_read_handle(path):
                with self.assertRaises(PermissionError):
                    runtime.write_json(path, {"version": "new"})
            self.assertEqual(runtime.read_json(path), {"version": "old"})
            self.assertEqual(list(Path(folder).iterdir()), [path])


@unittest.skipUnless(os.name == "nt", "Windows shared registration heartbeat")
class WindowsRegistrationHeartbeatTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="mower heartbeat ")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.clock = self.enterContext(
            patch.object(runtime.time, "time", return_value=100.0)
        )
        with patch.object(threading.Thread, "start"):
            self.registration = runtime.RuntimeRegistration(
                "instance", directory=self.directory, maintenance=False
            )
        self.addCleanup(self.registration.close)
        self.registration.record["ready"] = True
        self.registration.idle = lambda: True
        self.registration.publish()

    def tick(self, when):
        self.clock.return_value = when
        with patch.object(self.registration.closed, "wait", side_effect=[False, True]):
            self.registration._heartbeat()

    def scan(self):
        return runtime.instances(self.directory, timeout=0)

    def test_unchanged_heartbeats_reach_another_process_without_file_writes(self):
        with patch.object(runtime, "write_json", wraps=runtime.write_json) as write:
            for tick in range(101, 401):
                self.tick(float(tick))
            self.assertEqual(write.call_count, 0)
        self.assertEqual(runtime.read_json(self.registration.path)["heartbeat"], 100)
        self.assertEqual(self.scan()[0]["heartbeat"], 400)
        self.assertTrue(runtime.automatic_update_idle(self.scan()))
        child = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys; from arknights_mower.utils.update_runtime import instances; "
                "print(instances(sys.argv[1])[0]['heartbeat'])",
                str(self.directory),
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(float(child.stdout), 400)
        self.clock.return_value = 406
        self.assertFalse(runtime.automatic_update_idle(self.scan()))

    def test_manager_and_ocr_publish_unchanged_observations_without_rewrites(self):
        for kind in ("manager", "ocr-service", "ocr-worker"):
            with self.subTest(kind=kind), patch.object(threading.Thread, "start"):
                directory = self.directory / kind
                registration = runtime.RuntimeRegistration(
                    kind, directory=directory, maintenance=False
                )
                try:
                    self.clock.return_value += 10
                    with patch.object(runtime, "write_json") as write:
                        registration.publish(heartbeat=True)
                        write.assert_not_called()
                    self.assertEqual(
                        runtime.instances(directory)[0]["heartbeat"],
                        self.clock.return_value,
                    )
                finally:
                    registration.close()

    def test_state_changes_and_missing_or_edited_files_force_replacement(self):
        self.tick(110.0)
        path = self.registration.path
        self.registration.idle = lambda: False
        self.tick(111.0)
        busy = runtime.read_json(path)
        self.assertFalse(busy["idle"])
        self.assertEqual(busy["heartbeat"], 111)
        self.tick(121.0)
        self.assertFalse(runtime.automatic_update_idle(self.scan()))
        runtime.write_json(path, {**busy, "idle": True})
        self.assertFalse(runtime.automatic_update_idle(self.scan()))
        self.tick(122.0)
        self.assertFalse(runtime.read_json(path)["idle"])
        path.unlink()
        self.tick(123.0)
        self.assertEqual(runtime.read_json(path)["heartbeat"], 123)
        self.registration.record["port"] = 12345
        self.tick(124.0)
        self.assertEqual(runtime.read_json(path)["port"], 12345)
        self.registration.idle = lambda: True
        self.tick(125.0)
        self.assertTrue(runtime.automatic_update_idle(self.scan()))

    def test_type_only_edit_is_repaired_before_renewing_idle(self):
        path = self.registration.path
        saved = runtime.read_json(path)
        runtime.write_json(path, {**saved, "idle": 1})
        self.tick(110.0)
        self.assertIs(runtime.read_json(path)["idle"], True)
        self.assertTrue(runtime.automatic_update_idle(self.scan()))
        self.tick(120.0)
        self.assertEqual(runtime.read_json(path)["heartbeat"], 110)
        self.assertEqual(self.scan()[0]["heartbeat"], 120)

    def test_lost_mapping_falls_back_to_file_then_resumes_sharing(self):
        self.registration._heartbeat_view.close()
        self.tick(110.0)
        self.assertEqual(runtime.read_json(self.registration.path)["heartbeat"], 110)
        self.tick(120.0)
        self.assertEqual(runtime.read_json(self.registration.path)["heartbeat"], 110)
        self.assertEqual(self.scan()[0]["heartbeat"], 120)

    def test_reader_at_publication_cannot_claim_the_mapping_before_the_writer(self):
        write = runtime.write_json

        def publish_and_scan(path, record, **options):
            write(path, record, **options)
            # Hold the reader open across the return to the publisher.
            self.enterContext(
                runtime._heartbeat_mapping(
                    runtime._heartbeat_snapshot(runtime.read_json(path)),
                    access=runtime.mmap.ACCESS_READ,
                )
            )

        with patch.object(runtime, "write_json", side_effect=publish_and_scan):
            self.clock.return_value = 110.0
            self.registration.publish()
        self.tick(120.0)
        self.assertEqual(runtime.read_json(self.registration.path)["heartbeat"], 110)
        self.assertEqual(self.scan()[0]["heartbeat"], 120)

    def test_failed_change_does_not_renew_idle_and_next_heartbeat_retries(self):
        self.tick(110.0)
        self.registration.idle = lambda: False
        self.clock.return_value = 120.0
        with (
            patch.object(os, "fsync", side_effect=OSError("sync failed")),
            self.assertRaises(OSError),
        ):
            self.registration.publish(heartbeat=True)
        self.assertIsNone(self.registration._heartbeat_view)
        self.assertTrue(runtime.read_json(self.registration.path)["idle"])
        self.assertFalse(runtime.automatic_update_idle(self.scan()))
        self.tick(121.0)
        self.assertFalse(runtime.read_json(self.registration.path)["idle"])
        self.assertFalse(runtime.automatic_update_idle(self.scan()))

    def test_missing_or_torn_heartbeat_cannot_refresh_an_old_observation(self):
        self.tick(112.0)
        shared = self.registration._heartbeat_view
        shared[8:] = bytes(8)
        self.assertFalse(runtime.automatic_update_idle(self.scan()))
        self.tick(113.0)
        self.assertTrue(runtime.automatic_update_idle(self.scan()))
        old = runtime.read_json(self.registration.path)
        self.registration.close()
        self.assertTrue(shared.closed)
        runtime.write_json(self.registration.path, old)
        self.assertFalse(runtime.automatic_update_idle(self.scan()))

    def test_unavailable_shared_memory_falls_back_to_file_heartbeats(self):
        with patch.object(runtime, "_heartbeat_mapping", side_effect=OSError):
            self.registration.publish()
            self.tick(115.0)
            self.assertEqual(
                runtime.read_json(self.registration.path)["heartbeat"], 115
            )
            self.assertTrue(runtime.automatic_update_idle(self.scan()))


class RuntimeRegistrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="mower registration ")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        state = patch.object(runtime, "state_dir", return_value=self.directory)
        state.start()
        self.addCleanup(state.stop)
        self.registration = runtime.RuntimeRegistration(
            "instance", name="test", maintenance=False
        )
        self.addCleanup(self.registration.close)

    def test_close_releases_registration_and_its_callbacks(self):
        registration = runtime.RuntimeRegistration("instance", maintenance=False)
        registration.running = Mock(return_value=False)
        owner = weakref.ref(registration)
        callback = weakref.ref(registration.running)
        registration.close()
        del registration
        gc.collect()
        self.assertIsNone(owner())
        self.assertIsNone(callback())

    def capture_exit_callbacks(self):
        callbacks = []
        hooks = SimpleNamespace(register=callbacks.append, unregister=callbacks.remove)
        self.enterContext(patch.object(runtime, "atexit", hooks))
        return callbacks

    def test_close_failure_preserves_exit_cleanup(self):
        callbacks = self.capture_exit_callbacks()
        registration = runtime.RuntimeRegistration("instance", maintenance=False)
        try:
            with patch.object(Path, "unlink", side_effect=PermissionError):
                with self.assertRaises(PermissionError):
                    registration.close()
            self.assertTrue(registration.path.exists())
            self.assertEqual(len(callbacks), 1)
            callbacks.pop()()
            self.assertFalse(registration.path.exists())
            self.assertFalse(registration.thread.is_alive())
        finally:
            registration.closed.set()
            registration.thread.join(3)

    @unittest.skipUnless(os.name == "nt", "Windows native sharing locks")
    def test_ocr_close_survives_concurrent_registration_reader(self):
        registration = runtime.RuntimeRegistration("ocr-service", maintenance=False)
        self.addCleanup(registration.close)
        runtime.write_json(registration.request, {"idle_only": True})
        with registration.path.open("rb") as reader:
            # Release the real non-delete-sharing handle only after unlink fails.
            clock = SimpleNamespace(
                monotonic=time.monotonic, sleep=lambda _: reader.close()
            )
            with patch.object(runtime, "time", clock):
                registration.close()
            self.assertTrue(reader.closed)
        self.assertFalse(registration.thread.is_alive())
        self.assertFalse(registration.path.exists())
        self.assertFalse(registration.request.exists())

    def test_persistent_shutdown_file_lock_keeps_exit_cleanup_bounded(self):
        registration = self.registration
        runtime.write_json(registration.request, {"idle_only": True})
        unlink = Path.unlink
        elapsed = 0.0

        def sleep(seconds):
            nonlocal elapsed
            elapsed += seconds
            self.assertLess(elapsed, 6)

        def busy(path, **kwargs):
            if path == registration.request:
                error = PermissionError("sharing violation")
                error.winerror = 32
                raise error
            unlink(path, **kwargs)

        with (
            patch.object(runtime.sys, "platform", "win32"),
            patch.object(
                runtime, "time", SimpleNamespace(monotonic=lambda: elapsed, sleep=sleep)
            ),
            patch.object(Path, "unlink", busy),
            self.assertRaises(PermissionError),
        ):
            registration.close()
        self.assertGreaterEqual(elapsed, 5)
        self.assertTrue(registration.request.exists())
        registration.close()
        self.assertFalse(registration.request.exists())

    def test_failed_heartbeat_start_removes_registration_and_exit_hook(self):
        callbacks = self.capture_exit_callbacks()
        directory = self.directory / "failed-start"
        with (
            patch.object(threading.Thread, "start", side_effect=RuntimeError("busy")),
            self.assertRaisesRegex(RuntimeError, "busy"),
        ):
            runtime.RuntimeRegistration(
                "instance", directory=directory, maintenance=False
            )
        self.assertFalse(callbacks)
        self.assertEqual(list((directory / "instances").glob("*.json")), [])

    def test_maintenance_start_failure_survives_failed_registration_cleanup(self):
        callbacks = self.capture_exit_callbacks()
        directory = self.directory / "failed-maintenance"
        start_thread = threading.Thread.start
        unlink = Path.unlink

        def start(thread):
            if thread.name == "mower-backup-cleanup":
                raise RuntimeError("maintenance unavailable")
            start_thread(thread)

        def remove(path, **kwargs):
            if path.parent == directory / "instances" and path.suffix == ".json":
                raise PermissionError("registration locked")
            unlink(path, **kwargs)

        with (
            patch.object(threading.Thread, "start", start),
            patch.object(Path, "unlink", remove),
            self.assertRaisesRegex(RuntimeError, "maintenance unavailable") as error,
        ):
            runtime.RuntimeRegistration("instance", directory=directory)
        self.assertIn("registration locked", error.exception.__notes__[0])
        self.assertEqual(len(callbacks), 1)
        (path,) = (directory / "instances").glob("*.json")
        callbacks.pop()()
        self.assertFalse(path.exists())

    def test_relay_heartbeat_clears_link_on_disconnect(self):
        status = {
            "state": "connected",
            "message": "中转已连接",
            "url": "https://trial.free.mower.work:58000",
        }
        self.registration.relay_status = status.copy
        self.registration.publish()
        self.assertEqual(
            runtime.read_json(self.registration.path)["relay_subdomain"], "trial"
        )
        status.update(state="reconnecting", message="连接已断开，稍后重新连接", url="")
        self.registration.publish()
        record = runtime.read_json(self.registration.path)
        self.assertEqual(record["relay_subdomain"], "")
        self.assertEqual(record["relay_state"], "reconnecting")
        self.assertEqual(record["relay_message"], status["message"])

    def test_manual_update_waits_for_active_order_but_manager_stop_is_immediate(self):
        registration = self.registration
        registration.running_trade_order = lambda: True
        runtime.write_json(registration.request, {"job": "manual"})
        registration.publish()
        self.assertTrue(runtime.read_json(registration.path)["running_trade_order"])
        self.assertFalse(registration.shutdown_requested())
        job = "a" * 32
        runtime.write_json(registration.request, {"job": job, "force_restart": True})
        self.assertFalse(registration.shutdown_requested())
        runtime.write_json(registration.directory / "active/owner.json", {"id": job})
        runtime.write_json(
            registration.directory / "jobs" / job / "job.json", {"id": job}
        )
        self.assertFalse(registration.shutdown_requested())
        runtime.write_json(
            registration.directory / "active/force-restart.json", {"id": job}
        )
        self.assertTrue(registration.shutdown_requested())
        self.assertTrue(registration.force_restart_requested(job))
        self.assertFalse(registration.force_restart_requested("b" * 32))
        runtime.write_json(registration.request, {"manager": True})
        self.assertTrue(registration.shutdown_requested())
        runtime.write_json(registration.request, {"job": "manual"})
        registration.running_trade_order = lambda: False
        self.assertTrue(registration.shutdown_requested())

    def test_automatic_shutdown_waits_for_current_idle_state(self):
        registration = self.registration
        idle = False
        registration.idle = lambda: idle
        runtime.write_json(registration.request, {"job": "auto", "idle_only": True})
        self.assertFalse(registration.shutdown_requested())
        idle = True
        self.assertTrue(registration.shutdown_requested())
        registration.publish()
        self.assertTrue(runtime.read_json(registration.path)["idle"])
        idle = False
        self.assertFalse(registration.shutdown_requested())
        runtime.write_json(registration.request, {"job": "manual"})
        self.assertTrue(registration.shutdown_requested())

    def test_publish_encodes_a_snapshot_while_launcher_adds_registration_fields(self):
        encoding = threading.Event()
        resume = threading.Event()
        errors = []
        published = []
        real_chunks = json.JSONEncoder.iterencode
        real_replace = os.replace

        def chunks(encoder, value, _one_shot=False):
            for index, chunk in enumerate(real_chunks(encoder, value, _one_shot)):
                if threading.current_thread() is publisher and index == 2:
                    encoding.set()
                    if not resume.wait(3):
                        raise TimeoutError("launcher did not release JSON encoding")
                yield chunk

        def replace(source, destination):
            if threading.current_thread() is publisher:
                published.append(json.loads(Path(source).read_text(encoding="utf-8")))
            real_replace(source, destination)

        def publish():
            try:
                self.registration.publish()
            except Exception as exc:
                errors.append(exc)

        publisher = threading.Thread(target=publish)
        with (
            patch.object(json.JSONEncoder, "iterencode", chunks),
            patch.object(runtime.os, "replace", side_effect=replace),
        ):
            publisher.start()
            try:
                self.assertTrue(encoding.wait(3), "publication never began encoding")
                self.registration.record.update(
                    listen_host="127.0.0.1", token_hash="test"
                )
            finally:
                resume.set()
                publisher.join(3)
        self.assertFalse(publisher.is_alive())
        self.assertEqual(errors, [])
        self.assertNotIn("listen_host", published[0])
        self.registration.publish()
        self.assertEqual(
            runtime.read_json(self.registration.path)["listen_host"], "127.0.0.1"
        )

    def test_late_launcher_publish_cannot_recreate_closed_registration(self):
        self.registration.close()
        self.registration.record.update(ready=True, port=58001)
        self.registration.publish()
        self.assertFalse(self.registration.path.exists())
        self.assertFalse(self.registration.thread.is_alive())

    @unittest.skipUnless(os.name == "nt", "Windows native sharing locks")
    def test_close_waits_for_inflight_heartbeat_before_removing_registration(self):
        attempted = threading.Event()
        closed = threading.Event()
        held = []
        errors = []
        released = False
        real_replace = os.replace

        def replace(source, destination):
            if (
                Path(destination) == self.registration.path
                and threading.current_thread() is self.registration.thread
                and not held
            ):
                lock = windows_read_handle(source)
                lock.__enter__()
                held.append(lock)
                attempted.set()
            real_replace(source, destination)

        def close():
            try:
                self.registration.close()
            except Exception as exc:
                errors.append(exc)
            finally:
                closed.set()

        closer = threading.Thread(target=close)
        try:
            with patch.object(runtime.os, "replace", side_effect=replace):
                self.assertTrue(
                    attempted.wait(3), "heartbeat never reached replacement"
                )
                closer.start()
                self.assertFalse(
                    closed.wait(3.3), "close returned before publication ended"
                )
                self.assertTrue(self.registration.path.exists())
                held[0].__exit__(None, None, None)
                released = True
                self.assertTrue(closed.wait(3), "close never completed after release")
                closer.join(3)
                self.registration.thread.join(3)
        finally:
            if held and not released:
                held[0].__exit__(None, None, None)
            if closer.ident is not None:
                closer.join(6)
            self.registration.thread.join(6)
        self.assertEqual(errors, [])
        self.assertFalse(self.registration.path.exists())
        self.assertFalse(self.registration.thread.is_alive())

    def test_close_timeout_keeps_registration_and_allows_cleanup_after_publication(
        self,
    ):
        initial = runtime.read_json(self.registration.path)
        real_lock = self.registration._publication_lock
        publishing = threading.Event()
        resume = threading.Event()
        closed = threading.Event()
        errors = []
        real_replace = os.replace

        class ShortWaitLock:
            def __enter__(self):
                real_lock.acquire()

            def __exit__(self, *args):
                real_lock.release()

            def acquire(self, *, timeout):
                return real_lock.acquire(timeout=min(timeout, 0.05))

            def release(self):
                real_lock.release()

        self.registration._publication_lock = ShortWaitLock()

        def replace(source, destination):
            if threading.current_thread() is publisher:
                publishing.set()
                if not resume.wait(3):
                    raise TimeoutError("publication was not released")
            real_replace(source, destination)

        def close():
            try:
                self.registration.close()
            except Exception as exc:
                errors.append(exc)
            finally:
                closed.set()

        publisher = threading.Thread(target=self.registration.publish)
        closer = threading.Thread(target=close)
        with patch.object(runtime.os, "replace", side_effect=replace):
            publisher.start()
            try:
                self.assertTrue(publishing.wait(3))
                closer.start()
                self.assertTrue(closed.wait(0.5), "close did not bound its lock wait")
                self.assertEqual(len(errors), 1)
                self.assertIsInstance(errors[0], TimeoutError)
                self.assertTrue(self.registration.closed.is_set())
                self.assertEqual(runtime.read_json(self.registration.path), initial)
            finally:
                resume.set()
                publisher.join(3)
                if closer.ident is not None:
                    closer.join(3)
        self.assertFalse(publisher.is_alive())
        self.assertTrue(self.registration.path.exists())
        self.registration.close()
        self.assertFalse(self.registration.path.exists())
        self.assertFalse(self.registration.thread.is_alive())

    def test_registration_syncs_complete_temporary_json_before_replacement(self):
        events = []
        real_sync = os.fsync
        real_replace = os.replace

        def sync(fd):
            kind = "directory" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file"
            events.append(kind)
            if kind == "file":
                temporary = next(
                    path
                    for path in self.registration.path.parent.iterdir()
                    if path != self.registration.path
                )
                self.assertEqual(
                    runtime.read_json(temporary)["id"], self.registration.id
                )
            real_sync(fd)

        def replace(source, destination):
            events.append("replace")
            real_replace(source, destination)

        with (
            patch.object(runtime.os, "fsync", side_effect=sync),
            patch.object(runtime.os, "replace", side_effect=replace),
        ):
            self.registration.publish()
        expected = ["file", "replace"]
        if os.name != "nt":
            expected.append("directory")
        self.assertEqual(events, expected)

    def test_failed_registration_sync_preserves_old_valid_json(self):
        initial = runtime.read_json(self.registration.path)
        self.registration.record["ready"] = True
        with patch.object(runtime.os, "fsync", side_effect=OSError("sync failed")):
            with self.assertRaisesRegex(OSError, "sync failed"):
                self.registration.publish()
        self.assertEqual(runtime.read_json(self.registration.path), initial)
        self.assertEqual(
            list(self.registration.path.parent.iterdir()), [self.registration.path]
        )

    @unittest.skipUnless(os.name == "posix", "POSIX directory sync")
    def test_directory_sync_failure_leaves_new_valid_registration_published(self):
        real_sync = os.fsync

        def sync(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError("directory sync failed")
            real_sync(fd)

        self.registration.record["ready"] = True
        with patch.object(runtime.os, "fsync", side_effect=sync):
            with self.assertRaisesRegex(OSError, "directory sync failed"):
                self.registration.publish()
        self.assertTrue(runtime.read_json(self.registration.path)["ready"])
        self.assertEqual(
            list(self.registration.path.parent.iterdir()), [self.registration.path]
        )


class HeartbeatStop(threading.Event):
    """在两次心跳之间暂停发布，关闭登记时唤醒线程。"""

    def __init__(self):
        super().__init__()
        self.periods = Queue()
        self.ticks = Queue()

    def wait(self, timeout=None):
        self.periods.put(timeout)
        real_interval = self.ticks.get(timeout=15)
        return super().wait(timeout if real_interval else 0)

    def set(self):
        super().set()
        self.ticks.put(False)


class HeartbeatTests(unittest.TestCase):
    def setUp(self):
        from arknights_mower.utils.log import logger

        self.logger = logger
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.stop = HeartbeatStop()
        # 只替换本次登记的停止事件，保留真实后台线程和发布锁。
        threads = SimpleNamespace(
            Event=lambda: self.stop, Thread=threading.Thread, Lock=threading.Lock
        )
        with patch.object(runtime, "threading", threads):
            self.registration = runtime.RuntimeRegistration(
                "instance", name="test", directory=self.directory, maintenance=False
            )
        self.addCleanup(self.close_registration)
        self.assertEqual(self.stop.periods.get(timeout=10), 1)

    def close_registration(self):
        thread = self.registration.thread
        try:
            # 线程可能提前退出，单查存活状态无法确认关闭流程等待过它。
            with patch.object(thread, "join", wraps=thread.join) as join:
                self.registration.close()
            self.assertTrue(self.stop.is_set())
            join.assert_called()
            self.assertFalse(thread.is_alive())
            self.assertFalse(self.registration.path.exists())
        finally:
            if thread.is_alive():
                self.stop.set()
                thread.join(3)

    def tick(self, *, real_interval=False):
        self.stop.ticks.put(real_interval)
        # 线程再次等待时，上一次发布和异常处理均已结束。
        self.assertEqual(self.stop.periods.get(timeout=10), 1)

    def check_retry(self, *, real_interval=False):
        path = self.registration.path
        initial = runtime.read_json(path)
        with patch.object(runtime, "time", wraps=time) as clock:
            clock.time.return_value = initial["heartbeat"] + 1
            # 恢复时限包含首次发布失败及异常处理，重试周期单独计时。
            recovery_started = time.monotonic()
            self.tick()
            self.assertEqual(runtime.read_json(path), initial)
            self.assertEqual(list(path.parent.iterdir()), [path])

            clock.time.return_value = initial["heartbeat"] + 2
            retry_started = time.monotonic()
            self.tick(real_interval=real_interval)
            if real_interval:
                recovered = time.monotonic()
                self.assertGreaterEqual(recovered - retry_started, 0.95)
                self.assertLessEqual(recovered - recovery_started, 3)
            self.assertEqual(
                runtime.read_json(path),
                {**initial, "heartbeat": initial["heartbeat"] + 2},
            )
        self.assertTrue(self.registration.thread.is_alive())
        self.assertEqual(list(path.parent.iterdir()), [path])

    def check_replace_failure(self, *, real_interval=False):
        real_replace = os.replace
        attempts = 0

        def replace(source, destination):
            nonlocal attempts
            if (
                threading.current_thread() is self.registration.thread
                and Path(destination) == self.registration.path
            ):
                attempts += 1
                if attempts == 1:
                    raise OSError("registration disk temporarily unavailable")
            return real_replace(source, destination)

        with patch.object(runtime.os, "replace", replace):
            self.check_retry(real_interval=real_interval)
        self.assertGreaterEqual(attempts, 2)

    def test_heartbeat_failure_reaches_application_log_without_console(self):
        log_path = self.directory / "runtime.log"
        with (
            closing(logging.FileHandler(log_path, encoding="utf-8")) as handler,
            patch.object(self.logger, "handlers", [handler]),
            patch.object(self.logger, "level", logging.ERROR),
            patch.object(self.logger, "propagate", False),
            patch.object(sys, "stderr", None),
        ):
            self.check_replace_failure(real_interval=True)
        detail = log_path.read_text(encoding="utf-8")
        self.assertIn("实例登记发布失败", detail)
        self.assertIn(str(self.registration.path), detail)
        self.assertIn("registration disk temporarily unavailable", detail)

    def test_heartbeat_recovers_after_failed_replace_and_preserves_old_registration(
        self,
    ):
        with self.assertLogs(self.logger, level="ERROR") as logged:
            self.check_replace_failure()
        self.assertIn(str(self.registration.path), " ".join(logged.output))

    def test_heartbeat_recovers_after_json_encoder_exception(self):
        real_chunks = json.JSONEncoder.iterencode
        failed = False

        def chunks(encoder, value, _one_shot=False):
            nonlocal failed
            if threading.current_thread() is self.registration.thread and not failed:
                failed = True
                yield "{"
                raise RuntimeError("JSON encoder interrupted")
            yield from real_chunks(encoder, value, _one_shot)

        with (
            patch.object(json.JSONEncoder, "iterencode", chunks),
            patch.object(runtime.os, "replace", wraps=os.replace) as replace,
            self.assertLogs(self.logger, level="ERROR") as logged,
        ):
            self.check_retry()
        self.assertEqual(replace.call_args.args[1], self.registration.path)
        self.assertIn("JSON encoder interrupted", " ".join(logged.output))


class Utf8OutputTests(unittest.TestCase):
    def test_existing_gbk_streams_are_reconfigured(self):
        buffers = [io.BytesIO(), io.BytesIO()]
        streams = [io.TextIOWrapper(buffer, encoding="gbk") for buffer in buffers]
        try:
            with (
                patch.object(sys, "stdout", streams[0]),
                patch.object(sys, "stderr", streams[1]),
            ):
                with runtime.utf8_output("unused.log"):
                    print("中文路径 🧪", flush=True)
                    print("更新错误 🧪", file=sys.stderr, flush=True)
            self.assertEqual(
                buffers[0].getvalue().decode("utf-8").strip(), "中文路径 🧪"
            )
            self.assertEqual(
                buffers[1].getvalue().decode("utf-8").strip(), "更新错误 🧪"
            )
        finally:
            for stream in streams:
                stream.close()

    def test_windowed_worker_uses_utf8_file_and_restores_missing_streams(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "更新 日志.log"
            with patch.object(sys, "stdout", None), patch.object(sys, "stderr", None):
                with runtime.utf8_output(path):
                    print("正在更新 🧪")
                    print("错误详情", file=sys.stderr)
                self.assertIsNone(sys.stdout)
                self.assertIsNone(sys.stderr)
            self.assertEqual(
                path.read_text(encoding="utf-8"), "正在更新 🧪\n错误详情\n"
            )

    def test_source_child_overrides_gbk_and_keeps_explicit_gbk_csv(self):
        with tempfile.TemporaryDirectory(prefix="mower 中文 路径 ") as folder:
            csv_path = Path(folder) / "report.csv"
            csv_path.write_text(",作战录像,赤金\n2026-09-05,10,20\n", encoding="gbk")
            code = (
                "import sys\n"
                "from arknights_mower.utils.csv_utils import append_dated_row, read_dicts\n"
                "append_dated_row(sys.argv[1], '2026-09-06', {'作战录像': 30, '赤金': 40}, encoding='gbk')\n"
                "rows = read_dicts(sys.argv[1], encoding='gbk')\n"
                "assert len(rows) == 2 and rows[0]['赤金'] == '20' and rows[1]['赤金'] == '40'\n"
                "print(sys.argv[1] + ' 更新成功 🧪', flush=True)\n"
            )
            with patch.dict(os.environ, PYTHONIOENCODING="gbk", PYTHONUTF8="0"):
                output = subprocess.check_output(
                    [sys.executable, "-c", code, str(csv_path)],
                    env=runtime.launch_environment({}),
                    stderr=subprocess.STDOUT,
                    timeout=30,
                )
            self.assertIn(str(csv_path) + " 更新成功 🧪", output.decode("utf-8"))
            self.assertIn("作战录像", csv_path.read_bytes().decode("gbk"))


class LaunchEnvironmentProxyTests(unittest.TestCase):
    def test_小写优先并清重复大写(self):
        # POSIX 风格环境里大小写并存且值不同，小写应生效，大写副本被清除
        base = {"http_proxy": "http://lower", "HTTP_PROXY": "http://upper", "A": "1"}
        with patch.object(runtime.os, "environ", base):
            env = runtime.launch_environment({})
        self.assertEqual(env["http_proxy"], "http://lower")
        self.assertNotIn("HTTP_PROXY", env)

    def test_windows仅大写时归一到小写(self):
        # Windows 的 os._Environ 会把键名归一成大写，复制后需还原成小写
        base = {"HTTPS_PROXY": "http://p", "A": "1"}
        with patch.object(runtime.os, "environ", base):
            env = runtime.launch_environment({})
        self.assertEqual(env["https_proxy"], "http://p")
        self.assertNotIn("HTTPS_PROXY", env)

    def test_子进程编码固定utf8(self):
        with patch.object(runtime.os, "environ", {}):
            env = runtime.launch_environment({})
        self.assertEqual(env["PYTHONIOENCODING"], "utf-8")


class InstancesTransientReadTests(unittest.TestCase):
    def test_瞬时读取失败不删活跃登记(self):
        with tempfile.TemporaryDirectory() as d:
            state = Path(d)
            (state / "instances").mkdir()
            reg = state / "instances" / "abc.json"
            reg.write_text(json.dumps({"pid": os.getpid(), "kind": "instance"}))
            # 登记文件正被并发写者替换，读取瞬时抛 OSError（共享违规/锁）
            with patch.object(runtime.json, "loads", side_effect=OSError("lock")):
                got = runtime.instances(state, timeout=0, strict=False)
            self.assertEqual(got, [])
            self.assertTrue(reg.exists())  # 不得误删活进程的登记

    def test_死进程登记被清理(self):
        with tempfile.TemporaryDirectory() as d:
            state = Path(d)
            (state / "instances").mkdir()
            reg = state / "instances" / "dead.json"
            reg.write_text(json.dumps({"pid": 2**31 - 1, "kind": "instance"}))
            got = runtime.instances(state)
            self.assertEqual(got, [])
            self.assertFalse(reg.exists())


class ReplaceWithRetryTests(unittest.TestCase):
    def test_win32共享违规重试后成功(self):
        # replace_with_retry 的重试分支只在 win32 触发；把 platform 固定到 win32，
        # 让该测试在 Windows 与 Linux/CI 上都走同一条重试路径。
        with patch.object(runtime.sys, "platform", "win32"):
            with tempfile.TemporaryDirectory() as d:
                src, dst = Path(d) / "src", Path(d) / "dst"
                src.write_text("x")
                real_replace = os.replace
                calls = {"n": 0}

                def flaky(source, destination):
                    calls["n"] += 1
                    if calls["n"] == 1:
                        err = OSError("sharing violation")
                        err.winerror = 32
                        raise err
                    real_replace(source, destination)

                with patch.object(runtime.os, "replace", flaky):
                    runtime.replace_with_retry(src, dst)
                self.assertEqual(calls["n"], 2)
                self.assertTrue(dst.exists())
                self.assertEqual(dst.read_text(), "x")


if __name__ == "__main__":
    unittest.main()
