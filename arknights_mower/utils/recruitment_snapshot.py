"""Keep account-specific Skland potential observations without changing the game."""

import hashlib
import json
import re
from time import time
from uuid import uuid4

from arknights_mower.solvers import record
from arknights_mower.utils.recruitment_record import _integer, _timestamp
from arknights_mower.utils.workshop_data import parse_roster

MAX_CHARACTERS = 2000
MAX_ITEMS = 8192
_COLUMNS = (
    "id,snapshot_id,schema_version,account_uid,channel_id,source,source_at,"
    "observed_at,recorded_at,content_hash,roster_json,items_json"
)


def _identifier(value, label, limit=32):
    if not isinstance(value, str) or not re.fullmatch(
        rf"[\x21-\x7e]{{1,{limit}}}", value
    ):
        raise ValueError(f"{label}无效")
    return value


def _json(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _source_time(value):
    if type(value) not in (int, float, str):
        return None
    try:
        return _timestamp(float(value), "森空岛快照时间")
    except (ValueError, OverflowError):
        return None


def _snapshot_content(payload):
    characters = parse_roster(payload)
    if len(characters) > MAX_CHARACTERS:
        raise ValueError("潜能快照干员数量超出上限")
    roster = {}
    for character in characters:
        char_id = _identifier(character["id"], "潜能快照干员标识", 128)
        if char_id in roster:
            raise ValueError("潜能快照包含重复干员")
        rank = character.get("potentialRank")
        roster[char_id] = rank if type(rank) is int and 0 <= rank <= 5 else None
    raw_items = payload["data"].get("items")
    items = None
    if raw_items is not None:
        if not isinstance(raw_items, list) or len(raw_items) > MAX_ITEMS:
            raise ValueError("潜能快照库存数量超出上限或格式无效")
        items = {}
        for item in raw_items:
            if not isinstance(item, dict):
                raise ValueError("潜能快照库存项目无效")
            item_id = _identifier(item.get("id"), "潜能快照物品标识", 128)
            count = item.get("count")
            if type(count) is str and re.fullmatch(r"[0-9]{1,19}", count):
                count = int(count)
            if type(count) is not int or not 0 <= count <= 2**63 - 1:
                raise ValueError("潜能快照物品数量无效")
            if item_id in items:
                raise ValueError("潜能快照包含重复物品")
            items[item_id] = count
    return roster, items


def account_identity(payload, binding=None):
    """Require both account UID and channel before associating roster evidence."""
    if binding is None and isinstance(payload, dict):
        binding = payload.get("_mower_player")
    if not isinstance(binding, dict):
        raise ValueError("潜能快照缺少账号归属")
    uid = _identifier(binding.get("uid"), "潜能快照账号标识")
    channel = binding.get("channelMasterId")
    if type(channel) is int and channel >= 0:
        channel = str(channel)
    channel = _identifier(channel, "潜能快照渠道标识")
    return {
        "account_uid": uid,
        "channel_id": channel,
        "account_key": account_key(uid, channel),
    }


def save_potential_snapshot(payload, *, binding=None, observed_at):
    """Append a fresh successful synchronization; repeated source evidence deduplicates."""
    observed_at = _timestamp(observed_at, "森空岛抓取时间")
    identity_fields = account_identity(payload, binding)
    uid, channel = identity_fields["account_uid"], identity_fields["channel_id"]
    roster, items = _snapshot_content(payload)
    source_at = _source_time(payload.get("timestamp"))
    content = _json({"roster": roster, "items": items})
    content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
    identity = _json(
        {
            "uid": uid,
            "channel": channel,
            "source_at": source_at,
            "observed_at": observed_at if source_at is None else None,
            "content_hash": content_hash,
        }
    )
    snapshot_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    with record._conn() as connection:
        connection.execute(
            "INSERT OR IGNORE INTO recruitment_potential_snapshot "
            "(snapshot_id,schema_version,account_uid,channel_id,source,source_at,"
            "observed_at,recorded_at,content_hash,roster_json,items_json) "
            "VALUES (?,1,?,?,'skland',?,?,?,?,?,?)",
            (
                snapshot_id,
                uid,
                channel,
                source_at,
                observed_at,
                time(),
                content_hash,
                _json(roster),
                _json(items) if items is not None else None,
            ),
        )
        connection.commit()
    return snapshot_id


def _decode(row):
    result = dict(zip(_COLUMNS.split(","), row))
    result["roster"] = json.loads(result.pop("roster_json"))
    encoded_items = result.pop("items_json")
    result["items"] = json.loads(encoded_items) if encoded_items is not None else None
    return result


def query_potential_snapshots(
    account_uid, channel_id, *, after_id=0, limit=100, start=None, end=None
):
    """Read a bounded account-specific page ordered by insertion ID."""
    account_uid = _identifier(account_uid, "潜能快照账号标识")
    channel_id = _identifier(channel_id, "潜能快照渠道标识")
    _integer(after_id, 0, 2**63 - 1, "潜能快照游标")
    _integer(limit, 1, 200, "潜能快照数量")
    clauses = ["account_uid=?", "channel_id=?", "id>?"]
    parameters = [account_uid, channel_id, after_id]
    if start is not None:
        start = _timestamp(start, "潜能快照起始时间")
        clauses.append("observed_at>=?")
        parameters.append(start)
    if end is not None:
        end = _timestamp(end, "潜能快照结束时间")
        clauses.append("observed_at<?")
        parameters.append(end)
    if start is not None and end is not None and start >= end:
        raise ValueError("潜能快照时间范围无效")
    parameters.append(limit + 1)
    with record._conn() as connection:
        rows = connection.execute(
            f"SELECT {_COLUMNS} FROM recruitment_potential_snapshot "
            f"WHERE {' AND '.join(clauses)} ORDER BY id LIMIT ?",
            parameters,
        ).fetchall()
    snapshots = [_decode(row) for row in rows[:limit]]
    return {
        "snapshots": snapshots,
        "next_cursor": snapshots[-1]["id"] if snapshots else after_id,
        "has_more": len(rows) > limit,
    }


def account_key(account_uid, channel_id):
    """Identify a saved account without embedding its UID in a client selection."""
    return hashlib.sha256(_json([account_uid, channel_id]).encode("utf-8")).hexdigest()


def latest_snapshot_before(account_uid, channel_id, event_at, connection=None):
    """Read only snapshot evidence already observed before the event."""
    account_uid = _identifier(account_uid, "潜能快照账号标识")
    channel_id = _identifier(channel_id, "潜能快照渠道标识")
    event_at = _timestamp(event_at, "公招事件时间")
    if connection is None:
        with record._conn() as active:
            return latest_snapshot_before(account_uid, channel_id, event_at, active)
    row = connection.execute(
        f"SELECT {_COLUMNS} FROM recruitment_potential_snapshot "
        "WHERE account_uid=? AND channel_id=? AND observed_at<=? AND recorded_at<=? "
        "AND (source_at IS NULL OR source_at<=?) "
        "ORDER BY COALESCE(source_at,observed_at) DESC,observed_at DESC,id DESC LIMIT 1",
        (account_uid, channel_id, event_at, event_at, event_at),
    ).fetchone()
    if not row:
        return None
    snapshot = _decode(row)
    snapshot["effective_at"] = (
        snapshot["source_at"]
        if snapshot["source_at"] is not None
        else snapshot["observed_at"]
    )
    if connection.execute(
        "SELECT 1 FROM recruitment_potential_snapshot "
        "WHERE account_uid=? AND channel_id=? AND observed_at<=? AND recorded_at<=? "
        "AND COALESCE(source_at,observed_at)=? AND roster_json<>? LIMIT 1",
        (
            account_uid,
            channel_id,
            event_at,
            event_at,
            snapshot["effective_at"],
            row[-2],
        ),
    ).fetchone():
        return None
    return snapshot


def get_account_binding(connection=None):
    """Read the user's explicit recruitment-account association, if present."""
    if connection is None:
        with record._conn() as active:
            return get_account_binding(active)
    row = connection.execute(
        "SELECT account_uid,channel_id,bound_at,binding_id "
        "FROM recruitment_account_binding WHERE id=1"
    ).fetchone()
    return (
        dict(zip(("account_uid", "channel_id", "bound_at", "binding_id"), row))
        if row
        else None
    )


def _retire_requests(connection):
    """切换绑定后，即使再次回到未绑定状态也不能重放旧请求。"""
    now = time()
    connection.execute(
        "UPDATE recruitment_action SET status='cancelled',updated_at=? "
        "WHERE status IN ('queued','running')",
        (now,),
    )
    connection.execute(
        "UPDATE recruitment_manual_selection SET status='stale',"
        "status_detail='account_changed',updated_at=? WHERE status='queued'",
        (now,),
    )


def set_account_binding(account_uid, channel_id, *, bound_at=None):
    """Associate future recruitment observations with a user-selected saved account."""
    account_uid = _identifier(account_uid, "公招绑定账号标识")
    channel_id = _identifier(channel_id, "公招绑定渠道标识")
    bound_at = _timestamp(time() if bound_at is None else bound_at, "公招账号绑定时间")
    with record._conn() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if not connection.execute(
            "SELECT 1 FROM recruitment_potential_snapshot "
            "WHERE account_uid=? AND channel_id=? LIMIT 1",
            (account_uid, channel_id),
        ).fetchone():
            raise ValueError("所选账号尚无潜能快照，请先同步森空岛数据")
        previous = get_account_binding(connection)
        if previous and (previous["account_uid"], previous["channel_id"]) == (
            account_uid,
            channel_id,
        ):
            return previous
        _retire_requests(connection)
        result = {
            "account_uid": account_uid,
            "channel_id": channel_id,
            "bound_at": bound_at,
            "binding_id": uuid4().hex,
        }
        connection.execute(
            "INSERT INTO recruitment_account_binding(id,account_uid,channel_id,bound_at,binding_id) "
            "VALUES (1,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
            "account_uid=excluded.account_uid,channel_id=excluded.channel_id,"
            "bound_at=excluded.bound_at,binding_id=excluded.binding_id",
            (account_uid, channel_id, bound_at, result["binding_id"]),
        )
        connection.commit()
    return result


def clear_account_binding():
    """Stop assigning an account to new observations without rewriting past events."""
    with record._conn() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if connection.execute(
            "DELETE FROM recruitment_account_binding WHERE id=1"
        ).rowcount:
            _retire_requests(connection)
        connection.commit()


def list_snapshot_accounts(connection=None):
    """Return at most 200 saved accounts ordered by their latest request observation."""
    if connection is None:
        with record._conn() as active:
            return list_snapshot_accounts(active)
    rows = connection.execute(
        "SELECT s.account_uid,s.channel_id,s.snapshot_id,s.observed_at,"
        "(SELECT COUNT(*) FROM recruitment_potential_snapshot c "
        "WHERE c.account_uid=s.account_uid AND c.channel_id=s.channel_id) "
        "FROM recruitment_potential_snapshot s WHERE s.id=("
        "SELECT l.id FROM recruitment_potential_snapshot l "
        "WHERE l.account_uid=s.account_uid AND l.channel_id=s.channel_id "
        "ORDER BY l.observed_at DESC,l.id DESC LIMIT 1) "
        "ORDER BY s.observed_at DESC,s.id DESC LIMIT 200"
    ).fetchall()
    return [
        {
            "account_key": account_key(uid, channel),
            "account_uid": uid,
            "channel_id": channel,
            "latest_snapshot_id": snapshot_id,
            "latest_observed_at": observed_at,
            "snapshot_count": count,
        }
        for uid, channel, snapshot_id, observed_at, count in rows
    ]
