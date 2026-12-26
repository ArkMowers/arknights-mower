"""Batch and transaction boundaries for fresh mastery-three snapshots."""

import sqlite3

import pytest

from arknights_mower.utils import mastery_db


@pytest.fixture
def plans(monkeypatch, tmp_path):
    path = tmp_path / "mastery.db"
    monkeypatch.setattr(mastery_db, "_tables_created", set())
    with mastery_db._conn(path) as conn:
        conn.executemany(
            "INSERT INTO mastery_plan(char_id, skill_index, target_level, status) "
            "VALUES (?, ?, ?, ?)",
            [
                ("beta", 1, 3, "training"),
                ("beta", 0, 3, "idle"),
                ("甲'一", 0, 3, "idle"),
                ("甲'一", 1, 3, "arranging"),
                ("甲'一", 0, 3, "failed"),
                ("beta", 1, 2, "waiting_collect"),
                ("beta", 1, 3, "completed"),
            ],
        )
        conn.commit()
    return path


def snapshot(*keys):
    return {
        "characters": [
            {"id": cid, "skills": [{"level": 0}] * index + [{"level": 3}]}
            for cid, index in keys
        ]
    }


def statuses(path):
    with mastery_db._conn(path) as conn:
        return [
            row[0]
            for row in conn.execute("SELECT status FROM mastery_plan ORDER BY id")
        ]


def limit_parameters(monkeypatch, limit):
    updates = []
    connect = mastery_db._db

    def open_limited(path):
        conn = connect(path)
        conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, limit)
        conn.set_trace_callback(
            lambda sql: (
                updates.append(sql) if sql.startswith("UPDATE mastery_plan") else None
            )
        )
        return conn

    monkeypatch.setattr(mastery_db, "_db", open_limited)
    return updates


def test_sync_batches_pairs_and_counts_changed_rows_once(plans, monkeypatch):
    updates = limit_parameters(monkeypatch, 5)
    box = snapshot(("甲'一", 0), ("missing", 2), ("甲'一", 0), ("beta", 1))
    assert mastery_db.complete_synced_mastery_plans(box, plans) == 3
    assert statuses(plans) == [
        "completed",
        "idle",
        "completed",
        "arranging",
        "completed",
        "waiting_collect",
        "completed",
    ]
    assert len(updates) == 2
    assert mastery_db.complete_synced_mastery_plans(box, plans) == 0


def test_sync_invalid_parameter_in_later_batch_rolls_back(plans, monkeypatch):
    before = statuses(plans)
    updates = limit_parameters(monkeypatch, 5)
    box = snapshot(("甲'一", 0), ("missing", 2), ("\ud800", 0))
    with pytest.raises(UnicodeEncodeError):
        mastery_db.complete_synced_mastery_plans(box, plans)
    assert len(updates) == 1
    assert statuses(plans) == before


def test_sync_preserves_key_order_for_existing_triggers(plans):
    with mastery_db._conn(plans) as conn:
        conn.execute("CREATE TABLE audit(plan_id INTEGER)")
        conn.execute(
            "CREATE TRIGGER audit_sync AFTER UPDATE ON mastery_plan "
            "BEGIN INSERT INTO audit VALUES(NEW.id); END"
        )
        conn.commit()
    box = snapshot(("甲'一", 0), ("beta", 1))
    assert mastery_db.complete_synced_mastery_plans(box, plans) == 3
    with mastery_db._conn(plans) as conn:
        assert [
            r[0] for r in conn.execute("SELECT plan_id FROM audit ORDER BY rowid")
        ] == [3, 5, 1]
