"""Hermetic OTA generation, installation, download and fallback regressions."""

import hashlib
import io
import json
import os
import shutil
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch
from zipfile import ZIP_DEFLATED, ZipFile

import build_assets
from arknights_mower.tests.resource_pkg_tests import ResourcePkgTestBase, resource_zip
from arknights_mower.utils import manual_update
from arknights_mower.utils import resource_pkg as rp
from arknights_mower.utils.res_version import (
    BUILDING_SKILL_PACKAGE_PATH,
    RES_PACKAGE_DATA,
    RES_PACKAGE_DIRS,
    RES_PACKAGE_OPTIONAL_DATA,
    is_package_file,
)
from arknights_mower.utils.resource_ota import OTA_MARKER, build_ota
from arknights_mower.utils.resource_update_job import ResourceUpdateJob
from scripts.package_android import package
from scripts.tests.android_release_tests import runtime_fixture

BASE = "v2026.08.23-aaaaaaa"
TARGET = "v2026.08.24-bbbbbbb"


def rewrite(data, transform):
    with ZipFile(io.BytesIO(data)) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    transform(files)
    output = io.BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for name, value in files.items():
            archive.writestr(name, value)
    return output.getvalue()


def change_manifest(data, transform):
    def change(files):
        manifest = json.loads(files[OTA_MARKER])
        transform(manifest)
        files[OTA_MARKER] = json.dumps(manifest).encode()

    return rewrite(data, change)


class TestResourceOTA(ResourcePkgTestBase):
    def setUp(self):
        super().setUp()
        self.old = resource_zip(BASE)
        # Real incompressible unchanged files make a file-level OTA smaller.
        self.old = rewrite(
            self.old,
            lambda files: files.update(
                {
                    RES_PACKAGE_DIRS[0] + "/large.webp": os.urandom(16000),
                    RES_PACKAGE_DIRS[0] + "/x.webp": b"WEB\nP",
                    BUILDING_SKILL_PACKAGE_PATH: b'[\n  {"name": "Fixture"}\n]\n',
                    "ui/src/pages/basement_skill/buffer.json": b"[\n]\n",
                }
            ),
        )
        self.new = rewrite(
            self.old,
            lambda files: files.update(
                {
                    rp._RESOURCE_MARKER: json.dumps({"res_version": TARGET}).encode(),
                    "ui/public/avatar/new.webp": b"new image",
                }
            ),
        )
        self.old_path, self.new_path, self.ota_path = (
            self.base / name for name in ("old.zip", "resource.zip", "delta.zip")
        )
        self.old_path.write_bytes(self.old)
        self.new_path.write_bytes(self.new)
        build_ota(self.old_path, self.new_path, self.ota_path, is_package_file)
        self.delta = self.ota_path.read_bytes()
        self.assertTrue(rp.install_resource_pkg(self.old))
        self.fetch_index = patch.object(
            rp, "_fetch_resource_update_index", return_value=None
        )
        self.fetch_index.start()
        self.addCleanup(self.fetch_index.stop)

    def assert_target(self):
        self.assertEqual(self.installed_version(), TARGET)
        with ZipFile(io.BytesIO(self.new)) as archive:
            for name in archive.namelist():
                self.assertEqual(
                    rp.resource_pkg_path(name).read_bytes(), archive.read(name)
                )

    def index(self):
        def descriptor(name, data):
            return {
                "name": name,
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }

        return {
            "format": 1,
            "version": TARGET,
            "full": descriptor("resource.zip", self.new),
            "ota": [
                {
                    "from": BASE,
                    **descriptor(f"resource-ota_{BASE}_to_{TARGET}.zip", self.delta),
                }
            ],
        }

    def response(self, data):
        response = MagicMock(headers={"Content-Length": str(len(data))})
        response.__enter__.return_value = response
        response.iter_content.return_value = iter([data[:17], data[17:]])
        return response

    def test_same_day_ota_revision_becomes_selected_resource(self):
        target = "v2026.08.23-1111111"
        new = rewrite(
            self.new,
            lambda files: files.update(
                {rp._RESOURCE_MARKER: json.dumps({"res_version": target}).encode()}
            ),
        )
        self.new_path.write_bytes(new)
        build_ota(self.old_path, self.new_path, self.ota_path, is_package_file)
        self.assertTrue(rp.install_resource_pkg(self.ota_path.read_bytes()))
        self.assertEqual(self.installed_version(), target)
        self.assertEqual(
            rp.resource_pkg_path("ui/public/avatar/new.webp").read_bytes(), b"new image"
        )
        with patch.object(rp, "_active_resource", None):
            self.assertEqual(self.installed_version(), target)

    def test_reconstructs_complete_generation_and_omits_deleted_files(self):
        removed = RES_PACKAGE_DIRS[0] + "/large.webp"
        extra = RES_PACKAGE_DIRS[0] + "/y.webp"
        self.new = rewrite(
            self.new,
            lambda files: (files.pop(removed), files.update({extra: b"replacement"})),
        )
        self.new_path.write_bytes(self.new)
        build_ota(self.old_path, self.new_path, self.ota_path, is_package_file)
        with ZipFile(self.ota_path) as archive:
            self.assertNotIn(
                "payload/" + RES_PACKAGE_DIRS[1] + "/x.webp", archive.namelist()
            )
        previous = rp.resource_pkg_path(rp._RESOURCE_MARKER).parent.parent.parent
        self.assertTrue(rp.install_resource_pkg(self.ota_path.read_bytes()))
        self.assert_target()
        self.assertFalse(rp.resource_pkg_path(removed).exists())
        self.assertTrue((previous / removed).exists())

    def use_bundled_base(self, platform, *, crlf=False):
        source_root = self.base / f"source-{platform}-{crlf}"
        installed_root = self.base / f"installed-{platform}-{crlf}"
        # Source inputs reflect the committed catalog, not its ignored export.
        with ZipFile(io.BytesIO(self.old)) as archive:
            for name in archive.namelist():
                if name == "ui/src/pages/basement_skill/skill.json":
                    target = source_root / "arknights_mower/data/building_skill.json"
                elif name.startswith("ui/public/"):
                    # Vite copies public files unchanged into dist.
                    target = source_root / "ui/dist" / name.removeprefix("ui/public/")
                else:
                    target = source_root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                data = archive.read(name)
                if crlf and name in (*RES_PACKAGE_DATA, *RES_PACKAGE_OPTIONAL_DATA):
                    data = data.replace(b"\n", b"\r\n")
                target.write_bytes(data)

        for name in (
            "logo.png",
            "CHANGELOG.md",
            "LICENSE",
            "requirements.txt",
            "server.py",
            "arknights_mower/models/rapidocr/PP-OCRv6_det_tiny.onnx",
            "arknights_mower/models/rapidocr/PP-OCRv6_rec_tiny.onnx",
            "ui/dist/index.html",
            "ui/Mower入门指北.html",
        ):
            target = source_root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("fixture", encoding="utf-8")
        (source_root / "arknights_mower/__init__.py").write_text(
            '__version__ = "4.2.0"\n', encoding="utf-8"
        )
        catalog = source_root / "arknights_mower/data/riic/operators.json"
        if not catalog.exists():
            catalog.parent.mkdir(parents=True, exist_ok=True)
            catalog.write_text(
                '{"schemaVersion":1,"operatorCount":0,"operators":[]}',
                encoding="utf-8",
            )
        copy_script = Path(__file__).resolve().parents[2] / "ui/copy.js"
        subprocess.run(
            [shutil.which("node"), str(copy_script)],
            cwd=source_root / "ui",
            check=True,
            capture_output=True,
            timeout=15,
        )
        if platform == "desktop":
            with (
                patch.object(build_assets, "PROJECT_ROOT", source_root),
                patch.object(build_assets, "ensure_frontend_built"),
            ):
                collected = build_assets.get_pyinstaller_common_datas()
            for source, destination in collected:
                target = installed_root / destination / Path(source).name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
        else:
            bundled = package(
                source_root,
                source_root / "out",
                "4.2.0",
                "a" * 40,
                runtime_fixture(source_root),
            )
            with ZipFile(bundled) as archive:
                for name in archive.namelist():
                    if name.startswith("mower/"):
                        target = installed_root / name.removeprefix("mower/")
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_bytes(archive.read(name))

        self.builtin = installed_root / "arknights_mower"
        rp.__rootdir__ = self.builtin
        rp._write_index([])
        rp._active_resource = None
        self.assertEqual(self.installed_version(), BASE)
        self.assertFalse((installed_root / "ui/src").exists())
        with ZipFile(io.BytesIO(self.old)) as archive:
            catalog = archive.read(BUILDING_SKILL_PACKAGE_PATH)
        if crlf:
            catalog = catalog.replace(b"\n", b"\r\n")
        self.assertEqual(
            (self.builtin / "data/building_skill.json").read_bytes(), catalog
        )

    def test_reuses_bundled_resource_and_bundled_dist_images(self):
        for platform in ("desktop", "android"):
            for crlf in (False, True):
                with self.subTest(platform=platform, crlf=crlf):
                    self.use_bundled_base(platform, crlf=crlf)
                    self.assertTrue(rp.install_resource_pkg(self.delta))
                    self.assert_target()

    def test_optional_event_shop_survives_packaged_crlf_ota_base(self):
        name = "arknights_mower/data/event_shop.json"
        content = b"[\n]\n"
        self.old = rewrite(self.old, lambda files: files.update({name: content}))
        self.new = rewrite(self.new, lambda files: files.update({name: content}))
        self.old_path.write_bytes(self.old)
        self.new_path.write_bytes(self.new)
        build_ota(self.old_path, self.new_path, self.ota_path, is_package_file)
        delta = self.ota_path.read_bytes()
        for platform in ("desktop", "android"):
            with self.subTest(platform=platform):
                self.use_bundled_base(platform, crlf=True)
                self.assertEqual(
                    (self.builtin / "data/event_shop.json").read_bytes(), b"[\r\n]\r\n"
                )
                self.assertTrue(rp.install_resource_pkg(delta))
                self.assertEqual(rp.resource_pkg_path(name).read_bytes(), content)
                self.assert_target()

    def test_manual_ota_reuses_packaged_data_without_frontend_sources_or_network(self):
        for platform in ("desktop", "android"):
            for crlf in (False, True):
                with self.subTest(platform=platform, crlf=crlf):
                    self.use_bundled_base(platform, crlf=crlf)
                    with patch.object(
                        rp,
                        "request_download",
                        side_effect=AssertionError("manual OTA must remain offline"),
                    ):
                        result = manual_update.apply_manual_update(self.delta)
                    self.assertTrue(result["ok"], result)
                    self.assertFalse(result["restart_required"])
                    self.assert_target()

    def test_external_base_never_borrows_bundled_skill_data(self):
        with ZipFile(io.BytesIO(self.old)) as archive:
            (self.builtin / "data/building_skill.json").write_bytes(
                archive.read(BUILDING_SKILL_PACKAGE_PATH)
            )
        rp.resource_pkg_path("ui/src/pages/basement_skill/skill.json").unlink()
        before = (self.overlay / "index.json").read_bytes()
        self.assertFalse(rp.install_resource_pkg(self.delta))
        self.assertEqual((self.overlay / "index.json").read_bytes(), before)
        self.assertEqual(self.installed_version(), BASE)

    def test_builtin_crlf_corruption_and_binary_changes_keep_the_previous_generation(
        self,
    ):
        self.use_bundled_base("desktop", crlf=True)
        before = (self.overlay / "index.json").read_bytes()
        catalog = self.builtin / "data/building_skill.json"
        original = catalog.read_bytes()
        catalog.write_bytes(original.replace(b"Fixture", b"Damaged"))
        self.assertFalse(rp.install_resource_pkg(self.delta))
        self.assertEqual((self.overlay / "index.json").read_bytes(), before)
        catalog.write_bytes(original)
        image = self.builtin.parent / "ui/dist/depot/x.webp"
        image.write_bytes(image.read_bytes().replace(b"\n", b"\r\n"))
        self.assertFalse(rp.install_resource_pkg(self.delta))
        self.assertEqual((self.overlay / "index.json").read_bytes(), before)
        self.assertEqual(self.installed_version(), BASE)
        self.assertFalse(rp._STAGING.exists())

    def test_external_text_base_requires_exact_bytes(self):
        source = rp.resource_pkg_path(BUILDING_SKILL_PACKAGE_PATH)
        source.write_bytes(source.read_bytes().replace(b"\n", b"\r\n"))
        before = (self.overlay / "index.json").read_bytes()
        self.assertFalse(rp.install_resource_pkg(self.delta))
        self.assertEqual((self.overlay / "index.json").read_bytes(), before)
        self.assertEqual(self.installed_version(), BASE)

    def test_builtin_crlf_across_read_boundary_reconstructs_exact_target_bytes(self):
        catalog = b'["' + b"x" * (1024 * 1024 - 5) + b'"]\n'
        for attribute in ("old", "new"):
            setattr(
                self,
                attribute,
                rewrite(
                    getattr(self, attribute),
                    lambda files: files.update({BUILDING_SKILL_PACKAGE_PATH: catalog}),
                ),
            )
        self.old_path.write_bytes(self.old)
        self.new_path.write_bytes(self.new)
        build_ota(self.old_path, self.new_path, self.ota_path, is_package_file)
        self.use_bundled_base("desktop", crlf=True)
        self.assertTrue(rp.install_resource_pkg(self.ota_path.read_bytes()))
        self.assert_target()

    def test_unchanged_corrupt_base_file_keeps_index_and_previous_generation(self):
        source = rp.resource_pkg_path("ui/public/avatar/x.webp")
        source.write_bytes(b"FAIL")
        before = (self.overlay / "index.json").read_bytes()
        self.assertFalse(rp.install_resource_pkg(self.delta))
        self.assertEqual((self.overlay / "index.json").read_bytes(), before)
        self.assertEqual(self.installed_version(), BASE)
        self.assertFalse(rp._STAGING.exists())

    def test_unmatched_starting_version_keeps_current_generation(self):
        invalid = change_manifest(
            self.delta,
            lambda manifest: manifest.update({"from": "v2026.08.21-eeeeeee"}),
        )
        self.assertFalse(rp.install_resource_pkg(invalid))
        self.assertEqual(self.installed_version(), BASE)

    def test_target_manifest_version_mismatch_is_rejected(self):
        invalid = change_manifest(
            self.delta, lambda manifest: manifest.update({"to": "v2026.08.25-ccccccc"})
        )
        self.assertFalse(rp.install_resource_pkg(invalid))
        self.assertEqual(self.installed_version(), BASE)

    def test_invalid_paths_payload_and_target_limits_are_rejected(self):
        invalids = [
            change_manifest(
                self.delta,
                lambda m: m["files"].update(
                    {"../outside": {"size": 0, "sha256": "0" * 64}}
                ),
            ),
            rewrite(self.delta, lambda files: files.update({"unexpected": b"x"})),
            change_manifest(
                self.delta,
                lambda m: m["files"][rp._RESOURCE_MARKER].update(
                    {"size": 513 * 1024**2}
                ),
            ),
            rewrite(
                self.delta,
                lambda files: files.update(
                    {"payload/ui/public/avatar/new.webp": b"bad image"}
                ),
            ),
        ]
        for invalid in invalids:
            with self.subTest(invalid=hashlib.sha256(invalid).hexdigest()):
                self.assertFalse(rp.install_resource_pkg(invalid))
                self.assertEqual(self.installed_version(), BASE)
                self.assertFalse(rp._STAGING.exists())

    def test_unregistered_base_file_is_ignored_without_reading_it(self):
        name = "arknights_mower/utils/future.py"
        delta = change_manifest(
            self.delta,
            lambda manifest: manifest["files"].update(
                {name: {"size": 0, "sha256": "0" * 64}}
            ),
        )
        self.assertTrue(rp.install_resource_pkg(delta))
        self.assert_target()
        self.assertFalse(rp.resource_pkg_path(name).exists())

    def test_ota_builder_still_rejects_unregistered_source_files(self):
        self.new_path.write_bytes(
            rewrite(
                self.new,
                lambda files: files.update(
                    {"arknights_mower/utils/future.py": b"fixture"}
                ),
            )
        )
        with self.assertRaisesRegex(ValueError, "未允许的路径"):
            build_ota(self.old_path, self.new_path, self.ota_path, is_package_file)

    def test_unregistered_ota_entries_still_require_valid_metadata(self):
        name = "future/data.json"
        for info in ({"size": -1, "sha256": "0" * 64}, {"size": 0, "sha256": "bad"}):
            with self.subTest(info=info):
                invalid = change_manifest(
                    self.delta,
                    lambda manifest: manifest["files"].update({name: info}),
                )
                before = (self.overlay / "index.json").read_bytes()
                self.assertFalse(rp.install_resource_pkg(invalid))
                self.assertEqual((self.overlay / "index.json").read_bytes(), before)
                self.assertEqual(self.installed_version(), BASE)

    def test_older_client_skips_new_resource_in_changed_and_unchanged_ota(self):
        name = "arknights_mower/data/event_shop.json"
        allowed = rp.is_package_file
        for unchanged in (False, True):
            with self.subTest(unchanged=unchanged):
                old = rewrite(self.old, lambda files: files.update({name: b"[\n]\n"}))
                new = rewrite(
                    self.new,
                    lambda files: files.update(
                        {name: b"[\n]\n" if unchanged else b"[]"}
                    ),
                )
                self.old_path.write_bytes(old)
                self.new_path.write_bytes(new)
                build_ota(self.old_path, self.new_path, self.ota_path, is_package_file)
                # The publisher knows the resource; this client has an older file list.
                with patch.object(
                    rp,
                    "is_package_file",
                    side_effect=lambda path: path != name and allowed(path),
                ):
                    rp._write_index([])
                    rp._active_resource = None
                    self.assertTrue(rp.install_resource_pkg(old))
                    self.assertFalse(rp.resource_pkg_path(name).exists())
                    events = []
                    self.assertTrue(
                        rp.install_resource_pkg(
                            self.ota_path.read_bytes(),
                            callback=lambda **values: events.append(values),
                        )
                    )
                self.assert_target()
                self.assertFalse(rp.resource_pkg_path(name).exists())
                self.assertEqual(
                    [
                        event["progress"]
                        for event in events
                        if event["phase"] == "extracting"
                    ][-1],
                    94,
                )

    def test_ota_installed_in_background_waits_for_task_boundary(self):
        from threading import Thread

        results = []
        with rp.resource_task_session():
            thread = Thread(
                target=lambda: results.append(rp.install_resource_pkg(self.delta))
            )
            thread.start()
            thread.join(5)
            self.assertFalse(thread.is_alive())
            self.assertEqual(results, [True])
            self.assertEqual(self.installed_version(), BASE)
            self.assertTrue(rp.reload_resource_caches_if_changed())
            self.assert_target()

    def test_case_colliding_target_paths_are_rejected(self):
        def collide(manifest):
            original = "ui/public/avatar/x.webp"
            manifest["files"]["ui/public/avatar/X.webp"] = manifest["files"][original]

        invalid = change_manifest(self.delta, collide)
        self.assertFalse(rp.install_resource_pkg(invalid))
        self.assertEqual(self.installed_version(), BASE)

    def test_declared_download_size_and_deadline_are_bounded(self):
        response = self.response(self.new)
        response.headers["Content-Length"] = str(513 * 1024**2)
        with patch.object(rp, "request_download", return_value=(response, "unused")):
            self.assertIsNone(rp.download_resource_pkg())
        response = self.response(self.new)
        with (
            patch.object(rp, "request_download", return_value=(response, "unused")),
            patch.object(rp.time, "monotonic", side_effect=[0, 301]),
        ):
            self.assertIsNone(rp.download_resource_pkg())
        self.assertEqual(self.installed_version(), BASE)

    def test_smaller_compatible_ota_download_uses_fixed_release_url_and_reports_bytes(
        self,
    ):
        index = self.index()
        events = []
        with (
            patch.object(rp, "_fetch_resource_update_index", return_value=index),
            patch.object(
                rp,
                "request_download",
                return_value=(self.response(self.delta), "unused"),
            ) as download,
        ):
            self.assertEqual(
                rp.download_resource_pkg(
                    callback=lambda **values: events.append(values)
                ),
                self.delta,
            )
        url = download.call_args.args[2]
        self.assertEqual(
            url,
            f"https://github.com/ArkMowers/MowerResource/releases/download/{TARGET}/resource-ota_{BASE}_to_{TARGET}.zip",
        )
        self.assertEqual(events[-1]["current"], len(self.delta))
        self.assertIn("OTA", events[-1]["message"])

    def test_no_matching_base_or_larger_ota_selects_target_full_package(self):
        for unmatched in (True, False):
            index = self.index()
            if unmatched:
                index["ota"][0]["from"] = "v2026.08.22-0000000"
            else:
                index["ota"][0]["size"] = len(self.new) + 1
            with (
                patch.object(rp, "_fetch_resource_update_index", return_value=index),
                patch.object(
                    rp,
                    "request_download",
                    return_value=(self.response(self.new), "unused"),
                ) as download,
            ):
                self.assertEqual(rp.download_resource_pkg(), self.new)
            self.assertEqual(
                download.call_args.args[2],
                f"https://github.com/ArkMowers/MowerResource/releases/download/{TARGET}/resource.zip",
            )

    def test_bad_ota_download_falls_back_once_to_same_target_full(self):
        responses = [
            (self.response(b"broken"), "unused"),
            (self.response(self.new), "unused"),
        ]
        with (
            patch.object(rp, "_fetch_resource_update_index", return_value=self.index()),
            patch.object(rp, "request_download", side_effect=responses) as download,
        ):
            self.assertEqual(rp.download_resource_pkg(), self.new)
        self.assertEqual(download.call_count, 2)
        self.assertEqual(
            download.call_args.args[2],
            f"https://github.com/ArkMowers/MowerResource/releases/download/{TARGET}/resource.zip",
        )

    def test_bad_full_download_fails_without_partial_install(self):
        with (
            patch.object(rp, "_fetch_resource_update_index", return_value=self.index()),
            patch.object(
                rp,
                "request_download",
                side_effect=[
                    (self.response(b"broken"), "unused"),
                    (self.response(b"broken"), "unused"),
                ],
            ) as download,
        ):
            self.assertIsNone(rp.download_resource_pkg())
        self.assertEqual(download.call_count, 2)
        self.assertEqual(self.installed_version(), BASE)

    def test_checked_version_guards_unindexed_full_and_ota_publication(self):
        before = (self.overlay / "index.json").read_bytes()
        for data in (self.new, self.delta):
            job = ResourceUpdateJob()
            with patch.object(
                rp, "request_download", return_value=(self.response(data), "unused")
            ) as download:
                job.run(None, expected_version="v2026.08.24-ccccccc")
            download.assert_called_once()
            self.assertEqual(job.snapshot()["status"], "error")
            self.assertIn("重新检查", job.snapshot()["message"])
            self.assertEqual((self.overlay / "index.json").read_bytes(), before)
            self.assertEqual(self.installed_version(), BASE)

    def test_checked_version_guards_reconstructed_ota_fallback(self):
        rp.resource_pkg_path("ui/public/avatar/x.webp").write_bytes(b"FAIL")
        job = ResourceUpdateJob()
        with patch.object(
            rp,
            "download_resource_pkg",
            side_effect=[self.delta, resource_zip("v2026.08.25-ccccccc")],
        ) as download:
            job.run(None, expected_version=TARGET)
        self.assertEqual(download.call_count, 2)
        self.assertEqual(job.snapshot()["status"], "error")
        self.assertIn("重新检查", job.snapshot()["message"])
        self.assertEqual(self.installed_version(), BASE)

    def test_job_ota_reconstruction_failure_downloads_same_target_full(self):
        rp.resource_pkg_path("ui/public/avatar/x.webp").write_bytes(b"FAIL")
        job = ResourceUpdateJob()
        with patch.object(
            rp, "download_resource_pkg", side_effect=[self.delta, self.new]
        ) as download:
            job.run(None)
        self.assertEqual(job.snapshot()["status"], "success")
        self.assertEqual(download.call_count, 2)
        self.assertFalse(download.call_args.kwargs["prefer_ota"])
        self.assertIn(
            f"/{TARGET}/resource.zip", download.call_args.kwargs["asset"]["url"]
        )
        self.assert_target()

    def test_manual_ota_is_offline_and_wrong_base_never_downloads(self):
        with patch.object(
            rp,
            "request_download",
            side_effect=AssertionError("manual OTA must remain offline"),
        ):
            invalid = change_manifest(
                self.delta, lambda m: m.update({"from": "v2026.08.21-eeeeeee"})
            )
            self.assertFalse(manual_update.apply_manual_update(invalid)["ok"])
            result = manual_update.apply_manual_update(self.delta)
        self.assertTrue(result["ok"])
        self.assertFalse(result["restart_required"])
        self.assert_target()

    def test_failed_resource_cache_reload_rolls_back_index_after_ota(self):
        before = (self.overlay / "index.json").read_bytes()
        with patch.object(
            rp,
            "reload_resource_caches",
            side_effect=[RuntimeError("broken cache"), None],
        ):
            self.assertFalse(rp.install_resource_pkg(self.delta))
        self.assertEqual((self.overlay / "index.json").read_bytes(), before)
        self.assertEqual(self.installed_version(), BASE)

    def test_no_metadata_keeps_legacy_download_url(self):
        with patch.object(
            rp, "request_download", return_value=(self.response(self.new), "unused")
        ) as download:
            self.assertEqual(rp.download_resource_pkg(), self.new)
        self.assertEqual(download.call_args.args[2], rp.RESOURCE_ZIP_URL)


def test_metadata_reader_is_bounded_and_bad_format_is_ignored():
    for data in (b"x" * (65536 + 1), b"{}", b"not-json"):
        response = MagicMock()
        response.__enter__.return_value = response
        response.iter_content.return_value = [data]
        with patch.object(rp, "request_download", return_value=(response, "unused")):
            assert rp._fetch_resource_update_index() is None


def test_metadata_reader_accepts_valid_index_and_ignores_expired_stream():
    response = MagicMock()
    response.__enter__.return_value = response
    response.iter_content.return_value = [b'{"format": 1, "ota": []}']
    with patch.object(rp, "request_download", return_value=(response, "unused")):
        assert rp._fetch_resource_update_index() == {"format": 1, "ota": []}
    response.iter_content.return_value = [b'{"format": 1, "ota": []}']
    with (
        patch.object(rp, "request_download", return_value=(response, "unused")),
        patch.object(rp.time, "monotonic", side_effect=[0, 31]),
    ):
        assert rp._fetch_resource_update_index() is None
