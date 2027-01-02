"""离线交替回放当前工作树与可信的本地 Git 版本，不连接设备。"""

import logging
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from time import perf_counter_ns
from types import ModuleType, SimpleNamespace

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "arknights_mower/tests/fixtures"
FRAMES = (
    "selection/trade_restore_original_20261029.jpg",
    "selection/dorm4_sidebar_open_20261123.jpg",
    "selection/training_trainee_transition_20261123.jpg",
    "selection/staffing_secondary_confirm_20261024.jpg",
    "depot_all_20261018.jpg",
    "credit_shop/shop_ready_20261031_071521.jpg",
    "credit_shop/shop_sugar_reward_20261031_071525.jpg",
    "terminal/seven_tabs_20261118.jpg",
)


def baseline(revision, name):
    path = f"arknights_mower/utils/{name}.py"
    source = subprocess.check_output(
        ["git", "show", "--end-of-options", f"{revision}:{path}"], cwd=ROOT, timeout=30
    )
    module = ModuleType(f"arknights_mower.utils.baseline_{name}")
    sys.modules[module.__name__] = module
    exec(compile(source, path, "exec"), module.__dict__)
    return module


def compare(label, prepare):
    samples = [[], []]
    for i in range(12):
        results = []
        for index in (i % 2, 1 - i % 2):
            # 每次生成新的识别器，避免场景缓存命中。解码和初始化不计时。
            run = prepare(index)
            cv2.setRNGSeed(18)
            start = perf_counter_ns()
            result = run()
            elapsed = (perf_counter_ns() - start) / 1e6
            if i >= 2:
                samples[index].append(elapsed)
            results.append(result)
        if results[0] != results[1]:
            raise AssertionError((label, results))
    before, after = np.percentile(samples, [50, 95], axis=1).T
    print(label, *before.round(2), *after.round(2), f"{before[0] / after[0]:.2f}x")


def replay(revision):
    sys.path.insert(0, str(ROOT))
    from arknights_mower.utils import character_recognize, recognize
    from arknights_mower.utils.image import bytes2img

    logging.disable(logging.CRITICAL)
    scenes = (baseline(revision, "recognize"), recognize)
    names = (baseline(revision, "character_recognize"), character_recognize)
    device = SimpleNamespace(check_current_focus=lambda: False)
    print(
        "OpenCV",
        cv2.__version__,
        "threads",
        cv2.getNumThreads(),
        "NumPy",
        np.__version__,
    )
    print("frame / base P50 P95 (ms) / current P50 P95 (ms) / P50 speedup")
    for path in FRAMES:
        rgb = bytes2img((FIXTURES / path).read_bytes())
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)

        def scene(index):
            reader = scenes[index].Recognizer(device)
            reader.set_frame((None, rgb, gray))
            return reader.get_scene

        compare(path, scene)
        if path == FRAMES[0]:
            for cold in (True, False):

                def read_names(index):
                    if cold:
                        names[index]._match_name_template.cache_clear()
                    return lambda: names[index].operator_list(rgb)

                compare("names (cold)" if cold else "names (warm)", read_names)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(
            "Usage: python scripts/vision_benchmark_scenes.py TRUSTED_BASE"
        )
    with tempfile.TemporaryDirectory() as data_dir:
        os.environ["MOWER_DATA_DIR"] = data_dir
        replay(sys.argv[1])
