import copy

from arknights_mower.solvers.base_scheduler.arrangement import (
    _merge_dorm_arrangement,
    _requires_direct_retry,
)
from arknights_mower.utils.dorm_candidates import dorm_candidate_mood, vacant_dorm_slots
from arknights_mower.utils.dorm_recovery import (
    has_pending_roommate_readback,
    keep_measured_dorm_swap,
)
from arknights_mower.utils.log import logger
from arknights_mower.utils.replacement_check import sync_replacement_checks
from arknights_mower.utils.scheduler_task import (
    SchedulerTask,
    TaskScope,
    TaskTypes,
    combine_due_dorm_releases,
    find_next_task,
    plan_metadata,
    prioritize_new_dorm_recovery,
    task_view,
    try_reorder,
)
from arknights_mower.utils.task_presentation import facility_label


class DormReleaseMixin:
    """按已观测的恢复进度规划回班、清退和宿舍床位重排。"""

    def _discard_legacy_recovery_checks(self):
        """旧版回满核验不再暂停换人，保留原任务及其尚未完成的安排。"""
        reasons = {
            "需要回满的主班尚未实读确认恢复完成",
            "需要回满的主班心情尚未满足要求，且缺少有效恢复期限",
        }
        waiting = getattr(self, "waiting_group_shifts", [])
        for task in [*self.tasks, *waiting]:
            legacy_wait = hasattr(task, "recovery_waiting_observations")
            failure = getattr(task, "execution_failure", None)
            if not legacy_wait and (
                not failure or failure.get("reason") not in reasons
            ):
                continue
            if failure and failure.get("reason") in reasons:
                del task.execution_failure
            task.execution_retained = True
            task.__dict__.pop("recovery_waiting_observations", None)
            self._refresh_derived_correction(task)
            self._prepare_correction_recovery(task)
            if legacy_wait and not (
                getattr(task, "group_shift_waiting", ())
                or getattr(task, "group_shift_predecessors", ())
                or getattr(task, "departure_recovery_names", ())
            ):
                task.__dict__.pop("group_shift_waiting", None)
                task.__dict__.pop("group_shift_predecessors", None)
                waiting[:] = [pending for pending in waiting if pending is not task]
                if all(pending is not task for pending in self.tasks):
                    self.tasks.append(task)
        self.tasks[:] = [
            task
            for task in self.tasks
            if not (
                task.type == TaskTypes.REFRESH_TIME
                and getattr(task, "recovery_observation_rooms", None)
            )
        ]

    def _refresh_observed_recovery_tasks(self):
        """正常读房后的安全边界更新回班安排，不改动正在执行的换班。"""
        if not getattr(self, "_recovery_plan_dirty", False):
            return
        if self._initial_mood_read_pending() or self._emergency_frozen():
            return
        if any(
            getattr(task, "group_shift_expected", {})
            or getattr(task, "backup_shift_active", False)
            for task in task_view(self.tasks, TaskScope.DISPATCH, self.op_data)
        ):
            return
        self.plan_metadata()
        self._recovery_plan_dirty = False

    def _reorder_dorm_recovery(self, plan):
        current = getattr(self, "task", None)
        names, slots = self._waiting_shift_reservations(
            returning_groups=self._returning_groups_releasing_waits(current),
            current_task=current,
        )
        return try_reorder(
            self.op_data,
            plan,
            tasks=self.tasks,
            reserved_names=names,
            reserved_slots=slots,
        )

    def plan_metadata(self):
        if self._emergency_frozen():
            self._emergency_filter_tasks()
            self._emergency_replan_releases()
            return
        waiting_names = set()
        for task in getattr(self, "waiting_group_shifts", ()):
            if task.type == TaskTypes.SHIFT_ON:
                dependencies = set(getattr(task, "group_shift_waiting", ()))
                waiting_names.update(
                    name
                    for row in task.plan.values()
                    for name in row
                    if not (
                        (op := self.op_data.operators.get(name)) is not None
                        and op.group in dependencies
                    )
                )
                waiting_names.update(getattr(task, "group_shift_expected", {}).values())
        self.tasks = plan_metadata(
            self.op_data,
            self.tasks,
            excluded_names=self._protected_facility_names() | waiting_names,
            excluded_replacements=self._protected_facility_names(
                include_configured=False
            )
            | waiting_names,
        )
        from arknights_mower.utils.backup_group_tasks import filter_held_returns

        filter_held_returns(self.op_data, self.tasks)
        self._resume_waiting_group_shifts()
        sync_replacement_checks(self)

    def _prepare_correction_recovery(self, task):
        """普通纠错先补齐离岗回满主班的替班和床位。"""
        if (
            task.type != TaskTypes.SELF_CORRECTION
            or task.meta_data
            or not (
                getattr(task, "derived_correction", False)
                or getattr(task, "initial_staffing", False)
            )
            or any(
                getattr(task, flag, False)
                for flag in (
                    "derived_correction_started",
                    "group_shift_expected",
                    "backup_shift_active",
                    "backup_explicit_slots",
                    "product_shift_locked",
                    "exhaust_support",
                    "ordinary_coordination",
                    "preferred_replacement_restore",
                    "dorm_recovery_restore",
                    "emergency_staffing",
                )
            )
        ):
            return False
        from arknights_mower.utils.resting_correction import (
            off_duty_full_recovery_members,
            prefer_resting_replacements,
        )

        names = {
            name
            for name in off_duty_full_recovery_members(self.op_data)
            - self._protected_facility_names()
            - set(getattr(task, "initial_staffing_returns", ()))
            if (op := self.op_data.operators[name]).index
            < len(task.plan.get(op.room, []))
            and task.plan[op.room][op.index] != "Current"
        }
        if not names:
            return False
        previous = copy.deepcopy(task.plan)
        prefer_resting_replacements(self.op_data, task.plan, self._mastery_busy)
        self._complete_departed_recovery(task.plan, names)
        if task.plan == previous:
            return False
        for field in (
            "backup_shift_intent",
            "backup_shift_conditions",
            "group_shift_transitions",
            "dorm_fill_plan",
        ):
            task.__dict__.pop(field, None)
        return True

    def _sync_idle_release_tasks(self):
        ordinary = []
        if self.op_data.config.free_room:
            # 复用普通规划的候选、预约和时刻，只替换普通清退；保留当前换班及其他任务。
            planned = plan_metadata(
                self.op_data,
                copy.deepcopy(self.tasks),
                excluded_names=self._protected_facility_names(),
                excluded_replacements=self._protected_facility_names(
                    include_configured=False
                ),
            )
            ordinary = [
                task
                for task in planned
                if task.type == TaskTypes.RELEASE_DORM
                and not getattr(task, "strict_mood_limit", False)
            ]
        self.tasks[:] = [
            task
            for task in self.tasks
            if task.type != TaskTypes.RELEASE_DORM
            or getattr(task, "strict_mood_limit", False)
        ] + ordinary

    def prepare_release_dorm(self, task):
        """合并任务逐人核验；一人失效不取消其他人的清退。"""
        if not hasattr(task, "release_targets"):
            return self._prepare_release_dorm_member(task)
        plan, valid = {}, {}
        get_time = False
        for name, (room, index) in task.release_dorm_targets().items():
            row = ["Current"] * len(task.plan[room])
            row[index] = "Free"
            member = SchedulerTask(
                time=task.time,
                task_plan={room: row},
                task_type=TaskTypes.RELEASE_DORM,
                meta_data=name,
                strict_mood_limit=getattr(task, "strict_mood_limit", False),
                mood_limit=getattr(task, "mood_limit", None),
            )
            get_time |= self._prepare_release_dorm_member(member)
            if not member.plan:
                continue
            _merge_dorm_arrangement(plan, member.plan)
            valid[name] = (room, index)
        task.plan, task.release_targets = plan, valid
        task.meta_data = ",".join(valid)
        return get_time

    def _prepare_release_dorm_member(self, task):
        """逐人校验身份、床位和回满时刻，再更新原回班引用。"""
        strict = getattr(task, "strict_mood_limit", False)
        operator = self.op_data.operators.get(task.meta_data)
        if (
            self.op_data.is_free_room_excluded(task.meta_data)
            or strict
            and not (
                operator is not None
                and self.op_data.has_rest_mood_limit(task.meta_data)
                and getattr(task, "mood_limit", None) in (None, operator.upper_limit)
            )
            or (not strict)
            and (
                not self.op_data.config.free_room
                or self.op_data.skip_idle_dorm_release(task.meta_data)
            )
        ):
            # 配置变化或宿舍保留使本人的清退失效，其他住客分别核验。
            task.plan = {}
            return False
        room = next(iter(task.plan), None)
        if room is None or "Free" not in task.plan[room]:
            task.plan = {}
            return False
        index = task.plan[room].index("Free")
        if operator is None or (operator.current_room, operator.current_index) != (
            room,
            index,
        ):
            # 旧住客已离开或换位，不能清退后来的入住者。
            task.plan = {}
            return False
        now = self._scheduler_now()
        mood = None if strict else dorm_candidate_mood(self.op_data, operator.name, now)
        if not strict and (mood is None or mood < operator.upper_limit):
            _, bed = self.op_data.get_dorm_by_name(operator.name)
            due = (
                self.op_data.calculated_mood_deadline(
                    operator.name, operator.upper_limit, now
                )
                if getattr(self.op_data, "mood_calculation_enabled", False)
                else bed.time
                if bed
                else None
            )
            if due is None:
                # 未知心情和未读到的恢复时刻不能证明已经回满。
                task.plan = {}
                return False
            if due > now:
                # 单人和合并清退共用重排；原任务仍由派发入口收尾。
                pending = copy.deepcopy(task)
                pending.time = due
                self.tasks.append(pending)
                task.plan = {}
                return False
        # 宿舍清退只处理床位；加工使用独立任务。
        if operator.is_high() and operator.mood > 0:
            idx, dorm = self.op_data.get_dorm_by_name(operator.name)
            if idx is not None:
                update_task = find_next_task(
                    self.tasks,
                    task_type=TaskTypes.SHIFT_ON,
                    meta_data="dorm" + str(idx),
                )
                if update_task:
                    logger.debug("开始更新宿舍信息")
                    dorm_list = update_task.meta_data.split(",")
                    dorm_list.remove("dorm" + str(idx))
                    update_task.meta_data = ",".join(dorm_list)
                    from arknights_mower.utils.group_recovery import observed_full_mood

                    if (
                        not getattr(self.op_data, "mood_calculation_enabled", False)
                        and not strict
                        and not observed_full_mood(operator)
                    ):
                        operator.mood = operator.upper_limit
                        operator.time_stamp = dorm.time
                        operator.mood_is_prediction = True
        return True

    def _resolve_dorm_arrangement(self, plan, room):
        row = plan[room]
        release = (
            self.task.type == TaskTypes.RELEASE_DORM
            and plan is self.task.plan
            and not self.task.retains_execution
            and not getattr(self.task, "strict_mood_limit", False)
            and not _requires_direct_retry(self.task, room)
            and not has_pending_roommate_readback(self.task)
            and not getattr(self.task, "dorm_recovery_restore", ())
            and not getattr(self.task, "emergency_staffing", False)
        )
        targets = self.task.release_dorm_targets() if release else {}
        unknown = self.preserve_resting_crafters(
            row,
            room,
            fill_vacancies=bool(targets)
            and not getattr(self.task, "product_shift_locked", False)
            and not getattr(self.task, "emergency_recovery_release", False),
        )
        if not targets or unknown:
            return
        # 仅跳过原床保留。仍需到选人页查找的 Free 和其他具名安排必须执行。
        if any(name != "Current" for name in row) and all(
            name == "Current"
            or targets.get(name) == (room, index)
            and self.op_data.is_full_dorm_fallback(name)
            for index, name in enumerate(row)
        ):
            del plan[room]

    def _release_reservations(self):
        reserved_names, reserved_slots, _, _ = self._dorm_recovery_reservations(
            [
                pending
                for pending in self.tasks
                if pending is not self.task
                and (pending.type != TaskTypes.SHIFT_ON or pending.retains_execution)
            ],
        )
        return reserved_names, reserved_slots

    def _allocate_release_batch(self, plan):
        """先按全部可用床位分配，清退只访问原任务的房间。"""
        if (
            self.task.type != TaskTypes.RELEASE_DORM
            or plan is not self.task.plan
            or not plan
            or getattr(self, "_release_dorm_readings", None) is None
            or self.task.retains_execution
            or self.task.strict_mood_limit
            or getattr(self.task, "product_shift_locked", False)
            or getattr(self.task, "emergency_recovery_release", False)
            or getattr(self.task, "emergency_staffing", False)
            or getattr(self.task, "dorm_recovery_restore", ())
            or has_pending_roommate_readback(self.task)
            or any(_requires_direct_retry(self.task, room) for room in plan)
            or any(name in ("Free", "") for row in plan.values() for name in row)
        ):
            return
        names, slots = self._release_reservations()
        # 保留已决定不再访问的原床，避免将其重新纳入跨房调床。
        slots.update(
            pos
            for pos in getattr(self.task, "release_targets", {}).values()
            if pos[0] not in plan
        )
        # 仍有空床的其他宿舍尚需补位，不能预定整间的最终名单。
        slots.update(
            pos for pos in vacant_dorm_slots(self.op_data) if pos[0] not in plan
        )
        allocated = prioritize_new_dorm_recovery(
            self.op_data, plan, slots, reserved_names=names
        )
        # 单间内部换床先核对实际单回受益人。
        if len(allocated) == 1:
            return
        if any("Free" in row for row in allocated.values()) or all(
            allocated[room] == row for room, row in plan.items()
        ):
            return
        if allocated.keys() != plan.keys() and any(
            name != "Current"
            and self.op_data.dorm_isolation_cost(name, room, index, plan=allocated)
            for room, row in allocated.items()
            for index, name in enumerate(row)
        ):
            return
        for room in plan:
            plan[room] = allocated.pop(room)
        if allocated:
            # 只执行原任务的房间。其他宿舍等清退读回再派发，不能当作清退重试。
            projected = self.op_data.project_arrangements([plan])
            expected = {
                room: projected.get_current_room(room, True)
                for room in (*plan, *allocated)
            }
            self._release_allocation = expected, allocated

    def _remaining_release_moves(self, allocation, reserved_names, reserved_slots):
        """清退后的驻员或预约发生变化时，放弃预排并按实读分床。"""
        if not allocation:
            return {}
        expected, remaining = allocation
        if any(
            self.op_data.get_current_room(room, True) != row
            for room, row in expected.items()
        ) or any(
            room in remaining
            for room, _ in reserved_slots | set(self.op_data.reserved_product_beds)
        ):
            return {}
        for room, row in remaining.items():
            if reserved_names.intersection(expected[room]):
                return {}
            for name in row:
                if name == "Current":
                    continue
                op = self.op_data.operators.get(name)
                if (
                    name in reserved_names
                    or op is None
                    or (op.current_room and op.current_room not in remaining)
                ):
                    return {}
        return remaining

    def arrange_release_dorm(self):
        """执行队列中的合并清退；失败只重试尚未完成的房间。"""
        task = self.task
        combine_due_dorm_releases(task, self.tasks, self._scheduler_now(), self.op_data)
        get_time = self.prepare_release_dorm(task)
        original_plan = copy.deepcopy(task.plan)
        before = {
            room: self.op_data.get_current_room(room, True) for room in original_plan
        }
        completed = False
        self._release_dorm_readings = {}
        try:
            result = self.agent_arrange(task.plan, get_time)
            completed = result is not False
            return result, get_time
        finally:
            readings = self.__dict__.pop("_release_dorm_readings", {})
            allocation = self.__dict__.pop("_release_allocation", None)
            # 成功也可能保留原住客；只用已完成房间的前后驻员触发分床。
            previous_arrangements = {
                room: names
                for room, names in before.items()
                if (completed or room not in task.plan)
                and names != self.op_data.get_current_room(room, True)
            }
            reserved_names, reserved_slots = self._release_reservations()
            if not completed:
                reserved_slots.update(
                    (room, index)
                    for room, names in task.plan.items()
                    for index, name in enumerate(names)
                    if name != "Current"
                )
            remaining = (
                self._remaining_release_moves(
                    allocation, reserved_names, reserved_slots
                )
                if completed and previous_arrangements
                else {}
            )
            rearranged = prioritize_new_dorm_recovery(
                self.op_data,
                remaining,
                reserved_slots,
                reserved_names=reserved_names,
                previous_arrangements=previous_arrangements,
            )
            if completed and readings and rearranged and len(rearranged) == 1:
                room = next(iter(rearranged))
                if room in readings and keep_measured_dorm_swap(
                    self.op_data, room, rearranged[room], readings[room]
                ):
                    logger.info(
                        f"{facility_label(room, self.op_data)}：单回目标已在原床受益，保留两名住客的床位"
                    )
                    del rearranged[room]
            if rearranged:
                self.tasks.append(
                    SchedulerTask(task_type=TaskTypes.RE_ORDER, task_plan=rearranged)
                )
            # Free 在选人时会解析成姓名；重试仍按原身份核验，已完成房间不复原。
            task.plan = (
                {} if completed else {room: original_plan[room] for room in task.plan}
            )
