from threading import Event
from unittest.mock import Mock, patch

from arknights_mower.tests.resource_pkg_tests import ResourcePkgTestBase, resource_zip
from arknights_mower.utils import resource_pkg, resource_version
from arknights_mower.utils import update_runtime as runtime
from manager import Api


class TestManagerResourceUpdate(ResourcePkgTestBase):
    def setUp(self):
        super().setUp()
        self.window = Mock()
        self.api = Api(self.base / "instances.json", window=self.window)
        for module, key, value in (
            (runtime, "state_dir", lambda: self.base / "runtime"),
            (runtime, "active_job", lambda: False),
            (resource_version, "TMP_VERSION_PATH", self.base / "remote.json"),
        ):
            self.enterContext(patch.object(module, key, value))

    def test_check_and_install_shared_resources_without_running_instances(self):
        latest = "v2026.08.23-aaaaaaa"
        fetch = self.enterContext(
            patch.object(
                resource_version,
                "_fetch_remote_version_json",
                return_value={"res_version": latest},
            )
        )
        self.assertEqual(
            self.api.get_resource_version()["current_version"], "v2026.08.22-0000000"
        )
        fetch.assert_not_called()
        self.assertTrue(self.api.get_resource_version(False)["update_available"])

        entered, release = Event(), Event()

        def download(callback):
            callback(progress=35)
            entered.set()
            if not release.wait(5):
                raise TimeoutError
            return resource_zip()

        with patch.object(resource_pkg, "download_resource_pkg", download):
            job = self.api.start_resource_update()
            try:
                self.assertTrue(entered.wait(3))
                snapshot = self.api.get_resource_update_status()
                self.assertEqual(snapshot["id"], job["id"])
                self.assertEqual(snapshot["progress"], 35)
                self.assertFalse(self.api.request_close())
                with self.assertRaises(ValueError):
                    self.api.start_resource_update()
                with self.assertRaises(ValueError):
                    self.api.start_mower_update("checked", False)
                with self.assertRaisesRegex(ValueError, "维护操作"):
                    self.api.start_maa_maintenance("target", "stable", "core", "check")
                with self.assertRaises(runtime.LockBusyError):
                    with runtime.manager_maintenance_lock():
                        self.fail("Installation lease was released during download")
            finally:
                release.set()
                self.api._resource_update.thread.join(5)
        self.assertEqual(self.api.get_resource_update_status()["status"], "success")
        self.assertEqual(self.api.get_resource_version()["current_version"], latest)
        self.assertTrue(self.api.request_close())

    def test_native_selection_cancel_invalid_and_valid_packages_stay_offline(self):
        package = self.base / "resource.zip"
        self.window.create_file_dialog.side_effect = [
            None,
            (str(package),),
            str(package),
        ]
        download = self.enterContext(
            patch.object(resource_pkg, "download_resource_pkg")
        )
        self.assertIsNone(self.api.install_local_resource())
        self.assertEqual(self.api.get_resource_update_status()["status"], "idle")
        for data, status, version in (
            (b"broken", "error", "v2026.08.22-0000000"),
            (resource_zip(), "success", "v2026.08.23-aaaaaaa"),
        ):
            package.write_bytes(data)
            self.api.install_local_resource()
            self.api._resource_update.thread.join(5)
            self.assertEqual(self.api.get_resource_update_status()["status"], status)
            self.assertEqual(self.installed_version(), version)
            self.assertTrue(self.api.request_close())
        download.assert_not_called()

    def test_rejects_other_maintenance_before_downloading(self):
        with patch.object(runtime, "active_job", return_value=True):
            with self.assertRaises(ValueError):
                self.api.start_resource_update()
        self.api._maintenance_job = {"status": "running"}
        with self.assertRaises(ValueError):
            self.api.start_resource_update()
        self.assertEqual(self.api.get_resource_update_status()["status"], "idle")
