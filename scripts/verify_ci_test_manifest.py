"""Check the actual pytest arguments independently of the CI file selector."""

import argparse
import os
from collections import Counter
from configparser import ConfigParser
from fnmatch import fnmatchcase
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = {
    "arknights_mower/tests/ai_prompt_contract_tests.py",
    "arknights_mower/tests/calculated_mood_tests.py",
    "arknights_mower/tests/conf_cache_header_tests.py",
    "arknights_mower/tests/gui_storage_tests.py",
    "arknights_mower/tests/mastery_task_contract_tests.py",
    "arknights_mower/tests/ui_state_tests.py",
    "arknights_mower/tests/web_routing_tests.py",
}
DELEGATED = {
    "arknights_mower/tests/shared_ocr_tests.py",
    "arknights_mower/tests/software_update_transaction_tests.py",
}


def configured_files(root):
    def fail(error):
        raise error

    config = ConfigParser(interpolation=None)
    config.read(root / "pytest.ini", encoding="utf-8")
    patterns = config["pytest"]["python_files"].split()
    return {
        (Path(directory) / name).relative_to(root).as_posix()
        for base in config["pytest"]["testpaths"].split()
        for directory, _, names in os.walk(root / base, onerror=fail)
        for name in names
        if any(fnmatchcase(name, pattern) for pattern in patterns)
    }


def verify(inventory, files, *, index, total, backend, update):
    if not 0 <= index < total:
        raise ValueError("invalid job index or count")
    if backend == "false":
        if total != 1 or not FRONTEND <= inventory:
            raise ValueError("incomplete frontend test scope")
        inventory = FRONTEND
    elif update != "false":
        if not DELEGATED <= inventory:
            raise ValueError("missing native compatibility suites")
        inventory = inventory - DELEGATED

    # Job position comes from Actions, not the selector's shard argument.
    expected = Counter(
        name for i, name in enumerate(sorted(inventory)) if i % total == index
    )
    actual = Counter(files)
    if not expected or actual != expected:
        missing, extra = expected - actual, actual - expected
        raise ValueError(
            f"job {index} of {total} has incorrect regression files, "
            f"missing {missing.total()} {missing.most_common(5)}, "
            f"extra {extra.total()} {extra.most_common(5)}"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", type=int, required=True)
    parser.add_argument("--total", type=int, required=True)
    parser.add_argument("--backend", required=True)
    parser.add_argument("--update", required=True)
    parser.add_argument("files", nargs="+")
    args = parser.parse_args()
    verify(configured_files(ROOT), **vars(args))
