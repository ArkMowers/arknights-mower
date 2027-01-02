"""Protected HTTP requests reject credentials before accessing instance state."""

from io import BytesIO
from unittest.mock import Mock

import pytest
from flask import Flask, Request
from werkzeug.exceptions import Forbidden

from arknights_mower.utils.web_auth import require_token

# Routes checked neither by a shared credential decorator nor by a guarded
# blueprint, with the boundary their contract defines instead. See Route
# Credential Coverage in docs/subsystems/web-access.md.
ROUTE_BOUNDARY_EXCEPTIONS = {
    "static": "Bundled frontend files are public (Build Asset Caching).",
    "serve_index": "Bundled frontend files are public (Build Asset Caching).",
    "serve_basement_skill": "Resource-package building-skill data files are public.",
    "software_update.progress": "The static software-update progress page is public.",
    "log": "The handler checks the first frame or the local log-read boundary.",
    "ws_chat": "The handler checks the first frame before AI chat access.",
}


@pytest.fixture
def protected_server(monkeypatch):
    import server
    from arknights_mower.solvers import record
    from arknights_mower.utils import (
        config_profiles,
        crash_recovery,
        maa_stage_inventory,
        manager_instances,
        mastery_materials,
        mastery_recommendation,
        resource_version,
        trading_order,
        weekly_stage,
        workshop_automation,
    )
    from arknights_mower.utils.config import gui, weekly_plan_loader
    from arknights_mower.views import config_profiles as profile_routes

    monkeypatch.setattr(server.app, "token", "current-instance", raising=False)
    monkeypatch.setitem(server.app.config, "UPDATES_ENABLED", True)
    forbidden = Mock(side_effect=AssertionError("Unauthorized request accessed state"))
    for owner, name in (
        (Request, "get_json"),
        (config_profiles, "check_generation"),
        (profile_routes, "_execute"),
        (manager_instances, "InstanceController"),
        (resource_version, "check_resource_update"),
        (crash_recovery, "status"),
        (server, "runtime_deployment"),
        (server, "load_state"),
        (record, "get_mood_ratios"),
        (record, "get_trading_history"),
        (trading_order, "TradingOrder"),
        (weekly_plan_loader, "get_weekly_plan_manager"),
        (weekly_stage, "select_latest_activity_stages"),
        (maa_stage_inventory, "load_inventory_snapshot"),
        (mastery_materials, "plan_material_summary"),
        (mastery_recommendation, "get_mastery_recommendations"),
        (workshop_automation, "update_workshop_config"),
        (gui, "load_sidebar"),
        (gui, "save_sidebar"),
        (gui, "load_software_version_display"),
        (gui, "load_software_version_language"),
        (gui, "load_task_settings_layout"),
        (gui, "load_running_log_layout"),
        (gui, "save_appearance"),
    ):
        monkeypatch.setattr(owner, name, forbidden)
    return server.app.test_client(), forbidden


@pytest.mark.parametrize("token", [None, "another-instance"])
@pytest.mark.parametrize(
    "method,path,representation",
    [
        ("GET", "/conf", "json"),
        ("HEAD", "/conf", "json"),
        ("POST", "/conf", "json"),
        ("PATCH", "/conf", "json"),
        ("GET", "/weekly-plans", "json"),
        ("HEAD", "/weekly-plans", "json"),
        ("POST", "/weekly-plans/active", "json"),
        ("GET", "/config-profiles", "json"),
        ("HEAD", "/config-profiles", "json"),
        ("GET", "/config-profiles/export", "json"),
        ("HEAD", "/config-profiles/export", "json"),
        ("POST", "/config-profiles", "json"),
        ("POST", "/config-profiles/example/activate", "json"),
        ("PATCH", "/config-profiles/example", "json"),
        ("POST", "/config-profiles/import", "json"),
        ("POST", "/config-profiles/import", "multipart"),
        ("GET", "/gui/sidebar", "json"),
        ("HEAD", "/gui/sidebar", "json"),
        ("PUT", "/gui/sidebar", "json"),
        ("GET", "/gui/appearance", "json"),
        ("HEAD", "/gui/appearance", "json"),
        ("PUT", "/gui/appearance", "json"),
        ("GET", "/instances", "json"),
        ("HEAD", "/instances", "json"),
        ("POST", "/instances/actions", "json"),
        ("POST", "/submit_feedback", "json"),
        ("GET", "/resource-version", "json"),
        ("HEAD", "/resource-version", "json"),
        ("GET", "/resource-version?local=1", "json"),
        ("HEAD", "/resource-version?local=1", "json"),
        ("GET", "/status", "json"),
        ("HEAD", "/status", "json"),
        ("GET", "/operator", "json"),
        ("GET", "/shop", "json"),
        ("GET", "/item", "json"),
        ("GET", "/item?kind=deer-fodder", "json"),
        ("GET", "/getwatermark", "json"),
        ("GET", "/facility-state", "json"),
        ("GET", "/stage/orundum-efficiency", "json"),
        ("HEAD", "/stage/orundum-efficiency", "json"),
        ("GET", "/stage/latest-activity", "json"),
        ("HEAD", "/stage/latest-activity", "json"),
        ("GET", "/stage/inventory-rules", "json"),
        ("HEAD", "/stage/inventory-rules", "json"),
        ("GET", "/record/getMoodRatios", "json"),
        ("GET", "/report/trading_history", "json"),
        ("GET", "/report/restore-trading-history", "json"),
        ("GET", "/mastery-recommendation-debug", "json"),
        ("POST", "/mastery-t3-summary", "json"),
        ("POST", "/mastery-t3-debug", "json"),
        ("POST", "/workshop-auto-config", "json"),
    ],
)
def test_missing_and_invalid_tokens_precede_parsing_and_instance_access(
    protected_server, token, method, path, representation
):
    client, forbidden = protected_server
    headers = {"X-Mower-Settings": "1", "X-Mower-Config-Generation": "0"}
    if token is not None:
        headers["token"] = token
    arguments = (
        {"data": {"backup": (BytesIO(b"not a backup"), "backup.zip")}}
        if representation == "multipart"
        else {"json": {"name": "unauthorized"}}
    )
    response = client.open(path, method=method, headers=headers, **arguments)
    assert response.status_code == 403
    forbidden.assert_not_called()


def test_current_token_reaches_feedback_without_real_collection_or_mail(monkeypatch):
    import server
    from arknights_mower.agent.tools import submit_issue
    from arknights_mower.utils import config_profiles

    monkeypatch.setattr(server.app, "token", "current-instance", raising=False)
    monkeypatch.setattr(config_profiles, "check_generation", lambda generation: None)
    submit = Mock(return_value="邮件发送成功！")
    monkeypatch.setattr(submit_issue, "submit_issue", submit)
    response = server.app.test_client().post(
        "/submit_feedback",
        headers={"token": "current-instance"},
        json={
            "description": "反馈原始现象和期望",
            "type": "Bug",
            "startTime": "2026-10-20 12:00:00",
            "endTime": "2026-10-20 12:15:00",
        },
    )
    assert response.status_code == 200
    assert response.get_data(as_text=True) == "邮件发送成功！"
    submit.assert_called_once_with(
        "反馈原始现象和期望", "Bug", "2026-10-20 12:00:00", "2026-10-20 12:15:00"
    )


@pytest.mark.parametrize("local_only", [False, True])
def test_current_token_reaches_resource_version_reader(monkeypatch, local_only):
    import server
    from arknights_mower.utils import resource_version

    monkeypatch.setattr(server.app, "token", "current-instance", raising=False)
    monkeypatch.setitem(server.app.config, "UPDATES_ENABLED", True)
    read = Mock(return_value={"current": "installed", "current_metadata": {}})
    monkeypatch.setattr(resource_version, "check_resource_update", read)
    response = server.app.test_client().get(
        "/resource-version" + ("?local=1" if local_only else ""),
        headers={"token": "current-instance"},
    )
    assert response.status_code == 200
    assert response.json["current"] == "installed"
    read.assert_called_once_with(local_only=local_only)


@pytest.mark.parametrize(
    "path,reader",
    [
        ("/record/getMoodRatios", "get_mood_ratios"),
        ("/report/trading_history", "get_trading_history"),
    ],
)
def test_current_token_reaches_record_readers(monkeypatch, path, reader):
    import server
    from arknights_mower.solvers import record

    monkeypatch.setattr(server.app, "token", "current-instance", raising=False)
    read = Mock(return_value=[])
    monkeypatch.setattr(record, reader, read)
    response = server.app.test_client().get(path, headers={"token": "current-instance"})
    assert response.status_code == 200
    assert response.json == []
    read.assert_called_once()


@pytest.fixture
def authenticated_request(monkeypatch):
    import server

    token = "current-instance"
    monkeypatch.setattr(server.app, "token", token, raising=False)
    client = server.app.test_client()

    def request(method, path, **kwargs):
        return client.open(path, method=method, headers={"token": token}, **kwargs)

    return request


def test_current_token_reads_operator_shop_and_fodder_options(
    authenticated_request, monkeypatch
):
    from arknights_mower import data
    from arknights_mower.utils import workshop_fodder

    monkeypatch.setitem(vars(data), "agent_list", ["example operator"])
    monkeypatch.setitem(vars(data), "shop_items", {"example product": {}})
    read_fodder = Mock(return_value=[{"name": "example material"}])
    monkeypatch.setattr(workshop_fodder, "deer_fodder_materials", read_fodder)

    for path, expected in (
        ("/operator", ["example operator"]),
        ("/shop", ["example product"]),
        ("/item?kind=deer-fodder", read_fodder.return_value),
    ):
        response = authenticated_request("GET", path)
        assert (response.status_code, response.json) == (200, expected)
    read_fodder.assert_called_once_with()


def test_current_token_reads_saved_facility_state(authenticated_request, monkeypatch):
    import server

    states = {"room_1_1": {"product": "赤金"}}
    read_state = Mock(return_value={"facility_states": states})
    monkeypatch.setattr(server, "mower_thread", None)
    monkeypatch.setattr(server, "load_state", read_state)

    response = authenticated_request("GET", "/facility-state")
    assert (response.status_code, response.json) == (200, states)
    read_state.assert_called_once_with()


def test_current_token_reads_orundum_efficiency(authenticated_request, monkeypatch):
    from arknights_mower.utils import orundum_efficiency

    read = Mock(return_value={"UR-5": 0.7})
    monkeypatch.setattr(orundum_efficiency, "current_efficiencies", read)
    path = "/stage/orundum-efficiency"
    response = authenticated_request("GET", path)
    assert (response.status_code, response.json) == (200, read.return_value)
    assert authenticated_request("POST", path).status_code == 405
    read.assert_called_once()


def test_current_token_reads_latest_activity(
    authenticated_request, monkeypatch, tmp_path
):
    import server
    from arknights_mower import data
    from arknights_mower.utils import weekly_stage

    stages = [{"code": "TEST-1"}]
    key_mapping = {}
    monkeypatch.setitem(vars(data), "stage_data_full", stages)
    monkeypatch.setitem(vars(data), "key_mapping", key_mapping)
    monkeypatch.setattr(
        server, "get_path", lambda _: tmp_path / "missing-inventory.json"
    )
    select_stages = Mock(return_value=stages)
    build_options = Mock(return_value=[{"value": "TEST-1"}])
    monkeypatch.setattr(weekly_stage, "select_latest_activity_stages", select_stages)
    monkeypatch.setattr(weekly_stage, "build_options", build_options)

    response = authenticated_request("GET", "/stage/latest-activity")
    assert (response.status_code, response.json) == (200, build_options.return_value)
    select_stages.assert_called_once()
    assert select_stages.call_args.args[:2] == (stages, key_mapping)
    build_options.assert_called_once_with(stages, {})


def test_current_token_reaches_trading_history_restore(
    authenticated_request, monkeypatch
):
    from arknights_mower.utils import trading_order

    history = Mock()
    history.restore_history.return_value = "订单记录已恢复"
    create_trading_order = Mock(return_value=history)
    monkeypatch.setattr(trading_order, "TradingOrder", create_trading_order)

    response = authenticated_request("GET", "/report/restore-trading-history")
    assert response.status_code == 200
    assert response.get_data(as_text=True) == "订单记录已恢复"
    create_trading_order.assert_called_once_with()
    history.restore_history.assert_called_once_with()


@pytest.mark.parametrize(
    "method,path,result_field",
    [
        ("GET", "/mastery-recommendation-debug", "result_ops_count"),
        ("POST", "/mastery-t3-debug", "operators_count"),
    ],
)
def test_current_token_reaches_mastery_diagnostics(
    authenticated_request, monkeypatch, tmp_path, method, path, result_field
):
    from arknights_mower.utils import mastery_recommendation
    from arknights_mower.utils import path as mower_path

    recommendations = Mock(return_value={"has_data": True, "operators": [{}]})
    monkeypatch.setattr(
        mastery_recommendation, "get_mastery_recommendations", recommendations
    )
    monkeypatch.setattr(
        mastery_recommendation,
        "_find_skill_data",
        lambda: tmp_path / "missing-skills.json",
    )
    monkeypatch.setattr(
        mower_path, "get_path", lambda _: tmp_path / "missing-inventory.json"
    )

    response = authenticated_request(method, path, json={})
    assert response.status_code == 200
    assert response.json[result_field] == 1
    recommendations.assert_called_once_with()


def test_current_token_reaches_mastery_material_summary(
    authenticated_request, monkeypatch
):
    from arknights_mower.utils import mastery_materials

    summarize = Mock(return_value={"missing": {"example item": 2}})
    monkeypatch.setattr(mastery_materials, "plan_material_summary", summarize)

    response = authenticated_request(
        "POST", "/mastery-t3-summary", json={"planned_skills": ["example skill"]}
    )
    assert response.status_code == 200
    assert response.json["t3_summary"] == summarize.return_value["missing"]
    summarize.assert_called_once_with(["example skill"], [], {})


def test_current_token_reaches_workshop_config(authenticated_request, monkeypatch):
    import server
    from arknights_mower.utils import workshop_automation

    update = Mock(return_value={"changed": True})
    monkeypatch.setattr(workshop_automation, "update_workshop_config", update)
    monkeypatch.setattr(server, "current_workshop_status", lambda: {})
    operators = {
        "book_operators": ["赫拉格"],
        "fodder_operators": [],
        "t5_operators": [],
    }

    response = authenticated_request("POST", "/workshop-auto-config", json=operators)
    assert (response.status_code, response.json) == (
        200,
        {"changed": True, "crafting_status": {}},
    )
    update.assert_called_once_with(explicit=True, **operators)


def _credential_decorator_codes():
    import server

    def wrapper_code(decorator):
        return decorator(lambda: None).__code__

    return {
        wrapper_code(require_token),
        wrapper_code(server.require_log_read),
        wrapper_code(server.require_ai_token),
    }


def _has_credential_decorator(function, codes):
    seen = set()
    while function is not None and id(function) not in seen:
        seen.add(id(function))
        if getattr(function, "__code__", None) in codes:
            return True
        function = getattr(function, "__wrapped__", None)
    return False


def _blueprint_guard_rejects(app, rule, method, codes):
    names = rule.endpoint.split(".")[:-1]
    guards = [
        guard
        for depth in range(1, len(names) + 1)
        for guard in app.before_request_funcs.get(".".join(names[:depth]), ())
    ]
    for guard in guards:
        if _has_credential_decorator(guard, codes):
            return True
        with app.test_request_context(method=method) as context:
            context.request.url_rule = rule
            try:
                guard()
            except Forbidden:
                return True
    return False


def _unprotected_route_methods(app, rule, codes):
    if _has_credential_decorator(app.view_functions[rule.endpoint], codes):
        return []
    methods = rule.methods
    if rule.provide_automatic_options:
        methods = methods - {"OPTIONS"}
    return [
        method
        for method in sorted(methods)
        if not _blueprint_guard_rejects(app, rule, method, codes)
    ]


@pytest.mark.parametrize(
    "registered,expected",
    [
        (["HEAD"], ["HEAD"]),
        (["OPTIONS"], ["OPTIONS"]),
        (["GET"], ["GET", "HEAD"]),
        (["GET", "OPTIONS"], ["GET", "HEAD", "OPTIONS"]),
    ],
)
def test_route_coverage_checks_explicit_methods(registered, expected):
    app = Flask(__name__, static_folder=None)

    def view():
        return "ok"

    app.add_url_rule("/example", view_func=view, methods=registered)
    rule = next(app.url_map.iter_rules())
    codes = {require_token(view).__code__}

    assert _unprotected_route_methods(app, rule, codes) == expected
    app.view_functions[rule.endpoint] = require_token(view)
    assert _unprotected_route_methods(app, rule, codes) == []


def test_every_route_declares_its_credential_boundary(monkeypatch):
    import server

    app = server.app
    monkeypatch.setattr(app, "token", "current-instance", raising=False)
    codes = _credential_decorator_codes()
    rules = list(app.url_map.iter_rules())
    unprotected, unnecessary = [], []
    for rule in rules:
        uncovered_methods = _unprotected_route_methods(app, rule, codes)
        if rule.endpoint in ROUTE_BOUNDARY_EXCEPTIONS:
            if not uncovered_methods:
                unnecessary.append(rule.endpoint)
        elif uncovered_methods:
            unprotected.append(
                f"{','.join(uncovered_methods)} {rule.rule} ({rule.endpoint})"
            )
    assert not unprotected, (
        "Add @require_token, a blueprint guard or a ROUTE_BOUNDARY_EXCEPTIONS "
        "entry with its contract source for: " + "; ".join(sorted(unprotected))
    )
    assert not unnecessary, (
        f"Remove exceptions that now check credentials: {unnecessary}"
    )
    assert set(ROUTE_BOUNDARY_EXCEPTIONS) <= {rule.endpoint for rule in rules}


@pytest.mark.parametrize(
    "configured,supplied,expected",
    [
        (None, None, 200),
        (None, "arbitrary", 200),
        ("", None, 200),
        ("", "arbitrary", 403),
        ("current", None, 403),
        ("current", "another", 403),
        ("current", "current", 200),
    ],
)
def test_shared_guard_preserves_existing_token_configuration(
    configured, supplied, expected
):
    app = Flask(__name__)
    if configured is not None:
        app.token = configured
    reached = Mock(return_value={"ok": True})
    app.add_url_rule("/protected", "protected", require_token(reached))
    headers = {} if supplied is None else {"token": supplied}
    response = app.test_client().get("/protected", headers=headers)
    assert response.status_code == expected
    assert reached.call_count == (1 if expected == 200 else 0)


def test_supervisor_accepts_protected_status_without_reading_operational_state(
    monkeypatch,
):
    import urllib.request
    from urllib.error import HTTPError

    import server
    from arknights_mower.utils import crash_recovery, instance_supervisor

    monkeypatch.setattr(server.app, "token", "current-instance", raising=False)
    forbidden = Mock(side_effect=AssertionError("Probe read operational status"))
    monkeypatch.setattr(crash_recovery, "status", forbidden)
    client = server.app.test_client()
    content = BytesIO()

    def open_status(probe, timeout):
        assert probe.full_url == "http://127.0.0.1:58000/status"
        assert probe.get_method() == "GET"
        headers = dict(probe.header_items())
        assert headers == {"User-agent": instance_supervisor.HTTP_PROBE_USER_AGENT}
        assert timeout == 3
        response = client.get(probe.selector, headers=headers)
        assert response.status_code == 403
        raise HTTPError(
            probe.full_url, response.status_code, "Forbidden", response.headers, content
        )

    opener = Mock()
    opener.open.side_effect = open_status
    monkeypatch.setattr(urllib.request, "build_opener", lambda *_: opener)
    assert instance_supervisor.http_probe(58000, 3)
    assert content.closed
    forbidden.assert_not_called()


@pytest.mark.parametrize("status", [404, 500, 503])
def test_supervisor_does_not_accept_unavailable_status(status, monkeypatch):
    import urllib.request
    from urllib.error import HTTPError

    from arknights_mower.utils import instance_supervisor

    content = BytesIO()
    opener = Mock()
    opener.open.side_effect = HTTPError(
        "http://localhost/status", status, "", {}, content
    )
    monkeypatch.setattr(urllib.request, "build_opener", lambda *_: opener)
    assert not instance_supervisor.http_probe(58000, 3)
    assert content.closed


@pytest.mark.parametrize("failure", [ConnectionRefusedError(), TimeoutError()])
def test_supervisor_rejects_failed_connections(failure, monkeypatch):
    import urllib.request

    from arknights_mower.utils import instance_supervisor

    opener = Mock()
    opener.open.side_effect = failure
    monkeypatch.setattr(urllib.request, "build_opener", lambda *_: opener)
    assert not instance_supervisor.http_probe(58000, 3)


@pytest.fixture
def preflight_server(monkeypatch):
    import server
    from arknights_mower.utils import config_profiles
    from arknights_mower.utils.config import gui
    from arknights_mower.views import config_profiles as profile_routes

    monkeypatch.setattr(server.app, "token", "current-instance", raising=False)
    monkeypatch.setenv("MOWER_DEV_PORT", "5188")
    generation = Mock()
    monkeypatch.setattr(config_profiles, "check_generation", generation)
    access = Mock(return_value={"ok": True})
    for owner, name in (
        (profile_routes, "_execute"),
        (gui, "load_sidebar"),
        (gui, "save_sidebar"),
        (gui, "load_software_version_display"),
        (gui, "load_software_version_language"),
        (gui, "load_task_settings_layout"),
        (gui, "load_running_log_layout"),
        (gui, "save_appearance"),
    ):
        monkeypatch.setattr(owner, name, access)
    return server.app.test_client(), access, generation


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/config-profiles"),
        ("GET", "/config-profiles/export"),
        ("POST", "/config-profiles"),
        ("POST", "/config-profiles/example/activate"),
        ("PATCH", "/config-profiles/example"),
        ("POST", "/config-profiles/import"),
        ("GET", "/gui/sidebar"),
        ("PUT", "/gui/sidebar"),
        ("GET", "/gui/appearance"),
        ("PUT", "/gui/appearance"),
    ],
)
def test_development_preflight_admits_only_the_following_authenticated_request(
    preflight_server, method, path
):
    client, access, generation = preflight_server
    headers = {"Origin": "http://localhost:5188", "Host": "127.0.0.1:58000"}
    response = client.options(
        path,
        headers={
            **headers,
            "Access-Control-Request-Method": method,
            "Access-Control-Request-Headers": "token,content-type,x-mower-settings",
        },
    )
    assert response.status_code == 200
    assert response.headers["Access-Control-Allow-Origin"] == headers["Origin"]
    assert method in response.headers["Access-Control-Allow-Methods"]
    assert "token" in response.headers["Access-Control-Allow-Headers"].lower()
    access.assert_not_called()
    generation.assert_not_called()
    for credentials in ({}, {"token": "wrong-instance"}):
        response = client.open(
            path, method=method, headers={**headers, **credentials}, json={}
        )
        assert response.status_code == 403
        access.assert_not_called()
        generation.assert_not_called()
    response = client.open(
        path,
        method=method,
        headers={
            **headers,
            "token": "current-instance",
            "X-Mower-Settings": "1",
            "X-Mower-Config-Generation": "0",
        },
        json={"sidebar": {}},
    )
    assert response.status_code == 200
    assert access.called


@pytest.mark.parametrize(
    "path,method",
    [
        ("/config-profiles", "POST"),
        ("/gui/sidebar", "PUT"),
        ("/gui/appearance", "PUT"),
        ("/instances/actions", "POST"),
    ],
)
@pytest.mark.parametrize(
    "origin,remote,host,requested",
    [
        (None, "127.0.0.1", "127.0.0.1:58000", None),
        ("http://external.example:5188", "127.0.0.1", "127.0.0.1:58000", None),
        ("http://localhost:5173", "127.0.0.1", "127.0.0.1:58000", None),
        ("http://localhost:5188", "192.0.2.2", "127.0.0.1:58000", None),
        ("http://localhost:5188", "127.0.0.1", "mower.example", None),
        ("http://localhost:5188", "127.0.0.1", "127.0.0.1:58000", "DELETE"),
        ("http://localhost:5188", "127.0.0.1", "127.0.0.1:58000", "OPTIONS"),
    ],
)
def test_preflight_rejects_untrusted_origins_and_unregistered_methods(
    preflight_server, path, method, origin, remote, host, requested
):
    client, access, generation = preflight_server
    headers = {"Host": host, "Access-Control-Request-Method": requested or method}
    if origin is not None:
        headers["Origin"] = origin
    response = client.options(
        path, headers=headers, environ_overrides={"REMOTE_ADDR": remote}
    )
    assert response.status_code == 403
    access.assert_not_called()
    generation.assert_not_called()


@pytest.mark.parametrize("path", ["/config-profiles", "/gui/sidebar", "/instances"])
@pytest.mark.parametrize("boundary", ["empty_token", "missing_origin_checker"])
def test_development_preflight_requires_an_authenticated_local_session(
    preflight_server, monkeypatch, path, boundary
):
    client, access, generation = preflight_server
    if boundary == "empty_token":
        monkeypatch.setattr(client.application, "token", "")
    else:
        monkeypatch.delitem(client.application.config, "WEB_UI_ORIGIN_ALLOWED")
    response = client.options(
        path,
        headers={
            "Origin": "http://localhost:5188",
            "Host": "127.0.0.1:58000",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert response.status_code == 403
    access.assert_not_called()
    generation.assert_not_called()


@pytest.mark.parametrize("token", [None, "another-instance", "current-instance"])
@pytest.mark.parametrize("snapshot", [False, True])
def test_plan_validation_roster_warnings_keep_token_boundary(
    monkeypatch, token, snapshot
):
    import server
    from arknights_mower.utils import schedule_roster
    from arknights_mower.utils.plan import Plan, PlanConfig, Room

    monkeypatch.setattr(server.app, "token", "current-instance", raising=False)
    roster_check = Mock(return_value="未持有干员")
    monkeypatch.setattr(schedule_roster, "validate_owned_operators", roster_check)
    global_plan = {
        "default_plan": Plan(
            {"central": [Room("能天使", "", [])]},
            PlanConfig("", "", "", workaholic="能天使"),
        ),
        "backup_plans": [],
    }
    build = Mock(return_value=global_plan)
    monkeypatch.setattr(server, "build_global_plan", build)
    headers = {"token": token} if token else {}
    body = {"plan": {"plan1": {}}, "operatorMode": "cache"} if snapshot else {}
    response = server.app.test_client().post(
        "/validate-plan", json=body, headers=headers
    )
    if token == "current-instance":
        assert response.status_code == 200
        assert response.json["success"]
        assert "未持有干员" in response.json["warnings"][0]
        roster_check.assert_called_once()
    else:
        assert response.status_code == 403
        build.assert_not_called()
        roster_check.assert_not_called()
