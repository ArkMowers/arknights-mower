"""Estimate recruitment certificates separately from observed potential changes."""

from collections import Counter, deque

from arknights_mower.data import recruit_agent
from arknights_mower.solvers import record
from arknights_mower.utils import recruitment_record as raw
from arknights_mower.utils import recruitment_snapshot as snapshots

MAX_OPERATORS = 2000
DETAIL_LIMIT = 50
SOURCES = [
    "https://customer-service.hypergryph.com/app/arknights/question/ART176758379983781242612247",
    "https://ak.hypergryph.com/news/2023033352",
    "https://prts.wiki/w/%E9%87%87%E8%B4%AD%E4%B8%AD%E5%BF%83#%E5%87%AD%E8%AF%81%E7%9A%84%E8%8E%B7%E5%8F%96%E6%96%B9%E5%BC%8F",
    "https://raw.githubusercontent.com/Kengxxiao/ArknightsGameData/master/zh_CN/gamedata/excel/gacha_table.json",
]


def _interval(value=0, maximum=None):
    return {"min": value, "max": value if maximum is None else maximum}


def _certificate_range(stars, prior):
    if type(stars) is not int or not 1 <= stars <= 6:
        raise ValueError("公招出货星级无效")
    if stars <= 4:
        green = (1, 1, 5, 30)[stars - 1]
        return (
            (_interval(green), _interval())
            if prior
            else (_interval(0, green), _interval(0, 1))
        )
    low, high = (5, 8) if stars == 5 else (10, 15)
    return _interval(), _interval(high if prior >= 6 else low if prior else 1, high)


def _selected(at, number, start, end, slot):
    return (
        (start is None or at >= start)
        and (end is None or at < end)
        and (slot is None or number == slot)
    )


def _rows(connection, sql, parameters=()):
    cursor = connection.execute(sql, parameters)
    while batch := cursor.fetchmany(200):
        yield from batch


def _empty():
    return {
        "account_bound": False,
        "coverage": {
            "snapshots": 0,
            "first_snapshot_at": None,
            "last_snapshot_at": None,
            "results": 0,
            "unattributed_results": 0,
            "results_with_baseline": 0,
            "exact_certificate_results": 0,
            "uncertain_certificate_results": 0,
            "unknown_potential_intervals": 0,
            "potential_intervals": 0,
            "details_truncated": False,
            "operators_truncated": False,
        },
        "certificates": {
            "green": _interval(None),
            "yellow": _interval(None),
            "token_value": {
                "green": 0,
                "yellow": 0,
                "eligible_results": 0,
                "unknown_results": 0,
            },
            "exchange_green": None,
            "exchange_yellow": None,
        },
        "potential": {
            "observed_increase": 0,
            "new_operators": 0,
            "estimated_recruitment_increase": 0,
            "estimated_robot_recruitment_increase": 0,
            "operators": [],
        },
        "details": [],
        "sources": SOURCES.copy(),
    }


def _frozen_baseline(connection, event, identity):
    snapshot_id = event["payload"].get("potential_snapshot_id")
    if not isinstance(snapshot_id, str):
        return None
    row = connection.execute(
        f"SELECT {snapshots._COLUMNS} FROM recruitment_potential_snapshot "
        "WHERE snapshot_id=? AND account_uid=? AND channel_id=? "
        "AND observed_at<=? AND recorded_at<=? AND (source_at IS NULL OR source_at<=?)",
        (snapshot_id, *identity, *([event["occurred_at"]] * 3)),
    ).fetchone()
    if not row:
        return None
    baseline = snapshots._decode(row)
    effective = baseline["source_at"]
    effective = baseline["observed_at"] if effective is None else effective
    conflicts = connection.execute(
        "SELECT 1 FROM recruitment_potential_snapshot WHERE account_uid=? AND channel_id=? "
        "AND COALESCE(source_at,observed_at)=? AND observed_at<=? AND recorded_at<=? "
        "AND roster_json<>? LIMIT 1",
        (
            *identity,
            effective,
            event["occurred_at"],
            event["occurred_at"],
            row[-2],
        ),
    ).fetchone()
    return None if conflicts else baseline


def _result_rewards(connection, identity, result, start, end, slot):
    counts = Counter()
    latest_at = {}
    selected_counts = Counter()
    details = deque(maxlen=DETAIL_LIMIT)
    certificates, coverage = result["certificates"], result["coverage"]
    certificates["green"], certificates["yellow"] = _interval(), _interval()
    for row in _rows(
        connection,
        f"SELECT {raw._COLUMNS} FROM recruitment_event WHERE kind='result_observed' "
        "AND account_uid=? AND server=? ORDER BY id",
        identity,
    ):
        event = raw._decode_event(row)
        payload = event["payload"]
        if payload.get("account_provenance") != "user_bound":
            continue
        cid = payload.get("char_id")
        prior = counts[cid]
        at = event["occurred_at"]
        if latest_at.get(cid, at) > at:
            prior = connection.execute(
                "SELECT COUNT(*) FROM recruitment_event WHERE kind='result_observed' "
                "AND account_uid=? AND server=? AND id<? AND occurred_at<=? "
                "AND json_extract(payload_json,'$.account_provenance')='user_bound' "
                "AND json_extract(payload_json,'$.char_id')=?",
                (*identity, event["id"], at, cid),
            ).fetchone()[0]
        if cid not in counts and len(counts) >= MAX_OPERATORS:
            raise ValueError("公招收益干员数量超出上限")
        counts[cid] += 1
        latest_at[cid] = max(latest_at.get(cid, at), at)
        if not _selected(at, event["slot"], start, end, slot):
            continue
        selected_counts[cid] += 1
        stars = payload.get("stars")
        green, yellow = _certificate_range(stars, prior)
        for kind, values in (("green", green), ("yellow", yellow)):
            for bound in ("min", "max"):
                certificates[kind][bound] += values[bound]
        exact = all(value["min"] == value["max"] for value in (green, yellow))
        coverage["results"] += 1
        coverage["exact_certificate_results"] += int(exact)
        coverage["uncertain_certificate_results"] += int(not exact)
        baseline = _frozen_baseline(connection, event, identity)
        coverage["results_with_baseline"] += int(baseline is not None)
        rank = baseline["roster"].get(cid) if baseline else None
        token_green = token_yellow = None
        if rank == 5:
            token_green = (1, 1, 5, 0, 0, 0)[stars - 1]
            token_yellow = (0, 0, 0, 1, 5, 10)[stars - 1]
            certificates["token_value"]["green"] += token_green
            certificates["token_value"]["yellow"] += token_yellow
            certificates["token_value"]["eligible_results"] += 1
        else:
            certificates["token_value"]["unknown_results"] += 1
        details.append(
            {
                "event_id": event["event_id"],
                "occurred_at": at,
                "slot": event["slot"],
                "char_id": cid,
                "name": payload.get("name", cid),
                "stars": stars,
                "potential_snapshot_id": baseline["snapshot_id"] if baseline else None,
                "before_potential": rank + 1 if type(rank) is int else None,
                "standard_acquisitions_before_min": prior,
                "green": green,
                "yellow": yellow,
                "token_green": token_green,
                "token_yellow": token_yellow,
            }
        )
    result["details"] = list(reversed(details))
    coverage["details_truncated"] = coverage["results"] > DETAIL_LIMIT
    return selected_counts


def _snapshot_groups(connection, identity, end):
    # A newly arrived older source must not manufacture a previously unseen step.
    sql = (
        f"SELECT {','.join('s.' + key for key in snapshots._COLUMNS.split(','))},"
        "EXISTS(SELECT 1 FROM recruitment_potential_snapshot prior WHERE prior.account_uid=s.account_uid "
        "AND prior.channel_id=s.channel_id AND prior.id<s.id "
        "AND COALESCE(prior.source_at,prior.observed_at)>COALESCE(s.source_at,s.observed_at)) "
        "FROM recruitment_potential_snapshot s WHERE s.account_uid=? AND s.channel_id=? "
    )
    parameters = list(identity)
    if end is not None:
        sql += "AND COALESCE(s.source_at,s.observed_at)<? "
        parameters.append(end)
    sql += "ORDER BY COALESCE(s.source_at,s.observed_at),s.observed_at,s.id"
    group = None
    for row in _rows(connection, sql, parameters):
        snapshot = snapshots._decode(row[:-1])
        at = snapshot["source_at"]
        at = snapshot["observed_at"] if at is None else at
        snapshot["effective_at"] = at
        if group is None or group["effective_at"] != at:
            if group is not None:
                yield group
            group = {**snapshot, "conflict": False, "on_time": not row[-1]}
        else:
            group["conflict"] |= snapshot["roster"] != group["roster"]
            group["on_time"] |= not row[-1]
    if group is not None:
        yield group


def _interval_recruits(connection, identity, low, high, slot, start, end):
    sql = (
        "SELECT json_extract(payload_json,'$.char_id'),COUNT(*) FROM recruitment_event "
        "WHERE kind='result_observed' AND account_uid=? AND server=? "
        "AND json_extract(payload_json,'$.account_provenance')='user_bound' "
        "AND occurred_at>? AND occurred_at<=? "
    )
    parameters = [*identity, low, high]
    if start is not None:
        sql += "AND occurred_at>=? "
        parameters.append(start)
    if end is not None:
        sql += "AND occurred_at<? "
        parameters.append(end)
    if slot is not None:
        sql += "AND slot=? "
        parameters.append(slot)
    rows = _rows(
        connection, sql + "GROUP BY json_extract(payload_json,'$.char_id')", parameters
    )
    result = {}
    for cid, count in rows:
        if len(result) >= MAX_OPERATORS:
            raise ValueError("公招收益干员数量超出上限")
        result[cid] = count
    return result


def _potential_changes(connection, identity, result, start, end, slot, result_counts):
    coverage, potential = result["coverage"], result["potential"]
    operators = {}
    known_owned = set()
    highest_rank = {}
    previous = None
    from arknights_mower.utils.mastery_recommendation import get_skill_data

    metadata = get_skill_data().get("characters", {})

    def remember(roster):
        for cid, rank in roster.items():
            if cid not in known_owned and len(known_owned) >= MAX_OPERATORS:
                raise ValueError("潜能变化干员数量超出上限")
            known_owned.add(cid)
            if type(rank) is int:
                highest_rank[cid] = max(highest_rank.get(cid, rank), rank)

    def operator(cid, before, after, before_owned, after_owned):
        if cid not in operators:
            if len(operators) >= MAX_OPERATORS:
                raise ValueError("潜能变化干员数量超出上限")
            definition = recruit_agent.get(cid, {})
            operators[cid] = {
                "char_id": cid,
                "name": definition.get("name")
                or metadata.get(cid, {}).get("name", cid),
                "is_robot": "支援机械" in definition.get("tags", []),
                "first_potential": before,
                "last_potential": after,
                "first_owned": before_owned,
                "last_owned": after_owned,
                "observed_increase": 0,
                "newly_owned": False,
                "recruitment_results": 0,
                "estimated_recruitment_increase": 0,
                "unknown_intervals": 0,
            }
        row = operators[cid]
        row["last_potential"] = after
        row["last_owned"] = after_owned
        return row

    for current in _snapshot_groups(connection, identity, end):
        at = current["effective_at"]
        selected = start is None or at >= start
        if selected:
            coverage["snapshots"] += 1
            if coverage["first_snapshot_at"] is None:
                coverage["first_snapshot_at"] = at
            coverage["last_snapshot_at"] = at
        invalid = current["conflict"] or not current["on_time"]
        if previous and current["observed_at"] < previous["observed_at"]:
            invalid = True
        if invalid:
            coverage["unknown_potential_intervals"] += int(selected)
            previous = None
            continue
        if not selected:
            remember(current["roster"])
            previous = current
            continue
        if previous is None:
            for cid, rank in current["roster"].items():
                value = rank + 1 if type(rank) is int else None
                operator(cid, value, value, True, True)
            remember(current["roster"])
            previous = current
            continue
        coverage["potential_intervals"] += 1
        counts = _interval_recruits(
            connection, identity, previous["effective_at"], at, slot, start, end
        )
        interval_unknown = False
        for cid in previous["roster"].keys() | current["roster"].keys():
            before_owned, after_owned = (
                cid in previous["roster"],
                cid in current["roster"],
            )
            before_rank, after_rank = (
                previous["roster"].get(cid),
                current["roster"].get(cid),
            )
            before = before_rank + 1 if type(before_rank) is int else None
            after = after_rank + 1 if type(after_rank) is int else None
            row = operator(cid, before, after, before_owned, after_owned)
            invalid_character = (
                not after_owned
                or after is None
                or (before_owned and before is None)
                or (not before_owned and cid in known_owned)
                or (
                    cid in highest_rank
                    and (
                        (type(before_rank) is int and before_rank < highest_rank[cid])
                        or (type(after_rank) is int and after_rank < highest_rank[cid])
                    )
                )
            )
            if invalid_character:
                row["unknown_intervals"] += 1
                interval_unknown = True
                continue
            if not before_owned:
                row["newly_owned"] = True
                potential["new_operators"] += 1
                increase = after - 1
            elif after < before:
                row["unknown_intervals"] += 1
                interval_unknown = True
                continue
            else:
                increase = after - before
            estimate = min(increase, counts.get(cid, 0))
            row["observed_increase"] += increase
            row["estimated_recruitment_increase"] += estimate
            potential["observed_increase"] += increase
            potential["estimated_recruitment_increase"] += estimate
            potential["estimated_robot_recruitment_increase"] += (
                estimate if row["is_robot"] else 0
            )
        coverage["unknown_potential_intervals"] += int(interval_unknown)
        remember(current["roster"])
        previous = current
    for cid, count in result_counts.items():
        if cid not in operators:
            operator(cid, None, None, None, None)
        operators[cid]["recruitment_results"] = count
    potential["operators"] = sorted(
        operators.values(),
        key=lambda row: (
            -row["observed_increase"],
            -row["recruitment_results"],
            row["char_id"],
        ),
    )


def query_rewards(start=None, end=None, slot=None):
    """Read explicitly associated results and snapshots; never infer a game account."""
    if start is not None:
        start = raw._timestamp(start, "公招收益起始时间")
    if end is not None:
        end = raw._timestamp(end, "公招收益结束时间")
    if start is not None and end is not None and start >= end:
        raise ValueError("公招收益时间范围无效")
    if slot is not None:
        raw._integer(slot, 1, 4, "公招位")
    result = _empty()
    with record._conn() as connection:
        connection.execute("BEGIN")
        clauses = [
            "kind='result_observed'",
            "(account_uid IS NULL OR server IS NULL OR "
            "COALESCE(json_extract(payload_json,'$.account_provenance'),'')<>'user_bound')",
        ]
        parameters = []
        for name, op, value in (
            ("occurred_at", ">=", start),
            ("occurred_at", "<", end),
            ("slot", "=", slot),
        ):
            if value is not None:
                clauses.append(f"{name}{op}?")
                parameters.append(value)
        result["coverage"]["unattributed_results"] = connection.execute(
            f"SELECT COUNT(*) FROM recruitment_event WHERE {' AND '.join(clauses)}",
            parameters,
        ).fetchone()[0]
        binding = snapshots.get_account_binding(connection)
        if binding is None:
            return result
        result["account_bound"] = True
        identity = (binding["account_uid"], binding["channel_id"])
        result_counts = _result_rewards(connection, identity, result, start, end, slot)
        _potential_changes(
            connection, identity, result, start, end, slot, result_counts
        )
    return result
