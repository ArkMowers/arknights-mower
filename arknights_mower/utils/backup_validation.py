"""从共享条件状态生成副表开关组合；未知条件保留独立的真假可能。"""

import ast
import copy
from functools import lru_cache, partial
from itertools import product
from operator import itemgetter
from time import monotonic
from unicodedata import normalize

from arknights_mower.data import base_room_list
from arknights_mower.utils.logic_expression import integer_literal
from arknights_mower.utils.manufacture_product import (
    MANUFACTURE_PRODUCTS,
    TRADE_PRODUCTS,
)
from arknights_mower.utils.plan import RIGHT_SIDE_ROOM_CAPACITY

MAX_CONDITION_STATES = 262144
_MAINTENANCE_METHOD = "major_maintenance_remaining_hours"
BOOLEAN_METHODS = {"is_working", "is_resting"}
STRING_CONSTANTS = (
    set(base_room_list) | MANUFACTURE_PRODUCTS.keys() | TRADE_PRODUCTS.keys()
)


class BackupValidationLimitExceeded(ValueError):
    """条件分析或组合检查超出预算；不表示已确认排班错误。"""


class OrundumEntryTargets:
    """检查副表切入任务最终能否把跑单干员派入卖玉工位。"""

    def __init__(self, backups, combinations, runners, deadline):
        layers = {}
        for index, backup in enumerate(backups):
            for room, names in (backup.task or {}).items():
                for slot, name in enumerate(names):
                    if name != "Current":
                        layers.setdefault((room, slot), []).append((index, name))
        self.runners = runners
        self.layers = {
            position: entries
            for position, entries in layers.items()
            if any(name in runners for _, name in entries)
        }
        indices = {index for entries in self.layers.values() for index, _ in entries}
        # 每一位代表一个可达的上一轮组合；额外一位代表启动时尚无副表生效。
        self.all_previous = (1 << (len(combinations) + 1)) - 1
        self.active_previous = {}
        for index in indices:
            check_validation_deadline(deadline)
            packed = bytearray((len(combinations) + 7) // 8)
            for i, flags in enumerate(combinations):
                if flags[index]:
                    packed[i // 8] |= 1 << (i % 8)
            self.active_previous[index] = int.from_bytes(packed, "little")

    def error(self, flags, plan, products):
        for (room, slot), entries in self.layers.items():
            slots = plan.get(room)
            if not slots or products.get(room, slots[0].product) != "orundum":
                continue
            remaining = self.all_previous
            # 后表已生效的上一轮组合，才有机会让更早的切入任务成为最终目标。
            for index, name in reversed(entries):
                if not flags[index]:
                    continue
                already_active = self.active_previous[index]
                if name in self.runners and remaining & ~already_active:
                    return f"{room} 的第 {slot + 1} 个工位卖玉时不能安排跑单干员{name}"
                remaining &= already_active
                if not remaining:
                    break
        return None


def validate_trade_order_targets(layout, products, *, label):
    """非三级贸易站仅支持固定龙门商法，等级沿用配置岗位数。"""
    for room, target in products.items():
        slots = layout.get(room, [])
        if (
            slots
            and slots[0].facility == "贸易站"
            and len(slots) != 3
            and target == "orundum"
        ):
            return (
                f"{label}的 {room} 为 {len(slots)} 级贸易站（{len(slots)} 个岗位），"
                "不能配置开采协力或切换订单类型；仅3级贸易站支持切换，"
                "请改为龙门商法或将贸易站升级至3级并更新排班表岗位数"
            )
    return None


def validate_backup_facilities(default_plan, backups, *, product_switching_enabled):
    """副表不能声明未支持的设施变化，显式任务遵守设施岗位容量。"""
    if error := validate_trade_order_targets(
        default_plan.plan, default_plan.products, label="主表"
    ):
        return error
    for index, backup in enumerate(backups):
        label = backup.name or f"副表{index + 1}"
        for room, slots in backup.plan.items():
            if room in RIGHT_SIDE_ROOM_CAPACITY:
                continue
            if room not in default_plan.plan:
                return f"副表“{label}”的 {room} 不在主表设施中"
            original = default_plan.plan[room]
            if (
                not slots
                and original
                and original[0].facility == "贸易站"
                and backup.products.get(room) in TRADE_PRODUCTS
            ):
                continue  # 仅切换订单类型时继承主表工位。
            if room.startswith("room_") and len(slots) != len(original):
                return (
                    f"副表“{label}”的 {room} 改变设施等级（岗位数 "
                    f"{len(original)} → {len(slots)}）；切设施功能尚未实现"
                )
            if len(slots) > len(original):
                return f"副表“{label}”的 {room} 排班超出主表的 {len(original)} 个岗位"
            for slot, source in zip(slots, original):
                if slot.facility != source.facility:
                    return (
                        f"副表“{label}”的 {room} 改变设施类型"
                        f"（{source.facility} → {slot.facility}）；切设施功能尚未实现"
                    )
        for room, targets in (backup.task or {}).items():
            if room in RIGHT_SIDE_ROOM_CAPACITY:
                continue
            if room in default_plan.plan:
                capacity = len(default_plan.plan[room])
            else:
                return f"副表“{label}”的任务 {room} 不在主表设施中"
            if len(targets) > capacity:
                return (
                    f"副表“{label}”的任务 {room} 超出主表的 {capacity} 个岗位："
                    f"{targets[capacity:]}"
                )
        if error := validate_trade_order_targets(
            default_plan.plan, backup.products, label=f"副表“{label}”"
        ):
            return error
        if not product_switching_enabled:
            for room, target in backup.products.items():
                if room in RIGHT_SIDE_ROOM_CAPACITY:
                    continue
                original = default_plan.products.get(room)
                if target != original:
                    return (
                        f"副表“{label}”的 {room} 改变产物（{original} → {target}）；"
                        "未开启自动切换产物与订单"
                    )
    return None


def check_validation_deadline(deadline):
    if deadline is not None and monotonic() >= deadline:
        raise BackupValidationLimitExceeded("验证未完成：副表校验超过耗时预算")


def _string_literal(node):
    if isinstance(node, ast.Constant) and type(node.value) is str:
        return node.value
    if isinstance(node, ast.Name) and node.id in STRING_CONSTANTS:
        return node.id
    return None


def _operator_owner(owner, known_operators):
    return (
        isinstance(owner, ast.Subscript)
        and isinstance(owner.value, ast.Attribute)
        and owner.value.attr == "operators"
        and isinstance(owner.value.value, ast.Name)
        and owner.value.value.id == "op_data"
        and isinstance(owner.slice, ast.Constant)
        and isinstance(owner.slice.value, str)
        and (known_operators is None or owner.slice.value in known_operators)
    )


def _state_method(node, known_operators):
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and not node.args
        and not node.keywords
        and _operator_owner(node.func.value, known_operators)
    ):
        return node.func.attr
    return None


def _returns_boolean(node, known_operators):
    if isinstance(node, ast.Constant):
        return type(node.value) is bool
    if isinstance(node, ast.Compare):
        return True
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return True
    if isinstance(node, ast.BoolOp):
        return all(_returns_boolean(child, known_operators) for child in node.values)
    return _state_method(node, known_operators) in BOOLEAN_METHODS


class MaintenanceSelections:
    """保留同一副表开关下，跑单主班许可不同的分组选择。"""

    def __init__(self, backups, runners):
        self.layers = {
            index: backup
            for index, backup in enumerate(backups)
            if getattr(backup, "group_triggers", {})
            and any(
                slot.agent in runners for row in backup.plan.values() for slot in row
            )
            # Python 按 NFKC 规范化标识符。这里只排除没有方法名的副表，
            # 字符串或无效表达式不能授权，仍由 uses_condition 检查实际调用。
            and _MAINTENANCE_METHOD in normalize("NFKC", backup.condition_source())
        }
        self._choices = {}
        self._last_choice = None
        self._count = 0

    def remember(self, flags, selected, permissions, deadline):
        permitted = []
        for index, backup in self.layers.items():
            if flags[index]:
                check_validation_deadline(deadline)
                if index not in permissions:
                    permissions[index] = backup.uses_condition(
                        _MAINTENANCE_METHOD, selected
                    )
                if permissions[index]:
                    permitted.append(index)
        # 大多数开关组合只有一种许可。出现第二种许可时才建立按插入顺序遍历的映射。
        key = tuple(permitted)
        choice = self._choices.get(flags)
        if isinstance(choice, dict):
            if key in choice:
                return
        elif choice is not None and choice[0] == key:
            return

        if self._count >= MAX_CONDITION_STATES:
            raise BackupValidationLimitExceeded(
                "验证未完成：维护主班许可的分组选择数量超过分析上限"
            )
        self._count += 1
        if choice is None:
            # 连续组合往往只有无关开关发生变化，共用同一个不可变代表。
            pair = key, selected
            if pair != self._last_choice:
                self._last_choice = pair
            self._choices[flags] = self._last_choice
        elif isinstance(choice, dict):
            choice[key] = selected
        else:
            self._choices[flags] = {choice[0]: choice[1], key: selected}

    def selections(self, combinations):
        for flags in combinations:
            choice = self._choices.get(flags)
            if isinstance(choice, dict):
                for selected in choice.values():
                    yield flags, selected
            else:
                yield flags, choice[1] if choice is not None else None


def possible_backup_conditions(
    backups,
    combination_limit,
    *,
    known_operators=None,
    deadline=None,
    groups=(),
    training_support=None,
    maintenance=None,
):
    """Analyze compatible groups and every retained exclusive-plan selection."""
    from arknights_mower.utils.backup_groups import (
        backup_group_ids,
        normalize_backup_groups,
    )
    from arknights_mower.utils.logic_expression import get_logic_exp

    groups = normalize_backup_groups(groups)
    if len(groups) == 1 and all(
        getattr(backup, "backup_type", "global") == "global" for backup in backups
    ):
        return _ungrouped_backup_conditions(
            (backup.trigger for backup in backups),
            combination_limit,
            parse=partial(_parse_condition, known_operators, training_support),
            deadline=deadline,
        )
    # 已知干员和专精协助者只在本次分析内固定。缓存解析结果，不缓存条件值。
    parse = lru_cache(maxsize=512)(
        partial(_parse_condition, known_operators, training_support)
    )
    analyze = partial(
        _ungrouped_backup_conditions,
        parse=parse,
        deadline=deadline,
    )
    visited = 0

    def feasible(terms):
        nonlocal visited
        check_validation_deadline(deadline)
        visited += 1
        if visited > MAX_CONDITION_STATES:
            raise BackupValidationLimitExceeded(
                "验证未完成：分组与互斥副表选择数量超过分析上限"
            )
        return bool(
            analyze(
                terms,
                1,
                required={index: True for index in range(len(terms))},
            )
        )

    custom = [group for group in groups if group["id"] != "default"]

    # 互斥关系和维护主班依赖具体的生效分组。普通全局副表只需任意一个归属生效。
    required_groups = {group["id"] for group in custom if group["exclusive_with"]}
    overlays = {}
    for index, backup in enumerate(backups):
        check_validation_deadline(deadline)
        members = frozenset(backup_group_ids(backup))
        if getattr(backup, "backup_type", "global") == "exclusive" or (
            maintenance is not None and index in maintenance.layers
        ):
            required_groups.update(members)
        else:
            for member in members:
                overlays.setdefault(member, []).append(members)

    def group_branches(index, selected, excluded, terms):
        while index < len(custom):
            check_validation_deadline(deadline)
            group = custom[index]
            key = group["id"]
            if key not in excluded:
                if key in required_groups or any(
                    members.isdisjoint(selected) for members in overlays.get(key, ())
                ):
                    break
            # 无论此条件真假，参与的副表都一样。不给后续判断附加条件。
            index += 1
        else:
            yield selected, terms
            return
        trigger = str(get_logic_exp(copy.deepcopy(group["trigger"])))
        for enabled in (True, False):
            next_terms = [*terms, trigger if enabled else f"not ({trigger})"]
            if feasible(next_terms):
                yield from group_branches(
                    index + 1,
                    (*selected, key) if enabled else selected,
                    excluded.union(group["exclusive_with"]) if enabled else excluded,
                    next_terms,
                )

    combinations = set()
    for selected_groups, group_terms in group_branches(0, ("default",), set(), []):
        active_groups = set(selected_groups)
        # 同一组选择下，副表的维护许可与其他副表的开关无关。
        permissions = {}
        eligible = [
            index
            for index, backup in enumerate(backups)
            if active_groups.intersection(backup_group_ids(backup))
        ]
        globals_ = [
            index
            for index in eligible
            if getattr(backups[index], "backup_type", "global") == "global"
        ]
        exclusives = [
            index
            for index in eligible
            if getattr(backups[index], "backup_type", "global") == "exclusive"
        ]
        memberships = {
            index: active_groups.intersection(backup_group_ids(backups[index]))
            for index in exclusives
        }

        def exclusive_branches(position, selected, occupied, skipped, terms, forced):
            # A skipped candidate must be false once no remaining choice can block it.
            remaining = [
                index
                for index in exclusives[position:]
                if not memberships[index].intersection(occupied)
            ]
            next_terms = list(terms)
            forced = set(forced)
            for index in skipped:
                if (
                    index not in forced
                    and not memberships[index].intersection(occupied)
                    and not any(
                        memberships[index].intersection(memberships[other])
                        for other in remaining
                    )
                ):
                    trigger = backups[index].trigger
                    next_terms.append(None if trigger is None else f"not ({trigger})")
                    forced.add(index)
            if not feasible(next_terms):
                return
            if position == len(exclusives):
                yield selected, next_terms
                return
            index = exclusives[position]
            if memberships[index].intersection(occupied):
                yield from exclusive_branches(
                    position + 1, selected, occupied, skipped, next_terms, forced
                )
                return
            yield from exclusive_branches(
                position + 1,
                (*selected, index),
                occupied | memberships[index],
                skipped,
                [*next_terms, backups[index].trigger],
                forced,
            )
            yield from exclusive_branches(
                position + 1, selected, occupied, (*skipped, index), next_terms, forced
            )

        for selected, terms in exclusive_branches(0, (), set(), (), group_terms, set()):
            candidates = [backups[index].trigger for index in globals_] + terms
            states = analyze(
                candidates,
                combination_limit,
                required={
                    index: True for index in range(len(globals_), len(candidates))
                },
            )
            for state in states:
                flags = [False] * len(backups)
                for index, enabled in zip(globals_, state):
                    flags[index] = enabled
                for index in selected:
                    flags[index] = True
                flags = tuple(flags)
                combinations.add(flags)
                if len(combinations) > combination_limit:
                    raise BackupValidationLimitExceeded(
                        f"验证未完成：可能生效的副表组合数量超过校验上限 {combination_limit}"
                    )
                if maintenance is not None and maintenance.layers:
                    maintenance.remember(flags, selected_groups, permissions, deadline)
    result = sorted(combinations, key=lambda flags: (sum(flags), flags))
    check_validation_deadline(deadline)
    return result


def _parse_condition(known_operators, training_support, source):
    condition_domains = {}

    def unknown(key):
        key = ("boolean", key)
        condition_domains.setdefault(key, None)
        return itemgetter(key)

    def training_query(node):
        return (
            training_support is not None
            and isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "op_data"
            and node.func.attr == "facility_is_training"
            and len(node.args) == 1
            and _string_literal(node.args[0]) == "train"
            and not node.keywords
        )

    def formula(node):
        if training_query(node):
            return lambda state: True
        if isinstance(node, ast.BoolOp):
            children = [formula(child) for child in node.values]
            combine = all if isinstance(node.op, ast.And) else any
            return lambda state: combine(child(state) for child in children)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            child = formula(node.operand)
            return lambda state: not child(state)
        if isinstance(node, ast.Constant) and (
            type(node.value) is bool or node.value is None
        ):
            return lambda state: bool(node.value)
        if isinstance(node, ast.Tuple) and not node.elts:
            return lambda state: False
        if isinstance(node, ast.Compare) and len(node.ops) == 1:
            left, right, comparison = node.left, node.comparators[0], type(node.ops[0])
            if comparison in (ast.Eq, ast.NotEq):
                lhs, rhs = integer_literal(left), integer_literal(right)
                if lhs is not None and rhs is not None:
                    result = lhs == rhs if comparison is ast.Eq else lhs != rhs
                    return lambda state: result
            # 支持将常量写在等式左侧。
            if (
                isinstance(left, ast.Constant) or _string_literal(left) is not None
            ) and not isinstance(right, ast.Constant):
                left, right = right, left
            try:
                value = ast.literal_eval(right)
            except (ValueError, TypeError):
                value = _string_literal(right)
                if value is None:
                    value = ...
            if (
                type(value) is bool
                and comparison in (ast.Eq, ast.NotEq, ast.Is, ast.IsNot)
                and (_returns_boolean(left, known_operators) or training_query(left))
            ):
                child = formula(left)
                expected = value if comparison in (ast.Eq, ast.Is) else not value
                return lambda state: bool(child(state)) == expected
            if (
                value is None
                and comparison in (ast.Eq, ast.NotEq, ast.Is, ast.IsNot)
                and isinstance(left, ast.Attribute)
                and left.attr == "party_time"
                and isinstance(left.value, ast.Name)
                and left.value.id == "op_data"
            ):
                child = unknown(("null", ast.dump(left)))
                expected = comparison in (ast.Eq, ast.Is)
                return lambda state: child(state) == expected
            if type(value) is str and comparison in (ast.Eq, ast.NotEq):
                key = None
                if (
                    isinstance(left, ast.Attribute)
                    and left.attr == "current_room"
                    and _operator_owner(left.value, known_operators)
                ):
                    if left.value.slice.value == training_support:
                        expected = comparison is ast.Eq
                        return lambda state: ("train" == value) == expected
                    key = ("room", ast.dump(left))
                elif (
                    isinstance(left, ast.Call)
                    and isinstance(left.func, ast.Attribute)
                    and isinstance(left.func.value, ast.Name)
                    and left.func.value.id == "op_data"
                    and left.func.attr == "facility_product"
                    and len(left.args) == 1
                    and not left.keywords
                    and _string_literal(left.args[0]) in base_room_list
                ):
                    key = ("product", _string_literal(left.args[0]))
                if key is not None:
                    condition_domains.setdefault(key, set()).add(value)
                    expected = comparison is ast.Eq
                    return lambda state: (state[key] == value) == expected
        if _state_method(node, known_operators) in BOOLEAN_METHODS:
            return unknown(ast.dump(node))
        # 未知调用可能抛异常，异常使整条条件为假，不能按普通布尔取反推断。
        raise ValueError("unsupported condition")

    try:
        tree = ast.parse(source, mode="eval")
        nodes = list(ast.walk(tree))
        if len(nodes) > 128 or any(
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and len(node.value) > 512
            for node in nodes
        ):
            return None
        return formula(tree.body), condition_domains
    except (SyntaxError, ValueError, RecursionError, OverflowError):
        return None


def _ungrouped_backup_conditions(
    triggers, combination_limit, *, parse, deadline, required=None
):
    """仅删除条件逻辑能证明不成立的组合，不读取驻员或执行导入表达式。"""
    domains = {}
    conditions = []
    for index, trigger in enumerate(triggers):
        check_validation_deadline(deadline)
        try:
            source = str(trigger)
            parsed = (
                parse(source) if trigger is not None and len(source) <= 2048 else None
            )
        except (SyntaxError, ValueError, RecursionError, OverflowError):
            parsed = None
        if parsed is None:
            # 即使未知表达式的文本相同，每一次出现也必须保留独立的开关。
            key = ("boolean", ("unparsed", index))
            conditions.append(itemgetter(key))
            condition_domains = {key: None}
        else:
            condition, condition_domains = parsed
            conditions.append(condition)
        check_validation_deadline(deadline)
        for key, literals in condition_domains.items():
            if literals is None:
                domains[key] = None
            else:
                domains.setdefault(key, set()).update(literals)

    values = []
    state_count = 1
    for literals in domains.values():
        check_validation_deadline(deadline)
        if literals is None:
            domain = [False, True]
        else:
            # 未列出的房间或产物统一保留一个代表值，不限制实际状态。
            domain = [*sorted(literals), object()]
        state_count *= len(domain)
        if not required and state_count > MAX_CONDITION_STATES:
            raise BackupValidationLimitExceeded(
                "验证未完成：触发条件状态数量超过分析上限"
            )
        values.append(domain)

    def admissible_states():
        if not required:
            for assignment in product(*values):
                yield dict(zip(domains, assignment))
            return
        keys = list(domains)
        state = {}
        visited = 0

        def visit(index):
            nonlocal visited
            check_validation_deadline(deadline)
            visited += 1
            if visited > MAX_CONDITION_STATES:
                raise BackupValidationLimitExceeded(
                    "验证未完成：触发条件状态数量超过分析上限"
                )
            for condition, expected in required.items():
                try:
                    if bool(conditions[condition](state)) != expected:
                        return
                except KeyError:
                    pass
            if index == len(keys):
                yield state
                return
            key = keys[index]
            for value in values[index]:
                state[key] = value
                yield from visit(index + 1)
            del state[key]

        yield from visit(0)

    combinations = set()
    for state in admissible_states():
        check_validation_deadline(deadline)
        flags = tuple(bool(condition(state)) for condition in conditions)
        combinations.add(flags)
        if len(combinations) > combination_limit:
            raise BackupValidationLimitExceeded(
                f"验证未完成：可能生效的副表组合数量超过校验上限 {combination_limit}"
            )
    check_validation_deadline(deadline)
    result = sorted(combinations, key=lambda flags: (sum(flags), flags))
    check_validation_deadline(deadline)
    return result
