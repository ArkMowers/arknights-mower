"""Runtime waits for external processes stay within a deadline.

Monotonic Deadline Budgets in CODING_STANDARDS.md requires a bounded wait for
every external process. A wait that cannot take a timeout states its reason in a
``deadline-exempt: <reason>`` comment on the line where the call starts.
"""

import ast
import math
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path
from threading import RLock
from types import SimpleNamespace

import pytest

from arknights_mower.utils.device.manager_io import (
    MAX_COMMAND_OUTPUT,
    CommandOutputLimit,
)
from arknights_mower.utils.update_runtime import process_alive

ROOT = Path(__file__).resolve().parents[2]
RUNTIME_SOURCES = ("arknights_mower", "server.py", "webview_ui.py", "manager.py")
# Kept verbatim from the pinned GarrisonFarm fork; see its data README.
VENDORED = "arknights_mower/data/garrisonfarm/"
SUBPROCESS_WAITS = {
    "subprocess.run",
    "subprocess.call",
    "subprocess.check_call",
    "subprocess.check_output",
}
UNBOUNDED_CALLS = {"os.system", "os.popen"}
INSTANCE_TIMEOUT_POSITIONS = {"wait": 0, "communicate": 1}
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


def _reference_name(function, modules, functions):
    if isinstance(function, ast.Name):
        return functions.get(function.id)
    if not isinstance(function, ast.Attribute):
        return None
    if isinstance(function.value, ast.Name):
        for module, names in modules.items():
            if function.value.id in names:
                return f"{module}.{function.attr}"


def _is_popen(node, modules, functions):
    return (
        isinstance(node, ast.Call)
        and _reference_name(node.func, modules, functions) == "subprocess.Popen"
    )


def _process_receivers(tree, modules, functions):
    """Collect local names and attributes assigned or annotated as Popen."""
    if not modules["subprocess"] and "subprocess.Popen" not in functions.values():
        return set()
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and _is_popen(node.value, modules, functions):
            names.update(ast.unparse(target) for target in node.targets)
        elif isinstance(node, (ast.AnnAssign, ast.arg)):
            annotation = node.annotation
            if isinstance(annotation, ast.Subscript):
                annotation = annotation.value
            if _reference_name(annotation, modules, functions) == "subprocess.Popen":
                names.add(
                    node.arg if isinstance(node, ast.arg) else ast.unparse(node.target)
                )
            elif isinstance(node, ast.AnnAssign) and _is_popen(
                node.value, modules, functions
            ):
                names.add(ast.unparse(node.target))
        elif (
            isinstance(node, ast.withitem)
            and node.optional_vars is not None
            and _is_popen(node.context_expr, modules, functions)
        ):
            names.add(ast.unparse(node.optional_vars))
    return names


def _call_name(call, modules, functions, processes):
    function = call.func
    name = _reference_name(function, modules, functions)
    if name is not None or not isinstance(function, ast.Attribute):
        return name
    if function.attr == "communicate":
        return function.attr
    if function.attr == "wait" and (
        _is_popen(function.value, modules, functions)
        or ast.unparse(function.value) in processes
    ):
        return function.attr


def _has_timeout(call, position=None):
    timeout = next((kw.value for kw in call.keywords if kw.arg == "timeout"), None)
    if timeout is None and position is not None and len(call.args) > position:
        timeout = call.args[position]
    if isinstance(timeout, ast.Constant):
        value = timeout.value
        if type(value) is int:
            return value >= 0
        return type(value) is float and math.isfinite(value) and value >= 0
    return timeout is not None and not isinstance(timeout, ast.Starred)


def unbounded_waits(source):
    """Return ``(line, call)`` for external process waits without a deadline."""
    lines = source.splitlines()
    tree = ast.parse(source)
    modules, functions = _bound_names(tree)
    processes = _process_receivers(tree, modules, functions)
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = _call_name(node, modules, functions, processes)
        if name in UNBOUNDED_CALLS:
            pass
        elif name in SUBPROCESS_WAITS:
            if _has_timeout(node):
                continue
        elif name in INSTANCE_TIMEOUT_POSITIONS:
            if _has_timeout(node, INSTANCE_TIMEOUT_POSITIONS[name]):
                continue
        else:
            continue
        if not EXEMPTION.search(lines[node.lineno - 1]):
            found.append((node.lineno, name))
    return sorted(found)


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
        (
            "import subprocess\nsubprocess.run(argv, **options)\n",
            [(2, "subprocess.run")],
        ),
        (
            "import subprocess\nsubprocess.call(argv, timeout=None)\n",
            [(2, "subprocess.call")],
        ),
        ("process.communicate(timeout=1)\nprocess.communicate(None, 1)\n", []),
        ("process.communicate(None, None)\n", [(1, "communicate")]),
        (
            "from subprocess import Popen as spawn\nchild = spawn(argv)\n"
            "child.wait()\nchild.wait(None)\nchild.wait(timeout=5)\nchild.wait(0)\n",
            [(3, "wait"), (4, "wait")],
        ),
        (
            "import subprocess as sp\nwith sp.Popen(argv) as child:\n"
            "    child.wait(**options)\nsp.Popen(argv).wait()\n",
            [(3, "wait"), (4, "wait")],
        ),
        (
            "import subprocess\n"
            "def reap(child: subprocess.Popen[bytes]):\n    child.wait()\n",
            [(3, "wait")],
        ),
        ("from threading import Event\nEvent().wait()\n", []),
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
    assert server._run_custom_screenshot_command("echo first&&echo second").split() == [
        b"first",
        b"second",
    ]

    # On Windows the shell's child holds the output; the wait still ends.
    monkeypatch.setattr(server, "CUSTOM_SCREENSHOT_TEST_TIMEOUT", 0.5)
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        server._run_custom_screenshot_command(
            f'{python} -c "import time; time.sleep(5)"'
        )
    assert time.monotonic() - started < 4


@pytest.mark.parametrize("failure", ["timeout", "output limit"])
def test_custom_screenshot_stops_owned_descendants(monkeypatch, tmp_path, failure):
    import server

    ready = tmp_path / "pid"
    child = tmp_path / "child.py"
    child.write_text(
        "import os, sys, time\nfrom pathlib import Path\n"
        "Path(sys.argv[1]).write_text(str(os.getpid()))\n"
        "if sys.argv[2] == 'output limit':\n"
        f"    for _ in range({MAX_COMMAND_OUTPUT // (1024 * 1024) + 1}):\n"
        "        sys.stdout.buffer.write(b'x' * (1024 * 1024))\n"
        "        sys.stdout.flush()\n"
        "        time.sleep(0.015)\n"
        "time.sleep(8)\n",
        encoding="utf-8",
    )
    worker = tmp_path / "worker.py"
    worker.write_text(
        "import subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, *sys.argv[1:]], stdout=sys.stdout)\n"
        "time.sleep(8)\n",
        encoding="utf-8",
    )
    args = [sys.executable, str(worker), str(child), str(ready), failure]
    command = subprocess.list2cmdline(args) if os.name == "nt" else shlex.join(args)
    monkeypatch.setattr(server, "CUSTOM_SCREENSHOT_TEST_TIMEOUT", 3)
    expected = subprocess.TimeoutExpired if failure == "timeout" else CommandOutputLimit
    with pytest.raises(expected):
        server._run_custom_screenshot_command(command)

    pid = int(ready.read_text())
    deadline = time.monotonic() + 1
    while process_alive(pid):
        if sys.platform == "linux":
            try:
                status = (
                    Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
                )
            except FileNotFoundError:
                break
            if status in {"Z", "X"}:
                break
        assert time.monotonic() <= deadline, "截图测试的子进程仍在运行"
        time.sleep(0.02)


def test_maa_check_keeps_result_while_descendant_holds_output(monkeypatch, tmp_path):
    import server

    release = tmp_path / "release"
    witness = tmp_path / "descendant-ready"
    child = tmp_path / "child.py"
    child.write_text(
        "import sys, time\nfrom pathlib import Path\n"
        "release, witness = map(Path, sys.argv[1:])\n"
        "witness.touch()\n"
        "deadline = time.monotonic() + 12\n"
        "while not release.exists() and time.monotonic() < deadline:\n"
        "    time.sleep(0.02)\n"
        "witness.unlink()\n",
        encoding="utf-8",
    )
    worker = tmp_path / "worker.py"
    worker.write_text(
        "import subprocess, sys, time\nfrom pathlib import Path\n"
        "subprocess.Popen([sys.executable, *sys.argv[1:]], stdout=sys.stdout, stderr=sys.stderr)\n"
        "witness = Path(sys.argv[-1])\n"
        "deadline = time.monotonic() + 5\n"
        "while not witness.exists() and time.monotonic() < deadline:\n"
        "    time.sleep(0.02)\n"
        'print(\'{"status":"success","message":"observed connection"}\', flush=True)\n',
        encoding="utf-8",
    )
    control = SimpleNamespace(active=False, configuration_lock=RLock())
    monkeypatch.setitem(
        sys.modules, "arknights_mower.__main__", SimpleNamespace(device_control=control)
    )
    monkeypatch.setattr(server.app, "token", "maa-test-token", raising=False)
    monkeypatch.setattr(server, "maa_check_params", dict)
    monkeypatch.setattr(
        server,
        "maa_check_command",
        lambda params: [
            sys.executable,
            str(worker),
            str(child),
            str(release),
            str(witness),
        ],
    )
    monkeypatch.setattr(server, "maa_check_job", {"status": "idle"})
    client = server.app.test_client()
    headers = {"token": "maa-test-token"}

    try:
        assert client.get("/check-maa", headers=headers).json["status"] == "running"
        server.maa_check_job["result"].result(timeout=5)
        assert witness.exists()
        assert client.get("/check-maa/status", headers=headers).json == {
            "status": "success",
            "message": "observed connection",
        }
        assert server.maa_check_job["result"] is None
        assert witness.exists()
    finally:
        release.touch()
