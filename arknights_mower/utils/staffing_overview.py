"""进驻总览的设施编号、选中房间和同帧驻员读数。"""

import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime

import cv2
import numpy as np

from arknights_mower.utils import rapidocr
from arknights_mower.utils.log import logger
from arknights_mower.utils.manufacture_product import TRADE_PRODUCTS

_COLORS = {"制造站": (255, 204, 0), "贸易站": (51, 204, 255), "发电站": (204, 255, 102)}
_TRADE_LABELS = {v.strategy_name: k for k, v in TRADE_PRODUCTS.items()}
_SLOT_TOPS = tuple(751 + 48 * index for index in range(5))
_LONG_NAME_WIDTH = 130


@dataclass(frozen=True)
class Slot:
    name: str = ""
    mood: int | None = None
    seconds: int | None = None


@dataclass(frozen=True)
class OverviewReading:
    slots: tuple[Slot, ...]
    captured_at: datetime
    product: str | None


def work_titles(img, rooms):
    """按地图从上到下、从左到右编号。未看到前一间的色条时不能推断后面的编号。"""
    counts = Counter()
    titles = {}
    for room in sorted(key for key in rooms if key.startswith("room_")):
        x, y = map(int, rooms[room][0])
        if x < 0 or x + 30 > 1920 or y < 0 or y + 100 > 1080:
            break
        strip = img[y + 28 : y + 100, x + 10 : x + 23].astype(int)
        for name, color in _COLORS.items():
            if (np.abs(strip - color).max(axis=2) < 32).mean() > 0.8:
                counts[name] += 1
                titles[room] = name + str(counts[name])
                break
        else:
            break
    return titles


def overview_tab(img):
    if not isinstance(img, np.ndarray) or img.shape != (1080, 1920, 3):
        return None
    # 两个页签底色互斥，另核对左栏分隔线，排除选人页和确认弹窗。
    if (np.abs(img[200:900, 600, 0].astype(int) - 120) < 22).mean() <= 0.9:
        return None
    work, rest = img[55, 1520].astype(int), img[50, 1800].astype(int)
    if max(abs(work - (0, 136, 171))) < 25 and max(abs(rest - 74)) < 25:
        return "work"
    if max(abs(rest - (1, 110, 102))) < 25 and max(abs(work - 74)) < 25:
        return "rest"
    return None


def _text(crop, threshold=0.9):
    try:
        if rapidocr.engine is None:
            rapidocr.initialize_ocr()
        result = rapidocr.engine(crop, use_det=False, use_cls=False, use_rec=True)[0]
    except (RuntimeError, ValueError, OSError) as error:
        logger.debug("进驻总览文字识别失败：%s", error)
        return ""
    if not result or result[0][1] < threshold:
        return ""
    return result[0][0].strip()


def cards(img, tab):
    if overview_tab(img) != tab:
        return {}
    dark = img[:, 651:660].mean(axis=(1, 2)) < 110
    edges = np.flatnonzero(np.diff(np.r_[False, dark, False]))
    rows = {}
    for y, end in edges.reshape(-1, 2):
        if y < 120 or not 198 <= end - y <= 204 or end >= 1080:
            continue
        title = _text(img[y + 10 : y + 62, 656 : 770 if tab == "rest" else 802], 0.86)
        if title:
            if title in rows:
                return {}
            rows[title] = int(y)
    return rows


def selected(img, title, y):
    return img[y + 20 : y + 180, 636:645].mean() > 250 and _text(
        img[454:509, 40:247]
    ) == ("宿舍" if title.startswith("宿舍") else title)


def selection_matches(img, title):
    return _text(img[134:202, 40:280]) == title


def _resident_name(field):
    """总览只显示 141 像素宽的姓名。长名按可见字形在完整模板中横向定位。"""
    from arknights_mower.utils.character_recognize import OP_SELECT, match_operator_name

    gray = cv2.cvtColor(field[:, 5:146], cv2.COLOR_RGB2GRAY)
    _, ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    left, top, width, height = cv2.boundingRect(ink)
    # 四个汉字约 122 像素。完整短名沿用原来的整字段匹配。
    if width < _LONG_NAME_WIDTH:
        # 静止姓名从左侧留白后开始。贴边、偏移或缺笔的片段不能按短名读取。
        if not 0 < left <= 7 or left + width >= ink.shape[1]:
            return ""
        name = match_operator_name(field, dark_text=True)
        if not name:
            return ""
        # 长名残片也可能命中无关短名，例如“洛丝”误读成“洛洛”。核对完整笔画。
        template = OP_SELECT[name]
        x, y, w, h = cv2.boundingRect(template)
        if abs(w - width) > 4 or abs(h - height) > 2:
            return ""
        sample = cv2.resize(ink[top : top + height, left : left + width], (w, h))
        score = cv2.matchTemplate(
            template[y : y + h, x : x + w], sample, cv2.TM_CCORR_NORMED
        )
        return name if score[0, 0] >= 0.8 else ""
    if not 18 <= height <= 33 or top == 0 or top + height >= len(ink):
        return ""
    # 滚动窗口两端可能截断笔画。模板按可见字高缩放，保留一像素高度误差。
    sample = ink[top : top + height, 2:-2]
    best = runner_up = 0
    result = ""
    for name, template in OP_SELECT.items():
        x, y, w, h = cv2.boundingRect(template)
        if not h:
            continue
        score = 0
        for target in (height - 1, height, height + 1):
            scale = target / h
            if w * scale < sample.shape[1] - 2:
                continue
            scaled = cv2.resize(
                template[y : y + h, x : x + w], None, fx=scale, fy=scale
            )
            padded = cv2.copyMakeBorder(scaled, 2, 2, 5, 5, cv2.BORDER_CONSTANT)
            score = max(
                score, cv2.matchTemplate(padded, sample, cv2.TM_CCORR_NORMED).max()
            )
        if score > best:
            result, runner_up, best = name, best, score
        else:
            runner_up = max(runner_up, score)
    return result if best >= 0.80 and best - runner_up >= 0.08 else ""


def _longer_names(name):
    """返回可能滚动到当前片段的长名，按实际模板宽度判断。"""
    from arknights_mower.utils.character_recognize import OP_SELECT

    if not name:
        return set()
    return {
        other
        for other, template in OP_SELECT.items()
        if name != other
        and name in other
        and cv2.boundingRect(template)[2] >= _LONG_NAME_WIDTH
    }


def _avatar_matches(img, y, index, name):
    """只核实有歧义的短名。头像资源缺失、换装或遮挡时由房间复核。"""
    from arknights_mower.utils.image import loadimg
    from arknights_mower.utils.path import get_internal_path
    from arknights_mower.utils.resource_pkg import resource_ui_path

    asset = f"avatar/{name}.webp"
    path = resource_ui_path(asset)
    if path is None:
        path = get_internal_path("ui/public") / asset
        if not path.is_file():
            path = get_internal_path("ui/dist") / asset
    try:
        avatar = loadimg(str(path), gray=True)
        if avatar is None:
            return False
        # 避开头像边框、心情图标和下方的工作状态文字。
        sample = cv2.resize(avatar, (150, 150))[25:95, 32:118]
        x = 946 + 168 * index
        slot = cv2.cvtColor(img[y + 44 : y + 122, x + 26 : x + 124], cv2.COLOR_RGB2GRAY)
        if np.ptp(sample) == 0 or np.ptp(slot) == 0:
            return False
        return cv2.matchTemplate(slot, sample, cv2.TM_CCOEFF_NORMED).max() >= 0.82
    except (OSError, cv2.error, ValueError):
        return False


def needs_name_refresh(img):
    for y in _SLOT_TOPS:
        # 姓名消失时心情数字仍为深色，空位的“未进驻”为浅色。
        if img[y : y + 42, 239:362].min() > 105:
            continue
        field = img[y : y + 42, 40:239]
        if field.min() > 105 or _longer_names(_resident_name(field)):
            return True
    return False


def dorm_names(img):
    """切换宿舍前后，两个房间不应同时出现同一名住客。"""
    names = set()
    for y in _SLOT_TOPS:
        field = img[y : y + 42, 40:239]
        if field.min() > 105 and img[y : y + 42, 239:362].min() > 105:
            continue
        name = _resident_name(field)
        if not name:
            return None
        names.add(name)
        # 仅用于排除宿舍切换前后的重叠。不能凭长名滚成短名判定名单已刷新。
        names.update(_longer_names(name))
    return names


def _bed_matches(img, y, index, occupied):
    # 卡片下缘的心情图标伸出头像，空床只有居中的白色加号。
    x = 946 + 168 * index
    badge = img[y + 174 : y + 189, x : x + 32].min(axis=2)
    if occupied:
        return (badge > 210).mean() > 0.25
    horizontal = img[y + 101 : y + 108, x + 48 : x + 102].min(axis=2)
    vertical = img[y + 81 : y + 128, x + 70 : x + 80].min(axis=2)
    return (
        (badge > 210).mean() < 0.1
        and (horizontal > 220).mean() > 0.55
        and (vertical > 220).mean() > 0.45
    )


def _slot(row, dorm):
    value = _text(row[:, 239:362])
    name_field = row[:, 40:239]
    if value == "未进驻" and name_field.min() > 105:
        return Slot()
    match = re.fullmatch(r"([0-9]|1[0-9]|2[0-4])/24", value)
    if not match or not (name := _resident_name(name_field)):
        return None
    mood = int(match[1])
    clock = row[:, 430:565]
    ink = clock.mean(axis=2) < 155
    # --:--:-- 的六条横线。不能把无法识别的数字当作已满或已经耗尽。
    blank = (
        all(ink[19:24, x : x + 14].mean() > 0.35 for x in (12, 29, 52, 69, 92, 109))
        and ink[:16].sum() < 10
    )
    if blank:
        return Slot(name, mood) if mood == (24 if dorm else 0) else None
    timer = re.fullmatch(r"([0-9]{2}):([0-5][0-9]):([0-5][0-9])", _text(clock))
    if not timer or dorm and mood == 24:
        return None
    h, m, s = map(int, timer.groups())
    seconds = h * 3600 + m * 60 + s
    return Slot(name, mood, seconds) if seconds else None


def read_overview(img, captured_at, title, y, length):
    dorm = title.startswith("宿舍")
    if not isinstance(captured_at, datetime) or not selected(img, title, y):
        return None
    slots = []
    names = set()
    for i, top in enumerate(_SLOT_TOPS):
        slot = _slot(img[top : top + 42], dorm)
        if slot is None or slot.name in names:
            return None
        if dorm and not _bed_matches(img, y, i, bool(slot.name)):
            return None
        # 动画停顿时两帧也可能完全一样，不能用重复的姓名像素确认身份。
        if _longer_names(slot.name) and not _avatar_matches(img, y, i, slot.name):
            return None
        if slot.name:
            if i >= length:
                return None
            names.add(slot.name)
        slots.append(slot)
    product = None
    if title.startswith(("制造站", "贸易站")):
        # 作战记录等级和源石碎片配方须进房核实。
        label = _text(img[y + 61 : y + 105, 656:789])
        if title.startswith("制造站") and label == "贵金属":
            product = "gold"
        elif title.startswith("贸易站"):
            product = _TRADE_LABELS.get(label)
    return OverviewReading(tuple(slots[:length]), captured_at, product)
