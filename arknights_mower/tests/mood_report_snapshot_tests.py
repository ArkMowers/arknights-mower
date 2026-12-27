"""A report must not combine observations from opposite sides of a cleanup."""

import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from arknights_mower.solvers import record
from arknights_mower.utils import config
from arknights_mower.utils.config.plan import PlanModel


@pytest.fixture
def report_history(tmp_path, monkeypatch):
    path = tmp_path / "data.db"
    monkeypatch.setattr(
        record, "get_path", lambda key: path if key.endswith(".db") else tmp_path
    )
    monkeypatch.setattr(record, "_tables_created", False)
    monkeypatch.setattr(config, "conf", config.Conf(favorite="夕"))
    monkeypatch.setattr(config, "plan", PlanModel())
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=123456)
    with record._conn() as db, db:
        db.executemany(
            'INSERT INTO agent_action (name, current_room, mood, "current_time") VALUES (?, ?, ?, ?)',
            [
                ("夕", "dormitory_1", 12, str(today - timedelta(days=10))),
                ("夕", "central", 21, str(today)),
            ],
        )
    return path


@pytest.mark.parametrize("remove_all", [False, True])
def test_cleanup_after_history_read_affects_only_next_report(
    report_history, monkeypatch, remove_all
):
    with (
        patch("threading.Thread.start"),
        patch("arknights_mower.utils.network_settings.start_proxy_sync"),
    ):
        from server import app

    client = app.test_client()
    route = "/record/getMoodRatios"
    before = client.get(route)
    assert before.json[0]["workRestData"]["datasets"][0]["data"] == [864000, 0]
    fetch = record._fetchall
    cleared = []
    delete = "DELETE FROM agent_action"
    if not remove_all:
        delete += " WHERE current_room = 'dormitory_1'"

    def fetch_then_clear(sql, *params):
        rows = fetch(sql, *params)
        if sql.lstrip().startswith("SELECT") and not cleared:
            with closing(sqlite3.connect(report_history, timeout=0)) as db, db:
                cleared.append(db.execute(delete).rowcount)
        return rows

    monkeypatch.setattr(record, "_fetchall", fetch_then_clear)
    response = client.get(route)
    assert cleared == [2 if remove_all else 1]
    assert response.status_code == 200
    assert response.data == before.data
    following = client.get(route)
    if remove_all:
        assert following.json == []
    else:
        assert following.json[0]["workRestData"]["datasets"][0]["data"] == [0, 0]


def test_failed_report_read_releases_connection(report_history, monkeypatch):
    connect = record._conn
    denied = []

    @contextmanager
    def restricted():
        with connect() as db:

            def deny_query(action, table, column, *unused):
                if (
                    action == sqlite3.SQLITE_READ
                    and table == "agent_action"
                    and column == "current_room"
                ):
                    denied.append(column)
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            db.set_authorizer(deny_query)
            yield db

    with monkeypatch.context() as scoped:
        scoped.setattr(record, "_conn", restricted)
        with pytest.raises(sqlite3.DatabaseError):
            record.get_mood_ratios()
    assert denied
    with closing(sqlite3.connect(report_history, timeout=0)) as writer, writer:
        writer.execute("BEGIN EXCLUSIVE")
        writer.execute("UPDATE agent_action SET mood = 20")
    assert record.get_mood_ratios()[0]["moodData"]["datasets"][0]["data"][0]["y"] == 20


def test_work_rest_after_bad_history_does_not_reuse_failed_rows(report_history):
    with closing(sqlite3.connect(report_history)) as db, db:
        db.execute(
            'UPDATE agent_action SET "current_time" = ?', ("9999-12-01 00:00:00",)
        )
    with pytest.raises(ValueError):
        record.get_mood_ratios()
    with closing(sqlite3.connect(report_history, timeout=0)) as db, db:
        db.execute("DELETE FROM agent_action")
    assert record.get_work_rest_ratios() == {}


def test_nested_report_uses_its_own_history(report_history, monkeypatch):
    parse = record._mood_timestamp
    nested = []

    def reread(timestamp):
        if not nested:
            nested.append(True)
            with closing(sqlite3.connect(report_history, timeout=0)) as db, db:
                db.execute(
                    "DELETE FROM agent_action WHERE current_room = 'dormitory_1'"
                )
            nested.append(record.get_work_rest_ratios())
            nested.append(record.get_mood_ratios())
        return parse(timestamp)

    monkeypatch.setattr(record, "_mood_timestamp", reread)
    original = record.get_mood_ratios()
    assert original[0]["workRestData"]["datasets"][0]["data"] == [864000, 0]
    assert nested[1]["夕"]["datasets"][0]["data"] == [0, 0]
    assert nested[2][0]["workRestData"] == nested[1]["夕"]


def test_multiple_ungrouped_points_preserve_time_order(report_history):
    with closing(sqlite3.connect(report_history)) as db, db:
        db.execute(
            'INSERT INTO agent_action (name, current_room, mood, "current_time") '
            'SELECT name, current_room, 19, "current_time" FROM agent_action '
            "WHERE current_room = 'central'"
        )
    (complete,) = record.get_mood_ratios()
    (curves,) = record.get_mood_ratios(include_work_rest=False)
    assert complete["moodData"] == curves["moodData"]
    points = complete["moodData"]["datasets"][0]["data"]
    assert [point["y"] for point in points] == [21, 19]


@pytest.mark.parametrize("analyze", [False, True])
def test_same_time_preserves_group_order_and_previous_room(
    report_history, monkeypatch, analyze
):
    # 收藏项多于记录时，统计信息可能让 SQLite 改用表扫描。
    favorites = ["夕", "令", "夕", *(f"干员{i}" for i in range(12))]
    monkeypatch.setattr(config.conf, "favorite", ",".join(favorites))
    day = datetime.now().replace(hour=0, minute=0, second=0, microsecond=123456)
    with closing(sqlite3.connect(report_history)) as db, db:
        db.execute("DELETE FROM agent_action")
        db.executemany(
            'INSERT INTO agent_action (name, current_room, agent_group, mood, "current_time") '
            "VALUES (?, ?, '同组', ?, ?)",
            [
                ("夕", "central", 15, str(day)),
                ("令", "central", 12, str(day)),
                ("令", "dormitory_1", 11, str(day)),
                ("令", "central", 14, str(day + timedelta(seconds=2))),
                ("夕", "central", 13, str(day + timedelta(seconds=3))),
            ],
        )
        if analyze:
            db.execute("ANALYZE")
    (complete,) = record.get_mood_ratios()
    (curves,) = record.get_mood_ratios(include_work_rest=False)
    assert complete["moodData"] == curves["moodData"]
    assert [s["label"] for s in complete["moodData"]["datasets"]] == ["令", "夕"]
    assert complete["workRestData"] == record.get_work_rest_ratios()["令"]
    assert complete["workRestData"]["datasets"][0]["data"] == [2, 0]


def test_report_uses_one_membership_snapshot(report_history, monkeypatch):
    original = record._mood_report_bindings
    seen = []

    def read_bindings():
        seen.append(original())
        return seen[-1]

    monkeypatch.setattr(record, "_mood_report_bindings", read_bindings)
    assert record.get_mood_ratios()
    assert len(seen) == 1
