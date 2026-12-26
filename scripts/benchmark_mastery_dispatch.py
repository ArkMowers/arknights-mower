"""Compare automatic mastery admission against a trusted Git revision offline."""

import argparse
import gc
import json
import math
import os
import random
import statistics
import subprocess
import sys
import tempfile
import time
import tracemalloc
from contextlib import chdir
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
MODULE = "arknights_mower.utils.mastery_recommendation"
SOURCE = "arknights_mower/utils/mastery_recommendation.py"


def baseline(revision):
    source = subprocess.check_output(
        ["git", "show", "--end-of-options", f"{revision}:{SOURCE}"],
        cwd=ROOT,
        timeout=30,
    )
    module = ModuleType("arknights_mower.utils.baseline_recommendation")
    exec(compile(source, f"{revision}:{SOURCE}", "exec"), module.__dict__)
    return module


def seed(directory, skills, size, count, full):
    from arknights_mower.solvers import record
    from arknights_mower.utils import mastery_db, mastery_recommendation
    from arknights_mower.utils.path import get_path

    definitions = skills["growth"]["characters"]
    ids = [
        cid
        for cid, char in skills["characters"].items()
        if char.get("skills")
        and len(definitions.get(cid, {}).get("phases", [])) >= 3
        and cid not in mastery_recommendation.UNTRAINABLE_CHAR_IDS
    ]
    random.Random(999).shuffle(ids)
    eligible = set(ids)
    ids.extend(cid for cid in definitions if cid not in eligible)
    characters, plans = [], []
    for j, cid in enumerate(ids[:size]):
        promoted = j % 3 != 2 and cid in eligible
        info = skills["characters"].get(cid, {})
        levels = []
        for index, skill in enumerate(info.get("skills", [])):
            level = (index + j) % 4 if promoted else 0
            levels.append({"id": skill.get("skillId"), "level": level})
            if promoted and level < 3 and skill.get("levels") and len(plans) < count:
                plans.append((len(plans) + 1, cid, index, len(plans), info["name"]))
        characters.append(
            {
                "id": cid,
                "evolvePhase": 2 if promoted else 0,
                "level": 40 if promoted else 1,
                "mainSkillLevel": 7 if promoted else 1,
                "skills": levels,
                "equips": [],
            }
        )
    stock = {
        iid: 99_999_999
        if full
        else (10_000_000 if iid == "4001" else 30 if j % 3 else 0)
        for j, iid in enumerate(skills["items"])
    }
    named = {skills["items"][iid]["name"]: value for iid, value in stock.items()}
    box = {
        "characters": characters,
        "items": [{"id": k, "count": v} for k, v in stock.items()],
    }
    path = get_path("@app/tmp/cultivate.json")
    if path.parent.parent != Path(directory).resolve():
        raise RuntimeError("Expected an isolated Mower data directory")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"code": 0, "data": box}), encoding="utf-8")
    record.save_inventory_counts(named)
    with mastery_db._conn() as conn:
        conn.execute("DELETE FROM mastery_plan")
        conn.executemany(
            "INSERT INTO mastery_plan (id,char_id,skill_index,priority,char_name,"
            "target_level,status,skill_name) VALUES (?,?,?,?,?,3,'idle','技能')",
            plans,
        )
        conn.commit()
    print(f"BOX {len(characters)}, plans {len(plans)}, full stock {full}")
    return named


def compare(modules, repeats, inventory):
    from arknights_mower.utils import config, mastery_db
    from arknights_mower.views import mastery

    sent = []
    scheduler = SimpleNamespace(_dispatch_scan_start_tasks=sent.append)
    main = SimpleNamespace(base_scheduler=scheduler)
    expected = None
    samples = {name: [] for name in modules}
    with (
        patch.dict(sys.modules, {"arknights_mower.__main__": main}),
        patch.object(mastery, "_refresh_cultivate", lambda: True),
    ):
        # Two warm-ups per implementation, then alternate which one runs first.
        # The separate allocation pass never contributes a latency sample.
        for cycle in range(-2, repeats + 1):
            order = reversed(modules) if cycle % 2 else modules
            for name in order:
                module = modules[name]
                sys.modules[MODULE] = module
                sent.clear()
                config.wake_scheduler.clear()
                gc.collect()
                if cycle == repeats:
                    tracemalloc.start()
                start = time.perf_counter_ns()
                cpu = time.process_time_ns()
                if inventory is None:
                    result = mastery._dispatch_new_plans_immediately()
                else:
                    result = module.auto_schedule_mastery_tasks(inventory=inventory)
                cpu = (time.process_time_ns() - cpu) / 1e6
                elapsed = (time.perf_counter_ns() - start) / 1e6
                if cycle == repeats:
                    peak = tracemalloc.get_traced_memory()[1] / 2**20
                    tracemalloc.stop()
                elif cycle >= 0:
                    samples[name].append((elapsed, cpu))
                if not (result["scheduled"] or result["skipped"]):
                    raise AssertionError("No plans reached admission")
                if inventory is None and (
                    sent != [result["scheduled"]]
                    or config.wake_scheduler.is_set() != bool(result["scheduled"])
                ):
                    raise AssertionError("Unexpected scheduler handoff")
                queue = [
                    (p["id"], p["priority"], p["status"])
                    for p in mastery_db.get_all_plans()
                ]
                if expected is None:
                    expected = result, queue
                elif expected != (result, queue):
                    raise AssertionError("Admission or queue changed")
                if cycle == repeats:
                    wall, cpu_times = zip(*samples[name])
                    p95 = sorted(wall)[math.ceil(0.95 * repeats) - 1]
                    print(
                        f"{name} P50 {statistics.median(wall):.2f} ms, P95 {p95:.2f} ms, "
                        f"mean CPU {statistics.mean(cpu_times):.2f} ms, "
                        f"peak Python allocations {peak:.2f} MiB"
                    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, help="Trusted baseline revision")
    parser.add_argument("--repeats", type=int, default=24)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    sys.path.insert(0, str(ROOT))
    with (
        chdir(ROOT),
        tempfile.TemporaryDirectory(prefix="mastery-dispatch-") as directory,
        patch.dict(os.environ, MOWER_DATA_DIR=directory),
    ):
        from arknights_mower.utils import growth, mastery_recommendation

        older = baseline(args.base)
        older._skill_data_cache = mastery_recommendation.get_skill_data()
        skills = growth.growth_resources(older._skill_data_cache)
        modules = {"base": older, "current": mastery_recommendation}
        for size, count, full in [(24, 1, True), (128, 12, False), (400, 32, True)]:
            seed(directory, skills, size, count, full)
            compare(modules, args.repeats, None)
        stock = seed(directory, skills, 443, 96, False)
        compare(modules, args.repeats, stock)


if __name__ == "__main__":
    main()
