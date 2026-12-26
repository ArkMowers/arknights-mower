"""Compare steady-state backup dispatch against a trusted Git revision.

Both versions run backup_plan_solver on the same active schedule, with no
pending tasks. Cold clears the compiled condition cache before dispatch.
Imports, plan loading, validation and initial activation are outside the timer.
"""

import argparse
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
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
SOURCE = "arknights_mower/utils/backup_groups.py"


def baseline(revision):
    source = subprocess.check_output(
        ["git", "show", "--end-of-options", f"{revision}:{SOURCE}"],
        cwd=ROOT,
        timeout=30,
    )
    module = ModuleType("baseline_backup_groups")
    exec(compile(source, f"{revision}:{SOURCE}", "exec"), vars(module))
    return module.select_backup_plans


def build(case):
    from arknights_mower.solvers.base_schedule import BaseSchedulerSolver
    from arknights_mower.utils import config
    from arknights_mower.utils.config.plan import parse_plan_document
    from arknights_mower.utils.config.plan_advanced import apply_advanced_settings
    from arknights_mower.utils.operators import Operators, build_global_plan

    fixture = ROOT / "ui/src/riic/fixtures/income-automation-rest.json"
    raw = json.loads(fixture.read_text(encoding="utf-8"))
    if case != "ordinary":
        count = 160 if case == "chain" else 512
        keys = [f"group-{i}" for i in range(count)]
        raw["backup_groups"] = []
        raw["backup_plans"] = []
        for i, key in enumerate(keys):
            group = {"id": key, "name": key, "trigger": {"left": "True"}}
            if case == "chain":
                group["exclusive_with"] = keys[i + 1 : i + 2]
            raw["backup_groups"].append(group)
            raw["backup_plans"].append(
                {
                    "name": key,
                    "group_ids": [key],
                    "type": "exclusive",
                    "trigger": {"left": "True"},
                }
            )
    model = parse_plan_document(raw)
    config.conf = apply_advanced_settings(config.Conf(), model.advanced_settings)
    config.conf.enable_mastery = False
    data = Operators(build_global_plan(plan_model=model))
    if error := data.init_and_validate():
        raise ValueError(error)
    check = data.validate_backup_plans(check_owned=False)
    if not check["success"]:
        raise ValueError(check)
    solver = object.__new__(BaseSchedulerSolver)
    solver.op_data, solver.tasks = data, []
    active = solver._evaluate_backup_selection()
    if error := data.swap_plan(
        active.conditions, refresh=True, backup_group=active.group_id
    ):
        raise ValueError(error)
    return solver, active


def sample(solver, active, implementation, *, cold=False, memory=False):
    from arknights_mower.utils import backup_groups, operators

    selections = []

    def observe(*args, **kwargs):
        result = implementation(*args, **kwargs)
        selections.append(result)
        return result

    with patch.object(backup_groups, "select_backup_plans", observe):
        if cold:
            operators._compile_expression.cache_clear()
        if memory:
            gc.collect()
            tracemalloc.start()
        try:
            start = time.perf_counter_ns()
            changed = solver.backup_plan_solver()
            value = (time.perf_counter_ns() - start) / 1e6
            if memory:
                value = tracemalloc.get_traced_memory()[1] / 1024
        finally:
            if memory:
                tracemalloc.stop()
    # The ordinary plan also evaluates projected products during dispatch.
    expected = 2 if any(bp.products for bp in solver.op_data.backup_plans) else 1
    if changed is not False or solver.tasks or len(selections) != expected:
        raise AssertionError(
            f"Expected {expected} stable selections: {changed=}, {len(solver.tasks)=}, {len(selections)=}"
        )
    data = solver.op_data
    if (
        any(
            selected.group_id != active.group_id
            or selected.conditions != active.conditions
            for selected in selections
        )
        or data.backup_group != active.group_id
        or data.plan_condition != active.conditions
    ):
        raise AssertionError("Group order or backup flags changed")
    return value


def compare(case, versions, repeats):
    solver, active = build(case)
    samples = {(name, mode): [] for name in versions for mode in ("cold", "warm")}
    for implementation in versions.values():
        sample(solver, active, implementation)
    for i in range(repeats):
        for mode in ("cold", "warm") if i % 2 == 0 else ("warm", "cold"):
            for name in versions if i % 2 == 0 else reversed(versions):
                elapsed = sample(solver, active, versions[name], cold=mode == "cold")
                samples[name, mode].append(elapsed)
    for (name, mode), values in samples.items():
        peak = sample(solver, active, versions[name], cold=mode == "cold", memory=True)
        p95 = sorted(values)[math.ceil(0.95 * repeats) - 1]
        print(
            f"{case} {name} {mode} n={repeats} P50 {statistics.median(values):.4f} ms "
            f"P95 {p95:.4f} ms peak {peak:.1f} KiB",
            flush=True,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, help="Trusted Git revision")
    parser.add_argument("--repeats", type=int, default=20)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("Expected at least one round")
    sys.path.insert(0, str(ROOT))
    with (
        tempfile.TemporaryDirectory(prefix="roster-groups-") as directory,
        patch.dict(os.environ, MOWER_DATA_DIR=directory),
        patch.dict(sys.modules, {"arknights_mower.utils.skland": MagicMock()}),
    ):
        from arknights_mower.utils import backup_groups
        from arknights_mower.utils.log import logger
        from arknights_mower.utils.news_checker import NewsChecker

        versions = {
            "base": baseline(args.base),
            "head": backup_groups.select_backup_plans,
        }
        with (
            patch.object(NewsChecker, "get_maintenance", return_value=None),
            patch.object(logger, "exception", side_effect=AssertionError),
        ):
            for case in ("ordinary", "chain", "legacy"):
                compare(case, versions, args.repeats)


if __name__ == "__main__":
    main()
