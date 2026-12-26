"""Attribution in the cumulative material summary uses adjacent plan entries."""

import pytest

from arknights_mower.utils.mastery_materials import MaterialBudget


def test_new_shortages_after_stocked_and_independent_costs():
    skills = {
        "items": {iid: {"name": iid} for iid in ("raw", "finished", "3303")},
        "composite": {"finished": {"pathway": [{"id": "raw", "count": 2}]}},
    }
    budget = MaterialBudget(skills, {"raw": 2, "growth_exp": 500}, {})
    entries = [
        ("supplied", [{"id": "growth_exp", "count": 400}]),
        ("promote", [{"id": "growth_exp", "count": 60}] * 2),
        ("level", [{"id": "growth_exp", "count": 1}]),
        ("books", [{"id": "3303", "count": 1}]),
        ("craft", [{"id": "finished", "count": 1}]),
        ("more", [{"id": "finished", "count": 1}]),
        ("empty", []),
    ]
    result = budget.calculate_plan(iter(entries), growth=True)
    assert result["missing_skills"] == ["promote", "level", "more"]
    assert {row["id"]: row["count"] for row in result["missing"]} == {
        "growth_exp": 21,
        "3303": 1,
        "raw": 2,
    }


def test_skipped_prefix_still_reserves_shared_ingredients_and_fees():
    skills = {"items": {iid: {"name": iid} for iid in ("raw", "finished", "4001")}}
    formulas = {
        "finished": {
            "tab": "精英材料",
            "costs": {"raw": 2},
            "output_count": 2,
            "goldCost": 100,
        }
    }
    budget = MaterialBudget(skills, {"raw": 2, "4001": 100}, formulas)
    entries = [
        ("direct", [{"id": "raw", "count": 1}]),
        ("first", [{"id": "finished", "count": 1}, {"id": "growth_exp", "count": 1}]),
        ("same batch", [{"id": "finished", "count": 1}]),
        ("next batch", [{"id": "finished", "count": 1}]),
    ]
    result = budget.calculate_plan(entries)
    assert result["missing_skills"] == ["first", "next batch"]
    assert result["crafting_gold"] == 200
    assert {row["id"]: row["count"] for row in result["missing"]} == {
        "growth_exp": 1,
        "raw": 3,
        "4001": 100,
    }


def test_final_summary_includes_skipped_demand_and_display_only_inventory():
    budget = MaterialBudget({}, {"owned": 4}, {})
    budget.display_inventory = {"growth_exp": 100}
    result = budget.calculate_plan(
        [
            ("a", [{"id": "owned", "count": 2}]),
            ("b", [{"id": "owned", "count": 2}]),
            ("c", [{"id": "growth_exp", "count": 10}]),
        ],
        growth=True,
    )
    assert result["missing_skills"] == ["c"]
    assert [row["required"] for row in result["materials"]] == [4, 10]
    assert result["missing"][0]["owned"] is None
    assert result["missing"][0]["display_owned"] == 100
    assert budget.inventory == {"owned": 4}


def test_mixed_resource_ids_keep_the_budget_type_error():
    with pytest.raises(TypeError):
        MaterialBudget({}, {}, {}).calculate_plan(
            [("bad", [{"id": 1, "count": 1}, {"id": "a", "count": 1}])],
            growth=True,
        )


@pytest.mark.parametrize("owned", [0, 40])
def test_direct_cost_runs_expand_only_the_final_nonempty_budget(monkeypatch, owned):
    budget = MaterialBudget({}, {"growth_exp": owned}, {})
    expansions = []
    calculate = budget.calculate

    def track(materials):
        if materials:
            expansions.append(materials)
        return calculate(materials)

    monkeypatch.setattr(budget, "calculate", track)
    entries = [(i, [{"id": "growth_exp", "count": 1}]) for i in range(40)]
    result = budget.calculate_plan(entries, growth=True)
    assert result["missing_skills"] == ([] if owned else list(range(40)))
    assert result["materials"][0]["required"] == 40
    assert expansions == [[{"id": "growth_exp", "count": 40}]]


def test_invalid_count_preserves_the_original_accumulation_error():
    with pytest.raises(TypeError, match=r"\+="):
        MaterialBudget({}, {}, {}).calculate_plan(
            [("bad", [{"id": "growth_exp", "count": "1"}])], growth=True
        )
