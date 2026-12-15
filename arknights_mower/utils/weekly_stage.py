"""刷理智周计划：活动关卡推荐。

数据来自资源包提供的 stage_data_full。每条记录关键字段：
id / name / stageType / zoneNameSecond（活动名，同活动各 zone 一致）/ endTs（可为
{startTs, endTs} 结构或 None{无窗口}/-1{剿灭}）/ drop（[{type, id, dropType}]）/
difficulty。id 即关卡代号（如 TO-9、TO-S-4）。

选关规则：
1. 推荐最近开放的普通材料关，同时列出开放中或已预载的 SS 复刻关卡。
   没有开放的普通材料关时，预览最近一组预载关卡。每期活动分别选关。
2. 只取活动的「普通关」：剔 突袭/挑战版（difficulty=FOUR_STAR 或代号含「突袭」后缀）
   与 MO 关 / S 关 / EX 关（代号含 `-MO-`/`-S-`/`-EX-` 段）；
3. 后三关：有 MATERIAL 常规掉落的普通关中，关卡代号尾部数字最大的 3 个；
4. + 所有掉落固源岩(30012) 或 装置(30062) 的关；
5. 同一关卡代号只保留一次。

只取 MATERIAL 类型、常规掉落（dropType 常规/NORMAL）的材料；剔 ACTIVITY_ITEM/COMPLETE。
展示的掉落物：掉固源岩/装置（30012/30062）的关只展示这两种，其余关展示其全部
MATERIAL 常规掉落；库存格式 `材料(库存:n)`，无快照记录时显示 0。
"""

import re

# 目标掉落材料 id（固源岩 / 装置）
DROP_MATERIAL_IDS = frozenset({"30012", "30062"})
# 材料类型 & 常规掉落标记
MATERIAL_TYPE = "MATERIAL"
NORMAL_DROP = "NORMAL"
# 突袭/挑战难度，不计入可选掉落关
EXCLUDED_DIFFICULTY = "FOUR_STAR"

_TRAILING_NUMBER = re.compile(r"(\d+)$")
_CM_SUFFIX = re.compile(r"\s*突袭$")
# MO / S / EX 子 zone 的关卡（如 TO-MO-1、TO-S-4、TO-EX-1），不算普通关
_SPECIAL_ZONE = re.compile(r"-(MO|S|EX)-\d")


def _stage_code(stage) -> str | None:
    code = stage.get("id") or stage.get("code")
    return str(code) if code else None


def _event_key(stage) -> str:
    """活动标识：活动名 zoneNameSecond，缺失时退到 zoneId / 关卡代号。"""
    return stage.get("zoneNameSecond") or stage.get("zoneId") or str(_stage_code(stage))


def _window(stage) -> tuple[int, int] | None:
    """endTs 为 {startTs, endTs} 结构才算带窗口的活动关；否则视为关闭/历史，不参与。"""
    window = stage.get("endTs")
    if isinstance(window, dict):
        start, end = window.get("startTs"), window.get("endTs")
        if start is not None and end is not None:
            return start, end
    return None


def _is_farmable(stage) -> bool:
    """只留活动的「普通关」：剔 突袭/挑战 + S 关 + EX 关。"""
    code = _stage_code(stage)
    if not code or _CM_SUFFIX.search(code):
        return False
    if stage.get("difficulty") == EXCLUDED_DIFFICULTY:
        return False
    if _SPECIAL_ZONE.search(code):
        return False
    return True


def _trailing_number(code: str) -> int:
    match = _TRAILING_NUMBER.search(code)
    return int(match.group(1)) if match else -1


def _is_material_drop(drop) -> bool:
    return (
        isinstance(drop, dict)
        and drop.get("type") == MATERIAL_TYPE
        and drop.get("dropType") == NORMAL_DROP
    )


def _materials(stage, key_mapping) -> list[dict]:
    """该关展示的材料：[{id, name}]，去重（按 id）。

    掉固源岩/装置（30012/30062）的关只展示这两种；其余关展示其全部 MATERIAL 常规掉落。
    """
    all_mats = []
    target_mats = []
    seen_all = set()
    seen_target = set()
    for drop in stage.get("drop") or []:
        if not _is_material_drop(drop):
            continue
        mat_id = drop.get("id")
        if not mat_id or mat_id in seen_all:
            continue
        seen_all.add(mat_id)
        info = key_mapping.get(mat_id)
        name = info[2] if isinstance(info, list) and len(info) > 2 else mat_id
        all_mats.append({"id": mat_id, "name": name})
        if mat_id in DROP_MATERIAL_IDS and mat_id not in seen_target:
            seen_target.add(mat_id)
            target_mats.append({"id": mat_id, "name": name})
    return target_mats if target_mats else all_mats


def _drops_target(stage) -> bool:
    return any(
        _is_material_drop(drop) and drop.get("id") in DROP_MATERIAL_IDS
        for drop in (stage.get("drop") or [])
    )


def activity_end_ts_for_stages(stages, stage_ids) -> int | None:
    """返回指定关卡所属活动的最晚结束时间；没有可识别活动窗口时返回 None。"""
    selected = {
        str(stage_id).strip()
        for stage_id in stage_ids or []
        if isinstance(stage_id, str) and stage_id.strip()
    }
    if not selected:
        return None

    end_times = []
    for stage in stages:
        if stage.get("stageType") != "ACTIVITY" or _stage_code(stage) not in selected:
            continue
        window = _window(stage)
        if window is not None:
            end_times.append(int(window[1]))
    return max(end_times) if end_times else None


def iter_activity_material_stages(stages, key_mapping):
    """逐条读取带开放时间和常规材料掉落的活动普通关，保留未入选推荐的关卡。"""
    for stage in stages:
        if stage.get("stageType") != "ACTIVITY" or not _is_farmable(stage):
            continue
        window = _window(stage)
        if window is None:
            continue
        materials = _materials(stage, key_mapping)
        if materials:
            yield stage, window, materials


def select_latest_activity_stages(stages, key_mapping, now) -> list[dict]:
    """周计划和库存选关共用的活动关卡，开放中的活动排在预载复刻之前。"""
    active = {}
    upcoming = {}
    for stage, (start, end), materials in iter_activity_material_stages(
        stages, key_mapping
    ):
        if end < now:
            continue
        groups = active if start <= now else upcoming
        name = _event_key(stage)
        rerun = bool(re.match(r"act\d+sre_", stage.get("zoneId") or ""))
        if rerun and not name.endswith("·复刻"):
            name += "·复刻"
        group = groups.setdefault(name, {"start": start, "rerun": rerun, "entries": []})
        group["start"] = max(group["start"], start)
        code = _stage_code(stage)
        group["entries"].append(
            {
                "code": code,
                "materials": materials,
                "activity_end_ts": end,
                "_num": _trailing_number(code),
                "_target": _drops_target(stage),
            }
        )

    # 多个常规活动同时开放时只推荐最新的一期。复刻活动单独排名。
    opened = sorted(active, key=lambda name: active[name]["start"], reverse=True)
    regular = next((name for name in opened if not active[name]["rerun"]), None)
    names = [name for name in opened if name == regular or active[name]["rerun"]]
    if not active and upcoming:
        names.append(max(upcoming, key=lambda name: upcoming[name]["start"]))
    names.extend(
        name for name, group in upcoming.items() if group["rerun"] and name not in names
    )

    selected = []
    seen = set()
    for name in names:
        group = active.get(name) or upcoming[name]
        ranked = sorted(group["entries"], key=lambda entry: entry["_num"], reverse=True)
        for index, entry in enumerate(ranked):
            code = entry["code"]
            if code in seen or (index >= 3 and not entry["_target"]):
                continue
            seen.add(code)
            selected.append(
                {
                    "code": code,
                    "materials": entry["materials"],
                    "activity": name,
                    "activity_end_ts": entry["activity_end_ts"],
                    "preloaded": name not in active,
                }
            )
    return selected


def build_options(selected, inventory) -> list[dict]:
    """把选中关拼成前端可直接用的下拉项 [{value, label, code, materials}]。

    未开放的活动在关卡代号后标注“预载”，保存时只用关卡代号。
    """
    options = []
    for item in selected:
        code = item["code"]
        materials = item["materials"]
        label = f"{code}（预载）" if item.get("preloaded") else code
        if materials:
            segments = []
            for mat in materials:
                count = int(inventory.get(mat["id"], 0) or 0)
                segments.append(f"{mat['name']}(库存:{count})")
            label += ":" + ",".join(segments)
        options.append(
            {"value": code, "label": label, "code": code, "materials": materials}
        )
    return options
