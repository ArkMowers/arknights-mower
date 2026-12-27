"""进驻总览用当前画面核对倒计时和心情，字形评分只在对应模板内复用。"""

from pathlib import Path
from unittest.mock import Mock

import cv2
import numpy as np

from arknights_mower.utils import manufacture_digits as digits


def _timer_rows():
    path = Path(__file__).parent / "fixtures/overview/timers.webp"
    return cv2.cvtColor(cv2.imread(str(path)), cv2.COLOR_BGR2RGB)


def test_timer_rechecks_changed_pixels_and_colons(monkeypatch):
    rows = _timer_rows()
    field = rows[42:84, 400:565].copy()
    assert digits.read_overview_timer(field) == 8280

    normalize = Mock(wraps=digits._normalize)
    monkeypatch.setattr(digits, "_normalize", normalize)
    assert digits.read_overview_timer(field.copy()) == 8280
    normalize.assert_not_called()

    field[:] = rows[252:294, 400:565]
    assert digits.read_overview_timer(field) == 8279
    field[:, 59:68] = 255
    assert digits.read_overview_timer(field) is None


def test_same_ink_uses_current_error_gap_and_shape():
    field = _timer_rows()[42:84, 239:291]
    gray = cv2.cvtColor(field, cv2.COLOR_RGB2GRAY)
    mask = cv2.inRange(gray, 0, 155)
    x, y, width, height = cv2.boundingRect(mask)
    ink = mask[y : y + height, x : x + width]
    assert digits._match_digit(ink, 0.12, 0.04, overview=True) == "2"
    assert digits._match_digit(ink, 0, 0.04, overview=True) is None
    assert digits._match_digit(ink, 0.12, 1, overview=True) is None
    reshaped = ink.reshape(width, height)
    assert digits._match_digit(reshaped, 0.12, 0.04, overview=True) is None


def test_rebuilt_templates_do_not_reuse_previous_scores(monkeypatch):
    field = _timer_rows()[42:84, 239:291]
    assert digits.read_overview_mood(field) == 2
    atlas = digits.loadres("room/overview_digits", gray=True).copy()
    # 交换字模中 2 和 3 的两列，原图的同一组笔画应由新模板解释。
    atlas[:, 48:96] = np.roll(atlas[:, 48:96], 24, axis=1)
    monkeypatch.setattr(digits, "loadres", lambda *args, **kwargs: atlas)
    digits._overview_digit_templates.cache_clear()
    try:
        assert digits.read_overview_mood(field) == 3
    finally:
        digits._overview_digit_templates.cache_clear()
