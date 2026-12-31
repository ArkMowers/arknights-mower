import pathlib
from contextlib import ExitStack
from datetime import timedelta
from tempfile import TemporaryDirectory
from uuid import uuid4

from arknights_mower.solvers.base_scheduler.maa_parameters import (
    _daily_task_chain,
    _reclamation_params,
    _rogue_params,
)
from arknights_mower.solvers.base_scheduler.maa_session import reset_stage_drop
from arknights_mower.solvers.navigation import NavigationSolver
from arknights_mower.solvers.reclamation_algorithm import ReclamationAlgorithm
from arknights_mower.solvers.record import (
    battle_inventory_active,
    claim_copilot_item,
    save_exception,
    save_maa_sss_progress,
)
from arknights_mower.solvers.secret_front import SecretFront
from arknights_mower.utils import config, maa_control
from arknights_mower.utils.csleep import MowerExit, csleep
from arknights_mower.utils.datetime import format_time
from arknights_mower.utils.device.adb_client.server import SharedADBError
from arknights_mower.utils.device.recovery import DeviceRecoveryError
from arknights_mower.utils.email import send_message
from arknights_mower.utils.log import logger
from arknights_mower.utils.long_task_windows import (
    MAA_LONG_TASK_TYPES,
    long_task_schedule,
)
from arknights_mower.utils.path import temporary_root
from arknights_mower.utils.recognize import Scene
from arknights_mower.utils.scene_recovery import SceneRecoveryExhausted
from arknights_mower.utils.scheduler_task import SchedulerTask


class MaaExecutionMixin:
    """执行 MAA 日常和大型任务，管理任务期限与退出清理。"""

    def maa_plan_solver(
        self,
        tasks="All",
        one_time=False,
        *,
        manual=False,
        long_task=None,
        mall_action=None,
        outer_idle_loop=False,
    ):
        with maa_control.execution(), ExitStack() as run_files:
            result = self._run_maa_plan(
                tasks,
                one_time,
                manual=manual,
                long_task=long_task,
                mall_action=mall_action,
                outer_idle_loop=outer_idle_loop,
                run_files=run_files,
            )
        # 正常休息已经离开 MAA 执行范围，唤醒故障仍交回设备恢复。
        if result is True and not manual and not outer_idle_loop:
            self.rest_until_next_task()
        return result

    def _run_maa_plan(
        self,
        tasks,
        one_time,
        *,
        manual,
        long_task,
        mall_action,
        outer_idle_loop,
        run_files,
    ):
        """按任务期限依次检查日常和大型任务，并在退出时交还设备。"""
        copilot_run = None
        copilot_dir = None
        copilot_token = None
        copilot_conf = None
        copilot_index = None
        paradox = False
        sss_run = None
        blackflow_run = None
        large_task_started = False
        shop_started = False
        daily_all = tasks == "All" and not one_time
        try:
            from arknights_mower.solvers.manual_tasks import (
                long_task_deadline,
                manual_task_deadline,
                resume_dorm_releases,
            )

            def release_copilot_attempt():
                if copilot_token is None:
                    return
                progress = (
                    self.maa_paradox_progress if paradox else self.maa_copilot_progress
                )
                if progress.get("attempt", {}).get("token") == copilot_token:
                    self._finish_copilot_item(
                        progress, copilot_token, "released", paradox=paradox
                    )

            run_files.callback(release_copilot_attempt)
            running_long_task = False
            long_limit = self._scheduler_now() + timedelta(hours=24)

            refresh_deferred = False

            def defer_refresh(refresh):
                nonlocal refresh_deferred
                refresh_deferred = True
                return self._defer_maa_for_refresh(refresh, manual=manual)

            def deadline():
                if manual:
                    return manual_task_deadline(self)
                if running_long_task:
                    return long_task_deadline(self, long_limit)
                return self.tasks[0].time

            def large_task_start_allowed():
                if config.stop_mower.is_set():
                    raise MowerExit
                if (refresh := self._maa_refresh_deadline()) is not None:
                    defer_refresh(refresh)
                    return False
                return (
                    not config.stop_maa.is_set()
                    and (deadline() - self._scheduler_now()).total_seconds() > 30
                )

            if config.stop_mower.is_set():
                raise MowerExit
            if (refresh := self._maa_refresh_deadline()) is not None:
                return defer_refresh(refresh)

            record_execution = not one_time and (
                not manual or tasks == "All" or "Fight" in tasks
            )
            self.drop_send = False
            conf = config.conf
            if (
                not one_time
                and not manual
                and tasks
                and len(self.tasks) > 0
                and (deadline() - self._scheduler_now()).total_seconds() < 300
            ):
                logger.info(
                    "距离下次基建任务不足5分钟，跳过MAA日常任务",
                    extra={"log_group": "maa-integration"},
                )
                return
            if (
                not one_time
                and not manual
                and self.last_execution["maa"] is not None
                and (
                    delta := (
                        timedelta(hours=conf.maa_gap)
                        + self.last_execution["maa"]
                        - self._scheduler_now()
                    )
                )
                > timedelta()
            ):
                logger.info(
                    f"{format_time(delta.total_seconds())}后开始做日常任务",
                    extra={"log_group": "maa-integration"},
                )
            elif not tasks or tasks == "All" and not self.has_maa_daily_tasks():
                logger.info(
                    "没有启用的 MAA 日常任务，跳过日常",
                    extra={"log_group": "maa-integration"},
                )
            else:
                if tasks == "All":
                    tasks = _daily_task_chain(conf)
                if "Fight" in tasks and not one_time:
                    from arknights_mower.solvers.event_rerun import run_event_rerun

                    try:
                        rerun_played = run_event_rerun(self, deadline)
                    except SceneRecoveryExhausted:
                        logger.warning("复刻SS活动的场景恢复次数已用完，结束本轮刷理智")
                        return
                    if rerun_played is not None:
                        if (
                            config.maintenance_recheck.is_set()
                            or (deadline() - self._scheduler_now()).total_seconds()
                            < 300
                        ):
                            return False if manual else None
                        if (refresh := self._maa_refresh_deadline()) is not None:
                            return defer_refresh(refresh)
                self._prepare_maa_daily_queue(tasks, mall_action)
                if (refresh := self._maa_refresh_deadline()) is not None:
                    self.maa_stop()
                    return defer_refresh(refresh)
                if config.stop_mower.is_set():
                    raise MowerExit
                if config.stop_maa.is_set():
                    self.maa_stop()
                    return not manual
                hard_stop = self._run_maa_daily_queue(one_time, deadline)
                if hard_stop and manual:
                    return False
                if hard_stop:
                    self._recover_maa_daily_stop()
                elif record_execution:
                    if daily_all and getattr(
                        getattr(config.conf, "maa_event_shop", None), "enable", False
                    ):
                        shop_started = True
                        if self.run_maa_event_shop(deadline, manual=manual) is False:
                            return False
                    logger.info(
                        "记录MAA 本次执行时间", extra={"log_group": "maa-integration"}
                    )
                    self.last_execution["maa"] = self._scheduler_now()
                    logger.info(
                        self.last_execution["maa"],
                        extra={"log_group": "maa-integration"},
                    )
                    if "Mall" in tasks and self._maa_daily_done("credit_fight"):
                        self.maa_stop(False)
                elif not manual:
                    send_message("MAA单次任务停止", subject="MAA 单次任务停止")
                    if (
                        self.find_next_task(
                            self._scheduler_now() + timedelta(minutes=15)
                        )
                        is None
                    ):
                        logger.debug(
                            "MAA单次任务结束15分钟内没有其他任务，新增单次任务防止漏单",
                            extra={"log_group": "maa-integration"},
                        )
                        self.tasks.insert(0, SchedulerTask(time=self._scheduler_now()))
            conf = config.conf
            now = self._scheduler_now()
            selected_long = long_task
            if not manual:
                selected_long, cutoff, _ = long_task_schedule(conf, now)
                long_limit = min(long_limit, cutoff)
                if (
                    cutoff - now < timedelta(minutes=9)
                    or selected_long == "garrison"
                    or outer_idle_loop
                    and selected_long not in MAA_LONG_TASK_TYPES
                ):
                    selected_long = None
            running_long_task = True
            if selected_long and (refresh := self._maa_refresh_deadline()) is not None:
                return defer_refresh(refresh)
            if selected_long and deadline() - self._scheduler_now() < timedelta(
                seconds=30
            ):
                selected_long = None
            paradox = selected_long == "paradox"
            from arknights_mower.utils.maa_long_task import blackflow_preserved_run

            if (
                selected_long == "rogue"
                and conf.maa_rg_theme == "BlackFlow"
                and blackflow_preserved_run(conf.rogue) is not None
            ):
                blackflow_run = self._maa_blackflow_run(conf.rogue)
                if blackflow_run.get("completed") is True:
                    selected_long = None
            if selected_long in ("copilot", "paradox"):
                from arknights_mower.utils.config_backup import backup_lock

                with backup_lock:
                    copilot_conf = getattr(config.conf, selected_long)
                    copilot_run = self._maa_copilot_run(copilot_conf, paradox=paradox)
            if selected_long == "sss":
                sss_run = self._maa_sss_run(conf.sss)
            if (
                selected_long in ("rogue", "rcl")
                or (
                    sss_run is not None
                    and not sss_run["failed"]
                    and sss_run["next"] < len(conf.sss.scripts)
                )
                or (
                    copilot_run is not None
                    and not copilot_run["failed"]
                    and copilot_run["next"] < len(copilot_conf.scripts)
                )
            ):
                logger.info(
                    "准备开始 MAA 大型任务", extra={"log_group": "maa-integration"}
                )
                send_message("启动 MAA 大型任务", subject="准备启动 MAA 大型任务")
                while True:
                    if config.stop_mower.is_set():
                        raise MowerExit
                    if config.stop_maa.is_set():
                        break
                    if (refresh := self._maa_refresh_deadline()) is not None:
                        return defer_refresh(refresh)
                    if copilot_run is not None:
                        token = uuid4().hex
                        with backup_lock:
                            conf = config.conf
                            if not manual:
                                current_long, cutoff, _ = long_task_schedule(
                                    conf, self._scheduler_now()
                                )
                                if current_long != selected_long:
                                    break
                                long_limit = min(long_limit, cutoff)
                            copilot_conf = getattr(conf, selected_long)
                            claim = claim_copilot_item(
                                copilot_conf, copilot_run["key"], token, paradox=paradox
                            )
                        if claim is None:
                            break
                        copilot_token = token
                        copilot_run = claim
                        copilot_index = claim["next"]
                        if paradox:
                            self.maa_paradox_progress = claim
                        else:
                            self.maa_copilot_progress = claim
                    self.release_maa()
                    if not paradox:
                        self.initialize_maa()
                    if selected_long not in ("sss", "rcl"):
                        from arknights_mower.utils.device.io_budget import (
                            device_io_budget,
                        )

                        large_task_started = True
                        navigation_end = self._scheduler_monotonic() + 60

                        def navigation_remaining():
                            if config.stop_mower.is_set():
                                raise MowerExit
                            if (
                                config.stop_maa.is_set()
                                or (deadline() - self._scheduler_now()).total_seconds()
                                <= 30
                            ):
                                raise InterruptedError
                            seconds = navigation_end - self._scheduler_monotonic()
                            if seconds <= 0:
                                raise TimeoutError("MAA 大型任务启动前导航超时")
                            return min(
                                seconds,
                                (deadline() - self._scheduler_now()).total_seconds()
                                - 30,
                            )

                        try:
                            with device_io_budget(navigation_remaining):
                                target = self._confirm_maa_navigation(
                                    selected_long,
                                    navigation_remaining,
                                    copilot_conf,
                                    copilot_index,
                                )
                        except InterruptedError:
                            break
                        if paradox:
                            self.initialize_maa()
                        if config.stop_mower.is_set():
                            raise MowerExit
                        if (
                            config.stop_maa.is_set()
                            or (deadline() - self._scheduler_now()).total_seconds()
                            <= 30
                        ):
                            break
                    else:
                        self.recog.reset_after_external_control()
                        self.back_to_index()
                    if not large_task_start_allowed():
                        break
                    if selected_long == "rogue":
                        rogue_params = _rogue_params(conf)
                        if not large_task_start_allowed():
                            break
                        task_id = self.MAA.append_task("Roguelike", rogue_params)
                        if (
                            blackflow_run is not None
                            and type(task_id) is int
                            and task_id > 0
                        ):
                            self.maa_blackflow_task = (task_id, blackflow_run)
                    elif selected_long in ("copilot", "paradox"):
                        from arknights_mower.utils.maa_copilot import (
                            build_copilot_params,
                            build_paradox_params,
                        )

                        if paradox:
                            params = build_paradox_params(
                                copilot_conf.scripts[copilot_index], copilot_index
                            )
                        else:
                            if copilot_dir is None:
                                copilot_dir = pathlib.Path(
                                    run_files.enter_context(
                                        TemporaryDirectory(
                                            dir=temporary_root(), prefix="copilot-"
                                        )
                                    )
                                )
                            params = build_copilot_params(
                                copilot_conf, copilot_dir, index=copilot_index
                            )
                            params["copilot_list"][0]["nav_name_override"] = target
                        if not large_task_start_allowed():
                            break
                        task_id = self.MAA.append_task(
                            "ParadoxCopilot" if paradox else "Copilot", params
                        )
                        if not task_id:
                            raise ValueError("MAA 未接受作业，请检查核心版本和作业文件")
                        setattr(
                            self,
                            "maa_paradox_task" if paradox else "maa_copilot_task",
                            (task_id, copilot_run["key"], copilot_index, copilot_token),
                        )
                    elif selected_long == "sss":
                        from arknights_mower.utils.maa_sss import build_sss_params

                        sss_index = sss_run["next"]
                        completed_before = sss_run["completed"]
                        item = conf.sss.scripts[sss_index]
                        params = build_sss_params(item)
                        if self.to_sss(item.type, item.ec):
                            raise ValueError("保全派驻导航失败")
                        if not large_task_start_allowed():
                            break
                        task_id = self.MAA.append_task("SSSCopilot", params)
                        self.maa_sss_task = {
                            "id": task_id,
                            "position": (sss_run["key"], sss_index, completed_before),
                            "times": item.times,
                            "passed": False,
                            "settled": False,
                        }
                    elif selected_long == "rcl":
                        self.to_reclamation(conf.maa_rcl_theme, conf.rcl.mode)
                        rcl_params = _reclamation_params(conf)
                        if not large_task_start_allowed():
                            break
                        self.MAA.append_task("Reclamation", rcl_params)
                    if not large_task_start_allowed():
                        self.maa_stop()
                        break
                    logger.info("启动", extra={"log_group": "maa-integration"})
                    large_task_started = True
                    large_task_interrupted = self._run_maa_large_task(deadline)
                    more_copilot = (
                        copilot_token is not None
                        and copilot_token
                        == getattr(self, "_completed_copilot_attempt", None)
                    )
                    more_sss = (
                        sss_run is not None
                        and (sss_run["next"], sss_run["completed"])
                        != (sss_index, completed_before)
                        and not sss_run["failed"]
                        and sss_run["next"] < len(conf.sss.scripts)
                    )
                    if (
                        (more_copilot or more_sss)
                        and not config.stop_maa.is_set()
                        and not config.stop_mower.is_set()
                        and not large_task_interrupted
                        and deadline() - self._scheduler_now() > timedelta(seconds=30)
                    ):
                        continue
                    break

                if refresh_deferred:
                    return False

            elif not outer_idle_loop:
                if selected_long == "ra":
                    self.back_to_index()
                    ra_solver = ReclamationAlgorithm(self.device, self.recog)
                    try:
                        ra_solver.run(deadline() - self._scheduler_now())
                    finally:
                        resume_dorm_releases(self)
                elif selected_long == "sf":
                    self.back_to_index()
                    sf_solver = SecretFront(self.device, self.recog)
                    try:
                        sf_solver.run(deadline() - self._scheduler_now())
                    finally:
                        resume_dorm_releases(self)

            if not manual and (refresh := self._maa_refresh_deadline()) is not None:
                defer_refresh(refresh)
            self.release_maa()
        except MowerExit:
            maa_control.stop_for_mower_exit(self, large_task_started, shop_started)
            raise
        except (DeviceRecoveryError, SharedADBError):
            try:
                if getattr(self, "MAA", None) is not None:
                    self.maa_stop()
                    logger.info("停止MAA", extra={"log_group": "maa-integration"})
            finally:
                self.release_maa()
            raise
        except Exception as e:
            self._record_maa_plan_failure(sss_run, copilot_run, copilot_token, paradox)
            save_exception(e)
            logger.exception(e, extra={"log_group": "maa-integration"})
            if getattr(self, "MAA", None) is not None:
                try:
                    self.MAA.stop()
                except (MowerExit, DeviceRecoveryError, SharedADBError):
                    raise
                except Exception:
                    logger.exception(
                        "MAA 异常后的任务清理失败，保留原始调用错误",
                        extra={"log_group": "maa-integration"},
                    )
            self.release_maa()
            battle_inventory_active.clear()
            send_message(str(e), "MAA 调用出错", level="ERROR")
            if manual:
                raise
            if large_task_started:
                resume_dorm_releases(self)
                large_task_started = False
            running_long_task = False
            self.recog.last_scene = None
        else:
            battle_inventory_active.clear()
            if large_task_started:
                resume_dorm_releases(self)
                large_task_started = False
        finally:
            if large_task_started:
                resume_dorm_releases(self)
            self.release_maa()
            battle_inventory_active.clear()
        return True

    def _prepare_maa_daily_queue(self, tasks, mall_action):
        send_message("启动MAA", subject="准备启动 MAA")
        self.back_to_index()
        self.initialize_maa()
        for maa_task in tasks:
            if mall_action:
                self.append_maa_task(maa_task, mall_action=mall_action)
            else:
                self.append_maa_task(maa_task)
        self.append_maa_theme_task()

    def _run_maa_daily_queue(self, one_time, deadline):
        """启动已通过检查的日常队列，返回是否因期限或停止请求而中断。"""
        self.MAA.start()
        stop_time = None
        if one_time:
            stop_time = self._scheduler_now() + timedelta(minutes=5)
        else:
            reset_stage_drop()

        logger.info("MAA 启动", extra={"log_group": "maa-integration"})
        hard_stop = False
        while self.MAA.running():
            self.report_maa_progress()
            self.recog.update()
            self.recog.save_screencap(None)
            # 单次任务默认5分钟
            if one_time and stop_time < self._scheduler_now():
                self.maa_stop()
                hard_stop = True
            # 5分钟之前就停止
            elif (
                not one_time
                and (deadline() - self._scheduler_now()).total_seconds() < 300
            ):
                self.maa_stop()
                hard_stop = True
            elif config.stop_maa.is_set() or config.stop_mower.is_set():
                self.maa_stop()
                hard_stop = True
            else:
                self.sleep(5)
        if config.stop_mower.is_set():
            raise MowerExit
        # MAA 运行期间只保存截图，没有连续执行 Mower 场景识别。
        self.recog.reset_after_external_control()
        return hard_stop

    def _recover_maa_daily_stop(self):
        hard_stop_msg = "MAA任务未完成，等待3分钟后按空闲设置处理"
        logger.info(hard_stop_msg, extra={"log_group": "maa-integration"})
        send_message(hard_stop_msg, subject="MAA 任务未完成")
        self.sleep(180)
        next_task = self.find_next_task()
        remaining_time = (
            (next_task.time - self._scheduler_now()).total_seconds()
            if next_task is not None
            else 0
        )
        if self._get_idle_action(remaining_time) not in ("exit", "close"):
            self.device.exit()
            self.device.check_current_focus()
            self.recog.update()
            # 返回游戏主页时完成登录，空闲处理再按设置切回安卓首页。
            self.back_to_index()

    def _confirm_maa_navigation(
        self, selected_long, navigation_remaining, copilot_conf, copilot_index
    ):
        """核实大型任务的起始场景，作业导航成功时返回已确认的关卡名。"""
        target = None
        paradox = selected_long == "paradox"
        self.recog.reset_after_external_control()
        self.back_to_index()
        if paradox:
            ready = self.to_operator_list()
        else:
            self.scene_graph_navigation(Scene.TERMINAL_MAIN)
            navigation_remaining()
            if selected_long == "copilot":
                from arknights_mower.utils.maa_copilot import (
                    copilot_navigation_target,
                )

                target = copilot_navigation_target(copilot_conf.scripts[copilot_index])
                navigator = NavigationSolver(self.device, self.recog)
                ready = navigator.run(target)
                navigation_remaining()
                if ready:
                    ready = navigator.confirm_selected_stage()
                if ready:
                    navigation_remaining()
                    navigator.back()
            else:
                ready = self.scene() == Scene.TERMINAL_MAIN
        navigation_remaining()
        if not ready:
            if paradox:
                raise ValueError("未确认干员列表，未启动悖论模拟")
            if selected_long == "copilot":
                raise ValueError("未确认作业关卡详情，请检查导航关卡名与 Mower AI 配置")
            raise ValueError("未确认终端首页，未启动 MAA 大型任务")
        return target

    def _run_maa_large_task(self, deadline):
        """运行已加入队列的大型任务，返回是否在执行中让出设备。"""
        large_task_interrupted = False
        self.MAA.start()
        while self.MAA.running():
            csleep(5)
            if config.stop_mower.is_set():
                raise MowerExit
            self.report_maa_progress()
            self.recog.update()
            self.recog.save_screencap(None)
            if config.stop_mower.is_set():
                raise MowerExit
            if (
                deadline() - self._scheduler_now() < timedelta(seconds=30)
                or config.stop_maa.is_set()
            ):
                self.maa_stop()
                large_task_interrupted = True
                break
        if config.stop_mower.is_set():
            raise MowerExit
        self.recog.reset_after_external_control()
        return large_task_interrupted

    def _record_maa_plan_failure(self, sss_run, copilot_run, copilot_token, paradox):
        if sss_run is not None:
            sss_run["failed"] = True
            try:
                save_maa_sss_progress(sss_run)
            except Exception:
                logger.exception(
                    "保存 MAA 保全派驻进度失败",
                    extra={"log_group": "maa-integration"},
                )
        if copilot_token is not None:
            try:
                self._finish_copilot_item(
                    copilot_run, copilot_token, "failed", paradox=paradox
                )
            except Exception:
                logger.exception(
                    "保存 MAA 自动战斗作业进度失败",
                    extra={"log_group": "maa-integration"},
                )
