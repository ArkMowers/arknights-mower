"""Offline comparison with a trusted baseline. Run from the repository root."""

import json
import logging
import subprocess
import sys
import tracemalloc
from pathlib import Path
from time import perf_counter_ns
from types import ModuleType

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SOURCE = "arknights_mower/utils/detector.py"
FIXTURES = ROOT / "arknights_mower/tests/fixtures/infra"


def replay(revision, index):
    sys.path.insert(0, str(ROOT))
    from arknights_mower.utils import detector

    source = subprocess.check_output(
        ["git", "show", "--end-of-options", f"{revision}:{SOURCE}"],
        cwd=ROOT,
        timeout=30,
    )
    baseline = ModuleType("arknights_mower.utils.baseline_detector")
    baseline.__package__ = "arknights_mower.utils"
    exec(compile(source, SOURCE, "exec"), baseline.__dict__)

    detector.logger.setLevel(logging.WARNING)
    cv2.setNumThreads(1)
    frames = {}
    for name in ("base_main", "recycle_todo", "recycle_reward", "order_todo"):
        encoded = np.frombuffer((FIXTURES / f"{name}.png").read_bytes(), np.uint8)
        frames[name] = cv2.cvtColor(cv2.imdecode(encoded, 1), cv2.COLOR_BGR2RGB)
    frames["black"] = np.zeros_like(frames["base_main"])
    frames["narrow_margin"] = np.zeros_like(frames["base_main"])
    frames["narrow_margin"][1:4, -2] = (99, 101, 102)
    expected = {"base_main": (1909, 140), "narrow_margin": (1908, 2)}
    for frame in frames.values():
        frame.flags.writeable = False

    results = {}
    versions = (baseline.infra_notification, detector.infra_notification)
    for run in range(11):
        for i in (0, 1) if (index + run) % 2 == 0 else (1, 0):
            detect = versions[i]
            for name, frame in frames.items():
                start = perf_counter_ns()
                point = detect(frame)
                elapsed = perf_counter_ns() - start
                if point != expected.get(name):
                    raise AssertionError((i, name, point))
                results.setdefault(name, [[], []])[i].append(elapsed / 1000)
    for name, frame in frames.items():
        for i, detect in enumerate(versions):
            tracemalloc.start()
            try:
                detect(frame)
                results[name][i].append(tracemalloc.get_traced_memory()[1])
            finally:
                tracemalloc.stop()
    return results


def compare(revision):
    samples = [
        json.loads(
            subprocess.check_output(
                [sys.executable, __file__, revision, str(i)], timeout=60
            )
        )
        for i in range(20)
    ]
    print(sys.version, "NumPy", np.__version__, "OpenCV", cv2.__version__)
    print("frame / version / first pass P50 P95 (us) / warm P50 P95 (us) / peak (B)")
    for name in samples[0]:
        for i, label in enumerate(("base", "worktree")):
            data = np.array([sample[name][i] for sample in samples])
            cold = np.percentile(data[:, 0], [50, 95])
            warm = np.percentile(data[:, 1:-1], [50, 95])
            print(name, label, *cold.round(2), *warm.round(2), int(data[:, -1].max()))


if __name__ == "__main__":
    if len(sys.argv) == 2:
        compare(sys.argv[1])
    elif len(sys.argv) == 3:
        print(json.dumps(replay(sys.argv[1], int(sys.argv[2]))))
    else:
        sys.exit(f"Usage: {sys.argv[0]} TRUSTED_BASE_COMMIT")
