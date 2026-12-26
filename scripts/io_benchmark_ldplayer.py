"""Time DeviceControl.start offline on Windows, once per fresh worker plus repeats.

Run from the checkout. Use --baseline with a trusted commit to load its resolver
with the same callers. Repeat in alternating order. The only real listener belongs
to this process. --spawn adds one local Python process per simulated vendor/ADB
command to show sensitivity to host launch cost. It does not model Android latency.
"""

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SOURCE = "arknights_mower/utils/device/ldplayer_endpoint.py"


def resolver(revision):
    from arknights_mower.utils.device.ldplayer_endpoint import LDPlayerEndpointResolver

    if not revision:
        return LDPlayerEndpointResolver
    source = subprocess.check_output(
        ["git", "show", "--end-of-options", f"{revision}:{SOURCE}"],
        cwd=ROOT,
        timeout=30,
    )
    baseline = ModuleType("baseline_ldplayer_endpoint")
    exec(compile(source, SOURCE, "exec"), vars(baseline))
    return baseline.LDPlayerEndpointResolver


def measure(args, folder, port):
    from arknights_mower.tests.device_ldplayer_session_tests import (
        CHOSEN_BOOT,
        OTHER_BOOT,
        LDPlayerTransport,
    )
    from arknights_mower.tests.device_preflight_tests import PreflightIO
    from arknights_mower.tests.device_session_tests import Adapter
    from arknights_mower.utils.config.conf import Conf
    from arknights_mower.utils.device import session_io
    from arknights_mower.utils.device.application import DeviceControl
    from arknights_mower.utils.device.manager_io import run_manager_command
    from arknights_mower.utils.device.preflight import PreflightService
    from arknights_mower.utils.device.session import DeviceSession
    from arknights_mower.utils.log import logger

    if port == 5559:
        raise ValueError("test listener must differ from the default instance port")
    transport = LDPlayerTransport(folder)
    transport.listings = [f"2,chosen,0,0,1,223,{os.getpid()}\n"]
    saved = transport.profile.last_serial
    target = f"127.0.0.1:{port}" if args.case == "drift" else saved
    transport.states = {saved: "device", target: "device"}
    if args.case == "drift":
        transport.states.update({f"USB-{i}": "device" for i in range(62)})
    transport.boot_ids = {saved: OTHER_BOOT}
    transport.boot_ids[target] = OTHER_BOOT if args.case == "failure" else CHOSEN_BOOT
    configuration = Conf(device=transport.profile.model_dump())
    io = PreflightIO()
    io.host = "windows"
    io.paths.add(str(transport.adb))
    io.installed.update([folder, str(transport.manager)])
    io.targets = list(transport.states.items())
    attempts = powershell = 0

    def run(argv, **options):
        nonlocal attempts, powershell
        if Path(argv[0]).name == "powershell.exe":
            attempts += 1
            if f"-OwningProcess {os.getpid()} " not in argv[-1]:
                raise ValueError("expected a query for this process only")
            result = run_manager_command(argv, **options)
            if f"127.0.0.1,{port}".encode() not in result.stdout.splitlines():
                raise ValueError("test listener not observed")
            powershell += 1
            return result
        response = transport.run(argv, **options)
        if args.spawn:
            emit = f"import sys; sys.stdout.buffer.write({response.stdout!r})"
            return run_manager_command(
                [sys.executable, "-I", "-S", "-B", "-c", emit], **options
            )
        return response

    def probe(timeout):
        return 41

    with (
        patch.object(session_io, "LDPlayerEndpointResolver", resolver(args.baseline)),
        patch.object(logger, "disabled", True),
    ):
        adb = session_io.ProductionSessionADB(
            run=run, probe=probe, frame=lambda *args: (1920, 1080)
        )
        simulator = session_io.ProductionSimulator(run=run, probe=probe)
        control = DeviceControl(
            lambda: configuration,
            Adapter(),
            preflight=PreflightService(io),
            session=DeviceSession(adb, simulator),
        )
        samples = []
        commands = []
        for index in range(args.warm + 2):
            memory = index == args.warm + 1
            transport.calls.clear()
            attempts = powershell = 0
            if memory:
                tracemalloc.start()
            try:
                start = time.perf_counter_ns()
                result = control.start()
                elapsed = (time.perf_counter_ns() - start) / 1e6
                if memory:
                    peak = tracemalloc.get_traced_memory()[1] / 1024
            finally:
                if memory:
                    tracemalloc.stop()
                closed = control.close()
            if not closed.ok or transport.lifecycle:
                raise RuntimeError("unexpected lifecycle operation or failed close")
            if args.case == "failure":
                if result.ok or result.error.code != "endpoint_unresolved":
                    raise RuntimeError(f"unexpected failure verdict: {result.error}")
            elif not result.ok or result.serial != target:
                raise RuntimeError(f"incorrect binding: {result.error}")
            if attempts != powershell or powershell != int(bool(args.baseline)):
                raise RuntimeError("listener query failed or took the fallback")
            if not memory:
                samples.append(elapsed)
                commands.append(len(transport.calls))
        return {
            "cold_ms": samples[0],
            "warm_ms": samples[1:],
            "peak_python_kib": peak,
            "fixture_commands": commands[0],
            "timed_counts": commands,
            "memory_commands": len(transport.calls),
            "powershell": powershell,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline")
    parser.add_argument(
        "--case", choices=("normal", "drift", "failure"), default="normal"
    )
    parser.add_argument("--warm", type=int, default=3)
    parser.add_argument("--spawn", action="store_true")
    args = parser.parse_args()
    if os.name != "nt" or args.warm < 0:
        parser.error("requires Windows and a nonnegative repeat count")
    sys.path.insert(0, str(ROOT))
    with (
        tempfile.TemporaryDirectory() as folder,
        patch.dict(os.environ, MOWER_DATA_DIR=folder),
        socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener,
    ):
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        print(json.dumps(measure(args, folder, listener.getsockname()[1])))


if __name__ == "__main__":
    main()
