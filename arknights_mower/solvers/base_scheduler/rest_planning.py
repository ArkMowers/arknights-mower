import copy
from datetime import datetime, timedelta

from arknights_mower.data import base_room_list
from arknights_mower.solvers.base_scheduler.arrangement import _merge_dorm_arrangement
from arknights_mower.solvers.base_scheduler.room_route import _PRODUCTION_ROOMS
from arknights_mower.solvers.record import save_exception
from arknights_mower.solvers.staffing_overview import (
    active_overview,
    enter_staffing_room,
    staffing_batch,
)
from arknights_mower.utils import config
from arknights_mower.utils.calculated_mood import log_mood_calculation
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.device.recovery import DeviceRecoveryError
from arknights_mower.utils.dorm_candidates import (
    dorm_candidate_mood,
    dorm_candidates,
    dorm_mood_snapshot,
    dorm_task_reservations,
    retained_task_reservations,
)
from arknights_mower.utils.log import logger
from arknights_mower.utils.operators import TRADE_ORDER_AGENTS, Operator
from arknights_mower.utils.resting_priority import RestingTier, resting_tier
from arknights_mower.utils.scheduler_task import (
    SchedulerTask,
    TaskScope,
    TaskTypes,
    task_view,
    try_add_release_dorm,
    try_workshop_tasks,
)


class RestPlanningMixin:
    """按心情、恢复条件和可用床位规划下班与回班。"""

    def _pending_group_exhaust_tasks(self, group):
        """每个组员只看首个预约，合并预约即使覆盖多名组员也只更新一次。"""
        if not group:
            return ()
        tasks = {}
        for name in self.op_data.groups[group]:
            if name not in self.op_data.exhaust_agent:
                continue
            task = self.find_next_task(
                task_type=TaskTypes.EXHAUST_OFF,
                operator_name=name,
                scope=TaskScope.PENDING,
            )
            if task is not None:
                tasks[id(task)] = task
        return tasks.values()

    @staffing_batch
    def _plan_exhausted_shifts(self):
        from arknights_mower.utils.backup_group_tasks import forced_work_groups

        working = forced_work_groups(self.op_data)
        for name in self.op_data.exhaust_agent:
            op = self.op_data.operators[name]
            if op.group in working:
                continue
            # skip operator_protected check (TrainingStateMachine removed)
            if (
                op.is_resting()
                or not op.is_high()
                or op.current_room not in base_room_list
            ):
                continue
            if op.current_mood() <= op.lower_limit + 2:
                candidates = self.op_data.groups[op.group] if op.group else [name]
                if self._has_pending_exhausted_shift(candidates):
                    continue
                if (
                    self.find_next_task(
                        task_type=TaskTypes.EXHAUST_OFF,
                        operator_name=op.name,
                        scope=TaskScope.PENDING,
                    )
                    is None
                ):
                    # 已保留的同组任务不再接受新读数，不能因此中断其他组的规划。
                    group_tasks = self._pending_group_exhaust_tasks(op.group)
                    if group_tasks and all(
                        task.retains_execution for task in group_tasks
                    ):
                        continue
                    observed_room, observed_index = op.current_room, op.current_index
                    enter_staffing_room(
                        self,
                        observed_room,
                        allow_overview=observed_room in _PRODUCTION_ROOMS
                        or observed_room in ("central", "meeting", "contact"),
                    )
                    result = self.get_agent_from_room(observed_room, [observed_index])
                    overview = active_overview(self, observed_room)
                    if not overview:
                        self.back()
                    observed = (
                        result[observed_index]
                        if 0 <= observed_index < len(result)
                        else {}
                    )
                    observed_time = observed.get("time")
                    if (
                        observed.get("observed") is False
                        or observed.get("agent") != name
                        or not isinstance(observed_time, datetime)
                    ):
                        logger.warning(f"干员 {name} 的用尽时间未核实，跳过本次预约")
                        continue
                    if overview and op.mood > op.lower_limit + 2:
                        # 旧心情只触发读数。总览核实后尚未接近下限，暂不预约。
                        continue
                    _time = self._scheduler_now()
                    margin = (
                        0
                        if op.rest_in_full
                        or op.group in self.op_data.rest_in_full_group
                        else 20
                    )
                    if observed_time > _time:
                        zero_time = observed_time
                        zero_time = Operator.exhaust_time_at_lower_limit(
                            op, zero_time, _time
                        )
                        _time = zero_time - timedelta(minutes=10 + margin)
                    elif (
                        op.current_mood() > 0.25 + op.lower_limit
                        and op.depletion_rate != 0
                    ):
                        _time = (
                            self._scheduler_now()
                            + timedelta(
                                hours=(op.current_mood() - op.lower_limit - 0.25)
                                / op.depletion_rate
                            )
                            - timedelta(minutes=10 + margin)
                        )
                    exhausted_time = _time < self._scheduler_now()
                    if exhausted_time:
                        logger.info(
                            f"{op.name}的下班任务时间{_time}已早于当前时间，改为立即执行"
                        )
                        _time = self._scheduler_now()
                    # 房间观测可能触发重排，使用读数后的队列重新确认预约。
                    group_tasks = self._pending_group_exhaust_tasks(op.group)
                    if group_tasks and all(
                        task.retains_execution for task in group_tasks
                    ):
                        continue
                    for exh_task in group_tasks:
                        if exh_task.retains_execution:
                            continue
                        if _time < exh_task.time:
                            logger.info(
                                f"检测到用尽同组{op.name}提前下班，更新任务时间为{_time}"
                            )
                            exh_task.time = _time
                        exh_task.meta_data += f",{op.name}"
                        logger.debug(f"更新用尽meta_data为{exh_task.meta_data}")
                    if not group_tasks:
                        logger.info(f"生成{op.name}的下班任务")

                        self.tasks.append(
                            SchedulerTask(
                                time=_time,
                                task_type=TaskTypes.EXHAUST_OFF,
                                meta_data=op.name,
                            )
                        )
                    # 如果是生成的过去时间，则停止 plan 其他
                    if exhausted_time:
                        break

    def _plan_primary_recovery(self, *, scan_moods=True):
        """共用主班轮休规划；普通补位和加工随后安排。"""
        if any(
            task.type == TaskTypes.FIAMMETTA and task.time <= self._scheduler_now()
            for task in task_view(self.tasks, TaskScope.DISPATCH, self.op_data)
        ):
            logger.info("肥鸭任务已到期，充能回岗后再规划下班")
            return
        if scan_moods:
            self._read_missing_calculated_moods()
        # 准备数据
        # 根据剩余心情排序
        self.total_agent = list(
            v
            for v in self.op_data.operators.values()
            if (v.is_high() or (v.current_room == "" and v.room == ""))
            and not v.room.startswith("dorm")
        )
        if not getattr(self.op_data, "mood_calculation_enabled", False):
            self.total_agent.sort(key=lambda x: x.current_mood())
        # 目前有换班的计划后面改
        logger.debug("主班恢复候选：%d 名干员", len(self.total_agent))
        new_plan = {}
        try:
            # 重新排序
            if self.find_next_task(task_type=TaskTypes.SHIFT_OFF):
                logger.info("有未完成的下班任务")
                return
            if scan_moods and not self._initial_mood_read_pending():
                reserved, _ = dorm_task_reservations(
                    self.op_data, [self.task, *self.tasks]
                )
                candidates = dorm_candidates(self.op_data, reserved)
                if not (candidates.recovering or candidates.estimated_recovering):
                    self._scan_card_moods()
            new_plan = self.resting()
        except (
            MowerExit,
            DeviceRecoveryError,
            ConnectionError,
            ConnectionAbortedError,
        ):
            raise
        except Exception as e:
            save_exception(e)
            logger.exception(e)
        # 更新宿舍任务
        re_order_dorm_plan = self._reorder_dorm_recovery(new_plan)
        if re_order_dorm_plan:
            if new_plan:
                # resting() 已把 new_plan 原对象放入 SHIFT_OFF；直接合并可确保
                # 工作站换班与宿舍入住一次执行，副表不会在两者之间看到
                # “已离岗但尚未入住宿舍”的瞬时状态并错误叫回整组。
                logger.debug(f"合并宿舍任务{re_order_dorm_plan}")
                _merge_dorm_arrangement(new_plan, re_order_dorm_plan)
            else:
                logger.debug(f"新增宿舍任务{re_order_dorm_plan}")
                self.tasks.append(
                    SchedulerTask(
                        task_plan=re_order_dorm_plan,
                        task_type=TaskTypes.NOT_SPECIFIC,
                    )
                )
        return True

    def _plan_dorm_recovery(self, *, scan_moods=True):
        """共用主班、空床和不养闲人规划；宿舍事件不等待加工入队空档。"""
        if self._emergency_frozen():
            self._emergency_tick()
            return True
        if self._initial_mood_read_pending():
            return False
        if not self._plan_primary_recovery(scan_moods=scan_moods):
            return False
        self._plan_preferred_replacements()
        self._fill_empty_dorms(primary_planned=True)
        _, _, reserved_names, reserved_slots = self._dorm_recovery_reservations(
            self.tasks
        )
        try_add_release_dorm(
            {},
            None,
            self.op_data,
            self.tasks,
            reserved_names=reserved_names,
            reserved_slots=reserved_slots,
        )
        return True

    @log_mood_calculation("普通换班规划")
    def plan_solver(self):
        if self._emergency_frozen():
            self._emergency_tick()
            return
        if not self._plan_dorm_recovery():
            return
        if not self.find_next_task(self._scheduler_now() + timedelta(minutes=5)):
            self._read_missing_workshop_moods()
            try_workshop_tasks(self.op_data, self.tasks)
        if self.find_next_task(self._scheduler_now() + timedelta(seconds=15)):
            logger.info("有其他任务,跳过宿舍纠错")
            return
        if self.agent_get_mood() is None:
            self.backup_plan_solver()

    def resting(self, *, returning=(), returning_groups=()):
        from arknights_mower.utils.backup_group_tasks import forced_work_groups

        working = forced_work_groups(self.op_data)
        self._refresh_deferred_product_reservations()
        reserved_names = self.op_data.reserved_product_replacements
        now = getattr(self.op_data, "_projection_now", None) or self._scheduler_now()
        # 沿用原下班顺序：只比较距心情下限的余量。显式名单、高低优和
        # 候补均属于宿舍分床规则，不能让仍有心情的组抢走红脸组的替班。
        calculated = getattr(self.op_data, "mood_calculation_enabled", False)
        if calculated:
            # 候选人和当前住客共用本轮读数，床位预约仍按规划进度判断。
            moods = self.op_data.calculated_moods(self.op_data.operators, now)
        else:
            moods = {
                op.name: dorm_candidate_mood(self.op_data, op.name, now)
                for op in self.total_agent
            }
        self.total_agent.sort(
            key=lambda op: (
                moods[op.name] is None,
                (moods[op.name] or 0) - op.lower_limit,
                moods[op.name] if calculated else None,
            )
        )
        shift_candidates = [
            op
            for op in self.total_agent
            if op.is_high()
            and (not op.multi_group or op.independent_rest or op.shift_group)
            and (not op.group or self.op_data.is_group_shift_anchor(op))
        ]
        # 宿舍的普通空闲者统一交给补床入口，不依赖不养闲人开关；否则先预约
        # 床位并生成普通重排任务，会使真空床又被跑单避让推迟。
        self.plan_metadata()
        # 理想休息人数只描述主力轮休；低优占床另由 available_free("low")
        # 管理，不能抬高这里的当前人数或挡住可接管床位上的大组。
        with dorm_mood_snapshot(self.op_data, now, moods=moods):
            current_resting = self.op_data.active_high_resting_count()
        effective_dorm_count = sum(
            1 for dorm in self.op_data.dorm if self.op_data.is_effective_free_slot(dorm)
        )
        # 阈值暂定为 0.5；理想休息人数不能超过当前副表下真实可用床位。
        self.ideal_resting_count = (
            min(4, effective_dorm_count)
            if self.op_data.average_mood(moods=moods if calculated else None)
            > self.op_data.config.resting_threshold
            * (self.op_data.runtime_conf or config.conf).rescue_threshold
            else effective_dorm_count
        )
        logger.debug(f"当前理想休息人数是{self.ideal_resting_count}")
        protected_training = self._protected_facility_names()
        _replacement = []
        _plan = {}
        dorm_admissions = {}
        _high_done = False
        attempted_groups = set()
        ordinary_requests = []
        # 工作组先取得床位预约，空闲干员随后由统一补床入口安排。
        for op in shift_candidates:
            if op.group in working:
                continue
            if op.independent_rest and self.op_data.resting_binding_groups(
                op, self.op_data.arrangement_group_transitions(_plan)
            ):
                continue
            mood = moods[op.name]
            if mood is None:
                continue
            if op.group in returning_groups or not op.group and op.name in returning:
                continue
            if op.name in _replacement:
                # 本轮已接工作替班的人不能又预约休息床位。
                continue
            if op.name in reserved_names:
                continue
            with dorm_mood_snapshot(self.op_data, now, moods=moods):
                tier = self._resting_tier(op)
                if tier == RestingTier.EXCLUDED:
                    continue
                standby_scope = self.op_data.groups[op.group] if op.group else [op.name]
                needs_bed = not (
                    self.op_data.standby_candidates(standby_scope)
                    or op.group
                    and self.op_data.group_dorm_bed_count(op.group)
                )
                if needs_bed and (
                    _high_done
                    or current_resting + len(_replacement) >= self.ideal_resting_count
                    and self.op_data.available_free() == 0
                ):
                    can_preempt = tier <= RestingTier.LOW_MAIN and any(
                        bed.name
                        and resting_tier(self.op_data, bed.name) > tier
                        and self.op_data._slot_takable(bed, requester=op.name)
                        for bed in self.op_data.dorm
                    )
                    if not can_preempt:
                        _high_done = True
                        continue
            if op.name in self.op_data.workaholic_agent:
                continue
            if (
                op.is_resting()
                or self.op_data.is_standby(op.name)
                or op.current_room in ["factory"]
                or op.name in protected_training
                or op.room in ["factory"]
            ):
                continue
            # 忽略掉心情太高的
            if (
                mood >= op.upper_limit
                if self.op_data.custom_mood_limits(op.name) is not None
                else op.upper_limit - mood < 2
            ):
                continue
            # 忽略 用尽，已经处理
            if op.name in self.op_data.exhaust_agent:
                continue
            # 忽略掉心情值没低于上限的的
            if mood > self.op_data.resting_mood_threshold(op):
                continue
            members = (
                self.op_data.shift_group_members(op.group) if op.group else [op.name]
            )
            if self._has_pending_exhausted_shift(members, request_names=[op.name]):
                continue
            previous_plan = copy.deepcopy(_plan)
            if op.group != "":
                if op.group in self.op_data.exhaust_group:
                    # 忽略掉用尽心情的分组
                    continue
                if op.group in attempted_groups:
                    continue
                attempted_groups.add(op.group)
                group_resting = self.op_data.groups[op.group]
                self.get_resting_plan(
                    group_resting,
                    _replacement,
                    _plan,
                    current_resting,
                    dorm_admissions=dorm_admissions,
                    request_names=[op.name],
                )
            else:
                self.get_resting_plan(
                    [op.name],
                    _replacement,
                    _plan,
                    current_resting,
                    dorm_admissions=dorm_admissions,
                    request_names=[op.name],
                )
            if _plan == previous_plan:
                self._schedule_group_coordination([op.name])
            else:
                ordinary_requests.append(op.name)
        if len(_plan.keys()) > 0:
            task = SchedulerTask(task_plan=_plan, task_type=TaskTypes.SHIFT_OFF)
            task.ordinary_coordination = True
            task.coordination_request_names = ordinary_requests
            self.tasks.append(task)
            self._log_arrangement("已生成任务", task=task)
        return _plan

    def _resting_tier(self, op):
        return resting_tier(self.op_data, op.name)

    def rearrange_resting_priority(self, group):
        operators = [
            name
            for name in self.op_data.groups[group]
            if self.op_data.is_group_shift_anchor(self.op_data.operators[name])
        ]
        if len(operators) == len(self.op_data.groups[group]):
            operators = self.op_data.groups[group]
        # 肥鸭充能新模式：https://github.com/ArkMowers/arknights-mower/issues/551
        fia_plan, fia_room = self.check_fia()
        # 排序
        # 1. 肥鸭充能列表中的干员靠前
        # 2. 不在加工站的干员靠前
        # 3. 心情低的干员靠前
        operators.sort(
            key=lambda y: (
                y not in fia_plan if fia_plan else True,
                self.op_data.operators[y].current_room in ["factory", "train"],
                self.op_data.operators[y].current_mood()
                - self.op_data.operators[y].lower_limit,
            )
        )

        high_count = 0
        for operator in operators:
            if self.op_data.operators[operator].workaholic:
                continue
            if self.op_data.operators[operator].resting_priority == "high":
                high_count += 1
        for operator in operators:
            if self.op_data.operators[operator].workaholic:
                continue
            self.op_data.operators[operator].resting_priority = (
                "high" if high_count > 0 else "low"
            )
            high_count -= 1

    def get_resting_plan(
        self,
        agents,
        exist_replacement,
        plan,
        current_resting,
        *,
        dorm_admissions=None,
        request_names=None,
    ):
        excluded = self._protected_facility_names()
        if excluded:
            agents = [name for name in agents if name not in excluded]
        request_names = list(agents if request_names is None else request_names)
        request_names = [name for name in request_names if name not in excluded]
        groups = self.op_data.shift_request_groups(request_names)
        from arknights_mower.utils.backup_group_tasks import forced_work_groups

        if set(groups) & forced_work_groups(self.op_data):
            return False
        followers = {
            name
            for group in groups
            for name in self.op_data.shift_group_members(group)
            if self.op_data.operators[name].multi_group and name not in excluded
        }
        if not followers:
            return self._get_resting_plan(
                agents,
                exist_replacement,
                plan,
                current_resting,
                dorm_admissions=dorm_admissions,
                request_names=request_names,
            )
        transitions = self.op_data.arrangement_group_transitions(plan)
        transitions.update({group: True for group in groups})
        for name in followers:
            op = self.op_data.operators[name]
            resting = self.op_data.resting_binding_groups(op, transitions)
            common = self.op_data.shared_replacements(op, resting)
            if not common:
                logger.debug(
                    "多绑组替班不兼容，暂缓下班：%s，休息组：%s", name, resting
                )
                return
            if op.room.startswith("dorm"):
                bed = next(
                    (
                        bed
                        for bed in self.op_data.dorm
                        if bed.position == (op.room, op.index)
                    ),
                    None,
                )
                if bed is not None and bed.name and "Free" not in common:
                    return
        members = list(
            dict.fromkeys(
                [
                    *agents,
                    *(
                        name
                        for group in groups
                        for name in self.op_data.shift_group_members(group)
                        if name not in excluded
                    ),
                ]
            )
        )
        previous_groups = copy.deepcopy(self.op_data.groups)
        previous_state = self.op_data.group_shift_state
        previous_recovery = copy.deepcopy(
            getattr(self.op_data, "group_recovery_full_members", {})
        )
        previous_return_time = dict(
            getattr(self.op_data, "group_recovery_return_time", {})
        )
        previous = {
            name: (op.group, list(op.replacement))
            for name, op in self.op_data.operators.items()
            if op.multi_group
        }
        try:
            # Bed reservation is retained on admission; group state and bindings
            # remain hypothetical until the arrangement completes.
            self.op_data.group_shift_state = dict(previous_state)
            self.op_data.commit_group_shifts(transitions)
            return self._get_resting_plan(
                members,
                exist_replacement,
                plan,
                current_resting,
                dorm_admissions=dorm_admissions,
                request_names=request_names,
            )
        finally:
            self.op_data.group_shift_state = previous_state
            self.op_data.group_recovery_full_members = previous_recovery
            self.op_data.group_recovery_return_time = previous_return_time
            for name, (group, replacements) in previous.items():
                self.op_data.operators[name].group = group
                self.op_data.operators[name].replacement = replacements
            self.op_data.groups = previous_groups

    def _get_resting_plan(
        self,
        agents,
        exist_replacement,
        plan,
        current_resting,
        *,
        dorm_admissions=None,
        excluded_names=(),
        reserved_slots=(),
        failure_reasons=None,
        request_names=None,
    ):
        from arknights_mower.utils.exhaust_replacement import match_replacements

        excluded = self._protected_facility_names()
        request_names = list(agents if request_names is None else request_names)
        request_names = [name for name in request_names if name not in excluded]
        request_groups = self.op_data.shift_request_groups(request_names)
        if excluded:
            agents = [name for name in agents if name not in excluded]
        protected_training = self._protected_facility_names(include_configured=False)
        if not agents:
            if failure_reasons is not None:
                failure_reasons.append("待休息成员均受训练岗位保护")
            return
        self._refresh_deferred_product_reservations()
        retained_names, retained_slots = retained_task_reservations(
            self.op_data, self.tasks, current_task=getattr(self, "task", None)
        )
        waiting_names, waiting_slots = self._waiting_shift_reservations(
            returning_groups=self._returning_groups_releasing_waits(
                getattr(self, "task", None)
            ),
            current_task=getattr(self, "task", None),
        )
        retained_names.update(waiting_names)
        retained_slots.update(waiting_slots)
        retained_slots |= set(reserved_slots)
        reserved_names = (
            self.op_data.reserved_product_replacements
            | retained_names
            | set(excluded_names)
        )
        if any(name in reserved_names for name in agents):
            if failure_reasons is not None:
                failure_reasons.append(
                    "待休息成员已被其他任务预约："
                    + "、".join(sorted(set(agents) & reserved_names))
                )
            logger.debug(
                "整组含保留任务或延期切产物换班预约干员，保留当前安排：%s", agents
            )
            return
        # 宿舍成员只跟随换班，不以自身心情抢占组内替班或休息优先级。
        dorm_agents = [
            name
            for name in agents
            if self.op_data.operators[name].room.startswith("dorm")
        ]
        if dorm_agents:
            agents = [name for name in agents if name not in dorm_agents]
        __replacement = []
        __plan = {}
        replacement_options = {
            owner: [name]
            for owner, name in self.op_data.working_replacement_assignments(
                [*agents, *dorm_agents], plan
            ).items()
            if self.op_data.operators[name].multi_group
        }
        active_groups = {
            self.op_data.operators[name].group
            for name in [*agents, *dorm_agents]
            if self.op_data.operators[name].group
            and not self.op_data.operators[name].shift_group
        } | set(request_groups)
        if blockers := self.op_data.working_replacement_blockers(
            [*agents, *dorm_agents], plan, request_groups=request_groups
        ):
            if failure_reasons is not None:
                failure_reasons.append(
                    "待休息成员仍在为其他组替班：" + "、".join(sorted(blockers))
                )
            logger.debug("整组成员仍在为其他组替班，暂缓下班：%s", sorted(blockers))
            return
        already_resting = {
            name
            for name in [*agents, *dorm_agents]
            if not self.op_data.operators[name].multi_group
            and self.op_data.get_dorm_by_name(name)[0] is not None
        }
        required = 0
        for x in agents:
            op = self.op_data.operators[x]
            if op.workaholic or op.room.startswith("dorm") or x in already_resting:
                continue
            required += 1
        logger.debug(f"需求:{current_resting} 当前休息")
        logger.debug(f"需求:{required}宿舍空位")
        logger.debug(f"需求:{exist_replacement} 当前安排")
        logger.debug(f"当前计划{plan}")
        success = True

        fia_plan, fia_room = self.check_fia()
        agents.sort(
            key=lambda y: (
                y not in fia_plan if fia_plan else True,
                self.op_data.operators[y].current_room in ["factory", "train"],
                self.op_data.operators[y].current_mood()
                - self.op_data.operators[y].lower_limit,
            )
        )
        agents.extend(dorm_agents)
        logger.debug(f"计算排班:{agents}")
        superseded_covers = {
            previous[0]
            for name in agents
            if (op := self.op_data.operators[name]).independent_rest
            and (groups := self.op_data.resting_binding_groups(op))
            and (previous := plan.get(op.room, [])[op.index : op.index + 1])
            and previous[0] not in self.op_data.shared_replacements(op, groups)
        }
        for agent in agents:
            if not success:
                break
            x = self.op_data.operators[agent]
            if (x.room, x.index) in self.op_data.reserved_product_beds or (
                x.room,
                x.index,
            ) in retained_slots:
                if failure_reasons is not None:
                    failure_reasons.append(f"{agent}的主班岗位已被其他任务预约")
                success = False
                break
            if x.room not in base_room_list:
                if failure_reasons is not None:
                    failure_reasons.append(f"{agent}的主班房间无效：{x.room}")
                logger.debug(f"干员房间出错:{agent}")
                success = False
                break
            if agent in already_resting:
                # 已休息成员保留原床位和岗位替班，继续安排其余成员下班。
                continue

            if self.op_data.is_auto_free_dorm_operator(x):
                # 同组姓名只开启这张临时床；不把该姓名安排进宿舍，固定
                # 宿舍成员离岗期间由统一动态床位算法决定实际入住者。
                actual = self.op_data.get_current_operator(x.room, x.index)
                __plan.setdefault(x.room, ["Current"] * len(self.op_data.plan[x.room]))[
                    x.index
                ] = (
                    "Current"
                    if x.multi_group and actual is not None and actual.name != x.name
                    else "Free"
                )
                continue

            def replacement_available(obj):
                replacement = self.op_data.operators[obj]
                in_slot = (replacement.current_room, replacement.current_index) == (
                    x.room,
                    x.index,
                )
                same_group_cover = self.op_data.is_same_group_primary_replacement(
                    x, obj
                )
                if (
                    replacement.current_room
                    and not replacement.is_resting()
                    and not in_slot
                    and not self._training_replacement_allowed(replacement)
                    and not (
                        same_group_cover
                        and obj in agents
                        and (replacement.current_room, replacement.current_index)
                        == (replacement.room, replacement.index)
                    )
                ):
                    return False
                if not in_slot and self.op_data.replacement_exhausted(obj, operator=x):
                    return False
                return (
                    obj not in TRADE_ORDER_AGENTS
                    and obj not in already_resting
                    and not self._mastery_busy(obj)
                    and obj not in protected_training
                    and (
                        obj not in exist_replacement
                        or obj in superseded_covers
                        or plan.get(x.room, [])[x.index : x.index + 1] == [obj]
                    )
                    and obj not in reserved_names
                    and (not self.op_data.is_dorm_replacement(obj) or in_slot)
                    and (
                        x.room.startswith("dorm")
                        or replacement.current_room != x.room
                        or same_group_cover
                        and obj in agents
                        or in_slot
                    )
                )

            replacement_options[agent] = [
                obj
                for obj in self.op_data.replacement_candidates(x)
                if replacement_available(obj)
            ]
        assignments = {}
        if success:
            assignments = match_replacements(replacement_options)
            if assignments is None:
                matched = match_replacements(replacement_options, allow_partial=True)
                missing = [name for name in replacement_options if name not in matched]
                if failure_reasons is not None:
                    failure_reasons.append(
                        f"无法为{'、'.join(missing)}匹配完整替班；"
                        f"可用替班：{replacement_options}"
                    )
                logger.debug(
                    "整组替班不足，暂缓下班：%s；缺%s名替班，未匹配成员：%s；可用替班：%s",
                    agents,
                    len(missing),
                    missing,
                    replacement_options,
                )
                return
        if success:
            working = tuple(
                name
                for name in agents
                if not self.op_data.operators[name].room.startswith("dorm")
                and not self.op_data.operators[name].workaholic
            )
            allocation_plan = copy.deepcopy({**plan, **__plan})
            admissions = {}
            for task in sorted(self.tasks, key=lambda task: task.time):
                if task is getattr(self, "task", None) or (
                    task.type != TaskTypes.SHIFT_OFF and not task.retains_execution
                ):
                    continue
                for room, names in task.plan.items():
                    if not room.startswith("dorm"):
                        continue
                    for index, name in enumerate(names):
                        if index < len(self.op_data.plan.get(room, [])) and (
                            name in self.op_data.operators
                        ):
                            admissions.setdefault((room, index), name)
            queued_slots = set(admissions)
            admissions.update(dorm_admissions or {})
            # 已入队和本轮成功分床显式占用额度，不从陈旧床位缓存推断预约。
            for (room, index), name in admissions.items():
                row = allocation_plan.setdefault(
                    room, ["Current"] * len(self.op_data.plan[room])
                )
                if row[index] in ("Current", "Free"):
                    row[index] = name
            for attempt in range(2):
                if attempt:
                    assignments = match_replacements(
                        replacement_options, preferred=working
                    )
                    if assignments is None:
                        if failure_reasons is not None:
                            failure_reasons.append(
                                f"保留恢复床位时无法匹配完整替班：{replacement_options}"
                            )
                        return
                assigned_covers = set(assignments.values())
                resting_agents = [
                    x
                    for x in agents
                    if not self.op_data.operators[x].workaholic
                    and not self.op_data.operators[x].room.startswith("dorm")
                    and x not in assigned_covers
                    and self.op_data.get_dorm_by_name(x)[0] is None
                    and not (
                        self.op_data.operators[x].multi_group
                        and any(bed.name == x for bed in self.op_data.all_dorms())
                        and plan.get(self.op_data.operators[x].room, [])[
                            self.op_data.operators[x].index : self.op_data.operators[
                                x
                            ].index
                            + 1
                        ]
                        not in ([], ["Current"])
                    )
                ]
                # 先按配置首选验证整组分床；床位不足时，完整匹配优先
                # 保留可恢复工作替班，不把固定宿舍位开放为普通 Free。
                cover_plan = copy.deepcopy(allocation_plan)
                for agent, replacement in assignments.items():
                    owner = self.op_data.operators[agent]
                    cover_plan.setdefault(
                        owner.room, ["Current"] * len(self.op_data.plan[owner.room])
                    )[owner.index] = replacement
                # 接岗替班先在副本离宿，分床才能使用同次换班腾出的床位。
                projected = self.op_data.project_arrangements([cover_plan])
                dorms = projected.assign_dorm_group(
                    resting_agents,
                    active_groups=active_groups,
                    plan=allocation_plan,
                    reserved_slots=retained_slots | queued_slots,
                )
                if dorms is not None:
                    actual_beds = {bed.position: bed for bed in self.op_data.dorm}
                    for bed in dorms:
                        actual_beds[bed.position].name = bed.name
                        actual_beds[bed.position].time = bed.time
                    dorms = [actual_beds[bed.position] for bed in dorms]
                    break
            else:
                if failure_reasons is not None:
                    failure_reasons.append(
                        "宿舍床位无法满足休息安排：" + "、".join(resting_agents)
                    )
                return
            for agent, replacement in assignments.items():
                x = self.op_data.operators[agent]
                __replacement.append(replacement)
                cover = self.op_data.operators[replacement]
                if agent not in agents and (
                    cover.current_room,
                    cover.current_index,
                ) == (
                    x.room,
                    x.index,
                ):
                    continue
                __plan.setdefault(x.room, ["Current"] * len(self.op_data.plan[x.room]))[
                    x.index
                ] = replacement
            logger.debug(f"当前替换{__replacement}")
            exist_replacement.extend(
                name for name in __replacement if name not in exist_replacement
            )
            logger.debug(dorms)
            for k, v in __plan.items():
                if k not in plan.keys():
                    plan[k] = __plan[k]
                for idx, name in enumerate(__plan[k]):
                    owner = self.op_data.operators.get(self.op_data.plan[k][idx].agent)
                    if name != "Current" and (
                        plan[k][idx] == "Current"
                        or owner is not None
                        and owner.multi_group
                    ):
                        previous_cover = plan[k][idx]
                        if (
                            previous_cover in exist_replacement
                            and previous_cover != name
                        ):
                            exist_replacement.remove(previous_cover)
                        plan[k][idx] = name
            logger.debug(f"当前plan{plan}")
            if dorm_admissions is not None:
                dorm_admissions.update({bed.position: bed.name for bed in dorms})
            return True
