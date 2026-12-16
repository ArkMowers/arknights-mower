"""Compile SS chapter and currency navigation data from game tables."""

import json
import math
import re
from pathlib import Path
from time import time

FRAME = (1920, 1080)
LAYOUTS = Path(__file__).resolve().parents[1] / "data/event_shop_layouts.json"


def button_rect(chain, *, reference_size=FRAME):
    """Project a full-screen design canvas onto the standard 1920×1080 frame."""
    if not chain or len(chain) > 64:
        raise ValueError("活动商店按钮层级为空或过深")
    width, height = reference_size
    if width <= 0 or height <= 0 or width * FRAME[1] != height * FRAME[0]:
        raise ValueError("设计画布须与 1920×1080 画面等比铺满，其他布局需核对实际视口")
    size, pivot, position = list(reference_size), [0, 0], [0, 0]
    scale = [FRAME[0] / width, FRAME[1] / height]
    for node in chain:
        rotation = node["m_LocalRotation"]
        if any(
            abs(rotation[key]) > 1e-6 for key in ("x", "y", "z")
        ) or not math.isclose(abs(rotation["w"]), 1, abs_tol=1e-6):
            raise ValueError("活动商店按钮存在未支持的旋转，不能生成精确坐标")
        next_size, next_position, next_scale = [], [], []
        for index, axis in enumerate(("x", "y")):
            low = node["m_AnchorMin"][axis]
            high = node["m_AnchorMax"][axis]
            own_pivot = node["m_Pivot"][axis]
            extent = size[index] * (high - low) + node["m_SizeDelta"][axis]
            offset = (
                size[index] * (low + (high - low) * own_pivot - pivot[index])
                + node["m_AnchoredPosition"][axis]
            )
            own_scale = scale[index] * node["m_LocalScale"][axis]
            if not all(math.isfinite(value) for value in (extent, offset, own_scale)):
                raise ValueError("活动商店按钮布局含无效数值")
            if extent <= 0 or own_scale <= 0:
                raise ValueError("活动商店按钮尺寸或缩放无效")
            next_size.append(extent)
            next_position.append(position[index] + offset * scale[index])
            next_scale.append(own_scale)
        size, position, scale = next_size, next_position, next_scale
        pivot = [node["m_Pivot"][axis] for axis in ("x", "y")]
    left = position[0] - pivot[0] * size[0] * scale[0]
    right = left + size[0] * scale[0]
    bottom = FRAME[1] - (position[1] - pivot[1] * size[1] * scale[1])
    top = bottom - size[1] * scale[1]
    if not (0 <= left < right <= FRAME[0] and 0 <= top < bottom <= FRAME[1]):
        raise ValueError("活动商店按钮超出 1920×1080 画面")
    return left, top, right, bottom


def _shop_products(activity_table, activity_id, items, furnitures):
    rewards = [
        reward
        for mission in activity_table.get("missionData", [])
        if mission["missionGroup"] == activity_id
        for reward in mission["rewards"]
    ]
    tokens = {
        items["p_" + reward["id"]]["name"]
        for reward in rewards
        if reward["type"] == "CHAR" and "p_" + reward["id"] in items
    }
    # 活动任务和商店分发同一套家具。排除任务赠品和家具商店出售的部分。
    gifts = {reward["id"] for reward in rewards if reward["type"] == "FURN"}
    themes = {furnitures[key]["themeId"] for key in gifts if key in furnitures}
    furniture = {
        item["name"]
        for key, item in furnitures.items()
        if item["themeId"]
        and item["themeId"] in themes
        and item["obtainApproach"] == "活动获得"
        and key not in gifts
    }
    return {
        **({"operator_token_names": sorted(tokens)} if tokens else {}),
        **({"furniture_names": sorted(furniture)} if furniture else {}),
    }


def compile_activity_shops(
    activity_table,
    *,
    zones,
    stages,
    zone_windows=None,
    items=None,
    furnitures=None,
    now=None,
):
    """生成已开放和下一期已预载的 SS 导航信息。"""
    basic = activity_table.get("basicInfo")
    if (
        not isinstance(basic, dict)
        or not isinstance(zones, dict)
        or not isinstance(stages, dict)
    ):
        raise ValueError("SS 活动生成输入不完整")
    now = time() if now is None else now
    items = {} if items is None else items
    zone_to_activity = activity_table.get("zoneToActivity", {})
    windows = []
    for activity_id, info in basic.items():
        if not re.fullmatch(r"act\d+(?:side|sre)", activity_id):
            continue
        if not info.get("hasStage") or not info.get("templateShopId"):
            continue
        start, end, reward_end = (
            info["startTime"],
            info["endTime"],
            info["rewardEndTime"],
        )
        if (
            any(type(value) is not int for value in (start, end, reward_end))
            or not 0 < start < end <= reward_end
        ):
            raise ValueError(f"SS 活动开放时间无效：{activity_id}")
        if now < end:
            windows.append((start, end, reward_end, activity_id, info["name"]))

    next_start = min((start for start, *_ in windows if start > now), default=None)
    result = []
    for start, end, reward_end, activity_id, name in windows:
        upcoming = start > now
        if upcoming and start != next_start:
            continue
        zone_ids = {
            key for key, value in zone_to_activity.items() if value == activity_id
        }
        if not zone_ids or any(zone not in zones for zone in zone_ids):
            if upcoming:
                continue
            raise ValueError(f"SS 活动缺少章节信息：{activity_id}")
        related = [
            stage for stage in stages.values() if stage.get("zoneId") in zone_ids
        ]
        if not related:
            if upcoming:
                continue
            raise ValueError(f"SS 活动缺少关卡信息：{activity_id}")
        chapters, tokens = {}, set()
        titles = {
            zone_id: next(
                (
                    zones[zone_id][key]
                    for key in ("zoneNameSecond", "zoneNameFirst", "zoneNameThird")
                    if zones[zone_id].get(key)
                ),
                None,
            )
            for zone_id in zone_ids
        }
        if not all(titles.values()):
            if upcoming:
                continue
            raise ValueError(f"SS 活动章节名称为空：{activity_id}")
        for stage in related:
            code = stage.get("code") or ""
            kind = "ex" if "-EX-" in code else "s" if "-S-" in code else "normal"
            chapters.setdefault(kind, set()).add(stage["zoneId"])
            tokens.update(
                item["id"]
                for item in (stage.get("stageDropInfo") or {}).get(
                    "displayDetailRewards"
                )
                or []
                if item.get("type") == "ACTIVITY_ITEM"
                and re.fullmatch(r"[A-Za-z0-9_]+", item.get("id", ""))
            )
        for zone_id in sorted(zone_ids - {stage["zoneId"] for stage in related}):
            # 三区式 SS 的后续关卡可能尚未进入关卡表，章节标题已在区域表中。
            suffix = re.fullmatch(re.escape(activity_id) + r"_zone([123])", zone_id)
            if suffix:
                kind = {"1": "normal", "2": "ex", "3": "s"}[suffix[1]]
                chapters.setdefault(kind, set()).add(zone_id)
        if not tokens:
            if upcoming:
                continue
            raise ValueError(f"SS 活动缺少代币信息：{activity_id}")
        icon_ids = {items.get(token, {}).get("iconId") for token in tokens}
        aliases = sorted(
            icon
            for icon in icon_ids - tokens
            if re.fullmatch(r"[A-Za-z0-9_]+", icon or "")
        )
        chapter_titles = {}
        chapter_windows = {}
        for kind, ids in chapters.items():
            names = {titles[zone] for zone in ids}
            if len(names) == 1:
                chapter_titles[kind] = names.pop()
            if len(ids) == 1 and zone_windows:
                window = zone_windows.get(next(iter(ids)))
                if window and 0 < window["startTs"] < window["endTs"]:
                    chapter_windows[kind] = window
        result.append(
            {
                "activity": name.replace("·复刻", "").strip(),
                "activity_id": activity_id,
                "start_ts": start,
                "end_ts": end,
                "reward_end_ts": reward_end,
                "entry_names": sorted(set(titles.values())),
                "chapters": chapter_titles,
                **({"chapter_windows": chapter_windows} if chapter_windows else {}),
                **_shop_products(activity_table, activity_id, items, furnitures or {}),
                "token_ids": sorted(tokens),
                **({"token_icon_ids": aliases} if aliases else {}),
            }
        )
    return sorted(result, key=lambda shop: (shop["start_ts"], shop["activity"]))


def write_event_shop_data(
    activity_table,
    output="arknights_mower/data/event_shop.json",
    *,
    zones,
    stages,
    zone_windows=None,
    items=None,
    furnitures=None,
    now=None,
):
    shops = compile_activity_shops(
        activity_table,
        zones=zones,
        stages=stages,
        zone_windows=zone_windows,
        items=items,
        furnitures=furnitures,
        now=now,
    )
    Path(output).write_text(
        json.dumps(shops, ensure_ascii=False, indent=2) + "\n", "utf-8"
    )
    return shops
