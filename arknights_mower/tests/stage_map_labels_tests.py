from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import cv2
import numpy as np
import pytest

from arknights_mower.solvers import navigation
from arknights_mower.utils.stage_map_labels import read_map_stage_labels


def map_frame(*labels):
    frame = np.full((1080, 1920, 3), 127, np.uint8)
    for index, name in enumerate(labels):
        path = Path(__file__).parent / "fixtures/stage_map" / f"{name}.png"
        tile = cv2.cvtColor(cv2.imread(str(path)), cv2.COLOR_BGR2RGB)
        x = 100 + index * 360
        h, w = tile.shape[:2]
        frame[400 : 400 + h, x : x + w] = tile
    return frame


@pytest.mark.parametrize("code", ["OS-7", "OS-9", "OS-10", "OS-EX-8"])
def test_reads_full_label_at_its_visible_position(code):
    frame = map_frame("OS-9" if code == "OS-7" else "OS-7", code)
    x, y = dict(read_map_stage_labels(frame))[code]
    assert 460 < x < 680 and 400 < y < 490


@pytest.mark.parametrize("target", ["OS-1", "0S-7", "OS-1O", "OS-8", "OS-S-8"])
def test_similar_or_absent_code_never_selects_a_label(target):
    assert target not in dict(
        read_map_stage_labels(map_frame("OS-7", "OS-10", "OS-EX-8"))
    )


def test_duplicate_or_partially_hidden_label_is_inconclusive():
    assert [code for code, _ in read_map_stage_labels(map_frame("OS-9", "OS-9"))] == [
        "OS-9",
        "OS-9",
    ]
    frame = map_frame("OS-7")
    frame[435:475, 205:245] = 127
    assert not read_map_stage_labels(frame)


@pytest.mark.parametrize("using_template", [True, False])
def test_template_precedes_ocr_and_both_record_the_selected_point(using_template):
    solver = object.__new__(navigation.NavigationSolver)
    solver.recog = SimpleNamespace(
        img=map_frame("OS-7") if using_template else map_frame()
    )
    solver._suppress_nav_recording = False
    solver.wait_for_scene_stable = MagicMock()
    solver.collect_terminal_ocr_candidates = MagicMock(
        return_value=[{"text": "OS-7", "center": (300, 600)}]
    )
    solver.tap = MagicMock()
    solver.record_nav_step = MagicMock()
    solver.persist_nav_steps = MagicMock()
    assert solver.find_target_stage_after_entry("OS-7", max_swipes=0)
    if using_template:
        solver.collect_terminal_ocr_candidates.assert_not_called()
        point = dict(read_map_stage_labels(solver.recog.img))["OS-7"]
    else:
        solver.collect_terminal_ocr_candidates.assert_called_once()
        point = (300, 600)
    solver.tap.assert_called_once_with(point, interval=0.2)
    solver.record_nav_step.assert_called_once_with(
        "tap", pos=point, text="OS-7", success=True
    )
    solver.persist_nav_steps.assert_called_once()


def test_open_chapter_accepts_another_visible_code_before_map_ocr():
    from arknights_mower.solvers.activity_navigation import ActivityNavigation

    solver = MagicMock()
    solver.stage_meta = {}
    for name in ("is_stage_code", "stage_pattern_stem", "normalize_stage_text"):
        setattr(
            solver, name, getattr(navigation.NavigationSolver, name).__get__(solver)
        )
    solver.recog.img = map_frame("OS-EX-8")
    solver.tap_and_detect_page_move.return_value = True
    navigator = ActivityNavigation(solver, shop={})
    navigator.read = MagicMock(side_effect=[[[[(20, 30)] * 4, "变革之路", 1.0]]])
    assert navigator.open_chapter("变革之路", "OS-EX-1")
    navigator.read.assert_called_once()
    solver.tap_and_detect_page_move.assert_called_once_with(
        (20, 30), "变革之路", record_step=False
    )


def test_duplicate_template_and_ocr_matches_do_not_click():
    solver = object.__new__(navigation.NavigationSolver)
    solver.recog = SimpleNamespace(img=map_frame("OS-7", "OS-7"))
    solver.wait_for_scene_stable = MagicMock()
    solver.collect_terminal_ocr_candidates = MagicMock(
        return_value=[{"text": "OS-7", "center": (x, 500)} for x in (250, 850)]
    )
    solver.swipe_noinertia = MagicMock()
    solver.record_nav_step = MagicMock()
    solver.tap = MagicMock()
    assert not solver.find_target_stage_after_entry("OS-7", max_swipes=0)
    solver.tap.assert_not_called()


@pytest.mark.parametrize(
    "target,visible,vector",
    [("OS-10", "OS-7", (-800, 0)), ("OS-7", "OS-10", (800, 0))],
)
def test_swipes_toward_target_when_ocr_misreads_visible_chapter(
    target, visible, vector
):
    solver = object.__new__(navigation.NavigationSolver)
    solver.recog = SimpleNamespace(img=map_frame(visible))
    solver._suppress_nav_recording = True
    solver.wait_for_scene_stable = MagicMock()
    solver.collect_terminal_ocr_candidates = MagicMock(
        return_value=[{"text": visible.replace("O", "0"), "center": (200, 440)}]
    )
    solver.swipe_noinertia = MagicMock(
        side_effect=lambda *args: setattr(solver.recog, "img", map_frame(target))
    )
    solver.tap = MagicMock()
    solver.record_nav_step = MagicMock()
    assert solver.find_target_stage_after_entry(target, max_swipes=1)
    assert solver.swipe_noinertia.call_args.args[1] == vector
    solver.collect_terminal_ocr_candidates.assert_called_once()
    solver.tap.assert_called_once_with(
        dict(read_map_stage_labels(solver.recog.img))[target], interval=0.2
    )


def test_ocr_cannot_overrule_a_conflicting_code_on_the_same_plate():
    solver = object.__new__(navigation.NavigationSolver)
    solver.recog = SimpleNamespace(img=map_frame("OS-7"))
    point = dict(read_map_stage_labels(solver.recog.img))["OS-7"]
    solver.wait_for_scene_stable = MagicMock()
    solver.collect_terminal_ocr_candidates = MagicMock(
        return_value=[{"text": "0S-7", "center": point}]
    )
    solver.swipe_noinertia = MagicMock()
    solver.record_nav_step = MagicMock()
    solver.tap = MagicMock()
    assert not solver.find_target_stage_after_entry("0S-7", max_swipes=0)
    solver.tap.assert_not_called()


def activity_map_solver(monkeypatch, frames):
    solver = object.__new__(navigation.NavigationSolver)
    solver.stageType = "ACTIVITY"
    solver.recog = SimpleNamespace(img=None)
    solver._suppress_nav_recording = True
    solver.wait_for_scene_stable = MagicMock()
    solver.collect_terminal_ocr_candidates = MagicMock(return_value=[])
    solver.swipe_noinertia = MagicMock()
    solver.tap = MagicMock()
    monkeypatch.setattr(
        navigation, "read_map_stage_labels", MagicMock(side_effect=frames)
    )
    return solver


def distances(solver):
    return [call.args[1][0] for call in solver.swipe_noinertia.call_args_list]


def test_activity_short_corrections_then_scan_from_edge(monkeypatch):
    frames = [
        [(f"OS-{n}", (x, 400))]
        for n, x in [
            (6, 800),
            (8, 900),
            (6, 800),
            (2, 900),
            (2, 905),
            (2, 901),
            (4, 600),
            (7, 400),
        ]
    ]
    solver = activity_map_solver(monkeypatch, frames)
    assert solver.find_target_stage_after_entry("OS-7")
    assert distances(solver) == [-320, 320, 800, 800, 800, -800, -800]
    solver.tap.assert_called_once_with((400, 400), interval=0.2)


def test_activity_ocr_edge_requires_stationary_codes_and_positions(monkeypatch):
    solver = activity_map_solver(monkeypatch, [[]] * 8)
    solver.collect_terminal_ocr_candidates.side_effect = [
        [{"text": f"OS-{n}", "center": (x, 500)}]
        for n, x in [
            (1, 930),
            (1, 600),
            (2, 600),
            (2, 603),
            (2, 598),
            (1, 500),
            (1, 500),
            (1, 500),
        ]
    ]
    assert not solver.find_target_stage_after_entry("OS-8")
    assert distances(solver) == [-800] * 4 + [800] * 3
    solver.tap.assert_not_called()


def test_activity_scan_ignores_misleading_numbers_after_directional_limit(monkeypatch):
    frames = [[(f"OS-{n}", (500, 400))] for n in [1, 2, 3, 4, 5, 6, 6, 6, 5, 9]]
    solver = activity_map_solver(monkeypatch, frames)
    assert solver.find_target_stage_after_entry("OS-9")
    assert distances(solver) == [-800] * 7 + [800] * 2


def test_activity_stops_when_chapter_is_lost(monkeypatch):
    solver = activity_map_solver(
        monkeypatch, [[("OS-4", (500, 400))], [("OS-EX-7", (500, 400))]]
    )
    assert not solver.find_target_stage_after_entry("OS-7")
    assert distances(solver) == [-800]
    solver.tap.assert_not_called()


@pytest.mark.parametrize("limit", [0, 1, 3, 18])
def test_activity_swipe_limit_checks_last_frame_without_extra_drag(monkeypatch, limit):
    frames = [[("OS-1", (500 + 30 * i, 400))] for i in range(limit + 1)]
    solver = activity_map_solver(monkeypatch, frames)
    assert not solver.find_target_stage_after_entry("OS-7", max_swipes=limit)
    assert len(distances(solver)) == limit
    assert solver.wait_for_scene_stable.call_count == limit + 1
