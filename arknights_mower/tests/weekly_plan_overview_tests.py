from unittest.mock import patch

import pytest
import yaml

import server
from arknights_mower import data
from arknights_mower.utils import config
from arknights_mower.utils.config import app_state, weekly_plan_loader


@pytest.fixture
def weekly_manager(tmp_path, monkeypatch):
    path = tmp_path / "weekly_plans.yml"
    state = tmp_path / "state.json"
    monkeypatch.setattr(weekly_plan_loader.WeeklyPlanManager, "WEEKLY_PLANS_FILE", path)
    monkeypatch.setattr(app_state, "STATE_FILE", state)
    monkeypatch.setattr(config, "conf", config.conf.model_copy(deep=True))
    return weekly_plan_loader.WeeklyPlanManager()


def test_refresh_keeps_regular_plan_after_manual_selection(weekly_manager, monkeypatch):
    from arknights_mower.utils import config_profiles

    monkeypatch.setattr(weekly_plan_loader, "_weekly_plan_manager", weekly_manager)
    monkeypatch.setattr(config_profiles, "current_generation", lambda: "0")
    monkeypatch.setattr(server.app, "token", "weekly-token", raising=False)
    monkeypatch.setattr(weekly_manager, "_current_server_timestamp", lambda: 201)
    monkeypatch.setattr(
        data,
        "stage_data_full",
        [{"id": "1-7", "stageType": "MAIN"}, {"id": "AP-5", "stageType": "DAILY"}],
    )
    regular = ["Annihilation", "AP-5", "1-7"]
    plans = {
        "plans": {
            "常规": [{"weekday": "周一", "stage": regular}],
            "活动": [{"weekday": "周一", "stage": ["ACT-1"]}],
        },
        "activity_fallbacks": {"常规": "活动", "活动": "常规"},
        "activity_fallback_end_times": {"常规": 200, "活动": 300},
    }
    weekly_manager._write_weekly_plans(plans)
    assert weekly_manager.set_active_plan("活动")
    client = server.app.test_client()
    headers = {"token": "weekly-token"}
    selected = client.post(
        "/weekly-plans/active", json={"active": "常规"}, headers=headers
    ).json
    assert selected["active"] == "常规"
    state = app_state.STATE_FILE.read_bytes()
    overview = client.get("/weekly-plans", headers=headers).json
    assert overview["activity_plan_end_times"] == {"活动": 300}
    assert weekly_manager._read_weekly_plans() == plans
    for _ in range(2):
        conf = client.get("/conf", headers=headers).json
        assert conf["maa_weekly_plan_active"] == "常规"
        assert conf["maa_weekly_plan"][0]["stage"] == regular
        assert app_state.STATE_FILE.read_bytes() == state
    assert selected["activity_plan_end_times"] == {"活动": 300}
    assert weekly_manager._read_weekly_plans() == {
        **plans,
        "activity_fallback_end_times": {"活动": 300},
    }


def test_regular_plan_keeps_custom_switch_and_can_use_next_activity(
    weekly_manager, monkeypatch
):
    monkeypatch.setattr(data, "stage_data_full", [{"code": "1-7", "stageType": "MAIN"}])
    weekly_manager._write_weekly_plans(
        {
            "plans": {
                "常规": [{"weekday": "周一", "stage": ["1-7"]}],
                "目标": [{"weekday": "周一", "stage": ["Annihilation"]}],
            },
            "activity_fallbacks": {"常规": "目标"},
            "activity_fallback_end_times": {"常规": 200},
        }
    )
    assert weekly_manager.set_active_plan("常规")
    assert weekly_manager.set_activity_fallback("常规", "目标", switch_time=250)
    assert "activity_fallback_end_times" not in weekly_manager._read_weekly_plans()
    assert weekly_manager.maybe_switch_expired_activity_plan(now=201) is None
    assert (
        weekly_manager.maybe_switch_expired_activity_plan(now=250)["target"] == "目标"
    )

    assert weekly_manager.set_activity_fallback("常规", "目标", switch_time=None)
    stage = {
        "id": "ACT-1",
        "stageType": "ACTIVITY",
        "endTs": {"startTs": 300, "endTs": 400},
    }
    monkeypatch.setattr(data, "stage_data_full", [stage])
    assert weekly_manager.create_or_update_plan(
        "常规", [{"weekday": "周一", "stage": ["1-7", "ACT-1"]}]
    )
    assert weekly_manager.maybe_switch_expired_activity_plan(now=399) is None
    assert (
        weekly_manager.maybe_switch_expired_activity_plan(now=400)["target"] == "目标"
    )
    assert weekly_manager.get_plan("常规")[0]["stage"] == ["1-7"]


def test_legacy_switch_stays_bound_to_previous_activity_after_refresh(
    weekly_manager, monkeypatch
):
    stages = [{"id": "1-7", "stageType": "MAIN"}]
    monkeypatch.setattr(data, "stage_data_full", stages)
    weekly_manager._write_weekly_plans(
        {
            "plans": {
                "常规": [{"weekday": "周一", "stage": ["1-7"]}],
                "目标": [{"weekday": "周一", "stage": ["AP-5"]}],
            },
            "activity_fallbacks": {"常规": "目标"},
            "activity_fallback_end_times": {"常规": 200},
            "activity_fallback_switch_times": {"常规": 250},
        }
    )
    assert weekly_manager.set_active_plan("常规")
    assert weekly_manager.maybe_switch_expired_activity_plan(now=201) is None
    assert weekly_manager.get_activity_fallback_switch_times() == {"常规": 250}
    saved = weekly_manager._read_weekly_plans()
    assert saved["activity_switch_bound_ends"] == {"常规": 200}
    assert "activity_fallback_end_times" not in saved
    stages.append(
        {
            "id": "NEW-1",
            "stageType": "ACTIVITY",
            "endTs": {"startTs": 300, "endTs": 400},
        }
    )
    monkeypatch.setattr(weekly_manager, "_current_server_timestamp", lambda: 301)
    assert weekly_manager.create_or_update_plan(
        "常规", [{"weekday": "周一", "stage": ["1-7", "NEW-1"]}]
    )
    assert weekly_manager.maybe_switch_expired_activity_plan(now=301) is None
    assert weekly_manager.get_activity_fallback_switch_times() == {}
    assert weekly_manager.get_active_plan_key() == "常规"
    assert (
        weekly_manager.maybe_switch_expired_activity_plan(now=400)["target"] == "目标"
    )


@pytest.mark.parametrize("extra", [[], [{"id": "ACT-1", "stageType": "ACTIVITY"}]])
def test_legacy_deadline_survives_missing_activity_window(weekly_manager, extra):
    stages = [{"id": "1-7", "stageType": "MAIN"}, *extra]
    weekly_manager._write_weekly_plans(
        {
            "plans": {
                "活动": [{"weekday": "周一", "stage": ["1-7", "ACT-1"]}],
                "常规": [{"weekday": "周一", "stage": ["Annihilation"]}],
            },
            "activity_fallbacks": {"活动": "常规", "常规": "活动"},
            "activity_fallback_end_times": {"活动": 200, "常规": 100},
        }
    )
    assert weekly_manager.set_active_plan("活动")
    assert weekly_manager.get_activity_plan_end_times(stages) == {"活动": 200}
    assert weekly_manager.maybe_switch_expired_activity_plan(stages, now=199) is None
    assert (
        weekly_manager.maybe_switch_expired_activity_plan(stages, now=200)["target"]
        == "常规"
    )
    assert weekly_manager.maybe_switch_expired_activity_plan(stages, now=201) is None
    assert weekly_manager.get_active_plan_key() == "常规"


def test_switch_times_and_fallbacks_use_the_same_plan_data(weekly_manager):
    def snapshot(source, timestamp):
        return {
            "plans": {"活动": [], "复刻": [], "常规": []},
            "activity_fallbacks": {source: "常规"},
            "activity_fallback_switch_times": {source: timestamp},
        }

    with patch.object(
        weekly_manager,
        "_read_weekly_plans",
        side_effect=[snapshot("活动", 199), snapshot("复刻", 250)],
    ):
        assert weekly_manager.get_activity_fallback_switch_times() == {"活动": 199}
        assert weekly_manager.get_activity_fallback_switch_times() == {"复刻": 250}


def test_weekly_overview_reads_one_fresh_plan_file_per_request(
    weekly_manager, monkeypatch
):
    path = weekly_manager.WEEKLY_PLANS_FILE
    state = app_state.STATE_FILE
    monkeypatch.setattr(weekly_plan_loader, "_weekly_plan_manager", weekly_manager)
    monkeypatch.setattr(server.app, "token", "overview-token", raising=False)
    client = server.app.test_client()
    stage = {
        "id": "ACT-1",
        "stageType": "ACTIVITY",
        "endTs": {"startTs": 100, "endTs": 200},
    }
    monkeypatch.setattr(data, "stage_data_full", [stage])
    plans = {
        "plans": {"活动": [{"weekday": "周一", "stage": ["ACT-1"]}], "默认": []},
        "growth_chip_farming": {"活动": False, "默认": 1, "已删除": True},
        "inventory_configs": {"活动": {"enabled": True}},
        "activity_binding_revisions": {"活动": "rev1"},
        "activity_fallbacks": {"活动": "默认", "默认": "默认", "已删除": "活动"},
        "activity_fallback_switch_times": {"活动": "199", "默认": 201},
        "activity_fallback_end_times": {"活动": 180},
    }

    def overview():
        before = path.read_bytes(), state.read_bytes()
        with patch.object(
            weekly_manager,
            "_read_weekly_plans",
            wraps=weekly_manager._read_weekly_plans,
        ) as read:
            response = client.get("/weekly-plans", headers={"token": "overview-token"})
        assert response.status_code == 200
        read.assert_called_once_with()
        assert (path.read_bytes(), state.read_bytes()) == before
        return response.json

    state.write_text('{"active_weekly_plan": " 活动 "}', encoding="utf-8")
    path.write_text(yaml.safe_dump(plans, sort_keys=False), encoding="utf-8")
    assert overview() == {
        "active": "活动",
        "plans": ["活动", "默认"],
        "growth_chip_farming": {"活动": False},
        "inventory_config": {
            "enabled": True,
            "limit_rules": [],
            "ratio_rules": [],
            "binding_revision": "rev1",
        },
        "activity_fallbacks": {"活动": "默认"},
        "activity_fallback_switch_times": {"活动": 199},
        "activity_plan_end_times": {"活动": 200},
    }

    plans["activity_binding_revisions"]["活动"] = "rev2"
    path.write_text(yaml.safe_dump(plans, sort_keys=False), encoding="utf-8")
    monkeypatch.setattr(data, "stage_data_full", [])
    refreshed = overview()
    assert refreshed["inventory_config"]["binding_revision"] == "rev2"
    assert refreshed["activity_plan_end_times"] == {"活动": 180}

    state.write_text('{"active_weekly_plan": "已删除"}', encoding="utf-8")
    fallback = overview()
    assert fallback["active"] == "默认"
    assert fallback["inventory_config"] == {
        "enabled": False,
        "limit_rules": [],
        "ratio_rules": [],
    }
