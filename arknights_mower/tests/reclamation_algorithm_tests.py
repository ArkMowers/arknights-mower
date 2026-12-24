"""Fast taps belong to one Reclamation Algorithm run."""

from datetime import datetime
from threading import Event, current_thread
from types import SimpleNamespace

import pytest

from arknights_mower.solvers import reclamation_algorithm as ra
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.recognize import RecognizeError
from arknights_mower.utils.scene import Scene


@pytest.mark.parametrize("failure", [ValueError, MowerExit, RecognizeError, None])
def test_dialog_worker_stops_before_run_returns(monkeypatch, failure):
    tapped = Event()
    workers = []

    def tap(pos):
        workers.append(current_thread())
        tapped.set()
        solver.event.wait(2)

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
        if failure in (ValueError, MowerExit):
            with pytest.raises(failure, match="scene unavailable"):
                solver.run()
        else:
            solver.run()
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
