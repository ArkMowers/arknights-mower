"""在基建任务之间派发自动日常。"""

from datetime import timedelta

from arknights_mower.utils import config
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.csv_utils import EmptyDataError, read_csv_rows
from arknights_mower.utils.depot import 创建csv, 创建json
from arknights_mower.utils.log import logger
from arknights_mower.utils.path import get_path
from arknights_mower.utils.scheduler_task import (
    TaskTypes,
    find_next_task,
    protect_priority_tasks,
    scheduling,
    staffing_recognizer,
)

_DAILY_MARGIN = timedelta(minutes=9)


def _next_dispatch_time(scheduler, now):
    """先应用关键任务避让，再从可派发任务中读取当前截止时间。"""
    if config.stop_mower.is_set():
        raise MowerExit
    if not scheduler.tasks or config.maintenance_recheck.is_set():
        return None
    protect_priority_tasks(
        scheduler.tasks,
        time_now=now(),
        op_data=scheduler.op_data,
        recog=staffing_recognizer(scheduler),
    )
    pending = find_next_task(scheduler.tasks, op_data=scheduler.op_data)
    if pending is None or config.maintenance_recheck.is_set():
        return None
    return pending.time


def _depot_scan_due(now):
    path = get_path("@app/tmp/depotresult.csv")
    if not path.exists():
        logger.info(
            f"{path} 不存在，创建仓库记录",
            extra={"log_group": "depot-recognition"},
        )
        创建csv()
        创建json()
        return True
    try:
        _, rows = read_csv_rows(path)
        timestamp = int(rows[-1][0])
    except (EmptyDataError, IndexError, ValueError):
        logger.warning(
            f"{path} 没有有效仓库记录，重新初始化",
            extra={"log_group": "depot-recognition"},
        )
        创建csv()
        return True

    elapsed = int(now.timestamp()) - timestamp
    if elapsed >= config.conf.maa_gap * 3600:
        return True
    logger.info(
        f"仓库扫描未到时间，将在 {config.conf.maa_gap - elapsed // 3600}小时之内开始扫描",
        extra={"log_group": "depot-recognition"},
    )
    return False


def _run_daily_steps(scheduler, deadline, now, server_time):
    from arknights_mower.solvers.skland import enabled_sign_in_accounts
    from arknights_mower.solvers.trust_rotation import run_trust_rotation

    def can_start():
        next_time = _next_dispatch_time(scheduler, now)
        return next_time is not None and next_time - now() > _DAILY_MARGIN

    run_trust_rotation(scheduler.device, scheduler.recog, deadline)
    if scheduler.daily_visit_friend < server_time().date():
        if not can_start():
            return
        visit_day = (
            server_time().date() if config.conf.should_defer_clue_credit else None
        )
        if scheduler.visit_friend_plan_solver():
            scheduler.daily_visit_friend = visit_day or server_time().date()

    if scheduler.daily_report < server_time().date():
        if not can_start():
            return
        if scheduler.report_plan_solver():
            scheduler.daily_report = server_time().date()

    today = server_time().date()
    if (
        config.conf.skland_enable
        and scheduler.daily_skland < today
        and scheduler.daily_skland_attempt != today
        and enabled_sign_in_accounts()
    ):
        if not can_start():
            return
        scheduler.skland_plan_solver()

    if config.conf.check_mail_enable and scheduler.daily_mail < server_time().date():
        if not can_start():
            return
        if scheduler.mail_plan_solver():
            scheduler.daily_mail = server_time().date()

    if not can_start():
        return
    scheduler.event_sign_in_plan_solver()

    if config.conf.recruit_enable:
        if not can_start():
            return
        scheduler.recruit_plan_solver()

    if not config.conf.maa_depot_enable or not can_start():
        return
    if not _depot_scan_due(now()) or not can_start():
        return
    scheduler.仓库扫描()
    if config.stop_mower.is_set():
        raise MowerExit
    if config.maintenance_recheck.is_set():
        return

    # 扫描可能排入到期的专精任务，由基建调度器选择实际先执行的任务。
    upgrade = scheduler.find_next_task(task_type=TaskTypes.SKILL_UPGRADE)
    if upgrade is not None and upgrade.time <= now():
        logger.info(
            "仓库扫描后有专精任务待执行，立即运行后继续日常",
            extra={"log_group": "growth-planning"},
        )
        scheduler.run()
        scheduling(
            scheduler.tasks,
            time_now=now(),
            op_data=scheduler.op_data,
            recog=staffing_recognizer(scheduler),
        )


def dispatch_daily_tasks(scheduler, *, now, server_time):
    """按本地时间分配空档，按游戏日记录完成状态。返回下次派发时间和大型任务时段的观察时间。"""
    deadline = _next_dispatch_time(scheduler, now)
    observed_at = now()
    if deadline is None or deadline - observed_at <= _DAILY_MARGIN:
        return deadline, observed_at

    _run_daily_steps(scheduler, deadline, now, server_time)

    # 周计划自行核对复刻关卡的开放时间和普通刷关的五分钟余量。
    deadline = _next_dispatch_time(scheduler, now)
    if (
        deadline is not None
        and config.conf.should_run_mower_stage_plan
        and deadline > now()
    ):
        scheduler.mower_plan_solver()
        deadline = _next_dispatch_time(scheduler, now)

    observed_at = now()
    if (
        deadline is not None
        and deadline - observed_at >= _DAILY_MARGIN
        and scheduler.has_maa_tasks()
    ):
        scheduler.maa_plan_solver(outer_idle_loop=True)
        deadline = _next_dispatch_time(scheduler, now)
    return deadline, observed_at
