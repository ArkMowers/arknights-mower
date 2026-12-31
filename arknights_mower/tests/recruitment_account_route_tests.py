"""A user selects the account for future recruitment records explicitly."""

from unittest.mock import Mock

import pytest
from flask import Flask

from arknights_mower.solvers import record
from arknights_mower.utils import mastery_recommendation
from arknights_mower.utils.recruitment_snapshot import (
    account_identity,
    get_account_binding,
    query_potential_snapshots,
)
from arknights_mower.views import recruitment


@pytest.fixture
def web():
    app = Flask(__name__)
    app.token = "account-route"
    app.register_blueprint(recruitment.recruitment_bp)
    return app.test_client()


def cached(uid="1234567890", channel="1"):
    return {
        "code": 0,
        "timestamp": 900,
        "_mower_player": {"uid": uid, "channelMasterId": channel},
        "data": {"characters": [{"id": "char_285_medic2", "potentialRank": 0}]},
    }


@pytest.mark.parametrize("method", ["get", "head", "post", "delete"])
@pytest.mark.parametrize("token", [None, "invalid"])
def test_account_credentials_precede_sources_storage_and_mutations(
    web, monkeypatch, method, token
):
    connection = Mock(side_effect=AssertionError("Unauthenticated storage"))
    reader = Mock(side_effect=AssertionError("Unauthenticated cache"))
    monkeypatch.setattr(record, "_conn", connection)
    monkeypatch.setattr(mastery_recommendation, "get_cultivate_snapshot", reader)
    response = getattr(web, method)(
        "/recruitment/account",
        headers={"token": token} if token else {},
        data="not-json",
        content_type="application/json",
    )
    assert response.status_code == 403
    assert response.headers["Cache-Control"] == "no-store"
    connection.assert_not_called()
    reader.assert_not_called()


def test_reading_cached_account_does_not_start_tracking_or_save_a_snapshot(
    web, income_db, monkeypatch
):
    monkeypatch.setattr(mastery_recommendation, "get_cultivate_snapshot", cached)
    response = web.get("/recruitment/account", headers={"token": "account-route"})
    assert response.status_code == 200
    assert response.json["binding"] is None
    assert len(response.json["accounts"]) == 1
    assert response.json["accounts"][0]["snapshot_count"] == 0
    assert "1234567890" not in response.get_data(as_text=True)
    assert get_account_binding() is None
    assert query_potential_snapshots("1234567890", "1")["snapshots"] == []
    assert (
        web.head("/recruitment/account", headers={"token": "account-route"}).status_code
        == 200
    )


def test_explicit_selection_seeds_existing_cache_and_repeated_binding_is_stable(
    web, income_db, monkeypatch
):
    monkeypatch.setattr(mastery_recommendation, "get_cultivate_snapshot", cached)
    monkeypatch.setattr(recruitment, "time", lambda: 1000)
    key = account_identity(cached())["account_key"]
    headers = {"token": "account-route"}
    response = web.post(
        "/recruitment/account", json={"account_key": key}, headers=headers
    )
    assert response.status_code == 200
    assert response.json["binding"]["account_key"] == key
    assert response.json["accounts"][0]["snapshot_count"] == 1
    first = get_account_binding()
    assert first["account_uid"] == "1234567890"
    assert (
        web.post(
            "/recruitment/account", json={"account_key": key}, headers=headers
        ).status_code
        == 200
    )
    assert get_account_binding() == first
    assert len(query_potential_snapshots("1234567890", "1")["snapshots"]) == 1
    assert web.delete("/recruitment/account", headers=headers).status_code == 200
    assert get_account_binding() is None
    assert len(query_potential_snapshots("1234567890", "1")["snapshots"]) == 1


@pytest.mark.parametrize(
    "body",
    [{}, [], {"account_key": "invalid"}, {"account_key": "a" * 64, "uid": "other"}],
)
def test_invalid_selection_does_not_write(web, income_db, monkeypatch, body):
    reader = Mock(side_effect=AssertionError("Invalid request reached cache"))
    monkeypatch.setattr(mastery_recommendation, "get_cultivate_snapshot", reader)
    response = web.post(
        "/recruitment/account", json=body, headers={"token": "account-route"}
    )
    assert response.status_code == 400
    reader.assert_not_called()
    assert get_account_binding() is None


def test_unknown_or_changed_cached_account_does_not_bind_arbitrary_uid(
    web, income_db, monkeypatch
):
    old = account_identity(cached())["account_key"]
    monkeypatch.setattr(
        mastery_recommendation, "get_cultivate_snapshot", lambda: cached("0987654321")
    )
    response = web.post(
        "/recruitment/account",
        json={"account_key": old},
        headers={"token": "account-route"},
    )
    assert response.status_code == 400
    assert get_account_binding() is None


def test_storage_failure_does_not_expose_database_path(web, monkeypatch):
    monkeypatch.setattr(
        recruitment,
        "_account_sources",
        Mock(side_effect=OSError("private/path/data.db")),
    )
    response = web.get("/recruitment/account", headers={"token": "account-route"})
    assert response.status_code == 500
    assert "private/path" not in response.get_data(as_text=True)
