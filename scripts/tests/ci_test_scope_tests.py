"""Check CI selection against changed inputs and complete test inventories."""

import ast
import json
import os
import re
import runpy
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from scripts import ci_test_scope as scope
from scripts import verify_ci_test_manifest as manifest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    "files",
    [
        ["ui/src/App.vue"],
        ["ui/src/stores/gui.js", "ui/src/styles/log.css"],
        ["ui/src/components/DeviceSettings.test.js"],
    ],
)
def test_frontend_source_keeps_python_contracts_without_full_backend(files):
    assert scope.scope_outputs(json.dumps(files)) == {
        "backend": "false",
        "python_shards": "[0]",
    }


@pytest.mark.parametrize(
    "files",
    [
        [],
        {},
        [None],
        ["ui/src/App.vue", "arknights_mower/utils/config/conf.py"],
        ["ui/src/riic/vendor/domain/mood.ts"],
        ["ui/src/pages/basement_skill/skill.json"],
        ["ui/src/pages/basement_skill/roster.js"],
        ["ui/src/unknown.wasm"],
        ["ui/public/frontend-routes.json"],
        ["ui/package-lock.json"],
        ["ui/vite.config.js"],
        ["scripts/build_mood_runtime.mjs"],
        ["arknights_mower/data/mood/mood_runtime.js"],
        [".github/workflows/format-check-and-test.yml"],
        ["ui/src/../../server.py"],
    ],
)
def test_shared_and_unknown_inputs_keep_full_backend(files):
    assert scope.scope_outputs(json.dumps(files)) == {
        "backend": "true",
        "python_shards": "[0, 1, 2]",
    }


@pytest.mark.parametrize("raw", ["", "null", "truncated[", '"ui/src/App.vue"'])
def test_missing_or_invalid_filter_output_runs_all_checks(raw):
    assert scope.scope_outputs(raw)["backend"] == "true"


def _manifest(monkeypatch, capsys, *options):
    script = str(ROOT / "scripts/ci_test_scope.py")
    monkeypatch.setattr(sys, "argv", [script, "tests", *options])
    runpy.run_path(script, run_name="__main__")
    return capsys.readouterr().out.splitlines()


@pytest.mark.parametrize("native", [False, True])
def test_three_shards_cover_every_discovered_file_exactly_once(
    monkeypatch, capsys, native
):
    configured = manifest.configured_files(ROOT)
    assert sorted(configured) == scope.test_files(ROOT)
    expected = configured - manifest.DELEGATED if native else configured
    options = ["--native-update"] if native else []
    groups = []
    for index in range(3):
        files = _manifest(
            monkeypatch, capsys, "--shard", str(index), "--count", "3", *options
        )
        manifest.verify(
            configured,
            files,
            index=index,
            total=3,
            backend="true",
            update="true" if native else "false",
        )
        groups.extend(files)
    assert set(groups) == expected
    assert len(groups) == len(set(groups))


def test_frontend_scope_retains_source_readers_shared_runtime_and_web_routing(
    monkeypatch, capsys
):
    files = _manifest(monkeypatch, capsys, "--frontend")
    assert sorted(files) == sorted(manifest.FRONTEND)
    manifest.verify(
        manifest.configured_files(ROOT),
        files,
        index=0,
        total=1,
        backend="false",
        update="",
    )


def test_native_deduplication_only_applies_when_compatibility_job_runs():
    regular = set(scope.select_tests(ROOT))
    delegated = set(scope.select_tests(ROOT, native_update=True))
    assert regular - delegated == manifest.DELEGATED
    assert delegated <= regular


def _bash():
    if os.name == "nt" and (git := shutil.which("git")):
        git_bash = Path(git).parents[1] / "bin/bash.exe"
        if git_bash.is_file():
            return str(git_bash)
    return "bash"


def _desktop_platforms(step):
    # Only evaluate the desktop matrix's simple OS conditions.
    labels = {
        "macos": "macos-latest",
        "windows": "windows-latest",
        "linux": "ubuntu-latest",
    }
    if "if" not in step:
        return set(labels)
    condition = str(step["if"]).strip().lower()
    if condition.startswith("${{") and condition.endswith("}}"):
        condition = condition[3:-2].strip()
    if condition == "success()":
        return set(labels)
    match = re.fullmatch(r"(runner|matrix)\.os\s*(==|!=)\s*'([^']+)'", condition)
    assert match, f"Unsupported desktop step condition: {condition}"
    context, comparison, target = match.groups()
    matches = {
        platform
        for platform, label in labels.items()
        if (platform if context == "runner" else label) == target
    }
    return matches if comparison == "==" else labels.keys() - matches


def _step_commands(script):
    # Inspect simple commands and chains without executing other workflow steps.
    for line in script.replace("\\\n", " ").splitlines():
        lexer = shlex.shlex(line, posix=True, punctuation_chars=";&|")
        lexer.whitespace_split = True
        args = []
        for token in lexer:
            if token in {";", "&&", "||", "|", "&"}:
                yield args
                args = []
            else:
                args.append(token)
        yield args


def _runs_python_tests(script):
    for args in _step_commands(script):
        if args[:1] == ["env"]:
            args = args[1:]
        while args and re.match(r"\w+=", args[0]):
            args = args[1:]
        if args[:2] == ["uv", "run"]:
            args = args[2:]
            while args and args[0] in {"--no-sync", "--frozen", "--locked", "--"}:
                args = args[1:]
        if not args:
            continue
        program = Path(args[0]).name
        if program in {"pytest", "py.test"}:
            return True
        if re.fullmatch(r"python(?:\d+(?:\.\d+)*)?", program):
            args = args[1:]
            while args and args[0] in {"-u", "-B", "-I", "-E"}:
                args = args[1:]
            if args[:2] in (["-m", "pytest"], ["-m", "unittest"]):
                return True
    return False


def test_macos_update_requires_successful_installs_before_tests(tmp_path):
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/format-check-and-test.yml").read_text("utf-8")
    )
    job = workflow["jobs"]["update-compatibility"]
    steps = job["steps"]
    zbar = next(s for s in steps if s.get("name") == "Install macOS system library")
    packages = next(s for s in steps if s.get("name") == "Install Python dependencies")
    mood = next(
        s for s in steps if s.get("name") == "Verify shared mood runtime on each OS"
    )
    assert _desktop_platforms(zbar) == {"macos"}
    for step in (packages, mood):
        assert _desktop_platforms(step) == {"macos", "linux", "windows"}
    assert steps.index(zbar) < steps.index(packages) < steps.index(mood)
    assert _runs_python_tests(mood["run"])
    for step in steps[: steps.index(packages)]:
        if _runs_python_tests(step.get("run", "")):
            assert "macos" not in _desktop_platforms(step), step

    # Keep package managers off PATH. Record each command's arguments and
    # fail one call at a time to verify that later commands never run.
    probe = r"""
    PATH=/nonexistent
    calls=0
    record() {
        printf '%s\0' "$@" ''
        calls=$((calls + 1))
        if (( calls == FAIL_AT )); then return 23; fi
    }
    brew() { record brew "$@"; }
    python() { record python "$@"; }
    """
    bash = _bash()
    for step, commands in (
        (zbar, ["brew install zbar"]),
        (
            packages,
            [
                "python -m pip install -r requirements.txt pytest",
                "python -m pip check",
                "python scripts/prune_opencv.py",
            ],
        ),
    ):
        assert not step.get("continue-on-error")
        shell = step.get("shell")
        for parent in (job, workflow):
            shell = shell or ((parent.get("defaults") or {}).get("run") or {}).get(
                "shell"
            )
        assert shell in (None, "bash")
        flags = ["-eo", "pipefail"] if shell else ["-e"]
        for fail_at in range(len(commands) + 1):
            result = subprocess.run(
                [bash, "--noprofile", "--norc", *flags, "-c", probe + step["run"]],
                cwd=tmp_path,
                env=dict(
                    os.environ,
                    BASH_ENV="",
                    RUNNER_OS="macOS",
                    RUNNER_ARCH="ARM64",
                    FAIL_AT=str(fail_at),
                ),
                capture_output=True,
                timeout=5,
            )
            assert result.returncode == (23 if fail_at else 0), result.stderr
            expected = commands[:fail_at] if fail_at else commands
            calls = result.stdout.decode().split("\0\0")
            assert [call.split("\0") for call in calls if call] == [
                cmd.split() for cmd in expected
            ]


def _unconditional_commands(job):
    for step in job["steps"]:
        if "if" in step or step.get("continue-on-error"):
            continue
        command = step.get("run", "").replace("\\\n", " ").strip()
        if "PYTEST_ADDOPTS" in step.get("env", {}):
            continue
        if "\n" not in command:
            yield shlex.split(command, comments=True)


def test_unittest_modules_do_not_silently_skip_functions():
    jobs = yaml.safe_load(
        (ROOT / ".github/workflows/format-check-and-test.yml").read_text("utf-8")
    )["jobs"]
    for job, required in {
        "update-compatibility": "arknights_mower.tests.res_version_tests",
        "android-compatibility": "scripts.tests.android_release_tests",
        "recognition-equivalence": "arknights_mower.tests.vision_np_tests",
    }.items():
        targets = {
            target
            for args in _unconditional_commands(jobs[job])
            if args[1:3] == ["-m", "unittest"]
            and Path(args[0]).name in {"python", "python3"}
            for target in args[3:]
            if not target.startswith("-")
        }
        assert required in targets, job
        for target in sorted(targets):
            path = ROOT.joinpath(*target.split(".")).with_suffix(".py")
            if path.parent.with_suffix(".py").is_file():
                # A dotted class selector only covers the requested class.
                continue
            for node in ast.parse(path.read_bytes(), filename=str(path)).body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    assert not node.name.startswith("test"), (
                        f"{job}: unittest skips {target}.{node.name} at line {node.lineno}"
                    )


def test_delegated_modules_run_completely_on_linux_with_failure_fallback():
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/format-check-and-test.yml").read_text("utf-8")
    )
    job = workflow["jobs"]["update-compatibility"]
    assert set(job["strategy"]["matrix"]["os"]) == {
        "ubuntu-latest",
        "macos-latest",
        "windows-latest",
    }
    assert " ".join(job["if"].split()) == (
        "${{ !cancelled() && needs.changes.outputs.code != 'false' "
        "&& needs.changes.outputs.update != 'false' }}"
    )
    assert "PYTEST_ADDOPTS" not in workflow.get("env", {})
    assert "PYTEST_ADDOPTS" not in job.get("env", {})
    assert not job.get("continue-on-error")
    assert not job["strategy"]["matrix"].get("exclude")
    targets = {
        "unittest": "arknights_mower.tests.software_update_transaction_tests",
        "pytest": "arknights_mower/tests/shared_ocr_tests.py",
    }
    assert manifest.DELEGATED == {
        targets["unittest"].replace(".", "/") + ".py",
        targets["pytest"],
    }
    for runner, target in targets.items():
        matches = [
            args[3:]
            for args in _unconditional_commands(job)
            if args[:3] == ["python", "-m", runner] and target in args[3:]
        ]
        assert len(matches) == 1, target
        args = matches[0]
        assert args.count(target) == 1
        # Require a full module invocation. Filters and shell fallbacks must fail.
        if runner == "unittest":
            assert all(
                arg == "-v" or all(part.isidentifier() for part in arg.split("."))
                for arg in args
            )
        else:
            assert all(
                arg in ("-q", "-o")
                or arg.startswith("faulthandler_timeout=")
                or arg.endswith(".py")
                and not arg.startswith("-")
                for arg in args
            )


@pytest.mark.parametrize(
    "files",
    [
        ["a_tests.py"],
        ["a_tests.py", "a_tests.py"],
        ["a_tests.py", "c_tests.py", "c_tests.py"],
        ["b_tests.py", "d_tests.py"],
        ["a_tests.py", "c_tests.py", "extra.py"],
    ],
)
def test_fixed_check_rejects_incomplete_repeated_or_wrong_job_files(files):
    inventory = {f"{letter}_tests.py" for letter in "abcd"}
    with pytest.raises(ValueError, match="incorrect regression files"):
        manifest.verify(
            inventory, files, index=0, total=2, backend="true", update="false"
        )


@pytest.mark.parametrize(
    "workflow,job_name,filename,options",
    [
        (
            "format-check-and-test",
            "python-tests",
            "python-test-files.txt",
            ["$BACKEND", "$NATIVE_UPDATE"],
        ),
        (
            "release-build",
            "validate-python",
            "release-test-files.txt",
            ["true", "false"],
        ),
    ],
)
@pytest.mark.parametrize("malformed", [False, True], ids=["complete", "help-option"])
def test_manifest_check_precedes_pytest_in_every_job(
    workflow, job_name, filename, options, malformed, tmp_path
):
    jobs = yaml.safe_load(
        (ROOT / f".github/workflows/{workflow}.yml").read_text("utf-8")
    )["jobs"]
    (step,) = [
        step
        for step in jobs[job_name]["steps"]
        if "scripts/verify_ci_test_manifest.py" in step.get("run", "")
    ]
    assert "if" not in step and not step.get("continue-on-error")
    if job_name == "python-tests":
        assert step["env"]["BACKEND"] == "${{ needs.changes.outputs.backend }}"
        assert step["env"]["NATIVE_UPDATE"] == "${{ needs.changes.outputs.update }}"
        assert step["env"]["PYTEST_WORKERS"] == (
            "${{ needs.changes.outputs.backend == 'false' && '0' || '2' }}"
        )
    command = step["run"].replace("\\\n", " ")
    lines = command.splitlines()
    assert lines[0] == f'mapfile -t tests < "${{RUNNER_TEMP}}/{filename}"'
    assert step["shell"] == "bash"
    assert lines[1] == "readonly -a tests"
    check = (
        lines[2]
        .replace("${{ strategy.job-index }}", "INDEX")
        .replace("${{ strategy.job-total }}", "TOTAL")
    )
    assert shlex.split(check) == [
        "./venv/bin/python",
        "scripts/verify_ci_test_manifest.py",
        "--index",
        "INDEX",
        "--total",
        "TOTAL",
        "--backend",
        options[0],
        "--update",
        options[1],
        "--",
        "${tests[@]}",
    ]
    assert lines[3] == "status=0"
    assert lines[4].startswith("timeout ") and '"${tests[@]}"' in lines[4]

    # Replay the step with its real verifier. Capture the launch arguments instead
    # of starting the regression suite, and make the runner return a known error.
    files = ["--help"] if malformed else sorted(manifest.configured_files(ROOT))[1::3]
    (tmp_path / filename).write_bytes(("\n".join(files) + "\n").encode())
    command = (
        step["run"]
        .replace("${{ strategy.job-index }}", "1")
        .replace("${{ strategy.job-total }}", "3")
        .replace("./venv/bin/python scripts/", '"$CHECK_PYTHON" scripts/')
    )
    # Apple's Bash 3.2 lacks mapfile. Only emulate the exact read asserted above.
    probe = r"""
    if (( BASH_VERSINFO[0] < 4 )); then
        mapfile() {
            [[ $# == 2 && $1 == -t && $2 == tests ]] || return 2
            local line
            tests=()
            while IFS= read -r line || [[ -n $line ]]; do
                tests+=("$line")
            done
        }
    fi
    timeout() {
        printf '%s\0' "$@" > "$RUNNER_TEMP/launch"
        return 23
    }
    """
    result = subprocess.run(
        [_bash(), "--noprofile", "--norc", "-eo", "pipefail", "-c", probe + command],
        cwd=ROOT,
        env=dict(
            os.environ,
            CHECK_PYTHON=Path(sys.executable).as_posix(),
            PYTEST_WORKERS="2",
            RUNNER_TEMP=tmp_path.as_posix(),
            BACKEND="true",
            NATIVE_UPDATE="false",
            BASH_ENV="",
        ),
        capture_output=True,
        timeout=15,
    )
    launch = tmp_path / "launch"
    if malformed:
        assert not launch.exists()
        assert result.returncode != 0
        assert b"incorrect regression files" in result.stderr
        assert b"--help" in result.stderr
    else:
        assert result.returncode == 23, result.stderr
        args = launch.read_bytes().decode().split("\0")
        assert args[5:7] == ["-m", "pytest"]
        if job_name == "python-tests":
            assert args[args.index("-n") + 1] == "2"
            assert args[args.index("--dist") + 1] == "loadfile"
            assert "--max-worker-restart=0" in args
        assert args[args.index("faulthandler_timeout=60") + 1 :] == [*files, ""]


def test_test_discovery_matches_pytest_patterns_including_nested_files(tmp_path):
    for path in (
        "arknights_mower/tests/a_tests.py",
        "arknights_mower/tests/test_b.py",
        "scripts/tests/nested/test_c.py",
        "scripts/tests/nested/support.py",
    ):
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch()
    assert scope.test_files(tmp_path) == [
        "arknights_mower/tests/a_tests.py",
        "arknights_mower/tests/test_b.py",
        "scripts/tests/nested/test_c.py",
    ]


@pytest.mark.parametrize("shard,count", [(3, 3), (-1, 3), (0, 0), (0, -1)])
def test_invalid_shard_fails_instead_of_silently_omitting_tests(shard, count):
    with pytest.raises(ValueError):
        scope.select_tests(ROOT, shard=shard, count=count)


def test_scope_cli_reads_json_as_data_and_appends_action_outputs(tmp_path):
    output = tmp_path / "outputs"
    output.write_text("existing=value\n", encoding="utf-8")
    env = dict(
        os.environ,
        CHANGED_CODE_FILES=json.dumps(["ui/src/App.vue"]),
        GITHUB_OUTPUT=str(output),
    )
    subprocess.run(
        [sys.executable, str(ROOT / "scripts/ci_test_scope.py"), "scope"],
        env=env,
        check=True,
        timeout=10,
    )
    assert output.read_text(encoding="utf-8") == (
        "existing=value\nbackend=false\npython_shards=[0]\n"
    )
