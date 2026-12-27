from pathlib import Path

import cv2
import pytest

from arknights_mower.utils import staffing_overview as screen
from arknights_mower.utils.manufacture_digits import read_overview_mood


def row(name, index):
    path = Path(__file__).parent / f"fixtures/overview/{name}.webp"
    image = cv2.cvtColor(cv2.imread(str(path)), cv2.COLOR_BGR2RGB)
    return image[index * 42 : (index + 1) * 42]


@pytest.mark.parametrize(
    ("name", "index", "expected"),
    [
        ("mood_zero", 0, screen.Slot("Lancet-2", 0)),
        ("mood_zero", 1, screen.Slot("机械师", 0, 5377)),
        ("timers", 1, screen.Slot("阿罗玛", 2, 8280)),
        ("timers", 4, screen.Slot("絮雨", 20, 25628)),
    ],
)
def test_slot_reads_mood_and_timer(name, index, expected):
    assert screen._slot(row(name, index), False) == expected


@pytest.mark.parametrize("damage", ["digit", "extra"])
def test_blank_timer_cannot_supply_missing_mood(damage):
    sample = row("mood_zero", 0)
    field = sample[:, 239:362]
    if damage == "digit":
        field[:, :40] = 200
    else:
        field[10:25, 10:13] = 30
    assert screen._slot(sample, False) is None


@pytest.mark.parametrize("offset", [-8, -2, 0, 8])
def test_overview_mood_distinguishes_six_and_eight(offset):
    # 保存的截图再次压缩后，笔画边缘的亮度会有小幅变化。
    for index, expected in enumerate((16, 18)):
        field = row("mood_six_eight", index)
        field[:, :52] = cv2.add(field[:, :52], (offset,) * 3)
        assert read_overview_mood(field) == expected


def test_overview_mood_reads_eight_with_a_broken_stroke():
    field = cv2.subtract(row("mood_six_eight", 1), (2, 2, 2))
    field[10, 33:38] = 200
    assert read_overview_mood(field) == 18


@pytest.mark.parametrize("shade", [50, 130, 150])
def test_unreadable_units_digit_cannot_supply_mood(shade):
    field = row("mood_six_eight", 1)
    field[:, 31:52] = 200
    field[9:35, 33:51] = shade
    assert read_overview_mood(field) is None


@pytest.mark.parametrize("index", [0, 1])
def test_slot_reads_zero_without_the_upper_limit(index):
    sample = row("mood_zero", index)
    sample[:, 291:362] = 200
    expected = screen.Slot("机械师", 0, 5377) if index else screen.Slot("Lancet-2", 0)
    assert screen._slot(sample, False) == expected


def test_full_mood_only_requires_the_current_digits():
    path = Path(__file__).parent / "fixtures/overview/dorm.webp"
    image = cv2.cvtColor(cv2.imread(str(path)), cv2.COLOR_BGR2RGB)
    field = image[751:793, 239:362]
    assert read_overview_mood(field) == 24
    field[:, 52:] = 0
    assert read_overview_mood(field) == 24
    assert read_overview_mood(field[:, :52]) == 24
    assert read_overview_mood(field[:, :40]) is None


@pytest.mark.parametrize("damage", ["leading_zero", "out_of_range", "clipped_tens"])
def test_invalid_two_digit_mood_is_not_a_single_digit(damage):
    field = row("timers", 4)[:, 239:362]
    assert read_overview_mood(field) == 20
    if damage == "leading_zero":
        field[:, 12:32] = field[:, 32:52]
    elif damage == "out_of_range":
        # 把 19 的个位移到 20 的个位，得到 29/24。
        field[:, 32:52] = row("timers", 5)[:, 271:291]
    else:
        field[:, :22] = 200
    assert read_overview_mood(field) is None


@pytest.mark.parametrize("index,rate", tuple(enumerate([2.4, 2.25, 2.15, 3.25])))
def test_room_recovery_rate_reads_both_terms(index, rate):
    assert screen.read_overview_recovery_rate(row("recovery", index)) == rate


def test_recovery_bonus_with_wide_four_keeps_all_digits():
    field = row("recovery_bonus", 0)
    assert screen.read_overview_recovery_rate(field) == 3.25
    field[16:26, 139:157] = 210
    assert screen.read_overview_recovery_rate(field) is None


@pytest.mark.parametrize(
    "start,end", [(41, 53), (56, 61), (88, 104), (132, 137), (157, 175)]
)
def test_incomplete_room_rate_is_not_a_different_bonus(start, end):
    field = row("recovery", 3)
    field[:, start:end] = 210
    assert screen.read_overview_recovery_rate(field) is None
