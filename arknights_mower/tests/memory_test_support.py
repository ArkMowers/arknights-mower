"""让峰值测试独占 tracemalloc，保留外部追踪器的分配记录和历史峰值。"""

import os
import subprocess
import sys
import tracemalloc
from pathlib import Path


def rerun_if_tracing(runner, test_id):
    """已有追踪器时仅在新进程中执行当前用例，失败直接传回调用方。"""
    if not tracemalloc.is_tracing():
        return False

    # 外部插件也可能在解释器启动后开启追踪，避免递归启动子进程。
    if os.environ.get("MOWER_MEMORY_TEST_CHILD"):
        raise RuntimeError("子进程中已有其他内存追踪器")
    env = os.environ.copy()
    env.pop("PYTHONTRACEMALLOC", None)
    env["MOWER_MEMORY_TEST_CHILD"] = "1"
    subprocess.run(
        [sys.executable, "-m", runner, test_id],
        cwd=Path(__file__).resolve().parents[2],
        env=env,
        timeout=60,
        check=True,
    )
    return True
