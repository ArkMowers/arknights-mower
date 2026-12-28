"""Offline coverage for legacy custom curves and monthly work/rest reports."""

import json
import sqlite3
import time
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from arknights_mower.solvers import mood_history_query, record
from arknights_mower.utils import config
from arknights_mower.utils.config.plan import PlanModel


def test_selected_and_default_curves_keep_the_same_full_week(income_db, monkeypatch):
    now = datetime(2026, 9, 24, 12, tzinfo=timezone.utc)
    start = datetime.combine(
        now.astimezone().date() - timedelta(days=7), datetime.min.time()
    )
    assert_full_week(income_db, monkeypatch, now.strftime("%Y-%m-%d %H:%M:%S"), start)


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="需要操作系统支持时区切换")
@pytest.mark.parametrize(
    "utc_now, start",
    [
        ("2026-03-15 04:30:00", datetime(2026, 3, 8)),
        ("2026-11-07 04:30:00", datetime(2026, 10, 30)),
    ],
)
def test_curves_start_at_local_midnight_across_dst(
    income_db, monkeypatch, utc_now, start
):
    try:
        with monkeypatch.context() as environment:
            environment.setenv("TZ", "America/New_York")
            time.tzset()
            assert_full_week(income_db, monkeypatch, utc_now, start)
    finally:
        time.tzset()


def assert_full_week(income_db, monkeypatch, utc_now, start):
    monkeypatch.setattr(mood_history_query, "mood_report_time", lambda: utc_now)
    monkeypatch.setattr(config, "conf", config.Conf(favorite="夕,令"))
    monkeypatch.setattr(config, "plan", PlanModel())
    with closing(sqlite3.connect(income_db)) as db, db:
        before = start - timedelta(microseconds=1)
        rows = [("夕", 23, before), ("夕", 22, start), ("令", 21, start)]
        rows.extend(("令", 20, start + timedelta(minutes=i)) for i in range(1, 601))
        db.executemany(
            'INSERT INTO agent_action (name, mood, "current_time", current_room) '
            "VALUES (?, ?, ?, 'central')",
            [
                (name, mood, stamp.isoformat(" ", timespec="microseconds"))
                for name, mood, stamp in rows
            ],
        )

    expected = {"夕": [22], "令": [21] + [20] * 600}
    selected = mood_history_query.selected_mood_series(income_db, ["夕", "令"])
    assert {
        series["name"]: [point["y"] for point in series["data"]] for series in selected
    } == expected
    for include_work_rest in (False, True):
        default = record.get_mood_ratios(include_work_rest=include_work_rest)
        assert {
            dataset["label"]: [point["y"] for point in dataset["data"]]
            for group in default
            for dataset in group["moodData"]["datasets"]
        } == expected


@pytest.mark.parametrize("indexed", [False, True])
def test_selected_series_keeps_prior_rows_and_charge_window(
    tmp_path, monkeypatch, indexed
):
    with (
        patch("threading.Thread.start"),
        patch("arknights_mower.utils.network_settings.start_proxy_sync"),
    ):
        import server

    monkeypatch.setattr(
        mood_history_query, "mood_report_time", lambda: "2026-09-25 00:00:00"
    )
    database = tmp_path / "data.db"
    monkeypatch.setattr(server, "get_path", lambda _: tmp_path)
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(
            "CREATE TABLE agent_action (name TEXT, agent_current_room TEXT, "
            "current_room TEXT, is_high INTEGER, agent_group TEXT, mood REAL, "
            "current_time TEXT, related_operator TEXT, mood_event TEXT)"
        )
        if indexed:
            db.execute(
                'CREATE INDEX agent_action_name_time ON agent_action(name, "current_time")'
            )
        timestamp = "2026-09-24 15:00:00.000000"
        sql = (
            "INSERT INTO agent_action (rowid, name, current_room, mood, "
            '"current_time", related_operator, mood_event) VALUES (?, ?, ?, ?, ?, ?, ?)'
        )
        # 同一时刻按原始 rowid 查上一间设施，空心情记录也能提供来源。
        db.executemany(
            sql,
            [
                (90, "夕", "dormitory_1", 0, timestamp, None, None),
                (10, "夕", "central", None, timestamp, None, None),
                (35, "其他", "dormitory_2", 5, timestamp, None, None),
                (95, "夕", "dormitory_1", 7, timestamp, None, None),
                (96, "菲亚梅塔", "dormitory_1", 7, timestamp, "夕", "fiammetta_charge"),
                (
                    97,
                    "菲亚梅塔",
                    "dormitory_1",
                    9,
                    "2026-09-24 15:10:00.000000",
                    None,
                    None,
                ),
            ],
        )
        db.executemany(
            sql,
            (
                (
                    100 + i,
                    "菲亚梅塔",
                    "dormitory_1",
                    8,
                    "2026-09-24 15:09:59.000000",
                    None,
                    None,
                )
                for i in range(601)
            ),
        )

    before = database.read_bytes()
    statements = []
    open_history = mood_history_query._open_history

    def trace(path):
        connection = open_history(path)
        connection.set_trace_callback(statements.append)
        return connection

    monkeypatch.setattr(mood_history_query, "_open_history", trace)
    client = server.app.test_client()
    names = [" 菲亚梅塔 ", "夕", "夕", "无记录"]
    response = client.get(
        "/record/mood-series", query_string={"names": json.dumps(names)}
    )
    assert response.status_code == 200
    data = response.json
    assert [series["name"] for series in data] == ["菲亚梅塔", "夕", "无记录"]
    assert [[p["y"] for p in s["data"]] for s in data] == [[7, 9], [0, 7], []]
    assert data[0]["data"][0]["relatedOperator"] == "夕"
    assert data[0]["data"][0]["moodEvent"] == "fiammetta_charge"
    assert any("CREATE TEMP TABLE" in sql for sql in statements) == (not indexed)
    assert database.read_bytes() == before
    assert client.get("/record/mood-series?names=42").status_code == 400
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("UPDATE agent_action SET mood = 8 WHERE rowid = 95")
    assert (
        mood_history_query.selected_mood_series(database, ["夕"])[0]["data"][-1]["y"]
        == 8
    )


@pytest.fixture
def report(income_db, monkeypatch):
    monkeypatch.setattr(config, "conf", config.Conf(favorite="夕,令"))
    monkeypatch.setattr(config, "plan", PlanModel())
    day = date.today().isoformat()

    def insert(rows):
        with closing(sqlite3.connect(income_db)) as db, db:
            db.executemany(
                'INSERT INTO agent_action (name, current_room, mood, "current_time") '
                "VALUES (?, ?, 12, ?)",
                [(name, room, f"{day} {stamp}") for name, room, stamp in rows],
            )

    return insert


def test_monthly_durations_use_previous_room_per_operator(report):
    report(
        [
            ("夕", "central", "10:00:00.1"),
            ("令", "dormitory_1", "10:00:00.250000"),
            ("夕", "dormitory_1", "10:00:00.750000"),
            ("令", "central", "10:00:01.250001"),
            ("夕", "central", "10:00:02.000001"),
            ("令", "dormitory_1", "10:00:01.250001"),
            ("令", "central", "10:00:02.250001"),
        ]
    )
    results = {g["groupName"]: g for g in record.get_mood_ratios()}
    assert results["夕"]["workRestData"]["datasets"][0]["data"] == [1.250001, 0.65]
    assert results["令"]["workRestData"]["datasets"][0]["data"] == [2.000001, 0]
    assert results["夕"]["moodData"]["labels"][0].endswith("T10:00:00.100000+08:00")


@pytest.mark.parametrize(
    "invalid",
    ["10:00:00", "10:00:00.1234567", "10:00:00.123456+00:00", "25:00:00.123456"],
)
def test_invalid_local_timestamps_are_still_rejected(report, invalid):
    report([("夕", "central", invalid)])
    with pytest.raises(ValueError):
        record.get_work_rest_ratios()
    with pytest.raises(ValueError):
        record.get_mood_ratios(include_work_rest=False)
