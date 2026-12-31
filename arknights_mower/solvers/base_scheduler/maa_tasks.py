from datetime import timedelta

from arknights_mower.solvers.record import (
    apply_copilot_result,
    finish_copilot_item,
    load_maa_blackflow_progress,
    load_maa_sss_progress,
    maa_event_shop_completed,
    mark_maa_event_shop_complete,
    prepare_copilot_progress,
    save_current_state,
    save_maa_blackflow_progress,
    save_maa_sss_progress,
)
from arknights_mower.utils import config, maa_control
from arknights_mower.utils.config.conf import has_maa_award_tasks
from arknights_mower.utils.csleep import MowerExit, csleep
from arknights_mower.utils.datetime import get_server_time
from arknights_mower.utils.log import logger
from arknights_mower.utils.long_task_windows import (
    MAA_LONG_TASK_TYPES,
    long_task_schedule,
)
from arknights_mower.utils.maa_award import (
    DAILY_REWARDS,
    TICKET_MILESTONES,
    maa_check_done,
)
from arknights_mower.utils.maa_callback import blackflow_boss_stop_reached
from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes


class MaaTasksMixin:
    """记录 MAA 任务进度，执行活动商店任务并在每日刷新前让出调度。"""

    def _maa_daily_done(self, key):
        today = get_server_time().date()
        if key == "visit_friends":
            return getattr(self, "daily_visit_friend", None) == today
        return maa_check_done(
            key, getattr(self, "maa_daily_completed", {}).get(key), today
        )

    def _remember_maa_daily_task(self, task_id, chain, keys):
        if type(task_id) is not int or task_id <= 0 or not keys:
            return
        if not hasattr(self, "maa_daily_tasks"):
            self.maa_daily_tasks = {}
        self.maa_daily_tasks[task_id] = {
            "chain": chain,
            "day": get_server_time().date(),
            "keys": set(keys),
            "failed": False,
        }

    def _record_maa_daily_callback(self, msg, details):
        tasks = getattr(self, "maa_daily_tasks", {})
        task_id = details.get("taskid")
        task = tasks.get(task_id) if type(task_id) is int else None
        if task is not None and task["chain"] == details.get("taskchain"):
            completed = set()
            if msg == 20000:
                task["failed"] = True
            elif msg == 10002 and task["chain"] == "Award" and not task["failed"]:
                completed = task["keys"].intersection(DAILY_REWARDS)
            elif (
                msg == 20002
                and task["chain"] == "Award"
                and details.get("subtask") == "ProcessTask"
            ):
                inner = details.get("details")
                node = inner.get("task") if isinstance(inner, dict) else None
                if isinstance(node, str):
                    completed = task["keys"].intersection(
                        TICKET_MILESTONES.get(node, ())
                    )
            elif msg == 20002 and task["chain"] == "Mall":
                inner = details.get("details")
                node = inner.get("task") if isinstance(inner, dict) else None
                if node in ("VisitLimited", "VisitNextBlack"):
                    completed = {"visit_friends"} & task["keys"]
                elif node == "StageDrops-Stars-3":
                    completed = {"credit_fight"} & task["keys"]
            if completed:
                if not hasattr(self, "maa_daily_completed"):
                    self.maa_daily_completed = {}
                for key in completed:
                    if key == "visit_friends":
                        self.daily_visit_friend = task["day"]
                    else:
                        self.maa_daily_completed[key] = task["day"]
                task["keys"].difference_update(completed)
                save_current_state()
            if msg in (10000, 10002, 10004):
                tasks.pop(task_id, None)
        if msg == 3:
            tasks.clear()

    @maa_control.execution()
    def run_maa_event_shop(self, deadline, *, manual=False):
        from arknights_mower.solvers.event_shop import EventShopNavigation
        from arknights_mower.utils.config.weekly_plan_loader import (
            get_weekly_plan_manager,
        )
        from arknights_mower.utils.config_backup import backup_lock
        from arknights_mower.utils.device.io_budget import device_io_budget
        from arknights_mower.utils.maa_event_shop import (
            SHOP_SWIPE_LIMIT,
            ShopTaskProgress,
            select_shop,
            shop_identity,
            shop_params,
            switch_after_shop,
        )

        if config.stop_mower.is_set():
            raise MowerExit

        def defer_for_refresh():
            if (refresh := self._maa_refresh_deadline()) is not None:
                self._defer_maa_event_shop_for_refresh(refresh, manual=manual)
                return True
            return False

        if config.stop_maa.is_set():
            return
        with backup_lock:
            settings = config.conf.maa_event_shop.model_copy(deep=True)
            if not settings.enable:
                return
            manager = get_weekly_plan_manager()
            shop = select_shop(manager, manager._current_server_timestamp())
            if shop is None:
                logger.info(
                    "没有符合当前理智周计划的当期 SS 活动，跳过商店兑换",
                    extra={"log_group": "maa-integration"},
                )
                return
            activity_key = shop_identity(shop)
            if maa_event_shop_completed(*activity_key):
                logger.debug(
                    "活动「%s」的商店兑换已完成，跳过本次兑换", shop["activity"]
                )
                return
            if shop_params(settings, shop) is None:
                logger.warning(
                    "活动「%s」缺少黑名单所需的商品名称，跳过兑换，请更新资源包",
                    shop["activity"],
                    extra={"log_group": "maa-integration"},
                )
                return
            source = manager.get_active_plan_key()
            task = {
                "settings": settings.model_dump(),
                "source": source,
                "target": manager.get_activity_fallbacks().get(source, ""),
                "revision": manager.get_active_plan_revision(),
            }
        if defer_for_refresh():
            return False
        if (deadline() - self._scheduler_now()).total_seconds() <= 300:
            return
        self.release_maa()
        navigation_end = self._scheduler_monotonic() + min(
            120, (deadline() - self._scheduler_now()).total_seconds() - 300
        )

        def remaining():
            seconds = navigation_end - self._scheduler_monotonic()
            if seconds <= 0:
                raise TimeoutError("活动商店导航超时")
            if config.stop_maa.is_set():
                raise InterruptedError("活动商店导航已停止")
            return seconds

        try:
            with device_io_budget(remaining):
                ready = EventShopNavigation(self.device, self.recog).run(shop)
        except (TimeoutError, InterruptedError):
            logger.warning(
                "活动商店导航超时或收到停止指令，跳过兑换",
                extra={"log_group": "maa-integration"},
            )
            return
        if not ready:
            logger.warning(
                "未确认活动商店页面，跳过兑换", extra={"log_group": "maa-integration"}
            )
            return
        if config.stop_mower.is_set():
            raise MowerExit
        if config.stop_maa.is_set():
            return
        if defer_for_refresh():
            return False

        def recheck_shop(previous_shop):
            with backup_lock:
                current_shop = select_shop(manager, manager._current_server_timestamp())
                if (
                    manager.get_active_plan_revision() != task["revision"]
                    or config.conf.maa_event_shop != settings
                    or current_shop is None
                    or shop_identity(current_shop) != activity_key
                ):
                    logger.info(
                        "理智周计划、商店设置或当期活动已更改，跳过本次活动商店兑换",
                        extra={"log_group": "maa-integration"},
                    )
                    return
                params = shop_params(
                    settings, current_shop, previous_shop=previous_shop
                )
                if params is None:
                    logger.warning(
                        "活动「%s」的商品清单已变更且缺少黑名单所需的名称，跳过兑换",
                        shop["activity"],
                        extra={"log_group": "maa-integration"},
                    )
                    return
                return current_shop, params

        after_navigation = recheck_shop(shop)
        if after_navigation is None:
            return
        try:
            self.initialize_maa()
            if config.stop_mower.is_set():
                raise MowerExit
            if config.stop_maa.is_set():
                return
            if defer_for_refresh():
                return False
            # 加载资源和连接设备期间，商店清单、设置或周计划仍可能变化。
            checked = recheck_shop(after_navigation[0])
            if checked is None:
                return
            _, params = checked
            task_id = self.MAA.append_task("Custom", params)
            if not task_id:
                raise ValueError("MAA 未接受活动商店任务，请检查核心与资源版本")
            progress = self.maa_event_shop_task = ShopTaskProgress(task_id)
            if defer_for_refresh():
                return False
            if config.stop_mower.is_set():
                raise MowerExit
            if config.stop_maa.is_set():
                return
            if not self.MAA.start():
                raise ValueError("MAA 活动商店任务启动失败")
            while self.MAA.running():
                if config.stop_mower.is_set():
                    raise MowerExit
                if (
                    config.stop_maa.is_set()
                    or (deadline() - self._scheduler_now()).total_seconds() <= 300
                ):
                    self.maa_stop()
                    return
                csleep(1)
            if config.stop_mower.is_set():
                raise MowerExit
            if not config.stop_maa.is_set():
                # Close the native handle before applying a configuration change.
                self.release_maa()
                if (
                    not progress.completed
                    or progress.underfunded
                    or not (progress.finite_done or progress.scan_exhausted)
                ):
                    return
                with backup_lock:
                    mark_maa_event_shop_complete(*activity_key)
                    reason = (
                        "已遇到无限商品"
                        if progress.finite_done
                        else f"连续滑动 {SHOP_SWIPE_LIMIT} 次后仍未选中下一件商品"
                    )
                    logger.info(
                        "活动「%s」的商店%s，已记录兑换完成",
                        shop["activity"],
                        reason,
                        extra={"log_group": "maa-integration"},
                    )
                    if switch_after_shop(task, config.conf.maa_event_shop, manager):
                        logger.info(
                            "活动商店有限商品已兑换完毕，刷理智方案从 %s 切换为 %s",
                            task["source"],
                            task["target"],
                            extra={"log_group": "maa-integration"},
                        )
        finally:
            if getattr(self, "MAA", None) is not None:
                self.maa_stop()
            self.release_maa()
            self.recog.reset_after_external_control()

    def _maa_copilot_run(self, conf, *, paradox=False):
        attr = "maa_paradox_progress" if paradox else "maa_copilot_progress"
        pending_attr = "_unsaved_" + attr
        if pending := getattr(self, pending_attr, None):
            finish_copilot_item(*pending, paradox=paradox)
            delattr(self, pending_attr)
        fallback = {}
        if not paradox and not getattr(self, "_maa_copilot_progress_loaded", False):
            fallback = getattr(self, attr, {})
        progress = prepare_copilot_progress(conf, fallback, paradox=paradox)
        if not paradox:
            self._maa_copilot_progress_loaded = True
        setattr(self, attr, progress)
        return progress

    def _finish_copilot_item(self, progress, token, outcome, *, paradox):
        attr = "maa_paradox_progress" if paradox else "maa_copilot_progress"
        pending_attr = "_unsaved_" + attr
        result = (progress["key"], token, outcome)
        try:
            saved = finish_copilot_item(*result, paradox=paradox)
        except Exception:
            setattr(self, pending_attr, result)
            apply_copilot_result(progress, *result)
            raise
        if saved is None:
            return False
        setattr(self, attr, saved)
        return True

    def _maa_blackflow_run(self, conf):
        from arknights_mower.utils.maa_long_task import (
            blackflow_boss_run_key,
            blackflow_preserved_run,
            blackflow_start_run_key,
        )

        boss = blackflow_preserved_run(conf) == "boss"
        key = (blackflow_boss_run_key if boss else blackflow_start_run_key)(conf)
        progress = load_maa_blackflow_progress(boss=boss)
        if progress.get("key") != key:
            progress = {"key": key, "completed": False}
            save_maa_blackflow_progress(progress, boss=boss)
        progress["kind"] = "boss" if boss else "opening"
        return progress

    def _record_maa_blackflow_callback(self, msg, details):
        task = getattr(self, "maa_blackflow_task", None)
        if (
            task is None
            or type(details.get("taskid")) is not int
            or details["taskid"] != task[0]
            or details.get("taskchain") != "Roguelike"
            or msg != 20003
        ):
            return
        inner = details.get("details")
        if not isinstance(inner, dict):
            return
        boss = task[1].get("kind") == "boss"
        if boss:
            completed = blackflow_boss_stop_reached(details)
        else:
            completed = (
                details.get("what") == "BlackFlowStartRun"
                and inner.get("status") == "completed"
            )
        if completed:
            task[1]["completed"] = True
            save_maa_blackflow_progress(task[1], boss=boss)

    def _record_maa_copilot_callback(self, msg, details, *, paradox=False):
        task_attr = "maa_paradox_task" if paradox else "maa_copilot_task"
        chain = "ParadoxCopilot" if paradox else "Copilot"
        name = "悖论模拟" if paradox else "自动战斗"
        task = getattr(self, task_attr, None)
        if (
            task is None
            or type(details.get("taskid")) is not int
            or details["taskid"] != task[0]
            or details.get("taskchain") != chain
            or msg not in (10000, 10002, 10004)
        ):
            return
        setattr(self, task_attr, None)
        progress = self.maa_paradox_progress if paradox else self.maa_copilot_progress
        if progress.get("key") != task[1]:
            return
        outcome = {10002: "completed", 10000: "failed", 10004: "stopped"}[msg]
        if not self._finish_copilot_item(progress, task[3], outcome, paradox=paradox):
            return
        if msg == 10002:
            self._completed_copilot_attempt = task[3]
            logger.info(
                f"{name}队列第 {task[2] + 1} 项已完成",
                extra={"log_group": "maa-integration"},
            )
        elif msg == 10000:
            logger.warning(
                "%s作业失败，保留进度，等待修改作业或手动调整该项状态",
                name,
                extra={"log_group": "maa-integration"},
            )

    def _maa_sss_run(self, conf):
        from arknights_mower.utils.maa_copilot import queue_key

        # Read the independent record for each dispatch, including after a profile switch.
        progress = load_maa_sss_progress()
        key = queue_key(conf)
        if progress.get("key") != key:
            progress = {"key": key, "next": 0, "completed": 0, "failed": False}
            save_maa_sss_progress(progress)
        self.maa_sss_progress = progress
        return progress

    def _record_maa_sss_callback(self, msg, details):
        task = getattr(self, "maa_sss_task", None)
        if (
            task is None
            or type(details.get("taskid")) is not int
            or details["taskid"] != task["id"]
            or details.get("taskchain") != "SSSCopilot"
        ):
            return
        progress = self.maa_sss_progress
        if (
            progress.get("key"),
            progress.get("next"),
            progress.get("completed"),
        ) != task["position"]:
            return
        if msg == 20003:
            if details.get("what") == "SSSGamePass":
                task["passed"] = True
            elif details.get("what") == "SSSSettlement":
                task["settled"] = True
            return
        if msg not in (10000, 10002, 10004):
            return
        self.maa_sss_task = None
        if msg == 10004:
            return
        if msg == 10002 and task["passed"] and not task["settled"]:
            progress["completed"] += 1
            logger.info(
                f"保全队列第 {progress['next'] + 1} 项已完成 {progress['completed']}/{task['times']} 轮",
                extra={"log_group": "maa-integration"},
            )
            if progress["completed"] >= task["times"]:
                progress["next"] += 1
                progress["completed"] = 0
        else:
            progress["failed"] = True
            logger.warning(
                "保全作业未通关，保留进度，等待修改队列或手动重新执行",
                extra={"log_group": "maa-integration"},
            )
        save_maa_sss_progress(progress)

    def has_maa_daily_tasks(self) -> bool:
        conf = config.conf
        if hasattr(conf, "has_maa_daily_tasks"):
            return conf.has_maa_daily_tasks
        return (
            getattr(conf, "maa_credit_fight", False)
            or (
                getattr(conf, "stage_plan_enable", True)
                and getattr(conf, "stage_plan_runner", "maa") == "maa"
            )
            or (
                getattr(conf, "maa_mall_enable", True)
                and getattr(conf, "maa_mall_mode", "maa") == "maa"
            )
            or (
                getattr(conf, "visit_friend_enable", False)
                and getattr(conf, "visit_friend_mode", "maa") == "maa"
            )
            or has_maa_award_tasks(conf)
        )

    def has_maa_tasks(self) -> bool:
        conf = config.conf
        kind, _, _ = long_task_schedule(conf, self._scheduler_now())
        return (
            self.has_maa_daily_tasks()
            or getattr(conf, "maa_growth_enabled", False)
            or kind in MAA_LONG_TASK_TYPES
        )

    def _maa_refresh_deadline(self):
        """用同一次观测判断禁启时段并返回其结束时间。"""
        from arknights_mower.utils.news_checker import NewsChecker

        now = self._scheduler_now()
        refresh = NewsChecker.get_daily_reset(now).start
        return refresh if now >= refresh - timedelta(minutes=15) else None

    def _defer_maa_event_shop_for_refresh(self, refresh, *, manual=False):
        """将商店保留为独立剩余步骤，不重复执行已完成日常。"""
        if manual:
            pending = self.task
            steps = getattr(pending, "manual_steps", ["maa_event_shop"])
            if steps and steps[0] == "maa_daily":
                steps[0] = "maa_event_shop"
            pending.manual_steps = steps
        else:
            pending = next(
                (
                    task
                    for task in self.tasks
                    if task.type == TaskTypes.DAILY
                    and task.meta_data == "maa_event_shop_refresh"
                ),
                None,
            )
            if pending is None:
                pending = SchedulerTask(
                    time=self._scheduler_now(),
                    task_type=TaskTypes.DAILY,
                    meta_data="maa_event_shop_refresh",
                )
                pending.manual_steps = ["maa_event_shop"]
                self.tasks.append(pending)
        pending.maa_daily_completion_pending = True
        pending.maa_refresh_until = refresh
        self._defer_maa_for_refresh(refresh)
        self._retain_failed_task(
            pending, "等待每日刷新后兑换活动商店", [], dependency=True
        )

    def _defer_maa_for_refresh(self, refresh, *, manual=False):
        """按每日刷新的确定时间恢复 MAA，不改变原任务时间。"""
        if manual:
            self.task.maa_refresh_until = refresh
        if refresh > self._scheduler_now() and not any(
            getattr(task, "meta_data", "") == "maa_daily_refresh"
            and task.time == refresh
            for task in self.tasks
        ):
            self.tasks.append(
                SchedulerTask(time=refresh, meta_data="maa_daily_refresh")
            )
            self.tasks.sort(
                key=lambda task: (
                    bool(getattr(task, "execution_failure", None)),
                    task.time,
                )
            )
        logger.info("每日刷新前 15 分钟不启动 MAA，刷新后继续")
        return False
