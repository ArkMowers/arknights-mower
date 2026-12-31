"""Record office refresh observations and estimate recovery between visits."""

import json

from arknights_mower.solvers import record
from arknights_mower.utils import recruitment_record as raw
from arknights_mower.utils.recruitment_snapshot import get_account_binding

_COLUMNS = (
    "id,account_uid,channel_id,binding_id,observed_at,source,available,"
    "remaining_seconds,progress_percent,operators_json,staffing_changed,event_cursor,capacity"
)


def save_refresh_observation(
    *,
    available,
    remaining_seconds,
    observed_at,
    source,
    capacity=3,
    progress_percent=None,
    operators=None,
    staffing_changed=False,
):
    """Save screen readings with the account binding and consumed-refresh cursor."""
    raw._integer(capacity, 1, 3, "刷新次数上限")
    raw._integer(available, 0, capacity, "可用刷新次数")
    observed_at = raw._timestamp(observed_at, "刷新次数观察时间")
    if source not in {"office", "recruit"}:
        raise ValueError("刷新次数记录来源无效")
    if remaining_seconds is not None:
        raw._integer(remaining_seconds, 0, 7 * 86400, "刷新恢复剩余时间")
    if progress_percent is not None:
        raw._integer(progress_percent, 0, 100, "刷新恢复进度")
    if type(staffing_changed) is not bool:
        raise ValueError("办公室换班标记无效")
    if operators is not None and (
        not isinstance(operators, list)
        or len(operators) > 5
        or any(
            not isinstance(name, str) or not name or len(name) > 128
            for name in operators
        )
    ):
        raise ValueError("办公室干员记录无效")
    with record._conn() as connection:
        connection.execute("BEGIN IMMEDIATE")
        binding = get_account_binding(connection)
        if binding and binding["bound_at"] > observed_at:
            binding = None
        cursor = connection.execute(
            "SELECT COALESCE(MAX(id),0) FROM recruitment_event"
        ).fetchone()[0]
        saved = connection.execute(
            "INSERT INTO recruitment_refresh_observation "
            "(account_uid,channel_id,binding_id,observed_at,source,available,remaining_seconds,"
            "progress_percent,operators_json,staffing_changed,event_cursor,capacity) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                binding["account_uid"] if binding else None,
                binding["channel_id"] if binding else None,
                binding["binding_id"] if binding else None,
                observed_at,
                source,
                available,
                remaining_seconds,
                progress_percent,
                json.dumps(operators, ensure_ascii=False)
                if operators is not None
                else None,
                int(staffing_changed),
                cursor,
                capacity,
            ),
        )
        connection.commit()
    return saved.lastrowid


def _rows(connection, query, values=()):
    cursor = connection.execute(query, values)
    while batch := cursor.fetchmany(200):
        yield from batch


def _decode(row):
    value = dict(zip(_COLUMNS.split(","), row))
    encoded = value.pop("operators_json")
    value["operators"] = json.loads(encoded) if encoded is not None else None
    return value


def _identity(observation):
    return tuple(
        observation[key] for key in ("account_uid", "channel_id", "binding_id")
    )


def _cycle(observation):
    progress, remaining = (
        observation["progress_percent"],
        observation["remaining_seconds"],
    )
    if (
        observation["available"] < observation["capacity"]
        and progress is not None
        and progress < 100
        and remaining
    ):
        return remaining / (1 - progress / 100)
    return None


def refresh_spent_after(connection, binding_id, event_cursor):
    """确认消耗后，先前读到的次数不能继续作为当前可用次数。"""
    return (
        connection.execute(
            "SELECT 1 FROM recruitment_event WHERE kind='refresh_confirmed' "
            "AND link_status='same_run' AND id>? "
            "AND json_extract(payload_json,'$.account_binding_id') IS ? LIMIT 1",
            (event_cursor, binding_id),
        ).fetchone()
        is not None
    )


def _spends(connection, previous, current):
    return _rows(
        connection,
        "SELECT occurred_at FROM recruitment_event WHERE kind='refresh_confirmed' "
        "AND link_status='same_run' AND id>? AND id<=? "
        "AND account_uid IS ? AND server IS ? "
        "AND json_extract(payload_json,'$.account_binding_id') IS ? ORDER BY id",
        (previous["event_cursor"], current["event_cursor"], *_identity(current)),
    )


def _same_recorded_account(connection, previous, current):
    return not connection.execute(
        "SELECT 1 FROM recruitment_event WHERE id>? AND id<=? AND "
        "(account_uid IS NOT ? OR server IS NOT ? OR "
        "json_extract(payload_json,'$.account_binding_id') IS NOT ?) LIMIT 1",
        (previous["event_cursor"], current["event_cursor"], *_identity(current)),
    ).fetchone()


def _estimate_interval(previous, current, spends, period, start, end):
    """Replay the observed timer and recorded uses; accept only matching end stock."""
    at = previous["observed_at"]
    stop = current["observed_at"]
    available = previous["available"]
    capacity = previous["capacity"]
    remaining = previous["remaining_seconds"]
    next_at = at + remaining if available < capacity and remaining is not None else None
    full_seconds = 0
    complete = True

    def advance(until):
        nonlocal at, available, next_at, full_seconds, complete
        while next_at is not None and next_at <= until:
            at = max(at, next_at)
            available += 1
            next_at = at + period if available < capacity and period else None
        if available == capacity:
            full_seconds += max(0, min(until, end) - max(at, start))
        elif next_at is None:
            complete = False
        at = until

    for (used_at,) in spends:
        if not at <= used_at <= stop:
            return None
        advance(used_at)
        if available == 0:
            return None
        if available == capacity:
            next_at = used_at + period if period else None
        available -= 1
    advance(stop)
    if not complete or available != current["available"]:
        return None
    # A later countdown or integer progress reading can reveal a changed rate.
    if (
        available < capacity
        and next_at is not None
        and current["remaining_seconds"] is not None
    ):
        tolerance = max(90, (period or 0) * 0.03)
        if abs(next_at - stop - current["remaining_seconds"]) > tolerance:
            return None
    return full_seconds


def query_refresh_statistics(start=None, end=None):
    """Read account-wide refresh history; current readings ignore historical filters."""
    if start is not None:
        start = raw._timestamp(start, "刷新统计起始时间")
    if end is not None:
        end = raw._timestamp(end, "刷新统计结束时间")
    if start is not None and end is not None and start >= end:
        raise ValueError("刷新统计时间范围无效")
    low, high = (
        start if start is not None else 0,
        end if end is not None else float("inf"),
    )
    result = {
        "account_bound": False,
        "latest": None,
        "recovered_count": None,
        "spent_count": None,
        "estimated_full_seconds": None,
        "estimated_missed_refreshes": None,
        "coverage": {
            "observations": 0,
            "recovery_intervals": 0,
            "estimated_intervals": 0,
            "unestimated_intervals": 0,
            "first_observed_at": None,
            "last_observed_at": None,
        },
    }
    with record._conn() as connection:
        connection.execute("BEGIN")
        binding = get_account_binding(connection)
        account = (
            (binding["account_uid"], binding["channel_id"]) if binding else (None, None)
        )
        binding_id = binding["binding_id"] if binding else None
        result["account_bound"] = binding is not None
        result["spent_count"] = connection.execute(
            "SELECT COUNT(*) FROM recruitment_event WHERE kind='refresh_confirmed' "
            "AND link_status='same_run' AND account_uid IS ? AND server IS ? "
            "AND occurred_at>=? AND occurred_at<?",
            (*account, low, high),
        ).fetchone()[0]
        previous = None
        watermark = None
        period = None
        operators = None
        office = None
        latest_cursor = None
        for row in _rows(
            connection,
            f"SELECT {_COLUMNS} FROM recruitment_refresh_observation ORDER BY id",
        ):
            current = _decode(row)
            if (current["account_uid"], current["channel_id"]) != account:
                previous, period, operators, office = None, None, None, None
                watermark = None
                if binding is None:
                    result["latest"] = None
                continue
            at = current["observed_at"]
            clock_reversed = watermark is not None and at < watermark
            watermark = max(watermark, at) if watermark is not None else at
            if clock_reversed:
                previous, period, operators, office = None, None, None, None
            selected = low <= at < high
            coverage = result["coverage"]
            if selected:
                coverage["observations"] += 1
                if coverage["first_observed_at"] is None:
                    coverage["first_observed_at"] = at
                coverage["last_observed_at"] = at
            same_binding = previous is not None and _identity(previous) == _identity(
                current
            )
            if same_binding:
                same_binding = _same_recorded_account(connection, previous, current)
            capacity_changed = (
                same_binding and previous["capacity"] != current["capacity"]
            )
            staffing_changed = current["staffing_changed"] or (
                operators is not None
                and current["operators"] is not None
                and operators != current["operators"]
            )
            fresh_period = _cycle(current)
            rate_changed = (
                period is not None
                and fresh_period is not None
                and abs(period - fresh_period) > max(120, period * 0.05)
            )
            # 上限改变时可以核算净恢复次数，但无法确定何时达到上限。
            reset_estimate = staffing_changed or rate_changed or capacity_changed
            model_disagrees = False
            if same_binding and previous["observed_at"] <= at:
                spend_count = sum(1 for _ in _spends(connection, previous, current))
                recovered = current["available"] - previous["available"] + spend_count
                if selected and recovered >= 0:
                    result["recovered_count"] = (
                        result["recovered_count"] or 0
                    ) + recovered
                    coverage["recovery_intervals"] += 1
                estimate = None
                if recovered >= 0 and not reset_estimate:
                    estimate = _estimate_interval(
                        previous,
                        current,
                        _spends(connection, previous, current),
                        period,
                        low,
                        high,
                    )
                    missing_timer = (
                        previous["available"] < previous["capacity"]
                        and previous["remaining_seconds"] is None
                    )
                    model_disagrees = estimate is None and not missing_timer
                elif recovered < 0:
                    model_disagrees = True
                if max(low, previous["observed_at"]) < min(high, at):
                    if estimate is not None:
                        result["estimated_full_seconds"] = (
                            result["estimated_full_seconds"] or 0
                        ) + estimate
                        coverage["estimated_intervals"] += 1
                        if period:
                            result["estimated_missed_refreshes"] = (
                                result["estimated_missed_refreshes"] or 0
                            ) + estimate / period
                    else:
                        coverage["unestimated_intervals"] += 1
            if not same_binding or reset_estimate:
                period, operators, office = None, None, None
            elif model_disagrees:
                period = None
            if fresh_period is not None:
                period = fresh_period
            if current["operators"] is not None:
                operators = current["operators"]
            if current["source"] == "office":
                office = {
                    key: current[key]
                    for key in (
                        "observed_at",
                        "progress_percent",
                        "remaining_seconds",
                        "operators",
                    )
                }
            if current["binding_id"] == binding_id:
                latest_cursor = current["event_cursor"]
                result["latest"] = {
                    **{
                        key: current[key]
                        for key in (
                            "available",
                            "remaining_seconds",
                            "progress_percent",
                            "observed_at",
                            "source",
                        )
                    },
                    "capacity": current["capacity"],
                    "next_refresh_at": at + current["remaining_seconds"]
                    if current["available"] < current["capacity"]
                    and current["remaining_seconds"] is not None
                    else None,
                    "estimated_cycle_seconds": period,
                    "operators": operators,
                    "office_observation": office,
                }
            previous = None if clock_reversed else current
        if result["latest"] and refresh_spent_after(
            connection, binding_id, latest_cursor
        ):
            result["latest"] = None
    return result
