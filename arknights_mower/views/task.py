"""`/task` 新增任务 HTTP 契约（一键专精流接入 DB 计划架构）。

前端一键专精（MasteryRecommendation.vue）与手动对话框（TaskDialog.vue）已改走
`POST /mastery-plan`（DB 计划状态机，dispatch 只认 DB 计划）。原始「技能专精」/task
（旧流不带 operator/skill，提交即死路）被**明确拒绝并指引计划 API**，不再静默接受。
`mower_thread` 由 server.py 运行时注入（判定「mower 正在运行」），本模块保持可独立测试。
"""

import json
from copy import copy
from datetime import datetime
from threading import Lock

import pytz
from flask import Blueprint, request
from tzlocal import get_localzone

from arknights_mower.utils.log import logger
from arknights_mower.utils.scheduler_task import (
    MAINTENANCE_TASK_TYPES,
    MANUAL_TASK_TYPES,
    SchedulerTask,
    TaskTypes,
    next_workshop_task_time,
)
from arknights_mower.utils.web_auth import require_token

task_bp = Blueprint("task", __name__)
_quick_pause_lock = Lock()

# server.py 注入：当前 mower 线程（None = 未运行）。路由用它判定「mower 正在运行」。
mower_thread = None


def set_mower_thread(thread):
    global mower_thread
    mower_thread = thread


def _append_task(scheduler, task, quick_pause):
    if quick_pause is False:
        scheduler.tasks.append(task)
        return
    if (
        quick_pause is not True
        or task.type != TaskTypes.FLASH_UPDATE
        or task.maintenance_mode != "pause"
        or task.duration_minutes != 10
    ):
        raise ValueError("立即暂停仅支持直接暂停 10 分钟")
    with _quick_pause_lock:
        if any(getattr(item, "quick_pause", False) for item in scheduler.tasks):
            raise ValueError("已有立即暂停任务，请勿重复添加")
        task.quick_pause = True
        scheduler.tasks.append(task)


def _task_response(task, op_data):
    from jsonpickle import encode

    from arknights_mower.utils.task_presentation import build_queue_task_presentation

    response = json.loads(encode(task, unpicklable=False))
    response["display_name"] = task.display_name
    plan = response.get("plan")
    if isinstance(plan, dict) and all(
        isinstance(agents, list) and all(isinstance(agent, str) for agent in agents)
        for agents in plan.values()
    ):
        snapshot = copy(task)
        snapshot.plan = plan
        response["presentation"] = build_queue_task_presentation(snapshot, op_data)
    return response


@task_bp.route("/task", methods=["GET", "POST"])
@require_token
def add_task():
    from arknights_mower.__main__ import base_scheduler

    if request.method == "POST":
        try:
            req = request.json
            task = req["task"]
            logger.debug(f"收到新增任务请求：{req}")
            if base_scheduler and mower_thread and mower_thread.is_alive():
                if task:
                    if str(task["task_type"]).casefold() in {
                        "手动作业 (maa)",
                        "manual_copilot",
                    }:
                        return {
                            "message": "手动作业已移除，请使用大型任务中的「自动战斗／作业 (MAA)」"
                        }, 400
                    utc_time = datetime.strptime(task["time"], "%Y-%m-%dT%H:%M:%S.%f%z")
                    task_time = (
                        utc_time.replace(tzinfo=pytz.utc)
                        .astimezone(get_localzone())
                        .replace(tzinfo=None)
                    )
                    plan = task["plan"]
                    if isinstance(plan, dict) and "" in plan:
                        if plan[""] != []:
                            raise ValueError("请为已填写干员的任务选择房间")
                        del plan[""]
                    new_task = SchedulerTask(
                        time=task_time,
                        task_plan=plan,
                        task_type=task["task_type"],
                        meta_data=task["meta_data"],
                    )
                    if new_task.type in MAINTENANCE_TASK_TYPES:
                        from arknights_mower.utils import config, managed_device

                        duration = task.get("duration_minutes", 10)
                        mode = task.get("maintenance_mode", "prepare")
                        minimum = 0 if new_task.type == TaskTypes.SERVER_UPDATE else 1
                        if (
                            type(duration) is not int
                            or not minimum <= duration <= 10080
                        ):
                            raise ValueError(
                                f"持续时长须为 {minimum} 至 10080 分钟的整数"
                            )
                        if mode not in ("prepare", "pause"):
                            raise ValueError("请选择提前准备或直接暂停")
                        if (
                            new_task.type == TaskTypes.SERVER_UPDATE
                            and mode != "prepare"
                        ):
                            raise ValueError("计划停止使用提前准备并触发停服更新副表")
                        if new_task.type == TaskTypes.SERVER_UPDATE:
                            if (
                                duration == 0
                                and not managed_device.extra_settings_allowed(
                                    config.conf
                                )
                            ):
                                raise ValueError(
                                    "请通过多开管理器操作，或开启该实例的额外设置"
                                )
                        new_task.duration_minutes = duration
                        new_task.maintenance_mode = mode
                        new_task.plan = {}
                        new_task.meta_data = ""
                    if new_task.type in MANUAL_TASK_TYPES | {TaskTypes.FURNITURE}:
                        new_task.plan = {}
                        new_task.meta_data = ""
                    if new_task.type == TaskTypes.WORKSHOP:
                        from arknights_mower.utils import config
                        from arknights_mower.utils.workshop_automation import (
                            stamp_workshop_task,
                        )

                        generation = task.get("workshop_generation")
                        if (
                            generation is not None
                            and generation != config.conf.workshop_generation
                        ):
                            raise ValueError("加工配置已更新，请刷新后重试")
                        stamp_workshop_task(new_task)
                        new_task.time = next_workshop_task_time(
                            base_scheduler.tasks, task_time
                        )
                    elif base_scheduler.find_next_task(
                        compare_time=task_time, compare_type="="
                    ):
                        raise Exception("找到同时间任务请勿重复添加")
                    if new_task.type == TaskTypes.SKILL_UPGRADE:
                        # 专精训练由 DB 计划状态机驱动（POST /mastery-plan），
                        # dispatch 只认 DB 计划；原始「技能专精」/task 不带 operator/
                        # skill，提交即死路。明确拒绝并指引计划 API。
                        raise Exception(
                            "专精任务请通过专精计划接口创建（POST /mastery-plan），"
                            "系统会自动调度训练"
                        )
                    _append_task(
                        base_scheduler, new_task, task.get("quick_pause", False)
                    )
                    if new_task.type in MANUAL_TASK_TYPES | MAINTENANCE_TASK_TYPES | {
                        TaskTypes.WORKSHOP,
                        TaskTypes.FURNITURE,
                    }:
                        from arknights_mower.utils import config

                        config.wake_scheduler.set()
                        if new_task.type in MAINTENANCE_TASK_TYPES:
                            config.maintenance_recheck.set()
                    logger.debug(f"成功：{str(new_task)}")
                    return "添加任务成功！"
            raise Exception("添加任务失败！！请确保Mower正在运行")
        except Exception as e:
            logger.warning(f"添加任务失败：{str(e)}")
            return str(e)
    else:
        if base_scheduler and mower_thread and mower_thread.is_alive():
            op_data = copy(getattr(base_scheduler, "op_data", None))
            if op_data is not None:
                for name in ("operators", "group_shift_state", "facility_states"):
                    if (values := getattr(op_data, name, None)) is not None:
                        setattr(op_data, name, values.copy())
                if (groups := getattr(op_data, "groups", None)) is not None:
                    # 工作线程可在两次读取之间登记干员，只引用本次已读取的成员。
                    operators = op_data.operators
                    op_data.groups = {
                        group: [name for name in members if name in operators]
                        for group, members in groups.copy().items()
                    }
            return [
                _task_response(task, op_data) for task in list(base_scheduler.tasks)
            ]
        else:
            return []
