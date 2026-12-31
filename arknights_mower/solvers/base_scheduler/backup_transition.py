import copy
import threading
from collections import defaultdict
from datetime import timedelta
from functools import wraps
from time import perf_counter

from arknights_mower.solvers.base_scheduler.arrangement import (
    _assigned_operator_names,
    _merge_plan_overlay,
    _merge_shift_transition,
)
from arknights_mower.solvers.record import save_exception
from arknights_mower.utils.calculated_mood import log_mood_calculation
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.dorm_candidates import dorm_candidate_mood
from arknights_mower.utils.log import logger
from arknights_mower.utils.manufacture_product import (
    MANUFACTURE_PRODUCTS,
    TRADE_PRODUCTS,
    parse_product_task_meta,
    product_task_meta,
)
from arknights_mower.utils.operators import TRADE_ORDER_AGENTS
from arknights_mower.utils.scheduler_task import (
    SchedulerTask,
    TaskScope,
    TaskTypes,
    dorm_rebalance_signature,
    plan_dorm_isolation,
    prioritize_new_dorm_recovery,
    rebalance_plan_swap_dorms,
    resolve_mastery_backup_tasks,
    task_view,
)
from arknights_mower.utils.task_presentation import (
    backup_changes,
    format_backup_changes,
    format_backup_staffing_title,
)

_backup_timing_runtime = threading.local()


class _BackupCalculationTiming:
    def __init__(self):
        self.started = None
        self.rounds = defaultdict(int)
        self.result = "未完成"

    def start(self, elapsed=0.0):
        if self.started is None:
            self.started = perf_counter() - elapsed


def _log_backup_calculation(label):
    def decorate(function):
        @wraps(function)
        def wrapped(self, *args, **kwargs):
            if getattr(_backup_timing_runtime, "current", None) is not None:
                return function(self, *args, **kwargs)
            timing = _BackupCalculationTiming()
            _backup_timing_runtime.current = timing
            try:
                return function(self, *args, **kwargs)
            except BaseException as error:
                timing.result = f"异常中断（{type(error).__name__}）"
                raise
            finally:
                _backup_timing_runtime.current = None
                if timing.started is not None:
                    elapsed = perf_counter() - timing.started
                    rounds = (
                        "、".join(
                            f"{name} {count} 轮"
                            for name, count in timing.rounds.items()
                        )
                        or "0 轮"
                    )
                    logger.info(
                        "副表收敛演算耗时：%s，%.3f 秒，%s，结果：%s",
                        label,
                        elapsed,
                        rounds,
                        timing.result,
                    )

        return wrapped

    return decorate


class BackupTransitionMixin:
    """根据副表条件计算岗位变化，协调离岗休息和已有安排。"""

    def _cached_changed_slot_plan(self, previous_plan, restored_slots=()):
        """合并副表改动的固定岗位，宿舍绑组沿用轮休规则，动态床位另行迁移。"""
        result = {}
        group_dorm_positions = set()
        replacement_positions = set()
        joining_resting = set()
        previous_owners = {
            slot.agent: (old_room, slot)
            for old_room, slots in previous_plan.items()
            for slot in slots
            if slot.agent not in ("", "Free", "Current")
        }
        for room, slots in self.op_data.plan.items():
            old_slots = previous_plan.get(room, [])
            for index, slot in enumerate(slots):
                if room.startswith("dormitory_") and slot.agent == "Free":
                    continue
                old = old_slots[index] if index < len(old_slots) else None
                unchanged = old is not None and (
                    old.agent,
                    old.group,
                    tuple(old.replacement),
                    old.group_bindings,
                ) == (
                    slot.agent,
                    slot.group,
                    tuple(slot.replacement),
                    slot.group_bindings,
                )
                if unchanged:
                    if (room, index) not in restored_slots:
                        continue
                    if room.startswith("dorm"):
                        if slot.group:
                            group_dorm_positions.add((room, index))
                        continue
                    # 仅执行任务的副表退出时，也不能召回仍在宿舍的主班。
                    if not self.op_data.operators[slot.agent].is_resting():
                        continue
                current = self.op_data.get_current_operator(room, index)
                owner = self.op_data.operators[slot.agent]
                previous_room, previous = previous_owners.get(slot.agent, (None, None))
                relocated = old is None or old.agent != slot.agent
                if (
                    self.op_data.is_group_shift_anchor(owner)
                    and self.op_data.group_is_resting(slot.group)
                    and (not owner.current_room or owner.is_resting())
                    and owner.name not in self._protected_facility_names()
                ):
                    # 切表后的离岗工作主班跟随组内休息，不因原岗位或组名跳过。
                    replacement_positions.add((room, index))
                    joining_resting.add(owner.name)
                    continue
                if previous is not None and (
                    # 未读驻员和心情的岗位沿用初始化纠错，不推断为离岗。
                    (
                        current is not None
                        or owner.current_room
                        or owner.time_stamp is not None
                    )
                    and previous.group == slot.group
                    and previous.facility == slot.facility
                    and (not relocated or slot.facility or previous_room == room)
                    and [b["group"] for b in previous.group_bindings]
                    == [b["group"] for b in slot.group_bindings]
                    # 在岗主班迁移到新岗位；离岗主班由新岗位的替班接替。
                    and (not relocated or not owner.current_room or owner.is_resting())
                    and (not relocated or not room.startswith("dorm"))
                ):
                    replacement_positions.add((room, index))
                    continue
                if room.startswith("dormitory_") and slot.group:
                    group_dorm_positions.add((room, index))
                    continue
                if current is not None and (
                    current.name == slot.agent
                    or not (relocated and previous is not None)
                    and current.name in self.op_data.operators[slot.agent].replacement
                    and current.name not in TRADE_ORDER_AGENTS
                ):
                    continue
                result.setdefault(room, ["Current"] * len(self.op_data.plan[room]))[
                    index
                ] = slot.agent
        return result, group_dorm_positions, replacement_positions, joining_resting

    def _switch_products_before_backup_plan(self):
        """安排副表所需的产物切换，允许副表先为已确认的空站补岗。"""
        if not self._product_switching_enabled():
            self._discard_product_switches()
            return True
        pending = [
            task
            for task in self.tasks
            if getattr(task, "pending_backup_product_switch", False)
        ]
        desired_products, desired_plan = self._products_after_arrangement({})
        targets = {}
        staffing_first = set()
        for room, target in desired_products.items():
            room_plan = desired_plan.get(room) or []
            if not room_plan:
                continue
            facility = room_plan[0].facility
            if not (
                facility == "制造站"
                and target in MANUFACTURE_PRODUCTS
                or facility == "贸易站"
                and target in TRADE_PRODUCTS
            ):
                continue
            targets[room] = target
            if (
                facility == "制造站"
                and self._confirmed_empty_manufacture_room(room)
                and any(slot.agent in self.op_data.operators for slot in room_plan)
            ):
                staffing_first.add(room)
        existing = {}
        stale_ids = set()
        for task in pending:
            room, product = parse_product_task_meta(task.meta_data)
            if targets.get(room) != product or room in existing:
                stale_ids.add(id(task))
            else:
                existing[room] = task
        self.tasks[:] = [task for task in self.tasks if id(task) not in stale_ids]
        waiting = False
        for room, target in targets.items():
            # 副表已生效时，保留目标一致的原任务，由补岗后的派发继续处理。
            if target == self.op_data.products.get(room):
                continue
            current = existing.get(room)
            if room in staffing_first:
                if current is not None:
                    self._hold_manufacture_switch_for_staffing(current, room)
                continue
            if current is not None:
                waiting = True
                continue
            if self.op_data.facility_states.get(room, {}).get("product") == target:
                continue
            task = SchedulerTask(
                task_type=TaskTypes.SWITCH_PRODUCT,
                meta_data=product_task_meta(room, target),
            )
            task.pending_backup_product_switch = True
            task.pending_product_targets = {room: target}
            self.tasks.append(task)
            waiting = True
            logger.info("副表产物先切换%s：%s", self.translate_room(room), target)
        return not waiting

    def _complete_departed_recovery(
        self, plan, names, *, reserved_slots=(), failure_reasons=None
    ):
        """在隔离投影中补齐离岗者的床位；不足时不提交部分换班。"""
        projected = self.op_data.project_arrangements([plan])
        missing = [
            name
            for name in names
            if not (op := projected.operators[name]).workaholic
            and not op.room.startswith("dorm")
            and not op.current_room
            and (
                projected.is_free_room_excluded(name)
                or not projected.rest_mood_complete(name)
                and (
                    (mood := dorm_candidate_mood(projected, name)) is None
                    or mood < op.upper_limit
                )
            )
        ]
        if not missing:
            return True
        pending = [
            task for task in self.tasks if task is not getattr(self, "task", None)
        ]
        reservation_options = {
            "op_data": projected,
            "returning_groups": self._returning_groups_releasing_waits(
                getattr(self, "task", None)
            ),
            "current_task": getattr(self, "task", None),
        }
        _, all_reserved_slots, _, _ = self._dorm_recovery_reservations(
            pending, **reservation_options
        )
        reservations, preferred = {}, {}
        for name in missing:
            reserved_names, occupied, _, _ = self._dorm_recovery_reservations(
                pending,
                **reservation_options,
                recovering_name=name,
            )
            if name in reserved_names:
                if failure_reasons is not None:
                    failure_reasons.append("副表离岗成员已被其他任务预约：" + name)
                return False
            reservations[name] = occupied
            preferred[name] = all_reserved_slots - occupied
        occupied = set(reserved_slots)
        occupied.update(
            (room, index)
            for room, row in plan.items()
            if room.startswith("dorm")
            for index, name in enumerate(row)
            if name != "Current"
        )
        for positions in preferred.values():
            positions.difference_update(occupied)
        beds = projected.assign_dorm_group(
            missing,
            active_groups={projected.operators[name].group for name in missing},
            plan=plan,
            reserved_slots=occupied,
            reserved_slots_by_name=reservations,
            preferred_slots_by_name=preferred,
        )
        if beds is None:
            if failure_reasons is not None:
                failure_reasons.append(
                    "宿舍床位无法满足副表离岗成员的休息安排："
                    + "、".join(sorted(missing))
                )
            return False
        for bed in beds:
            room, index = bed.position
            plan.setdefault(room, ["Current"] * len(projected.plan[room]))[index] = (
                bed.name
            )
        return True

    def _backup_transition_plan(
        self,
        previous_plan,
        original,
        conditions,
        previous_dorms,
        previous_dorm_layout,
        previous_retention_names=(),
        *,
        failure_reasons=None,
    ):
        """普通切表与换班推演共用最终岗位、显式任务和宿舍迁移规则。"""
        self._backup_departure_waiting_names = ()
        pending = self._cancel_stale_retention_admissions(preview=True)
        if any(left is not right for left, right in zip(pending, self.tasks)):
            simulation = copy.copy(self)
            simulation.op_data = self.op_data.project_arrangements([])
            simulation.tasks = pending
            simulation._refresh_deferred_product_reservations()
            result = simulation._backup_transition_plan(
                previous_plan,
                original,
                conditions,
                previous_dorms,
                previous_dorm_layout,
                previous_retention_names,
                failure_reasons=failure_reasons,
            )
            self._backup_departure_waiting_names = (
                simulation._backup_departure_waiting_names
            )
            return result
        transition_plan = {}
        deactivated_slots = {}
        # 退出副表时恢复其任务写过的槽位；切入任务在最后覆盖，确保多个
        # 同时生效的副表与合并排班表的覆盖顺序一致。
        for index, bp in enumerate(self.op_data.backup_plans):
            if original[index] and not conditions[index] and bp.task:
                for room, names in bp.task.items():
                    indexes = deactivated_slots.setdefault(room, set())
                    indexes.update(
                        i for i, name in enumerate(names) if name != "Current"
                    )
        restore_plan = {}
        for room, indexes in deactivated_slots.items():
            active_room = self.op_data.plan.get(room)
            if active_room is None:
                continue
            names = ["Current"] * len(active_room)
            for index in indexes:
                if index < len(active_room):
                    names[index] = active_room[index].agent
            if any(name != "Current" for name in names):
                restore_plan[room] = names

        correction, group_dorm_positions, replacement_positions, joining_resting = (
            self._cached_changed_slot_plan(
                previous_plan,
                {
                    (room, index)
                    for room, indexes in deactivated_slots.items()
                    for index in indexes
                },
            )
        )
        # 退出副表恢复岗位时，保留休息的主班仍经替班匹配，不强制回班。
        for room, index in replacement_positions:
            if room in restore_plan:
                restore_plan[room][index] = "Current"
        _merge_plan_overlay(transition_plan, correction, self.op_data)
        _merge_plan_overlay(transition_plan, restore_plan, self.op_data)

        for index, bp in enumerate(self.op_data.backup_plans):
            if not original[index] and conditions[index] and bp.task:
                _merge_plan_overlay(
                    transition_plan, copy.deepcopy(bp.task), self.op_data
                )
                # 副表显式安排优先，不再用绑组默认岗位覆盖。
                group_dorm_positions.difference_update(
                    (room, index)
                    for room, names in bp.task.items()
                    for index, name in enumerate(names)
                    if name != "Current"
                )

        self._suppress_facility_arrangement(transition_plan)
        departing = {
            owner.name
            for bp_index, bp in enumerate(self.op_data.backup_plans)
            if not original[bp_index] and conditions[bp_index]
            for room, names in (bp.task or {}).items()
            if not room.startswith("dorm")
            for index, name in enumerate(names)
            if index < len(self.op_data.plan.get(room, ()))
            and (
                owner := self.op_data.operators.get(
                    self.op_data.plan[room][index].agent
                )
            )
            is not None
            and name in self.op_data.replacement_candidates(owner)
            and name not in TRADE_ORDER_AGENTS
            and transition_plan.get(room, [])[index : index + 1] == [name]
            and owner.name not in self._protected_facility_names()
        }
        if not self._complete_departed_recovery(
            transition_plan, departing, failure_reasons=failure_reasons
        ):
            self._backup_departure_waiting_names = tuple(sorted(departing))
            return None

        from arknights_mower.utils.resting_correction import (
            preserve_backup_replacements,
        )

        explicit_names = _assigned_operator_names(transition_plan)
        explicit_dorm_slots = {
            (room, index)
            for room, names in transition_plan.items()
            if room.startswith("dorm")
            for index, name in enumerate(names)
            if name != "Current"
        }
        preserved = {
            op.name: (op.current_room, op.current_index)
            for room, index in replacement_positions
            if (op := self.op_data.operators[self.op_data.plan[room][index].agent]).name
            not in explicit_names
            and transition_plan.get(room, [])[index : index + 1] in ([], ["Current"])
        }
        reserved_names, reserved_slots, waiting_names, waiting_slots = (
            self._dorm_recovery_reservations(
                [
                    task
                    for task in self.tasks
                    if task is not getattr(self, "task", None)
                    and (
                        task.type != TaskTypes.SHIFT_ON
                        or getattr(task, "product_shift_locked", False)
                    )
                ],
                returning_groups=self._returning_groups_releasing_waits(
                    getattr(self, "task", None)
                ),
            )
        )
        if not preserve_backup_replacements(
            self.op_data,
            transition_plan,
            replacement_positions,
            previous_dorms,
            self._mastery_busy,
            reserved_names,
            reserved_slots,
            failure_reasons=failure_reasons,
        ):
            return None
        if joining_resting:
            simulation = copy.copy(self)
            simulation.op_data = self.op_data.project_arrangements([transition_plan])
            missing = [
                name
                for name in sorted(joining_resting)
                if (op := simulation.op_data.operators[name]).group
                and simulation.op_data.group_is_resting(op.group)
                and name not in explicit_names
                and simulation.op_data.get_dorm_by_name(name)[0] is None
                and not (
                    not op.current_room
                    and op.time_stamp is not None
                    and (
                        op.current_mood() >= op.upper_limit
                        if getattr(self.op_data, "mood_calculation_enabled", False)
                        else op.mood >= op.upper_limit
                    )
                )
            ]
            if missing:
                # 新成员尚未恢复时复用正常替班与分床；只改投影中的床位缓存。
                admissions = {}
                if not simulation._get_resting_plan(
                    missing,
                    list(_assigned_operator_names(transition_plan)),
                    transition_plan,
                    simulation.op_data.active_high_resting_count(),
                    dorm_admissions=admissions,
                    excluded_names=reserved_names,
                    reserved_slots=reserved_slots | explicit_dorm_slots,
                    failure_reasons=failure_reasons,
                    request_names=[],
                ):
                    return None
                for (room, index), name in admissions.items():
                    transition_plan.setdefault(
                        room, ["Current"] * len(self.op_data.plan[room])
                    )[index] = name
                    preserved.pop(name, None)
        # 替班不足时允许召回本人；其余主班保留位置，阵容变化可使计时失效。
        assigned = _assigned_operator_names(transition_plan)
        preserved = {
            name: position
            for name, position in preserved.items()
            if name not in assigned
        }
        recovery = {
            bed.name: (bed.position, bed.time)
            for bed in previous_dorms
            if bed.name in preserved
        }

        if group_dorm_positions:
            from arknights_mower.utils.resting_correction import correct_group_dorms

            # 等工作岗位与副表任务合并后再判断回班，避免把将被替班覆盖的
            # 中间岗位误判为整组召回；只处理切表实际改动的宿舍位置。
            correct_group_dorms(
                self.op_data,
                transition_plan,
                self._mastery_busy,
                positions=group_dorm_positions,
            )

        current_dorm_layout = dorm_rebalance_signature(self.op_data)
        priority_changed = (
            previous_dorm_layout is not None
            and previous_dorm_layout[0] != current_dorm_layout[0]
        )
        if previous_dorm_layout is None or previous_dorm_layout != current_dorm_layout:
            # 迁移须与副表已提出的槽位安排比较，不能把被该安排覆盖的
            # 原住者误判为无需移动，导致合并后丢失其床位。
            migration_data = self.op_data.project_arrangements([transition_plan])
            dorm_migration = rebalance_plan_swap_dorms(
                migration_data,
                previous_dorms,
                reserved_names=_assigned_operator_names(transition_plan)
                | (reserved_names if priority_changed else waiting_names),
                # 生效床序变化时重新分配，已有单回位置不覆盖用户的新顺序。
                reorder=priority_changed,
                reserved_slots=(
                    reserved_slots
                    | {
                        (room, index)
                        for room, names in transition_plan.items()
                        for index, name in enumerate(names)
                        if name != "Current"
                    }
                    if priority_changed
                    else waiting_slots
                ),
            )
            _merge_shift_transition(transition_plan, dorm_migration, self.op_data)
            # 副表收回原床位时沿用宿舍迁移结果；新床的恢复时间须重新读取。
            for room, names in dorm_migration.items():
                for index, name in enumerate(names):
                    if name in recovery and recovery[name][0] != (room, index):
                        preserved[name] = (room, index)
                        recovery[name] = ((room, index), None)
        else:
            logger.debug("副表未改变宿舍床位或房间顺序，跳过宿舍重排")

        from arknights_mower.utils.resting_correction import (
            suppress_completed_dorm_returns,
        )

        suppress_completed_dorm_returns(self.op_data, transition_plan)
        if preserved:
            projected = self.op_data.project_arrangements([transition_plan])
            moved = [
                name
                for name, position in preserved.items()
                if (
                    projected.operators[name].current_room,
                    projected.operators[name].current_index,
                )
                != position
            ]
            if moved:
                if failure_reasons is not None:
                    failure_reasons.append(
                        f"无法保留休息成员的位置：{'、'.join(sorted(moved))}"
                    )
                return None
            projected_recovery = {
                bed.name: (bed.position, bed.time)
                for bed in projected.all_dorms()
                if bed.name in preserved
            }
            changed = [
                name
                for name, expected in recovery.items()
                if projected_recovery.get(name) not in (expected, (expected[0], None))
            ]
            if changed:
                if failure_reasons is not None:
                    failure_reasons.append(
                        f"无法保留休息成员的床位和恢复时间：{'、'.join(sorted(changed))}"
                    )
                return None
        transition_plan = {
            room: names
            for room, names in transition_plan.items()
            if any(name != "Current" for name in names)
        }
        from arknights_mower.utils.resting_correction import (
            reconcile_backup_dorm_retention,
        )

        transition_plan = reconcile_backup_dorm_retention(
            self.op_data,
            transition_plan,
            previous_retention_names,
            explicit_slots=self._backup_explicit_slots(original, conditions),
            reserved_names=reserved_names,
            reserved_slots=reserved_slots,
        )
        if transition_plan is None:
            self._backup_departure_waiting_names = tuple(
                sorted(
                    set(previous_retention_names)
                    | set(self.op_data.config.free_room_exclusions)
                )
            )
            if failure_reasons is not None:
                failure_reasons.append(
                    "无法安置宿舍保留干员："
                    + "、".join(self._backup_departure_waiting_names)
                )
            return None
        transition_plan = prioritize_new_dorm_recovery(
            self.op_data,
            transition_plan,
            reserved_slots | explicit_dorm_slots,
            reserved_names=reserved_names,
            configuration_changed=previous_dorm_layout != current_dorm_layout,
        )
        if priority_changed:
            transition_plan = plan_dorm_isolation(
                self.op_data,
                transition_plan,
                reserved_slots | explicit_dorm_slots,
                reserved_names=reserved_names,
                reallocating_names={bed.name for bed in previous_dorms if bed.name},
            )
        return transition_plan

    def _coalesce_backup_transition(self, transition):
        """切表的新意图替换同轮旧安排，保留同批其他成员；返回被合并的任务。"""
        now = self._scheduler_now()
        ordinary = {
            TaskTypes.SHIFT_ON,
            TaskTypes.SHIFT_OFF,
            TaskTypes.SELF_CORRECTION,
            TaskTypes.RE_ORDER,
            TaskTypes.NOT_SPECIFIC,
            TaskTypes.FILL_DORM,
        }

        def footprint(plan):
            names, slots = set(), set()
            for room, agents in plan.items():
                for index, name in enumerate(agents):
                    if name != "Current":
                        slots.add((room, index))
                    if name not in ("Current", "Free", ""):
                        names.add(name)
            return names, slots

        def connected_tasks(transition, tasks):
            names, slots = footprint(transition)
            remaining = list(tasks)
            connected = []
            while remaining:
                matched = []
                for task in remaining:
                    task_names, task_slots = footprint(task.plan)
                    if names & task_names or slots & task_slots:
                        matched.append(task)
                        names.update(task_names)
                        slots.update(task_slots)
                if not matched:
                    break
                connected.extend(matched)
                ids = {id(task) for task in matched}
                remaining = [task for task in remaining if id(task) not in ids]
            return connected

        candidates = [
            task
            for task in task_view(self.tasks, TaskScope.REPLAN)
            if task.type in ordinary
            and task.plan
            and not getattr(task, "exhaust_support", False)
            and not getattr(task, "urgent_recovery_request_names", ())
            and min(task.time, getattr(task, "arrangement_retry_due_at", task.time))
            <= now + timedelta(minutes=1)
            and not getattr(task, "strict_mood_limit", False)
            and not getattr(task, "dorm_recovery_restore", [])
        ]
        # 仅在当前候选确实接替旧安排时放开预约。每次重算至少移除一个
        # 候选，未接替的任务重新保护其岗位及当前驻员。
        source = transition
        while True:
            exempt = {
                id(task)
                for task in candidates
                if getattr(task, "backup_shift_active", False)
            }
            reservations = [task for task in self.tasks if id(task) not in exempt]
            transition = copy.deepcopy(source)
            self._suppress_retained_arrangements(
                transition, reservation_tasks=reservations
            )
            merged_tasks = connected_tasks(transition, candidates)
            if exempt.difference(id(task) for task in merged_tasks):
                candidates = merged_tasks
                continue
            if not merged_tasks:
                return transition, []
            merged = {}
            for task in sorted(merged_tasks, key=lambda task: task.time):
                planned = copy.deepcopy(task.plan)
                self._filter_ordinary_exhaust_departures(task, planned, self.op_data)
                _merge_shift_transition(merged, planned, self.op_data)
            _merge_shift_transition(merged, transition, self.op_data)
            # 旧任务也可能带入其他预约保护的调人操作。核对最终名单，
            # 只保留仍能完整交接剩余安排的任务，再重验它们之间的关联。
            _, slots = footprint(merged)
            self._suppress_retained_arrangements(merged, reservation_tasks=reservations)
            blocked = slots - footprint(merged)[1]
            if not blocked:
                break
            candidates = [
                task for task in merged_tasks if not footprint(task.plan)[1] & blocked
            ]
            if len(candidates) == len(merged_tasks):
                # 合并后整组回班条件也可能改变新意图的准入，保留原任务。
                candidates = []
        logger.debug(
            "副表收敛合并 %s 条旧安排，直接执行最终换班：%s", len(merged_tasks), merged
        )
        self._log_arrangement(
            f"副表收敛合并 {len(merged_tasks)} 条旧安排，执行最终换班：", plan=merged
        )
        return merged, merged_tasks

    def _record_backup_retention(self, task, previous_names, data=None):
        """自动保留动作记录来源，执行和后续切表只修改这些具名动作。"""
        data = data or self.op_data
        previous = set(previous_names) - {""}
        retained = set(data.config.free_room_exclusions) - {""}
        explicit = {
            task.plan[room][index]
            for room, index in getattr(task, "backup_explicit_slots", ())
            if index < len(task.plan.get(room, ()))
        }
        task.backup_retention_admissions = (
            set(getattr(task, "backup_retention_admissions", ()))
            | {
                name
                for names in task.plan.values()
                for name in names
                if name in retained
                and (op := data.operators.get(name)) is not None
                and not op.room
                and not getattr(self.op_data.operators.get(name), "current_room", "")
            }
        ) & retained - explicit
        releases = dict(getattr(task, "backup_retention_releases", {}))
        releases.update(
            {
                name: (op.current_room, op.current_index)
                for name in previous - retained
                if (op := self.op_data.operators.get(name)) is not None
                and name in data.operators
                and not data.operators[name].room
                and op.is_resting()
                and not any(name in names for names in task.plan.values())
            }
        )
        task.backup_retention_releases = {
            name: position
            for name, position in releases.items()
            if name not in retained
            and name not in explicit
            and not any(name in names for names in task.plan.values())
        }
        for name, (room, index) in task.backup_retention_releases.items():
            if (
                index < len(task.plan.get(room, ()))
                and task.plan[room][index] == "Free"
                and (current := self.op_data.get_current_operator(room, index))
                is not None
                and current.name == name
            ):
                task.plan[room][index] = ""
        empty_slots = getattr(task, "backup_retention_empty_slots", {})
        task.backup_retention_empty_slots = {
            (room, index): empty_slots.get((room, index), current.name)
            for room, names in task.plan.items()
            if room.startswith("dorm")
            for index, name in enumerate(names)
            if name == ""
            and (current := self.op_data.get_current_operator(room, index)) is not None
        }

    def _cancel_stale_retention_admissions(self, *, preview=False):
        """尚未执行的自动保留入住随最终配置撤销，同批其他安排继续执行。"""
        pending = []
        for original in self.tasks:
            task = original
            pending.append(task)
            if task.retains_execution or any(
                getattr(task, field, False)
                for field in (
                    "backup_shift_active",
                    "backup_retention_started",
                    "group_shift_expected",
                )
            ):
                continue
            stale = {
                name
                for name in getattr(task, "backup_retention_admissions", ())
                if not self.op_data.is_free_room_excluded(name)
            }
            if not stale:
                continue
            if preview:
                task = copy.deepcopy(task)
                pending[-1] = task
            for field in ("plan", "backup_shift_intent", "dorm_fill_plan"):
                plan = getattr(task, field, None)
                if plan is not None:
                    for room, names in list(plan.items()):
                        plan[room] = [
                            "Current" if name in stale else name for name in names
                        ]
                        if all(name == "Current" for name in plan[room]):
                            del plan[room]
            task.backup_retention_admissions = (
                set(task.backup_retention_admissions) - stale
            )
            if hasattr(task, "product_lock_names"):
                task.product_lock_names = set(task.product_lock_names) - stale
        if not preview:
            self._refresh_deferred_product_reservations()
        return pending

    @log_mood_calculation("副表切换")
    @_log_backup_calculation("副表切换")
    def backup_plan_solver(
        self,
        custom_task_time=None,
        generated_tasks=None,
    ):
        """用缓存状态一次性收敛副表，并只生成一张最终差异任务。

        每次检查计算全部条件直到稳定，再把副表任务、岗位纠偏和宿舍迁移合并。
        """
        if self._emergency_frozen() or self._initial_mood_read_pending():
            return False
        # 肥鸭充能中的临时离岗不能作为副表条件；任务间隙和重启恢复时，
        # 已到期的充能／回岗任务也属于同一流程，须等回岗完成再判断。
        now = self._scheduler_now()
        if getattr(
            getattr(self, "task", None), "type", None
        ) == TaskTypes.FIAMMETTA or any(
            task.type == TaskTypes.FIAMMETTA and task.time <= now
            for task in getattr(self, "tasks", [])
        ):
            logger.debug("肥鸭充能或回岗任务尚未完成，跳过副表切换")
            return False
        if any(
            getattr(task, "backup_shift_active", False)
            or getattr(task, "group_shift_expected", {})
            for task in getattr(self, "tasks", [])
        ):
            logger.debug("换班最终安排尚未完成，避免用中间驻员状态重新切表")
            return False
        previous_data = None
        try:
            if not self.op_data.backup_plans:
                self.maintenance_entry_pending = False
                return False

            selection_started = perf_counter()
            selection = self._evaluate_backup_selection()
            selection_elapsed = perf_counter() - selection_started
            initial_conditions = selection.conditions
            original_group = self.op_data.backup_group
            if self._advance_orders_before_maintenance(
                initial_conditions, selection.group_id
            ):
                return False

            if any(
                getattr(plan, "products", None) for plan in self.op_data.backup_plans
            ):
                if not self._switch_products_before_backup_plan():
                    return False

            original = list(self.op_data.plan_condition)
            if initial_conditions == original:
                if selection.group_id != original_group:
                    if error := self.op_data.swap_plan(
                        original, backup_group=selection.group_id
                    ):
                        raise ValueError(f"副表分组切换失败：{error}")
                    self._sync_run_order_tasks()
                return False
            timing = _backup_timing_runtime.current
            timing.start(selection_elapsed)
            previous_data = self.op_data.project_arrangements([])
            previous_exhaust = self._exhaust_task_signatures()
            previous_plan = copy.deepcopy(self.op_data.plan)
            previous_dorms = copy.deepcopy(self.op_data.all_dorms())
            previous_dorm_layout = dorm_rebalance_signature(self.op_data)
            seen = {tuple(original)}
            current = original
            conditions = initial_conditions
            while True:
                timing.rounds["副表切换"] += 1
                for bp in self.op_data.backup_plans:
                    logger.debug(str(bp.trigger))
                if conditions == current:
                    self.op_data.backup_group = selection.group_id
                    break
                if current != original and self._advance_orders_before_maintenance(
                    conditions, selection.group_id
                ):
                    self.op_data.swap_plan(
                        original, refresh=True, backup_group=original_group
                    )
                    timing.result = "等待提前跑单"
                    return False
                key = tuple(conditions)
                if key in seen:
                    timing.result = "循环未收敛"
                    logger.error(
                        "副表条件在内存演算中出现循环 %s -> %s，保持切换前状态",
                        current,
                        conditions,
                    )
                    if current != original:
                        self.op_data.swap_plan(
                            original, refresh=True, backup_group=original_group
                        )
                    return False
                seen.add(key)
                error = self.op_data.swap_plan(
                    conditions, refresh=True, backup_group=selection.group_id
                )
                if error:
                    timing.result = "演算失败"
                    logger.error("副表内存演算失败：%s", error)
                    self.op_data.swap_plan(
                        original, refresh=True, backup_group=original_group
                    )
                    return False
                current = conditions
                selection = self._evaluate_backup_selection()
                conditions = selection.conditions

            timing.result = "已收敛"
            if current == original:
                return False

            logger.debug("副表条件一次性收敛：%s -> %s", original, current)
            had_rest_schedule = any(
                task.type in (TaskTypes.SHIFT_ON, TaskTypes.RELEASE_DORM)
                for task in self.tasks
            )
            failure_reasons = []
            transition_plan = self._backup_transition_plan(
                previous_plan,
                original,
                current,
                previous_dorms,
                previous_dorm_layout,
                previous_data.config.free_room_exclusions,
                failure_reasons=failure_reasons,
            )
            if transition_plan is None:
                reason = "；".join(failure_reasons) or "无法完成副表驻员与休息安排"
                timing.result = "切换暂缓，保留原排班"
                self.op_data = previous_data
                logger.info("副表切换暂缓：%s；保留原排班和休息状态", reason)
                return False
            activated_changes = backup_changes(self.op_data, original, current)
            if activated_changes:
                logger.info(
                    format_backup_changes(activated_changes, completed=True),
                    extra={"log_backups": activated_changes},
                )
            self._cancel_stale_retention_admissions()
            self._invalidate_changed_exhaust_tasks(previous_exhaust)
            self._sync_run_order_tasks()
            self.queue_product_switches()
            generated = None
            if transition_plan:
                transition_plan, superseded = self._coalesce_backup_transition(
                    transition_plan
                )
                generated = SchedulerTask(
                    time=custom_task_time,
                    task_plan=transition_plan,
                    task_type=TaskTypes.RE_ORDER
                    if any(room.startswith("dormitory_") for room in transition_plan)
                    else TaskTypes.SELF_CORRECTION,
                    meta_data="副表内存收敛",
                )
                generated.backup_explicit_slots = self._backup_explicit_slots(
                    original, current
                )
                if activated_changes:
                    generated.log_source_title = format_backup_staffing_title(
                        activated_changes
                    )
                self._record_backup_retention(
                    generated, previous_data.config.free_room_exclusions
                )
                self._capture_shift_refresh_rules(
                    generated,
                    {
                        name: (op.refresh_drained, op.refresh_order_room)
                        for name, op in previous_data.operators.items()
                    },
                )
                generated.coordination_request_names = list(
                    dict.fromkeys(
                        name
                        for pending in superseded
                        if getattr(pending, "ordinary_coordination", False)
                        for name in pending.coordination_request_names
                    )
                )
                generated.ordinary_coordination = bool(
                    generated.coordination_request_names
                )
                for pending in superseded:
                    self._capture_shift_refresh_rules(
                        generated, getattr(pending, "backup_refresh_rules", {})
                    )
                    generated.backup_explicit_slots.update(
                        (room, index)
                        for room, index in getattr(pending, "backup_explicit_slots", ())
                        if transition_plan.get(room, [])[index : index + 1]
                        == pending.plan.get(room, [])[index : index + 1]
                    )
                # 完整最终任务先入队，再撤销旧任务，避免丢失同批有效动作。
                self.tasks.append(generated)
                resolve_mastery_backup_tasks(self.tasks, superseded, generated)
                superseded_ids = {id(task) for task in superseded}
                self.tasks[:] = [
                    task for task in self.tasks if id(task) not in superseded_ids
                ]
                self._refresh_deferred_product_reservations()
                if generated_tasks is not None:
                    generated_tasks.append(generated)
                self._log_arrangement("已生成任务", task=generated)

            self._sync_idle_release_tasks()
            # 只重建已有的回班队列，不凭切表制造普通回班。
            if had_rest_schedule:
                self.plan_metadata()
            # 回班重建和唤醒常规规划是两个独立步骤；没有实际换人也要规划。
            # 实际换班的完成边界会补回被延期或重启提前消费的空任务。
            followup = self._ensure_ordinary_planning_wake(custom_task_time)
            if followup is not None and generated_tasks is not None:
                generated_tasks.append(followup)
            return generated is not None
        except MowerExit:
            raise
        except Exception as e:
            _backup_timing_runtime.current.result = "演算失败"
            if previous_data is not None:
                self.op_data = previous_data
            save_exception(e)
            logger.exception(e)
        return False
