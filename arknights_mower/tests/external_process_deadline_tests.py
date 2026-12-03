"""Runtime waits for external processes stay within a deadline.

Monotonic Deadline Budgets in CODING_STANDARDS.md requires a bounded wait for
every external process. A wait that cannot take a timeout states its reason in a
``deadline-exempt: <reason>`` comment on the line where the call starts.
"""

import ast
import re
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[2]
RUNTIME_SOURCES = ("arknights_mower", "server.py", "webview_ui.py", "manager.py")
# Kept verbatim from the pinned GarrisonFarm fork; see its data README.
VENDORED = "arknights_mower/data/garrisonfarm/"
SUBPROCESS_WAITS = {"run", "call", "check_call", "check_output"}
UNBOUNDED_CALLS = {"os.system", "os.popen"}
EXEMPTION = re.compile(r"#\s*deadline-exempt:\s*\S")


def runtime_files():
    for name in RUNTIME_SOURCES:
        path = ROOT / name
        if path.is_file():
            yield path
            continue
        for file in sorted(path.rglob("*.py")):
            relative = file.relative_to(ROOT)
            if "tests" not in relative.parts and not (
                relative.as_posix().startswith(VENDORED)
            ):
                yield file


def _bound_names(tree):
    """Names that refer to the subprocess and os modules or their functions."""
    modules = {"subprocess": set(), "os": set()}
    functions = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in modules:
                    modules[alias.name].add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module in modules:
            for alias in node.names:
                functions[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return modules, functions


def _call_name(call, modules, functions):
    function = call.func
    if isinstance(function, ast.Name):
        return functions.get(function.id)
    if not isinstance(function, ast.Attribute):
        return None
    if isinstance(function.value, ast.Name):
        for module, names in modules.items():
            if function.value.id in names:
                return f"{module}.{function.attr}"
    return "communicate" if function.attr == "communicate" else None


def unbounded_waits(source):
    """Return ``(line, call)`` for external process waits without a deadline."""
    lines = source.splitlines()
    tree = ast.parse(source)
    modules, functions = _bound_names(tree)
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = _call_name(node, modules, functions)
        keywords = {keyword.arg for keyword in node.keywords}
        if name in UNBOUNDED_CALLS:
            pass
        elif name in {f"subprocess.{wait}" for wait in SUBPROCESS_WAITS}:
            # Forwarded keyword arguments carry the caller's budget.
            if "timeout" in keywords or None in keywords:
                continue
        elif name == "communicate":
            if "timeout" in keywords or len(node.args) > 1:
                continue
        else:
            continue
        if not EXEMPTION.search(lines[node.lineno - 1]):
            found.append((node.lineno, name))
    return found


def test_runtime_external_process_waits_have_deadlines():
    found = [
        f"{path.relative_to(ROOT).as_posix()}:{line} {name}"
        for path in runtime_files()
        for line, name in unbounded_waits(path.read_text(encoding="utf-8"))
    ]
    assert not found, (
        "Pass a timeout, or give the reason in a 'deadline-exempt: <reason>' "
        "comment on the call's first line: " + "; ".join(found)
    )


@pytest.mark.parametrize(
    "source,expected",
    [
        ("import subprocess\nsubprocess.run(['adb'])\n", [(2, "subprocess.run")]),
        (
            "import subprocess as sp\nsp.check_output('x')\n",
            [(2, "subprocess.check_output")],
        ),
        (
            "from subprocess import check_call as call\ncall(['adb'])\n",
            [(2, "subprocess.check_call")],
        ),
        ("process.communicate()\n", [(1, "communicate")]),
        ("import os\nos.system('adb devices')\n", [(2, "os.system")]),
        ("import subprocess\nsubprocess.run(['adb'], timeout=5)\n", []),
        ("import subprocess\nsubprocess.run(argv, **options)\n", []),
        ("process.communicate(timeout=1)\nprocess.communicate(None, 1)\n", []),
        (
            "import subprocess\n"
            "subprocess.run(['adb'])  # deadline-exempt: the owner waits for exit\n",
            [],
        ),
        ("def run(argv):\n    return argv\nrun(['adb'])\n", []),
    ],
)
def test_unbounded_waits_follow_imports_timeouts_and_exemptions(source, expected):
    assert unbounded_waits(source) == expected


def test_custom_screenshot_command_returns_output_within_its_deadline(monkeypatch):
    import server

    python = f'"{sys.executable}"'
    output = server._run_custom_screenshot_command(f'{python} -c "print(42)"')
    assert output.strip() == b"42"

    # On Windows the shell's child holds the output; the wait still ends.
    monkeypatch.setattr(server, "CUSTOM_SCREENSHOT_TEST_TIMEOUT", 0.5)
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        server._run_custom_screenshot_command(
            f'{python} -c "import time; time.sleep(5)"'
        )
    assert time.monotonic() - started < 4


def test_maa_check_stops_reading_output_held_by_another_process(monkeypatch):
    import server

    process = Mock(returncode=0)
    process.poll.return_value = 0
    process.communicate.side_effect = subprocess.TimeoutExpired(
        "maa-check", server.MAA_CHECK_OUTPUT_TIMEOUT
    )
    monkeypatch.setattr(
        server,
        "maa_check_job",
        {
            "process": process,
            "status": "running",
            "message": "正在测试……",
            "started_at": time.monotonic(),
        },
    )

    server._collect_maa_check_result()

    process.communicate.assert_called_once_with(timeout=server.MAA_CHECK_OUTPUT_TIMEOUT)
    assert server.maa_check_job["process"] is None
    assert server.maa_check_job["status"] == "error"
    assert "其他进程仍占用测试输出" in server.maa_check_job["message"]
