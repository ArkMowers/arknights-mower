"""Compare mood report HTTP responses against a trusted revision on isolated SQLite files."""

import argparse
import gc
import json
import math
import os
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
import tracemalloc
from contextlib import chdir, closing
from datetime import datetime, timedelta
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SERIES = "/record/mood-series"
REPORT = "/record/getMoodRatios"


def baseline(revision, name):
    path = f"arknights_mower/solvers/{name}.py"
    source = subprocess.check_output(
        ["git", "show", "--end-of-options", f"{revision}:{path}"],
        cwd=ROOT,
        timeout=30,
    )
    module = ModuleType(f"baseline_{name}")
    exec(compile(source, f"{revision}:{path}", "exec"), module.__dict__)
    return module


def observations(samples, events, zero):
    anchor = datetime.now().replace(hour=0, minute=0, second=0, microsecond=123456)
    for step in reversed(range(samples)):
        instant = anchor - timedelta(minutes=30 * step)
        for i in range(64):
            name = f"干员{i}" if i else "菲亚梅塔"
            room = "dormitory_1" if (step + i) % 12 < 3 else "room_1_3"
            mood = (step + i + 7) % 24 if zero else 5
            previous = room if mood else ""
            stamp = str(instant + timedelta(milliseconds=i))
            row = (name, previous, room, i < 32, f"组{i // 3}", mood, stamp)
            if events:
                charge = i == 0 and step % 24 == 0
                row += (
                    "夕" if charge else None,
                    "fiammetta_charge" if charge else None,
                )
            yield row


def seed(path, schema, samples, zero=True):
    from arknights_mower.solvers import record

    events = schema != "seven"
    with closing(sqlite3.connect(path)) as db, db:
        if schema == "indexed":
            record._tables_created = False
            record._ensure_tables(db)
        else:
            fields = ", related_operator TEXT, mood_event TEXT" if events else ""
            db.execute(
                "CREATE TABLE agent_action (name TEXT, agent_current_room TEXT, "
                "current_room TEXT, is_high INTEGER, agent_group TEXT, mood REAL, "
                f"current_time TEXT{fields})"
            )
        columns = 'name, agent_current_room, current_room, is_high, agent_group, mood, "current_time"'
        if events:
            columns += ", related_operator, mood_event"
        placeholders = ",".join("?" * (9 if events else 7))
        db.executemany(
            f"INSERT INTO agent_action ({columns}) VALUES ({placeholders})",
            observations(samples, events, zero),
        )


def compare(modules, source, target, route, params, repeats):
    import arknights_mower.solvers as solvers
    from server import app

    timings = {name: [[], []] for name in modules}
    expected = None
    print(source.stem, route, params, flush=True)
    for cycle in range(repeats + 1):
        for name in reversed(modules) if cycle % 2 else modules:
            record, mood = modules[name]
            shutil.copyfile(source, target)
            record._tables_created = False
            client = app.test_client()
            with (
                patch.object(solvers, "record", record),
                patch.dict(
                    sys.modules, {"arknights_mower.solvers.mood_history_query": mood}
                ),
            ):
                gc.collect()
                for request in range(2):
                    if cycle == repeats:
                        tracemalloc.start()
                    start = time.perf_counter_ns()
                    response = client.get(route, query_string=params)
                    elapsed = (time.perf_counter_ns() - start) / 1e6
                    if cycle == repeats:
                        peak = tracemalloc.get_traced_memory()[1] / 2**20
                        tracemalloc.stop()
                    else:
                        timings[name][request].append(elapsed)
                    if response.status_code != 200 or not response.data:
                        raise AssertionError(response.status_code)
                    if expected is None:
                        if not response.json:
                            raise AssertionError("Empty report")
                        expected = response.data
                    if response.data != expected:
                        raise AssertionError("Mood report changed")
                    if cycle == repeats:
                        values = timings[name][request]
                        p95 = sorted(values)[math.ceil(0.95 * repeats) - 1]
                        print(
                            f"{name} request {request + 1} P50 {statistics.median(values):.2f} ms, "
                            f"P95 {p95:.2f} ms, peak Python allocations {peak:.2f} MiB",
                            flush=True,
                        )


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
        tempfile.TemporaryDirectory(prefix="storage-mood-") as directory,
        patch.dict(os.environ, MOWER_DATA_DIR=directory),
    ):
        from arknights_mower.solvers import mood_history_query, record
        from arknights_mower.utils.path import get_path

        with (
            patch("threading.Thread.start"),
            patch("arknights_mower.utils.network_settings.start_proxy_sync"),
        ):
            import server  # noqa: F401

        target = get_path("@app/tmp/data.db")
        root = Path(directory).resolve()
        if target.parent.parent != root:
            raise RuntimeError("Expected an isolated Mower database")
        datetime.strptime("00", "%S")
        older = baseline(args.base, "mood_history_query")
        with patch.dict(sys.modules, {mood_history_query.__name__: older}):
            previous = baseline(args.base, "record")
        modules = {"base": (previous, older), "current": (record, mood_history_query)}
        names = {
            "names": json.dumps(
                ["菲亚梅塔", "干员1", "干员2", "干员3"], ensure_ascii=False
            )
        }
        for samples in (64, 768):
            for schema in ("indexed", "seven", "nine", "single"):
                source = root / f"{schema}-{64 * samples}.db"
                single = schema == "single"
                seed(source, "seven" if single else schema, samples, not single)
                params = {"names": '["干员1"]'} if single else names
                compare(modules, source, target, SERIES, params, args.repeats)
                if schema == "indexed":
                    for options in ({"include_work_rest": "false"}, {}):
                        compare(modules, source, target, REPORT, options, args.repeats)


if __name__ == "__main__":
    main()
