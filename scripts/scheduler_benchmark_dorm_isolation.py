"""Compare offline dorm admissions, including the task actually enqueued.

Use a trusted baseline with the same scheduler API. Cold samples are the first
admission in a new Python process after imports and scenario setup. Both versions
use the working tree's dependencies and differ only in plan_dorm_isolation.
"""

import argparse
import ast
import gc
import json
import math
import os
import statistics
import subprocess
import sys
import tempfile
import time
import tracemalloc
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
SOURCE = "arknights_mower/utils/scheduler_task.py"
CASES = {
    "takeover": (250, 4, True),
    "vacancies": (250, 4, False),
    "small": (64, 3, True),
    "disabled": (250, 4, True, False),
}


def baseline(revision, scheduler):
    source = subprocess.check_output(
        ["git", "show", "--end-of-options", f"{revision}:{SOURCE}"],
        cwd=ROOT,
        timeout=30,
    )
    func = next(
        node
        for node in ast.parse(source).body
        if isinstance(node, ast.FunctionDef) and node.name == "plan_dorm_isolation"
    )
    namespace = {}
    exec(
        compile(
            ast.Module(body=[func], type_ignores=[]), f"{revision}:{SOURCE}", "exec"
        ),
        vars(scheduler),
        namespace,
    )
    return namespace[func.name]


def build(size, beds, takeover, isolation=True):
    from arknights_mower.data import agent_list
    from arknights_mower.utils import config
    from arknights_mower.utils.config.conf import Conf
    from arknights_mower.utils.operators import TRADE_ORDER_AGENTS, Operator, Operators
    from arknights_mower.utils.plan import Plan, PlanConfig, Room

    now = datetime(2026, 10, 18, 12)
    managers = [
        ("杜林", "闪灵"),
        ("爱丽丝", "桃金娘"),
        ("安赛尔", "芙蓉"),
        ("调香师", "苏苏洛"),
    ]
    rooms = {
        f"dormitory_{i}": [Room(name, "", []) for name in names[: 5 - beds]]
        + [Room("Free", "", []) for _ in range(beds)]
        for i, names in enumerate(managers, 1)
    }
    config.conf = Conf(enable_mastery=False)
    data = Operators(
        {"default_plan": Plan(rooms, PlanConfig("", "", "")), "backup_plans": []}
    )
    error = data.init_and_validate()
    if error:
        raise ValueError(error)
    data._projection_now = now
    guests = [
        name
        for name in agent_list
        if name not in data.operators and name not in TRADE_ORDER_AGENTS
    ][:size]
    for name in guests:
        data.add(Operator(name, ""))
    for op in data.operators.values():
        op.mood, op.time_stamp = 12, now
        if op.room:
            op._current_room, op.current_index = op.room, op.index
    count = 4 * beds
    if takeover:
        for bed, name in zip(data.dorm, guests[-count:], strict=True):
            op = data.operators[name]
            op._current_room, op.current_index = bed.position
            bed.name, op.mood = name, 24
    if isolation:
        config.conf.dorm_isolation = [
            guests[i : i + beds] for i in range(0, count, beds)
        ]
    return data


def sample(scheduler, implementation, case, *, memory=False):
    data = build(*CASES[case])
    tasks = []
    with patch.object(scheduler, "plan_dorm_isolation", implementation):
        gc.collect()
        if memory:
            tracemalloc.start()
        try:
            started = time.perf_counter_ns()
            scheduler.try_add_release_dorm({}, None, data, tasks)
            elapsed = (time.perf_counter_ns() - started) / 1e6
            if memory:
                elapsed = tracemalloc.get_traced_memory()[1] / 1024
        finally:
            if memory:
                tracemalloc.stop()
    if len(tasks) != 1 or len(tasks[0].plan) != 4:
        raise AssertionError("Expected a four-room dorm task")
    return elapsed, json.dumps(vars(tasks[0]), default=str)


def cold_sample(revision, name):
    raw = subprocess.check_output(
        [sys.executable, __file__, "--base", revision, "--worker", name],
        cwd=ROOT,
        timeout=90,
    )
    return json.loads(raw)


def compare(scheduler, args):
    implementations = {
        "base": baseline(args.base, scheduler),
        "head": scheduler.plan_dorm_isolation,
    }
    if args.worker:
        print(json.dumps(sample(scheduler, implementations[args.worker], "takeover")))
        return
    for case in CASES:
        expected = None
        for mode, count in [
            ("cold", args.cold if case == "takeover" else 0),
            ("warm", args.repeats),
        ]:
            if count == 0:
                continue
            samples = {name: [] for name in implementations}
            peaks = {}
            for i in range(-2 if mode == "warm" else 0, count + (mode == "warm")):
                for name in (
                    implementations if i % 2 == 0 else reversed(implementations)
                ):
                    elapsed, task = (
                        cold_sample(args.base, name)
                        if mode == "cold"
                        else sample(
                            scheduler, implementations[name], case, memory=i == count
                        )
                    )
                    if expected is None:
                        expected = task
                    if expected != task:
                        raise AssertionError(f"{case} changed queued task")
                    if i == count:
                        peaks[name] = elapsed
                    elif i >= 0:
                        samples[name].append(elapsed)
            for name, values in samples.items():
                p95 = sorted(values)[math.ceil(0.95 * count) - 1]
                memory = f", peak {peaks[name]:.1f} KiB" if name in peaks else ""
                print(
                    f"{case} {mode} n={count} {name} P50 {statistics.median(values):.3f} ms P95 {p95:.3f} ms{memory}",
                    flush=True,
                )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, help="Trusted Git revision")
    parser.add_argument("--cold", type=int, default=20)
    parser.add_argument("--repeats", type=int, default=40)
    parser.add_argument("--worker", choices=("base", "head"), help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.repeats < 1 or args.cold < 0:
        parser.error("Expected positive repeats and nonnegative cold samples")
    sys.path.insert(0, str(ROOT))
    with (
        tempfile.TemporaryDirectory(prefix="scheduler-dorm-") as directory,
        patch.dict(os.environ, MOWER_DATA_DIR=directory),
        patch.dict(sys.modules, {"arknights_mower.utils.skland": MagicMock()}),
    ):
        from arknights_mower.utils import scheduler_task as scheduler

        with (
            patch.object(scheduler.logger, "disabled", True),
            patch.object(scheduler.logger, "exception", side_effect=AssertionError),
        ):
            compare(scheduler, args)


if __name__ == "__main__":
    main()
