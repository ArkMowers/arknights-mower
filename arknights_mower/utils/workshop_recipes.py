"""Match fixed workshop bonuses, material scopes and execution preferences."""

import json
from functools import lru_cache
from pathlib import Path

from arknights_mower.utils.workshop_data import unlocked
from arknights_mower.utils.workshop_material_policy import (
    protected_workshop_materials,
    workshop_recipe_allowed,
)

T4_PREFERRED = ("九色鹿", "镜匠", "蚀清")
SCOPED_OPERATORS = (*T4_PREFERRED, "莱伊", "旅骨", "瑕光")


def is_deer_fodder(recipe):
    return recipe.get("tab") in {"基建材料", "技巧概要"} or (
        recipe.get("tab") == "精英材料" and recipe.get("apCost") in {1, 2}
    )


def recipe_category(recipe):
    if recipe.get("tab") == "技巧概要":
        return "book_operators"
    if recipe.get("tab") == "精英材料" and recipe.get("apCost", 0) > 0:
        return "t5_operators" if recipe["apCost"] >= 8 else "fodder_operators"
    return None


def operator_recipe_allowed(name, recipe, *, fodder=False):
    """Apply user material scopes using original recipe cost, before reductions."""
    if name == "瑕光":
        return recipe.get("tab") == "精英材料" and recipe.get("apCost") in {1, 2}
    if name == "旅骨":
        return (
            recipe_category(recipe) == "t5_operators"
            and recipe.get("output_name") == "重相位对映体"
        )
    t4 = recipe.get("tab") == "精英材料" and recipe.get("apCost") == 4
    if name in T4_PREFERRED:
        deer_fodder = name == "九色鹿" and fodder and is_deer_fodder(recipe)
        return t4 or deer_fodder
    return name != "莱伊" or not t4


def workshop_material_rarities(formulas):
    from arknights_mower.utils.mastery_recommendation import get_skill_data

    rarity_by_name = {
        item["name"]: item.get("rarity")
        for item in get_skill_data().get("items", {}).values()
    }
    return {
        name: (
            rarity_by_name.get(recipe.get("output_name", name))
            if recipe.get("tab") == "精英材料"
            else None
        )
        for name, recipe in list(formulas.items())
    }


def expand_workshop_items(items, formulas=None):
    if not any(
        item.get("material_rarities")
        if isinstance(item, dict)
        else getattr(item, "material_rarities", ())
        for item in items
    ):
        return list(items)
    if formulas is None:
        from arknights_mower.data import workshop_formula

        formulas = workshop_formula
    rarities = workshop_material_rarities(formulas)
    result = []
    seen = set()
    for item in items:
        data = item.model_dump() if hasattr(item, "model_dump") else dict(item)
        selected_rarities = data.pop("material_rarities", ())
        additional = (
            name for name, rarity in rarities.items() if rarity in selected_rarities
        )
        names = [
            name
            for name in dict.fromkeys([*data["item_names"], *additional])
            if name not in seen
        ]
        if names:
            seen.update(names)
            result.append(
                item.model_copy(
                    update={
                        "item_names": names,
                        **({"material_rarities": []} if selected_rarities else {}),
                    }
                )
                if hasattr(item, "model_copy")
                else {**data, "item_names": names}
            )
    return result


def scope_workshop_items(name, items, formulas=None):
    """Resolve saved tiers and apply recipe restrictions to an execution copy."""
    items = expand_workshop_items(items, formulas)
    protected = protected_workshop_materials()
    if not protected and name not in SCOPED_OPERATORS:
        return items
    if formulas is None:
        from arknights_mower.data import workshop_formula

        formulas = workshop_formula
    result = []
    for item in items:
        data = item.model_dump() if hasattr(item, "model_dump") else item
        materials = [
            material
            for material in data["item_names"]
            if operator_recipe_allowed(name, formulas.get(material, {}), fodder=True)
            and workshop_recipe_allowed(formulas.get(material, {}), protected)
        ]
        if materials:
            result.append(
                item.model_copy(update={"item_names": materials})
                if hasattr(item, "model_copy")
                else {**item, "item_names": materials}
            )
    return result


def manual_elite_recipe_order(eligible, formulas, inventory):
    """同档同上限的手动精英配方优先补低库存，各组及同库存配方沿用配置顺序。"""

    groups = {}
    for name, setting in eligible.items():
        key = (formulas[name]["apCost"], setting.self_upper_limit)
        groups.setdefault(key, []).append(name)

    for names in groups.values():
        yield from sorted(
            names, key=lambda name: inventory[formulas[name].get("output_name", name)]
        )


def rule_matches(rule, name, recipe):
    category = {"技巧概要": "book", "精英材料": "material"}.get(recipe.get("tab"))
    return (
        category in rule.get("categories", [])
        and (
            "original_cost" not in rule or rule["original_cost"] == recipe.get("apCost")
        )
        and ("item" not in rule or name in rule["item"].split("或"))
        and ("family" not in rule or rule["family"] in name)
    )


def matches_specialty(rules, name, recipe):
    return any(rule_matches(rule, name, recipe) for rule in rules)


def recipe_bonus(effects, name, recipe):
    return sum(
        rule["bonus"]
        for rule in effects
        if rule["kind"] == "byproduct" and rule_matches(rule, name, recipe)
    )


def _specialty_bonus_effects(rule, effects):
    if rule["kind"] != "cost_reduction":
        return effects
    return [
        effect
        for effect in effects
        if not any(key in effect for key in ("item", "family", "original_cost"))
    ]


def specialty_rules(effects):
    """Material/cost conditions whose combined fixed bonus reaches at least 80%."""
    from arknights_mower.data import workshop_formula

    return [
        rule
        for rule in effects
        if rule["kind"] in {"byproduct", "cost_reduction"}
        and any(key in rule for key in ("item", "family", "original_cost"))
        and any(
            recipe.get("tab") == "精英材料"
            and rule_matches(rule, material, recipe)
            and recipe_bonus(_specialty_bonus_effects(rule, effects), material, recipe)
            >= 80
            for material, recipe in workshop_formula.items()
        )
    ]


@lru_cache(maxsize=1)
def _bundled_specialties():
    # Keep manual selections scoped even without BOX or with an older resource pack.
    path = Path(__file__).parents[1] / "data/skill_data.json"
    operators = json.loads(path.read_text(encoding="utf-8"))["workshop"]["operators"]
    result = {}
    for meta in operators.values():
        rules = []
        for group in meta["groups"]:
            for version in group:
                effects = unlocked(
                    meta, {"evolvePhase": version["elite"], "level": version["level"]}
                )
                for rule in specialty_rules(effects):
                    if rule not in rules:
                        rules.append(rule)
        if rules:
            result[meta["name"]] = rules
    return result


def operator_specialties(unlocked_specialties):
    return {
        **_bundled_specialties(),
        **{name: rules for name, rules in unlocked_specialties.items() if rules},
    }


def exclusive_specialists(bonuses, specialists):
    """Reserve a recipe for its specialists only when one reaches the best bonus."""
    return (
        specialists
        if specialists
        and max(bonuses[name] for name in specialists) == max(bonuses.values())
        else set()
    )


def operator_priority(name, bonus, *, t5=False, effects=(), prefer_t4=True):
    # Execution can prefer T4 exceptions; recovery compares bonuses directly.
    preference = 2
    if bonus == 80:
        if name == "蜜莓":
            preference = 0
        elif name == "缇缇" and t5:
            preference = 1
    return (
        T4_PREFERRED.index(name)
        if prefer_t4 and name in T4_PREFERRED
        else len(T4_PREFERRED),
        -bonus,
        not any(effect["kind"] == "dormitory" for effect in effects),
        preference,
    )
