"""Compare backup validation with the effective roster selected at runtime."""

from types import SimpleNamespace

import pytest

from arknights_mower.utils import backup_validation, config, operators
from arknights_mower.utils.backup_validation import possible_backup_conditions
from arknights_mower.utils.config.plan import PlanModel
from arknights_mower.utils.operators import Operators, build_global_plan


def group(key, trigger, *, excludes=()):
    return {
        "id": key,
        "name": key,
        "trigger": {"left": trigger},
        "exclusive_with": list(excludes),
    }


def trade(agent):
    return {
        "room_1_1": {
            "name": "贸易站",
            "plans": [{"agent": agent, "replacement": ["孑"]}],
        }
    }


def maintenance_plan(*, memberships=("维护",), override=None):
    groups = [
        group("并行", "True"),
        group("维护", "op_data.major_maintenance_remaining_hours() <= 0.5"),
    ]
    backups = [
        {
            "name": "切换主班",
            "group_ids": list(memberships),
            "trigger": {"left": "True"},
            "plan": trade("但书"),
        }
    ]
    if override:
        backups.append(
            {"name": "覆盖", "trigger": {"left": "True"}, "plan": trade(override)}
        )
    return PlanModel(plan1=trade("鸿雪"), backup_groups=groups, backup_plans=backups)


def load(model):
    conf = config.Conf()
    data = Operators(
        build_global_plan(plan_model=model, conf_model=conf),
        runtime_conf=conf,
        facility_levels=model.facility_levels,
    )
    assert data.init_and_validate() is None
    return data


@pytest.mark.parametrize("override", [None, "Current", "鸿雪"])
def test_group_authorizes_only_its_effective_primary(
    override, monkeypatch, offline_maintenance
):
    data = load(maintenance_plan(override=override))
    monkeypatch.setattr(data, "major_maintenance_remaining_hours", lambda: 0.25)
    selection = data.evaluate_backup_selection()
    assert selection.group_ids == ("default", "并行", "维护")
    assert (
        data.swap_plan(
            selection.conditions, refresh=True, backup_group=selection.group_id
        )
        is None
    )
    slots = set() if override == "鸿雪" else {("room_1_1", 0)}
    assert data.maintenance_primary_slots == slots
    active = data.operators
    result = data.validate_backup_plans(check_owned=False)
    assert result["status"] == "passed", result
    assert data.operators is active
    assert data.maintenance_primary_slots == slots
    assert data.backup_group == selection.group_id


def test_same_flags_do_not_share_permission_or_consume_two_flag_slots(
    monkeypatch, offline_maintenance
):
    model = maintenance_plan(memberships=("default", "维护"))
    data = load(model)
    for hours, valid in [(0.25, True), (6, False)]:
        runtime = load(model)
        monkeypatch.setattr(
            runtime, "major_maintenance_remaining_hours", lambda h=hours: h
        )
        selection = runtime.evaluate_backup_selection()
        assert selection.conditions == [True]
        error = runtime.swap_plan(
            selection.conditions, refresh=True, backup_group=selection.group_id
        )
        assert (error is None) == valid
    # The maintenance branch is visited first. Reusing that transition would admit
    # the very same backup outside the maintenance window.
    monkeypatch.setattr(operators, "MAX_BACKUP_VALIDATION_COMBINATIONS", 1)
    result = data.validate_backup_plans(check_owned=False)
    assert result["status"] == "failed"
    assert "高效组不可用" in result["message"]


@pytest.mark.parametrize("case", ["unrelated", "quoted", "override"])
def test_ordinary_primary_rejected_despite_other_maintenance_conditions(case):
    model = maintenance_plan(
        memberships=("并行",) if case == "unrelated" else ("维护",),
        override="但书" if case == "override" else None,
    )
    if case == "quoted":
        trigger = model.backup_groups[-1].trigger
        trigger.left = "'op_data.major_maintenance_remaining_hours()' != ''"
    result = load(model).validate_backup_plans(check_owned=False)
    assert result["status"] == "failed"
    assert "高效组不可用" in result["message"]


@pytest.mark.parametrize("reverse", [False, True])
def test_transition_cache_separates_permissions_in_either_order(reverse):
    data = load(maintenance_plan(memberships=("default", "维护")))
    maintenance = backup_validation.MaintenanceSelections(
        data.backup_plans, operators.TRADE_ORDER_AGENTS
    )
    flags = possible_backup_conditions(
        data.backup_plans, 1, groups=data.backup_groups, maintenance=maintenance
    )
    assert flags == [(True,)]
    selections = list(maintenance.selections(flags))
    assert len(selections) == 2
    if reverse:
        selections.reverse()
    schedules = data._validation_schedules(selections, deadline=None)
    for (_, groups), (_, schedule, needs_check) in zip(
        selections, schedules, strict=True
    ):
        assert needs_check
        assert (("room_1_1", 0) in schedule.maintenance_primary_slots) == (
            "维护" in groups
        )


def test_shared_group_shortcut_preserves_conflicts_and_limits(monkeypatch):
    ids = [f"分组{i}" for i in range(10)]
    data = load(
        PlanModel(
            plan1={
                "central": {
                    "plans": [
                        {"agent": "令", "replacement": ["孑"]},
                        {"agent": "鸿雪", "replacement": ["芬"]},
                    ]
                }
            },
            backup_groups=[
                group(key, f"op_data.operators['{key}'].is_working()") for key in ids
            ],
            backup_plans=[
                {
                    "name": "共享冲突",
                    "group_ids": ids,
                    "trigger": {"left": "True"},
                    "plan": {"central": {"plans": [{"agent": "鸿雪"}]}},
                }
            ],
        )
    )
    monkeypatch.setattr(backup_validation, "MAX_CONDITION_STATES", 64)
    assert possible_backup_conditions(
        data.backup_plans, 2, groups=data.backup_groups, known_operators=data.operators
    ) == [(False,), (True,)]
    result = data.validate_backup_plans(check_owned=False)
    assert result["status"] == "failed"
    assert "共享冲突" in result["message"]
    assert (
        data.validate_backup_plans(check_owned=False, max_seconds=0)["status"]
        == "incomplete"
    )
    monkeypatch.setattr(backup_validation, "MAX_CONDITION_STATES", 2)
    assert data.validate_backup_plans(check_owned=False)["status"] == "incomplete"


def test_empty_group_can_exclude_the_only_backup_group():
    groups = [group("空", "True", excludes=("在岗",)), group("在岗", "True")]
    backup = SimpleNamespace(trigger="True", group_ids=["在岗"])
    assert possible_backup_conditions([backup], 1, groups=groups) == [(False,)]


def test_parse_cache_does_not_share_unknown_values_or_operator_context(monkeypatch):
    source = "op_data.operators['令'].is_working()"
    calls = 0
    parse = backup_validation.ast.parse

    def count_source(expression, *args, **kwargs):
        nonlocal calls
        if expression == source:
            calls += 1
        return parse(expression, *args, **kwargs)

    monkeypatch.setattr(backup_validation.ast, "parse", count_source)
    groups = [group("共享", "True")]
    backups = [SimpleNamespace(trigger=source, group_ids=["共享"]) for _ in range(2)]
    assert possible_backup_conditions(
        backups, 4, groups=groups, known_operators=set()
    ) == [(False, False), (False, True), (True, False), (True, True)]
    assert calls == 1
    assert possible_backup_conditions(
        backups, 4, groups=groups, known_operators={"令"}
    ) == [(False, False), (True, True)]
    assert calls == 2


@pytest.mark.parametrize(
    ("trigger", "expected"),
    [
        (None, {"余", "望"}),
        ({}, {"余"}),
        ({"left": "False"}, {"余"}),
        ({"left": "True"}, {"望"}),
    ],
)
def test_mastery_exclusive_missing_condition_remains_unknown(trigger, expected):
    from arknights_mower.utils.mastery_support_data import schedule_context

    backup = {"type": "exclusive", "plan": {"recycle": {"plans": [{"agent": "望"}]}}}
    if trigger is not None:
        backup["trigger"] = trigger
    plan = {
        "plan1": {"recycle": {"plans": [{"agent": "余"}]}},
        "backup_plans": [backup],
    }
    blocked, *_ = schedule_context(plan)
    assert set(blocked) == expected


def test_maintenance_permission_reused_only_within_one_group_selection(monkeypatch):
    data = load(maintenance_plan(memberships=("default", "维护")))
    backup = data.backup_plans[0]
    checks = []
    uses_condition = backup.uses_condition

    def record(method, selected):
        checks.append(selected)
        return uses_condition(method, selected)

    monkeypatch.setattr(backup, "uses_condition", record)
    backups = [backup, SimpleNamespace(trigger="op_data.unknown()")]
    maintenance = backup_validation.MaintenanceSelections(
        backups, operators.TRADE_ORDER_AGENTS
    )
    flags = possible_backup_conditions(
        backups, 2, groups=data.backup_groups, maintenance=maintenance
    )
    assert flags == [(True, False), (True, True)]
    expected = [("default", "维护"), ("default",)]
    assert list(maintenance.selections(flags)) == [
        (state, selected) for state in flags for selected in expected
    ]
    assert checks == expected


def test_runner_without_maintenance_still_rejected_under_small_budget(monkeypatch):
    groups = [
        group(str(i), f"op_data.operators['干员{i}'].is_working()") for i in range(10)
    ]
    data = load(
        PlanModel(
            plan1=trade("鸿雪"),
            backup_groups=groups,
            backup_plans=[
                {
                    "group_ids": [g["id"] for g in groups],
                    "trigger": {"left": "True"},
                    "plan": trade("但书"),
                }
            ],
        )
    )
    monkeypatch.setattr(backup_validation, "MAX_CONDITION_STATES", 64)
    result = data.validate_backup_plans(check_owned=False)
    assert result["status"] == "failed"
    assert "高效组不可用" in result["message"]


def test_group_maintenance_recognizes_normalized_python_identifiers():
    model = maintenance_plan()
    # Python 将全角首字母规范化为 ASCII，分组筛选也要保留这个调用。
    trigger = model.backup_groups[-1].trigger
    trigger.left = "op_data.ｍajor_maintenance_remaining_hours() <= 0.5"
    data = load(model)
    assert data.backup_plans[0].uses_condition(
        "major_maintenance_remaining_hours", ("default", "维护")
    )
    assert data.validate_backup_plans(check_owned=False)["status"] == "passed"


def test_repeated_permissions_keep_the_first_selection_in_each_group():
    groups = [
        group("甲", "op_data.major_maintenance_remaining_hours() <= 0.5"),
        group("乙", "op_data.major_maintenance_remaining_hours('>=', 6) <= 1"),
        group("并行", "op_data.unknown()"),
    ]
    data = load(
        PlanModel(
            plan1=trade("鸿雪"),
            backup_groups=groups,
            backup_plans=[
                {
                    "group_ids": ["default", key, "并行"],
                    "trigger": {"left": "True"},
                    "plan": trade("但书"),
                }
                for key in ("甲", "乙")
            ],
        )
    )
    maintenance = backup_validation.MaintenanceSelections(
        data.backup_plans, operators.TRADE_ORDER_AGENTS
    )
    flags = possible_backup_conditions(
        data.backup_plans, 1, groups=data.backup_groups, maintenance=maintenance
    )
    assert flags == [(True, True)]
    # 同一开关下有四种许可。并行组不会改变许可，只保留先遇到的选择。
    assert [selected for _, selected in maintenance.selections(flags)] == [
        ("default", "甲", "乙", "并行"),
        ("default", "甲", "并行"),
        ("default", "乙", "并行"),
        ("default", "并行"),
    ]


def test_maintenance_limit_counts_only_distinct_permissions(monkeypatch):
    data = load(maintenance_plan(memberships=("default", "维护")))
    maintenance = backup_validation.MaintenanceSelections(
        data.backup_plans, operators.TRADE_ORDER_AGENTS
    )
    monkeypatch.setattr(backup_validation, "MAX_CONDITION_STATES", 2)
    flags = (True,)
    for groups in [
        ("default",),
        ("default", "并行"),
        ("default", "维护"),
        ("default",),
    ]:
        maintenance.remember(flags, groups, {}, None)
    with pytest.raises(
        backup_validation.BackupValidationLimitExceeded, match="维护主班"
    ):
        maintenance.remember((False,), ("default",), {}, None)
    with pytest.raises(
        backup_validation.BackupValidationLimitExceeded, match="耗时预算"
    ):
        maintenance.remember(flags, ("default",), {0: False}, 0)
    assert list(maintenance.selections([flags])) == [
        (flags, ("default",)),
        (flags, ("default", "维护")),
    ]
