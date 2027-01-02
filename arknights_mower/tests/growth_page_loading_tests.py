"""Growth overview omits material graphs; selected details preserve full costs."""

import json
from collections import Counter

import pytest

from arknights_mower.utils import growth
from arknights_mower.utils import mastery_recommendation as mr


@pytest.fixture
def roster(tmp_path, monkeypatch, income_db):
    from pathlib import Path

    skills = json.loads(
        (Path(mr.__file__).parents[1] / "data/skill_data.json").read_text("utf-8")
    )
    chars = [
        {
            "id": cid,
            "evolvePhase": 0,
            "level": 1,
            "mainSkillLevel": 1,
            "skills": [],
            "equips": [],
        }
        for cid in skills["growth"]["characters"]
    ]
    path = tmp_path / "cultivate.json"
    path.write_text(json.dumps({"data": {"characters": chars, "items": []}}))
    monkeypatch.setattr(mr, "get_path", lambda _: path)
    monkeypatch.setattr(mr, "get_skill_data", lambda: skills)
    monkeypatch.setattr(growth, "load_goals", lambda: [])
    monkeypatch.setattr(growth, "statistics_history", lambda: [])
    return chars


def _assert_complete_roster(operators):
    characters = mr.get_skill_data()["growth"]["characters"]
    expected = [
        cid for cid, char in characters.items() if not char["integrated_strategy"]
    ]
    assert sorted(op["char_id"] for op in operators) == sorted(expected)


def _assert_direct_costs(summary, costs, context):
    expected = Counter()
    for item in costs:
        expected[item["id"]] += item["count"]
    assert expected, context
    # 汇总中的龙门币还包括加工站合成费。
    if summary["crafting_gold"]:
        expected["4001"] += summary["crafting_gold"]
    required = [(row["id"], row["required"]) for row in summary["materials"]]
    assert sorted(required) == sorted(expected.items()), context


def _assert_operator_costs(op, skills, now):
    cid = op["char_id"]
    data = skills["growth"]
    definition = data["characters"][cid]
    phases = definition["phases"]
    # 名册中所有干员都从未精英 1 级开始，每阶段只需升 max_level - 1 次。
    experience = sum(
        sum(data["experience"][index][: phase["max_level"] - 1])
        for index, phase in enumerate(phases)
    )
    max_goal = "elite2_max" if len(phases) == 3 else "level_max"
    goals = {goal["id"]: goal["summary"] for goal in op["level_goals"]}
    for summary in (goals[max_goal], op["max_level_summary"]):
        amounts = [
            row["required"] for row in summary["materials"] if row["id"] == "growth_exp"
        ]
        assert amounts == [experience], cid

    skills_by_index = skills["characters"].get(cid, {}).get("skills", [])
    trainable = [i for i, skill in enumerate(skills_by_index) if skill["levels"]]
    assert sorted(rec["skill_index"] for rec in op["recommendations"]) == trainable, cid
    for rec in op["recommendations"]:
        index = rec["skill_index"]
        target = rec["targets"]["3"]
        assert target["material_summary"]["materials"], (cid, index)
        costs = (
            item
            for level in skills_by_index[index]["levels"][:3]
            for item in level["materials"]
        )
        _assert_direct_costs(target["skill_material_summary"], costs, (cid, index))

    released = {
        module["id"]: module
        for module in definition["modules"]
        if module.get("release_at", 0) <= now
    }
    assert sorted(module["id"] for module in op["modules"]) == sorted(released), cid
    for module in op["modules"]:
        mid = module["id"]
        opening = module["targets"]["1"]["opening_summary"]
        _assert_direct_costs(opening, released[mid]["materials"], (cid, mid))


def test_overview_has_all_operators_without_calculating_material_graphs(
    roster, monkeypatch
):
    def forbidden(*_):
        pytest.fail("overview calculates material graph")

    monkeypatch.setattr(growth, "calculate_growth_materials", forbidden)
    result = mr.get_mastery_recommendations(include_materials=False)
    assert result["has_data"]
    assert len(result["operators"]) >= 400
    _assert_complete_roster(result["operators"])
    assert len(json.dumps(result, ensure_ascii=False).encode()) < 1024 * 1024
    operator = next(op for op in result["operators"] if op["name"] == "能天使")
    assert [rec["skill_index"] for rec in operator["recommendations"]] == [0, 1, 2]
    assert all(rec["current_level"] == 0 for rec in operator["recommendations"])
    # 卡片与档案需要全部技能真名给已专三技能标注，不能只靠未完成技能推荐行。
    assert operator["skill_names"] == [
        rec["skill_name"] for rec in operator["recommendations"]
    ]
    assert operator["modules"]
    assert "materials" not in operator["modules"][0]
    assert operator["max_phase"] == 2
    assert result["personal_statistics"]


def test_selected_details_match_legacy_full_response_and_preserve_manual_costs(
    roster, monkeypatch
):
    now = growth.time()
    monkeypatch.setattr(growth, "time", lambda: now)
    skills = mr.get_skill_data()
    legacy = mr.get_mastery_recommendations()
    assert {"goals", "statistics", "personal_statistics", "history"} <= legacy.keys()
    _assert_complete_roster(legacy["operators"])
    for op in legacy["operators"]:
        _assert_operator_costs(op, skills, now)

    expected = next(op for op in legacy["operators"] if op["name"] == "能天使")
    detail = mr.get_mastery_recommendations(char_id=expected["char_id"])
    assert detail["operators"] == [expected]
    assert expected["recommendations"][0]["targets"]["3"]["material_summary"][
        "materials"
    ]
    assert expected["level_goals"][0]["summary"]["materials"]
    assert expected["modules"][0]["targets"]["1"]["opening_summary"]["materials"]
    assert mr.get_mastery_recommendations(char_id="missing")["operators"] == []


@pytest.mark.parametrize("include_materials", [False, True])
def test_selected_details_skip_account_statistics_and_history(
    roster, monkeypatch, include_materials
):
    from arknights_mower.utils import growth_value, operator_statistics

    def forbidden(*_):
        pytest.fail("operator details load account statistics or history")

    for module, name in (
        (growth, "load_goals"),
        (growth, "statistics"),
        (growth, "statistics_history"),
        (growth_value, "price_catalog"),
        (operator_statistics, "personal_statistics"),
    ):
        monkeypatch.setattr(module, name, forbidden)
    char_id = roster[0]["id"]
    result = mr.get_mastery_recommendations(
        char_id=char_id, include_materials=include_materials
    )
    assert result.keys() == {"operators", "has_data", "error"}
    assert result["has_data"] and result["error"] is None
    assert [op["char_id"] for op in result["operators"]] == [char_id]


def test_http_overview_and_detail_keep_json_routing(roster, monkeypatch):
    import server

    monkeypatch.setattr(server.app, "token", "growth-session", raising=False)
    client = server.app.test_client()
    headers = {"token": "growth-session"}
    overview = client.get(
        "/mastery-recommendation?materials=0", headers=headers
    ).get_json()
    assert {"goals", "statistics", "personal_statistics", "history"} <= overview.keys()
    op = overview["operators"][0]
    assert "targets" not in op["recommendations"][0]
    detail = client.get(
        "/mastery-recommendation",
        query_string={"char_id": op["char_id"]},
        headers=headers,
    ).get_json()
    assert len(detail["operators"]) == 1
    assert detail["operators"][0]["recommendations"][0]["targets"]["3"][
        "material_summary"
    ]


@pytest.mark.parametrize("method", ["get", "head"])
@pytest.mark.parametrize("token", [None, "invalid", "growth-session"])
@pytest.mark.parametrize("query", [{}, {"materials": "0"}, {"char_id": "operator"}])
def test_http_recommendation_token_precedes_account_reads(
    monkeypatch, method, token, query
):
    import server

    calls = []

    def recommendations(**kwargs):
        calls.append(kwargs)
        return {"operators": [], "has_data": True, "error": None}

    monkeypatch.setattr(server.app, "token", "growth-session", raising=False)
    monkeypatch.setattr(mr, "get_mastery_recommendations", recommendations)
    headers = {"Accept": "application/json, text/plain, */*"}
    if token is not None:
        headers["token"] = token
    response = getattr(server.app.test_client(), method)(
        "/mastery-recommendation", query_string=query, headers=headers
    )
    if token == "growth-session":
        assert response.status_code == 200
        assert calls == [
            {
                "include_materials": query.get("materials") != "0",
                "char_id": query.get("char_id"),
            }
        ]
    else:
        assert response.status_code == 403
        assert calls == []


@pytest.mark.parametrize("method", ["get", "head"])
def test_http_recommendation_page_navigation_remains_public(
    monkeypatch, tmp_path, method
):
    import server

    def forbidden(**_):
        pytest.fail("page navigation reads account data")

    html = "<html><body>Growth page</body></html>"
    (tmp_path / "index.html").write_text(html, encoding="utf-8")
    monkeypatch.setattr(server.app, "static_folder", str(tmp_path))
    monkeypatch.setattr(server.app, "token", "growth-session", raising=False)
    monkeypatch.setattr(mr, "get_mastery_recommendations", forbidden)
    response = getattr(server.app.test_client(), method)(
        "/mastery-recommendation",
        headers={"Accept": "text/html", "Sec-Fetch-Dest": "document"},
    )
    assert response.status_code == 200
    assert response.mimetype == "text/html"
    assert response.data == (html.encode() if method == "get" else b"")
    assert {"Accept", "Sec-Fetch-Dest"} <= set(response.vary)
    response.close()


def test_parallel_detail_reads_preserve_operator_identity_and_resource_data(
    roster, monkeypatch
):
    from concurrent.futures import ThreadPoolExecutor

    import server

    monkeypatch.setattr(server.app, "token", "growth-session", raising=False)
    skills = mr.get_skill_data()
    before = json.dumps(skills, sort_keys=True)
    ids = [row["id"] for row in roster[:4]]

    def read(cid):
        with server.app.test_client() as client:
            return client.get(
                "/mastery-recommendation",
                query_string={"char_id": cid},
                headers={"token": "growth-session"},
            ).get_json()

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(read, ids))
    for cid, result in zip(ids, results):
        assert [op["char_id"] for op in result["operators"]] == [cid]
    assert json.dumps(skills, sort_keys=True) == before
