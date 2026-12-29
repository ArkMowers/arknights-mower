"""MAA 刷理智的库存上限与关卡比例选关实际调度逻辑。

前端 ``ui/src/utils/maa_stage_inventory.js`` 保留本模块的即时预览镜像。修改物品
解析、上限回退、比例参与条件或同分选择顺序时，需要同步更新两处实现及对应测试。
"""

import json
import os
import time
from collections.abc import Iterable
from itertools import groupby
from operator import itemgetter
from pathlib import Path

from packaging.version import InvalidVersion, Version

from arknights_mower.data import key_mapping, stage_data_full
from arknights_mower.utils.weekly_stage import (
    iter_activity_material_stages,
    select_latest_activity_stages,
)

UNBOUND_STAGE_IDS = frozenset({"", "Annihilation"})

# 方案和库存规则沿用具体关卡代号，只有新版 MAA 的 Fight 接收资源关前缀。
SUPPLY_PRESETS = {"CE-6", "LS-6", "CA-5", "AP-5", "SK-5"}


def supports_auto_supply(version: str) -> bool:
    try:
        return isinstance(version, str) and Version(version) >= Version("6.24.0-beta.1")
    except InvalidVersion:
        return False


# 常驻关的常规掉落来自 PRTS「关卡一览 / 资源收集」及其关卡详情页。
# stage_data_full 的 MAIN / DAILY 基线没有 drop，因此在这里保留稳定映射；活动关仍从
# 资源包中的 stage_data_full 动态读取 MATERIAL + NORMAL。
DEFAULT_STAGE_DROP_IDS = {
    "1-7": ["30012"],
    "LS-6": ["2004", "2003"],
    "CE-6": ["4001"],
    "AP-5": ["4006"],
    "SK-5": ["3114", "3113", "3401"],
    "CA-5": ["3303", "3302", "3301"],
    "PR-A-1": ["3231", "3261"],
    "PR-A-2": ["3232", "3262"],
    "PR-B-1": ["3241", "3251"],
    "PR-B-2": ["3242", "3252"],
    "PR-C-1": ["3211", "3271"],
    "PR-C-2": ["3212", "3272"],
    "PR-D-1": ["3221", "3281"],
    "PR-D-2": ["3222", "3282"],
}


def _value(obj, key, default=None):
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _item_info(item_id: str) -> dict:
    info = key_mapping.get(item_id)
    if not isinstance(info, list) or len(info) < 3:
        return {"id": item_id, "name": item_id}
    return {"id": str(info[0]), "name": str(info[2])}


def normal_materials_for_stage(stage: dict | None) -> list[dict]:
    """读取关卡的 MATERIAL + NORMAL 常规掉落并按物品 id 去重。"""
    if not isinstance(stage, dict):
        return []
    result = []
    seen = set()
    for drop in stage.get("drop") or []:
        if not isinstance(drop, dict):
            continue
        if drop.get("type") != "MATERIAL" or drop.get("dropType") != "NORMAL":
            continue
        item_id = str(drop.get("id") or "")
        if not item_id or item_id in seen:
            continue
        seen.add(item_id)
        result.append(_item_info(item_id))
    return result


def default_materials_for_stage(stage_id: str, stage: dict | None = None) -> list[dict]:
    if stage_id in DEFAULT_STAGE_DROP_IDS:
        return [_item_info(item_id) for item_id in DEFAULT_STAGE_DROP_IDS[stage_id]]
    return normal_materials_for_stage(stage)


def load_inventory_snapshot(
    path: str | os.PathLike | None = None,
) -> tuple[dict, str | None]:
    """默认读取共享库存；显式路径用于读取独立的森空岛缓存快照。"""
    if path is None:
        from arknights_mower.solvers.record import get_inventory_counts

        inventory = {}
        for name, count in get_inventory_counts().items():
            entry = key_mapping.get(str(name))
            if not isinstance(entry, list) or len(entry) < 3:
                continue
            try:
                inventory[str(entry[0])] = max(0, int(count))
            except (TypeError, ValueError, OverflowError):
                continue
        # Database writes also include logs; its mtime is not an inventory timestamp.
        return inventory, None

    inventory_path = Path(path)
    if not inventory_path.exists():
        return {}, None
    try:
        data = json.loads(inventory_path.read_text("utf-8"))
        if not isinstance(data, dict):
            return {}, None
        inventory = {}
        payload = data.get("data", {})
        items = payload.get("items", []) if isinstance(payload, dict) else []
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict):
                continue
            item_id = str(item.get("id") or "")
            if item_id:
                inventory[item_id] = max(0, int(item.get("count", 0) or 0))
        updated_at = time.strftime(
            "%Y-%m-%d %H:%M:%S", time.localtime(inventory_path.stat().st_mtime)
        )
        return inventory, updated_at
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return {}, None


def build_item_options() -> list[dict]:
    """返回资源包中可用于库存规则的全部物品，按 id 去重。"""
    options = {}
    for info in key_mapping.values():
        if not isinstance(info, list) or len(info) < 4:
            continue
        item_id = str(info[0])
        name = str(info[2])
        if not item_id or not name:
            continue
        options.setdefault(
            item_id,
            {
                "value": item_id,
                "label": name,
                "id": item_id,
                "name": name,
                "type": str(info[3]),
            },
        )
    return sorted(options.values(), key=lambda item: (item["label"], item["value"]))


def _iter_plan_stages(weekly_plan: Iterable) -> Iterable[str]:
    for plan in weekly_plan or []:
        for stage in _value(plan, "stage", []) or []:
            if isinstance(stage, str):
                yield stage.strip()


def _saved_stage_materials(stages, codes, now):
    """为已保存的关卡补齐默认材料，同代号优先取开放中的记录，其次取预载记录。"""
    if not codes:
        return {}
    matches = [stage for stage in stages if stage.get("id") in codes]
    result = {}
    priorities = {}
    for stage, (start, end), materials in iter_activity_material_stages(
        matches, key_mapping
    ):
        code = stage["id"]
        priority = (start <= now <= end, end >= now, start)
        if code not in priorities or priority > priorities[code]:
            priorities[code] = priority
            result[code] = materials
    for stage in matches:
        code = stage["id"]
        if code not in result and (materials := normal_materials_for_stage(stage)):
            result[code] = materials
    return result


def build_stage_options(
    weekly_plan: Iterable = (),
    limit_rules: Iterable = (),
    ratio_rules: Iterable = (),
    now: int | None = None,
) -> tuple[list[dict], list[dict]]:
    """构造可绑定关卡，按活动分别给出关卡与掉落物的绑定建议。"""
    stages = list(stage_data_full)
    now = int(time.time()) if now is None else now
    activity_entries = select_latest_activity_stages(stages, key_mapping, now)
    activity_codes = [entry["code"] for entry in activity_entries]
    materials_by_code = {
        entry["code"]: list(entry.get("materials") or []) for entry in activity_entries
    }

    requested = []
    requested.extend(activity_codes)
    requested.extend(DEFAULT_STAGE_DROP_IDS)
    requested.extend(_iter_plan_stages(weekly_plan))
    requested.extend(
        str(_value(rule, "stage", "") or "").strip() for rule in limit_rules or []
    )
    for rule in ratio_rules or []:
        requested.extend(
            str(_value(member, "stage", "") or "").strip()
            for member in (_value(rule, "members", []) or [])
        )

    saved_codes = set(requested).difference(
        activity_codes, DEFAULT_STAGE_DROP_IDS, UNBOUND_STAGE_IDS
    )
    materials_by_code.update(_saved_stage_materials(stages, saved_codes, now))

    options = []
    seen = set()
    for stage_id in requested:
        if not stage_id or stage_id in UNBOUND_STAGE_IDS or stage_id in seen:
            continue
        seen.add(stage_id)
        materials = materials_by_code.get(stage_id) or default_materials_for_stage(
            stage_id
        )
        material_names = "、".join(item["name"] for item in materials)
        options.append(
            {
                "value": stage_id,
                "label": f"{stage_id}：{material_names}"
                if material_names
                else stage_id,
                "code": stage_id,
                "activity": stage_id in activity_codes,
                "materials": materials,
            }
        )

    suggestions = []
    for name, entries in groupby(activity_entries, key=itemgetter("activity")):
        group = list(entries)
        members = _activity_ratio_members(group)
        if len(members) >= 2:
            suggestions.append(
                {
                    "name": name,
                    "preloaded": group[0]["preloaded"],
                    "enabled": True,
                    "members": members,
                }
            )
    return options, suggestions


def _activity_ratio_members(entries):
    members = []
    used_items = set()
    for entry in entries:
        material = next(
            (item for item in entry["materials"] if item["id"] not in used_items),
            None,
        )
        if material is None:
            continue
        used_items.add(material["id"])
        members.append(
            {
                "stage": entry["code"],
                "item_id": material["id"],
                "item_name": material["name"],
                "ratio": 0,
            }
        )
    return members


def _rule_item_count(item, inventory: dict) -> int:
    item_id = str(_value(item, "item_id", "") or "").strip()
    item_name = str(_value(item, "item_name", "") or "").strip()
    candidates = [item_id]
    for key in (item_id, item_name):
        info = key_mapping.get(key)
        if isinstance(info, list) and info:
            candidates.append(str(info[0]))
    return max(
        (
            int(inventory.get(candidate, 0) or 0)
            for candidate in candidates
            if candidate
        ),
        default=0,
    )


def stage_limit_status(
    stage: str, limit_rules: Iterable, inventory: dict
) -> tuple[bool, bool]:
    """Return whether a stage has active limits and whether any rule is met."""
    if stage in UNBOUND_STAGE_IDS:
        return False, False
    bound = False
    for rule in limit_rules or []:
        if not _value(rule, "enabled", True):
            continue
        if str(_value(rule, "stage", "") or "").strip() != stage:
            continue
        active_items = []
        for item in _value(rule, "items", []) or []:
            limit = int(_value(item, "limit", 0) or 0)
            if limit > 0 and (
                _value(item, "item_id", "") or _value(item, "item_name", "")
            ):
                active_items.append(_rule_item_count(item, inventory) >= limit)
        if not active_items:
            continue
        bound = True
        operator = str(_value(rule, "operator", "and") or "and").lower()
        if any(active_items) if operator == "or" else all(active_items):
            return True, True
    return bound, False


def reached_stage_limit_materials(
    stage: str, limit_rules: Iterable, inventory: dict
) -> list[str]:
    """只读说明首个满足上限规则的材料，不改变关卡选择。"""
    for rule in limit_rules or []:
        if not stage_limit_status(stage, (rule,), inventory)[1]:
            continue
        names = []
        for item in _value(rule, "items", []) or []:
            limit = int(_value(item, "limit", 0) or 0)
            item_id = str(_value(item, "item_id", "") or "").strip()
            item_name = str(_value(item, "item_name", "") or "").strip()
            if (
                limit <= 0
                or not (item_id or item_name)
                or _rule_item_count(item, inventory) < limit
            ):
                continue
            metadata = key_mapping.get(item_id) or key_mapping.get(item_name)
            name = (
                str(metadata[2])
                if isinstance(metadata, list) and len(metadata) >= 3
                else item_name
            )
            if not name:
                return []
            if name not in names:
                names.append(name)
        return names
    return []


def maa_fight_drop_targets(
    stage: str,
    limit_rules: Iterable,
    inventory: dict,
    accumulated: dict | None = None,
) -> dict:
    """Translate inventory caps into cumulative MAA ANY targets for this task.

    An AND rule becomes a native target only when one known item remains below
    its cap. Recompute after each confirmed drop; unknown stock cannot establish
    an exact remaining quantity.
    """
    if stage in UNBOUND_STAGE_IDS:
        return {"drops": {}, "reached": False, "bound": False}
    rules = list(limit_rules or [])
    bound, reached = stage_limit_status(stage, rules, inventory)
    if reached:
        return {"drops": {}, "reached": True, "bound": bound}
    accumulated = accumulated or {}
    targets = {}
    for rule in rules:
        if not _value(rule, "enabled", True):
            continue
        if str(_value(rule, "stage", "") or "").strip() != stage:
            continue
        operator = str(_value(rule, "operator", "and") or "and").lower()
        remaining = {}
        unknown = False
        for item in _value(rule, "items", []) or []:
            limit = int(_value(item, "limit", 0) or 0)
            item_id = str(_value(item, "item_id", "") or "").strip()
            item_name = str(_value(item, "item_name", "") or "").strip()
            if limit <= 0 or not (item_id or item_name):
                continue
            metadata = key_mapping.get(item_id) or key_mapping.get(item_name)
            if isinstance(metadata, list) and metadata:
                item_id = str(metadata[0])
            if not item_id or item_id not in inventory:
                unknown = True
                continue
            missing = limit - _rule_item_count(item, inventory)
            if missing <= 0:
                continue
            target = int(accumulated.get(item_id, 0) or 0) + missing
            if item_id in remaining:
                target = (
                    min(remaining[item_id], target)
                    if operator == "or"
                    else max(remaining[item_id], target)
                )
            remaining[item_id] = target
        if operator != "or" and (unknown or len(remaining) != 1):
            continue
        for item_id, target in remaining.items():
            targets[item_id] = min(targets.get(item_id, target), target)
    return {"drops": targets, "reached": False, "bound": bound}


def _active_ratio_members(rule):
    if not _value(rule, "enabled", True):
        return
    for member in _value(rule, "members", []) or []:
        stage = str(_value(member, "stage", "") or "").strip()
        if (
            stage not in UNBOUND_STAGE_IDS
            and float(_value(member, "ratio", 0) or 0) > 0
            and (_value(member, "item_id", "") or _value(member, "item_name", ""))
        ):
            yield member


def _apply_ratio_rules(stages: list[str], ratio_rules: Iterable, inventory: dict):
    kept = list(stages)
    decisions = []
    claimed_stages = set()
    stage_positions = {stage: index for index, stage in enumerate(stages)}

    for rule in ratio_rules or []:
        candidates = []
        seen = set()
        for member in _active_ratio_members(rule):
            stage = str(_value(member, "stage", "") or "").strip()
            ratio = float(_value(member, "ratio", 0) or 0)
            if stage in seen or stage in claimed_stages or stage not in kept:
                continue
            seen.add(stage)
            count = _rule_item_count(member, inventory)
            candidates.append(
                {
                    "stage": stage,
                    "count": count,
                    "ratio": ratio,
                    "score": count / ratio,
                }
            )
        if len(candidates) < 2:
            continue
        selected = min(
            candidates,
            key=lambda item: (item["score"], stage_positions.get(item["stage"], 10**9)),
        )
        candidate_stages = {item["stage"] for item in candidates}
        kept = [
            stage
            for stage in kept
            if stage not in candidate_stages or stage == selected["stage"]
        ]
        claimed_stages.update(candidate_stages)
        decisions.append(
            {
                "name": str(_value(rule, "name", "") or ""),
                "selected": selected["stage"],
                "candidates": candidates,
            }
        )
    return kept, decisions


def select_stages_by_inventory(
    stages: Iterable[str],
    limit_rules: Iterable = (),
    ratio_rules: Iterable = (),
    inventory: dict | None = None,
    *,
    fallback_order: Iterable[str] | None = None,
) -> dict:
    """库存上限排除所有关卡时，默认恢复原顺序。传入空序列可禁用回退。"""
    original = list(stages)
    limit_rules = list(limit_rules or [])
    ratio_rules = list(ratio_rules or [])
    inventory = inventory or {}
    annihilation = []
    priority = []
    fallback = []
    limit_skipped = []
    ratio_bound_stages = {
        str(_value(member, "stage", "") or "").strip()
        for rule in ratio_rules
        for member in _active_ratio_members(rule)
    }
    for stage in original:
        if stage == "Annihilation":
            annihilation.append(stage)
            continue
        if stage in UNBOUND_STAGE_IDS:
            fallback.append(stage)
            continue
        bound, reached = stage_limit_status(stage, limit_rules, inventory)
        if reached:
            limit_skipped.append(stage)
        elif bound or stage in ratio_bound_stages:
            priority.append(stage)
        else:
            fallback.append(stage)

    kept = annihilation + (priority if priority else fallback)
    if not kept and limit_skipped:
        restored = (
            original
            if fallback_order is None
            else [stage for stage in fallback_order if stage in limit_skipped]
        )
        if restored:
            return {
                "stages": restored,
                "limit_skipped": [
                    stage for stage in limit_skipped if stage not in restored
                ],
                "limit_fallback": True,
                "ratio_decisions": [],
            }

    selected, ratio_decisions = _apply_ratio_rules(kept, ratio_rules, inventory)
    return {
        "stages": selected,
        "limit_skipped": limit_skipped,
        "limit_fallback": False,
        "ratio_decisions": ratio_decisions,
    }
