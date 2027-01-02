"""Read-only mood history queries for custom observation cards.

No schema migration and no database initialization: works with both seven-column
packaged Mower databases and nine-column development databases.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from arknights_mower.data import base_room_list

MAX_OPERATORS = 16
MAX_NAME_LENGTH = 40
# 先把 ?1 的 UTC 时间换成本地日期，再回退七个日历日，避免夏令时切换使起点偏移一天。
MOOD_CURVE_START_SQL = "DATE(?1, 'localtime', '-7 day')"
_ROOMS_SQL = ", ".join("'" + room.replace("'", "''") + "'" for room in base_room_list)
_WORKING_ROOMS_SQL = ", ".join(
    "'" + room.replace("'", "''") + "'"
    for room in base_room_list
    if not room.startswith("dorm")
)

# Both curve queries use alias a; raw observations remain available to scheduling.
FIAMMETTA_CURVE_FILTER = """
    (a.name <> '菲亚梅塔' OR COALESCE(a.mood_event, '') <> '' OR NOT EXISTS (
        SELECT 1 FROM agent_action charge
        WHERE charge.name = '菲亚梅塔'
          AND charge.mood_event = 'fiammetta_charge'
          AND charge.current_time BETWEEN datetime(a.current_time, '-10 minutes')
                                      AND a.current_time
          AND julianday(charge.current_time) > julianday(a.current_time, '-10 minutes')
    ))
"""


def mood_report_time() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def mood_curve_filter(columns):
    """共用曲线过滤；零值展示工作设施换岗、离岗入宿或已确认耗尽。"""
    retained = ["a.mood <> 0"]
    if "mood_event" in columns:
        retained.append("a.mood_event = 'exhausted'")
    if "current_room" in columns:
        source = "a.agent_current_room" if "agent_current_room" in columns else "NULL"
        previous_room = f"""
            CASE WHEN a.mood = 0 AND COALESCE({source}, '') = '' THEN (
                SELECT previous.current_room FROM agent_action previous
                WHERE previous.name = a.name
                  AND previous.current_time <= a.current_time
                  AND (previous.current_time < a.current_time OR previous.rowid < a.rowid)
                ORDER BY previous.current_time DESC, previous.rowid DESC LIMIT 1
            ) ELSE {source} END
        """
        retained.append(
            f"""
            (a.current_room IN ({_ROOMS_SQL})
             AND NULLIF(({previous_room}), a.current_room) IN ({_WORKING_ROOMS_SQL}))
            """
        )
    charging = FIAMMETTA_CURVE_FILTER if "mood_event" in columns else "1"
    return f"({' OR '.join(retained)}) AND {charging}"


def _open_history(database: str | Path):
    file = Path(database)
    if not file.is_file():
        return None
    connection = sqlite3.connect(
        f"{file.resolve().as_uri()}?mode=ro", uri=True, timeout=3
    )
    connection.row_factory = sqlite3.Row
    if "agent_action" not in {
        row["name"]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }:
        connection.close()
        return None
    return connection


def available_mood_operators(database: str | Path) -> list[dict]:
    """Return operators with any recorded mood, without priority or group filters."""
    connection = _open_history(database)
    if connection is None:
        return []
    try:
        rows = connection.execute(
            """
            SELECT name, COUNT(*) AS sample_count, MAX("current_time") AS latest
            FROM agent_action
            WHERE name IS NOT NULL AND TRIM(name) <> ''
              AND mood IS NOT NULL AND "current_time" IS NOT NULL
            GROUP BY name
            ORDER BY latest DESC
            LIMIT 500
            """
        ).fetchall()
        return [
            {
                "name": row["name"],
                "sampleCount": row["sample_count"],
                "lastRecordedAt": row["latest"],
            }
            for row in rows
        ]
    finally:
        connection.close()


def _names(values) -> list[str]:
    if not isinstance(values, list):
        raise ValueError("names must be an array")
    result = []
    for value in values:
        if (
            not isinstance(value, str)
            or not value.strip()
            or len(value.strip()) > MAX_NAME_LENGTH
        ):
            raise ValueError("invalid operator name")
        name = value.strip()
        if name not in result:
            result.append(name)
        if len(result) > MAX_OPERATORS:
            raise ValueError("too many operators")
    return result


def _point(timestamp, mood, related, event):
    try:
        instant = datetime.fromisoformat(timestamp)
        numeric = float(mood)
        if not 0 <= numeric <= 24:
            return None
        # SQLite timestamps are local wall times; emit an offset-aware timestamp
        # without inventing a fixed timezone for non-China deployments.
        when = instant.astimezone() if instant.tzinfo else instant.astimezone()
    except (TypeError, ValueError, OverflowError):
        return None
    point = {"x": when.isoformat(), "y": numeric}
    if related:
        point["relatedOperator"] = related
    if event:
        point["moodEvent"] = event
    return point


def _prepare_selected_history(connection, names, columns):
    """旧库没有索引时，只在本次只读连接的临时表中索引所选干员。"""
    if connection.execute("PRAGMA index_list(agent_action)").fetchone() is not None:
        return

    # 临时表遮蔽同名主表，让曲线、上一间设施和充能窗口共用一次扫描。
    # 保留同一时刻的原始顺序，以及可能影响后续曲线的空心情和较早记录。
    fields = ["rowid AS rowid", "name", '"current_time"', "mood"]
    fields.extend(
        field
        for field in (
            "agent_current_room",
            "current_room",
            "related_operator",
            "mood_event",
        )
        if field in columns
    )
    placeholders = ",".join("?" for _ in names)
    connection.execute(
        f"""
        CREATE TEMP TABLE agent_action AS
        SELECT {", ".join(fields)} FROM main.agent_action
        WHERE name IN ({placeholders}) AND "current_time" IS NOT NULL
        """,
        names,
    )
    connection.execute(
        'CREATE INDEX temp.selected_mood_time ON agent_action(name, "current_time", rowid)'
    )


def selected_mood_series(database: str | Path, names: list[str]) -> list[dict]:
    """按默认报表的七天范围读取自选干员的心情曲线。"""
    names = _names(names)
    if not names:
        return []
    connection = _open_history(database)
    if connection is None:
        return [{"name": name, "data": []} for name in names]
    try:
        # 同批干员共用一个只读快照，避免清理发生在两次查询之间。
        now = mood_report_time()
        connection.execute("BEGIN")
        columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(agent_action)")
        }
        related_column = "related_operator" if "related_operator" in columns else "NULL"
        event_column = "mood_event" if "mood_event" in columns else "NULL"
        _prepare_selected_history(connection, names, columns)
        curve_filter = mood_curve_filter(columns)
        history = {}
        for name in names:
            history[name] = connection.execute(
                f"""
                SELECT "current_time", mood, {related_column} AS related,
                       {event_column} AS event
                FROM agent_action a
                WHERE a.current_time >= {MOOD_CURVE_START_SQL}
                  AND a.name = ? AND a.mood IS NOT NULL
                  AND {curve_filter}
                ORDER BY a.current_time, a.rowid
                """,
                (now, name),
            ).fetchall()
    finally:
        connection.close()

    # 逐点转换前释放读锁。
    result = []
    for name, rows in history.items():
        points = []
        for row in rows:
            point = _point(
                row["current_time"], row["mood"], row["related"], row["event"]
            )
            if point is not None:
                points.append(point)
        result.append({"name": name, "data": points})
    return result
