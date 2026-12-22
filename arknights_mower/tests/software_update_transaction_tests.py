"""Local end-to-end source transactions with Git, venv, pip and npm.

No dependencies are downloaded: the fixture contains a stdlib launcher and
two locally generated test wheels. Git's origin is a temporary local directory.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from arknights_mower.utils import update_runtime as runtime
from arknights_mower.utils.software_update_worker import Worker


@unittest.skipUnless(
    shutil.which("git") and shutil.which("npm"), "requires Git and npm"
)
class SourceTransactionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        temporary = tempfile.TemporaryDirectory(prefix="mower-transaction-pip-")
        cls.addClassCleanup(temporary.cleanup)
        template = Path(temporary.name)
        base_python = getattr(sys, "_base_executable", sys.executable)
        subprocess.run(
            [base_python, "-m", "venv", str(template)],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=60,
        )
        python = template / (
            "Scripts/python.exe" if sys.platform == "win32" else "bin/python"
        )
        packages = Path(
            subprocess.check_output(
                [
                    python,
                    "-c",
                    "import sysconfig; print(sysconfig.get_path('purelib'))",
                ],
                text=True,
                encoding="utf-8",
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                timeout=10,
            ).strip()
        )
        cls.pip_files = [packages / "pip", *packages.glob("pip-*.dist-info")]

    def wait_for_ready_instances(self, state):
        deadline = time.monotonic() + 10
        while True:
            records = runtime.instances(state)
            if len(records) == 3 and all(record.get("ready") for record in records):
                return records
            if time.monotonic() >= deadline:
                self.fail(f"three fixture instances did not become ready: {records}")
            time.sleep(0.05)

    def transaction(
        self,
        fail_build=False,
        local_changes=None,
        downgrade=False,
        external=False,
        uv=None,
        no_pip=False,
        cancel_build=False,
        unchanged=False,
        fail_install=False,
        selected_source=False,
        rolling=False,
    ):
        with tempfile.TemporaryDirectory(prefix="mower-transaction-中文 ") as temporary:
            directory = Path(temporary)
            root, state = directory / "install", directory / "state"
            root.mkdir()
            git = shutil.which("git")
            base_python = getattr(sys, "_base_executable", sys.executable)

            # git emits UTF-8, but on Windows a Python subprocess prints in the
            # console codepage (GBK). Force child Python to UTF-8 so a single
            # encoding decodes both; this is a no-op on POSIX.
            child_env = {**os.environ, "PYTHONIOENCODING": "utf-8"}

            def command(*args, cwd=root):
                return subprocess.check_output(
                    list(map(str, args)),
                    cwd=cwd,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    env=child_env,
                ).strip()

            command(git, "init", "-b", "main")
            command(git, "config", "user.name", "Local update test")
            command(git, "config", "user.email", "mower-test@example.invalid")
            command(git, "config", "core.hooksPath", str(directory / "no-hooks"))
            (root / ".gitignore").write_text(
                ".venv/\nui/node_modules/\nui/dist/\n__pycache__/\n"
            )
            wheels = {}
            for number, version in (("1.0", "old"), ("2.0", "new")):
                wheel = directory / f"mower_update_fixture-{number}-py3-none-any.whl"
                metadata = f"mower_update_fixture-{number}.dist-info"
                files = {
                    "mower_update_fixture.py": f"VERSION = {version!r}\n"
                    + "#" * int(float(number)),
                    f"{metadata}/METADATA": f"Metadata-Version: 2.1\nName: mower-update-fixture\nVersion: {number}\n",
                    f"{metadata}/WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
                }
                files[f"{metadata}/RECORD"] = "".join(
                    f"{name},,\n" for name in [*files, f"{metadata}/RECORD"]
                )
                with zipfile.ZipFile(wheel, "w") as archive:
                    for name, content in files.items():
                        archive.writestr(name, content)
                wheels[version] = wheel
            (root / "requirements.in").write_text(
                "mower-update-fixture==1.0\n"
                if unchanged
                else "--no-index\n" + wheels["old"].as_uri() + "\n"
            )
            shutil.copy2(runtime.__file__, root / "update_runtime.py")
            (root / "arknights_mower/utils").mkdir(parents=True)
            shutil.copy2(
                runtime.__file__, root / "arknights_mower/utils/update_runtime.py"
            )
            (root / "webview_ui.py").write_text(
                "import os, sys, time\nfrom pathlib import Path\nimport update_runtime as r\n"
                f"r.state_dir = lambda: Path({str(state)!r})\n"
                f"r.installation_root = lambda: Path({str(root)!r})\n"
                "registration = r.RuntimeRegistration('instance', space=sys.argv[1], name=sys.argv[2], port=int(os.environ['MOWER_RESTART_PORT']), running=lambda: os.environ['MOWER_RESUME_RUN']=='1')\n"
                "registration.running_trade_order = lambda: (r.state_dir() / sys.argv[1]).is_file() and not os.getenv('MOWER_ROLLING_JOB')\n"
                "registration.record['resumed'] = r.rolling_tasks_allowed()\n"
                "registration.record.update(ready=True, fixture_version=Path('version.txt').read_text(), fixture_prefix=sys.prefix, fixture_dependency=__import__('mower_update_fixture').VERSION)\nregistration.publish()\n"
                "while not registration.shutdown_requested(): time.sleep(.05)\nregistration.close()\n",
                encoding="utf-8",
            )
            (root / "version.txt").write_text("old")
            ui = root / "ui"
            ui.mkdir()
            (ui / "package.json").write_text(
                json.dumps(
                    {
                        "name": "mower-update-fixture",
                        "version": "1.0.0",
                        "private": True,
                        "scripts": {"build": "node build.cjs"},
                    }
                )
            )
            build_script = "const fs = require('fs'); fs.mkdirSync('dist', {recursive:true}); fs.writeFileSync('dist/index.html','new');"
            (ui / "build.cjs").write_text(build_script)
            lockfile = {
                "name": "mower-update-fixture",
                "version": "1.0.0",
                "lockfileVersion": 3,
                "packages": {"": {"name": "mower-update-fixture", "version": "1.0.0"}},
            }
            (ui / "package-lock.json").write_text(json.dumps(lockfile))
            command(git, "add", ".")
            command(git, "commit", "-m", "old version")
            old_commit = command(git, "rev-parse", "HEAD")
            (root / "version.txt").write_text("new")
            if not unchanged:
                (root / "requirements.in").write_text(
                    "--no-index\n" + wheels["new"].as_uri() + "\n"
                )
            (root / "new-target.txt").write_text("upstream file")
            if cancel_build:
                (ui / "build.cjs").write_text(
                    "setTimeout(() => process.exit(0), 90000)"
                )
            if fail_build:
                (ui / "build.cjs").write_text("process.exit(2)")
            command(git, "add", ".")
            command(git, "commit", "-m", "new version")
            new_commit = command(git, "rev-parse", "HEAD")
            command(git, "init", "--bare", str(directory / "origin.git"))
            command(git, "remote", "add", "origin", str(directory / "origin.git"))
            command(git, "push", "origin", "HEAD:refs/heads/alpha")
            target_commit, initial_commit = (
                (old_commit, new_commit) if downgrade else (new_commit, old_commit)
            )
            target_version, initial_version = (
                ("old", "new") if downgrade else ("new", "old")
            )
            command(git, "switch", "-c", "original", initial_commit)
            if local_changes == "metadata":
                lockfile["packages"][""]["peer"] = True
                (ui / "package-lock.json").write_text(json.dumps(lockfile, indent=2))
            elif local_changes == "force":
                (root / "version.txt").write_text("local modification")
                command(git, "add", "version.txt")
                (ui / "package-lock.json").write_text("invalid local lockfile")
                (root / "new-target.txt").write_text("conflicting untracked file")
                (root / "local-note.txt").write_text("unrelated untracked file")
            environment = directory / "external python" if external else root / ".venv"
            command(
                base_python,
                "-m",
                "venv",
                "--without-pip",
                str(environment),
            )
            python = environment / (
                "Scripts/python.exe" if sys.platform == "win32" else "bin/python"
            )
            (environment / "old-marker").write_text("original environment")
            packages = Path(
                command(
                    python,
                    "-c",
                    "import sysconfig; print(sysconfig.get_path('purelib'))",
                )
            )
            if not (uv or no_pip or unchanged):
                # Only pip's relocatable package files are shared; interpreters,
                # launchers, configuration and application dependencies stay local.
                for source in self.pip_files:
                    shutil.copytree(source, packages / source.name)
            with zipfile.ZipFile(wheels[initial_version]) as archive:
                archive.extractall(packages)
            (ui / "dist").mkdir()
            (ui / "dist/index.html").write_text("old")
            initial_file_version = (root / "version.txt").read_text()
            local_lockfile = (ui / "package-lock.json").read_bytes()
            original = []
            replacements = []
            try:
                if rolling:
                    state.mkdir()
                    for space in ("data1", "data2"):
                        (state / space).touch()
                for index in range(3):
                    env = runtime.launch_environment(
                        {"port": 58300 + index, "running": rolling or index != 1}
                    )
                    process = subprocess.Popen(
                        [
                            str(python),
                            str(root / "webview_ui.py"),
                            f"data{index}",
                            f"local{index}",
                        ],
                        cwd=root,
                        env=env,
                    )
                    original.append(process)
                    threading.Thread(target=process.wait, daemon=True).start()
                records = self.wait_for_ready_instances(state)
                # On Windows a venv python.exe can be a launcher that re-execs
                # the real interpreter, so Popen.pid differs from the registered
                # os.getpid(). Compare registered pids, not Popen pids.
                original_pids = {r["pid"] for r in records}
                work = directory / "job"
                job = {
                    "id": "transaction",
                    "root": str(root),
                    "state_dir": str(state),
                    "deployment": "source",
                    "data_root": str(directory),
                    "python_prefix": str(environment),
                    "version": "alpha@" + target_commit[:7],
                    "background": True,
                    "force": local_changes == "force",
                    "git": git,
                    "npm": shutil.which("npm"),
                    "python": str(python),
                    "base_python": base_python,
                    "original_python": str(python),
                    "in_place_environment": external,
                    "venv_dir": str(environment),
                    "uv": uv,
                    "pip_available": not no_pip and not uv,
                    "commit": target_commit,
                    "ref": target_commit if downgrade else "refs/heads/alpha",
                    "operation": "source-version" if downgrade else "update",
                }
                if selected_source:
                    # The PR forked before the latest target-branch change.
                    # No GitHub-generated merge ref is available.
                    remote = directory / "origin.git"
                    head = command(
                        git,
                        "-c",
                        "user.name=Fixture",
                        "-c",
                        "user.email=fixture@example.invalid",
                        "-c",
                        "commit.gpgsign=false",
                        "commit-tree",
                        initial_commit + "^{tree}",
                        "-p",
                        initial_commit,
                        "-m",
                        "PR head",
                        cwd=remote,
                    )
                    base = target_commit
                    command(git, "update-ref", "refs/pull/7/head", head, cwd=remote)
                    command(
                        git,
                        "remote",
                        "set-url",
                        "origin",
                        str(directory / "unavailable-origin"),
                    )
                    job.update(
                        source_url=remote.as_uri(),
                        ref="refs/pull/7/head",
                        source_branch="alpha",
                        operation="source-pr",
                        source_pr=7,
                        base_commit=base,
                        head_commit=head,
                        commit=head,
                    )
                runtime.write_json(work / "job.json", job)
                worker = Worker(work / "job.json")
                run_command = worker.run_command

                def run_without_lfs(args, **kwargs):
                    self.assertNotIn(
                        "lfs", args, "ordinary source updates must not require Git LFS"
                    )
                    if "ensurepip" in args:
                        self.assertTrue(
                            all(process.poll() is None for process in original)
                        )
                    preparing = not any(
                        (state / "active" / name).exists()
                        for name in ("installing.json", "rolling.json")
                    )
                    if preparing:
                        self.assertTrue(
                            all(process.poll() is None for process in original)
                        )
                    if unchanged:
                        self.assertNotIn(
                            "pip",
                            args,
                            "unchanged requirements must reuse the environment",
                        )
                        self.assertNotIn("venv", args)
                    if cancel_build and "build" in args:
                        from arknights_mower.utils.software_update_progress import (
                            cancel_update,
                        )

                        threading.Timer(
                            0.3, lambda: cancel_update(state, "transaction")
                        ).start()
                    result = run_command(args, **kwargs)
                    if fail_install and "install" in args and not preparing:
                        raise RuntimeError(
                            "fixture failure after dependency installation"
                        )
                    return result

                worker.run_command = run_without_lfs
                worker.env.update(
                    PIP_DISABLE_PIP_VERSION_CHECK="1",
                    npm_config_offline="true",
                    npm_config_audit="false",
                    npm_config_fund="false",
                )
                early = {}
                if rolling:
                    roll = worker.roll_released

                    def release_next(applications, deadline):
                        roll(applications, deadline)
                        current = {
                            r["space"]: r
                            for r in runtime.instances(state)
                            if r.get("ready") and r.get("rolling_job")
                        }
                        if time.monotonic() - started > 90:
                            raise TimeoutError("rolling test timed out")
                        for i, space in enumerate(("data0", "data1")):
                            if space not in current or space in early:
                                continue
                            row = current[space]
                            self.assertTrue(row["resumed"])
                            self.assertEqual(row["fixture_version"], "new")
                            self.assertEqual((root / "version.txt").read_text(), "old")
                            self.assertIsNone(original[i + 1].poll())
                            early[space] = row["pid"]
                            (state / f"data{i + 1}").unlink()

                    worker.roll_released = release_next
                    started = time.monotonic()
                worker.execute()
                replacements = (
                    worker.new_processes
                    + worker.recovery_processes
                    + worker.rolling_processes
                )
                records = sorted(
                    self.wait_for_ready_instances(state), key=lambda row: row["name"]
                )
                self.assertEqual(len(records), 3)
                self.assertEqual(
                    [row["running"] for row in records], [True, rolling, True]
                )
                status = runtime.read_json(state / "status.json")
                if fail_build or cancel_build or fail_install:
                    self.assertEqual(
                        status["status"], "cancelled" if cancel_build else "failed"
                    )
                    self.assertEqual(command(git, "rev-parse", "HEAD"), initial_commit)
                    self.assertEqual(
                        command(git, "branch", "--show-current"), "original"
                    )
                    self.assertEqual((ui / "dist/index.html").read_text(), "old")
                    self.assertTrue((environment / "old-marker").exists())
                    self.assertTrue(
                        all(
                            row["fixture_version"]
                            == (
                                initial_file_version
                                if fail_build or cancel_build
                                else initial_version
                            )
                            for row in records
                        )
                    )
                else:
                    self.assertEqual(status["status"], "succeeded")
                    self.assertTrue(worker.verified_restart)
                    self.assertFalse(
                        any(backup.exists() for _, backup in worker.backups)
                    )
                    self.assertEqual(
                        command(git, "rev-parse", "HEAD"),
                        worker.job["commit"] if selected_source else target_commit,
                    )
                    if selected_source:
                        self.assertEqual(
                            command(git, "show", "-s", "--format=%P", "HEAD").split(),
                            [base, head],
                        )
                    self.assertEqual((ui / "dist/index.html").read_text(), "new")
                    self.assertTrue(
                        all(row["fixture_version"] == target_version for row in records)
                    )
                if rolling:
                    self.assertEqual(set(early), {"data0", "data1"})
                    if not fail_install:
                        self.assertEqual(len(worker.rolling_processes), 3)
                        for row in records:
                            self.assertTrue(row["resumed"])
                            self.assertEqual(
                                row["pid"], early.get(row["space"], row["pid"])
                            )
                            self.assertEqual(row["root"], str(root))
                            self.assertEqual(
                                Path(row["cwd"]).resolve(),
                                worker.rolling_root.resolve(),
                            )
                        self.assertTrue(
                            (worker.rolling_root / "ui/dist/index.html").exists()
                        )
                    else:
                        self.assertFalse((work / "rolling").exists())
                if external or unchanged:
                    self.assertTrue((environment / "old-marker").exists())
                    self.assertTrue(
                        all(
                            Path(row["fixture_prefix"]).resolve()
                            == environment.resolve()
                            for row in records
                        )
                    )
                    self.assertFalse((work / "runtime-0.backup/old-marker").exists())
                self.assertTrue(
                    all(
                        row["fixture_dependency"]
                        == (
                            initial_version
                            if fail_build or cancel_build or fail_install or unchanged
                            else target_version
                        )
                        for row in records
                    )
                )
                self.assertFalse((state / "active").exists())
                self.assertFalse(worker.source_stage.exists())
                if fail_build or cancel_build:
                    self.assertEqual({row["pid"] for row in records}, original_pids)
                    self.assertFalse(worker.stopped)
                if local_changes:
                    self.assertEqual(
                        (ui / "package-lock.json").read_bytes(),
                        local_lockfile
                        if fail_build or cancel_build
                        else subprocess.check_output(
                            [git, "show", "HEAD:ui/package-lock.json"], cwd=root
                        ),
                    )
                    self.assertFalse((work / "local-files").exists())
                    self.assertFalse(command(git, "stash", "list"))
                if local_changes == "force":
                    self.assertEqual(
                        (root / "local-note.txt").read_text(),
                        "unrelated untracked file",
                    )
                    if not fail_build and not cancel_build and not fail_install:
                        self.assertEqual(
                            (root / "new-target.txt").read_text(), "upstream file"
                        )
            finally:
                for record in runtime.instances(state):
                    runtime.write_json(state / "shutdown" / f"{record['id']}.json", {})
                for process in original + replacements:
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.terminate()
                        process.wait(timeout=5)
                deadline = time.monotonic() + 5
                while runtime.instances(state) and time.monotonic() < deadline:
                    time.sleep(0.05)

    def test_rolling_restart_resumes_each_instance_before_the_next_order_ends(self):
        self.transaction(rolling=True)

    def test_rolling_restart_reuses_unchanged_environment(self):
        self.transaction(rolling=True, unchanged=True)

    def test_rolling_restart_recovers_original_instances_on_install_failure(self):
        self.transaction(rolling=True, fail_install=True)

    def test_selected_pr_source_restores_three_instances_without_using_origin(self):
        self.transaction(selected_source=True)

    def test_build_failure_rolls_back_code_environment_and_ui(self):
        self.transaction(fail_build=True)

    def test_npm_metadata_update_restores_all_instances_without_backup(self):
        self.transaction(local_changes="metadata")

    def test_force_update_discards_local_edits_and_conflicting_untracked_files(self):
        self.transaction(local_changes="force")

    def test_force_preparation_failure_preserves_original_edits_and_processes(self):
        self.transaction(fail_build=True, local_changes="force")

    def test_switch_to_older_commit_restores_three_instances(self):
        self.transaction(downgrade=True)

    def test_external_environment_is_updated_without_moving_or_recreating(self):
        self.transaction(external=True)

    def test_external_environment_failure_restores_original_code_and_instances(self):
        self.transaction(external=True, fail_build=True)

    def test_environment_without_pip_or_uv_bootstraps_pip_before_shutdown(self):
        self.transaction(external=True, no_pip=True)

    @unittest.skipUnless(shutil.which("uv"), "requires uv")
    def test_uv_environment_without_pip_updates_using_same_interpreter(self):
        self.transaction(external=True, uv=shutil.which("uv"), downgrade=True)

    def test_cancel_during_build_preserves_all_original_processes_and_edits(self):
        self.transaction(cancel_build=True, local_changes="force")

    def test_unchanged_dependencies_reuse_environment_without_pip(self):
        self.transaction(unchanged=True)

    def test_failure_after_dependency_install_restores_original_environment(self):
        self.transaction(fail_install=True)


class SourceReadinessTests(unittest.TestCase):
    def test_registration_count_does_not_imply_fixture_readiness(self):
        pending = [{"ready": False} for _ in range(3)]
        ready = [{"ready": True, "fixture_version": "old"} for _ in range(3)]
        transaction = SourceTransactionTests()
        with (
            patch.object(runtime, "instances", side_effect=[pending, ready]),
            patch.object(time, "sleep") as sleep,
        ):
            self.assertEqual(transaction.wait_for_ready_instances(None), ready)
        sleep.assert_called_once_with(0.05)

    def test_readiness_wait_times_out_instead_of_accepting_partial_records(self):
        transaction = SourceTransactionTests()
        with (
            patch.object(runtime, "instances", return_value=[{"ready": False}] * 3),
            patch.object(time, "monotonic", side_effect=[0, 11]),
        ):
            with self.assertRaisesRegex(AssertionError, "did not become ready"):
                transaction.wait_for_ready_instances(None)


if __name__ == "__main__":
    unittest.main()
