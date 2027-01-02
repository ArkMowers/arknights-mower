import cv2
import numpy as np

from arknights_mower.utils.image import loadres
from arknights_mower.utils.recognize import RecognizeError


def _word_matches(gray, resource, columns, threshold, *, rows=1):
    try:
        template = loadres(resource, True)
    except (OSError, cv2.error):
        return False
    if template is None or template.shape != gray.shape:
        return False
    height, width = gray.shape
    # 相邻配方可能只差首字。每个字都要与模板吻合。
    for row in range(rows):
        y = slice(row * height // rows, (row + 1) * height // rows)
        for col in range(columns):
            x = slice(col * width // columns, (col + 1) * width // columns)
            sample, glyph = gray[y, x], template[y, x]
            if np.ptp(sample) == 0 or np.ptp(glyph) == 0:
                return False
            score = cv2.matchTemplate(sample, glyph, cv2.TM_CCOEFF_NORMED).item()
            if not np.isfinite(score) or score < threshold:
                return False
    return True


def room_product_label(label):
    if label.shape != (50, 253):
        return None
    field = label[3:49, 4:244]
    low, high, _, _ = cv2.minMaxLoc(field)
    if high - low < 60:
        return None
    mask = cv2.threshold(field, (low + high) / 2, 255, cv2.THRESH_BINARY)[1]
    x, y, width, height = cv2.boundingRect(mask)
    if not (8 <= x <= 14 and 4 <= y <= 8 and 32 <= height <= 36):
        return None
    if 69 <= width <= 73:
        product, resource, target_width, columns = "gold", "room/product_gold", 71, 2
    elif 214 <= width <= 218:
        product, resource, target_width, columns = "exp3", "room/product_exp3", 216, 6
    else:
        return None
    word = field[y : y + height, x : x + width]
    if word.shape != (34, target_width):
        word = cv2.resize(word, (target_width, 34), interpolation=cv2.INTER_AREA)
    return product if _word_matches(word, resource, columns, 0.91) else None


def manufacture_detail_product(frame):
    if getattr(frame, "shape", None) != (1080, 1920, 3):
        return None
    # 从图案中分出浅色的完整标题，排除材料名、双芯片和局部遮挡。
    red, green, blue = cv2.split(frame[359:406, 1552:1817])
    low = cv2.min(red, cv2.min(green, blue))
    high = cv2.max(red, cv2.max(green, blue))
    mask = ((low >= 145) & (high - low <= 28)).astype(np.uint8)
    x, _, width, height = cv2.boundingRect(mask)
    if not 29 <= height <= 39:
        return None
    if 91 <= x <= 98 and 69 <= width <= 77:
        word = cv2.cvtColor(frame[365:402, 1645:1721], cv2.COLOR_RGB2GRAY)
        return (
            "gold" if _word_matches(word, "room/product_detail_gold", 2, 0.83) else None
        )
    if 15 <= x <= 22 and 222 <= width <= 231:
        word = cv2.cvtColor(frame[365:402, 1570:1798], cv2.COLOR_RGB2GRAY)
        return (
            "exp3" if _word_matches(word, "room/product_detail_exp3", 6, 0.85) else None
        )
    return None


def trade_title_level(frame):
    if getattr(frame, "shape", None) != (1080, 1920, 3):
        return None
    try:
        template = loadres("room/trade_level_mark", True)
    except (OSError, cv2.error):
        return None
    if template is None or template.shape != (38, 15) or np.ptp(template) == 0:
        return None

    def mark_color(sample):
        red, green, blue, _ = cv2.mean(sample)
        if blue >= 90 and blue - red >= 70 and green - red >= 45:
            return True
        if (
            min(red, green, blue) >= 65
            and max(red, green, blue) - min(red, green, blue) <= 12
        ):
            return False
        return None

    # 订单页的标题向左移动。三个标记都须清楚可见，亮蓝标记在灰色标记之前。
    for left in (894, 886):
        marks = []
        for x in (left, left + 18, left + 36):
            scope = frame[36:80, x - 9 : x + 10, 1]
            scores = cv2.matchTemplate(scope, template, cv2.TM_CCOEFF_NORMED)
            if cv2.minMaxLoc(scores)[1] < 0.85:
                break
            mark = mark_color(frame[46:70, x - 2 : x + 3])
            if (
                mark is None
                or mark_color(frame[43:46, x - 2 : x + 3]) is not mark
                or mark_color(frame[70:74, x - 2 : x + 3]) is not mark
            ):
                break
            marks.append(mark)
        level = sum(marks)
        if len(marks) == 3 and level and marks == sorted(marks, reverse=True):
            return level
    return None


def trade_card_obscured(frame):
    """房间的隐藏界面图标在订单页淡入时仍盖着策略卡右侧。"""
    if getattr(frame, "shape", None) != (1080, 1920, 3):
        return False
    # 横穿眼形图标中心，左右轮廓和斜杠都应比中间的两个空隙亮。
    strip = cv2.cvtColor(frame[956:965, 1700:1830], cv2.COLOR_RGB2GRAY)
    left, gap1, slash, gap2, right = (
        cv2.mean(strip[:, x - 3 : x + 3])[0] for x in (15, 40, 67, 92, 115)
    )
    return min(left, slash, right) - max(gap1, gap2) >= 35


def trade_strategy_card(frame):
    if getattr(frame, "shape", None) != (1080, 1920, 3):
        return None
    red, green, blue, _ = cv2.mean(frame[940:946, 1698:1704])
    if blue - red >= 90 and green >= 75 and blue >= 120:
        product, expected, other = "lmd", "room/strategy_lmd", "room/strategy_orundum"
    elif red - blue >= 60 and red >= 75 and green < 35:
        product, expected, other = (
            "orundum",
            "room/strategy_orundum",
            "room/strategy_lmd",
        )
    elif (
        max(red, green, blue) <= 80
        and max(red, green, blue) - min(red, green, blue) <= 40
    ):
        caption = cv2.cvtColor(frame[979:1006, 1463:1700], cv2.COLOR_RGB2GRAY)
        if caption.max() >= 140 and _word_matches(
            caption, "room/strategy_locked", 9, 0.89
        ):
            return "lmd", False
        return None
    else:
        return None
    words = cv2.cvtColor(frame[912:1003, 1606:1694], cv2.COLOR_RGB2GRAY)
    if words.max() >= 170:
        if _word_matches(words, expected, 2, 0.93, rows=2):
            return product, True
        if _word_matches(words, other, 2, 0.93, rows=2):
            raise RecognizeError("贸易站订单名称与卡片底色不一致")
    return None


def trade_order_is_paused(frame):
    if getattr(frame, "shape", None) != (1080, 1920, 3):
        return False
    red, green, blue, _ = cv2.mean(frame[374:386, 430:451])
    if not (red >= 195 and 65 <= green <= 180 and blue <= 75):
        return False
    try:
        template = loadres("room/order_acquisition_paused", gray=True)
    except (OSError, cv2.error):
        return False
    if getattr(template, "shape", None) != (25, 195) or np.ptp(template) == 0:
        return False
    label = cv2.cvtColor(frame[361:397, 460:667], cv2.COLOR_RGB2GRAY)
    return cv2.matchTemplate(label, template, cv2.TM_CCOEFF_NORMED).max() >= 0.93


def manufacture_detail_pause_state(frame) -> bool | None:
    """识别制造详情页上的暂停横条。遮挡或画面未稳定时不确认状态。"""
    if getattr(frame, "shape", None) != (1080, 1920, 3):
        return None
    sides = [cv2.mean(frame[483:502, x : x + 24])[:3] for x in (1560, 1790)]
    if all(r >= 200 and 80 <= g <= 160 and b <= 50 for r, g, b in sides):
        word = cv2.cvtColor(frame[480:511, 1615:1755], cv2.COLOR_RGB2GRAY)
        if _word_matches(word, "room/manufacture_paused", 5, 0.92):
            return True
    if all(25 <= min(rgb) and max(rgb) <= 90 and np.ptp(rgb) <= 28 for rgb in sides):
        # 已确认的产物页露出横条两侧的底色，可重新核验能否加速。
        return False
    return None
