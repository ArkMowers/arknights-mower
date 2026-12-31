"""Read public recruitment countdowns and refresh counters from a game frame."""

import re
from time import monotonic, time

from arknights_mower.utils import rapidocr
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.device.io_budget import device_io_budget
from arknights_mower.utils.image import cropimg
from arknights_mower.utils.log import logger

SLOT_COUNTDOWN_OCR_TIMEOUT = 0.5

REGIONS = {
    "office": {
        "available": ((685, 935), (751, 969)),
        "remaining": ((232, 977), (380, 1018)),
        "progress": ((676, 976), (754, 1018)),
    },
    "recruit": {
        "available": ((1387, 111), (1440, 140)),
        "remaining": ((1650, 106), (1789, 146)),
    },
}


def _text(frame, region):
    result, _ = rapidocr.engine(
        cropimg(frame, region), use_det=False, use_cls=False, use_rec=True
    )
    if not result or len(result) != 1:
        return None
    text, score = result[0]
    if not isinstance(text, str) or score < 0.9:
        return None
    return re.sub(r"\s+", "", text).translate(str.maketrans("／：％", "/:%"))


def _countdown_seconds(text):
    if not text or not re.fullmatch(r"\d{2}:[0-5]\d:[0-5]\d", text):
        return None
    hours, minutes, seconds = map(int, text.split(":"))
    return hours * 3600 + minutes * 60 + seconds


def read_recruit_slot_remaining(frame, origin):
    """Read the remaining time of an observed recruiting slot."""
    if getattr(frame, "shape", None) != (1080, 1920, 3) or rapidocr.engine is None:
        return None
    x, y = origin
    region = ((x + 70, y + 177), (x + 290, y + 226))
    deadline = monotonic() + SLOT_COUNTDOWN_OCR_TIMEOUT
    with device_io_budget(lambda: deadline - monotonic()):
        seconds = _countdown_seconds(_text(frame, region))
    return seconds if seconds is not None and seconds <= 9 * 3600 else None


def _read(solver, source):
    """Read one frame without changing its page or repeating recognition."""
    frame = solver.recog.img
    if getattr(frame, "shape", None) != (1080, 1920, 3) or rapidocr.engine is None:
        return None
    observed_at = time()
    regions = REGIONS[source]
    try:
        counter = _text(frame, regions["available"])
        if not counter or not re.fullmatch(r"[0-3]/[1-3]", counter):
            return None
        available, capacity = map(int, counter.split("/"))
        if available > capacity:
            return None
        remaining, progress = None, None
        if available < capacity:
            remaining = _countdown_seconds(_text(frame, regions["remaining"]))
            if "progress" in regions:
                percentage = _text(frame, regions["progress"])
                if percentage and re.fullmatch(r"(?:100|[0-9]{1,2})%", percentage):
                    progress = int(percentage[:-1])
        return {
            "source": source,
            "observed_at": observed_at,
            "available": available,
            "capacity": capacity,
            "remaining_seconds": remaining,
            "progress_percent": progress,
        }
    except MowerExit:
        raise
    except Exception as exc:
        logger.debug("公招刷新信息本次读取失败：%s", type(exc).__name__)
        return None


def read_office_refresh(solver):
    """Read the office panel, including when its resident details are open."""
    return _read(solver, "office")


def read_recruit_refresh(solver):
    """Read the shared refresh counter at the top of the recruitment main page."""
    return _read(solver, "recruit")
