"""手动队列任务复用现有执行器，并在真实任务依赖解除后继续剩余项目。"""

import copy
import hashlib
from datetime import datetime, timedelta

from arknights_mower.utils import config
from arknights_mower.utils.activity_observations import activity_observation
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.datetime import get_server_time
from arknights_mower.utils.long_task_windows import long_task_schedule
from arknights_mower.utils.scheduler_task import (
    TaskScope,
    TaskTypes,
    find_next_task,
    task_view,
)

LONG_TASKS = {
    TaskTypes.ROGUELIKE: "rogue",
    TaskTypes.SSS: "sss",
    TaskTypes.RECLAMATION: "rcl",
    TaskTypes.RA: "ra",
    TaskTypes.SECRET_FRONT: "sf",
}


def deferrable_dorm_release(task):
    return (
        getattr(task, "type", None) == TaskTypes.RELEASE_DORM
        and not getattr(task, "strict_mood_limit", False)
        and not getattr(task, "emergency_recovery_release", False)
        and not getattr(task, "retains_execution", False)
    )


def resume_dorm_releases(scheduler):
    """大型任务结束后，让已到期的普通清退从实际结束时刻继续派发。"""
    ended_at = datetime.now()
    for task in scheduler.tasks:
        if deferrable_dorm_release(task) and task.time < ended_at:
            task.time = ended_at


def long_task_deadline_task(scheduler, limit):
    current = getattr(scheduler, "task", None)
    if getattr(current, "type", None) not in LONG_TASKS:
        current = None
    pending = min(
        (
            task
            for task in task_view(
                scheduler.tasks,
                TaskScope.DISPATCH,
                getattr(scheduler, "op_data", None),
            )
            if task is not current
            and not deferrable_dorm_release(task)
            and task.meta_data != "maa_daily_refresh"
        ),
        key=lambda task: task.time,
        default=None,
    )
    return pending if pending is not None and pending.time < limit else None


def long_task_deadline(scheduler, limit):
    pending = long_task_deadline_task(scheduler, limit)
    return pending.time if pending is not None else limit


def run_long_task_if_dorm_pending(scheduler):
    pending = scheduler.find_next_task()
    if pending is None or not deferrable_dorm_release(pending):
        return False
    conf = config.conf
    now = datetime.now()
    kind, cutoff, opening = long_task_schedule(conf, now)
    if kind is None:
        return False
    garrison = kind == "garrison"
    window = long_task_deadline(scheduler, cutoff) - now
    if garrison:
        from arknights_mower.solvers.garrison.runner import (
            eligible_progress,
            run_garrison,
        )

        if (
            eligible_progress(conf, window.total_seconds(), scheduler, opening, cutoff)
            is None
        ):
            return False
    elif window < timedelta(minutes=9):
        return False
    # 清退可以延期，但上一单结束后缺少的订单读取必须先完成。
    if not scheduler._queue_missing_run_order_reads():
        return False
    scheduler._read_pending_order_times()
    if any(
        task.type == TaskTypes.REFRESH_TIME
        and task.meta_data in scheduler.op_data.run_order_rooms
        for task in scheduler.tasks
    ):
        return False
    if garrison:
        return run_garrison(scheduler)
    now = datetime.now()
    if long_task_deadline(scheduler, cutoff) - now < timedelta(minutes=9):
        return False
    scheduler.maa_plan_solver([])
    return True


def manual_task_deadline(scheduler):
    if not hasattr(scheduler.task, "manual_deadline"):
        scheduler.task.manual_deadline = datetime.now() + timedelta(hours=24)
    if scheduler.task.type in LONG_TASKS:
        return long_task_deadline(scheduler, scheduler.task.manual_deadline)
    pending = find_next_task(
        [
            task
            for task in scheduler.tasks
            if task is not scheduler.task and task.meta_data != "maa_daily_refresh"
        ],
        compare_time=datetime.max,
        op_data=getattr(scheduler, "op_data", None),
    )
    return (
        min(pending.time, scheduler.task.manual_deadline)
        if pending
        else scheduler.task.manual_deadline
    )


def manual_task_snapshot(scheduler, task):
    """由原先阻塞任务的依赖变化或确定的每日刷新边界释放等待。"""
    dependencies = getattr(task, "manual_dependencies", ())
    refresh = getattr(task, "maa_refresh_until", None)
    return copy.deepcopy(
        {
            "maa_refresh_until": refresh
            if refresh is not None and datetime.now() < refresh
            else None,
            "observations": {},
            "room_observations": {},
            "reservations": ([], []),
            "correction_groups": {},
            "dependencies": sorted(
                [
                    (pending.type, pending.time, pending.plan)
                    for pending in scheduler.tasks
                    if pending is not task
                    and (pending.type, pending.time) in dependencies
                ],
                key=lambda item: (item[1], item[0].value),
            ),
            "settings": hashlib.sha256(
                config.conf.model_dump_json().encode()
            ).hexdigest(),
        }
    )


def _wait_for_tasks(scheduler, task):
    refresh = getattr(task, "maa_refresh_until", None)
    if refresh is not None and datetime.now() >= refresh:
        del task.maa_refresh_until
        task.__dict__.pop("execution_failure", None)
        task.__dict__.pop("manual_deadline", None)
        return False
    task.manual_dependencies = [
        (pending.type, pending.time)
        for pending in scheduler.tasks
        if pending is not task
        and pending.meta_data != "maa_daily_refresh"
        and pending.time <= datetime.now() + timedelta(minutes=5)
    ]
    task.__dict__.pop("manual_deadline", None)
    reason = (
        "等待每日刷新后执行 MAA"
        if refresh is not None and datetime.now() < refresh
        else "为其他排队任务预留执行时间"
    )
    scheduler._retain_failed_task(task, reason, [], dependency=True)
    return False


def _daily_steps(conf):
    steps = []
    for enabled, kind in (
        (
            conf.visit_friend_enable and conf.visit_friend_mode == "mower",
            TaskTypes.VISIT_FRIEND,
        ),
        (conf.report_enable, TaskTypes.REPORT),
        (conf.skland_enable, TaskTypes.SKLAND),
        (conf.check_mail_enable, TaskTypes.MAIL),
        (conf.recruit_enable, TaskTypes.RECRUIT),
        (conf.should_run_mower_mall, TaskTypes.CREDIT_SHOP),
        (conf.should_run_mower_stage_plan, TaskTypes.STAGE_PLAN),
    ):
        if enabled:
            steps.append(kind.display_value)
    if conf.has_maa_daily_tasks:
        steps.append("maa_daily")
    steps.append(TaskTypes.MISSION.display_value)
    return steps


def run_manual_task(scheduler, task):
    """每个单项只运行一次；组合任务在设备恢复或依赖等待后保留未执行项。"""
    if not hasattr(task, "manual_steps"):
        task.manual_steps = (
            _daily_steps(config.conf)
            if task.type == TaskTypes.DAILY
            else [task.type.display_value]
        )
    while task.manual_steps:
        if config.stop_mower.is_set():
            from arknights_mower.utils.csleep import MowerExit

            raise MowerExit
        if manual_task_deadline(scheduler) - datetime.now() < timedelta(minutes=5):
            return _wait_for_tasks(scheduler, task)
        kind = task.manual_steps[0]
        if (
            task.type == TaskTypes.RECRUIT
            and getattr(task, "meta_data", "") == "recruit_actions"
        ):
            from arknights_mower.solvers.recruit import RecruitSolver

            RecruitSolver(scheduler.device, scheduler.recog).run_actions()
        elif kind == "maa_daily":
            if scheduler.maa_plan_solver(manual=True) is False:
                return _wait_for_tasks(scheduler, task)
        elif kind == "maa_event_shop":
            if (
                scheduler.run_maa_event_shop(
                    lambda: manual_task_deadline(scheduler), manual=True
                )
                is False
            ):
                return _wait_for_tasks(scheduler, task)
            if getattr(task, "maa_daily_completion_pending", False):
                scheduler.last_execution["maa"] = datetime.now()
                del task.maa_daily_completion_pending
        else:
            if (
                _run_single(
                    scheduler,
                    next(item for item in TaskTypes if item.display_value == kind),
                )
                is False
            ):
                return _wait_for_tasks(scheduler, task)
        task.manual_steps.pop(0)
    return True


def _run_single(scheduler, kind):
    from arknights_mower.solvers.credit import CreditSolver
    from arknights_mower.solvers.mail import MailSolver
    from arknights_mower.solvers.mission import MissionSolver
    from arknights_mower.solvers.recruit import RecruitSolver
    from arknights_mower.solvers.report import ReportSolver
    from arknights_mower.solvers.shop import CreditShop, CreditShopIncomplete

    conf = config.conf
    today = get_server_time().date()
    if kind == TaskTypes.RECRUIT:
        RecruitSolver(scheduler.device, scheduler.recog).run()
        scheduler.last_execution["recruit"] = datetime.now()
    elif kind == TaskTypes.SKLAND:
        scheduler.skland_plan_solver()
    elif kind == TaskTypes.MAIL:
        MailSolver(scheduler.device, scheduler.recog).run()
        scheduler.daily_mail = today
    elif kind == TaskTypes.REPORT:
        if ReportSolver(scheduler.device, scheduler.recog).run():
            scheduler.daily_report = today
    elif kind == TaskTypes.VISIT_FRIEND:
        if conf.visit_friend_mode == "maa":
            return scheduler.maa_plan_solver(
                ["Mall"], manual=True, mall_action="visit_friends"
            )
        scheduler.daily_visit_friend_attempt = today
        if CreditSolver(scheduler.device, scheduler.recog).run():
            scheduler.daily_visit_friend = today
    elif kind == TaskTypes.CREDIT_SHOP:
        if conf.maa_mall_mode == "maa":
            return scheduler.maa_plan_solver(
                ["Mall"], manual=True, mall_action="shopping"
            )
        task = getattr(scheduler, "task", None)
        continuation = getattr(task, "credit_shop_continuation", None)
        reward = continuation.get("reward") if continuation else None
        shop = CreditShop(scheduler.device, scheduler.recog)
        try:
            if reward is None:
                shop.run()
            else:
                shop.run(resume=reward)
        except CreditShopIncomplete as error:
            error.continuation = {
                "on_demand": False,
                "stage": 0,
                "settlement_checked": None,
                "reward": error.pending_reward,
            }
            raise
        if task is not None:
            task.__dict__.pop("credit_shop_pending", None)
            task.__dict__.pop("credit_shop_continuation", None)
    elif kind == TaskTypes.MISSION:
        with activity_observation(
            scheduler, "mission", "mower", stopped_exceptions=(MowerExit,)
        ):
            MissionSolver(scheduler.device, scheduler.recog).run()
    elif kind == TaskTypes.STAGE_PLAN:
        if conf.stage_plan_runner == "maa":
            return scheduler.maa_plan_solver(["Fight", "Award"], manual=True)
        return scheduler.mower_plan_solver(manual=True)
    elif kind in LONG_TASKS:
        return scheduler.maa_plan_solver([], manual=True, long_task=LONG_TASKS[kind])
