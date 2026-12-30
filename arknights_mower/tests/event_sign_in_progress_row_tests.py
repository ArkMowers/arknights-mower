"""A partial login prefix retains the full connected progress row."""

import tracemalloc
from pathlib import Path

import cv2
import numpy as np
import pytest

from arknights_mower.solvers.event_sign_in_recognition import (
    _colored_centers,
    detect_progress,
)
from arknights_mower.tests.memory_test_support import rerun_if_tracing

FIXTURES = Path(__file__).parent / "fixtures/event_sign_in"


def frame(name):
    crop = cv2.cvtColor(
        cv2.imdecode(np.fromfile(FIXTURES / f"{name}.png", np.uint8), cv2.IMREAD_COLOR),
        cv2.COLOR_BGR2RGB,
    )
    image = np.zeros((1080, 1920, 3), np.uint8)
    image[205 : 205 + crop.shape[0], 650 : 650 + crop.shape[1]] = crop
    return image


def test_colored_centers_keep_brightness_and_channel_range_thresholds(request):
    if rerun_if_tracing("pytest", f"{request.node.path}::{request.node.name}"):
        return
    canvas = np.zeros((346, 1920, 3), np.uint8)
    band = canvas[:, 480:1882]
    for x, color in (
        (10, (140, 70, 90)),
        (50, (90, 140, 70)),
        (90, (0, 0, 255)),
        (130, (139, 0, 0)),
        (170, (71, 140, 90)),
        (210, (255, 255, 255)),
    ):
        band[20:32, x : x + 12] = color
    band.flags.writeable = False

    tracemalloc.start()
    try:
        centers = _colored_centers(band, (480, 108))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert sorted(centers) == [(496, 134), (536, 134), (576, 134)]
    assert peak < 4 * 1024 * 1024


@pytest.mark.parametrize("page", ["left", "right"])
def test_four_white_nodes_and_three_black_nodes_retain_all_seven_days(page):
    image = frame(f"seven_day_four_claimed_{page}")

    progress = detect_progress(image)

    assert progress is not None
    assert (progress.total_days, progress.unlocked_days) == (7, 4)
    assert len(progress.points) == 7
    assert abs(progress.points[0][0] - 697) <= 3
    assert abs(progress.points[-1][0] - 1757) <= 3


def test_supplied_last_day_highlight_preserves_the_complete_seven_day_row():
    # 2026-10-30 11:39:09 的现场截图裁剪，保留进度行及奖励卡片。
    image = frame("seven_day_seven_unclaimed_right_20261030")

    progress = detect_progress(image)

    assert progress is not None
    assert (progress.total_days, progress.unlocked_days) == (7, 7)
    np.testing.assert_allclose(
        progress.points,
        [(x, 248) for x in (698, 875, 1051, 1228, 1404, 1581, 1757)],
        atol=3,
        rtol=0,
    )


@pytest.mark.parametrize("day", [1, 2])
def test_gold_highlight_counts_but_future_blue_points_do_not(day):
    image = frame("seven_day_new_year_claimed_20261230")
    center = (709, 256) if day == 1 else (886, 256)
    if day == 2:
        cv2.line(image, (709, 256), center, (255, 255, 255), 5, cv2.LINE_AA)
    cv2.circle(image, center, 11, (220, 152, 5), -1, cv2.LINE_AA)

    progress = detect_progress(image)

    assert progress is not None
    assert (progress.total_days, progress.unlocked_days) == (7, day)


@pytest.mark.parametrize("shift", [-6, 3])
@pytest.mark.parametrize("jpeg", [False, True], ids=["rgb", "jpeg"])
def test_new_year_white_endpoint_survives_brightness_changes(shift, jpeg):
    image = frame("seven_day_new_year_claimed_20261230")
    image = cv2.add(image, (shift, shift, shift, 0))
    if jpeg:
        from arknights_mower.utils.jpeg_codec import encode_jpeg

        data = np.frombuffer(encode_jpeg(image), np.uint8)
        image = cv2.cvtColor(cv2.imdecode(data, cv2.IMREAD_COLOR), cv2.COLOR_BGR2RGB)

    progress = detect_progress(image)

    assert progress is not None
    assert (progress.total_days, progress.unlocked_days) == (7, 1)


def test_offset_blue_point_does_not_count_its_pale_background(monkeypatch):
    from arknights_mower.solvers import event_sign_in_recognition as vision

    image = frame("seven_day_new_year_claimed_20261230")
    row = [(x, 256, 11) for x in (709, 886, 1062, 1239, 1416, 1592, 1769)]
    # 第二个圆心在横纵方向各偏移两个像素，采样边缘会碰到浅色底。
    row[1] = (888, 258, 11)
    monkeypatch.setattr(vision, "_progress_row", lambda _: (row, False))

    progress = detect_progress(image)

    assert progress.unlocked_days == 1


def test_six_blue_points_without_the_white_endpoint_do_not_establish_a_row():
    image = frame("seven_day_new_year_claimed_20261230")
    image[242:271, 694:720] = (248, 247, 247)

    assert detect_progress(image) is None


def compressed_frame(image, quality):
    encoded = cv2.imencode(
        ".jpg",
        cv2.cvtColor(image, cv2.COLOR_RGB2BGR),
        [cv2.IMWRITE_JPEG_QUALITY, quality],
    )[1]
    return cv2.cvtColor(cv2.imdecode(encoded, 1), cv2.COLOR_BGR2RGB)


@pytest.mark.parametrize("quality", [70, 75, 85, 93])
def test_compression_cannot_turn_the_last_seven_points_into_a_seven_day_event(quality):
    image = frame("celebration_eight_claimed_middle_20261108")

    progress = detect_progress(compressed_frame(image, quality))

    assert progress is not None
    assert (progress.total_days, progress.unlocked_days) == (10, 8)
    assert abs(progress.points[0][0] - 697) <= 3


@pytest.mark.parametrize(
    "missing,quality",
    [
        ((696,), 85),
        ((1756,), 75),
        ((696, 814, 932), 90),
        ((1522, 1638, 1756), 70),
    ],
)
def test_continuing_line_beyond_seven_points_rules_out_a_complete_row(missing, quality):
    image = frame("celebration_eight_claimed_middle_20261108")
    for x in missing:
        image[218:279, x - 30 : x + 31] = (35, 40, 65)

    assert detect_progress(compressed_frame(image, quality)) is None


@pytest.mark.parametrize("contrast,quality", [(0.1, 90), (0.2, 70), (0.3, 90)])
def test_a_faint_line_cannot_turn_seven_visible_points_into_a_complete_row(
    contrast, quality
):
    image = frame("celebration_eight_claimed_middle_20261108")
    for x in (1522, 1638, 1756):
        image[218:279, x - 30 : x + 31] = (35, 40, 65)
    band = image[236:260, 1442:1484]
    band[:] = (band.astype(float) - 75) * contrast + 75

    assert detect_progress(compressed_frame(image, quality)) is None


def small_seven_day_panel():
    image = frame("seven_day_four_claimed_left")
    canvas = np.zeros_like(image)
    canvas[108:972, 192:1728] = cv2.resize(image, (1536, 864))
    return canvas


def test_a_small_seven_day_panel_keeps_both_endpoints():
    progress = detect_progress(small_seven_day_panel())

    assert progress is not None
    assert (progress.total_days, progress.unlocked_days) == (7, 4)


@pytest.mark.parametrize("x,radius", [(886, 2), (1416, 3), (1416, 10)])
def test_partial_or_isolated_highlights_leave_the_progress_unconfirmed(x, radius):
    image = frame("seven_day_new_year_claimed_20261230")
    cv2.circle(image, (x, 256), radius, (255, 255, 255), -1)

    assert detect_progress(image) is None


@pytest.mark.parametrize("length,y", [(10, 270), (7, 248)])
def test_conflicting_rows_leave_the_progress_unconfirmed(monkeypatch, length, y):
    from arknights_mower.solvers import event_sign_in_recognition as vision

    image = frame("celebration_eight_claimed_middle_20261108")
    short = [(1050 + 118 * i, 248, 11) for i in range(7)]
    other = [(696 + 118 * i, y, 11) for i in range(length)]
    monkeypatch.setattr(
        vision,
        "_progress_row",
        lambda _, *, denoise=False: (other if denoise else short, False),
    )

    assert detect_progress(image) is None


@pytest.mark.parametrize("truncated", [False, True])
def test_denoising_distinguishes_a_missing_row_from_a_visible_extension(
    monkeypatch, truncated
):
    from arknights_mower.solvers import event_sign_in_recognition as vision

    image = small_seven_day_panel()
    row = [(round(x), 306, 9) for x in np.linspace(750, 1598, 7)]

    def locate(_, *, denoise=False):
        if denoise:
            return (row, True) if truncated else None
        return row, False

    monkeypatch.setattr(vision, "_progress_row", locate)
    progress = detect_progress(image)
    if truncated:
        assert progress is None
    else:
        assert progress is not None
        assert (progress.total_days, progress.unlocked_days) == (7, 4)


@pytest.mark.parametrize("days", [7, 10])
@pytest.mark.parametrize("jpeg", [False, True], ids=["rgb", "jpeg"])
def test_short_white_prefix_retains_first_day_when_line_edges_change(days, jpeg):
    image = np.zeros((1080, 1920, 3), np.uint8)
    image[222:275, 680:1794] = 80
    centers = [round(x) for x in np.linspace(697, 1757, days)]
    # The reached and unreached strokes have different edges in captured frames.
    cv2.line(image, (centers[1], 248), (1757, 248), (0, 0, 0), 6, cv2.LINE_AA)
    cv2.line(image, (697, 248), (centers[1], 248), (255, 255, 255), 4, cv2.LINE_AA)
    for index, x in enumerate(centers):
        color = (255, 255, 255) if index < 2 else (0, 0, 0)
        cv2.circle(image, (x, 248), 11, color, -1, cv2.LINE_AA)
        if index in (1, 2, 5, days - 1):
            cv2.circle(image, (x, 248), 18, color, 3, cv2.LINE_AA)
    if jpeg:
        encoded = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 90])[1]
        image = cv2.imdecode(encoded, cv2.IMREAD_COLOR)

    progress = detect_progress(image)

    assert progress is not None
    assert (progress.total_days, progress.unlocked_days) == (days, 2)
    np.testing.assert_allclose(
        progress.points, [(x, 248) for x in centers], atol=3, rtol=0
    )


@pytest.mark.parametrize(
    "segments",
    [
        [(679, 248, 1080, 248), (1207, 248, 1798, 248)],
        [(679, 244, 1246, 244), (1207, 256, 1798, 256)],
    ],
    ids=["separated-horizontal-spans", "different-rows"],
)
def test_unconnected_line_fragments_do_not_establish_a_complete_progress_row(
    segments, monkeypatch
):
    image = frame("seven_day_four_claimed_left")
    lines = np.asarray(segments, np.int32)
    lines[:, (0, 2)] -= 480
    lines[:, (1, 3)] -= 108
    monkeypatch.setattr(cv2, "HoughLinesP", lambda *args, **kwargs: lines[:, None, :])

    assert detect_progress(image) is None
