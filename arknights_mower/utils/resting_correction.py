"""Prefer available replacements before recalling resting operators in correction."""

import copy
from datetime import datetime
from functools import cache

from arknights_mower.utils.backup_group_tasks import forced_work_groups
from arknights_mower.utils.dorm_candidates import dorm_candidate_mood
from arknights_mower.utils.group_recovery import (
    completed_mood_limit_release,
    group_recovery_deadline,
    group_recovery_workers,
    recovery_mood_complete,
)
from arknights_mower.utils.log import logger
from arknights_mower.utils.operators import TRADE_ORDER_AGENTS
from arknights_mower.utils.resting_priority import is_full_dorm_filler

PLACEHOLDERS = {"", "Current", "Free"}


def reconcile_backup_dorm_retention(
    op_data,
    plan,
    previous_names,
    *,
    explicit_slots=(),
    reserved_names=(),
    reserved_slots=(),
):
    """切表时安置无主岗位的保留干员，并释放退出保留的动态住客。"""
    if not any(previous_names) and not any(op_data.config.free_room_exclusions):
        return plan
    result = copy.deepcopy(plan)
    projected = op_data.project_arrangements([result])
    explicit_names = {
        result.get(room, [])[index]
        for room, index in explicit_slots
        if index < len(result.get(room, ()))
    } - PLACEHOLDERS
    reserved_names = set(reserved_names) | set(op_data.reserved_product_replacements)
    reserved_slots = set(reserved_slots) | set(op_data.reserved_product_beds)
    for name in set(previous_names) - set(op_data.config.free_room_exclusions):
        op = projected.operators.get(name)
        if op is None or op.room or not op.is_resting() or name in explicit_names:
            continue
        position = (op.current_room, op.current_index)
        bed = next((bed for bed in projected.dorm if bed.position == position), None)
        if bed is None or not projected.is_effective_free_slot(bed):
            continue
        if name in reserved_names or position in reserved_slots:
            return None
        result.setdefault(
            op.current_room, ["Current"] * len(projected.plan[op.current_room])
        )[op.current_index] = ""
    projected = op_data.project_arrangements([result])
    missing = [
        name
        for name in op_data.config.free_room_exclusions
        if projected.is_free_room_excluded(name)
        and not projected.operators[name].room
        and not projected.operators[name].current_room
    ]
    if not missing:
        return result
    if set(missing) & reserved_names:
        return None
    occupied = reserved_slots | set(explicit_slots)
    for bed in projected.dorm:
        resident = projected.get_current_operator(*bed.position)
        room, index = bed.position
        named_target = result.get(room, [])[index : index + 1]
        if (
            bed.name
            and (resident is None or resident.name != bed.name)
            or resident is not None
            and (
                resident.name in reserved_names
                or named_target not in ([], ["Current"], ["Free"])
                or not is_full_dorm_filler(projected, resident.name)
            )
        ):
            occupied.add(bed.position)
    # 沿用普通准入让已完成恢复的动态住客腾床，未完成恢复和明确安排继续保护。
    beds = projected.assign_dorm_group(missing, reserved_slots=occupied)
    if beds is None:
        return None
    for bed in beds:
        room, index = bed.position
        result.setdefault(room, ["Current"] * len(projected.plan[room]))[index] = (
            bed.name
        )
    return result


def suppress_completed_dorm_returns(op_data, plan):
    """个人上限周期已完成的离宿者不被纠错或交接重新召回。"""
    for room, row in list(plan.items()):
        if not room.startswith("dorm"):
            continue
        for index, name in enumerate(row):
            if (
                name not in PLACEHOLDERS
                and op_data.rest_mood_complete(name)
                and not op_data.is_free_room_excluded(name)
            ):
                current = op_data.get_current_operator(room, index)
                if current is None or current.name != name:
                    row[index] = "Current"
        if all(name == "Current" for name in row):
            del plan[room]


def covered_recovery_members(op_data):
    """已确认休息且原岗位仍有合法替班的成员不因未入宿被召回。"""
    result = set()
    for name, op in op_data.operators.items():
        if (
            not op.is_high()
            or op.workaholic
            or op.room.startswith("dorm")
            or not op.group
            or not op_data.group_is_resting(op.group)
            or op.current_room
            and not op.is_resting()
            or op.time_stamp is not None
            and recovery_mood_complete(op_data, op)
            or op_data.rest_mood_complete(name)
        ):
            continue
        cover = op_data.get_current_operator(op.room, op.index)
        if (
            cover is not None
            and cover.name in op_data.replacement_candidates(op)
            and cover.name not in TRADE_ORDER_AGENTS
            and any(
                (backup.task or {}).get(op.room, [])[op.index : op.index + 1]
                == [cover.name]
                and not any(
                    name in row
                    for room, row in (backup.task or {}).items()
                    if not room.startswith("dorm")
                )
                for backup in op_data.backup_plans
            )
        ):
            result.add(name)
    return result


def off_duty_full_recovery_members(op_data):
    """明确或本轮整组回满要求下，离岗未恢复主班先补床，不依赖恢复期限。"""
    now = getattr(op_data, "_projection_now", None) or datetime.now()
    required = set()
    forced = forced_work_groups(op_data)
    states = getattr(op_data, "group_shift_state", {})
    for group in list(getattr(op_data, "group_recovery_full_members", {})):
        if states.get(group) is False or group in forced:
            continue
        members, _ = group_recovery_deadline(op_data, group, now=now)
        required.update(members)
    return {
        name
        for name, op in op_data.operators.items()
        if op.is_high()
        and (op.rest_in_full or name in required)
        and not op.workaholic
        and not op.room.startswith("dorm")
        and not op.is_working()
        and not op_data.rest_mood_complete(name, now)
        and (mood := dorm_candidate_mood(op_data, name, now)) is not None
        and mood < op.upper_limit
    }


def _resting_members(op_data):
    ends = {d.name: d.time for d in op_data.all_dorms() if d.name}
    covered = covered_recovery_members(op_data)
    off_duty = off_duty_full_recovery_members(op_data)
    resting, groups = set(covered) | off_duty, set()
    recovery_groups = {
        op_data.operators[name].group
        for name in off_duty
        if op_data.operators[name].group
    }
    now = datetime.now()
    for name, op in op_data.operators.items():
        if (
            not op.is_high()
            or op.workaholic
            or op.room.startswith("dorm")
            or not op.is_resting()
        ):
            continue
        end = ends.get(name)
        mood = dorm_candidate_mood(op_data, name, now)
        unfinished = not recovery_mood_complete(op_data, op, now) and (
            end > now if end is not None else mood is not None and mood < op.upper_limit
        )
        if unfinished:
            resting.add(name)
            if op.group and op_data.is_group_shift_anchor(op):
                groups.add(op.group)
    for group in op_data.groups:
        workers = group_recovery_workers(op_data, group)
        if any(op.is_resting() for op in workers) and any(
            op.rest_in_full
            and not recovery_mood_complete(op_data, op)
            and not completed_mood_limit_release(op_data, op)
            for op in workers
        ):
            recovery_groups.add(group)
    for group in groups | recovery_groups:
        members = [
            op_data.operators[name]
            for name in op_data.shift_group_members(group)
            if not op_data.operators[name].room.startswith("dorm")
            and not op_data.operators[name].workaholic
        ]
        if group not in recovery_groups and any(
            op.current_room and not op.is_resting()
            for op in members
            if op_data.is_group_shift_anchor(op)
        ):
            # 半组在岗仍由整组纠错处理；空闲成员缺少读数不提前召回在休成员。
            resting.difference_update(set(op_data.groups[group]) - covered)
        else:
            resting.update(op.name for op in members)
    return resting, recovery_groups


def _requested(plan, room, index):
    slots = plan.get(room, [])
    return slots[index] if 0 <= index < len(slots) else "Current"


def _reserved_names(op_data, plan, resting):
    reserved = {
        name
        for slots in plan.values()
        for name in slots
        if name not in PLACEHOLDERS and name not in resting
    }
    for name, op in op_data.operators.items():
        if not op.current_room or op.is_resting():
            continue
        requested = _requested(plan, op.current_room, op.current_index)
        # Preserve occupants of unchanged slots, including an already valid cover.
        cover = (
            requested in resting and name in op_data.operators[requested].replacement
        )
        if requested in ("Current", name) or cover:
            reserved.add(name)
    return reserved


def _can_move(op, room, plan, resting):
    if not op.current_room or op.is_resting() or op.current_room == room:
        return True
    replacement = _requested(plan, op.current_room, op.current_index)
    # A replacement in another workplace is available only when this correction
    # explicitly vacates its slot. Never take it from an unrelated working group.
    return replacement not in PLACEHOLDERS | resting | {op.name}


def reconsider_low_mood_replacements(
    op_data, fix_plan, is_busy, *, only_room=None, reserved_names=()
):
    """已在岗合法替班真正用尽后，再按排班表顺序寻找下一候补。"""
    now = datetime.now()
    reserved = (
        {
            name
            for names in fix_plan.values()
            for name in names
            if name not in PLACEHOLDERS
        }
        | set(getattr(op_data, "reserved_product_replacements", ()))
        | set(reserved_names)
    )
    # 只限制查找候补的范围，推算心情仍需完整排班和宿舍单回归属。
    for room, slots in op_data.plan.items():
        if only_room is not None and room != only_room:
            continue
        if room.startswith("dorm") or room == "train":
            continue
        actual = op_data.get_current_room(room, True)
        if actual is None:
            continue
        for index, slot in enumerate(slots):
            if index >= len(actual) or _requested(fix_plan, room, index) != "Current":
                continue
            current = actual[index]
            owner = op_data.operators.get(slot.agent)
            replacements = (
                owner.replacement
                if owner is not None and owner.multi_group
                else getattr(slot, "replacement", ())
            )
            if current not in replacements or current in TRADE_ORDER_AGENTS:
                continue
            cover = op_data.operators.get(current)
            if cover is None or not op_data.replacement_exhausted(
                current, now, operator=owner
            ):
                # 当前替班未被心情规则排除时继续使用；后面的候补即使
                # 心情更高，也不能越过排班表里已经配置好的效率顺序。
                continue
            if owner is None:
                continue
            for name in op_data.replacement_candidates(owner):
                candidate = op_data.operators.get(name)
                if (
                    candidate is None
                    or name == current
                    or name in reserved
                    or name in TRADE_ORDER_AGENTS
                    or candidate.is_high()
                    and not op_data.is_same_group_primary_replacement(owner, name)
                    or candidate.current_room
                    and not candidate.is_resting()
                    or candidate.time_stamp is None
                    or not 0 <= candidate.mood <= 24
                    or candidate.rest_in_full
                    and candidate.is_resting()
                    and not recovery_mood_complete(op_data, candidate, now)
                    or op_data.is_dorm_replacement(name)
                    or is_busy(name)
                    or op_data.replacement_exhausted(name, now, operator=owner)
                ):
                    continue
                fix_plan.setdefault(room, ["Current"] * len(slots))[index] = name
                reserved.add(name)
                logger.info("替班%s心情用尽，按顺序使用同岗位候补%s", current, name)
                break


def _recall_recovery_members(op_data):
    """受援恢复尚未完成时，普通纠错保留该主班及同组的休息安排。"""
    from arknights_mower.utils.urgent_recovery import active_urgent_recovery

    protected = set(active_urgent_recovery(op_data))
    for name in tuple(protected):
        op = op_data.operators[name]
        if op.group and op_data.is_group_shift_anchor(op):
            protected.update(
                member
                for member in op_data.shift_group_members(op.group)
                if not op_data.operators[member].room.startswith("dorm")
                and not op_data.operators[member].workaholic
            )
    return protected


def prefer_resting_replacements(op_data, fix_plan, is_busy):
    """轮休组优先维持替班，保留未完成回满要求及受援恢复的成员。"""
    if not fix_plan:
        return
    resting, recovery_groups = _resting_members(op_data)
    protected = _recall_recovery_members(op_data) | off_duty_full_recovery_members(
        op_data
    )
    protected.update(
        name
        for name, op in op_data.operators.items()
        if op_data.workaholic_follows_resting_group(op) and not op.is_working()
    )
    resting.update(protected)
    recalling_groups = {
        op.group
        for room, row in fix_plan.items()
        if not room.startswith("dorm")
        for index, name in enumerate(row)
        if (op := op_data.operators.get(name)) is not None
        and op.group
        and op_data.group_is_resting(op.group)
        and op_data.is_workaholic_group(op.group)
        and (op.room, op.index) == (room, index)
    }
    if not resting and not recalling_groups:
        return
    requested = {room: slots.copy() for room, slots in fix_plan.items()}
    reserved = _reserved_names(op_data, requested, resting)
    is_busy = cache(is_busy)
    current = {room: op_data.get_current_room(room, True) for room in fix_plan}
    for room, slots in fix_plan.items():
        if room.startswith("dorm"):
            continue
        for index, name in enumerate(slots):
            if name not in resting:
                continue
            op = op_data.operators[name]
            if (room, index) != (op.room, op.index):
                continue
            actual = current[room][index]
            if actual == name or (
                actual in op.replacement and actual not in TRADE_ORDER_AGENTS
            ):
                slots[index] = "Current"
                continue
            for candidate in op_data.replacement_candidates(op):
                cover = op_data.operators.get(candidate)
                if (
                    cover is None
                    or cover.is_high()
                    and not op_data.is_same_group_primary_replacement(op, candidate)
                    or candidate in reserved | resting
                    or candidate in TRADE_ORDER_AGENTS
                    or op_data.is_dorm_replacement(candidate)
                    or op_data.replacement_exhausted(candidate, operator=op)
                    or not _can_move(cover, room, requested, resting)
                    or is_busy(candidate)
                ):
                    continue
                slots[index] = candidate
                reserved.add(candidate)
                break
            else:
                if (
                    name in protected
                    or op.group in recovery_groups
                    or any(
                        binding["group"] in recovery_groups
                        for binding in op.group_bindings
                    )
                    or not op.group
                    and op.exhaust_require
                    and op.rest_in_full
                ):
                    # 普通纠错保留回满要求和受援恢复，独立纠错继续；
                    # 正常回班及专门召回仍由各自规划检查。
                    slots[index] = "Current"
                    continue
                if op.group and op_data.is_group_shift_anchor(op):
                    recalling_groups.add(op.group)
                logger.debug(
                    f"{name}所在组正在休息，{room}暂无可用替班，保留原纠错叫回安排"
                )
    # 回班以组为单位覆盖之前逐槽尝试的替班结果，不能只叫回失败那一人。
    # 全零心情组没有触发成员，连同宿舍固定成员一起形成完整回班意图。
    for group in recalling_groups:
        for name in op_data.groups[group]:
            op = op_data.operators[name]
            if op.room.startswith("dorm") and not op_data.is_workaholic_group(group):
                continue
            if op.multi_group and op_data.is_workaholic_group(group):
                continue
            current.setdefault(op.room, op_data.get_current_room(op.room, True))
            fix_plan.setdefault(op.room, ["Current"] * len(op_data.plan[op.room]))[
                op.index
            ] = name
    for room, slots in list(fix_plan.items()):
        for index, name in enumerate(slots):
            actual = _requested(current, room, index)
            if actual not in resting:
                continue
            if name == actual:
                slots[index] = "Current"
            elif name == "Free" and room.startswith("dorm"):
                # 替班取消了本次召回，连带生成的腾床也应取消。
                op = op_data.operators[actual]
                if (
                    _requested(requested, op.room, op.index) == actual
                    and not any(actual in row for row in fix_plan.values())
                    and op_data.get_dorm_by_name(actual)[1] is not None
                ):
                    slots[index] = "Current"
        if all(name == "Current" for name in slots):
            del fix_plan[room]


def correct_group_dorms(op_data, fix_plan, is_busy, *, positions=None):
    """按工作成员的轮休状态安排宿舍岗位；切表时可限定到发生变化的位置。"""
    transitions = op_data.arrangement_group_transitions(fix_plan)
    for group, names in op_data.groups.items():
        residents = [
            op_data.operators[n]
            for n in names
            if op_data.operators[n].room.startswith("dorm")
            and (
                positions is None
                or (op_data.operators[n].room, op_data.operators[n].index) in positions
            )
        ]
        if not residents:
            continue
        # 纠错已经决定叫回工作成员时，宿舍成员也必须回班。
        recalling = any(
            op_data.is_group_shift_anchor(op_data.operators[n])
            and _requested(
                fix_plan, op_data.operators[n].room, op_data.operators[n].index
            )
            == n
            for n in names
        )
        group_resting = (
            transitions.get(group, op_data.group_is_resting(group)) and not recalling
        )
        changes = {}
        for op in residents:
            # 清缓存后当前绑定列不代表实际休息组；共享岗位检查全部绑定。
            resting_groups = [group] if group_resting else []
            if op.multi_group:
                resting_groups = op_data.resting_binding_groups(op, transitions)
            desired = op.name
            if resting_groups:
                actual = op_data.get_current_operator(op.room, op.index)
                if op_data.is_auto_free_dorm_operator(op):
                    # 该位置已经转为普通动态床位；保留现有休息者，空床则
                    # 明确留空；同轮已分配的新住客优先于尚未换人的实读位置。
                    requested = _requested(fix_plan, op.room, op.index)
                    desired = (
                        requested
                        if requested not in PLACEHOLDERS and requested != op.name
                        else actual.name
                        if actual is not None and actual.name != op.name
                        else "Free"
                    )
                    changes[op.room, op.index] = desired
                    continue
                candidates = op_data.replacement_candidates(op)
                if actual and actual.name in candidates:
                    candidates.remove(actual.name)
                    candidates.insert(0, actual.name)
                reserved = {
                    name
                    for room, slots in fix_plan.items()
                    for index, name in enumerate(slots)
                    if (room, index) != (op.room, op.index)
                } | set(changes.values())
                desired = next(
                    (
                        name
                        for name in candidates
                        if (
                            name not in TRADE_ORDER_AGENTS
                            and name not in reserved
                            and not is_busy(name)
                            and (
                                not op_data.operators[name].is_high()
                                or any(
                                    op_data.is_same_group_primary_replacement(
                                        op, name, resting_group
                                    )
                                    for resting_group in resting_groups
                                )
                            )
                            and (
                                actual is not None
                                and actual.name == name
                                or not op_data.is_dorm_replacement(name)
                                and (
                                    not op_data.operators[name].current_room
                                    or op_data.operators[name].is_resting()
                                )
                            )
                        )
                    ),
                    None,
                )
                if desired is None:
                    # 部分执行失败后没有可用替班，先保留原宿舍干员；
                    # 不抢占其他岗位，也不绕过训练室保护把整组叫回。
                    logger.debug(f"{op.name}宿舍替班暂不可用，保留本人并等待后续纠错")
                    desired = "Current" if op.is_working() else op.name
            changes[op.room, op.index] = desired
        for (room, index), name in changes.items():
            current = op_data.get_current_operator(room, index)
            if room not in fix_plan:
                if current and current.name == name:
                    continue
                fix_plan[room] = ["Current"] * len(op_data.plan[room])
            fix_plan[room][index] = (
                "Current" if current and current.name == name else name
            )
    for room, slots in list(fix_plan.items()):
        if all(name == "Current" for name in slots):
            del fix_plan[room]


def preserve_backup_replacements(
    op_data,
    plan,
    positions,
    previous_dorms,
    is_busy,
    reserved_names=(),
    reserved_slots=(),
    *,
    failure_reasons=None,
):
    """切产物或替班优先保留主班状态；替班不足时召回可用主班。"""
    from arknights_mower.utils.exhaust_replacement import match_replacements

    positions = {
        position for position in positions if _requested(plan, *position) == "Current"
    }
    owners = {
        op_data.plan[room][index].agent: (room, index)
        for room, index in sorted(positions)
    }
    reserved = set(reserved_names) | set(op_data.reserved_product_replacements)
    assigned = {
        name for row in plan.values() for name in row if name not in PLACEHOLDERS
    }
    reserved.update(assigned)
    reserved_slots = set(reserved_slots) | set(op_data.reserved_product_beds)
    beds = {bed.position: bed.name for bed in previous_dorms if bed.name}
    options, changes = {}, {}
    # 明确被本轮安排替换的原岗位也释放其替班，允许跨设施迁移。
    movable = {
        (room, index)
        for room, row in plan.items()
        for index, name in enumerate(row)
        if name != "Current"
        and (room, index) not in reserved_slots
        and (actual := op_data.get_current_operator(room, index)) is not None
        and actual.name != name
    }
    for name, position in owners.items():
        owner = op_data.operators[name]
        actual = op_data.get_current_operator(*position)
        if actual is not None and actual.name == name:
            continue
        if op_data.is_auto_free_dorm_operator(owner):
            # 开放床位时保留已有入住者；不以 Free 清走休息中的干员。
            if actual is None:
                if position in reserved_slots:
                    if failure_reasons is not None:
                        failure_reasons.append(
                            f"{name}离岗后的宿舍位置已被其他任务预约：{position}"
                        )
                    return False
                changes[position] = "Free"
            continue
        if position in reserved_slots:
            if actual is not None and actual.name in owner.replacement:
                reserved.add(actual.name)
                continue
            if failure_reasons is not None:
                failure_reasons.append(f"{name}的主班岗位已被其他任务预约：{position}")
            return False
        options[name] = []
        movable.add(position)

    for name in options:
        owner = op_data.operators[name]
        position = owners[name]
        actual = op_data.get_current_operator(*position)
        candidates = op_data.replacement_candidates(owner)
        if actual is not None and actual.name in candidates:
            candidates.remove(actual.name)
            candidates.insert(0, actual.name)
        for candidate in candidates:
            cover = op_data.operators.get(candidate)
            if cover is None:
                continue
            source = (cover.current_room, cover.current_index)
            if source == position and candidate not in assigned:
                options[name].append(candidate)
                continue
            if (
                candidate in reserved | set(owners) | set(TRADE_ORDER_AGENTS)
                or is_busy(candidate)
                or cover.is_high()
                and (
                    not op_data.is_same_group_primary_replacement(owner, candidate)
                    or source == (cover.room, cover.index)
                )
                or op_data.replacement_exhausted(candidate, operator=owner)
                or cover.rest_in_full
                and cover.is_resting()
                and not recovery_mood_complete(op_data, cover)
            ):
                continue
            if source not in movable and (
                op_data.is_dorm_replacement(candidate)
                or cover.current_room
                and not cover.is_resting()
            ):
                continue
            # 原动态床或固定恢复位被占用时，不能以切替班的名义挤走住客。
            if position in beds and beds[position] != candidate:
                continue
            options[name].append(candidate)
    # 先最大匹配可用替班，再以主班补足缺口，避免过早召回仍有替班的人。
    preferred = {
        candidate for candidates in options.values() for candidate in candidates
    }
    for name, candidates in options.items():
        owner = op_data.operators[name]
        position = owners[name]
        source = (owner.current_room, owner.current_index)
        if (
            name not in reserved
            and not (owner.multi_group and op_data.resting_binding_groups(owner))
            and not is_busy(name)
            and source not in reserved_slots
            and (not owner.current_room or owner.is_resting())
            and position not in beds
        ):
            candidates.append(name)
    matching = match_replacements(options, preferred=preferred)
    if matching is None:
        if failure_reasons is not None:
            matched = match_replacements(
                options, preferred=preferred, allow_partial=True
            )
            missing = [name for name in options if name not in matched]
            failure_reasons.append(
                f"无法为{'、'.join(missing)}匹配替班或召回主班；可用人选：{options}"
            )
        logger.debug("副表替班与主班均不可用，暂缓切表：%s", options)
        return False
    changes.update({owners[name]: candidate for name, candidate in matching.items()})
    for (room, index), candidate in changes.items():
        actual = op_data.get_current_operator(room, index)
        if actual is not None and actual.name == candidate:
            continue
        plan.setdefault(room, ["Current"] * len(op_data.plan[room]))[index] = candidate
    return True
