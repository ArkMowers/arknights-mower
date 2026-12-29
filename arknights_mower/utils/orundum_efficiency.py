"""周计划只显示 MAA 国服活动数据中已标注的搓玉效率。"""

import math
import re
from datetime import datetime, timedelta, timezone
from threading import Lock
from time import monotonic

import requests

_STAGE_URL = "https://api.maa.plus/MaaAssistantArknights/api/gui/StageActivityV2.json"
_lock = Lock()
_expires = 0
_groups = {}


def _activity_groups():
    global _expires, _groups
    with _lock:
        if monotonic() < _expires:
            return _groups
        try:
            with requests.get(_STAGE_URL, timeout=(2, 3)) as response:
                response.raise_for_status()
                groups = response.json()["Official"]["sideStoryStage"]
            if not isinstance(groups, dict):
                raise ValueError
        except (requests.RequestException, ValueError, TypeError, KeyError):
            # 保留最后一次成功的响应，读取时仍按当前时间过滤活动。
            _expires = monotonic() + 60
        else:
            _groups = groups
            _expires = monotonic() + 3600
        return _groups


def _efficiency(stage):
    value = stage.get("OrundumEfficiency")
    if value is None:
        value = stage.get("orundumEfficiency")
    if value is None:
        # 旧版 Drop 也可能是纯数字材料 ID，只接受明确标注效率的文本。
        match = re.fullmatch(
            r"(?:每理智(\d+(?:\.\d+)?)玉|搓玉效率(\d+(?:\.\d+)?))",
            str(stage.get("Drop", "")).replace(" ", ""),
        )
        if not match:
            return None
        value = match[1] or match[2]
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def current_efficiencies(now):
    result = {}
    for group in _activity_groups().values():
        if not isinstance(group, dict) or not isinstance(group.get("Stages"), list):
            continue
        try:
            activity = group["Activity"]
            # 字段名带 Utc，实际给的是 TimeZone 对应的本地时间。
            zone = timezone(timedelta(hours=activity["TimeZone"]))
            start, end = (
                datetime.strptime(activity[key], "%Y/%m/%d %H:%M:%S")
                .replace(tzinfo=zone)
                .timestamp()
                for key in ("UtcStartTime", "UtcExpireTime")
            )
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            continue
        if start <= now <= end:
            for stage in group["Stages"]:
                if not isinstance(stage, dict) or not isinstance(
                    stage.get("Value"), str
                ):
                    continue
                if (value := _efficiency(stage)) is not None:
                    result[stage["Value"]] = value
    return result
