from pathlib import Path

import cv2
import numpy as np
import pytest

from arknights_mower.utils.detector import infra_notification

FIXTURES = Path(__file__).parent / "fixtures" / "infra"
BLUE = (99, 101, 102)


@pytest.mark.parametrize(
    "name, expected",
    [
        ("base_main.png", (1909, 140)),
        ("recycle_todo.png", None),
        ("recycle_reward.png", None),
        ("order_todo.png", None),
    ],
)
def test_infra_notification_on_archived_frames(name, expected):
    encoded = np.frombuffer((FIXTURES / name).read_bytes(), dtype=np.uint8)
    frame = cv2.cvtColor(cv2.imdecode(encoded, cv2.IMREAD_COLOR), cv2.COLOR_BGR2RGB)
    frame.flags.writeable = False
    point = infra_notification(frame)
    assert point == expected
    if point is not None:
        assert all(type(value) is int for value in point)


@pytest.mark.parametrize("channel", range(3))
def test_rightmost_bright_column_can_hide_a_blue_column(channel):
    frame = np.full((20, 35, 3), 99, dtype=np.uint8)
    frame[3:8, 17] = BLUE
    frame[4:9, 26] = BLUE
    assert infra_notification(frame) == (16, 6)
    frame[8, 28, channel] = 100
    assert infra_notification(frame) is None


@pytest.mark.parametrize("boundary", [(100, 101, 102), (99, 100, 102), (99, 101, 101)])
def test_first_run_ends_at_strict_color_boundary(boundary):
    frame = np.zeros((15, 40, 3), dtype=np.uint8)[:, ::2]
    frame[3:12, -1] = BLUE
    frame[6, -1] = boundary
    frame.flags.writeable = False
    assert infra_notification(frame) == (9, 4)


@pytest.mark.parametrize("start, stop", [(0, 2), (3, 10)])
def test_first_blue_run_touching_the_top_or_bottom_is_rejected(start, stop):
    frame = np.zeros((10, 23, 3), dtype=np.uint8)
    frame[5:7, 22] = BLUE
    frame[start:stop, 22] = BLUE
    assert infra_notification(frame) is None


def test_leftmost_single_pixel_keeps_the_horizontal_offset():
    frame = np.zeros((3, 12, 3), dtype=np.uint8)
    frame[1, 0] = BLUE
    assert infra_notification(frame) == (-10, 1)


@pytest.mark.parametrize("margin", [1, 31, 32, 33])
def test_right_margin_keeps_absolute_coordinates(margin):
    frame = np.zeros((12, 120, 3), dtype=np.uint8)
    frame[1:4, 119 - margin] = BLUE
    assert infra_notification(frame) == (109 - margin, 2)


def test_empty_width_and_empty_height_keep_distinct_results():
    assert infra_notification(np.zeros((10, 0, 3), dtype=np.uint8)) is None
    with pytest.raises(ValueError):
        infra_notification(np.zeros((0, 10, 3), dtype=np.uint8))


@pytest.mark.parametrize(
    "start, stop, expected",
    [
        (1, 255, (9, 128)),
        (253, 256, (9, 254)),
        (254, 261, (9, 257)),
        (256, 262, (9, 259)),
        (250, 300, None),
    ],
)
def test_first_run_must_have_a_visible_end(start, stop, expected):
    frame = np.zeros((300, 20, 3), dtype=np.uint8)
    frame[start:stop, -1] = BLUE
    assert infra_notification(frame) == expected
