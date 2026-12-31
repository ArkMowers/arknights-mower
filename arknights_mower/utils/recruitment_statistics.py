"""Aggregate recorded recruitment samples without inventing unobserved actions."""

import hashlib
import json
import re
from collections import Counter, deque
from datetime import datetime, timedelta, timezone
from itertools import combinations
from time import time

from arknights_mower.data import recruit_agent, recruit_tag
from arknights_mower.solvers import record
from arknights_mower.utils import recruitment_record as raw

RARE_TAGS = ("高级资深干员", "资深干员", "支援机械")
SOURCES = ("first_seen", "after_collection", "after_refresh", "unknown")
SHANGHAI = timezone(timedelta(hours=8))
MAX_TAGS = 256
MAX_OPERATORS = 2000
MAX_DEPENDENCIES = 8192
FIELDS = raw._COLUMNS.split(",")


def _rate(count, samples):
    return count / samples if samples else None


def _end_day(end):
    return (datetime.fromtimestamp(end, SHANGHAI) - timedelta(microseconds=1)).date()


def _where(alias, start, end, slot):
    clauses, values = [], []
    if start is not None:
        clauses.append(f"{alias}.occurred_at >= ?")
        values.append(start)
    if end is not None:
        clauses.append(f"{alias}.occurred_at < ?")
        values.append(end)
    if slot is not None:
        clauses.append(f"{alias}.slot = ?")
        values.append(slot)
    return " AND ".join(clauses) or "1", values


def _rows(connection, query, values=()):
    cursor = connection.execute(query, values)
    while batch := cursor.fetchmany(200):
        yield from batch


def _columns(alias):
    return ",".join(f"{alias}.{column}" for column in FIELDS)


def _bucket():
    return {
        "tag_groups": 0,
        "complete_tag_groups": 0,
        "confirmed_new_groups": 0,
        "known_guarantee_groups": 0,
        "starts": 0,
        "observed_starts": 0,
        "results": 0,
        "reobserved_results": 0,
        "refreshes": 0,
        "top": 0,
        "senior": 0,
        "robot": 0,
        "four_plus_groups": 0,
        "five_plus_groups": 0,
        "_stars": Counter(),
        "_first": None,
        "_last": None,
    }


def _finish_bucket(bucket, start=None, end=None):
    result = {key: value for key, value in bucket.items() if not key.startswith("_")}
    result["stars"] = [
        {
            "stars": star,
            "count": bucket["_stars"][star],
            "rate": _rate(bucket["_stars"][star], bucket["results"]),
        }
        for star in range(1, 7)
    ]
    result["four_plus_rate"] = _rate(
        bucket["four_plus_groups"], bucket["known_guarantee_groups"]
    )
    result["five_plus_rate"] = _rate(
        bucket["five_plus_groups"], bucket["known_guarantee_groups"]
    )
    first = start if start is not None else bucket["_first"]
    last = (
        _end_day(end)
        if end is not None
        else (
            datetime.fromtimestamp(bucket["_last"], SHANGHAI).date()
            if bucket["_last"] is not None
            else None
        )
    )
    if first is not None and last is not None:
        days = (last - datetime.fromtimestamp(first, SHANGHAI).date()).days + 1
        result["period_days"] = max(1, days)
    else:
        result["period_days"] = None
    result["daily_starts"] = (
        bucket["starts"] / result["period_days"]
        if bucket["_first"] is not None and result["period_days"]
        else None
    )
    return result


def _tag_counter():
    return {
        "count": 0,
        "selected_count": 0,
        "suspected_dropped_count": 0,
        "drop_exposures": 0,
        "source_counts": dict.fromkeys(SOURCES, 0),
        "last_seen_at": None,
        "_first": None,
        "_last": None,
        "_dry": 0,
    }


def _track(counter, index, at, source):
    if counter["_first"] is None:
        counter["_first"] = index
        counter["_dry"] = index - 1
    else:
        counter["_dry"] = max(counter["_dry"], index - counter["_last"] - 1)
    counter["count"] += 1
    counter["_last"] = index
    counter["last_seen_at"] = at
    counter["source_counts"][source] += 1


def _finish_tag(counter, samples):
    count, first, last = counter["count"], counter["_first"], counter["_last"]
    return {
        **{key: value for key, value in counter.items() if not key.startswith("_")},
        "rate": _rate(count, samples),
        "groups_since_last": samples - last if last is not None else None,
        "average_interval": (last - first) / (count - 1) if count > 1 else None,
        "max_dry_groups": max(counter["_dry"], samples - last) if last else samples,
        "suspected_drop_rate": _rate(
            counter["suspected_dropped_count"], counter["drop_exposures"]
        ),
    }


def _valid_tags(payload):
    values = payload.get("tags")
    if not payload.get("complete") or not isinstance(values, list) or len(values) != 5:
        return None
    names = [value.get("tag") for value in values if isinstance(value, dict)]
    if (
        len(names) != 5
        or any(not isinstance(name, str) or not name for name in names)
        or len(set(names)) != 5
    ):
        return None
    return names


def _valid_operator_tags(value):
    return (
        isinstance(value, list)
        and bool(value)
        and all(isinstance(tag, str) and bool(tag) for tag in value)
    )


def _calculation_details(connection, group_id, fingerprint):
    row = connection.execute(
        "SELECT payload_json FROM recruitment_event WHERE tag_group_id = ? "
        "AND kind = 'decision' AND data_fingerprint IS ? "
        "AND json_extract(payload_json,'$.reason') = 'calculated' ORDER BY id LIMIT 1",
        (group_id, fingerprint),
    ).fetchone()
    if not row:
        return None
    values = json.loads(row[0]).get("combinations")
    if not isinstance(values, list):
        return None
    result = []
    for value in values[:25]:
        if not isinstance(value, dict):
            continue
        tags, star = value.get("tags"), value.get("stars")
        if (
            isinstance(tags, list)
            and 1 <= len(tags) <= 3
            and all(isinstance(tag, str) for tag in tags)
            and type(star) is int
            and 1 <= star <= 6
        ):
            result.append(
                {"tags": sorted(tags), "stars": star, "char_ids": value.get("char_ids")}
            )
    return result or None


def _calculation(connection, group_id, fingerprint):
    details = _calculation_details(connection, group_id, fingerprint)
    return (
        {tuple(value["tags"]): value["stars"] for value in details} if details else None
    )


def _group_evidence(connection, group_id):
    row = connection.execute(
        f"SELECT {raw._COLUMNS} FROM recruitment_event WHERE tag_group_id = ? "
        "AND kind = 'tags_observed' AND json_extract(payload_json,'$.complete') = 1 "
        "ORDER BY id LIMIT 1",
        (group_id,),
    ).fetchone()
    return raw._decode_event(row) if row else None


def _compare_refreshes(connection, window, values, refresh):
    # CROSS JOIN keeps tags first so SQLite probes the unique event_id index.
    # Only the confirmation belongs to the window. The next tags may be outside it.
    query = f"""
        WITH pairs AS (
            SELECT e.tag_group_id AS before_group, MIN(t.id) AS after_id
            FROM recruitment_event t CROSS JOIN recruitment_event e
            WHERE t.kind='tags_observed' AND t.link_status='same_run'
              AND e.event_id=json_extract(t.payload_json,'$.refresh_event_id')
              AND e.kind='refresh_confirmed' AND e.link_status='same_run'
              AND e.run_id=t.run_id AND e.slot=t.slot AND e.id<t.id
              AND {window}
            GROUP BY e.id, e.tag_group_id
        )
        SELECT pairs.before_group, {_columns("a")}
        FROM pairs JOIN recruitment_event a ON a.id=pairs.after_id
    """
    for row in _rows(connection, query, values):
        after = raw._decode_event(row[1:])
        after_names = _valid_tags(after["payload"])
        if not after_names:
            continue
        refresh["after_tags_samples"] += 1
        refresh["top_after"] += int("高级资深干员" in after_names)
        refresh["senior_after"] += int("资深干员" in after_names)
        after_calc = _calculation(
            connection, after["tag_group_id"], after["data_fingerprint"]
        )
        if not after_calc:
            continue
        high = max(after_calc.values())
        refresh["after_guarantee_samples"] += 1
        refresh["four_plus_after"] += int(high >= 4)
        refresh["five_plus_after"] += int(high >= 5)

        before = _group_evidence(connection, row[0])
        if not before or not _valid_tags(before["payload"]):
            continue
        before_calc = _calculation(
            connection, before["tag_group_id"], before["data_fingerprint"]
        )
        if before_calc:
            low = max(before_calc.values())
            refresh["paired"] += 1
            refresh[
                "improved" if high > low else "equal" if high == low else "decreased"
            ] += 1
    refresh["unpaired"] = refresh["confirmed"] - refresh["paired"]


def _confirmed_for_group(connection, group_id, start=None, end=None):
    window, values = _where("c", start, end, None)
    row = connection.execute(
        f"SELECT {_columns('c')} FROM recruitment_event c WHERE c.kind = 'start_confirmed' "
        f"AND c.link_status = 'same_run' AND c.tag_group_id = ? AND {window} "
        "ORDER BY c.id LIMIT 1",
        [group_id, *values],
    ).fetchone()
    return raw._decode_event(row) if row else None


def _request(connection, confirmed):
    if not confirmed or confirmed["link_status"] != "same_run":
        return None
    row = connection.execute(
        f"SELECT {raw._COLUMNS} FROM recruitment_event WHERE event_id = ? "
        "AND kind = 'start_requested' AND recruitment_id = ? AND slot = ? AND run_id = ?",
        (
            confirmed["payload"].get("request_event_id"),
            confirmed["recruitment_id"],
            confirmed["slot"],
            confirmed["run_id"],
        ),
    ).fetchone()
    request = raw._decode_event(row) if row else None
    return (
        request
        if request and request["tag_group_id"] == confirmed["tag_group_id"]
        else None
    )


def _slot_observations(connection, start, upper, slot):
    first = None
    if start is not None:
        first = connection.execute(
            "SELECT MIN(id) FROM recruitment_event WHERE occurred_at>=?", (start,)
        ).fetchone()[0]
        if first is None:
            return
    for number in (slot,) if slot is not None else range(1, 5):
        lower = 0
        if first is not None:
            # Running observations can inherit a timer. Start at the last event
            # that sets the slot state independently of previous observations.
            anchor = connection.execute(
                "SELECT id, occurred_at FROM recruitment_event WHERE slot=? AND id<? "
                "AND (kind IN ('tags_observed','start_confirmed','result_observed',"
                "'result_reobserved') OR (kind='slot_observed' "
                "AND json_extract(payload_json,'$.state')!='recruiting')) "
                "ORDER BY id DESC LIMIT 1",
                (number, first),
            ).fetchone()
            if anchor:
                # A clock rollback can carry a later timestamp into the window.
                latest = connection.execute(
                    "SELECT MAX(occurred_at) FROM recruitment_event WHERE slot=? AND id<=?",
                    (number, anchor[0]),
                ).fetchone()[0]
                if latest == anchor[1]:
                    lower = anchor[0]

        query = (
            f"SELECT {raw._COLUMNS} FROM recruitment_event WHERE slot=? AND id>=? "
            "AND kind IN ('slot_observed','tags_observed','start_confirmed',"
            "'start_observed','result_observed','result_reobserved') ORDER BY id"
        )
        for row in _rows(connection, query, (number, lower)):
            event = raw._decode_event(row)
            yield event
            # This observation closes the last interval that can overlap the window.
            if event["occurred_at"] >= upper:
                break


def _slot_usage(connection, start, end, slot):
    """Estimate time between recorded slot observations, clipped to the query window."""
    fields = (
        "recruiting_seconds",
        "completed_waiting_seconds",
        "available_seconds",
        "unknown_seconds",
        "locked_seconds",
    )
    rows = {
        number: {"slot": number, **dict.fromkeys(fields, 0)} for number in range(1, 5)
    }
    states = {}
    upper = min(end, time()) if end is not None else time()
    for event in _slot_observations(connection, start, upper, slot):
        number, at = event["slot"], event["occurred_at"]
        payload, kind = event["payload"], event["kind"]
        previous = states.get(number)
        recruitment_id = event["recruitment_id"] or payload.get(
            "candidate_recruitment_id"
        )
        identity = (
            event["account_uid"],
            event["server"],
            payload.get("account_binding_id"),
        )
        state = {
            "tags_observed": "available",
            "start_confirmed": "recruiting",
            "start_observed": "recruiting",
            "result_observed": "available",
            "result_reobserved": "available",
        }.get(kind, payload.get("state", "unknown"))
        if previous:
            low = max(previous["at"], start if start is not None else previous["at"])
            high = min(at, upper)
            if high > low:
                bucket = rows[number]
                previous_state = previous["state"]
                if previous["identity"] != identity:
                    bucket["unknown_seconds"] += high - low
                elif previous_state == "recruiting" and previous["finish"] is not None:
                    finish = previous["finish"]
                    bucket["recruiting_seconds"] += max(0, min(high, finish) - low)
                    # A running observation overrides the projected completion.
                    remaining = (
                        "unknown_seconds"
                        if state == "recruiting" and kind != "start_confirmed"
                        else "completed_waiting_seconds"
                    )
                    bucket[remaining] += max(0, high - max(low, finish))
                else:
                    field = {
                        "available": "available_seconds",
                        "completed": "completed_waiting_seconds",
                        "locked": "locked_seconds",
                    }.get(previous_state, "unknown_seconds")
                    bucket[field] += high - low
        finish = None
        if kind == "start_confirmed":
            request = _request(connection, event)
            duration = request["payload"].get("duration_minutes") if request else None
            if type(duration) is int and 60 <= duration <= 540:
                finish = at + duration * 60
        elif (
            state == "recruiting"
            and previous
            and previous["state"] == "recruiting"
            and previous["identity"] == identity
            and recruitment_id
            and previous["recruitment_id"] == recruitment_id
        ):
            finish = previous["finish"]
            if finish is not None and finish < at:
                finish = None
        if previous and at < previous["at"]:
            # Keep the covered time boundary when the system clock moves backwards.
            at, state, finish = previous["at"], "unknown", None
        states[number] = {
            "at": at,
            "state": state,
            "finish": finish,
            "identity": identity,
            "recruitment_id": recruitment_id,
        }

    def finish_row(row):
        row["observed_seconds"] = sum(
            row[field]
            for field in (
                "recruiting_seconds",
                "completed_waiting_seconds",
                "available_seconds",
            )
        )
        row["utilization_rate"] = _rate(
            row["recruiting_seconds"], row["observed_seconds"]
        )
        return row

    return {
        "basis": "recorded_intervals",
        "total": finish_row(
            {field: sum(row[field] for row in rows.values()) for field in fields}
        ),
        "slots": [finish_row(row) for row in rows.values()],
    }


def _rare_context(connection, slot, names, details, confirmed, request, start, end):
    observed = None
    if request:
        window, values = _where("r", start, end, None)
        row = connection.execute(
            f"SELECT {_columns('r')} FROM recruitment_event r WHERE r.kind='result_observed' "
            "AND r.link_status='same_run' AND r.recruitment_id=? AND r.slot=? AND r.run_id=? "
            f"AND r.id > ? AND {window} ORDER BY r.id LIMIT 1",
            [
                confirmed["recruitment_id"],
                slot,
                confirmed["run_id"],
                confirmed["id"],
                *values,
            ],
        ).fetchone()
        if row:
            result = raw._decode_event(row)
            observed = {
                **{
                    key: result["payload"].get(key)
                    for key in ("char_id", "name", "stars")
                },
                "observed_at": result["occurred_at"],
            }
    context = {
        "calculation_known": details is not None,
        "selected_tags": request["payload"].get("selected_tags") if request else None,
        "result": observed,
    }
    locked = {
        tag: [] if details is not None else None for tag in RARE_TAGS if tag in names
    }
    for value in details or []:
        ids = value["char_ids"]
        if not isinstance(ids, list) or len(ids) != 1 or not isinstance(ids[0], str):
            continue
        for tag in locked:
            if tag in value["tags"]:
                locked[tag].append(
                    {
                        "char_id": ids[0],
                        "name": recruit_agent.get(ids[0], {}).get("name", ids[0]),
                        "tags": value["tags"],
                        "stars": value["stars"],
                    }
                )
    return context, locked


def _current_potential():
    from arknights_mower.utils.mastery_recommendation import get_cultivate_snapshot
    from arknights_mower.utils.workshop_data import parse_roster

    robots = [
        {
            "char_id": cid,
            "name": definition["name"],
            "owned": None,
            "potential": None,
            "remaining": None,
        }
        for cid, definition in sorted(recruit_agent.items())
        if "支援机械" in definition.get("tags", [])
    ]
    result = {
        "source": "skland",
        "available": False,
        "observed_at": None,
        "account_known": False,
        "robots": robots,
        "full_potential": 0,
        "owned": 0,
    }
    snapshot = get_cultivate_snapshot()
    if snapshot is None:
        return result
    try:
        characters = parse_roster(snapshot)
        if len(characters) > MAX_OPERATORS:
            return result
        roster = {char["id"]: char for char in characters}
        if len(roster) != len(characters):
            return result
    except (ValueError, TypeError):
        return result
    result["available"] = True
    player = snapshot.get("_mower_player")
    uid = player.get("uid") if isinstance(player, dict) else None
    result["account_known"] = isinstance(uid, str) and bool(
        re.fullmatch(r"[\x21-\x7e]{1,32}", uid)
    )
    timestamp = snapshot.get("timestamp")
    if type(timestamp) in (int, float, str):
        try:
            result["observed_at"] = raw._timestamp(float(timestamp), "森空岛快照时间")
        except (ValueError, OverflowError):
            pass
    for row in robots:
        char = roster.get(row["char_id"])
        row["owned"] = char is not None
        if char is not None:
            result["owned"] += 1
            rank = char.get("potentialRank")
            if type(rank) is int and 0 <= rank <= 5:
                row["potential"] = rank + 1
                row["remaining"] = 5 - rank
                result["full_potential"] += int(rank == 5)
    return result


def _current_inventory():
    from arknights_mower.data import key_mapping

    names = ("高级凭证", "资质凭证", "招聘许可")
    with record._conn() as connection:
        saved = {
            name: (count, observed_at)
            for name, count, observed_at in connection.execute(
                "SELECT i.item_name,i.count,u.observed_at FROM inventory i "
                "LEFT JOIN workshop_inventory_updates u ON u.item_name=i.item_name "
                "WHERE i.item_name IN (?,?,?)",
                names,
            ).fetchall()
        }
    items = []
    for name in names:
        count, timestamp = saved.get(name, (None, None))
        if type(count) is not int or not 0 <= count <= 2**63 - 1:
            count = None
        observed_at = None
        if count is not None:
            try:
                observed_at = raw._timestamp(timestamp, "仓库记录时间")
                if observed_at <= 0:
                    observed_at = None
            except ValueError:
                pass
        items.append(
            {
                "name": name,
                "item_id": key_mapping[name][0],
                "count": count,
                "observed_at": observed_at,
                "source": "warehouse" if count is not None else None,
            }
        )
    return {"account_known": False, "items": items}


def _tag_observations(connection, window, values, *, newest_first=False):
    # Resolve group identity before date filtering, including reobservations of retained tags.
    group_query = (
        f"SELECT {_columns('e')} FROM recruitment_event e WHERE e.kind='tags_observed' "
        "AND e.tag_group_id IS NOT NULL AND e.id = COALESCE((SELECT MIN(f.id) FROM recruitment_event f "
        "WHERE f.kind='tags_observed' AND f.tag_group_id=e.tag_group_id "
        "AND json_extract(f.payload_json,'$.complete')=1), "
        "(SELECT MIN(f.id) FROM recruitment_event f WHERE f.kind='tags_observed' "
        "AND f.tag_group_id=e.tag_group_id)) "
        f"AND {window} ORDER BY e.id"
    )
    if newest_first:
        group_query += " DESC"
    for row in _rows(connection, group_query, values):
        yield raw._decode_event(row)


def query_tag_groups(tag, through, offset=0, start=None, end=None, slot=None):
    """Read one page of the same complete groups as the statistics snapshot."""
    window, values = _where("e", start, end, slot)
    window += " AND e.id <= ?"
    groups = []
    with record._conn() as connection:
        for event in _tag_observations(
            connection, window, [*values, through], newest_first=True
        ):
            names = _valid_tags(event["payload"])
            if not names or tag not in names:
                continue
            if offset:
                offset -= 1
                continue
            source = event["payload"].get("source")
            groups.append(
                {
                    "tag_group_id": event["tag_group_id"],
                    "slot": event["slot"],
                    "occurred_at": event["occurred_at"],
                    "tags": names,
                    "source": source if source in SOURCES else "unknown",
                }
            )
            if len(groups) == 20:
                break
    return {"groups": groups}


def query_statistics(start=None, end=None, slot=None):
    """Read the complete filtered history; rates describe recorded samples only."""
    if start is not None:
        start = raw._timestamp(start, "公招统计起始时间")
    if end is not None:
        end = raw._timestamp(end, "公招统计结束时间")
    if any(value is not None and value >= 253402272000 for value in (start, end)):
        raise ValueError("公招统计时间戳超出范围")
    if start is not None and end is not None and start >= end:
        raise ValueError("公招统计时间范围无效")
    if slot is not None:
        raw._integer(slot, 1, 4, "公招位")
    window, values = _where("e", start, end, slot)
    total = _bucket()
    slots = {number: _bucket() for number in range(1, 5)}
    tags = {tag: _tag_counter() for tag in recruit_tag}
    slot_tags = {
        number: {tag: _tag_counter() for tag in recruit_tag} for number in slots
    }
    pair_counts = Counter()
    operators = {}
    rare_records = {tag: deque(maxlen=20) for tag in RARE_TAGS}
    recent_groups = {}
    guarantees = {
        "known_groups": 0,
        "unknown_groups": 0,
        "star_counts": dict.fromkeys(map(str, range(1, 7)), 0),
        "four_plus_groups": 0,
        "five_plus_groups": 0,
        "multiple_combinations_groups": 0,
        "robot_four_plus_groups": 0,
        "top_senior_together_groups": 0,
    }
    refresh = dict.fromkeys(
        (
            "confirmed",
            "paired",
            "unpaired",
            "improved",
            "equal",
            "decreased",
            "four_plus_after",
            "five_plus_after",
            "top_after",
            "senior_after",
            "after_tags_samples",
            "after_guarantee_samples",
        ),
        0,
    )
    outcomes = dict.fromkeys(
        (
            "results",
            "paired",
            "unpaired",
            "reobserved",
            "above_guarantee",
            "no_guarantee_four",
            "no_guarantee_five",
            "suspected_drop_results",
            "drop_eligible_results",
            "drop_unknown_results",
            "non_guarantee_samples",
            "expected_known_results",
            "below_guarantee",
            "four_plus_to_three",
        ),
        0,
    )
    opportunities = dict.fromkeys(
        (
            "four_plus_groups",
            "started_groups",
            "manual_retained_groups",
            "result_groups",
            "unknown_groups",
        ),
        0,
    )
    coverage = dict.fromkeys(
        (
            "event_count",
            "tag_groups",
            "complete_tag_groups",
            "confirmed_new_groups",
            "first_seen_groups",
            "unknown_source_groups",
            "incomplete_tag_groups",
            "reobserved_tag_groups",
            "recognition_failures",
            "unverified_refreshes",
        ),
        0,
    )
    dependencies = {}
    dependencies_truncated = False
    current_fingerprint = hashlib.sha256(
        json.dumps(recruit_agent, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()

    def tag_counter(name):
        if name not in tags:
            if len(tags) >= MAX_TAGS:
                raise ValueError("公招记录中的tag种类超出统计上限")
            tags[name] = _tag_counter()
            for by_slot in slot_tags.values():
                by_slot[name] = _tag_counter()
        return tags[name]

    with record._conn() as connection:
        connection.execute("BEGIN")
        slot_usage = _slot_usage(connection, start, end, slot)
        count, first, last = connection.execute(
            f"SELECT COUNT(*),MIN(e.occurred_at),MAX(e.occurred_at) FROM recruitment_event e WHERE {window}",
            values,
        ).fetchone()
        coverage.update(
            event_count=count, first_observed_at=first, last_observed_at=last
        )
        total["_first"], total["_last"] = first, last
        trend_end = (
            _end_day(end)
            if end is not None
            else datetime.fromtimestamp(
                last if last is not None else time(), SHANGHAI
            ).date()
        )
        trend_start = max(
            datetime.fromtimestamp(
                start
                if start is not None
                else (first if first is not None else time()),
                SHANGHAI,
            ).date(),
            trend_end - timedelta(days=89),
        )
        daily = {}
        for offset in range(max(0, (trend_end - trend_start).days) + 1 if count else 0):
            date = (trend_start + timedelta(days=offset)).isoformat()
            daily[date] = dict.fromkeys(
                (
                    "tag_groups",
                    "starts",
                    "results",
                    "refreshes",
                    "top",
                    "senior",
                    "four_plus_groups",
                ),
                0,
            )
            daily[date]["tag_counts"] = {}
        daily_truncated = (
            first is not None
            and datetime.fromtimestamp(first, SHANGHAI).date() < trend_start
        )

        def add_day(at, field, amount=1):
            day = daily.get(datetime.fromtimestamp(at, SHANGHAI).date().isoformat())
            if day is not None:
                day[field] += amount

        tag_cursor = 0
        earlier_tag_days = {}
        oldest_day = trend_end - timedelta(days=3659)
        history_truncated = False
        for event in _tag_observations(connection, window, values):
            coverage["tag_groups"] += 1
            total["tag_groups"] += 1
            slots[event["slot"]]["tag_groups"] += 1
            names = _valid_tags(event["payload"])
            if names is None:
                coverage["incomplete_tag_groups"] += 1
                continue
            if event["payload"].get("complete") != 1:
                continue
            number, group_id, at = (
                event["slot"],
                event["tag_group_id"],
                event["occurred_at"],
            )
            source = event["payload"].get("source", "unknown")
            if source not in SOURCES:
                source = "unknown"
            coverage["complete_tag_groups"] += 1
            total["complete_tag_groups"] += 1
            slots[number]["complete_tag_groups"] += 1
            confirmed_new = (
                source in {"after_refresh", "after_collection"}
                and event["link_status"] == "same_run"
            )
            if confirmed_new:
                coverage["confirmed_new_groups"] += 1
                total["confirmed_new_groups"] += 1
                slots[number]["confirmed_new_groups"] += 1
            elif source == "first_seen":
                coverage["first_seen_groups"] += 1
            else:
                coverage["unknown_source_groups"] += 1
            index, slot_index = (
                total["complete_tag_groups"],
                slots[number]["complete_tag_groups"],
            )
            tag_cursor = event["id"]
            date = datetime.fromtimestamp(at, SHANGHAI).date()
            day = daily.get(date.isoformat())
            if day is None:
                if date >= oldest_day:
                    day = earlier_tag_days.setdefault(
                        date.isoformat(), {"tag_groups": 0, "tag_counts": {}}
                    )
                else:
                    history_truncated = True
            if day is not None:
                day["tag_groups"] += 1
            group = dict(
                slot=number,
                occurred_at=at,
                tag_group_id=group_id,
                tags=names,
                source=source,
            )
            for name in names:
                _track(tag_counter(name), index, at, source)
                _track(slot_tags[number][name], slot_index, at, source)
                if day is not None:
                    counts = day["tag_counts"]
                    counts[name] = counts.get(name, 0) + 1
                if name not in RARE_TAGS:
                    recent_groups.setdefault(name, deque(maxlen=5)).append(group)
            for pair in combinations(sorted(names), 2):
                pair_counts[pair] += 1
            details = _calculation_details(
                connection, group_id, event["data_fingerprint"]
            )
            calculation = {
                tuple(value["tags"]): value["stars"] for value in details or []
            }
            maximum = max(calculation.values(), default=0)
            has_rare = any(tag in names for tag in RARE_TAGS)
            confirmed = request = None
            if maximum >= 4 or has_rare:
                confirmed = _confirmed_for_group(connection, group_id, start, end)
                request = _request(connection, confirmed)
            rare_context, locked = (
                _rare_context(
                    connection, number, names, details, confirmed, request, start, end
                )
                if has_rare
                else ({}, {})
            )
            for rare, field in zip(RARE_TAGS, ("top", "senior", "robot")):
                if rare in names:
                    total[field] += 1
                    slots[number][field] += 1
                    if field != "robot":
                        add_day(at, field)
                    rare_records[rare].append(
                        {
                            "slot": number,
                            "occurred_at": at,
                            "tag_group_id": group_id,
                            "tags": names,
                            "source": source,
                            **rare_context,
                            "locked_operators": locked[rare],
                        }
                    )
            if all(rare in names for rare in RARE_TAGS[:2]):
                guarantees["top_senior_together_groups"] += 1
            if not calculation:
                guarantees["unknown_groups"] += 1
                continue
            guarantees["known_groups"] += 1
            total["known_guarantee_groups"] += 1
            slots[number]["known_guarantee_groups"] += 1
            guarantees["star_counts"][str(maximum)] += 1
            if maximum < 4:
                continue
            for target in (total, slots[number], guarantees):
                target["four_plus_groups"] += 1
            opportunities["four_plus_groups"] += 1
            add_day(at, "four_plus_groups")
            if "支援机械" in names:
                guarantees["robot_four_plus_groups"] += 1
            if sum(star >= 4 for star in calculation.values()) > 1:
                guarantees["multiple_combinations_groups"] += 1
            if request:
                opportunities["started_groups"] += 1
                result_where, result_values = _where("r", start, end, None)
                if connection.execute(
                    "SELECT 1 FROM recruitment_event r WHERE r.kind='result_observed' "
                    "AND r.link_status='same_run' AND r.recruitment_id=? AND r.run_id=? "
                    "AND r.slot=? AND r.id > ? "
                    f"AND {result_where} LIMIT 1",
                    [
                        confirmed["recruitment_id"],
                        confirmed["run_id"],
                        confirmed["slot"],
                        confirmed["id"],
                        *result_values,
                    ],
                ).fetchone():
                    opportunities["result_groups"] += 1
            else:
                decision_where, decision_values = _where("d", start, end, None)
                if connection.execute(
                    "SELECT 1 FROM recruitment_event d WHERE d.kind='decision' AND d.tag_group_id=? "
                    "AND json_extract(d.payload_json,'$.reason') IN ('manual_rare_tag','manual_five_star') "
                    f"AND {decision_where} LIMIT 1",
                    [group_id, *decision_values],
                ).fetchone():
                    opportunities["manual_retained_groups"] += 1
            if maximum >= 5:
                for target in (total, slots[number], guarantees):
                    target["five_plus_groups"] += 1
            # The nine-hour baseline can use a start outside the selected period.
            request_any = request
            if start is not None or end is not None:
                request_any = _request(
                    connection, _confirmed_for_group(connection, group_id)
                )
            selected = (
                tuple(sorted(request["payload"].get("selected_tags", [])))
                if request
                else None
            )
            baseline = (
                3
                if request_any and request_any["payload"].get("duration_minutes") == 540
                else None
            )
            for combo, star in calculation.items():
                if star < 4:
                    continue
                removals = []
                for name in combo:
                    remaining = tuple(tag for tag in combo if tag != name)
                    after = calculation.get(remaining) if remaining else baseline
                    removals.append(
                        {
                            "tag": name,
                            "remaining_tags": list(remaining),
                            "stars": after,
                            "preserves_guarantee": after >= star
                            if after is not None
                            else None,
                        }
                    )
                identity = (combo, star, tuple(item["stars"] for item in removals))
                if identity not in dependencies:
                    if len(dependencies) >= MAX_DEPENDENCIES:
                        dependencies_truncated = True
                        continue
                    dependencies[identity] = {
                        "tags": list(combo),
                        "stars": star,
                        "count": 0,
                        "selected_count": 0,
                        "removals": removals,
                        "critical_tags": [
                            item["tag"]
                            for item in removals
                            if item["stars"] is not None and item["stars"] < star
                        ],
                        "known_removals": sum(
                            item["stars"] is not None for item in removals
                        ),
                    }
                dependencies[identity]["count"] += 1
                dependencies[identity]["selected_count"] += int(combo == selected)

        coverage["reobserved_tag_groups"] = (
            connection.execute(
                f"SELECT COUNT(*) FROM recruitment_event e WHERE e.kind='tags_observed' AND {window}",
                values,
            ).fetchone()[0]
            - coverage["tag_groups"]
        )
        event_query = f"SELECT {_columns('e')} FROM recruitment_event e WHERE {window} ORDER BY e.id"
        for row in _rows(connection, event_query, values):
            event = raw._decode_event(row)
            kind, number, at, payload = (
                event["kind"],
                event["slot"],
                event["occurred_at"],
                event["payload"],
            )
            bucket = slots[number]
            bucket["_first"] = (
                min(bucket["_first"], at) if bucket["_first"] is not None else at
            )
            bucket["_last"] = (
                max(bucket["_last"], at) if bucket["_last"] is not None else at
            )
            if kind == "recognition_failed":
                coverage["recognition_failures"] += 1
            elif kind == "start_observed":
                total["observed_starts"] += 1
                bucket["observed_starts"] += 1
            elif kind == "start_confirmed" and event["link_status"] == "same_run":
                request = _request(connection, event)
                if request:
                    total["starts"] += 1
                    bucket["starts"] += 1
                    add_day(at, "starts")
                    for name in set(request["payload"].get("selected_tags", [])):
                        tag_counter(name)["selected_count"] += 1
                        slot_tags[number][name]["selected_count"] += 1
            elif kind == "result_reobserved":
                total["reobserved_results"] += 1
                bucket["reobserved_results"] += 1
                outcomes["reobserved"] += 1
            elif kind == "result_observed":
                star = payload.get("stars")
                if type(star) is not int or not 1 <= star <= 6:
                    continue
                total["results"] += 1
                bucket["results"] += 1
                total["_stars"][star] += 1
                bucket["_stars"][star] += 1
                outcomes["results"] += 1
                add_day(at, "results")
                char_id = payload.get("char_id")
                if char_id not in operators:
                    if len(operators) >= MAX_OPERATORS:
                        raise ValueError("公招干员种类超出统计上限")
                    operators[char_id] = {
                        "char_id": char_id,
                        "name": payload.get("name"),
                        "stars": star,
                        "count": 0,
                        "_slots": Counter(),
                    }
                operators[char_id]["count"] += 1
                operators[char_id]["_slots"][number] += 1
                confirmed = None
                if event["recruitment_id"] and event["link_status"] == "same_run":
                    matched = connection.execute(
                        f"SELECT {raw._COLUMNS} FROM recruitment_event WHERE kind='start_confirmed' "
                        "AND recruitment_id=? AND slot=? AND run_id=? AND link_status='same_run' "
                        "AND id < ? ORDER BY id DESC LIMIT 1",
                        (event["recruitment_id"], number, event["run_id"], event["id"]),
                    ).fetchone()
                    confirmed = raw._decode_event(matched) if matched else None
                request = _request(connection, confirmed)
                if not request:
                    outcomes["unpaired"] += 1
                    continue
                outcomes["paired"] += 1
                expected = request["payload"].get("expected_star")
                if type(expected) is int:
                    outcomes["expected_known_results"] += 1
                    outcomes["non_guarantee_samples"] += int(expected < 4)
                    outcomes["above_guarantee"] += int(star > expected)
                    outcomes["below_guarantee"] += int(star < expected)
                    outcomes["four_plus_to_three"] += int(expected >= 4 and star == 3)
                    outcomes["no_guarantee_four"] += int(expected < 4 and star == 4)
                    outcomes["no_guarantee_five"] += int(expected < 4 and star == 5)
                selected_tags = request["payload"].get("selected_tags", [])
                operator_tags = payload.get("operator_tags")
                if (
                    not _valid_operator_tags(operator_tags)
                    and event["data_fingerprint"] == current_fingerprint
                ):
                    operator_tags = recruit_agent.get(char_id, {}).get("tags")
                if not selected_tags or not _valid_operator_tags(operator_tags):
                    outcomes["drop_unknown_results"] += int(bool(selected_tags))
                    continue
                outcomes["drop_eligible_results"] += 1
                dropped = set(selected_tags) - set(operator_tags)
                outcomes["suspected_drop_results"] += bool(dropped)
                for name in set(selected_tags):
                    tag_counter(name)["drop_exposures"] += 1
                    slot_tags[number][name]["drop_exposures"] += 1
                    if name in dropped:
                        tags[name]["suspected_dropped_count"] += 1
                        slot_tags[number][name]["suspected_dropped_count"] += 1
            elif kind == "refresh_confirmed" and event["link_status"] == "same_run":
                total["refreshes"] += 1
                bucket["refreshes"] += 1
                refresh["confirmed"] += 1
                add_day(at, "refreshes")
            elif kind == "refresh_confirmed":
                coverage["unverified_refreshes"] += 1
        if refresh["confirmed"]:
            _compare_refreshes(connection, window, values, refresh)

    complete = total["complete_tag_groups"]
    opportunities["unknown_groups"] = max(
        0,
        opportunities["four_plus_groups"]
        - opportunities["started_groups"]
        - opportunities["manual_retained_groups"],
    )
    refresh["refreshes_per_four_plus"] = (
        refresh["after_guarantee_samples"] / refresh["four_plus_after"]
        if refresh["four_plus_after"]
        else None
    )
    refresh["improved_rate"] = _rate(refresh["improved"], refresh["paired"])
    for name in ("four_plus", "five_plus"):
        refresh[f"{name}_after_rate"] = _rate(
            refresh[f"{name}_after"], refresh["after_guarantee_samples"]
        )
    for name in ("top", "senior"):
        refresh[f"{name}_after_rate"] = _rate(
            refresh[f"{name}_after"], refresh["after_tags_samples"]
        )
    outcomes["no_guarantee_four_rate"] = _rate(
        outcomes["no_guarantee_four"], outcomes["non_guarantee_samples"]
    )
    outcomes["no_guarantee_five_rate"] = _rate(
        outcomes["no_guarantee_five"], outcomes["non_guarantee_samples"]
    )
    outcomes["suspected_drop_rate"] = _rate(
        outcomes["suspected_drop_results"], outcomes["drop_eligible_results"]
    )
    tag_rows = []
    for name, counter in tags.items():
        row = {"tag": name, **_finish_tag(counter, complete)}
        if name in recent_groups:
            row["records"] = list(reversed(recent_groups[name]))
        row["slots"] = [
            {
                "slot": number,
                "samples": slots[number]["complete_tag_groups"],
                **_finish_tag(
                    slot_tags[number][name], slots[number]["complete_tag_groups"]
                ),
            }
            for number in slots
        ]
        tag_rows.append(row)
    tag_rows.sort(key=lambda row: (-row["count"], row["tag"]))
    rare = [
        {
            "tag": name,
            **_finish_tag(tags.get(name, _tag_counter()), complete),
            "records": list(reversed(rare_records[name])),
        }
        for name in RARE_TAGS
    ]
    slot_rows = []
    for number, bucket in slots.items():
        slot_rows.append(
            {
                "slot": number,
                **_finish_bucket(bucket, start, end),
                "rare": [
                    {
                        "tag": name,
                        **_finish_tag(
                            slot_tags[number].get(name, _tag_counter()),
                            bucket["complete_tag_groups"],
                        ),
                    }
                    for name in RARE_TAGS
                ],
            }
        )
    pair_rows = [
        {
            "tags": list(pair),
            "count": count,
            "rate": _rate(count, complete),
            "conditional_left_rate": _rate(count, tags[pair[0]]["count"]),
            "conditional_right_rate": _rate(count, tags[pair[1]]["count"]),
        }
        for pair, count in pair_counts.most_common(1000)
    ]
    guarantees["dependencies"] = sorted(
        dependencies.values(), key=lambda row: (-row["count"], row["tags"])
    )[:30]
    guarantees["dependencies_truncated"] = (
        dependencies_truncated or len(dependencies) > 30
    )
    from arknights_mower.utils.recruitment_refresh import query_refresh_statistics
    from arknights_mower.utils.recruitment_rewards import query_rewards

    return {
        "generated_at": time(),
        "filters": {"start": start, "end": end, "slot": slot},
        "coverage": {**coverage, "pair_rows_truncated": len(pair_counts) > 1000},
        "summary": _finish_bucket(total, start, end),
        "slots": slot_rows,
        "tags": tag_rows,
        "tag_history": {
            "through": tag_cursor,
            "earlier_days": earlier_tag_days,
            "truncated": history_truncated,
        },
        "pairs": pair_rows,
        "rare": rare,
        "guarantees": guarantees,
        "refresh": refresh,
        "office": query_refresh_statistics(start=start, end=end),
        "slot_usage": slot_usage,
        "outcomes": outcomes,
        "opportunities": opportunities,
        "current_potential": _current_potential(),
        "inventory": _current_inventory(),
        "rewards": query_rewards(start=start, end=end, slot=slot),
        "operators": [
            {
                **{
                    key: value
                    for key, value in operator.items()
                    if not key.startswith("_")
                },
                "rate": _rate(operator["count"], total["results"]),
                "slots": [
                    {"slot": number, "count": operator["_slots"][number]}
                    for number in slots
                ],
            }
            for operator in sorted(
                operators.values(), key=lambda item: (-item["count"], item["char_id"])
            )
        ],
        "daily": {
            "timezone": "Asia/Shanghai",
            "days": [{"date": date, **counts} for date, counts in daily.items()],
            "truncated": daily_truncated,
        },
        "unavailable": [],
    }
