"""Software updates are exercised only in temporary installations."""

import hashlib
import io
import os
import plistlib
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import zipfile
from contextlib import ExitStack
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from flask import Flask
from werkzeug.datastructures import FileStorage

from arknights_mower.tests.software_package_tests import make_release_package
from arknights_mower.utils import software_update as update
from arknights_mower.utils import software_update_worker as updater
from arknights_mower.utils import update_runtime as runtime
from arknights_mower.utils.software_update_worker import Worker, extract_archive
from arknights_mower.views.software_update import software_update_bp


def release(
    version,
    prerelease=False,
    draft=False,
    system="macos",
    arch="arm64",
    published_at="2026-09-01T00:00:00Z",
):
    extension = {"windows": "zip", "linux": "tar.gz", "macos": "dmg"}[system]
    name = f"arknights-mower_{version.lstrip('v')}_{system}_{arch}.{extension}"
    return {
        "tag_name": version,
        "prerelease": prerelease,
        "draft": draft,
        "published_at": published_at,
        "html_url": update.RELEASES_URL,
        "body": "Release notes",
        "assets": [
            {
                "name": name,
                "size": 12,
                "digest": "sha256:" + "a" * 64,
                "browser_download_url": f"https://github.com/{update.REPO}/releases/download/{version}/{name}",
            }
        ],
    }


def release_index(item, history=()):
    def record(value):
        return {
            "schema": 1,
            "version": value["tag_name"],
            "published_at": value["published_at"],
            "source_release": value["html_url"],
            "notes": value["body"],
            "full_assets": [
                {
                    **asset,
                    "url": asset["browser_download_url"].replace(
                        update.REPO, update.OTA_REPO
                    ),
                }
                for asset in value["assets"]
            ],
        }

    return {**record(item), "ota_assets": [], "history": [record(r) for r in history]}


class ReleaseDiscoveryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        state = patch.object(runtime, "state_dir", return_value=Path(temporary.name))
        state.start()
        self.addCleanup(state.stop)

    def test_release_rollback_is_limited_to_three_previous_channel_versions(self):
        versions = [
            release(
                f"v4.1.6-alpha.{number}",
                prerelease=True,
                system="windows",
                arch="x64",
                published_at=f"2026-09-{number:02d}T00:00:00Z",
            )
            for number in range(4, 9)
        ]
        versions.append(
            release(
                "v4.1.5",
                system="windows",
                arch="x64",
                published_at="2026-09-07T12:00:00Z",
            )
        )
        with (
            patch.object(update, "__version__", "4.1.6-alpha.8"),
            patch.object(runtime, "frozen", return_value=True),
            patch.object(update, "platform_asset", return_value=("windows", "x64")),
            patch.object(
                update,
                "release_index",
                return_value=release_index(versions[4], reversed(versions[:4])),
            ),
            patch.object(update.network_settings, "apply_http_proxy"),
            patch.object(
                update.network_settings,
                "get_effective_settings",
                return_value={"http_proxy": ""},
            ),
        ):
            options = update.release_rollback_options("beta")["options"]
            self.assertEqual(
                [item["version"] for item in options],
                ["v4.1.6-alpha.7", "v4.1.6-alpha.6", "v4.1.6-alpha.5"],
            )
            checked = update.check_release_rollback("beta", "v4.1.6-alpha.6")
            self.assertTrue(checked["downgrade"])
            self.assertEqual(update._checks[checked["check_id"]]["asset"]["size"], 12)
            with self.assertRaisesRegex(ValueError, "最近三个"):
                update.check_release_rollback("beta", "v4.1.6-alpha.4")
            with self.assertRaisesRegex(ValueError, "最近三个"):
                update.check_release_rollback("beta", "v4.1.5")
            with patch.object(runtime, "frozen", return_value=False):
                with self.assertRaisesRegex(ValueError, "源码版本管理"):
                    update.release_rollback_options("beta")

    def test_channels_are_separate_and_drafts_are_excluded(self):
        data = [
            release("v4.1.6-alpha.3", True),
            release("v4.1.6-alpha.9.g12345678", True),
            release("v4.1.5"),
            release("v4.1.7", draft=True),
            release("v4.1.6-alpha.12", True),
        ]
        self.assertEqual(update.choose_release(data, "stable")["tag_name"], "v4.1.5")
        self.assertEqual(
            update.choose_release(data, "beta")["tag_name"], "v4.1.6-alpha.12"
        )

    def test_prerelease_order_and_local_commit_suffix(self):
        versions = [
            "4.1.6-alpha.3+abc",
            "v4.1.6-alpha.12",
            "v4.1.6-alpha.12.g12345678",
            "4.1.6-beta.1",
            "4.1.6-rc.1",
            "4.1.6",
            "4.2.0-alpha.1",
        ]
        self.assertEqual(sorted(versions, key=update.version_key), versions)

    def test_published_time_beats_legacy_version_numbers_and_creation_time(self):
        legacy = release("2025.2.1", published_at="2025-02-13T08:03:09Z")
        stable = release("v4.1.5", published_at="2026-04-08T15:38:59Z")
        legacy["created_at"] = "2027-01-01T00:00:00Z"
        stable["created_at"] = "2024-01-01T00:00:00Z"
        for data in ([legacy, stable], [stable, legacy]):
            with self.subTest(first=data[0]["tag_name"]):
                self.assertIs(update.choose_release(data, "stable"), stable)

    def test_release_channel_reads_one_index_without_scanning_old_releases(self):
        latest = release("v4.1.5")
        latest["assets"] = []
        with (
            patch.object(update, "__version__", "4.1.5"),
            patch.object(runtime, "frozen", return_value=True),
            patch.object(
                update, "release_index", return_value=release_index(latest)
            ) as api,
            patch.object(update, "github") as github,
        ):
            result = update.check("stable")
        self.assertEqual(result["version"], "v4.1.5")
        self.assertFalse(result["available"])
        api.assert_called_once_with("stable")
        github.assert_not_called()

    def test_stable_without_mirror_uses_existing_latest_release(self):
        latest = release("v4.1.5")
        with (
            patch.object(update, "__version__", "4.1.5"),
            patch.object(runtime, "frozen", return_value=True),
            patch.object(
                update,
                "release_index",
                side_effect=ValueError("MowerRelease 版本索引暂时不可用"),
            ) as api,
            patch.object(update, "github", return_value=latest) as github,
        ):
            result = update.check("stable")
        self.assertEqual(result["version"], "v4.1.5")
        api.assert_called_once_with("stable")
        github.assert_called_once_with("/releases/latest", "")

    def test_publication_timestamps_use_timezone_and_ignore_invalid_dates(self):
        older = release("v4.2.0", published_at="2026-09-09T08:00:00+08:00")
        latest = release("v4.1.6", published_at="2026-09-09T01:00:00Z")
        invalid = [
            release("v5.0.0", published_at=value)
            for value in (None, "", "invalid", "2026-09-10T00:00:00", 123)
        ]
        for item in invalid:
            item["created_at"] = "2027-01-01T00:00:00Z"
        self.assertIs(
            update.choose_release([older, latest, *invalid], "stable"), latest
        )
        with self.assertRaisesRegex(ValueError, "有效发布时间"):
            update.choose_release(invalid, "stable")

    def test_checks_do_not_reinstall_the_same_version_or_require_its_assets(self):
        for (system, arch), (channel, version) in product(
            [("windows", "x64"), ("macos", "arm64"), ("linux", "x64")],
            [("stable", "v4.1.5"), ("beta", "v4.1.6-alpha.4")],
        ):
            data = release(version, prerelease=channel == "beta")
            data["assets"] = []
            with (
                self.subTest(system=system, channel=channel),
                patch.object(update, "__version__", version.lstrip("v") + "+abcdef"),
                patch.object(runtime, "frozen", return_value=True),
                patch.object(update, "platform_asset", return_value=(system, arch)),
                patch.object(update, "release_index", return_value=release_index(data)),
                patch.object(update, "choose_asset") as asset,
            ):
                result = update.check(channel)
                self.assertTrue(result["ok"])
                self.assertFalse(result["available"])
                self.assertEqual(result["version"], version)
                self.assertEqual(result["check_id"], "")
                self.assertEqual(
                    runtime.read_json(runtime.state_dir() / "last-check.json")[
                        "version"
                    ],
                    version,
                )
                asset.assert_not_called()

    def test_channel_targets_can_upgrade_or_downgrade_on_each_platform(self):
        for (system, arch), (channel, current, version) in product(
            [("windows", "x64"), ("macos", "arm64"), ("linux", "x64")],
            [
                ("beta", "4.1.6-alpha.4", "v4.1.6-alpha.5"),
                ("stable", "4.1.6-alpha.4", "v4.1.6"),
                ("stable", "4.1.6-alpha.4", "v4.1.5"),
                ("stable", "4.1.6", "v4.1.5"),
                ("beta", "4.1.6-alpha.5", "v4.1.6-alpha.4"),
            ],
        ):
            target = release(
                version,
                prerelease=channel == "beta",
                system=system,
                arch=arch,
                published_at="2026-09-10T00:00:00Z",
            )
            legacy = release("2025.2.1", published_at="2025-02-13T08:03:09Z")
            with (
                self.subTest(system=system, channel=channel, target=version),
                patch.object(update, "__version__", current),
                patch.object(runtime, "frozen", return_value=True),
                patch.object(update, "platform_asset", return_value=(system, arch)),
                patch.object(
                    update,
                    "release_index",
                    return_value=release_index(target, [legacy]),
                ),
            ):
                result = update.check(channel)
                self.assertTrue(result["available"])
                self.assertEqual(result["version"], version)
                self.assertIs(result["downgrade"], False)
                self.assertEqual(result["message"], "发现可用更新")
                self.assertEqual(
                    update._checks[result["check_id"]]["asset"]["name"],
                    target["assets"][0]["name"],
                )

    def test_source_release_can_follow_an_older_latest_commit(self):
        target = release("v4.1.5")
        with (
            patch.object(update, "__version__", "4.1.6-alpha.4"),
            patch.object(runtime, "frozen", return_value=False),
            patch.object(update, "github", side_effect=[target, {"sha": "a" * 40}]),
            patch.object(subprocess, "check_output", return_value="b" * 40),
        ):
            result = update.check("stable")
        self.assertTrue(result["available"])
        self.assertEqual(update._checks[result["check_id"]]["commit"], "a" * 40)

    def test_auto_update_follows_channel_target_without_reinstall_loop(self):
        for channel, current, version, system, arch in [
            ("stable", "4.1.6-alpha.4", "v4.1.5", "macos", "arm64"),
            ("beta", "4.1.6-alpha.5", "v4.1.6-alpha.4", "macos", "arm64"),
            (
                "dev",
                "4.1.6-alpha.12.g6eb2d2f6",
                "v4.1.6-alpha.12.gfdc9e8b4",
                "windows",
                "x64",
            ),
        ]:
            target = release(
                version, prerelease=channel != "stable", system=system, arch=arch
            )
            update.save_settings(
                {"channel": channel, "auto_update": True, "background": True}
            )
            marker = runtime.state_dir() / "auto-check.json"
            marker.unlink(missing_ok=True)
            with (
                self.subTest(channel=channel),
                patch.dict(os.environ, {"MOWER_RESTART_JOB": ""}),
                patch.object(
                    runtime,
                    "instances",
                    return_value=[
                        {
                            "kind": "instance",
                            "ready": True,
                            "idle": True,
                            "heartbeat": time.time(),
                        }
                    ],
                ),
                patch.object(runtime, "frozen", return_value=True),
                patch.object(update, "platform_asset", return_value=(system, arch)),
                patch.object(
                    update, "release_index", return_value=release_index(target)
                ),
                patch.object(
                    update, "github", side_effect=AssertionError("no commit lookup")
                ) as github,
                patch.object(update, "start_job", return_value={"ok": True}) as start,
            ):
                with patch.object(update, "__version__", current):
                    self.assertTrue(update.check_on_launch())
                    cached = runtime.read_json(runtime.state_dir() / "last-check.json")
                    self.assertTrue(cached["available"])
                    self.assertIs(cached["downgrade"], False)
                    self.assertEqual(cached["message"], "发现可用更新")
                    start.assert_called_once()
                    self.assertEqual(start.call_args.args[0]["version"], version)
                    self.assertFalse(start.call_args.kwargs["confirm_downgrade"])

                # A completed installation must not submit the same target again.
                marker.unlink()
                with patch.object(update, "__version__", version.lstrip("v")):
                    self.assertTrue(update.check_on_launch())
                github.assert_not_called()
                start.assert_called_once()
                self.assertFalse(
                    runtime.read_json(runtime.state_dir() / "last-check.json")[
                        "available"
                    ]
                )

    def test_auto_check_worker_logs_unreadable_preferences_and_releases_its_slot(self):
        from arknights_mower.utils import config
        from arknights_mower.utils.log import logger

        settings = dict(
            channel="beta",
            source_branch="alpha",
            source_remote="origin",
            auto_check=True,
            auto_update=False,
        )
        for reads in ((settings,), (settings, settings)):
            error = PermissionError("preferences.json")
            with (
                self.subTest(reads=len(reads)),
                patch.object(config, "updates_enabled", True),
                patch.object(update, "get_settings", side_effect=(*reads, error)),
                patch.object(update, "check_on_launch", return_value=True) as check,
                patch.object(update, "_auto_check_revision", 0),
                patch.object(update, "_auto_check_thread", None),
                patch.object(logger, "warning") as warning,
            ):
                self.assertTrue(update.request_auto_check()["scheduled"])
                with update._auto_check_lock:
                    thread = update._auto_check_thread
                if thread is not None:
                    thread.join(5)
                self.assertIsNone(update._auto_check_thread)
                warning.assert_called_once_with("自动检查软件更新失败：%s", error)
                self.assertEqual(check.call_count, len(reads) - 1)

    def test_source_release_listing_reads_later_pages(self):
        first_page = [release("v4.1.6-alpha.4", prerelease=True)] * 100
        target = release(
            "v4.1.6-alpha.5", prerelease=True, published_at="2026-09-10T00:00:00Z"
        )
        with (
            patch.object(update, "github", side_effect=[first_page, [target]]) as api,
        ):
            result = update.list_releases("")
        self.assertEqual(len(result), 101)
        self.assertEqual(
            [call.args[0] for call in api.call_args_list],
            ["/releases?per_page=100&page=1", "/releases?per_page=100&page=2"],
        )

    def test_each_platform_selects_its_exact_asset(self):
        for system, arch in [
            ("macos", "arm64"),
            ("macos", "x64"),
            ("linux", "arm64"),
            ("linux", "x64"),
            ("windows", "x64"),
        ]:
            with (
                self.subTest(system=system, arch=arch),
                patch.object(update, "platform_asset", return_value=(system, arch)),
            ):
                data = release("v4.2.0", system=system, arch=arch)
                self.assertEqual(
                    update.choose_asset(data)["name"], data["assets"][0]["name"]
                )

    def test_missing_platform_or_hash_is_not_installable(self):
        with patch.object(update, "platform_asset", return_value=("windows", "x64")):
            with self.assertRaises(ValueError) as missing:
                update.choose_asset(release("v4.2.0"))
            self.assertNotIn("macOS", str(missing.exception))
            data = release("v4.2.0", system="windows", arch="x64")
            data["assets"][0]["digest"] = None
            with self.assertRaises(ValueError):
                update.choose_asset(data)

    def test_frozen_dev_reads_nightly_index_and_keeps_source_update_separate(self):
        nightly = release(
            "v4.1.6-alpha.9.g12345678", True, system="windows", arch="x64"
        )
        index = release_index(nightly)
        index["full_assets"][0]["size"] = 100
        ota_name = (
            "arknights-mower-ota_4.1.6-alpha.9_to_"
            "4.1.6-alpha.9.g12345678_windows_x64_v2.zip"
        )
        index["ota_assets"] = [
            {
                "name": ota_name,
                "size": 9,
                "digest": "sha256:" + "b" * 64,
                "url": f"https://github.com/{update.OTA_REPO}/releases/download/{nightly['tag_name']}/{ota_name}",
            }
        ]
        with (
            patch.object(update, "__version__", "4.1.6-alpha.9"),
            patch.object(runtime, "frozen", return_value=True),
            patch.object(update, "platform_asset", return_value=("windows", "x64")),
            patch.object(update, "release_index", return_value=index) as index,
            patch.object(update, "github") as source_api,
        ):
            result = update.check("dev")
            self.assertTrue(result["available"])
            self.assertFalse(result["downgrade"])
            self.assertEqual(result["version"], nightly["tag_name"])
            self.assertEqual(
                update._checks[result["check_id"]]["ota_asset"]["name"], ota_name
            )
            self.assertEqual(
                [call.args[0] for call in index.call_args_list],
                ["dev", "beta", "stable"],
            )
            source_api.assert_not_called()

        with (
            patch.object(runtime, "frozen", return_value=True),
            patch.object(update, "platform_asset", return_value=("linux", "x64")),
        ):
            with self.assertRaisesRegex(ValueError, "Windows x64"):
                update.check("dev")

        with (
            patch.object(update, "__version__", "4.1.6-alpha.9.g87654321"),
            patch.object(runtime, "frozen", return_value=True),
            patch.object(update, "platform_asset", return_value=("windows", "x64")),
            patch.object(
                update,
                "release_index",
                return_value=release_index(
                    nightly,
                    [
                        release(
                            "v4.1.6-alpha.9.g87654321",
                            True,
                            system="windows",
                            arch="x64",
                            published_at="2026-08-31T00:00:00Z",
                        )
                    ],
                ),
            ),
        ):
            result = update.check("dev")
            self.assertTrue(result["available"])
            self.assertFalse(result["downgrade"])

    def test_same_alpha_nightly_uses_exact_direct_ota(self):
        old = release(
            "v4.1.6-alpha.10.gacfa1727",
            True,
            system="windows",
            arch="x64",
            published_at="2026-09-27T14:50:18Z",
        )
        target = release(
            "v4.1.6-alpha.10.g75339a4b",
            True,
            system="windows",
            arch="x64",
            published_at="2026-09-28T00:32:24Z",
        )
        index = release_index(target, [old])
        index["full_assets"][0]["size"] = 100
        ota_name = (
            "arknights-mower-ota_4.1.6-alpha.10.gacfa1727_to_"
            "4.1.6-alpha.10.g75339a4b_windows_x64_v2.zip"
        )
        index["ota_assets"] = [
            {
                "name": ota_name,
                "size": 9,
                "digest": "sha256:" + "b" * 64,
                "url": f"https://github.com/{update.OTA_REPO}/releases/download/{target['tag_name']}/{ota_name}",
            }
        ]
        with (
            patch.object(update, "__version__", old["tag_name"].removeprefix("v")),
            patch.object(runtime, "frozen", return_value=True),
            patch.object(update, "platform_asset", return_value=("windows", "x64")),
            patch.object(update, "release_index", return_value=index),
        ):
            checked = update.check("dev")
        self.assertTrue(checked["available"])
        self.assertFalse(checked["downgrade"])
        self.assertEqual(
            update._checks[checked["check_id"]]["ota_asset"]["name"], ota_name
        )

    def test_nightly_channel_targets_need_no_direction_evidence(self):
        for current, version, history_date in [
            ("4.1.6-alpha.12.g6eb2d2f6", "v4.1.6-alpha.12.gfdc9e8b4", None),
            ("4.1.6-alpha.12.gfdc9e8b4", "v4.1.6-alpha.12.g6eb2d2f6", None),
            ("4.1.6-alpha.12.g6eb2d2f6", "v4.1.6-alpha.12.gfdc9e8b4", "invalid"),
            (
                "4.1.6-alpha.12.g6eb2d2f6",
                "v4.1.6-alpha.12.gfdc9e8b4",
                "2099-01-01T00:00:00Z",
            ),
        ]:
            target = release(version, True, system="windows", arch="x64")
            history = (
                []
                if history_date is None
                else [release("v" + current, True, published_at=history_date)]
            )
            with (
                self.subTest(
                    current=current, target=version, history_date=history_date
                ),
                patch.object(update, "__version__", current),
                patch.object(runtime, "frozen", return_value=True),
                patch.object(update, "platform_asset", return_value=("windows", "x64")),
                patch.object(
                    update, "release_index", return_value=release_index(target, history)
                ),
                patch.object(
                    update, "github", side_effect=AssertionError("no commit lookup")
                ) as github,
                patch.object(update, "start_job", return_value={"ok": True}) as start,
            ):
                checked = update.check("dev")
                self.assertTrue(checked["available"])
                self.assertIs(checked["downgrade"], False)
                self.assertEqual(checked["version"], version)
                self.assertEqual(checked["message"], "发现可用更新")
                update.submit(checked["check_id"])
                start.assert_called_once()
                self.assertFalse(start.call_args.kwargs["confirm_downgrade"])
                github.assert_not_called()

    def test_offline_nightly_requires_confirmation_when_sha_order_is_unknown(self):
        package = runtime.state_dir() / "nightly.zip"
        package.write_bytes(make_release_package("4.1.6-alpha.10.gacfa1727"))
        with (
            patch.object(update, "__version__", "4.1.6-alpha.10.g75339a4b"),
            patch.object(runtime, "frozen", return_value=True),
            patch.object(update, "platform_asset", return_value=("windows", "x64")),
        ):
            plan = update.manual_plan(package)
        self.assertEqual(plan["channel"], "dev")
        self.assertTrue(plan["downgrade"])

    def test_prerelease_check_uses_channel_index(self):
        with (
            patch.object(runtime, "frozen", return_value=True),
            patch.object(update, "platform_asset", return_value=("macos", "arm64")),
            patch.object(
                update,
                "release_index",
                return_value=release_index(release("v4.2.0-alpha.1", True)),
            ) as network,
            patch.object(update, "github") as github,
        ):
            result = update.check("beta")
            self.assertTrue(result["available"])
            self.assertTrue(result["check_id"])
            self.assertEqual(
                [call.args[0] for call in network.call_args_list], ["beta", "stable"]
            )
            github.assert_not_called()

    def test_release_index_prefers_optimized_ota_and_uses_mirrored_full_package(self):
        target = release("v4.1.6-alpha.8", True, system="windows", arch="x64")
        index = release_index(target)
        base = "arknights-mower-ota_4.1.6-alpha.7_to_4.1.6-alpha.8_windows_x64"
        index["full_assets"][0]["size"] = 100
        index["ota_assets"] = [
            {
                "name": base + suffix,
                "size": size,
                "digest": "sha256:" + "b" * 64,
                "url": f"https://github.com/{update.OTA_REPO}/releases/download/v4.1.6-alpha.8/{base}{suffix}",
            }
            for suffix, size in ((".zip", 40), ("_v2.zip", 9))
        ]
        with (
            patch.object(update, "__version__", "4.1.6-alpha.7"),
            patch.object(runtime, "frozen", return_value=True),
            patch.object(update, "platform_asset", return_value=("windows", "x64")),
            patch.object(update, "release_index", return_value=index) as network,
            patch.object(update, "github") as github,
        ):
            result = update.check("beta")
        plan = update._checks[result["check_id"]]
        self.assertEqual(plan["asset"]["size"], 100)
        self.assertIn(update.OTA_REPO, plan["asset"]["url"])
        self.assertEqual(plan["ota_asset"]["name"], base + "_v2.zip")
        self.assertEqual(
            [call.args[0] for call in network.call_args_list], ["beta", "stable"]
        )
        github.assert_not_called()

    def test_stable_install_can_use_ota_to_beta_or_development(self):
        for channel, version in (
            ("beta", "v4.1.6-alpha.9"),
            ("dev", "v4.1.6-alpha.9.g12345678"),
        ):
            target = release(version, True, system="windows", arch="x64")
            index = release_index(target)
            index["full_assets"][0]["size"] = 100
            name = f"arknights-mower-ota_4.1.5_to_{version[1:]}_windows_x64_v2.zip"
            index["ota_assets"] = [
                {
                    "name": name,
                    "size": 9,
                    "digest": "sha256:" + "b" * 64,
                    "url": f"https://github.com/{update.OTA_REPO}/releases/download/{version}/{name}",
                }
            ]
            with (
                self.subTest(channel=channel),
                patch.object(update, "__version__", "4.1.5"),
                patch.object(runtime, "frozen", return_value=True),
                patch.object(update, "platform_asset", return_value=("windows", "x64")),
                patch.object(update, "release_index", return_value=index),
            ):
                result = update.check(channel)
                self.assertTrue(result["available"])
                self.assertEqual(
                    update._checks[result["check_id"]]["ota_asset"]["name"], name
                )

    def test_source_release_resolves_tag_not_default_branch(self):
        with (
            patch.object(runtime, "frozen", return_value=False),
            patch.object(
                update,
                "github",
                side_effect=[[release("v4.2.0-alpha.1", True)], {"sha": "a" * 40}],
            ) as network,
            patch.object(subprocess, "check_output", return_value="b" * 40),
        ):
            result = update.check("beta")
            plan = update._checks[result["check_id"]]
            self.assertEqual(plan["ref"], "refs/tags/v4.2.0-alpha.1")
            self.assertEqual(plan["commit"], "a" * 40)
            self.assertEqual(network.call_args.args[0], "/commits/v4.2.0-alpha.1")

    def test_proxy_is_optional_and_cannot_contain_credentials_or_commands(self):
        self.assertEqual(
            update.validate_proxy("http://127.0.0.1:7897"), "http://127.0.0.1:7897"
        )
        self.assertEqual(update.validate_proxy(""), "")
        for proxy in [
            "file:///tmp/a",
            "http://name:secret@proxy:80",
            "http://proxy:bad",
            "http://proxy/a",
        ]:
            with self.subTest(proxy=proxy), self.assertRaises(ValueError):
                update.validate_proxy(proxy)


class ManualPackageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.state = Path(temporary.name).resolve()
        for target, name, value in (
            (runtime, "frozen", True),
            (runtime, "state_dir", self.state),
            (update, "platform_asset", ("windows", "x64")),
        ):
            mocked = patch.object(target, name, return_value=value)
            mocked.start()
            self.addCleanup(mocked.stop)
        version = patch.object(update, "__version__", "4.1.6-alpha.4")
        version.start()
        self.addCleanup(version.stop)
        checks = patch.dict(update._checks, {}, clear=True)
        checks.start()
        self.addCleanup(checks.stop)
        for target in (
            "requests.sessions.Session.request",
            "arknights_mower.utils.software_update.github",
        ):
            network = patch(
                target, side_effect=AssertionError("manual install must stay offline")
            )
            network.start()
            self.addCleanup(network.stop)

    def upload(self, version="4.2.0", name=None):
        return FileStorage(
            stream=io.BytesIO(make_release_package(version)),
            filename=name or "任意改名 (1).bin",
        )

    def test_preview_uses_package_version_file_and_does_not_start_worker(self):
        with patch.object(subprocess, "Popen") as process:
            result = update.inspect_upload(self.upload("4.1.5"))
        self.assertEqual(result["version"], "v4.1.5")
        self.assertTrue(result["downgrade"])
        plan = update._checks[result["check_id"]]
        self.assertEqual(plan["asset"]["name"], "package.zip")
        staged = Path(plan["_upload"])
        self.assertTrue(staged.is_file())
        self.assertEqual(
            hashlib.sha256(staged.read_bytes()).hexdigest(), plan["asset"]["sha256"]
        )
        process.assert_not_called()

    def test_confirmation_and_discard_are_bound_to_the_preview(self):
        result = update.inspect_upload(self.upload("4.1.5"))
        plan = update._checks[result["check_id"]]
        staged = Path(plan["_upload"])
        with patch.object(update, "start_job", return_value={"ok": True}) as start:
            with self.assertRaisesRegex(ValueError, "二次确认"):
                update.submit(result["check_id"])
            start.assert_not_called()
            update.submit(result["check_id"], True, confirm_downgrade=True)
            start.assert_called_once_with(
                plan,
                True,
                uploaded=staged,
                force=False,
                confirm_downgrade=True,
                automatic=False,
            )
        update.discard_upload(result["check_id"])
        self.assertFalse(staged.exists())
        with self.assertRaisesRegex(ValueError, "过期"):
            update.submit(result["check_id"], confirm_downgrade=True)

    def test_same_version_and_confirmed_older_uploads_work_offline(self):
        for version in ("4.1.5", "4.1.6-alpha.4"):
            with patch.object(update, "start_job", return_value={"ok": True}) as start:
                result = update.upload_package(
                    self.upload(version), confirm_downgrade=version == "4.1.5"
                )
                self.assertTrue(result["ok"])
                self.assertEqual(start.call_args.args[0]["version"], "v" + version)
        self.assertEqual(list((self.state / "uploads").iterdir()), [])

    def test_invalid_or_oversized_uploads_leave_no_preview_or_worker(self):
        with patch.object(update, "start_job") as start:
            with self.assertRaisesRegex(ValueError, "无法识别安装包内容"):
                update.inspect_upload(
                    FileStorage(stream=io.BytesIO(b"broken"), filename="mower.zip")
                )
            with self.assertRaisesRegex(ValueError, "系统或架构"):
                update.inspect_upload(
                    FileStorage(
                        stream=io.BytesIO(
                            make_release_package(system="windows", arch="arm64")
                        ),
                        filename="arknights-mower_4.2.0_linux_x64.tar.gz",
                    )
                )
            with (
                patch.object(update, "MAX_PACKAGE_BYTES", 8),
                self.assertRaisesRegex(ValueError, "2 GiB"),
            ):
                update.inspect_upload(self.upload())
            self.assertEqual(list((self.state / "uploads").iterdir()), [])
            start.assert_not_called()

    def test_source_cannot_apply_binary_over_git_checkout(self):
        with (
            patch.object(runtime, "frozen", return_value=False),
            self.assertRaisesRegex(ValueError, "源码部署"),
        ):
            update.inspect_upload(self.upload())

    def test_offline_upload_stages_integrity_hash_and_restart_option(self):
        root = self.state / "install"
        (root / "_internal").mkdir(parents=True)
        (root / "mower").write_text("fixture executable")
        with (
            patch.object(runtime, "installation_root", return_value=root),
            patch.object(sys, "executable", str(root / "mower")),
            patch.object(update, "info", return_value={"blockers": []}),
            patch.object(subprocess, "Popen", return_value=Mock(pid=12345)) as process,
        ):
            result = update.upload_package(self.upload(), background=True)
        self.assertTrue(result["ok"])
        job_path = Path(process.call_args.args[0][-1])
        job = runtime.read_json(job_path)
        self.assertTrue(job["background"])
        self.assertTrue(job["manual"])
        self.assertNotIn("_upload", job)
        staged = job_path.parent / job["asset"]["name"]
        self.assertEqual(
            hashlib.sha256(staged.read_bytes()).hexdigest(), job["asset"]["sha256"]
        )
        self.assertTrue(runtime.read_json(update.settings_path())["background"])
        self.assertEqual(list((self.state / "uploads").iterdir()), [])


class AdmissionAndRoutesTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.register_blueprint(software_update_bp)
        self.client = self.app.test_client()

    def test_manual_preview_route_reads_version_file_before_confirmation(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(runtime, "frozen", return_value=True),
            patch.object(runtime, "state_dir", return_value=Path(temporary)),
            patch.object(update, "platform_asset", return_value=("windows", "x64")),
            patch.object(update, "__version__", "4.1.6-alpha.4"),
            patch(
                "requests.sessions.Session.request",
                side_effect=AssertionError("offline"),
            ),
            patch.object(update, "start_job", return_value={"ok": True}) as start,
        ):
            headers = {"X-Mower-Update": "1"}
            result = self.client.post(
                "/software-update/manual/inspect",
                data={
                    "file": (
                        io.BytesIO(make_release_package("4.1.5")),
                        "renamed.bin",
                    )
                },
                headers=headers,
            )
            self.assertEqual(result.status_code, 200)
            preview = result.get_json()
            self.assertEqual(preview["version"], "v4.1.5")
            start.assert_not_called()
            data = {"check_id": preview["check_id"]}
            self.assertEqual(
                self.client.post(
                    "/software-update/start", json=data, headers=headers
                ).status_code,
                400,
            )
            data["confirm_downgrade"] = True
            self.assertEqual(
                self.client.post(
                    "/software-update/start", json=data, headers=headers
                ).status_code,
                200,
            )
            start.assert_called_once()
            self.client.post(
                "/software-update/manual/discard", json=data, headers=headers
            )
            self.assertEqual(list((Path(temporary) / "uploads").iterdir()), [])

    def test_force_restart_requires_confirmation_and_update_header(self):
        with patch.object(update, "force_restart") as restart:
            for value in (False, None, 1, "true"):
                self.assertEqual(
                    self.client.post(
                        "/software-update/force-restart",
                        json={"id": "manual", "confirm": value},
                        headers={"X-Mower-Update": "1"},
                    ).status_code,
                    400,
                )
            self.assertEqual(
                self.client.post(
                    "/software-update/force-restart",
                    json={"id": "manual", "confirm": True},
                ).status_code,
                403,
            )
            restart.assert_not_called()

    def test_force_route_requires_explicit_boolean_and_forwards_it(self):
        with patch.object(update, "submit", return_value={"ok": True}) as submit:
            for value in ("false", "true", 1, None):
                response = self.client.post(
                    "/software-update/start",
                    json={"check_id": "fixture", "force": value},
                    headers={"X-Mower-Update": "1"},
                )
                self.assertEqual(response.status_code, 400)
            submit.assert_not_called()
            for value in (False, True):
                response = self.client.post(
                    "/software-update/start",
                    json={"check_id": "fixture", "background": True, "force": value},
                    headers={"X-Mower-Update": "1"},
                )
                self.assertEqual(response.status_code, 200)
                submit.assert_called_with(
                    "fixture", True, force=value, confirm_downgrade=False
                )

    def test_online_rollback_confirmation_is_enforced_and_cannot_be_forced(self):
        plan = {
            "created_at": time.time(),
            "downgrade": True,
            "available": True,
            "deployment": "source",
        }
        with (
            patch.dict(update._checks, {"rollback": plan}, clear=True),
            patch.object(update, "start_job", return_value={"ok": True}) as start,
        ):
            for force, value in product((False, True), (False, "true", 1, None)):
                response = self.client.post(
                    "/software-update/start",
                    json={
                        "check_id": "rollback",
                        "force": force,
                        "confirm_downgrade": value,
                    },
                    headers={"X-Mower-Update": "1"},
                )
                self.assertEqual(response.status_code, 400)
            start.assert_not_called()
            response = self.client.post(
                "/software-update/start",
                json={"check_id": "rollback", "confirm_downgrade": True},
                headers={"X-Mower-Update": "1"},
            )
            self.assertEqual(response.status_code, 200)
            start.assert_called_once_with(
                plan, False, force=False, confirm_downgrade=True, automatic=False
            )

    def test_job_admission_requires_boolean_rollback_confirmation(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(runtime, "state_dir", return_value=Path(temporary)),
            patch.object(update, "_start_job", return_value={"ok": True}) as start,
        ):
            plan = {"downgrade": True}
            for force, value in product((False, True), (False, "true", 1, None)):
                with (
                    self.subTest(force=force, value=value),
                    self.assertRaises(ValueError),
                ):
                    update.start_job(plan, force=force, confirm_downgrade=value)
            start.assert_not_called()
            self.assertTrue(update.start_job(plan, confirm_downgrade=True)["ok"])
            start.assert_called_once()

    def test_manual_route_requires_explicit_rollback_confirmation(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(runtime, "frozen", return_value=True),
            patch.object(runtime, "state_dir", return_value=Path(temporary)),
            patch.object(update, "__version__", "4.1.6-alpha.4"),
            patch.object(update, "platform_asset", return_value=("windows", "x64")),
            patch.object(update, "start_job", return_value={"ok": True}) as start,
        ):
            for value in (None, "false", "1", "True", "", "true"):
                data = {
                    "file": (
                        io.BytesIO(make_release_package("4.1.5")),
                        "renamed.bin",
                    )
                }
                if value is not None:
                    data["confirm_downgrade"] = value
                response = self.client.post(
                    "/software-update/manual",
                    data=data,
                    headers={"X-Mower-Update": "1"},
                )
                self.assertEqual(response.status_code, 200 if value == "true" else 400)
                if value != "true":
                    start.assert_not_called()
            start.assert_called_once()
            self.assertTrue(start.call_args.kwargs["confirm_downgrade"])

    def test_force_cannot_bypass_tools_or_apply_to_release(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(runtime, "state_dir", return_value=Path(folder)),
            patch.object(
                update,
                "info",
                return_value={"blockers": ["missing npm"], "force_supported": False},
            ),
            patch.object(subprocess, "Popen") as process,
        ):
            with self.assertRaisesRegex(ValueError, "missing npm"):
                update.start_job({"deployment": "source"}, force=True)
            with self.assertRaisesRegex(ValueError, "仅支持源码"):
                update.start_job({"deployment": "release"}, force=True)
            process.assert_not_called()

    def test_manual_route_accepts_one_package_offline(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(runtime, "frozen", return_value=True),
            patch.object(runtime, "state_dir", return_value=Path(temporary)),
            patch.object(update, "platform_asset", return_value=("windows", "x64")),
            patch.object(update, "github") as network,
            patch.object(update, "start_job", return_value={"ok": True}) as start,
        ):
            response = self.client.post(
                "/software-update/manual",
                data={
                    "file": (
                        io.BytesIO(make_release_package("4.2.0")),
                        "renamed.bin",
                    ),
                },
                headers={"X-Mower-Update": "1"},
            )
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.get_json()["ok"])
            self.assertTrue(start.call_args.args[0]["manual"])
            self.assertFalse(start.call_args.args[1])
            network.assert_not_called()

    def test_token_is_required_for_read_and_write(self):
        self.app.token = "test-token"
        self.assertEqual(self.client.get("/software-update/info").status_code, 403)
        self.assertEqual(
            self.client.post(
                "/software-update/check",
                json={"channel": "beta"},
                headers={"X-Mower-Update": "1"},
            ).status_code,
            403,
        )

    def test_channel_check_and_install_retain_token_boundary(self):
        self.app.token = "test-token"
        for path, function, payload in (
            ("check", "check", {"channel": "dev"}),
            ("start", "submit", {"check_id": "channel-target"}),
            ("force-restart", "force_restart", {"id": "manual", "confirm": True}),
        ):
            with (
                self.subTest(path=path),
                patch.object(
                    update, function, return_value={"ok": True, "downgrade": False}
                ) as operation,
            ):
                for token in (None, "wrong-token"):
                    headers = {"X-Mower-Update": "1"}
                    if token is not None:
                        headers["token"] = token
                    response = self.client.post(
                        f"/software-update/{path}",
                        data="{",
                        content_type="application/json",
                        headers=headers,
                    )
                    self.assertEqual(response.status_code, 403)
                operation.assert_not_called()
                response = self.client.post(
                    f"/software-update/{path}",
                    json=payload,
                    headers={"X-Mower-Update": "1", "token": "test-token"},
                )
                self.assertEqual(response.status_code, 200)
                operation.assert_called_once()

    def test_cross_origin_and_simple_form_posts_are_blocked(self):
        with patch.object(update, "check") as check:
            self.assertEqual(
                self.client.post(
                    "/software-update/check", json={"channel": "beta"}
                ).status_code,
                403,
            )
            self.assertEqual(
                self.client.post(
                    "/software-update/check",
                    json={"channel": "beta"},
                    headers={
                        "X-Mower-Update": "1",
                        "Origin": "https://example.invalid",
                    },
                ).status_code,
                403,
            )
            check.assert_not_called()

    def test_successful_check_and_error_are_json(self):
        headers = {"X-Mower-Update": "1", "Origin": "http://localhost"}
        with patch.object(
            update, "check", return_value={"ok": True, "available": True}
        ):
            self.assertTrue(
                self.client.post(
                    "/software-update/check", json={"channel": "beta"}, headers=headers
                ).get_json()["available"]
            )
        with patch.object(
            update, "check", side_effect=ValueError("network unavailable")
        ):
            result = self.client.post(
                "/software-update/check", json={"channel": "beta"}, headers=headers
            )
            self.assertEqual(result.status_code, 400)
            self.assertFalse(result.get_json()["ok"])

    def test_stale_check_cannot_start_a_job(self):
        with (
            patch.dict(update._checks, {"expired": {"created_at": 0}}, clear=True),
            patch.object(update, "start_job") as start,
        ):
            with self.assertRaises(ValueError):
                update.submit("expired")
            start.assert_not_called()

    def test_submission_lock_is_exclusive_and_released(self):
        with tempfile.TemporaryDirectory() as temporary:
            with runtime.submission_lock(temporary):
                with self.assertRaises(ValueError):
                    with runtime.submission_lock(temporary):
                        pass
            with runtime.submission_lock(temporary):
                pass

    def test_dirty_checkout_prevents_worker_spawn(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(runtime, "state_dir", return_value=Path(temporary)),
            patch.object(update, "info", return_value={"blockers": []}),
            patch.object(update, "source_tools", return_value={"git": "git"}),
            patch.object(subprocess, "check_output", return_value=b" M manager.py"),
            patch.object(subprocess, "Popen") as process,
        ):
            with self.assertRaisesRegex(ValueError, "未提交"):
                update.start_job({"deployment": "source"})
            process.assert_not_called()

    def test_unreadable_preferences_do_not_reserve_an_update_job(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)
            saved = state / "preferences.json"
            contents = b'{"channel":"beta","background":true}'
            saved.write_bytes(contents)
            read_text = Path.read_text

            def denied(path, *args, **kwargs):
                if path == saved:
                    raise PermissionError(13, "denied", path)
                return read_text(path, *args, **kwargs)

            with (
                patch.object(runtime, "state_dir", return_value=state),
                patch.object(update, "info", return_value={"blockers": []}),
                patch.object(update, "settings_path", return_value=saved),
                patch.object(Path, "read_text", denied),
                patch.object(subprocess, "Popen") as process,
                self.assertRaisesRegex(PermissionError, saved.name),
            ):
                update.start_job({"deployment": "release", "version": "v4.2.0"})

            process.assert_not_called()
            self.assertFalse((state / "active").exists())
            self.assertFalse((state / "jobs").exists())
            self.assertEqual(saved.read_bytes(), contents)


class WorkerTests(unittest.TestCase):
    def setUp(self):
        clean_source = patch(
            "arknights_mower.utils.software_update_worker.require_clean_source"
        )
        clean_source.start()
        self.addCleanup(clean_source.stop)
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        base = Path(self.temporary.name)
        self.root = base / "install"
        self.work = base / "jobs/one"
        self.state = base / "state"
        self.root.mkdir()
        self.work.mkdir(parents=True)
        self.job = {
            "id": "test-job",
            "root": str(self.root),
            "state_dir": str(self.state),
            "deployment": "source",
            "version": "v4.2.0",
            "background": True,
            "git": "git",
            "python": sys.executable,
            "base_python": sys.executable,
            "npm": "npm",
            "commit": "new",
            "ref": "refs/heads/alpha",
        }

    def worker(self):
        runtime.write_json(self.work / "job.json", self.job)
        return Worker(self.work / "job.json")

    def test_release_transaction_allows_background_restart(self):
        self.job.update(deployment="release")
        worker = self.worker()
        worker.prepare_package = Mock()
        worker.stop_instances = Mock()
        worker.install_package = Mock()
        worker.restart = Mock()
        worker.execute()
        worker.install_package.assert_called_once()
        worker.restart.assert_called_once_with(worker.original)
        self.assertEqual(
            runtime.read_json(self.state / "status.json")["status"], "succeeded"
        )

    def test_failed_shutdown_restores_only_released_instances(self):
        self._assert_failed_shutdown_restores_released_instances(child_lock=False)

    def test_failed_shutdown_skips_instances_with_a_surviving_child_lock(self):
        self._assert_failed_shutdown_restores_released_instances(child_lock=True)

    def _assert_failed_shutdown_restores_released_instances(self, *, child_lock):
        self.job.update(deployment="release")
        worker = self.worker()
        held, released = records = [
            {
                "id": name,
                "pid": 123 + index,
                "kind": "instance",
                "space": name,
                "name": name,
                "port": 58100 + index,
                "running": True,
                "supervision_directory": str(self.work / name),
            }
            for index, name in enumerate(("held", "released"))
        ]
        ready = {**released, "ready": True, "restart_job": self.job["id"]}
        launched = []
        now = 0

        def advance(seconds):
            nonlocal now
            now += 120 if seconds == 1 else seconds

        def scan(directory, *, timeout=5):
            self.assertEqual(directory, self.state)
            if timeout == 0:
                return [ready] if "released" in launched else []
            return [] if launched else records

        def launch(command, **kwargs):
            launched.append(command[-1])
            return Mock(poll=Mock(return_value=0))

        def check_guardian(record, deadline):
            runtime.wait_for_supervisor_release(record, time.monotonic())

        with (
            runtime.supervision_lock(
                held["supervision_directory"], timeout=0, child=child_lock
            ),
            patch.object(worker, "prepare_package"),
            patch.object(worker, "install_package") as install,
            patch.object(worker, "start_progress_servers") as progress,
            patch.object(updater, "instances", side_effect=scan),
            patch.object(updater, "registered_process_alive", return_value=False),
            patch.object(updater, "wait_for_supervisor_release", check_guardian),
            patch.object(
                updater,
                "time",
                SimpleNamespace(time=time.time, monotonic=lambda: now, sleep=advance),
            ),
            patch.object(subprocess, "Popen", side_effect=launch) as start,
        ):
            worker.execute()

        self.assertEqual(launched, ["released"])
        install.assert_not_called()
        progress.assert_not_called()
        status = runtime.read_json(self.state / "status.json")
        self.assertEqual(status["status"], "failed")
        self.assertIn("1 个实例", status["message"])
        self.assertFalse((self.state / "active").exists())
        self.assertEqual(list((self.state / "shutdown").glob("*.json")), [])
        self.assertEqual(start.call_args.kwargs["env"]["MOWER_RESUME_RUN"], "1")

    def test_manager_only_update_stops_registered_services_and_restores_manager(self):
        manager = {
            "id": "manager-id",
            "pid": 123,
            "kind": "manager",
            "unified_tray": True,
            "data_dir": "",
            "space": "",
            "name": "",
        }
        service = {"id": "ocr-id", "pid": 124, "kind": "ocr-service"}
        records = [manager, service]
        ready = {**manager, "ready": True, "restart_job": self.job["id"]}
        for deployment, background in product(("source", "release"), (True, False)):
            with self.subTest(deployment=deployment, background=background):
                self.job.update(deployment=deployment, background=background)
                worker = self.worker()
                with (
                    patch(
                        "arknights_mower.utils.software_update_worker.instances",
                        side_effect=[records, [ready]],
                    ),
                    patch(
                        "arknights_mower.utils.software_update_worker.registered_process_alive",
                        return_value=False,
                    ),
                    patch(
                        "arknights_mower.utils.software_update_worker.wait_for_supervisor_release"
                    ) as released,
                    patch.object(subprocess, "Popen") as launch,
                ):
                    worker.stop_instances()
                    worker.restart(worker.original)
                self.assertEqual(worker.stopped, records)
                self.assertEqual(released.call_count, 2)
                for record in records:
                    self.assertEqual(
                        runtime.read_json(
                            self.state / "shutdown" / f"{record['id']}.json"
                        ),
                        {"job": self.job["id"]},
                    )
                launch.assert_called_once()
                if deployment == "source":
                    expected_command = [sys.executable, str(self.root / "manager.py")]
                else:
                    executable = (
                        "多开管理器.exe" if sys.platform == "win32" else "多开管理器"
                    )
                    expected_command = [str(self.root / executable)]
                self.assertEqual(launch.call_args.args[0], expected_command)
                self.assertEqual(
                    launch.call_args.kwargs["env"]["MOWER_BACKGROUND"],
                    "1" if background else "0",
                )
                self.assertTrue(worker.verified_restart)

    def test_update_without_registered_application_does_not_stop_or_restart_services(
        self,
    ):
        for records in (
            [],
            [{"id": "ocr-id", "pid": 124, "kind": "ocr-service"}],
            [{"id": "worker-id", "pid": 125, "kind": "ocr-worker"}],
        ):
            with self.subTest(records=records):
                worker = self.worker()
                with (
                    patch(
                        "arknights_mower.utils.software_update_worker.instances",
                        return_value=records,
                    ),
                    patch.object(subprocess, "Popen") as launch,
                    self.assertRaisesRegex(ValueError, "未找到可恢复的"),
                ):
                    worker.stop_instances()
                launch.assert_not_called()
                self.assertEqual(list((self.state / "shutdown").glob("*.json")), [])

    def test_cleanup_failure_after_verified_restart_never_rolls_back(self):
        self.job.update(deployment="release")
        worker = self.worker()
        worker.prepare_package = Mock()
        worker.stop_instances = Mock()
        worker.install_package = Mock()
        worker.restart = Mock()
        worker.verified_restart = True
        worker.cleanup_verified_backups = Mock(side_effect=PermissionError("locked"))
        worker.rollback = Mock()
        worker.execute()
        worker.rollback.assert_not_called()
        self.assertEqual(
            runtime.read_json(self.state / "status.json")["status"], "succeeded"
        )

    def test_failed_restart_never_discards_rollback_files(self):
        self.job.update(deployment="release")
        worker = self.worker()
        worker.prepare_package = Mock()
        worker.stop_instances = Mock()
        worker.install_package = Mock(
            side_effect=lambda: setattr(worker, "switched", True)
        )
        worker.restart = Mock(side_effect=[RuntimeError("not ready"), None])
        worker.cleanup_verified_backups = Mock()
        worker.rollback = Mock()
        worker.execute()
        worker.rollback.assert_called_once()
        worker.restart.assert_any_call(worker.stopped, recovery=True)
        worker.cleanup_verified_backups.assert_not_called()
        self.assertEqual(
            runtime.read_json(self.state / "status.json")["status"], "failed"
        )

    def test_release_restart_option_controls_instances_and_manager(self):
        records = [
            {
                "kind": "instance",
                "space": f"space{i}",
                "name": f"实例{i}",
                "port": 58100 + i,
                "running": i != 1,
            }
            for i in range(3)
        ] + [{"kind": "manager"}]
        for background, recovery in product((True, False), repeat=2):
            with (
                self.subTest(background=background, recovery=recovery),
                patch.object(subprocess, "Popen") as process,
            ):
                self.job.update(deployment="release", background=background)
                worker = self.worker()
                worker.restart(records, verify=False, recovery=recovery)
                self.assertEqual(process.call_count, 3 if background else 4)
                for call, record in zip(process.call_args_list, records):
                    env = call.kwargs["env"]
                    self.assertEqual(
                        env["MOWER_BACKGROUND"], "1" if background else "0"
                    )
                    self.assertEqual(
                        env["MOWER_RESUME_RUN"], "1" if record.get("running") else "0"
                    )
                    if record["kind"] == "instance" and record.get("running"):
                        self.assertEqual(env["MOWER_RESUME_MODE"], "0")
                        self.assertEqual(env["MOWER_UPDATE_REPLAN"], "1")
                    else:
                        self.assertNotIn("MOWER_RESUME_MODE", env)
                        self.assertNotIn("MOWER_UPDATE_REPLAN", env)
                    self.assertEqual(
                        env["MOWER_RESTART_PORT"], str(record.get("port") or "")
                    )
                    self.assertEqual(env["PYINSTALLER_RESET_ENVIRONMENT"], "1")

    def test_restart_waits_for_registration_after_launcher_exits(self):
        record = {
            "kind": "instance",
            "space": "space",
            "name": "实例",
            "port": 58100,
            "running": True,
        }
        ready = {**record, "ready": True, "restart_job": self.job["id"]}
        worker = self.worker()
        with (
            patch.object(subprocess, "Popen") as launch,
            patch(
                "arknights_mower.utils.software_update_worker.instances",
                side_effect=[[], [ready]],
            ),
            patch("arknights_mower.utils.software_update_worker.time.sleep"),
        ):
            launch.return_value.poll.return_value = 0
            worker.restart([record])
        self.assertTrue(worker.verified_restart)

    def test_missing_manager_in_package_is_rejected_before_shutdown(self):
        self.job.update(deployment="release")
        worker = self.worker()

        def prepare(payload_dir):
            payload = payload_dir / "mower"
            (payload / "_internal/arknights_mower/utils").mkdir(parents=True)
            (
                payload / ("mower.exe" if sys.platform == "win32" else "mower")
            ).write_bytes(b"launcher")
            (payload / "_internal/arknights_mower/utils/update_runtime.py").write_bytes(
                b"runtime"
            )

        with (
            patch.object(worker, "prepare_full_package", side_effect=prepare),
            patch(
                "arknights_mower.utils.software_update_worker.instances",
                return_value=[{"kind": "manager"}],
            ),
            self.assertRaisesRegex(ValueError, "缺少正在运行的多开管理器"),
        ):
            worker.prepare_package()

    def test_portable_update_does_not_write_installation_parent(self):
        self.job.update(deployment="release")
        worker = self.worker()
        self.state.mkdir()
        executable = "mower.exe" if sys.platform == "win32" else "mower"
        (self.root / executable).write_text("old launcher")
        (self.root / "config").mkdir()
        (self.root / "config/conf.yml").write_text("saved: true")

        def prepare(payload_dir):
            payload = payload_dir / "mower"
            (payload / "_internal/arknights_mower/utils").mkdir(parents=True)
            (payload / executable).write_text("new launcher")
            (payload / "_internal/arknights_mower/utils/update_runtime.py").write_text(
                "runtime"
            )

        real_mkdir = os.mkdir

        def deny_parent(directory, *args, **kwargs):
            if (
                Path(directory).parent == self.root.parent
                and not Path(directory).exists()
            ):
                raise PermissionError("installation parent is read only")
            return real_mkdir(directory, *args, **kwargs)

        with (
            patch.object(worker, "prepare_full_package", side_effect=prepare),
            patch(
                "arknights_mower.utils.software_update_worker.instances",
                return_value=[],
            ),
            patch.object(os, "mkdir", side_effect=deny_parent),
        ):
            worker.prepare_package()
            worker.install_package()
        self.assertEqual((self.root / executable).read_text(), "new launcher")
        self.assertEqual(
            (worker.bundle_backup / executable).read_text(), "old launcher"
        )
        self.assertEqual((self.root / "config/conf.yml").read_text(), "saved: true")

    def test_silent_restart_restores_unified_tray_and_managed_instances(self):
        records = [
            {"kind": "manager", "unified_tray": True},
            {
                "kind": "instance",
                "managed": True,
                "space": "test",
                "name": "test",
                "port": 58100,
                "running": True,
            },
        ]
        with patch.object(subprocess, "Popen") as process:
            self.job.update(deployment="release", background=True)
            self.worker().restart(records, verify=False)
        self.assertEqual(process.call_count, 2)
        manager_env, instance_env = [c.kwargs["env"] for c in process.call_args_list]
        self.assertEqual(manager_env["MOWER_BACKGROUND"], "1")
        self.assertEqual(instance_env["MOWER_BACKGROUND"], "1")
        self.assertEqual(instance_env["MOWER_MANAGED"], "1")
        self.assertEqual(instance_env["MOWER_RESUME_RUN"], "1")
        self.assertEqual(instance_env["MOWER_RESUME_MODE"], "0")
        self.assertEqual(instance_env["MOWER_UPDATE_REPLAN"], "1")
        self.assertEqual(instance_env["MOWER_RESTART_PORT"], "58100")

        with patch.object(subprocess, "Popen") as process:
            self.worker().restart(records[1:], verify=False)
        self.assertEqual(process.call_args.kwargs["env"]["MOWER_MANAGED"], "1")
        with (
            patch.dict(os.environ, process.call_args.kwargs["env"]),
            patch.object(runtime, "state_dir", return_value=self.state),
        ):
            restarted = runtime.RuntimeRegistration(
                "instance", name="test", maintenance=False
            )
            try:
                self.assertEqual(runtime.managed_instances(), [restarted.record])
            finally:
                restarted.close()

    def test_dependency_failure_restores_old_virtualenv_and_frontend(self):
        worker = self.worker()
        worker.old_commit = "old"
        for relative in (".venv", "ui/node_modules", "ui/dist"):
            folder = self.root / relative
            folder.mkdir(parents=True)
            (folder / "old").write_text(relative)
        worker.git_output = lambda *args: "old" if args[0] == "rev-parse" else ""

        def command(args, **kwargs):
            if "venv" in args:
                (self.root / ".venv").mkdir()
                (self.root / ".venv/new").write_text("new dependencies")
            if "pip" in args:
                raise RuntimeError("pip failed")

        worker.run_command = command
        with self.assertRaisesRegex(RuntimeError, "pip failed"):
            worker.install_source()
        worker.rollback()
        for relative in (".venv", "ui/node_modules", "ui/dist"):
            self.assertEqual((self.root / relative / "old").read_text(), relative)
        self.assertFalse((self.root / ".venv/new").exists())

    def test_portable_update_preserves_user_data_and_removes_obsolete_runtime(self):
        self.job.update(deployment="release", background=False)
        worker = self.worker()
        worker.prepared = self.work / "prepared"
        (worker.prepared / "_internal").mkdir(parents=True)
        (worker.prepared / "_internal/new-code").write_text("new")
        (worker.prepared / "mower.exe").write_text("new executable")
        (self.root / "_internal").mkdir()
        (self.root / "_internal/obsolete").write_text("old")
        (self.root / "mower.exe").write_text("old executable")
        (self.root / "instances.json").write_text("my instances")
        (self.root / "config").mkdir()
        (self.root / "config/conf.yml").write_text("maa_path: '@app/MAA'")
        (self.root / "MAA").mkdir()
        (self.root / "MAA/user-data").write_text("keep MAA")
        (self.root / "resources/packages").mkdir(parents=True)
        (self.root / "resources/packages/persistent").write_text("shared resource")
        worker.install_package()
        self.assertFalse((self.root / "_internal/obsolete").exists())
        self.assertEqual((self.root / "mower.exe").read_text(), "new executable")
        self.assertEqual(
            (self.root / "config/conf.yml").read_text(), "maa_path: '@app/MAA'"
        )
        self.assertEqual((self.root / "MAA/user-data").read_text(), "keep MAA")
        self.assertEqual(
            (self.root / "resources/packages/persistent").read_text(), "shared resource"
        )
        worker.rollback()
        self.assertEqual((self.root / "_internal/obsolete").read_text(), "old")
        self.assertEqual((self.root / "mower.exe").read_text(), "old executable")
        self.assertEqual((self.root / "instances.json").read_text(), "my instances")
        self.assertEqual((self.root / "MAA/user-data").read_text(), "keep MAA")

    def test_checksum_failure_happens_before_shutdown(self):
        for manual in (False, True):
            with (
                self.subTest(manual=manual),
                patch(
                    "requests.sessions.Session.request",
                    side_effect=AssertionError("offline"),
                ),
            ):
                self.job.update(
                    deployment="release",
                    background=False,
                    manual=manual,
                    asset={"name": "package.zip", "sha256": "a" * 64},
                )
                (self.work / "package.zip").write_bytes(b"changed after inspection")
                worker = self.worker()
                worker.stop_instances = Mock()
                worker.execute()
                worker.stop_instances.assert_not_called()
                result = runtime.read_json(self.state / "status.json")
                self.assertEqual(result["status"], "failed")
                self.assertIn("SHA-256", result["message"])
                self.assertFalse((self.state / "active").exists())

    def test_missing_manual_package_fails_without_network_or_shutdown(self):
        self.job.update(
            deployment="release",
            background=False,
            manual=True,
            asset={"name": "missing.zip"},
        )
        worker = self.worker()
        worker.stop_instances = Mock()
        with patch("requests.get") as network:
            worker.execute()
            network.assert_not_called()
        worker.stop_instances.assert_not_called()
        self.assertIn(
            "重新上传", runtime.read_json(self.state / "status.json")["message"]
        )

    def test_manual_and_online_packages_prepare(self):
        package = self.work / "package.zip"
        executable = "mower.exe" if sys.platform == "win32" else "mower"
        with zipfile.ZipFile(package, "w") as archive:
            archive.writestr(f"mower/{executable}", "fixture executable")
            archive.writestr(
                "mower/_internal/arknights_mower/utils/update_runtime.py", "# fixture"
            )
        for manual in (True, False):
            with self.subTest(manual=manual):
                asset = {"name": package.name}
                if not manual:
                    asset["sha256"] = hashlib.sha256(package.read_bytes()).hexdigest()
                self.job.update(
                    deployment="release", background=False, manual=manual, asset=asset
                )
                worker = self.worker()
                with patch("requests.get") as network:
                    worker.prepare_package()
                    network.assert_not_called()
                self.assertEqual(
                    (worker.prepared / executable).read_text(), "fixture executable"
                )
                shutil.rmtree(worker.prepared)
                shutil.rmtree(self.work / "payload")

    def test_macos_bundle_failure_restores_original(self):
        self.job.update(
            deployment="release", background=False, root=str(self.root / "mower.app")
        )
        root = Path(self.job["root"])
        root.mkdir()
        (root / "old").write_text("original")
        worker = self.worker()
        worker.prepared = self.work / "missing-payload"
        with self.assertRaises(OSError):
            worker.install_package()
        self.assertEqual((root / "old").read_text(), "original")

    def test_branch_change_during_prepare_is_not_overwritten(self):
        worker = self.worker()
        worker.old_commit = "old"
        worker.git_output = lambda *args: (
            "another-commit" if args[0] == "rev-parse" else ""
        )
        worker.run_command = Mock()
        with self.assertRaises(ValueError):
            worker.install_source()
        worker.run_command.assert_not_called()

    def test_target_without_update_protocol_is_rejected_before_shutdown(self):
        worker = self.worker()
        worker.git_output = Mock(
            side_effect=[
                "old",
                "main",
                "new",
                subprocess.CalledProcessError(1, ["git", "cat-file"]),
            ]
        )
        worker.run_command = Mock()
        worker.stop_instances = Mock()
        worker.execute()
        worker.stop_instances.assert_not_called()
        self.assertIn(
            "尚未包含", runtime.read_json(self.state / "status.json")["message"]
        )

    @unittest.skipUnless(sys.platform == "darwin", "DMG is macOS-only")
    def test_real_dmg_mount_copy_replace_and_rollback(self):
        content = self.work / "dmg-content/mower.app"
        (content / "Contents/MacOS").mkdir(parents=True)
        resources = content / "Contents/Resources/arknights_mower/utils"
        resources.mkdir(parents=True)
        (resources / "update_runtime.py").write_text("# fixture protocol")
        shutil.copyfile("/usr/bin/true", content / "Contents/MacOS/mower")
        (content / "Contents/MacOS/mower").chmod(0o755)
        (content / "Contents/MacOS/_internal").symlink_to("../Resources")
        with (content / "Contents/Info.plist").open("wb") as stream:
            plistlib.dump(
                {
                    "CFBundleIdentifier": "test.mower.updater",
                    "CFBundleExecutable": "mower",
                    "CFBundlePackageType": "APPL",
                },
                stream,
            )
        subprocess.run(
            ["/usr/bin/codesign", "--force", "--deep", "--sign", "-", str(content)],
            check=True,
            capture_output=True,
            timeout=60,
        )
        image = self.work / "created.dmg"
        subprocess.run(
            [
                "/usr/bin/hdiutil",
                "create",
                "-srcfolder",
                str(content.parent),
                "-format",
                "UDZO",
                str(image),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            timeout=60,
        )
        # 创建镜像后文件锁可能尚未释放，模拟上传时将内容复制到独立文件。
        package = self.work / "fixture.dmg"
        shutil.copyfile(image, package)
        root = self.root / "mower.app"
        root.mkdir()
        (root / "old-version").write_text("original")
        self.job.update(
            root=str(root),
            deployment="release",
            background=False,
            manual=True,
            asset={"name": package.name},
        )
        worker = self.worker()
        worker.prepare_package()
        self.assertFalse((self.work / "mount").is_mount())
        worker.install_package()
        self.assertTrue((root / "Contents/MacOS/_internal").is_symlink())
        self.assertFalse((root / "old-version").exists())
        worker.verify_macos_signature(root)
        (
            root / "Contents/Resources/arknights_mower/utils/update_runtime.py"
        ).write_text("changed after signing")
        with self.assertRaisesRegex(ValueError, "签名完整性检查失败"):
            worker.verify_macos_signature(root)
        worker.rollback()
        self.assertEqual((root / "old-version").read_text(), "original")

    def test_invalid_macos_signature_aborts_before_instance_shutdown(self):
        self.job.update(deployment="release", root=str(self.root / "mower.app"))
        worker = self.worker()
        worker.prepare_package = lambda: worker.verify_macos_signature(self.root)
        worker.stop_instances = Mock()
        worker.install_package = Mock()
        worker.run_command = Mock(
            side_effect=subprocess.CalledProcessError(1, ["codesign"])
        )
        worker.execute()
        worker.stop_instances.assert_not_called()
        worker.install_package.assert_not_called()
        self.assertIn(
            "签名完整性检查失败",
            runtime.read_json(self.state / "status.json")["message"],
        )


class ArchiveAndLauncherTests(unittest.TestCase):
    def test_zip_and_tar_layouts_extract(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            with zipfile.ZipFile(directory / "package.zip", "w") as archive:
                archive.writestr("mower/_internal/module.py", "module")
            extract_archive(directory / "package.zip", directory / "zip")
            with tarfile.open(directory / "package.tar.gz", "w:gz") as archive:
                info = tarfile.TarInfo("mower/mower")
                info.size = 3
                info.mode = 0o755
                archive.addfile(info, io.BytesIO(b"app"))
            extract_archive(directory / "package.tar.gz", directory / "tar")
            self.assertTrue((directory / "zip/mower/_internal/module.py").is_file())
            self.assertEqual((directory / "tar/mower/mower").read_bytes(), b"app")

    def test_registration_cleanup_and_installation_scoping(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(runtime, "state_dir", return_value=Path(temporary)),
        ):
            registration = runtime.RuntimeRegistration(
                "instance", name="test", running=lambda: True, maintenance=False
            )
            self.assertTrue(runtime.instances()[0]["running"])
            registration.close()
            self.assertEqual(runtime.instances(), [])

    def test_background_env_controls_source_and_release_startup(self):
        from webview_ui import background_requested

        for frozen in (False, True):
            for value in ("1", "0", ""):
                with (
                    self.subTest(frozen=frozen, value=value),
                    patch.dict(os.environ, {"MOWER_BACKGROUND": value}),
                    patch.object(runtime, "frozen", return_value=frozen),
                ):
                    self.assertEqual(background_requested(), value == "1")

    def test_desktop_background_preserves_trays_and_current_restart_behavior(self):
        import webview_ui
        from arknights_mower import utils
        from arknights_mower.utils import network, path
        from arknights_mower.utils.lifecycle import Shutdown

        for system, background, tray_enabled, restart, managed, automatic in product(
            ("darwin", "linux", "win32"), *[(True, False)] * 5
        ):
            config = Mock()
            config.conf.webview.tray = tray_enabled
            config.conf.webview.token = ""
            config.conf.start_automatically = automatic
            config.conf.resource_update.enable = False
            config.stop_mower = threading.Event()
            server = Mock(app=Flask(__name__))
            server._restore_scheduled_start.return_value = False
            server.maa_maintenance_lock = threading.RLock()
            server._job_running.return_value = False
            server.resource_update.running.side_effect = (
                [False] if restart or automatic else []
            ) + [True, False]
            server.stop.return_value = "true"
            registration = Mock(record={})
            registration.shutdown_requested.return_value = True
            registration.software_update_shutdown_job.return_value = None
            shutdown = Shutdown()

            def make_thread(*args, **kwargs):
                thread = Mock()
                target = kwargs.get("target")
                if target is not None and target.__name__ == "complete_startup":

                    def resume():
                        registration.shutdown_requested.return_value = False
                        target()
                        registration.shutdown_requested.return_value = True

                    thread.start.side_effect = resume
                return thread

            with (
                self.subTest(
                    system=system,
                    background=background,
                    tray=tray_enabled,
                    restart=restart,
                    managed=managed,
                    automatic=automatic,
                ),
                ExitStack() as stack,
            ):
                stack.enter_context(patch.object(sys, "platform", system))
                stack.enter_context(
                    patch.dict(
                        os.environ,
                        {
                            "MOWER_BACKGROUND": "1" if background else "0",
                            "MOWER_RESTART_JOB": "fixture" if restart else "",
                            "MOWER_RESUME_RUN": "1",
                            "MOWER_RESTART_PORT": "58100",
                            "MOWER_MANAGED": "1" if managed else "0",
                            "MOWER_RESUME_MODE": "",
                        },
                    )
                )
                stack.enter_context(patch.dict(sys.modules, {"server": server}))
                stack.enter_context(patch.object(sys, "argv", ["mower"]))
                stack.enter_context(patch.object(utils, "config", config, create=True))
                stack.enter_context(patch.object(path, "global_space", ""))
                stack.enter_context(patch.object(runtime, "read_json", return_value={}))
                stack.enter_context(
                    patch.object(runtime, "active_job", return_value=False)
                )
                stack.enter_context(patch.object(runtime, "frozen", return_value=True))
                stack.enter_context(
                    patch.object(update, "instance_idle", return_value=False)
                )
                stack.enter_context(
                    patch.object(
                        runtime, "RuntimeRegistration", return_value=registration
                    )
                )
                hide_dock = stack.enter_context(
                    patch.object(runtime, "hide_macos_dock_icon")
                )
                stack.enter_context(
                    patch.object(network, "is_port_in_use", side_effect=[False, True])
                )
                stack.enter_context(
                    patch.multiple(
                        webview_ui,
                        exit_if_webview_backend_missing=Mock(),
                        close_child=Mock(),
                        start_http_server=Mock(),
                        start_hud_local_server=Mock(),
                    )
                )
                stack.enter_context(
                    patch("arknights_mower.utils.lifecycle.shutdown", shutdown)
                )
                auto_check = stack.enter_context(
                    patch.object(
                        update,
                        "request_auto_check",
                        side_effect=(
                            PermissionError("preferences.json")
                            if system == "win32" and (restart or automatic)
                            else None
                        ),
                    )
                )
                queue = stack.enter_context(patch.object(webview_ui.mp, "Queue"))
                process = stack.enter_context(
                    patch.object(
                        webview_ui, "start_desktop_child", return_value=(Mock(), Mock())
                    )
                )
                stack.enter_context(
                    patch(
                        "arknights_mower.utils.desktop_process.log_channel",
                        return_value=Mock(),
                    )
                )
                stack.enter_context(
                    patch.multiple(
                        "arknights_mower.utils.log",
                        init_file_logging=Mock(),
                        start_mp_listener=Mock(),
                        mp_listener=Mock(),
                        close_logging=Mock(),
                        close_mp_logging=Mock(),
                        close_screenshot_store=Mock(),
                    )
                )
                threads = stack.enter_context(
                    patch("threading.Thread", side_effect=make_thread)
                )
                stack.enter_context(patch("time.sleep"))
                webview_ui.run_desktop()
                auto_check.assert_called_once()
                self.assertEqual(
                    server.resource_update.running.call_count,
                    2 + int(restart or automatic),
                )
                targets = [call.args[0] for call in process.call_args_list]
                expected = [] if background else ["splash"]
                if system == "win32" and not background:
                    expected.append("window")
                if (tray_enabled or background) and not managed:
                    expected.append("tray")
                if system != "win32" and not background:
                    expected.append("window")
                self.assertEqual(targets, expected)
                if system == "darwin":
                    queue.assert_not_called()
                hide_dock.assert_not_called()
                registration.close.assert_called_once()
                resumes = [
                    call.kwargs["target"]
                    for call in threads.call_args_list
                    if call.kwargs["target"].__name__ == "complete_startup"
                ]
                self.assertTrue(server.app.config["DESKTOP_STARTUP_HANDLED"])
                self.assertEqual(len(resumes), int(restart or automatic))
                if resumes:
                    server.start.assert_called_once_with(
                        "2" if restart else "0", automatic=True
                    )
                    registration.shutdown_requested.return_value = False
                    resumes[0]()
                    # A late worker cannot restart automation after shutdown.
                    server.start.assert_called_once_with(
                        "2" if restart else "0", automatic=True
                    )

    def test_tray_always_hides_its_dock_icon(self):
        from webview_ui import start_tray

        for frozen, background in (
            (True, True),
            (True, False),
            (False, True),
            (False, False),
        ):
            with (
                self.subTest(frozen=frozen, background=background),
                patch.dict(
                    os.environ, {"MOWER_BACKGROUND": "1" if background else "0"}
                ),
                patch.dict(sys.modules, {"pystray": Mock()}),
                patch.object(runtime, "frozen", return_value=frozen),
                patch.object(runtime, "hide_macos_dock_icon") as hide_dock,
                patch("PIL.Image.open"),
            ):
                start_tray(Mock(), "test", 58100, "http://127.0.0.1:58100")
                hide_dock.assert_called_once()

    def test_dock_helper_sets_accessory_policy(self):
        appkit = Mock()
        appkit.NSApplicationActivationPolicyAccessory = 1
        with (
            patch.object(sys, "platform", "darwin"),
            patch.dict(sys.modules, {"AppKit": appkit}),
        ):
            runtime.hide_macos_dock_icon()
        appkit.NSApplication.sharedApplication().setActivationPolicy_.assert_called_once_with(
            1
        )

    def test_closed_child_is_joined_without_forced_termination(self):
        from webview_ui import close_child, own_child

        process = Mock()
        process.is_alive.side_effect = [True, False, False, False]
        connection = Mock()
        own_child(process, connection)
        close_child(process, connection)
        connection.send.assert_called_once_with("exit")
        process.terminate.assert_not_called()
        self.assertEqual(process.join.call_count, 1)


class ThreeInstanceIntegrationTests(unittest.TestCase):
    """Actual subprocess shutdown/restart; no emulator, GitHub or real config."""

    def test_three_instances_restore_names_ports_and_run_states(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            root = directory / "install"
            state = directory / "state"
            root.mkdir()
            helper = root / "update_runtime.py"
            shutil.copy2(runtime.__file__, helper)
            launcher = root / "webview_ui.py"
            launcher.write_text(
                "import os, sys, time\n"
                "from pathlib import Path\n"
                "import update_runtime as r\n"
                f"r.state_dir = lambda: Path({str(state)!r})\n"
                f"r.installation_root = lambda: Path({str(root)!r})\n"
                "registration = r.RuntimeRegistration('instance', space=sys.argv[1], name=sys.argv[2], port=int(os.environ['MOWER_RESTART_PORT']), running=lambda: os.environ['MOWER_RESUME_RUN']=='1')\n"
                "registration.record['ready'] = True\n"
                "registration.publish()\n"
                "while not registration.shutdown_requested(): time.sleep(.05)\n"
                "registration.close()\n",
                encoding="utf-8",
            )
            original = []
            replacement = []
            try:
                for index in range(3):
                    env = runtime.launch_environment(
                        {"port": 58100 + index, "running": index != 1}
                    )
                    process = subprocess.Popen(
                        [
                            sys.executable,
                            str(launcher),
                            f"space{index}",
                            f"实例{index}",
                        ],
                        cwd=root,
                        env=env,
                    )
                    original.append(process)
                    threading.Thread(target=process.wait, daemon=True).start()
                deadline = time.monotonic() + 10
                while (
                    len(runtime.instances(state)) != 3 and time.monotonic() < deadline
                ):
                    time.sleep(0.05)
                self.assertEqual(len(runtime.instances(state)), 3)
                job = {
                    "id": "integration",
                    "state_dir": str(state),
                    "root": str(root),
                    "version": "v4.2.0",
                    "deployment": "source",
                    "background": True,
                    "python": sys.executable,
                }
                runtime.write_json(directory / "job.json", job)
                worker = Worker(directory / "job.json")
                worker.prepare_source = Mock()
                worker.prepare_source_payload = Mock()
                worker.install_source = Mock()
                worker.execute()
                replacement = worker.new_processes
                self.assertEqual(
                    runtime.read_json(state / "status.json")["status"], "succeeded"
                )
                records = sorted(runtime.instances(state), key=lambda row: row["name"])
                self.assertEqual(
                    [row["name"] for row in records], ["实例0", "实例1", "实例2"]
                )
                self.assertEqual(
                    [row["port"] for row in records], [58100, 58101, 58102]
                )
                self.assertEqual(
                    [row["running"] for row in records], [True, False, True]
                )
                self.assertTrue(all(process.poll() is not None for process in original))
                self.assertFalse((state / "active").exists())
            finally:
                for record in runtime.instances(state):
                    runtime.write_json(state / "shutdown" / f"{record['id']}.json", {})
                for process in original + replacement:
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.terminate()
                        process.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
