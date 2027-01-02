"""Read current base staffing, mood, office rotation and pool roster for public recruitment."""

from __future__ import annotations

import hashlib
import pickle
import sqlite3
from datetime import datetime
from threading import RLock
from time import time

from arknights_mower.utils.log import logger
from arknights_mower.utils.path import get_path
from arknights_mower.utils.task_activity import readonly_connection

_ROOM_ORDER = (
    "contact",
    "central",
    "room_1_1",
    "room_1_2",
    "room_1_3",
    "room_2_1",
    "room_2_2",
    "room_2_3",
    "room_3_1",
    "room_3_2",
    "room_3_3",
    "meeting",
    "factory",
    "train",
    "recycle",
    "dormitory_1",
    "dormitory_2",
    "dormitory_3",
    "dormitory_4",
)
_FIXED_ROOM_META = {
    "contact": ("office", "人力办公室"),
    "central": ("control", "控制中枢"),
    "meeting": ("reception", "会客室"),
    "factory": ("workshop", "加工站"),
    "train": ("training", "训练室"),
    "recycle": ("recycle", "回收站"),
    "dormitory_1": ("dormitory", "1 号宿舍"),
    "dormitory_2": ("dormitory", "2 号宿舍"),
    "dormitory_3": ("dormitory", "3 号宿舍"),
    "dormitory_4": ("dormitory", "4 号宿舍"),
}
_GRID_CODES = {
    "room_1_1": "B101",
    "room_1_2": "B102",
    "room_1_3": "B103",
    "room_2_1": "B201",
    "room_2_2": "B202",
    "room_2_3": "B203",
    "room_3_1": "B301",
    "room_3_2": "B302",
    "room_3_3": "B303",
}
_GRID_TYPES = {
    "制造站": "manufacture",
    "贸易站": "trading",
    "发电站": "power",
    "manufacture": "manufacture",
    "trade": "trading",
    "trading": "trading",
    "power": "power",
}
_GRID_NAMES = {
    "manufacture": "制造站",
    "trading": "贸易站",
    "power": "发电站",
}
_PLACEHOLDER_NAMES = {"", "Free", "Current"}

_saved_lock = RLock()
_saved_cache = {"key": None, "payload": None}


def _parse_time(value) -> float | None:
    if isinstance(value, (int, float)):
        return float(value) if 0 < value < 253402300800 else None
    if isinstance(value, datetime):
        try:
            ts = value.timestamp()
            return ts if 0 < ts < 253402300800 else None
        except (OSError, OverflowError, ValueError):
            return None
    if isinstance(value, str) and value.strip() and len(value) <= 64:
        try:
            ts = datetime.fromisoformat(value.strip()).timestamp()
            return ts if 0 < ts < 253402300800 else None
        except (OSError, OverflowError, ValueError):
            return None
    return None


def _clean_agent_name(raw) -> str | None:
    if isinstance(raw, str):
        cleaned = raw.strip()
        if cleaned and cleaned not in _PLACEHOLDER_NAMES:
            return cleaned
    return None


def _plan_room_info():
    """Extract room types, facility levels, primary roster and office rotation from config.plan."""
    from arknights_mower.utils import config

    empty_office_plan = {"primaries": [], "replacements": []}
    plan_model = getattr(config, "plan", None)
    if plan_model is None:
        return {}, {}, {}, empty_office_plan
    try:
        dumped = plan_model.model_dump(exclude_none=True)
    except Exception:
        return {}, {}, {}, empty_office_plan
    plan1 = dumped.get("plan1") if isinstance(dumped.get("plan1"), dict) else {}
    levels = (
        dict(dumped.get("facility_levels"))
        if isinstance(dumped.get("facility_levels"), dict)
        else {}
    )
    room_types = {}
    planned_roster = {}
    office_primaries: list[str] = []
    office_replacements: list[str] = []

    for room in _ROOM_ORDER:
        entry = plan1.get(room)
        if not isinstance(entry, dict):
            continue
        raw_name = entry.get("name", "")
        if room in _GRID_CODES and raw_name in _GRID_TYPES:
            room_types[room] = _GRID_TYPES[raw_name]
        plans = entry.get("plans")
        if isinstance(plans, list):
            names = []
            for slot in plans[:5]:
                if not isinstance(slot, dict):
                    continue
                agent = _clean_agent_name(slot.get("agent"))
                if agent:
                    names.append(agent)
                    if room == "contact" and agent not in office_primaries:
                        office_primaries.append(agent)
                if room == "contact":
                    reps = slot.get("replacement")
                    if isinstance(reps, list):
                        for rep in reps[:8]:
                            rep_name = _clean_agent_name(rep)
                            if (
                                rep_name
                                and rep_name not in office_replacements
                                and rep_name not in office_primaries
                            ):
                                office_replacements.append(rep_name)
            if names:
                planned_roster[room] = names
            if room not in levels and room in _GRID_CODES and names:
                levels[room] = min(3, max(1, len(names)))

    return (
        room_types,
        levels,
        planned_roster,
        {"primaries": office_primaries, "replacements": office_replacements},
    )


def _extract_op_data_rooms(operators_map, dorms, now_dt: datetime, office_roster):
    """Project occupied rooms and unassigned office staff from the same snapshot."""
    from arknights_mower.utils.resting_priority import has_resting_mood

    grouped: dict[str, list[tuple[int, dict]]] = {}
    seen_in_room: dict[str, set[str]] = {}
    idle = {}

    if isinstance(operators_map, dict):
        for name, op in list(operators_map.items()):
            if not isinstance(name, str) or name in _PLACEHOLDER_NAMES or op is None:
                continue
            room = getattr(op, "current_room", None)
            if not isinstance(room, str):
                continue
            idx = getattr(op, "current_index", -1)
            if room == "":
                if name not in office_roster or idx != -1:
                    continue
            elif room not in _FIXED_ROOM_META and room not in _GRID_CODES:
                continue
            slot_idx = idx if isinstance(idx, int) and idx >= 0 else 99
            mood = None
            recorded_mood = None
            mood_at = None
            try:
                if has_resting_mood(op, now_dt):
                    projected = float(op.current_mood(now_dt))
                    mood = round(max(0.0, min(24.0, projected)), 2)
                    raw_mood = getattr(op, "mood", None)
                    if isinstance(raw_mood, (int, float)) and 0 <= raw_mood <= 24:
                        recorded_mood = round(float(raw_mood), 2)
                    mood_at = _parse_time(getattr(op, "time_stamp", None))
            except Exception:
                mood = None
            if room == "":
                idle[name] = {"name": name, "mood": mood}
                continue
            rate = getattr(op, "depletion_rate", 0)
            depletion = (
                round(float(rate), 3)
                if isinstance(rate, (int, float)) and 0 < rate <= 24
                else None
            )
            upper = getattr(op, "upper_limit", 24)
            lower = getattr(op, "lower_limit", 0)
            entry = {
                "name": name,
                "mood": mood,
                "recorded_mood": recorded_mood,
                "mood_observed_at": mood_at,
                "mood_source": "runtime" if mood is not None else None,
                "depletion_rate": depletion,
                "upper_limit": float(upper)
                if isinstance(upper, (int, float)) and 0 < upper <= 24
                else 24.0,
                "lower_limit": float(lower)
                if isinstance(lower, (int, float)) and 0 <= lower <= 24
                else 0.0,
                "workaholic": bool(getattr(op, "workaholic", False)),
            }
            grouped.setdefault(room, []).append((slot_idx, entry))
            seen_in_room.setdefault(room, set()).add(name)

    if isinstance(dorms, (list, tuple)):
        for bed in dorms[:32]:
            bed_name = getattr(bed, "name", "")
            pos = getattr(bed, "position", None)
            if (
                not isinstance(bed_name, str)
                or bed_name in _PLACEHOLDER_NAMES
                or not isinstance(pos, (list, tuple))
                or len(pos) < 2
            ):
                continue
            room = pos[0]
            if room not in _FIXED_ROOM_META or bed_name in seen_in_room.get(
                room, set()
            ):
                continue
            slot_idx = pos[1] if isinstance(pos[1], int) and pos[1] >= 0 else 99
            grouped.setdefault(room, []).append(
                (
                    slot_idx,
                    {
                        "name": bed_name,
                        "mood": None,
                        "recorded_mood": None,
                        "mood_observed_at": None,
                        "mood_source": None,
                        "depletion_rate": None,
                        "upper_limit": 24.0,
                        "lower_limit": 0.0,
                        "workaholic": False,
                    },
                )
            )
            seen_in_room.setdefault(room, set()).add(bed_name)

    rooms = {
        room: [item for _, item in sorted(entries, key=lambda pair: pair[0])[:5]]
        for room, entries in grouped.items()
        if entries
    }
    # 床位记录可能比干员位置先更新，已分配床位的干员不重复列为空闲。
    occupied = set().union(*seen_in_room.values())
    return rooms, [
        idle[name] for name in office_roster if name in idle and name not in occupied
    ]


def _read_live_staffing(now_dt: datetime, office_roster):
    try:
        from arknights_mower.__main__ import base_scheduler
        from arknights_mower.views.task import mower_thread
    except Exception:
        return None
    if (
        not base_scheduler
        or not mower_thread
        or not mower_thread.is_alive()
        or not getattr(base_scheduler, "_state_restore_complete", False)
    ):
        return None
    op_data = getattr(base_scheduler, "op_data", None)
    if op_data is None:
        return None
    operators_copy = dict(getattr(op_data, "operators", None) or {})
    try:
        dorms_copy = list(op_data.all_dorms())
    except Exception:
        dorms_copy = list(getattr(op_data, "dorm", ()) or ())
    rooms, idle = _extract_op_data_rooms(
        operators_copy, dorms_copy, now_dt, office_roster
    )
    if not rooms:
        return None
    levels = dict(getattr(op_data, "facility_levels", None) or {})
    return {
        "source": "live",
        "observed_at": now_dt.timestamp(),
        "rooms": rooms,
        "idle": idle,
        "levels": levels,
    }


def _read_saved_staffing(db_path, now_dt: datetime, office_roster):
    if not db_path.exists():
        return None
    with _saved_lock:
        try:
            with readonly_connection(db_path) as connection:
                row = connection.execute(
                    "SELECT time, state FROM saved_state ORDER BY time DESC LIMIT 1"
                ).fetchone()
        except (OSError, sqlite3.Error):
            return None
        if row is None:
            return None
        saved_time, blob = row
        if not isinstance(blob, (bytes, bytearray)):
            return None
        digest = hashlib.sha256(blob).digest()
        cache_key = (saved_time, digest)
        if _saved_cache["key"] != cache_key:
            try:
                state = pickle.loads(blob)
                if not isinstance(state, dict):
                    raise TypeError("saved_state is not a dict")
                payload = {
                    "saved_at": _parse_time(saved_time),
                    "operators": state.get("operators"),
                    "dorm": state.get("dorm"),
                }
            except Exception as exc:
                logger.debug("公招基建快照读取跳过无效运行缓存：%s", type(exc).__name__)
                payload = None
            _saved_cache.update(key=cache_key, payload=payload)
        cached = _saved_cache["payload"]
    if not cached:
        return None
    rooms, idle = _extract_op_data_rooms(
        cached["operators"], cached["dorm"], now_dt, office_roster
    )
    if not rooms:
        return None
    return {
        "source": "saved",
        "observed_at": cached["saved_at"],
        "rooms": rooms,
        "idle": idle,
        "levels": {},
    }


def _fill_history_mood(db_path, rooms: dict[str, list[dict]]):
    """Fill missing operator mood from recent agent_action measurements without writing."""
    if not db_path.exists():
        return
    missing = [
        entry
        for entries in rooms.values()
        for entry in entries
        if entry.get("mood") is None and isinstance(entry.get("name"), str)
    ]
    if not missing:
        return
    try:
        with readonly_connection(db_path) as connection:
            for entry in missing[:40]:
                row = connection.execute(
                    'SELECT mood, "current_time" FROM agent_action WHERE name = ? '
                    'AND mood IS NOT NULL ORDER BY "current_time" DESC, rowid DESC LIMIT 1',
                    (entry["name"],),
                ).fetchone()
                if not row:
                    continue
                raw_mood, raw_time = row
                if isinstance(raw_mood, (int, float)) and 0 <= raw_mood <= 24:
                    entry["mood"] = round(float(raw_mood), 2)
                    entry["recorded_mood"] = entry["mood"]
                    entry["mood_observed_at"] = _parse_time(raw_time)
                    entry["mood_source"] = "history"
    except (OSError, sqlite3.Error):
        return


def _read_latest_office_observation(db_path):
    if not db_path.exists():
        return None
    try:
        import json

        from arknights_mower.utils.recruitment_snapshot import get_account_binding

        with readonly_connection(db_path) as connection:
            try:
                binding = get_account_binding(connection)
            except sqlite3.Error:
                binding = None
            account = (
                (binding["account_uid"], binding["channel_id"], binding["binding_id"])
                if binding
                else (None, None, None)
            )
            row = connection.execute(
                "SELECT observed_at, operators_json FROM recruitment_refresh_observation "
                "WHERE account_uid IS ? AND channel_id IS ? AND binding_id IS ? "
                "AND operators_json IS NOT NULL ORDER BY id DESC LIMIT 1",
                account,
            ).fetchone()
        if not row:
            return None
        observed_at, encoded = row
        names = json.loads(encoded) if encoded else []
        valid = [
            name.strip()
            for name in (names if isinstance(names, list) else ())
            if isinstance(name, str) and name.strip() not in _PLACEHOLDER_NAMES
        ][:5]
        if not valid:
            return None
        return {
            "source": "office_observation",
            "observed_at": _parse_time(observed_at),
            "rooms": {
                "contact": [
                    {
                        "name": name,
                        "mood": None,
                        "recorded_mood": None,
                        "mood_observed_at": None,
                        "mood_source": None,
                        "depletion_rate": None,
                        "upper_limit": 24.0,
                        "lower_limit": 0.0,
                        "workaholic": False,
                    }
                    for name in valid
                ]
            },
            "levels": {},
        }
    except Exception:
        return None


def _read_expedited_permit(db_path):
    item = {
        "name": "加急许可",
        "item_id": "7002",
        "count": None,
        "observed_at": None,
        "source": None,
    }
    if not db_path.exists():
        return item
    try:
        with readonly_connection(db_path) as connection:
            row = connection.execute(
                "SELECT i.count, u.observed_at FROM inventory i "
                "LEFT JOIN workshop_inventory_updates u ON u.item_name = i.item_name "
                "WHERE i.item_name = ?",
                ("加急许可",),
            ).fetchone()
        if row is not None:
            count, observed_at = row
            if type(count) is int and 0 <= count <= 2**63 - 1:
                item["count"] = count
                item["source"] = "warehouse"
                item["observed_at"] = _parse_time(observed_at)
    except (OSError, sqlite3.Error):
        pass
    return item


def _read_pool_roster() -> dict[str, dict]:
    """Read Skland ownership and potential for recruitable operators without network I/O."""
    try:
        from arknights_mower.data import recruit_agent
        from arknights_mower.utils.mastery_recommendation import get_cultivate_snapshot

        payload = get_cultivate_snapshot()
    except Exception:
        return {}
    if not isinstance(payload, dict):
        return {}
    characters = payload.get("data", {}).get("characters")
    if not isinstance(characters, list) or not characters:
        return {}
    by_id = {
        entry["id"]: entry
        for entry in characters
        if isinstance(entry, dict) and isinstance(entry.get("id"), str)
    }
    if not by_id:
        return {}
    result: dict[str, dict] = {}
    for char_id in recruit_agent:
        if not isinstance(char_id, str):
            continue
        owned_entry = by_id.get(char_id)
        if owned_entry is None:
            result[char_id] = {"owned": False, "potential": None}
            continue
        raw_pot = owned_entry.get("potentialRank")
        potential = raw_pot + 1 if type(raw_pot) is int and 0 <= raw_pot <= 5 else None
        result[char_id] = {"owned": True, "potential": potential}
    return result


def _room_descriptor(room: str, room_types: dict, levels: dict, base_conditions: dict):
    if room in _FIXED_ROOM_META:
        rtype, label = _FIXED_ROOM_META[room]
        raw_level = levels.get(room)
        if rtype == "office":
            if not (type(raw_level) is int and 1 <= raw_level <= 3):
                recruits = base_conditions.get("recruits")
                raw_level = (
                    recruits + 1 if type(recruits) is int and 0 <= recruits <= 2 else 3
                )
        elif rtype == "dormitory":
            if not (type(raw_level) is int and 1 <= raw_level <= 5):
                dorm_lv = base_conditions.get("dormLevel")
                raw_level = dorm_lv if type(dorm_lv) is int and 1 <= dorm_lv <= 5 else 5
        elif rtype == "control":
            raw_level = (
                raw_level if type(raw_level) is int and 1 <= raw_level <= 5 else 5
            )
        else:
            if not (type(raw_level) is int and 1 <= raw_level <= 3):
                rec_lv = (
                    base_conditions.get("reception") if rtype == "reception" else None
                )
                raw_level = rec_lv if type(rec_lv) is int and 1 <= rec_lv <= 3 else 3
        return rtype, label, raw_level

    code = _GRID_CODES.get(room, room)
    rtype = room_types.get(room, "manufacture")
    type_label = _GRID_NAMES.get(rtype, "设施")
    raw_level = levels.get(room)
    level = raw_level if type(raw_level) is int and 1 <= raw_level <= 3 else 3
    return rtype, f"{type_label} {code}", level


def query_base_staffing(*, now: datetime | None = None) -> dict:
    """Return current or last-recorded base staffing, mood, office plan and pool roster."""
    now_dt = now or datetime.now()
    db_path = get_path("@app/tmp/data.db")
    room_types, plan_levels, planned_roster, office_plan = _plan_room_info()

    try:
        from arknights_mower.utils.building_skills import load_skill_snapshot

        skill_snapshot = load_skill_snapshot()
    except Exception:
        skill_snapshot = {"has_data": False, "operators": [], "base_conditions": {}}

    progression_by_name = {
        entry["name"]: entry
        for entry in (skill_snapshot.get("operators") or ())
        if isinstance(entry, dict) and isinstance(entry.get("name"), str)
    }
    base_conditions = (
        skill_snapshot.get("base_conditions")
        if isinstance(skill_snapshot.get("base_conditions"), dict)
        else {}
    )

    office_roster = dict.fromkeys(
        office_plan["primaries"] + office_plan["replacements"]
    )
    staffing = (
        _read_live_staffing(now_dt, office_roster)
        or _read_saved_staffing(db_path, now_dt, office_roster)
        or _read_latest_office_observation(db_path)
    )
    if staffing is not None:
        _fill_history_mood(db_path, staffing["rooms"])
        if staffing["source"] == "live":
            for entries in staffing["rooms"].values():
                for entry in entries:
                    if entry["mood_source"] == "runtime":
                        entry["mood_source"] = "live"
        elif staffing["source"] == "saved":
            for entries in staffing["rooms"].values():
                for entry in entries:
                    if entry["mood_source"] == "runtime":
                        entry["mood_source"] = "saved"
    elif planned_roster:
        staffing = {
            "source": "plan",
            "observed_at": None,
            "rooms": {
                room: [
                    {
                        "name": name,
                        "mood": None,
                        "recorded_mood": None,
                        "mood_observed_at": None,
                        "mood_source": None,
                        "depletion_rate": None,
                        "upper_limit": 24.0,
                        "lower_limit": 0.0,
                        "workaholic": False,
                    }
                    for name in names
                ]
                for room, names in planned_roster.items()
            },
            "levels": {},
        }
    else:
        staffing = {"source": "none", "observed_at": None, "rooms": {}, "levels": {}}

    merged_levels = {**plan_levels, **(staffing.get("levels") or {})}
    rooms_out = []
    for room in _ROOM_ORDER:
        entries = staffing["rooms"].get(room)
        if not entries:
            continue
        rtype, label, level = _room_descriptor(
            room, room_types, merged_levels, base_conditions
        )
        enriched = []
        for entry in entries:
            prog = progression_by_name.get(entry["name"], {})
            enriched.append(
                {
                    **entry,
                    "owned": prog.get("owned"),
                    "phase": prog.get("phase"),
                    "level": prog.get("level"),
                }
            )
        rooms_out.append(
            {
                "room": room,
                "room_type": rtype,
                "label": label,
                "level": level,
                "operators": enriched,
            }
        )

    _, _, office_level = _room_descriptor(
        "contact", room_types, merged_levels, base_conditions
    )
    dorm_levels = [
        _room_descriptor(
            f"dormitory_{idx}", room_types, merged_levels, base_conditions
        )[2]
        for idx in (1, 2, 3, 4)
    ]

    return {
        "generated_at": time(),
        "source": staffing["source"],
        "observed_at": staffing["observed_at"],
        "progression_available": bool(skill_snapshot.get("has_data")),
        "office_level": office_level,
        "dorm_levels": dorm_levels,
        "office_plan": office_plan,
        "idle_office_operators": [
            op
            for op in staffing.get("idle", ())
            if progression_by_name.get(op["name"], {}).get("owned") is not False
        ],
        "rooms": rooms_out,
        "expedited_permit": _read_expedited_permit(db_path),
        "pool_roster": _read_pool_roster(),
    }
