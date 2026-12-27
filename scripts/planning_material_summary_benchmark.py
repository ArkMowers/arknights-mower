"""Compare the offline growth summary POST against a trusted Git revision."""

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
from types import ModuleType
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SOURCE = "arknights_mower/utils/mastery_materials.py"


def baseline(revision):
    code = subprocess.check_output(
        ["git", "show", "--end-of-options", f"{revision}:{SOURCE}"],
        cwd=ROOT,
        timeout=30,
    )
    module = ModuleType("arknights_mower.utils.baseline_materials")
    exec(compile(code, f"{revision}:{SOURCE}", "exec"), module.__dict__)
    return module.plan_material_summary


def seed(directory, skills, size, mode):
    from arknights_mower.solvers import record
    from arknights_mower.utils.mastery_recommendation import UNTRAINABLE_CHAR_IDS
    from arknights_mower.utils.path import get_path

    definitions = skills["growth"]["characters"]
    ids = [
        cid
        for cid, op in skills["characters"].items()
        if op.get("skills")
        and len(op["skills"][0].get("levels", [])) == 3
        and len(definitions.get(cid, {}).get("phases", [])) == 3
        and cid not in UNTRAINABLE_CHAR_IDS
        and not definitions[cid].get("integrated_strategy")
    ]
    random.Random(42).shuffle(ids)
    if len(ids) < size:
        raise ValueError("Too few operators in the skill catalog")
    chars = []
    for index, cid in enumerate(ids):
        promoted = mode in ("mastery", "stocked") or (
            mode == "mixed" and index % 3 == 0
        )
        chars.append(
            {
                "id": cid,
                "level": 1,
                "evolvePhase": 2 if promoted else 0,
                "mainSkillLevel": 7 if promoted else 1,
                "skills": [{"level": 0} for _ in skills["characters"][cid]["skills"]],
            }
        )
    path = get_path("@app/tmp/cultivate.json")
    if path.parent.parent != Path(directory).resolve():
        raise RuntimeError("Expected an isolated Mower data directory")
    path.write_text(json.dumps({"data": {"characters": chars}}), encoding="utf-8")
    stock = {
        item["name"]: 50_000 if mode == "stocked" else 10
        for item in skills["items"].values()
    }
    record.save_inventory_counts(stock)
    return {
        "planned_skills": [f"{cid}_0" for cid in ids[:size]],
        "goals": [],
        "targets": {},
    }


def compare(client, payload, implementations, repeats, cold):
    from arknights_mower.utils import mastery_materials, mastery_recommendation

    samples = {name: [] for name in implementations}
    expected = None
    for cycle in range(-1, repeats + 1):
        for name in reversed(implementations) if cycle % 2 else implementations:
            with patch.object(
                mastery_materials, "plan_material_summary", implementations[name]
            ):
                if cold:
                    mastery_recommendation._skill_data_cache = None
                gc.collect()
                if cycle == repeats:
                    tracemalloc.start()
                start = time.perf_counter_ns()
                response = client.post(
                    "/mastery-t3-summary", json=payload, headers={"token": "offline"}
                )
                body = response.data
                elapsed = (time.perf_counter_ns() - start) / 1e6
                if cycle == repeats:
                    peak = tracemalloc.get_traced_memory()[1]
                    tracemalloc.stop()
                    wall = sorted(samples[name])
                    print(
                        f"  {name} P50 {statistics.median(wall):.2f} ms "
                        f"P95 {wall[math.ceil(0.95 * repeats) - 1]:.2f} ms "
                        f"peak Python allocations {peak / 2**20:.2f} MiB"
                    )
                elif cycle >= 0:
                    samples[name].append(elapsed)
                if response.status_code != 200:
                    raise AssertionError(body)
                if expected is None:
                    expected = body
                elif expected != body:
                    raise AssertionError("Material summary response changed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, help="Trusted baseline revision")
    parser.add_argument("--repeats", type=int, default=20)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    sys.path.insert(0, str(ROOT))
    with (
        chdir(ROOT),
        tempfile.TemporaryDirectory(prefix="planning-summary-") as directory,
        patch.dict(os.environ, MOWER_DATA_DIR=directory),
        patch("socket.socket.connect", side_effect=AssertionError("Offline only")),
    ):
        from arknights_mower.utils import (
            growth,
            mastery_materials,
            mastery_recommendation,
            network_settings,
        )

        with patch.object(network_settings, "start_proxy_sync"):
            import server

        server.app.token = "offline"
        client = server.app.test_client()
        implementations = {
            "base": baseline(args.base),
            "head": mastery_materials.plan_material_summary,
        }
        skills = growth.growth_resources(mastery_recommendation.get_skill_data())
        for size, mode in [
            (1, "mastery"),
            (16, "growth"),
            (80, "mixed"),
            (80, "mastery"),
            (80, "stocked"),
            (320, "growth"),
        ]:
            payload = seed(directory, skills, size, mode)
            for cold in (True, False):
                print(size, mode, "cold skill data" if cold else "warm skill data")
                compare(client, payload, implementations, args.repeats, cold)


if __name__ == "__main__":
    main()
