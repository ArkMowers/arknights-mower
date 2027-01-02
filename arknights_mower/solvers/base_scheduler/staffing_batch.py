import copy
from collections import deque
from datetime import timedelta
from functools import partial

from arknights_mower.solvers.base_mixin import AgentSelectionNotReady
from arknights_mower.solvers.base_scheduler.arrangement import (
    RescueReleasePaddingUnavailable,
    RoomArrangementDeferred,
    RunOrderMissed,
    _requires_direct_retry,
)
from arknights_mower.solvers.base_scheduler.room_route import _arrangement_room_order
from arknights_mower.solvers.base_scheduler.staffing_confirmation import (
    RunOrderConfirmationUnresolved,
)
from arknights_mower.solvers.record import save_current_state
from arknights_mower.solvers.staffing_overview import (
    OverviewEntryUnavailable,
    active_overview,
    idle_training_roster,
    staffing_batch,
    training_roster_matches,
)
from arknights_mower.utils import config
from arknights_mower.utils import typealias as tp
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.device.adb_client.server import SharedADBError
from arknights_mower.utils.device.recovery import DeviceRecoveryError
from arknights_mower.utils.dorm_candidates import vacant_dorm_slots
from arknights_mower.utils.dorm_recovery import has_pending_roommate_readback
from arknights_mower.utils.log import logger
from arknights_mower.utils.operation_timing import (
    estimate_dorm_minutes,
    estimate_work_minutes,
)
from arknights_mower.utils.operators import TRADE_ORDER_AGENTS
from arknights_mower.utils.recognize import RecognizeError, Scene
from arknights_mower.utils.run_order_network import (
    base_ready_for_run_order,
    finish_run_order_network,
    run_order_entry_seconds,
    run_order_network_allowance,
    with_run_order_network,
)
from arknights_mower.utils.scheduler_task import (
    SchedulerTask,
    TaskScope,
    TaskTypes,
    blocked_run_order_ids,
    blocking_staffing_priority,
    defer_dorm_before_priority_task,
    estimate_task_duration,
    plan_dorm_fill,
    simplify_dorm_fill,
    staffing_recognizer,
    task_view,
)
from arknights_mower.utils.task_presentation import facility_label


class StaffingBatchMixin:
    """按优先任务和房间顺序执行整批换人，处理跑单后的原班恢复。"""

    def _arrangement_priority_tasks(self):
        from arknights_mower.utils.group_recovery import mood_limit_release_yields

        data = getattr(self, "op_data", None)
        return [
            pending
            for pending in task_view(self.tasks, TaskScope.DISPATCH, data)
            if pending is not getattr(self, "task", None)
            and not mood_limit_release_yields(
                data, pending, getattr(self, "task", None)
            )
            and (
                pending.type == TaskTypes.RUN_ORDER
                and pending.meta_data
                and not getattr(pending, "run_order_restore_pending", False)
                or pending.type == TaskTypes.SWAP_SUPPORT
                and config.conf.mastery_enabled
                or getattr(pending, "strict_mood_limit", False)
                and pending.plan
            )
        ]

    def _arrangement_room_budget(self, room, plan):
        # 逐房复核保留直接进房重试等状态，只计算当前房间的换班。
        operation = copy.copy(self.task)
        operation.plan = {room: plan[room]}
        operation.pending_product_targets = {}
        return estimate_task_duration(operation, op_data=self.op_data)

    def _can_defer_arrangement(self):
        task = self.task
        return (
            task.type
            in (
                TaskTypes.SELF_CORRECTION,
                TaskTypes.RE_ORDER,
                TaskTypes.SHIFT_ON,
                TaskTypes.SHIFT_OFF,
                TaskTypes.EXHAUST_OFF,
                TaskTypes.NOT_SPECIFIC,
                TaskTypes.FILL_DORM,
            )
            and not getattr(task, "strict_mood_limit", False)
            and not getattr(task, "dorm_recovery_restore", [])
        )

    def _arrangement_priority_window(self, room, plan):
        task = self.task
        now = self._scheduler_now()
        has_dorm = room.startswith("dormitory_")
        finish = now + self._arrangement_room_budget(room, plan)
        ready = base_ready_for_run_order(staffing_recognizer(self), now, config.conf)
        deadline = blocking_staffing_priority(
            task, self._arrangement_priority_tasks(), finish, now, has_dorm, ready
        )
        return deadline, finish

    def _can_correct_dorm_recovery(self, room, plan):
        # 最终名单已经到位。只判断能否再调床，不把已完成的房间重新排队。
        if not self._is_ordinary_facility_arrangement(self.task):
            return True
        deadline, _ = self._arrangement_priority_window(room, plan)
        if deadline is None:
            return True
        logger.info(
            "%s 已按最终阵容入住，跳过单回调整，优先执行%s",
            facility_label(room, self.op_data),
            deadline.type.display_value,
        )
        return False

    def _defer_arrangement_for_priority_task(self, room, plan):
        """下一房操作可能挤占关键任务时，保留原安排并让出调度。"""
        if getattr(self, "_product_batch_active", False):
            return False
        task = self.task
        if getattr(task, "workshop_restore", None) and not getattr(
            self, "_workshop_room_handoff", False
        ):
            self._protect_priority_tasks()
            return self.tasks[0] is not task
        if self._unstarted_fia_charge(task, plan):
            # 复读心情或改为直接进房后，重算充能和原班恢复的完整预算。
            # 尚未提交的充能让行后仍需复核目标，不能标成已开始执行。
            if self._arrangement_priority_tasks():
                self._protect_priority_tasks()
                return self.tasks[0] is not task or task.time > self._scheduler_now()
            return False
        if not self._can_defer_arrangement():
            return False
        deadline, finish = self._arrangement_priority_window(room, plan)
        if deadline is None:
            return False
        task.execution_retained = True
        if getattr(task, "emergency_takeover", False):
            task.emergency_priority_yield = (
                deadline,
                finish + timedelta(seconds=60 if room.startswith("dormitory_") else 15),
            )
        self._protect_priority_tasks()
        logger.info(
            "保留 %s 的剩余安排，先执行 %s（%s）",
            task.type.display_value,
            deadline.type.display_value,
            deadline.meta_data,
        )
        return True

    def _defer_overview_fallback(self, room, plan):
        if getattr(self, "_product_batch_active", False):
            return False
        return self._defer_arrangement_for_priority_task(room, plan) or (
            defer_dorm_before_priority_task(
                self.task,
                self.tasks,
                room,
                self._scheduler_now(),
                self.op_data,
                staffing_recognizer(self),
            )
        )

    def _can_refresh_idle_dorm_search(self):
        return (
            not getattr(self, "defer_backup_plan_until_mood_read", False)
        ) and getattr(self.task, "type", None) != TaskTypes.FIAMMETTA

    def _track_idle_dorm_shift(self, plan):
        """任务首次执行时记录成组下班者，延期重试沿用同一份名单。"""
        if (
            not self._can_refresh_idle_dorm_search()
            or self.task.type
            not in (
                TaskTypes.SHIFT_OFF,
                TaskTypes.EXHAUST_OFF,
                TaskTypes.SELF_CORRECTION,
                TaskTypes.RE_ORDER,
            )
            or hasattr(self.task, "idle_dorm_shift_groups")
        ):
            return
        groups = {}
        for room, names in plan.items():
            if not room.startswith("dorm"):
                continue
            for name in names:
                op = self.op_data.operators.get(name)
                if (
                    op is not None
                    and op.group
                    and op.is_high()
                    and not op.room.startswith("dorm")
                    and not op.workaholic
                    and not op.is_resting()
                ):
                    groups.setdefault(op.group, set()).add(name)
        self.task.idle_dorm_shift_groups = {
            group: names for group, names in groups.items() if len(names) >= 2
        }

    def _finish_idle_dorm_shift(self):
        if not self._can_refresh_idle_dorm_search():
            return
        groups = getattr(self.task, "idle_dorm_shift_groups", {})
        completed = [
            group
            for group, names in groups.items()
            if all(
                (op := self.op_data.operators.get(name)) is not None and op.is_resting()
                for name in names
            )
        ]
        if completed:
            self.op_data.refresh_idle_dorm_search(
                reason=f"成组下班已完成：{', '.join(completed)}",
                names={name for group in completed for name in groups[group]},
            )
            for group in completed:
                del groups[group]

    def _retain_run_order_restoration(self, *, failure=None):
        """保留实测原班，后续调度仅恢复驻员，不重复插拔。"""
        self.task.prepare_run_order_restoration()
        pending = getattr(self.task, "run_order_confirmation_pending", None)
        if pending and not pending["submitted"]:
            self.task.__dict__.pop("run_order_confirmation_pending", None)
            pending = None
        if pending and pending["exhausted"]:
            failure = str(RunOrderConfirmationUnresolved(pending["room"]))
        if failure is not None:
            self._retain_failed_task(
                self.task, failure, self.task.plan, dependency=bool(pending)
            )
        if not any(task is self.task for task in self.tasks):
            self.tasks.append(self.task)
        return False

    def _should_prepare_run_order_dorm(self, room):
        task = self.task
        conf = config.conf
        if task.adjusted:
            return True
        if conf.run_order_buffer_time <= 0:
            return False
        confirm_at = self._run_order_confirm_at()
        preparation = timedelta(
            minutes=estimate_dorm_minutes(room) + estimate_work_minutes(task.meta_data)
        )
        return self._scheduler_now() + preparation < confirm_at

    def _prepare_run_order_dorm_departures(self, plan):
        """跑单先替换宿舍中的换入者，避免连续跑单长期留下空床。"""
        task = self.task
        if (
            task.type != TaskTypes.RUN_ORDER
            or not task.meta_data
            or getattr(task, "run_order_restore_pending", False)
        ):
            return True
        targets = set(plan.get(task.meta_data, ())) & set(TRADE_ORDER_AGENTS)
        source_slots = {}
        for name in targets:
            op = self.op_data.operators.get(name)
            if op is not None and op.current_room.startswith("dorm"):
                positions = source_slots.setdefault(op.current_room, set())
                if op.current_index >= 0:
                    positions.add(op.current_index)
        pending = getattr(task, "run_order_dorm_slots", {})
        saved_plan = getattr(task, "run_order_dorm_plan", {})
        rooms = source_slots.keys() | pending.keys() | saved_plan.keys()
        if rooms:
            task.__dict__.pop("run_order_staffing_wait", None)
        for room in sorted(rooms):
            if (
                room not in pending
                and room not in saved_plan
                and not self._should_prepare_run_order_dorm(room)
            ):
                logger.info(
                    "本次跑单跳过%s补位，直接前往%s",
                    self.translate_room(room),
                    self.translate_room(task.meta_data),
                    extra={"log_room": room},
                )
                continue
            slots = pending.setdefault(room, set())
            slots.update(source_slots.get(room, ()))
            task.run_order_dorm_slots = pending
            try:
                self.enter_room(room)
                self.turn_on_room_detail(room)
                observed = self.get_agent_from_room(room, strict_observation=True)
                actual = [item["agent"] for item in observed]
                if len(actual) != len(self.op_data.plan[room]) or any(
                    not item.get("observed", True) for item in observed
                ):
                    raise RecognizeError("跑单前宿舍实际驻员未读完整")
                slots.update(
                    index for index, name in enumerate(actual) if name in targets
                )
                departing = [
                    index
                    for index in slots
                    if 0 <= index < len(actual) and actual[index] in targets | {""}
                ]
                if not departing and room not in saved_plan:
                    pending.pop(room)
                    self.back()
                    self._wait_for_room_exit()
                    continue
                if room not in saved_plan:
                    row = actual.copy()
                    for index in departing:
                        row[index] = "Free"
                    saved_plan[room] = row
                row = saved_plan[room]
                task.run_order_dorm_plan = saved_plan
                task.execution_retained = True
                dorm_plan = {room: row}
                logger.info("跑单前先补位 %s 的宿舍床位", room)
                result = self.agent_arrange_room({}, room, dorm_plan, skip_enter=True)
                if result is False or result is None:
                    return False
                self.enter_room(room)
                observed = self.get_agent_from_room(
                    room, strict_observation=True, expected_agents=row
                )
                current = [item["agent"] for item in observed]
                if len(current) != len(row) or any(
                    not item.get("observed", True) for item in observed
                ):
                    raise RecognizeError("跑单前宿舍最终驻员未核实")
                if any(
                    name != "Current"
                    and (
                        not current[index] if name == "Free" else current[index] != name
                    )
                    for index, name in enumerate(row)
                ):
                    raise AgentSelectionNotReady("跑单前宿舍完整恢复阵容未确认")
                if any(
                    index >= len(current) or current[index] in targets | {""}
                    for index in departing
                ):
                    raise AgentSelectionNotReady("跑单前未确认宿舍床位已由其他干员补齐")
                self.back(0.5)
                self._wait_for_room_exit()
                pending.pop(room)
                saved_plan.pop(room)
            except (
                MowerExit,
                DeviceRecoveryError,
                SharedADBError,
                RoomArrangementDeferred,
            ):
                raise
            except Exception as exc:
                raise RoomArrangementDeferred(room, exc) from exc
        task.__dict__.pop("run_order_dorm_slots", None)
        task.__dict__.pop("run_order_dorm_plan", None)
        return True

    def _log_facility_idle_results(self, observations):
        if any(
            (actual := self.op_data.get_current_operator(room, index)) is None
            or actual.name != name
            for (room, index), name in getattr(
                self.task, "group_shift_expected", {}
            ).items()
        ):
            return
        destinations = set()
        for _, evidence in observations.values():
            final = evidence.get("after", evidence["targets"])
            if final is None or any(name in ("Current", "Free", "_") for name in final):
                return
            if "after" not in evidence and "" in final:
                return
            destinations.update(final)
        for room, (attempt, evidence) in observations.items():
            before, after = evidence.get("before", ()), evidence.get("after")
            if after is None or len(before) != len(after):
                continue
            agents = [
                name
                for name, replacement in zip(before, after)
                if name
                and replacement
                and name not in destinations
                and before.count(name) == 1
                and (operator := self.op_data.operators.get(name)) is not None
                and (operator.current_room, operator.current_index) == ("", -1)
            ]
            if not agents:
                continue
            names = "、".join(f"[[operator:{name}]]" for name in agents)
            logger.info(
                f"已确认 {names} 转为空闲",
                extra={
                    "log_room": room,
                    "log_agents": agents,
                    "log_event": {
                        "type": "facility-idle",
                        "id": attempt,
                        "room": room,
                        "agents": agents,
                    },
                    "log_parent": {
                        "type": "facility-arrangement",
                        "id": attempt,
                        "room": room,
                    },
                },
            )

    @with_run_order_network
    @staffing_batch
    def agent_arrange(self, plan: tp.BasePlan, get_time=False):
        self._profession_search_pages = {}
        if self._unstarted_fia_charge(self.task, plan):
            self._refresh_fia_candidate_moods([self.task.meta_data])
            # 等待执行期间，其他干员的推算心情也可能跨过副表阈值。
            if self._initial_fia_uses_backup(self.task):
                targets, room = self._initial_fia_plan()
                if (
                    room not in plan
                    or not targets
                    or self.op_data.select_fiammetta_target(targets)
                    != self.task.meta_data
                ):
                    logger.info("换人前复核发现充能目标或宿舍已变，跳过本次充能")
                    return True
            if self._fia_targets_all_full([self.task.meta_data]):
                logger.info("菲亚充能目标已满心情，跳过尚未开始的充能")
                return True
        restoring_order = getattr(self.task, "run_order_restore_pending", False)
        if restoring_order:
            self.task.prepare_run_order_restoration()
            plan = self.task.plan
        if id(self.task) in blocked_run_order_ids(self.tasks, self.op_data):
            return False
        if (
            self.task.type == TaskTypes.RUN_ORDER
            and getattr(self.task, "run_order_collect_only", False)
            and not restoring_order
        ):
            room = self.task.meta_data
            self.enter_room(room)
            self._read_room_mood(room, force_mood=True, strict_observation=True)
            if (
                not self.op_data.run_order_paused
                and self.op_data.is_order_collection_room(room)
            ):
                self._wait_drone_interface(
                    interval=1,
                    accelerate_template="bill_accelerate",
                    page_template="order_label",
                )
                self.accept_order()
            self.scene_graph_navigation(Scene.INFRA_MAIN)
            plan.clear()
            return True
        if self._emergency_frozen() and not self._allow_emergency_arrangement(
            plan, restoring_order
        ):
            return False
        self._protect_batch_sources(plan)
        self._prepare_group_shift_execution_targets(self.task)
        logger.info("基建：排班")
        plan = self._prepare_batch_dorms(plan)
        if plan is None:
            return False
        if not self._prepare_run_order_dorm_departures(plan):
            return False
        return self._arrange_rooms(plan, get_time, restoring_order)

    def _allow_emergency_arrangement(self, plan, restoring_order):
        """救急时核实原班能否恢复，并在临时换人前记下当前驻员。"""
        if (
            self.task.type == TaskTypes.RUN_ORDER
            and hasattr(self.task, "emergency_original_roster")
            and not self._emergency_compensation_available(plan)
        ):
            self._retain_failed_task(
                self.task,
                "跑单原班恢复等待其他工作站释放原驻员",
                plan,
                dependency=True,
            )
            return False
        if self.task.type in (TaskTypes.RUN_ORDER, TaskTypes.FIAMMETTA):
            if not restoring_order and not hasattr(
                self.task, "emergency_original_roster"
            ):
                self.task.emergency_original_roster = {
                    room: self.op_data.get_current_room(room, True) for room in plan
                }
        elif (
            not getattr(self.task, "emergency_staffing", False)
            and any(not room.startswith("dorm") for room in plan)
            and not (
                self.task.type == TaskTypes.SELF_CORRECTION
                and getattr(self.task, "exhaust_support", False)
                and self._coordination_commit_started(self.task)
                and plan == self.task.plan
            )
            and self.task.type
            not in (
                TaskTypes.WORKSHOP,
                TaskTypes.SKILL_UPGRADE,
                TaskTypes.SWAP_SUPPORT,
            )
        ):
            raise RuntimeError("救急期间暂停普通工作站换班")
        return True

    def _protect_batch_sources(self, plan):
        """结合已失败的房间和训练室实测结果，过滤本轮不能调走的干员。"""
        held = (
            self._blocked_arrangement_rooms(self.task)
            if plan is self.task.plan
            and getattr(self.task, "arrangement_failures", None)
            else set()
        )
        if getattr(self.task, "product_switched_before_arrangement", False):
            # 产物核对可能停在设施列表，先回地图再核实训练岗位或打开总览。
            self.back_to_infrastructure()
        self._suppress_dispatchable_arrangement(self.task, plan)
        # 救急到训练室时会核实两岗，其他设施想调走其驻员仍须先检查源岗位。
        rescue = getattr(self.task, "emergency_staffing", False)
        keep_training = (
            "train" in plan
            and self._arrangement_overview() is not None
            and (
                rescue
                or config.conf.mastery_enabled
                and training_roster_matches(
                    self, plan["train"], idle_training_roster(self)
                )
            )
        )
        if any(
            name in self.op_data.operators
            and self.op_data.operators[name].current_room == "train"
            for room, row in plan.items()
            if room not in held and not (room == "train" and keep_training)
            for name in row
        ) and (rescue or config.conf.mastery_enabled):
            # 先核实源岗位，不能通过其他房间的换人间接打断训练。
            from arknights_mower.solvers.mastery_reader import (
                RoomState,
                read_room_state,
            )

            session = self._arrangement_overview() if rescue else None
            try:
                room_state, _ = session.rescue_training() if session else (None, None)
                if room_state is None:
                    room_state = read_room_state(self)
            except (MowerExit, DeviceRecoveryError):
                raise
            except Exception as e:
                logger.warning(f"换人前训练室状态读取失败: {e}")
                room_state = None
            self.train_room_state = room_state or RoomState(read_failed=True)
            if rescue:
                # 先记下需复查的目标，再让专精保护过滤本轮换班。
                self._emergency_protect_training(plan, room_state)
                self._emergency_protect_training(
                    self.emergency_state.setdefault("staffing_plan", {}), room_state
                )
            if config.conf.mastery_enabled:
                self._suppress_dispatchable_arrangement(self.task, plan)
            for room in plan.keys() - held:
                if all(name == "Current" for name in plan[room]):
                    del plan[room]
            if not active_overview(self, "train"):
                self.back_to_infrastructure()

    def _prepare_batch_dorms(self, plan):
        """重算宿舍目标。返回空计划时继续收尾，返回 None 时让出本轮调度。"""
        if (
            self.task.type in (TaskTypes.NOT_SPECIFIC, TaskTypes.FILL_DORM)
            and hasattr(self.task, "dorm_fill_plan")
            and not self.task.retains_execution
            and not has_pending_roommate_readback(self.task)
            and not getattr(self.task, "emergency_dorm", False)
            and not any(
                getattr(self.task, attribute, False)
                for attribute in (
                    "arrangement_retry_room",
                    "dorm_recovery_restore",
                    "product_shift_locked",
                    "backup_shift_active",
                    "strict_mood_limit",
                )
            )
            and not self._emergency_frozen()
        ):
            # 复核排队期间的身份、心情和预约变化，沿用原任务及其时间。
            pending = [task for task in self.tasks if task is not self.task]
            projected = self.op_data.project_arrangements([{}])
            _, _, reserved_names, reserved_slots = self._dorm_recovery_reservations(
                pending, op_data=projected, current_task=self.task
            )
            updated = plan_dorm_fill(
                projected,
                pending,
                reserved_names=reserved_names,
                reserved_slots=reserved_slots,
            )
            self.task.plan.clear()
            self.task.plan.update(updated.plan if updated is not None else {})
            if updated is not None:
                self.task.type = updated.type
            for attribute in (
                "dorm_fill_plan",
                "dorm_mood_residents",
                "dorm_selection_fillers",
                "simple_dorm_fill",
            ):
                if hasattr(updated, attribute):
                    setattr(self.task, attribute, getattr(updated, attribute))
                elif hasattr(self.task, attribute):
                    delattr(self.task, attribute)
            if updated is not None:
                self._protect_priority_tasks()
                if (
                    self.task.time > self._scheduler_now()
                    or not self.tasks
                    or self.tasks[0] is not self.task
                ):
                    return None
            for dorm_room, names in self.task.plan.items():
                if dorm_room.startswith("dorm"):
                    for name in names:
                        if name in self.op_data.operators:
                            self.op_data.operators[name].dorm_mood_fallback = (
                                dorm_room
                                if projected.operators[name].dorm_mood_fallback
                                else ""
                            )
            plan = self.task.plan
        self._track_idle_dorm_shift(plan)
        if self.task.type == TaskTypes.FILL_DORM and not getattr(
            self.task, "emergency_dorm", False
        ):
            simplify_dorm_fill(self.task, self.tasks, op_data=self.op_data)
            if getattr(self.task, "simple_dorm_fill", False):
                if (
                    self.task.plan
                    and not getattr(self, "_product_batch_active", False)
                    and defer_dorm_before_priority_task(
                        self.task,
                        self.tasks,
                        next(iter(self.task.plan)),
                        self._scheduler_now(),
                        self.op_data,
                        staffing_recognizer(self),
                    )
                ):
                    return None
                # 任务等待期间床位可能已变化；简化补位只碰现在仍为空的床。
                vacancies = vacant_dorm_slots(self.op_data)
                remaining = {}
                for room, names in self.task.plan.items():
                    for index, name in enumerate(names):
                        if name == "Current" or (room, index) not in vacancies:
                            continue
                        op = self.op_data.operators.get(name)
                        if op is not None and op.current_room:
                            name = "Free"
                        remaining.setdefault(room, ["Current"] * len(names))[index] = (
                            name
                        )
                self.task.plan.clear()
                self.task.plan.update(remaining)
            plan = self.task.plan
        if self.task.type != TaskTypes.FIAMMETTA and not self._emergency_frozen():
            for dorm_room in list(plan):
                if dorm_room.startswith("dorm"):
                    self._resolve_dorm_arrangement(plan, dorm_room)
            self._allocate_release_batch(plan)
        return plan

    def _batch_room_order(self, plan):
        return partial(
            _arrangement_room_order,
            plan,
            self.op_data,
            prefer_visible=(
                plan is self.task.plan
                and self.task.type
                in (
                    TaskTypes.SHIFT_ON,
                    TaskTypes.SHIFT_OFF,
                    TaskTypes.SELF_CORRECTION,
                    TaskTypes.NOT_SPECIFIC,
                )
                and not self.task.retains_execution
                and not getattr(self.task, "strict_mood_limit", False)
                and not getattr(self.task, "arrangement_retry_room", None)
                and not getattr(self.task, "dorm_recovery_restore", [])
                and not getattr(self.task, "product_shift_locked", False)
                and not getattr(self.task, "exhaust_support", False)
                and not getattr(self, "_product_batch_active", False)
                and not getattr(self.task, "emergency_staffing", False)
                and not self._emergency_active()
            ),
            shift_off=self.task.type == TaskTypes.SHIFT_OFF
            and getattr(self.task, "ordinary_coordination", False)
            and not getattr(self.task, "mood_physical_started", False),
            allow_open_end=(
                not getattr(self.op_data, "run_order_rooms", True)
                and getattr(self, "_workshop_room_handoff", False) is not True
            ),
        )

    def _arrange_rooms(self, plan, get_time, restoring_order):
        overview = self._arrangement_overview()
        room_order = self._batch_room_order(plan)
        # 救急跑单失败沿用换入意图；普通跑单由实测原班补偿接续。
        original_plan = (
            copy.deepcopy(plan)
            if self.task.type == TaskTypes.RUN_ORDER and self._emergency_frozen()
            else None
        )
        new_plan = {}
        facility_observations = {}
        room_args = (
            {"facility_observations": facility_observations}
            if plan is self.task.plan
            and self._is_ordinary_facility_arrangement(self.task)
            and not self._emergency_frozen()
            else {}
        )
        from arknights_mower.solvers.mastery_support_runtime import (
            central_training_occupants,
            refresh_after_central_change,
        )

        central_before = central_training_occupants(self)
        blocked = (
            self._blocked_arrangement_rooms(self.task)
            if plan is self.task.plan
            and getattr(self.task, "arrangement_failures", None)
            else set()
        )

        def switch_to_direct_entry():
            room_args["overview_route"] = "direct"
            direct_rooms = [r for r in room_order() if r not in blocked]
            self.op_data.overview_rooms.difference_update(direct_rooms)
            return direct_rooms

        rooms = [r for r in room_order(overview=overview) if r not in blocked]
        if overview is not None and len(rooms) > 1:
            # 重试房必须进房核对，首次判断跑单让行前就能确定走地图。
            if _requires_direct_retry(self.task, rooms[0]):
                rooms = switch_to_direct_entry()
            else:
                room_args["overview_route"] = "first"
        pending_rooms = deque(rooms)
        dorm_page = None
        share_page = (
            "facility_observations" in room_args
            and sum(room.startswith("dorm") for room in rooms) > 1
        )
        while pending_rooms:
            room = pending_rooms.popleft()
            if room in blocked:
                continue
            if not new_plan and self._defer_arrangement_for_priority_task(room, plan):
                self._finish_idle_dorm_shift()
                refresh_after_central_change(self, central_before)
                return False
            if (
                not new_plan
                and not getattr(self, "_product_batch_active", False)
                and defer_dorm_before_priority_task(
                    self.task,
                    self.tasks,
                    room,
                    self._scheduler_now(),
                    self.op_data,
                    staffing_recognizer(self),
                )
            ):
                return False
            release_row = (
                plan[room].copy()
                if getattr(self.task, "emergency_recovery_release", False)
                else None
            )
            try:
                if share_page and room.startswith("dorm"):
                    self._dorm_fill_page = dorm_page
                dorm_page = None
                new_plan = self.agent_arrange_room(
                    new_plan, room, plan, get_time=get_time, **room_args
                )
                dorm_page = getattr(self, "_dorm_fill_page", None)
            except OverviewEntryUnavailable:
                rooms = switch_to_direct_entry()
                pending_rooms = deque(rooms)
                continue
            except RescueReleasePaddingUnavailable as error:
                plan[room] = release_row
                self._retain_failed_task(
                    self.task,
                    str(error),
                    [room],
                    dependency=True,
                    arrangement_room=room,
                )
                blocked = self._blocked_arrangement_rooms(self.task)
                self.back_to_infrastructure()
                continue
            except BaseException as e:
                self._handle_run_order_interruption(e, restoring_order)
                raise
            finally:
                self.__dict__.pop("_dorm_fill_page", None)
                if room_args.get("overview_route") == "first":
                    room_args.pop("overview_route")
            if new_plan is False or new_plan is None:
                self._finish_idle_dorm_shift()
                refresh_after_central_change(self, central_before)
                if getattr(self.task, "run_order_restore_pending", False):
                    return self._retain_run_order_restoration(
                        failure="跑单原班恢复未完成" if restoring_order else None
                    )
                return False
        if new_plan and self.task.type == TaskTypes.FIAMMETTA and self.task.meta_data:
            # 充能已腾空工作位，原班恢复沿用本次准入和总览会话。
            self.task.plan = new_plan
            self.task.meta_data = ""
            self.task.execution_retained = True
            if hasattr(self.task, "emergency_original_roster"):
                self.task.emergency_original_roster = copy.deepcopy(new_plan)
            if save_current_state() is False:
                logger.warning("充能后未能保存原班名单，继续恢复原班")
            result = self.agent_arrange(new_plan, get_time=get_time)
            if (
                result is False
                or self.task.plan
                or getattr(self.task, "initial_fia", False)
            ):
                self.skip()
            else:
                self._skip_routine_todos(skip_planning=True)
            return result
        if plan is self.task.plan and getattr(self.task, "arrangement_failures", None):
            self._resume_arrangement_rooms(self.task)
            if plan:
                self._finish_idle_dorm_shift()
                refresh_after_central_change(self, central_before)
                return False
        if (
            rooms
            and not new_plan
            and self.task.type not in (TaskTypes.RUN_ORDER, TaskTypes.FIAMMETTA)
            and getattr(self, "_workshop_room_handoff", False) is not True
        ):
            self._read_arrangement_order_times(room)
        self._finish_idle_dorm_shift()
        if restoring_order:
            self._finish_run_order_restoration()
        if (
            rooms
            and room != "train"
            and self.task.type == TaskTypes.RUN_ORDER
            and (
                len(new_plan) == 1
                or not restoring_order
                and len(rooms) == 1
                and self.task.meta_data == room
            )
        ):
            result = self._run_order_after_staffing(
                room, plan, new_plan, original_plan, restoring_order
            )
            if result is not None:
                return result
        elif self.task.type == TaskTypes.FIAMMETTA:
            self._queue_fia_return()
        refresh_after_central_change(self, central_before)
        if (
            facility_observations
            and not plan
            and not self.task.plan
            and set(facility_observations) == set(rooms)
        ):
            self._log_facility_idle_results(facility_observations)

    def _handle_run_order_interruption(self, error, restoring_order):
        if getattr(self.task, "run_order_restore_pending", False):
            self._retain_run_order_restoration(
                failure=(
                    str(error)
                    if restoring_order
                    and isinstance(error, Exception)
                    and not isinstance(
                        error, (MowerExit, DeviceRecoveryError, SharedADBError)
                    )
                    else None
                )
            )

    def _finish_run_order_restoration(self):
        del self.task.run_order_original_roster
        del self.task.run_order_restore_pending
        finish_run_order_network(self.task, getattr(self, "recog", None))
        if getattr(self.task, "maintenance_replacement_run", False):
            self.maintenance_entry_pending = True

    def _collect_staffed_order(self, room, original_plan):
        """换人确认后收单，返回本次是否错过订单。"""
        missed_order = False
        if config.conf.run_order_buffer_time <= 0 or self.task.adjusted:
            if self.task.adjusted:
                logger.info("检测到跑单已调整，强制使用无人机跑单")
            logger.info("开始插拔")
            try:
                self.drone(room, not_customize=True)
            except Exception:
                if original_plan is not None:
                    self.task.plan = original_plan
                raise
        else:
            # 葛朗台跑单模式
            # agent_arrange_room 已完成换人并读屏校验进驻结果；
            # 此时才进入订单页读倒计时，避免换人前往返进入房间。
            wait_time = self.get_order_remaining_time()
            logger.debug(f"订单剩余时间 {wait_time} 秒")
            window_end = run_order_entry_seconds(
                self.task, config.conf
            ) + run_order_network_allowance(self.task)
            if 0 < wait_time < window_end:
                logger.info(f"停止{wait_time}秒等待订单完成")
                self._wait_for_run_order_completion(room, wait_time)
            else:
                self._report_missed_order(room, wait_time)
                missed_order = True
            if self.accept_order(verify=True) is False and not missed_order:
                self._report_missed_order(room, None)
                missed_order = True
            if self.drone_room is None or (
                self.drone_room == room and room in self.op_data.run_order_rooms
            ):
                drone_count = self.digit_reader.get_drone(self.recog.gray)
                logger.info(f"当前无人机数量为：{drone_count}")
                if drone_count >= self.drone_count_limit:
                    self.drone(
                        room,
                        not_return=True,
                        not_customize=True,
                        skip_enter=True,
                    )
            self._reach_run_order_trade_page(room, order_list=False)
        return missed_order

    def _run_order_after_staffing(
        self, room, plan, new_plan, original_plan, restoring_order
    ):
        """收单后恢复原班或排入恢复任务。没有提前结束时继续处理整批换人的收尾。"""
        try:
            missed_order = self._collect_staffed_order(room, original_plan)
            if not new_plan:
                del plan[room]
                if getattr(self.task, "maintenance_replacement_run", False):
                    self.maintenance_entry_pending = True
                if missed_order:
                    raise RunOrderMissed(room)
                return True
            # 防止由于意外导致的死循环
            run_order_room = next(iter(new_plan))
            if getattr(self.task, "run_order_restore_pending", False):
                new_plan = copy.deepcopy(self.task.run_order_original_roster)
                if config.conf.run_order_buffer_time <= 0:
                    return self._retain_run_order_restoration()
            elif self._emergency_frozen() and hasattr(
                self.task, "emergency_original_roster"
            ):
                new_plan = copy.deepcopy(self.task.emergency_original_roster)
            if config.conf.run_order_buffer_time > 0 and (
                not self._emergency_frozen()
                or self._emergency_compensation_available(new_plan)
            ):
                restoring_order = getattr(self.task, "run_order_restore_pending", False)
                restored = self.agent_arrange_room(
                    {}, run_order_room, new_plan, skip_enter=True
                )
                if getattr(self.task, "run_order_restore_pending", False):
                    if restored is False or restored is None:
                        return self._retain_run_order_restoration(
                            failure="跑单原班恢复未完成"
                        )
                    self._finish_run_order_restoration()
            else:
                restore_task = SchedulerTask(
                    time=self.tasks[0].time,
                    task_plan=new_plan,
                    task_type=TaskTypes.RUN_ORDER,
                )
                if self._emergency_frozen():
                    restore_task.emergency_original_roster = copy.deepcopy(
                        self.task.emergency_original_roster
                    )
                if getattr(self.task, "maintenance_advance_before_backup", False):
                    restore_task.maintenance_advance_before_backup = True
                if getattr(self.task, "maintenance_replacement_run", False):
                    restore_task.maintenance_replacement_run = True
                if hasattr(self.task, "maintenance_start"):
                    restore_task.maintenance_start = self.task.maintenance_start
                self.tasks.append(restore_task)
                self.skip()
            if missed_order:
                raise RunOrderMissed(room)
        except BaseException as e:
            self._handle_run_order_interruption(e, restoring_order)
            raise
