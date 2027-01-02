import copy
import re
from datetime import datetime, timedelta
from uuid import uuid4

from arknights_mower.utils import config
from arknights_mower.utils.calculated_mood import log_mood_calculation
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.device.adb_client.server import SharedADBError
from arknights_mower.utils.device.recovery import DeviceRecoveryError
from arknights_mower.utils.dorm_candidates import run_order_waits_for_staffing
from arknights_mower.utils.log import logger
from arknights_mower.utils.recognize import RecognizeError, Scene
from arknights_mower.utils.scheduler_task import (
    SchedulerTask,
    TaskScope,
    TaskTypes,
    remove_queued_task,
    sync_fiammetta_recovery,
    task_view,
)
from arknights_mower.utils.task_presentation import facility_label

DRONE_RESERVE_REACHED = object()

# 失败原因随任务持久化，导航入口和旧存档的恢复判定使用相同文案。
ORDER_PAGE_ENTRY_FAILURE = "未成功进入订单或制造详情界面"
ORDER_ROOM_EXIT_FAILURE = "读单后未确认退出原贸易站，保留订单刷新任务"
ORDER_MAP_RETURN_FAILURE = "读单后未确认返回基建地图，保留订单刷新任务"
ORDER_RETURN_NETWORK_TIMEOUT = "读单后返回基建时联网等待超时"
ORDER_BACK_FAILURE = "读单后返回键未生效，保留订单刷新任务"
SELECTION_ENTRY_FAILURE = "未成功进入干员选择界面"
ORDER_SELECTION_NETWORK_LOOP = "跑单选人页反复联网，返回房间重试"
ORDER_SELECTION_NETWORK_TIMEOUT = "跑单选人页联网等待超时，返回房间重试"
ORDER_SELECTION_UNKNOWN = "跑单选人页场景仍未知，返回房间重试"
ORDER_SELECTION_BUTTON_LOST = "跑单选人页确认按钮已消失，返回房间重试"


class OrderReturnUnresolved(RecognizeError):
    """订单已读，返回地图的画面仍未确认。"""


class OrderPlanningMixin:
    """维护贸易站的订单刷新、跑单计划和读单记录。"""

    @staticmethod
    def _order_navigation_failure_stage(task, failure):
        """只识别单个贸易站的读单导航和选人入口失败，兼容已保存的失败原因。"""
        rooms = failure.get("rooms", ())
        if len(rooms) != 1 or failure.get("dependency"):
            return
        room = rooms[0]
        reason = failure.get("reason")
        if task.type == TaskTypes.REFRESH_TIME:
            if (
                task.meta_data == room
                and not run_order_waits_for_staffing(task)
                and reason
                in (
                    ORDER_PAGE_ENTRY_FAILURE,
                    ORDER_ROOM_EXIT_FAILURE,
                    ORDER_MAP_RETURN_FAILURE,
                    ORDER_RETURN_NETWORK_TIMEOUT,
                    ORDER_BACK_FAILURE,
                )
            ):
                return "refresh"
            return
        if (
            task.type != TaskTypes.RUN_ORDER
            or room not in task.plan
            or getattr(task, "run_order_confirmation_pending", None)
            or getattr(task, "emergency_original_roster", None)
            or reason
            not in (
                SELECTION_ENTRY_FAILURE,
                ORDER_SELECTION_NETWORK_LOOP,
                ORDER_SELECTION_NETWORK_TIMEOUT,
                ORDER_SELECTION_UNKNOWN,
                ORDER_SELECTION_BUTTON_LOST,
            )
        ):
            return
        if getattr(task, "run_order_restore_pending", False):
            return "restore" if not task.meta_data else None
        if task.meta_data == room:
            return "insert"

    def _sync_run_order_tasks(self):
        op_data = getattr(self, "op_data", None)
        op_data.refresh_run_order_rooms()
        if self._emergency_frozen():
            self._emergency_filter_tasks()
        # 缺员等待没有插拔或恢复副作用，失去跑单资格时结束读取责任。
        self.tasks[:] = [
            task
            for task in self.tasks
            if not (
                run_order_waits_for_staffing(task)
                and task.meta_data not in op_data.run_order_rooms
            )
        ]
        invalid_rooms = {
            task.meta_data
            for task in task_view(self.tasks, TaskScope.REPLAN)
            if task.type in (TaskTypes.RUN_ORDER, TaskTypes.REFRESH_TIME)
            and task.meta_data
            and (
                task.meta_data not in op_data.run_order_rooms
                or task.type == TaskTypes.RUN_ORDER
                and bool(getattr(task, "run_order_collect_only", False))
                != op_data.is_order_collection_room(task.meta_data)
            )
        }
        self._invalidate_order_estimates(invalid_rooms)
        self._hold_empty_run_order_tasks()

    def _invalidate_order_estimates(
        self, rooms, task_types=(TaskTypes.RUN_ORDER, TaskTypes.REFRESH_TIME)
    ):
        """仅作废可重规划的订单估计，保留未完成执行与原班恢复。"""
        invalid_ids = {
            id(task)
            for task in task_view(self.tasks, TaskScope.REPLAN)
            if task.type in task_types
            and task.meta_data in rooms
            and not hasattr(task, "emergency_original_roster")
            and not getattr(task, "run_order_original_roster", None)
            and not getattr(task, "run_order_restore_pending", False)
            and not getattr(task, "maintenance_replacement_run", False)
        }
        self.tasks[:] = [task for task in self.tasks if id(task) not in invalid_ids]
        self._prune_order_read_log_cohorts()
        return invalid_ids

    def _hold_order_refresh_for_staffing(self, refresh):
        room = refresh.meta_data
        refresh.run_order_staffing_wait = True
        self._retain_failed_task(
            refresh,
            f"房间 {self.translate_room(room)} 缺少进驻干员，等待进驻后读取订单",
            [room],
            dependency=True,
        )

    def _hold_empty_run_order_tasks(self):
        empty_rooms = getattr(self, "_confirmed_empty_work_rooms", ())
        if not empty_rooms:
            return
        invalid_ids = self._invalidate_order_estimates(
            empty_rooms, (TaskTypes.RUN_ORDER,)
        )
        if id(self.task) in invalid_ids:
            self.task = None
        for refresh in self.tasks:
            if (
                refresh.type == TaskTypes.REFRESH_TIME
                and refresh.meta_data in empty_rooms
                and not getattr(refresh, "execution_failure", None)
            ):
                self._hold_order_refresh_for_staffing(refresh)

    def _queue_order_refresh(self, room):
        """每个跑单房间只保留一份未完成的订单读取或执行责任。"""
        if room not in self.op_data.run_order_rooms or room in getattr(
            self, "_confirmed_empty_work_rooms", ()
        ):
            return
        pending = next(
            (
                task
                for task in task_view(self.tasks, TaskScope.PENDING)
                if task.type in (TaskTypes.RUN_ORDER, TaskTypes.REFRESH_TIME)
                and (
                    task.meta_data == room
                    or room in task.plan
                    or room in getattr(task, "run_order_original_roster", {})
                    or room in getattr(task, "emergency_original_roster", {})
                )
            ),
            None,
        )
        if pending is not None:
            return (
                pending
                if pending.type == TaskTypes.REFRESH_TIME and pending.meta_data == room
                else None
            )
        refresh = SchedulerTask(task_type=TaskTypes.REFRESH_TIME, meta_data=room)
        self.tasks.append(refresh)
        return refresh

    def _discard_legacy_run_order_waits(self):
        """旧版超窗等待改为正常读单，已开始的原班恢复仍保留。"""
        rooms = set()
        for task in {id(t): t for t in self.tasks}.values():
            if getattr(task, "run_order_window_observation", False):
                rooms.add(task.meta_data)
                remove_queued_task(self.tasks, task)
                continue
            failure = getattr(task, "execution_failure", None) or {}
            countdown_failure = re.match(
                r"订单倒计时 -?\d+(?:\.\d+)? 秒(?:不在|尚未进入)跑单窗口",
                failure.get("reason", ""),
            )
            if task.type != TaskTypes.RUN_ORDER:
                continue
            window_wait = task.__dict__.pop("run_order_window_wait", False)
            if getattr(task, "run_order_restore_pending", False) or not (
                countdown_failure or window_wait and not failure
            ):
                continue
            if hasattr(task, "emergency_original_roster"):
                # 救急临时换人仍有实测原班，先完成恢复再重新读单。
                task.run_order_original_roster = copy.deepcopy(
                    task.emergency_original_roster
                )
                task.run_order_restore_pending = True
                task.prepare_run_order_restoration()
                task.__dict__.pop("execution_failure", None)
                task.execution_retained = True
            else:
                rooms.add(task.meta_data)
                remove_queued_task(self.tasks, task)
        for room in sorted(rooms):
            # 原班恢复或其他真实执行仍拥有该房间时，不清除其观测或重复读单。
            if any(
                task.meta_data == room and task.type == TaskTypes.RUN_ORDER
                for task in self.tasks
            ):
                continue
            self.reset_room_time(room)
            self._queue_order_refresh(room)
            logger.info("清理旧版跑单倒计时等待，按当前订单重新规划：%s", room)

    def _queue_missing_run_order_reads(self):
        """补齐订单读取责任；初始化或维护尚未就绪时返回 False。"""
        if self._initial_mood_read_pending() or getattr(
            self, "_initial_staffing_pending", False
        ):
            return False
        if getattr(self, "maintenance_entry_pending", False) or any(
            getattr(task, "maintenance_replacement_run", False) for task in self.tasks
        ):
            return False
        self._sync_run_order_tasks()
        for room in self.op_data.run_order_rooms:
            if self._emergency_run_order_available(room):
                self._queue_order_refresh(room)
        return True

    def _startup_order_check_fits(self):
        return not any(
            pending.time <= self._scheduler_now() + timedelta(minutes=1)
            and (
                self._is_startup_priority_task(pending)
                or getattr(pending, "strict_mood_limit", False)
                and pending.plan
            )
            for pending in task_view(self.tasks, TaskScope.DISPATCH, self.op_data)
        )

    def _resume_waiting_run_orders(self):
        """只续接停在葛朗台确认前的普通跑单，已提交或旧存档仍走原班恢复。"""
        for task in self.tasks:
            waiting = task.__dict__.pop("run_order_waiting", None)
            if not waiting or task.type != TaskTypes.RUN_ORDER:
                continue
            room, due = waiting
            pending = getattr(task, "run_order_confirmation_pending", None)
            if (
                not getattr(task, "run_order_restore_pending", False)
                or room not in getattr(task, "run_order_original_roster", {})
                or (pending and pending["submitted"])
                or getattr(task, "execution_failure", None)
            ):
                continue
            # 暂选尚未改变实际驻员。沿用任务和时间，入场后重新实读原班和订单。
            del task.run_order_restore_pending
            del task.run_order_original_roster
            task.__dict__.pop("run_order_confirmation_pending", None)
            task.meta_data = room
            if (
                due <= self._scheduler_now()
                or room not in self.op_data.run_order_rooms
                or not config.conf.run_order_buffer_time
            ):
                task.type = TaskTypes.REFRESH_TIME
                task.plan = {}
                logger.info("%s 确认前中断的跑单已过期或模式已改变，重新读单", room)
            else:
                task.plan = {room: self.op_data.run_order_plan(room)}
                task.run_order_collect_only = self.op_data.is_order_collection_room(
                    room
                )
                logger.info("%s 跑单在确认前中断，重新核对驻员和订单倒计时", room)

    def _check_startup_run_orders(self):
        """启动时检查一次订单；临时读数只发布保护窗口内的跑单任务。"""
        if not getattr(self, "_startup_run_order_check_pending", False):
            return
        self._startup_run_order_check_pending = False
        if any(task.type == TaskTypes.RUN_ORDER for task in self.tasks):
            return
        if getattr(self, "maintenance_entry_pending", False) or any(
            getattr(task, "maintenance_replacement_run", False) for task in self.tasks
        ):
            return
        self._sync_run_order_tasks()
        provisional = []
        return_error = None
        for room in list(self.op_data.run_order_rooms):
            if not self._startup_order_check_fits():
                break
            if not self._emergency_run_order_available(room):
                continue
            refresh = self.find_next_task(
                meta_data=room,
                task_type=TaskTypes.REFRESH_TIME,
                scope=TaskScope.PENDING,
            )
            if refresh is not None and getattr(refresh, "execution_failure", None):
                continue
            try:
                execute_time = self.get_run_order_time(room, read_mood=True)
                self._sync_run_order_tasks()
                if execute_time is None or room not in self.op_data.run_order_rooms:
                    continue
                provisional.append(self._new_run_order_task(room, execute_time))
            except (MowerExit, DeviceRecoveryError, SharedADBError):
                raise
            except OrderReturnUnresolved as e:
                return_error = e
                break
            except Exception as e:
                logger.warning("启动检查 %s 订单失败，继续初始化：%s", room, e)
                self.back_to_infrastructure()
        # scheduling 会改写任务，启动的远期读数不能进入持久化任务队列。
        temporary_tasks = copy.deepcopy(self.tasks) + provisional
        try:
            if return_error is None:
                self._adjust_run_orders(temporary_tasks, startup=True)
                self.scene_graph_navigation(Scene.INFRA_MAIN)
        except (MowerExit, DeviceRecoveryError, SharedADBError):
            raise
        except Exception as e:
            logger.warning("启动调整订单失败，继续初始化：%s", e)
            self.back_to_infrastructure()
        deadline = self._scheduler_now() + timedelta(
            minutes=max(10, config.conf.run_order_delay * 2)
        )
        for task in provisional:
            if task.time <= deadline and task.meta_data in self.op_data.run_order_rooms:
                if self.task is not None and self._can_defer_arrangement():
                    self.task.execution_retained = True
                self.tasks.append(task)
                self.tasks[:] = [
                    pending
                    for pending in self.tasks
                    if not (
                        pending.type == TaskTypes.REFRESH_TIME
                        and pending.meta_data == task.meta_data
                        and not getattr(pending, "execution_failure", None)
                    )
                ]

        if return_error is not None:
            raise return_error

    def _new_run_order_task(self, room, execute_time):
        task = SchedulerTask(
            time=execute_time,
            task_plan={room: self.op_data.run_order_plan(room)},
            task_type=TaskTypes.RUN_ORDER,
            meta_data=room,
        )
        task.run_order_collect_only = self.op_data.is_order_collection_room(room)
        return task

    @log_mood_calculation("跑单规划")
    def plan_run_order(self, room):
        """按实际订单倒计时规划跑单。"""
        if any(
            room in getattr(task, "run_order_original_roster", {})
            for task in self.tasks
        ):
            return
        if not self._emergency_run_order_available(room):
            return
        if getattr(self, "maintenance_entry_pending", False) or any(
            getattr(task, "maintenance_replacement_run", False) for task in self.tasks
        ):
            return
        self._sync_run_order_tasks()
        if room not in self.op_data.run_order_rooms or room in getattr(
            self, "_confirmed_empty_work_rooms", ()
        ):
            return
        if self.find_next_task(
            meta_data=room, task_type=TaskTypes.RUN_ORDER, scope=TaskScope.PENDING
        ):
            return
        refresh = self.find_next_task(
            meta_data=room, task_type=TaskTypes.REFRESH_TIME, scope=TaskScope.PENDING
        )
        if refresh is not None and getattr(refresh, "execution_failure", None):
            return
        previous_request = getattr(self, "_order_read_log_request", None)
        self._order_read_log_request = (room, self._order_read_log_for_refresh(refresh))
        try:
            execute_time = self.get_run_order_time(room)
        finally:
            if previous_request is None:
                self.__dict__.pop("_order_read_log_request", None)
            else:
                self._order_read_log_request = previous_request
        # 实读可能改变订单类型，按最新状态决定收单或插拔。
        self._sync_run_order_tasks()
        if execute_time is None:
            # 暂停订单已实读驻员，空岗位由普通纠错接管，不等待有效倒计时。
            current = self.op_data.get_current_room(room, bypass=True)
            if current and "" in current:
                refresh = self._queue_order_refresh(room)
                if refresh is not None:
                    self._hold_order_refresh_for_staffing(refresh)
            if self.task is None:
                self.agent_get_mood(skip_dorm=True, read_rooms=False)
            else:
                # 让出缺员等待或消费本次读取后，继续普通规划。
                self.planned = False
            return True
        if room not in self.op_data.run_order_rooms:
            return
        self.tasks.append(self._new_run_order_task(room, execute_time))
        return True

    def _read_arrangement_order_times(self, room):
        """整批换班完成后正式读单，失败保留原有独立刷新责任。"""
        if self.task.plan or getattr(self, "_product_batch_active", False):
            return False
        self.task.execution_retained = True
        self._resume_failed_tasks()
        for order_room in self.op_data.run_order_rooms:
            if self._emergency_run_order_available(order_room):
                self._queue_order_refresh(order_room)
        self._read_pending_order_times(room)
        return False

    def _read_pending_order_times(self, room=None):
        """消费可执行的订单读取任务，失败保留原任务并让出调度。"""
        refreshes = [
            refresh
            for refresh in task_view(self.tasks, TaskScope.DISPATCH, self.op_data)
            if refresh.type == TaskTypes.REFRESH_TIME
            and refresh.meta_data in self.op_data.run_order_rooms
            and refresh.time <= self._scheduler_now()
        ]
        refreshes.sort(key=lambda refresh: refresh.meta_data != room)
        observed_any = False
        for refresh in refreshes:
            if observed_any:
                self._protect_priority_tasks()
            if any(
                pending.time <= self._scheduler_now() + timedelta(minutes=1)
                for pending in self._arrangement_priority_tasks()
            ):
                self._retire_order_read_log_refresh(refresh)
                break
            observed_any = True
            try:
                observed = self.plan_run_order(refresh.meta_data)
            except (MowerExit, DeviceRecoveryError, SharedADBError):
                raise
            except OrderReturnUnresolved:
                break
            except Exception as e:
                logger.warning("读取订单失败，保留独立刷新任务：%s", e)
                self._retain_failed_task(refresh, str(e), [refresh.meta_data])
                self.back_to_infrastructure()
                continue
            if observed and not getattr(refresh, "execution_failure", None):
                self.tasks[:] = [task for task in self.tasks if task is not refresh]
            elif not observed:
                self._retire_order_read_log_refresh(refresh)
            self._prune_order_read_log_cohorts()
        if observed_any:
            self._schedule_tasks()

    def _adjust_run_orders(self, order_tasks, *, startup=False):
        run_order_rooms = self.op_data.run_order_rooms
        adj_tasks = self._schedule_tasks(order_tasks)
        max_execution = 3
        adj_count = 0

        if run_order_rooms is not None and len(run_order_rooms) >= 3:
            n = len(run_order_rooms)
            dp = [0] * (n + 1)
            dp[1] = 0
            if n > 1:
                dp[2] = 1
            for i in range(3, n + 1):
                dp[i] = 3 * dp[i - 1] + 2 * dp[i - 2]
            max_execution = min(
                dp[n] * 1.25, 15
            )  # 通过跑单房间计算得到循环次数 同时限制最大次数
            logger.debug(f"max_execution = {max_execution}")
            logger.debug("跑单设施内部记录：%s", run_order_rooms)
            logger.info(
                "跑单设施：%s",
                "、".join(
                    facility_label(room, self.op_data) for room in run_order_rooms
                ),
            )
            logger.debug(
                f"当前跑单房间数量为：{n}，计算最大循环次数为: {max_execution + 1}"
            )
        while (
            adj_tasks is not None and adj_count <= max_execution
        ):  # 由于改动会增加触发次数 改为<= 多触发一次
            # logger.error("<UNK>,<UNK>")
            adjust_0_room = self.get_run_order_adjust_room(adj_tasks)  # 抽离成单独的
            if adjust_0_room is None:
                logger.error("未能确定需要无人机加速的贸易站，停止调整跑单时间")
                return False
            if startup and not self._startup_order_check_fits():
                return False
            result = self.drone(
                adjust_0_room,
                adjust_time=True,
                **({"order_tasks": order_tasks} if startup else {}),
            )
            if result is DRONE_RESERVE_REACHED:
                # 启动检查统一返回地图，常规规划还要进房检查充能和用尽下班。
                if not startup:
                    self._return_after_order_countdown(adjust_0_room)
                break
            adj_tasks = self._schedule_tasks(order_tasks)
            adj_count += 1
            logger.debug(f"第{adj_count}次循环结束")
            if result is False:
                return False
        return True

    def run_order_solver(self):
        self._sync_run_order_tasks()
        if len(self.op_data.run_order_rooms) > 0:
            valid = True
            if valid:
                # 处理龙舌兰/但书/佩佩的插拔
                run_order_rooms = self.op_data.run_order_rooms
                for k in list(run_order_rooms):
                    self.plan_run_order(k)
                run_order_rooms = self.op_data.run_order_rooms
                if self._adjust_run_orders(self.tasks) is False:
                    return
        fia_plan, fia_room = self.check_fia()
        if fia_room is not None:
            # 副表可能把肥鸭移到另一宿舍或暂时撤下；只读实际所在的槽位。
            actual_room = self.op_data.operators["菲亚梅塔"].current_room
            fia_room = actual_room if actual_room.startswith("dorm") else None
            if fia_room is None:
                self._refresh_fiammetta_task(None)
        if (
            fia_room is not None
            and fia_plan is not None
            and (
                not self._fia_targets_all_full(fia_plan)
                or self._emergency_fia_fallback(fia_plan)
            )
        ):
            if (
                self.find_next_task(
                    task_type=TaskTypes.FIAMMETTA, scope=TaskScope.PENDING
                )
                is None
            ):
                fia_data = self.op_data.operators["菲亚梅塔"]
                fia_idx = (
                    fia_data.current_index
                    if fia_data.current_index != -1
                    else fia_data.index
                )
                if getattr(self.op_data, "mood_calculation_enabled", False):
                    ready_at = self.op_data.calculated_mood_deadline("菲亚梅塔", 24)
                else:
                    self.enter_room(fia_room)
                    result = self.get_agent_from_room(fia_room, [fia_idx])
                    self.back()
                    ready_at = (
                        result[fia_idx].get("time")
                        if fia_idx < len(result)
                        and result[fia_idx].get("agent") == "菲亚梅塔"
                        else None
                    )
                    if ready_at is None:
                        logger.info("肥鸭实际位置已变化，等待纠偏后重新读取充能时间")
                if isinstance(ready_at, datetime):
                    logger.info(
                        "下一次进行菲亚梅塔充能：" + ready_at.strftime("%H:%M:%S")
                    )
                    self.tasks.append(
                        SchedulerTask(time=ready_at, task_type=TaskTypes.FIAMMETTA)
                    )
        sync_fiammetta_recovery(self.op_data, self.tasks)
        if self._emergency_frozen():
            return
        self._plan_exhausted_shifts()

    # 根据优先级获取跑单冲突时应该要加速的房间
    def get_run_order_adjust_room(self, adj_tasks):
        # 此处出异常会一直运行，抛出None会终止循环，下面还没考虑过会出什么问题，可自行添加
        try:
            adj_0_task, adj_task = adj_tasks
        except TypeError:
            return None
        # Only trade order runs can be Drone Acceleration targets.
        run_orders = [
            t
            for t in adj_tasks
            if t.type == TaskTypes.RUN_ORDER
            and t.meta_data
            and not getattr(t, "run_order_collect_only", False)
            and not self.op_data.is_orundum_trade_room(t.meta_data)
        ]
        if len(run_orders) != 2:
            return run_orders[0].meta_data if len(run_orders) == 1 else None
        adjust_0_room = adj_0_task.meta_data
        adjust_room = adj_task.meta_data
        # 如果加速房间为跑单房间，则优先使用
        drone_room = self.drone_room
        if any(task.meta_data == drone_room for task in adj_tasks):
            logger.debug("检测到加速房间在冲突的跑单任务中，直接采用")
            adjust_0_room = drone_room
        else:
            logger.debug("开始比较跑单任务")
            run_order_rooms = self.op_data.run_order_rooms
            logger.debug(f"run_order_rooms：{run_order_rooms}")
            logger.debug(f"adjust_0_room：{adjust_0_room}")
            logger.debug(f"adjust_room：{adjust_room}")

            adjust_0_room_len = len(self.op_data.plan[adjust_0_room])  # 跑单任务首个
            adjust_room_len = len(self.op_data.plan[adjust_room])  # 跑单任务第二个
            # 正常情况按照82算法 1>3>2 进行加速
            # 如果 adjust_0_room 为 2 adjust_room 为 3 则是 2>3, 两者收益比较接近，先加速前面的订单可能更优，故保留特性
            if (
                adjust_0_room_len == 3 and adjust_room_len != 1
            ):  # 参考82算法 优先加速3级
                logger.debug(f"adjust_0_room_len ===> {adjust_0_room_len}")
                logger.debug(f"adjust_room_len ===> {adjust_room_len}")
            elif (
                adjust_0_room_len > adjust_room_len
            ):  # 如果首个任务房间比第二个大 #参考82算法
                adjust_0_room = adjust_room
                adjust_0_room_len = adjust_room_len
            logger.debug(f"加速房间 :{adjust_0_room}")
            logger.debug(f"加速房间长度 :{adjust_0_room_len}")

        # return adjust_0_room , adjust_0_room_len
        return adjust_0_room

    def _remember_order_read_log_cohort(self, refreshes):
        """关联本轮实际保留的读取对象；展示状态不写入任务或存储。"""
        cohorts = getattr(self, "_order_read_log_cohorts", {})
        self._order_read_log_cohorts = cohorts
        for key, cohort in tuple(cohorts.items()):
            if any(
                owner is refresh
                for owner in cohort["owners"].values()
                for refresh in refreshes.values()
            ) or not any(
                owner is task
                for owner in cohort["owners"].values()
                for task in self.tasks
            ):
                self._publish_order_read_log(cohort, "failed")
                cohorts.pop(key, None)
        key = uuid4().hex
        cohort = {
            "key": key,
            "owners": dict(list(refreshes.items())[:32]),
            "rooms": [
                {
                    "room": room,
                    "label": facility_label(room, self.op_data),
                    "status": "pending",
                }
                for room in list(refreshes)[:32]
            ],
            "after_switch": True,
            "id": None,
        }
        cohorts[key] = cohort
        while len(cohorts) > 32:
            oldest = next(iter(cohorts))
            self._publish_order_read_log(cohorts[oldest], "failed")
            cohorts.pop(oldest, None)

    def _order_read_log_for_refresh(self, refresh):
        if refresh is not None:
            for cohort in reversed(
                tuple(getattr(self, "_order_read_log_cohorts", {}).values())
            ):
                if cohort["owners"].get(refresh.meta_data) is refresh:
                    if any(
                        item["room"] == refresh.meta_data
                        and item["status"] == "pending"
                        for item in cohort["rooms"]
                    ):
                        return cohort
        return None

    def _reset_order_read_log_attempt(self, cohort):
        cohorts = getattr(self, "_order_read_log_cohorts", {})
        if cohort.get("key") not in cohorts:
            return
        pending = [
            item
            for item in cohort["rooms"]
            if item["status"] == "pending"
            and any(cohort["owners"][item["room"]] is task for task in self.tasks)
        ]
        if not pending:
            cohorts.pop(cohort["key"], None)
            return
        cohort["id"] = None
        cohort["closed"] = False
        cohort["rooms"] = pending
        cohort["owners"] = {
            item["room"]: cohort["owners"][item["room"]] for item in pending
        }

    def _retire_order_read_log_refresh(self, refresh):
        cohort = self._order_read_log_for_refresh(refresh)
        if cohort is not None:
            self._publish_order_read_log(cohort, "failed")
            self._reset_order_read_log_attempt(cohort)

    def _prune_order_read_log_cohorts(self):
        for cohort in tuple(getattr(self, "_order_read_log_cohorts", {}).values()):
            if any(
                item["status"] == "pending"
                and not any(
                    cohort["owners"][item["room"]] is task for task in self.tasks
                )
                for item in cohort["rooms"]
            ):
                self._publish_order_read_log(cohort, "failed")
                self._reset_order_read_log_attempt(cohort)

    def _publish_order_read_log(self, cohort, phase, detail=None):
        if cohort.get("closed", False):
            return
        if cohort["id"] is None:
            if phase != "started":
                cohort["closed"] = True
                return
            cohort["id"] = uuid4().hex
        rooms = copy.deepcopy(cohort["rooms"])
        event = {
            "type": "order-read",
            "id": cohort["id"],
            "phase": phase,
            "anchor": phase == "started",
            "after_switch": cohort["after_switch"],
            "rooms": rooms,
        }
        labels = "、".join(item["label"] for item in rooms)
        if phase == "started":
            prefix = "产物切换和驻员安排已完成，" if cohort["after_switch"] else ""
            message = f"{prefix}正在读取{labels} 的订单倒计时"
        else:
            read = "、".join(
                item["label"] for item in rooms if item["status"] == "read"
            )
            paused = "、".join(
                item["label"] for item in rooms if item["status"] == "paused"
            )
            pending = "、".join(
                item["label"] for item in rooms if item["status"] == "pending"
            )
            parts = []
            if read:
                parts.append(f"已读取{read} 的订单倒计时")
            if paused:
                parts.append(f"{paused} 的订单暂停获取")
            if pending:
                parts.append(
                    f"{pending} 的订单倒计时读取未完成"
                    if phase == "failed"
                    else f"尚待读取{pending} 的订单倒计时"
                )
            message = "；".join(parts)
            if phase == "failed" and detail is not None:
                reason = str(detail).strip() or "操作已中断"
                event["detail"] = reason[:2048]
                message += f"：{reason}"
        logger.info(
            message,
            extra={
                "log_event": event,
                "log_parent": {"type": event["type"], "id": event["id"]},
            },
        )
        if phase in ("completed", "failed"):
            cohort["closed"] = True

    def _resolve_order_read_log(self, cohort, room, status):
        if cohort.get("closed", False):
            return
        for item in cohort["rooms"]:
            if item["room"] == room:
                item["status"] = status
        complete = all(item["status"] != "pending" for item in cohort["rooms"])
        self._publish_order_read_log(cohort, "completed" if complete else "updated")
        if complete:
            getattr(self, "_order_read_log_cohorts", {}).pop(cohort.get("key"), None)
