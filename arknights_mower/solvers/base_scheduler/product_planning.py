import copy
import math
from datetime import timedelta

from arknights_mower.solvers.base_scheduler.arrangement import (
    ProductSwitchDeferred,
    ProductSwitchFailed,
    _merge_shift_transition,
)
from arknights_mower.utils import config
from arknights_mower.utils.dorm_candidates import product_wait_resting_replacements
from arknights_mower.utils.log import logger
from arknights_mower.utils.manufacture_product import (
    MANUFACTURE_PRODUCTS,
    TRADE_PRODUCTS,
    parse_product_task_meta,
    product_task_meta,
)
from arknights_mower.utils.scheduler_task import (
    SchedulerTask,
    TaskScope,
    TaskTypes,
    plan_dorm_fill,
    plan_dorm_isolation,
    prioritize_new_dorm_recovery,
    task_view,
)
from arknights_mower.utils.task_presentation import (
    build_task_presentation,
    facility_label,
    format_task_log_message,
    format_wait_duration,
)


class ProductPlanningMixin:
    """规划产物切换和关联换班，保留等待期间的岗位与干员。"""

    @staticmethod
    def _product_switching_enabled():
        return getattr(getattr(config.conf, "product_switching", None), "enable", False)

    def _discard_product_switches(self):
        """停用切换时移除专用任务，释放预留并保留原换班安排。"""
        display_states = getattr(self, "_product_switch_log_states", {})
        for state in tuple(display_states.values()):
            self._publish_product_switch_log(state, "failed", "产物切换已停用")
        display_states.clear()
        self.tasks[:] = [
            task for task in self.tasks if task.type != TaskTypes.SWITCH_PRODUCT
        ]
        for task in self.tasks:
            if getattr(task, "product_shift_locked", False):
                task.time = min(task.time, self._scheduler_now())
            for attr in (
                "pending_product_targets",
                "product_shift_locked",
                "product_lock_slots",
                "product_lock_names",
                "product_switched_before_arrangement",
                "product_switch_progress",
                "product_switch_budget_seconds",
            ):
                if hasattr(task, attr):
                    delattr(task, attr)
        self.tasks.sort(
            key=lambda task: (bool(getattr(task, "execution_failure", None)), task.time)
        )
        selected = getattr(self, "task", None)
        if selected is not None and selected.type == TaskTypes.SWITCH_PRODUCT:
            self.task = None
        self._refresh_deferred_product_reservations()

    def queue_product_switches(self):
        """仅为已识别且与当前排班目标不一致的生产站生成任务。"""
        if not self._product_switching_enabled():
            self._discard_product_switches()
            return
        products = getattr(self.op_data, "products", None)
        if products is None:
            return
        plan = getattr(self.op_data, "plan", {})
        facility_states = getattr(self.op_data, "facility_states", {})
        configured_rooms = set()
        pending_targets = {}
        for task in self.tasks if self._product_switching_enabled() else ():
            pending_targets.update(getattr(task, "pending_product_targets", {}))
        for room, target_product in (products | pending_targets).items():
            room_plan = plan.get(room) or []
            if not room_plan:
                continue
            facility = room_plan[0].facility
            supported = (
                facility == "制造站" and target_product in MANUFACTURE_PRODUCTS
            ) or (facility == "贸易站" and target_product in TRADE_PRODUCTS)
            if not supported:
                continue
            configured_rooms.add(room)

            existing = [
                task
                for task in self.tasks
                if task.type == TaskTypes.SWITCH_PRODUCT
                and task.meta_data.split(",", 1)[0] == room
            ]
            target_meta = product_task_meta(room, target_product)
            empty_manufacture = (
                facility == "制造站" and self._confirmed_empty_manufacture_room(room)
            )
            if room in pending_targets:
                # 关联换班或副表前置任务负责切换，不能被旧排班反向覆盖。
                obsolete_ids = {
                    id(task)
                    for task in existing
                    if not getattr(task, "pending_backup_product_switch", False)
                    and not (empty_manufacture and task.meta_data == target_meta)
                }
                self.tasks[:] = [
                    task for task in self.tasks if id(task) not in obsolete_ids
                ]
                continue
            if empty_manufacture:
                obsolete = {
                    id(task) for task in existing if task.meta_data != target_meta
                }
                self.tasks[:] = [
                    task for task in self.tasks if id(task) not in obsolete
                ]
                continue
            state = facility_states.get(room)
            expected_facility = "manufacture" if facility == "制造站" else "trade"
            if not state or state.get("facility") != expected_facility:
                self.tasks[:] = [
                    task
                    for task in self.tasks
                    if all(task is not previous for previous in existing)
                ]
                logger.debug(
                    f"{self.translate_room(room)}尚无设施状态缓存，暂不生成切换任务"
                )
                continue
            if state.get("product") == target_product:
                # 保留待续的制造切换，配方一致时仍需确认补货。
                obsolete_ids = {
                    id(task)
                    for task in existing
                    if facility != "制造站"
                    or task.meta_data != target_meta
                    or not task.retains_execution
                }
                if obsolete_ids:
                    self.tasks[:] = [
                        task for task in self.tasks if id(task) not in obsolete_ids
                    ]
                    logger.info(
                        f"{self.translate_room(room)}实际产物或订单已符合排班，"
                        "移除待切换任务"
                    )
                continue

            if len(existing) == 1 and existing[0].meta_data == target_meta:
                continue
            self.tasks[:] = [
                task
                for task in self.tasks
                if all(task is not previous for previous in existing)
            ]
            self.tasks.append(
                SchedulerTask(
                    task_type=TaskTypes.SWITCH_PRODUCT,
                    meta_data=target_meta,
                )
            )
            logger.info(
                f"生成{self.translate_room(room)}切换产物或订单的任务：{target_product}"
            )

        self.tasks[:] = [
            task
            for task in self.tasks
            if task.type != TaskTypes.SWITCH_PRODUCT
            or task.meta_data.split(",", 1)[0] in configured_rooms
        ]
        self._hold_empty_manufacture_switches()
        selected = getattr(self, "task", None)
        if (
            selected is not None
            and selected.type == TaskTypes.SWITCH_PRODUCT
            and selected not in self.tasks
        ):
            self.task = None

    def _hold_manufacture_switch_for_staffing(self, task, room):
        if getattr(task, "execution_failure", None):
            return
        self._retain_failed_task(
            task,
            f"{self.translate_room(room)}无人进驻，等待有干员上岗后切换产物",
            (room,),
            dependency=True,
        )
        task.execution_failure["manufacture_staffing_wait"] = room

    def _hold_empty_manufacture_switches(self):
        if not getattr(self, "_confirmed_empty_work_rooms", ()):
            return
        for task in self.tasks:
            if task.type != TaskTypes.SWITCH_PRODUCT:
                continue
            room, product = parse_product_task_meta(task.meta_data)
            if (
                product in MANUFACTURE_PRODUCTS
                and self._confirmed_empty_manufacture_room(room)
                and any(
                    slot.agent in self.op_data.operators
                    for slot in self.op_data.plan.get(room, ())
                )
            ):
                self._hold_manufacture_switch_for_staffing(task, room)

    def _products_after_arrangement(self, plan):
        """在排班快照上推演换班后的副表，不改动真实排班缓存。"""
        if self._initial_mood_read_pending():
            return self.op_data.products, self.op_data.plan
        projected = self.op_data.project_arrangements([plan])

        seen = {tuple(projected.plan_condition)}
        while projected.backup_plans:
            selection = self._evaluate_backup_selection(projected)
            conditions = selection.conditions
            if conditions == projected.plan_condition:
                break
            if tuple(conditions) in seen:
                logger.warning("换班前副表产物推演出现循环，维持当前目标")
                break
            seen.add(tuple(conditions))
            if error := projected.swap_plan(
                conditions, backup_group=selection.group_id
            ):
                raise ValueError(f"换班前副表产物推演失败：{error}")
        return projected.products, projected.plan

    @staticmethod
    def _plan_for_slots(plan, slots):
        return {
            room: [
                name if (room, index) in slots else "Current"
                for index, name in enumerate(names)
            ]
            for room, names in plan.items()
            if any((room, index) in slots for index in range(len(names)))
        }

    def _product_dependent_slots(self, plan, rooms, baseline, projected):
        """用单人变动及撤销单人变动的反事实找出触发副表的槽位。"""
        changed = {
            (room, index)
            for room, names in plan.items()
            for index, name in enumerate(names)
            if name != "Current"
        }
        occupants = {
            (op.current_room, op.current_index): op.name
            for op in self.op_data.operators.values()
        }
        involved = {}
        for room, index in changed:
            name = plan[room][index]
            for operator in (name, occupants.get((room, index))):
                if operator in self.op_data.operators:
                    involved.setdefault(operator, set()).add((room, index))
        held = set()
        for operator, slots in involved.items():
            only, _ = self._products_after_arrangement(
                self._plan_for_slots(plan, slots)
            )
            without, _ = self._products_after_arrangement(
                self._plan_for_slots(plan, changed - slots)
            )
            if any(
                only.get(room) != baseline.get(room)
                or without.get(room) != projected.get(room)
                for room in rooms
            ):
                held.update(slots)
                logger.debug("%s的排班动作影响副表产物", operator)
        return held or changed

    def _reserve_deferred_product_shift(
        self, task, slots, *, deferred=None, targets=None
    ):
        changed = {
            (room, index)
            for room, names in task.plan.items()
            for index, name in enumerate(names)
            if name != "Current"
        }
        if not changed:
            return
        if hasattr(task, "backup_shift_conditions"):
            # 收敛后的上下班是一个整体，不能拆出会让副表条件改变的中间态。
            slots = changed
        if failures := getattr(task, "arrangement_failures", None):
            # 原任务保留正在复核的房间，拆出的其他岗位不继承该房间的提交责任。
            slots = slots | {
                position for position in changed if position[0] in failures
            }
        independent_task = None
        if slots != changed:
            independent = self._plan_for_slots(task.plan, changed - slots)
            independent_task = SchedulerTask(
                task_plan=independent,
                task_type=task.type,
                meta_data=task.meta_data,
            )
            self.tasks.append(independent_task)
            task.plan = self._plan_for_slots(task.plan, slots)
        task.product_shift_locked = True
        task.product_lock_slots = slots
        task.product_lock_names = {
            name
            for room, names in task.plan.items()
            for name in names
            if name in self.op_data.operators
        }
        for room, index in slots:
            if room.startswith("dormitory_"):
                continue
            current = self.op_data.get_current_operator(room, index)
            if current is not None:
                task.product_lock_names.add(current.name)
        if (
            task.plan
            and (deferred is not None or independent_task is not None)
            and not (
                independent_task is None
                and getattr(task, "product_wait_return_task", None) is not None
                and any(
                    pending is task.product_wait_return_task for pending in self.tasks
                )
            )
        ):
            snapshot = build_task_presentation(task, self.op_data)
            descriptions = []
            waits = getattr(deferred, "room_deferrals", ()) or (deferred,)
            blocked = getattr(deferred, "rooms", ())
            for room, target in (
                targets or getattr(task, "pending_product_targets", {})
            ).items():
                if blocked and room not in blocked:
                    continue
                wait = next(
                    (item for item in waits if item is not None and room in item.rooms),
                    deferred,
                )
                definitions = (
                    MANUFACTURE_PRODUCTS
                    if target in MANUFACTURE_PRODUCTS
                    else TRADE_PRODUCTS
                )
                manufacture = target in MANUFACTURE_PRODUCTS
                actual = (
                    getattr(self.op_data, "facility_states", {})
                    .get(room, {})
                    .get("product")
                )
                before = definitions.get(actual)
                after = definitions.get(target)
                previous = (
                    (before.name if manufacture else before.strategy_name)
                    if before
                    else "尚未确认"
                )
                following = (
                    (after.name if manufacture else after.strategy_name)
                    if after
                    else "尚未确认"
                )
                operation = "切换产物" if manufacture else "切换订单类型"
                label = facility_label(room, self.op_data)
                if getattr(wait, "log_reason", None) == "production":
                    descriptions.append(
                        f"{label} 需等待当前产物完成，再{operation} {previous} → {following}"
                    )
                elif getattr(wait, "log_reason", None) == "confirmation":
                    descriptions.append(
                        f"{label} 需等待切换确认时间，再{operation} {previous} → {following}"
                    )
                elif wait is not None:
                    descriptions.append(
                        f"{label} 暂不能{operation} {previous} → {following}（{wait}）"
                    )
            reason = "；".join(descriptions)
            if not reason and deferred is not None:
                reason = str(deferred)
            header = (
                reason + "，" if reason else ""
            ) + f"任务「{snapshot['title']}」暂缓执行："
            snapshot["header"] = header
            logger.info(
                format_task_log_message(snapshot, header).replace("\n", "\n    "),
                extra={"log_task": snapshot},
            )
        if independent_task is not None:
            snapshot = build_task_presentation(independent_task, self.op_data)
            header = f"已生成可先执行的任务「{snapshot['title']}」，执行时间 {independent_task.time}"
            snapshot["header"] = header
            logger.info(
                format_task_log_message(snapshot, header).replace("\n", "\n    "),
                extra={"log_task": snapshot},
            )

    def _deferred_product_locks(self, exclude=None):
        return [
            task
            for task in self.tasks
            if task is not exclude and getattr(task, "product_shift_locked", False)
        ]

    def _refresh_deferred_product_reservations(self):
        locks = self._deferred_product_locks()
        self.op_data.reserved_product_beds = {
            (room, index): names[index]
            for task in locks
            for room, names in task.plan.items()
            if room.startswith("dormitory_")
            for index, name in enumerate(names)
            if name in self.op_data.operators
        }
        self.op_data.reserved_product_replacements = (
            set().union(*(task.product_lock_names for task in locks))
            if locks
            else set()
        )

    def _product_slot_conflicts(self, task):
        conflicts = []
        for lock in self._deferred_product_locks(exclude=task):
            if getattr(lock, "product_wait_return_task", None) is task:
                continue
            recovering = product_wait_resting_replacements(self.op_data, lock)
            slots = {
                (room, index)
                for room, row in task.plan.items()
                for index, name in enumerate(row)
                if name != "Current"
                and (
                    (room, index) in lock.product_lock_slots
                    or name in lock.product_lock_names
                    and not (room.startswith("dorm") and name in recovering)
                )
            }
            if slots:
                conflicts.append((lock, slots))
        return conflicts

    def _defer_conflicting_product_shift_slots(self, task):
        conflicts = self._product_slot_conflicts(task)
        if not conflicts:
            return
        conflicting = set().union(*(slots for _, slots in conflicts))
        changed = {
            (room, index)
            for room, names in task.plan.items()
            for index, name in enumerate(names)
            if name != "Current"
        }
        # 绑组换班保留完整安排和确认责任，不能只执行共享岗位就提交整组状态。
        independent = None
        if (
            changed - conflicting
            and not hasattr(task, "backup_shift_conditions")
            and not getattr(task, "group_shift_transitions", {})
            and not getattr(task, "group_shift_expected", {})
        ):
            if failures := getattr(task, "arrangement_failures", None):
                # 原任务已持有逐房进度，切产物只挂起实际冲突的房间。
                for room in sorted({room for room, _ in conflicting}):
                    if not failures.get(room):
                        self._retain_failed_task(
                            task,
                            "床位或替班已为切产物后的换班预留",
                            [room],
                            dependency=True,
                            arrangement_room=room,
                        )
                        task.execution_failure["product_reservation"] = True
                self._set_arrangement_dispatch(task)
                return
            independent = SchedulerTask(
                time=task.time,
                task_plan=self._plan_for_slots(task.plan, changed - conflicting),
                task_type=task.type,
                meta_data=task.meta_data,
            )
            self.tasks.append(independent)
            task.plan = self._plan_for_slots(task.plan, conflicting)
        dependencies = [lock for lock, _ in conflicts]
        snapshot = build_task_presentation(
            task, self.op_data, predecessors=dependencies
        )
        descriptions, agents = [], []
        for lock, slots in conflicts:
            owner = build_task_presentation(lock, self.op_data)
            agents.extend(
                action["subject"]
                for action in owner["actions"]
                if action["kind"] == "operator"
            )
            for room, names in task.plan.items():
                for index, name in enumerate(names):
                    if (room, index) not in slots:
                        continue
                    if (room, index) in lock.product_lock_slots:
                        position = (
                            f"第{index + 1}张床"
                            if room.startswith("dorm")
                            else f"第{index + 1}位"
                        )
                        label = f"{facility_label(room, self.op_data)} {position}"
                        reserved = lock.plan.get(room, [])
                        resident = reserved[index] if index < len(reserved) else None
                        if resident not in (None, "", "_", "Current", "Free"):
                            description = f"{label}已预留给{resident}"
                            agents.append(resident)
                        else:
                            description = f"{label}已被预留"
                    else:
                        description = f"干员{name}已被预留"
                        agents.append(name)
                    descriptions.append(
                        f"{description}，需等待任务「{owner['title']}」完成"
                    )
        header = (
            "；".join(dict.fromkeys(descriptions))
            + f"，任务「{snapshot['title']}」暂缓执行："
        )
        snapshot["header"] = header
        logger.info(
            format_task_log_message(snapshot, header).replace("\n", "\n    "),
            extra={"log_task": snapshot, "log_agents": list(dict.fromkeys(agents))},
        )
        if independent is not None:
            snapshot = build_task_presentation(independent, self.op_data)
            header = f"已生成可先执行的任务「{snapshot['title']}」，执行时间 {independent.time}"
            snapshot["header"] = header
            logger.info(
                format_task_log_message(snapshot, header).replace("\n", "\n    "),
                extra={"log_task": snapshot},
            )
        raise ProductSwitchDeferred(
            "床位或替班已为切产物后的换班预留", dependencies=dependencies
        )

    def _split_long_product_wait(self, task, error, baseline):
        """实测长等待允许先完成不改变产物的回班，原对象继续持有下班责任。"""
        if (
            task.type != TaskTypes.SHIFT_ON
            or getattr(task, "product_wait_return_task", None) is not None
            or task.retains_execution
            or getattr(task, "backup_shift_active", False)
            or any(
                getattr(task, field, False)
                for field in (
                    "group_shift_expected",
                    "initial_staffing",
                    "exhaust_support",
                    "coordination_admission_plan",
                    "urgent_recovery_request_names",
                    "urgent_recovery_support_names",
                )
            )
        ):
            return
        waits = error.room_deferrals or (error,)
        threshold = self._scheduler_now() + timedelta(minutes=15)
        # 聚合异常给出最近进度时间；整批完成等待按所有已知房间中最晚者判断。
        if (
            any(wait.ready_at is None for wait in waits)
            or max(wait.ready_at for wait in waits) <= threshold
        ):
            return
        transitions = getattr(task, "group_shift_transitions", {})
        returning = {group for group, resting in transitions.items() if not resting}
        departing = {group for group, resting in transitions.items() if resting}
        if not returning or not departing:
            return
        simulation = copy.copy(self)
        simulation.op_data = self.op_data.project_arrangements([])
        simulation.tasks, simulation.waiting_group_shifts = copy.deepcopy(
            (
                [pending for pending in self.tasks if pending is not task],
                getattr(self, "waiting_group_shifts", []),
            )
        )
        simulation._refresh_deferred_product_reservations()
        intent = {}
        for group in returning:
            for name in simulation.op_data.shift_group_members(group):
                operator = simulation.op_data.operators[name]
                if operator.room and not operator.room.startswith("dorm"):
                    intent.setdefault(
                        operator.room,
                        ["Current"] * len(simulation.op_data.plan[operator.room]),
                    )[operator.index] = name
        if not intent:
            return
        early = SchedulerTask(task_type=TaskTypes.SHIFT_ON, task_plan=intent)
        simulation.task = early
        try:
            simulation._prepare_group_shift(early)
            simulation._prepare_shift_backup(early)
            simulation._prepare_group_shift(early)
            if any(getattr(early, "group_shift_transitions", {}).values()):
                return
            conditions = getattr(
                early, "backup_shift_conditions", simulation.op_data.plan_condition
            )
            backup_group = getattr(
                early, "backup_group", simulation.op_data.backup_group
            )
            if simulation.op_data.swap_plan(
                conditions, refresh=True, backup_group=backup_group
            ):
                return
            projected = simulation.op_data.project_arrangements([early.plan])
            projected.commit_group_shifts(early.group_shift_transitions)
            retained_dorm = {}
            for room, names in task.plan.items():
                if not room.startswith("dorm"):
                    continue
                for index, name in enumerate(names):
                    operator = projected.operators.get(name)
                    if operator is not None and (
                        operator.group not in departing
                        and not any(
                            binding["group"] in departing
                            for binding in operator.group_bindings
                        )
                        and not operator.is_working()
                    ):
                        retained_dorm.setdefault(room, ["Current"] * len(names))[
                            index
                        ] = name
            _merge_shift_transition(early.plan, retained_dorm, projected)
            projected = simulation.op_data.project_arrangements([early.plan])
            projected.commit_group_shifts(early.group_shift_transitions)
            simulation.op_data = projected
            reserved_names, reserved_slots, _, _ = (
                simulation._dorm_recovery_reservations(simulation.tasks)
            )
            fill = plan_dorm_fill(
                projected,
                simulation.tasks,
                empty_only=True,
                reserved_names=reserved_names,
                reserved_slots=reserved_slots,
                defer_allocation=True,
            )
            if fill is not None:
                _merge_shift_transition(early.plan, fill.plan, projected)
            early.plan = prioritize_new_dorm_recovery(
                projected, early.plan, reserved_slots, reserved_names=reserved_names
            )
            early.plan = plan_dorm_isolation(
                projected, early.plan, reserved_slots, reserved_names=reserved_names
            )
            # 回班和补床也可能触发产物条件；这时两批均继续等待。
            products, _ = self._products_after_arrangement(early.plan)
            if products != baseline:
                return
            after_return = simulation.op_data.project_arrangements([early.plan])
            after_return.commit_group_shifts(early.group_shift_transitions)
            selection = self._evaluate_backup_selection(after_return)
            if selection.conditions != conditions or selection.group_id != backup_group:
                return
            simulation.op_data = after_return
            # 从原最终安排提取下班目标，再按提前回班后的真实位置重建恢复床位。
            slots = set()
            for room, names in task.plan.items():
                for index, name in enumerate(names):
                    if name == "Current":
                        continue
                    owner = (
                        self.op_data.operators.get(name)
                        if room.startswith("dorm")
                        else self.op_data.operators.get(
                            self.op_data.plan[room][index].agent
                        )
                    )
                    if owner is not None and (
                        owner.group in departing
                        or any(
                            binding["group"] in departing
                            for binding in owner.group_bindings
                        )
                    ):
                        slots.add((room, index))
            remaining = SchedulerTask(
                task_type=task.type,
                task_plan=self._plan_for_slots(task.plan, slots),
            )
            remaining.group_shift_transitions = {group: True for group in departing}
            remaining.coordination_request_names = [
                name
                for name in getattr(task, "coordination_request_names", ())
                if (operator := after_return.operators.get(name)) is not None
                and (
                    operator.group in departing
                    or any(
                        binding["group"] in departing
                        for binding in operator.group_bindings
                    )
                )
            ]
            if set(getattr(task, "coordination_request_names", ())) - set(
                remaining.coordination_request_names
            ):
                return
            remaining.ordinary_coordination = bool(remaining.coordination_request_names)
            simulation.task = remaining
            simulation.tasks = [
                pending for pending in simulation.tasks if pending is not early
            ]
            simulation._prepare_group_shift(remaining)
            simulation._prepare_shift_backup(remaining)
            simulation._prepare_group_shift(remaining)
            if any(
                group not in departing or not resting
                for group, resting in remaining.group_shift_transitions.items()
            ):
                return
            final_products, _ = simulation._products_after_arrangement(remaining.plan)
            original_products, _ = self._products_after_arrangement(task.plan)
            if final_products != original_products:
                return
            final = after_return.project_arrangements([])
            if final.swap_plan(
                getattr(remaining, "backup_shift_conditions", final.plan_condition),
                refresh=True,
                backup_group=getattr(remaining, "backup_group", final.backup_group),
            ):
                return
            final._apply_projected_arrangements([remaining.plan])
            for room, names in task.plan.items():
                for index, name in enumerate(names):
                    if name == "Current":
                        continue
                    if name == "":
                        if final.get_current_operator(room, index) is not None:
                            return
                        continue
                    if name == "Free":
                        if not any(
                            index < len(step.plan.get(room, ()))
                            and step.plan[room][index] != "Current"
                            for step in (early, remaining)
                        ):
                            return
                        continue
                    if room.startswith("dorm"):
                        if not final.operators[name].is_resting():
                            return
                    elif (
                        actual := final.get_current_operator(room, index)
                    ) is None or actual.name != name:
                        return
        except (ProductSwitchDeferred, ValueError):
            # 不能证明前后两批均可执行时保留原批次，不制造新的恢复或重试时间。
            return
        early.product_wait_independent_return = True
        early.execution_retained = True
        early.dorm_fill_plan = {
            room: list(names)
            for room, names in early.plan.items()
            if room.startswith("dorm")
        }
        for field in (
            "backup_shift_intent",
            "backup_shift_conditions",
            "backup_group",
            "backup_explicit_slots",
            "backup_retention_releases",
            "backup_retention_admissions",
            "backup_retention_empty_slots",
            "group_shift_transitions",
            "group_shift_expected",
            "dorm_fill_plan",
            "ordinary_coordination",
            "coordination_request_names",
        ):
            task.__dict__.pop(field, None)
            if hasattr(remaining, field):
                setattr(task, field, copy.deepcopy(getattr(remaining, field)))
        task.plan = remaining.plan
        task.product_wait_return_task = early
        self.tasks.append(early)
        retained_snapshot = build_task_presentation(
            task, after_return, predecessors=(early,)
        )
        retained_snapshot["backups"] = [
            change for change in retained_snapshot["backups"] if change["name"].strip()
        ]
        descriptions = []
        targets = getattr(task, "pending_product_targets", None) or {
            room: target
            for room, target in original_products.items()
            if target != baseline.get(room)
        }
        for room, target in targets.items():
            if error.rooms and room not in error.rooms:
                continue
            room_wait = next((item for item in waits if room in item.rooms), None)
            wait = room_wait or error
            definitions = (
                MANUFACTURE_PRODUCTS
                if target in MANUFACTURE_PRODUCTS
                else TRADE_PRODUCTS
            )
            manufacture = target in MANUFACTURE_PRODUCTS
            actual = self.op_data.facility_states.get(room, {}).get("product")
            before = definitions.get(actual)
            after = definitions.get(target)
            previous = (
                (before.name if manufacture else before.strategy_name)
                if before
                else "尚未确认"
            )
            following = (
                (after.name if manufacture else after.strategy_name)
                if after
                else "尚未确认"
            )
            operation = "切换产物" if manufacture else "切换订单类型"
            transition = f"{facility_label(room, self.op_data)} {operation} {previous} → {following}"
            reason = str(wait)
            if reason.startswith(("无人机不足", "批量切产物无人机不足")):
                transition += "时无人机不足"
            elif getattr(wait, "log_reason", None) == "production":
                transition += "时当前产物尚未完成"
            elif getattr(wait, "log_reason", None) == "confirmation":
                transition += "的确认时间尚未到达"
            else:
                transition += f"暂缓（{reason}）"
            ready_at = (
                room_wait.ready_at
                if room_wait is not None
                else max(item.ready_at for item in waits)
            )
            duration = format_wait_duration(
                math.ceil((ready_at - self._scheduler_now()).total_seconds())
            ).replace(" 分", " 分钟")
            descriptions.append(f"{transition}，预计还需等待 {duration}")
        if not descriptions:
            duration = format_wait_duration(
                math.ceil(
                    (
                        max(item.ready_at for item in waits) - self._scheduler_now()
                    ).total_seconds()
                )
            ).replace(" 分", " 分钟")
            descriptions.append(f"{error}，预计还需等待 {duration}")
        header = (
            "；".join(descriptions)
            + f"，任务「{retained_snapshot['title']}」暂缓执行："
        )
        retained_snapshot["header"] = header
        logger.info(
            format_task_log_message(retained_snapshot, header).replace("\n", "\n    "),
            extra={"log_task": retained_snapshot},
        )
        early_snapshot = build_task_presentation(early, self.op_data)
        early_snapshot["backups"] = [
            change for change in early_snapshot["backups"] if change["name"].strip()
        ]
        header = (
            f"已生成可先执行的任务「{early_snapshot['title']}」，执行时间 {early.time}"
        )
        early_snapshot["header"] = header
        logger.info(
            format_task_log_message(early_snapshot, header).replace("\n", "\n    "),
            extra={"log_task": early_snapshot},
        )

    def _switch_products_before_arrangement(self, task):
        """把将由本次换班触发的切产物作为换班的前置操作。"""
        if not self._product_switching_enabled():
            self._discard_product_switches()
            return
        if not (
            getattr(task, "pending_product_targets", {})
            or getattr(task, "product_shift_locked", False)
        ) and (
            any(
                pending is not task and getattr(pending, "backup_shift_active", False)
                for pending in self.tasks
            )
            or any(
                pending.type == TaskTypes.FIAMMETTA
                and pending.time <= self._scheduler_now()
                for pending in task_view(self.tasks, TaskScope.DISPATCH, self.op_data)
            )
        ):
            # 独立换人沿用生效配置，前一轮换班或充能完成后再推演产物。
            return
        if not getattr(self.op_data, "products", None) and not any(
            getattr(plan, "products", None)
            for plan in getattr(self.op_data, "backup_plans", [])
        ):
            return
        baseline = self.op_data.products
        baseline, _ = self._products_after_arrangement({})
        products, projected_plan = self._products_after_arrangement(task.plan)
        queued = [
            pending
            for pending in self.tasks
            if pending.type == TaskTypes.SWITCH_PRODUCT
            and pending.time <= self._scheduler_now()
            and not getattr(pending, "execution_failure", None)
        ]
        queued_rooms = {
            parse_product_task_meta(pending.meta_data)[0] for pending in queued
        }
        targets = {}
        switches = []
        for room, target in products.items():
            if target == baseline.get(room) and room not in queued_rooms:
                continue
            room_plan = projected_plan.get(room) or []
            if not room_plan:
                continue
            facility = room_plan[0].facility
            valid = (facility == "制造站" and target in MANUFACTURE_PRODUCTS) or (
                facility == "贸易站" and target in TRADE_PRODUCTS
            )
            if not valid:
                continue
            actual = self.op_data.facility_states.get(room, {}).get("product")
            if actual == target or (
                actual is None and target == self.op_data.products.get(room)
            ):
                continue
            if (
                facility == "制造站"
                and self._confirmed_empty_manufacture_room(room)
                and any(slot.agent in self.op_data.operators for slot in room_plan)
            ):
                # 空站先等排班补岗，其他房间的换班可以继续执行。
                continue
            targets[room] = target
            switches.append(
                SchedulerTask(
                    task_type=TaskTypes.SWITCH_PRODUCT,
                    meta_data=product_task_meta(room, target),
                )
            )
        if switches:
            task.pending_product_targets = targets
            try:
                self.switch_base_products(switches, before_arrangement=True)
            except ProductSwitchDeferred as error:
                self._split_long_product_wait(task, error, baseline)
                slots = self._product_dependent_slots(
                    task.plan, targets, baseline, products
                )
                self._reserve_deferred_product_shift(
                    task, slots, deferred=error, targets=targets
                )
                self._refresh_deferred_product_reservations()
                raise
        unfinished = {
            room: target
            for room, target in targets.items()
            if self.op_data.facility_states.get(room, {}).get("product") != target
        }
        if unfinished:
            raise ProductSwitchFailed(
                f"换班前切换实测未达到目标：{unfinished}", unfinished
            )
        # 只撤销最终目标已实测满足的到期切换；未完成房间仍保留原任务。
        settled = {
            id(pending)
            for pending in queued
            for room, _ in (parse_product_task_meta(pending.meta_data),)
            if room in products
            and self.op_data.facility_states.get(room, {}).get("product")
            == products[room]
        }
        self.tasks[:] = [
            pending for pending in self.tasks if id(pending) not in settled
        ]
        if switches:
            task.product_switched_before_arrangement = True

    def _refresh_orders_after_product_switch(self):
        """产物切换及驻员安排完成后，作废旧订单估计并请求重新读取。"""
        rooms = set(self.op_data.run_order_rooms)
        if not rooms:
            return
        self._invalidate_order_estimates(rooms)
        refreshes = {}
        for room in sorted(rooms):
            refresh = self._queue_order_refresh(room)
            if refresh is not None:
                refreshes[room] = refresh
        if refreshes:
            self._remember_order_read_log_cohort(refreshes)
