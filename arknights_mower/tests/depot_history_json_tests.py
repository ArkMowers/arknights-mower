import csv
from unittest.mock import patch

import pytest

import server
from arknights_mower.utils import config, depot


@pytest.fixture
def history(tmp_path, monkeypatch):
    monkeypatch.setattr(
        depot, "get_path", lambda key: tmp_path / key.rsplit("/", 1)[-1]
    )
    monkeypatch.setattr(depot, "_快照行缓存", {})
    monkeypatch.setattr(config.conf, "depot_history_limit", 10)
    monkeypatch.setattr(server.app, "token", "test-history", raising=False)

    def write(filename, rows):
        with (tmp_path / filename).open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["Timestamp", "Data", "json"])
            writer.writerows(rows)

    return write


def test_history_route_preserves_legacy_numbers_and_unicode(history):
    history(
        "depotresult.csv",
        [
            (
                10,
                '{"龙门币":1,"龙门币":18446744073709551617,"赤金":-9223372036854775809}',
            ),
            (20, '{"糖":NaN,"异铁":Infinity,"赤金":-Infinity,"保留":"13"}'),
            (30, '{"糖":1.75,"赤金":-2.9,"过大":1e999}'),
            (40, r'{"材料🍬":1,"\u7cd6":2,"糖":3,"旧值":true,"未知":null}'),
            (50, r'{"\ud800":7,"坏值":"?"}'),
            (60, '{"正常":2,"嵌套":[1],"字典":{"a":1}}'),
            (70, '{"坏行":'),
        ],
    )

    with server.app.test_client().get(
        "/depot/history?limit=6", headers={"token": "test-history"}
    ) as response:
        assert response.status_code == 200
        snapshots = response.get_json()["snapshots"]

    assert snapshots == [
        {
            "at": 10,
            "items": {"龙门币": 18446744073709551617, "赤金": -9223372036854775809},
        },
        {"at": 20, "items": {"保留": 13}},
        {"at": 30, "items": {"糖": 1, "赤金": -2}},
        {"at": 40, "items": {"材料🍬": 1, "糖": 3, "旧值": 1}},
        {"at": 50, "items": {"\ud800": 7}},
        {"at": 60, "items": {"正常": 2}},
    ]
    assert type(snapshots[3]["items"]["旧值"]) is int


def test_history_keeps_merge_order_and_returns_independent_items(history):
    history(
        "depotresult.csv",
        [
            (20, '{"赤金":1,"糖":2,"龙门币":3}'),
            (10, '{"糖":null,"异铁":4}'),
            (20, '{"赤金":5,"赤金":6}'),
        ],
    )
    history(
        "depotmerged.csv",
        [
            (20, '{"糖":null,"异铁":7,"龙门币":8}', '{"完整":true}'),
            (20, '{"龙门币":9}'),
        ],
    )

    older, newer = depot.读取仓库历史()
    assert older == {"at": 10, "items": {"异铁": 4}}
    assert newer["complete"] is True
    assert list(newer["items"].items())[:4] == [
        ("赤金", 6),
        ("糖", None),
        ("龙门币", 9),
        ("异铁", 7),
    ]
    newer["items"].clear()
    assert depot.读取仓库历史(limit=1)[0]["items"]["赤金"] == 6


def test_history_decodes_each_selected_row_once_for_decimal_counts(history):
    old = '{"赤金":1}'
    decimal = '{"龙门币":12500.75,"糖":"13"}'
    current = '{"Miss.Christine的信物":2}'
    history("depotresult.csv", [(10, old), (20, decimal), (30, current)])

    with (
        patch.object(depot.orjson, "loads", wraps=depot.orjson.loads) as fast,
        patch.object(depot.json, "loads", wraps=depot.json.loads) as standard,
    ):
        snapshots = depot.读取仓库历史(limit=2)

    assert snapshots == [
        {"at": 20, "items": {"龙门币": 12500, "糖": 13}},
        {"at": 30, "items": {"Miss.Christine的信物": 2}},
    ]
    fast.assert_called_once_with(current.encode("utf-8"))
    standard.assert_called_once_with(decimal)
