"""进驻总览的倒计时必须保留小时首位，并核实完整的时分秒。"""

from pathlib import Path

import cv2
import pytest

from arknights_mower.utils import staffing_overview as screen


@pytest.fixture
def rows():
    path = Path(__file__).parent / "fixtures/overview/timers.webp"
    return cv2.cvtColor(cv2.imread(str(path)), cv2.COLOR_BGR2RGB).reshape(
        -1, 42, 565, 3
    )


@pytest.mark.parametrize(
    ("index", "dorm", "name", "mood", "seconds"),
    [
        (0, True, "承曦格雷伊", 23, 8 * 60 + 30),
        (1, False, "阿罗玛", 2, 2 * 3600 + 18 * 60),
        (2, True, "温蒂", 23, 15 * 60 + 16),
        (3, True, "远牙", 22, 35 * 60 + 54),
        (4, False, "絮雨", 20, 7 * 3600 + 7 * 60 + 8),
        (5, False, "纯烬艾雅法拉", 19, 19 * 3600 + 2 * 60 + 55),
        (6, False, "阿罗玛", 2, 2 * 3600 + 17 * 60 + 59),
    ],
)
def test_overview_slot_reads_complete_timer(rows, index, dorm, name, mood, seconds):
    assert screen._slot(rows[index], dorm) == screen.Slot(name, mood, seconds)


@pytest.mark.parametrize("damage", ["clipped", "dot", "extra", "minutes", "seconds"])
def test_overview_does_not_infer_missing_or_invalid_time(rows, damage):
    row = rows[1]
    clock = row[:, 400:565]
    if damage == "clipped":
        clock[:, :30] = 200
    elif damage == "dot":
        clock[15:22, 63:69] = 200
    elif damage == "extra":
        clock[10:30, 6:9] = 30
    else:
        # 把 02:18:00 的 8 移到分钟或秒的十位。
        start = 70 if damage == "minutes" else 116
        clock[:, start : start + 18] = clock[:, 90:108]
    assert screen._slot(row, False) is None


def test_three_digit_hours_keep_the_hundreds_digit(rows):
    row = rows[5].copy()
    # 将 19:02:55 的第一位复制到百位，模拟低消耗岗位的超长倒计时。
    row[:, 400:420] = row[:, 420:440]
    assert screen._slot(row, False).seconds == 119 * 3600 + 2 * 60 + 55
    row[15:22, 463:469] = 200
    assert screen._slot(row, False) is None
