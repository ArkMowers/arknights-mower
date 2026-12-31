import copy
from functools import cache, lru_cache, partial

from arknights_mower.solvers.base_scheduler.arrangement import (
    MoodArrangementChanged,
    ProductSwitchDeferred,
    _assigned_operator_names,
    _merge_dorm_arrangement,
)
from arknights_mower.utils.dorm_candidates import dorm_candidate_mood
from arknights_mower.utils.log import logger
from arknights_mower.utils.resting_priority import RestingTier
from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes


class ShiftCoordinationMixin:
    """协调同组下班、替班和交接，执行前复核岗位及心情。"""

    def _exhaust_coordination_members(self, request_names):
        """展开原请求的绑组，供用尽下班和救急识别同一前置交接。"""
        members = []
        for name in request_names:
            op = self.op_data.operators.get(name)
            members.extend(
                self.op_data.shift_group_members(op.group)
                if op and op.group
                else [name]
            )
        return list(dict.fromkeys(members))

    @staticmethod
    def _exhaust_support_matches(task, members):
        return getattr(task, "exhaust_support", False) and not members.isdisjoint(
            getattr(task, "coordination_request_names", ())
        )

    def _skip_during_handoff_wait(self):
        # 普通排班仍按下一项可派发任务的时间检查收取通知。救急期间由救急流程收取。
        if self._emergency_active():
            self.skip()
        else:
            self.skip(["planned", "todo_task"])

    def overtake_room(self):
        request_names = list(
            getattr(self.task, "coordination_request_names", ())
            or self.task.meta_data.split(",")
        )
        if not request_names:
            return
        candidates = self._exhaust_coordination_members(request_names)
        if getattr(
            self.task, "ordinary_coordination", False
        ) and not self._ordinary_coordination_needed(request_names):
            return
        logger.debug(f"更新下班小组信息为{candidates}")
        resting_members = [
            self.op_data.operators[name]
            for name in candidates
            if not self.op_data.operators[name].room.startswith("dorm")
            and not self.op_data.operators[name].workaholic
            and (
                not self.op_data.operators[name].multi_group
                or self.op_data.operators[name].shift_group
                in self.op_data.shift_request_groups(request_names)
                or name in request_names
                and self.op_data.operators[name].independent_rest
            )
        ]
        if resting_members and all(op.is_resting() for op in resting_members):
            logger.info(f"{self.task.meta_data} 已完成用尽下班，继续正常规划")
            return
        if self._has_pending_exhausted_shift(candidates, request_names=request_names):
            logger.debug("用尽下班已有完整待执行恢复安排：%s", candidates)
            return
        members = set(candidates)
        support = next(
            (
                pending
                for pending in self.tasks
                if pending is not self.task
                and self._exhaust_support_matches(pending, members)
            ),
            None,
        )
        if support is not None:
            if not any(queued is self.task for queued in self.tasks):
                self.tasks.append(self.task)
            self.task.coordination_request_names = list(request_names)
            self._retain_failed_task(
                self.task, "等待已排定的替班交接", list(support.plan), dependency=True
            )
            self._skip_during_handoff_wait()
            return
        # 在candidate 中，计算出需要的high free 和 Low free 数量
        # 只计算无法直接接管的主力床位。低优、替班和临时休息干员会让床，
        # 不能在这里阻止整个大组尝试下班。
        current_resting = self.op_data.active_high_resting_count()
        plan = {}
        self.get_resting_plan(
            candidates, [], plan, current_resting, request_names=request_names
        )
        if len(plan.items()) > 0:
            re_order_dorm_plan = self._reorder_dorm_recovery(plan)
            if re_order_dorm_plan:
                logger.debug(f"合并宿舍任务{re_order_dorm_plan}")
                _merge_dorm_arrangement(plan, re_order_dorm_plan)
            task = SchedulerTask(
                self._scheduler_now(), task_plan=plan, task_type=TaskTypes.SHIFT_OFF
            )
            if getattr(self.task, "ordinary_coordination", False):
                task.ordinary_coordination = True
            if getattr(task, "ordinary_coordination", False) or getattr(
                self.task, "urgent_recovery_request_names", ()
            ):
                task.coordination_request_names = list(request_names)
            from arknights_mower.utils.urgent_recovery import PENDING_FIELDS

            for field in PENDING_FIELDS:
                if hasattr(self.task, field):
                    setattr(task, field, copy.deepcopy(getattr(self.task, field)))
            if hasattr(self.task, "backup_group_request"):
                task.backup_group_request = self.task.backup_group_request
            self.tasks.append(task)
        else:
            support = self._plan_exhaust_support(
                candidates,
                urgent=not getattr(self.task, "ordinary_coordination", False),
                request_names=request_names,
            )
            if support:
                self._log_arrangement("用尽下班优先协调替班和床位", plan=support)
                support_task = SchedulerTask(
                    task_plan=support, task_type=TaskTypes.SELF_CORRECTION
                )
                support_task.exhaust_support = True
                if hasattr(self.task, "backup_group_request"):
                    support_task.backup_group_request = self.task.backup_group_request
                support_task.ordinary_coordination = getattr(
                    self.task, "ordinary_coordination", False
                )
                self.tasks.append(support_task)
                support_task.coordination_request_names = list(request_names)
                if not support_task.ordinary_coordination:
                    from arknights_mower.utils.urgent_recovery import (
                        prepare_urgent_support,
                    )

                    prepare_urgent_support(self.op_data, support_task, request_names)
                    if hasattr(support_task, "urgent_recovery_request_names"):
                        self.task.urgent_recovery_request_names = list(
                            support_task.urgent_recovery_request_names
                        )
                # 前置安排完成后才释放原请求，不重建其任务时刻。
                if not any(queued is self.task for queued in self.tasks):
                    self.tasks.append(self.task)
                self.task.coordination_request_names = list(request_names)
                self._retain_failed_task(
                    self.task, "等待替班交接完成", list(support), dependency=True
                )
            else:
                msg = f"无法完成 {self.task.meta_data} 的排班：没有同时满足替班和床位的方案"
                logger.warning(msg)
                self.task.coordination_request_names = list(request_names)
                if not any(queued is self.task for queued in self.tasks):
                    self.tasks.append(self.task)
                self._retain_failed_task(self.task, msg, [])
            self._skip_during_handoff_wait()

    def _coordination_admission_plan(self, data, candidates, *, request_names=None):
        request_names = list(candidates if request_names is None else request_names)
        candidates = list(
            dict.fromkeys(
                [
                    *candidates,
                    *(
                        name
                        for group in data.shift_request_groups(request_names)
                        for name in data.shift_group_members(group)
                    ),
                ]
            )
        )
        simulation = copy.copy(self)
        simulation.op_data = data.project_arrangements([])
        simulation._coordination_projection = True
        simulation.tasks = [
            copy.deepcopy(task)
            for task in self.tasks
            if task is not getattr(self, "task", None)
        ]
        result = {}
        simulation.get_resting_plan(
            list(candidates),
            [],
            result,
            data.active_high_resting_count(),
            request_names=request_names,
        )
        if not result:
            return None
        reorder = simulation._reorder_dorm_recovery(result)
        if reorder:
            _merge_dorm_arrangement(result, reorder)
        return result

    def _coordination_admission(self, data, candidates, *, request_names=None):
        result = self._coordination_admission_plan(
            data, candidates, request_names=request_names
        )
        return data.project_arrangements([result]) if result else None

    def _queue_ordinary_coordination_admission(self, task):
        """召回已确认后接续具名下班安排，由实际入宿登记恢复保护。"""
        saved = getattr(task, "coordination_admission_plan", None)
        if not saved or not getattr(task, "ordinary_coordination", False):
            return
        names = list(getattr(task, "urgent_recovery_request_names", ()))
        request_names = list(getattr(task, "coordination_request_names", ()) or names)
        if not names or not getattr(task, "urgent_recovery_support_names", ()):
            task.__dict__.pop("coordination_admission_plan", None)
            return
        if any(
            pending.type == TaskTypes.SHIFT_OFF
            and set(getattr(pending, "urgent_recovery_request_names", ())) == set(names)
            for pending in self.tasks
        ):
            task.__dict__.pop("coordination_admission_plan", None)
            return
        plan = (
            self._coordination_admission_plan(
                self.op_data, names, request_names=request_names
            )
            or saved
        )
        departure = SchedulerTask(
            time=task.time, task_plan=plan, task_type=TaskTypes.SHIFT_OFF
        )
        departure.ordinary_coordination = True
        departure.coordination_request_names = request_names
        from arknights_mower.utils.urgent_recovery import PENDING_FIELDS

        for field in PENDING_FIELDS:
            if hasattr(task, field):
                setattr(departure, field, copy.deepcopy(getattr(task, field)))
        self.tasks.append(departure)
        task.__dict__.pop("coordination_admission_plan", None)

    def _coordination_support_valid(
        self, plan, candidates, *, request_names=None, now=None
    ):
        from arknights_mower.utils.replacement_coordination import (
            coordination_reservations,
            recall_can_sustain,
        )

        data = self.op_data
        if now is not None:
            # 当前实际阵容先推进到提交时点，之后才投影前置交接和受援入宿。
            data = data.project_arrangements([], now=now)
        request_names = list(candidates if request_names is None else request_names)
        conditions = getattr(self.task, "backup_shift_conditions", None)
        if conditions is not None and list(conditions) != data.plan_condition:
            data = data.project_arrangements([])
            if data.swap_plan(conditions, refresh=True):
                return False
        reserved, slots = coordination_reservations(
            data, self.tasks, getattr(self, "task", None)
        )
        if any(
            name != "Current" and ((room, index) in slots or name in reserved)
            for room, row in plan.items()
            for index, name in enumerate(row)
        ):
            return False
        from arknights_mower.utils.backup_group_tasks import (
            forced_group_cover_reservations,
        )

        forced_names, forced_slots = forced_group_cover_reservations(data)
        if any(
            name != "Current"
            and ((room, index) in forced_slots or name in forced_names)
            and (
                (actual := data.get_current_operator(room, index)) is None
                or actual.name != name
            )
            for room, row in plan.items()
            for index, name in enumerate(row)
        ):
            return False
        supported = data.project_arrangements([plan])
        admitted = self._coordination_admission(
            supported, candidates, request_names=request_names
        )
        if admitted is None:
            return False
        if any(
            (
                admitted.operators[name].current_room,
                admitted.operators[name].current_index,
            )
            != (data.operators[name].current_room, data.operators[name].current_index)
            for name in forced_names
        ):
            return False
        recalled = {
            op.name
            for op in data.operators.values()
            if op.is_high()
            and not op.room.startswith("dorm")
            and admitted.operators[op.name].is_working()
            and (
                op.is_resting()
                or op.is_working()
                and (op.current_room, op.current_index) != (op.room, op.index)
                and (
                    admitted.operators[op.name].current_room,
                    admitted.operators[op.name].current_index,
                )
                == (op.room, op.index)
            )
        }
        if recalled:
            urgent = getattr(self.task, "exhaust_support", False) and not getattr(
                self.task, "ordinary_coordination", False
            )
            if not recall_can_sustain(
                data,
                admitted,
                recalled,
                candidates,
                urgent=urgent,
                now=getattr(data, "_projection_now", None) or self._scheduler_now(),
                request_names=request_names,
                reserved_names=reserved,
                reserved_slots=slots,
            ):
                return False
        if now is not None and getattr(self.task, "exhaust_support", False):
            # 沿用首次提交前的入宿预演。后续明确要换走的住客无需临时清房锁单回。
            self.task.temporary_recovery_targets = {
                (room, index, op.name)
                for room, row in plan.items()
                if room.startswith("dorm")
                for index in range(len(row))
                if (op := supported.get_current_operator(room, index)) is not None
                and (after := admitted.get_current_operator(room, index)) is not None
                and after.name != op.name
            }
        return True

    def _plan_exhaust_support(self, candidates, *, urgent=False, request_names=None):
        from arknights_mower.utils.exhaust_replacement import plan_exhaust_support
        from arknights_mower.utils.replacement_coordination import (
            coordination_reservations,
        )
        from arknights_mower.utils.urgent_recovery import urgent_support_blocked

        excluded = self._protected_facility_names()
        request_names = list(candidates if request_names is None else request_names)
        request_names = [name for name in request_names if name not in excluded]
        candidates = list(
            dict.fromkeys(
                [
                    *(name for name in candidates if name not in excluded),
                    *(
                        name
                        for group in self.op_data.shift_request_groups(request_names)
                        for name in self.op_data.shift_group_members(group)
                        if name not in excluded
                    ),
                ]
            )
        )
        recall_blocked = urgent_support_blocked(
            self.op_data, candidates, self.tasks, getattr(self, "task", None)
        )

        # 召回筛选和最终分床检查共用刚验证的预演。改变安排会生成新的预演对象。
        @lru_cache(maxsize=1)
        def can_rest(data):
            admitted = self._coordination_admission(
                data, candidates, request_names=request_names
            )
            if admitted is None:
                return None
            from arknights_mower.utils.replacement_coordination import (
                recall_can_sustain,
            )

            recalled = {
                op.name
                for op in self.op_data.operators.values()
                if op.is_high()
                and not op.room.startswith("dorm")
                and admitted.operators[op.name].is_working()
                and (
                    op.is_resting()
                    or op.is_working()
                    and (op.current_room, op.current_index) != (op.room, op.index)
                    and (
                        admitted.operators[op.name].current_room,
                        admitted.operators[op.name].current_index,
                    )
                    == (op.room, op.index)
                )
            }
            if not recalled:
                return True
            now = (
                getattr(self.op_data, "_projection_now", None) or self._scheduler_now()
            )
            return recall_can_sustain(
                self.op_data,
                admitted,
                recalled,
                candidates,
                urgent=urgent,
                now=now,
                request_names=request_names,
                reserved_names=protected,
                reserved_slots=slots,
            )

        protected, slots = coordination_reservations(
            self.op_data, self.tasks, getattr(self, "task", None)
        )
        protected.update(self._protected_facility_names(include_configured=False))
        fia, _ = self.check_fia()
        return plan_exhaust_support(
            self.op_data,
            candidates,
            can_rest,
            self._mastery_busy,
            protected,
            fia,
            slots,
            urgent=urgent,
            recall_blocked=recall_blocked,
            recall_viability=can_rest,
            excluded_names=excluded,
            request_names=request_names,
        )

    def _schedule_group_coordination(self, candidates):
        """普通互斥继续等待；仅完整可执行的交接进入安排队列。"""
        if getattr(self, "_coordination_projection", False):
            return
        names = list(dict.fromkeys(candidates))
        if any(
            getattr(task, "exhaust_support", False)
            and set(getattr(task, "coordination_request_names", ())) == set(names)
            for task in self.tasks
        ):
            return
        support = self._plan_exhaust_support(names, request_names=names)
        if not support:
            return
        task = SchedulerTask(task_plan=support, task_type=TaskTypes.SELF_CORRECTION)
        task.exhaust_support = True
        task.coordination_request_names = names
        task.ordinary_coordination = True
        self.tasks.append(task)

    def _discard_legacy_mood_control_tasks(self):
        """撤销旧版未开始的提前下班和预测唤醒，保留已开始的执行责任。"""
        removed = {
            id(task)
            for task in self.tasks
            if (
                getattr(task, "mood_control_event", None)
                or getattr(task, "mood_control_evidence", None)
            )
            and not task.retains_execution
            and not getattr(task, "mood_physical_started", False)
        }
        if not removed:
            return
        self.tasks[:] = [task for task in self.tasks if id(task) not in removed]
        if id(getattr(self, "task", None)) in removed:
            self.task = None
        self.planned = False

    def _discard_legacy_ordinary_requests(self):
        """旧版普通互斥占位请求回归普通规划，实际换班和用尽任务保留。"""
        previous = len(self.tasks)
        self.tasks[:] = [
            task
            for task in self.tasks
            if not (
                task.type == TaskTypes.EXHAUST_OFF
                and getattr(task, "ordinary_coordination", False)
                and not task.plan
            )
        ]
        if len(self.tasks) != previous and not any(
            task.type == TaskTypes.NOT_SPECIFIC
            and not task.plan
            and not task.meta_data
            and task.time <= self._scheduler_now()
            for task in self.tasks
        ):
            self.tasks.append(SchedulerTask())

    def _ordinary_coordination_needed(self, names):
        from arknights_mower.utils.backup_group_tasks import forced_work_groups

        working = forced_work_groups(self.op_data)
        protected = self._protected_facility_names()
        request_groups = set(self.op_data.shift_request_groups(names))
        names = list(
            dict.fromkeys(
                [
                    *names,
                    *(
                        name
                        for group in request_groups
                        for name in self.op_data.shift_group_members(group)
                    ),
                ]
            )
        )
        for name in names:
            op = self.op_data.operators.get(name)
            if (
                op is None
                or not op.is_high()
                or op.multi_group
                and not op.independent_rest
                and not op.shift_group
                or op.group
                and not self.op_data.is_group_shift_anchor(op)
                or op.group
                and op.group not in request_groups
                or op.is_resting()
                or self.op_data.is_standby(name)
                or op.current_room in ("factory", "train")
                or op.room in ("factory", "train")
                or name in protected
                or name in self.op_data.reserved_product_replacements
                or name in self.op_data.exhaust_agent
                or op.group in self.op_data.exhaust_group
                or op.group in working
                or self._resting_tier(op) == RestingTier.EXCLUDED
            ):
                continue
            mood = dorm_candidate_mood(
                self.op_data,
                name,
                getattr(self.op_data, "_projection_now", None) or self._scheduler_now(),
            )
            if mood is None or mood > self.op_data.resting_mood_threshold(op):
                continue
            if mood < op.upper_limit and (
                self.op_data.custom_mood_limits(name) is not None
                or op.upper_limit - mood >= 2
            ):
                return True
        return False

    def _prepare_ordinary_departure(self, task):
        """普通下班先应用真实状态触发的副表，再复核每个请求。"""
        if (
            task.type != TaskTypes.SHIFT_OFF
            or task.retains_execution
            or getattr(task, "mood_physical_started", False)
            or not getattr(task, "ordinary_coordination", False)
            or getattr(task, "backup_shift_active", False)
            or getattr(task, "group_shift_expected", {})
            or getattr(task, "product_shift_locked", False)
            or getattr(task, "backup_explicit_slots", ())
        ):
            return True
        if not getattr(task, "backup_shift_active", False):
            self.backup_plan_solver()
        if not any(queued is task for queued in self.tasks):
            return False
        requests = {}
        for name in task.coordination_request_names:
            op = self.op_data.operators.get(name)
            if op is None:
                return False
            key = ("group", op.group) if op.group else ("operator", name)
            requests[key] = self.op_data.groups[op.group] if op.group else [name]
        return bool(requests) and all(
            self._ordinary_coordination_needed(names) for names in requests.values()
        )

    def _coordination_commit_started(self, task):
        """仅提交标记或初始位置到已确认原岗的变化证明支援已经开始。"""
        if getattr(task, "mood_physical_started", False) or getattr(
            task, "urgent_recovery_started", False
        ):
            return True
        initial = getattr(task, "urgent_recovery_initial_positions", {})
        return any(
            name in initial
            and (op := self.op_data.operators.get(name)) is not None
            and initial[name] != (op.current_room, op.current_index)
            and (op.current_room, op.current_index) == (op.room, op.index)
            for name in getattr(task, "urgent_recovery_support_names", ())
        )

    def _validate_coordination_commit(self):
        """首次提交前复核完整支援；已确认的部分交接继续按原剩余安排恢复。"""
        task = self.task
        coordination = task is not None and getattr(task, "exhaust_support", False)
        if coordination and self._coordination_commit_started(task):
            return
        if coordination:
            names = getattr(task, "coordination_request_names", ())
            if not names or not self._coordination_support_valid(
                task.plan, names, now=self._scheduler_now()
            ):
                task.coordination_commit_pending = True
                raise ProductSwitchDeferred(
                    "首次提交前替班交接条件已经变化", rooms=tuple(task.plan)
                )
        validator = self
        if coordination and task.retains_execution:
            # 失败保留不证明已经提交；只读副本重查原有进房心情门槛。
            validator = copy.copy(self)
            validator.task = copy.copy(task)
            validator.task.execution_retained = False
            validator.task.__dict__.pop("execution_failure", None)
        try:
            validator._validate_calculated_arrangement()
        except MoodArrangementChanged as error:
            if not coordination:
                raise
            task.coordination_commit_pending = True
            raise ProductSwitchDeferred(str(error), rooms=tuple(task.plan)) from error

    def _validate_calculated_arrangement(self):
        """首次提交前用正常进房读数复核本次计算心情派生的条件。"""
        task = self.task
        if (
            not getattr(self.op_data, "mood_calculation_enabled", False)
            or task is None
            or task.retains_execution
            or getattr(task, "mood_physical_started", False)
            or getattr(task, "backup_shift_active", False)
            or getattr(task, "backup_explicit_slots", ())
            or getattr(task, "product_shift_locked", False)
            or getattr(task, "dorm_recovery_restore", ())
            or getattr(task, "run_order_restore_pending", False)
        ):
            return
        from arknights_mower.utils.backup_group_tasks import forced_work_return
        from arknights_mower.utils.calculated_mood import sync_model
        from arknights_mower.utils.group_recovery import group_recovery_deadline
        from arknights_mower.utils.recovery_execution import (
            arrangement_recovery_required_members,
        )

        now = self._scheduler_now()
        sync_model(self.op_data, now)
        if task.type == TaskTypes.RELEASE_DORM:
            for name in task.release_dorm_targets():
                op = self.op_data.operators.get(name)
                target = getattr(task, "mood_limit", None)
                if target is None and op is not None:
                    target = op.upper_limit
                mood = self.op_data.calculated_mood(name, now)
                if mood is None or target is None or mood < target:
                    raise MoodArrangementChanged("进房心情未达到离宿目标")
            return
        if task.type not in (
            TaskTypes.SHIFT_ON,
            TaskTypes.SHIFT_OFF,
            TaskTypes.EXHAUST_OFF,
            TaskTypes.SELF_CORRECTION,
        ):
            return
        if task.type == TaskTypes.SHIFT_OFF and getattr(
            task, "ordinary_coordination", False
        ):
            groups = []
            for name in task.coordination_request_names:
                op = self.op_data.operators.get(name)
                if op is not None:
                    groups.append(self.op_data.groups[op.group] if op.group else [name])
            if not groups or not all(
                self._ordinary_coordination_needed(names) for names in groups
            ):
                raise MoodArrangementChanged("心情观测已改变普通下班条件")
        group_deadline = cache(partial(group_recovery_deadline, self.op_data, now=now))
        for room, names in task.plan.items():
            if room.startswith("dorm"):
                continue
            for index, name in enumerate(names):
                op = self.op_data.operators.get(name)
                if op is None or (op.current_room, op.current_index) == (room, index):
                    continue
                if (op.room, op.index) == (room, index) and forced_work_return(
                    self.op_data, name
                ):
                    continue
                required = arrangement_recovery_required_members(
                    self.op_data,
                    name,
                    now=now,
                    require_mood_limit=getattr(task, "mood_limit_return_name", None)
                    != name,
                    bypass_automatic_wait=task.type == TaskTypes.EXHAUST_OFF
                    or getattr(task, "exhaust_support", False),
                    group_deadline=group_deadline,
                )
                if any(
                    (mood := self.op_data.calculated_mood(member, now)) is None
                    or mood < self.op_data.operators[member].upper_limit
                    for member in required
                ):
                    raise MoodArrangementChanged("进房心情未达到本轮回班要求")
                slots = self.op_data.plan.get(room, [])
                primary = (
                    self.op_data.operators.get(slots[index].agent)
                    if index < len(slots)
                    else None
                )
                if self.op_data.replacement_exhausted(name, now, operator=primary):
                    raise MoodArrangementChanged("选人期间替班心情跨过下限")

    def _filter_ordinary_exhaust_departures(self, task, intent, effective):
        """用尽副表取消普通组下班时，保留其他组及明确副表安排。"""
        if (
            not getattr(task, "ordinary_coordination", False)
            or getattr(task, "backup_shift_active", False)
            or getattr(task, "group_shift_expected", {})
            or getattr(task, "product_shift_locked", False)
        ):
            return False
        blocked, kept = set(), set()
        blocked_requests, blocked_groups = set(), set()
        explicit = set(getattr(task, "backup_explicit_slots", ()))
        explicit_names = set()
        for room, index in explicit:
            slots = self.op_data.plan.get(room, [])
            if index < len(slots):
                explicit_names.add(slots[index].agent)
            row = intent.get(room, [])
            if index < len(row):
                explicit_names.add(row[index])
        for name in task.coordination_request_names:
            op = effective.operators.get(name)
            if op is None:
                continue
            members = (
                set(effective.shift_group_members(op.group)) if op.group else {name}
            )
            if members & explicit_names:
                kept.update(members)
            elif name in effective.exhaust_agent or op.group in effective.exhaust_group:
                blocked.update(members)
                blocked_requests.add(name)
                if op.group:
                    blocked_groups.add(op.group)
            else:
                kept.update(members)
        if not blocked_requests:
            return False
        remaining_transitions = self.op_data.arrangement_group_transitions(intent)
        remaining_transitions.update({group: False for group in blocked_groups})
        kept.update(
            name
            for name in blocked
            if self.op_data.operators[name].multi_group
            and self.op_data.resting_binding_groups(
                self.op_data.operators[name], remaining_transitions
            )
        )
        blocked.difference_update(kept)
        removed_covers = set()
        for room, names in list(intent.items()):
            for index, name in enumerate(names):
                if (room, index) in explicit:
                    continue
                current = self.op_data.get_current_operator(room, index)
                if (
                    current is not None
                    and current.name in blocked
                    and (current.room, current.index) == (room, index)
                    or room.startswith("dorm")
                    and name in blocked
                    and not self.op_data.operators[name].is_resting()
                ):
                    if name in self.op_data.operators and name not in blocked:
                        removed_covers.add(name)
                    names[index] = "Current"
            if all(name == "Current" for name in names):
                del intent[room]
        assigned = _assigned_operator_names(intent)
        for room, names in list(intent.items()):
            if not room.startswith("dorm"):
                continue
            for index, name in enumerate(names):
                current = self.op_data.get_current_operator(room, index)
                if (
                    name == "Free"
                    and (room, index) not in explicit
                    and current is not None
                    and current.name in removed_covers - assigned
                ):
                    names[index] = "Current"
            if all(name == "Current" for name in names):
                del intent[room]
        task.coordination_request_names = [
            name
            for name in task.coordination_request_names
            if name not in blocked_requests
        ]
        task.ordinary_exhaust_blocked_groups = (
            set(getattr(task, "ordinary_exhaust_blocked_groups", ())) | blocked_groups
        )
        task.group_shift_transitions = {
            group: resting
            for group, resting in getattr(task, "group_shift_transitions", {}).items()
            if group not in blocked_groups
        }
        return True

    def _unsubmitted_coordination(self, task):
        return (
            getattr(task, "exhaust_support", False)
            and getattr(task, "coordination_commit_pending", False)
            and not self._coordination_commit_started(task)
            and not any(
                getattr(task, flag, False)
                for flag in (
                    "backup_shift_active",
                    "backup_explicit_slots",
                    "product_shift_locked",
                    "product_switched_before_arrangement",
                )
            )
        )

    def _refresh_coordination_support(self, task):
        refresh_unsubmitted = self._unsubmitted_coordination(task) and not getattr(
            task, "execution_failure", None
        )
        if (
            not getattr(task, "exhaust_support", False)
            or self._coordination_commit_started(task)
            or getattr(task, "coordination_commit_pending", False)
            and not refresh_unsubmitted
            or getattr(task, "backup_shift_active", False)
            or getattr(task, "group_shift_expected", {})
            and not refresh_unsubmitted
        ):
            return
        names = [
            name
            for name in task.coordination_request_names
            if name in self.op_data.operators
        ]
        planner = self
        if refresh_unsubmitted:
            planner = copy.copy(self)
            planner.task = task
            planner.op_data = self.op_data.project_arrangements(
                [], now=self._scheduler_now()
            )
        if (
            not names
            or getattr(task, "ordinary_coordination", False)
            and not planner._ordinary_coordination_needed(names)
        ):
            task.plan = {}
        else:
            # 只有尚未提交的支援可重建；已执行及显式承诺保留剩余安排。
            plan = planner._plan_exhaust_support(
                names,
                urgent=not getattr(task, "ordinary_coordination", False),
                request_names=names,
            )
            # 空安排表示替班和床位已可用，原请求能直接下班。只有 None 表示无解。
            if refresh_unsubmitted and plan is None:
                raise ProductSwitchDeferred(
                    "尚无完整可执行的替班交接", rooms=tuple(task.plan)
                )
            task.plan = plan or {}
        if refresh_unsubmitted:
            for field in (
                "group_shift_expected",
                "group_shift_transitions",
                "coordination_admission_plan",
                "temporary_recovery_targets",
                "coordination_commit_pending",
            ):
                task.__dict__.pop(field, None)
            task.execution_retained = False
        from arknights_mower.utils.urgent_recovery import prepare_urgent_support

        prepare_urgent_support(self.op_data, task, names)
        if not task.plan:
            task.__dict__.pop("coordination_admission_plan", None)
        if hasattr(task, "backup_shift_intent"):
            task.backup_shift_intent = copy.deepcopy(task.plan)

    def _plan_preferred_replacements(self):
        from arknights_mower.utils.replacement_coordination import (
            coordination_reservations,
            preferred_replacement_restore,
            replacement_dependencies,
        )

        protected, slots = coordination_reservations(
            self.op_data, self.tasks, getattr(self, "task", None)
        )
        protected.update(self._protected_facility_names(include_configured=False))
        for task in self.tasks:
            if (
                task.type == TaskTypes.EXHAUST_OFF
                and task.time <= self._scheduler_now()
            ):
                protected.update(
                    replacement_dependencies(self.op_data, task.meta_data.split(","))
                )
            if task.type == TaskTypes.SHIFT_OFF:
                protected.update(_assigned_operator_names(task.plan))
        plan = preferred_replacement_restore(
            self.op_data, self._mastery_busy, protected, slots
        )
        if plan and not any(
            getattr(task, "preferred_replacement_restore", False) for task in self.tasks
        ):
            task = SchedulerTask(task_plan=plan, task_type=TaskTypes.SELF_CORRECTION)
            task.preferred_replacement_restore = True
            self.tasks.append(task)
