"""Shared workshop test data; fixtures stay local to importing suites."""

import json
from pathlib import Path
from threading import Event

import pytest

from arknights_mower.utils import config
from arknights_mower.utils.config.plan import PlanModel


@pytest.fixture(autouse=True)
def empty_schedule(monkeypatch):
    monkeypatch.setattr(config, "plan", PlanModel(), raising=False)


def isolate_workshop_inventory(monkeypatch):
    """模拟库存对应一次已完成的刷新，不继承其他用例的变动信号和刷新错误。"""
    from arknights_mower.solvers import record
    from arknights_mower.utils import workshop_automation

    monkeypatch.setattr(record, "workshop_inventory_changed", Event())
    monkeypatch.setattr(workshop_automation, "_refresh_error", None)


def buff(text):
    return {"roomType": "WORKSHOP", "description": text}


@pytest.fixture
def game():
    meta = json.loads((Path(__file__).parents[1] / "data/skill_data.json").read_text())[
        "workshop"
    ]["operators"]
    return meta, {entry["name"]: cid for cid, entry in meta.items()}


def owned(ids, *names, elite=2, level=90):
    return [{"id": ids[name], "evolvePhase": elite, "level": level} for name in names]


def recipe(cost=4, tab="精英材料"):
    return {"apCost": cost, "tab": tab}


def item(name):
    return {"item_names": [name], "children_lower_limit": 7, "self_upper_limit": 12}


def facility(name, replacement=()):
    return {"plans": [{"agent": name, "replacement": list(replacement)}]}


SPECIALISTS = [
    ("贾维", 2, "改量装置", 4, 90),
    ("奥斯塔", 2, "聚酸酯块", 4, 90),
    ("泥岩", 2, "提纯源岩", 4, 90),
    ("熔泉", 2, "异铁块", 4, 90),
    ("号角", 2, "炽合金块", 4, 100),
    ("维荻", 1, "酮阵列", 4, 80),
    ("特克诺", 2, "晶体电子单元", 8, 80),
    ("折桠", 2, "异铁组", 2, 90),
    ("谬因", 2, "提纯源岩", 4, 90),
    ("休谟斯", 1, "糖组", 2, 90),
    ("缇缇", 2, "双极纳米片", 8, 80),
]


def allocate_sample_recipes(fodder_operators=(), t5_operators=(), book_operators=()):
    from arknights_mower.utils.workshop_fodder import deer_fodder_items
    from arknights_mower.utils.workshop_recommendation import allocate_workshop_items

    return allocate_workshop_items(
        [
            (
                "fodder_operators",
                fodder_operators,
                [
                    item(n)
                    for n in (
                        "炽合金块",
                        "聚酸酯块",
                        "酮阵列",
                        "晶体电路",
                        "糖聚块",
                        "异铁块",
                        "提纯源岩",
                    )
                ],
            ),
            ("t5_operators", t5_operators, [item("双极纳米片"), item("晶体电子单元")]),
            ("book_operators", book_operators, [item("技巧概要·卷3")]),
        ],
        fodder_items=deer_fodder_items(),
        specialist_items=[
            item(n)
            for n in (
                "全新装置",
                "酮凝集",
                "酮凝集组",
                "异铁组",
                "聚酸酯组",
                "糖组",
                "固源岩组",
            )
        ],
    )
