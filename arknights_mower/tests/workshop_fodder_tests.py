"""Independent Deer fodder: saved limits survive automatic crafting and restore."""

from unittest.mock import Mock

import pytest

from arknights_mower.tests.workshop_plan_fixtures import next_skill as next_skill
from arknights_mower.utils import config
from arknights_mower.utils import mastery_recommendation as rec
from arknights_mower.utils import workshop_automation as auto
from arknights_mower.utils import workshop_config as state
from arknights_mower.utils.config.conf import WorkshopDeerFodderItem
from arknights_mower.utils.workshop_fodder import deer_fodder_items


def custom_fodder():
    return WorkshopDeerFodderItem(
        item_names=["家具零件_碳"], children_lower_limit=50, self_upper_limit=120
    )


def test_options_include_books_t2_t3_and_carbon_but_not_t4(next_skill):
    import server
    from arknights_mower.data import workshop_formula

    client = server.app.test_client()
    response = client.get("/item?kind=deer-fodder")
    assert response.status_code == 200
    assert "碳素组" in response.json
    assert "家具零件_碳" in response.json
    assert "技巧概要·卷2" in response.json
    assert "技巧概要·卷3" in response.json
    assert "糖" in response.json
    assert "糖组" in response.json
    assert "糖聚块" not in response.json
    assert all(
        recipe["tab"] == "基建材料"
        or recipe["tab"] == "技巧概要"
        or (recipe["tab"] == "精英材料" and recipe["apCost"] in {1, 2})
        for recipe in (workshop_formula[name] for name in response.json)
    )
    assert set(response.json) < set(client.get("/item").json)


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_workshop_material_options_require_token_before_reading_recipes(
    method, next_skill, monkeypatch
):
    import server
    from arknights_mower import data

    recipes = data.workshop_formula
    formulas = Mock(wraps=recipes)
    skill_data = Mock(wraps=rec.get_skill_data)
    monkeypatch.setattr(data, "workshop_formula", formulas)
    monkeypatch.setattr(rec, "get_skill_data", skill_data)
    monkeypatch.setattr(server.app, "token", "workshop-options-test", raising=False)
    client = server.app.test_client()
    endpoint = "/item?kind=workshop-materials"

    assert client.open(endpoint, method=method).status_code == 403
    assert (
        client.open(endpoint, method=method, headers={"token": "wrong"}).status_code
        == 403
    )
    formulas.items.assert_not_called()
    skill_data.assert_not_called()

    response = client.open(endpoint, method=method, headers={"token": server.app.token})
    assert response.status_code == 200
    formulas.items.assert_called_once_with()
    skill_data.assert_called_once_with()
    if method == "GET":
        options = {option["name"]: option for option in response.json}
        assert options["聚合剂"]["rarity"] == 5
        assert options["糖聚块"]["rarity"] == 4
        assert options["碳素组"]["rarity"] is None
        # 每个选项带上配方，前端据此画出原料到产物的合成关系。
        for name in ("聚合剂", "碳素组"):
            assert options[name]["item"] == name
            assert options[name]["costs"] == recipes[name]["costs"]
            assert options[name]["gold"] == recipes[name]["goldCost"]
            assert options[name]["count"] == recipes[name]["output_count"]
        # 家具零件的每种配方以原料区分名称，产物都是家具零件。
        assert options["家具零件_碳素组"]["item"] == "家具零件"
        assert options["家具零件_碳素组"]["costs"] == {"碳素组": 1}
        names = client.get("/item", headers={"token": server.app.token}).json
        assert list(options) == names == list(formulas.keys())


def test_default_materials_are_retained_and_empty_selection_stays_empty(next_skill):
    assert len(deer_fodder_items()) == 1
    assert deer_fodder_items()[0]["item_names"] == [
        "碳素",
        "碳素组",
        "家具零件_碳素组",
    ]
    config.conf.workshop_deer_fodder = []
    assert deer_fodder_items() == []


def test_new_options_do_not_change_default_fodder_selection(next_skill):
    defaults = config.Conf().workshop_deer_fodder
    assert len(defaults) == 1
    assert defaults[0].item_names == ["碳素", "碳素组", "家具零件_碳素组"]
    assert defaults[0].material_rarities == []
    assert WorkshopDeerFodderItem().material_rarities == []
    assert defaults[0].self_upper_limit == 0
    assert WorkshopDeerFodderItem().self_upper_limit == 0
    assert defaults[0].children_lower_limit == 20
    assert WorkshopDeerFodderItem().children_lower_limit == 20
    assert WorkshopDeerFodderItem(children_lower_limit=0).children_lower_limit == 0


@pytest.mark.parametrize(
    ("tier", "name", "other", "cost"), [(2, "糖", "糖组", 1), (3, "糖组", "糖", 2)]
)
def test_saved_fodder_tier_picks_up_new_recipes_with_original_limits(
    next_skill, monkeypatch, tier, name, other, cost
):
    from arknights_mower.data import workshop_formula

    group = WorkshopDeerFodderItem(
        material_rarities=[tier],
        item_names=[name, "碳素组"],
        children_lower_limit=7,
        self_upper_limit=81,
    )
    config.conf.workshop_deer_fodder = [group]
    assert other not in deer_fodder_items()[0]["item_names"]
    monkeypatch.setitem(
        workshop_formula,
        "新增垫刀配方",
        {
            "tab": "精英材料",
            "apCost": cost,
            "output_name": name,
        },
    )
    result = deer_fodder_items()[0]
    assert result["item_names"][:2] == [name, "碳素组"]
    assert result["item_names"].count(name) == 1
    assert "新增垫刀配方" in result["item_names"]
    assert "糖聚块" not in result["item_names"]
    assert "技巧概要·卷3" not in result["item_names"]
    assert (result["children_lower_limit"], result["self_upper_limit"]) == (7, 81)
    assert group.item_names == [name, "碳素组"]
    assert group.material_rarities == [tier]


def test_custom_fodder_stays_manual_and_survives_backup_restore(
    next_skill, monkeypatch
):
    from arknights_mower.utils.config.conf import RIICPart

    config.conf.workshop_settings = [RIICPart.WorkShopSetting(operator="空爆")]
    config.conf.fodder_operators = ["九色鹿"]
    config.conf.workshop_deer_fodder = [custom_fodder()]
    data = rec.get_mastery_recommendations()
    data["operators"][1]["recommendations"][0]["chain_needed_materials"] = [
        {"name": "糖聚块", "count": 2}
    ]
    monkeypatch.setattr(rec, "get_mastery_recommendations", lambda: data)
    for _ in range(2):
        result = auto.update_workshop_config()
        assert all(
            entry["operator"] != "九色鹿" for entry in result["workshop_settings"]
        )
        assert config.conf.workshop_deer_fodder == [custom_fodder()]
        assert deer_fodder_items() == [custom_fodder().model_dump()]
    config.conf.workshop_deer_fodder = [
        custom_fodder().model_copy(update={"self_upper_limit": 240})
    ]
    next_skill.plans.clear()
    auto.update_workshop_config()
    assert config.conf.workshop_settings[0].operator == "空爆"
    assert config.conf.workshop_deer_fodder[0].self_upper_limit == 240


def test_allocation_uses_the_same_independent_fodder(next_skill):
    config.conf.workshop_deer_fodder = [custom_fodder()]
    from arknights_mower.tests.workshop_fixtures import allocate_sample_recipes

    settings = allocate_sample_recipes(["九色鹿"], [], [])
    assert custom_fodder().model_dump() in settings[0]["items"]


@pytest.mark.parametrize("field", ["children_lower_limit", "self_upper_limit"])
@pytest.mark.parametrize("value", [-1, 1000000])
def test_invalid_fodder_limits_do_not_replace_saved_configuration(
    next_skill, field, value
):
    import server

    config.conf.workshop_deer_fodder = [custom_fodder()]
    payload = config.conf.model_dump()
    payload["workshop_deer_fodder"][0][field] = value
    response = server.app.test_client().post("/conf", json=payload)
    assert response.status_code >= 400
    assert config.conf.workshop_deer_fodder == [custom_fodder()]


def test_invalid_or_removed_recipes_are_not_added_to_generated_fodder(next_skill):
    config.conf.workshop_deer_fodder = [
        WorkshopDeerFodderItem(
            item_names=["糖聚块", "技巧概要·卷3", "糖", "不存在", "碳素"]
        )
    ]
    assert deer_fodder_items()[0]["item_names"] == [
        "技巧概要·卷3",
        "糖",
        "碳素",
    ]


def test_old_browser_config_save_does_not_reset_independent_fodder(next_skill):
    config.conf.workshop_deer_fodder = [custom_fodder()]
    req = config.conf.model_dump()
    req.pop("workshop_deer_fodder")
    state.save_user_config(req)
    assert config.conf.workshop_deer_fodder == [custom_fodder()]
