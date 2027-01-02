"""副表分组互斥的声明顺序、优先级与输入隔离。"""

from copy import deepcopy

import pytest

from arknights_mower.utils.backup_groups import (
    normalize_backup_groups,
    select_backup_plans,
)
from arknights_mower.utils.config.plan import parse_plan_document


def test_mixed_groups_keep_declared_order_before_missing_reverse_exclusions():
    groups = [
        {"id": "x", "name": "X", "exclusive_with": ["a", "y"]},
        {"id": "a", "name": "A"},
        {"id": "default", "name": "D"},
        {"id": "y", "name": "Y", "exclusive_with": ["b", "a", "x"]},
        {"id": "b", "name": "B"},
        {"id": "c", "name": "C"},
    ]
    original = deepcopy(groups)
    parsed = parse_plan_document({"plan1": {}, "backup_groups": groups})
    assert [(g.id, g.exclusive_with) for g in parsed.backup_groups] == [
        ("default", []),
        ("x", ["a", "y"]),
        ("a", ["b", "c", "x", "y"]),
        ("y", ["b", "a", "x"]),
        ("b", ["a", "c", "y"]),
        ("c", ["a", "b"]),
    ]
    assert groups == original
    assert (
        parse_plan_document(parsed.model_dump()).backup_groups == parsed.backup_groups
    )


def test_complete_group_still_excludes_every_other_group_in_either_direction():
    groups = [
        {"id": "a", "name": "A", "exclusive_with": [], "trigger": "a"},
        {"id": "b", "name": "B", "exclusive_with": ["c", "a"], "trigger": "b"},
        {"id": "c", "name": "C", "exclusive_with": [], "trigger": "c"},
    ]
    original = deepcopy(groups)
    assert select_backup_plans([], groups, bool).group_ids == ("default", "a", "c")
    assert select_backup_plans([], groups, lambda value: value != "a").group_ids == (
        "default",
        "b",
    )
    assert groups == original
    groups[1]["exclusive_with"].remove("c")
    assert select_backup_plans([], groups, lambda value: value != "a").group_ids == (
        "default",
        "b",
        "c",
    )
    normalized = normalize_backup_groups(groups)
    normalized[2]["exclusive_with"].clear()
    assert groups[1]["exclusive_with"] == ["a"]


@pytest.mark.parametrize(
    ("targets", "message"),
    [
        (["missing", "missing"], "互斥对象不能重复"),
        (["a", "missing"], "互斥对象不存在"),
        (["a", "default"], "不能与自身互斥"),
        (["default", "b"], "默认分组始终生效"),
    ],
)
def test_invalid_exclusions_fail_before_any_condition_is_evaluated(targets, message):
    groups = [
        {"id": "default", "name": "D"},
        {"id": "b", "name": "B", "exclusive_with": []},
        {"id": "a", "name": "A", "exclusive_with": targets},
        {"id": "c", "name": "C", "exclusive_with": []},
    ]
    original = deepcopy(groups)
    with pytest.raises(ValueError, match=message):
        select_backup_plans([], groups, lambda _: pytest.fail("不应对无效分组求值"))
    assert groups == original
