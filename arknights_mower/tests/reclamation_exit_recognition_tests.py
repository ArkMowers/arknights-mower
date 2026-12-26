from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Event, current_thread
from types import SimpleNamespace
from unittest.mock import Mock

import cv2
import numpy as np
import pytest

from arknights_mower.solvers import reclamation_algorithm as ra
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.image import loadres
from arknights_mower.utils.recognize import RecognizeError, Recognizer
from arknights_mower.utils.scene import Scene


@pytest.mark.parametrize(
    ("position", "expected"),
    [((76, 48), ((76, 48), (164, 124))), ((300, 200), None)],
)
def test_battle_exit_uses_only_the_grayscale_search_area(
    monkeypatch, position, expected
):
    frame = np.zeros((1080, 1920), dtype=np.uint8)
    button = loadres("ra/battle_exit", True)
    x, y = position
    h, w = button.shape
    frame[y : y + h, x : x + w] = button
    recognizer = Recognizer(Mock(), cv2.imencode(".png", frame)[1].tobytes())
    convert = Mock(wraps=cv2.cvtColor)
    mask = Mock(wraps=cv2.inRange)
    monkeypatch.setattr(cv2, "cvtColor", convert)
    monkeypatch.setattr(cv2, "inRange", mask)

    assert recognizer.find_ra_battle_exit() == expected
    convert.assert_not_called()
    mask.assert_not_called()


@pytest.mark.parametrize("failure", [ValueError, MowerExit, RecognizeError, None])
def test_dialog_worker_stops_before_run_returns(monkeypatch, failure):
    tapped, release = Event(), Event()
    workers = []

    def tap(pos):
        workers.append(current_thread())
        tapped.set()
        release.wait(5)

    def scene():
        if not tapped.is_set():
            return Scene.RA_GUIDE_DIALOG
        if failure:
            raise failure("scene unavailable")
        solver.deadline = datetime.min
        return Scene.INDEX

    def wait_for_tap(*args):
        assert tapped.wait(2)

    recog = SimpleNamespace(
        get_ra_scene=scene, check_current_focus=lambda: None, update=lambda: None
    )
    solver = ra.ReclamationAlgorithm(SimpleNamespace(tap=tap), recog)
    monkeypatch.setattr(solver, "sleep", wait_for_tap)
    monkeypatch.setattr(ra.config, "MAX_RETRYTIME", 1)
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            result = executor.submit(solver.run)
            try:
                assert tapped.wait(2)
                assert solver.event.wait(2)
                assert not result.done()
            finally:
                release.set()
            if failure in (ValueError, MowerExit):
                with pytest.raises(failure, match="scene unavailable"):
                    result.result(timeout=2)
            else:
                result.result(timeout=2)
        assert len(workers) == 1
        assert not workers[0].is_alive()
        assert solver.thread is None
    finally:
        solver.stop_fast_tap()


def test_thread_start_failure_propagates_without_joining_unstarted_worker(monkeypatch):
    class UnavailableThread(ra.Thread):
        def start(self):
            raise RuntimeError("cannot start tap worker")

    recog = SimpleNamespace(
        check_current_focus=lambda: None, get_ra_scene=lambda: Scene.RA_GUIDE_DIALOG
    )
    solver = ra.ReclamationAlgorithm(object(), recog)
    monkeypatch.setattr(ra, "Thread", UnavailableThread)
    with pytest.raises(RuntimeError, match="cannot start tap worker"):
        solver.run()
    assert solver.thread is None
