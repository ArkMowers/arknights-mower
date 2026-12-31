"""Current Skland potential stays separate from recorded recruitment history."""

import json
import os
from unittest.mock import Mock

import pytest
from flask import Flask

from arknights_mower.data import recruit_agent
from arknights_mower.utils import mastery_recommendation
from arknights_mower.utils.recruitment_statistics import query_statistics
from arknights_mower.views import recruitment

ROBOT_IDS = sorted(
    cid for cid, char in recruit_agent.items() if "支援机械" in char.get("tags", [])
)


def snapshot(ranks=(0, 5)):
    return {
        "code": 0,
        "timestamp": "1793102400",
        "_mower_player": {
            "uid": "fake-game-uid",
            "nickName": "private nickname",
            "channelMasterId": "1",
        },
        "data": {
            "characters": [
                {
                    "id": cid,
                    "potentialRank": rank,
                    "level": 1,
                    "evolvePhase": 0,
                }
                for cid, rank in zip(ROBOT_IDS, ranks)
            ]
        },
    }


def read_potential(income_db, monkeypatch, value):
    monkeypatch.setattr(mastery_recommendation, "get_cultivate_snapshot", lambda: value)
    return query_statistics()["current_potential"]


def test_current_potential_reads_zero_based_ranks_and_retains_missing_ownership(
    income_db,
    monkeypatch,
):
    result = read_potential(income_db, monkeypatch, snapshot())

    assert result["source"] == "skland"
    assert result["available"] is True
    assert result["observed_at"] == 1793102400
    assert result["account_known"] is True
    assert result["owned"] == 2
    assert result["full_potential"] == 1
    assert [row["char_id"] for row in result["robots"]] == ROBOT_IDS
    assert result["robots"][0]["owned"] is True
    assert result["robots"][0]["potential"] == 1
    assert result["robots"][0]["remaining"] == 5
    assert result["robots"][1]["potential"] == 6
    assert result["robots"][1]["remaining"] == 0
    assert all(row["owned"] is False for row in result["robots"][2:])
    assert all(row["potential"] is None for row in result["robots"][2:])
    assert "fake-game-uid" not in json.dumps(result)
    assert "private nickname" not in json.dumps(result)


@pytest.mark.parametrize("rank", [None, -1, 6, True, "5", 1.5])
def test_invalid_potential_does_not_default_to_one(income_db, monkeypatch, rank):
    value = snapshot((rank,))
    if rank is None:
        value["data"]["characters"][0].pop("potentialRank")
    result = read_potential(income_db, monkeypatch, value)

    assert result["available"] is True
    assert result["owned"] == 1
    assert result["robots"][0]["owned"] is True
    assert result["robots"][0]["potential"] is None
    assert result["robots"][0]["remaining"] is None
    assert result["full_potential"] == 0


@pytest.mark.parametrize("value", [None, {}, {"data": {"characters": []}}])
def test_no_usable_snapshot_keeps_all_ownership_unknown(income_db, monkeypatch, value):
    result = read_potential(income_db, monkeypatch, value)

    assert result["available"] is False
    assert result["observed_at"] is None
    assert result["account_known"] is False
    assert result["owned"] == result["full_potential"] == 0
    assert all(row["owned"] is None for row in result["robots"])


@pytest.mark.parametrize("timestamp", [None, "invalid", "NaN", float("inf"), True, -1])
def test_invalid_snapshot_timestamp_is_not_replaced_with_inventory_time(
    income_db,
    monkeypatch,
    timestamp,
):
    value = snapshot()
    value["timestamp"] = timestamp
    value["_mower_inventory_observed_at"] = 1793188800
    result = read_potential(income_db, monkeypatch, value)

    assert result["available"] is True
    assert result["observed_at"] is None
    assert result["owned"] == 2


@pytest.mark.parametrize("player", [None, {}, {"uid": ""}, {"uid": "bad uid"}])
def test_missing_or_invalid_binding_does_not_claim_a_known_account(
    income_db,
    monkeypatch,
    player,
):
    value = snapshot()
    value["_mower_player"] = player
    result = read_potential(income_db, monkeypatch, value)

    assert result["available"] is True
    assert result["account_known"] is False
    assert result["owned"] == 2


def test_current_potential_is_independent_of_history_date_and_slot(
    income_db,
    monkeypatch,
):
    monkeypatch.setattr(
        mastery_recommendation, "get_cultivate_snapshot", lambda: snapshot()
    )
    complete = query_statistics()
    filtered = query_statistics(start=1000, end=2000, slot=4)

    assert filtered["current_potential"] == complete["current_potential"]
    assert filtered["filters"] == {"start": 1000, "end": 2000, "slot": 4}
    assert filtered["summary"]["results"] == 0


def test_existing_cache_refresh_replaces_current_potential_without_network(
    income_db,
    monkeypatch,
    tmp_path,
):
    path = tmp_path / "cultivate.json"
    path.write_text(json.dumps(snapshot((0,))), encoding="utf-8")
    monkeypatch.setattr(mastery_recommendation, "get_path", lambda _: path)
    first = query_statistics()["current_potential"]
    previous = path.stat()
    value = snapshot((5,))
    value["timestamp"] = "1793188800"
    path.write_text(json.dumps(value), encoding="utf-8")
    os.utime(path, ns=(previous.st_atime_ns, previous.st_mtime_ns + 1_000_000_000))
    refreshed = query_statistics()["current_potential"]

    assert first["robots"][0]["potential"] == 1
    assert refreshed["robots"][0]["potential"] == 6
    assert refreshed["observed_at"] == 1793188800


@pytest.mark.parametrize("method", ["get", "head"])
@pytest.mark.parametrize("token", [None, "invalid"])
def test_statistics_authentication_precedes_potential_snapshot_access(
    monkeypatch,
    method,
    token,
):
    reader = Mock(side_effect=AssertionError("Unauthenticated snapshot access"))
    monkeypatch.setattr(mastery_recommendation, "get_cultivate_snapshot", reader)
    app = Flask(__name__)
    app.token = "potential-route"
    app.register_blueprint(recruitment.recruitment_bp)

    response = getattr(app.test_client(), method)(
        "/recruitment/statistics?slot=invalid",
        headers={"token": token} if token else {},
    )

    assert response.status_code == 403
    reader.assert_not_called()


@pytest.mark.parametrize("method", ["get", "head"])
def test_authorized_statistics_reads_the_cached_potential(
    income_db, monkeypatch, method
):
    reader = Mock(return_value=snapshot())
    monkeypatch.setattr(mastery_recommendation, "get_cultivate_snapshot", reader)
    app = Flask(__name__)
    app.token = "potential-route"
    app.register_blueprint(recruitment.recruitment_bp)

    response = getattr(app.test_client(), method)(
        "/recruitment/statistics", headers={"token": "potential-route"}
    )

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    reader.assert_called_once_with()
    if method == "get":
        assert response.json["current_potential"]["full_potential"] == 1
        assert "fake-game-uid" not in response.text
    else:
        assert response.data == b""
