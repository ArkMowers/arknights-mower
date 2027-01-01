from datetime import timedelta

from arknights_mower.solvers.base_scheduler.order_planning import OrderReturnUnresolved
from arknights_mower.solvers.clue_credit import FriendClueReceiptIncomplete
from arknights_mower.solvers.record import save_exception
from arknights_mower.solvers.shop import CreditShopIncomplete
from arknights_mower.utils import config, detector
from arknights_mower.utils.calculated_mood import (
    finish_mood_calculation,
    log_mood_calculation,
)
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.device.recovery import DeviceRecoveryError
from arknights_mower.utils.log import logger
from arknights_mower.utils.manufacture_product import parse_product_task_meta
from arknights_mower.utils.scheduler_task import (
    MAINTENANCE_TASK_TYPES,
    MANUAL_TASK_TYPES,
    SchedulerTask,
    TaskScope,
    TaskTypes,
    sync_fiammetta_recovery,
    task_view,
)


class InfraCycleMixin:
    """复核基建队列，依次处理到期任务、排班规划、日常待办与通知。"""

    @log_mood_calculation("基建调度")
    def infra_main(self, *, from_overview=False):
        """从基建首页或已确认的进驻总览派发任务。"""
        self._discard_legacy_mood_control_tasks()
        if getattr(self.op_data, "mood_calculation_enabled", False):
            from arknights_mower.utils.calculated_mood import sync_dispatch_model

            synced = sync_fiammetta_recovery(self.op_data, self.tasks)
            sync_dispatch_model(self.op_data, already_synced=synced)
            finish_mood_calculation()
        if not from_overview and self.find("control_central") is None:
            self.back()
            return
        if not self._prepare_infra_dispatch():
            return True
        if self.task is not None:
            return self._dispatch_infra_task()
        if not self.planned:
            return self._plan_infra_tasks()
        if not self.todo_task:
            return self._run_infra_todos()
        if not self.collect_notification and not self.error:
            return self._collect_infra_notification()
        return self.handle_error()

    def _prepare_infra_dispatch(self) -> bool:
        """复核队列和启动状态。需要下一轮重新选择任务时返回 False。"""
        self._sync_task_queue()
        if self._observe_failed_arrangement_confirmation():
            self.skip()
            return False
        if getattr(self.task, "execution_failure", None) and not getattr(
            self.task, "execution_failure", {}
        ).get("manufacture_staffing_wait"):
            self.task = None
        if not self._product_switching_enabled():
            self._discard_product_switches()
        self._initialize_startup_facilities()
        if self._reconcile_initial_staffing() and getattr(self.task, "type", None) in (
            TaskTypes.RELEASE_DORM,
            TaskTypes.FILL_DORM,
        ):
            # 初始化前选中的清退可能已由主班轮休接管。
            self._protect_priority_tasks()
            self.task = self.find_next_task(self._scheduler_now())
        self._hold_empty_manufacture_switches()
        if self.task is not None and getattr(self.task, "execution_failure", None):
            self.task = self.find_next_task()
            if self.task is not None and self.task.time > self._scheduler_now():
                self.task = None
        if self.task is not None and self.task.type == TaskTypes.SWITCH_PRODUCT:
            # 到期换班先收敛最终阵容，再由该任务执行前置切产物。
            # 独立切换仍留在队列，收敛或换班失败不能丢失其执行责任。
            product_room = parse_product_task_meta(self.task.meta_data)[0]
            due = [
                task
                for task in self.tasks
                if task.type
                in (
                    TaskTypes.SHIFT_ON,
                    TaskTypes.SHIFT_OFF,
                    TaskTypes.EXHAUST_OFF,
                    TaskTypes.SELF_CORRECTION,
                    TaskTypes.RE_ORDER,
                )
                and task.plan
                and task.time <= self._scheduler_now()
                and not getattr(task, "strict_mood_limit", False)
                and not getattr(task, "exhaust_support", False)
                and not getattr(task, "product_shift_locked", False)
                and not getattr(task, "backup_shift_active", False)
                and (
                    product_room in task.plan
                    or self._products_after_arrangement(task.plan)[0].get(product_room)
                    != self.op_data.products.get(product_room)
                )
            ]
            ready = [
                task for task in due if not getattr(task, "execution_failure", None)
            ]
            if ready:
                self.task = min(ready, key=lambda task: task.time)
            elif due:
                rooms = set().union(*(task.plan for task in due))
                rooms.add(parse_product_task_meta(self.task.meta_data)[0])
                self._retain_failed_task(
                    self.task, "等待到期换班确认最终产物", sorted(rooms)
                )
                self.skip()
                return False
        initial_fia_pending = any(
            getattr(task, "initial_fia", False) for task in self.tasks
        )
        if initial_fia_pending:
            self._protect_priority_tasks()
            candidate = next(
                iter(task_view(self.tasks, TaskScope.DISPATCH, self.op_data)), None
            )
            if (
                candidate is not None
                and candidate.time <= self._scheduler_now()
                and getattr(candidate, "initial_fia", False)
            ):
                self.task = candidate
        if (
            getattr(self, "_emergency_startup_pending", False)
            # 初始充能只在实读完成后入队；等待充能结果不再阻挡独立任务。
            and not (
                initial_fia_pending and getattr(self, "_initial_fia_checked", False)
            )
            and not (
                self._emergency_continuation_checkpoint() is not None
                and self.task is not None
                and not self.task.plan
                and self.task.type
                in MANUAL_TASK_TYPES
                | MAINTENANCE_TASK_TYPES
                | {
                    TaskTypes.CLUE,
                    TaskTypes.CLUE_PARTY,
                    TaskTypes.DEPOT,
                    TaskTypes.FURNITURE,
                    TaskTypes.MAA_MALL,
                }
            )
        ) and not (
            getattr(self.task, "strict_mood_limit", False)
            or getattr(self.task, "initial_fia", False)
            or any(task is self.task for task in self._startup_priority_tasks())
        ):
            if self.task is not None:
                # 保留旧安排供实读后重算，但不让它反复派发或挡住独立任务。
                self.task.startup_observation_pending = True
            self.skip()
            return False
        return True

    def _plan_infra_tasks(self):
        if self._emergency_active():
            self._emergency_tick()
            self.planned = True
            # 队列无可派发任务时沿用轮末空闲唤醒，按可执行的复查时间提前。
            if self.find_next_task() is None:
                next_read = None
                if (
                    self._emergency_active()
                    and self._emergency_continuation_checkpoint() is None
                ):
                    next_read = self.emergency_state.get("next_read")
                return self.handle_error(idle_deadline=next_read)
            return True
        try:
            # 如果有任何type 则会最后修正
            if not self._initial_mood_read_pending() and not self.no_pending_task(1):
                self.skip(["planned", "todo_task", "collect_notification"])
            else:
                # 缓存过期才复核心情。缓存清零后 time_stamp 为空，会触发全量读取。
                if getattr(self, "defer_backup_plan_until_mood_read", False):
                    # 首次读取不生成主表纠错；副表确定后才按最终排班规划。
                    if not self._read_startup_moods():
                        # 跑单或训练换人进入临近窗口时，保留初始化门闸，
                        # 先让高优先级任务执行，下一轮继续剩余房间观测。
                        self.skip(["planned", "todo_task", "collect_notification"])
                        return True
                    self.defer_backup_plan_until_mood_read = False
                    if self._queue_initial_fia():
                        self.skip()
                        return True
                    self.backup_plan_solver()
                    self.queue_product_switches()
                    # 先执行副表差异、产物切换或扫描恢复出的训练室任务，
                    # 避免普通纠错覆盖这些任务的明确安排。
                    if not self.no_pending_task(1):
                        self.skip(["planned", "todo_task", "collect_notification"])
                        return True
                    # 初始化可能只排出远期回班，仍按各项待办的时间要求继续调度。
                    if self._reconcile_initial_staffing() and not self.no_pending_task(
                        1
                    ):
                        self.skip(["planned", "todo_task", "collect_notification"])
                        return True
                    mood_result = self.agent_get_mood(skip_dorm=True, read_rooms=False)
                else:
                    mood_result = self.agent_get_mood(skip_dorm=True)
                # 初始化完成后恢复正常规划。
                self.defer_backup_plan_until_mood_read = False
                if mood_result is not None:
                    self.skip(["planned", "todo_task", "collect_notification"])
                    return True
                self.run_order_solver()
                self.plan_solver()
        except OrderReturnUnresolved:
            return
        except (MowerExit, DeviceRecoveryError):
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
                self.error = True
        self.planned = True

    def _skip_routine_todos(self, *, skip_planning=False):
        """跳过线索、无人机和补货。普通排班仍检查收取通知，救急由救急流程收取。"""
        stages = ["todo_task"]
        if skip_planning:
            stages.append("planned")
        if self._emergency_active():
            stages.append("collect_notification")
        self.skip(stages)

    def _run_infra_todos(self):
        if (
            (self.enable_party or getattr(config.conf, "should_run_mower_mall", False))
            and (
                self.last_clue is None
                or self._scheduler_now() - self.last_clue > timedelta(hours=1)
            )
            and self.no_pending_task(3)
            and self._clue_flow_resume_time() is None
            and not (
                self.enable_party
                and any(
                    getattr(task, "clue_receipt_pending", False) for task in self.tasks
                )
            )
        ):
            clue_started_at = self._scheduler_now()
            try:
                clue_result = (
                    self.clue_new() if self.enable_party else self._run_clue_shop()
                )
            except CreditShopIncomplete as e:
                task = SchedulerTask(time=clue_started_at, task_type=TaskTypes.CLUE)
                self.tasks.append(task)
                self._retain_credit_shop_failure(task, e)
                self.last_clue = self._scheduler_now()
            except FriendClueReceiptIncomplete as e:
                task = SchedulerTask(time=clue_started_at, task_type=TaskTypes.CLUE)
                self.tasks.append(task)
                self._retain_clue_receipt_failure(task, e)
            else:
                if clue_result is not False:
                    self.last_clue = self._scheduler_now()
        drone_room = self.drone_room
        pauses = getattr(self, "_routine_drone_pauses", {})
        pause = pauses.get(drone_room)
        if (
            drone_room is not None
            and drone_room not in self.op_data.run_order_rooms
            and not self._confirmed_empty_manufacture_room(drone_room)
            and (pause is None or pause.can_recheck())
            and (
                self.drone_time is None
                or self.drone_time
                < self._scheduler_now() - timedelta(hours=config.conf.drone_interval)
            )
            and self.no_pending_task(2)
        ):
            if pause is not None:
                pause.checked_roster = pause.observed_roster
            self.drone(drone_room, routine=True)
            if drone_room not in pauses:
                self.drone_time = self._scheduler_now()
                logger.info(f"记录本次无人机使用时间为:{self.drone_time}")
        if self.no_pending_task(2) and (
            self.reload_time is None
            or self.reload_time
            < self._scheduler_now() - timedelta(hours=config.conf.maa_gap)
        ):
            self.reload()
            logger.info(f"记录本次补货时间为:{self._scheduler_now()}")
        self.todo_task = True

    def _collect_infra_notification(self):
        if self.no_pending_task(1):
            if self.collect_recycling():
                return
            notification = detector.infra_notification(self.recog.img)
            if notification is None:
                self.sleep(1)
                notification = detector.infra_notification(self.recog.img)
            if notification is not None:
                self.tap(notification)
        self.collect_notification = True
