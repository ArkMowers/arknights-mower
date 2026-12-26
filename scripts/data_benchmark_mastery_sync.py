"""Compare mastery completion and local /cultivate-fetch requests offline.

Only the two mastery sync functions come from the trusted baseline revision.
Cold requests reset the skill catalog and SQLite schema guards. They retain
the interpreter and OS file caches. Each sample starts with the same database.
"""

import argparse
import gc
import json
import math
import os
import random
import shutil
import socket
import sqlite3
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
NOW = 1_800_000_000
SOURCE = "arknights_mower/utils/mastery_db.py"


def baseline(revision):
    source = subprocess.check_output(
        ["git", "show", "--end-of-options", f"{revision}:{SOURCE}"],
        cwd=ROOT,
        timeout=30,
    )
    module = ModuleType("arknights_mower.utils.baseline_mastery_db")
    exec(compile(source, f"{revision}:{SOURCE}", "exec"), module.__dict__)
    return module


def seed(size, mastered, newly_completed):
    from arknights_mower.utils import mastery_db, mastery_recommendation

    skills = mastery_recommendation.get_skill_data()
    roster = list(skills["characters"].items())[:size]
    keys = [
        (cid, i)
        for cid, char in roster
        for i, skill in enumerate(char.get("skills", [])[:3])
        if skill.get("levels")
    ]
    random.Random(436).shuffle(keys)
    done = set(keys[:mastered])
    assert len(done) == mastered and len(keys) >= mastered + 5
    characters = [
        {
            "id": cid,
            "level": 50,
            "evolvePhase": 2,
            "mainSkillLevel": 7,
            "skills": [
                {"id": skill["skillId"], "level": 3 if (cid, i) in done else 0}
                for i, skill in enumerate(char.get("skills", []))
            ],
        }
        for cid, char in roster
    ]
    with mastery_db._conn() as conn:
        conn.executemany(
            "INSERT INTO mastery_plan(id, char_id, skill_index, status, target_level) "
            "VALUES(?,?,?,?,3)",
            [
                (
                    j + 1,
                    cid,
                    i,
                    "training"
                    if j < newly_completed
                    else "completed"
                    if j < mastered
                    else "idle",
                )
                for j, (cid, i) in enumerate(keys[: mastered + 5])
            ],
        )
        conn.commit()
    return {
        "code": 0,
        "data": {
            "characters": characters,
            "items": [{"id": iid, "count": 30} for iid in skills["items"]],
            "building": {"hire": {"level": 3}},
        },
    }


def check_result(result, phase, db_path, mastered, newly_completed):
    from arknights_mower.utils import config, mastery_db

    if phase == "db":
        assert result == newly_completed
        output = result
    else:
        assert result.json["success"], result.json
        assert config.wake_scheduler.is_set() == bool(newly_completed)
        output = (
            result.json,
            db_path.with_name("cultivate.json").read_bytes(),
            db_path.with_name("growth_history.json").read_bytes(),
        )
    with mastery_db._conn() as conn:
        plans = list(conn.execute("SELECT * FROM mastery_plan ORDER BY id"))
        stock = list(conn.execute("SELECT * FROM inventory ORDER BY item_name"))
        assert sum(row["status"] == "completed" for row in plans) == mastered
        markers = list(
            conn.execute("SELECT * FROM workshop_inventory_updates ORDER BY item_name")
        )
    assert {row["observed_at"] for row in markers} == {
        NOW - 86400 if phase == "db" else NOW
    }
    return output, plans, stock, markers


def measure(client, module, response, phase, allocations):
    from arknights_mower.solvers import record
    from arknights_mower.utils import config, mastery_db, mastery_recommendation

    config.wake_scheduler.clear()
    record.workshop_inventory_changed.clear()
    if phase == "cold":
        module._tables_created.clear()
        record._tables_created = False
        mastery_recommendation._skill_data_cache = None
    with (
        patch.object(
            mastery_db,
            "has_synced_mastery_completion",
            module.has_synced_mastery_completion,
        ),
        patch.object(
            mastery_db,
            "complete_synced_mastery_plans",
            module.complete_synced_mastery_plans,
        ),
    ):
        gc.collect()
        if allocations:
            tracemalloc.start()
        start = time.perf_counter_ns()
        if phase == "db":
            result = module.complete_synced_mastery_plans(response["data"])
        else:
            result = client.get("/cultivate-fetch")
        elapsed = (time.perf_counter_ns() - start) / 1e6
        if allocations:
            peak = tracemalloc.get_traced_memory()[1] / 2**20
            tracemalloc.stop()
            return result, peak
        return result, elapsed


def initial_database(directory):
    from arknights_mower.solvers import record
    from arknights_mower.utils.path import get_path

    db_path = get_path("@app/tmp/data.db")
    if db_path.parent.parent != Path(directory).resolve():
        raise RuntimeError("Expected an isolated Mower data directory")
    prior = {"技巧概要·卷3": 15}
    record.save_inventory_counts(
        prior, scanned_counts={}, cloud_counts=prior, cloud_at=NOW - 86400
    )
    shutil.copyfile(db_path, db_path.with_name("initial.db"))
    return db_path


def compare(client, base, case, repeats, db_path):
    from arknights_mower.solvers import cultivate_depot as sync
    from arknights_mower.utils import growth, mastery_db, mastery_recommendation

    shutil.copyfile(db_path.with_name("initial.db"), db_path)
    mastery_db._tables_created.clear()
    size, mastered, newly_completed = case
    response = seed(*case)
    rarities = growth.statistics(
        response["data"]["characters"], mastery_recommendation.get_skill_data()
    )
    history = json.dumps([{"time": NOW - 86400, "rarities": rarities}]).encode()
    fixture = db_path.with_name("fixture.db")
    shutil.copyfile(db_path, fixture)
    modules = {"base": base, "head": mastery_db}
    print(
        f"roster={size} mastered={mastered} plans={mastered + 5} new={newly_completed}"
    )

    def request(*args, **kwargs):
        return SimpleNamespace(json=lambda: response)

    with patch.object(sync, "request_with_retry", request):
        for phase in ("db", "cold", "warm"):
            samples = {name: [] for name in modules}
            expected = None
            # Warm up once, alternate first runner, then trace allocations separately.
            for cycle in range(-1, repeats + 1):
                for name in reversed(modules) if cycle % 2 else modules:
                    shutil.copyfile(fixture, db_path)
                    db_path.with_name("growth_history.json").write_bytes(history)
                    result, value = measure(
                        client, modules[name], response, phase, cycle == repeats
                    )
                    state = check_result(
                        result, phase, db_path, mastered, newly_completed
                    )
                    if expected is None:
                        expected = state
                    assert state == expected
                    if cycle == repeats:
                        values = samples[name]
                        p95 = sorted(values)[math.ceil(0.95 * repeats) - 1]
                        print(
                            f"{phase} {name}: P50 {statistics.median(values):.2f} ms "
                            f"P95 {p95:.2f} ms Python peak {value:.3f} MiB",
                            flush=True,
                        )
                    elif cycle >= 0:
                        samples[name].append(value)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, help="Trusted baseline revision")
    parser.add_argument("--repeats", type=int, default=24)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    sys.path.insert(0, str(ROOT))
    print(sys.version, sqlite3.sqlite_version, flush=True)
    with (
        chdir(ROOT),
        tempfile.TemporaryDirectory(prefix="data-sync-") as directory,
        patch.dict(os.environ, MOWER_DATA_DIR=directory),
        patch.object(socket.socket, "connect", side_effect=AssertionError("offline")),
        patch.object(socket, "getaddrinfo", side_effect=AssertionError("offline")),
    ):
        from arknights_mower.solvers import cultivate_depot as sync
        from arknights_mower.utils import config, network_settings, yituliu_sync

        with patch.object(network_settings, "start_proxy_sync"):
            import server

        account = SimpleNamespace(cultivate_select=True)
        bindings = [{"gameId": 1, "isOfficial": True, "uid": "test"}]
        with (
            patch.object(config.conf, "skland_info", [account]),
            patch.object(sync, "log", lambda item: ""),
            patch.object(sync, "get_cred_by_token", lambda _: {}),
            patch.object(sync.cultivate, "save_param", lambda *a: None),
            patch.object(sync, "get_binding_list", lambda _: bindings),
            patch.object(sync, "time", lambda: NOW),
            patch.object(yituliu_sync, "sync_after_cultivate", lambda _: None),
        ):
            client = server.app.test_client()
            base = baseline(args.base)
            db_path = initial_database(directory)
            for case in [(32, 8, 0), (350, 400, 1), (407, 900, 0)]:
                compare(client, base, case, args.repeats, db_path)


if __name__ == "__main__":
    main()
