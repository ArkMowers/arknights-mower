"""保存用户为稀有公招标签手动选择的方案，不直接操作游戏。"""

import json
import re
from time import time

from arknights_mower.solvers import record
from arknights_mower.utils.recruitment_record import _integer, _timestamp

SELECTION_STATUSES = frozenset(
    {"awaiting_choice", "queued", "applied", "stale", "cancelled", "failed"}
)
ACTIVE_STATUSES = frozenset({"awaiting_choice", "queued"})
PENDING_REASONS = frozenset({"manual_rare_tag", "manual_five_star"})
MAX_ITEMS = 20
MAX_COMBINATIONS = 25
MAX_CANDIDATES = 24
_TAG_LENGTH = 32
_TAG_GROUP_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,64}")

_COLUMNS = (
    "id,slot,tag_group_id,reason,expected_star,tags_json,combinations_json,"
    "recommended_json,selected_tags_json,duration_minutes,status,status_detail,"
    "account_uid,server,account_binding_id,created_at,updated_at,applied_at"
)


class ManualSelectionNotFound(LookupError):
    """手动处理记录不存在，或不属于当前公开招募账号。"""


class ManualSelectionConflict(Exception):
    """手动处理记录正在执行或已结束，不能再执行该操作。"""


def _tag(value, label):
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or len(value) > _TAG_LENGTH
    ):
        raise ValueError(f"{label}无效")
    return value


def _tags(value, label, maximum):
    if not isinstance(value, list) or not 1 <= len(value) <= maximum:
        raise ValueError(f"{label}无效")
    tags = [_tag(item, label) for item in value]
    if len(set(tags)) != len(tags):
        raise ValueError(f"{label}不能重复")
    return tags


def _detail(value):
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or len(value) > 64
    ):
        raise ValueError("公招手动处理说明无效")
    return value


def _candidate(value):
    if not isinstance(value, dict) or set(value) != {"char_id", "name", "stars"}:
        raise ValueError("公招保底候选干员无效")
    char_id, name = value["char_id"], value["name"]
    if not isinstance(char_id, str) or not 1 <= len(char_id) <= 128:
        raise ValueError("公招保底候选干员无效")
    if not isinstance(name, str) or not 1 <= len(name) <= 64:
        raise ValueError("公招保底候选干员无效")
    _integer(value["stars"], 1, 6, "公招保底候选星级")
    return {"char_id": char_id, "name": name, "stars": value["stars"]}


def _combination(value, label="公招保底组合"):
    if not isinstance(value, dict) or set(value) != {"tags", "stars", "candidates"}:
        raise ValueError(f"{label}无效")
    tags = _tags(value["tags"], f"{label} tag", 3)
    stars = _integer(value["stars"], 1, 6, "公招保底星级")
    candidates = value["candidates"]
    if not isinstance(candidates, list) or len(candidates) > MAX_CANDIDATES:
        raise ValueError("公招保底候选干员无效")
    return {
        "tags": tags,
        "stars": stars,
        "candidates": [_candidate(item) for item in candidates],
    }


def _combinations(value, tags):
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_COMBINATIONS:
        raise ValueError("公招保底组合无效")
    entries = [_combination(item) for item in value]
    known = set(tags)
    for entry in entries:
        if not set(entry["tags"]) <= known:
            raise ValueError("公招保底组合 tag 不属于本次稀有 tag")
    return entries


def timed_combination(tags, minutes):
    """按计算器的时长核对候选。同一组标签可能同时有九小时和支援机械选法。"""
    from arknights_mower.data import recruit_agent

    selected = set(tags)
    pool = [
        {"char_id": key, "name": op["name"], "stars": op["stars"]}
        for key, op in recruit_agent.items()
        if selected.issubset(op["tags"])
        and (op["stars"] != 6 or "高级资深干员" in selected)
    ]
    if type(minutes) is not int:
        raise ValueError("招募时长无效")
    if minutes == 540 and not selected.intersection(("支援机械", "新手")):
        pool = [op for op in pool if op["stars"] >= 3]
    elif minutes == 60 and "新手" in selected:
        pool = [op for op in pool if op["stars"] == 2]
    elif minutes == 230 and not selected.intersection(
        ("高级资深干员", "资深干员", "新手")
    ):
        stars = {op["stars"] for op in pool}
        if 1 not in stars or (
            "支援机械" not in selected and stars.intersection((2, 3))
        ):
            raise ValueError("该组合不支持支援机械招募")
    else:
        raise ValueError("所选时长与标签不匹配")
    if not pool:
        raise ValueError("这组标签没有匹配的干员")
    return dict(tags=tags, stars=min(op["stars"] for op in pool), candidates=pool)


def combination_for_tags(combinations, tags):
    """返回精确匹配的组合；否则返回所选 tag 中保底星级最高的子集组合。"""
    selected = set(tags)
    for item in combinations:
        if set(item["tags"]) == selected:
            return item
    best = None
    for item in combinations:
        if not set(item["tags"]) <= selected:
            continue
        if (
            best is None
            or item["stars"] > best["stars"]
            or (
                item["stars"] == best["stars"] and len(item["tags"]) < len(best["tags"])
            )
        ):
            best = item
    return best


def selected_combination(combinations, tags, minutes):
    # 自动公招计算时会移除「新手」，手动选择一小时时按全部标签核对二星干员。
    if minutes == 60:
        return timed_combination(tags, minutes), minutes
    combination = combination_for_tags(combinations, tags)
    if combination is None:
        raise ValueError("所选 tag 无法计算保底")
    default = 230 if combination["stars"] == 1 else 540
    if minutes is None or (type(minutes) is int and minutes == default):
        return combination, default
    return timed_combination(tags, minutes), minutes


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _decode(raw):
    return {
        "id": raw["id"],
        "slot": raw["slot"],
        "status": raw["status"],
        "reason": raw["reason"],
        "tag_group_id": raw["tag_group_id"],
        "tags": json.loads(raw["tags_json"]),
        "observed_at": raw["created_at"],
        "expected_star": raw["expected_star"],
        "selected_tags": (
            json.loads(raw["selected_tags_json"])
            if raw["selected_tags_json"] is not None
            else None
        ),
        "duration_minutes": raw["duration_minutes"],
        "combinations": json.loads(raw["combinations_json"]),
        "recommended": (
            json.loads(raw["recommended_json"])
            if raw["recommended_json"] is not None
            else None
        ),
        "status_detail": raw["status_detail"],
        "created_at": raw["created_at"],
        "updated_at": raw["updated_at"],
    }


def _raw(connection, entry_id):
    row = connection.execute(
        f"SELECT {_COLUMNS} FROM recruitment_manual_selection WHERE id = ?",
        (entry_id,),
    ).fetchone()
    return dict(zip(_COLUMNS.split(","), row)) if row else None


def _read_binding(connection):
    from arknights_mower.utils.recruitment_snapshot import get_account_binding

    return get_account_binding(connection)


def _binding_matches(raw, binding):
    if binding is None:
        return raw["account_binding_id"] is None
    return (
        raw["account_binding_id"] == binding["binding_id"]
        and raw["account_uid"] == binding["account_uid"]
        and raw["server"] == binding["channel_id"]
    )


def _binding_clauses(binding):
    if binding is None:
        return ["account_binding_id IS NULL"], []
    return (
        ["account_uid = ?", "server = ?", "account_binding_id = ?"],
        [binding["account_uid"], binding["channel_id"], binding["binding_id"]],
    )


def save_pending(
    slot,
    tag_group_id,
    reason,
    tags,
    combinations,
    *,
    recommended=None,
    expected_star=None,
    clock=time,
):
    """保存一条等待用户选择的稀有 tag；同组复用，新组替换该位旧记录。"""
    slot = _integer(slot, 1, 4, "公招位")
    if not isinstance(tag_group_id, str) or not _TAG_GROUP_PATTERN.fullmatch(
        tag_group_id
    ):
        raise ValueError("公招 tag 组编号无效")
    if reason not in PENDING_REASONS:
        raise ValueError("公招手动处理原因无效")
    tags = _tags(tags, "公招 tag", 5)
    combinations = _combinations(combinations, tags)
    recommended = None if recommended is None else _combination(recommended)
    if recommended is not None and not set(recommended["tags"]) <= set(tags):
        raise ValueError("推荐组合 tag 不属于本次稀有 tag")
    if expected_star is not None:
        expected_star = _integer(expected_star, 1, 6, "公招预计星级")
    now = _timestamp(clock(), "公招手动处理时间")
    with record._conn() as connection:
        connection.execute("BEGIN IMMEDIATE")
        binding = _read_binding(connection)
        clauses, parameters = _binding_clauses(binding)
        existing = connection.execute(
            "SELECT id FROM recruitment_manual_selection "
            "WHERE slot = ? AND tag_group_id = ? "
            "AND status IN ('awaiting_choice','queued') "
            f"AND {' AND '.join(clauses)} "
            "ORDER BY id DESC LIMIT 1",
            (slot, tag_group_id, *parameters),
        ).fetchone()
        if existing:
            raw = _raw(connection, existing[0])
            connection.commit()
            return _decode(raw), False
        cursor = connection.execute(
            "INSERT INTO recruitment_manual_selection "
            "(slot,tag_group_id,reason,expected_star,tags_json,combinations_json,"
            "recommended_json,selected_tags_json,duration_minutes,status,"
            "status_detail,account_uid,server,account_binding_id,created_at,"
            "updated_at,applied_at) "
            "VALUES (?,?,?,?,?,?,?,NULL,NULL,'awaiting_choice',NULL,?,?,?,?,?,NULL)",
            (
                slot,
                tag_group_id,
                reason,
                expected_star,
                _json(tags),
                _json(combinations),
                _json(recommended) if recommended is not None else None,
                binding["account_uid"] if binding else None,
                binding["channel_id"] if binding else None,
                binding["binding_id"] if binding else None,
                now,
                now,
            ),
        )
        # 同一招募位只保留一个活动手动选择：新 tag 组插入成功后替换旧组。
        connection.execute(
            "UPDATE recruitment_manual_selection SET status = 'stale',"
            "status_detail = 'tag_group_replaced', updated_at = ? "
            "WHERE slot = ? AND status IN ('awaiting_choice','queued') "
            "AND tag_group_id <> ? AND id <> ? "
            f"AND {' AND '.join(clauses)}",
            (now, slot, tag_group_id, cursor.lastrowid, *parameters),
        )
        raw = _raw(connection, cursor.lastrowid)
        connection.commit()
    return _decode(raw), True


def list_active():
    """按创建时间倒序返回当前绑定账号最近的待处理记录，最多 20 条。"""
    with record._conn() as connection:
        connection.execute("BEGIN")
        binding = _read_binding(connection)
        clauses, parameters = _binding_clauses(binding)
        rows = connection.execute(
            f"SELECT {_COLUMNS} FROM recruitment_manual_selection "
            "WHERE status IN ('awaiting_choice','queued') "
            f"AND {' AND '.join(clauses)} "
            "ORDER BY created_at DESC, id DESC LIMIT ?",
            (*parameters, MAX_ITEMS),
        ).fetchall()
    return [_decode(dict(zip(_COLUMNS.split(","), row))) for row in rows]


def get_queued_for_slots(slots=(1, 2, 3, 4)):
    """返回当前账号各公招位最新的待执行记录。"""
    slots = [_integer(slot, 1, 4, "公招位") for slot in slots]
    if not slots:
        return {}
    with record._conn() as connection:
        connection.execute("BEGIN")
        binding = _read_binding(connection)
        clauses, parameters = _binding_clauses(binding)
        marks = ",".join("?" for _ in slots)
        rows = connection.execute(
            f"SELECT {_COLUMNS} FROM recruitment_manual_selection "
            f"WHERE status = 'queued' AND slot IN ({marks}) "
            f"AND {' AND '.join(clauses)} "
            "ORDER BY created_at DESC, id DESC",
            (*slots, *parameters),
        ).fetchall()
    queued = {}
    for row in rows:
        item = _decode(dict(zip(_COLUMNS.split(","), row)))
        queued.setdefault(item["slot"], item)
    return queued


def get_queued_for_slot(slot):
    """返回指定公招位最新的待执行记录。"""
    return get_queued_for_slots((slot,)).get(_integer(slot, 1, 4, "公招位"))


def _check_slot_action(connection, raw):
    if (
        raw["status_detail"] == "starting"
        or connection.execute(
            "SELECT 1 FROM recruitment_action WHERE slot=? AND binding_id IS ? "
            "AND status IN ('queued','running')",
            (raw["slot"], raw["account_binding_id"]),
        ).fetchone()
    ):
        raise ManualSelectionConflict("该公招位正在处理其他操作")


def claim_start(entry_id, slot, tags, minutes):
    """画面核对完毕后原子认领本次选法，提交事务后才能点击。"""
    with record._conn() as connection:
        connection.execute("BEGIN IMMEDIATE")
        raw = _raw(connection, entry_id)
        if (
            not raw
            or raw["slot"] != slot
            or raw["status"] != "queued"
            or not _binding_matches(raw, _read_binding(connection))
            or raw["duration_minutes"] != minutes
            or set(json.loads(raw["selected_tags_json"])) != set(tags)
        ):
            return False
        try:
            _check_slot_action(connection, raw)
        except ManualSelectionConflict:
            return False
        connection.execute(
            "UPDATE recruitment_manual_selection SET status_detail='starting',updated_at=? WHERE id=?",
            (time(), entry_id),
        )
        connection.commit()
        return True


def release_start(entry_id):
    """未确认开始时保留排队选择，允许用户重新选择或撤回。"""
    with record._conn() as connection:
        connection.execute(
            "UPDATE recruitment_manual_selection SET status_detail=NULL,updated_at=? "
            "WHERE id=? AND status='queued' AND status_detail='starting'",
            (time(), entry_id),
        )
        connection.commit()


def choose(entry_id, tags, *, minutes=None, clock=time):
    """把用户的 tag 选择写入待执行记录；无独立组合时按可算的最高保底执行。"""
    entry_id = _integer(entry_id, 1, 2**63 - 1, "公招手动处理编号")
    tags = _tags(tags, "已选公招 tag", 3)
    now = _timestamp(clock(), "公招手动处理时间")
    with record._conn() as connection:
        connection.execute("BEGIN IMMEDIATE")
        raw = _raw(connection, entry_id)
        if raw is None:
            raise ManualSelectionNotFound("公招手动处理记录不存在")
        if not _binding_matches(raw, _read_binding(connection)):
            raise ManualSelectionNotFound("公招手动处理记录不属于当前账号")
        if raw["status"] not in ACTIVE_STATUSES:
            raise ManualSelectionConflict("该公招手动处理已经结束")
        _check_slot_action(connection, raw)
        entry_tags = json.loads(raw["tags_json"])
        if not set(tags) <= set(entry_tags):
            raise ValueError("所选 tag 不属于本次稀有 tag")
        combinations = json.loads(raw["combinations_json"])
        # 双稀有等合法多 tag 选择可能没有独立组合，按可计算的最高保底执行。
        combination, duration_minutes = selected_combination(
            combinations, tags, minutes
        )
        current = (
            json.loads(raw["selected_tags_json"])
            if raw["selected_tags_json"] is not None
            else None
        )
        if (
            raw["status"] == "queued"
            and current is not None
            and set(current) == set(tags)
            and raw["duration_minutes"] == duration_minutes
        ):
            connection.execute(
                "UPDATE recruitment_manual_selection SET status_detail = NULL,"
                "updated_at = ? WHERE id = ?",
                (now, entry_id),
            )
            raw = _raw(connection, entry_id)
            connection.commit()
            return _decode(raw)
        connection.execute(
            "UPDATE recruitment_manual_selection SET selected_tags_json = ?,"
            "duration_minutes = ?, expected_star = ?, status = 'queued',"
            "status_detail = NULL, updated_at = ? "
            "WHERE id = ? AND status IN ('awaiting_choice','queued')",
            (
                _json(tags),
                duration_minutes,
                combination["stars"],
                now,
                entry_id,
            ),
        )
        raw = _raw(connection, entry_id)
        connection.commit()
    return _decode(raw)


def cancel(entry_id, *, clock=time):
    """忽略一条活动中的手动处理记录。"""
    entry_id = _integer(entry_id, 1, 2**63 - 1, "公招手动处理编号")
    now = _timestamp(clock(), "公招手动处理时间")
    with record._conn() as connection:
        connection.execute("BEGIN IMMEDIATE")
        raw = _raw(connection, entry_id)
        if raw is None:
            raise ManualSelectionNotFound("公招手动处理记录不存在")
        if not _binding_matches(raw, _read_binding(connection)):
            raise ManualSelectionNotFound("公招手动处理记录不属于当前账号")
        if raw["status"] not in ACTIVE_STATUSES:
            raise ManualSelectionConflict("该公招手动处理已经结束")
        _check_slot_action(connection, raw)
        connection.execute(
            "UPDATE recruitment_manual_selection SET status = 'cancelled',"
            "status_detail = NULL, updated_at = ? "
            "WHERE id = ? AND status IN ('awaiting_choice','queued')",
            (now, entry_id),
        )
        raw = _raw(connection, entry_id)
        connection.commit()
    return _decode(raw)


def mark_applied(entry_id, *, clock=time):
    """确认招募开始后，更新仍在等待处理的手动选择记录。"""
    entry_id = _integer(entry_id, 1, 2**63 - 1, "公招手动处理编号")
    now = _timestamp(clock(), "公招手动处理时间")
    with record._conn() as connection:
        connection.execute("BEGIN IMMEDIATE")
        raw = _raw(connection, entry_id)
        if raw is None:
            raise ManualSelectionNotFound("公招手动处理记录不存在")
        if raw["status"] in ACTIVE_STATUSES:
            connection.execute(
                "UPDATE recruitment_manual_selection SET status = 'applied',"
                "status_detail = NULL, updated_at = ?, applied_at = ? "
                "WHERE id = ? AND status IN ('awaiting_choice','queued')",
                (now, now, entry_id),
            )
            raw = _raw(connection, entry_id)
        connection.commit()
    return _decode(raw)


def mark_stale(entry_id, detail, *, clock=time):
    """把活动记录标记为失效并记录原因；已结束的记录保持原状态。"""
    entry_id = _integer(entry_id, 1, 2**63 - 1, "公招手动处理编号")
    detail = _detail(detail)
    now = _timestamp(clock(), "公招手动处理时间")
    with record._conn() as connection:
        connection.execute("BEGIN IMMEDIATE")
        raw = _raw(connection, entry_id)
        if raw is None:
            raise ManualSelectionNotFound("公招手动处理记录不存在")
        if raw["status"] in ACTIVE_STATUSES:
            connection.execute(
                "UPDATE recruitment_manual_selection SET status = 'stale',"
                "status_detail = ?, updated_at = ? "
                "WHERE id = ? AND status IN ('awaiting_choice','queued')",
                (detail, now, entry_id),
            )
            raw = _raw(connection, entry_id)
        connection.commit()
    return _decode(raw)


def set_status_detail(entry_id, detail, *, clock=time):
    """只更新活动记录的说明，不改变其状态。"""
    entry_id = _integer(entry_id, 1, 2**63 - 1, "公招手动处理编号")
    detail = _detail(detail)
    now = _timestamp(clock(), "公招手动处理时间")
    with record._conn() as connection:
        connection.execute("BEGIN IMMEDIATE")
        raw = _raw(connection, entry_id)
        if raw is None:
            raise ManualSelectionNotFound("公招手动处理记录不存在")
        if raw["status"] in ACTIVE_STATUSES:
            connection.execute(
                "UPDATE recruitment_manual_selection SET status_detail = ?,"
                "updated_at = ? "
                "WHERE id = ? AND status IN ('awaiting_choice','queued')",
                (detail, now, entry_id),
            )
            raw = _raw(connection, entry_id)
        connection.commit()
    return _decode(raw)
