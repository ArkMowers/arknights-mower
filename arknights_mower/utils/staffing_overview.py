"""进驻总览的设施编号、选中房间和同帧驻员读数。"""

from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from datetime import datetime
from functools import cache, lru_cache

import cv2
import numpy as np

from arknights_mower.utils.image import loadres
from arknights_mower.utils.manufacture_digits import (
    read_facility_digit,
    read_overview_mood,
    read_overview_recovery_rate,
    read_overview_timer,
)
from arknights_mower.utils.manufacture_product import TRADE_PRODUCTS
from arknights_mower.utils.plan import RIGHT_SIDE_ROOM_CAPACITY
from arknights_mower.utils.resource_pkg import register_resource_reload

_LONG_NAME_WIDTH = 130
_MOOD_PER_PIXEL = 24 / 118
_COLORS = {"制造站": (255, 204, 0), "贸易站": (51, 204, 255), "发电站": (204, 255, 102)}
# 按进驻总览的设施顺序排列。带图标的房间字模只取名称，宿舍还要去掉楼层前缀 B。
_FACILITIES = {
    "控制中枢": ("central", 224),
    "会客室": ("meeting", 187),
    "制造站": ("manufacture", None),
    "贸易站": ("trade", None),
    "发电站": ("power", None),
    "办公室": ("contact", 187),
    "回收站": ("recycle", None),
    "训练室": ("train", None),
    "加工站": ("factory", None),
    "宿舍": ("dormitory", 150),
}
# 右栏固定画五格，设施最大岗位数以外的斜线格不参与空房判断。
_SLOT_LIMITS = {
    **RIGHT_SIDE_ROOM_CAPACITY,
    "central": 5,
    "dormitory": 5,
    "power": 1,
    "manufacture": 3,
    "trade": 3,
}
_NUMBERS = {**dict.fromkeys(_COLORS, "123456789"), "宿舍": "1234"}
FACILITY_ORDER = {
    name + digit: (index, digit)
    for index, name in enumerate(_FACILITIES)
    for digit in _NUMBERS.get(name, ("",))
}
# 排班表只支持中级作战记录。源石碎片有两种配方，不能按类别推断。
_MANUFACTURE_LABELS = {"贵金属": "gold", "作战记录": "exp3"}
_TRADE_LABELS = {v.strategy_name: k for k, v in TRADE_PRODUCTS.items()}


def _slot_tops(title):
    # 这几间设施没有“房间运行信息”，干员名单紧跟在设施名称下方。
    top = 553 if title in ("会客室", "办公室", "训练室", "加工站") else 751
    return range(top, top + 5 * 48, 48)


@dataclass(frozen=True)
class Slot:
    name: str = ""
    mood: int | None = None
    seconds: int | None = None
    bar_mood: float | None = field(default=None, compare=False)
    work_rate_sample: bool = field(default=False, compare=False)


@dataclass(frozen=True)
class OverviewReading:
    slots: tuple[Slot, ...]
    captured_at: datetime
    product: str | None
    recovery_rate: float | None = None


def single_production_slot(img, title, y):
    if title.startswith("发电站"):
        return True
    if not title.startswith(("制造站", "贸易站")):
        return False
    # 一级设施只有第一格亮起。排班人数不能证明实际容量。
    level = img[y + 25 : y + 48]
    first = level[:, 810:818].mean(axis=(0, 1))
    return bool(
        max(abs(first - _COLORS[title[:-1]])) < 32 and level[:, 825:852].max() < 120
    )


def _slot_plus(gray):
    # 灰底白色加号，两笔各约 59 像素。排除亮色头像、半遮挡和单条白线。
    if gray.min() < 105:
        return False
    ink = gray > 220
    return (
        500 <= ink.sum() <= 850
        and np.count_nonzero(ink[40:49].sum(axis=1) >= 53) >= 4
        and np.count_nonzero(ink[:, 38:47].sum(axis=0) >= 53) >= 4
    )


def _slot_lock(gray):
    # 深灰底上的锁宽约 36、高约 45 像素，上方锁环中空，下方锁身较宽。
    if gray.min() < 40 or gray.max() > 165:
        return False
    ink = cv2.inRange(gray, 100, 165)
    x, y, w, h = cv2.boundingRect(ink)
    return (
        23 <= x <= 27
        and 13 <= y <= 18
        and 34 <= w <= 38
        and 43 <= h <= 47
        and not ink[26:32, 39:46].any()
        and cv2.countNonZero(ink[38:57, 27:58]) >= 500
    )


def dorm_selection_x(img, y):
    """点击橙框会进入锁定编辑，普通选人只点没有橙框的床位。"""
    for x in range(1020, 1693, 168):
        # 同时检查上沿和左沿，排除干员立绘的橙色区域。
        card = img[y + 21 : y + 148, x - 77 : x + 60]
        top = cv2.inRange(card[:9, 17:], (185, 75, 0), (255, 155, 85))
        if np.count_nonzero(top) < 180:
            return x
        side = cv2.inRange(card[17:, :9], (185, 75, 0), (255, 155, 85))
        if np.count_nonzero(side) < 165:
            return x
    return None


def _facility_key(title):
    if title in FACILITY_ORDER:
        return _FACILITIES[title.rstrip("123456789")][0]
    return None


def empty_room_card(img, title, y):
    """左栏名单为空时，用目标卡片核实所有开放岗位。"""
    key = _facility_key(title)
    if key is None:
        return False
    capacity = _SLOT_LIMITS[key]
    locked = False
    for i in range(capacity):
        x = 1020 + i * 168
        gray = cv2.cvtColor(img[y + 60 : y + 144, x - 42 : x + 42], cv2.COLOR_RGB2GRAY)
        if not locked and _slot_plus(gray):
            continue
        # 至少有一个开放岗位，锁只能连续出现在末尾。训练室协助位和训练位分别核对。
        if not i or key in ("train", "dormitory") or not _slot_lock(gray):
            return False
        locked = True
    return True


def training_slots_match(img, y, slots, *, active=False):
    """分别核对两个岗位的加号和边框，训练中两岗都显示暗边。"""
    if len(slots) != 2:
        return False
    for x, slot in zip((1020, 1188), slots):
        gray = cv2.cvtColor(img[y + 35 : y + 146, x - 85 : x + 85], cv2.COLOR_RGB2GRAY)
        plus = _slot_plus(gray[25:109, 43:127])
        if not slot.name:
            if not plus:
                return False
            continue
        if plus:
            return False
        for edge in (gray[:, 9:14], gray[:, 157:162]):
            brightness = edge.mean(axis=0).max()
            if active:
                if not 95 <= brightness <= 155:
                    return False
            elif brightness < 215:
                return False
    return True


def training_active(img, y):
    """只从右侧训练位的“训练中”字模确认忙碌，暗边本身不能证明正在训练。"""
    try:
        label = loadres("training_active", gray=True)
    except (KeyError, OSError, cv2.error):
        return False
    if label is None or label.shape != (29, 88) or not np.ptp(label):
        return False
    crop = img[y + 128 : y + 170, 1147:1247]
    if crop.shape[:2] != (42, 100):
        return False
    ink = cv2.inRange(cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY), 165, 255)
    return cv2.matchTemplate(ink, label, cv2.TM_CCOEFF_NORMED).max() >= 0.8


def training_idle_on_map(img):
    """在基建地图上同帧核对训练室名称和紧下方的“空闲中”。"""
    try:
        title = _facility_templates()["训练室"]
        idle = loadres("training_idle", gray=True)
    except (KeyError, OSError, cv2.error):
        return False
    if idle is None or idle.shape != (40, 100) or not np.ptp(idle):
        return False
    gray = cv2.cvtColor(img[300:1020], cv2.COLOR_RGB2GRAY)
    name = cv2.resize(title, None, fx=0.94, fy=0.94)
    _, score, _, (x, y) = cv2.minMaxLoc(
        cv2.matchTemplate(gray, name, cv2.TM_CCOEFF_NORMED)
    )
    if score < 0.88 or y + 68 > len(gray):
        return False
    crop = gray[y + 32 : y + 68, max(0, x - 8) : x + 80]
    # 地图横向移动后，文字栅格化的宽度可能相差一个像素。
    return any(
        cv2.matchTemplate(
            crop, cv2.resize(idle, (width, 25)), cv2.TM_CCOEFF_NORMED
        ).max()
        >= 0.76
        for width in (64, 65)
    )


def _map_work_type(img, position):
    x, y = map(int, position[0])
    if x < 0 or x + 30 > 1920 or y < 0 or y + 100 > 1080:
        return None
    strip = img[y + 28 : y + 100, x + 10 : x + 23].astype(int)
    for name, color in _COLORS.items():
        if (np.abs(strip - color).max(axis=2) < 32).mean() > 0.8:
            return name
    return None


def work_titles(img=None, rooms=None, *, planned=None):
    """按排班表从 B101 到 B303 分类型编号，地图只补缺失的类型。"""
    if planned is None:
        planned = {room: "" for room in rooms if room.startswith("room_")}
    counts = Counter()
    titles = {}
    for room, name in sorted(planned.items()):
        if name not in _COLORS and img is not None and room in rooms:
            name = _map_work_type(img, rooms[room])
        if name not in _COLORS:
            break
        counts[name] += 1
        titles[room] = name + str(counts[name])
    return titles


def overview_tab(img):
    if not isinstance(img, np.ndarray) or img.shape != (1080, 1920, 3):
        return None
    # 两个页签底色互斥，另核对左栏分隔线，排除选人页和确认弹窗。
    if (np.abs(img[200:900, 600, 0].astype(int) - 120) < 22).mean() <= 0.9:
        return None
    # 取页签文字下方的底色，避免压缩后文字边缘的单个像素偏色。
    work = img[83:91, 1500:1550].mean(axis=(0, 1))
    rest = img[83:91, 1750:1800].mean(axis=(0, 1))
    if max(abs(work - (0, 136, 171))) < 25 and max(abs(rest - 74)) < 25:
        return "work"
    if max(abs(rest - (1, 110, 102))) < 25 and max(abs(work - 74)) < 25:
        return "rest"
    return None


@cache
def _label_templates():
    labels = ("贵金属", "作战记录", "龙门商法", "开采协力", "未进驻")
    try:
        atlas = loadres("room/overview_labels", gray=True)
    except (OSError, cv2.error):
        return {}
    if atlas is None or atlas.shape != (len(labels) * 33, 120):
        return {}
    return dict(zip(labels, np.vsplit(atlas, len(labels)), strict=True))


def _label(crop, candidates):
    gray = cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY)
    templates = _label_templates()
    matches = [
        name
        for name in candidates
        if (template := templates.get(name)) is not None
        and np.ptp(template)
        and cv2.matchTemplate(gray, template, cv2.TM_CCOEFF_NORMED).max() >= 0.85
    ]
    return matches[0] if len(matches) == 1 else ""


@cache
def _facility_templates():
    templates = {}
    for name, (key, end) in _FACILITIES.items():
        try:
            template = loadres(f"room/{key}", gray=True)
        except (OSError, cv2.error):
            continue
        if template is None:
            continue
        if key == "recycle":
            template = template[9:50, 63:]
        elif end:
            template = template[18:59, 73:end]
        if (
            template.shape[0] == 41
            and 77 <= template.shape[1] <= 151
            and np.ptp(template)
        ):
            templates[name] = template
    return templates


def _facility_title(crop, panel):
    """右栏白字，左栏和选人页黑字略小。编号始终从原图单独读取。"""
    gray = cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY)
    if not _facility_templates():
        return ""
    name = _match_facility_title(gray.shape, gray.tobytes(), panel)
    card = panel in ("work", "rest")
    if name not in _NUMBERS or (panel == "detail" and name == "宿舍"):
        return name
    if card:
        number = gray[:, 79:114] if name == "宿舍" else gray[:, 117:146]
        ink = cv2.inRange(number, 151, 255)
    else:
        start = 79 if name == "宿舍" else 115
        ink = cv2.inRange(gray[:, start : start + 35], 0, 119)
    digit = read_facility_digit(ink)
    return name + digit if digit and digit in _NUMBERS[name] else ""


@lru_cache(maxsize=64)
def _match_facility_title(shape, pixels, panel):
    gray = np.frombuffer(pixels, np.uint8).reshape(shape)
    card = panel in ("work", "rest")
    if card:
        field = gray
    else:
        scale = 1.04 if panel == "selection" else 1.02
        field = cv2.resize(255 - gray, None, fx=scale, fy=scale)
    matches = [
        name
        for name, template in _facility_templates().items()
        if (not card or (name == "宿舍") == (panel == "rest"))
        and cv2.matchTemplate(field, template, cv2.TM_CCOEFF_NORMED).max() >= 0.85
    ]
    return matches[0] if len(matches) == 1 else ""


def cards(img, tab):
    if tab not in ("work", "rest") or overview_tab(img) != tab:
        return {}
    dark = img[:, 651:660].mean(axis=(1, 2)) < 110
    edges = np.flatnonzero(np.diff(np.r_[False, dark, False]))
    rows = {}
    for y, end in edges.reshape(-1, 2):
        if y < 120 or not 198 <= end - y <= 204 or end >= 1080:
            continue
        title = _facility_title(img[y + 10 : y + 62, 656:816], tab)
        if title:
            if title in rows:
                return {}
            rows[title] = int(y)
    return rows


def detail_title(img):
    return _facility_title(img[454:509, 40:247], "detail")


def selected(img, title, y):
    if title not in FACILITY_ORDER or img[y + 20 : y + 180, 636:645].mean() <= 250:
        return False
    expected = "宿舍" if title.startswith("宿舍") else title
    return detail_title(img) == expected


def selection_title(img):
    return _facility_title(img[134:202, 40:220], "selection")


def _resident_name(field):
    return _name_position(field)[0]


def _name_position(field):
    """总览只显示 141 像素宽的姓名。长名按可见字形在完整模板中横向定位。"""
    from arknights_mower.utils.character_recognize import OP_SELECT

    gray = cv2.cvtColor(field, cv2.COLOR_RGB2GRAY)
    if gray.min() > 105:
        # 姓名淡出时左侧阴影可能比笔画还深。先去掉渐变背景，不能放大空白处的噪点。
        strokes = cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT, np.ones((7, 7), np.uint8))
        if strokes.max() < 20:
            return "", False
        gray = 255 - cv2.normalize(strokes, None, 0, 255, cv2.NORM_MINMAX)
    gray = gray[:, 5:146]
    _, ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    left, top, width, height = cv2.boundingRect(ink)
    if not 18 <= height <= 33 or top == 0 or top + height >= len(ink):
        return "", False
    # 四个汉字约 122 像素。两端的残笔也计入宽度，不能先裁出能匹配短名的部分。
    if width < _LONG_NAME_WIDTH:
        # 静止姓名从左侧留白后开始，右侧也必须留白。
        if not 0 < left <= 7 or left + width >= ink.shape[1]:
            return "", False
        sample = ink[top : top + height, left : left + width]
        return _match_short_name(
            sample.shape, sample.tobytes(), tuple(OP_SELECT)
        ), False
    # 滚动窗口两端可能截断笔画。模板按可见字高缩放，保留一像素高度误差。
    sample = ink[top : top + height, 2:-2]
    return _match_scrolling_name(sample.shape, sample.tobytes(), tuple(OP_SELECT))


@lru_cache(maxsize=1)
def _short_name_templates(names):
    from arknights_mower.utils.character_recognize import OP_SELECT

    templates = defaultdict(list)
    for name in names:
        template = OP_SELECT[name]
        x, y, w, h = cv2.boundingRect(template)
        if h and w < _LONG_NAME_WIDTH:
            glyph = cv2.copyMakeBorder(
                template[y : y + h, x : x + w], 1, 1, 1, 1, cv2.BORDER_CONSTANT
            )
            templates[w, h].append((name, glyph))
    return templates


@lru_cache(maxsize=256)
def _match_short_name(shape, pixels, names):
    ink = np.frombuffer(pixels, np.uint8).reshape(shape)
    height, width = shape

    best = runner_up = 0
    result = ""
    for (w, h), templates in _short_name_templates(names).items():
        if abs(w - width) > 2 or abs(h - height) > 2:
            continue
        # 样本比字模多留一像素，平移核对时两边的笔画都计入分数。
        sample = cv2.copyMakeBorder(
            cv2.resize(ink, (w, h)), 2, 2, 2, 2, cv2.BORDER_CONSTANT
        )
        for name, glyph in templates:
            score = cv2.matchTemplate(sample, glyph, cv2.TM_CCORR_NORMED).max()
            if score > best:
                result, runner_up, best = name, best, score
            else:
                runner_up = max(runner_up, score)
    return result if best >= 0.8 and best - runner_up >= 0.05 else ""


@lru_cache(maxsize=128)
def _match_scrolling_name(shape, pixels, names):
    from arknights_mower.utils.character_recognize import OP_SELECT

    sample = np.frombuffer(pixels, np.uint8).reshape(shape)
    height = shape[0]
    best = runner_up = 0
    result = "", False
    for name in names:
        template = OP_SELECT[name]
        x, y, w, h = cv2.boundingRect(template)
        if not h:
            continue
        score = 0
        at_end = False
        for target in (height - 1, height, height + 1):
            scale = target / h
            if w * scale < sample.shape[1] - 2:
                continue
            scaled = cv2.resize(
                template[y : y + h, x : x + w], None, fx=scale, fy=scale
            )
            padded = cv2.copyMakeBorder(scaled, 2, 2, 5, 5, cv2.BORDER_CONSTANT)
            scores = cv2.matchTemplate(padded, sample, cv2.TM_CCORR_NORMED)
            _, peak, _, (offset, _) = cv2.minMaxLoc(scores)
            if peak > score:
                score = peak
                # 字模右侧补了 5 像素，样本右侧裁掉 2 像素。末字滚进窗口后即将淡出。
                at_end = scores.shape[1] - 1 - offset <= 7 and offset > 7
        if score > best:
            result, runner_up, best = (name, at_end), best, score
        else:
            runner_up = max(runner_up, score)
    return result if best >= 0.80 and best - runner_up >= 0.08 else ("", False)


@register_resource_reload
def clear_overview_templates():
    _facility_templates.cache_clear()
    _label_templates.cache_clear()
    _match_facility_title.cache_clear()
    _short_name_templates.cache_clear()
    _match_short_name.cache_clear()
    _match_scrolling_name.cache_clear()


def _faded_name(img, y):
    # 空位的“未进驻”为浅色。姓名淡出时，残留笔画会比同一行的心情数字浅。
    mood_min = int(img[y : y + 42, 239:362].min())
    return mood_min <= 105 and img[y : y + 42, 40:239].min() > min(105, mood_min + 25)


def needs_name_refresh(img, title):
    return any(
        _faded_name(img, y) and not _resident_name(img[y : y + 42, 40:239])
        for y in _slot_tops(title)
    )


def switch_names(img, title):
    """仅用于判断左栏名单是否已随设施切换，不能作为实际驻员。"""
    return switch_snapshot(img, title)[0]


def switch_snapshot(img, title, *, target=None):
    """返回完整旧名单，并按岗位记录已到末尾和未到末尾的姓名。"""
    from arknights_mower.utils.character_recognize import OP_SELECT

    names = set()
    ending = set()
    before_end = set()
    # 只有同一行会受姓名淡出影响。例如从中枢切到贸易站时，不必等后两行。
    capacity = _SLOT_LIMITS.get(_facility_key(target), 5)
    for index, y in enumerate(_slot_tops(title)):
        field = img[y : y + 42, 40:239]
        if field.min() > 105 and img[y : y + 42, 239:362].min() > 105:
            continue
        # 姓名淡出时不能跳过这个岗位，否则旧名单也可能被当成空房。
        name, at_end = _name_position(field)
        if not name:
            # 整份名单失效。仍记录其他行的位置，供下一帧判断滚动进度。
            names = None
            continue
        if index < capacity:
            (ending if at_end else before_end).add((y, name))
        if names is None:
            continue
        names.add(name)
        # 标题和白框可能先于名单更新。长名滚到只剩短名时，仍可能是上一间的干员。
        names.update(
            other
            for other, glyph in OP_SELECT.items()
            if other != name
            and name in other
            and cv2.boundingRect(glyph)[2] >= _LONG_NAME_WIDTH
        )
    return names, ending, before_end


def just_reached_scroll_end(previous, img, ending):
    """同一行的同一人刚到末尾，且姓名尚未淡出。"""
    return ending <= previous and not any(_faded_name(img, y) for y, _ in ending)


def _slot(row, dorm):
    mood_field = row[:, 239:362]
    name_field = row[:, 40:239]
    if name_field.min() > 105 and mood_field.min() > 105:
        return Slot() if _label(mood_field, ("未进驻",)) else None
    mood = read_overview_mood(mood_field)
    if mood is None or not (name := _resident_name(name_field)):
        return None
    ink = row[:, 430:565].mean(axis=2) < 155
    # --:--:-- 的六条横线。不能把无法识别的数字当作已满或已经耗尽。
    blank = (
        all(ink[19:24, x : x + 14].mean() > 0.35 for x in (12, 29, 52, 69, 92, 109))
        and ink[:16].sum() < 10
    )
    if blank:
        # 工作设施可能没有耗尽倒计时，不能从横线推断当前心情为零。
        return Slot(name, mood) if not dorm or mood == 24 else None
    # 有数字时比横线占用的宽度大。保留小时首位的完整笔画。
    seconds = read_overview_timer(row[:, 400:565])
    # 换班刚确认时，已恢复满心情的宿舍驻员仍可能显示最后一秒。
    if dorm and mood == 24 and seconds == 1:
        return Slot(name, mood)
    if not seconds or dorm and mood == 24:
        return None
    return Slot(name, mood, seconds)


def card_product(img, title, y):
    """从已定位的设施卡片读取产物或订单类型，无需选中该卡片。"""
    if title.startswith("贸易站"):
        products = _TRADE_LABELS
    elif title.startswith("制造站"):
        products = _MANUFACTURE_LABELS
    else:
        return None
    label = _label(img[y + 61 : y + 105, 656:789], products)
    return products.get(label)


def _bar_mood(img, y, index, *, work=False):
    # 1080p 下全长约 118 像素。图标盖住开头约 2 像素，另跳过 2 像素边缘。
    row = y + 175
    # 宿舍底部的心情统计和休整按钮可能遮住后三床。
    if index >= 2:
        if not work and row >= 940:
            return None
        # 工作区第三岗可能被停工提示遮住，队列轮换按钮只影响后两岗。
        if work and row >= (980 if index == 2 else 960):
            return None
    x = 981 + index * 168
    line = img[row, x : x + (114 if work else 112), 1]
    # 工作区的白色卡框会照亮灰底，仍须看见连续白条和灰底。
    edge = int(np.count_nonzero(line > (220 if work else 195)))
    if work and edge == len(line):
        return 24.0
    if work and edge == len(line) - 1 and 110 <= line[-1] <= 205:
        return 24 - _MOOD_PER_PIXEL
    if not 2 <= edge <= len(line) - 2:
        return None
    if line[: edge - 1].min() < 220 or not np.all(
        (line[edge + 1 :] >= 110) & (line[edge + 1 :] <= (205 if work else 165))
    ):
        return None
    return (edge + 4) * _MOOD_PER_PIXEL


def read_overview(
    img,
    captured_at,
    title,
    y,
    length,
    *,
    need_product=False,
    work_bars=False,
):
    dorm = title.startswith("宿舍")
    if not isinstance(captured_at, datetime) or not selected(img, title, y):
        return None
    slots = []
    names = set()
    for i, top in enumerate(_slot_tops(title)):
        slot = _slot(img[top : top + 42], dorm)
        if slot is None:
            return None
        if slot.name:
            if i >= length or slot.name in names:
                return None
            names.add(slot.name)
            if work_bars and not dorm and 0 < slot.mood < 24:
                bar = _bar_mood(img, y, i, work=True)
                # 23 点时条形可能全白。按少一像素保守估计，缺少分界不能测速。
                if bar == 24 and slot.mood == 23:
                    slot = replace(slot, bar_mood=24 - _MOOD_PER_PIXEL)
                elif (
                    bar is not None
                    and slot.mood - _MOOD_PER_PIXEL <= bar < slot.mood + 1
                ):
                    slot = replace(
                        slot, bar_mood=max(slot.mood, bar), work_rate_sample=True
                    )
        slots.append(slot)
    if title == "回收站" and length == 2 and not slots[1].name:
        # 一级回收站也会列出五行。第二岗无人时用设施等级的第二格核实岗位已开放。
        if img[y + 26 : y + 48, 809:818].min(axis=2).mean() < 220:
            return None
    product = card_product(img, title, y)
    if (
        need_product
        and names
        and not product
        and title.startswith(("制造站", "贸易站"))
    ):
        return None
    rate = read_overview_recovery_rate(img[620:662, 370:557]) if dorm else None
    if rate and sum(bool(s.seconds) and s.name != "菲亚梅塔" for s in slots) >= 2:
        for i, slot in enumerate(slots):
            if slot.seconds and slot.name != "菲亚梅塔":
                slots[i] = replace(slot, bar_mood=_bar_mood(img, y, i))
    return OverviewReading(tuple(slots[:length]), captured_at, product, rate)
