import lzma
import pickle
from concurrent.futures import ThreadPoolExecutor
from functools import cache, lru_cache
from math import sqrt

import cv2
import numpy as np

from arknights_mower.utils.image import cropimg, thres2
from arknights_mower.utils.log import logger
from arknights_mower.utils.operation_timing import timed_step
from arknights_mower.utils.resource_pkg import (
    register_resource_reload,
    resource_pkg_path,
)

kernel = np.ones((10, 10), np.uint8)
_NAME_FIELD_SHAPE = (42, 200)
_NAME_FIELD_MIN_MARGIN = 0.05


def idle_card_confirmed(img, scope):
    """普通选人页的进驻卡片左上角有深色房号牌，空闲卡片在此处露出浅色底。"""
    if not isinstance(img, np.ndarray) or img.shape != (1080, 1920, 3) or scope is None:
        return False
    (left, top), (right, bottom) = scope
    if (
        left < 0
        or top not in (488, 909)
        or right > img.shape[1]
        or bottom > img.shape[0]
        or not 180 <= right - left <= 210
    ):
        return False
    # 只取房号牌上沿。距姓名条上沿 362 像素处已进入立绘，心情为 0 时会染红。
    strip = img[top - 371 : top - 362, left + 3 : left + 105]
    return bool((strip.min(axis=2) > 155).mean() >= 0.9)


def estimate_agent_mood(img, scope):
    """绿色笑脸为 24、红色为 0；其余卡片按白条粗估，裁切返回未知。"""
    if (
        not isinstance(img, np.ndarray)
        or img.ndim != 3
        or img.shape[2] != 3
        or scope is None
    ):
        return None
    (left, top), (right, bottom) = scope
    if (
        left < 0
        or top < 28
        or right > img.shape[1]
        or bottom > img.shape[0]
        or not 180 <= right - left <= 210
    ):
        return None
    # 姓名框左侧定位固定的笑脸及白条，避开选中边框和技能图标。
    icon = img[top - 28 : top - 2, left + 16 : left + 43]
    hsv = cv2.cvtColor(icon, cv2.COLOR_RGB2HSV)
    colored = (hsv[:, :, 1] > 80) & (hsv[:, :, 2] > 150)
    mood_color = (hsv[:, :, 0] < 85) | (hsv[:, :, 0] > 170)
    if np.count_nonzero(colored & mood_color) < 15:
        return None
    # 只在笑脸圆内分类，避免立绘、技能和选中边框的颜色干扰。
    yy, xx = np.ogrid[:26, :27]
    face = ((xx - 13) ** 2 + (yy - 13) ** 2 <= 11**2) & colored
    hue = hsv[:, :, 0]
    votes = (
        np.count_nonzero(face & ((hue < 10) | (hue > 170))),
        np.count_nonzero(face & (hue >= 16) & (hue < 37)),
        np.count_nonzero(face & (hue >= 37) & (hue < 85)),
    )
    ranked = sorted(votes)
    if ranked[-1] >= 15 and ranked[-1] >= 2 * ranked[-2]:
        if votes[0] == ranked[-1]:
            return 0.0
        if votes[2] == ranked[-1]:
            return 24.0
    bar = img[top - 17 : top - 13, left + 45 : left + 171]
    bright = bar.min(axis=2) > 185
    neutral = np.ptp(bar, axis=2) < 45
    filled = (bright & neutral).mean(axis=0) >= 0.5
    visible = (bar.max(axis=2) > 30).mean(axis=0) >= 0.5
    if visible.mean() < 0.9:
        return None
    # 白条连续地从左向右延伸；不把立绘反光或遮挡当心情。
    indices = np.flatnonzero(filled)
    if indices.size and (indices[0] > 4 or np.any(np.diff(indices) > 3)):
        return None
    # 黄色笑脸未回满，条长误差不能使其被筛成满心情。
    return max(0.1, min(23.9, round(float(filled.mean() * 24), 1)))


def _load_models():
    with lzma.open(
        str(resource_pkg_path("arknights_mower/models/operator_select.model")), "rb"
    ) as f:
        select = pickle.loads(f.read())
    with lzma.open(
        str(resource_pkg_path("arknights_mower/models/operator_train.model")), "rb"
    ) as f:
        train = pickle.loads(f.read())
    if not isinstance(select, dict) or not isinstance(train, dict):
        raise ValueError("干员选择识别模型格式错误")
    return select, train


OP_SELECT, OP_TRAIN = _load_models()


@register_resource_reload
def reload_resource_models() -> None:
    select, train = _load_models()
    OP_SELECT.clear()
    OP_SELECT.update(select)
    OP_TRAIN.clear()
    OP_TRAIN.update(train)
    _packed_selection_names.cache_clear()
    _packed_training_names.cache_clear()
    _match_name_template.cache_clear()
    _name_field_templates.cache_clear()
    _match_name_field_template.cache_clear()


def pack_name_templates(templates, shape):
    if not templates or any(t.shape != shape for t in templates.values()):
        return None
    pixels = np.stack(list(templates.values())).reshape(len(templates), -1)
    if np.any((pixels != 0) & (pixels != 255)):
        return None
    return (
        tuple(templates),
        np.packbits(pixels, axis=1),
        np.count_nonzero(pixels, axis=1),
    )


def binary_name_candidates(sample, shape, model, *, score_ratio=1.0):
    """筛选二值姓名模板。其他格式由调用方按原方法逐一匹配。"""
    if model is None or sample.shape != (shape[0] + 4, shape[1] + 4):
        return None
    if np.any((sample != 0) & (sample != 255)):
        return None
    names, templates, template_counts = model
    patches = np.lib.stride_tricks.sliding_window_view(sample, shape)
    patches = patches.reshape(-1, np.prod(shape))
    patch_counts = np.count_nonzero(patches, axis=1)
    distances, offsets = cv2.batchDistance(
        templates,
        np.packbits(patches, axis=1),
        cv2.CV_32S,
        normType=cv2.NORM_HAMMING,
        K=len(patches),
    )
    # 二值图的归一化相关系数等于共同白点数除以两图白点数的几何平均。
    template_counts = template_counts[:, None]
    sample_counts = patch_counts[offsets]
    overlap_twice = template_counts + sample_counts - distances
    norm = np.sqrt(np.maximum(template_counts * sample_counts, 1))
    scores = (overlap_twice / (2 * norm)).max(axis=1)
    return _name_candidates(names, scores, score_ratio)


def _name_candidates(names, scores, score_ratio):
    # 为 OpenCV 的浮点误差留出余量，按原模板顺序核验候选和并列项。
    minimum = scores.max() * score_ratio - 1e-5
    return [names[i] for i in np.flatnonzero(scores >= minimum)]


@lru_cache(maxsize=1)
def _packed_selection_names():
    return pack_name_templates(OP_SELECT, _NAME_FIELD_SHAPE)


def _right_aligned_training_name(template):
    left, _, width, _ = cv2.boundingRect(template)
    if not width:
        return template
    # 沿用循环移位，在最右白点后保留膨胀产生的五像素边距。
    split = (left + width + 5) % template.shape[1]
    if not split:
        return template
    return cv2.hconcat((template[:, split:], template[:, :split]))


@lru_cache(maxsize=2)
def _packed_training_names(right_align):
    """按对齐方向每八列打包一组，同时记录各组末尾的累计白点数。"""
    if not OP_TRAIN:
        return None
    h, w = _NAME_FIELD_SHAPE
    packed = np.empty((len(OP_TRAIN), w // 8, h), dtype=np.uint8)
    for row, template in zip(packed, OP_TRAIN.values()):
        if (
            template.shape != (h, w)
            or template.dtype != np.uint8
            # uint8 非零像素只有全部为 255 时才取到这个上限。
            or cv2.sumElems(template)[0] != 255 * cv2.countNonZero(template)
        ):
            return None
        if right_align:
            template = cv2.flip(_right_aligned_training_name(template), 1)
        row[:] = np.packbits(template, axis=1).T
    popcount = np.array([i.bit_count() for i in range(256)], dtype=np.uint8)
    counts = cv2.LUT(packed.reshape(len(packed), -1), popcount).reshape(packed.shape)
    prefix = counts.sum(axis=2, dtype=np.int32).cumsum(axis=1, dtype=np.int32)
    return tuple(OP_TRAIN), packed, prefix


def _training_name_candidates(sample, right_align):
    h, w = _NAME_FIELD_SHAPE
    if sample.shape != (h + 4, w + 4) or cv2.countNonZero(cv2.inRange(sample, 1, 254)):
        return None
    if right_align:
        sample = cv2.flip(sample, 1)
    x, y, width, height = cv2.boundingRect(sample)
    # 白点都落在 25 个窗口的交集内时，各偏移的分母相同。
    if width and (x < 4 or y < 4 or x + width > w or y + height > h):
        return None
    model = _packed_training_names(right_align)
    if model is None:
        return None
    if not width:
        return []
    names, packed, prefix = model
    # 每个窗口只需比较到姓名最右侧的白点。省略部分的模板白点仍计入分母。
    groups = (x + width + 7) // 8
    end = groups * 8
    windows = np.lib.stride_tricks.sliding_window_view(sample[:, : end + 4], (h, end))
    patches = np.packbits(windows, axis=-1).swapaxes(-1, -2).reshape(25, -1)
    distance, _ = cv2.batchDistance(
        packed[:, :groups].reshape(len(names), -1),
        patches,
        cv2.CV_32S,
        normType=cv2.NORM_HAMMING,
        K=1,
    )
    # 白点数固定，最小汉明距离对应最大的共同白点数。
    count = cv2.countNonZero(sample)
    overlap_twice = prefix[:, groups - 1] + count - distance.ravel()
    scores = overlap_twice / (2 * np.sqrt(np.maximum(prefix[:, -1] * count, 1)))
    return _name_candidates(names, scores, 1.0)


@lru_cache(maxsize=256)
def _match_name_template(train, shape, pixels, *, right_align=False):
    """仅复用完全相同的归一化名字像素；卡片坐标每帧重新分割。"""
    tpl = np.frombuffer(pixels, dtype=np.uint8).reshape(shape)
    max_score = 0
    best_operator = ""
    templates = OP_TRAIN if train else OP_SELECT
    if train:
        candidates = _training_name_candidates(tpl, right_align)
    else:
        candidates = binary_name_candidates(
            tpl, _NAME_FIELD_SHAPE, _packed_selection_names()
        )
    for operator in templates if candidates is None else candidates:
        template = templates[operator]
        if train and right_align:
            template = _right_aligned_training_name(template)
        result = cv2.matchTemplate(tpl, template, cv2.TM_CCORR_NORMED)
        _, max_val, _, _ = cv2.minMaxLoc(result)
        if max_val > max_score:
            max_score = max_val
            best_operator = operator
    return best_operator if max_score > 0.6 else ""


def match_operator_name(image, *, dark_text=False):
    """Match one complete name field with the existing selection templates."""
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    return _match_name_field_template(gray.shape, gray.tobytes(), dark_text)


def _foreground_bits(image):
    return int.from_bytes(np.packbits(image).tobytes(), "little")


@lru_cache(maxsize=1)
def _name_field_templates():
    templates = {}
    for name, template in OP_SELECT.items():
        height = cv2.boundingRect(cv2.findNonZero(template))[3]
        if not height:
            continue
        packed = None
        if template.shape == _NAME_FIELD_SHAPE and np.all(
            (template == 0) | (template == 255)
        ):
            bits = _foreground_bits(template)
            packed = bits, 1 / sqrt(bits.bit_count())
        # Long names use smaller fonts. Allow one pixel of height variation.
        heights = tuple(height + offset for offset in (-1, -0.5, 0, 0.5, 1))
        templates[name] = template, heights, packed
    return templates


@lru_cache(maxsize=256)
def _match_name_field_template(shape, pixels, dark_text):
    gray = np.frombuffer(pixels, dtype=np.uint8).reshape(shape)
    mode = cv2.THRESH_BINARY_INV if dark_text else cv2.THRESH_BINARY
    _, binary = cv2.threshold(gray, 140, 255, mode)
    # Border text may be clipped; never infer identity from a partial glyph.
    if binary[0].any() or binary[-1].any() or binary[:, 0].any() or binary[:, -1].any():
        return ""
    points = cv2.findNonZero(binary)
    if points is None:
        return ""
    _, _, _, height = cv2.boundingRect(points)
    if height < 15:
        return ""

    @cache
    def scaled(target_height):
        return _normalize_name_field(gray, target_height / height, mode)

    @cache
    def windows(target_height):
        sample = scaled(target_height)
        result = []
        if sample is not None:
            # The two-pixel border permits five positions on each axis.
            h, w = _NAME_FIELD_SHAPE
            for y in range(sample.shape[0] - h + 1):
                for x in range(sample.shape[1] - w + 1):
                    bits = _foreground_bits(sample[y : y + h, x : x + w])
                    if bits:
                        result.append((bits, 1 / sqrt(bits.bit_count())))
        return result

    templates = _name_field_templates()
    estimates = {}
    for name, (_, heights, packed) in templates.items():
        if packed is None:
            continue
        bits, norm = packed
        # Binary normalized correlation divides the foreground intersection
        # by the geometric mean of the two foreground counts.
        estimates[name] = norm * max(
            (
                (bits & window).bit_count() * scale
                for target_height in heights
                for window, scale in windows(target_height)
            ),
            default=0,
        )

    # Keep OpenCV's floating-point decisions at both cutoffs. A runner-up
    # outside the 0.05 margin plus rounding tolerance cannot change the result.
    lowest = max(estimates.values(), default=0) - _NAME_FIELD_MIN_MARGIN - 0.00001
    scores = []
    for name, (template, heights, _) in templates.items():
        if name in estimates and estimates[name] < lowest:
            continue
        best = 0
        for target_height in heights:
            if (sample := scaled(target_height)) is not None:
                score = cv2.matchTemplate(sample, template, cv2.TM_CCORR_NORMED).max()
                best = max(best, float(score))
        scores.append((best, name))
    scores.sort(reverse=True)
    if not scores or scores[0][0] <= 0.6:
        return ""
    if len(scores) > 1 and scores[0][0] - scores[1][0] < _NAME_FIELD_MIN_MARGIN:
        return ""
    return scores[0][1]


def _normalize_name_field(gray, scale, mode):
    gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    _, binary = cv2.threshold(gray, 140, 255, mode)
    binary = cv2.copyMakeBorder(binary, 10, 10, 10, 10, cv2.BORDER_CONSTANT, value=0)
    contours, _ = cv2.findContours(
        cv2.dilate(binary, kernel), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
    )
    if not contours:
        return None
    # Preserve separated punctuation as part of the full name.
    x, y, w, h = cv2.boundingRect(np.vstack(contours))
    if h > _NAME_FIELD_SHAPE[0] or w > _NAME_FIELD_SHAPE[1]:
        return None
    template = np.zeros(_NAME_FIELD_SHAPE, dtype=np.uint8)
    template[:h, :w] = binary[y : y + h, x : x + w]
    template = cv2.copyMakeBorder(template, 2, 2, 2, 2, cv2.BORDER_CONSTANT, value=0)
    return template


def _has_trust_icon(name_strip):
    # 信赖百分比前的双人图标在姓名条左侧。排序箭头先变化时，旧卡片仍可能显示它。
    icon = name_strip[:, 12:48]
    if not np.any(icon[3:10, 5:16] > 175):
        return False
    mask = cv2.inRange(icon, 176, 255)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    parts = [cv2.boundingRect(c) for c in contours]
    heads = sorted(
        x for x, y, w, h in parts if 2 <= y <= 4 and 6 <= w <= 9 and 6 <= h <= 8
    )
    return (
        len(heads) == 2
        and 12 <= heads[1] - heads[0] <= 16
        and any(
            abs(x - heads[0]) <= 2 and 10 <= y <= 12 and 20 <= w <= 24 and 16 <= h <= 20
            for x, y, w, h in parts
        )
    )


def _name_regions(image):
    contours, _ = cv2.findContours(
        cv2.dilate(image, kernel), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
    )
    regions = []
    for x, y, w, h in sorted(map(cv2.boundingRect, contours)):
        if regions:
            left, top, width, height = regions[-1]
            gap = x - (left + width)
            overlap = min(top + height, y + h) - max(top, y)
            # “波卜”两字膨胀后仍相隔四列。两侧都要有字高和笔画宽度，排除卡片边线。
            if 0 <= gap <= 6 and overlap >= 27 and min(width, w) >= 18:
                bottom = max(top + height, y + h)
                top = min(top, y)
                regions[-1] = left, top, x + w - left, bottom - top
                continue
        regions.append((x, y, w, h))
    return regions


@timed_step("names")
def operator_list(img, draw=False, full_scan=True):
    name_y = ((488, 520), (909, 941))
    line1 = cropimg(img, tuple(zip((600, 1860 if not full_scan else 1920), name_y[0])))
    hsv = cv2.cvtColor(line1, cv2.COLOR_RGB2HSV)
    mask = cv2.inRange(hsv, (98, 140, 200), (102, 255, 255))
    line1 = cv2.cvtColor(line1, cv2.COLOR_RGB2GRAY)
    line1[mask > 0] = (255,)
    line1 = thres2(line1, 140)

    last_line = line1[-1]
    prev = last_line[0]
    start = None
    name_x = []
    for i in range(1, line1.shape[1]):
        curr = last_line[i]
        if prev == 0 and curr == 255 and start and i - start > 186:
            name_x.append((start + 600, i + 598))
        elif prev == 255 and curr == 0:
            start = i
        prev = curr

    right_clipped_name_left = None
    if full_scan and img.shape[1] == 1920 and prev == 0 and start is not None:
        name_left = start + 600
        # 选中边框扩宽姓名条后可能没有结束像素；只接纳右缘少量裁切。
        # 沿用普通卡片的 225 像素宽度和 95% 可见要求，缩小扫描不补尾列。
        if name_left + 203 > 1920 and 1920 - (name_left - 22) >= 225 * 0.95:
            right_clipped_name_left = name_left
            name_x.append((name_left, 1918))

    name_p = []
    for x in name_x:
        for y in name_y:
            name_p.append(tuple(zip(x, y)))

    op_name = []
    # 名字只占两条横带；遮罩分割后的 line1 不可用于名字识别。
    gray_rows = (
        {
            y0: cv2.cvtColor(
                img[y0:y1, 600 : 1920 if full_scan else 1860], cv2.COLOR_RGB2GRAY
            )
            for y0, y1 in name_y
        }
        if name_p
        else {}
    )

    def process_name_region(p):
        (x0, y0), (x1, _) = p
        im = gray_rows[y0][:, x0 - 600 : x1 - 600]
        if _has_trust_icon(im):
            return ""
        im = thres2(im, 140)
        im = cv2.copyMakeBorder(im, 10, 10, 10, 10, cv2.BORDER_CONSTANT, None, (0,))
        regions = _name_regions(im)
        if not regions:
            # 空白或裁切卡片只保留位置，不阻断同页其他干员的识别。
            return ""
        x, y, w, h = regions[0]
        if x0 == right_clipped_name_left and x + w >= im.shape[1] - 10:
            # 姓名轮廓触及裁切边界时不能按残字猜身份。
            return ""
        im = im[y : y + h, x : x + w]
        tpl = np.zeros(_NAME_FIELD_SHAPE, dtype=np.uint8)
        if im.shape[0] > tpl.shape[0] or im.shape[1] > tpl.shape[1]:
            # 异常轮廓不能截断后猜名字，也不能让模板赋值失败拖累整页。
            return ""
        tpl[: im.shape[0], : im.shape[1]] = im
        tpl = cv2.copyMakeBorder(tpl, 2, 2, 2, 2, cv2.BORDER_CONSTANT, None, (0,))
        return _match_name_template(False, tpl.shape, tpl.tobytes())

    if name_p:
        # 在线程池启动前只打包一次，避免首屏多张卡片并发构建同一份模板。
        _packed_selection_names()
    with ThreadPoolExecutor() as executor:
        op_name = list(executor.map(process_name_region, name_p))

    if draw:
        display = img.copy()
        for p in name_p:
            cv2.rectangle(display, p[0], p[1], (255, 0, 0), 3)
        display = cv2.cvtColor(display, cv2.COLOR_RGB2BGR)
        cv2.imshow("Image", display)
        cv2.waitKey(0)
        cv2.destroyAllWindows()

    return tuple(zip(op_name, name_p))


@timed_step("names")
def operator_list_train(img, draw=False, full_scan=True):
    name_y = ((479, 506), (895, 922))
    name_p_row = [[], []]
    complete_fronts = [[], []]
    trailing_fronts = [None, None]
    for yi, (top, _) in enumerate(name_y):
        line = img[top : top + 1, 545:1920]
        hsv = cv2.cvtColor(line, cv2.COLOR_RGB2HSV)
        mask = cv2.inRange(hsv, (98, 140, 200), (102, 255, 255))
        gray = cv2.cvtColor(line, cv2.COLOR_RGB2GRAY)
        gray[mask > 0] = 255
        row = thres2(gray, 85)[0]

        # 相邻跳变点之间颜色恒定。首尾两段只检查画面内可见的长度。
        edges = (np.flatnonzero(row[1:] != row[:-1]) + 1).tolist()
        bounds = [0, *edges, len(row)]
        front_edge = back_edge = None
        for left, i, right in zip(bounds, edges, bounds[2:]):
            if left and i - left < 10:
                continue
            if row[i] == 0:
                if right < len(row) and right - i < 20:
                    continue
                if front_edge is None or i - front_edge > 200:
                    front_edge = i
            elif (
                (right == len(row) or right - i >= 10)
                and front_edge is not None
                and 160 < i - front_edge < 200
                and (back_edge is None or i - back_edge > 200)
            ):
                back_edge = i
                name_x = (back_edge + 543 - 175, back_edge + 543)
                name_p_row[yi].append(tuple(zip(name_x, name_y[yi])))
                complete_fronts[yi].append(front_edge)

        if front_edge is not None and (back_edge is None or front_edge > back_edge):
            trailing_fronts[yi] = front_edge

    # 右侧阴影可能遮掉一行的亮色右边界；用同帧完整卡片交叉确认范围。
    # 工作中遮罩会改变另一行的左边界，此时以本行前一张卡的宽度核对右边界。
    for yi, front in enumerate(trailing_fronts):
        if front is None:
            continue
        for peer_front, peer_scope in zip(complete_fronts[1 - yi], name_p_row[1 - yi]):
            offset = front - peer_front
            left, right = peer_scope[0][0] + offset, peer_scope[1][0] + offset
            if abs(offset) > 3 and complete_fronts[yi]:
                previous_right = name_p_row[yi][-1][1][0]
                right = previous_right + front - complete_fronts[yi][-1]
                left = right - 175
                offset = right - peer_scope[1][0]
            if abs(offset) <= 3 and right >= 1790 and right <= img.shape[1]:
                name_p_row[yi].append(tuple(zip((left, right), name_y[yi])))
                break

    name_p = []
    max_length = max(len(row) for row in name_p_row)
    for col_index in range(max_length):
        for row in name_p_row:
            if col_index < len(row):
                name_p.append(row[col_index])
    logger.debug(name_p)

    def process_name_region(p):
        region = cropimg(img, p)
        im = cv2.cvtColor(region, cv2.COLOR_RGB2GRAY)
        im = thres2(im, 140)
        im = cv2.copyMakeBorder(im, 10, 10, 10, 10, cv2.BORDER_CONSTANT, None, (0,))
        leading = cv2.cvtColor(region[:, :12], cv2.COLOR_RGB2HSV)
        yellow = cv2.inRange(leading, (15, 100, 140), (40, 255, 255))
        special_focus = cv2.countNonZero(yellow) >= 12
        if special_focus:
            # 特别关注图案仅在与完整姓名分离时清除，不能沿中点或连字符截断。
            upper = im[: 10 + (p[1][1] - p[0][1]) // 2]
            contours, _ = cv2.findContours(
                cv2.dilate(upper, kernel), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
            )
            text_regions = [
                rect
                for contour in contours
                if (rect := cv2.boundingRect(contour))[2] > 30
            ]
            if (
                len(text_regions) == 2
                and min(text_regions, key=lambda rect: rect[0])[2] <= 45
            ):
                im[:, : max(text_regions, key=lambda rect: rect[0])[0]] = 0
        # 训练位姓名靠右，忽略左侧独立图标。
        regions = [rect for rect in _name_regions(im) if rect[2] > 30]
        x, y, w, h = regions[-1] if regions else (0, 0, 0, 0)
        h = h if h <= 42 else 42
        w = w if w <= 200 else 200
        im = im[y : y + h, x : x + w]
        tpl = np.zeros(_NAME_FIELD_SHAPE, dtype=np.uint8)
        left = tpl.shape[1] - im.shape[1] if special_focus else 0
        tpl[: im.shape[0], left : left + im.shape[1]] = im
        tpl = cv2.copyMakeBorder(tpl, 2, 2, 2, 2, cv2.BORDER_CONSTANT, None, (0,))
        return _match_name_template(
            True, tpl.shape, tpl.tobytes(), right_align=special_focus
        )

    op_name = [process_name_region(p) for p in name_p]
    logger.debug(op_name)
    if draw:
        display = img.copy()
        for p in name_p:
            cv2.rectangle(display, p[0], p[1], (255, 0, 0), 3)
        display = cv2.cvtColor(display, cv2.COLOR_RGB2BGR)
        cv2.imwrite("train.png", display)
        scale_percent = 66.67  # 缩放比例
        width = int(display.shape[1] * scale_percent / 100)
        height = int(display.shape[0] * scale_percent / 100)
        dim = (width, height)
        display = cv2.resize(display, dim, interpolation=cv2.INTER_AREA)
        cv2.imshow("Image", display)
        cv2.waitKey(0)
        cv2.destroyAllWindows()
    logger.debug(tuple(zip(op_name, name_p)))
    return tuple(zip(op_name, name_p))
