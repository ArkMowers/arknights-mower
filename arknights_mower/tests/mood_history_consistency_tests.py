"""心情历史清理与自选曲线的事务边界。"""

import json
import sqlite3
from contextlib import closing
from datetime import datetime
from unittest.mock import patch

import pytest

from arknights_mower.solvers import mood_history_query, record

CLEAR = "/record/clear-data"
SERIES = "/record/mood-series"
HEADERS = {"token": "mood-test"}
CUTOFF = datetime(2026, 10, 15, 12, 0, 0, 250000)
MILLIS = round(CUTOFF.timestamp() * 1000)
FRACTIONS = [
    "",
    ".000000",
    ".002",
    ".002000",
    ".1",
    ".249999",
    ".25",
    ".250000",
    ".250001",
]


@pytest.fixture
def history(tmp_path, monkeypatch):
    with (
        patch("threading.Thread.start"),
        patch("arknights_mower.utils.network_settings.start_proxy_sync"),
    ):
        import server

    monkeypatch.setattr(
        mood_history_query, "mood_report_time", lambda: "2026-10-16 00:00:00"
    )
    database = tmp_path / "data.db"
    monkeypatch.setattr(server.app, "token", HEADERS["token"], raising=False)
    monkeypatch.setattr(server, "get_path", lambda _: tmp_path)
    monkeypatch.setattr(
        record, "get_path", lambda key: database if key.endswith(".db") else tmp_path
    )
    monkeypatch.setattr(record, "_tables_created", False)
    with record._conn() as db, db:
        db.executemany(
            'INSERT INTO agent_action (name, mood, "current_time") VALUES (?, ?, ?)',
            [
                ("夕", 12, "2026-10-15 11:59:58.000000"),
                ("令", 18, "2026-10-15 11:59:59.999999"),
            ],
        )
    return server.app.test_client(), database


def clear(client, stamp=MILLIS, headers=HEADERS):
    return client.delete(CLEAR, json={"date_time": stamp}, headers=headers)


def series(client, headers=HEADERS):
    return client.get(
        SERIES, query_string={"names": json.dumps(["夕", "令"])}, headers=headers
    )


def values(client):
    response = series(client)
    assert response.status_code == 200
    return [[point["y"] for point in row["data"]] for row in response.json]


@pytest.mark.parametrize("headers", [{}, {"token": "wrong"}])
def test_protected_history(history, headers):
    client, _ = history
    assert clear(client, headers=headers).status_code == 403
    assert series(client, headers=headers).status_code == 403
    assert values(client) == [[12], [18]]


@pytest.mark.parametrize("stamp", [None, True, "abc", 10**22])
def test_invalid_cutoff_leaves_history_untouched(history, stamp):
    client, _ = history
    assert clear(client, stamp).status_code == 400
    assert values(client) == [[12], [18]]


@pytest.mark.parametrize(
    "second, millis, retained",
    [
        ("2026-10-15 12:00:00", 0, FRACTIONS),
        ("2026-10-15 12:00:00", 250, [".25", ".250000", ".250001"]),
        ("2250-01-01 12:00:00", 2, FRACTIONS[2:]),
    ],
)
def test_cutoff_is_exclusive_for_all_fraction_widths(history, second, millis, retained):
    client, database = history
    stamp = int(datetime.fromisoformat(second).timestamp()) * 1000 + millis
    with closing(sqlite3.connect(database)) as db, db:
        db.executemany(
            'INSERT INTO agent_action ("current_time") VALUES (?)',
            [(second + suffix,) for suffix in FRACTIONS],
        )
    for _ in range(2):
        response = clear(client, stamp)
        assert response.status_code == 200
        assert response.get_data(as_text=True) == "数据已清除"
        with closing(sqlite3.connect(database)) as db:
            remaining = db.execute(
                'SELECT "current_time" FROM agent_action ORDER BY rowid'
            )
            assert [row[0] for row in remaining] == [second + x for x in retained]


@pytest.mark.parametrize("journal, reader", [("delete", True), ("wal", False)])
def test_busy_commit_or_writer_keeps_both_rows_and_allows_retry(
    history, journal, reader
):
    client, database = history
    with closing(sqlite3.connect(database)) as lock:
        assert lock.execute(f"PRAGMA journal_mode={journal}").fetchone()[0] == journal
        # 回滚日志下读锁允许 DELETE 执行，但阻止提交。WAL 下由另一个写事务占用。
        if reader:
            lock.execute("BEGIN")
            lock.execute("SELECT * FROM agent_action").fetchall()
        else:
            lock.execute("BEGIN IMMEDIATE")
        response = clear(client)
        assert response.status_code == 503
        lock.rollback()
        assert lock.execute("PRAGMA journal_mode").fetchone()[0] == journal
    assert values(client) == [[12], [18]]
    assert clear(client).status_code == 200
    assert values(client) == [[], []]


def test_aborted_deletion_rolls_back_and_reports_failure(history):
    client, database = history
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(
            """CREATE TRIGGER interrupt BEFORE DELETE ON agent_action WHEN old.name='令'
               BEGIN SELECT RAISE(ABORT, 'internal test detail'); END"""
        )
    response = clear(client)
    assert response.status_code == 500
    assert "internal test detail" not in response.get_data(as_text=True)
    assert values(client) == [[12], [18]]


def test_conversion_releases_read_lock_and_keeps_complete_batch(history, monkeypatch):
    client, _ = history
    original = mood_history_query._point
    writes = []

    def convert(*args):
        if not writes:
            writes.append(clear(client).status_code)
        return original(*args)

    monkeypatch.setattr(mood_history_query, "_point", convert)
    assert values(client) == [[12], [18]]
    assert writes == [200]
    assert values(client) == [[], []]


def test_wal_cleanup_between_operator_queries_only_affects_next_batch(
    history, monkeypatch
):
    client, database = history
    with closing(sqlite3.connect(database)) as writer:
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
    original = mood_history_query._open_history
    writes = []

    def watched(path):
        db = original(path)

        def before_query(sql):
            if not writes and "FROM agent_action a" in sql and "'令'" in sql:
                writes.append(clear(client).status_code)

        db.set_trace_callback(before_query)
        return db

    monkeypatch.setattr(mood_history_query, "_open_history", watched)
    assert values(client) == [[12], [18]]
    assert writes == [200]
    assert values(client) == [[], []]


def test_clear_skips_absent_history_without_creating_or_migrating(history, monkeypatch):
    client, database = history
    other = database.with_name("empty.db")
    monkeypatch.setattr(record, "get_path", lambda _: other)
    assert clear(client).status_code == 200
    assert not other.exists()

    with closing(sqlite3.connect(other)) as db, db:
        db.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")
    before = other.read_bytes()
    assert clear(client).status_code == 200
    assert other.read_bytes() == before


def test_read_error_releases_snapshot(history, monkeypatch):
    _, database = history
    original = mood_history_query._open_history

    def restricted(path):
        db = original(path)

        def deny_read(action, table, column, *unused):
            if (
                action == sqlite3.SQLITE_READ
                and table == "agent_action"
                and column == "mood"
            ):
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        db.set_authorizer(deny_read)
        return db

    monkeypatch.setattr(mood_history_query, "_open_history", restricted)
    with pytest.raises(sqlite3.DatabaseError):
        mood_history_query.selected_mood_series(database, ["夕", "令"])
    with closing(sqlite3.connect(database, timeout=0)) as db, db:
        db.execute("BEGIN EXCLUSIVE")
        assert db.execute("SELECT COUNT(*) FROM agent_action").fetchone() == (2,)
