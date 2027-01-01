from datetime import timedelta

from arknights_mower.data import agent_list
from arknights_mower.solvers.base_scheduler.arrangement import (
    GroupShiftBlocked,
    MoodArrangementChanged,
    ProductSwitchDeferred,
    ProductSwitchFailed,
    ProductSwitchPriorityDeferred,
    RoomArrangementDeferred,
    RunOrderMissed,
)
from arknights_mower.solvers.base_scheduler.order_planning import (
    ORDER_PAGE_ENTRY_FAILURE,
    OrderReturnUnresolved,
)
from arknights_mower.solvers.base_scheduler.staffing_confirmation import (
    RunOrderConfirmationUnresolved,
)
from arknights_mower.solvers.clue_credit import FriendClueReceiptIncomplete
from arknights_mower.solvers.emergency import RESUME_META
from arknights_mower.solvers.record import save_exception
from arknights_mower.solvers.shop import CreditShopIncomplete
from arknights_mower.utils import config
from arknights_mower.utils.calculated_mood import finish_mood_calculation
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.device.adb_client.server import SharedADBError
from arknights_mower.utils.device.recovery import DeviceRecoveryError
from arknights_mower.utils.dorm_candidates import unstarted_product_wait
from arknights_mower.utils.log import logger
from arknights_mower.utils.mastery_support_types import TrainingObservationError
from arknights_mower.utils.operation_timing import estimate_work_minutes
from arknights_mower.utils.recognize import RecognizeError
from arknights_mower.utils.replacement_check import run_replacement_check
from arknights_mower.utils.scheduler_task import (
    MANUAL_TASK_TYPES,
    TaskTypes,
    blocked_run_order_ids,
    resolve_mastery_backup_tasks,
)


class InfraDispatchMixin:
    """执行已选中的基建任务，处理让行、局部失败和完成后的调度。"""

    def _admit_infra_task(self) -> bool:
        """执行前重新核对优先级和时间。让行时仅结束本轮派发。"""
        if getattr(self.task, "run_order_restore_pending", False):
            self.task.prepare_run_order_restoration()
        # Navigation/reconnection may have consumed the margin since run().
        # Recheck at a safe boundary, before any staff arrangement has started.
        self._protect_priority_tasks()
        blocked_orders = blocked_run_order_ids(
            self.tasks, getattr(self, "op_data", None)
        )
        from arknights_mower.utils.group_recovery import mood_limit_release_yields

        if (
            self.task.time > self._scheduler_now()
            or id(self.task) in blocked_orders
            or not any(task is self.task for task in self.tasks)
            or (
                self.tasks
                and self.tasks[0] is not self.task
                and not mood_limit_release_yields(
                    self.op_data, self.tasks[0], self.task
                )
                and (
                    getattr(self.tasks[0], "emergency_takeover", False)
                    or getattr(self.tasks[0], "strict_mood_limit", False)
                    or getattr(self.tasks[0], "initial_fia", False)
                    or (
                        self.tasks[0].type == TaskTypes.RUN_ORDER
                        and id(self.tasks[0]) not in blocked_orders
                        or config.conf.mastery_enabled
                        and self.tasks[0].type == TaskTypes.SWAP_SUPPORT
                    )
                )
                and (
                    self.task.retains_execution
                    or self.tasks[0].time <= self._scheduler_now()
                )
            )
        ):
            self.task = None
            self.skip()
            return False
        if (
            self.task.type in (TaskTypes.CLUE_PARTY, TaskTypes.CLUE)
            and getattr(self.task, "credit_shop_continuation", None) is None
            and (resume_time := self._clue_flow_resume_time()) is not None
        ):
            # 执行前再次检查，覆盖旧存档及被其他任务拖延的线索任务。
            self.task.time = resume_time
            logger.info(
                "临近 04:00 刷新，线索任务延后至 %s",
                resume_time,
                extra={"log_group": "clue"},
            )
            self.task = None
            self.skip()
            return False
        if not self._emergency_frozen() and not getattr(
            self.task, "initial_fia", False
        ):
            from arknights_mower.utils.group_recovery import mood_limit_group_return

            returning = mood_limit_group_return(self.op_data, self.task, self.tasks)
            if returning is not None:
                self.task = returning
        # 进基建后可能因初始化或纠错重新选中到期跑单。
        self._check_run_order_dispatch()
        return True

    def _dispatch_infra_task(self):
        """派发当前任务，按执行结果清理队列或保留未完成的工作。"""
        if not self._admit_infra_task():
            return True
        product_tasks = []
        remove_current_task = True
        arrangement_deferred = False
        completed_task = None
        inserting_order = self.task.type == TaskTypes.RUN_ORDER and bool(
            self.task.meta_data
        )
        try:
            departure_ready = self._prepare_ordinary_departure(self.task)
            finish_mood_calculation()
            if not departure_ready:
                # 副表或心情变化已取消普通下班需求，重新规划尚未开始的整批安排。
                self.planned = False
            elif getattr(self.task, "replacement_check", None):
                remove_current_task = run_replacement_check(self, self.task)
                self.skip(["todo_task", "collect_notification"])
            elif self.task.meta_data == RESUME_META or (
                getattr(self.task, "emergency_recovery_release", False)
                and not getattr(self.task, "emergency_staffing", False)
            ):
                if self._emergency_active():
                    self._emergency_tick()
            elif self.task.type == TaskTypes.SKILL_UPGRADE:
                from arknights_mower.solvers.mastery import run_mastery_task

                self._run_mastery_with_recovery(run_mastery_task)
                from arknights_mower.utils.workshop_automation import (
                    restore_if_no_plans,
                )

                restore_if_no_plans()
            elif self.task.type == TaskTypes.SWAP_SUPPORT:
                from arknights_mower.solvers.mastery import run_swap_support

                self._run_mastery_with_recovery(run_swap_support)
            elif self.task.type == TaskTypes.FURNITURE:
                self._dispatch_furniture()
            elif self.task.type == TaskTypes.SWITCH_PRODUCT:
                product_tasks = self._due_product_switches()
                self.switch_base_products(product_tasks)
                # 批量切换自行移除已完成任务；失败目标保留原任务。
                remove_current_task = False
            elif (
                self.task.plan
                or getattr(self.task, "group_shift_transitions", {})
                or getattr(self.task, "group_shift_expected", {})
            ):
                get_time = self._needs_dorm_time()
                if self._return_home_before_run_order():
                    return
                if self.task.type in (
                    TaskTypes.SHIFT_OFF,
                    TaskTypes.SHIFT_ON,
                    TaskTypes.EXHAUST_OFF,
                    TaskTypes.RE_ORDER,
                    TaskTypes.SELF_CORRECTION,
                ):
                    if not self._prepare_infra_shift():
                        return True
                    get_time |= getattr(self.task, "backup_shift_active", False)
                    get_time |= any(room.startswith("dorm") for room in self.task.plan)
                arrangement_deferred = not self._finish_infra_arrangement(get_time)
                if arrangement_deferred:
                    # 已处理的工作房间从原任务移除；副表覆盖的宿舍也会从
                    # 原任务移除。仅在还有未覆盖的宿舍时保留原任务续行。
                    remove_current_task = not self.task.plan
                    self.skip()
            else:
                remove_current_task = self._dispatch_without_plan()
            if getattr(self.task, "execution_failure", None):
                remove_current_task = False
            if remove_current_task:
                completed_task = self.task
                self._remove_completed_infra_task(completed_task)
                if completed_task.type == TaskTypes.WORKSHOP:
                    self._save_workshop_state()
            if (
                not arrangement_deferred
                and self.tasks
                and self.tasks[0].type in [TaskTypes.SHIFT_ON]
            ):
                self.backup_plan_solver()
        except RunOrderMissed as e:
            # 漏单结束本次插拔；新订单使用正常读单流程，不保留失效时间。
            self.tasks[:] = [task for task in self.tasks if task is not self.task]
            self._queue_order_refresh(e.room)
            self.skip()
            self.back_to_infrastructure()
        except OrderReturnUnresolved:
            self.skip()
        except RunOrderConfirmationUnresolved as e:
            self._retain_run_order_restoration(failure=str(e))
            self.skip()
            self.back_to_infrastructure()
        except TrainingObservationError as e:
            self.task.mastery_observation_pending = True
            self._retain_failed_task(self.task, str(e), ["train"])
            self.skip()
            self.back_to_infrastructure()
        except MoodArrangementChanged:
            self.tasks[:] = [task for task in self.tasks if task is not self.task]
            self.planned = False
            self._refresh_deferred_product_reservations()
            self.back_to_infrastructure()
        except RoomArrangementDeferred as e:
            self._handle_room_deferral(e, inserting_order)
        except ProductSwitchFailed as e:
            self._handle_product_failure(e)
        except GroupShiftBlocked as e:
            self._handle_blocked_group_shift(e)
        except ProductSwitchPriorityDeferred as e:
            for task in product_tasks or [self.task]:
                task.execution_retained = True
            self._protect_priority_tasks()
            logger.info(str(e))
            self.skip()
        except ProductSwitchDeferred as e:
            self._handle_product_deferral(e, product_tasks)
        except CreditShopIncomplete as e:
            self._retain_credit_shop_failure(self.task, e)
            self.skip()
        except FriendClueReceiptIncomplete as e:
            self._retain_clue_receipt_failure(self.task, e)
            self.skip()
        except (MowerExit, DeviceRecoveryError, SharedADBError) as error:
            self._fail_rescue_staffing_log(self.task, str(error))
            raise
        except Exception as e:
            save_exception(e)
            logger.exception(e)
            if (
                type(e) is ConnectionAbortedError
                or type(e) is AttributeError
                or type(e) is ConnectionError
            ):
                raise e
            else:
                self._handle_dispatch_failure(e, product_tasks, inserting_order)
        finally:
            self._product_batch_active = False
            self._prune_rescue_staffing_logs()
        return self._finish_infra_dispatch(completed_task, arrangement_deferred)

    def _dispatch_furniture(self):
        from arknights_mower.solvers.furniture import FurnitureDismantler
        from arknights_mower.utils.furniture_task import (
            FurnitureNavigationError,
        )

        try:
            FurnitureDismantler(self).run()
        except (MowerExit, FurnitureNavigationError, ConnectionError):
            raise
        except Exception:
            # 保护失败、识别异常及提交结果不明都只执行一次。
            # 先移除再交给通用异常记录，避免下一轮重跑同一任务。
            self.tasks[:] = [t for t in self.tasks if t is not self.task]
            raise

    def _due_product_switches(self):
        batch_cutoff = self._scheduler_now()
        return [
            task
            for task in self.tasks
            if task.type == TaskTypes.SWITCH_PRODUCT
            and task.time <= batch_cutoff
            and not getattr(task, "execution_failure", None)
        ]

    def _needs_dorm_time(self) -> bool:
        """纠偏、迁移和补床可能改变单回目标，完成后需要实读床位时间。"""
        return TaskTypes.SHIFT_OFF == self.task.type or (
            self.task.type in (TaskTypes.SELF_CORRECTION, TaskTypes.RE_ORDER)
            or (
                self.task.type in (TaskTypes.NOT_SPECIFIC, TaskTypes.FILL_DORM)
                and any(room.startswith("dorm") for room in self.task.plan)
            )
        )

    def _return_home_before_run_order(self) -> bool:
        """时间允许时回首页保持登录，本轮不移除任务，重入后继续跑单。"""
        if (
            config.conf.run_order_grandet_mode.back_to_index
            and TaskTypes.RUN_ORDER == self.task.type
            and self.task.meta_data
            and not self.refresh_connecting
            and config.conf.run_order_buffer_time > 0
            # 首页往返之外，还要在确认时刻前完成进站、校时和选人。
            and self._scheduler_now()
            + timedelta(
                seconds=45,
                minutes=estimate_work_minutes(self.task.meta_data),
            )
            < self._run_order_confirm_at()
        ):
            logger.info("跑单前返回主界面以保持登录状态")
            self.back_to_index()
            self.refresh_connecting = True
            return True
        self.refresh_connecting = False
        return False

    def _recheck_preferred_replacement(self) -> bool:
        if (
            getattr(self.task, "preferred_replacement_restore", False)
            and not self.task.retains_execution
            and not any(
                getattr(self.task, flag, False)
                for flag in (
                    "mood_physical_started",
                    "backup_shift_active",
                    "group_shift_expected",
                    "product_shift_locked",
                )
            )
        ):
            from arknights_mower.utils.replacement_coordination import (
                coordination_reservations,
                preferred_replacement_restore,
                replacement_dependencies,
            )

            protected, slots = coordination_reservations(
                self.op_data, self.tasks, self.task
            )
            protected.update(self._protected_facility_names(include_configured=False))
            for pending in self.tasks:
                if (
                    pending is not self.task
                    and pending.type == TaskTypes.EXHAUST_OFF
                    and pending.time <= self._scheduler_now()
                ):
                    protected.update(
                        replacement_dependencies(
                            self.op_data, pending.meta_data.split(",")
                        )
                    )
            self.task.plan = preferred_replacement_restore(
                self.op_data, self._mastery_busy, protected, slots
            )
            if not self.task.plan:
                self.tasks[:] = [t for t in self.tasks if t is not self.task]
                self.skip()
                return False
        return True

    def _prepare_infra_shift(self) -> bool:
        """复核替班、整组交接和产物依赖。返回 False 时本轮不能开始换人。"""
        if not self._recheck_preferred_replacement():
            return False
        if unstarted_product_wait(self.task):
            # 依赖解除后重新复核整条准备流程；尚未派发时仍保留清理保护。
            self.task.execution_retained = False
            self.task.__dict__.pop("product_shift_waiting", None)
        self._refresh_coordination_support(self.task)
        self._prepare_correction_recovery(self.task)
        self._prepare_group_shift(self.task)
        self._prepare_shift_cycle(self.task)
        if self.task.time > self._scheduler_now():
            self.tasks.sort(key=lambda pending: pending.time)
            self.task = None
            self.skip()
            return False
        self._defer_conflicting_product_shift_slots(self.task)
        if getattr(self.task, "execution_failure", None):
            self.skip()
            return False
        if (
            getattr(self.task, "initial_staffing", False)
            and not getattr(self.task, "derived_correction_started", False)
            and not hasattr(self.task, "initial_staffing_idle_members")
        ):
            from arknights_mower.utils.recovery_execution import (
                initial_idle_staffing_members,
            )

            self.task.initial_staffing_idle_members = initial_idle_staffing_members(
                self.op_data, self.task, now=self._scheduler_now()
            )
        if (
            self.task.plan
            and getattr(self.task, "exhaust_support", False)
            and not self._coordination_commit_started(self.task)
            and not self._coordination_support_valid(
                self.task.plan, self.task.coordination_request_names
            )
        ):
            if (
                getattr(self.task, "ordinary_coordination", False)
                and not getattr(self.task, "backup_shift_active", False)
                and not getattr(self.task, "group_shift_expected", {})
                and not self.task.retains_execution
            ):
                self.tasks[:] = [t for t in self.tasks if t is not self.task]
            else:
                self._retain_failed_task(
                    self.task,
                    "替班交接条件已经变化",
                    list(self.task.plan),
                )
            self.skip()
            return False
        self._switch_products_before_arrangement(self.task)
        self._activate_shift_backup(self.task)
        self._prepare_group_shift(self.task, remember_targets=True)
        return True

    def _finish_infra_arrangement(self, get_time) -> bool:
        """完成换人和整组交接后才更新回班计划与订单。"""
        if self.task.type == TaskTypes.RELEASE_DORM:
            result, get_time = self.arrange_release_dorm()
            arrangement_deferred = result is False
        else:
            arrangement_deferred = (
                self._arrange_with_shift_refresh_rules(self.task, get_time) is False
            )
        if arrangement_deferred or not self._complete_group_shift(self.task):
            return False
        self.task.backup_shift_active = False
        if get_time:
            generated_tasks = []
            if not self.backup_plan_solver(
                generated_tasks=generated_tasks,
            ):
                self.plan_metadata()
            else:
                logger.info("排班表切换已在缓存中收敛为单次最终任务")
        if getattr(self.task, "product_switched_before_arrangement", False):
            self._refresh_orders_after_product_switch()
        if TaskTypes.RE_ORDER == self.task.type:
            self.skip()
        return True

    def _dispatch_without_plan(self) -> bool:
        """执行没有房间安排的任务，返回是否可以从队列移除。"""
        if self.task.type == TaskTypes.FIAMMETTA:
            self.plan_fia()
        elif self.task.type == TaskTypes.WORKSHOP:
            return self.craft_material() is not False
        elif (
            self.task.meta_data.split(",")[0] in agent_list
            and self.task.type == TaskTypes.EXHAUST_OFF
        ):
            return self.overtake_room() is not False
        elif self.task.type in (TaskTypes.CLUE_PARTY, TaskTypes.CLUE):
            return self._run_clue_flow() is not False
        elif self.task.type == TaskTypes.REFRESH_TIME:
            self.plan_run_order(self.task.meta_data)
            self.skip(["todo_task", "collect_notification"])
        elif self.task.type == TaskTypes.DEPOT:
            self.仓库扫描()
        elif self.task.type in MANUAL_TASK_TYPES:
            from arknights_mower.solvers.manual_tasks import run_manual_task

            remove_current_task = run_manual_task(self, self.task)
            self.skip()
            return remove_current_task
        return True

    def _remove_completed_infra_task(self, completed_task):
        resolve_mastery_backup_tasks(self.tasks, (completed_task,))
        self.tasks[:] = [t for t in self.tasks if t is not self.task]
        self._refresh_deferred_product_reservations()
        self._prune_order_read_log_cohorts()
        self._prune_rescue_staffing_logs()

    def _finish_infra_dispatch(self, completed_task, arrangement_deferred):
        self.task = None
        if self._emergency_active() and not getattr(
            self, "_emergency_startup_pending", False
        ):
            self._emergency_tick(completed_task=completed_task)
        if completed_task is not None and (
            getattr(completed_task, "initial_fia", False)
            and not any(getattr(task, "initial_fia", False) for task in self.tasks)
            or not arrangement_deferred
            and (
                completed_task.type == TaskTypes.RE_ORDER
                or getattr(completed_task, "exhaust_support", False)
                and getattr(completed_task, "ordinary_coordination", False)
                or completed_task.type == TaskTypes.SELF_CORRECTION
                and completed_task.meta_data == "副表内存收敛"
            )
        ):
            # 延期或重启可能已消费切表时的空任务；完成边界补回规划责任。
            # 复用已到期的空任务，远期回班不能代替立即正常规划。
            self._ensure_ordinary_planning_wake()
            self.skip()
            return True

    def _handle_room_deferral(self, e, inserting_order):
        task = self.task
        attempts = (
            getattr(task, "arrangement_retry_count", 0)
            if getattr(task, "arrangement_retry_room", None) == e.room
            else 0
        ) + 1
        if not hasattr(task, "arrangement_retry_due_at"):
            task.arrangement_retry_due_at = task.time
        task.arrangement_retry_room = e.room
        task.arrangement_retry_count = attempts
        if not (inserting_order and getattr(task, "run_order_restore_pending", False)):
            isolate_room = (
                e.room in task.plan
                and self._is_ordinary_facility_arrangement(task)
                and (len(task.plan) > 1 or getattr(task, "arrangement_failures", None))
            )
            self._retain_failed_task(
                task,
                str(e),
                [e.room],
                arrangement_room=e.room if isolate_room else None,
            )
            if e.submitted_training_slot is not None:
                task.execution_failure["submitted_training_slot"] = (
                    e.submitted_training_slot
                )
            if e.training_selection_wait is not None:
                task.execution_failure["training_selection_wait"] = (
                    e.training_selection_wait
                )
            if isolate_room:
                self._set_arrangement_dispatch(task)
        self.skip()
        self.back_to_infrastructure()

    def _handle_product_failure(self, e):
        pending = (
            [self.task]
            if self.task.type != TaskTypes.SWITCH_PRODUCT
            else [
                task
                for task in self.tasks
                if task.type == TaskTypes.SWITCH_PRODUCT
                and task.meta_data.split(",", 1)[0] in e.rooms
            ]
        )
        for task in pending:
            self._retain_failed_task(task, str(e), e.rooms)
        self.skip()

    def _handle_blocked_group_shift(self, e):
        self._suspend_group_shift(
            self.task,
            e.groups,
            predecessors=e.predecessors,
            recovery_names=e.recovery_names,
        )
        if e.log_reason:
            logger.info("挂起原定于 %s 的换班，%s", self.task.time, e.log_reason)
        else:
            logger.debug(str(e))
        # Suspended arrangements must not occupy the dispatch queue or
        # prevent the returning groups from receiving their tasks.
        self.plan_metadata()
        self.skip()

    def _handle_product_deferral(self, e, product_tasks):
        """仅处理仍在队列中的目标，各房间沿用各自的实测时间或依赖。"""
        pending_ids = {id(task) for task in self.tasks}
        deferred_tasks = [
            task for task in product_tasks or [self.task] if id(task) in pending_ids
        ]
        for task in deferred_tasks:
            reason = e
            if task.type == TaskTypes.SWITCH_PRODUCT and e.room_deferrals:
                room = task.meta_data.split(",", 1)[0]
                reason = next(
                    (item for item in e.room_deferrals if room in item.rooms),
                    None,
                )
                if reason is None:
                    continue
            if reason.ready_at is not None:
                task.time = max(task.time, reason.ready_at)
                logger.info("%s，按实测进度等待至 %s", reason, reason.ready_at)
            else:
                task.product_shift_waiting = True
                if reason.dependencies:
                    task.product_shift_predecessors = reason.dependencies
                self._retain_failed_task(
                    task,
                    str(reason),
                    reason.rooms
                    or tuple(task.plan)
                    or (task.meta_data.split(",", 1)[0],),
                    dependency=True,
                )
        self._refresh_deferred_product_reservations()
        self.tasks.sort(
            key=lambda task: (
                bool(getattr(task, "execution_failure", None)),
                task.time,
            )
        )
        if self._unsubmitted_coordination(self.task):
            self._skip_during_handoff_wait()
        else:
            self.skip()

    def _handle_dispatch_failure(self, e, product_tasks, inserting_order):
        pending = product_tasks or [self.task]
        for task in pending:
            if inserting_order and getattr(task, "run_order_restore_pending", False):
                logger.warning("跑单插拔中断，原任务立即转为恢复原驻员")
            elif getattr(task, "replacement_check", None):
                self._retain_failed_task(task, str(e), [task.replacement_check["room"]])
            elif (
                task.plan
                or task.type == TaskTypes.SWITCH_PRODUCT
                or task.type in MANUAL_TASK_TYPES
            ) and any(queued is task for queued in self.tasks):
                rooms = task.plan or (
                    [task.meta_data.split(",", 1)[0]]
                    if task.type == TaskTypes.SWITCH_PRODUCT
                    else []
                )
                self._retain_failed_task(task, str(e), rooms)
            elif (
                task.type == TaskTypes.REFRESH_TIME
                and isinstance(e, RecognizeError)
                and str(e) == ORDER_PAGE_ENTRY_FAILURE
                and task.meta_data
                and any(queued is task for queued in self.tasks)
            ):
                # 独立刷新与换班收尾的读单使用相同的失败保留规则。
                self._retain_failed_task(task, str(e), [task.meta_data])
            elif not task.plan:
                self.error = True
        self.skip()
