import re
from functools import lru_cache

import cv2
import numpy as np

from arknights_mower.utils.image import loadres


def _normalize(ink):
    x, y, width, height = cv2.boundingRect(ink)
    pixels = cv2.resize(
        ink[y : y + height, x : x + width].astype(np.float32) / 255,
        (24, 32),
        interpolation=cv2.INTER_AREA,
    )
    return pixels, width / height


@lru_cache(maxsize=1)
def _digit_templates():
    glyphs = []
    for digit in range(10):
        try:
            template = loadres(f"drone_count/{digit}", gray=True)
        except (OSError, cv2.error):
            return None
        if template is None or not np.ptp(template):
            return None
        low, high, _, _ = cv2.minMaxLoc(template)
        # 字号和字色改变时，二值化后的笔画宽度也会变。
        glyphs.extend(
            _normalize(cv2.inRange(template, low + weight * (high - low), 255))
            for weight in (0.3, 0.4, 0.5, 0.6, 0.7)
        )
    pixels, ratios = map(np.asarray, zip(*glyphs))
    return pixels, ratios


@lru_cache(maxsize=1)
def _overview_digit_templates():
    try:
        atlas = loadres("room/overview_digits", gray=True)
    except (OSError, cv2.error):
        return None
    if getattr(atlas, "shape", None) != (64, 240):
        return None
    glyphs = []
    for digit in np.hsplit(atlas, 10):
        for cell in np.vsplit(digit, 2):
            if cell.max() < 180:
                return None
            glyphs.extend(_normalize(cv2.inRange(cell, t, 255)) for t in (75, 120, 165))
    return tuple(map(np.asarray, zip(*glyphs)))


def _match_digit(ink, max_error, min_gap, *, overview=False):
    templates = _overview_digit_templates() if overview else _digit_templates()
    if templates is None:
        return None
    pixels, ratios = templates
    glyph, ratio = _normalize(ink)
    error = np.mean((pixels - glyph) ** 2, axis=(1, 2))
    error += 0.25 * np.minimum(np.abs(np.log(ratios / ratio)), 0.4)
    scores = error.reshape(10, -1).min(axis=1)
    best, second = np.argsort(scores)[:2]
    if scores[best] <= max_error and scores[second] - scores[best] >= min_gap:
        return str(best)


def _components(mask):
    _, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    return labels, sorted(
        (
            (x, y, w, h, i)
            for i, (x, y, w, h, area) in enumerate(stats[1:], 1)
            if area >= 5
        )
    )


def _component_ink(labels, x, y, w, h, label):
    return cv2.inRange(labels[y : y + h, x : x + w], int(label), int(label))


def read_facility_digit(ink):
    """进驻总览和选人页的设施编号只有一位，不能从裁切或粘连的字形推断。"""
    labels, boxes = _components(ink)
    if len(boxes) != 1:
        return None
    x, y, w, h, label = boxes[0]
    if not (10 <= w <= 24 and 24 <= h <= 31):
        return None
    if x == 0 or y == 0 or x + w == ink.shape[1] or y + h == ink.shape[0]:
        return None
    return _match_digit(_component_ink(labels, x, y, w, h, label), 0.12, 0.05)


def read_manufacture_quantity(image) -> tuple[int | None, bool]:
    """返回模板读数及两位数字的布局是否完整。"""
    if getattr(image, "shape", None) != (80, 135, 3) or image.dtype != np.uint8:
        return None, False
    labels, boxes = _components(cv2.inRange(image, (175, 175, 175), (255, 255, 255)))
    if len(boxes) != 2 or not all(
        abs(x + w / 2 - center) <= 9 and 12 <= y <= 16 and 52 <= h <= 58
        for (x, y, w, h, _), center in zip(boxes, (49, 92))
    ):
        return None, False
    digits = []
    for x, y, w, h, label in boxes:
        digit = _match_digit(_component_ink(labels, x, y, w, h, label), 0.12, 0.06)
        if digit is None:
            return None, True
        digits.append(digit)
    return int("".join(digits)), True


def read_manufacture_adjusted_clock(image) -> tuple[str | None, int | None]:
    """返回模板读数及完整布局中的小时位数。"""
    if getattr(image, "shape", None) != (65, 210, 3) or image.dtype != np.uint8:
        return None, None
    red, green, blue = cv2.split(image)
    mask = cv2.inRange(red, 145, 255) & cv2.inRange(green, 130, 255)
    mask &= cv2.inRange(cv2.subtract(green, blue), 40, 255)
    labels, boxes = _components(mask)
    clock = _match_adjusted_clock(labels, boxes)
    if clock is not None:
        return clock, clock.index(":")
    return None, _adjusted_clock_layout(mask, boxes)


def _adjusted_clock_layout(mask, boxes):
    dots = [
        x
        for x, y, w, h, _ in boxes
        if 2 <= w <= 6 and 2 <= h <= 6 and (30 <= y <= 37 or 47 <= y <= 54)
    ]
    for hour_digits in range(1, 4):
        first_colon = 52 + 24 * (hour_digits - 1)
        colons = (first_colon, first_colon + 56)
        if not all(any(abs(x - colon) <= 3 for x in dots) for colon in colons):
            continue
        centers = [38 + 24 * index for index in range(hour_digits)]
        centers.extend(colon + offset for colon in colons for offset in (17, 42))
        # 淡入可能使字形断开。按整列笔画确认每位均可见，再让 OCR 读字形。
        if all(
            np.count_nonzero(mask[20:56, center - 12 : center + 12].any(axis=1)) >= 24
            for center in centers
        ):
            return hour_digits


def _match_adjusted_clock(labels, boxes):
    parts, upper_dots, lower_dots = [], [], []
    for x, y, w, h, label in boxes:
        if 20 <= y <= 25 and 28 <= h <= 33 and 9 <= w <= 25:
            digit = _match_digit(_component_ink(labels, x, y, w, h, label), 0.18, 0.045)
            if digit is None:
                return None
            parts.append((x, digit))
        elif 2 <= w <= 6 and 2 <= h <= 6:
            if 30 <= y <= 37:
                upper_dots.append(x)
            elif 47 <= y <= 54:
                lower_dots.append(x)
            else:
                return None
        else:
            return None

    if len(upper_dots) != 2 or len(lower_dots) != 2:
        return None
    # 同一冒号的两个点可能相差数个像素，先按行配对，再与数字排序。
    for upper, lower in zip(upper_dots, lower_dots):
        if abs(upper - lower) > 3:
            return None
        parts.append((upper, ":"))
    clock = "".join(symbol for _, symbol in sorted(parts))
    if not re.fullmatch(r"[0-9]{1,3}:[0-5][0-9]:[0-5][0-9]", clock):
        return None
    # 小时每多一位，两个冒号都随之右移；防止把漏掉的小时首位当作正常读数。
    first, second = upper_dots
    expected_first = 52 + 24 * (clock.index(":") - 1)
    if abs(first - expected_first) <= 3 and abs(second - first - 56) <= 3:
        return clock


def read_overview_recovery_rate(image) -> float | None:
    """宿舍左栏显示基础恢复与全室加成，末位数字靠右对齐。"""
    if getattr(image, "shape", None) != (42, 187, 3) or image.dtype != np.uint8:
        return None
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    labels, boxes = _components(cv2.inRange(gray, 0, 147))
    if not boxes or abs(boxes[-1][0] + boxes[-1][2] - 174) > 3:
        return None
    text = ""
    right = None
    for x, y, w, h, label in boxes:
        if right is not None and not 0 <= x - right <= 18:
            return None
        right = x + w
        if 2 <= w <= 5 and 2 <= h <= 5 and 27 <= y <= 31:
            text += "."
        elif 12 <= w <= 16 and 12 <= h <= 16 and 12 <= y <= 16:
            ink = _component_ink(labels, x, y, w, h, label)
            if not (
                ink.all(axis=0).any()
                and ink.all(axis=1).any()
                and not ink[:4, :4].any()
            ):
                return None
            text += "+"
        elif 9 <= w <= 18 and 22 <= h <= 24 and 7 <= y <= 11:
            ink = _component_ink(labels, x, y, w, h, label)
            digit = _match_digit(ink, 0.12, 0.035, overview=True)
            if digit is None:
                return None
            text += digit
        else:
            return None
    if not re.fullmatch(r"(?:1\.[6-9]|2(?:\.0)?)\+[0-9](?:\.[0-9]{1,2})?", text):
        return None
    rate = round(sum(map(float, text.split("+"))), 2)
    return rate if rate <= 6 else None


def read_overview_timer(image) -> int | None:
    """进驻总览的倒计时右对齐，小时为两位或三位，须读到两个完整冒号。"""
    if getattr(image, "shape", None) != (42, 165, 3) or image.dtype != np.uint8:
        return None
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    labels, boxes = _components(cv2.inRange(gray, 0, 140))
    if len(boxes) not in (10, 11):
        return None
    # 每个冒号的上下两点可能相差一列，不能根据横坐标判断上下顺序。
    for start, center in ((-8, 63), (-4, 111)):
        dots = sorted(boxes[start : start + 2], key=lambda box: box[1])
        for (x, y, w, h, _), top in zip(dots, (17, 32)):
            if not (2 <= w <= 5 and 2 <= h <= 5 and abs(y - top) <= 3):
                return None
            if abs(x + w / 2 - center) > 5:
                return None
    digits = []
    numbers = boxes[:-8] + boxes[-6:-4] + boxes[-2:]
    centers = (11, 31, 51, 77, 98, 124, 145)[-len(numbers) :]
    for (x, y, w, h, label), center in zip(numbers, centers):
        if not (6 <= y <= 11 and 25 <= h <= 27 and 10 <= w <= 21):
            return None
        if abs(x + w / 2 - center) > 5:
            return None
        digit = _match_digit(
            _component_ink(labels, x, y, w, h, label), 0.11, 0.035, overview=True
        )
        if digit is None:
            return None
        digits.append(digit)
    clock = "".join(digits)
    if clock[-4] > "5" or clock[-2] > "5":
        return None
    return int(clock[:-4]) * 3600 + int(clock[-4:-2]) * 60 + int(clock[-2:])


def read_overview_mood(image) -> int | None:
    """进驻总览左栏须同时读到当前心情、斜线和上限 24。"""
    if getattr(image, "shape", None) != (42, 123, 3) or image.dtype != np.uint8:
        return None
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    # 当前值用深色字，右侧的“/24”用浅灰字。
    mask = cv2.inRange(gray, 0, 175)
    mask[:, :52] = cv2.inRange(gray[:, :52], 0, 140)
    labels, boxes = _components(mask)
    if len(boxes) not in (4, 5):
        return None
    digits = []
    centers = (21, 41, 62, 82, 102)[-len(boxes) :]
    for (x, y, w, h, label), center in zip(boxes, centers):
        if not (7 <= y <= 11 and 25 <= h <= 27 and 10 <= w <= 21):
            return None
        if abs(x + w / 2 - center) > 3:
            return None
        ink = _component_ink(labels, x, y, w, h, label)
        if center == 62:
            if not (
                ink[:5, -5:].any()
                and ink[-5:, :5].any()
                and cv2.countNonZero(ink) < 100
            ):
                return None
            digits.append("/")
            continue
        digit = _match_digit(ink, 0.12, 0.04, overview=True)
        if digit is None and center == 41:
            # 个位 8 的笔画加粗时接近 6。去掉浅色边缘后，须仍有两个闭环且字模匹配。
            core = ink & cv2.inRange(gray[y : y + h, x : x + w], 0, 115)
            contours, hierarchy = cv2.findContours(
                core, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE
            )
            if (
                len(contours) == 3
                and np.count_nonzero(hierarchy[0, :, 3] >= 0) == 2
                and _match_digit(core, 0.12, 0.04, overview=True) == "8"
            ):
                digit = "8"
        if digit is None:
            return None
        digits.append(digit)
    match = re.fullmatch(r"([0-9]|1[0-9]|2[0-4])/24", "".join(digits))
    return int(match[1]) if match else None
