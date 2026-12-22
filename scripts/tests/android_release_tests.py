"""Android application packaging and independent host release reuse."""

import io
import json
import lzma
import sys
import tarfile
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from importlib import metadata
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from scripts.check_android_package import check
from scripts.package_android import REQUIRED, package
from scripts.sync_android_release import REPO, append_download_link
from scripts.tests.requirements_sync_tests import parse_lock


def runtime_fixture(root):
    """Minimal structural fixture; CI separately builds/imports the actual ARM64 image."""
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as archive:
        archive.writestr(
            "usr/local/bin/python3.12", b"\x7fELF\x02\x01" + b"\0" * 12 + b"\xb7\0"
        )
        archive.writestr("usr/lib/os-release", "ID=debian")
        archive.writestr("etc/ssl/certs/ca-certificates.crt", "certificate")
        archive.writestr(
            ".symlinks.json", json.dumps({"usr/local/bin/python": "python3.12"})
        )
    output = root / "out/python-runtime.zip.xz"
    output.parent.mkdir(exist_ok=True)
    output.write_bytes(lzma.compress(payload.getvalue()))
    return output


class AndroidPackageTests(unittest.TestCase):
    def test_nightly_version_can_be_packaged_and_checked(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            version = "4.1.6-alpha.9.g40ac54e4"
            for name in REQUIRED:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("payload")
            (root / "arknights_mower/__init__.py").write_text(
                f'__version__ = "{version}"\n'
            )
            runtime_fixture(root)
            archive = package(root, root / "out", version, "a" * 40)
            check(archive, version, "a" * 40)

    def test_package_keeps_host_and_user_data_out(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name in (
                *REQUIRED,
                "arknights_mower/models/model.bin",
                "ui/src/pages/basement_skill/skill.json",
                "ui/src/pages/basement_skill/buffer.json",
                "mower_android/maa.py",
                "config/conf.yml",
                "arknights_mower/tests/example.py",
            ):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("payload")
            (root / "arknights_mower/__init__.py").write_text('__version__ = "4.2.0"\n')
            runtime_fixture(root)
            result = package(root, root / "out", "4.2.0", "a" * 40)
            with zipfile.ZipFile(result) as z:
                meta = json.loads(z.read("mower-android.json"))
                self.assertEqual(meta["runtime_api"], 1)
                self.assertEqual(meta["format"], 2)
                self.assertEqual(meta["min_apk"], 43)
                self.assertGreater(meta["runtime"]["unpacked_size"], 0)
                self.assertIn("python-runtime.zip.xz", z.namelist())
                self.assertEqual(meta["version"], "4.2.0")
                self.assertIn("mower/ui/dist/index.html", z.namelist())
                self.assertEqual(
                    z.read("mower/ui/dist/pages/basement_skill/buffer.json"), b"payload"
                )
                self.assertEqual(
                    z.read("mower/arknights_mower/data/building_skill.json"), b"payload"
                )
                self.assertFalse(
                    any(name.startswith("mower/ui/src/") for name in z.namelist())
                )
                self.assertEqual(z.read("mower/CHANGELOG.md"), b"payload")
                self.assertIn("mower/arknights_mower/models/model.bin", z.namelist())
                self.assertFalse(
                    any(
                        "mower_android" in name
                        or "/tests/" in name
                        or "/config/conf.yml" in name
                        for name in z.namelist()
                    )
                )
                self.assertEqual(
                    z.read("mower/arknights_mower/utils/git_revision"), b"a" * 40
                )
            with self.assertRaisesRegex(ValueError, "version does not match"):
                package(root, root / "out", "4.2.1", "a" * 40)
            (root / "ui/dist/index.html").unlink()
            with self.assertRaisesRegex(ValueError, "missing build input"):
                package(root, root / "out", "4.2.0", "a" * 40)

    def test_missing_runtime_cannot_silently_publish_a_thin_update(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name in REQUIRED:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("payload")
            (root / "arknights_mower/__init__.py").write_text('__version__ = "4.2.0"\n')
            with self.assertRaisesRegex(ValueError, "missing Python runtime"):
                package(root, root / "out", "4.2.0", "a" * 40)
            self.assertFalse((root / "out").exists())

    def test_missing_catalog_buffer_or_tiny_model_prevents_packaging(self):
        for missing in (
            "arknights_mower/data/building_skill.json",
            "ui/dist/pages/basement_skill/buffer.json",
            "arknights_mower/data/riic/operators.json",
            "arknights_mower/models/rapidocr/PP-OCRv6_det_tiny.onnx",
            "arknights_mower/models/rapidocr/PP-OCRv6_rec_tiny.onnx",
        ):
            with self.subTest(missing=missing), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                for name in REQUIRED:
                    target = root / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text("payload")
                (root / missing).unlink()
                with self.assertRaisesRegex(ValueError, "missing build input"):
                    package(root, root / "out", "4.2.0", "a" * 40)
                self.assertFalse((root / "out").exists())

    def test_empty_ota_buffer_or_operator_catalog_prevents_packaging(self):
        for name, content in (
            (name, content)
            for name in (
                "ui/dist/pages/basement_skill/buffer.json",
                "arknights_mower/data/riic/operators.json",
            )
            for content in ("", " \n")
        ):
            with (
                self.subTest(name=name, content=content),
                tempfile.TemporaryDirectory() as temp,
            ):
                root = Path(temp)
                for required in REQUIRED:
                    target = root / required
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text("payload")
                (root / name).write_text(content)
                with self.assertRaises(ValueError) as caught:
                    package(root, root / "out", "4.2.0", "a" * 40)
                self.assertEqual(str(caught.exception), f"empty build input: {name}")
                self.assertFalse((root / "out").exists())

    def test_missing_or_empty_changelog_cannot_publish_an_update(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name in REQUIRED:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("payload")
            (root / "arknights_mower/__init__.py").write_text('__version__ = "4.2.0"\n')
            changelog = root / "CHANGELOG.md"
            changelog.unlink()
            with self.assertRaisesRegex(ValueError, "missing build input: CHANGELOG"):
                package(root, root / "out", "4.2.0", "a" * 40)
            changelog.write_text(" \n\t")
            with self.assertRaisesRegex(ValueError, "empty build input: CHANGELOG"):
                package(root, root / "out", "4.2.0", "a" * 40)
            self.assertFalse((root / "out").exists())


class AndroidDownloadLinkTests(unittest.TestCase):
    def test_release_links_to_android_repository_without_creating_assets(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            body = root / "body.md"
            body.write_text("本期修复内容\n", encoding="utf-8")
            append_download_link(body)
            text = body.read_text(encoding="utf-8")
            self.assertTrue(text.startswith("本期修复内容\n"))
            self.assertIn(f"https://github.com/{REPO}/releases", text)
            self.assertIn("Mower 热更新包", text)
            self.assertIn("无需等待新 APK", text)
            self.assertIn("按发布标签选取 Mower 更新包", text)
            self.assertNotIn("定期检测", text)
            self.assertEqual(list(root.iterdir()), [body])
            append_download_link(body)
            self.assertEqual(body.read_text(encoding="utf-8"), text)


class AndroidRuntimeBuildTests(unittest.TestCase):
    def test_export_prunes_only_unused_ocr_models(self):
        from scripts.build_android_runtime import pack_rootfs

        site_packages = "usr/local/lib/python3.12/site-packages/"
        required = (
            "rapidocr/models/ch_ppocr_mobile_v2.0_cls_mobile.onnx",
            "ddddocr/common_det.onnx",
            "ddddocr/common_old.onnx",
        )
        unused = (
            "rapidocr/models/PP-OCRv6_det_small.onnx",
            "rapidocr/models/PP-OCRv6_rec_small.onnx",
            "ddddocr/common.onnx",
        )
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "rootfs.tar"
            with tarfile.open(source, "w") as image:
                for name in (*required, *unused):
                    member = tarfile.TarInfo(site_packages + name)
                    data = name.encode()
                    member.size = len(data)
                    image.addfile(member, io.BytesIO(data))

            output = root / "python-runtime.zip.xz"
            pack_rootfs(source, output)
            with (
                lzma.open(output) as compressed,
                zipfile.ZipFile(compressed) as archive,
            ):
                for name in required:
                    self.assertEqual(archive.read(site_packages + name), name.encode())
                for name in unused:
                    self.assertNotIn(site_packages + name, archive.namelist())

    def image_smoke_command(self):
        from scripts import build_android_runtime as builder

        with (
            patch.object(sys, "argv", ["build_android_runtime.py"]),
            patch.object(
                builder.subprocess,
                "run",
                side_effect=[None, RuntimeError("captured image smoke check")],
            ) as run,
            self.assertRaisesRegex(RuntimeError, "captured image smoke check"),
        ):
            builder.main()
        command = run.call_args.args[0]
        self.assertEqual(
            command[:5], ["docker", "run", "--rm", "--platform", "linux/arm64"]
        )
        self.assertEqual(command[-3:-1], ["python", "-c"])
        return command

    def test_image_smoke_checks_distribution_metadata_and_real_core_apis(self):
        import cv2

        from scripts import build_android_runtime as builder

        command = self.image_smoke_command()
        pinned = parse_lock(builder.ROOT / "requirements.txt")["opencv-python-headless"]
        modules = {
            name: Mock()
            for name in (
                "ssl",
                "onnxruntime",
                "rjieba",
                "yamlcore",
                "flask",
                "pyzbar",
                "pyzbar.pyzbar",
            )
        }
        modules.update(
            platform=SimpleNamespace(
                machine=lambda: "aarch64", python_version=lambda: "3.12"
            ),
            quickjs=SimpleNamespace(
                Context=lambda: SimpleNamespace(eval=lambda expression: 2)
            ),
        )
        good = ("opencv-python-headless", pinned)
        cases = [
            ([good], True),
            ([], False),
            ([("opencv-python", pinned)], False),
            ([good, ("opencv-python", pinned)], False),
            ([good, ("opencv-contrib-python-headless", pinned)], False),
            ([("opencv-python-headless", "0.0.0")], False),
        ]
        for installed, accepted in cases:
            distributions = [
                SimpleNamespace(metadata={"Name": name}, version=version)
                for name, version in installed
            ]
            with (
                self.subTest(installed=installed),
                patch.dict(sys.modules, modules),
                patch.object(metadata, "distributions", return_value=distributions),
                patch.object(cv2, "__version__", ".".join(pinned.split(".")[:3])),
                patch.object(cv2, "blur", wraps=cv2.blur) as blur,
                redirect_stdout(io.StringIO()),
            ):
                if accepted:
                    exec(command[-1], {})
                    blur.assert_called_once()
                else:
                    with self.assertRaises(AssertionError):
                        exec(command[-1], {})

        with (
            patch.dict(sys.modules, modules),
            patch.object(
                metadata,
                "distributions",
                return_value=[
                    SimpleNamespace(metadata={"Name": good[0]}, version=pinned)
                ],
            ),
            patch.object(cv2, "__version__", "0.0.0"),
            self.assertRaises(AssertionError),
        ):
            exec(command[-1], {})

    def test_exported_rootfs_reuses_the_image_smoke_check(self):
        from scripts import smoke_android_runtime as runtime_smoker

        with tempfile.TemporaryDirectory() as temporary:
            archive = runtime_fixture(Path(temporary))
            with (
                patch.object(runtime_smoker.os, "mknod", create=True),
                patch.object(runtime_smoker.os, "makedev", create=True, return_value=0),
                patch.object(runtime_smoker.os, "symlink"),
                patch.object(runtime_smoker.subprocess, "run") as run,
            ):
                runtime_smoker.smoke(archive)
            command = run.call_args.args[0]
            self.assertEqual(command[0], "chroot")
            self.assertEqual(command[-3:-1], ["/usr/local/bin/python", "-c"])
            self.assertEqual(command[-1], self.image_smoke_command()[-1])


if __name__ == "__main__":
    unittest.main()


class AndroidArchiveValidationTests(unittest.TestCase):
    def fixture(self, root, changes=None):
        for name in REQUIRED:
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("payload")
        (root / "arknights_mower/__init__.py").write_text('__version__ = "4.2.0"\n')
        runtime_fixture(root)
        original = package(root, root / "out", "4.2.0", "a" * 40)
        if not changes:
            return original
        edited = root / "edited.zip"
        with zipfile.ZipFile(original) as source, zipfile.ZipFile(edited, "w") as dest:
            files = {name: source.read(name) for name in source.namelist()}
            files.update(changes)
            for name, contents in files.items():
                dest.writestr(name, contents)
        return edited

    def test_real_package_passes_validation(self):
        with tempfile.TemporaryDirectory() as temp:
            check(self.fixture(Path(temp)), "4.2.0", "a" * 40)

    def test_bad_payload_cannot_be_published(self):
        cases = [
            {"mower/CHANGELOG.md": " "},
            {"mower/arknights_mower/data/building_skill.json": ""},
            {"mower/ui/dist/pages/basement_skill/buffer.json": ""},
            {"python-runtime.zip.xz": "corrupt"},
            {"mower/server.py": "def invalid("},
            {"mower/arknights_mower/utils/git_revision": "b" * 40},
            {"mower/arknights_mower/__init__.py": '__version__ = "4.2.1"'},
            {"mower/mower_android/host.py": "payload"},
            {"mower/ui/src/pages/basement_skill/skill.json": "{}"},
            {"../outside": "payload"},
            {"mower-android.json": "{}"},
        ]
        for changes in cases:
            with (
                self.subTest(changes=list(changes)),
                tempfile.TemporaryDirectory() as temp,
            ):
                archive = self.fixture(Path(temp), changes)
                with self.assertRaises((ValueError, SyntaxError, lzma.LZMAError)):
                    check(archive, "4.2.0", "a" * 40)
