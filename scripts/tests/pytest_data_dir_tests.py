"""Each local pytest worker must start with a private Mower data directory."""

import atexit
import os
import runpy
from contextlib import ExitStack
from pathlib import Path

CONFTEST = Path(__file__).resolve().parents[2] / "conftest.py"


def test_workers_isolate_and_clean_up_inherited_data_directory(tmp_path, monkeypatch):
    def load_root():
        monkeypatch.setenv("MOWER_DATA_DIR", str(tmp_path))
        runpy.run_path(str(CONFTEST))
        return Path(os.environ["MOWER_DATA_DIR"])

    with ExitStack() as cleanup:
        monkeypatch.setattr(atexit, "register", cleanup.callback)
        monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
        assert load_root() == tmp_path
        monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw0")
        first = load_root()
        monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw1")
        second = load_root()
        assert len({tmp_path, first, second}) == 3
        assert first.is_dir() and second.is_dir()

    assert not first.exists() and not second.exists()
    assert tmp_path.is_dir()
