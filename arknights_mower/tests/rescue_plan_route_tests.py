"""救急排班读写与导入仅更新自己的配置。"""

import io
import json
from unittest.mock import MagicMock

import pytest

import server
from arknights_mower.utils import config


@pytest.fixture
def client(monkeypatch, tmp_path):
    from arknights_mower.utils import schedule_roster

    monkeypatch.setattr(
        schedule_roster, "get_path", lambda _: tmp_path / "cultivate.json"
    )
    monkeypatch.setattr(config, "conf", config.Conf())
    monkeypatch.setattr(config, "plan", config.PlanModel())
    monkeypatch.setattr(config, "rescue_plan", config.PlanModel())
    monkeypatch.setattr(config, "save_rescue_plan", MagicMock())
    monkeypatch.setattr(config, "save_conf", MagicMock())
    monkeypatch.setattr(config, "save_plan", MagicMock())
    monkeypatch.setattr(server.app, "token", "rescue-route", raising=False)
    return server.app.test_client()


@pytest.mark.parametrize("url", ["/plan", "/rescue-plan"])
@pytest.mark.parametrize("imported", [False, True])
def test_saved_plan_rejects_another_pages_old_revision(client, url, imported):
    headers = {"token": "rescue-route"}
    other = "/plan" if url == "/rescue-plan" else "/rescue-plan"
    save = config.save_rescue_plan if url == "/rescue-plan" else config.save_plan

    def load(path):
        return client.get(
            path, query_string={"include_revision": 1}, headers=headers
        ).json

    first = load(url)
    second = load(url)
    other_revision = load(other)["plan_revision"]
    revision = first.pop("plan_revision")
    assert second.pop("plan_revision") == revision
    assert client.get(url, headers=headers).json == first
    first["plan1"]["central"] = {"plans": [{"agent": "阿米娅"}]}
    if imported:
        updated = client.post(
            "/import?rescue=1" if url == "/rescue-plan" else "/import",
            data={"img": (io.BytesIO(json.dumps(first).encode()), "plan.json")},
            headers=headers,
        )
        assert updated.get_data(as_text=True) == "排班已加载"
        new_revision = load(url)["plan_revision"]
    else:
        updated = client.post(
            url, query_string={"plan_revision": revision}, json=first, headers=headers
        )
        assert updated.status_code == 200
        new_revision = updated.json["plan_revision"]
        assert new_revision == load(url)["plan_revision"]
    assert new_revision != revision
    second["conf"]["ling_xi"] = 2
    rejected = client.post(
        url, query_string={"plan_revision": revision}, json=second, headers=headers
    )
    assert rejected.status_code == 409
    assert rejected.json["error"] == "plan_changed"
    save.assert_called_once()
    saved = client.get(url, headers=headers).json
    assert saved["plan1"]["central"]["plans"][0]["agent"] == "阿米娅"
    assert saved["conf"]["ling_xi"] == first["conf"]["ling_xi"]
    assert "plan_revision" not in saved
    assert load(other)["plan_revision"] == other_revision
    saved["conf"]["ling_xi"] = 2
    assert (
        client.post(
            url,
            query_string={"plan_revision": new_revision},
            json=saved,
            headers=headers,
        ).status_code
        == 200
    )


@pytest.mark.parametrize("url", ["/plan", "/rescue-plan"])
def test_plan_revision_head_is_read_only(client, monkeypatch, url):
    def forbidden(*args, **kwargs):
        pytest.fail("读取排班元数据时解析了写入内容")

    headers = {"token": "rescue-route"}
    path = f"{url}?include_revision=1"
    document = client.get(path, headers=headers)
    monkeypatch.setattr(server.app.request_class, "get_json", forbidden)
    response = client.head(path, headers=headers)
    assert response.status_code == 200
    assert response.content_length == len(document.data)
    assert response.data == b""
    config.save_plan.assert_not_called()
    config.save_rescue_plan.assert_not_called()


@pytest.mark.parametrize(
    ("method", "url"),
    [
        ("GET", "/plan"),
        ("HEAD", "/plan"),
        ("POST", "/plan"),
        ("GET", "/rescue-plan"),
        ("HEAD", "/rescue-plan"),
        ("POST", "/rescue-plan"),
        ("PATCH", "/conf"),
    ],
)
@pytest.mark.parametrize("token", [None, "wrong"])
def test_plan_revision_requires_token_before_read_or_save(
    client, monkeypatch, url, method, token
):
    def forbidden(*args, **kwargs):
        pytest.fail("未授权请求读取或写入排班")

    monkeypatch.setattr(server, "_plan_revision", forbidden)
    monkeypatch.setattr(server.app.request_class, "get_json", forbidden)
    response = client.open(
        url,
        method=method,
        query_string={"include_revision": 1, "plan_revision": "old"},
        headers={"token": token} if token else {},
    )
    assert response.status_code == 403
    config.save_conf.assert_not_called()
    config.save_plan.assert_not_called()
    config.save_rescue_plan.assert_not_called()


def test_imported_advanced_settings_reject_stale_patch_before_parsing(
    client, monkeypatch
):
    def forbidden(*args, **kwargs):
        pytest.fail("旧版排班的设置不应进入配置解析")

    headers = {"token": "rescue-route"}
    revision = client.get("/plan?include_revision=1", headers=headers).json[
        "plan_revision"
    ]
    payload = {"plan1": {}, "advanced_settings": {"drone_count_limit": 150}}
    imported = client.post(
        "/import",
        data={"img": (io.BytesIO(json.dumps(payload).encode()), "plan.json")},
        headers=headers,
    )
    assert imported.get_data(as_text=True) == "排班已加载"
    config.save_conf.assert_called_once()
    with monkeypatch.context() as patch:
        patch.setattr(server.app.request_class, "get_json", forbidden)
        rejected = client.patch(
            "/conf",
            query_string={"plan_revision": revision},
            headers=headers,
            json={"drone_count_limit": 70},
        )
    assert rejected.status_code == 409
    assert rejected.json["error"] == "plan_changed"
    exported = client.get("/export-json", headers=headers).json
    assert exported["advanced_settings"]["drone_count_limit"] == 150
    config.save_conf.assert_called_once()
    config.save_plan.assert_called_once()


@pytest.mark.parametrize("versioned", [True, False])
def test_current_and_legacy_config_patch_preserve_plan(client, monkeypatch, versioned):
    from arknights_mower.utils.config import weekly_plan_loader

    monkeypatch.setattr(weekly_plan_loader, "get_weekly_plan_manager", MagicMock())
    headers = {"token": "rescue-route"}
    revision = client.get("/plan?include_revision=1", headers=headers).json[
        "plan_revision"
    ]
    response = client.patch(
        "/conf",
        query_string={"plan_revision": revision} if versioned else {},
        headers=headers,
        json={"drone_count_limit": 70},
    )
    assert response.status_code == 200
    assert response.json["drone_count_limit"] == 70
    assert config.conf.drone_count_limit == 70
    config.save_conf.assert_called_once()
    config.save_plan.assert_not_called()
    config.save_rescue_plan.assert_not_called()


@pytest.mark.parametrize("imported", [False, True])
def test_rescue_write_and_import_do_not_replace_normal_schedule(client, imported):
    payload = {
        "plan1": {"central": {"plans": [{"agent": "红"}]}},
        "backup_plans": [
            {"name": "设施变化", "plan": {}, "conf": {}, "task": {}, "trigger": {}}
        ],
    }
    normal = config.plan.model_dump()
    if imported:
        response = client.post(
            "/import?rescue=1",
            data={"img": (io.BytesIO(json.dumps(payload).encode()), "rescue.json")},
            headers={"token": "rescue-route"},
        )
    else:
        response = client.post(
            "/rescue-plan", json=payload, headers={"token": "rescue-route"}
        )
    assert response.status_code == 200
    saved = client.get("/rescue-plan", headers={"token": "rescue-route"}).get_json()
    assert saved["plan1"]["central"]["plans"][0]["agent"] == "红"
    assert saved["backup_plans"][0]["name"] == "设施变化"
    assert config.plan.model_dump() == normal
    config.save_plan.assert_not_called()
    config.save_conf.assert_not_called()
    config.save_rescue_plan.assert_called_once()


def test_save_failure_preserves_rescue_roster(client):
    original = config.rescue_plan
    config.save_rescue_plan.side_effect = OSError("readonly")
    with pytest.raises(OSError):
        server._save_rescue_plan(
            config.PlanModel(plan1={"central": {"plans": [{"agent": "红"}]}})
        )
    assert config.rescue_plan is original


@pytest.mark.parametrize(
    "url,method",
    [
        ("/rescue-plan", "GET"),
        ("/rescue-plan", "POST"),
        ("/rescue-plan/validate", "POST"),
        ("/import?rescue=1", "POST"),
        ("/dialog/save/img?rescue=1", "POST"),
    ],
)
@pytest.mark.parametrize("token", [None, "wrong"])
def test_rescue_routes_reject_missing_or_invalid_token_before_work(
    client, monkeypatch, url, method, token
):
    def forbidden(*args, **kwargs):
        pytest.fail("未授权请求读取或写入救急排班")

    monkeypatch.setattr(config, "save_rescue_plan", forbidden)
    monkeypatch.setattr(server, "build_global_plan", forbidden)
    response = client.open(
        url, method=method, headers={"token": token} if token else {}
    )
    assert response.status_code == 403


@pytest.mark.parametrize("token", [None, "wrong"])
def test_editor_empty_json_validation_rejects_token_before_parsing(
    client, monkeypatch, token
):
    def forbidden(*args, **kwargs):
        pytest.fail("未授权验证请求开始解析或校验")

    monkeypatch.setattr(server.app.request_class, "get_json", forbidden)
    monkeypatch.setattr(server, "build_global_plan", forbidden)
    monkeypatch.setattr(server, "Operators", forbidden)
    response = client.post(
        "/rescue-plan/validate",
        json={},
        headers={"token": token} if token else {},
    )
    assert response.status_code == 403


def test_editor_empty_json_validates_saved_rescue_inheritance_without_mutation(client):
    config.plan = config.PlanModel(
        plan1={
            "central": {"plans": [{"agent": "能天使", "replacement": ["芬"]}]},
            "room_1_1": {
                "name": "制造站",
                "product": "gold",
                "plans": [
                    {"agent": "夜烟", "replacement": ["香草"]},
                    {"agent": "杰西卡", "replacement": ["克洛丝"]},
                ],
            },
            "recycle": {
                "plans": [
                    {"agent": "国度", "replacement": ["旅骨"]},
                    {"agent": "行铃", "replacement": ["旅骨"]},
                ]
            },
        },
        facility_levels={"central": 5, "room_1_1": 2, "recycle": 3},
    )
    config.rescue_plan = config.PlanModel(
        plan1={
            "central": {"plans": [{"agent": "红", "replacement": []}]},
            "room_1_1": {"plans": [{"agent": ""}]},
        }
    )
    original = tuple(
        model.model_dump() for model in (config.conf, config.plan, config.rescue_plan)
    )
    response = client.post(
        "/rescue-plan/validate", json={}, headers={"token": "rescue-route"}
    )
    assert response.status_code == 200
    assert response.json["success"], response.json
    assert response.json.get("status") != "incomplete"
    assert "resolvedPlan" not in response.json
    assert (
        tuple(
            model.model_dump()
            for model in (config.conf, config.plan, config.rescue_plan)
        )
        == original
    )
    config.save_plan.assert_not_called()
    config.save_conf.assert_not_called()
    config.save_rescue_plan.assert_not_called()


@pytest.mark.parametrize("backup_source", ["normal", "rescue", None])
def test_validation_defers_conditional_plans_and_rejects_product_mismatch(
    client, monkeypatch, backup_source
):
    from types import SimpleNamespace

    from arknights_mower.utils.plan import Room

    normal = SimpleNamespace(
        plan={"room_1_1": [Room("红", "", [], "贸易站")]},
        products={"room_1_1": "lmd"},
        backup_plans=[object()] if backup_source == "normal" else [],
        init_and_validate=lambda: None,
    )
    monkeypatch.setattr(server, "build_global_plan", lambda **kwargs: {})
    monkeypatch.setattr(server, "Operators", lambda plan: normal)
    config.rescue_plan = config.PlanModel(
        plan1={
            "room_1_1": {
                "name": "贸易站",
                "product": "orundum",
                "plans": [{"agent": "砾"}],
            }
        },
        backup_plans=(
            [{"name": "条件", "plan": {}, "conf": {}, "task": {}, "trigger": {}}]
            if backup_source == "rescue"
            else []
        ),
    )
    before = config.conf.model_dump()
    response = client.post(
        "/rescue-plan/validate", headers={"token": "rescue-route"}
    ).get_json()
    if backup_source:
        assert response["success"]
        assert response["status"] == "incomplete"
        assert "初始化实测后" in response["message"]
    else:
        assert not response["success"]
        assert "room_1_1 产物不一致" in response["message"]
    assert config.conf.model_dump() == before
    config.save_conf.assert_not_called()
    config.save_plan.assert_not_called()


@pytest.mark.parametrize(
    "invalid, expected",
    [
        ("duplicate", "重复"),
        ("replacement", "替换干员"),
        ("backup_name", "无效"),
        ("backup_duplicate", "重复"),
    ],
)
@pytest.mark.parametrize("conditional", [False, True])
def test_rescue_validation_checks_own_roster_before_conditional_deferral(
    client, monkeypatch, invalid, expected, conditional
):
    from types import SimpleNamespace

    from arknights_mower.utils.plan import Room

    normal = SimpleNamespace(
        plan={
            "room_1_1": [Room("芬", "", [], "制造站")],
            "central": [Room("红", "", [])],
            "recycle": [Room("砾", "", []), Room("斑点", "", [])],
        },
        products={},
        backup_plans=[object()] if conditional else [],
        init_and_validate=lambda: None,
    )
    monkeypatch.setattr(server, "build_global_plan", lambda **kwargs: {})
    monkeypatch.setattr(server, "Operators", lambda plan: normal)
    payload = {
        "plan1": {
            "room_1_1": {"name": "制造站", "plans": [{"agent": "香草"}]},
            "central": {"plans": [{"agent": "杜林"}]},
            "recycle": {"plans": [{"agent": "黑角"}, {"agent": "夜刀"}]},
        }
    }
    if invalid == "missing_left":
        del payload["plan1"]["room_1_1"]
    elif invalid == "empty_left":
        payload["plan1"]["room_1_1"]["plans"][0]["agent"] = ""
    elif invalid == "duplicate":
        payload["plan1"]["central"]["plans"][0]["agent"] = "香草"
    elif invalid == "replacement":
        payload["plan1"]["central"]["plans"][0]["replacement"] = ["不存在"]
    elif invalid == "backup_empty_left":
        payload["backup_plans"] = [
            {
                "name": "条件",
                "plan": {"room_1_1": {"name": "制造站", "plans": [{"agent": ""}]}},
            }
        ]
    else:
        rows = (
            [{"agent": "不存在"}]
            if invalid == "backup_name"
            else [{"agent": "初雪"}, {"agent": "初雪"}]
        )
        payload["backup_plans"] = [
            {"name": "条件", "trigger": {}, "plan": {"recycle": {"plans": rows}}}
        ]
    config.rescue_plan = config.PlanModel(**payload)
    response = client.post(
        "/rescue-plan/validate", headers={"token": "rescue-route"}
    ).get_json()
    assert response["success"] is False
    assert expected in response["message"]
    config.save_conf.assert_not_called()


@pytest.mark.parametrize("room", ["meeting", "contact", "recycle", "factory", "train"])
@pytest.mark.parametrize("blank", [False, True])
@pytest.mark.parametrize("conditional", [False, True])
def test_rescue_validation_preserves_working_and_specialized_room_rules(
    client, monkeypatch, room, blank, conditional
):
    from types import SimpleNamespace

    from arknights_mower.utils.plan import Room

    normal = SimpleNamespace(
        plan={
            "room_1_1": [Room("芬", "", [], "制造站")],
            "central": [Room("红", "", [])],
            room: [Room("砾", "", [])],
        },
        products={},
        backup_plans=[object()] if conditional else [],
        init_and_validate=lambda: None,
    )
    monkeypatch.setattr(server, "build_global_plan", lambda **kwargs: {})
    monkeypatch.setattr(server, "Operators", lambda plan: normal)
    payload = {
        "room_1_1": {"name": "制造站", "plans": [{"agent": "香草"}]},
        "central": {"plans": [{"agent": "杜林"}]},
    }
    if blank:
        payload[room] = {"plans": [{"agent": ""}]}
    config.rescue_plan = config.PlanModel(plan1=payload)
    response = client.post(
        "/rescue-plan/validate", headers={"token": "rescue-route"}
    ).get_json()
    assert response["success"] is True, response
    assert (response.get("status") == "incomplete") is conditional
    config.save_conf.assert_not_called()
    config.save_plan.assert_not_called()


@pytest.mark.parametrize("conditional", [False, True])
def test_editor_validation_reports_rescue_roster_and_training_warnings(
    client, monkeypatch, conditional
):
    from arknights_mower.tests.schedule_roster_tests import write_training_roster
    from arknights_mower.utils import schedule_roster

    path = schedule_roster.get_path("@app/tmp/cultivate.json")
    write_training_roster(path, level=6)
    refresh = MagicMock(
        side_effect=AssertionError("rescue validation requested Skland")
    )
    monkeypatch.setattr(
        "arknights_mower.solvers.cultivate_depot.cultivate.start", refresh
    )
    config.plan = config.PlanModel(
        plan1={"central": {"plans": [{"agent": "能天使", "replacement": ["芬"]}]}}
    )
    config.rescue_plan = config.PlanModel(
        plan1={
            "central": {"plans": [{"agent": "清流"}]},
            "train": {"plans": [{"agent": "年"}, {"agent": "能天使"}]},
        },
        backup_plans=[{"name": "条件副表", "plan": {}, "trigger": {}}]
        if conditional
        else [],
    )
    response = client.post("/rescue-plan/validate", headers={"token": "rescue-route"})
    assert response.status_code == 200
    result = response.json
    assert result["success"], result
    assert "未持有以下排班干员：清流" in result["warnings"][0]
    assert "基础技能仅 6 级" in result["warnings"][0]
    assert "上述情况可能会导致 Mower 无法正常运行。" in result["warnings"][0]
    if conditional:
        assert result["status"] == "incomplete"
    config.save_plan.assert_not_called()
    config.save_conf.assert_not_called()
    config.save_rescue_plan.assert_not_called()
    refresh.assert_not_called()
