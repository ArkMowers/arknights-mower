"""Read recruitment supplies from the existing warehouse stock without mutation."""

import sqlite3
from contextlib import contextmanager
from unittest.mock import Mock

import pytest
from flask import Flask

from arknights_mower.solvers import record
from arknights_mower.utils.recruitment_statistics import (
    _current_inventory,
    query_statistics,
)
from arknights_mower.views import recruitment


def save_stock(counts, timestamps=None):
    with record._conn() as connection:
        connection.executemany(
            "INSERT INTO inventory(item_name,count) VALUES (?,?)", counts.items()
        )
        connection.executemany(
            "INSERT INTO workshop_inventory_updates(item_name,observed_at) VALUES (?,?)",
            (timestamps or {}).items(),
        )
        connection.commit()


def test_known_warehouse_counts_keep_real_zero_and_per_item_observation(income_db):
    save_stock(
        {"高级凭证": 230, "资质凭证": 0, "招聘许可": 61, "龙门币": 999999},
        {"高级凭证": 1793102400, "资质凭证": 1793102500},
    )
    assert _current_inventory() == {
        "account_known": False,
        "items": [
            {
                "name": "高级凭证",
                "item_id": "4004",
                "count": 230,
                "observed_at": 1793102400,
                "source": "warehouse",
            },
            {
                "name": "资质凭证",
                "item_id": "4005",
                "count": 0,
                "observed_at": 1793102500,
                "source": "warehouse",
            },
            {
                "name": "招聘许可",
                "item_id": "7001",
                "count": 61,
                "observed_at": None,
                "source": "warehouse",
            },
        ],
    }


def test_missing_items_remain_unknown_instead_of_becoming_zero(income_db):
    save_stock({"招聘许可": 0})
    result = _current_inventory()
    assert [item["count"] for item in result["items"]] == [None, None, 0]
    assert [item["source"] for item in result["items"]] == [None, None, "warehouse"]
    assert all(item["observed_at"] is None for item in result["items"])
    assert result["account_known"] is False


@pytest.mark.parametrize("count", [-1, 1.5, "invalid", None, float("inf")])
def test_invalid_warehouse_count_is_unknown(income_db, count):
    save_stock({"高级凭证": count}, {"高级凭证": 1793102400})
    item = _current_inventory()["items"][0]
    assert item["count"] is None
    assert item["source"] is None
    assert item["observed_at"] is None


@pytest.mark.parametrize("timestamp", [0, -1, "invalid", float("inf"), 253402300800])
def test_invalid_timestamp_does_not_replace_known_count_or_use_query_time(
    income_db, timestamp
):
    save_stock({"高级凭证": 100}, {"高级凭证": timestamp})
    item = _current_inventory()["items"][0]
    assert item["count"] == 100
    assert item["source"] == "warehouse"
    assert item["observed_at"] is None


def test_history_date_and_slot_do_not_filter_current_warehouse_stock(income_db):
    save_stock({"高级凭证": 100, "资质凭证": 200, "招聘许可": 30})
    complete = query_statistics()
    selected = query_statistics(start=1000, end=2000, slot=4)
    assert selected["inventory"] == complete["inventory"]
    assert selected["inventory"]["items"][0]["count"] == 100
    assert selected["rewards"]["certificates"]["yellow"]["min"] is None
    assert selected["rewards"]["coverage"]["results"] == 0


def test_reader_does_not_reconcile_inventory_create_files_or_request_a_scan(
    income_db, monkeypatch
):
    from arknights_mower.utils import depot

    save_stock({"高级凭证": 7, "资质凭证": 8, "招聘许可": 9})
    reconcile = Mock(side_effect=AssertionError("Read triggered reconciliation"))
    monkeypatch.setattr(depot, "读取仓库", reconcile)
    monkeypatch.setattr(depot, "save_inventory_counts", reconcile)
    monkeypatch.setattr(depot, "创建json", reconcile)
    monkeypatch.setattr(depot, "创建csv", reconcile)
    writes = {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE}
    statements = []

    @contextmanager
    def read_only():
        with sqlite3.connect(income_db) as connection:
            connection.set_authorizer(
                lambda action, *_: (
                    sqlite3.SQLITE_DENY if action in writes else sqlite3.SQLITE_OK
                )
            )
            connection.set_trace_callback(statements.append)
            yield connection

    monkeypatch.setattr(record, "_conn", read_only)
    assert [item["count"] for item in _current_inventory()["items"]] == [7, 8, 9]
    assert len(statements) == 1
    assert "WHERE i.item_name IN" in statements[0]
    reconcile.assert_not_called()


@pytest.mark.parametrize("method", ["get", "head"])
@pytest.mark.parametrize("token", [None, "invalid"])
def test_statistics_credentials_precede_warehouse_reads(monkeypatch, method, token):
    reader = Mock(side_effect=AssertionError("Unauthenticated inventory access"))
    monkeypatch.setattr(record, "_conn", reader)
    app = Flask(__name__)
    app.token = "inventory-route"
    app.register_blueprint(recruitment.recruitment_bp)
    response = getattr(app.test_client(), method)(
        "/recruitment/statistics?slot=invalid",
        headers={"token": token} if token else {},
    )
    assert response.status_code == 403
    assert response.headers["Cache-Control"] == "no-store"
    reader.assert_not_called()


@pytest.mark.parametrize("method", ["get", "head"])
def test_authorized_statistics_reads_warehouse_without_account_assignment(
    income_db, method
):
    save_stock({"高级凭证": 6, "资质凭证": 0, "招聘许可": 14})
    app = Flask(__name__)
    app.token = "inventory-route"
    app.register_blueprint(recruitment.recruitment_bp)
    response = getattr(app.test_client(), method)(
        "/recruitment/statistics", headers={"token": "inventory-route"}
    )
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    if method == "get":
        assert response.json["inventory"]["account_known"] is False
        assert [item["count"] for item in response.json["inventory"]["items"]] == [
            6,
            0,
            14,
        ]
    else:
        assert response.data == b""
