"""Focused offline tests for recruitment base staffing, pool roster and overview auth boundary."""

import pickle
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask

from arknights_mower.solvers import record
from arknights_mower.utils import recruitment_base
from arknights_mower.utils.operators import Operator
from arknights_mower.views import recruitment


@pytest.fixture(autouse=True)
def reset_saved_cache(income_db, monkeypatch):
    recruitment_base._saved_cache.update(key=None, payload=None)
    monkeypatch.setattr(recruitment_base, "get_path", lambda _: income_db)


def test_live_staffing_projects_mood_rate_office_plan_and_pool_roster(monkeypatch):
    import arknights_mower.__main__ as main_mod
    from arknights_mower.utils import building_skills, config, mastery_recommendation
    from arknights_mower.views import task as task_view

    now = datetime(2026, 11, 18, 12, 0, 0)
    pramanix = Operator(
        "圣聆初雪",
        "contact",
        current_room="contact",
        current_index=0,
        mood=22.0,
        depletion_rate=0.5,
        time_stamp=now - timedelta(hours=2),
    )
    silverash = Operator(
        "凛御银灰",
        "central",
        current_room="central",
        current_index=0,
        mood=20.0,
        depletion_rate=0.75,
        time_stamp=now - timedelta(hours=4),
    )
    fake_op_data = SimpleNamespace(
        operators={
            "圣聆初雪": pramanix,
            "凛御银灰": silverash,
            "梓兰": Operator("梓兰", "", current_room="", mood=17.5, time_stamp=now),
            "阿米娅": Operator("阿米娅", "", current_room=""),
        },
        facility_levels={"contact": 3, "central": 5},
        all_dorms=lambda: [],
    )
    fake_scheduler = SimpleNamespace(
        _state_restore_complete=True,
        op_data=fake_op_data,
    )
    monkeypatch.setattr(main_mod, "base_scheduler", fake_scheduler, raising=False)
    monkeypatch.setattr(
        task_view,
        "mower_thread",
        SimpleNamespace(is_alive=lambda: True),
        raising=False,
    )
    monkeypatch.setattr(
        config,
        "plan",
        SimpleNamespace(
            model_dump=lambda **_: {
                "plan1": {
                    "contact": {
                        "plans": [
                            {
                                "agent": "圣聆初雪",
                                "replacement": ["艾雅法拉", "梓兰", "Free"],
                            }
                        ]
                    }
                },
                "facility_levels": {"contact": 3},
            }
        ),
    )
    monkeypatch.setattr(
        building_skills,
        "load_skill_snapshot",
        lambda: {
            "has_data": True,
            "operators": [
                {"name": "圣聆初雪", "owned": True, "phase": 2, "level": 60},
                {"name": "凛御银灰", "owned": True, "phase": 2, "level": 90},
            ],
            "base_conditions": {"recruits": 2, "dormLevel": 5},
        },
    )
    monkeypatch.setattr(
        mastery_recommendation,
        "get_cultivate_snapshot",
        lambda: {
            "data": {
                "characters": [
                    {"id": "char_103_angel", "potentialRank": 5},
                    {"id": "char_376_therex", "potentialRank": 2},
                ]
            }
        },
    )
    with record._conn() as conn:
        conn.execute(
            "INSERT INTO inventory(item_name, count) VALUES (?, ?)", ("加急许可", 19)
        )
        conn.execute(
            "INSERT INTO workshop_inventory_updates(item_name, observed_at) VALUES (?, ?)",
            ("加急许可", 1793102400),
        )
        conn.commit()

    snapshot = recruitment_base.query_base_staffing(now=now)

    assert snapshot["source"] == "live"
    assert snapshot["progression_available"] is True
    assert snapshot["office_level"] == 3
    assert snapshot["idle_office_operators"] == [{"name": "梓兰", "mood": 17.5}]
    assert snapshot["office_plan"] == {
        "primaries": ["圣聆初雪"],
        "replacements": ["艾雅法拉", "梓兰"],
    }
    assert snapshot["expedited_permit"]["count"] == 19
    assert snapshot["pool_roster"]["char_103_angel"] == {"owned": True, "potential": 6}
    assert snapshot["pool_roster"]["char_376_therex"] == {"owned": True, "potential": 3}
    assert snapshot["pool_roster"]["char_172_svrash"] == {
        "owned": False,
        "potential": None,
    }
    rooms = {row["room"]: row for row in snapshot["rooms"]}
    office_op = rooms["contact"]["operators"][0]
    assert office_op["name"] == "圣聆初雪"
    assert office_op["mood"] == 21.0
    assert office_op["recorded_mood"] == 22.0
    assert office_op["mood_source"] == "live"
    assert office_op["depletion_rate"] == 0.5
    assert office_op["phase"] == 2
    assert office_op["level"] == 60

    central_op = rooms["central"]["operators"][0]
    assert central_op["name"] == "凛御银灰"
    assert central_op["mood"] == 17.0


def test_idle_office_staff_excludes_dorm_beds_other_facilities_and_unknown_positions():
    operators = {
        "梓兰": Operator("梓兰", "contact", current_room=""),
        "艾雅法拉": Operator("艾雅法拉", "", current_room=""),
        "桑葚": Operator("桑葚", "", current_room="dormitory_2"),
        "琴柳": Operator("琴柳", "", current_room="central"),
        "乌有": SimpleNamespace(current_room="unrecognized"),
        "月禾": SimpleNamespace(),
        "伊内丝": Operator("伊内丝", "", current_room=""),
    }
    beds = [SimpleNamespace(position=("dormitory_1", 2), name="艾雅法拉")]
    _, idle = recruitment_base._extract_op_data_rooms(
        operators,
        beds,
        datetime.now(),
        ["梓兰", "艾雅法拉", "桑葚", "琴柳", "乌有", "月禾"],
    )
    assert idle == [{"name": "梓兰", "mood": None}]


def test_saved_state_and_history_mood_fallback_when_idle(monkeypatch):
    from arknights_mower.utils import building_skills, config, mastery_recommendation
    from arknights_mower.views import task as task_view

    monkeypatch.setattr(task_view, "mower_thread", None, raising=False)
    monkeypatch.setattr(
        config,
        "plan",
        SimpleNamespace(
            model_dump=lambda **_: {
                "plan1": {
                    "contact": {
                        "plans": [{"agent": "梓兰", "replacement": ["艾雅法拉"]}]
                    }
                }
            }
        ),
    )
    monkeypatch.setattr(
        building_skills,
        "load_skill_snapshot",
        lambda: {"has_data": False, "operators": [], "base_conditions": {}},
    )
    monkeypatch.setattr(mastery_recommendation, "get_cultivate_snapshot", lambda: None)

    now = datetime(2026, 11, 18, 12, 0, 0)
    eyja = Operator("艾雅法拉", "contact", current_room="contact", current_index=0)
    saileach = Operator(
        "琴柳",
        "central",
        current_room="central",
        current_index=0,
        mood=18.0,
        depletion_rate=0.5,
        time_stamp=now - timedelta(hours=2),
    )
    blob = pickle.dumps(
        {
            "operators": {
                "艾雅法拉": eyja,
                "琴柳": saileach,
                "梓兰": Operator("梓兰", "contact"),
            },
            "dorm": [],
        }
    )
    with record._conn() as conn:
        conn.execute(
            "INSERT INTO saved_state(time, state) VALUES (?, ?)",
            ("2026-11-18T11:30:00", blob),
        )
        conn.execute(
            'INSERT INTO agent_action(name, mood, "current_time") VALUES (?, ?, ?)',
            ("艾雅法拉", 14.5, "2026-11-18T11:25:00"),
        )
        conn.commit()

    snapshot = recruitment_base.query_base_staffing(now=now)

    assert snapshot["source"] == "saved"
    assert snapshot["idle_office_operators"] == [{"name": "梓兰", "mood": None}]
    assert snapshot["pool_roster"] == {}
    rooms = {row["room"]: row for row in snapshot["rooms"]}
    assert rooms["contact"]["operators"][0]["name"] == "艾雅法拉"
    assert rooms["contact"]["operators"][0]["mood"] == 14.5
    assert rooms["contact"]["operators"][0]["mood_source"] == "history"
    assert rooms["central"]["operators"][0]["name"] == "琴柳"
    assert rooms["central"]["operators"][0]["mood"] == 17.0
    assert rooms["central"]["operators"][0]["mood_source"] == "saved"


def test_plan_fallback_does_not_fabricate_observed_mood(monkeypatch):
    from arknights_mower.utils import building_skills, config, mastery_recommendation
    from arknights_mower.views import task as task_view

    monkeypatch.setattr(task_view, "mower_thread", None, raising=False)
    monkeypatch.setattr(
        building_skills,
        "load_skill_snapshot",
        lambda: {"has_data": False, "operators": [], "base_conditions": {}},
    )
    monkeypatch.setattr(mastery_recommendation, "get_cultivate_snapshot", lambda: None)
    monkeypatch.setattr(
        config,
        "plan",
        SimpleNamespace(
            model_dump=lambda **_: {
                "plan1": {
                    "contact": {
                        "plans": [{"agent": "伊内丝", "replacement": ["月禾"]}]
                    },
                    "central": {"plans": [{"agent": "八幡海铃"}, {"agent": "Free"}]},
                },
                "facility_levels": {"contact": 2},
            }
        ),
    )

    snapshot = recruitment_base.query_base_staffing()

    assert snapshot["source"] == "plan"
    assert snapshot["idle_office_operators"] == []
    assert snapshot["observed_at"] is None
    assert snapshot["office_level"] == 2
    assert snapshot["office_plan"] == {
        "primaries": ["伊内丝"],
        "replacements": ["月禾"],
    }
    rooms = {row["room"]: row for row in snapshot["rooms"]}
    assert [op["name"] for op in rooms["contact"]["operators"]] == ["伊内丝"]
    assert rooms["contact"]["operators"][0]["mood"] is None
    assert rooms["contact"]["operators"][0]["mood_source"] is None
    assert [op["name"] for op in rooms["central"]["operators"]] == ["八幡海铃"]


@pytest.mark.parametrize("method", ["get", "head"])
@pytest.mark.parametrize("token", [None, "wrong-token"])
def test_overview_rejects_unauthorized_before_base_staffing_query(
    monkeypatch, method, token
):
    guard = Mock(side_effect=AssertionError("Unauthorized base staffing read"))
    monkeypatch.setattr(recruitment_base, "query_base_staffing", guard)
    app = Flask(__name__)
    app.token = "overview-secret"
    app.register_blueprint(recruitment.recruitment_bp)

    response = getattr(app.test_client(), method)(
        "/recruitment/overview",
        headers={"token": token} if token else {},
    )

    assert response.status_code == 403
    assert response.headers["Cache-Control"] == "no-store"
    guard.assert_not_called()
