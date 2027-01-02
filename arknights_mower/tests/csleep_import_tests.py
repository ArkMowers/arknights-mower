"""Cold imports must not start configuration migration for unrelated I/O."""

import os
import subprocess
import sys
from pathlib import Path
from threading import Event
from unittest.mock import patch

import pytest


def _check_cold_start():
    import numpy as np

    from arknights_mower.utils import ocr_shared, rapidocr

    rapidocr.initialize_ocr()
    assert isinstance(rapidocr.engine, ocr_shared.SharedOCREngine)
    image = np.zeros((2, 3), dtype=np.uint8)
    with (
        patch.object(ocr_shared, "monotonic", return_value=10),
        patch.object(
            ocr_shared, "open_service", side_effect=ConnectionError
        ) as connect,
    ):
        with pytest.raises(ConnectionError):
            rapidocr.engine(image)
        connect.assert_called_once_with(rapidocr.engine.directory, 70)

        from arknights_mower.utils.csleep import MowerExit, cancellation_scope
        from arknights_mower.utils.device.io_budget import (
            budget_sleep,
            device_io_budget,
            touch_release_budget,
        )

        with device_io_budget(lambda: 0.5), pytest.raises(ConnectionError):
            rapidocr.engine(image)
        assert connect.call_count == 2
        connect.assert_called_with(rapidocr.engine.directory, 10.5)

    with cancellation_scope(lambda: True):
        with touch_release_budget():
            budget_sleep(0)
        with pytest.raises(MowerExit):
            budget_sleep(0)
    assert "arknights_mower.utils.config" not in sys.modules


def test_shared_ocr_and_scoped_wait_leave_legacy_plan_untouched(tmp_path):
    # A fresh interpreter keeps prior imports in the test process from hiding writes.
    legacy = tmp_path / "plan.json"
    legacy.write_text("{invalid", encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            "from arknights_mower.tests.csleep_import_tests import _check_cold_start; "
            "_check_cold_start()",
        ],
        cwd=Path(__file__).resolve().parents[2],
        env=dict(
            os.environ,
            MOWER_DATA_DIR=str(tmp_path),
            MOWER_MANAGED="0",
            MOWER_OCR_MODE="shared",
        ),
        capture_output=True,
        timeout=20,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    assert legacy.read_text(encoding="utf-8") == "{invalid"
    assert not (tmp_path / "config").exists()


def test_default_check_uses_current_stop_event_after_scope(monkeypatch):
    from arknights_mower.utils import config
    from arknights_mower.utils.csleep import MowerExit, cancellation_scope, csleep

    monkeypatch.setattr(config, "stop_mower", Event())
    csleep(0)
    stopped = Event()
    stopped.set()
    with cancellation_scope(lambda: False):
        monkeypatch.setattr(config, "stop_mower", stopped)
        csleep(0)
    with pytest.raises(MowerExit):
        csleep(0)
