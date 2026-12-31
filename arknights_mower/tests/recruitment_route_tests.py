"""Original recruitment records require the current instance credential."""

import sqlite3
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from flask import Flask

from arknights_mower.views import recruitment


@pytest.fixture
def client(monkeypatch):
    app = Flask(__name__)
    app.token = "recruitment-route"
    app.register_blueprint(recruitment.recruitment_bp)
    read = Mock(return_value={"events": [], "next_cursor": 0, "has_more": False})
    monkeypatch.setattr(recruitment, "_query_events", read)
    return app.test_client(), read


@pytest.mark.parametrize("method", ["get", "head"])
@pytest.mark.parametrize("token", [None, "wrong-token"])
def test_rejects_before_parameter_parsing_or_storage(
    client, monkeypatch, method, token
):
    web, read = client
    parse = Mock(
        side_effect=AssertionError("Unauthorized requests cannot parse inputs")
    )
    monkeypatch.setattr(recruitment, "_query_arguments", parse)

    response = getattr(web, method)(
        "/recruitment/events?limit=invalid",
        headers={"token": token} if token else {},
    )

    assert response.status_code == 403
    assert response.headers["Cache-Control"] == "no-store"
    parse.assert_not_called()
    read.assert_not_called()


def test_get_returns_raw_page_with_default_arguments(client):
    web, read = client
    page = {
        "events": [{"id": 8, "kind": "tags_observed", "slot": 2}],
        "next_cursor": 8,
        "has_more": True,
    }
    read.return_value = page

    response = web.get("/recruitment/events", headers={"token": "recruitment-route"})

    assert response.status_code == 200
    assert response.json == page
    assert response.headers["Cache-Control"] == "no-store"
    read.assert_called_once_with(
        after_id=0,
        limit=100,
        slot=None,
        kind=None,
        start=None,
        end=None,
        before_id=None,
    )


def test_get_forwards_slot_kind_cursor_and_time_filters(client):
    web, read = client

    response = web.get(
        "/recruitment/events",
        headers={"token": "recruitment-route"},
        query_string={
            "after_id": 42,
            "limit": 200,
            "slot": 4,
            "kind": "tags_observed",
            "start": "1793102400.25",
            "end": "1793188800",
        },
    )

    assert response.status_code == 200
    read.assert_called_once_with(
        after_id=42,
        limit=200,
        slot=4,
        kind="tags_observed",
        start=1793102400.25,
        end=1793188800.0,
        before_id=None,
    )


def test_authorized_head_reaches_the_same_read_boundary(client):
    web, read = client

    response = web.head("/recruitment/events", headers={"token": "recruitment-route"})

    assert response.status_code == 200
    assert response.data == b""
    read.assert_called_once()


@pytest.mark.parametrize(
    "arguments",
    [
        {"after_id": "bad"},
        {"after_id": "-1"},
        {"after_id": str(2**63)},
        {"limit": "0"},
        {"limit": "201"},
        {"limit": "1.5"},
        {"slot": "0"},
        {"slot": "5"},
        {"slot": "one"},
        {"kind": ""},
        {"kind": "../events"},
        {"start": "nan"},
        {"end": "inf"},
        {"start": "-1"},
        {"end": "bad"},
        {"start": "2", "end": "1"},
        {"start": "1", "end": "1"},
        {"before_id": "-1"},
        {"before_id": "bad"},
        {"before_id": "1.5"},
        {"before_id": str(2**63)},
        {"after_id": "1", "before_id": "5"},
    ],
)
def test_invalid_parameters_fail_before_storage(client, arguments):
    web, read = client

    response = web.get(
        "/recruitment/events",
        headers={"token": "recruitment-route"},
        query_string=arguments,
    )

    assert response.status_code == 400
    assert response.json["error"]
    read.assert_not_called()


def test_storage_validation_returns_bad_request(client):
    web, read = client
    read.side_effect = ValueError("未知的公招事件名称")

    response = web.get(
        "/recruitment/events?kind=unknown",
        headers={"token": "recruitment-route"},
    )

    assert response.status_code == 400
    assert response.json == {"error": "未知的公招事件名称"}


@pytest.mark.parametrize("error", [sqlite3.OperationalError, OSError])
def test_storage_failure_does_not_expose_local_paths(client, error):
    web, read = client
    read.side_effect = error("D:/private/account/data.db is not readable")

    response = web.get("/recruitment/events", headers={"token": "recruitment-route"})

    assert response.status_code == 500
    assert response.json == {"error": "公招记录读取失败，请稍后重试"}


def test_records_have_no_remote_write_interface(client):
    web, read = client

    response = web.post("/recruitment/events", headers={"token": "recruitment-route"})

    assert response.status_code == 405
    read.assert_not_called()


def test_authenticated_raw_records_round_trip_with_filters_and_cursor(income_db):
    from arknights_mower.utils.recruitment_record import RecruitmentRecorder

    first_tags = [
        {"tag": tag, "x": 550 + index * 20, "y": 540, "score": 0.98}
        for index, tag in enumerate(["近战位", "治疗", "防护", "输出", "重装干员"])
    ]
    refreshed_tags = [dict(tag) for tag in first_tags]
    refreshed_tags[0] = {
        "tag": "快速复活",
        "x": 550,
        "y": 540,
        "score": 0.96,
    }
    writer = RecruitmentRecorder(
        "route-round-trip",
        clock=lambda: 1000.25,
        app_version="api-test",
        resource_version="resource-test",
        data_fingerprint="pool-test",
    )
    writer.observe_slot(1, "available")
    first_group = writer.observe_tags(1, first_tags, permit_count=12)
    writer.observe_tags(2, first_tags, permit_count=12)
    writer.request_refresh(1)
    writer.confirm_refresh(1)
    second_group = writer.observe_tags(1, refreshed_tags, permit_count=12)
    assert first_group is not None and second_group is not None

    app = Flask(__name__)
    app.token = "real-recruitment-route"
    app.register_blueprint(recruitment.recruitment_bp)
    web = app.test_client()
    filters = {
        "slot": 1,
        "kind": "tags_observed",
        "limit": 1,
        "start": 1000,
        "end": 1001,
    }
    headers = {"token": "real-recruitment-route"}

    first = web.get("/recruitment/events", headers=headers, query_string=filters)

    assert first.status_code == 200
    first_page = first.json
    assert first_page["has_more"] is True
    assert len(first_page["events"]) == 1
    original = first_page["events"][0]
    assert original["kind"] == "tags_observed"
    assert original["slot"] == 1
    assert original["run_id"] == "route-round-trip"
    assert original["tag_group_id"] == first_group
    assert original["occurred_at"] == 1000.25
    assert original["app_version"] == "api-test"
    assert original["resource_version"] == "resource-test"
    assert original["data_fingerprint"] == "pool-test"
    assert original["account_uid"] is None and original["server"] is None
    assert original["payload"]["tags"] == first_tags
    assert original["payload"]["complete"] is True
    assert original["payload"]["permit_count"] == 12
    assert original["payload"]["source"] == "first_seen"
    assert first_page["next_cursor"] == original["id"]

    second = web.get(
        "/recruitment/events",
        headers=headers,
        query_string={**filters, "after_id": first_page["next_cursor"]},
    )

    assert second.status_code == 200
    second_page = second.json
    assert second_page["has_more"] is False
    assert len(second_page["events"]) == 1
    refreshed = second_page["events"][0]
    assert refreshed["id"] > original["id"]
    assert refreshed["tag_group_id"] == second_group != first_group
    assert refreshed["payload"]["tags"] == refreshed_tags
    assert refreshed["payload"]["source"] == "after_refresh"
    assert second_page["next_cursor"] == refreshed["id"]

    exhausted = web.get(
        "/recruitment/events",
        headers=headers,
        query_string={**filters, "after_id": second_page["next_cursor"]},
    )

    assert exhausted.status_code == 200
    assert exhausted.json == {
        "events": [],
        "next_cursor": second_page["next_cursor"],
        "has_more": False,
    }


def test_unknown_event_kind_is_rejected_before_database_access(monkeypatch):
    from arknights_mower.utils import recruitment_record

    connect = Mock(
        side_effect=AssertionError("Invalid kinds cannot access the database")
    )
    monkeypatch.setattr(recruitment_record.record, "_conn", connect)
    app = Flask(__name__)
    app.token = "real-recruitment-route"
    app.register_blueprint(recruitment.recruitment_bp)

    response = app.test_client().get(
        "/recruitment/events?kind=unknown",
        headers={"token": "real-recruitment-route"},
    )

    assert response.status_code == 400
    assert response.json == {"error": "公招记录类型无效"}
    connect.assert_not_called()


@pytest.mark.parametrize("method", ["get", "head"])
@pytest.mark.parametrize("token", [None, "wrong-token"])
def test_overview_requires_token_before_reading(client, monkeypatch, method, token):
    web, _ = client
    read = Mock(
        side_effect=AssertionError("Unauthorized overview cannot access storage")
    )
    monkeypatch.setattr(recruitment, "_query_overview", read)

    response = getattr(web, method)(
        "/recruitment/overview", headers={"token": token} if token else {}
    )

    assert response.status_code == 403
    assert response.headers["Cache-Control"] == "no-store"
    read.assert_not_called()


@pytest.mark.parametrize("method", ["get", "head"])
def test_overview_authorized_response_preserves_snapshot(client, monkeypatch, method):
    web, _ = client
    expected = {"generated_at": 1000, "slots": [], "recent_events": []}
    read = Mock(return_value=expected)
    monkeypatch.setattr(recruitment, "_query_overview", read)

    response = getattr(web, method)(
        "/recruitment/overview", headers={"token": "recruitment-route"}
    )

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    if method == "get":
        assert response.json == expected
    else:
        assert response.data == b""
    read.assert_called_once_with()


@pytest.mark.parametrize("error", [OSError, sqlite3.OperationalError, ValueError])
def test_overview_read_failure_does_not_expose_database_paths(
    client, monkeypatch, error
):
    web, _ = client
    monkeypatch.setattr(
        recruitment, "_query_overview", Mock(side_effect=error("D:/private/data.db"))
    )

    response = web.get("/recruitment/overview", headers={"token": "recruitment-route"})

    assert response.status_code == 500
    assert response.json == {"error": "公招状态读取失败，请稍后重试"}


def test_overview_real_storage_round_trip(income_db):
    from arknights_mower.utils.recruitment_record import RecruitmentRecorder

    writer = RecruitmentRecorder("overview-route", clock=lambda: 1000.0)
    writer.observe_slot(
        1, "recruiting", remaining_seconds=121, countdown_observed_at=999.5
    )
    writer.observe_slot(2, "locked")
    app = Flask(__name__)
    app.token = "overview-route"
    app.register_blueprint(recruitment.recruitment_bp)

    response = app.test_client().get(
        "/recruitment/overview", headers={"token": "overview-route"}
    )

    assert response.status_code == 200
    assert len(response.json["slots"]) == 4
    recruiting = response.json["slots"][0]
    assert recruiting["state"] == "recruiting"
    assert recruiting["observed_finish_at"] == 1120.5
    assert recruiting["countdown_observed_at"] == 999.5
    assert recruiting["expected_finish_at"] is None
    assert response.json["slots"][1]["state"] == "locked"
    assert response.json["slots"][1]["observed_at"] == 1000
    assert response.json["recent_events"][0]["kind"] == "slot_observed"


@pytest.mark.parametrize("method", ["get", "head"])
@pytest.mark.parametrize("token", [None, "wrong-token"])
def test_statistics_rejects_before_filter_parsing_or_storage(
    client, monkeypatch, method, token
):
    web, _ = client
    parse = Mock(
        side_effect=AssertionError("Unauthorized statistics cannot parse filters")
    )
    read = Mock(
        side_effect=AssertionError("Unauthorized statistics cannot read storage")
    )
    monkeypatch.setattr(recruitment, "_statistics_arguments", parse)
    monkeypatch.setattr(recruitment, "_query_statistics", read)

    response = getattr(web, method)(
        "/recruitment/statistics?slot=invalid",
        headers={"token": token} if token else {},
    )

    assert response.status_code == 403
    assert response.headers["Cache-Control"] == "no-store"
    parse.assert_not_called()
    read.assert_not_called()


@pytest.mark.parametrize("method", ["get", "head"])
def test_statistics_authorized_default_reads_all_history(client, monkeypatch, method):
    web, _ = client
    read = Mock(return_value={"summary": {"complete_tag_groups": 1000}})
    monkeypatch.setattr(recruitment, "_query_statistics", read)

    response = getattr(web, method)(
        "/recruitment/statistics", headers={"token": "recruitment-route"}
    )

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert (
        response.json == read.return_value if method == "get" else response.data == b""
    )
    read.assert_called_once_with(start=None, end=None, slot=None)


@pytest.mark.parametrize("method", ["get", "head"])
def test_tag_group_pages_require_instance_token_before_parsing(
    client, monkeypatch, method
):
    web, _ = client
    parse = Mock(wraps=recruitment._statistics_arguments)
    read = Mock(return_value={"groups": []})
    monkeypatch.setattr(recruitment, "_statistics_arguments", parse)
    monkeypatch.setattr(
        "arknights_mower.utils.recruitment_statistics.query_tag_groups", read
    )
    url = "/recruitment/tag-groups"
    headers = {"token": "recruitment-route"}
    for invalid in ({}, {"token": "wrong"}):
        assert getattr(web, method)(url, headers=invalid).status_code == 403
    parse.assert_not_called()
    for params in ("", "?through=1", "?tag=输出", "?through=42&tag=输出&offset=-1"):
        assert getattr(web, method)(url + params, headers=headers).status_code == 400
    read.assert_not_called()
    response = getattr(web, method)(
        url + "?tag=输出&through=42&offset=4&slot=1", headers=headers
    )
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json == {"groups": []} if method == "get" else response.data == b""
    read.assert_called_once_with("输出", 42, 4, start=None, end=None, slot=1)
    assert web.post(url, headers=headers).status_code == 405


def test_statistics_forwards_time_and_slot_filters(client, monkeypatch):
    web, _ = client
    read = Mock(return_value={})
    monkeypatch.setattr(recruitment, "_query_statistics", read)

    response = web.get(
        "/recruitment/statistics?start=1000.25&end=2000&slot=3",
        headers={"token": "recruitment-route"},
    )

    assert response.status_code == 200
    read.assert_called_once_with(start=1000.25, end=2000.0, slot=3)


@pytest.mark.parametrize(
    "arguments",
    [
        {"start": "nan"},
        {"end": "inf"},
        {"start": "-1"},
        {"end": "invalid"},
        {"start": "2", "end": "1"},
        {"start": "1", "end": "1"},
        {"slot": "0"},
        {"slot": "5"},
        {"slot": "1.5"},
        {"end": "253402272000"},
    ],
)
def test_statistics_invalid_filters_fail_before_storage(client, monkeypatch, arguments):
    web, _ = client
    read = Mock()
    monkeypatch.setattr(recruitment, "_query_statistics", read)

    response = web.get(
        "/recruitment/statistics",
        headers={"token": "recruitment-route"},
        query_string=arguments,
    )

    assert response.status_code == 400
    assert response.json["error"]
    read.assert_not_called()


@pytest.mark.parametrize("error", [OSError, sqlite3.OperationalError, ValueError])
def test_statistics_storage_failures_do_not_expose_paths(client, monkeypatch, error):
    web, _ = client
    monkeypatch.setattr(
        recruitment, "_query_statistics", Mock(side_effect=error("D:/private/data.db"))
    )

    response = web.get(
        "/recruitment/statistics", headers={"token": "recruitment-route"}
    )

    assert response.status_code == 500
    assert response.json == {"error": "公招统计读取失败，请稍后重试"}


def test_statistics_has_no_remote_write_route(client, monkeypatch):
    web, _ = client
    read = Mock()
    monkeypatch.setattr(recruitment, "_query_statistics", read)
    response = web.post(
        "/recruitment/statistics", headers={"token": "recruitment-route"}
    )
    assert response.status_code == 405
    read.assert_not_called()


def test_statistics_real_storage_aggregates_beyond_recent_record_limit(income_db):
    from arknights_mower.utils.recruitment_record import RecruitmentRecorder

    writer = RecruitmentRecorder("statistics-route", clock=lambda: 1000.0)
    tags = {
        name: (index, 10)
        for index, name in enumerate(["治疗", "防护", "输出", "重装干员", "近战位"])
    }
    writer.observe_tags(2, tags)
    for _ in range(51):
        writer.request_refresh(2)
        writer.confirm_refresh(2)
        writer.observe_tags(2, tags)
    app = Flask(__name__)
    app.token = "statistics-route"
    app.register_blueprint(recruitment.recruitment_bp)

    response = app.test_client().get(
        "/recruitment/statistics?slot=2", headers={"token": "statistics-route"}
    )

    assert response.status_code == 200
    assert response.json["summary"]["complete_tag_groups"] == 52
    assert response.json["summary"]["refreshes"] == 51
    assert response.json["slots"][1]["complete_tag_groups"] == 52
    assert response.json["slots"][0]["complete_tag_groups"] == 0


def test_get_forwards_before_cursor(client):
    web, read = client

    response = web.get(
        "/recruitment/events",
        headers={"token": "recruitment-route"},
        query_string={"before_id": 50, "limit": 2},
    )

    assert response.status_code == 200
    read.assert_called_once_with(
        after_id=0,
        limit=2,
        slot=None,
        kind=None,
        start=None,
        end=None,
        before_id=50,
    )


def test_event_cursor_direction_is_exclusive_in_storage(income_db):
    from arknights_mower.utils.recruitment_record import query_events

    with pytest.raises(ValueError):
        query_events(after_id=1, before_id=5)


def test_events_backward_pages_walk_earlier_events_in_order(income_db):
    from arknights_mower.utils.recruitment_record import RecruitmentRecorder

    writer = RecruitmentRecorder("backward-page", clock=lambda: 1000.0)
    tags = {
        name: (index, 10)
        for index, name in enumerate(["治疗", "防护", "输出", "重装干员", "近战位"])
    }
    writer.observe_tags(1, tags)
    for _ in range(59):
        writer.request_refresh(1)
        writer.confirm_refresh(1)
        writer.observe_tags(1, tags)
    app = Flask(__name__)
    app.token = "backward-page"
    app.register_blueprint(recruitment.recruitment_bp)
    web = app.test_client()
    headers = {"token": "backward-page"}

    first = web.get(
        "/recruitment/events",
        headers=headers,
        query_string={"limit": 50, "kind": "tags_observed"},
    )

    assert first.status_code == 200
    first_page = first.json
    assert len(first_page["events"]) == 50
    assert first_page["has_more"] is True
    first_ids = [event["id"] for event in first_page["events"]]
    assert first_ids == sorted(first_ids)

    cursor = 2**63 - 1
    collected = []
    pages = 0
    while True:
        response = web.get(
            "/recruitment/events",
            headers=headers,
            query_string={
                "limit": 10,
                "before_id": cursor,
                "kind": "tags_observed",
            },
        )
        assert response.status_code == 200
        payload = response.json
        page_ids = [event["id"] for event in payload["events"]]
        assert page_ids == sorted(page_ids)
        assert page_ids
        collected = page_ids + collected
        pages += 1
        assert pages <= 10
        if not payload["has_more"]:
            break
        cursor = payload["next_cursor"]

    assert len(collected) == len(set(collected)) == 60
    assert collected == sorted(collected)
    assert collected[:50] == first_ids


def manual_item(status="awaiting_choice", **overrides):
    item = {
        "id": 7,
        "slot": 2,
        "status": status,
        "reason": "manual_rare_tag",
        "tag_group_id": "a" * 64,
        "tags": ["高级资深干员", "资深干员", "近战位", "输出", "生存"],
        "observed_at": 1793100000,
        "expected_star": 6,
        "selected_tags": None,
        "duration_minutes": None,
        "combinations": [
            {
                "tags": ["高级资深干员", "输出"],
                "stars": 6,
                "candidates": [
                    {"char_id": "char_103_angel", "name": "能天使", "stars": 6}
                ],
            }
        ],
        "recommended": None,
        "status_detail": None,
        "created_at": 1793100000,
        "updated_at": 1793100000,
    }
    item.update(overrides)
    return item


@pytest.fixture
def manual_client(monkeypatch):
    app = Flask(__name__)
    app.token = "recruitment-route"
    app.register_blueprint(recruitment.recruitment_bp)
    query = Mock(return_value={"generated_at": 1000, "items": [manual_item()]})
    choose = Mock(return_value=manual_item("queued", selected_tags=["输出"]))
    cancel = Mock(return_value=manual_item("cancelled"))
    schedule = Mock(return_value=True)
    monkeypatch.setattr(recruitment, "_query_manual", query)
    monkeypatch.setattr(recruitment, "_choose_manual", choose)
    monkeypatch.setattr(recruitment, "_cancel_manual", cancel)
    monkeypatch.setattr(recruitment, "_schedule_recruit", schedule)
    return app.test_client(), query, choose, cancel, schedule


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("get", "/recruitment/manual", None),
        ("post", "/recruitment/manual", {"id": 7, "tags": ["输出"]}),
        ("delete", "/recruitment/manual/7", None),
    ],
)
@pytest.mark.parametrize("token", [None, "wrong-token"])
def test_manual_routes_reject_token_before_storage(
    manual_client, monkeypatch, method, path, body, token
):
    web, query, choose, cancel, schedule = manual_client
    for name in ("_query_manual", "_choose_manual", "_cancel_manual"):
        monkeypatch.setattr(
            recruitment,
            name,
            Mock(side_effect=AssertionError("未授权请求不能访问存储")),
        )
    headers = {"token": token} if token else {}

    response = getattr(web, method)(
        path, headers=headers, json=body if method == "post" else None
    )

    assert response.status_code == 403
    assert response.headers["Cache-Control"] == "no-store"
    query.assert_not_called()
    choose.assert_not_called()
    cancel.assert_not_called()
    schedule.assert_not_called()


@pytest.mark.parametrize("method", ["get", "head"])
def test_manual_get_returns_pending_items(manual_client, method):
    web, query, _, _, _ = manual_client

    response = getattr(web, method)(
        "/recruitment/manual", headers={"token": "recruitment-route"}
    )

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    if method == "get":
        assert response.json == {"generated_at": 1000, "items": [manual_item()]}
    else:
        assert response.data == b""
    query.assert_called_once_with()


@pytest.mark.parametrize("error", [OSError, sqlite3.OperationalError, ValueError])
def test_manual_get_storage_failure_hides_paths(manual_client, monkeypatch, error):
    web, _, _, _, _ = manual_client
    monkeypatch.setattr(
        recruitment, "_query_manual", Mock(side_effect=error("D:/private/data.db"))
    )

    response = web.get("/recruitment/manual", headers={"token": "recruitment-route"})

    assert response.status_code == 500
    assert response.json == {"error": "公招手动处理读取失败，请稍后重试"}


@pytest.mark.parametrize(
    "body",
    [
        None,
        [],
        {"id": 7},
        {"tags": ["输出"]},
        {"id": 7, "tags": ["输出"], "extra": True},
        {"id": 7, "tags": ["输出"], "minutes": None},
        {"id": 7, "tags": ["输出"], "minutes": 230.0},
        {"id": 7, "tags": ["输出"], "minutes": 180},
        {"id": "7", "tags": ["输出"]},
        {"id": 0, "tags": ["输出"]},
        {"id": -1, "tags": ["输出"]},
        {"id": True, "tags": ["输出"]},
        {"id": 7, "tags": "输出"},
        {"id": 7, "tags": []},
        {"id": 7, "tags": ["输出", "生存", "近战位", "防护"]},
        {"id": 7, "tags": ["输出", "输出"]},
        {"id": 7, "tags": [1]},
        {"id": 7, "tags": [""]},
    ],
)
def test_manual_post_rejects_invalid_payload_before_storage(
    manual_client, monkeypatch, body
):
    web, _, choose, _, schedule = manual_client
    parse = Mock(side_effect=AssertionError("参数错误不能访问存储"))
    monkeypatch.setattr(recruitment, "_choose_manual", parse)

    response = web.post(
        "/recruitment/manual", headers={"token": "recruitment-route"}, json=body
    )

    assert response.status_code == 400
    assert response.json["error"]
    choose.assert_not_called()
    schedule.assert_not_called()


def test_manual_post_queues_selection_and_schedules_recruit(manual_client):
    web, _, choose, _, schedule = manual_client

    response = web.post(
        "/recruitment/manual",
        headers={"token": "recruitment-route"},
        json={"id": 7, "tags": ["输出", "生存"]},
    )

    assert response.status_code == 200
    assert response.json == {
        "item": manual_item("queued", selected_tags=["输出"]),
        "scheduled": True,
    }
    assert response.headers["Cache-Control"] == "no-store"
    choose.assert_called_once_with(7, ["输出", "生存"], None)
    schedule.assert_called_once_with()


@pytest.mark.parametrize("scheduled", [True, False])
def test_manual_post_returns_scheduling_result(manual_client, scheduled):
    web, _, _, _, schedule = manual_client
    schedule.return_value = scheduled

    response = web.post(
        "/recruitment/manual",
        headers={"token": "recruitment-route"},
        json={"id": 7, "tags": ["输出"]},
    )

    assert response.status_code == 200
    assert response.json["scheduled"] is scheduled


def test_manual_post_storage_errors_map_to_status_codes(manual_client, monkeypatch):
    from arknights_mower.utils.recruitment_manual import (
        ManualSelectionConflict,
        ManualSelectionNotFound,
    )

    web, _, _, _, schedule = manual_client
    cases = [
        (ManualSelectionNotFound("缺失"), 404),
        (ManualSelectionConflict("已结束"), 409),
        (ValueError("所选 tag 不属于本次稀有 tag"), 400),
        (OSError("D:/private/data.db"), 500),
        (sqlite3.OperationalError("D:/private/data.db"), 500),
    ]
    for error, status in cases:
        monkeypatch.setattr(recruitment, "_choose_manual", Mock(side_effect=error))

        response = web.post(
            "/recruitment/manual",
            headers={"token": "recruitment-route"},
            json={"id": 7, "tags": ["输出"]},
        )

        assert response.status_code == status
        assert response.json["error"]
        if status == 500:
            assert "D:/private" not in response.json["error"]
    schedule.assert_not_called()


def test_manual_delete_cancels_active_selection(manual_client):
    web, _, _, cancel, _ = manual_client

    response = web.delete(
        "/recruitment/manual/7", headers={"token": "recruitment-route"}
    )

    assert response.status_code == 200
    assert response.json == {"item": manual_item("cancelled")}
    assert response.headers["Cache-Control"] == "no-store"
    cancel.assert_called_once_with(7)


def test_manual_delete_maps_missing_and_finished_rows(manual_client, monkeypatch):
    from arknights_mower.utils.recruitment_manual import (
        ManualSelectionConflict,
        ManualSelectionNotFound,
    )

    web, _, _, cancel, _ = manual_client
    for error, status in [
        (ManualSelectionNotFound("缺失"), 404),
        (ManualSelectionConflict("已结束"), 409),
        (sqlite3.OperationalError("D:/private/data.db"), 500),
    ]:
        monkeypatch.setattr(recruitment, "_cancel_manual", Mock(side_effect=error))

        response = web.delete(
            "/recruitment/manual/7", headers={"token": "recruitment-route"}
        )

        assert response.status_code == status
        assert response.json["error"]
        if status == 500:
            assert "D:/private" not in response.json["error"]
    cancel.assert_not_called()


def test_manual_delete_zero_id_is_not_found(manual_client):
    web, _, _, cancel, _ = manual_client

    response = web.delete(
        "/recruitment/manual/0", headers={"token": "recruitment-route"}
    )

    assert response.status_code == 404
    cancel.assert_not_called()


def test_manual_routes_have_no_extra_methods(manual_client):
    web, query, choose, cancel, schedule = manual_client

    assert (
        web.put(
            "/recruitment/manual", headers={"token": "recruitment-route"}
        ).status_code
        == 405
    )
    assert (
        web.post(
            "/recruitment/manual/7", headers={"token": "recruitment-route"}
        ).status_code
        == 405
    )
    query.assert_not_called()
    choose.assert_not_called()
    cancel.assert_not_called()
    schedule.assert_not_called()


def test_manual_route_keeps_selected_duration(income_db, monkeypatch):
    from arknights_mower.utils import recruitment_manual as manual

    item, _ = manual.save_pending(
        1,
        "d" * 32,
        "manual_five_star",
        ["爆发", "狙击干员", "特种干员", "远程位", "输出"],
        [
            {
                "tags": ["爆发"],
                "stars": 4,
                "candidates": [
                    {"char_id": "char_301_cutter", "name": "刻刀", "stars": 4}
                ],
            }
        ],
    )
    app = Flask(__name__)
    app.token = "manual-duration"
    app.register_blueprint(recruitment.recruitment_bp)
    web = app.test_client()
    monkeypatch.setattr(recruitment, "_schedule_recruit", Mock(return_value=True))
    for minutes, stars in [(540, 4), (230, 1), (230, 1), (540, 4)]:
        response = web.post(
            "/recruitment/manual",
            headers={"token": app.token},
            json={"id": item["id"], "tags": ["爆发"], "minutes": minutes},
        )
        assert response.status_code == 200
        assert response.json["item"]["duration_minutes"] == minutes
        assert manual.get_queued_for_slot(1)["expected_star"] == stars


def test_manual_routes_real_storage_round_trip(income_db, monkeypatch):
    from arknights_mower.utils import recruitment_manual as manual

    tags = ["高级资深干员", "资深干员", "近战位", "输出", "生存"]
    combination = {
        "tags": ["高级资深干员", "输出"],
        "stars": 6,
        "candidates": [{"char_id": "char_103_angel", "name": "能天使", "stars": 6}],
    }
    first, _ = manual.save_pending(
        1, "a" * 32, "manual_rare_tag", tags, [combination], expected_star=6
    )
    second, _ = manual.save_pending(
        2, "b" * 32, "manual_five_star", tags, [combination], expected_star=6
    )
    app = Flask(__name__)
    app.token = "manual-round-trip"
    app.register_blueprint(recruitment.recruitment_bp)
    web = app.test_client()
    headers = {"token": "manual-round-trip"}
    monkeypatch.setattr(recruitment, "_schedule_recruit", Mock(return_value=False))

    listed = web.get("/recruitment/manual", headers=headers)

    assert listed.status_code == 200
    assert [item["status"] for item in listed.json["items"]] == [
        "awaiting_choice",
        "awaiting_choice",
    ]

    chosen = web.post(
        "/recruitment/manual",
        headers=headers,
        json={"id": first["id"], "tags": ["高级资深干员", "输出"]},
    )

    assert chosen.status_code == 200
    assert chosen.json["scheduled"] is False
    assert chosen.json["item"]["status"] == "queued"
    assert chosen.json["item"]["duration_minutes"] == 540
    assert chosen.json["item"]["selected_tags"] == ["高级资深干员", "输出"]

    removed = web.delete(f"/recruitment/manual/{second['id']}", headers=headers)

    assert removed.status_code == 200
    assert removed.json["item"]["status"] == "cancelled"

    remaining = web.get("/recruitment/manual", headers=headers)

    assert [item["id"] for item in remaining.json["items"]] == [first["id"]]


@pytest.mark.parametrize("automatic", [True, False])
def test_schedule_recruit_appends_one_task_when_mower_runs(monkeypatch, automatic):
    from arknights_mower.utils import config
    from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes

    tasks = [SchedulerTask(task_type=TaskTypes.RECRUIT)] if automatic else []
    scheduler = SimpleNamespace(tasks=tasks)
    running = Mock()
    running.is_alive.return_value = True
    config.wake_scheduler.clear()
    try:
        with patch.dict(
            sys.modules,
            {
                "arknights_mower.__main__": SimpleNamespace(base_scheduler=scheduler),
                "arknights_mower.views.task": SimpleNamespace(mower_thread=running),
            },
        ):
            assert recruitment._schedule_recruit() is True
        assert len(tasks) == 1 + int(automatic)
        assert tasks[-1].type == TaskTypes.RECRUIT
        assert isinstance(tasks[-1], SchedulerTask)
        assert tasks[-1].meta_data == "recruit_actions"
        assert config.wake_scheduler.is_set()
    finally:
        config.wake_scheduler.clear()


def test_schedule_recruit_skips_duplicate_pending_task(monkeypatch):
    from arknights_mower.utils import config
    from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes

    tasks = [SchedulerTask(task_type=TaskTypes.RECRUIT, meta_data="recruit_actions")]
    scheduler = SimpleNamespace(tasks=tasks)
    running = Mock()
    running.is_alive.return_value = True
    config.wake_scheduler.clear()
    try:
        with patch.dict(
            sys.modules,
            {
                "arknights_mower.__main__": SimpleNamespace(base_scheduler=scheduler),
                "arknights_mower.views.task": SimpleNamespace(mower_thread=running),
            },
        ):
            assert recruitment._schedule_recruit() is True
        assert len(tasks) == 1
        assert not config.wake_scheduler.is_set()
    finally:
        config.wake_scheduler.clear()


def test_schedule_recruit_returns_false_when_mower_stopped(monkeypatch):
    from arknights_mower.utils import config

    tasks = []
    scheduler = SimpleNamespace(tasks=tasks)
    running = Mock()
    running.is_alive.return_value = False
    config.wake_scheduler.clear()
    try:
        with patch.dict(
            sys.modules,
            {
                "arknights_mower.__main__": SimpleNamespace(base_scheduler=scheduler),
                "arknights_mower.views.task": SimpleNamespace(mower_thread=running),
            },
        ):
            assert recruitment._schedule_recruit() is False
        assert tasks == []
        assert not config.wake_scheduler.is_set()
    finally:
        config.wake_scheduler.clear()


def test_schedule_recruit_returns_false_without_scheduler(monkeypatch):
    running = Mock()
    running.is_alive.return_value = True
    with patch.dict(
        sys.modules,
        {
            "arknights_mower.__main__": SimpleNamespace(base_scheduler=None),
            "arknights_mower.views.task": SimpleNamespace(mower_thread=running),
        },
    ):
        assert recruitment._schedule_recruit() is False


def test_schedule_recruit_appends_due_task_after_future_task(monkeypatch):
    from datetime import datetime, timedelta

    from arknights_mower.utils import config
    from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes

    future = SchedulerTask(
        time=datetime.now() + timedelta(hours=1),
        task_type=TaskTypes.RECRUIT,
        meta_data="recruit_actions",
    )
    tasks = [future]
    scheduler = SimpleNamespace(tasks=tasks)
    running = Mock()
    running.is_alive.return_value = True
    config.wake_scheduler.clear()
    try:
        with patch.dict(
            sys.modules,
            {
                "arknights_mower.__main__": SimpleNamespace(base_scheduler=scheduler),
                "arknights_mower.views.task": SimpleNamespace(mower_thread=running),
            },
        ):
            assert recruitment._schedule_recruit() is True
        assert len(tasks) == 2
        assert tasks[0] is future
        assert tasks[1].type == TaskTypes.RECRUIT
        assert tasks[1].time <= datetime.now()
        assert config.wake_scheduler.is_set()
    finally:
        config.wake_scheduler.clear()


@pytest.mark.parametrize(
    "attributes",
    [
        {"execution_failure": "执行失败"},
        {"execution_retained": True},
    ],
)
def test_schedule_recruit_appends_due_task_after_retained_failure(
    monkeypatch, attributes
):
    from arknights_mower.utils import config
    from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes

    retained = SchedulerTask(task_type=TaskTypes.RECRUIT, meta_data="recruit_actions")
    for name, value in attributes.items():
        setattr(retained, name, value)
    assert retained.retains_execution
    tasks = [retained]
    scheduler = SimpleNamespace(tasks=tasks)
    running = Mock()
    running.is_alive.return_value = True
    config.wake_scheduler.clear()
    try:
        with patch.dict(
            sys.modules,
            {
                "arknights_mower.__main__": SimpleNamespace(base_scheduler=scheduler),
                "arknights_mower.views.task": SimpleNamespace(mower_thread=running),
            },
        ):
            assert recruitment._schedule_recruit() is True
        assert len(tasks) == 2
        assert tasks[0] is retained
        assert tasks[1].type == TaskTypes.RECRUIT
        assert config.wake_scheduler.is_set()
    finally:
        config.wake_scheduler.clear()
