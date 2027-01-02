"""Static contract tests for the shared release workflows."""

import ast
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from contextlib import redirect_stdout
from functools import partial
from http.server import HTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
BUILD_WORKFLOW_PATH = REPO_ROOT / ".github/workflows/release-build.yml"
PREPARE_WORKFLOW_PATH = REPO_ROOT / ".github/workflows/prepare-release.yml"
VERSION = "${{ needs.prepare.outputs.version }}"
TAG_NAME = "${{ needs.prepare.outputs.tag_name }}"
RELEASE_SHA = "${{ needs.prepare.outputs.release_sha }}"


def load_workflow(path: Path) -> dict:
    workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
    # PyYAML follows YAML 1.1 and parses the unquoted key `on` as True.
    workflow["on"] = workflow.pop(True, workflow.get("on"))
    return workflow


def find_step(job: dict, name: str) -> dict:
    return next(step for step in job["steps"] if step.get("name") == name)


def all_run_commands(workflow: dict) -> str:
    return "\n".join(
        step.get("run", "")
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
    )


class CrossPlatformReleaseWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = load_workflow(BUILD_WORKFLOW_PATH)
        cls.jobs = cls.workflow["jobs"]

    def test_workflow_name_covers_release_types(self):
        self.assertEqual(self.workflow["name"], "Release & Prerelease")

    def test_desktop_packages_load_recognition_models_before_upload(self):
        for platform, step, launcher in (
            ("windows", "Verify shared Windows project modules", "mower.exe"),
            ("linux", "Smoke check package", "smoke/mower/mower"),
            (
                "macos",
                "Smoke launch bundled entry points",
                "mower.app/Contents/MacOS/mower",
            ),
        ):
            with self.subTest(platform=platform):
                job = self.jobs[f"build-{platform}"]
                check = find_step(job, step)
                self.assertLess(
                    job["steps"].index(check),
                    job["steps"].index(find_step(job, "Upload artifact")),
                )
                self.assertTrue(
                    any(
                        launcher in line and "--check-recognition-models" in line
                        for line in check["run"].splitlines()
                    )
                )

    def test_android_packages_the_generated_release_changelog(self):
        job = self.jobs["build-android"]
        download = find_step(job, "Download release metadata")
        self.assertEqual(download["with"]["path"], "release-metadata")
        copy = find_step(job, "Overwrite changelog with generated")
        self.assertEqual(copy["run"], "cp release-metadata/CHANGELOG.md CHANGELOG.md")
        package = find_step(job, "Package Mower and Python without the Android host")
        self.assertLess(job["steps"].index(copy), job["steps"].index(package))

    def test_stable_alpha_tag_and_reusable_triggers(self):
        triggers = self.workflow["on"]
        self.assertEqual(
            triggers["push"],
            {
                "tags": [
                    "v[0-9]+.[0-9]+.[0-9]+",
                    "v[0-9]+.[0-9]+.[0-9]+-alpha.[0-9]+",
                ]
            },
        )
        self.assertEqual(
            triggers["workflow_call"]["inputs"]["tag_name"],
            {
                "description": "已由发布准备流程创建的合法发布 tag",
                "type": "string",
                "required": True,
            },
        )
        self.assertEqual(
            triggers["workflow_call"]["inputs"]["release_sha"],
            {
                "description": "发布 tag 必须指向的提交",
                "type": "string",
                "required": True,
            },
        )
        self.assertNotIn("workflow_dispatch", triggers)

    def test_permissions_are_minimal(self):
        self.assertEqual(self.workflow["permissions"], {"contents": "read"})
        self.assertEqual(
            self.jobs["prepare"]["permissions"],
            {"contents": "read", "pull-requests": "read"},
        )
        self.assertEqual(self.jobs["release"]["permissions"], {"contents": "write"})
        self.assertNotIn("actions", self.workflow["permissions"])
        self.assertNotIn("actions", self.jobs["release"]["permissions"])

    def test_metadata_generation_receives_the_pr_read_token(self):
        step = find_step(self.jobs["prepare"], "Generate release body and changelog")
        self.assertEqual(step["env"]["GITHUB_TOKEN"], "${{ github.token }}")
        self.assertIn('--repo "${GITHUB_REPOSITORY}"', step["run"])

    def test_all_build_jobs_exist_once(self):
        self.assertEqual(
            set(self.jobs),
            {
                "prepare",
                "validate-release",
                "validate-python",
                "validate-frontend",
                "build-windows",
                "build-linux",
                "build-macos",
                "build-android",
                "release",
            },
        )

    def test_release_waits_for_all_builds(self):
        release = self.jobs["release"]
        self.assertNotIn("if", release)
        self.assertEqual(
            set(release["needs"]),
            {"prepare", "build-windows", "build-linux", "build-macos", "build-android"},
        )

    def test_release_tag_is_tested_before_building(self):
        for name in ("validate-python", "validate-frontend"):
            validation = self.jobs[name]
            self.assertEqual(validation["needs"], "prepare")
            self.assertEqual(
                find_step(validation, "Checkout tested commit")["with"]["ref"],
                RELEASE_SHA,
            )
            self.assertIn(
                VERSION, find_step(validation, "Inject release version")["run"]
            )
        frontend_names = {
            step.get("name") for step in self.jobs["validate-frontend"]["steps"]
        }
        self.assertTrue(
            {
                "Check Python formatting and lint",
                "Check GitHub Actions workflows",
                "Run frontend regressions and build",
            }.issubset(frontend_names)
        )
        for job_name in (
            "build-windows",
            "build-linux",
            "build-macos",
            "build-android",
        ):
            self.assertEqual(
                set(self.jobs[job_name]["needs"]), {"prepare", "validate-release"}
            )

    def test_release_gate_rejects_failed_skipped_and_cancelled_groups(self):
        gate = self.jobs["validate-release"]
        self.assertEqual(set(gate["needs"]), {"validate-python", "validate-frontend"})
        self.assertEqual(gate["if"], "${{ always() }}")
        step = find_step(gate, "Require every release validation group to pass")
        self.assertEqual(
            step["env"],
            {
                "PYTHON_RESULT": "${{ needs.validate-python.result }}",
                "FRONTEND_RESULT": "${{ needs.validate-frontend.result }}",
            },
        )
        for python in ("success", "failure", "skipped", "cancelled", ""):
            for frontend in ("success", "failure", "skipped", "cancelled", ""):
                with self.subTest(python=python, frontend=frontend):
                    result = subprocess.run(
                        ["bash", "-e", "-c", step["run"]],
                        env={
                            **os.environ,
                            "PYTHON_RESULT": python,
                            "FRONTEND_RESULT": frontend,
                        },
                        check=False,
                    )
                    self.assertEqual(
                        result.returncode == 0,
                        python == frontend == "success",
                    )

    def test_release_shards_select_every_regression_once(self):
        job = self.jobs["validate-python"]
        self.assertFalse(job["strategy"]["fail-fast"])
        select = find_step(job, "Select Python regression files")
        self.assertEqual(select["env"], {"SHARD": "${{ matrix.shard }}"})
        expected = {
            path.relative_to(REPO_ROOT).as_posix()
            for directory in ("arknights_mower/tests", "scripts/tests")
            for path in (REPO_ROOT / directory).rglob("*.py")
            if path.name.endswith("_tests.py") or path.name.startswith("test_")
        }
        groups = []
        with tempfile.TemporaryDirectory() as directory:
            for shard in job["strategy"]["matrix"]["shard"]:
                # Run the workflow command; only substitute the local interpreter.
                command = select["run"].replace(
                    "./venv/bin/python", shlex.quote(sys.executable)
                )
                subprocess.run(
                    ["bash", "-e", "-c", command],
                    cwd=REPO_ROOT,
                    env={**os.environ, "SHARD": str(shard), "RUNNER_TEMP": directory},
                    capture_output=True,
                    text=True,
                    check=True,
                )
                group = (
                    (Path(directory) / "release-test-files.txt")
                    .read_text()
                    .splitlines()
                )
                self.assertTrue(group)
                groups.extend(group)
        self.assertEqual(set(groups), expected)
        self.assertEqual(len(groups), len(expected))

    def test_version_is_validated_and_controls_release_type(self):
        prepare = self.jobs["prepare"]
        self.assertEqual(
            prepare["outputs"],
            {
                "version": "${{ steps.meta.outputs.version }}",
                "tag_name": "${{ steps.meta.outputs.tag_name }}",
                "release_sha": "${{ steps.meta.outputs.release_sha }}",
                "prerelease": "${{ steps.meta.outputs.prerelease }}",
            },
        )
        resolve = find_step(prepare, "Resolve version")["run"]
        self.assertIn(r"^v[0-9]+\.[0-9]+\.[0-9]+(-alpha\.[0-9]+)?$", resolve)
        self.assertIn('git show-ref --verify --quiet "refs/tags/${tag_name}"', resolve)
        self.assertIn('"refs/tags/${tag_name}^{commit}"', resolve)
        self.assertIn('"${tag_sha}" != "${expected_sha}"', resolve)
        self.assertIn('echo "release_sha=${tag_sha}"', resolve)
        self.assertIn('if [[ "${version}" == *-alpha.* ]]', resolve)

        publish = find_step(self.jobs["release"], "Publish GitHub Release")
        self.assertFalse(publish["with"]["draft"])
        self.assertEqual(publish["with"]["tag_name"], TAG_NAME)
        self.assertEqual(
            publish["with"]["prerelease"],
            "${{ needs.prepare.outputs.prerelease == 'true' }}",
        )

    def test_reusable_call_prefers_explicit_inputs_over_inherited_event_context(self):
        resolve = find_step(self.jobs["prepare"], "Resolve version")["run"]
        self.assertIn('if [[ -n "${CALLED_TAG_NAME}" ]]; then', resolve)
        self.assertNotIn("GITHUB_EVENT_NAME", resolve)

    def test_every_job_checks_out_the_verified_commit(self):
        prepare_checkout = find_step(self.jobs["prepare"], "Checkout repository")
        self.assertEqual(
            prepare_checkout["with"]["ref"],
            "${{ inputs.tag_name || github.ref_name }}",
        )
        for job_name in (
            "build-windows",
            "build-linux",
            "build-macos",
            "build-android",
            "release",
        ):
            checkout = find_step(self.jobs[job_name], "Checkout repository")
            self.assertEqual(checkout["with"]["ref"], RELEASE_SHA)
        verify = find_step(
            self.jobs["release"], "Verify release tag still points to tested commit"
        )["run"]
        self.assertIn('"$actual_sha" != "$RELEASE_SHA"', verify)

    def test_runner_labels(self):
        self.assertEqual(self.jobs["build-windows"]["runs-on"], "windows-latest")
        self.assertEqual(
            self.jobs["build-linux"]["strategy"]["matrix"]["include"],
            [
                {"runner": "ubuntu-24.04", "arch": "x64"},
                {"runner": "ubuntu-24.04-arm", "arch": "arm64"},
            ],
        )
        self.assertEqual(
            self.jobs["build-macos"]["strategy"]["matrix"]["include"],
            [
                {"runner": "macos-15", "arch": "arm64", "macho": "arm64"},
            ],
        )

    def test_artifact_names_match_release_paths(self):
        expected = {
            "build-android": f"arknights-mower_{VERSION}_android_arm64",
            "build-windows": f"arknights-mower_{VERSION}_windows_x64",
            "build-linux": f"arknights-mower_{VERSION}_linux_${{{{ matrix.arch }}}}",
            "build-macos": f"arknights-mower_{VERSION}_macos_${{{{ matrix.arch }}}}",
        }
        for job_name, artifact in expected.items():
            upload = find_step(self.jobs[job_name], "Upload artifact")
            self.assertEqual(
                upload["with"]["name"], artifact, msg=f"{job_name} upload name"
            )
            self.assertIn(
                artifact, upload["with"]["path"], msg=f"{job_name} upload path"
            )

        release_download = find_step(self.jobs["release"], "Download build artifacts")
        self.assertEqual(
            release_download["with"],
            {
                "path": "release-assets",
                "pattern": "arknights-mower_*",
                "merge-multiple": True,
            },
        )

        publish = find_step(self.jobs["release"], "Publish GitHub Release")
        self.assertIn("release-assets/arknights-mower_*", publish["with"]["files"])
        self.assertIn("release-assets/SHA256SUMS", publish["with"]["files"])

    def test_android_dispatch_forwards_the_published_tag(self):
        step = find_step(self.jobs["release"], "Request Android APK packaging")
        self.assertEqual(step["env"]["RELEASE_TAG"], TAG_NAME)
        self.assertIn("event_type=mower-release", step["run"])
        self.assertIn('"client_payload[tag]=$RELEASE_TAG"', step["run"])
        notice = subprocess.check_output(
            ["bash", "-c", step["run"]],
            env={**os.environ, "GH_TOKEN": "", "RELEASE_TAG": "v4.1.6-alpha.17"},
            text=True,
        )
        self.assertNotIn("scheduled check", notice)
        self.assertIn("Resend mower-release with tag v4.1.6-alpha.17", notice)
        self.assertIn("mower_channel=beta", notice)

    def test_android_links_to_host_downloads_without_mirroring_binaries(self):
        commands = all_run_commands(self.workflow)
        self.assertNotIn("gradlew", commands)
        self.assertNotIn("assembleRelease", commands)
        step = find_step(self.jobs["release"], "Link Android APK downloads")
        self.assertIn("sync_android_release.py", step["run"])
        self.assertNotIn("env", step)
        files = find_step(self.jobs["release"], "Publish GitHub Release")["with"][
            "files"
        ]
        self.assertNotIn(".apk", files)
        self.assertNotIn("mower-maa-python", files)
        self.assertNotIn("MAAComponent", files)

    def test_sha256_manifest_step(self):
        manifest = find_step(self.jobs["release"], "Generate SHA-256 manifest")
        self.assertIn("sha256sum", manifest["run"])
        self.assertIn("SHA256SUMS", manifest["run"])

    def test_prepare_appends_signing_notes_without_download_list(self):
        append = find_step(self.jobs["prepare"], "Append signing notes to body")
        run = append["run"]
        self.assertNotIn("## 下载", run)
        self.assertNotIn("arknights-mower_", run)
        self.assertIn("SHA256SUMS", run)
        self.assertIn("SmartScreen", run)
        self.assertIn("macOS DMG", run)
        self.assertIn("ad-hoc", run)
        self.assertIn("notarize", run)

    def test_builds_share_version_injection(self):
        commands = {
            "build-windows": (
                f'python scripts/inject_version.py "{VERSION}" '
                "--system windows --arch x64"
            ),
            "build-linux": (
                f'python scripts/inject_version.py "{VERSION}" '
                '--system linux --arch "${{ matrix.arch }}"'
            ),
            "build-macos": (
                f'python scripts/inject_version.py "{VERSION}" '
                '--system macos --arch "${{ matrix.arch }}"'
            ),
            "build-android": f'python scripts/inject_version.py "{VERSION}"',
        }
        for job_name, command in commands.items():
            step = find_step(self.jobs[job_name], "Inject version from tag")
            self.assertEqual(step["run"], command, msg=f"{job_name} inject step")

    def test_windows_build_verifies_pe_arch_before_packaging(self):
        job = self.jobs["build-windows"]
        names = [step.get("name") for step in job["steps"]]
        build_index = names.index("Build with PyInstaller")
        pe_index = names.index("Verify PE architecture")
        package_index = names.index("Package into zip")
        self.assertLess(build_index, pe_index)
        self.assertLess(pe_index, package_index)
        self.assertIn("--arch x64", job["steps"][pe_index]["run"])

    def test_windows_zip_preserves_launcher_names_and_shared_archive(self):
        step = find_step(self.jobs["build-windows"], "Package into zip")
        source = step["run"].split("python - <<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
        files = ["mower.exe", "多开管理器.exe", "_internal/mower.pyz"]
        with tempfile.TemporaryDirectory() as directory:
            dist = Path(directory) / "dist"
            for name in files:
                file = dist / "mower" / name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(b"payload")
            subprocess.run(
                [sys.executable, "-c", source],
                cwd=directory,
                env={**os.environ, "VERSION": "1.0.0"},
                check=True,
            )
            with zipfile.ZipFile(
                dist / "arknights-mower_1.0.0_windows_x64.zip"
            ) as archive:
                self.assertCountEqual(
                    archive.namelist(), ["mower/" + name for name in files]
                )
                for entry in archive.infolist():
                    self.assertEqual(entry.compress_type, zipfile.ZIP_DEFLATED)
                    self.assertEqual((entry.external_attr >> 16) & 0o777, 0o644)
                    self.assertEqual(archive.read(entry), b"payload")

    def test_both_windows_desktop_executables_inherit_launcher_permissions(self):
        spec = ast.parse((REPO_ROOT / "webui_zip.spec").read_text("utf-8"))
        executables = {
            assignment.targets[0].id: {
                keyword.arg: ast.literal_eval(keyword.value)
                for keyword in assignment.value.keywords
                if keyword.arg in {"name", "uac_admin"}
            }
            for assignment in spec.body
            if isinstance(assignment, ast.Assign)
            and isinstance(assignment.value, ast.Call)
            and isinstance(assignment.value.func, ast.Name)
            and assignment.value.func.id == "EXE"
        }
        self.assertEqual(
            executables,
            {
                "mower_exe": {"name": "mower", "uac_admin": False},
                "manager_exe": {"name": "多开管理器", "uac_admin": False},
            },
        )

    def test_windows_release_checks_built_as_invoker_manifests(self):
        steps = self.jobs["build-windows"]["steps"]
        check = find_step(self.jobs["build-windows"], "Verify asInvoker manifests")
        self.assertLess(
            steps.index(
                find_step(self.jobs["build-windows"], "Build with PyInstaller")
            ),
            steps.index(check),
        )
        self.assertLess(
            steps.index(check),
            steps.index(find_step(self.jobs["build-windows"], "Package into zip")),
        )
        self.assertIn("asInvoker", check["run"])
        self.assertIn("多开管理器.exe", check["run"])
        self.assertIn("mower.exe", check["run"])

    def test_manifest_gate_rejects_elevation_ui_access_and_missing_execution_levels(
        self,
    ):
        step = find_step(self.jobs["build-windows"], "Verify asInvoker manifests")
        source = step["run"].split("python - <<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
        valid = b'<assembly xmlns="urn:schemas-microsoft-com:asm.v1"><trustInfo><requestedExecutionLevel level="asInvoker" uiAccess="false" /></trustInfo></assembly>'
        administrator = valid.replace(b"asInvoker", b"requireAdministrator")
        highest = valid.replace(b"asInvoker", b"highestAvailable")
        ui_access = valid.replace(b'uiAccess="false"', b'uiAccess="true"')
        for manifests, accepted in (
            ([valid, valid], True),
            ([administrator, valid], False),
            ([valid, administrator], False),
            ([highest, valid], False),
            ([valid, highest], False),
            ([ui_access, valid], False),
            ([valid, ui_access], False),
            ([valid, b"<assembly />"], False),
            ([valid, None], False),
        ):
            with self.subTest(manifests=manifests):
                executables = []
                for manifest in manifests:
                    language = SimpleNamespace(
                        data=SimpleNamespace(
                            struct=SimpleNamespace(
                                OffsetToData=0, Size=len(manifest or b"")
                            )
                        )
                    )
                    resource = SimpleNamespace(
                        id=1, directory=SimpleNamespace(entries=[language])
                    )
                    entry = SimpleNamespace(
                        id=24, directory=SimpleNamespace(entries=[resource])
                    )
                    executable = Mock(
                        DIRECTORY_ENTRY_RESOURCE=SimpleNamespace(
                            entries=[entry] if manifest else []
                        )
                    )
                    executable.get_data.return_value = manifest
                    context = Mock()
                    context.__enter__ = Mock(return_value=executable)
                    context.__exit__ = Mock(return_value=False)
                    executables.append(context)
                pe = Mock(side_effect=executables)
                module = SimpleNamespace(
                    PE=pe, DIRECTORY_ENTRY={"IMAGE_DIRECTORY_ENTRY_RESOURCE": 2}
                )
                with (
                    patch.dict(sys.modules, {"pefile": module}),
                    redirect_stdout(io.StringIO()),
                ):
                    if accepted:
                        exec(source, {})
                        self.assertEqual(pe.call_count, 2)
                    else:
                        with self.assertRaises(SystemExit):
                            exec(source, {})

    def test_builds_prune_opencv_between_install_and_pyinstaller(self):
        for job_name in (
            "build-windows",
            "build-linux",
            "build-macos",
        ):
            job = self.jobs[job_name]
            names = [step.get("name") for step in job["steps"]]
            install_index = names.index("Install Python dependencies")
            prune_index = names.index("Prune unused OpenCV assets")
            build_index = names.index("Build with PyInstaller")
            self.assertLess(install_index, prune_index, msg=f"{job_name} prune order")
            self.assertLess(prune_index, build_index, msg=f"{job_name} prune order")
            self.assertIn(
                "python -m pip check",
                job["steps"][install_index]["run"],
                msg=f"{job_name} dependency consistency",
            )
            self.assertEqual(
                job["steps"][prune_index]["run"],
                "python scripts/prune_opencv.py",
                msg=f"{job_name} prune step",
            )
        self.assertNotIn("fix_runtime_dlls", all_run_commands(self.workflow))

    def test_windows_installs_verified_upx_before_pyinstaller(self):
        self.assertEqual(self.workflow["env"]["UPX_VERSION"], "5.2.0")
        self.assertEqual(
            self.workflow["env"]["UPX_WINDOWS_SHA256"],
            "b471ebf1b7f20f4a89150264ed9a008a2a5bfd247f3c6d1184a75bb59ca08f5d",
        )
        job = self.jobs["build-windows"]
        names = [step.get("name") for step in job["steps"]]
        install_index = names.index("Install UPX")
        build_index = names.index("Build with PyInstaller")
        self.assertLess(install_index, build_index)
        install = job["steps"][install_index]["run"]
        self.assertIn("upx-$($env:UPX_VERSION)-win64.zip", install)
        self.assertIn("Get-FileHash", install)
        self.assertIn("$env:UPX_WINDOWS_SHA256", install)
        self.assertIn("$env:GITHUB_PATH", install)
        self.assertIn("& $upx.FullName --version", install)

    def test_windows_pe_check_uses_utf8_output(self):
        step = find_step(self.jobs["build-windows"], "Verify PE architecture")
        self.assertEqual(step["env"]["PYTHONUTF8"], "1")

    def test_macos_smoke_verifies_bundle_and_packages_dmg(self):
        job = self.jobs["build-macos"]
        names = [step.get("name") for step in job["steps"]]
        build = names.index("Build with PyInstaller")
        smoke = names.index("Smoke launch bundled entry points")
        verify = names.index("Verify app bundle after smoke launch")
        package = names.index("Package into DMG")
        upload = names.index("Upload artifact")
        self.assertLess(build, smoke)
        self.assertLess(smoke, verify)
        self.assertLess(verify, package)
        self.assertLess(package, upload)

        smoke_step = job["steps"][smoke]
        self.assertEqual(
            smoke_step["env"]["MOWER_DATA_DIR"],
            "${{ runner.temp }}/mower-smoke-data-${{ matrix.arch }}",
        )
        smoke_run = smoke_step["run"]
        self.assertIn('cwd="dist"', smoke_run)
        self.assertIn('f"./{executable}.app/Contents/MacOS/{executable}"', smoke_run)
        self.assertIn("Contents/Info.plist", smoke_run)
        self.assertIn('get("CFBundleExecutable") != executable', smoke_run)
        self.assertIn('smoke("manager", 30, require_ready=True)', smoke_run)
        self.assertIn('env["MOWER_SMOKE_READY_FILE"]', smoke_run)
        self.assertIn("not ready_file.is_file()", smoke_run)
        self.assertIn('smoke("mower", 20)', smoke_run)

        verify_run = job["steps"][verify]["run"]
        self.assertIn("check_macos_app.py", verify_run)
        self.assertIn("${{ matrix.macho }}", verify_run)
        self.assertIn("dist/mower.app", verify_run)
        self.assertIn("dist/manager.app", verify_run)
        self.assertNotIn("dist/mower/mower.app", verify_run)
        self.assertIn("config log screenshot tmp instances.json", verify_run)

        package_run = job["steps"][package]["run"]
        self.assertIn('apps="${dmg_root}/arknights_mower"', package_run)
        self.assertIn('ditto dist/manager.app "${apps}/manager.app"', package_run)
        self.assertIn('ditto dist/mower.app "${apps}/mower.app"', package_run)
        self.assertIn('ln -s /Applications "${dmg_root}/Applications"', package_run)
        self.assertIn(
            'ln -s arknights_mower/mower.app "${dmg_root}/mower.app"', package_run
        )
        hide = package_run.index('chflags -h hidden "${work}/mount/mower.app"')
        self.assertLess(package_run.index("hdiutil attach"), hide)
        self.assertLess(hide, package_run.index("hdiutil convert"))
        self.assertIn("hdiutil verify", package_run)

        upload_path = job["steps"][upload]["with"]["path"]
        self.assertEqual(
            upload_path,
            "dist/arknights-mower_${{ needs.prepare.outputs.version }}_macos_"
            "${{ matrix.arch }}.dmg",
        )

    def test_macos_keeps_zbar_system_dependency(self):
        job = self.jobs["build-macos"]
        install = find_step(job, "Install zbar system library")
        self.assertIn("brew install zbar", install["run"])

    def test_linux_smoke_checks_are_hard_failures(self):
        smoke_check = find_step(self.jobs["build-linux"], "Smoke check package")["run"]
        smoke_launch = find_step(self.jobs["build-linux"], "Smoke launch")["run"]

        self.assertRegex(
            smoke_check, r'x64\)\s+file smoke/mower/mower \| grep "x86-64" >/dev/null'
        )
        self.assertRegex(
            smoke_check,
            r'arm64\)\s+file smoke/mower/mower \| grep "aarch64" >/dev/null',
        )
        self.assertIn("test -s smoke/mower/_internal/mower.pyz", smoke_check)
        self.assertIn("smoke/mower/多开管理器 --repair-permissions --help", smoke_check)
        self.assertIn("smoke/mower/_internal/platform-tools/adb version", smoke_check)
        self.assertIn("check_ldd smoke/mower/_internal/platform-tools/adb", smoke_check)
        self.assertIn("ldd", smoke_check)
        self.assertIn('if [ "${missing}" -gt 0 ]', smoke_check)
        self.assertEqual(
            smoke_launch,
            "xvfb-run -a dbus-run-session -- python scripts/smoke_linux_desktop.py smoke/mower",
        )
        job = self.jobs["build-linux"]
        binding_step = find_step(job, "Prepare GTK bindings for the build interpreter")
        self.assertIn(
            "/usr/lib/python3/dist-packages/{gi,cairo,pygobject-*,pycairo-*}",
            binding_step["run"],
        )
        self.assertIn("import webview.platforms.gtk", binding_step["run"])
        self.assertLess(
            job["steps"].index(binding_step),
            job["steps"].index(find_step(job, "Build with PyInstaller")),
        )

    def test_linux_ldd_uses_packaged_library_directories(self):
        smoke_check = find_step(self.jobs["build-linux"], "Smoke check package")["run"]
        self.assertIn("package_library_path=", smoke_check)
        self.assertIn("find smoke/mower", smoke_check)
        self.assertIn("-printf '%h\\n'", smoke_check)
        self.assertIn(
            'LD_LIBRARY_PATH="${package_library_path}${LD_LIBRARY_PATH:+:${LD_LIBRARY_PATH}}"',
            smoke_check,
        )

    def test_linux_smoke_reports_unhandled_child_exceptions(self):
        from scripts.smoke_linux_desktop import check_child_stderr

        traceback = b"Traceback (most recent call last):\n"
        child_error = b"Process Process-2:\n" + traceback + b"ImportError: example\n"
        output = io.BytesIO()
        with self.assertRaisesRegex(RuntimeError, "child process failed"):
            check_child_stderr(io.BytesIO(child_error), output)
        self.assertEqual(output.getvalue(), child_error)

        warning = b"Optional desktop service unavailable\n" + traceback
        output = io.BytesIO()
        check_child_stderr(io.BytesIO(warning), output)
        self.assertEqual(output.getvalue(), warning)

    def test_linux_smoke_requires_ready_registration_visible_window_and_bundled_page(
        self,
    ):
        from scripts.smoke_linux_desktop import wait_for_desktop

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            bundle = root / "mower"
            index = bundle / "_internal/ui/dist/index.html"
            index.parent.mkdir(parents=True)
            index.write_bytes(b"release frontend")
            state = root / "state"
            registrations = state / "instances"
            registrations.mkdir(parents=True)
            process = Mock()
            process.poll.return_value = None
            with self.assertRaises(TimeoutError):
                wait_for_desktop(bundle, process, state, timeout=0.1)

            with (
                HTTPServer(
                    ("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=root)
                ) as server,
                patch("scripts.smoke_linux_desktop.subprocess.run") as window_search,
            ):
                record = {
                    "pid": os.getpid(),
                    "kind": "instance",
                    "root": str(bundle),
                    "ready": True,
                    "port": server.server_port,
                }
                (registrations / "running.json").write_text(json.dumps(record))
                thread = threading.Thread(target=server.serve_forever)
                thread.start()
                try:
                    page = root / "index.html"
                    page.write_bytes(index.read_bytes())
                    window_search.return_value.returncode = 1
                    with self.assertRaises(TimeoutError):
                        wait_for_desktop(bundle, process, state, timeout=0.1)
                    self.assertEqual(
                        window_search.call_args.args[0],
                        [
                            "xdotool",
                            "search",
                            "--onlyvisible",
                            "--name",
                            f"^arknights-mower .+ - mower@{server.server_port}$",
                        ],
                    )
                    window_search.return_value.returncode = 0
                    page.write_bytes(b"unexpected page")
                    with self.assertRaises(TimeoutError):
                        wait_for_desktop(bundle, process, state, timeout=0.1)
                    page.write_bytes(index.read_bytes())
                    wait_for_desktop(bundle, process, state, timeout=2)
                finally:
                    server.shutdown()
                    thread.join(timeout=2)

    def test_pyinstaller_is_pinned_and_shared_workflow_never_pushes(self):
        self.assertEqual(self.workflow["env"]["PYINSTALLER_VERSION"], "6.22.2")
        run_commands = all_run_commands(self.workflow)
        self.assertNotIn("git push", run_commands)
        self.assertNotIn("refs/heads/", run_commands)

    def test_no_signature_secrets(self):
        for job in self.jobs.values():
            self.assertNotIn("secrets", job)
        self.assertNotIn("secrets", self.workflow.get("env", {}))


class PrepareReleaseWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = load_workflow(PREPARE_WORKFLOW_PATH)
        cls.jobs = cls.workflow["jobs"]

    def test_manual_entry_accepts_only_version(self):
        triggers = self.workflow["on"]
        self.assertEqual(
            triggers,
            {
                "workflow_dispatch": {
                    "inputs": {
                        "version": {
                            "description": "发布版本（vX.Y.Z 或 vX.Y.Z-alpha.N）",
                            "type": "string",
                            "required": True,
                        }
                    }
                }
            },
        )

    def test_prepare_and_reusable_jobs_have_explicit_permissions(self):
        self.assertEqual(self.workflow["permissions"], {})
        self.assertEqual(
            self.jobs["prepare"]["permissions"],
            {"contents": "write", "pull-requests": "read"},
        )
        self.assertEqual(
            self.jobs["build-release"]["permissions"],
            {"contents": "write", "pull-requests": "read"},
        )

    def test_selected_dispatch_branch_is_the_only_branch_target(self):
        prepare = self.jobs["prepare"]
        validate = find_step(prepare, "Validate release request")
        self.assertEqual(validate["env"]["TARGET_BRANCH"], "${{ github.ref_name }}")
        self.assertEqual(validate["env"]["TARGET_REF_TYPE"], "${{ github.ref_type }}")
        self.assertIn(
            r"^v[0-9]+\.[0-9]+\.[0-9]+(-alpha\.[0-9]+)?$",
            validate["run"],
        )
        self.assertIn('"${TARGET_REF_TYPE}" != "branch"', validate["run"])

        checkout = find_step(prepare, "Checkout selected branch")
        self.assertEqual(checkout["with"]["ref"], "${{ github.ref_name }}")
        publish = find_step(prepare, "Commit selected branch and create tag")["run"]
        self.assertIn(
            '"HEAD:refs/heads/${TARGET_BRANCH}"',
            publish,
        )
        self.assertNotIn("refs/heads/alpha", publish)

    def test_write_is_limited_to_current_repository_origin(self):
        verify = find_step(
            self.jobs["prepare"], "Verify current repository and release target"
        )["run"]
        self.assertIn(
            'expected_remote="${GITHUB_SERVER_URL}/${GITHUB_REPOSITORY}"',
            verify,
        )
        self.assertIn("git remote get-url origin", verify)

        commands = all_run_commands(self.workflow)
        self.assertEqual(commands.count("git push"), 1)
        self.assertIn("git push --atomic origin", commands)
        self.assertIn('"refs/tags/${RELEASE_TAG}"', commands)
        self.assertNotIn("upstream", commands)
        self.assertNotIn("--force", commands)

    def test_version_and_changelog_are_updated_before_commit(self):
        prepare = self.jobs["prepare"]
        names = [step.get("name") for step in prepare["steps"]]
        update_index = names.index("Update version and changelog")
        publish_index = names.index("Commit selected branch and create tag")
        self.assertLess(update_index, publish_index)

        update = prepare["steps"][update_index]["run"]
        self.assertIn('python scripts/inject_version.py "${RELEASE_TAG#v}"', update)
        self.assertIn("scripts/changelog_generator.py", update)
        self.assertIn("--prepend-to CHANGELOG.md", update)

        publish = prepare["steps"][publish_index]["run"]
        self.assertIn("git add -- CHANGELOG.md arknights_mower/__init__.py", publish)
        self.assertIn('git tag -a "${RELEASE_TAG}"', publish)

    def test_release_commit_message_matches_release_type(self):
        publish = find_step(
            self.jobs["prepare"], "Commit selected branch and create tag"
        )["run"]
        self.assertIn('if [[ "${RELEASE_TAG}" == *-alpha.* ]]; then', publish)
        self.assertIn('release_kind="prerelease"', publish)
        self.assertIn('release_kind="release"', publish)
        self.assertIn(
            'git commit -m "build(release): prepare ${release_kind} ${RELEASE_TAG}"',
            publish,
        )
        self.assertNotIn("准备", publish)

    def test_tag_creation_explicitly_calls_shared_build(self):
        caller = self.jobs["build-release"]
        self.assertEqual(caller["needs"], "prepare")
        self.assertEqual(caller["uses"], "./.github/workflows/release-build.yml")
        self.assertEqual(
            caller["with"]["tag_name"],
            "${{ needs.prepare.outputs.tag_name }}",
        )
        self.assertEqual(
            caller["with"]["release_sha"],
            "${{ needs.prepare.outputs.release_sha }}",
        )
        self.assertEqual(
            self.jobs["prepare"]["outputs"],
            {
                "tag_name": "${{ steps.publish.outputs.tag_name }}",
                "release_sha": "${{ steps.publish.outputs.release_sha }}",
            },
        )


if __name__ == "__main__":
    unittest.main()


class UpdateCompatibilityScopeTests(unittest.TestCase):
    def test_scheduler_entry_and_modules_trigger_compatibility_checks(self):
        workflow = load_workflow(
            REPO_ROOT / ".github/workflows/format-check-and-test.yml"
        )
        steps = workflow["jobs"]["changes"]["steps"]
        scope = next(step for step in steps if step.get("id") == "filter")
        paths = yaml.safe_load(scope["with"]["filters"])["update"]
        self.assertIn("arknights_mower/solvers/base_schedule.py", paths)
        self.assertIn("arknights_mower/solvers/base_scheduler/**", paths)

    def test_macos_check_keeps_its_name_and_uses_the_release_arm64_runner(self):
        desktop = load_workflow(
            REPO_ROOT / ".github/workflows/format-check-and-test.yml"
        )["jobs"]["update-compatibility"]
        release = load_workflow(BUILD_WORKFLOW_PATH)["jobs"]["build-macos"]
        arm64 = next(
            row
            for row in release["strategy"]["matrix"]["include"]
            if row["arch"] == "arm64"
        )
        matrix = desktop["strategy"]["matrix"]
        self.assertEqual(desktop["name"], "Update compatibility (${{ matrix.os }})")
        self.assertCountEqual(
            matrix["os"], ["windows-latest", "macos-latest", "ubuntu-latest"]
        )
        self.assertEqual(
            matrix["include"], [{"os": "macos-latest", "runner": arm64["runner"]}]
        )
        self.assertEqual(desktop["runs-on"], "${{ matrix.runner || matrix.os }}")

    def test_native_ci_checks_dependencies_and_opencv_after_installation(self):
        jobs = load_workflow(REPO_ROOT / ".github/workflows/format-check-and-test.yml")[
            "jobs"
        ]
        for name in (
            "python-tests",
            "recognition-equivalence",
            "update-compatibility",
            "android-compatibility",
        ):
            with self.subTest(job=name):
                commands = "\n".join(
                    step.get("run", "") for step in jobs[name]["steps"]
                )
                self.assertLess(
                    commands.index("-r requirements"), commands.index("-m pip check")
                )
                self.assertLess(
                    commands.index("-m pip check"),
                    commands.index("scripts/prune_opencv.py"),
                )

    def test_four_platforms_share_trigger_and_keep_manual_failure_fallback(self):
        jobs = load_workflow(REPO_ROOT / ".github/workflows/format-check-and-test.yml")[
            "jobs"
        ]
        desktop = jobs["update-compatibility"]["if"]
        self.assertEqual(jobs["android-compatibility"]["if"], desktop)
        self.assertIn("outputs.update != 'false'", desktop)
        self.assertNotIn("outputs.frontend", desktop)
        self.assertEqual(jobs["android-compatibility"]["runs-on"], "ubuntu-24.04-arm")
