"""Persist assistant execution records and schedule_support_swap bounded swap tasks."""

from datetime import datetime, timedelta

from arknights_mower.utils.log import logger
from arknights_mower.utils.mastery_order import halving_successor
from arknights_mower.utils.mastery_support import (
    REDUCERS,
    SupportPlanError,
    decode_json,
    encode_supports,
    rate,
    stage_for,
)
from arknights_mower.utils.mastery_support_types import has_planned_supports


def save_runtime(plan, runtime):
    from arknights_mower.utils.mastery_db import save_support_plan

    if not save_support_plan(plan["id"], runtime, runtime=True):
        raise SupportPlanError("协助执行状态保存失败")
    plan["support_runtime"] = encode_supports(runtime)


def _notification_level(plan, level):
    """Use cached progress only for notification identity, never device actions."""
    if type(level) is int and level in (1, 2, 3):
        return level
    try:
        runtime = decode_json(plan.get("support_runtime"))
    except SupportPlanError:
        return None
    saved = runtime.get("level") if isinstance(runtime, dict) else None
    return saved if type(saved) is int and saved in (1, 2, 3) else None


def notify_support_failure(plan, level, message):
    from arknights_mower.utils.email import send_message
    from arknights_mower.utils.mastery_db import should_notify

    level = _notification_level(plan, level)
    stage = f"专{level}" if level is not None else "专精阶段未知"
    key = level if level is not None else "unknown"
    if should_notify("support_swap", f"{plan['id']}:{key}"):
        send_message(
            f"{plan.get('char_name', '')} {stage}：{message}",
            subject="训练室协助位换人提醒",
            level="WARNING",
        )


def record_work(plan, level, name, until=None):
    route = stage_for(plan, level)
    if not route:
        return
    route.update(
        working_operator=name,
        working_since=datetime.now().isoformat(),
        working_halves=route.get("first_halves", False)
        if name == route["operator"]
        else route.get("swap_halves", False),
        working_until=until.isoformat() if until else None,
    )
    save_runtime(plan, route)


def _route_work(plan):
    """读取通用路线的出勤，保留专属协助方案和心情替换方案。"""
    try:
        work = decode_json(plan.get("support_runtime"))
    except SupportPlanError:
        work = None
    if not isinstance(work, dict):
        work = {}
    if plan.get("support_plan") and not (
        "carry_from_skill" in work and "operator" not in work
    ):
        return None
    return None if work.get("mood_fallback") else work


def discard_route_work(plan):
    """确认协助中断后，即使写库失败也不在本次调度中沿用旧出勤。"""
    from arknights_mower.utils.mastery_db import discard_route_attendance

    if plan.get("support_runtime") and _route_work(plan) is not None:
        try:
            discard_route_attendance(plan)
        except Exception as exc:
            logger.warning("专精协助出勤已中断，清除旧记录失败：%s", exc)
        plan["support_runtime"] = None


def discard_interrupted_route_work(occupants, *plans):
    """两槽实读与出勤不符时，清除同一计划的所有在用副本。"""
    discarded = set()
    for plan in plans:
        if not plan or not plan.get("support_runtime"):
            continue
        work = _route_work(plan)
        if not work or not work.get("working_operator"):
            continue
        if plan["id"] in discarded:
            plan["support_runtime"] = None
        elif occupants != (work["working_operator"], plan.get("char_name")):
            discard_route_work(plan)
            discarded.add(plan["id"])


def record_route_work(plan, level, occupants, until=None, *, arranged=False):
    """通用路线只保存实读出勤，下一阶段仍从职业路线选人。"""
    from arknights_mower.utils.mastery_support_data import has_halving_skill
    from arknights_mower.utils.mastery_support_types import RosterUnavailableError

    if not isinstance(occupants, tuple) or len(occupants) != 2:
        return
    if (
        type(level) is not int
        or level not in (1, 2, 3)
        or (until is None and not arranged)
    ):
        discard_interrupted_route_work(occupants, plan)
        return
    previous = _route_work(plan)
    if previous is None or plan.get("support_plan"):
        return
    support, trainee = occupants
    same_trainee = bool(trainee) and trainee == plan.get("char_name")
    if (
        not arranged
        and same_trainee
        and previous.get("level") == level
        and "carry_from_skill" not in previous
        and previous.get("working_operator") == support
        and previous.get("working_since")
    ):
        refresh_end(plan, level, until)
        return
    try:
        eligible = same_trainee and support in REDUCERS and has_halving_skill(support)
    except RosterUnavailableError:
        eligible = False
    except Exception as exc:
        logger.warning("无法确认专精协助干员的减半技能：%s", exc)
        eligible = False
    if not eligible:
        discard_route_work(plan)
        return
    work = {
        "level": level,
        "working_operator": support,
        "working_since": datetime.now().isoformat(),
        "working_until": until.isoformat() if until else None,
        "working_halves": True,
    }
    if not _save_work(plan, work):
        discard_route_work(plan)


def refresh_end(plan, level, end) -> bool:
    """Record when the current assistant's contribution runs until.

    Returns False when the timestamp could not be persisted. The caller runs after the
    training has already started, and this is bookkeeping for the *next* stage's
    halving estimate, so a failed write is reported back instead of raised: it must
    never be turned into a plan failure for a training that is running fine.
    """
    if end is None:
        return True
    if has_planned_supports(plan):
        route = stage_for(plan, level)
    else:
        route = decode_json(plan.get("support_runtime")) or {}
        if (
            route.get("level") != level
            or "carry_from_skill" in route
            or end <= datetime.now()
        ):
            return True
    if not (
        route
        and route.get("working_operator")
        and route.get("working_until") != end.isoformat()
    ):
        return True
    route["working_until"] = end.isoformat()
    return _save_work(plan, route)


def _save_work(plan, route):
    from arknights_mower.utils.mastery_db import save_support_plan

    try:
        if not save_support_plan(plan["id"], route, runtime=True):
            logger.warning(f"[mastery] 协助者出勤记录保存失败 id={plan['id']}")
            return False
    except Exception as e:
        logger.warning(f"[mastery] 协助者出勤记录保存失败 id={plan['id']}: {e}")
        return False
    plan["support_runtime"] = encode_supports(route)
    return True


def schedule_support_swap(solver, plan, end, level):
    """Enqueue the mid-stage swap; None = no swap is needed for this stage.

    Raises SupportPlanError only through `stage_for` when the plan's own route cannot be
    read. Callers that run *after* the training has started must catch that and report
    it as a failed step instead of letting it fail a running training; callers in the
    pre-start support preflight rely on it and let it propagate.
    """
    route = stage_for(plan, level)
    if (
        not route
        or not route.get("swap_target")
        or not halving_successor(plan, level)
        or plan.get("swap_frozen")
    ):
        return None
    if route.get("working_operator") != route["operator"]:
        return None
    from arknights_mower.utils.mastery_support_data import actual_central_bonus

    current_rate = rate(
        route["efficiency"], actual_central_bonus(solver, route["central_bonus"])
    )
    tail_rate = rate(route["swap_efficiency"], route["central_bonus"])
    target_seconds = (300 + route["mastery_swap_buffer"]) * 60
    now = datetime.now()
    left = (end - now).total_seconds()
    if route.get("swap_halves", True) and left * current_rate / tail_rate < 301 * 60:
        return None
    at = now + timedelta(
        seconds=max(0, left - target_seconds * tail_rate / current_rate)
    )
    enqueue_support_swap(solver, plan, at, route["swap_target"])
    return at


def enqueue_support_swap(solver, plan, at, name):
    from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes

    # Do not mutate/remove the task currently being dispatched (main loop owns its removal).
    for task in solver.tasks:
        if (
            task is not getattr(solver, "task", None)
            and task.type == TaskTypes.SWAP_SUPPORT
            and getattr(task, "plan_key", None) == str(plan["id"])
        ):
            if getattr(task, "execution_failure", None) or getattr(
                task, "execution_retained", False
            ):
                return task
            task.time = (
                min(task.time, at)
                if getattr(task, "advance_support_swap", False)
                else at
            )
            return task
    task = SchedulerTask(
        time=at,
        task_type=TaskTypes.SWAP_SUPPORT,
        meta_data=f"{plan.get('char_name', '')} 换入{name}",
    )
    task.plan_key = str(plan["id"])
    solver.tasks.append(task)
    return task


def finish_support_swap(solver, plan, level, freeze=False):
    from arknights_mower.solvers.mastery import _schedule_collect_after_swap
    from arknights_mower.utils.mastery_db import update_plan_status

    try:
        if freeze:
            update_plan_status(plan["id"], "training", swap_frozen=1)
    finally:
        _schedule_collect_after_swap(solver, plan, tier=level)


def select_swap_support(work_seconds, current_rate, stats, settings):
    """Reserve the reducer's full central bonus against actual remaining work."""
    central, buffer = settings
    remaining = work_seconds / current_rate
    minimum = (300 + max(1, buffer)) * 60
    for candidate in stats:
        dest_rate = rate(candidate["efficiency"], central)
        available_seconds = work_seconds / dest_rate
        if available_seconds <= 0 or (
            candidate["halves"] and available_seconds < 301 * 60
        ):
            continue
        delay = max(0, remaining - minimum * dest_rate / current_rate)
        return candidate, delay
    return None, 0
