"""Read the current instance's original recruitment observations."""

import math
import re
import sqlite3
from datetime import datetime
from time import time

from flask import Blueprint, request

from arknights_mower.utils.web_auth import require_token

recruitment_bp = Blueprint("recruitment", __name__, url_prefix="/recruitment")


def _query_events(**arguments):
    from arknights_mower.utils.recruitment_record import query_events

    return query_events(**arguments)


def _query_overview():
    from arknights_mower.utils.recruitment_base import query_base_staffing
    from arknights_mower.utils.recruitment_record import query_overview

    overview = query_overview()
    return {**overview, "base": query_base_staffing()}


def _query_statistics(**arguments):
    from arknights_mower.utils.recruitment_statistics import query_statistics

    return query_statistics(**arguments)


def _integer(name, default, minimum, maximum):
    raw = request.args.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ValueError(f"{name} 必须为整数") from None
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} 必须在 {minimum} 到 {maximum} 之间")
    return value


def _timestamp(name):
    raw = request.args.get(name)
    if raw is None:
        return None
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(f"{name} 必须为有效时间戳") from None
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"{name} 必须为非负有限时间戳")
    return value


def _query_arguments():
    start, end = _timestamp("start"), _timestamp("end")
    if start is not None and end is not None and start >= end:
        raise ValueError("start 必须早于 end")
    kind = request.args.get("kind")
    if kind is not None and not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", kind):
        raise ValueError("kind 必须为有效事件名称")
    if "after_id" in request.args and "before_id" in request.args:
        raise ValueError("after_id 与 before_id 不能同时使用")
    before_id = (
        _integer("before_id", None, 0, 2**63 - 1)
        if "before_id" in request.args
        else None
    )
    return {
        "after_id": _integer("after_id", 0, 0, 2**63 - 1),
        "limit": _integer("limit", 100, 1, 200),
        "slot": _integer("slot", None, 1, 4),
        "kind": kind,
        "start": start,
        "end": end,
        "before_id": before_id,
    }


@recruitment_bp.after_request
def no_cache(response):
    response.headers["Cache-Control"] = "no-store"
    return response


@recruitment_bp.get("/events")
@require_token
def events():
    try:
        return _query_events(**_query_arguments())
    except ValueError as exc:
        return {"error": str(exc)}, 400
    except (OSError, sqlite3.Error):
        return {"error": "公招记录读取失败，请稍后重试"}, 500


@recruitment_bp.get("/overview")
@require_token
def overview():
    try:
        return _query_overview()
    except (OSError, sqlite3.Error, ValueError):
        return {"error": "公招状态读取失败，请稍后重试"}, 500


def _statistics_arguments():
    start, end = _timestamp("start"), _timestamp("end")
    if any(value is not None and value >= 253402272000 for value in (start, end)):
        raise ValueError("公招统计时间戳超出范围")
    if start is not None and end is not None and start >= end:
        raise ValueError("start 必须早于 end")
    return {"start": start, "end": end, "slot": _integer("slot", None, 1, 4)}


@recruitment_bp.get("/statistics")
@require_token
def statistics():
    try:
        arguments = _statistics_arguments()
    except ValueError as exc:
        return {"error": str(exc)}, 400
    try:
        return _query_statistics(**arguments)
    except (OSError, sqlite3.Error, ValueError):
        return {"error": "公招统计读取失败，请稍后重试"}, 500


@recruitment_bp.get("/tag-groups")
@require_token
def tag_groups():
    from arknights_mower.utils.recruitment_statistics import query_tag_groups

    try:
        arguments = _statistics_arguments()
        tag = request.args.get("tag", "")
        through = _integer("through", None, 1, 2**63 - 1)
        if not tag.strip() or len(tag) > 64 or through is None:
            raise ValueError("请选择标签和公招统计记录范围")
        offset = _integer("offset", 0, 0, 2**63 - 1)
    except ValueError as exc:
        return {"error": str(exc)}, 400
    try:
        return query_tag_groups(tag, through, offset, **arguments)
    except (OSError, sqlite3.Error, ValueError):
        return {"error": "标签记录读取失败，请稍后重试"}, 500


def _account_sources():
    from arknights_mower.utils.mastery_recommendation import get_cultivate_snapshot
    from arknights_mower.utils.recruitment_snapshot import (
        account_identity,
        list_snapshot_accounts,
    )

    accounts = list_snapshot_accounts()
    cached = get_cultivate_snapshot()
    candidate = None
    if cached is not None:
        try:
            candidate = account_identity(cached)
        except ValueError:
            pass
    if candidate and not any(
        item["account_key"] == candidate["account_key"] for item in accounts
    ):
        accounts = [
            {**candidate, "snapshot_count": 0, "latest_observed_at": None},
            *accounts,
        ][:200]
    return accounts, cached, candidate


def _public_account(account):
    from arknights_mower.utils.recruitment_snapshot import account_key

    uid, channel = account["account_uid"], account["channel_id"]
    masked_uid = f"{uid[:3]}…{uid[-4:]}" if len(uid) > 7 else f"…{uid[-2:]}"
    return {
        "account_key": account_key(uid, channel),
        "label": f"UID {masked_uid} · 渠道 {channel}",
        "snapshot_count": account.get("snapshot_count", 0),
        "latest_observed_at": account.get("latest_observed_at"),
        "bound_at": account.get("bound_at"),
    }


def _account_status():
    from arknights_mower.utils.recruitment_snapshot import get_account_binding

    accounts, _, _ = _account_sources()
    binding = get_account_binding()
    return {
        "binding": _public_account(binding) if binding else None,
        "accounts": [_public_account(item) for item in accounts],
    }


@recruitment_bp.get("/account")
@require_token
def recruitment_account():
    try:
        return _account_status()
    except (OSError, sqlite3.Error, ValueError):
        return {"error": "公招统计账号读取失败，请稍后重试"}, 500


@recruitment_bp.post("/account")
@require_token
def bind_recruitment_account():
    data = request.get_json(silent=True)
    if (
        not isinstance(data, dict)
        or set(data) != {"account_key"}
        or not isinstance(data["account_key"], str)
        or not re.fullmatch(r"[a-f0-9]{64}", data["account_key"])
    ):
        return {"error": "请选择公招使用的森空岛账号"}, 400
    try:
        from arknights_mower.utils.recruitment_snapshot import (
            save_potential_snapshot,
            set_account_binding,
        )

        accounts, cached, candidate = _account_sources()
        chosen = next(
            (item for item in accounts if item["account_key"] == data["account_key"]),
            None,
        )
        if chosen is None:
            return {"error": "该账号已不在可选列表，请重新读取账号"}, 400
        if not chosen.get("snapshot_count"):
            if not candidate or candidate["account_key"] != data["account_key"]:
                return {"error": "森空岛缓存已变化，请重新读取账号"}, 409
            save_potential_snapshot(cached, observed_at=time())
        set_account_binding(chosen["account_uid"], chosen["channel_id"])
        return _account_status()
    except ValueError:
        return {"error": "森空岛账号或潜能快照无效，请刷新森空岛数据"}, 400
    except (OSError, sqlite3.Error):
        return {"error": "公招统计账号保存失败，请稍后重试"}, 500


@recruitment_bp.delete("/account")
@require_token
def unbind_recruitment_account():
    try:
        from arknights_mower.utils.recruitment_snapshot import clear_account_binding

        clear_account_binding()
        return _account_status()
    except (OSError, sqlite3.Error, ValueError):
        return {"error": "公招统计账号取消失败，请稍后重试"}, 500


def _query_manual():
    from arknights_mower.utils.recruitment_manual import list_active

    return {"generated_at": time(), "items": list_active()}


def _choose_manual(entry_id, tags, minutes):
    from arknights_mower.utils.recruitment_manual import choose

    return choose(entry_id, tags, minutes=minutes)


def _cancel_manual(entry_id):
    from arknights_mower.utils.recruitment_manual import cancel

    return cancel(entry_id)


def _schedule_recruit():
    """只调度已提交的栏位操作，复用到期且可派发的同类任务。"""
    try:
        from arknights_mower.__main__ import base_scheduler
        from arknights_mower.utils import config
        from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes
        from arknights_mower.views.task import mower_thread
    except Exception:
        return False
    if not base_scheduler or not mower_thread or not mower_thread.is_alive():
        return False
    try:
        now = datetime.now()

        def due(task):
            try:
                return task.time is not None and task.time <= now
            except TypeError:
                return False

        # 只有已到期且可被调度器派发的公招任务才复用；失败的保留任务不会被派发。
        if any(
            getattr(task, "type", None) == TaskTypes.RECRUIT
            and task is not getattr(base_scheduler, "task", None)
            and getattr(task, "meta_data", "") == "recruit_actions"
            and not getattr(task, "execution_failure", None)
            and not getattr(task, "retains_execution", False)
            and due(task)
            for task in base_scheduler.tasks
        ):
            return True
        base_scheduler.tasks.append(
            SchedulerTask(
                task_type=TaskTypes.RECRUIT,
                time=now,
                meta_data="recruit_actions",
            )
        )
        config.wake_scheduler.set()
        return True
    except Exception as exc:
        from arknights_mower.utils.log import logger

        logger.warning("公招手动选择任务入队失败：%s", exc)
        return False


@recruitment_bp.get("/actions")
@require_token
def read_actions():
    from arknights_mower.utils import recruitment_actions

    try:
        return recruitment_actions.snapshot()
    except (OSError, sqlite3.Error, ValueError):
        return {"error": "读取公招位失败，请稍后重试"}, 500


@recruitment_bp.post("/actions")
@require_token
def submit_action():
    from arknights_mower.utils import recruitment_actions

    try:
        recruitment_actions.submit(request.get_json(silent=True))
    except ValueError as exc:
        return {"error": str(exc)}, 400
    except recruitment_actions.Conflict as exc:
        return {"error": str(exc)}, 409
    except (OSError, sqlite3.Error):
        return {"error": "公招操作保存失败"}, 500
    _schedule_recruit()
    return read_actions()


@recruitment_bp.delete("/actions/<int:action_id>")
@require_token
def cancel_action(action_id):
    from arknights_mower.utils import recruitment_actions

    if not 1 <= action_id < 2**63 or request.args.get("rush", "0") not in ("0", "1"):
        return {"error": "公招操作无效"}, 400
    try:
        recruitment_actions.cancel(action_id, request.args.get("rush") == "1")
    except recruitment_actions.Conflict as exc:
        return {"error": str(exc)}, 409
    except (OSError, sqlite3.Error):
        return {"error": "撤回失败，请稍后重试"}, 500
    return read_actions()


@recruitment_bp.get("/manual")
@require_token
def manual_selections():
    try:
        return _query_manual()
    except (OSError, sqlite3.Error, ValueError):
        return {"error": "公招手动处理读取失败，请稍后重试"}, 500


@recruitment_bp.post("/manual")
@require_token
def choose_manual_selection():
    from arknights_mower.utils import recruitment_manual

    data = request.get_json(silent=True)
    if not isinstance(data, dict) or set(data) not in (
        {"id", "tags"},
        {"id", "tags", "minutes"},
    ):
        return {"error": "手动处理请求格式无效"}, 400
    minutes = data.get("minutes")
    if "minutes" in data and (
        type(minutes) is not int or minutes not in (60, 230, 540)
    ):
        return {"error": "招募时长无效"}, 400
    entry_id = data["id"]
    if type(entry_id) is not int or entry_id < 1:
        return {"error": "公招手动处理编号无效"}, 400
    tags = data["tags"]
    if (
        not isinstance(tags, list)
        or not 1 <= len(tags) <= 3
        or any(
            not isinstance(tag, str) or not tag or tag != tag.strip() for tag in tags
        )
        or len(set(tags)) != len(tags)
    ):
        return {"error": "请选择 1 至 3 个互不重复的 tag"}, 400
    try:
        item = _choose_manual(entry_id, tags, minutes)
    except recruitment_manual.ManualSelectionNotFound:
        return {"error": "公招手动处理记录不存在或不属于当前账号"}, 404
    except recruitment_manual.ManualSelectionConflict:
        return {"error": "该公招请求正在执行或已结束，无法改选，请更新公招位"}, 409
    except ValueError as exc:
        return {"error": str(exc)}, 400
    except (OSError, sqlite3.Error):
        return {"error": "公招手动处理保存失败，请稍后重试"}, 500
    return {"item": item, "scheduled": _schedule_recruit()}


@recruitment_bp.delete("/manual/<int:entry_id>")
@require_token
def cancel_manual_selection(entry_id):
    from arknights_mower.utils import recruitment_manual

    if entry_id < 1:
        return {"error": "公招手动处理记录不存在或不属于当前账号"}, 404
    try:
        item = _cancel_manual(entry_id)
    except recruitment_manual.ManualSelectionNotFound:
        return {"error": "公招手动处理记录不存在或不属于当前账号"}, 404
    except recruitment_manual.ManualSelectionConflict:
        return {"error": "该公招请求正在执行或已结束，无法撤回，请更新公招位"}, 409
    except ValueError as exc:
        return {"error": str(exc)}, 400
    except (OSError, sqlite3.Error):
        return {"error": "公招手动处理取消失败，请稍后重试"}, 500
    return {"item": item}
