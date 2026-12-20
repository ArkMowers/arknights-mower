import copy
import os
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from threading import Event, Lock, Timer
from typing import TYPE_CHECKING

from arknights_mower.data import base_room_list
from arknights_mower.utils import config, rapidocr
from arknights_mower.utils.activity_observations import restore_observations
from arknights_mower.utils.crash_recovery import is_memory_error
from arknights_mower.utils.csleep import MowerExit, cancellation_scope, csleep
from arknights_mower.utils.csv_utils import EmptyDataError, read_csv_rows
from arknights_mower.utils.datetime import get_server_time
from arknights_mower.utils.depot import 创建csv, 创建json
from arknights_mower.utils.device.application import (
    RECOVERABLE_DEVICE_ERRORS,
    create_device_control,
)
from arknights_mower.utils.device.recovery import wait_for_recovery
from arknights_mower.utils.device.touch_backend import TouchFailure
from arknights_mower.utils.log import logger
from arknights_mower.utils.long_task_windows import long_task_schedule
from arknights_mower.utils.news_checker import MaintenanceInfo, NewsChecker
from arknights_mower.utils.operators import Operator
from arknights_mower.utils.path import get_path
from arknights_mower.utils.resource_pkg import (
    refresh_resource_at_boundary,
    resource_task_session,
)
from arknights_mower.utils.scene import Scene
from arknights_mower.utils.scene_recovery import (
    SceneRecoveryExhausted,
    SceneRestartBudget,
    scene_restart_scope,
)
from arknights_mower.utils.scheduler_task import (
    MAINTENANCE_TASK_TYPES,
    find_next_task,
    merge_restored_waiting_shifts,
    protect_priority_tasks,
    retain_mastery_backup_tasks,
    staffing_recognizer,
)

if TYPE_CHECKING:
    from arknights_mower.solvers.base_schedule import BaseSchedulerSolver

base_scheduler = None
_startup_maintenance_tasks = ()
_manual_pause = None
_manual_pause_lock = Lock()


def get_manual_pause():
    with _manual_pause_lock:
        if _manual_pause is None or _manual_pause[1].is_set():
            return None
        info, _ = _manual_pause
        return {"id": info.announcement_id, "end": info.end.astimezone().isoformat()}


def cancel_manual_pause(pause_id):
    with _manual_pause_lock:
        if _manual_pause is None or _manual_pause[0].announcement_id != pause_id:
            return False
        _manual_pause[1].set()
        return True


def _wait_for_maintenance(info, scheduler, remaining_time):
    global _manual_pause
    pause = (info, Event()) if info.manual else None
    if pause is not None:
        with _manual_pause_lock:
            _manual_pause = pause
    try:
        if scheduler is None:

            def cancelled():
                return config.stop_mower.is_set() or (
                    pause is not None and pause[1].is_set()
                )

            try:
                with cancellation_scope(cancelled):
                    csleep(remaining_time)
            except MowerExit:
                if config.stop_mower.is_set() or pause is None or not pause[1].is_set():
                    return True
        else:
            scheduler.handle_idle_action(remaining_time)
            options = {"cancelled": pause[1].is_set} if pause is not None else {}
            scheduler._idle_sleep(remaining_time, allow_wakeup=False, **options)
        return False
    finally:
        if pause is not None:
            if pause[1].is_set():
                tasks = (
                    scheduler.tasks
                    if scheduler is not None
                    else _startup_maintenance_tasks
                )
                for task in list(tasks):
                    if (
                        task.type in MAINTENANCE_TASK_TYPES
                        and task.maintenance_info.announcement_id
                        == info.announcement_id
                    ):
                        tasks.remove(task)
                logger.info("已取消本次闪断暂停，继续执行待办任务")
            with _manual_pause_lock:
                if _manual_pause is pause:
                    _manual_pause = None


def _manual_maintenances():
    from arknights_mower.utils.scheduler_task import MAINTENANCE_TASK_TYPES

    tasks = base_scheduler.tasks if base_scheduler else _startup_maintenance_tasks
    windows = [
        task.maintenance_info for task in tasks if task.type in MAINTENANCE_TASK_TYPES
    ]
    if base_scheduler is None:
        # 启动时先等完闪断，不登录补做准备；原队列仍保留未完成责任。
        windows = [
            replace(info, preparation_pending=False)
            if info.update_type == "hot"
            else info
            for info in windows
        ]
    return windows


NewsChecker.manual_maintenance_provider = staticmethod(_manual_maintenances)

device_control = create_device_control()
_maintenance_timer = None
_maintenance_timer_key = None
_maintenance_timer_lock = Lock()
_notified_maintenance_ids = set()
_flash_probe_ids = set()


def _close_device_session():
    if device_control.shutdown_requested:
        # Application shutdown joins this worker before restoring preparation.
        return device_control.status()
    result = device_control.close()
    if not result.ok:
        logger.error(f"关闭设备会话失败：{result.error.message}")
    return result


_ADB_CONNECTION_FAILURES = {
    "Can't start adb server",
    "ADB server is not working",
    "Device connection failure",
}


def _is_adb_connection_failure(error: Exception) -> bool:
    return isinstance(error, ConnectionError) or (
        isinstance(error, RuntimeError) and str(error) in _ADB_CONNECTION_FAILURES
    )


def _stop_for_major_update(info: MaintenanceInfo):
    """Stop the automation thread and tell the user to update the game client."""
    from arknights_mower.solvers.record import save_current_state
    from arknights_mower.utils.email import send_message

    message = (
        "检测到明日方舟大版本更新，Mower 已停止运行。\n"
        "本次维护需要更新游戏客户端，请完成更新后再启动 Mower。\n"
        f"维护时间：{info.start:%Y-%m-%d %H:%M} - {info.end:%Y-%m-%d %H:%M}\n"
        f"官方公告：{info.url}"
    )
    with _maintenance_timer_lock:
        notify = info.announcement_id not in _notified_maintenance_ids
        _notified_maintenance_ids.add(info.announcement_id)
    logger.warning(message)
    try:
        # A client update always needs human intervention, so it must also pass
        # configurations that only deliver ERROR-level notifications.
        if notify:
            send_message(message, subject="明日方舟客户端需要更新", level="ERROR")
    except Exception:
        logger.exception("发送明日方舟客户端更新提醒失败")
    finally:
        try:
            save_current_state()
        finally:
            config.stop_mower.set()


def _save_manual_update_state(info: MaintenanceInfo, saved_state):
    from arknights_mower.solvers.record import save_current_state, save_state_to_db
    from arknights_mower.utils.scheduler_task import MAINTENANCE_TASK_TYPES

    restored = base_scheduler is not None and getattr(
        base_scheduler, "_state_restore_complete", True
    )
    tasks = base_scheduler.tasks if restored else saved_state.get("tasks", [])
    original = list(tasks)
    if not info.restart_after_update:
        tasks[:] = [
            task
            for task in tasks
            if task.type not in MAINTENANCE_TASK_TYPES
            or task.maintenance_info.announcement_id != info.announcement_id
        ]
    try:
        if restored:
            saved = save_current_state()
        elif not info.restart_after_update:
            saved = save_state_to_db({**saved_state, "tasks": tasks})
        else:
            return
        if not saved:
            raise RuntimeError("停服更新前保存任务状态失败，请检查数据库后手动启动")
    except Exception:
        tasks[:] = original
        raise


def _cancel_maintenance_timer():
    global _maintenance_timer, _maintenance_timer_key
    with _maintenance_timer_lock:
        if _maintenance_timer is not None:
            _maintenance_timer.cancel()
        _maintenance_timer = None
        _maintenance_timer_key = None


def _arm_maintenance_timer(
    info: MaintenanceInfo, now=None, *, major_info=None, announced_info=None
):
    """Wake for threshold activation, then react exactly when maintenance starts."""
    global _maintenance_timer, _maintenance_timer_key
    now = now or datetime.now()
    events = [(info.start, "maintenance", info)] if now < info.start else []
    for major in (major_info or info, announced_info):
        if major is None or major.update_type != "major":
            continue
        if now < major.start:
            events.append((major.start, "maintenance", major))
        threshold_at = major.start - timedelta(
            hours=config.conf.version_update_threshold_advance_hours
        )
        if now < threshold_at:
            events.append((threshold_at, "threshold", major))
    if not events:
        return
    target, action, owner = min(
        events, key=lambda event: (event[0], event[1] == "threshold", event[2].manual)
    )
    delay = (target - now).total_seconds()
    key = (owner.announcement_id, target, action)
    with _maintenance_timer_lock:
        if _maintenance_timer_key == key and _maintenance_timer is not None:
            return
        if _maintenance_timer is not None:
            _maintenance_timer.cancel()

        def begin_maintenance():
            global _maintenance_timer, _maintenance_timer_key
            with _maintenance_timer_lock:
                if _maintenance_timer_key != key:
                    return
                _maintenance_timer = None
                _maintenance_timer_key = None
            if (
                action == "maintenance"
                and owner.update_type == "major"
                and not owner.manual
            ):
                _stop_for_major_update(owner)
            else:
                _arm_maintenance_timer(
                    info, major_info=major_info, announced_info=announced_info
                )
                config.maintenance_recheck.set()
                config.wake_scheduler.set()

        timer = Timer(delay, begin_maintenance)
        timer.daemon = True
        _maintenance_timer = timer
        _maintenance_timer_key = key
        timer.start()
        action_name = (
            "启用版本维护心情阈值" if action == "threshold" else "响应服务器维护"
        )
        logger.info(
            f"已安排在 {target:%Y-%m-%d %H:%M} {action_name}",
            extra={"log_group": "base-scheduler"} if action == "threshold" else None,
        )


def _apply_version_update_resting_threshold(info, scheduler, now=None):
    """Hot-apply the effective threshold to active and future plan switches."""
    if scheduler is None:
        return False
    now = now or datetime.now()
    advance = timedelta(hours=config.conf.version_update_threshold_advance_hours)
    active = (
        info is not None
        and info.update_type == "major"
        and info.start - advance <= now < info.start
    )
    desired = (
        config.conf.version_update_resting_threshold
        if active
        else config.conf.resting_threshold
    )
    targets = []
    global_plan = getattr(scheduler, "global_plan", None)
    if isinstance(global_plan, dict):
        default_plan = global_plan.get("default_plan")
        if default_plan is not None:
            targets.append(default_plan.config)
        targets.extend(plan.config for plan in global_plan.get("backup_plans", []))
    op_data = getattr(scheduler, "op_data", None)
    if op_data is not None and getattr(op_data, "config", None) is not None:
        targets.append(op_data.config)
    changed = False
    for target in targets:
        group_thresholds = config.conf.group_resting_thresholds
        override = desired if active else None
        if (
            getattr(target, "group_resting_thresholds", {}) != group_thresholds
            or getattr(target, "resting_threshold_override", None) != override
        ):
            changed = True
        target.group_resting_thresholds = dict(group_thresholds)
        target.resting_threshold_override = override
        if target.resting_threshold != desired:
            target.resting_threshold = desired
            changed = True
    if changed:
        label = "版本维护" if active else "日常"
        logger.info(
            f"已即时应用{label}心情阈值：{desired:.0%}",
            extra={"log_group": "base-scheduler"},
        )
    return changed


def _has_recent_task(scheduler, reference_time, window_minutes=10):
    if scheduler is None:
        return False
    deadline = reference_time + timedelta(minutes=window_minutes)
    tasks = getattr(scheduler, "tasks", None)
    try:
        iterator = iter(tasks)
    except TypeError:
        return False
    for task in iterator:
        task_time = getattr(task, "time", None)
        if isinstance(task_time, datetime) and task_time <= deadline:
            return True
    return False


def _handle_maintenance(
    info: MaintenanceInfo, scheduler, now=None
) -> bool | MaintenanceInfo:
    """Return manual downtime to the worker host for a stopped, scheduled restart."""
    now = now or datetime.now()
    if not info.active_at(now):
        return False
    announced = NewsChecker.get_maintenance()
    if (
        info.manual
        and announced is not None
        and announced.update_type == "major"
        and announced.active_at(now)
    ):
        _stop_for_major_update(announced)
        return True
    if info.update_type == "major" and not info.manual:
        _stop_for_major_update(info)
        return True
    if (
        info.manual
        and info.prepare
        and scheduler is not None
        and not scheduler._prepare_manual_maintenance(info)
    ):
        return False
    if info.update_type == "major" and info.manual:
        config.stop_mower.set()
        return info
    if now >= info.resume_at:
        return False

    flash_probe_at = min(info.end, info.start + timedelta(minutes=2))
    flash_probe_pending = False
    if not info.manual and info.is_flash_update and not info.allows_early_login:
        if info.announcement_id in _flash_probe_ids:
            return False
        probe_reference = max(now, flash_probe_at)
        if _has_recent_task(scheduler, probe_reference):
            if now >= flash_probe_at:
                _flash_probe_ids.add(info.announcement_id)
                logger.info("闪断更新已进行 2 分钟且有近期任务，尝试进入游戏一次")
                return False
            resume_at = flash_probe_at
            flash_probe_pending = True
        else:
            resume_at = info.end
    else:
        resume_at = info.resume_at
    next_server_update = min(
        (
            candidate
            for candidate in [announced, *NewsChecker.get_manual_maintenances(now)]
            if candidate is not None
            and candidate.update_type == "major"
            and now <= candidate.start <= resume_at
        ),
        key=lambda candidate: (candidate.start, candidate.manual),
        default=None,
    )
    if next_server_update is not None:
        resume_at = next_server_update.start
        flash_probe_pending = False
    remaining_time = (resume_at - now).total_seconds()
    logger.info("==============================================")
    logger.info("ザ・ワールド！時よ止まれ！！（The World!~ 时间暂停！）——DIO")
    logger.info("WRYYYYYYYYYYYYYYYYYYYYYYYYYYYYYYYYYYYYYYYYYYYY!")
    logger.info("服务器维护/热更新中，DIO大人已为你暂停一切行动。")
    logger.info("==============================================")
    if _wait_for_maintenance(info, scheduler, remaining_time):
        return True
    if next_server_update is not None:
        return _handle_maintenance(next_server_update, scheduler)
    if flash_probe_pending:
        _flash_probe_ids.add(info.announcement_id)
    logger.info("时间开始流动了……DIO大人贴心为你重启时间！")
    return False


def _wait_before_early_login_retry(now=None):
    """Wait out a failed flash probe or retry early downtime entry in five minutes."""
    now = now or datetime.now()
    info = NewsChecker.get_effective_maintenance()
    if (
        info is not None
        and info.is_flash_update
        and not info.allows_early_login
        and info.announcement_id in _flash_probe_ids
        and now < info.end
    ):
        delay = (info.end - now).total_seconds()
        logger.warning("闪断更新提前尝试未成功，等待公告结束后恢复")
        try:
            csleep(delay)
        except MowerExit:
            pass
        return True
    if (
        info is None
        or not info.allows_early_login
        or not (info.resume_at <= now < info.end)
    ):
        return False
    delay = min(300, (info.end - now).total_seconds())
    logger.warning(f"停机维护可能尚未提前开服，{delay / 60:g} 分钟后再次尝试进入游戏")
    try:
        csleep(delay)
    except MowerExit:
        pass
    return True


def _read_depot_scan_timestamp(path):
    try:
        _, rows = read_csv_rows(path)
        return int(rows[-1][0])
    except (EmptyDataError, IndexError, ValueError):
        return None


# 执行自动排班
def main(saved_state, *, preparation_serial=None):
    global base_scheduler, _startup_maintenance_tasks
    config.maintenance_recheck.clear()
    try:
        with (
            device_control.run(preparation_serial=preparation_serial),
            resource_task_session(),
        ):
            result = _main(saved_state)
            if isinstance(result, MaintenanceInfo):
                _save_manual_update_state(result, saved_state)
            return result
    except Exception:
        if base_scheduler is not None and getattr(
            base_scheduler, "_state_restore_complete", False
        ):
            try:
                from arknights_mower.solvers.record import save_current_state

                save_current_state()
            except Exception:
                logger.exception("工作线程退出前保存运行缓存失败，保留原缓存")
        raise
    finally:
        _close_device_session()
        _cancel_maintenance_timer()
        base_scheduler = None
        _startup_maintenance_tasks = ()


def _main(saved_state):
    global _startup_maintenance_tasks

    _startup_maintenance_tasks = saved_state.get("tasks", ()) if saved_state else ()
    logger.info("开始运行Mower")
    from arknights_mower.utils.recycling_report import start_recycling_reports

    start_recycling_reports()
    while (maintenance := NewsChecker.get_effective_maintenance()) is not None:
        _arm_maintenance_timer(
            maintenance,
            major_info=NewsChecker.get_major_maintenance(),
            announced_info=NewsChecker.get_maintenance(),
        )
        # Check before connecting to the game. A Mower started during maintenance
        # may otherwise fail device/game initialization before reaching the loop.
        if result := _handle_maintenance(maintenance, None):
            return result
        if not (maintenance.manual and maintenance.start <= datetime.now()):
            break
    rapidocr.initialize_ocr()
    data = None
    if saved_state != {}:
        data = saved_state
    return simulate(data)


def initialize(
    tasks: list,
    scheduler: "BaseSchedulerSolver | None" = None,
    *,
    connection_retries: int = 3,
) -> "BaseSchedulerSolver":
    if scheduler:
        scheduler.handle_error(True)
        return scheduler

    if not device_control.run_active:
        _close_device_session().unwrap()
    try:
        device = device_control.start(connection_retries=connection_retries).unwrap()
        return _initialize_scheduler(tasks, device)
    except BaseException:
        _close_device_session()
        raise


def _initialize_scheduler(tasks, device):
    from arknights_mower.solvers.base_schedule import BaseSchedulerSolver

    base_scheduler = BaseSchedulerSolver(device=device)
    base_scheduler._state_restore_complete = False
    from arknights_mower.utils.operators import build_global_plan

    plan, source_plan = build_global_plan(include_source=True)

    logger.debug(plan)
    base_scheduler.global_plan = plan
    base_scheduler.source_plan = source_plan
    base_scheduler.tasks = tasks
    base_scheduler.enable_party = config.conf.enable_party == 1  # 是否使用线索
    base_scheduler.leifeng_mode = config.conf.leifeng_mode == 1  # 是否有额外线索就送出
    # 干员宿舍回复阈值
    # 高效组心情低于 UpperLimit  * 阈值 (向下取整)的时候才会会安排休息
    base_scheduler.last_room = ""
    # logger.info("宿舍黑名单：" + str(plan_config.free_blacklist))
    # 估计没用了
    base_scheduler.MAA = None
    base_scheduler.error = False
    base_scheduler.drone_room = (
        None if config.conf.drone_room == "" else config.conf.drone_room
    )
    # 关闭游戏次数计数器
    base_scheduler.task_count = 0

    return base_scheduler


def _resume_device_dispatch(scheduler=None, failure=None):
    if is_memory_error(failure):
        raise failure
    uncertain = isinstance(failure, TouchFailure) and failure.delivery_unknown
    abandon_old_session = uncertain
    if uncertain and scheduler is not None:
        scheduler._process_recovery_occurred_at = datetime.now().isoformat()

    def resume():
        nonlocal abandon_old_session
        if device_control.shutdown_requested or config.stop_mower.is_set():
            raise MowerExit
        if abandon_old_session:
            # Keep the existing owner if cleanup is temporarily unsuccessful.
            # A new session never reuses the interrupted touch callback.
            device_control.close().unwrap()
            abandon_old_session = False
        device = device_control.recover().unwrap()
        if scheduler is not None:
            scheduler.device = device
            scheduler._simulator_closed_for_idle = False
            scheduler.recog.device = device
            if uncertain or getattr(scheduler, "_idle_observation_pending", False):
                from arknights_mower.solvers.base_schedule import BaseSchedulerSolver

                BaseSchedulerSolver._complete_idle_observation(scheduler)
            else:
                scheduler.recog.update()
        return device

    csleep(30)
    device = wait_for_recovery(resume, retry_errors=RECOVERABLE_DEVICE_ERRORS)
    if uncertain and scheduler is not None:
        from arknights_mower.utils.crash_recovery import observe_scheduler

        logger.warning("输入结果不确定：保留任务与补偿，重新观察后由原任务流程接续")
        while not config.stop_mower.is_set():
            try:
                observe_scheduler(scheduler)
                return device
            except MowerExit:
                raise
            except Exception as exc:
                if is_memory_error(exc):
                    raise
                logger.exception("输入中断后的观察暂未完成，稍后自动重试")
                csleep(30)
                device = wait_for_recovery(
                    resume, retry_errors=RECOVERABLE_DEVICE_ERRORS
                )
        raise MowerExit
    return device


def _next_scheduler_task():
    return find_next_task(base_scheduler.tasks, op_data=base_scheduler.op_data)


@dataclass
class _StartupSceneRecovery:
    restart_budget: SceneRestartBudget = field(default_factory=SceneRestartBudget)
    requires_home_confirmation: bool = False


def _recover_startup_scene(scheduler, recovery):
    from arknights_mower.utils.recognize import RecognizeError
    from arknights_mower.utils.solver import StrategyError

    try:
        with scene_restart_scope(recovery.restart_budget):
            if (
                not recovery.requires_home_confirmation
                and scheduler.scene() != Scene.UNKNOWN
            ):
                return True
            recovery.requires_home_confirmation = True
            scheduler.scene_graph_navigation(Scene.INDEX, restart_on_unknown=True)
            if scheduler.scene() == Scene.INDEX:
                return True
    except SceneRecoveryExhausted:
        pass
    except (RecognizeError, StrategyError) as exc:
        if not recovery.requires_home_confirmation:
            raise
        logger.debug("启动导航未完成：%s", exc)
    from arknights_mower.utils.email import send_message

    try:
        send_message(
            "启动导航未能确认游戏首页，本次自动化未启动，待执行任务已保留。\n"
            "请手动回到游戏首页后再点击「开始」。",
            subject="Mower 启动失败",
            level="ERROR",
            archive_screenshots=True,
            screenshot_source=scheduler.device,
        )
    except Exception:
        logger.exception("准备启动失败邮件通知时出错")
    return False


def simulate(saved):
    """
    具体调用方法可见各个函数的参数说明
    """
    logger.info("已载入全局配置空间")
    tasks = (
        [
            task
            for task in saved.get("tasks", [])
            if not getattr(task, "mood_control_event", None)
        ]
        if saved
        else []
    )
    connection_retries = 1
    global base_scheduler
    if config.stop_mower.is_set():
        return
    startup_scene_recovery = _StartupSceneRecovery()
    success = False
    while not success:
        try:
            if config.stop_mower.is_set():
                raise MowerExit
            base_scheduler = initialize([], connection_retries=connection_retries)
            if saved and saved.get("_restart_game"):
                base_scheduler.restart_game()
                saved["_restart_game"] = False
            elif not (
                saved and saved.get("_process_crash_recovery")
            ) and not _recover_startup_scene(base_scheduler, startup_scene_recovery):
                return
            base_scheduler._process_recovery_occurred_at = (
                saved.get("_process_crash_occurred_at") if saved else None
            )
            # saved 为空表示没有可载入的运行缓存。此时干员 current_room 尚未读取，
            # 首轮任务开始前必须暂缓副表判断，避免把“未知”误判成“不在工作”。
            base_scheduler.defer_backup_plan_until_mood_read = (
                not saved
                or bool(saved.get("_process_crash_recovery"))
                or bool(saved.get("initial_mood_pending", False))
                or config.conf.automatic_rescue_enable
                or config.conf.test_mood_calculation
                or bool(saved and saved.get("automatic_rescue_state"))
            )
            # 同一调度器重新启动时，上一轮的充能检查不能替代本次巡检。
            base_scheduler._initial_fia_checked = False
            base_scheduler._update_replan_pending = bool(
                saved and saved.get("_update_replan")
            )
            base_scheduler._initial_staffing_pending = (
                not saved
                or bool(saved.get("_process_crash_no_snapshot"))
                or bool(saved.get("initial_staffing_pending", False))
            )
            base_scheduler._initial_mood_refresh_rooms = set(
                saved.get("initial_mood_refresh_rooms", ()) if saved else ()
            ) | set(saved.get("initial_mood_probe_layout", {}) if saved else {})
            startup_mastery_read = False
            if config.conf.mastery_enabled:
                from arknights_mower.utils.mastery_db import get_reconcile_plans

                startup_mastery_read = bool(get_reconcile_plans())
                if startup_mastery_read:
                    base_scheduler._initial_mood_refresh_rooms.add("train")
            if config.conf.test_mood_calculation:
                # 重启及首次启用都先核实实际驻员，计算快照不能替代启动实读。
                base_scheduler._initial_mood_refresh_rooms.update(
                    room for room in base_room_list if not room.startswith("gaming")
                )
            success = True
        except RECOVERABLE_DEVICE_ERRORS as exc:
            try:
                _resume_device_dispatch(failure=exc)
            except MowerExit:
                return
            continue
        except MowerExit:
            return
        except Exception as e:
            if is_memory_error(e):
                raise
            logger.exception(e)
            if config.stop_mower.is_set():
                return
            if _wait_before_early_login_retry():
                if config.stop_mower.is_set():
                    return
                connection_retries = 3
                continue
            # Session startup owns the shared recovery budget. Initialization
            # failures (including recognition errors) must not open a new one.
            raise
    # base_scheduler.仓库扫描() #别删了 方便我找
    validation_msg = base_scheduler.initialize_operators()
    if validation_msg is not None:
        logger.error(validation_msg, extra={"log_group": "base-scheduler"})
        return
    validation_msg = base_scheduler.op_data.validate_backup_plans(max_seconds=5)
    if validation_msg.get("status") == "incomplete":
        logger.warning(
            f"排班校验未完成: {validation_msg['message']}",
            extra={"log_group": "base-scheduler"},
        )
    elif not validation_msg["success"]:
        logger.error(
            f"排班验证失败: {validation_msg['message']}",
            extra={"log_group": "base-scheduler"},
        )
        return
    _apply_version_update_resting_threshold(
        NewsChecker.get_major_maintenance(), base_scheduler
    )
    if saved and not saved.get("_process_crash_no_snapshot"):
        try:
            for k, v in saved["operators"].items():
                if k not in base_scheduler.op_data.operators:
                    base_scheduler.op_data.add(Operator(k, ""))
                    # 只复制心情数据
                base_scheduler.op_data.select_group_binding(k, v.group)
                base_scheduler.op_data.operators[k].mood = v.mood
                base_scheduler.op_data.operators[k].time_stamp = v.time_stamp
                base_scheduler.op_data.operators[k].depletion_rate = v.depletion_rate
                base_scheduler.op_data.operators[k].current_room = v.current_room
                base_scheduler.op_data.operators[k].current_index = v.current_index
                base_scheduler.op_data.operators[k].dorm_position_version = getattr(
                    v, "dorm_position_version", 0
                )
                base_scheduler.op_data.operators[k].dorm_recovery_room = getattr(
                    v, "dorm_recovery_room", ""
                )
                base_scheduler.op_data.operators[k].dorm_recovery_index = getattr(
                    v, "dorm_recovery_index", -1
                )
                base_scheduler.op_data.operators[k].resting_from_train = getattr(
                    v, "resting_from_train", False
                )
                for attr, default in (
                    ("mood_is_prediction", False),
                    ("rest_mood_release_limit", None),
                    ("dorm_mood_fallback", ""),
                    ("dorm_mood_peers", {}),
                    ("idle_rest_check", None),
                    ("temporary_dorm_fill", False),
                    ("recall_work_rate", None),
                    ("recall_work_rate_checked", False),
                    ("dorm_recovery_attempt", None),
                    ("dorm_recovery_roster", ()),
                    ("dorm_roommate_roster", ()),
                    ("dorm_recipient_roster", getattr(v, "dorm_recovery_roster", ())),
                ):
                    setattr(
                        base_scheduler.op_data.operators[k],
                        attr,
                        copy.deepcopy(getattr(v, attr, default)),
                    )
                base_scheduler.op_data.operators[k].dorm_recovery_fixed = getattr(
                    v, "dorm_recovery_fixed", ()
                )
            if saved.get("calculated_mood") is not None:
                from arknights_mower.utils.calculated_mood import CalculatedMood

                restored_mood = CalculatedMood()
                restored_mood.__dict__.update(copy.deepcopy(saved["calculated_mood"]))
                base_scheduler.op_data.mood_model = restored_mood.restore()
            if base_scheduler.op_data.mood_calculation_enabled:
                for operator in base_scheduler.op_data.operators.values():
                    operator._mood_model = base_scheduler.op_data.mood_model
            base_scheduler.op_data.restore_group_shift_state(
                saved.get("group_shift_state"),
                saved.get("group_recovery_full_members"),
                saved.get("group_recovery_return_time"),
            )
            base_scheduler.op_data.urgent_recovery_supporters = copy.deepcopy(
                saved.get("urgent_recovery_supporters", {})
            )
            base_scheduler.backup_group_task_issued = set(
                saved.get("backup_group_task_issued", ())
            )
            restored_predecessors = {}
            base_scheduler.waiting_group_shifts = merge_restored_waiting_shifts(
                saved.get("waiting_group_shifts", []),
                replacements=restored_predecessors,
            )
            from arknights_mower.utils.config.plan import migrate_backup_tasks

            retired_backups = (
                bool(saved.get("rescue_state"))
                or config.retired_backup_migrated
                or bool(
                    set(saved.get("backup_plan_names", []))
                    - {backup.name for backup in base_scheduler.op_data.backup_plans}
                )
            )

            def migrate_task(task):
                return migrate_backup_tasks(
                    [task],
                    saved.get("backup_plan_names", []),
                    [backup.name for backup in base_scheduler.op_data.backup_plans],
                    config.retired_backup_indices,
                    retired=retired_backups,
                )

            waiting = []
            for task in base_scheduler.waiting_group_shifts:
                migrated = migrate_task(task)
                if not migrated:
                    for identity, owner in restored_predecessors.items():
                        if owner is task:
                            restored_predecessors[identity] = None
                    continue
                if hasattr(task, "backup_shift_conditions"):
                    task.backup_shift_conditions = migrated[0].backup_shift_conditions
                waiting.append(task)
            base_scheduler.waiting_group_shifts = waiting
            restored_tasks, restored_pairs = [], []
            for task in tasks:
                if id(task) in restored_predecessors and hasattr(
                    task, "group_shift_waiting"
                ):
                    continue
                migrated = migrate_task(task)
                restored_predecessors[id(task)] = migrated[0] if migrated else None
                if migrated:
                    restored_pairs.append((task, migrated[0]))
                    restored_tasks.extend(migrated)
            base_scheduler.tasks = restored_tasks
            restored_pairs.extend(
                (task, task) for task in base_scheduler.waiting_group_shifts
            )
            # 仅由专精引用的前置也经过相同迁移，退役判定不能因离开队列而丢失。
            pending = [
                previous
                for original, _ in restored_pairs
                for previous in getattr(original, "mastery_backup_predecessors", ())
            ]
            while pending:
                original = pending.pop()
                if id(original) in restored_predecessors:
                    continue
                migrated = migrate_task(original)
                restored_predecessors[id(original)] = migrated[0] if migrated else None
                if migrated:
                    restored_pairs.append((original, migrated[0]))
                    pending.extend(getattr(original, "mastery_backup_predecessors", ()))
            for original, task in restored_pairs:
                for attribute in (
                    "group_shift_predecessors",
                    "product_shift_predecessors",
                    "mastery_backup_predecessors",
                ):
                    if hasattr(original, attribute):
                        setattr(
                            task,
                            attribute,
                            tuple(
                                restored
                                for previous in getattr(original, attribute)
                                if (
                                    restored := restored_predecessors.get(
                                        id(previous), previous
                                    )
                                )
                                is not None
                            ),
                        )
            retain_mastery_backup_tasks(
                base_scheduler.tasks, base_scheduler.waiting_group_shifts
            )
            base_scheduler.op_data.restore_dorm_state(
                saved["dorm"],
                group_transitions=base_scheduler._pending_group_transitions(),
            )
            base_scheduler.op_data.facility_states = copy.deepcopy(
                saved.get("facility_states", {})
            )
            base_scheduler.op_data.room_observations = copy.deepcopy(
                saved.get("room_observations", {})
            )
            base_scheduler.op_data.recall_recovery_rates = copy.deepcopy(
                saved.get("recall_recovery_rates", {})
            )
            base_scheduler.emergency_state = copy.deepcopy(
                saved.get("automatic_rescue_state")
            )
            if isinstance(base_scheduler.emergency_state, dict):
                base_scheduler._emergency_validate_state()
                state = base_scheduler.emergency_state
                previous = dict(
                    zip(
                        state.get("handoff_names", state["backup_names"]),
                        state.get("handoff_conditions", state["frozen_conditions"]),
                    )
                )
                names = [backup.name for backup in base_scheduler.op_data.backup_plans]
                error = base_scheduler.op_data.swap_plan(
                    [previous.get(name, False) for name in names], refresh=True
                )
                if error:
                    raise ValueError(error)
            base_scheduler.op_data.idle_dorm_search_exhausted = saved.get(
                "idle_dorm_search_exhausted", False
            )
            base_scheduler.op_data.idle_dorm_release_suspended = saved.get(
                "idle_dorm_release_suspended", False
            )
            base_scheduler.op_data.idle_dorm_release_observations = saved.get(
                "idle_dorm_release_observations"
            )
            base_scheduler.op_data.idle_dorm_search_stopped_at = saved.get(
                "idle_dorm_search_stopped_at"
            )
            base_scheduler.party_time = saved["party_time"]
            base_scheduler.maa_copilot_progress = dict(
                saved.get("maa_copilot_progress", {})
            )
            base_scheduler.daily_visit_friend = saved["daily_visit_friend"]
            base_scheduler.maa_daily_completed = dict(
                saved.get("maa_daily_completed", {})
            )
            base_scheduler.annihilation_lock_mail_day = saved.get(
                "annihilation_lock_mail_day"
            )
            restore_observations(base_scheduler, saved.get("display_observations", {}))
            base_scheduler.daily_visit_friend_attempt = saved.get(
                "daily_visit_friend_attempt"
            )
            base_scheduler.daily_report = saved["daily_report"]
            base_scheduler.daily_skland = saved["daily_skland"]
            base_scheduler.daily_skland_attempt = saved.get("daily_skland_attempt")
            base_scheduler.daily_mail = saved["daily_mail"]
            base_scheduler.daily_event_sign_in = saved.get(
                "daily_event_sign_in", get_server_time().date() - timedelta(days=1)
            )
            base_scheduler.daily_event_sign_in_attempt = saved.get(
                "daily_event_sign_in_attempt"
            )
            base_scheduler.task_count = saved["task_count"]
            if len(base_scheduler.op_data.backup_plans) > 0 and not saved.get(
                "_process_crash_recovery"
            ):
                # 启动的时候按照条件触发副表
                base_scheduler.backup_plan_solver()
        except Exception as ex:
            if is_memory_error(ex) or saved.get("_process_crash_recovery"):
                raise
            logger.exception(ex)
    from arknights_mower.solvers.emergency import RESUME_META
    from arknights_mower.solvers.skland import enabled_sign_in_accounts
    from arknights_mower.utils.emergency_recovery import ORDINARY_SHIFTS
    from arknights_mower.utils.scheduler_task import SchedulerTask

    if saved and saved.get("rescue_state"):
        base_scheduler.tasks[:] = [
            task
            for task in base_scheduler.tasks
            if task.type not in ORDINARY_SHIFTS
            and not getattr(task, "backup_shift_active", False)
        ]
    if (
        config.conf.automatic_rescue_enable
        or config.conf.test_mood_calculation
        or isinstance(base_scheduler.emergency_state, dict)
        or bool(saved and saved.get("initial_mood_pending"))
    ):
        base_scheduler._emergency_startup_pending = True
        base_scheduler.defer_backup_plan_until_mood_read = True
        base_scheduler.tasks[:] = [
            task for task in base_scheduler.tasks if task.meta_data != RESUME_META
        ]
        if not (saved and saved.get("initial_mood_pending")):
            base_scheduler._initial_mood_refresh_rooms.update(
                {room for room in base_scheduler.op_data.plan if room in base_room_list}
            )
        base_scheduler.tasks.insert(0, SchedulerTask(time=datetime.now()))
    elif startup_mastery_read:
        # 训练室实读由基建入口执行，已有远期任务不应推迟首次核对。
        base_scheduler.tasks.insert(0, SchedulerTask(time=datetime.now()))
    while True:
        try:
            if saved and saved.get("_process_crash_recovery"):
                from arknights_mower.utils.crash_recovery import reconcile_scheduler

                reconcile_scheduler(base_scheduler)
            else:
                from arknights_mower.utils import crash_recovery

                crash_recovery.checkpoint_start(base_scheduler)
            break
        except RECOVERABLE_DEVICE_ERRORS as exc:
            # 恢复检查沿用原设备会话，保留已还原的任务和调度器。
            try:
                _resume_device_dispatch(base_scheduler, exc)
            except MowerExit:
                return
        except MowerExit:
            return
    base_scheduler._state_restore_complete = True
    if saved:
        base_scheduler._resume_waiting_run_orders()
        base_scheduler._request_run_order_restoration_observations()
    task_failures = 0
    while True:
        try:
            if config.maintenance_recheck.is_set():
                config.wake_scheduler.clear()
            config.maintenance_recheck.clear()
            refresh_resource_at_boundary()
            from arknights_mower.utils.scheduler_task import MAINTENANCE_TASK_TYPES

            base_scheduler.tasks[:] = [
                task
                for task in base_scheduler.tasks
                if task.type not in MAINTENANCE_TASK_TYPES
                or datetime.now() < task.maintenance_info.end
                or task.maintenance_info.active_at(datetime.now())
            ]
            maintenance = NewsChecker.get_effective_maintenance()
            major_maintenance = NewsChecker.get_major_maintenance()
            _apply_version_update_resting_threshold(major_maintenance, base_scheduler)
            if maintenance is not None:
                _arm_maintenance_timer(
                    maintenance,
                    major_info=major_maintenance,
                    announced_info=NewsChecker.get_maintenance(),
                )
                if result := _handle_maintenance(maintenance, base_scheduler):
                    return result
                if (
                    maintenance.manual
                    and maintenance.start <= datetime.now()
                    and not any(
                        getattr(task, "maintenance_preparation_pending", False)
                        for task in base_scheduler.tasks
                    )
                ):
                    continue
            if config.maintenance_recheck.is_set():
                continue
            if getattr(base_scheduler, "_idle_observation_pending", False) is True:
                base_scheduler._idle_sleep(0)
                if config.maintenance_recheck.is_set():
                    continue
            if _next_scheduler_task() is not None:
                idle_started = datetime.now()
                # 维护避让先于日常任务和等待预算，包含从存档恢复的专精换人。
                protect_priority_tasks(
                    base_scheduler.tasks,
                    op_data=getattr(base_scheduler, "op_data", None),
                    recog=staffing_recognizer(base_scheduler),
                )
                remaining_time = (
                    _next_scheduler_task().time - datetime.now()
                ).total_seconds()
                if remaining_time > 540:
                    from arknights_mower.solvers.trust_rotation import (
                        run_trust_rotation,
                    )

                    run_trust_rotation(
                        base_scheduler.device,
                        base_scheduler.recog,
                        _next_scheduler_task().time,
                    )
                    if base_scheduler.daily_visit_friend < get_server_time().date():
                        visit_day = (
                            get_server_time().date()
                            if config.conf.should_defer_clue_credit
                            else None
                        )
                        if base_scheduler.visit_friend_plan_solver():
                            base_scheduler.daily_visit_friend = (
                                visit_day or get_server_time().date()
                            )

                    if base_scheduler.daily_report < get_server_time().date():
                        if base_scheduler.report_plan_solver():
                            base_scheduler.daily_report = get_server_time().date()

                    daily_skland_day = get_server_time().date()
                    if (
                        config.conf.skland_enable
                        and base_scheduler.daily_skland < daily_skland_day
                        and base_scheduler.daily_skland_attempt != daily_skland_day
                        and enabled_sign_in_accounts()
                    ):
                        base_scheduler.skland_plan_solver()

                    if (
                        config.conf.check_mail_enable
                        and base_scheduler.daily_mail < get_server_time().date()
                    ):
                        if base_scheduler.mail_plan_solver():
                            base_scheduler.daily_mail = get_server_time().date()

                    base_scheduler.event_sign_in_plan_solver()

                    if config.conf.recruit_enable:
                        base_scheduler.recruit_plan_solver()

                    # 应该在MAA任务之后
                    def _is_depotscan():
                        path = get_path("@app/tmp/depotresult.csv")
                        if os.path.exists(path):
                            timestamp = _read_depot_scan_timestamp(path)
                            if timestamp is not None:
                                return timestamp
                            logger.warning(
                                f"{path} 没有有效仓库记录，重新初始化",
                                extra={"log_group": "depot-recognition"},
                            )
                            创建csv()
                            return (
                                int(datetime.now().timestamp())
                                - config.conf.maa_gap * 3600
                            )
                        else:
                            logger.info(
                                f"{path} 不存在,新建一个存储仓库物品的csv",
                                extra={"log_group": "depot-recognition"},
                            )
                            now_time = (
                                int(datetime.now().timestamp())
                                - config.conf.maa_gap * 3600
                            )
                            创建csv()
                            创建json()
                            return now_time

                    if config.conf.maa_depot_enable:
                        dt = int(datetime.now().timestamp()) - _is_depotscan()
                        if dt >= config.conf.maa_gap * 3600:
                            base_scheduler.仓库扫描()
                        else:
                            logger.info(
                                f"仓库扫描未到时间，将在 {config.conf.maa_gap - dt // 3600}小时之内开始扫描",
                                extra={"log_group": "depot-recognition"},
                            )

                    from arknights_mower.utils.scheduler_task import (
                        TaskTypes as _TaskTypes,
                    )

                    next_upgrade = base_scheduler.find_next_task(
                        task_type=_TaskTypes.SKILL_UPGRADE
                    )
                    if next_upgrade is not None and next_upgrade.time <= datetime.now():
                        logger.info(
                            "仓库扫描后有专精任务待执行，立即运行后继续日常",
                            extra={"log_group": "growth-planning"},
                        )
                        base_scheduler.run()
                        from arknights_mower.utils.scheduler_task import scheduling

                        scheduling(
                            base_scheduler.tasks,
                            op_data=base_scheduler.op_data,
                            recog=staffing_recognizer(base_scheduler),
                        )
                    if _next_scheduler_task() is not None:
                        protect_priority_tasks(
                            base_scheduler.tasks,
                            op_data=getattr(base_scheduler, "op_data", None),
                            recog=staffing_recognizer(base_scheduler),
                        )
                        remaining_time = (
                            _next_scheduler_task().time - datetime.now()
                        ).total_seconds()
                    else:
                        remaining_time = 0

                    if remaining_time > 0 and config.conf.should_run_mower_stage_plan:
                        base_scheduler.mower_plan_solver()

                    if (
                        find_next_task(
                            base_scheduler.tasks, op_data=base_scheduler.op_data
                        )
                        is not None
                    ):
                        protect_priority_tasks(
                            base_scheduler.tasks,
                            op_data=getattr(base_scheduler, "op_data", None),
                            recog=staffing_recognizer(base_scheduler),
                        )
                        remaining_time = (
                            find_next_task(
                                base_scheduler.tasks, op_data=base_scheduler.op_data
                            ).time
                            - datetime.now()
                        ).total_seconds()
                    else:
                        remaining_time = 0

                    idle_started = datetime.now()
                    if remaining_time >= 540 and base_scheduler.has_maa_tasks():
                        base_scheduler.maa_plan_solver(outer_idle_loop=True)

                if (
                    find_next_task(base_scheduler.tasks, op_data=base_scheduler.op_data)
                    is not None
                ):
                    protect_priority_tasks(
                        base_scheduler.tasks,
                        op_data=getattr(base_scheduler, "op_data", None),
                        recog=staffing_recognizer(base_scheduler),
                    )
                    remaining_time = (
                        find_next_task(
                            base_scheduler.tasks, op_data=base_scheduler.op_data
                        ).time
                        - datetime.now()
                    ).total_seconds()
                else:
                    remaining_time = 0

                if remaining_time > 0:
                    now = datetime.now()
                    kind, cutoff, _ = long_task_schedule(config.conf, now)
                    if kind == "garrison":
                        idle_started = now
                        from arknights_mower.solvers.garrison.runner import run_garrison

                        run_garrison(base_scheduler)
                    elif kind in ("ra", "sf"):
                        idle_started = now
                        from arknights_mower.solvers.manual_tasks import (
                            long_task_deadline,
                            resume_dorm_releases,
                        )

                        available = long_task_deadline(base_scheduler, cutoff) - now
                        if available >= timedelta(minutes=9):
                            if kind == "ra":
                                from arknights_mower.solvers.reclamation_algorithm import (
                                    ReclamationAlgorithm,
                                )

                                solver_type = ReclamationAlgorithm
                            else:
                                from arknights_mower.solvers.secret_front import (
                                    SecretFront,
                                )

                                solver_type = SecretFront
                            base_scheduler.recog.update()
                            base_scheduler.back_to_index()
                            duration = (
                                long_task_deadline(base_scheduler, cutoff)
                                - datetime.now()
                            )
                            if duration > timedelta():
                                try:
                                    solver_type(
                                        base_scheduler.device, base_scheduler.recog
                                    ).run(duration)
                                finally:
                                    resume_dorm_releases(base_scheduler)

                    if getattr(config.conf, "maa_rg_enable", 0):
                        base_scheduler.rest_until_next_task(
                            window_observed_at=idle_started
                        )
                    else:
                        base_scheduler.rest_until_next_task()
                    task_failures = 0
                    # A maintenance timer may have ended this sleep. Recheck the
                    # announcement before dispatching another scheduler task.
                    continue

            from arknights_mower.solvers.manual_tasks import (
                run_long_task_if_dorm_pending,
            )

            run_long_task_if_dorm_pending(base_scheduler)
            base_scheduler.run()
            task_failures = 0
        except RECOVERABLE_DEVICE_ERRORS as exc:
            try:
                _resume_device_dispatch(base_scheduler, exc)
            except MowerExit:
                return
            continue
        except MowerExit:
            return
        except (ConnectionError, ConnectionAbortedError, AttributeError) as e:
            if is_memory_error(e):
                raise
            task_failures += 1
            if task_failures > 1:
                raise
            logger.exception(
                "设备连接或页面识别失败：%s",
                e,
                extra={"archive_screenshots": not _is_adb_connection_failure(e)},
            )
            if _wait_before_early_login_retry():
                if config.stop_mower.is_set():
                    return
                task_failures = 0
                continue
            try:
                _resume_device_dispatch(base_scheduler, e)
            except MowerExit:
                return
            continue
        except RuntimeError as e:
            if is_memory_error(e):
                raise
            task_failures += 1
            if task_failures > 1:
                raise
            logger.exception(
                "运行时发生错误，正在尝试恢复设备连接：%s",
                e,
                extra={"archive_screenshots": not _is_adb_connection_failure(e)},
            )
            if _wait_before_early_login_retry():
                if config.stop_mower.is_set():
                    return
                task_failures = 0
                continue
            try:
                _resume_device_dispatch(base_scheduler, e)
            except MowerExit:
                return
        except Exception as e:
            if is_memory_error(e):
                raise
            task_failures += 1
            if task_failures > 1:
                raise
            logger.exception(
                "任务执行失败，正在刷新画面后继续：%s",
                e,
                extra={"archive_screenshots": True},
            )
            if _wait_before_early_login_retry():
                if config.stop_mower.is_set():
                    return
                task_failures = 0
                continue
            try:
                base_scheduler.recog.update()
            except RECOVERABLE_DEVICE_ERRORS as exc:
                try:
                    _resume_device_dispatch(base_scheduler, exc)
                except MowerExit:
                    return
