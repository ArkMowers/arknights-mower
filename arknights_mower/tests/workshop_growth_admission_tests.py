"""Shared ingredient reservations and fee boundaries for the crafting queue."""

import pytest

from arknights_mower.tests.growth_crafting_order_tests import (
    order_case as order_case,
)
from arknights_mower.tests.growth_crafting_order_tests import prepared
from arknights_mower.tests.growth_planning_tests import growth_case as growth_case


@pytest.fixture
def shared_stock(order_case):
    case = order_case
    case.goals.clear()
    case.plans = case.plans[:2]
    first, second = (
        case.skills["characters"][p["char_id"]]["skills"][0]["levels"][0]
        for p in case.plans
    )
    first["materials"] = [{"id": "raw", "count": 1}, {"id": "t3", "count": 1}]
    second["materials"] = [{"id": "t4", "count": 1}, {"id": "other", "count": 1}]
    case.formulas["other"].update(costs={"t3": 1}, items=["t3"], goldCost=11)
    case.formulas["t4"]["goldCost"] = 7
    case.formulas["t3"].update(output_count=2, goldCost=5)
    # The first skill reserves the only t3. The next needs 2 + 1 more, so
    # two batches consume four raw units and fees total 2 * 5 + 7 + 11.
    case.stock = {"raw": 5, "t3": 1, "4001": 28}
    return case


@pytest.mark.parametrize("rarity", [3, 4])
def test_shared_batches_charge_once_and_keep_finished_reservations(
    shared_stock, rarity
):
    case = shared_stock
    case.skills["items"]["t3"]["rarity"] = rarity
    states, entries = prepared(case)
    assert [row["status"] for row in states] == ["ready", "ready"]
    assert [row["materials_prepared"] for row in states] == [True, False]
    assert [key for key, _ in entries] == ["skill:char_test:0", "skill:char_next:0"]

    case.stock["4001"] -= 1
    states, entries = prepared(case)
    assert [row["status"] for row in states] == ["ready", "waiting"]
    (fee,) = states[1]["shortages"]
    assert (fee["id"], fee["required"], fee["count"]) == ("4001", 28, 1)
    assert [key for key, _ in entries] == ["skill:char_test:0"]


def test_shortage_keeps_stocked_descendants_and_whole_blue_batches(shared_stock):
    case = shared_stock
    case.stock.update({"raw": 4, "4001": 27})
    states, entries = prepared(case)
    assert [key for key, _ in entries] == ["skill:char_test:0"]
    blue, fee = states[1]["shortages"]
    assert (blue["id"], blue["required"], blue["craftable_count"]) == ("t3", 4, 2)
    assert blue["blue"] and blue["count"] == 1
    assert (fee["id"], fee["count"]) == ("4001", 1)


def test_workshop_fee_change_is_visible_even_after_stocked_project(shared_stock):
    case = shared_stock
    case.plans = case.plans[:1]
    assert prepared(case)[0][0]["materials_prepared"]
    case.formulas["other"]["goldCost"] = "invalid"
    with pytest.raises(ValueError, match="invalid"):
        prepared(case)


def test_recipe_spending_lmd_shares_the_fee_budget(shared_stock):
    case = shared_stock
    case.formulas["t3"].update(costs={"4001": 2}, items=["4001"])
    case.skills["items"]["t3"]["rarity"] = 4
    states, entries = prepared(case)
    assert [key for key, _ in entries] == ["skill:char_test:0"]
    (fee,) = states[1]["shortages"]
    # Two batches also consume two LMD each as ingredients.
    assert (fee["id"], fee["required"], fee["count"]) == ("4001", 32, 4)


def test_duplicate_operator_preserves_readiness_and_material_lookups(shared_stock):
    case = shared_stock
    case.plans = case.plans[:1]
    characters = case.box["characters"]
    characters.insert(0, {**characters[0], "evolvePhase": 0, "mainSkillLevel": 4})
    states, entries = prepared(case)
    assert states[0]["status"] == "preparing"
    assert states[0]["materials_prepared"]
    assert entries == [
        ("skill:char_test:0", [{"id": "raw", "count": 1}, {"id": "t3", "count": 1}])
    ]


@pytest.mark.parametrize("owned", [0, 1])
def test_fee_pass_rejects_mixed_ids_even_when_stocked(owned):
    from arknights_mower.utils.growth_workshop import crafting_gold_cost
    from arknights_mower.utils.mastery_materials import MaterialBudget

    budget = MaterialBudget({}, {"raw": 1, 1: owned}, {})
    materials = [{"id": "raw", "count": 1}, {"id": 1, "count": 1}]
    with pytest.raises(TypeError):
        crafting_gold_cost(budget, materials, {})
