from . import typealias as tp
from .log import logger


def _blue_center(column):
    red, green, blue = column[:, :3].T
    matches = (red < 100) & (green > 100) & (green < blue)
    # 无蓝色或第一段贴顶时 argmax 返回 0。贴底时没有可确认的下边界。
    up = int(matches.argmax())
    if up == 0:
        return None
    length = int(matches[up:].argmin())
    if length == 0:
        return None
    return up + length // 2


def _rightmost_bright_column(img):
    right = img.shape[1] - 1
    if not img[:, right].max() < 100:
        return right
    # 遇到暗边先查窄条，整条都暗时再按列汇总全帧。
    for strip in (img[:, -32:], img):
        dark = (strip.max(axis=0) < 100).all(axis=1)
        if not dark.all():
            return right - int(dark[::-1].argmin())
    return None


def infra_notification(img: tp.Image) -> tp.Coordinate | None:
    """在基建画面的最右亮列查找第一段蓝色通知。"""
    height, width, _ = img.shape
    if not width:
        return None

    # 右上角的完整蓝段本身就能确认末列够亮。蓝段被截断时仍检查整列。
    right = width - 1
    center = _blue_center(img[:256, right]) if height > 256 else None
    if center is None:
        right = _rightmost_bright_column(img)
        if right is None:
            return None
        center = _blue_center(img[:, right])
        if center is None:
            return None

    point = (right - 10, center)
    logger.debug(f"detector.infra_notification: {point}")
    return point
