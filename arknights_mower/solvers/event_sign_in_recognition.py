"""Recognize login progress and explicit reward receipts in card-list activities."""

from dataclasses import dataclass

import cv2
import numpy as np

from arknights_mower.utils.image import cropimg, loadres

Scope = tuple[tuple[int, int], tuple[int, int]]
CARD_PITCH = 280
CARD_HALF_WIDTH_RATIO = 0.46
RECEIPT_ANCHOR = (128, 45)
# 跨年签到的蓝色日数印在浅色卡片上，提取深色字形时只限制红、绿通道。
DAY_GLYPH_RANGES = (
    ((0, 0, 0), (180, 180, 255)),
    ((180, 180, 180), (255, 255, 255)),
)


@dataclass(frozen=True)
class Progress:
    total_days: int
    unlocked_days: int
    points: tuple[tuple[int, int], ...]
    day_scope: Scope
    card_scope: Scope
    drag_y: int
    scale: float

    @property
    def day_counts(self) -> tuple[int, int]:
        return self.total_days, self.unlocked_days


@dataclass(frozen=True)
class Card:
    day: int | None
    position: tuple[int, int]
    claimed: bool
    scope: Scope


def _scope(x0, y0, x1, y1, image):
    height, width = image.shape[:2]
    return (
        (max(0, round(x0)), max(0, round(y0))),
        (min(width, round(x1)), min(height, round(y1))),
    )


def _channel_bounds(pixels):
    """逐像素取 RGB 极值。最大值减最小值仍在 uint8 范围内。"""
    red, green, blue = np.moveaxis(pixels, -1, 0)
    low = np.minimum(red, np.minimum(green, blue))
    high = np.maximum(red, np.maximum(green, blue))
    return low, high


def _colored_centers(image, origin):
    low, high = _channel_bounds(image)
    mask = ((high >= 140) & (high - low >= 70)).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    height = image.shape[0] / 0.32
    centers = []
    for contour in contours:
        x, y, width, length = cv2.boundingRect(contour)
        if (
            min(width, length) >= max(4, height * 0.007)
            and max(width, length) <= height * 0.11
            and 0.5 <= width / length <= 2
        ):
            centers.append((x + width / 2 + origin[0], y + length / 2 + origin[1]))
    return centers


def _could_be_partial_row(row, width):
    # 七个点横跨六个间隔，按当前点距估计十个点能否放进搜索区域。
    return len(row) == 7 and (row[-1][0] - row[0][0]) * 9 / 6 <= width * 0.75


def _line_continues(gray, edges, row, origin, tolerance):
    """在两端各向外半个点距，检查进度线的上下边缘是否仍然连续。"""
    spacing = (row[-1][0] - row[0][0]) / (len(row) - 1)
    y = round(np.median([point[1] for point in row])) - origin[1]
    margin = round(tolerance)
    rows = slice(max(0, y - margin), y + margin + 1)
    for endpoint, direction in ((row[0], -1), (row[-1], 1)):
        x = endpoint[0] - origin[0]
        if not 0 <= x + direction * spacing < edges.shape[1]:
            continue
        center = x + direction * spacing / 2
        cols = slice(round(center - spacing * 0.15), round(center + spacing * 0.15))
        if np.mean(np.count_nonzero(edges[rows, cols], axis=0) >= 2) >= 0.8:
            return True
        # 低对比度的线可能没有足够的边缘，核对中心与上下背景的亮度差。
        profile = np.median(gray[rows, cols], axis=1)
        middle = profile[len(profile) // 2]
        if (
            middle - max(profile[0], profile[-1]) >= 12
            or min(profile[0], profile[-1]) - middle >= 12
        ):
            return True
    return False


def _progress_row(image, *, enhance_white=False, denoise=False):
    height, width = image.shape[:2]
    origin = (round(width * 0.25), round(height * 0.10))
    band = image[origin[1] : round(height * 0.42), origin[0] : round(width * 0.98)]
    if denoise:
        band = cv2.GaussianBlur(band, (3, 3), 0)
    gray = cv2.cvtColor(band, cv2.COLOR_RGB2GRAY)
    if enhance_white:
        # 用亮区的平均灰度估计白色亮度，避免 JPEG 的孤立亮点抬高阈值。
        peak = int(cv2.blur(gray, (7, 7)).max())
        white = cv2.inRange(gray, max(230, peak - 2), 255)
        # 只平滑底图，保留白点和细线的边缘。
        gray = cv2.GaussianBlur(gray, (3, 3), 0)
        gray = cv2.addWeighted(gray, 0.7, white, 0.3, 0)
    candidates = []
    for radius_limit in (0.014, 0.018):
        circles = cv2.HoughCircles(
            gray,
            cv2.HOUGH_GRADIENT,
            1,
            max(8, height * 0.012),
            param1=100,
            param2=10,
            minRadius=max(3, round(height * 0.005)),
            maxRadius=max(6, round(height * radius_limit)),
        )
        if circles is not None:
            candidates.extend(
                (float(x + origin[0]), float(y + origin[1]), float(radius))
                for x, y, radius in circles[0]
            )
    if not candidates:
        return None
    circle_candidates = tuple(candidates)
    tolerance = max(3, height * 0.005)
    for x, y in _colored_centers(band, origin):
        # 同一进度行已有圆心时，不再将彩色光圈的碎片补成新圆点。
        if not any(
            abs(y - cy) <= tolerance and abs(x - cx) <= 2 * radius
            for cx, cy, radius in circle_candidates
        ):
            candidates.append((x, y, 0))
    # 抑制细线边缘的像素抖动，避免同一条进度线被拆成短段。
    edges = cv2.Canny(cv2.GaussianBlur(gray, (3, 3), 0), 50, 120)
    # 明暗进度线的边缘可能不共线；短的已登录段也须参与后续连续性检查。
    lines = cv2.HoughLinesP(
        edges,
        1,
        np.pi / 180,
        max(20, round(width * 0.04)),
        minLineLength=round(width * 0.05),
        maxLineGap=round(height * 0.037),
    )
    if lines is None:
        return None
    # HoughLinesP 在 OpenCV 4 和 5 中分别返回 (N, 1, 4) 和 (N, 4)。
    horizontal = [
        (min(x0, x1) + origin[0], max(x0, x1) + origin[0], (y0 + y1) / 2 + origin[1])
        for x0, y0, x1, y1 in lines.reshape(-1, 4)
        if abs(y1 - y0) <= max(2, height * 0.003)
    ]
    rows = []
    for _, center_y, _ in candidates:
        nearby_lines = [
            line for line in horizontal if abs(line[2] - center_y) <= tolerance
        ]
        if not nearby_lines:
            continue
        spans = []
        for left, right, _ in sorted(nearby_lines):
            if spans and left <= spans[-1][1] + tolerance:
                spans[-1] = (spans[-1][0], max(right, spans[-1][1]))
            else:
                spans.append((left, right))
        left, right = max(spans, key=lambda span: span[1] - span[0])
        row = sorted(
            (x, y, priority)
            for x, y, priority in candidates
            if abs(y - center_y) <= tolerance
            and left - width * 0.025 <= x <= right + width * 0.025
        )
        merged = []
        for point in row:
            if merged and point[0] - merged[-1][0] < max(8, height * 0.014):
                if point[2] < merged[-1][2]:
                    merged[-1] = point
                continue
            merged.append(point)
        if len(merged) not in (7, 10):
            continue
        xs = np.asarray([point[0] for point in merged])
        spacing = float(np.median(np.diff(xs)))
        if (
            xs[-1] - xs[0] < width * 0.35
            or spacing < width * 0.025
            or np.any(np.abs(np.diff(xs) - spacing) > max(4, spacing * 0.09))
            or abs(xs[0] - left) > spacing * 0.75
            or abs(xs[-1] - right) > spacing * 0.75
        ):
            continue
        rows.append(merged)
    if not rows:
        return None
    row = max(rows, key=lambda points: points[-1][0] - points[0][0])
    truncated = _could_be_partial_row(row, width) and _line_continues(
        gray, edges, row, origin, tolerance
    )
    return row, truncated


def _complete_progress_row(image):
    initial = _progress_row(image) or _progress_row(image, enhance_white=True)
    row, truncated = initial or (None, False)
    if row is not None and not _could_be_partial_row(row, image.shape[1]):
        return row
    # 未检出候选可以沿用完整的原始行，检出延伸线则必须找到完整十点才能确认。
    candidate, candidate_truncated = _progress_row(image, denoise=True) or (None, False)
    if candidate_truncated:
        return None
    if candidate is None:
        return None if truncated else row
    if row is None:
        return candidate
    if truncated and len(candidate) == 7:
        return None
    # 压缩可能截断十日活动的进度线。两次识别的公共圆点必须逐个对齐。
    tolerance = max(3, image.shape[0] * 0.005)
    points = np.asarray(row)[:, :2]
    checked = np.asarray(candidate)[:, :2]
    for start in range(len(candidate) - len(row) + 1):
        if np.max(np.abs(points - checked[start : start + len(row)])) <= tolerance:
            return candidate if len(candidate) > len(row) else row
    return None


def detect_progress(image):
    """Find a complete circular progress row without fixed endpoints or day count."""
    if image.ndim != 3 or image.shape[2] != 3:
        return None
    row = _complete_progress_row(image)
    if row is None:
        return None
    points = tuple((round(x), round(y)) for x, y, _ in row)
    scale = (points[-1][0] - points[0][0]) / 1060
    row_y = float(np.median([y for _, y in points]))
    unlocked = 0
    # 只取圆点内部，给圆心定位误差留出余量，避免混入浅色背景。
    radius = max(3, round(5 * scale))
    yy, xx = np.ogrid[-radius : radius + 1, -radius : radius + 1]
    disk = xx * xx + yy * yy <= radius * radius
    for index, (x, y) in enumerate(points, 1):
        pixels = image[y - radius : y + radius + 1, x - radius : x + radius + 1][disk]
        low, high = _channel_bounds(pixels)
        spread = high - low
        white = (low >= 180) & (spread <= 45)
        # 跨年签到未解锁的蓝点也有较高饱和度，进度高亮为金色或红色。
        highlight = (high >= 120) & (spread >= 65) & (pixels[:, 0] == high)
        fraction = np.mean(white | highlight)
        if fraction < 0.08:
            continue
        # 解锁日从首日连续点亮。局部反光或跳日亮点都不能确定累计登录天数。
        if fraction < 0.5 or index != unlocked + 1:
            return None
        unlocked = index
    x0 = points[0][0] - 35 * scale
    x1 = points[-1][0] + 50 * scale
    return Progress(
        len(points),
        unlocked,
        points,
        _scope(x0, row_y + 95 * scale, x1, row_y + 470 * scale, image),
        _scope(x0, row_y + 95 * scale, x1, row_y + 670 * scale, image),
        round(row_y + 262 * scale),
        scale,
    )


def get_scrollbar_position(image, progress) -> float | None:
    """Return the thumb's fraction of its travel when the rail is visible."""
    if not progress.points:
        return None
    (left, _), (right, bottom) = progress.card_scope
    first_point = progress.points[0][0] - left
    last_point = progress.points[-1][0] - left
    scale = progress.scale
    margin = max(1, round(14 * scale))
    top = bottom + max(1, round(4 * scale))
    end = bottom + round(26 * scale)
    if top >= end or end + margin > image.shape[0]:
        return None

    band = image[top - margin : end + margin, left:right]
    gray = cv2.cvtColor(band, cv2.COLOR_RGB2GRAY).astype(np.int16)
    rows = gray[margin:-margin]
    background = np.maximum(gray[: -2 * margin], gray[2 * margin :])
    rail_pixels = (rows >= 55) & (rows - background >= 15)

    def runs(mask):
        return np.flatnonzero(np.diff(np.r_[False, mask, False])).reshape(-1, 2)

    matches = []
    for index, (row, mask) in enumerate(zip(rows, rail_pixels)):
        for start, stop in runs(mask):
            width = stop - start
            if (
                width < 0.9 * row.size
                or start == 0
                or stop == row.size
                or start > first_point
                or stop <= last_point
            ):
                continue
            rail = row[start:stop]
            thumb_start, thumb_end = max(
                runs(rail >= 160),
                key=lambda bounds: bounds[1] - bounds[0],
                default=(0, 0),
            )
            if not 0.3 <= (thumb_end - thumb_start) / width <= 0.75:
                continue
            track = np.r_[rail[:thumb_start], rail[thumb_end:]]
            if np.median(track) > 145 or np.median(rail[thumb_start:thumb_end]) < 175:
                continue
            matches.append((index, start, stop, start + thumb_start, start + thumb_end))

    if len(matches) < max(2, round(3 * scale)):
        return None
    matches = np.asarray(matches)
    bounds = matches[:, 1:]
    tolerance = max(2, 3 * scale)
    if (
        np.any(np.diff(matches[:, 0]) != 1)
        or np.max(np.ptp(bounds, axis=0)) > 2 * tolerance
    ):
        return None
    start, stop, thumb_start, thumb_end = np.median(bounds, axis=0)
    left_gap = thumb_start - start
    right_gap = stop - thumb_end
    if left_gap <= tolerance:
        return 0.0
    if right_gap <= tolerance:
        return 1.0
    return float(left_gap / (left_gap + right_gap))


def day_positions(result, progress):
    """Read large day numerals in the detected panel's local OCR coordinates."""
    positions = {}
    for box, text, score in result or []:
        text = text.strip()
        if (
            not np.isfinite(score)
            or score < 0.9
            or not text.isascii()
            or not text.isdecimal()
            or text.startswith("0")
            or not 1 <= int(text) <= progress.total_days
        ):
            continue
        points = np.asarray(box)
        left, top = points.min(axis=0)
        right, bottom = points.max(axis=0)
        if bottom - top < max(12, 60 * progress.scale):
            continue
        if left < 2 or right > progress.day_scope[1][0] - progress.day_scope[0][0] - 2:
            continue
        day = int(text)
        if day in positions:
            return {}
        positions[day] = (
            round((left + right) / 2 + progress.day_scope[0][0]),
            round((top + bottom) / 2 + progress.day_scope[0][1]),
        )
    ordered = sorted(positions, key=positions.get)
    if any(second <= first for first, second in zip(ordered, ordered[1:])):
        return {}
    return positions


def _plain_day_glyph(image, scale, light):
    lower, upper = DAY_GLYPH_RANGES[light]
    foreground = image[cv2.inRange(image, lower, upper) != 0]
    if not len(foreground):
        return None
    color = np.median(foreground, axis=0)
    mask = cv2.inRange(image, np.maximum(color - 40, 0), np.minimum(color + 40, 255))
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    components = [
        index
        for index in range(1, count)
        if stats[index, cv2.CC_STAT_HEIGHT] >= max(12, 60 * scale)
    ]
    if not 1 <= len(components) <= 2:
        return None
    mask = np.isin(labels, components).astype(np.uint8) * 255
    x, y, width, height = cv2.boundingRect(cv2.findNonZero(mask))
    glyph = 255 - mask[y : y + height, x : x + width]
    glyph = cv2.resize(
        glyph,
        (max(1, round(width * 48 / height)), 48),
        interpolation=cv2.INTER_AREA,
    )
    glyph = cv2.copyMakeBorder(glyph, 8, 8, 8, 8, cv2.BORDER_CONSTANT, value=255)
    return cv2.cvtColor(glyph, cv2.COLOR_GRAY2RGB)


def supplement_day_numbers(image, progress, result, recognize):
    """Supplement missed complete numerals without replacing detected identities."""
    result = list(result or [])
    accepted = [row for row in result if day_positions([row], progress)]
    if accepted and not day_positions(accepted, progress):
        return None
    band = cropimg(image, progress.day_scope)
    header = band[: min(band.shape[0], round(190 * progress.scale))]
    glyphs = []
    for light, (lower, upper) in enumerate(DAY_GLYPH_RANGES):
        mask = cv2.inRange(header, lower, upper)
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            x, y, width, height = cv2.boundingRect(contour)
            if (
                max(12, 60 * progress.scale) <= height <= 150 * progress.scale
                and width <= height * 2
                and x >= 3
                and x + width <= band.shape[1] - 3
                and y > 0
                and y + height < header.shape[0]
            ):
                glyphs.append((x, y, width, height, light))
    if len(glyphs) > progress.total_days * 2:
        return None
    merged = []
    for x, y, width, height, light in sorted(glyphs):
        if merged:
            px, py, pw, ph, previous_light = merged[-1]
            if (
                light == previous_light
                and 0 <= x - px - pw <= min(height, ph) * 0.6
                and x + width - px <= (max(y + height, py + ph) - min(y, py)) * 2
                and abs(y - py) <= min(height, ph) * 0.15
                and abs(y + height - py - ph) <= min(height, ph) * 0.15
            ):
                merged[-1] = (
                    px,
                    min(y, py),
                    x + width - px,
                    max(y + height, py + ph) - min(y, py),
                    light,
                )
                continue
        merged.append((x, y, width, height, light))
    day_left = progress.day_scope[0][0]
    card_left, card_right = progress.card_scope[0][0], progress.card_scope[1][0]
    half_card_width = CARD_PITCH * progress.scale * CARD_HALF_WIDTH_RATIO
    complete_glyphs = []
    for glyph in merged:
        x, _, width, _, _ = glyph
        center = day_left + x + width / 2
        if card_left + half_card_width <= center <= card_right - half_card_width:
            complete_glyphs.append(glyph)
    if len(complete_glyphs) > progress.total_days:
        return None
    for x, y, width, height, light in complete_glyphs:
        overlaps = [
            row
            for row in accepted
            if np.all(np.asarray(row[0]).min(axis=0) < (x + width, y + height))
            and np.all(np.asarray(row[0]).max(axis=0) > (x, y))
        ]
        if any(
            np.all(np.asarray(row[0]).min(axis=0) <= (x, y))
            and np.all(np.asarray(row[0]).max(axis=0) >= (x + width, y + height))
            for row in overlaps
        ):
            continue
        # 保留字形周边的实际背景，避免白色边框与浅色数字连成一片。
        glyph = cropimg(band, _scope(x - 8, y - 8, x + width + 8, y + height + 8, band))
        reading = recognize(glyph, use_det=False)
        box = [[x, y], [x + width, y], [x + width, y + height], [x, y + height]]
        if (
            not reading
            or len(reading) != 1
            or not day_positions([(box, *reading[0])], progress)
        ):
            plain = _plain_day_glyph(
                band[y : y + height, x : x + width], progress.scale, light
            )
            if plain is not None:
                reading = recognize(plain, use_det=False)
        if not reading or len(reading) != 1:
            continue
        text, score = reading[0]
        row = (box, text, score)
        if not day_positions([row], progress):
            continue
        if overlaps:
            if any(previous[1].strip() != text.strip() for previous in overlaps):
                return None
            continue
        result.append(row)
    if any(day_positions([row], progress) for row in result) and not day_positions(
        result, progress
    ):
        return None
    return result


def _receipt_positions(image, progress):
    gray = cv2.cvtColor(cropimg(image, progress.day_scope), cv2.COLOR_RGB2GRAY)
    template = loadres("event_sign_in/claimed", True)
    matches = []
    for factor in np.linspace(0.82, 1.18, 19):
        scale = progress.scale * factor
        resized = cv2.resize(template, None, fx=scale, fy=scale)
        if resized.shape[0] > gray.shape[0] or resized.shape[1] > gray.shape[1]:
            continue
        scores = cv2.matchTemplate(gray, resized, cv2.TM_CCOEFF_NORMED)
        for _ in range(5):
            _, score, _, location = cv2.minMaxLoc(scores)
            if score < 0.79:
                break
            x, y = location
            position = (
                round(x + RECEIPT_ANCHOR[0] * scale + progress.day_scope[0][0]),
                round(y + RECEIPT_ANCHOR[1] * scale + progress.day_scope[0][1]),
            )
            matches.append((score, position))
            x0, x1 = max(0, x - resized.shape[1] // 2), x + resized.shape[1] // 2
            y0, y1 = max(0, y - resized.shape[0] // 2), y + resized.shape[0] // 2
            scores[y0:y1, x0:x1] = -1
    positions = []
    for _, point in sorted(matches, reverse=True):
        if not any(
            abs(point[0] - prior[0]) < 100 * progress.scale for prior in positions
        ):
            positions.append(point)
    return positions


def _has_obscured_receipt(image, progress, x, y):
    """只在缺少日数和领取标记的完整卡位上复核被光效覆盖的勾形。"""
    scale = progress.scale
    template = cv2.resize(
        loadres("event_sign_in/claimed", True),
        None,
        fx=scale,
        fy=scale,
        interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR,
    )
    height, width = template.shape
    (left, top), (right, bottom) = progress.day_scope
    x0 = round(x - RECEIPT_ANCHOR[0] * scale)
    y0 = round(y - RECEIPT_ANCHOR[1] * scale)
    margin = round(CARD_PITCH * 0.15 * scale)
    region = image[
        max(top, y0 - margin) : min(bottom, y0 + height + margin),
        max(left, x0 - margin) : min(right, x0 + width + margin),
    ]
    if region.shape[0] < height or region.shape[1] < width:
        return False
    gray = cv2.cvtColor(region, cv2.COLOR_RGB2GRAY)
    scores = cv2.matchTemplate(gray, template, cv2.TM_CCOEFF_NORMED)
    _, score, _, (match_x, match_y) = cv2.minMaxLoc(scores)
    if score < 0.6:
        return False

    def detail(patch):
        pixels = patch.astype(np.float32)
        return pixels - cv2.GaussianBlur(pixels, (0, 0), 16 * scale)

    # 在同一位置扣除大范围亮度变化，再核对完整的领取标记。
    match = gray[match_y : match_y + height, match_x : match_x + width]
    score = cv2.matchTemplate(detail(match), detail(template), cv2.TM_CCOEFF_NORMED)
    return float(score[0, 0]) >= 0.85


def read_cards(image, progress, ocr_result):
    """Keep explicit receipts and unreadable card slots separate from day numerals."""
    numbers = day_positions(ocr_result, progress)
    receipts = _receipt_positions(image, progress)
    header_y = (
        round(np.median([point[1] for point in numbers.values()]))
        if numbers
        else round(
            np.median([point[1] for point in progress.points]) + 182 * progress.scale
        )
    )
    for box, text, score in ocr_result or []:
        if np.isfinite(score) and score >= 0.9 and "已领取" in "".join(text.split()):
            points = np.asarray(box)
            x = (points[:, 0].min() + points[:, 0].max()) / 2
            receipts.append((round(x + progress.day_scope[0][0]), header_y))
    entries = [(point[0], point[1], day, False) for day, point in numbers.items()]
    for x, y in receipts:
        near = next(
            (
                i
                for i, point in enumerate(entries)
                if abs(point[0] - x) < 80 * progress.scale
            ),
            None,
        )
        if near is None:
            entries.append((x, y, None, True))
        else:
            old = entries[near]
            entries[near] = (*old[:3], True)
    if not entries:
        return ()
    entries.sort()
    expected_pitch = CARD_PITCH * progress.scale
    gaps = np.diff([point[0] for point in entries])
    pitches = [gap / max(1, round(gap / expected_pitch)) for gap in gaps]
    pitch = float(np.median(pitches)) if pitches else expected_pitch
    if numbers:
        pitch = expected_pitch
    if not expected_pitch * 0.8 <= pitch <= expected_pitch * 1.2:
        return ()
    if numbers:
        anchor = next(iter(numbers.values()))[0]
        for index, (x, y, day, claimed) in enumerate(entries):
            aligned = anchor + round((x - anchor) / pitch) * pitch
            if day is None and claimed and abs(x - aligned) <= pitch * 0.15:
                entries[index] = (aligned, y, day, claimed)
    half_card_width = pitch * CARD_HALF_WIDTH_RATIO
    entries = [
        entry
        for entry in entries
        if entry[0] - half_card_width >= progress.card_scope[0][0]
        and entry[0] + half_card_width <= progress.card_scope[1][0]
    ]
    if not entries:
        return ()
    origin = entries[0][0]
    slots = {}
    for entry in entries:
        index = round((entry[0] - origin) / pitch)
        if abs(entry[0] - (origin + index * pitch)) > pitch * 0.15 or index in slots:
            return ()
        slots[index] = entry
    lower, upper = min(slots), max(slots)
    while origin + (lower - 1) * pitch - half_card_width >= progress.card_scope[0][0]:
        lower -= 1
    while origin + (upper + 1) * pitch + half_card_width <= progress.card_scope[1][0]:
        upper += 1
    number_origins = {
        day - round((position[0] - origin) / pitch)
        for day, position in numbers.items()
        if abs(position[0] - (origin + round((position[0] - origin) / pitch) * pitch))
        <= pitch * 0.15
    }
    if len(number_origins) > 1:
        return ()
    first_day = next(iter(number_origins), None)
    number_y = round(np.median([entry[1] for entry in entries]))
    cards = []
    row_y = np.median([point[1] for point in progress.points])
    for index in range(lower, upper + 1):
        x, y, day, claimed = slots.get(
            index, (origin + index * pitch, number_y, None, False)
        )
        if index not in slots and first_day is not None:
            claimed = _has_obscured_receipt(image, progress, x, header_y)
        if claimed and first_day is not None:
            day = first_day + index
        if day is not None and not 1 <= day <= progress.total_days:
            return ()
        scope = _scope(
            x - half_card_width,
            row_y + 100 * progress.scale,
            x + half_card_width,
            row_y + 650 * progress.scale,
            image,
        )
        cards.append(Card(day, (round(x), round(y)), claimed, scope))
    return tuple(cards)
