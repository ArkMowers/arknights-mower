import copy

from arknights_mower.solvers.base_scheduler.arrangement import (
    GroupShiftBlocked,
    ProductSwitchDeferred,
    _assigned_operator_names,
    _merge_dorm_arrangement,
    _merge_shift_transition,
)
from arknights_mower.solvers.base_scheduler.backup_transition import (
    _backup_timing_runtime,
    _log_backup_calculation,
)
from arknights_mower.utils import config
from arknights_mower.utils.calculated_mood import log_mood_calculation
from arknights_mower.utils.dorm_candidates import dorm_candidate_mood
from arknights_mower.utils.dorm_recovery import (
    has_pending_roommate_readback,
    remember_roommate_target,
)
from arknights_mower.utils.log import logger
from arknights_mower.utils.plan import RIGHT_SIDE_ROOM_CAPACITY
from arknights_mower.utils.scheduler_task import (
    SchedulerTask,
    TaskScope,
    TaskTypes,
    blocked_run_order_ids,
    dorm_rebalance_signature,
    plan_dorm_fill,
    plan_dorm_isolation,
    prioritize_new_dorm_recovery,
    resolve_mastery_backup_tasks,
    simplify_dorm_fill,
    task_view,
    try_reorder,
)
from arknights_mower.utils.task_presentation import (
    backup_changes,
    build_task_presentation,
    format_backup_changes,
    format_task_log_message,
    remember_backup_changes,
)


class ShiftCycleMixin:
    """在隔离的排班状态上预演整轮换班，收敛后应用副表安排。"""

    @log_mood_calculation("完整换班")
    @_log_backup_calculation("完整换班")
    def _prepare_shift_cycle(self, task):
        """在副本中收敛换班、副表、后续轮休和补床，成功后一次提交最终安排。"""
        self._resume_waiting_group_shifts(refresh_migrations_only=True)
        preceding = getattr(task, "product_wait_return_task", None)
        if preceding is not None and any(
            pending is preceding for pending in self.tasks
        ):
            raise ProductSwitchDeferred(
                "等待独立回班完成后继续切产物", dependencies=(preceding,)
            )
        if getattr(task, "product_wait_independent_return", False):
            # 已独立推演的回班只执行自身目标，不能再次合并等待切产物的下班。
            return
        if getattr(self, "maintenance_entry_pending", False):
            pending = [
                queued
                for queued in task_view(self.tasks, TaskScope.DISPATCH, self.op_data)
                if queued is not task
                and getattr(queued, "maintenance_advance_before_backup", False)
            ]
            if pending:
                raise ProductSwitchDeferred(
                    "等待停服前提前跑单及原班恢复完成后再换班", dependencies=pending
                )
            self.maintenance_entry_pending = False
        if has_pending_roommate_readback(task):
            # 名单相同仍可能给错单回，原任务需要进房核对。
            return
        if task.retains_execution or (
            getattr(task, "product_shift_locked", False)
            and hasattr(task, "backup_shift_conditions")
        ):
            # 已完成副表推演的整批预约保留最终安排；仅预约槽位的任务仍需准备换班。
            return
        if (self._initial_mood_read_pending()) or getattr(
            task, "backup_shift_active", False
        ):
            return
        projection_now = getattr(self.op_data, "_projection_now", None)
        if projection_now is None and self.op_data.mood_calculation_enabled:
            projection_now = self._scheduler_now()
        waiting_shifts = task.type == TaskTypes.SHIFT_ON and getattr(
            self, "waiting_group_shifts", ()
        )
        agreed_return = self._waiting_return_can_progress(task)
        releases_bed = (
            not agreed_return
            and waiting_shifts
            and self._return_releases_waiting_recovery(
                task, task.plan, now=projection_now
            )
        )
        if agreed_return or releases_bed:
            prepared = copy.copy(task)
            prepared.plan = copy.deepcopy(task.plan)
            self._prepare_shift_backup(prepared, now=projection_now)
            if (
                getattr(
                    prepared, "backup_shift_conditions", self.op_data.plan_condition
                )
                == self.op_data.plan_condition
                and getattr(prepared, "backup_group", self.op_data.backup_group)
                == self.op_data.backup_group
                and (
                    self._waiting_return_can_progress(prepared)
                    or releases_bed
                    and (
                        prepared.plan == task.plan
                        or self._return_releases_waiting_recovery(
                            task, prepared.plan, now=projection_now
                        )
                    )
                )
            ):
                # 先完成这份回班，实际释放床位后再重验挂起的整批换班。
                # 不把其他普通轮休并入前置回班，避免重新占用刚释放的床位。
                task.__dict__.update(prepared.__dict__)
                return
        if getattr(task, "exhaust_support", False):
            # 先确认前置接岗，再由原用尽任务重算下班；普通轮休不能在此抢床。
            self._prepare_shift_backup(task, now=projection_now)
            self._skip_vacated_dorm_fills(
                task.plan, getattr(task, "backup_explicit_slots", ())
            )
            return
        # 肥鸭、延期切产物和临近关键任务仍由原有调度边界处理。
        probe = SchedulerTask(task_type=TaskTypes.FILL_DORM)
        simplify_dorm_fill(probe, self.tasks, op_data=self.op_data)
        if (
            getattr(probe, "simple_dorm_fill", False)
            or any(
                getattr(t, "backup_shift_active", False)
                for t in self.tasks
                if t is not task
            )
            or any(
                t.type == TaskTypes.FIAMMETTA
                and t.time <= self._scheduler_now()
                or getattr(t, "backup_shift_active", False)
                or getattr(t, "product_shift_locked", False)
                for t in task_view(self.tasks, TaskScope.DISPATCH, self.op_data)
                if t is not task
            )
            or getattr(task, "product_shift_locked", False)
        ):
            self._prepare_shift_backup(task, now=projection_now)
            recovery_data = self.op_data
            conditions = getattr(
                task, "backup_shift_conditions", self.op_data.plan_condition
            )
            backup_group = getattr(task, "backup_group", self.op_data.backup_group)
            if (
                conditions != self.op_data.plan_condition
                or backup_group != self.op_data.backup_group
            ):
                recovery_data = self.op_data.project_arrangements(
                    [], now=projection_now
                )
                if error := recovery_data.swap_plan(
                    conditions, refresh=True, backup_group=backup_group
                ):
                    raise ValueError(f"换班恢复分配预演失败：{error}")
            order_changed = (
                dorm_rebalance_signature(self.op_data)[0]
                != dorm_rebalance_signature(recovery_data)[0]
            )
            reserved_names, reserved_slots, _, _ = self._dorm_recovery_reservations(
                [
                    pending
                    for pending in self.tasks
                    if pending is not task
                    and (
                        pending.type != TaskTypes.SHIFT_ON or pending.retains_execution
                    )
                ],
                op_data=recovery_data,
                returning_groups=self._returning_groups_releasing_waits(task),
            )
            task.plan = prioritize_new_dorm_recovery(
                recovery_data,
                task.plan,
                reserved_slots | set(getattr(task, "backup_explicit_slots", ())),
                reserved_names=reserved_names,
                configuration_changed=order_changed,
            )
            task.plan = plan_dorm_isolation(
                recovery_data,
                task.plan,
                reserved_slots | set(getattr(task, "backup_explicit_slots", ())),
                reserved_names=reserved_names,
                reallocating_names=(
                    {bed.name for bed in self.op_data.dorm if bed.name}
                    if order_changed
                    else ()
                ),
            )
            return
        waiting_shifts = getattr(self, "waiting_group_shifts", ())
        if getattr(task, "initial_staffing", False) and waiting_shifts:
            transitions = self.op_data.arrangement_group_transitions(task.plan)
            still_waiting, releasable = self._initial_staffing_backup_waits(transitions)
            if releasable:
                # 只有最终安排能让全部前置组回班，才采用暂时释放预约的预演。
                try:
                    if self._converge_shift_cycle(
                        task,
                        projection_now,
                        still_waiting,
                        required_returns={
                            group
                            for pending in releasable
                            for group in pending.group_shift_waiting
                        },
                    ):
                        return
                except (ProductSwitchDeferred, ValueError):
                    pass
        self._converge_shift_cycle(task, projection_now, waiting_shifts)

    def _skip_vacated_dorm_fills(self, plan, explicit_slots):
        """接岗自动腾出的床留给后续下班，整间只有这些空床时省去补位。"""
        moving = {
            name
            for row in plan.values()
            for name in row
            if name not in ("Current", "Free", "")
        }
        for room, row in list(plan.items()):
            if not room.startswith("dorm") or "Free" not in row:
                continue
            if all(
                name == "Current"
                or name == "Free"
                and (room, i) not in explicit_slots
                and (resident := self.op_data.get_current_operator(room, i)) is not None
                and resident.name in moving
                for i, name in enumerate(row)
            ):
                del plan[room]

    def _converge_shift_cycle(
        self, task, projection_now, waiting_shifts, *, required_returns=()
    ):
        timing = _backup_timing_runtime.current
        if self.op_data.backup_plans:
            timing.start()
        intent = copy.deepcopy(getattr(task, "backup_shift_intent", task.plan))
        explicit_slots = set(getattr(task, "backup_explicit_slots", ()))
        ordinary = {
            TaskTypes.SHIFT_ON,
            TaskTypes.SHIFT_OFF,
            TaskTypes.EXHAUST_OFF,
            TaskTypes.SELF_CORRECTION,
            TaskTypes.RE_ORDER,
            TaskTypes.FILL_DORM,
        }

        def required_departure_names(planned):
            if getattr(planned, "ordinary_coordination", False) or planned.type not in (
                TaskTypes.SHIFT_OFF,
                TaskTypes.EXHAUST_OFF,
            ):
                return set()
            return {
                name
                for room, names in getattr(
                    planned, "backup_shift_intent", planned.plan
                ).items()
                if room.startswith("dorm")
                for name in names
                if (op := self.op_data.operators.get(name)) is not None
                and op.is_high()
                and not op.room.startswith("dorm")
                and not op.workaholic
                and op.is_working()
                and (
                    (mood := dorm_candidate_mood(self.op_data, name)) is None
                    or mood < op.upper_limit
                )
            }

        current_required = required_departure_names(task)
        coalesced = [
            t
            for t in task_view(self.tasks, TaskScope.REPLAN)
            if t is not task
            and t.type in ordinary
            and t.plan
            and not getattr(t, "exhaust_support", False)
            and not getattr(t, "urgent_recovery_request_names", ())
            and t.time <= self._scheduler_now()
            and not getattr(t, "strict_mood_limit", False)
            and not getattr(t, "dorm_recovery_restore", [])
            and not has_pending_roommate_readback(t)
        ]
        consumed = set()
        ordinary_requests = list(
            getattr(task, "coordination_request_names", ())
            if getattr(task, "ordinary_coordination", False)
            else ()
        )
        for queued in sorted(coalesced, key=lambda t: t.time):
            if not current_required and required_departure_names(queued):
                continue
            # 未执行的普通补床重新计算，不能作为轮休前必须保留的入住意图。
            if queued.type != TaskTypes.FILL_DORM:
                combined = copy.deepcopy(intent)
                _merge_shift_transition(
                    combined,
                    getattr(queued, "backup_shift_intent", queued.plan),
                    self.op_data,
                )
                explicit = self._plan_for_slots(intent, explicit_slots)
                _merge_shift_transition(
                    explicit,
                    self._plan_for_slots(
                        queued.plan, getattr(queued, "backup_explicit_slots", ())
                    ),
                    self.op_data,
                )
                _merge_shift_transition(combined, explicit, self.op_data)
                combined_explicit = explicit_slots | set(
                    getattr(queued, "backup_explicit_slots", ())
                )
                if not self.op_data.normalize_shared_arrangement(
                    combined,
                    explicit_slots=combined_explicit,
                    excluded_names=self._protected_facility_names(),
                    excluded_replacements=self._protected_facility_names(
                        include_configured=False
                    ),
                ):
                    continue
                intent = combined
                explicit_slots = combined_explicit
                if getattr(queued, "ordinary_coordination", False):
                    ordinary_requests.extend(queued.coordination_request_names)
            consumed.add(id(queued))
        explicit_work = {
            (room, index, name)
            for source in (task, *coalesced)
            if source is task or id(source) in consumed
            for room, row in source.plan.items()
            if not room.startswith("dorm")
            for index, name in enumerate(row)
            if (room, index) in getattr(source, "backup_explicit_slots", ())
            and name not in ("", "Current", "Free")
        }
        required_names = set().union(
            current_required,
            *(
                required_departure_names(planned)
                for planned in coalesced
                if id(planned) in consumed
            ),
        )
        required_recovery = {
            name
            for planned in [task, *coalesced]
            if (planned is task or id(planned) in consumed)
            and planned.type in (TaskTypes.SHIFT_OFF, TaskTypes.EXHAUST_OFF)
            and not getattr(planned, "ordinary_coordination", False)
            for room, names in planned.plan.items()
            if room.startswith("dorm")
            for name in names
            if name in self.op_data.operators
        }
        required_groups = {
            self.op_data.operators[name].group
            for name in required_recovery
            if self.op_data.operators[name].group
        }
        ordinary_requests = [
            name
            for name in ordinary_requests
            if name not in required_recovery
            and self.op_data.operators[name].group not in required_groups
        ]
        simulation = copy.copy(self)
        # 求值模型只读复用；eval 注入的 Python 内建对象不能全部深拷贝。
        simulation.op_data = copy.deepcopy(
            self.op_data, {id(self.op_data.eval_model): self.op_data.eval_model}
        )
        if projection_now is not None:
            simulation.op_data._projection_now = projection_now
            simulation.op_data._projection_deadlines = {}
            for operator in simulation.op_data.operators.values():
                operator._projection_now = projection_now
                operator._projection_deadlines = (
                    simulation.op_data._projection_deadlines
                )
        simulation.op_data.commit_group_shifts(
            getattr(task, "group_shift_transitions", {})
        )
        pending = [t for t in self.tasks if t is not task and id(t) not in consumed]
        pending_exhaust = self._exhaust_task_signatures(tasks=pending)
        step = SchedulerTask(task_type=task.type, task_plan=copy.deepcopy(intent))
        step.backup_explicit_slots = explicit_slots
        step.ordinary_coordination = bool(ordinary_requests)
        step.coordination_request_names = list(dict.fromkeys(ordinary_requests))
        step.dorm_fill_plan = copy.deepcopy(getattr(task, "dorm_fill_plan", {}))
        initial_correction = getattr(task, "initial_staffing", False)
        initial_staffing_returns = set(getattr(task, "initial_staffing_returns", ()))
        returning_groups = self._returning_groups_releasing_waits(task)
        returning = set()
        seen = set()
        # Free 是执行时按游戏列表选人的占位符，预演不能把它当作已知干员。
        unresolved = set()
        ordinary_unknown = set()
        # 仅跟踪尚无本房安排的原床。住客调往别房时，这些床随调动腾出。
        untouched_beds = {
            (op.current_room, op.current_index): op.name
            for op in self.op_data.operators.values()
            if op.current_room.startswith("dorm")
        }
        vacated_beds = set()
        roommate_targets = {}
        initial_dorm_order = tuple(self.op_data.config.dorm_order)

        initial_step = True
        for _ in range(64):
            timing.rounds["完整换班"] += 1
            simulation.tasks, simulation.waiting_group_shifts = copy.deepcopy(
                (pending, list(waiting_shifts))
            )
            simulation.task = step
            previous_dorm_layout = dorm_rebalance_signature(simulation.op_data)
            simulation._prepare_shift_backup(step)
            if initial_step:
                intent = copy.deepcopy(getattr(step, "backup_shift_intent", step.plan))
                ordinary_requests = list(step.coordination_request_names)
                initial_step = False
            else:
                ordinary_requests.extend(step.coordination_request_names)
            simulation.op_data.commit_group_shifts(
                {
                    group: False
                    for group in getattr(step, "ordinary_exhaust_blocked_groups", ())
                }
            )
            explicit_slots = set(getattr(step, "backup_explicit_slots", ()))
            conditions = getattr(
                step, "backup_shift_conditions", simulation.op_data.plan_condition
            )
            if error := simulation.op_data.swap_plan(
                conditions,
                refresh=True,
                backup_group=getattr(step, "backup_group", None),
            ):
                raise ValueError(f"完整换班预演失败：{error}")
            if projection_now is not None:
                simulation.op_data._projection_deadlines.clear()
            # 后续轮次和最终补床均从 pending 复制，失效预约不能重新进入演算。
            if simulation._invalidate_changed_exhaust_tasks(
                pending_exhaust, tasks=pending
            ):
                simulation.tasks = copy.deepcopy(pending)
            reserved_names, reserved_slots, waiting_names, waiting_slots = (
                simulation._dorm_recovery_reservations(
                    [
                        pending
                        for pending in simulation.tasks
                        if pending.type != TaskTypes.SHIFT_ON
                        or pending.retains_execution
                    ],
                    returning_groups=returning_groups,
                )
            )
            waiting_names.update(getattr(task, "backup_retention_releases", ()))
            # 本批退出保留的无主岗位住客清为空闲，不由后续普通补床立即吸回。
            waiting_names.update(
                name
                for name in set(self.op_data.config.free_room_exclusions)
                - set(simulation.op_data.config.free_room_exclusions)
                if (op := simulation.op_data.operators.get(name)) is not None
                and not op.room
            )
            reserved_names.update(waiting_names)
            reserved_slots.update(waiting_slots)
            requested = step.plan
            current_layout = dorm_rebalance_signature(simulation.op_data)
            layout_changed = previous_dorm_layout != current_layout
            order_changed = initial_dorm_order != current_layout[0]
            protected_slots = reserved_slots | explicit_slots
            step.plan = prioritize_new_dorm_recovery(
                simulation.op_data,
                requested,
                protected_slots,
                reserved_names=reserved_names,
                configuration_changed=layout_changed,
            )
            step.plan = plan_dorm_isolation(
                simulation.op_data,
                step.plan,
                protected_slots,
                reserved_names=reserved_names,
                reallocating_names=(
                    {bed.name for bed in simulation.op_data.dorm if bed.name}
                    if order_changed
                    else ()
                ),
            )
            if layout_changed or order_changed:
                roommate_targets.clear()
            elif not (simulation.op_data.runtime_conf or config.conf).dorm_isolation:
                roommate_targets.update(
                    self._keep_measured_shift_beds(
                        simulation.op_data,
                        step,
                        requested,
                        vacated_beds,
                        protected_slots,
                        reserved_names,
                    )
                )
            simulation._suppress_train_arrangement(step.plan)
            simulation._suppress_retained_arrangements(
                step.plan, returning_groups=returning_groups
            )
            return_plan = step.plan
            if initial_correction:
                # 初始化纠错只是驻员建议，允许低心情主班在本轮直接下班。
                # 已到期的明确换班及副表岗位仍保留原有回班意图。
                return_plan = self._plan_for_slots(step.plan, explicit_slots)
                for queued in coalesced:
                    if id(queued) in consumed and not getattr(
                        queued, "initial_staffing", False
                    ):
                        _merge_shift_transition(
                            return_plan, queued.plan, simulation.op_data
                        )
                initial_staffing_returns.update(_assigned_operator_names(return_plan))
                returning_groups.update(
                    group
                    for group, resting in simulation.op_data.arrangement_group_transitions(
                        return_plan
                    ).items()
                    if not resting
                )
                initial_correction = False
            returning.update(
                name
                for name in _assigned_operator_names(return_plan)
                if name in simulation.op_data.operators
                and not simulation.op_data.operators[name].is_working()
            )
            previous_positions = {
                name: (op.current_room, op.current_index)
                for name, op in simulation.op_data.operators.items()
            }
            returning_groups.update(
                group
                for group, resting in simulation.op_data.arrangement_group_transitions(
                    return_plan
                ).items()
                if not resting and simulation.op_data.group_is_resting(group)
            )
            simulation.op_data._apply_projected_arrangements([step.plan])
            for room, names in step.plan.items():
                for index, name in enumerate(names):
                    if name in previous_positions:
                        simulation._record_dorm_admission(
                            name, room, index, previous_positions[name]
                        )
            for room, names in step.plan.items():
                fill_row = step.dorm_fill_plan.get(room, [])
                for index, name in enumerate(names):
                    if name != "Current":
                        untouched_beds.pop((room, index), None)
                    if name == "Free":
                        unresolved.add((room, index))
                        if index < len(fill_row) and fill_row[index] == "Free":
                            ordinary_unknown.add((room, index))
                        else:
                            ordinary_unknown.discard((room, index))
                    elif name != "Current":
                        unresolved.discard((room, index))
                        ordinary_unknown.discard((room, index))
            vacated_beds = {
                bed
                for bed, name in untouched_beds.items()
                if bed not in explicit_slots
                and (resident := simulation.op_data.operators.get(name)) is not None
                and resident.current_room not in ("", bed[0])
            }
            state = (
                tuple(conditions),
                tuple(sorted(unresolved)),
                tuple(sorted(explicit_slots)),
                tuple(
                    (name, op.current_room, op.current_index)
                    for name, op in simulation.op_data.operators.items()
                ),
            )
            if state in seen:
                raise ValueError("完整换班预演出现循环，保留原任务，暂不执行换人")
            seen.add(state)
            simulation.total_agent = [
                op
                for op in simulation.op_data.operators.values()
                if op.is_high() and not op.room.startswith("dorm")
            ]
            previous_task_count = len(simulation.tasks)
            rest = simulation.resting(
                returning=returning, returning_groups=returning_groups
            )
            rest_requests = [
                name
                for planned in simulation.tasks[previous_task_count:]
                if planned.type == TaskTypes.SHIFT_OFF
                and getattr(planned, "ordinary_coordination", False)
                for name in planned.coordination_request_names
            ]
            _merge_dorm_arrangement(
                rest,
                try_reorder(
                    simulation.op_data,
                    rest,
                    tasks=simulation.tasks,
                    reserved_names=waiting_names,
                    reserved_slots=waiting_slots,
                )
                or {},
            )
            ordinary_fill = {}
            if not rest:
                # 副表可能改变刚选中的替班合法性；缓存纠错也在预演中完成。
                rest = (
                    simulation.agent_get_mood(
                        read_rooms=False,
                        return_plan=True,
                        explicit_slots=explicit_slots,
                    )
                    or {}
                )
                for room, names in rest.items():
                    for index, name in enumerate(names):
                        current = simulation.op_data.get_current_operator(room, index)
                        if current is not None and current.name == name:
                            names[index] = "Current"
                rest = {
                    room: names
                    for room, names in rest.items()
                    if any(name != "Current" for name in names)
                }
            if not rest:
                # 各组下班后按常规规则补空床或接管床位，换人触发的副表继续参与收敛。
                simulation.tasks, simulation.waiting_group_shifts = copy.deepcopy(
                    (pending, list(waiting_shifts))
                )
                # 本轮下班主班还未实际入住，沿用其床位预约，避免拆分换班时丢失恢复位置。
                departure_slots = {
                    bed.position
                    for bed in simulation.op_data.dorm
                    if (op := simulation.op_data.get_current_operator(*bed.position))
                    and op.is_high()
                    and (actual := self.op_data.operators.get(op.name)) is not None
                    and not actual.is_resting()
                }
                fill = plan_dorm_fill(
                    simulation.op_data,
                    simulation.tasks,
                    reserved_names=waiting_names,
                    reserved_slots=waiting_slots | explicit_slots | departure_slots,
                    defer_allocation=True,
                )
                if fill is not None:
                    _merge_shift_transition(rest, fill.plan, simulation.op_data)
                    _merge_dorm_arrangement(ordinary_fill, fill.plan)
            # 不重复预演无法缓存的游戏选人，留给最终换人时一次读取。
            for room, names in rest.items():
                for index, name in enumerate(names):
                    if name == "Free" and (room, index) in unresolved:
                        names[index] = "Current"
            rest = {
                room: names
                for room, names in rest.items()
                if any(name != "Current" for name in names)
            }
            simulation._suppress_retained_arrangements(
                rest, returning_groups=returning_groups
            )
            if rest:
                step = SchedulerTask(task_type=TaskTypes.SHIFT_OFF, task_plan=rest)
                step.ordinary_coordination = bool(rest_requests)
                step.coordination_request_names = rest_requests
                step.backup_explicit_slots = explicit_slots
                step.dorm_fill_plan = ordinary_fill
                continue
            final = {}
            retention_exits = (
                set(self.op_data.config.free_room_exclusions)
                | set(getattr(task, "backup_retention_releases", ()))
            ) - set(simulation.op_data.config.free_room_exclusions)
            room_sizes = {
                room: len(slots) for room, slots in simulation.op_data.plan.items()
            }
            # 副表可显式安排未配入主表的右侧设施，最终差异仍需保留。
            for room, _ in explicit_slots:
                if room in RIGHT_SIDE_ROOM_CAPACITY:
                    room_sizes.setdefault(
                        room, len(simulation.op_data.get_current_room(room, True))
                    )
            for room, size in room_sizes.items():
                for index in range(size):
                    old = self.op_data.get_current_operator(room, index)
                    new = simulation.op_data.get_current_operator(room, index)
                    old_name = old.name if old else ""
                    new_name = new.name if new else ""
                    # 别房接走住客即已腾床，只有原宿舍自身的床位安排才需要进房。
                    if (
                        (room, index) in vacated_beds
                        and not new_name
                        and old_name not in retention_exits
                    ):
                        continue
                    if old_name != new_name or (room, index) in unresolved:
                        final.setdefault(room, ["Current"] * size)[index] = (
                            new_name or ("" if old_name in retention_exits else "Free")
                        )
            if (
                getattr(task, "initial_staffing", False)
                or task.type == TaskTypes.RE_ORDER
            ) and any(
                queued.type == TaskTypes.EXHAUST_OFF
                and queued.time <= self._scheduler_now()
                for queued in pending
            ):
                self._skip_vacated_dorm_fills(final, explicit_slots)
            if required_names:
                declared_explicit = simulation._backup_explicit_slots(
                    [False] * len(conditions), [True] * len(conditions)
                )
                effective_explicit = {}
                for room, index, name in explicit_work:
                    if (room, index) not in declared_explicit:
                        effective_explicit.setdefault(
                            room,
                            ["Current"] * len(simulation.op_data.plan.get(room, [])),
                        )[index] = name
                for enabled, backup_plan in zip(
                    conditions, simulation.op_data.backup_plans
                ):
                    if enabled:
                        _merge_shift_transition(
                            effective_explicit,
                            backup_plan.task or {},
                            simulation.op_data,
                        )
                effective_explicit_work = {
                    (room, index, name)
                    for room, row in effective_explicit.items()
                    if not room.startswith("dorm")
                    for index, name in enumerate(row)
                    if name not in ("", "Current", "Free")
                }
                optional = simulation.op_data.standby_candidates(required_names)
                protected = simulation._protected_facility_names()
                for name in required_names:
                    op = simulation.op_data.operators[name]
                    if op.workaholic or name in protected or op.is_resting():
                        continue
                    if not op.current_room:
                        mood = dorm_candidate_mood(simulation.op_data, name)
                        if (
                            name in optional
                            or mood is not None
                            and mood >= op.upper_limit
                        ):
                            continue
                    elif (
                        op.current_room,
                        op.current_index,
                        name,
                    ) in effective_explicit_work:
                        continue
                    else:
                        slots = simulation.op_data.plan.get(op.current_room, [])
                        owner = (
                            simulation.op_data.operators.get(
                                slots[op.current_index].agent
                            )
                            if 0 <= op.current_index < len(slots)
                            else None
                        )
                        if (
                            owner
                            and simulation.op_data.is_same_group_primary_replacement(
                                owner, name
                            )
                        ):
                            continue
                    raise ValueError("原下班目标未完成，保留原任务并等待岗位释放")
            # 回班预演附带的副表任务不能让原普通回班跳过恢复要求。
            if (
                task.type == TaskTypes.SHIFT_ON
                and not getattr(task, "initial_staffing", False)
                and not task.retains_execution
                and not getattr(task, "group_shift_expected", {})
                and not getattr(task, "backup_shift_active", False)
                and not getattr(task, "product_shift_locked", False)
                and not getattr(task, "backup_explicit_slots", ())
                and not getattr(task, "exhaust_support", False)
                and not getattr(task, "dorm_recovery_restore", ())
            ):
                from arknights_mower.utils.group_recovery import (
                    restored_group_recovery_deadline,
                    split_recovery_return,
                )

                effective = self.op_data.project_arrangements([])
                if error := effective.swap_plan(
                    conditions,
                    refresh=True,
                    backup_group=simulation.op_data.backup_group,
                ):
                    raise ValueError(error)
                delayed_groups = set()
                deadline = restored_group_recovery_deadline(
                    self.op_data,
                    effective,
                    returning_groups,
                    now=projection_now,
                    delayed_groups=delayed_groups,
                )
                if deadline is not None:
                    # 附带宿舍重排分别重算，不能把无关组的回班也连成恢复依赖。
                    split = SchedulerTask(
                        task.time,
                        {
                            room: list(row)
                            for room, row in intent.items()
                            if not room.startswith("dorm")
                        },
                        task.type,
                    )
                    independent = []
                    split_recovery_return(
                        self.op_data,
                        split,
                        independent,
                        [
                            name
                            for group in delayed_groups
                            for name in effective.shift_group_members(group)
                        ],
                    )
                    if independent:
                        for sibling in independent:
                            source_times = []
                            for source in (task, *coalesced):
                                if source is not task and id(source) not in consumed:
                                    continue
                                source_intent = getattr(
                                    source, "backup_shift_intent", source.plan
                                )
                                if any(
                                    name != "Current"
                                    and source_intent.get(room, [])[index : index + 1]
                                    == [name]
                                    for room, row in sibling.plan.items()
                                    for index, name in enumerate(row)
                                ):
                                    source_times.append(source.time)
                            sibling.time = min(source_times, default=task.time)
                        trial_solver = copy.copy(self)
                        trial = copy.deepcopy(task)
                        trial.plan = split.plan
                        trial.group_shift_transitions = {}
                        trial.__dict__.pop("backup_shift_intent", None)
                        trial.__dict__.pop("backup_shift_conditions", None)
                        trial.time = max(task.time, deadline)
                        trial_solver.tasks, trial_solver.task = [*pending, trial], trial
                        for sibling in independent:
                            trial_solver.tasks.append(sibling)
                            trial_solver.task = sibling
                            trial_solver._prepare_shift_cycle(sibling)
                        task.__dict__.update(trial.__dict__)
                        resolve_mastery_backup_tasks(trial_solver.tasks, (trial,), task)
                        resolve_mastery_backup_tasks(
                            trial_solver.tasks,
                            [queued for queued in self.tasks if id(queued) in consumed],
                            task,
                        )
                        self.tasks[:] = [
                            task if queued is trial else queued
                            for queued in trial_solver.tasks
                        ]
                        return
                    # 恢复完成前保留原回班意图，不提交预演中的副表安排。
                    task.time = max(task.time, deadline)
                    return
            if any(
                simulation.op_data.group_is_resting(group) for group in required_returns
            ):
                return False
            if getattr(task, "initial_staffing", False):
                task.initial_staffing_returns = initial_staffing_returns
            task.group_shift_transitions = {
                group: resting
                for group, resting in simulation.op_data.group_shift_state.items()
                if self.op_data.group_is_resting(group) != resting
            }
            task.backup_shift_intent = intent
            task.ordinary_coordination = bool(ordinary_requests)
            task.coordination_request_names = list(dict.fromkeys(ordinary_requests))
            task.backup_explicit_slots = explicit_slots
            task.backup_shift_conditions = list(conditions)
            remember_backup_changes(
                task, self.op_data, self.op_data.plan_condition, conditions
            )
            task.backup_group = simulation.op_data.backup_group
            task.plan = final
            for room, (names, target) in roommate_targets.items():
                if (
                    room in final
                    and simulation.op_data.get_current_room(room, True) == names
                ):
                    remember_roommate_target(task, room, names, target)
            self._record_backup_retention(
                task, self.op_data.config.free_room_exclusions, simulation.op_data
            )
            task.dorm_fill_plan = {
                room: [
                    name
                    if name in simulation.op_data.operators
                    and simulation.op_data.operators[name].temporary_dorm_fill
                    or (room, index) in ordinary_unknown
                    else "Current"
                    for index, name in enumerate(names)
                ]
                for room, names in final.items()
                if room.startswith("dorm")
            }
            for pending in self.tasks:
                if id(pending) in consumed:
                    self._capture_shift_refresh_rules(
                        task, getattr(pending, "backup_refresh_rules", {})
                    )
            resolve_mastery_backup_tasks(
                self.tasks,
                [pending for pending in self.tasks if id(pending) in consumed],
                task,
            )
            self.tasks[:] = [t for t in self.tasks if id(t) not in consumed]
            # 满心情兜底入住标记跟随最终名单，不提交预演中的其他状态。
            for room, names in final.items():
                if room.startswith("dorm"):
                    for name in names:
                        if name in self.op_data.operators:
                            self.op_data.operators[
                                name
                            ].dorm_mood_fallback = simulation.op_data.operators[
                                name
                            ].dorm_mood_fallback
            timing.result = "已收敛"
            logger.debug("完整换班收敛：副表 %s，最终安排 %s", conditions, final)
            summary = f"完整换班计划已确定，涉及{len(task.plan)}处设施"
            snapshot = {
                **build_task_presentation(task, self.op_data),
                "header": summary,
            }
            logger.info(
                format_task_log_message(snapshot, summary),
                extra={"log_task": snapshot},
            )
            return True
        raise ValueError("完整换班预演未收敛，保留原任务，暂不执行换人")

    @log_mood_calculation("上下班副表")
    @_log_backup_calculation("上下班副表")
    def _prepare_shift_backup(self, task, *, now=None):
        """从原换班意图推演副表及其动作，只改待执行任务，不伪造实际驻员。"""
        if (
            (self._initial_mood_read_pending())
            or task.type
            not in (
                TaskTypes.SHIFT_ON,
                TaskTypes.SHIFT_OFF,
                TaskTypes.EXHAUST_OFF,
                TaskTypes.SELF_CORRECTION,
                TaskTypes.RE_ORDER,
            )
            or not getattr(self.op_data, "backup_plans", [])
            or getattr(task, "backup_shift_active", False)
        ):
            return
        replacements = [
            queued
            for queued in self.tasks
            if getattr(queued, "maintenance_replacement_run", False)
        ]
        blocked_orders = blocked_run_order_ids(self.tasks, self.op_data)
        if replacements and all(
            getattr(queued, "execution_failure", None) or id(queued) in blocked_orders
            for queued in replacements
        ):
            # 跑单等待原班释放或新实测时，先按原表完成纠错，不能提前切入维护主班。
            task.plan = copy.deepcopy(getattr(task, "backup_shift_intent", task.plan))
            task.backup_shift_conditions = list(self.op_data.plan_condition)
            remember_backup_changes(
                task,
                self.op_data,
                self.op_data.plan_condition,
                task.backup_shift_conditions,
            )
            task.backup_group = self.op_data.backup_group
            return
        charging = [
            t
            for t in task_view(self.tasks, TaskScope.DISPATCH, self.op_data)
            if t.type == TaskTypes.FIAMMETTA
            and t.time
            <= (getattr(self.op_data, "_projection_now", None) or self._scheduler_now())
        ]
        if charging:
            if hasattr(task, "backup_shift_conditions"):
                raise ProductSwitchDeferred(
                    "等待肥鸭任务完成后再执行最终换班", dependencies=charging
                )
            return
        active = [
            t
            for t in self.tasks
            if t is not task and getattr(t, "backup_shift_active", False)
        ]
        if active:
            slots = {
                (room, index)
                for room, row in task.plan.items()
                for index, name in enumerate(row)
                if name != "Current"
            }
            names = {
                name
                for row in task.plan.values()
                for name in row
                if name in self.op_data.operators
            }
            conflicting = [
                pending
                for pending in active
                if any(
                    name != "Current"
                    and (
                        (room, index) in slots
                        or name in names
                        or (op := self.op_data.get_current_operator(room, index))
                        is not None
                        and op.name in names
                    )
                    for room, row in pending.plan.items()
                    for index, name in enumerate(row)
                )
            ]
            if conflicting:
                raise ProductSwitchDeferred(
                    "等待上一轮最终换班释放共享岗位或干员", dependencies=conflicting
                )
            # 未完成的切表继续持有配置；独立换班仍按当前生效排班执行。
            # 真正共享的床位、干员与已开始交接由后续预约检查保护。
            task.plan = copy.deepcopy(getattr(task, "backup_shift_intent", task.plan))
            task.backup_shift_conditions = list(self.op_data.plan_condition)
            remember_backup_changes(
                task,
                self.op_data,
                self.op_data.plan_condition,
                task.backup_shift_conditions,
            )
            task.backup_group = self.op_data.backup_group
            return
        timing = _backup_timing_runtime.current
        timing.start()
        projection_now = now or getattr(self.op_data, "_projection_now", None)
        if projection_now is None and self.op_data.mood_calculation_enabled:
            projection_now = self._scheduler_now()
        intent = copy.deepcopy(getattr(task, "backup_shift_intent", task.plan))
        original = list(self.op_data.plan_condition)
        explicit_slots = set(getattr(task, "backup_explicit_slots", ()))
        ordinary_policy = copy.copy(task)
        ordinary_policy_changed = False
        self._suppress_facility_arrangement(intent)
        seed = self.op_data.project_arrangements([intent], now=projection_now)
        seed.commit_group_shifts(getattr(task, "group_shift_transitions", {}))
        selection = self._evaluate_backup_selection(seed)
        conditions = selection.conditions
        seen = set()
        for _ in range(64):
            timing.rounds["上下班副表"] += 1
            key = (
                tuple(conditions),
                selection.group_id,
                tuple(sorted((room, tuple(names)) for room, names in intent.items())),
                tuple(sorted(explicit_slots)),
            )
            if key in seen:
                raise ValueError("上下班副表推演出现循环，保留原任务，暂不执行换人")
            seen.add(key)
            simulation = copy.copy(self)
            simulation.op_data = seed.project_arrangements([], now=projection_now)
            # 重算产品换班时，自身上轮预演的预约不能锁住本轮宿舍分配。
            simulation.tasks = [queued for queued in self.tasks if queued is not task]
            simulation._refresh_deferred_product_reservations()
            if error := simulation.op_data.swap_plan(
                conditions, refresh=True, backup_group=selection.group_id
            ):
                raise ValueError(f"上下班副表推演失败：{error}")
            if projection_now is not None:
                simulation.op_data._projection_deadlines.clear()
            if self._filter_ordinary_exhaust_departures(
                ordinary_policy, intent, simulation.op_data
            ):
                ordinary_policy_changed = True
                seed = self.op_data.project_arrangements([intent], now=projection_now)
                seed.commit_group_shifts(
                    getattr(ordinary_policy, "group_shift_transitions", {})
                )
                seed.commit_group_shifts(
                    {
                        group: False
                        for group in ordinary_policy.ordinary_exhaust_blocked_groups
                    }
                )
                selection = self._evaluate_backup_selection(seed)
                conditions = selection.conditions
                seen.clear()
                continue
            failure_reasons = []
            transition = simulation._backup_transition_plan(
                self.op_data.plan,
                original,
                conditions,
                copy.deepcopy(seed.all_dorms()),
                dorm_rebalance_signature(seed),
                self.op_data.config.free_room_exclusions,
                failure_reasons=failure_reasons,
            )
            if transition is None:
                if simulation._backup_departure_waiting_names:
                    raise GroupShiftBlocked(
                        recovery_names=simulation._backup_departure_waiting_names,
                        log_reason="，".join(failure_reasons),
                    )
                raise ProductSwitchDeferred(
                    "副表换班暂缓："
                    + ("；".join(failure_reasons) or "无法完成副表驻员与休息安排")
                    + "；保留原换班安排",
                    rooms=tuple(simulation.op_data.plan),
                )
            entry_slots = {
                (room, index)
                for room, index in self._backup_explicit_slots(original, conditions)
                if index < len(transition.get(room, ()))
                and transition[room][index] != "Current"
            }
            departing_names = {
                owner.name
                for room, index in entry_slots
                if not room.startswith("dorm")
                and index < len(simulation.op_data.plan.get(room, ()))
                and (
                    owner := simulation.op_data.operators.get(
                        simulation.op_data.plan[room][index].agent
                    )
                )
                is not None
                and transition[room][index]
                in simulation.op_data.replacement_candidates(owner)
            }
            entry_slots.update(
                (room, index)
                for room, names in transition.items()
                if room.startswith("dorm")
                for index, name in enumerate(names)
                if name in departing_names
            )
            entry = self._plan_for_slots(transition, entry_slots)
            if entry:
                # 本次显式任务撤销自身触发条件后，仍保留已触发的岗位安排。
                explicit_slots.update(entry_slots)
                _merge_shift_transition(intent, entry, simulation.op_data)
                explicit = self._plan_for_slots(intent, explicit_slots)
                departing = {
                    group
                    for group, resting in simulation.op_data.arrangement_group_transitions(
                        explicit
                    ).items()
                    if resting
                }
                for room, names in intent.items():
                    for index, name in enumerate(names):
                        op = simulation.op_data.operators.get(name)
                        if (
                            op is not None
                            and op.group in departing
                            and (op.room, op.index) == (room, index)
                            and (room, index) not in explicit_slots
                        ):
                            names[index] = "Current"
                seed = self.op_data.project_arrangements([intent], now=projection_now)
                seed.commit_group_shifts(
                    simulation.op_data.arrangement_group_transitions(intent)
                )
            merged = copy.deepcopy(intent)
            _merge_shift_transition(merged, transition, simulation.op_data)
            self._suppress_facility_arrangement(merged)
            # 从真实驻员重新投影，不能把上一轮的中间换人累积到下一轮。
            projected = self.op_data.project_arrangements([], now=projection_now)
            if error := projected.swap_plan(
                conditions, refresh=True, backup_group=selection.group_id
            ):
                raise ValueError(f"上下班副表推演失败：{error}")
            if projection_now is not None:
                projected._projection_deadlines.clear()
            projected._apply_projected_arrangements([merged])
            next_selection = self._evaluate_backup_selection(projected)
            next_conditions = next_selection.conditions
            if (
                next_conditions == conditions
                and next_selection.group_id == selection.group_id
            ):
                timing.result = "已收敛"
                task.backup_group = selection.group_id
                if ordinary_policy_changed:
                    for attr in (
                        "coordination_request_names",
                        "ordinary_exhaust_blocked_groups",
                        "group_shift_transitions",
                    ):
                        setattr(
                            task, attr, copy.deepcopy(getattr(ordinary_policy, attr))
                        )
                task.backup_explicit_slots = explicit_slots
                if (
                    conditions == original
                    and merged == intent
                    and selection.group_id == self.op_data.backup_group
                ):
                    task.plan = intent
                    for attr in ("backup_shift_intent", "backup_shift_conditions"):
                        if hasattr(task, attr):
                            delattr(task, attr)
                    if getattr(task, "product_shift_locked", False):
                        slots = {
                            (room, index)
                            for room, names in task.plan.items()
                            for index, name in enumerate(names)
                            if name != "Current"
                        }
                        self._reserve_deferred_product_shift(task, slots)
                        self._refresh_deferred_product_reservations()
                    return
                task.backup_shift_intent = intent
                task.backup_shift_conditions = conditions
                remember_backup_changes(task, self.op_data, original, conditions)
                task.plan = {
                    room: names
                    for room, names in merged.items()
                    if any(name != "Current" for name in names)
                }
                self._record_backup_retention(
                    task, self.op_data.config.free_room_exclusions, simulation.op_data
                )
                if getattr(task, "product_shift_locked", False):
                    self._reserve_deferred_product_shift(task, set())
                    self._refresh_deferred_product_reservations()
                logger.debug(
                    "上下班副表预演收敛：%s -> %s，最终安排：%s",
                    original,
                    conditions,
                    task.plan,
                )
                summary = f"上下班副表预演已收敛，涉及{len(task.plan)}处设施"
                snapshot = {
                    **build_task_presentation(task, self.op_data),
                    "header": summary,
                }
                logger.info(
                    format_task_log_message(snapshot, summary),
                    extra={"log_task": snapshot},
                )
                return
            conditions = next_conditions
            selection = next_selection
        raise ValueError("上下班副表推演未收敛，保留原任务，暂不执行换人")

    def _activate_shift_backup(self, task):
        """前置操作成功后启用最终排班配置；实际位置仍由逐房读屏更新。"""
        if self._initial_mood_read_pending():
            return
        conditions = getattr(task, "backup_shift_conditions", None)
        if conditions is None or (
            getattr(task, "backup_shift_active", False)
            and self.op_data.plan_condition == conditions
            and self.op_data.backup_group
            == getattr(task, "backup_group", self.op_data.backup_group)
        ):
            return
        if self._advance_orders_before_maintenance(
            conditions, getattr(task, "backup_group", None)
        ):
            raise ProductSwitchDeferred(
                "等待停服前提前跑单及原班恢复完成后再换班",
                dependencies=[
                    queued
                    for queued in task_view(
                        self.tasks, TaskScope.DISPATCH, self.op_data
                    )
                    if queued is not task
                    and getattr(queued, "maintenance_advance_before_backup", False)
                ],
            )
        previous = list(self.op_data.plan_condition)
        previous_group = self.op_data.backup_group
        previous_refresh = {
            name: (op.refresh_drained, op.refresh_order_room)
            for name, op in self.op_data.operators.items()
        }
        previous_exhaust = self._exhaust_task_signatures()
        if error := self.op_data.swap_plan(
            conditions, refresh=True, backup_group=getattr(task, "backup_group", None)
        ):
            self.op_data.swap_plan(previous, refresh=True, backup_group=previous_group)
            raise ValueError(f"上下班最终排班生效失败：{error}")
        self._sync_idle_release_tasks()
        task.backup_shift_active = True
        activated_changes = backup_changes(self.op_data, previous, conditions)
        if activated_changes:
            logger.info(
                format_backup_changes(activated_changes, completed=True),
                extra={"log_backups": activated_changes},
            )
        self._capture_shift_refresh_rules(task, previous_refresh)
        if previous != conditions and self._invalidate_changed_exhaust_tasks(
            previous_exhaust
        ):
            # 重排任务完成后仍需按实读驻员重新计算用尽时间。
            self.tasks.append(SchedulerTask())
        self._sync_run_order_tasks()
