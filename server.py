#!/usr/bin/env python3
import atexit
import datetime
import hashlib
import hmac
import ipaddress
import json
import mimetypes
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import Future
from contextlib import ExitStack, contextmanager
from functools import wraps
from io import BytesIO
from pathlib import Path
from threading import Event, RLock, Thread, Timer
from urllib.parse import urlparse
from uuid import uuid4
from zlib import error as ZlibError

from flask import Flask, abort, g, jsonify, request, send_file, send_from_directory
from flask_cors import CORS
from flask_sock import Sock
from pydantic import ValidationError
from simple_websocket import ConnectionClosed
from werkzeug.exceptions import NotFound
from werkzeug.security import safe_join

from arknights_mower import __system__
from arknights_mower.solvers.record import clear_data, load_state, save_state
from arknights_mower.utils import config, maa_control, network_settings, round_stop
from arknights_mower.utils.config.plan_advanced import (
    apply_advanced_settings,
    export_advanced_settings,
)
from arknights_mower.utils.config_backup import MAX_BACKUP_BYTES, backup_lock
from arknights_mower.utils.csv_utils import EmptyDataError, parse_cell_num, read_dicts
from arknights_mower.utils.datetime import get_server_time
from arknights_mower.utils.device import mumu_windows
from arknights_mower.utils.device.manager_io import run_command
from arknights_mower.utils.diagnostic_version import MissingMowerVersionError
from arknights_mower.utils.diagnostics import (
    archive_window,
    error_events,
    export_bundle,
    screenshots_between,
    timeline,
)
from arknights_mower.utils.lifecycle import shutdown
from arknights_mower.utils.log import logger
from arknights_mower.utils.log_stream import LogStream
from arknights_mower.utils.maa_award import AWARD_CHECKS, maa_check_done
from arknights_mower.utils.maa_check import (
    MAA_CHECK_TIMEOUT,
    maa_check_command,
    maa_check_params,
    maa_check_timeout_result,
    parse_maa_check_output,
)
from arknights_mower.utils.operators import Operators, build_global_plan
from arknights_mower.utils.path import get_path, resolve_config_path
from arknights_mower.utils.resource_pkg import register_resource_reload
from arknights_mower.utils.resource_update_job import ResourceUpdateJob
from arknights_mower.utils.update_runtime import (
    active_job,
    hidden_console_options,
    rolling_tasks_allowed,
    state_dir,
    write_json,
)
from arknights_mower.utils.web_auth import (
    check_request_origin,
    check_token,
    require_token,
)
from arknights_mower.views.config_backup import config_backup_bp
from arknights_mower.views.config_profiles import config_profiles_bp
from arknights_mower.views.db_admin import db_admin_bp
from arknights_mower.views.gui import gui_bp
from arknights_mower.views.instances import instances_bp, reject_instance_management
from arknights_mower.views.mastery import mastery_bp
from arknights_mower.views.network import network_bp
from arknights_mower.views.process_control import process_control_bp
from arknights_mower.views.recruitment import recruitment_bp
from arknights_mower.views.relay import relay_bp
from arknights_mower.views.skland import skland_bp
from arknights_mower.views.software_update import software_update_bp
from arknights_mower.views.task import set_mower_thread, task_bp
from arknights_mower.views.ui_state import ui_state_bp

mimetypes.add_type("text/html", ".html")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("application/wasm", ".wasm")
mimetypes.add_type("image/webp", ".webp")

app = Flask(__name__, static_folder="ui/dist", static_url_path="")
app.config["SOCK_SERVER_OPTIONS"] = {"ping_interval": 25, "max_message_size": 64 * 1024}
app.config["WEBVIEW_LOCAL_ONLY_NO_TOKEN"] = False
app.config["UPDATES_ENABLED"] = config.updates_enabled
app.config["AI_ASSISTANT_ENABLED"] = config.conf.assistant_enabled_for_launch(
    managed=os.environ.get("MOWER_MANAGED") == "1"
)
sock = Sock(app)
CORS(app)
network_settings.start_proxy_sync()

MAX_PLAN_IMPORT_BYTES = MAX_BACKUP_BYTES
MAX_MULTIPART_OVERHEAD = 65536


@app.errorhandler(500)
def handle_500(e):
    import traceback

    return {"error": str(e), "traceback": traceback.format_exc()}, 500


tmp_dir = get_path("@app/tmp")
tmp_dir.mkdir(parents=True, exist_ok=True)

if token := config.conf.webview.token:
    app.token = token

mower_thread = None
chat_active_requests = 0
configuration_test_active_requests = 0
device_operation_active_requests = 0
log_stream = LogStream()
scheduled_start_lock = RLock()
scheduled_start_timer = None
scheduled_start_at = None
scheduled_start_generation = None
scheduled_start_type = None
scheduled_start_order = None
scheduled_start_handoff = None
unconfirmed_restart_transfer = None
performance_test_lock = RLock()
performance_test_cancel = Event()
performance_test_job = {"status": "idle", "id": None}


def _performance_test_status():
    from copy import deepcopy

    with performance_test_lock:
        return deepcopy(performance_test_job)


def _report_performance_test(values):
    with performance_test_lock:
        performance_test_job.update(values)


def _run_performance_test(configuration):
    from arknights_mower.__main__ import device_control
    from arknights_mower.solvers.performance_test import SelectionPerformanceTest
    from arknights_mower.utils.csleep import MowerExit, cancellation_scope
    from arknights_mower.utils.device.io_budget import device_io_budget

    def check_cancelled():
        return performance_test_cancel.is_set() or config.stop_mower.is_set()

    def remaining():
        if check_cancelled():
            raise MowerExit("游戏内性能测试已取消")
        return 30.0

    try:
        with cancellation_scope(check_cancelled):
            with device_control.run(defer_cancel_close=True):
                with device_io_budget(remaining):
                    device = device_control.start(connection_retries=1).unwrap()
                    solver = SelectionPerformanceTest(
                        device,
                        configuration,
                        performance_test_cancel.is_set,
                        _report_performance_test,
                    )
                result = solver.run()
        _report_performance_test(result)
    except MowerExit as exc:
        _report_performance_test(
            {
                "status": "cancelled",
                "recommended_mode": None,
                "message": str(exc) or "游戏内性能测试已取消",
                "phase": "done",
            }
        )
    except Exception as exc:
        logger.exception("游戏内性能测试中止")
        _report_performance_test(
            {
                "status": "failed",
                "recommended_mode": None,
                "message": str(exc),
                "phase": "done",
            }
        )


def _invalidate_scheduled_start_transfer(transfer, reservation_id):
    try:
        transfer.unlink(missing_ok=True)
    except OSError:
        try:
            write_json(
                transfer.with_suffix(".cancelled"), {"id": reservation_id}, sync=True
            )
        except OSError:
            logger.exception("无法使预约启动的更新交接记录失效")
            return False
    return True


def _cancel_scheduled_start():
    global scheduled_start_timer, scheduled_start_at, scheduled_start_handoff
    global scheduled_start_order
    with scheduled_start_lock:
        if scheduled_start_timer is not None:
            scheduled_start_timer.cancel()
        scheduled_start_timer = None
        scheduled_start_at = None
        scheduled_start_order = None
        if scheduled_start_handoff is not None:
            if not _invalidate_scheduled_start_transfer(*scheduled_start_handoff):
                return False
            scheduled_start_handoff = None
        return True


def _mumu_maintenance_active():
    return sys.platform == "win32" and mumu_windows.maintenance_active()


def _update_blocks_task_start():
    return active_job() and not rolling_tasks_allowed()


def _run_scheduled_start(timer, generation, start_type="2", startup_ready=None):
    from arknights_mower.utils.config_backup import LocalConfigError
    from arknights_mower.utils.config_profiles import ProfileConflict, check_generation

    # A downtime can end while its old worker is finishing cleanup. Wait for
    # that real dependency once, rather than trying to start a second worker.
    worker = mower_thread
    if start_type == "0" and worker and config.stop_mower.is_set():
        worker.join(10)
    with backup_lock, maa_maintenance_lock, scheduled_start_lock:
        if scheduled_start_timer is not timer or shutdown.closing:
            return
        try:
            check_generation(generation, allow_legacy=False)
        except (ProfileConflict, LocalConfigError) as exc:
            _cancel_scheduled_start()
            logger.warning("预约启动已取消：%s", exc)
            return
        if (
            (startup_ready is not None and not startup_ready.is_set())
            or _mumu_maintenance_active()
            or _update_blocks_task_start()
            or _job_running(maa_update_job)
            or _job_running(maa_resource_update_job)
            or resource_update.running()
        ):
            _arm_scheduled_start(
                scheduled_start_at, generation, start_type, 1, startup_ready
            )
            return
        try:
            started = _start_mower(start_type)
        except Exception:
            _cancel_scheduled_start()
            logger.exception("预约时间已到，但启动 Mower 失败")
            return
        if started:
            _cancel_scheduled_start()
            logger.info("预约时间已到，Mower 开始执行")
        elif _update_blocks_task_start() or _mumu_maintenance_active():
            _arm_scheduled_start(
                scheduled_start_at, generation, start_type, 1, startup_ready
            )
        else:
            _cancel_scheduled_start()
            logger.warning("预约时间已到，但 Mower 当前无法启动")


def _arm_scheduled_start(at, generation, start_type, delay, startup_ready=None):
    global scheduled_start_timer, scheduled_start_at
    global scheduled_start_generation, scheduled_start_type
    if scheduled_start_timer is not None:
        scheduled_start_timer.cancel()
    timer = Timer(
        delay,
        lambda: _run_scheduled_start(timer, generation, start_type, startup_ready),
    )
    timer.daemon = True
    scheduled_start_at = at
    scheduled_start_generation = generation
    scheduled_start_type = start_type
    scheduled_start_timer = timer
    timer.start()


def _schedule_start(delay_seconds, *, start_type="2"):
    global scheduled_start_order
    from arknights_mower.utils.config_profiles import current_generation

    with backup_lock, scheduled_start_lock:
        generation = current_generation()
        if not _cancel_scheduled_start():
            return None
        at = datetime.datetime.now().astimezone() + datetime.timedelta(
            seconds=delay_seconds
        )
        scheduled_start_order = time.monotonic_ns()
        _arm_scheduled_start(at, generation, start_type, delay_seconds)
        return at.isoformat()


def _scheduled_start_transfer(job):
    if not job or re.fullmatch(r"[0-9a-f]{32}", job) is None:
        return None
    space = os.path.normcase(str(tmp_dir.resolve()))
    key = hashlib.sha256(os.fsencode(space)).hexdigest()
    return state_dir() / "jobs" / job / "scheduled-starts" / f"{key}.json"


def _shutdown_for_software_update(job):
    return handoff_scheduled_start(_scheduled_start_transfer(job))


class RestartHandoffRejected(RuntimeError):
    """The host confirmed that this request cannot restart the instance."""


def handoff_scheduled_start(transfer, *, before_shutdown=None):
    """Transfer the timer before its host commits the update restart."""
    global scheduled_start_handoff, scheduled_start_timer, unconfirmed_restart_transfer
    with scheduled_start_lock:
        if shutdown.closing or unconfirmed_restart_transfer is not None:
            return False
        pending = scheduled_start_at is not None
        if (
            not pending
            and scheduled_start_handoff
            and scheduled_start_handoff[0] == transfer
            and not _cancel_scheduled_start()
        ):
            return False
        if pending:
            reservation_id = uuid4().hex
            try:
                write_json(
                    transfer,
                    {
                        "id": reservation_id,
                        "at": scheduled_start_at.isoformat(),
                        "generation": scheduled_start_generation,
                        "start_type": scheduled_start_type,
                        "order": scheduled_start_order,
                    },
                    sync=True,
                )
            except OSError:
                logger.exception("软件更新前无法交接预约启动，保留预约和当前实例")
                return False
        if before_shutdown is not None:
            try:
                before_shutdown(pending)
            except RestartHandoffRejected:
                if pending:
                    _invalidate_scheduled_start_transfer(transfer, reservation_id)
                raise
            except Exception:
                unconfirmed_restart_transfer = transfer
                if pending:
                    scheduled_start_timer.cancel()
                    scheduled_start_timer = None
                    scheduled_start_handoff = (transfer, reservation_id)
                raise
        if pending:
            if scheduled_start_handoff and scheduled_start_handoff[0] == transfer:
                scheduled_start_handoff = None
            _cancel_scheduled_start()
        shutdown.request("runtime_request")
        return True


def resolve_scheduled_start_handoff(transfer, *, accepted):
    """Only the host that owns the pending restart may release its paused timer."""
    global scheduled_start_handoff, unconfirmed_restart_transfer
    with scheduled_start_lock:
        if transfer != unconfirmed_restart_transfer:
            return
        owned = scheduled_start_handoff and scheduled_start_handoff[0] == transfer
        if accepted:
            if owned:
                scheduled_start_handoff = None
                _cancel_scheduled_start()
            shutdown.request("runtime_request")
        elif owned and scheduled_start_timer is None:
            if not _invalidate_scheduled_start_transfer(*scheduled_start_handoff):
                raise OSError("无法清除已撤回的预约交接文件")
            scheduled_start_handoff = None
            if scheduled_start_at is not None:
                _arm_scheduled_start(
                    scheduled_start_at,
                    scheduled_start_generation,
                    scheduled_start_type,
                    max(0, scheduled_start_at.timestamp() - time.time()),
                )
        unconfirmed_restart_transfer = None


def _notify_update_host_of_stop():
    callback = app.extensions.get("update_host_task_stop")
    if callback is not None:
        callback()


def _restore_scheduled_start(job, *, startup_ready=None, stop_order=None):
    return restore_scheduled_start(
        _scheduled_start_transfer(job),
        startup_ready=startup_ready,
        stop_order=stop_order,
    )


def restore_scheduled_start(transfer, *, startup_ready=None, stop_order=None):
    """Restore an update reservation from the owning host's handoff file."""
    global scheduled_start_handoff, scheduled_start_order
    from arknights_mower.utils.config_backup import LocalConfigError
    from arknights_mower.utils.config_profiles import ProfileConflict, check_generation

    if transfer is None:
        return False
    if stop_order is not None:
        try:
            stop_order = int(stop_order)
        except ValueError:
            return False
        if stop_order <= 0:
            return False
    with backup_lock, scheduled_start_lock:
        try:
            record = json.loads(transfer.read_text(encoding="utf-8"))
            reservation_id = record["id"]
            if not isinstance(reservation_id, str) or not reservation_id:
                raise ValueError("预约标识无效")
            try:
                cancelled = json.loads(
                    transfer.with_suffix(".cancelled").read_text(encoding="utf-8")
                )
            except FileNotFoundError:
                pass
            else:
                if cancelled["id"] == reservation_id:
                    return False
            at = datetime.datetime.fromisoformat(record["at"])
            generation, start_type = record["generation"], record["start_type"]
            if at.tzinfo is None or start_type not in ("0", "2"):
                raise ValueError("预约时间或启动模式无效")
            order = record.get("order")
            if stop_order is not None and (
                type(order) is not int or order <= stop_order
            ):
                return False
            check_generation(generation, allow_legacy=False)
        except FileNotFoundError:
            return False
        except (LocalConfigError, ProfileConflict, KeyError, TypeError, ValueError):
            logger.warning("软件更新后未恢复预约启动：预约记录或配置档案已失效")
            try:
                transfer.unlink(missing_ok=True)
            except OSError:
                logger.exception("无法清理已失效的预约启动记录")
            return False
        except OSError:
            logger.exception("软件更新后无法读取预约启动")
            return False
        scheduled_start_order = order if type(order) is int and order > 0 else None
        _arm_scheduled_start(
            at,
            generation,
            start_type,
            max(0, at.timestamp() - time.time()),
            startup_ready,
        )
        scheduled_start_handoff = (transfer, reservation_id)
        logger.info("软件更新后已恢复预约启动：%s", at.isoformat())
        return True


def _mower_busy_response():
    """mower 正在运行任务时返回繁忙响应；空闲返回 None。

    用 200 + ok:false（与应用内其它错误一致），否则前端 n-upload 只在 2xx 才
    触发 finish，409 只落到 error 事件、手动应用路径拿不到 message，用户只看到
    笼统失败。
    """
    from arknights_mower.__main__ import base_scheduler

    if _performance_test_status()["status"] == "running":
        return {
            "ok": False,
            "message": "游戏内性能测试正在运行，请等待测试结束后再更新",
        }

    if (
        mower_thread
        and mower_thread.is_alive()
        and base_scheduler
        and not base_scheduler.sleeping
    ):
        return {"ok": False, "message": "有任务正在运行，请等待任务结束后再更新"}
    return None


def _maa_busy_response():
    """仅在 MAA 实际被任务或连接测试使用时阻止 MAA 更新。"""
    from arknights_mower.utils.maa_backup import maa_in_use

    _collect_maa_check_result()
    if maa_check_job["status"] == "running" or maa_in_use():
        return {
            "ok": False,
            "message": "MAA 正在使用中，请等待当前 MAA 任务或连接测试结束后再更新",
        }
    return None


maa_check_job = {
    "id": None,
    "result": None,
    "status": "idle",
    "message": "",
}
maa_check_lock = RLock()

maa_update_job = {
    "thread": None,
    "status": "idle",
    "phase": "idle",
    "message": "",
    "current": 0,
    "total": 0,
    "progress": None,
    "version": "",
    "source": "github",
    "channel": "stable",
    "operation": "",
    "result": None,
}
maa_update_lock = RLock()
maa_update_check = {
    "id": "",
    "target": "",
    "source": "",
    "channel": "",
    "installed_version": "",
    "latest_version": "",
}
maa_update_check_lock = RLock()

maa_resource_update_job = {
    "thread": None,
    "status": "idle",
    "phase": "idle",
    "message": "",
    "current": 0,
    "total": 0,
    "progress": None,
    "version": "",
    "source": "github",
    "target": "",
    "result": None,
}
maa_resource_update_lock = RLock()
maa_resource_update_check = {
    "id": "",
    "target": "",
    "source": "",
    "current_version": "",
    "latest_version": "",
    "latest_release_note": "",
}
maa_resource_update_check_lock = RLock()
maa_maintenance_lock = RLock()


resource_update = ResourceUpdateJob()


def _run_maa_connectivity_check(command, result, preview_command=None):
    try:
        output = run_command(
            command,
            timeout=MAA_CHECK_TIMEOUT,
            **(
                {"env": {**os.environ, "MOWER_MAA_PREVIEW_COMMAND": preview_command}}
                if preview_command
                else {}
            ),
            capture_output=True,
            text=True,
            errors="replace",
            **hidden_console_options(),
        )
        verdict = parse_maa_check_output(
            output.stdout, output.stderr, output.returncode
        )
    except subprocess.TimeoutExpired:
        verdict = maa_check_timeout_result(MAA_CHECK_TIMEOUT)
    except Exception as exc:
        logger.debug("MAA 连通性测试进程异常", exc_info=True)
        verdict = {"status": "error", "message": f"MAA 连通性测试失败：{exc}"}
    report = logger.info if verdict["status"] == "success" else logger.error
    report(
        "MAA 连接测试结果：%s", verdict["message"], extra={"log_group": "maa-runtime"}
    )
    result.set_result(verdict)


def _collect_maa_check_result():
    with maa_check_lock:
        result = maa_check_job.get("result")
        if result is not None and result.done():
            maa_check_job.update(result=None, **result.result())


def _maa_update_snapshot() -> dict:
    with maa_update_lock:
        return {key: value for key, value in maa_update_job.items() if key != "thread"}


def _maa_resource_update_snapshot() -> dict:
    with maa_resource_update_lock:
        return {
            key: value
            for key, value in maa_resource_update_job.items()
            if key != "thread"
        }


def _job_running(job: dict) -> bool:
    thread = job.get("thread")
    return job.get("status") == "running" or (thread is not None and thread.is_alive())


def _record_update_check(check: dict, lock: RLock, **values: str) -> str:
    check_id = uuid4().hex
    with lock:
        check.clear()
        check.update({"id": check_id, **values})
    return check_id


def _clear_update_check(check: dict, lock: RLock) -> None:
    with lock:
        check["id"] = ""


def _checked_latest_version(check: dict, lock: RLock, check_id: str) -> str:
    with lock:
        if not check_id or check.get("id") != check_id:
            return ""
        return str(check.get("latest_version") or "")


def _cached_update_check(check: dict, lock: RLock, **expected: str) -> dict:
    """读取最近一次匹配的检查结果；检查凭据消费后仍保留展示缓存。"""
    with lock:
        if not all(check.get(key) == value for key, value in expected.items()):
            return {}
        return dict(check)


def _consume_update_check(
    check: dict,
    lock: RLock,
    check_id: str,
    **expected: str,
) -> bool:
    with lock:
        matched = (
            bool(check_id)
            and check.get("id") == check_id
            and all(check.get(key) == value for key, value in expected.items())
        )
        if matched:
            check["id"] = ""
        return matched


def _set_maa_update_progress(
    phase: str,
    current: int,
    total: int,
    message: str,
) -> None:
    progress = None
    if total > 0:
        progress = min(100, round(current * 100 / total, 1))
    with maa_update_lock:
        maa_update_job.update(
            {
                "status": "running",
                "phase": phase,
                "message": message,
                "current": current,
                "total": total,
                "progress": progress,
            }
        )


def _set_maa_resource_update_progress(
    phase: str,
    current: int,
    total: int,
    message: str,
) -> None:
    progress = None
    if total > 0:
        progress = min(100, round(current * 100 / total, 1))
    with maa_resource_update_lock:
        maa_resource_update_job.update(
            {
                "status": "running",
                "phase": phase,
                "message": message,
                "current": current,
                "total": total,
                "progress": progress,
            }
        )


def _run_maa_update(
    target: str,
    source: str,
    mirror_token: str,
    system: str,
    channel: str,
) -> None:
    from arknights_mower.utils.maa_update import (
        clear_loaded_maa_cache,
        has_maa_installation,
        install_latest_maa,
        read_installed_version,
    )

    operation = "更新" if has_maa_installation(target) else "下载"
    try:
        result = install_latest_maa(
            target,
            callback=_set_maa_update_progress,
            source=source,
            mirror_token=mirror_token,
            system=system,
            channel=channel,
        )
    except Exception as e:
        logger.exception(f"MAA {operation}失败：{e}")
        with maa_update_lock:
            maa_update_job.update(
                {
                    "status": "error",
                    "phase": "error",
                    "message": f"MAA {operation}失败：{e}",
                    "progress": None,
                    "operation": "update" if operation == "更新" else "download",
                    "result": None,
                    "thread": None,
                }
            )
        return

    # Installation has committed. Runtime activation cannot undo that result.
    result.setdefault("restart_required", False)
    if result.get("updated") is not False:
        try:
            clear_loaded_maa_cache(result["target"])
        except Exception as error:
            result["restart_required"] = True
            logger.warning(
                "MAA 已安装，核心清理未完成，请重启 Mower：%s", error, exc_info=True
            )
        try:
            result["installed_version"] = read_installed_version(
                result["target"], fresh=True
            )
        except Exception as error:
            result["installed_version"] = ""
            logger.warning("MAA 已安装，读取新核心版本失败：%s", error, exc_info=True)
    operation = "更新" if result["operation"] == "update" else "下载"
    channel_label = "公测版" if result["channel"] == "beta" else "正式版"
    if result.get("updated") is False:
        success_message = (
            f"当前 MAA {result['installed_version']} 无需更新（{channel_label}）"
        )
    elif result["platform"] == "android":
        success_message = result.get(
            "message", "Android MAA 组件已更新，重启服务后生效"
        )
    elif result["platform"] == "linux":
        source_label = "Mirror酱" if result["source"] == "mirrorchyan" else "GitHub"
        success_message = (
            f"MAA {result['version']} {channel_label}已通过 {source_label}{operation}完成；"
            f"已安装 Linux {result['arch']} 完整包"
        )
    elif result["platform"] == "windows":
        source_label = "Mirror酱" if result["source"] == "mirrorchyan" else "GitHub"
        success_message = (
            f"MAA {result['version']} {channel_label}已通过 {source_label}下载完成；"
            f"已安装 Windows {result['arch']} 完整包"
        )
    elif result["source"] == "mirrorchyan":
        success_message = (
            f"MAA {result['version']} {channel_label}已通过 Mirror酱{operation}完成；"
            "macOS 与 Windows arm64 完整包均已校验"
        )
    else:
        success_message = (
            f"MAA {result['version']} {channel_label}{operation}完成；Python 文件按需下载 "
            f"{result['python_downloaded']} 字节（完整 Windows 包 "
            f"{result['python_full_size']} 字节）"
        )
    if result["platform"] != "android":
        if result["restart_required"]:
            success_message += "；请重启 Mower 后再运行 MAA"
        if not result["installed_version"]:
            success_message += "；无法读取已安装核心版本，请检查 MAA 安装"
    with maa_update_lock:
        maa_update_job.update(
            {
                "status": "success",
                "phase": "success",
                "message": success_message,
                "current": 0,
                "total": 0,
                "progress": 100,
                "version": result["version"],
                "source": result["source"],
                "channel": result["channel"],
                "operation": result["operation"],
                "result": result,
                "thread": None,
            }
        )


def _run_maa_resource_update(
    target: str,
    source: str,
    mirror_token: str,
    system: str,
) -> None:
    from arknights_mower.utils.maa_resource_update import (
        install_maa_resource_update,
        read_maa_resource_info,
    )

    try:
        result = install_maa_resource_update(
            target,
            source=source,
            mirror_token=mirror_token,
            system=system,
            callback=_set_maa_resource_update_progress,
        )
        if result["updated"] and os.environ.get("MOWER_ANDROID") == "1":
            from mower_android.managed import pack_component

            pack_component(result["target"])
            result["restart_required"] = True
        result["installed"] = read_maa_resource_info(result["target"])
    except Exception as e:
        logger.exception(f"MAA 资源更新失败：{e}")
        with maa_resource_update_lock:
            maa_resource_update_job.update(
                {
                    "status": "error",
                    "phase": "error",
                    "message": f"MAA 资源更新失败：{e}",
                    "progress": None,
                    "result": None,
                    "thread": None,
                }
            )
        return

    source_label = "Mirror酱" if result["source"] == "mirrorchyan" else "GitHub"
    if result["updated"]:
        message = f"MAA 资源 {result['version']} 已通过 {source_label}更新完成"
        if result.get("restart_required"):
            message += "，重启安卓服务后生效"
    else:
        message = f"MAA 资源 {result['version']} 已是最新版本"
    with maa_resource_update_lock:
        maa_resource_update_job.update(
            {
                "status": "success",
                "phase": "success",
                "message": message,
                "current": 0,
                "total": 0,
                "progress": 100,
                "version": result["version"],
                "source": result["source"],
                "result": result,
                "thread": None,
            }
        )


def read_log():
    while True:
        msg = config.log_queue.get()
        log_stream.publish(msg)


Thread(target=read_log, daemon=True).start()


def _watch_shared_resource_changes():
    """停止任务时刷新资源；运行期间由任务线程在安全边界主动刷新。"""
    from arknights_mower.utils.resource_pkg import reload_resource_caches_if_changed

    while True:
        time.sleep(1)
        try:
            reload_resource_caches_if_changed()
        except Exception:
            logger.exception("刷新其他 mower 实例更新的共享资源失败")
            time.sleep(30)


Thread(target=_watch_shared_resource_changes, daemon=True).start()


def require_ai_token(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        expected = getattr(app, "token", "")
        supplied = request.headers.get("token", "")
        if not expected or not hmac.compare_digest(supplied, expected):
            abort(403)
        return f(*args, **kwargs)

    return decorated_function


def _local_log_request_allowed(require_origin=False):
    if not app.config["WEBVIEW_LOCAL_ONLY_NO_TOKEN"]:
        return False
    try:
        if not ipaddress.ip_address(request.remote_addr).is_loopback:
            return False
        if urlparse(request.host_url).hostname not in {"127.0.0.1", "localhost", "::1"}:
            return False
    except (TypeError, ValueError):
        return False
    origin = request.headers.get("Origin")
    if require_origin and not origin:
        return False
    if origin and not _diagnostic_delete_origin_allowed(origin):
        return False
    referer = request.headers.get("Referer")
    if referer:
        try:
            source = urlparse(referer)
        except ValueError:
            return False
        if not _diagnostic_delete_origin_allowed(f"{source.scheme}://{source.netloc}"):
            return False
    if request.headers.get("Sec-Fetch-Site") not in {None, "none", "same-origin"}:
        return False
    return True


def require_log_read(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if (
            not hasattr(app, "token")
            or request.headers.get("token", "") == app.token
            or _local_log_request_allowed()
        ):
            return f(*args, **kwargs)
        abort(403)

    return decorated_function


def _diagnostic_delete_origin_allowed(origin):
    if not origin:
        return True
    try:
        source = urlparse(origin)
        target = urlparse(request.host_url)
        if (
            source.scheme not in {"http", "https"}
            or not source.hostname
            or source.username
            or source.password
            or source.path
            or source.params
            or source.query
            or source.fragment
        ):
            return False
        if source.scheme == target.scheme and source.netloc == target.netloc:
            return True
        # MOWER_DEV_PORT configures the same explicit loopback port in Vite.
        loopback = {"localhost", "127.0.0.1", "::1"}
        return (
            target.hostname in loopback
            and source.hostname in loopback
            and source.scheme == "http"
            and source.port == int(os.environ.get("MOWER_DEV_PORT", "5173"))
        )
    except ValueError:
        return False


def _authorize_websocket(ws, allow_local_log=False):
    """Check a WebSocket's credential or local log-read boundary before use."""

    def reject():
        try:
            ws.close(reason=4401, message="Unauthorized")
        except (ConnectionClosed, OSError):
            pass
        return False

    expected = getattr(app, "token", "")
    if allow_local_log and _local_log_request_allowed(require_origin=True):
        return True
    if not expected:
        return reject()
    try:
        first = ws.receive(timeout=5)
        if not isinstance(first, str) or len(first) > 4096:
            return reject()
        payload = json.loads(first)
        supplied = payload.get("token") if isinstance(payload, dict) else None
        if not isinstance(supplied, str) or not hmac.compare_digest(supplied, expected):
            return reject()
    except (ConnectionClosed, OSError, ValueError, TypeError):
        return reject()
    return True


def _load_frontend_pages():
    # routes.test.js keeps this manifest aligned with Vue, including older dist.
    manifest = Path(app.static_folder) / "frontend-routes.json"
    if not manifest.is_file():
        manifest = get_path("@internal/ui/public/frontend-routes.json")
    try:
        return frozenset(
            p.rstrip("/").lower() or "/"
            for p in json.loads(manifest.read_text("utf-8"))
        )
    except (OSError, ValueError):
        return frozenset()


frontend_pages = _load_frontend_pages()


def _is_frontend_page(path):
    return (path.rstrip("/").lower() or "/") in frontend_pages


def _is_html_navigation():
    return any(
        mime == "text/html" and quality > 0
        for mime, quality in request.accept_mimetypes
    ) and request.headers.get("Sec-Fetch-Dest", "") in {"", "document", "iframe"}


@app.before_request
def authorize_relay_request():
    if request.environ.get("mower.relay"):
        check_token()
        if request.endpoint in {"static", "serve_index", "serve_basement_skill"}:
            return {"error": "Not Found"}, 404


@app.before_request
def serve_frontend_page():
    if request.method not in {"GET", "HEAD"} or not _is_frontend_page(request.path):
        return None
    g.frontend_page = True
    if _is_html_navigation():
        return send_from_directory(app.static_folder, "index.html")


@app.after_request
def vary_frontend_response(response):
    if g.get("frontend_page"):
        response.vary.update(("Accept", "Sec-Fetch-Dest"))
    return response


@app.before_request
def authorize_instance_updates():
    from arknights_mower.utils import managed_device

    if managed_device.operation_blocked(request.path, request.method, config.conf):
        check_token()
        return {
            "ok": False,
            "error": "manager_owned_setting",
            "message": "请在多开管理器中操作，或开启该实例的额外设置",
        }, 403
    if app.config["UPDATES_ENABLED"]:
        return None
    if (
        request.path.startswith(
            (
                "/software-update/",
                "/maa-update/",
                "/maa-resource-update/",
                "/resource-update/",
            )
        )
        or request.path in {"/resource/install", "/resource/status"}
        or (request.path == "/resource-version" and request.args.get("local") != "1")
    ):
        check_token()
        return {
            "ok": False,
            "error": "updates_disabled",
            "message": "管理员未开启更新功能",
        }, 403


def _is_android_host_stop():
    # NativeRuntimeClient stops the current task before enabling manual input.
    if request.path != "/stop" or request.method != "GET":
        return False
    excluded = {"origin", "referer", "x-requested-with", "forwarded", "x-real-ip"}
    return (
        os.environ.get("MOWER_ANDROID") == "1"
        and bool(getattr(app, "token", ""))
        and not request.environ.get("mower.relay")
        and request.remote_addr == "127.0.0.1"
        and request.host == f"127.0.0.1:{config.conf.webview.port}"
        and not request.query_string
        and not any(
            key in excluded or key.startswith(("sec-fetch-", "x-forwarded-"))
            for key in map(str.lower, request.headers.keys())
        )
    )


@app.before_request
def serialize_configuration_requests():
    if request.path == "/instances" or request.path.startswith("/instances/"):
        return reject_instance_management()
    # Export/restore must not interleave with form saves, plan edits or startup.
    changes_configuration = request.method in {"POST", "PUT", "PATCH", "DELETE"} or (
        request.path.startswith("/start/")
        or request.path
        in {
            "/scheduled-start",
            "/stop",
            "/stop-maa",
            "/check-maa",
            "/report/restore-trading-history",
            "/test-email",
            "/test-custom-screenshot",
            "/check-skland",
            "/check-skland-sign",
            "/cultivate-fetch",
            "/depot/readdepot",
        }
    )
    # A UAC prompt must not hold the configuration lock. These operations
    # have no profile data and serialize independently of configuration edits.
    if request.endpoint == "mumu_ad_settings":
        return
    refreshes_skland_rewards = request.endpoint == "skland.refresh_rewards"
    if (
        (changes_configuration and not refreshes_skland_rewards)
        or request.path
        in {
            "/conf",
            "/plan",
            "/rescue-plan",
            "/plan/restore-running",
            "/import",
            "/sss-copilot",
            "/network/settings",
            "/software-update/settings",
        }
        or request.path.startswith(
            (
                "/config-backup/",
                "/config-profiles",
                "/weekly-plans",
                "/mastery-",
                "/workshop-",
                "/start/",
                "/device/",
            )
        )
        or request.path == "/scheduled-start"
    ):
        backup_lock.acquire()
        g.configuration_locked = True
    # GUI preferences are independent of saved profiles.
    if changes_configuration and request.path not in {
        "/gui/appearance",
        "/gui/sidebar",
        "/gui/depot",
        "/gui/skland",
        "/gui/log-background",
    }:
        check_token()
        from arknights_mower.utils.config_backup import LocalConfigError
        from arknights_mower.utils.config_profiles import (
            ProfileConflict,
            check_generation,
            current_generation,
        )

        generation = request.headers.get("X-Mower-Config-Generation")
        android_host_stop = _is_android_host_stop()
        try:
            if generation is None and android_host_stop:
                # The host has no page generation. A damaged registry still blocks it.
                current_generation()
            else:
                check_generation(generation)
        except ProfileConflict as exc:
            return {
                "ok": False,
                "error": exc.code,
                "code": exc.code,
                "message": "当前配置已切换，请刷新页面后再操作",
            }, 409
        except LocalConfigError:
            return {
                "ok": False,
                "error": "configuration_unavailable",
                "message": "无法读取已保存配置，请检查配置目录后刷新页面",
            }, 503
        if android_host_stop and app.extensions.get("android_task_startup"):
            # The APK's next hook signals stop before the route can request handoff.
            with scheduled_start_lock:
                if not shutdown.closing:
                    _signal_mower_stop(keep_game=True)
    if request.path == "/conf" or (
        request.path.startswith("/device/")
        and request.path != "/device/performance-test"
    ):
        from arknights_mower.__main__ import device_control

        device_control.configuration_lock.acquire()
        g.device_configuration_lock = device_control.configuration_lock


@app.teardown_request
def release_configuration_lock(error):
    if lock := g.pop("device_configuration_lock", None):
        lock.release()
    if g.pop("configuration_locked", False):
        backup_lock.release()


@app.after_request
def disable_instance_management_caching(response):
    if request.path == "/instances" or request.path.startswith("/instances/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/<path:path>")
def serve_index(path):
    return send_from_directory("ui/dist", path)


def _serve_resource(base_dir: Path, relative: str):
    """serve 资源包目录下的单个文件；不存在则返回 None，由调用方决定兜底。

    从本实例固定的资源版本读取文件，禁用缓存，并确保路径位于指定目录内。
    """
    base = base_dir.resolve()
    p = (base / relative).resolve()
    if base in p.parents and p.is_file():
        response = send_file(p)
        response.headers["Cache-Control"] = "no-cache"
        return response
    return None


@app.before_request
def serve_resource_overlay():
    """图片与本实例当前加载的数据使用同一个完整资源版本。"""
    # /depot/readdepot 等 API 与图片共用路径前缀，只接管静态文件路由。
    if request.endpoint not in {"static", "serve_index"}:
        return None

    from arknights_mower.utils.resource_pkg import resource_ui_path

    path = request.path.lstrip("/")
    if path.startswith(("depot/", "avatar/", "building_skill/")):
        selected = resource_ui_path("")
        if selected is not None:
            return _serve_resource(selected, path) or ("", 404)


@app.route("/basement_skill/<filename>")
def serve_basement_skill(filename):
    """基建技能读取共享数据；其他展示数据由资源包或前端内置资源提供。"""
    from arknights_mower.utils.res_version import BUILDING_SKILL_DATA
    from arknights_mower.utils.resource_pkg import resource_pkg_path, resource_ui_path

    if filename == "skill.json":
        selected = resource_pkg_path(BUILDING_SKILL_DATA)
        return _serve_resource(selected.parent, selected.name) or ("", 404)
    selected = resource_ui_path("pages/basement_skill", source=True)
    if selected is None:
        return "", 404
    # 直接返回 404，避免全局错误处理器把缺失 JSON 替换成 index.html。
    return _serve_resource(selected, filename) or ("", 404)


@app.after_request
def forbid_caching_sensitive_responses(response):
    # /conf carries the sign-in password value, so no HTTP cache may retain it. The
    # static assets below stay cacheable; only this endpoint is marked no-store.
    if request.path == "/conf":
        response.headers["Cache-Control"] = "no-store"
    return response


@app.after_request
def cache_hashed_static(response):
    if (
        request.endpoint in {"static", "serve_index"}
        and request.method in {"GET", "HEAD"}
        and response.status_code in {200, 304}
        and response.mimetype != "text/html"
        and re.fullmatch(
            r"/assets/[^/]+-[A-Za-z0-9_-]{8}\."
            r"(?:js|css|wasm|svg|webp|png|jpe?g|gif|avif|ico|woff2?|ttf|otf)",
            request.path,
        )
    ):
        static_path = safe_join(app.static_folder, request.path.lstrip("/"))
        if static_path is not None and os.path.isfile(static_path):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return response


@app.after_request
def gzip_static(response):
    # ui/dist 里的静态资源由 Flask 静态路由直接服务，
    # 通过 after_request 统一对支持 gzip 的客户端返回预压缩 .gz 文件。
    path = request.path.lstrip("/")
    # 根入口 / 对应 index.html，同样预压缩
    if not path:
        path = "index.html"
    if not path.endswith((".js", ".css", ".html", ".json", ".svg", ".map", ".wasm")):
        return response
    static_path = safe_join(app.static_folder, path)
    if (
        response.status_code not in {200, 304}
        or static_path is None
        or not os.path.isfile(static_path)
    ):
        return response
    gz_path = static_path + ".gz"
    if not os.path.isfile(gz_path):
        return response

    # 同一 URL 有 gzip 与 identity 两种表示，两类响应都必须声明 Vary。
    response.vary.add("Accept-Encoding")
    if request.accept_encodings["gzip"] <= 0:
        return response

    if response.status_code == 304:
        response.headers.pop("ETag", None)
        if not request.if_none_match or request.if_none_match.star_tag:
            return response
        # Flask validated the original file before choosing the gzip representation.
        response.status_code = 200

    # send_from_directory 可能返回 direct_passthrough 响应；替换内容前先关闭。
    response.direct_passthrough = False
    with open(gz_path, "rb") as f:
        response.set_data(f.read())
    response.headers["Content-Encoding"] = "gzip"
    response.headers["Content-Type"] = mimetypes.guess_type(path)[0] or (
        "application/octet-stream"
    )
    # ETag 基于原始文件，压缩表示不能复用。
    response.headers.pop("ETag", None)
    return response


@app.errorhandler(404)
def not_found(e):
    path = request.path
    static_route = request.endpoint in {None, "static", "serve_index"}
    if not static_route or request.method not in {"GET", "HEAD"}:
        return {"error": "Not Found"}, 404

    if path == "/docs" or path.startswith("/docs/"):
        try:
            return send_from_directory(
                app.static_folder, path.strip("/") + "/index.html"
            )
        except NotFound:
            return "<h1>404 Not Found</h1>", 404

    if _is_frontend_page(path):
        return send_from_directory(app.static_folder, "index.html")

    # 未知 API 和缺失资源必须保留 404，不能用首页掩盖错误。
    root = path.strip("/").split("/", 1)[0]
    api_roots = {
        rule.rule.strip("/").split("/", 1)[0]
        for rule in app.url_map.iter_rules()
        if rule.endpoint not in {"static", "serve_index"}
    }
    resource_roots = {
        "assets",
        "avatar",
        "depot",
        "building_skill",
        "basement_skill",
        "screenshots",
    }
    if (
        _is_html_navigation()
        and root not in api_roots | resource_roots
        and not Path(path).suffix
    ):
        # 保留 Vue 的未知页面提示；接口客户端和静态资源请求不进入该兜底。
        return send_from_directory(app.static_folder, "index.html")
    return {"error": "Not Found"}, 404


@app.post("/admin/mumu-ads")
@require_token
def mumu_ad_settings():
    if (
        not getattr(app, "token", "")
        or request.environ.get("mower.relay")
        or request.remote_addr not in {"127.0.0.1", "::1"}
        or urlparse(request.host_url).hostname not in {"127.0.0.1", "localhost", "::1"}
        or not request.headers.get("Origin")
        or not _diagnostic_delete_origin_allowed(request.headers["Origin"])
    ):
        abort(403)
    from arknights_mower.utils.managed_device import settings_managed

    if settings_managed():
        abort(403)
    if sys.platform != "win32":
        return {"message": "仅支持 Windows 版 MuMu。"}, 400

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or set(payload) != {"action"}:
        return {"message": "请选择 MuMu 广告操作。"}, 400
    from arknights_mower.utils.device import mumu_ads

    action = payload["action"]
    if action not in mumu_ads.ACTIONS:
        return {"message": "不支持该操作。"}, 400

    try:
        with ExitStack() as stack:
            if action != "status":
                from arknights_mower.__main__ import device_control

                with (
                    backup_lock,
                    maa_maintenance_lock,
                    device_control.configuration_lock,
                ):
                    if device_control.active or (
                        mower_thread and mower_thread.is_alive()
                    ):
                        return {"message": "请先停止 Mower 任务并退出 MuMu。"}, 409
                    stack.enter_context(mumu_windows.maintenance())
            return mumu_ads.operate(action)
    except (mumu_ads.AdSettingsError, mumu_windows.ElevationError) as exc:
        return {"message": str(exc)}, 409


@app.route("/device/status", methods=["GET"])
@require_token
def device_status():
    from arknights_mower.__main__ import device_control

    status = device_control.settings_status()
    from arknights_mower.utils.managed_device import settings_managed

    status["manager_owned"] = settings_managed()
    status["active"] = status["active"] or bool(
        mower_thread and mower_thread.is_alive()
    )
    return status


@contextmanager
def device_operation_request():
    global device_operation_active_requests

    with backup_lock:
        device_operation_active_requests += 1
    try:
        yield
    finally:
        with backup_lock:
            device_operation_active_requests -= 1


@app.route("/device/preflight", methods=["POST"])
@app.route("/device/discover", methods=["POST"])
@app.route("/device/start", methods=["POST"])
@app.post("/device/<any(avd,redroid,genymotion):provider>/start")
@require_token
@device_operation_request()
def device_preflight(provider=None):
    from arknights_mower.__main__ import device_control
    from arknights_mower.utils.csleep import MowerExit
    from arknights_mower.utils.device.preflight import (
        GAME_PACKAGES,
        PreflightError,
        PreflightResult,
    )

    payload = request.get_json(silent=True)
    discovery = request.path == "/device/discover"
    start_bound = request.path == "/device/start"
    allowed = {"device"} if discovery else {"device", "confirmed_package"}
    if discovery or request.path == "/device/preflight":
        allowed.add("start_manager")
    if provider is not None:
        allowed.add("confirmed_instance")
    if not isinstance(payload, dict) or set(payload) - allowed:
        return {
            "error": "invalid_configuration",
            "message": "检测参数必须是设备配置对象",
        }, 400
    if "start_manager" in payload and type(payload["start_manager"]) is not bool:
        return {
            "error": "invalid_configuration",
            "message": "管理服务启动参数必须是布尔值",
        }, 400
    device = payload.get("device", {})
    if provider is not None and (
        not isinstance(payload.get("confirmed_instance"), str)
        or not payload["confirmed_instance"].strip()
    ):
        return {
            "error": "start_confirmation_required",
            "message": "请明确确认要启动的实例。",
        }, 400
    confirmed = payload.get("confirmed_package")
    if not isinstance(device, dict) or (
        confirmed is not None and confirmed not in GAME_PACKAGES
    ):
        return {
            "error": "invalid_configuration",
            "message": "设备配置或游戏包无效",
        }, 400
    from arknights_mower.utils import managed_device

    if managed_device.settings_managed():
        try:
            proposed = config.conf.updated({"device": device})
        except (ValidationError, ValueError) as exc:
            return {"error": "invalid_configuration", "message": str(exc)}, 400
        if managed_device.changed(config.conf, proposed) or (
            confirmed is not None and confirmed != config.conf.device.game_package
        ):
            return {
                "error": "manager_owned_setting",
                "message": "设备连接与性能设置只能在多开管理器中修改",
            }, 403
    if _mumu_maintenance_active():
        return {"message": "正在修改 MuMu 设置，请稍后操作设备。"}, 409
    if mower_thread and mower_thread.is_alive():
        return {
            **device_control.settings_status(),
            "ok": False,
            "error": {
                "code": "device_session_active",
                "message": "请停止当前任务后重新检测设备。",
                "action": "stop",
                "fields": [],
            },
        }, 409
    try:
        # Draft inspection is deliberately separate from /conf persistence.
        configuration = config.conf.updated({"device": device})
        if (
            configuration.device.preset_id
            in {
                "macos.bluestacks_air",
                "macos.mumu_pro",
                "manual.other",
                "manual.physical",
            }
            and "last_serial" in device
        ):
            # An explicit manual/Air target in a read-only draft is a new choice,
            # even if it equals the previous profile's endpoint.
            # Persisted binding changes still clear endpoints through /conf.
            configuration.device.last_serial = device["last_serial"]
    except (ValidationError, ValueError) as exc:
        return {"error": "invalid_configuration", "message": str(exc)}, 400
    try:
        with ExitStack() as operation:
            if sys.platform == "win32":
                operation.enter_context(mumu_windows.device_operation())
            if payload.get("start_manager"):
                prepared = device_control.prepare_mumu_pro_manager(configuration)
                if not prepared.ok:
                    return prepared.to_dict()
            if discovery:
                return device_control.discover(configuration).to_dict()
            if start_bound:
                return device_control.start_bound(
                    configuration, confirmed_package=confirmed
                ).to_dict()
            if provider is not None:
                launch = {
                    "avd": device_control.start_avd,
                    "redroid": device_control.start_redroid,
                    "genymotion": device_control.start_genymotion,
                }[provider]
                return launch(
                    configuration,
                    confirmed_instance=payload["confirmed_instance"],
                    confirmed_package=confirmed,
                ).to_dict()
            result = device_control.preflight(
                configuration, confirmed_package=confirmed
            )
            managed_device.log_connection_test(result)
            return result.to_dict()
    except mumu_windows.ElevationError as exc:
        return {"message": str(exc)}, 409
    except MowerExit:
        return PreflightResult(
            False,
            "",
            "cancelled",
            "",
            error=PreflightError(
                "device_operation_cancelled",
                "设备操作已取消；若设备会话或进程正在关闭，请等待完成后重试。",
            ),
        ).to_dict()


@app.route("/device/performance-test", methods=["GET", "POST", "DELETE"])
@require_token
def device_performance_test():
    global mower_thread
    from arknights_mower.__main__ import device_control

    if request.method == "GET":
        return _performance_test_status()
    payload = request.get_json(silent=True)
    if request.method == "DELETE":
        with maa_maintenance_lock:
            status = _performance_test_status()
            if not isinstance(payload, dict) or set(payload) != {"id"}:
                return {"message": "请指定要取消的性能测试"}, 400
            if status.get("id") != payload["id"] or status["status"] != "running":
                return {"message": "该性能测试已结束或被替换"}, 409
            performance_test_cancel.set()
            _report_performance_test({"message": "正在取消测试并退出选人页"})
            return _performance_test_status()
    if payload != {}:
        return {"message": "性能测试使用已保存的设置，请先保存当前配置"}, 400
    _collect_maa_check_result()
    with (
        backup_lock,
        maa_maintenance_lock,
        maa_check_lock,
        device_control.configuration_lock,
    ):
        if (
            shutdown.closing
            or active_job()
            or _mumu_maintenance_active()
            or device_control.active
            or (mower_thread and mower_thread.is_alive())
            or _job_running(maa_update_job)
            or _job_running(maa_resource_update_job)
            or resource_update.running()
            or maa_check_job["status"] == "running"
        ):
            return {"message": "请停止当前任务并等待设备操作结束后测试"}, 409
        configuration = config.conf.model_copy(deep=True)
        performance_test_cancel.clear()
        config.stop_mower.clear()
        with performance_test_lock:
            performance_test_job.clear()
            performance_test_job.update(
                {
                    "id": uuid4().hex,
                    "started_ns": time.time_ns(),
                    "status": "running",
                    "phase": "starting",
                    "recommended_mode": None,
                    "trials": [],
                    "message": "正在连接设备",
                    "device": configuration.device.model_dump(),
                    "timing": {
                        key: getattr(configuration, key)
                        for key in (
                            "screenshot_interval",
                            "selection_poll_interval",
                            "selection_transition_timeout",
                        )
                    },
                }
            )
        mower_thread = Thread(
            target=_run_performance_test, args=(configuration,), daemon=True
        )
        # The shared worker slot also gates starts, updates and process shutdown.
        set_mower_thread(None)
        try:
            mower_thread.start()
        except Exception:
            mower_thread = None
            set_mower_thread(None)
            _report_performance_test(
                {"status": "failed", "message": "未能启动性能测试"}
            )
            raise
        _cancel_scheduled_start()
        return _performance_test_status(), 202


@app.route("/device/performance-test/screenshot", methods=["GET"])
@require_token
def performance_test_screenshot():
    from arknights_mower.views.screenshot import latest_screenshot_response

    with performance_test_lock:
        if performance_test_job["status"] != "running" or request.args.get(
            "id"
        ) != performance_test_job.get("id"):
            return {"message": "该性能测试已结束或被替换"}, 404
        return latest_screenshot_response(after_ns=performance_test_job["started_ns"])


@app.route("/device/boss_key", methods=["POST"])
@require_token
def device_boss_key():
    from arknights_mower.utils.device.window import trigger_simulator_boss_key

    payload = request.get_json(silent=True) or {}
    from arknights_mower.utils.managed_device import settings_managed

    if (
        settings_managed()
        and payload.get("hotkey", config.conf.device.simulator_hotkey)
        != config.conf.device.simulator_hotkey
    ):
        return {
            "error": "manager_owned_setting",
            "message": "请在多开管理器中设置模拟器老板键",
        }, 403
    hotkey = (
        payload.get("hotkey")
        or getattr(config.conf.device, "simulator_hotkey", "")
        or getattr(config.conf.simulator, "hotkey", "")
    )
    result = trigger_simulator_boss_key(hotkey, delay=0.0)
    return result, (200 if result.get("ok") else 400)


def _weekly_plan_conflict():
    return {
        "error": "weekly_plan_changed",
        "message": "周计划已切换或活动绑定已清理，本次修改未保存。请记下修改，刷新页面后重试",
    }, 409


@app.route("/conf", methods=["GET", "POST", "PATCH"])
@require_token
def load_config():
    # 主表的高级设置经由配置接口另存，也要在导入或还原后拦住旧页面。
    if request.method == "PATCH" and (conflict := _plan_conflict(config.plan)):
        return conflict
    if request.method == "GET":
        try:
            from arknights_mower.utils.config.weekly_plan_loader import (
                get_weekly_plan_manager,
            )

            manager = get_weekly_plan_manager()
            manager.maybe_switch_expired_activity_plan()
            manager.sync_active_plan_to_config()
        except Exception:
            logger.exception("Failed to sync active weekly plan before returning /conf")
            manager = None
        from arknights_mower.utils.workshop_config import read_user_config

        data = read_user_config()
        from arknights_mower.utils.performance import (
            effective_performance_profile,
            is_android_runtime,
        )

        data["runtime_platform"] = "android" if is_android_runtime() else __system__
        from arknights_mower.utils.managed_device import (
            enabled,
            extra_settings_allowed,
            settings_managed,
        )

        data["manager_owned_device"] = settings_managed()
        data["web_access_editable"] = not enabled() and not is_android_runtime()
        if data["manager_owned_device"]:
            data["extra_settings_visible"] = extra_settings_allowed(config.conf)
        if enabled():
            data["manager_inherited_settings"] = sorted(
                config.manager_inherited_settings
            )

        performance = effective_performance_profile(
            config.conf,
            config.operation_feedback_avg,
            config.operation_feedback_count,
            config.operation_feedback_mode,
            config.operation_feedback_cap,
        )
        data["performance_effective_mode"] = performance.mode
        if manager is not None:
            active = manager.get_active_plan_key()
            data["maa_weekly_plan_active"] = active
            revision = manager.get_inventory_config(active).get("binding_revision")
            if isinstance(revision, str):
                data["maa_stage_binding_revision"] = revision
        return data
    else:
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return {
                "error": "invalid_configuration",
                "message": "配置必须是 JSON 对象",
            }, 400
        req = dict(payload)
        binding_revision = req.pop("maa_stage_binding_revision", None)
        req.pop("manager_inherited_settings", None)
        from arknights_mower.utils import managed_device

        if managed_device.settings_managed() and "start_automatically" in req:
            if req["start_automatically"] != config.conf.start_automatically:
                return {
                    "error": "manager_owned_setting",
                    "message": "请在多开管理器中修改启动后自动开始任务设置",
                }, 403
            req.pop("start_automatically")
        if managed_device.settings_managed() and "extra_settings_visible" in req:
            if req["extra_settings_visible"] != managed_device.extra_settings_allowed(
                config.conf
            ):
                return {
                    "error": "manager_owned_setting",
                    "message": "请通过多开管理器修改更新与维护开关",
                }, 403
            req.pop("extra_settings_visible")
        protected = managed_device.protected_settings(config.conf)
        window_keys = ("port", "token") if managed_device.enabled() else ()
        managed_window = isinstance(req.get("webview"), dict) and any(
            key in req["webview"] for key in window_keys
        )
        if managed_device.settings_managed() and (
            set(req) & set(protected) or managed_window
        ):
            try:
                proposed = config.conf.updated(req)
            except (ValidationError, ValueError) as exc:
                return {"error": "invalid_configuration", "message": str(exc)}, 400
            if any(
                getattr(config.conf, key) != getattr(proposed, key) for key in protected
            ) or (
                any(
                    getattr(proposed.webview, key) != getattr(config.conf.webview, key)
                    for key in window_keys
                )
            ):
                return {
                    "error": "manager_owned_setting",
                    "message": "请通过多开管理器修改受管理的设置，或开启该实例的额外设置",
                }, 403
            # Legacy full forms may echo these values; they do not own them.
            for key in protected:
                req.pop(key, None)
            if managed_window:
                for key in window_keys:
                    req["webview"].pop(key, None)
        if "updates_enabled" in req:
            if req["updates_enabled"] != config.conf.updates_enabled:
                return {
                    "error": "manager_owned_setting",
                    "message": "请在实例退出后通过多开管理器修改更新与维护开关",
                }, 403
            req.pop("updates_enabled")
        if "ai_assistant_enabled" in req:
            if req["ai_assistant_enabled"] != config.conf.ai_assistant_enabled:
                return {
                    "error": "manager_owned_setting",
                    "message": "请在实例停止后通过多开管理器修改 Mower AI 助手开关",
                }, 403
            req.pop("ai_assistant_enabled")
        from arknights_mower.__main__ import device_control

        if _performance_test_status()["status"] == "running" and set(req) & {
            "performance_mode",
            "low_frame_rate_mode",
            "screenshot_interval",
            "selection_poll_interval",
            "selection_transition_timeout",
        }:
            return {
                "error": "performance_test_active",
                "message": "请等待性能测试结束后修改档位或时间参数",
            }, 409

        if device_control.active or (mower_thread and mower_thread.is_alive()):
            try:
                proposed = config.conf.updated(req)
            except (ValidationError, ValueError) as exc:
                return {"error": "invalid_configuration", "message": str(exc)}, 400
            if device_control.configuration_changes_target(proposed):
                return {
                    "error": "device_session_active",
                    "message": "设备会话正在运行，请停止任务后修改目标或截图、触控设置",
                }, 409
        from arknights_mower.utils.maa_copilot import missing_new_queue_scripts

        try:
            missing = missing_new_queue_scripts(config.conf, req)
        except ValueError as exc:
            return {"error": "invalid_configuration", "message": str(exc)}, 400
        if missing:
            return {
                "error": "copilot_scripts_missing",
                "code": "copilot_scripts_missing",
                "missing_scripts": missing,
                "message": "部分作业文件已不存在，请刷新作业库后重新导入",
            }, 409
        requested_plan_key = str(req.pop("maa_weekly_plan_active", "")).strip()
        from arknights_mower.utils.config.weekly_plan_loader import (
            get_weekly_plan_manager,
        )

        manager = get_weekly_plan_manager()
        active_plan_key = manager.get_active_plan_key()
        inventory_fields = {
            "enabled": "maa_stage_inventory_enable",
            "limit_rules": "maa_stage_limit_rules",
            "ratio_rules": "maa_stage_ratio_rules",
        }
        if any(field in req for field in inventory_fields.values()):
            plans = manager.get_plans()
            plan_key = (
                requested_plan_key
                if requested_plan_key in plans
                else active_plan_key
                if not requested_plan_key
                else ""
            )
            if plan_key:
                inventory_config = manager.get_inventory_config(plan_key)
                if (
                    "maa_stage_ratio_rules" in req
                    and binding_revision != inventory_config.get("binding_revision")
                ):
                    return _weekly_plan_conflict()
                for key, field in inventory_fields.items():
                    if field in req:
                        inventory_config[key] = req[field]
                if not manager.set_inventory_config(plan_key, inventory_config):
                    return {"error": "Invalid weekly plan inventory config"}, 400

            # 方案刚在另一请求中切换或删除时，迟到的旧方案自动保存只更新仍存在的
            # 原方案；写入全局运行时配置前恢复当前方案规则，避免串到新方案。
            runtime_plan_key = manager.get_active_plan_key()
            if plan_key != runtime_plan_key:
                active_inventory_config = manager.get_inventory_config(runtime_plan_key)
                for key, field in inventory_fields.items():
                    req[field] = active_inventory_config[key]
        req["maa_weekly_plan"] = [
            item.model_dump() for item in config.conf.maa_weekly_plan
        ]
        from arknights_mower.utils.workshop_config import save_user_config

        previous_token = config.conf.webview.token
        try:
            state = save_user_config(req)
        except (ValidationError, ValueError) as exc:
            return {"error": "invalid_configuration", "message": str(exc)}, 400
        except OSError:
            logger.exception("Failed to save configuration")
            return {
                "error": "configuration_save_failed",
                "message": "配置保存失败，请检查文件权限或稍后重试",
            }, 500
        if previous_token != config.conf.webview.token and (
            relay := app.extensions.get("mower_relay")
        ):
            notify = request.environ.get("mower.relay_token_changed", relay.start)
            notify()
        if request.method == "PATCH":
            from arknights_mower.utils.workshop_config import read_user_config

            return {**read_user_config(), **state}
        if "workshop_manual_settings" in req or "workshop_settings_generation" in req:
            return {"message": "New config saved!", **state}
        return "New config saved!"


def _plan_revision(plan):
    # 按实际排班内容判断，导入和还原运行排班也会使旧页面的版本失效。
    return hashlib.sha256(plan.model_dump_json().encode()).hexdigest()


def _plan_document(plan):
    document = plan.model_dump(exclude_none=True)
    if request.args.get("include_revision") == "1":
        document["plan_revision"] = _plan_revision(plan)
    return document


def _plan_conflict(plan):
    # 同一档案内的读取、校验和写入均由请求级 backup_lock 串行处理。
    revision = request.args.get("plan_revision")
    if revision is not None and revision != _plan_revision(plan):
        return {
            "error": "plan_changed",
            "message": "排班已在别处更新，本页修改未保存",
        }, 409


def _plan_saved(plan, message):
    result = {"message": message}
    if "plan_revision" in request.args:
        result["plan_revision"] = _plan_revision(plan)
    return result


@app.route("/plan", methods=["GET", "POST"])
@require_token
def load_plan_from_json():
    if request.method in {"GET", "HEAD"}:
        return _plan_document(config.plan)
    else:
        from arknights_mower.utils.workshop_config import workshop_lock

        if conflict := _plan_conflict(config.plan):
            return conflict
        try:
            plan = config.PlanModel(**request.json)
            # 校验随排班保存的设置；网页配置保存仍负责更新运行配置。
            apply_advanced_settings(config.conf, plan.advanced_settings)
        except (ValidationError, ValueError) as exc:
            return {"error": "invalid_configuration", "message": str(exc)}, 400
        with workshop_lock:
            previous_plan = config.plan
            config.plan = plan
            try:
                config.save_plan()
            except Exception:
                config.plan = previous_plan
                raise
        return _plan_saved(plan, "New plan saved。")


@app.route("/rescue-plan", methods=["GET", "POST"])
@require_token
def rescue_plan_route():
    if request.method in {"GET", "HEAD"}:
        return _plan_document(config.rescue_plan)
    if conflict := _plan_conflict(config.rescue_plan):
        return conflict
    try:
        plan = config.PlanModel(**request.json)
    except (ValueError, TypeError):
        return {"error": "救急排班格式无效"}, 400
    _save_rescue_plan(plan)
    return _plan_saved(plan, "救急排班已保存")


def _save_rescue_plan(plan):
    from arknights_mower.utils.workshop_config import workshop_lock

    with workshop_lock:
        previous = config.rescue_plan
        config.rescue_plan = plan
        try:
            config.save_rescue_plan()
        except Exception:
            config.rescue_plan = previous
            raise


@app.route("/rescue-plan/validate", methods=["POST"])
@require_token
def validate_rescue_plan_route():
    from arknights_mower.utils.emergency_plan import (
        effective_rescue_plan,
        validate_rescue_schedule,
    )
    from arknights_mower.utils.schedule_roster import collect_roster_warnings

    warnings = []
    try:
        warnings = collect_roster_warnings(
            build_global_plan(plan_model=config.rescue_plan)
        )
        data = Operators(build_global_plan())
        error = data.init_and_validate()
        if error:
            return {"success": False, "message": str(error), "warnings": warnings}
        validate_rescue_schedule(data, config.rescue_plan)
        if data.backup_plans or config.rescue_plan.backup_plans:
            return {
                "success": True,
                "warnings": warnings,
                "status": "incomplete",
                "message": "救急表自身校验通过；排班含副表条件，设施类型、等级及产物仍需在初始化实测后按双方生效排班核验。",
            }
        effective_rescue_plan(data, config.rescue_plan)
    except (ValueError, TypeError) as exc:
        return {"success": False, "message": str(exc), "warnings": warnings}
    return {"success": True, "message": "救急排班验证通过", "warnings": warnings}


@app.route("/plan/restore-running", methods=["POST"])
@require_token
def restore_running_plan():
    from arknights_mower.__main__ import base_scheduler
    from arknights_mower.utils.workshop_config import workshop_lock

    if not mower_thread or not mower_thread.is_alive() or base_scheduler is None:
        return {"error": "Mower 未运行，无法还原运行排班"}, 409
    source_plan = getattr(base_scheduler, "source_plan", None)
    if source_plan is None:
        return {"error": "运行排班尚未就绪"}, 409

    with workshop_lock:
        previous_plan = config.plan
        previous_conf = config.conf
        try:
            restored = config.PlanModel(**source_plan)
            if restored.advanced_settings is None:
                return {"error": "运行排班缺少高级设置快照，请重启 Mower 后重试"}, 409
            restored_conf = apply_advanced_settings(
                previous_conf, restored.advanced_settings
            )
        except (ValidationError, ValueError, TypeError) as exc:
            return {"error": "运行排班快照无效", "message": str(exc)}, 400
        try:
            originals = {
                path: path.read_bytes() if path.exists() else None
                for path in (config.plan_path, config.conf_path)
            }
        except OSError:
            logger.exception("读取还原前的配置文件失败")
            return {"error": "无法读取当前配置文件，请检查文件权限"}, 500
        config.plan = restored
        config.conf = restored_conf
        try:
            config.save_plan()
            config.save_conf()
        except Exception:
            config.plan = previous_plan
            config.conf = previous_conf
            for path, content in originals.items():
                try:
                    if content is None:
                        path.unlink(missing_ok=True)
                    else:
                        config.atomic_write(
                            path, lambda stream, raw=content: stream.buffer.write(raw)
                        )
                except OSError:
                    logger.exception("还原失败后的配置文件回滚失败：%s", path)
            logger.exception("运行排班及高级设置还原失败")
            return {"error": "还原写入失败，请检查文件权限及日志"}, 500
    return {"message": "已还原为当前运行排班及高级设置"}


@app.route("/operator")
@require_token
def operator_list():
    from arknights_mower.data import agent_list

    return agent_list


@app.route("/facility-state")
@require_token
def facility_state():
    """返回运行中或最近一次运行缓存里的生产设施状态。"""
    states = {}
    if mower_thread and mower_thread.is_alive():
        from arknights_mower.__main__ import base_scheduler

        if base_scheduler and base_scheduler.op_data:
            states = base_scheduler.op_data.facility_states
    if not states:
        saved = load_state() or {}
        states = saved.get("facility_states", {})
    return {room: dict(state) for room, state in states.items()}


@app.route("/shop")
@require_token
def shop_list():
    from arknights_mower.data import shop_items

    return list(shop_items.keys())


@app.route("/item")
@require_token
def item_list():
    kind = request.args.get("kind")
    if kind == "workshop-materials":
        return workshop_material_options()
    if kind == "deer-fodder":
        from arknights_mower.utils.workshop_fodder import deer_fodder_materials

        return deer_fodder_materials()

    from arknights_mower.data import workshop_formula

    return list(workshop_formula.keys())


def workshop_material_options():
    from arknights_mower.data import workshop_formula
    from arknights_mower.utils.workshop_recipes import workshop_material_rarities

    # 配方表只读一次：稀有度和配方（产物、原料与数量、龙门币、产出数量）来自同一份数据，
    # 前端用配方画出原料到产物的合成关系。家具零件的几种配方名称不同（家具零件_碳……），
    # 产物都是家具零件，前端按产物显示图标。
    formulas = dict(workshop_formula.items())
    return [
        {
            "name": name,
            "item": formulas[name].get("output_name") or name,
            "rarity": rarity,
            "costs": dict(formulas[name].get("costs") or {}),
            "gold": formulas[name].get("goldCost") or 0,
            "count": formulas[name].get("output_count") or 1,
        }
        for name, rarity in workshop_material_rarities(formulas).items()
    ]


@app.route("/depot/readdepot")
@require_token
def read_depot():
    from datetime import datetime as _dt

    from arknights_mower.utils import depot

    cultivate_ok = False
    cultivate_msg = "未同步"
    cultivate_json = get_path("@app/tmp/cultivate.json")
    if os.path.exists(cultivate_json):
        cultivate_ok = True
        cultivate_msg = _dt.fromtimestamp(os.path.getmtime(cultivate_json)).strftime(
            "%Y-%m-%d %H:%M:%S"
        )

    data = depot.读取仓库()
    return {"depot": data, "cultivate_ok": cultivate_ok, "cultivate_msg": cultivate_msg}


@app.route("/depot/history")
@require_token
def depot_history():
    """仓库快照序列，供仓库页做环比与趋势。

    取多少条由设置里的"仓库历史条数"决定（默认 3000）：请求参数只能在此之内再往下收，
    参数缺失或写坏都按设置走，所以页面自己不用知道这个数。完整库存快照每条约 2.4KB，
    3000 条约 7MB，觉得重就在设置里调小。数据源是 depotresult.csv 与 depotmerged.csv，
    为空/损坏时返回空数组而不是报错——趋势是锦上添花，不该让仓库页整体进错误态。
    """
    from arknights_mower.utils import depot

    return {"snapshots": depot.读取仓库历史(depot.历史条数(request.args.get("limit")))}


@app.route("/stage/orundum-efficiency")
@require_token
def stage_orundum_efficiency():
    """单独读取当前活动的每理智合成玉产量，外部请求不阻塞本地选关。"""
    from arknights_mower.utils.config.weekly_plan_loader import WeeklyPlanManager
    from arknights_mower.utils.orundum_efficiency import current_efficiencies

    return current_efficiencies(WeeklyPlanManager._current_server_timestamp())


@app.route("/stage/latest-activity")
@require_token
def stage_latest_activity():
    """刷理智周计划的活动材料关，包含资源包中的预载复刻。

    返回 [{value, label, code, materials}]，按活动分组。材料仅 MATERIAL 常规掉落
    （剔 ACTIVITY_ITEM/COMPLETE）；库存取自 @app/tmp/cultivate.json（{id: count}），
    该材料缺档时按 0 完整显示。
    """
    from arknights_mower.data import key_mapping, stage_data_full
    from arknights_mower.utils.config.weekly_plan_loader import WeeklyPlanManager
    from arknights_mower.utils.weekly_stage import (
        build_options,
        select_latest_activity_stages,
    )

    in_path = get_path("@app/tmp/cultivate.json")
    inventory = {}
    if os.path.exists(in_path):
        try:
            with open(in_path, "r", encoding="utf-8") as f:
                cdata = json.load(f)
            for item in cdata.get("data", {}).get("items", []):
                count = int(item.get("count", 0))
                if count > 0:
                    inventory[item.get("id", "")] = count
        except (OSError, ValueError):
            inventory = {}

    selected = select_latest_activity_stages(
        list(stage_data_full),
        key_mapping,
        WeeklyPlanManager._current_server_timestamp(),
    )
    return build_options(selected, inventory)


def _event_rerun_status(event):
    from arknights_mower.solvers import record
    from arknights_mower.utils.event_rerun import STAGE_SECONDS

    reasons = {}
    progress = (
        record.event_rerun_status(event["key"], failure_reasons=reasons)
        if event
        else {}
    )
    stages = {stage["code"] for stage in event["stages"]} if event else set()
    return {
        "event": event,
        "stage_seconds": STAGE_SECONDS,
        "progress": {code: value for code, value in progress.items() if code in stages},
        "failure_reasons": {
            code: reason for code, reason in reasons.items() if code in stages
        },
        "retryable_failures": [
            code
            for code, status in progress.items()
            if code in stages
            and status == "failed"
            and record.event_rerun_failure_retries(reasons.get(code))
        ],
    }


def _read_event_rerun_status():
    from arknights_mower.utils.event_rerun import current_rerun

    with backup_lock:
        try:
            return _event_rerun_status(current_rerun())
        except (OSError, ValueError, sqlite3.Error):
            logger.exception("读取复刻SS活动关卡或进度失败")
            return {"message": "暂时无法读取复刻关卡进度，请稍后重试"}, 503


@app.get("/stage/event-rerun")
@require_token
def stage_event_rerun_status():
    return _read_event_rerun_status()


@app.patch("/stage/event-rerun")
@require_token
def update_event_rerun_stage():
    from arknights_mower.solvers import record
    from arknights_mower.utils.event_rerun import current_rerun

    data = request.get_json(silent=True)
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("event_key"), str)
        or not isinstance(data.get("stage"), str)
        or data.get("expected") not in ("pending", "attempted", "completed", "failed")
        or type(data.get("completed")) is not bool
    ):
        return {"message": "关卡状态无效"}, 400
    with backup_lock:
        event = current_rerun()
        if not event or data["event_key"] != event["key"]:
            return {"message": "活动期次已变更，请刷新后重试"}, 409
        code = data["stage"]
        if not any(stage["code"] == code for stage in event["stages"]):
            return {"message": "请选择本期普通战斗关"}, 400
        if not record.set_event_rerun_completion(
            event["key"], code, data["expected"], data["completed"]
        ):
            return {"message": "关卡正在执行或状态已变更，请刷新后重试"}, 409
        return _event_rerun_status(event)


@app.route("/stage/inventory-rules")
@require_token
def stage_inventory_rules():
    """库存选关配置所需的关卡、默认掉落、物品及库存快照。"""
    from arknights_mower.utils.config.weekly_plan_loader import WeeklyPlanManager
    from arknights_mower.utils.maa_stage_inventory import (
        build_item_options,
        build_stage_options,
        load_inventory_snapshot,
    )

    inventory, updated_at = load_inventory_snapshot()
    stages, suggestions = build_stage_options(
        weekly_plan=config.conf.maa_weekly_plan,
        limit_rules=config.conf.maa_stage_limit_rules,
        ratio_rules=config.conf.maa_stage_ratio_rules,
        now=WeeklyPlanManager._current_server_timestamp(),
    )
    return {
        "stages": stages,
        "items": build_item_options(),
        "inventory": inventory,
        "inventory_updated_at": updated_at,
        "activity_ratio_suggestions": suggestions,
        "activity_ratio_suggestion": suggestions[0] if suggestions else None,
    }


def runtime_deployment():
    from arknights_mower.utils.performance import is_android_runtime
    from arknights_mower.utils.update_runtime import frozen

    if is_android_runtime() or frozen():
        return "release"
    if app.extensions.get("software_update_provider") is not None:
        return None
    return "source"


@app.route("/status")
@require_token
def get_status():
    from arknights_mower.utils import crash_recovery

    crash_notice = crash_recovery.status()
    with scheduled_start_lock:
        start_at = scheduled_start_at.isoformat() if scheduled_start_at else None
    now = datetime.datetime.now()
    response = {
        "host_clock": {
            "weekday": now.weekday(),
            "minute_of_day": now.hour * 60 + now.minute,
        },
        "deployment": runtime_deployment(),
        "updates_enabled": app.config["UPDATES_ENABLED"],
        "ai_assistant_enabled": app.config["AI_ASSISTANT_ENABLED"],
        "desktop_startup_handled": bool(app.config.get("DESKTOP_STARTUP_HANDLED")),
        "auto_start_handled": bool(
            app.config.get("DESKTOP_STARTUP_HANDLED")
            or os.environ.get("MOWER_RESTART_JOB")
            or crash_notice["active"]
            or crash_recovery.cancelled()
        ),
        "crash_recovery": crash_notice,
        "plan_condition": [],
        "status": "stopped",
        "scheduled_start_at": start_at,
        "stop_after_round": bool(
            mower_thread and mower_thread.is_alive() and round_stop.pending()
        ),
        "next_task_time": None,
        "remaining_seconds": None,
        "maintenance_pause": None,
    }
    if mower_thread and mower_thread.is_alive():
        from arknights_mower.__main__ import (
            base_scheduler,
            device_control,
            get_manual_pause,
        )

        response["maintenance_pause"] = get_manual_pause()

        device_state = device_control.status().status
        response["status"] = (
            "recovering"
            if device_state in {"failed", "paused"}
            or (device_state == "starting" and base_scheduler is not None)
            else "starting"
        )
        if base_scheduler is not None:
            op_data = base_scheduler.op_data
            if op_data is not None:
                response["plan_condition"] = list(op_data.plan_condition)
                for idx, plan in enumerate(op_data.backup_plans):
                    if response["plan_condition"][idx]:
                        response["plan_condition"][idx] = plan.name
                response["plan_condition"] = [
                    name for name in response["plan_condition"] if name
                ]
            if (
                device_state not in {"failed", "paused", "starting"}
                and op_data is not None
            ):
                response["status"] = (
                    "sleeping" if base_scheduler.sleeping else "working"
                )
            if base_scheduler.tasks and len(base_scheduler.tasks) > 0:
                response["next_task_time"] = base_scheduler.tasks[0].time.strftime(
                    "%Y-%m-%d %H:%M:%S"
                )
                response["remaining_seconds"] = int(
                    (base_scheduler.tasks[0].time - now).total_seconds()
                )
    return response


# 记录名、完成日期属性、尝试日期属性。
_DAILY_STATUS_RECORDS = (
    ("skland", "daily_skland", "daily_skland_attempt"),
    ("mail", "daily_mail", None),
    ("event_sign_in", "daily_event_sign_in", "daily_event_sign_in_attempt"),
    ("report", "daily_report", None),
    ("visit_friend", "daily_visit_friend", "daily_visit_friend_attempt"),
)
_MAA_DAILY_STATUS_KEYS = ("credit_fight", *AWARD_CHECKS)
daily_status_lock = RLock()
daily_status_cache = {"snapshot": None, "values": None}


def _daily_status_values(read, *, live=True):
    from arknights_mower.utils.task_activity import snapshot_activity_values

    values = {
        name: read(name)
        for _, completion, attempt in _DAILY_STATUS_RECORDS
        for name in (completion, attempt)
        if name
    }
    # MAA 回调可能同时修改这份记录，先复制再读取。
    completed = read("maa_daily_completed")
    values["maa_daily_completed"] = (
        dict(completed) if isinstance(completed, dict) else {}
    )
    values["activities"] = snapshot_activity_values(read, live=live)
    return values


def _daily_status_records(values, game_day):
    def reached(day):
        # 调度器在 daily_X < 游戏日时重新运行；旧快照里无法比较的值视为未完成。
        try:
            return day >= game_day
        except TypeError:
            return False

    records = {}
    for name, completion, attempt in _DAILY_STATUS_RECORDS:
        if reached(values.get(completion)):
            records[name] = "done"
        elif attempt and values.get(attempt) == game_day:
            records[name] = "attempted"
        else:
            records[name] = "pending"
    completed = values["maa_daily_completed"]
    for key in _MAA_DAILY_STATUS_KEYS:
        records[f"maa_{key}"] = (
            "done" if maa_check_done(key, completed.get(key), game_day) else "pending"
        )
    return records


def _saved_daily_status_values():
    """读取最近一次运行缓存的每日记录；同一行只解析一次，解析失败只记录一次。"""
    import pickle
    import sqlite3

    from arknights_mower.utils.task_activity import readonly_connection

    with daily_status_lock:
        try:
            with readonly_connection(get_path("@app/tmp/data.db")) as connection:
                row = connection.execute(
                    "SELECT time, state FROM saved_state ORDER BY time DESC LIMIT 1"
                ).fetchone()
        except sqlite3.Error:
            return None
        if row is None:
            return None
        saved_at, blob = row
        digest = hashlib.sha256(blob).digest() if isinstance(blob, bytes) else None
        snapshot = (saved_at, digest)
        if daily_status_cache["snapshot"] != snapshot:
            try:
                state = pickle.loads(blob)
                if not isinstance(state, dict):
                    raise TypeError(f"快照类型为 {type(state).__name__}")
                values = _daily_status_values(state.get, live=False)
            except Exception as exc:
                logger.warning("运行缓存 %s 无法读取每日记录：%s", saved_at, exc)
                values = None
            daily_status_cache.update(snapshot=snapshot, values=values)
        return daily_status_cache["values"]


@app.route("/daily-status")
@require_token
def get_daily_status():
    """只读返回游戏日记录、周期检查和待执行安排。"""
    from arknights_mower.utils.task_activity import (
        build_task_activities,
        read_long_progress,
    )

    server_now = get_server_time()
    game_day = server_now.date()
    values, source = None, "none"
    if mower_thread and mower_thread.is_alive():
        from arknights_mower.__main__ import base_scheduler

        if base_scheduler is not None and getattr(
            base_scheduler, "_state_restore_complete", False
        ):
            values = _daily_status_values(
                lambda name: getattr(base_scheduler, name, None)
            )
            source = "live"
    elif (values := _saved_daily_status_values()) is not None:
        source = "saved"
    progress = (
        read_long_progress(get_path("@app/tmp/data.db"), config.conf.maa_long_task_type)
        if values is not None and config.conf.maa_rg_enable
        else None
    )
    return {
        "game_day": game_day.isoformat(),
        "source": source,
        "records": {} if values is None else _daily_status_records(values, game_day),
        "activities": build_task_activities(
            None if values is None else values["activities"],
            source=source,
            game_day=game_day,
            now=server_now,
            conf=config.conf,
            progress=progress,
        ),
    }


@app.route("/start/<start_type>", methods=["GET", "POST"])
@require_token
def start(start_type, *, automatic=False):
    options = {"automatic": True} if automatic else {}
    if request.method == "GET":
        return str(_start_mower(start_type, **options)).lower()
    payload = request.get_json(silent=True)
    if (
        not isinstance(payload, dict)
        or set(payload) != {"preparation_serial"}
        or not _valid_preparation_serial(payload["preparation_serial"])
    ):
        return {
            "error": "invalid_preparation_consent",
            "message": "临时整备必须明确授权当前配置的实体设备 serial，且只用于本次启动。",
        }, 400
    return str(
        _start_mower(start_type, payload["preparation_serial"], **options)
    ).lower()


def _valid_preparation_serial(serial):
    return (
        isinstance(serial, str)
        and bool(serial.strip())
        and config.conf.device.preset_id == "manual.physical"
        and config.conf.device.last_serial == serial
    )


def _run_with_snapshot_recovery(saved_state, start_type, preparation_serial):
    """用同一工作线程接续已受理的启动。None 表示读取失败，空字典表示首次启动。"""
    from arknights_mower.__main__ import main
    from arknights_mower.utils import crash_recovery
    from arknights_mower.utils.csleep import MowerExit
    from arknights_mower.utils.email import send_message

    attempts = 0
    while True:
        if saved_state is not None:
            try:
                if preparation_serial is None:
                    return main(saved_state)
                return main(saved_state, preparation_serial=preparation_serial)
            except crash_recovery.SnapshotRestoreError:
                # main 已释放设备会话，一次性准备授权不能跨会话重用。
                preparation_serial = None
                saved_state = None
                logger.exception("未能完整恢复运行缓存，将重新读取原存档")

        if config.stop_mower.is_set() or shutdown.closing or crash_recovery.cancelled():
            raise MowerExit
        if attempts == 0:
            try:
                send_message(
                    "未能完整读取或恢复运行缓存，正在后台自动重试。"
                    "请检查数据库占用、文件权限和备份。点击停止可取消重试。"
                    "仅在确认放弃待办时选择「缓存清零重启」。",
                    subject="Mower 启动等待运行缓存恢复",
                    level="ERROR",
                )
            except Exception:
                logger.exception("发送启动重试通知失败")
        delays = crash_recovery.RETRY_DELAYS
        delay = delays[min(attempts, len(delays) - 1)]
        attempts += 1
        logger.warning("等待运行缓存恢复，%g 秒后自动重试启动", delay)
        if (
            config.stop_mower.wait(delay)
            or shutdown.closing
            or crash_recovery.cancelled()
        ):
            raise MowerExit
        saved_state = _read_start_state(start_type)
        if config.stop_mower.is_set() or shutdown.closing or crash_recovery.cancelled():
            raise MowerExit
        if saved_state is not None:
            logger.info("运行缓存已可读取，按原启动方式继续")


def _run_mower_worker(saved_state, preparation_serial=None, *, start_type="0"):
    """Recover failed workers through the existing saved-task boundary."""
    from arknights_mower.utils import crash_recovery
    from arknights_mower.utils.csleep import MowerExit
    from arknights_mower.utils.news_checker import MaintenanceInfo

    try:
        result = _run_with_snapshot_recovery(
            saved_state, start_type, preparation_serial
        )
        if isinstance(result, MaintenanceInfo):
            # main has already saved the queue and closed the device session.
            # Serialize this handoff with explicit stop/cancel and timer changes.
            with backup_lock, scheduled_start_lock:
                if shutdown.closing or crash_recovery.cancelled():
                    return
                _request_mower_stop()
                if not result.restart_after_update:
                    _cancel_scheduled_start()
                    logger.info("停服更新已停止任务，按用户选择关闭 Mower 进程")
                    shutdown.request("manual_server_update")
                    return
                start_at = _schedule_start(
                    max(0, (result.end - datetime.datetime.now()).total_seconds()),
                    start_type="0",
                )
            if start_at is None:
                logger.error("任务已停止，但旧预约无法失效，请检查后手动启动")
                return
            logger.info(f"停服更新已停止 Mower，已预约在 {start_at} 继续运行")
    except MowerExit:
        return
    except Exception as exc:
        if config.stop_mower.is_set():
            _request_mower_stop()
            logger.exception("工作线程已停止，请检查错误后手动启动")
            return
        if shutdown.closing:
            return
        try:
            action = crash_recovery.worker_failed(exc)
        except Exception:
            logger.exception("记录工作线程恢复失败，保留原任务和诊断")
            action = None
        if config.stop_mower.is_set() or crash_recovery.cancelled():
            return
        if action == "restart_game":
            logger.exception("工作线程发生异常，保留任务，重启游戏并重新观察后接续")
            return
        supervised = bool(
            os.environ.get("MOWER_SUPERVISOR_CHILD_REPORT")
            and os.environ.get("MOWER_SUPERVISOR_GENERATION")
        )
        if action == "restart_process" and supervised:
            logger.exception("助手内存申请失败，保留任务并请求监督进程重启助手")
            shutdown.request("worker_memory")
            return
        if action == "restart_process":
            crash_recovery._update(
                phase="failed",
                message="当前入口没有独立监督进程，保留任务等待手动启动。",
                resume_requested=False,
                worker_failure_blocked=True,
            )
        config.stop_mower.set()
        message = (
            f"同一故障连续自动恢复仍未解决，已暂停本次运行并保留任务。"
            f"请检查错误后点击开始重试。错误：{exc}"
            if action == "stop"
            else f"工作线程发生异常，当前入口无法自动恢复，已保留任务。"
            f"请检查错误后手动启动。错误：{exc}"
        )
        # Pausing a failed run does not withdraw the user's run intent.
        from arknights_mower.utils.email import send_message

        logger.exception("%s", message)
        try:
            send_message(message, subject="Mower 自动恢复未完成", level="ERROR")
        except Exception:
            logger.exception("发送工作线程故障通知失败")
    finally:
        round_stop.cancel()
        if saved_state and saved_state.get("_process_crash_recovery"):
            from arknights_mower.utils import crash_recovery

            crash_recovery.failed()


def _start_mower(
    start_type, preparation_serial=None, *, recovery_state=None, automatic=False
):
    from arknights_mower.utils import crash_recovery
    from arknights_mower.utils.instance_supervisor import task_intent

    def declined(reason):
        log = logger.debug if recovery_state is not None else logger.info
        log("本次未启动任务，%s", reason)
        return False

    automatic = automatic or recovery_state is not None
    if automatic and crash_recovery.cancelled():
        return declined("已取消自动启动")

    if recovery_state is not None and not crash_recovery.status().get("automatic"):
        return declined("自动恢复已停止")

    if shutdown.closing:
        return declined("Mower 正在退出")
    if _update_blocks_task_start():
        return declined("Mower 正在更新")

    with maa_maintenance_lock:
        if shutdown.closing:
            return declined("Mower 正在退出")
        if _update_blocks_task_start():
            return declined("Mower 正在更新")
        if _mumu_maintenance_active():
            return declined("MuMu 模拟器正在维护")
        if automatic and crash_recovery.cancelled():
            return declined("已取消自动启动")
        if recovery_state is not None and not crash_recovery.status().get("automatic"):
            return declined("自动恢复已停止")
        if preparation_serial is not None and not _valid_preparation_serial(
            preparation_serial
        ):
            return declined("临时整备授权与当前设备不符")
        if mower_thread and mower_thread.is_alive():
            return declined("已有工作线程在运行")
        if _job_running(maa_update_job):
            return declined("MAA 正在更新")
        if _job_running(maa_resource_update_job):
            return declined("MAA 资源正在更新")
        if resource_update.running():
            return declined("Mower 资源正在更新")
        if start_type != "2":
            start_type = crash_recovery.pending_start_type() or start_type
        current_recovery = crash_recovery.status()
        if (
            current_recovery["active"]
            and current_recovery.get("reason") != "worker_exception"
            and recovery_state is None
        ):
            if automatic:
                if not crash_recovery.status().get("automatic"):
                    return declined("自动恢复已停止")
            else:
                crash_recovery.request_resume(start_type)
                task_intent(True)
            return _retry_after_process_crash(preparation_serial=preparation_serial)
        # 创建 tmp 文件夹
        tmp_dir = get_path("@app/tmp")
        tmp_dir.mkdir(exist_ok=True)

        config.keep_game_on_stop.clear()
        config.stop_mower.clear()
        round_stop.cancel()
        saved_state = _read_start_state(start_type, recovery_state)
        return _launch_mower_worker(
            saved_state,
            start_type,
            preparation_serial,
            automatic,
            recovery_state is not None,
        )


def _read_start_state(start_type, recovery_state=None):
    """首次读取和重试都从原存档按同一启动方式准备任务。"""
    from arknights_mower.utils import crash_recovery

    try:
        saved_state = (
            recovery_state
            if recovery_state is not None
            else ({} if start_type == "2" else (load_state(strict=True) or {}))
        )
        if start_type == "1" and saved_state:
            # 等待区的换班也预约干员和床位，条件解除后会重新进入派发队列。
            saved_state = dict(saved_state, tasks=[], waiting_group_shifts=[])
        elif start_type == "3":
            from arknights_mower.utils.scheduler_task import replan_update_tasks

            saved_state = replan_update_tasks(saved_state)
        return saved_state
    except Exception as exc:
        if recovery_state is not None or crash_recovery.is_memory_error(exc):
            raise
        logger.exception("运行缓存暂时无法读取，交由工作线程自动重试")
        return None


def _launch_mower_worker(
    saved_state, start_type, preparation_serial, automatic, recovering
):
    global mower_thread
    from arknights_mower.utils import crash_recovery
    from arknights_mower.utils.instance_supervisor import task_intent

    worker_options = {}
    if start_type in ("1", "3"):
        worker_options["start_type"] = start_type
    if preparation_serial is not None:
        worker_options["preparation_serial"] = preparation_serial
    mower_thread = Thread(
        target=_run_mower_worker,
        args=(saved_state,),
        kwargs=worker_options,
        daemon=True,
    )
    # /task 路由（views/task.py）独立判定「mower 正在运行」，须与本模块同步
    set_mower_thread(mower_thread)
    log_stream.clear()
    try:
        if not automatic:
            crash_recovery.request_resume(start_type)
        task_intent(True, automatic=automatic)
        if recovering and not crash_recovery.status().get("automatic"):
            raise RuntimeError("用户已停止任务，取消自动启动")
        mower_thread.start()
    except BaseException:
        mower_thread = None
        set_mower_thread(None)
        config.stop_mower.set()
        try:
            wanted = automatic and crash_recovery.status().get("automatic", False)
            task_intent(wanted, automatic=wanted)
        except Exception:
            logger.exception("记录任务停止意图失败，工作线程未启动")
        raise
    _cancel_scheduled_start()

    return True


@app.route("/crash-recovery/status")
@require_token
def crash_recovery_status():
    from arknights_mower.utils import crash_recovery

    return crash_recovery.status()


def _retry_after_process_crash(*, preparation_serial=None):
    """Reuse ordinary startup with the saved queue after an automatic boundary."""
    from arknights_mower.utils import crash_recovery

    with maa_maintenance_lock:
        if (
            (mower_thread and mower_thread.is_alive())
            or shutdown.closing
            or _update_blocks_task_start()
            or _mumu_maintenance_active()
            or not crash_recovery.status().get("automatic")
        ):
            return False
        start_type = crash_recovery.status().get("start_type", "0")
        try:
            snapshot = None if start_type == "2" else load_state(strict=True)
        except Exception:
            crash_recovery.snapshot_failed()
            raise
        if shutdown.closing or not crash_recovery.status().get("automatic"):
            return False
        saved = crash_recovery.prepare_resume(snapshot)
        crash_recovery.begin()
        try:
            options = {"recovery_state": saved}
            if preparation_serial is not None:
                options["preparation_serial"] = preparation_serial
            accepted = _start_mower(start_type, **options)
        except Exception:
            crash_recovery.failed()
            raise
        if not accepted:
            crash_recovery.failed()
    return accepted


@app.route("/scheduled-start", methods=["PUT", "DELETE"])
@require_token
def scheduled_start():
    if request.method == "DELETE":
        with scheduled_start_lock:
            if shutdown.closing:
                return {"error": "Mower 正在退出"}, 409
            if scheduled_start_at is not None:
                from arknights_mower.utils.update_runtime import (
                    InstanceScanError,
                    record_task_stop,
                )

                try:
                    record_task_stop()
                    _notify_update_host_of_stop()
                except (InstanceScanError, OSError, ValueError):
                    logger.exception("无法记录更新期间的预约取消操作，保留预约")
                    return {"error": "无法记录取消操作，请重试"}, 503
            if not _cancel_scheduled_start():
                return {"error": "当前计时已取消，但无法清除更新交接记录"}, 503
        logger.info("已取消预约启动")
        return {"scheduled_start_at": None}

    payload = request.get_json(silent=True) or {}
    delay_seconds = payload.get("delay_seconds")
    if (
        isinstance(delay_seconds, bool)
        or not isinstance(delay_seconds, (int, float))
        or not 0 < delay_seconds <= 30 * 24 * 3600
    ):
        return {"error": "预约时间必须在未来 30 天内"}, 400
    with backup_lock, maa_maintenance_lock, scheduled_start_lock:
        if shutdown.closing:
            return {"error": "Mower 正在退出"}, 409
        if unconfirmed_restart_transfer is not None:
            return {"error": "更新重启结果尚未确认，请先核对本次更新"}, 409
        if mower_thread and mower_thread.is_alive():
            return {"error": "Mower 正在运行"}, 409
        start_at = _schedule_start(delay_seconds)
        if start_at is None:
            return {"error": "无法清除旧预约的更新交接记录，未设置新预约"}, 503
    logger.info(f"已预约在 {start_at} 启动 Mower")
    return {"scheduled_start_at": start_at}


@app.route("/maintenance-pause", methods=["DELETE"])
@require_token
def cancel_maintenance_pause():
    from arknights_mower.__main__ import cancel_manual_pause

    payload = request.get_json(silent=True)
    pause_id = payload.get("id") if isinstance(payload, dict) else None
    if not isinstance(pause_id, str) or not pause_id:
        return {"error": "请指定要取消的闪断暂停"}, 400
    if (
        not mower_thread
        or not mower_thread.is_alive()
        or not cancel_manual_pause(pause_id)
    ):
        return {"error": "该闪断暂停已结束，请刷新状态"}, 409
    return {"maintenance_pause": None}


@app.route("/stop-after-round", methods=["PUT", "DELETE"])
@require_token
def stop_after_round():
    with maa_maintenance_lock:
        if request.method == "DELETE":
            round_stop.cancel()
        else:
            if (
                shutdown.closing
                or active_job()
                or not mower_thread
                or not mower_thread.is_alive()
                or _performance_test_status()["status"] == "running"
                or not round_stop.request_stop()
            ):
                return {"error": "当前没有可等待结束的任务，或任务正在停止"}, 409
        return {"stop_after_round": round_stop.pending()}


@app.route("/stop")
@require_token
@save_state
def stop(
    *,
    user_requested=True,
    for_update=False,
    force_restart=False,
    preserve_scheduled_start=False,
):
    # Older Android hosts use preserve_scheduled_start for update restarts.
    for_update = for_update or preserve_scheduled_start
    reservation_cancelled = True
    if user_requested:
        from arknights_mower.utils.update_runtime import record_task_stop

        with scheduled_start_lock:
            if shutdown.closing:
                return {"error": "Mower 正在退出"}, 409
            _request_mower_stop(keep_game=True)
            reservation_cancelled = _cancel_scheduled_start()
            try:
                _notify_update_host_of_stop()
            except OSError:
                reservation_cancelled = False
                logger.exception("无法记录宿主更新期间的停止操作")
            try:
                record_task_stop()
            except Exception:
                logger.exception("记录进程替换期间的停止选择失败，继续停止当前任务")
    stopped = (
        _wait_mower_stop()
        if user_requested
        else _stop_mower(for_update=for_update, force_restart=force_restart)
    )
    if not reservation_cancelled:
        return {
            "error": "无法清除预约启动的更新交接记录",
            "stopped": stopped,
        }, 503
    return str(stopped).lower()


@app.post("/plan/apply")
@require_token
def apply_schedule():
    from arknights_mower.solvers.record import current_state, save_state_to_db

    if (
        shutdown.closing
        or active_job()
        or not mower_thread
        or not mower_thread.is_alive()
        or config.stop_mower.is_set()
        or _performance_test_status()["status"] == "running"
    ):
        return {
            "ok": False,
            "message": "当前任务无法应用排班，请确认任务正在运行且没有其他操作",
        }, 409
    saved = current_state()
    if not _stop_mower():
        return {"ok": False, "message": "任务尚未停止，未启动新任务，请稍后重试"}, 409
    if saved is not None and not save_state_to_db(saved):
        return {
            "ok": False,
            "message": "运行状态保存失败，任务已停止，请检查日志后重试",
        }, 500
    try:
        started = _start_mower("1")
    except Exception:
        logger.exception("应用排班时启动任务失败")
        return {"ok": False, "message": "任务启动失败，请检查日志后手动启动"}, 500
    if not started:
        return {
            "ok": False,
            "message": "任务已停止，但新任务未能启动，请检查当前状态后手动启动",
        }, 409
    return {"ok": True, "message": "已按当前排班启动任务"}


def _signal_mower_stop(*, keep_game):
    if keep_game and not config.stop_mower.is_set():
        config.keep_game_on_stop.set()
    config.stop_mower.set()


def _request_mower_stop(*, preserve_run_intent=False, keep_game=False):
    """Signal a stop without joining the calling worker."""
    from arknights_mower.utils import crash_recovery
    from arknights_mower.utils.instance_supervisor import task_intent

    try:
        if not preserve_run_intent:
            task_intent(False)
    except Exception:
        logger.exception("记录任务停止意图失败，继续取消工作线程")
    finally:
        _signal_mower_stop(keep_game=keep_game)
        round_stop.cancel()
        if not preserve_run_intent:
            try:
                crash_recovery.cancel()
            except Exception:
                logger.exception("记录自动恢复取消失败，当前进程已停止后台重试")


def _stop_mower(
    timeout=10, *, preserve_run_intent=False, for_update=False, force_restart=False
):
    """Let the worker's run boundary restore preparation before it exits."""
    with scheduled_start_lock:
        if for_update:
            from arknights_mower.utils.software_update import running_trade_order

            with config.run_order_dispatch_lock:
                if not force_restart and running_trade_order(mower_thread):
                    return False
                _request_mower_stop(preserve_run_intent=preserve_run_intent)
        else:
            _request_mower_stop(preserve_run_intent=preserve_run_intent)
            if not preserve_run_intent:
                _cancel_scheduled_start()
    return _wait_mower_stop(timeout, preserve_run_intent=preserve_run_intent)


def _wait_mower_stop(timeout=10, *, preserve_run_intent=False):
    global mower_thread

    from arknights_mower.utils import crash_recovery
    from arknights_mower.utils.instance_supervisor import task_intent

    deadline = time.monotonic() + timeout
    if not maa_maintenance_lock.acquire(timeout=timeout):
        logger.error("等待任务状态锁超时，保留未完成的设备恢复记录")
        return False
    try:
        config.stop_mower.set()
        try:
            if not preserve_run_intent:
                task_intent(False)
        except Exception:
            logger.exception("再次记录任务停止意图失败，继续取消工作线程")
        finally:
            if not preserve_run_intent:
                try:
                    crash_recovery.cancel()
                except Exception:
                    logger.exception("再次记录自动恢复取消失败，当前进程已停止后台重试")
        if mower_thread is not None:
            mower_thread.join(max(0, deadline - time.monotonic()))
            if mower_thread.is_alive():
                logger.error(
                    "Mower 线程仍在退出；未完成的实体设备恢复记录将保留至重连补偿。"
                )
                return False
            logger.info("成功停止mower线程")
            mower_thread = None
            set_mower_thread(None)
        config.keep_game_on_stop.clear()
        return True
    finally:
        maa_maintenance_lock.release()


def register_shutdown(lifecycle):
    """Attach the worker/device boundary also for the headless Flask entry."""
    from arknights_mower import __main__ as mower
    from arknights_mower.utils.lifecycle import Phase
    from arknights_mower.utils.log import close_logging, close_screenshot_store

    def wait_worker():
        reason = getattr(lifecycle, "reason", "")
        internal_fault = isinstance(reason, str) and (
            reason.startswith("device_") or reason == "worker_memory"
        )
        stopped = (
            _stop_mower(timeout=10, preserve_run_intent=True)
            if internal_fault
            else _stop_mower(timeout=10)
        )
        if not stopped:
            raise TimeoutError("Mower 工作线程未在退出预算内结束")

    def close_scheduled_start():
        global scheduled_start_handoff, unconfirmed_restart_transfer
        with scheduled_start_lock:
            if (
                scheduled_start_handoff
                and scheduled_start_handoff[0] == unconfirmed_restart_transfer
            ):
                # Native shutdown may reach atexit before the reply is recovered.
                scheduled_start_handoff = None
            unconfirmed_restart_transfer = None
            _cancel_scheduled_start()

    lifecycle.own(
        "device gate", lambda: mower.device_control.begin_shutdown(), Phase.GATE
    )
    lifecycle.own("worker signal", config.stop_mower.set, Phase.SIGNAL)
    lifecycle.own("scheduled starts", close_scheduled_start, Phase.SIGNAL)
    lifecycle.own(
        "device I/O", lambda: mower.device_control.interrupt_io(), Phase.INTERRUPT
    )
    lifecycle.own("mower worker", wait_worker, Phase.WORKER)

    def close_device_session():
        # A deferred close is retried once here; either outcome is recorded and
        # never allowed to skip the phases that still own resources.
        for result in (
            mower.device_control.close(),
            mower.device_control.final_release(),
        ):
            if not result.ok:
                logger.error(f"关闭设备会话失败：{result.error.message}")

    lifecycle.own("device session", close_device_session, Phase.DEVICE)
    lifecycle.own("screenshots", close_screenshot_store, Phase.SCREENSHOTS)
    lifecycle.own("file and queue logging", close_logging, Phase.LOG)
    lifecycle.watch()


@app.route("/stop-maa")
@require_token
def stop_maa():
    return "OK" if maa_control.request_stop() else "true"


@sock.route("/log")
def log(ws):
    if not _authorize_websocket(ws, allow_local_log=True):
        return
    log_stream.serve(ws)


@app.route("/screenshots/<path:filename>")
@require_token
def serve_screenshot(filename):
    """
    提供截图文件的访问
    """
    screenshot_dir = get_path("@app/screenshot")
    return send_from_directory(screenshot_dir, filename)


@app.route("/diagnostics/timeline")
@require_log_read
def diagnostic_timeline():
    timestamp = request.args.get("at", type=int)
    if timestamp is None or timestamp < 0 or timestamp > (time.time() + 3600) * 1000:
        return {"error": "请选择有效的查看时间"}, 400
    try:
        center = datetime.datetime.fromtimestamp(timestamp / 1000)
    except (OverflowError, OSError, ValueError):
        return {"error": "请选择有效的查看时间"}, 400
    screenshot_folder = get_path("@app/screenshot")
    images = screenshots_between(
        screenshot_folder,
        center - datetime.timedelta(minutes=5),
        center + datetime.timedelta(minutes=5),
    )
    rows = timeline(
        get_path("@app/log"), screenshot_folder, center, limit=1001, images=images
    )
    return {
        "logs": rows[-1000:],
        "screenshots": [relative for _, relative in images],
        "truncated": len(rows) > 1000,
    }


@app.route("/diagnostics/errors")
@require_log_read
def diagnostic_errors():
    return {"events": error_events(get_path("@app/screenshot"))}


def _send_diagnostic_bundle(center, archive_id=None, **options):
    plan_data = config.plan.model_dump(exclude_none=True)
    plan_data["advanced_settings"] = export_advanced_settings(config.conf)
    try:
        bundle = export_bundle(
            get_path("@app/log"),
            get_path("@app/screenshot"),
            center,
            archive_id,
            scheduling_plan=plan_data,
            **options,
        )
    except MissingMowerVersionError as exc:
        return {"error": f"{exc}，诊断包尚未导出。"}, 503
    response = send_file(
        bundle,
        mimetype="application/zip",
        as_attachment=True,
        download_name=f"logs-{center:%Y%m%d-%H%M%S}.zip",
        max_age=0,
    )
    response.headers["Cache-Control"] = "no-store"
    response.call_on_close(bundle.close)
    return response


@app.route("/diagnostics/export")
@require_log_read
def diagnostic_export():
    timestamp = request.args.get("at", type=int)
    if timestamp is None or timestamp < 0 or timestamp > (time.time() + 3600) * 1000:
        return {"error": "请选择有效的导出时间"}, 400
    try:
        center = datetime.datetime.fromtimestamp(timestamp / 1000)
    except (OverflowError, OSError, ValueError):
        return {"error": "请选择有效的导出时间"}, 400
    options = {}
    if "start" in request.args or "end" in request.args:
        start_ms = request.args.get("start", type=int)
        end_ms = request.args.get("end", type=int)
        if (
            start_ms is None
            or end_ms is None
            or start_ms < 0
            or end_ms <= start_ms
            or end_ms > (time.time() + 3600) * 1000
            or end_ms - start_ms > 7 * 24 * 3600 * 1000
        ):
            return {"error": "请选择有效的起止时间，单次最多导出 7 天"}, 400
        try:
            options["start"] = datetime.datetime.fromtimestamp(start_ms / 1000)
            options["end"] = datetime.datetime.fromtimestamp(end_ms / 1000)
        except (OverflowError, OSError, ValueError):
            return {"error": "请选择有效的导出起止时间"}, 400
    screenshots = request.args.get("screenshots", "1")
    if screenshots not in ("0", "1"):
        return {"error": "请选择是否包含截图"}, 400
    options["include_screenshots"] = screenshots == "1"
    return _send_diagnostic_bundle(center, **options)


@app.route("/diagnostics/errors/<archive_id>/logs")
@require_log_read
def diagnostic_error_logs(archive_id):
    if not archive_id.isascii() or not archive_id.isdigit() or len(archive_id) > 20:
        abort(404)
    folder = get_path("@app/screenshot") / "errors" / archive_id
    if not (folder / "event.json").is_file():
        abort(404)
    saved = folder / "logs.json"
    if saved.is_file():
        return {"logs": json.loads(saved.read_text(encoding="utf-8"))}
    try:
        center = datetime.datetime.fromtimestamp(int(archive_id) / 10**9)
    except (OverflowError, OSError, ValueError):
        abort(404)
    start, end = archive_window(folder, center)
    return {
        "logs": timeline(
            get_path("@app/log"),
            get_path("@app/screenshot"),
            center,
            limit=None,
            start=start,
            end=end,
        )
    }


@app.route("/diagnostics/errors/<archive_id>/analyze", methods=["POST"])
@require_ai_token
def diagnostic_error_analyze(archive_id):
    if request.headers.get("X-Mower-Diagnostics") != "1":
        abort(403)
    check_request_origin()
    if not archive_id.isascii() or not archive_id.isdigit() or len(archive_id) > 20:
        abort(404)
    folder = get_path("@app/screenshot") / "errors" / archive_id
    try:
        event = json.loads((folder / "event.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        abort(404)
    rows = diagnostic_error_logs(archive_id)["logs"]
    from arknights_mower.agent.schedule_error import analyze_schedule_error

    try:
        analysis = analyze_schedule_error(event, rows, config.conf.resolved_ai_key)
    except ValueError as exc:
        return {"error": str(exc)}, 400
    except Exception:
        logger.exception("排班报错 AI 分析失败")
        return {"error": "模型服务调用失败，请检查接口设置后重试"}, 502
    return {"analysis": analysis}


@app.route("/diagnostics/errors/<archive_id>/export")
@require_log_read
def diagnostic_error_export(archive_id):
    screenshots = request.args.get("screenshots", "1")
    if screenshots not in ("0", "1"):
        return {"error": "请选择是否包含截图"}, 400
    if not archive_id.isascii() or not archive_id.isdigit() or len(archive_id) > 20:
        abort(404)
    folder = get_path("@app/screenshot") / "errors" / archive_id
    if not (folder / "event.json").is_file():
        abort(404)
    try:
        center = datetime.datetime.fromtimestamp(int(archive_id) / 10**9)
    except (OverflowError, OSError, ValueError):
        abort(404)
    return _send_diagnostic_bundle(
        center, archive_id, include_screenshots=screenshots == "1"
    )


@app.route("/diagnostics/errors/<archive_id>", methods=["DELETE"])
@require_token
def diagnostic_error_delete(archive_id):
    if request.headers.get("X-Mower-Diagnostics") != "1":
        abort(403)
    check_request_origin()
    if not archive_id.isascii() or not archive_id.isdigit() or len(archive_id) > 20:
        abort(404)
    screenshot_root = get_path("@app/screenshot")
    folder = screenshot_root / "errors" / archive_id
    from arknights_mower.utils.log import get_screenshot_store

    store = get_screenshot_store()
    if store is not None and store.folder == screenshot_root:
        if not store.delete_error_archive(archive_id):
            abort(404)
    else:
        if not (folder / "event.json").is_file():
            abort(404)
        shutil.rmtree(folder)
    return "", 204


@app.route("/screenshot/latest")
@require_token
def get_screenshot_preview():
    from arknights_mower.views.screenshot import latest_screenshot_response

    return latest_screenshot_response()


@app.route("/screenshot/stats")
@require_token
def get_screenshot_stats():
    from arknights_mower.views.screenshot import screenshot_stats_response

    return screenshot_stats_response()


@app.route("/latest-screenshot")
@require_token
def get_latest_screenshot():
    """
    返回最新截图的路径
    """
    from arknights_mower.utils.log import get_screenshot_store

    store = get_screenshot_store()
    return store.last_saved() if store is not None else ""


def _webview_conn():
    """返回当前存活的 WebView 子进程连接；未启动或已退出时返回 None。"""
    process = getattr(config, "webview_process", None)
    conn = getattr(config, "parent_conn", None)
    if process is None or conn is None or not process.is_alive():
        return None
    return conn


@register_resource_reload
def _request_title_refresh():
    """向窗口发送主进程当前资源版本，任务边界切换也会触发此回调。"""
    conn = _webview_conn()
    if conn is None:
        return
    try:
        from arknights_mower.utils.resource_version import check_resource_update

        current = check_resource_update(local_only=True).get("current_display") or ""
        conn.send(("title", current))
    except Exception:
        logger.exception("通知 WebView 刷新窗口标题失败")
    log_stream.broadcast({"type": "resource_updated"})


def conn_send(text):
    conn = _webview_conn()
    if conn is None:
        return ""
    conn.send(text)
    return conn.recv()


@app.route("/dialog/file")
@require_token
def open_file_dialog():
    return conn_send("file")


@app.route("/dialog/folder")
@require_token
def open_folder_dialog():
    if sys.platform == "darwin" and request.args.get("purpose") == "simulator":
        return conn_send("simulator_folder")
    return conn_send("folder")


def _upload_matches(upload, extension, mimetype):
    return upload.mimetype == mimetype or (upload.filename or "").lower().endswith(
        extension
    )


@app.route("/import", methods=["POST"])
@require_token
def import_from_image():
    if (
        request.content_length
        and request.content_length > MAX_PLAN_IMPORT_BYTES + MAX_MULTIPART_OVERHEAD
    ):
        abort(413)
    img = request.files["img"]
    raw = img.stream.read(MAX_PLAN_IMPORT_BYTES + 1)
    if len(raw) > MAX_PLAN_IMPORT_BYTES:
        abort(413)
    try:
        from arknights_mower.utils.config.plan import parse_plan_document

        if _upload_matches(img, ".zip", "application/zip"):
            from arknights_mower.utils.config_backup import (
                plan_from_archive,
                read_archive,
            )

            imported_plan = plan_from_archive(read_archive(raw))
        elif _upload_matches(img, ".json", "application/json"):
            imported_plan = parse_plan_document(json.loads(raw))
        else:
            from PIL import Image

            from arknights_mower.utils import qrcode

            img = Image.open(BytesIO(raw))
            imported_plan = parse_plan_document(qrcode.decode(img))
    except (ValueError, TypeError, RecursionError, OSError, ZlibError):
        return "排班表导入失败：请选择有效的排班 JSON、排班图片或包含 config 文件夹的 ZIP 备份"
    if request.args.get("rescue") == "1":
        _save_rescue_plan(imported_plan)
        return "排班已加载"
    try:
        imported_conf = apply_advanced_settings(
            config.conf, imported_plan.advanced_settings
        )
    except (ValueError, TypeError):
        return "排班表导入失败：高级设置无效"
    previous_plan = config.plan
    previous_conf = config.conf
    plan_saved = False
    try:
        config.plan = imported_plan
        config.save_plan()
        plan_saved = True
        if imported_plan.advanced_settings is not None:
            config.conf = imported_conf
            config.save_conf()
    except OSError:
        config.plan = previous_plan
        config.conf = previous_conf
        if plan_saved:
            try:
                config.save_plan()
            except OSError:
                logger.exception("排班表回滚失败")
        logger.exception("排班表写入失败")
        return "排班表导入失败：文件写入失败，原排班已保留"
    return "排班已加载"


def _copilot_queue_status(settings, *, paradox):
    from arknights_mower.solvers import record
    from arknights_mower.utils.maa_copilot import queue_key

    saved = (
        record.load_maa_paradox_progress()
        if paradox
        else record.load_maa_copilot_progress()
    )
    items = record.copilot_item_statuses(settings, saved, paradox=paradox)
    return {
        **settings.model_dump(include={"run_id", "scripts"}),
        "queue_key": queue_key(settings),
        "items": items,
        "completed": bool(items) and all(item == "completed" for item in items),
    }


@app.get("/maa-long-task-status")
@require_token
def maa_long_task_status():
    from arknights_mower.utils.maa_long_task import completion_status

    with backup_lock:
        try:
            kind = request.args.get("kind")
            if kind == "event_rerun":
                return _read_event_rerun_status()
            if kind in ("copilot", "paradox"):
                return _copilot_queue_status(
                    getattr(config.conf, kind), paradox=kind == "paradox"
                )
            return completion_status(config.conf)
        except Exception:
            logger.exception("读取 MAA 大型任务完成状态失败")
            return {"message": "读取大型任务状态失败"}, 500


@app.patch("/maa-long-task-status")
@require_token
def update_copilot_item_status():
    from arknights_mower.solvers import record
    from arknights_mower.utils.maa_copilot import queue_key

    kind = request.args.get("kind")
    if kind not in ("copilot", "paradox"):
        return {"message": "仅支持修改自动战斗和悖论模拟的作业状态"}, 405
    data = request.get_json(silent=True)
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("queue_key"), str)
        or type(data.get("index")) is not int
        or data.get("expected") not in ("pending", "completed", "failed")
        or type(data.get("completed")) is not bool
    ):
        return {"message": "作业状态无效"}, 400

    with backup_lock:
        settings = getattr(config.conf, kind)
        if data["queue_key"] != queue_key(settings):
            return {"message": "作业队列已变更，请刷新后重试"}, 409
        if not 0 <= data["index"] < len(settings.scripts):
            return {"message": "请选择队列中的作业"}, 400
        paradox = kind == "paradox"
        try:
            if not record.set_copilot_item_completion(
                settings,
                data["queue_key"],
                data["index"],
                data["expected"],
                data["completed"],
                paradox=paradox,
            ):
                return {"message": "作业正在执行或状态已变更，请刷新后重试"}, 409
            return _copilot_queue_status(settings, paradox=paradox)
        except (OSError, ValueError, sqlite3.Error):
            logger.exception("更新作业状态失败")
            return {"message": "暂时无法更新作业状态，请刷新后重试"}, 503


COPILOT_LIBRARY_ROUTE = "/<any('maa-copilot','maa-paradox','sss-copilot'):library>"


def _copilot_roster_report(data, *, saved=False):
    try:
        from arknights_mower.utils.maa_copilot_roster import check_copilot_roster

        if saved:
            from arknights_mower.utils.maa_copilot_normalization import (
                normalize_copilot,
            )

            normalize_copilot(data)
        return check_copilot_roster(data)
    except Exception:
        logger.exception("无法完成普通作业练度检查")
        return {
            "status": "unknown",
            "message": "暂时无法核对这份作业的干员练度。",
            "gaps": [],
            "can_borrow": False,
        }


@app.route(COPILOT_LIBRARY_ROUTE, methods=["GET", "POST"])
@require_token
def maa_copilot_library(library):
    from arknights_mower.utils.config_backup import backup_entry_warning
    from arknights_mower.utils.maa_copilot import (
        MAX_SCRIPT_BYTES,
        list_scripts,
        parse_script,
        store_parsed_script,
    )

    sss = library == "sss-copilot"
    paradox = library == "maa-paradox"
    try:
        if request.method in ("GET", "HEAD"):
            formations = {}
            with backup_lock:
                scripts = list_scripts(sss=sss, paradox=paradox, formations=formations)
                warning = backup_entry_warning()
            for script in scripts:
                if script["id"] in formations:
                    script["roster_check"] = _copilot_roster_report(
                        formations[script["id"]], saved=True
                    )
            result = {"scripts": scripts}
            if warning:
                result["backup_warning"] = warning
            return result
        upload = request.files.get("copilot")
        if upload is None:
            return {"message": "没有收到作业文件"}, 400
        data = parse_script(upload.read(MAX_SCRIPT_BYTES + 1), sss=sss, paradox=paradox)
        with backup_lock:
            result = store_parsed_script(data, sss=sss, paradox=paradox)
    except (ValueError, TypeError, RecursionError):
        label = "保全作业" if sss else "作业"
        return {
            "message": f"{label}格式无效或存储已满，请检查文件并清理不再使用的作业"
        }, 400
    except OSError:
        return {"message": "作业读写失败，请检查目录权限"}, 500

    if not (sss or paradox):
        result["roster_check"] = _copilot_roster_report(data)
    return result


@app.delete(COPILOT_LIBRARY_ROUTE + "/<script_id>")
@require_token
def delete_maa_copilot(library, script_id):
    from arknights_mower.utils.maa_copilot import script_path

    with backup_lock, maa_maintenance_lock:
        queue = {
            "maa-copilot": "copilot",
            "maa-paradox": "paradox",
            "sss-copilot": "sss",
        }[library]
        if any(item.id == script_id for item in getattr(config.conf, queue).scripts):
            return {"message": "请先将作业移出执行队列"}, 409
        if _maa_busy_response():
            return {"message": "MAA 正在使用中，请等待任务结束后删除作业"}, 409
        try:
            script_path(
                script_id,
                sss=library == "sss-copilot",
                paradox=library == "maa-paradox",
            ).unlink(missing_ok=True)
        except ValueError:
            return {"message": "作业标识无效"}, 400
        except OSError:
            return {"message": "删除作业失败，请检查目录权限"}, 500
    return {"ok": True}


@app.route("/maa-event-shop", methods=["GET"])
@require_token
def maa_event_shop_navigation():
    from arknights_mower.utils.config.weekly_plan_loader import get_weekly_plan_manager
    from arknights_mower.utils.maa_event_shop import activity_shops, rerun_choices

    with backup_lock:
        try:
            now = get_weekly_plan_manager()._current_server_timestamp()
            shops = activity_shops(now)
            return {"shops": shops, **rerun_choices(now, shops)}
        except (ValueError, OSError):
            logger.exception("读取活动商店资源失败")
            return {"message": "活动商店资源无效，请更新资源包"}, 400


@app.route("/resource-update/manual", methods=["POST"])
@require_token
def resource_update_manual():
    """手动应用资源包，供无法稳定连接 GitHub 时使用。"""
    from arknights_mower.utils.manual_update import apply_manual_update

    update_file = request.files.get("update")
    if update_file is None:
        return {"ok": False, "message": "没有收到更新包文件"}
    result = apply_manual_update(update_file.read(), _mower_busy_response)
    if result.get("ok") and result.get("kind") == "resource":
        _request_title_refresh()
    return result


@app.route("/dialog/save/img", methods=["POST"])
@require_token
def save_file_dialog():
    request.max_form_memory_size = MAX_PLAN_IMPORT_BYTES
    img = request.files["img"]

    from PIL import Image

    from arknights_mower.utils import qrcode

    upper = Image.open(img)

    if "plan" in request.form:
        from arknights_mower.utils.config.plan import parse_plan_document

        try:
            plan_data = parse_plan_document(
                json.loads(request.form["plan"])
            ).model_dump(exclude_none=True)
        except (ValueError, TypeError):
            return {"error": "导出排班快照格式无效"}, 400
    elif request.args.get("rescue") == "1":
        plan_data = config.rescue_plan.model_dump(exclude_none=True)
    else:
        plan_data = config.plan.model_dump(exclude_none=True)
        plan_data["advanced_settings"] = export_advanced_settings(config.conf)
    theme = request.form.get("theme", config.conf.theme)
    if theme not in ("light", "dark"):
        return {"error": "导出主题无效"}, 400
    img = qrcode.export(plan_data, upper, theme)
    buffer = BytesIO()
    img.save(buffer, format="JPEG")
    buffer.seek(0)
    return send_file(buffer, "image/jpeg")


@app.route("/export-json")
@require_token
def export_json():
    plan_data = config.plan.model_dump(exclude_none=True)
    plan_data["advanced_settings"] = export_advanced_settings(config.conf)
    return app.response_class(
        json.dumps(plan_data, ensure_ascii=False, indent=2),
        mimetype="application/json",
        headers={"Content-Disposition": "attachment; filename=plan.json"},
    )


@app.route("/validate-plan", methods=["POST"])
@require_token
def validate_backup_plans_route():
    try:
        body = request.get_json(silent=True) or {}
        if "plan" in body:
            from arknights_mower.utils.config.plan import parse_plan_document
            from arknights_mower.utils.config.plan_advanced import (
                apply_advanced_settings,
            )

            mode = body.get("operatorMode")
            if mode not in ("cache", "custom", "maximum"):
                return {
                    "success": False,
                    "status": "failed",
                    "message": "干员练度选项无效",
                }, 400
            document = parse_plan_document(body["plan"])
            conf = apply_advanced_settings(
                config.conf.model_copy(deep=True), document.advanced_settings
            )
            global_plan = build_global_plan(plan_model=document, conf_model=conf)
            op = Operators(global_plan, runtime_conf=conf)
            result = op.validate_backup_plans(check_owned=mode == "cache")
            if result.get("status") == "incomplete":
                result["message"] = "排班组合校验未完成，尚未开始演算。" + result.get(
                    "reason", "请检查副表条件后重试。"
                )
            return result
        global_plan = build_global_plan()
        op = Operators(global_plan)
        result = op.validate_backup_plans()
        return result
    except Exception as e:
        logger.exception(e)
        return {
            "success": False,
            "status": "failed",
            "message": f"验证过程中发生错误: {str(e)}",
        }


@app.route("/check-maa")
@require_token
def get_maa_adb_version():
    from arknights_mower.__main__ import device_control

    if _performance_test_status()["status"] == "running":
        return {"status": "error", "message": "请等待游戏内性能测试结束后测试 MAA"}

    with maa_check_lock:
        if _performance_test_status()["status"] == "running":
            return {"status": "error", "message": "请等待游戏内性能测试结束后测试 MAA"}
        _collect_maa_check_result()
        if maa_check_job["status"] == "running":
            return {
                "status": "running",
                "message": maa_check_job["message"] or "正在测试……",
            }

        try:
            with device_control.configuration_lock:
                if device_control.active:
                    check = device_control.execute(
                        lambda device: maa_check_params(device=device)
                    )
                    if check.error is not None:
                        message = f"MAA测试启动失败：{check.error.message}"
                        logger.error(message, exc_info=check.error.cause)
                        return {"status": "error", "message": message}
                    params = check.value
                else:
                    params = maa_check_params()
                preview_command = (
                    config.conf.custom_screenshot.command
                    if params.get("bridge_profile", {}).get("screenshot_backend")
                    == "custom"
                    else None
                )
            result = Future()
            Thread(
                target=_run_maa_connectivity_check,
                args=(maa_check_command(params), result, preview_command),
                daemon=True,
            ).start()
        except Exception as e:
            logger.exception(e)
            return {
                "status": "error",
                "message": f"MAA测试启动失败：{e}",
            }
        maa_check_job.update(
            {
                "id": time.time_ns(),
                "result": result,
                "status": "running",
                "message": "正在测试……",
            }
        )
        return {"status": "running", "message": "正在测试……"}


@app.route("/check-maa/status")
@require_token
def get_maa_check_status():
    _collect_maa_check_result()
    return {
        "status": maa_check_job["status"],
        "message": maa_check_job["message"],
    }


MAA_UPDATE_ROUTE = "/<any('maa-update','maa-resource-update'):target>"


@app.get(MAA_UPDATE_ROUTE + "/info")
@require_token
def get_maa_update_info(target):
    if target == "maa-resource-update":
        return _get_maa_resource_update_info()

    from arknights_mower.utils.maa_update import (
        MaaUpdateError,
        backup_path_for,
        has_maa_installation,
        normalize_linux_arch,
        normalize_update_channel,
        normalize_windows_arch,
        read_installed_version,
    )

    configured_target = str(
        request.args.get("maa_path") or config.conf.maa_path or ""
    ).strip()
    target = (
        Path(resolve_config_path(configured_target)).expanduser()
        if configured_target
        else None
    )
    target_text = str(target) if target is not None else ""
    job = _maa_update_snapshot()
    installed_version = read_installed_version(target, fresh=True) if target else ""
    installed = has_maa_installation(target) if target else False
    channel_error = ""
    try:
        channel = normalize_update_channel(
            request.args.get("channel") or config.conf.maa_update_channel
        )
    except MaaUpdateError as e:
        channel = "stable"
        channel_error = str(e)
    source = str(request.args.get("source") or "github").strip()
    cached_check = _cached_update_check(
        maa_update_check,
        maa_update_check_lock,
        target=target_text,
        source=source,
        channel=channel,
    )
    cached_latest = str(cached_check.get("latest_version") or "")
    supported = __system__ in {"darwin", "linux", "windows"}
    arch = ""
    if __system__ in {"linux", "windows"}:
        try:
            arch = (
                normalize_linux_arch()
                if __system__ == "linux"
                else normalize_windows_arch()
            )
        except MaaUpdateError as e:
            arch_error = str(e)
            supported = False

    result = {
        "ok": True,
        "supported": supported,
        "platform": __system__,
        "arch": arch,
        "channel": channel,
        "default_source": (
            "mirrorchyan"
            if os.environ.get("MOWER_ANDROID") != "1"
            and str(config.conf.maa_mirrorchyan_token or "").strip()
            else "github"
        ),
        "target": target_text,
        "backup": str(backup_path_for(target)) if target is not None else "",
        "installed": installed,
        "installed_version": installed_version,
        "latest": {"tag": cached_latest} if cached_latest else None,
        "check_required": installed and __system__ in {"darwin", "linux", "windows"},
        "job": job,
    }
    if __system__ in {"linux", "windows"} and not supported:
        result["ok"] = False
        result["message"] = arch_error
        return result
    if channel_error:
        result["ok"] = False
        result["message"] = channel_error
        return result
    if not supported:
        return result
    return result


@app.post(MAA_UPDATE_ROUTE + "/check")
@require_token
def check_maa_update(target):
    if target == "maa-resource-update":
        return _check_maa_resource_update()

    from arknights_mower.utils.maa_update import (
        MaaUpdateError,
        get_latest_release,
        get_mirrorchyan_release,
        has_maa_installation,
        is_maa_version_newer,
        normalize_update_channel,
        read_installed_version,
    )

    _clear_update_check(maa_update_check, maa_update_check_lock)
    payload = request.get_json(silent=True) or {}
    target_text = str(payload.get("maa_path") or config.conf.maa_path or "").strip()
    if not target_text:
        return {"ok": False, "message": "请先设置 MAA 目录"}
    target = str(Path(resolve_config_path(target_text)).expanduser())
    if not has_maa_installation(target):
        return {"ok": False, "message": "当前目录未检测到 MAA，请使用下载功能"}
    if __system__ not in {"darwin", "linux", "windows"}:
        return {"ok": False, "message": "当前平台不使用 Mower 的 MAA 更新功能"}

    source = str(payload.get("source") or "github").strip()
    mirror_token = str(
        payload.get("mirror_token") or config.conf.maa_mirrorchyan_token or ""
    ).strip()
    if source not in {"github", "mirrorchyan"}:
        return {"ok": False, "message": "未知的 MAA 更新源"}
    if os.environ.get("MOWER_ANDROID") == "1" and source == "mirrorchyan":
        return {
            "ok": False,
            "message": "Android 暂不支持 Mirror酱，请使用 GitHub 官方源",
        }
    if source == "mirrorchyan" and not mirror_token:
        return {"ok": False, "message": "请填写 Mirror酱 CDK"}
    try:
        channel = normalize_update_channel(
            payload.get("channel") or config.conf.maa_update_channel
        )
        installed_version = read_installed_version(target, fresh=True)
        if not installed_version:
            raise MaaUpdateError("未读取到已安装的 MAA 版本，请检查 MAA 目录")
        release = (
            get_mirrorchyan_release(
                mirror_token,
                system=__system__,
                channel=channel,
                installed_version=(
                    installed_version if __system__ == "windows" else ""
                ),
            )
            if source == "mirrorchyan"
            else get_latest_release(
                system=__system__,
                channel=channel,
                installed_version=(
                    installed_version if __system__ == "windows" else ""
                ),
            )
        )
        available = is_maa_version_newer(release.tag, installed_version)
    except MaaUpdateError as e:
        return {"ok": False, "message": str(e)}

    check_id = ""
    if available:
        check_id = _record_update_check(
            maa_update_check,
            maa_update_check_lock,
            target=target,
            source=source,
            channel=channel,
            installed_version=installed_version,
            latest_version=release.tag,
        )
    source_label = "Mirror酱" if source == "mirrorchyan" else "GitHub"
    channel_label = "公测版" if channel == "beta" else "正式版"
    return {
        "ok": True,
        "available": available,
        "check_id": check_id,
        "installed_version": installed_version,
        "latest": release.as_dict(),
        "message": (
            f"发现 MAA {channel_label}新版本 {release.tag}（{source_label}）"
            if available
            else f"当前 MAA 已是最新{channel_label}"
        ),
    }


@app.post(MAA_UPDATE_ROUTE + "/start")
@require_token
def start_maa_update(target):
    if target == "maa-resource-update":
        return _start_maa_resource_update()

    from arknights_mower.utils.maa_update import (
        MaaUpdateError,
        has_maa_installation,
        is_maa_version_newer,
        normalize_update_channel,
        read_installed_version,
    )

    if __system__ not in {"darwin", "linux", "windows"}:
        return {"ok": False, "message": "当前系统不使用 Mower 的 MAA 下载流程"}
    if busy := _maa_busy_response():
        return busy

    payload = request.get_json(silent=True) or {}
    target = str(payload.get("maa_path") or config.conf.maa_path).strip()
    source = str(payload.get("source") or "github").strip()
    mirror_token = str(
        payload.get("mirror_token") or config.conf.maa_mirrorchyan_token or ""
    ).strip()
    try:
        channel = normalize_update_channel(
            payload.get("channel") or config.conf.maa_update_channel
        )
    except MaaUpdateError as e:
        return {"ok": False, "message": str(e)}
    if not target:
        return {"ok": False, "message": "请先设置 MAA 目录"}
    target = str(Path(resolve_config_path(target)).expanduser())
    installed = has_maa_installation(target)
    operation = "更新" if installed else "下载"
    if source not in {"github", "mirrorchyan"}:
        return {"ok": False, "message": f"未知的 MAA {operation}源"}
    if os.environ.get("MOWER_ANDROID") == "1" and source == "mirrorchyan":
        return {
            "ok": False,
            "message": "Android 暂不支持 Mirror酱，请使用 GitHub 官方源",
        }
    if source == "mirrorchyan" and not mirror_token:
        return {"ok": False, "message": "请填写 Mirror酱 CDK"}
    config_changed = False
    if source == "mirrorchyan" and mirror_token != config.conf.maa_mirrorchyan_token:
        config.conf.maa_mirrorchyan_token = mirror_token
        config_changed = True
    if channel != config.conf.maa_update_channel:
        config.conf.maa_update_channel = channel
        config_changed = True
    if config_changed:
        config.save_conf()

    with maa_maintenance_lock:
        if _job_running(maa_resource_update_job):
            return {"ok": False, "message": "MAA 资源更新正在进行中"}
        if active_job():
            return {"ok": False, "message": "Mower 软件更新或进程操作正在进行中"}
        with maa_update_lock:
            thread = maa_update_job.get("thread")
            if thread is not None and thread.is_alive():
                return {"ok": False, "message": f"MAA {operation}正在进行中"}
            if installed:
                check_id = str(payload.get("check_id") or "")
                installed_version = read_installed_version(target, fresh=True)
                checked_latest = _checked_latest_version(
                    maa_update_check,
                    maa_update_check_lock,
                    check_id,
                )
                try:
                    newer = is_maa_version_newer(checked_latest, installed_version)
                except MaaUpdateError:
                    newer = False
                if not newer or not _consume_update_check(
                    maa_update_check,
                    maa_update_check_lock,
                    check_id,
                    target=target,
                    source=source,
                    channel=channel,
                    installed_version=installed_version,
                ):
                    return {
                        "ok": False,
                        "message": "请先检查 MAA 更新，发现新版本后再更新",
                    }
            thread = Thread(
                target=_run_maa_update,
                args=(target, source, mirror_token, __system__, channel),
                daemon=True,
            )
            maa_update_job.update(
                {
                    "thread": thread,
                    "id": uuid4().hex,
                    "status": "running",
                    "phase": "checking",
                    "message": (
                        f"正在获取 MAA "
                        f"{'公测版' if channel == 'beta' else '正式版'}{operation}信息"
                    ),
                    "current": 0,
                    "total": 0,
                    "progress": None,
                    "version": "",
                    "source": source,
                    "channel": channel,
                    "operation": "update" if installed else "download",
                    "result": None,
                }
            )
            thread.start()
    return {"ok": True, "job": _maa_update_snapshot()}


@app.route("/maa-update/mirrorchyan-status", methods=["POST"])
@require_token
def get_maa_mirrorchyan_status():
    from arknights_mower.utils.maa_update import (
        MaaUpdateError,
        get_mirrorchyan_cdk_status,
        normalize_update_channel,
    )

    if __system__ not in {"darwin", "linux", "windows"}:
        return {"ok": False, "message": "当前系统不支持 Mirror酱下载或更新 MAA"}
    payload = request.get_json(silent=True) or {}
    mirror_token = str(
        payload.get("mirror_token") or config.conf.maa_mirrorchyan_token or ""
    ).strip()
    if not mirror_token:
        return {"ok": False, "message": "请填写 Mirror酱 CDK"}
    try:
        channel = normalize_update_channel(
            payload.get("channel") or config.conf.maa_update_channel
        )
        status = get_mirrorchyan_cdk_status(
            mirror_token,
            system=__system__,
            channel=channel,
        )
    except MaaUpdateError as e:
        return {"ok": False, "message": str(e)}
    config_changed = False
    if status.valid and mirror_token != config.conf.maa_mirrorchyan_token:
        config.conf.maa_mirrorchyan_token = mirror_token
        config_changed = True
    if channel != config.conf.maa_update_channel:
        config.conf.maa_update_channel = channel
        config_changed = True
    if config_changed:
        config.save_conf()
    return {"ok": status.valid, **status.as_dict()}


@app.get(MAA_UPDATE_ROUTE + "/status")
@require_token
def get_maa_update_status(target):
    if target == "maa-resource-update":
        return {"ok": True, "job": _maa_resource_update_snapshot()}
    return {"ok": True, "job": _maa_update_snapshot()}


def _get_maa_resource_update_info():
    from arknights_mower.utils.maa_resource_update import (
        read_maa_resource_info,
        resource_backup_path,
    )
    from arknights_mower.utils.maa_update import has_maa_installation

    configured_target = str(
        request.args.get("maa_path") or config.conf.maa_path or ""
    ).strip()
    target = (
        Path(resolve_config_path(configured_target)).expanduser()
        if configured_target
        else None
    )
    target_text = str(target) if target else ""
    source = str(request.args.get("source") or "github").strip()
    cached_check = _cached_update_check(
        maa_resource_update_check,
        maa_resource_update_check_lock,
        target=target_text,
        source=source,
    )
    cached_latest = str(cached_check.get("latest_version") or "")
    installed = has_maa_installation(target) if target else False
    supported = __system__ in {"darwin", "linux", "windows"} and installed
    current = (
        read_maa_resource_info(target)
        if target
        else {"version": "", "release_note": ""}
    )
    result = {
        "ok": True,
        "supported": supported,
        "platform": __system__,
        "target": target_text,
        "current": current,
        "latest": (
            {
                "version": cached_latest,
                "release_note": str(cached_check.get("latest_release_note") or ""),
            }
            if cached_latest
            else None
        ),
        "available": False,
        "backup": str(resource_backup_path(target)) if target else "",
        "job": _maa_resource_update_snapshot(),
    }
    if not configured_target:
        result["message"] = "请先设置 MAA 目录"
        return result
    if not installed:
        result["message"] = "请先下载并设置有效的 MAA 目录"
        return result
    if not supported:
        result["message"] = "当前平台不使用 Mower 的 MAA 资源更新功能"
        return result
    return result


def _check_maa_resource_update():
    from arknights_mower.utils.maa_resource_update import (
        get_maa_resource_release,
        read_maa_resource_info,
    )
    from arknights_mower.utils.maa_update import MaaUpdateError, has_maa_installation

    _clear_update_check(maa_resource_update_check, maa_resource_update_check_lock)
    if __system__ not in {"darwin", "linux", "windows"}:
        return {"ok": False, "message": "当前平台不使用 Mower 的 MAA 资源更新功能"}
    payload = request.get_json(silent=True) or {}
    target_text = str(payload.get("maa_path") or config.conf.maa_path or "").strip()
    if not target_text:
        return {"ok": False, "message": "请先设置 MAA 目录"}
    target = str(Path(resolve_config_path(target_text)).expanduser())
    if not has_maa_installation(target):
        return {"ok": False, "message": "请先下载并设置有效的 MAA 目录"}
    source = str(payload.get("source") or "github").strip()
    mirror_token = str(
        payload.get("mirror_token") or config.conf.maa_mirrorchyan_token or ""
    ).strip()
    if source not in {"github", "mirrorchyan"}:
        return {"ok": False, "message": "未知的 MAA 资源更新源"}
    if source == "mirrorchyan" and not mirror_token:
        return {"ok": False, "message": "请填写 Mirror酱 CDK"}

    current = read_maa_resource_info(target)
    try:
        release = get_maa_resource_release(
            source,
            current_version=current["version"],
            mirror_token=mirror_token,
        )
    except MaaUpdateError as e:
        return {"ok": False, "message": str(e)}
    check_id = ""
    if release.available:
        check_id = _record_update_check(
            maa_resource_update_check,
            maa_resource_update_check_lock,
            target=target,
            source=source,
            current_version=current["version"],
            latest_version=release.version,
            latest_release_note=release.release_note,
        )
    source_label = "Mirror酱" if source == "mirrorchyan" else "GitHub"
    return {
        "ok": True,
        "available": release.available,
        "check_id": check_id,
        "current": current,
        "latest": release.as_dict(),
        "message": (
            f"发现 MAA 资源新版本 {release.version}（{source_label}）"
            if release.available
            else "当前 MAA 资源已是最新版本"
        ),
    }


def _start_maa_resource_update():
    from arknights_mower.utils.maa_resource_update import (
        parse_resource_version,
        read_maa_resource_info,
    )
    from arknights_mower.utils.maa_update import MaaUpdateError, has_maa_installation

    if __system__ not in {"darwin", "linux", "windows"}:
        return {"ok": False, "message": "当前平台不使用 Mower 的 MAA 资源更新功能"}
    payload = request.get_json(silent=True) or {}
    target = str(payload.get("maa_path") or config.conf.maa_path or "").strip()
    source = str(payload.get("source") or "github").strip()
    mirror_token = str(
        payload.get("mirror_token") or config.conf.maa_mirrorchyan_token or ""
    ).strip()
    if not target:
        return {"ok": False, "message": "请先设置 MAA 目录"}
    target = str(Path(resolve_config_path(target)).expanduser())
    if not has_maa_installation(target):
        return {"ok": False, "message": "请先下载并设置有效的 MAA 目录"}
    if source not in {"github", "mirrorchyan"}:
        return {"ok": False, "message": "未知的 MAA 资源更新源"}
    if source == "mirrorchyan" and not mirror_token:
        return {"ok": False, "message": "请填写 Mirror酱 CDK"}
    if source == "mirrorchyan" and mirror_token != config.conf.maa_mirrorchyan_token:
        config.conf.maa_mirrorchyan_token = mirror_token
        config.save_conf()

    with maa_maintenance_lock:
        if busy := _maa_busy_response():
            return busy
        if active_job():
            return {"ok": False, "message": "Mower 软件更新或进程操作正在进行中"}
        if _job_running(maa_update_job):
            return {"ok": False, "message": "MAA 下载或更新正在进行中"}
        with maa_resource_update_lock:
            if _job_running(maa_resource_update_job):
                return {"ok": False, "message": "MAA 资源更新正在进行中"}
            check_id = str(payload.get("check_id") or "")
            current_version = read_maa_resource_info(target)["version"]
            checked_latest = _checked_latest_version(
                maa_resource_update_check,
                maa_resource_update_check_lock,
                check_id,
            )
            try:
                published = parse_resource_version(checked_latest)
                newer = not current_version or published > parse_resource_version(
                    current_version
                )
            except MaaUpdateError:
                newer = False
            if not newer or not _consume_update_check(
                maa_resource_update_check,
                maa_resource_update_check_lock,
                check_id,
                target=target,
                source=source,
                current_version=current_version,
            ):
                return {
                    "ok": False,
                    "message": "请先检查 MAA 资源更新，发现新版本后再更新",
                }
            thread = Thread(
                target=_run_maa_resource_update,
                args=(target, source, mirror_token, __system__),
                daemon=True,
            )
            maa_resource_update_job.update(
                {
                    "thread": thread,
                    "id": uuid4().hex,
                    "status": "running",
                    "phase": "checking",
                    "message": "正在检查 MAA 资源更新",
                    "current": 0,
                    "total": 0,
                    "progress": None,
                    "version": "",
                    "source": source,
                    "target": target,
                    "result": None,
                }
            )
            thread.start()
    return {"ok": True, "job": _maa_resource_update_snapshot()}


@app.route("/maa-conn-preset")
@require_token
def get_maa_conn_presets():
    from arknights_mower.utils.maa_bridge import PRESET

    if config.conf.device.mumu_app_index is not None:
        return [PRESET]
    config_path = os.path.join(
        resolve_config_path(config.conf.maa_path), "resource", "config.json"
    )
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            presets = [item["configName"] for item in json.load(f)["connection"]]
    except FileNotFoundError:
        return {
            "ok": False,
            "message": f"MAA 连接配置文件不存在：{config_path}。请更新 MAA 资源或重新安装完整的 MAA。",
        }
    except PermissionError:
        message = f"无法读取 MAA 连接配置 {config_path}：访问被拒绝。请关闭外部 MAA 后重试，并检查当前用户的文件读取权限。"
        logger.warning(message)
        return {"ok": False, "message": message}
    except (json.JSONDecodeError, UnicodeDecodeError, KeyError, TypeError):
        return {
            "ok": False,
            "message": f"MAA 连接配置文件格式无效：{config_path}。请更新 MAA 资源或重新安装完整的 MAA。",
        }
    except Exception as e:
        logger.exception(e)
        presets = []
    if PRESET not in presets:
        presets.append(PRESET)
    return presets


@app.route("/record/getMoodRatios")
@require_token
def get_mood_ratios():
    from arknights_mower.solvers import record

    return record.get_mood_ratios(
        include_work_rest=request.args.get("include_work_rest", "true").lower()
        != "false"
    )


@app.route("/record/mood-available-operators")
@require_token
def get_mood_available_operators():
    from arknights_mower.solvers.mood_history_query import available_mood_operators

    return available_mood_operators(get_path("@app/tmp") / "data.db")


@app.route("/record/mood-series")
@require_token
def get_selected_mood_series():
    from arknights_mower.solvers.mood_history_query import selected_mood_series

    try:
        names = json.loads(request.args.get("names", "[]"))
        return selected_mood_series(get_path("@app/tmp") / "data.db", names)
    except (ValueError, TypeError) as exc:
        return {"error": str(exc)}, 400


@app.route("/report/restore-trading-history")
@require_token
def restoreTradingHistory():
    from arknights_mower.utils.trading_order import TradingOrder

    trading = TradingOrder()
    return trading.restore_history()


@app.route("/report/trading_history")
@require_token
def getTradingHistory():
    start_date = request.args.get("startDate")
    end_date = request.args.get("endDate")
    if not start_date or not end_date:
        end_date = str(get_server_time().date())
        start_date = str((get_server_time() - datetime.timedelta(days=8)).date())
    from arknights_mower.solvers import record

    return record.get_trading_history(start_date, end_date)


@app.get("/report/order-candles")
@require_token
def get_order_candles():
    import sqlite3

    from arknights_mower.solvers.order_candles import get_order_candles as query

    try:
        return query(
            get_path("@app/tmp") / "data.db",
            request.args.get("startDate"),
            request.args.get("endDate"),
            request.args.get("period", "4h"),
        )
    except (ValueError, OverflowError) as exc:
        return {"error": str(exc)}, 400
    except (sqlite3.Error, OSError):
        logger.exception("订单价格记录读取失败")
        return {"error": "订单价格记录读取失败，请检查数据库后重试"}, 503


def _recycling_history_dates():
    if "startDate" not in request.args and "endDate" not in request.args:
        return None, None
    today = datetime.datetime.now().date()
    return (
        request.args.get("startDate", str(today - datetime.timedelta(days=29))),
        request.args.get("endDate", str(today)),
    )


@app.route("/report/recycling_history")
@require_token
def get_recycling_history():
    from arknights_mower.solvers import record

    try:
        return record.get_recycling_history(
            *_recycling_history_dates(),
            int(request.args.get("page", 1)),
            int(request.args.get("pageSize", 50)),
        )
    except (ValueError, OverflowError) as exc:
        return {"error": str(exc)}, 400


@app.route("/report/recycling_history/<path:event_id>/retry", methods=["POST"])
@require_token
def retry_recycling_upload(event_id):
    from arknights_mower.utils.recycling_report import retry_recycling_report

    try:
        if not retry_recycling_report(event_id):
            return {"error": "上传任务启动失败，请重试"}, 503
        return {"upload_status": "pending"}, 202
    except LookupError as exc:
        return {"error": str(exc)}, 404
    except ValueError as exc:
        return {"error": str(exc)}, 409


@app.route("/report/recycling_settings", methods=["GET", "PUT", "DELETE"])
@require_token
def recycling_settings():
    from arknights_mower.solvers import record

    try:
        if request.method == "DELETE":
            value = record.update_recycling_valuation(reset=True)
        elif request.method == "PUT":
            from arknights_mower.utils.recycling_valuation import validate_ratios

            payload = request.get_json(silent=True)
            if not isinstance(payload, dict) or not any(
                key in payload
                for key in (
                    "ratios",
                    "prices",
                    "lmd_sanity",
                    "income_unit_values",
                    "income_options",
                )
            ):
                raise ValueError("请提供产物价值比例")
            if any(
                key in payload and not isinstance(payload[key], dict)
                for key in ("prices", "income_unit_values", "income_options")
            ) or ("lmd_sanity" in payload and payload["lmd_sanity"] is None):
                raise ValueError("请提供有效的理智价值")
            value = record.update_recycling_valuation(
                ratios=validate_ratios(payload["ratios"])
                if "ratios" in payload
                else None,
                base_algorithm=payload.get("base_algorithm"),
                prices=payload.get("prices"),
                lmd_sanity=payload.get("lmd_sanity"),
                income_unit_values=payload.get("income_unit_values"),
                income_options=payload.get("income_options"),
            )
        else:
            value = record.get_recycling_valuation()
        return {
            **value,
            "credit_shop_value_threshold": config.conf.credit_shop_value_threshold,
        }
    except ValueError as exc:
        return {"error": str(exc)}, 400


@app.route("/report/recycling_settings/import", methods=["POST"])
@require_token
def import_recycling_values():
    from arknights_mower.solvers import record
    from arknights_mower.utils.recycling_valuation import (
        MAX_IMPORT_BYTES,
        import_yituliu_values,
    )

    if request.content_length and request.content_length > MAX_IMPORT_BYTES + 65536:
        return {"error": "请导入不超过 2 MiB 的一图流物品价值表 Excel"}, 400
    upload = request.files.get("file")
    if upload is None or not (upload.filename or "").lower().endswith(".xlsx"):
        return {"error": "请选择一图流导出的 .xlsx 物品价值表"}, 400
    try:
        imported = import_yituliu_values(upload.stream.read(MAX_IMPORT_BYTES + 1))
        return {
            **record.update_recycling_valuation(imported=imported),
            "credit_shop_value_threshold": config.conf.credit_shop_value_threshold,
        }
    except ValueError as exc:
        return {"error": str(exc)}, 400


@app.route("/report/recycling_history/export")
@require_token
def export_recycling_history():
    from arknights_mower.solvers import record

    start, end = _recycling_history_dates()
    period = f"{start}-{end}" if start is not None else "全时段"
    try:
        workbook = record.export_recycling_history(start, end)
    except (ValueError, OverflowError) as exc:
        return {"error": str(exc)}, 400
    try:
        response = send_file(
            workbook,
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            as_attachment=True,
            download_name=f"回收站材料统计-{period}.xlsx",
            max_age=0,
        )
        response.call_on_close(workbook.close)
        return response
    except BaseException:
        workbook.close()
        raise


@app.route("/record/clear-data", methods=["DELETE"])
@require_token
def clear_data_route():
    data = request.json
    stamp = data.get("date_time") if isinstance(data, dict) else None
    if not stamp:
        return "日期时间参数缺失", 400
    if type(stamp) not in (int, float):
        return "日期时间格式不正确", 400
    try:
        # 先拆出毫秒，避免浮点秒的舍入误差改变清理边界。
        seconds, millis = divmod(stamp, 1000)
        date_time = datetime.datetime.fromtimestamp(seconds) + datetime.timedelta(
            milliseconds=millis
        )
    except (ValueError, OverflowError, OSError):
        return "日期时间格式不正确", 400

    try:
        clear_data(date_time)
    except (sqlite3.Error, OSError) as exc:
        # 扩展错误码的低八位是 SQLite 主错误码。
        code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
        if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            return {"error": "心情记录数据库正忙，请稍后重试"}, 503
        logger.exception("清除心情记录失败")
        return {"error": "清除心情记录失败"}, 500
    return "数据已清除", 200


@app.route("/getwatermark")
@require_token
def getwatermark():
    from arknights_mower.__init__ import __version__

    return __version__


@app.route("/update-notice")
@require_token
def get_update_notice():
    from arknights_mower.utils.update_notice import UpdateNoticeManager

    return UpdateNoticeManager().get_notice()


@app.route("/update-notice/ack", methods=["POST"])
@require_token
def ack_update_notice():
    from arknights_mower.utils.update_notice import UpdateNoticeManager

    version = str((request.json or {}).get("version", "")).strip()
    if not version:
        return {"ok": False, "message": "missing version"}, 400
    try:
        return UpdateNoticeManager().acknowledge(version)
    except ValueError as exc:
        return {"ok": False, "message": str(exc)}, 400


@app.route("/resource-version")
@require_token
def get_resource_version():
    from arknights_mower.utils.resource_version import check_resource_update

    local_only = request.args.get("local") == "1"
    return check_resource_update(local_only=local_only)


@app.route("/resource/install", methods=["POST"])
@require_token
def install_resource():
    """Start a tracked update; old clients may still wait synchronously."""
    with maa_maintenance_lock:
        busy = _mower_busy_response()
        if busy:
            return busy
        if active_job():
            return {"ok": False, "message": "Mower 软件更新或进程操作正在进行中"}, 409
        try:
            job = resource_update.start(_request_title_refresh)
            thread = resource_update.thread
            installed_job = resource_update.job
        except ValueError as error:
            return {"ok": False, "message": str(error)}, 409
    if (request.get_json(silent=True) or {}).get("background") is True:
        return {"ok": True, "job": job}
    # The tracked job blocks activation while synchronous clients wait.
    if g.pop("configuration_locked", False):
        backup_lock.release()
    thread.join()
    job = dict(installed_job)
    return {
        "ok": job["status"] == "success",
        "message": job["message"],
        "restart_required": False,
        "job": job,
    }


@app.route("/resource/status")
@require_token
def resource_update_status():
    return {"ok": True, "job": resource_update.snapshot()}


def str2date(target: str):
    try:
        return datetime.datetime.strptime(target, "%Y-%m-%d").date()
    except ValueError:
        return datetime.datetime.strptime(target, "%Y/%m/%d").date()


def date2str(target: datetime.date):
    try:
        return datetime.datetime.strftime(target, "%Y-%m-%d")
    except ValueError:
        return datetime.datetime.strftime(target, "%Y/%m/%d")


@app.route("/report/getReportData")
@require_token
def get_report_data():
    record_path = get_path("@app/tmp/report.csv")
    try:
        format_data = []
        if os.path.exists(record_path) is False:
            logger.debug("基报不存在")
            return []
        data = read_dicts(record_path, encoding="gbk")
        for row in data:
            row["赤金"] = parse_cell_num(row["赤金"])
            row["作战录像"] = parse_cell_num(row["作战录像"])
            row["龙门币订单"] = parse_cell_num(row["龙门币订单"])
            row["龙门币订单数"] = parse_cell_num(row["龙门币订单数"])
        earliest_date = str2date(data[0]["Unnamed: 0"])

        for item in data:
            format_data.append(
                {
                    "日期": date2str(
                        str2date(item["Unnamed: 0"]) - datetime.timedelta(days=1)
                    ),
                    "作战录像": item["作战录像"],
                    "赤金": item["赤金"],
                    "制造总数": (
                        item["赤金"] + item["作战录像"]
                        if item["赤金"] is not None and item["作战录像"] is not None
                        else None
                    ),
                    "龙门币订单": item["龙门币订单"],
                    "反向作战录像": (
                        -item["作战录像"] if item["作战录像"] is not None else None
                    ),
                    "龙门币订单数": item["龙门币订单数"],
                    "每单获取龙门币": (
                        int(item["龙门币订单"] / item["龙门币订单数"])
                        if item["龙门币订单"] is not None
                        and item["龙门币订单数"]
                        and item["龙门币订单数"] != 0
                        else None
                    ),
                }
            )

        if len(format_data) < 15:
            for i in range(1, 16 - len(format_data)):
                format_data.insert(
                    0,
                    {
                        "日期": date2str(
                            earliest_date - datetime.timedelta(days=i + 1)
                        ),
                        "作战录像": "-",
                        "赤金": "-",
                        "龙门币订单": "-",
                        "龙门币订单数": "-",
                        "每单获取龙门币": "-",
                    },
                )
        logger.debug(format_data)
        return format_data
    except EmptyDataError:
        return []
    except PermissionError:
        logger.info("report.csv正在被占用")
        return {"error": "report.csv 正在被其他程序占用，请关闭后刷新"}, 503


@app.route("/report/getOrundumData")
@require_token
def get_orundum_data():
    record_path = get_path("@app/tmp/report.csv")
    try:
        format_data = []
        if os.path.exists(record_path) is False:
            logger.debug("基报不存在")
            return []
        data = read_dicts(record_path, encoding="gbk")
        for item in data:
            item["合成玉"] = parse_cell_num(item["合成玉"])
            item["合成玉订单数量"] = parse_cell_num(item["合成玉订单数量"])
            if item["合成玉"] is None:
                logger.debug("合成玉读取失败：{}".format(item.get("Unnamed: 0")))
        total_orundum = 0
        for item in data:
            amount = item["合成玉"]
            if amount is not None:
                total_orundum += amount
            format_data.append(
                {
                    "日期": date2str(
                        str2date(item["Unnamed: 0"]) - datetime.timedelta(days=1)
                    ),
                    "合成玉": amount,
                    "合成玉订单数量": item["合成玉订单数量"],
                    "抽数": round(amount / 600, 1) if amount is not None else None,
                    "累计制造合成玉": total_orundum if amount is not None else None,
                }
            )

        if len(format_data) < 15:
            earliest_date = str2date(data[0]["Unnamed: 0"])
            for i in range(1, 16 - len(format_data)):
                format_data.insert(
                    0,
                    {
                        "日期": date2str(
                            earliest_date - datetime.timedelta(days=i + 1)
                        ),
                        "合成玉": "-",
                        "合成玉订单数量": "-",
                        "抽数": "-",
                        "累计制造合成玉": 0,
                    },
                )
        logger.debug(format_data)
        return format_data
    except EmptyDataError:
        return []
    except PermissionError:
        logger.info("report.csv正在被占用")
        return {"error": "report.csv 正在被其他程序占用，请关闭后刷新"}, 503


@contextmanager
def configuration_test_request():
    global configuration_test_active_requests

    with backup_lock:
        configuration_test_active_requests += 1
    if g.pop("configuration_locked", False):
        backup_lock.release()
    try:
        yield
    finally:
        with backup_lock:
            configuration_test_active_requests -= 1


@app.route("/test-email")
@require_token
def test_email():
    from arknights_mower.utils.email import Email, render_notification

    body = render_notification("mower测试邮件", "测试邮件")
    email = Email(body, config.conf.mail_subject + "测试邮件", None)
    try:
        email.send()
    except Exception as e:
        msg = "邮件发送失败！\n" + str(e)
        logger.exception(msg)
        return msg
    return "邮件发送成功！"


# The custom capture backend gives the same command ten seconds.
CUSTOM_SCREENSHOT_TEST_TIMEOUT = 10


def _run_custom_screenshot_command(command):
    """Capture the saved command and stop its owned shell and descendants."""
    return run_command(
        command,
        shell=True,
        own_process_tree=True,
        stdout=subprocess.PIPE,
        check=True,
        timeout=CUSTOM_SCREENSHOT_TEST_TIMEOUT,
        **hidden_console_options(),
    ).stdout


@app.route("/test-custom-screenshot")
@require_token
def test_custom_screenshot():
    command = config.conf.custom_screenshot.command
    with configuration_test_request():
        import base64

        import cv2
        import numpy as np

        start = time.time()
        data = _run_custom_screenshot_command(command)
        end = time.time()
        elapsed = int((end - start) * 1000)

        data = np.frombuffer(data, np.uint8)
        data = cv2.imdecode(data, cv2.IMREAD_COLOR)
        _, data = cv2.imencode(".jpg", data, [int(cv2.IMWRITE_JPEG_QUALITY), 75])
        data = base64.b64encode(data)
        data = data.decode("ascii")

        return {"elapsed": elapsed, "screenshot": data}


@app.route("/check-skland")
@require_token
def test_skland():
    from arknights_mower.solvers.player_info import PlayerInfoClient

    return PlayerInfoClient().probe_accounts()


@app.route("/check-skland-sign")
@require_token
def test_skland_sign():
    from arknights_mower.solvers.skland import SKLand

    with configuration_test_request():
        return SKLand().test_sign()


@app.route("/mastery-recommendation-debug")
@require_token
def mastery_recommendation_debug():
    import json
    import os

    from arknights_mower.utils.mastery_recommendation import (
        _find_skill_data,
        get_mastery_recommendations,
    )
    from arknights_mower.utils.path import _install_dir, _internal_dir, get_path

    cultivate_path = get_path("@app/tmp/cultivate.json")
    skill_data_path = _find_skill_data()

    debug_info = {
        "install_dir": str(_install_dir),
        "internal_dir": str(_internal_dir),
        "cultivate_path": str(cultivate_path),
        "cultivate_exists": os.path.exists(cultivate_path),
        "skill_data_path": str(skill_data_path),
        "skill_data_exists": os.path.exists(skill_data_path),
    }

    if os.path.exists(cultivate_path):
        try:
            with open(cultivate_path, "r", encoding="utf-8") as f:
                cultivate_data = json.load(f)
            debug_info["cultivate_keys"] = list(cultivate_data.keys())
            data = cultivate_data.get("data", {})
            debug_info["data_keys"] = (
                list(data.keys()) if isinstance(data, dict) else str(type(data))
            )
            chars = data.get("characters", []) if isinstance(data, dict) else []
            items = data.get("items", []) if isinstance(data, dict) else []
            debug_info["chars_count"] = (
                len(chars) if isinstance(chars, list) else "not_list"
            )
            debug_info["items_count"] = (
                len(items) if isinstance(items, list) else "not_list"
            )
            if isinstance(chars, list) and len(chars) > 0:
                debug_info["first_char_keys"] = list(chars[0].keys())
                debug_info["first_char"] = {
                    k: chars[0][k]
                    for k in [
                        "id",
                        "level",
                        "evolvePhase",
                        "mainSkillLevel",
                        "potentialRank",
                    ]
                    if k in chars[0]
                }
                skills = chars[0].get("skills", [])
                debug_info["first_char_skills_count"] = (
                    len(skills) if isinstance(skills, list) else "not_list"
                )
        except Exception as e:
            debug_info["cultivate_read_error"] = str(e)

    if os.path.exists(skill_data_path):
        try:
            with open(skill_data_path, "r", encoding="utf-8") as f:
                sd = json.load(f)
            debug_info["skill_data_meta"] = sd.get("_meta", {})
        except Exception as e:
            debug_info["skill_data_read_error"] = str(e)

    result = get_mastery_recommendations()
    debug_info["result_error"] = result.get("error")
    debug_info["result_has_data"] = result.get("has_data")
    debug_info["result_ops_count"] = len(result.get("operators", []))

    return debug_info


@app.route("/mastery-recommendation")
@require_token
def mastery_recommendation():
    from arknights_mower.utils.mastery_recommendation import get_mastery_recommendations

    return get_mastery_recommendations(
        include_materials=request.args.get("materials") != "0",
        char_id=request.args.get("char_id"),
    )


@app.route("/growth-survey", methods=["GET"])
@require_token
def growth_survey():
    from arknights_mower.utils.yituliu_statistics import get_statistics

    return get_statistics()


@app.route("/growth-sync-token", methods=["GET", "PUT", "DELETE"])
@require_token
def growth_sync_token():
    from arknights_mower.utils.yituliu_sync import clear_token, save_token, token_status

    try:
        if request.method == "GET":
            return token_status()
        if request.method == "DELETE":
            return clear_token()
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            raise ValueError("Token 设置格式无效")
        return save_token(payload.get("token"))
    except ValueError as exc:
        return {"message": str(exc)}, 400
    except OSError:
        return {"message": "一图流本地设置保存失败"}, 500


@app.route("/growth-sync", methods=["POST"])
@require_token
def growth_sync():
    from arknights_mower.utils.yituliu_sync import refresh_and_sync_operators

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or payload.get("confirmed") is not True:
        return {"message": "请在设置中明确选择立即同步"}, 400
    try:
        return refresh_and_sync_operators()
    except ValueError as exc:
        return {"success": False, "message": str(exc)}, 400
    except OSError:
        return {"success": False, "message": "本地缓存读取失败，请重新同步森空岛"}, 500


@app.route("/growth-plan", methods=["GET", "POST"])
@require_token
def growth_plan():
    from arknights_mower.utils.growth import load_goals, set_goal
    from arknights_mower.utils.mastery_recommendation import get_skill_data

    try:
        if request.method == "GET":
            return {"goals": load_goals()}
        req = request.json or {}
        with open(get_path("@app/tmp/cultivate.json"), encoding="utf-8") as stream:
            box = json.load(stream)["data"]
        goals = set_goal(
            req.get("char_id"),
            req.get("module_id"),
            req.get("selected"),
            box,
            get_skill_data(),
            target_level=req.get("target_level"),
        )
        from arknights_mower.utils.workshop_automation import (
            refresh_workshop_after_plan_change,
        )

        refresh_workshop_after_plan_change()
        return {"goals": goals}
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return {"error": str(exc)}, 400


@app.route("/growth-crafting-order", methods=["GET", "PUT", "DELETE"])
@require_token
def growth_crafting_order():
    from arknights_mower.utils.growth import _lock as growth_lock
    from arknights_mower.utils.growth_order import (
        crafting_order_state,
        save_planning_order,
        validate_order,
    )
    from arknights_mower.utils.workshop_automation import (
        refresh_workshop_after_plan_change,
    )
    from arknights_mower.utils.workshop_config import workshop_lock

    try:
        with workshop_lock, growth_lock:
            state = crafting_order_state()
            if request.method == "GET":
                return state
            if request.method == "PUT":
                req = request.get_json(silent=True)
                if not isinstance(req, dict):
                    raise ValueError("养成顺序格式错误")
                order = validate_order(req.get("order"), state["planning_items"])
            else:
                order = []
            save_planning_order(order, state["planning_items"])
            refresh_workshop_after_plan_change()
            return crafting_order_state()
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return {"error": str(exc)}, 400


def current_workshop_status():
    from arknights_mower.__main__ import base_scheduler
    from arknights_mower.utils.workshop_status import workshop_status

    running = bool(mower_thread and mower_thread.is_alive())
    return workshop_status(base_scheduler if running else None, running=running)


@app.route("/workshop-status", methods=["GET"])
@require_token
def get_workshop_status():
    return current_workshop_status()


@app.route("/workshop-auto-config", methods=["POST"])
@require_token
def workshop_auto_config():
    import traceback

    from arknights_mower.utils.workshop_automation import update_workshop_config

    try:
        req = request.json or {}
        fodder_ops = req.get("fodder_operators", config.conf.fodder_operators)
        t5_ops = req.get("t5_operators", config.conf.t5_operators)
        book_ops = req.get("book_operators", config.conf.book_operators)
        result = update_workshop_config(
            explicit=True,
            fodder_operators=fodder_ops,
            t5_operators=t5_ops,
            book_operators=book_ops,
        )
        return {**result, "crafting_status": current_workshop_status()}
    except Exception as e:
        return {"error": str(e), "traceback": traceback.format_exc()}, 500


@app.route("/growth-chip-farming", methods=["POST"])
@require_token
def growth_chip_farming():
    from arknights_mower.utils.config.weekly_plan_loader import get_weekly_plan_manager

    try:
        payload = request.get_json(silent=True)
        plan_key = payload.get("plan_key") if isinstance(payload, dict) else None
        if not isinstance(plan_key, str) or not plan_key.strip():
            return {"error": "请选择要设置芯片刷取的周计划"}, 400
        enabled = payload.get("enabled", True)
        filter_by_availability = payload.get("filter_stage_by_availability", True)
        if type(enabled) is not bool or type(filter_by_availability) is not bool:
            return {"error": "芯片刷取设置格式错误"}, 400
        manager = get_weekly_plan_manager()
        plan_key = plan_key.strip()
        if not manager.set_growth_chip_farming(
            plan_key, filter_by_availability if enabled else None
        ):
            return {"error": "所选周计划已不存在，请重新选择"}, 404
        return {"plan_key": plan_key, "enabled": enabled}
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return {"error": str(exc)}, 400


@app.route("/mastery-t3-summary", methods=["POST"])
@require_token
def mastery_t3_summary():
    from arknights_mower.utils.mastery_materials import plan_material_summary

    req = request.json or {}
    keys = req.get("planned_skills", [])
    if not isinstance(keys, list) or any(not isinstance(key, str) for key in keys):
        return {"error": "计划格式错误"}, 400
    goals, targets = req.get("goals", []), req.get("targets", {})
    if (
        not isinstance(goals, list)
        or not isinstance(targets, dict)
        or any(
            not isinstance(goal, dict)
            or not isinstance(goal.get("char_id"), str)
            or not isinstance(goal.get("module_id"), str)
            for goal in goals
        )
    ):
        return {"error": "养成目标格式错误"}, 400
    try:
        summary = plan_material_summary(keys, goals, targets)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return {"error": f"无法计算材料，请刷新干员数据：{exc}"}, 400
    return {"material_summary": summary, "t3_summary": summary["missing"]}


@app.route("/mastery-t3-debug", methods=["POST"])
@require_token
def mastery_t3_debug():

    from arknights_mower.utils.mastery_recommendation import (
        _find_skill_data,
        get_mastery_recommendations,
    )

    req = request.json or {}
    planned_keys = req.get("planned_skills", [])
    skill_data_path = _find_skill_data()
    result = get_mastery_recommendations()
    return {
        "planned_keys": planned_keys,
        "has_data": result.get("has_data"),
        "error": result.get("error"),
        "operators_count": len(result.get("operators", [])),
        "skill_data_exists": os.path.exists(skill_data_path),
    }


@app.route("/workshop-preset", methods=["GET"])
@require_token
def workshop_preset():
    import json as _json

    preset_path = get_path("@app/config/workshop_preset.json")
    if request.method == "GET":
        if os.path.exists(preset_path):
            try:
                with open(preset_path, "r", encoding="utf-8") as f:
                    return _json.load(f)
            except Exception:
                pass
        return []


@app.route("/basement-skill/operators", methods=["GET"])
@require_token
def basement_skill_operators():
    from arknights_mower.utils.building_skills import load_skill_snapshot

    return load_skill_snapshot()


@app.route("/riic/income-cache", methods=["GET"])
@require_token
def riic_income_cache():
    from arknights_mower.utils.building_skills import load_income_cache

    return load_income_cache()


@app.route("/cultivate-fetch")
@require_token
def cultivate_fetch():
    from arknights_mower.solvers.cultivate_depot import cultivate

    try:
        syncer = cultivate()
        if not syncer.start(force_inventory=True):
            return {
                "success": False,
                "message": "未同步到干员数据，请检查森空岛账号及官服/B服选择",
            }
        return {
            "success": True,
            "message": "数据拉取成功",
            "yituliu_sync": getattr(syncer, "yituliu_sync_result", None),
        }
    except Exception as e:
        return {"success": False, "message": str(e)}


@app.route("/weekly-plans", methods=["GET"])
@require_token
def get_weekly_plans():
    from arknights_mower.utils.config.weekly_plan_loader import get_weekly_plan_manager

    return get_weekly_plan_manager().get_overview()


@app.route("/weekly-plans/activity-fallback", methods=["POST"])
@require_token
def update_weekly_plan_activity_fallback():
    from arknights_mower.utils.config.weekly_plan_loader import get_weekly_plan_manager

    try:
        req = request.json or {}
        manager = get_weekly_plan_manager()
        source = str(req.get("source", "")).strip()
        target = str(req.get("target", "")).strip()
        if "switch_time" in req:
            updated = manager.set_activity_fallback(
                source, target, switch_time=req.get("switch_time")
            )
        else:
            updated = manager.set_activity_fallback(source, target)
        if not updated:
            return {"error": "Invalid activity fallback plan binding"}, 400
        return {
            "activity_fallbacks": manager.get_activity_fallbacks(),
            "activity_fallback_switch_times": (
                manager.get_activity_fallback_switch_times()
            ),
            "activity_plan_end_times": manager.get_activity_plan_end_times(),
        }
    except Exception as e:
        logger.exception(f"Failed to update weekly plan activity fallback: {e}")
        return {"error": str(e)}, 500


@app.route("/weekly-plans/active", methods=["POST"])
@require_token
def update_active_weekly_plan():
    from arknights_mower.utils.config.weekly_plan_loader import get_weekly_plan_manager

    try:
        req = request.get_json(silent=True)
        if not isinstance(req, dict):
            return {"error": "Expected a JSON object"}, 400

        create_only = req.get("create_only", False)
        plan_data = req.get("plan")
        if type(create_only) is not bool:
            return {"error": "create_only must be a boolean"}, 400
        active = req.get("active", "")
        if create_only and not isinstance(active, str):
            return {"error": "Plan key must be a string"}, 400
        active_key = str(active).strip()
        if not active_key:
            return {"error": "Plan key cannot be empty"}, 400
        if create_only and not isinstance(plan_data, list):
            return {"error": "A plan is required when create_only is true"}, 400

        manager = get_weekly_plan_manager()
        plan_options = {}
        if "source_inventory_config" in req:
            plan_options["source_inventory_config"] = req["source_inventory_config"]
        if plan_data is not None and "inventory_config" in req:
            plan_options["inventory_config"] = req["inventory_config"]
        if create_only:
            # 配置请求锁覆盖名称核对与后续写入。
            if active_key in manager.get_plans():
                return {
                    "error": "weekly_plan_already_exists",
                    "message": "同名方案已存在",
                }, 409
            plan_options["create_only"] = True

        # 在写入任一方案前检查两份草稿，防止自动切换后旧页面覆盖目标方案。
        source = manager.get_active_plan_key()
        if req.get("source_plan", source) != source:
            return _weekly_plan_conflict()
        for key, draft in (
            (source, req.get("source_inventory_config")),
            (
                active_key,
                req.get("inventory_config") if plan_data is not None else None,
            ),
        ):
            if not isinstance(draft, dict) or (key == active_key and create_only):
                continue
            if draft.get("binding_revision") != manager.get_inventory_config(key).get(
                "binding_revision"
            ):
                return _weekly_plan_conflict()
        if plan_data is not None:
            if not manager.create_or_update_plan(active_key, plan_data, **plan_options):
                return {"error": f"Failed to create or update plan '{active_key}'"}, 400
        elif not manager.set_active_plan(active_key, **plan_options):
            if active_key not in manager.get_plans():
                return {"error": f"Plan '{active_key}' not found"}, 404
            return {"error": "Invalid weekly plan or inventory config"}, 400

        new_plan = manager.get_plan(active_key) or []
        return {
            "active": active_key,
            "plan": new_plan,
            "inventory_config": manager.get_inventory_config(active_key),
            "activity_fallbacks": manager.get_activity_fallbacks(),
            "activity_fallback_switch_times": (
                manager.get_activity_fallback_switch_times()
            ),
            "activity_plan_end_times": manager.get_activity_plan_end_times(),
        }
    except Exception as e:
        logger.exception(f"Failed to update weekly plan: {e}")
        return {"error": str(e)}, 500


@app.route("/weekly-plans/<key>", methods=["DELETE"])
@require_token
def delete_weekly_plan(key):
    from arknights_mower.utils.config.weekly_plan_loader import get_weekly_plan_manager

    try:
        manager = get_weekly_plan_manager()

        if not manager.delete_plan(key):
            return {
                "error": f"Cannot delete plan '{key}' (must keep at least one)"
            }, 400

        active_key = manager.get_active_plan_key()
        plan_data = manager.get_plan(active_key)

        return {
            "active": active_key,
            "plan": plan_data,
            "inventory_config": manager.get_inventory_config(active_key),
        }
    except Exception as e:
        logger.exception(f"Failed to delete weekly plan: {e}")
        return {"error": str(e)}, 500


@app.route("/submit_feedback", methods=["POST"])
@require_token
def submit_feedback():
    req = request.json
    logger.debug(f"收到反馈务请求：{req}")

    def ts_to_str(ts):
        if isinstance(ts, (int, float)):
            return datetime.datetime.fromtimestamp(ts / 1000).strftime(
                "%Y-%m-%d %H:%M:%S"
            )
        return ts

    start_time = ts_to_str(req.get("startTime"))
    end_time = ts_to_str(req.get("endTime"))

    from arknights_mower.agent.tools.submit_issue import submit_issue

    return submit_issue(
        req.get("description", ""), req.get("type", ""), start_time, end_time
    )


@contextmanager
def configuration_chat_request(generation):
    global chat_active_requests
    from arknights_mower.utils.config_profiles import check_generation

    # Admission and profile activation share the same serialization boundary.
    with backup_lock:
        check_generation(generation)
        chat_active_requests += 1
    try:
        yield
    finally:
        with backup_lock:
            chat_active_requests -= 1


def active_chat_history():
    from arknights_mower.utils.ai_history import HistoryStore
    from arknights_mower.utils.config_profiles import list_profiles

    return HistoryStore(list_profiles()["active_id"])


@app.route(
    "/ai/conversations/<identifier>/turns/<int:turn_id>/control",
    methods=["POST"],
    defaults={"operation": "control"},
)
@app.route(
    "/ai/conversations/<identifier>/summary",
    methods=["POST"],
    defaults={"operation": "summary"},
)
@app.route("/ai/conversations", methods=["GET", "DELETE"])
@app.route("/ai/conversations/<identifier>", methods=["GET", "DELETE"])
@require_token
def ai_conversations(identifier=None, turn_id=None, operation=None):
    from arknights_mower.utils.ai_history import HistoryError
    from arknights_mower.utils.config_backup import LocalConfigError
    from arknights_mower.utils.config_profiles import ProfileConflict

    if not app.config["AI_ASSISTANT_ENABLED"]:
        return jsonify(error="管理员未开启", code="ai_assistant_disabled"), 403
    try:
        with configuration_chat_request(
            request.headers.get("X-Mower-Config-Generation")
        ):
            history = active_chat_history()
            if request.method == "POST":
                if request.content_length is None or request.content_length > 4096:
                    return jsonify(error="控制请求过长或长度无效"), 400
                body = request.get_json(silent=True)
                if not isinstance(body, dict):
                    return jsonify(error="控制请求格式无效"), 400
                if operation == "summary":
                    if set(body) != {"turn_id"} or (
                        body["turn_id"] is not None and type(body["turn_id"]) is not int
                    ):
                        return jsonify(error="摘要选择无效"), 400
                    history.adopt_summary(identifier, body["turn_id"])
                    return jsonify(ok=True)
                if set(body) - {"action", "approval_id", "digest"}:
                    return jsonify(error="确认不能修改操作参数"), 400
                from arknights_mower.agent.execution import control

                return jsonify(
                    control(
                        history,
                        identifier,
                        turn_id,
                        body.get("action"),
                        body.get("approval_id"),
                        body.get("digest"),
                    )
                )
            if request.method == "DELETE":
                history.delete(identifier)
                return jsonify(ok=True)
            if identifier is None:
                return jsonify(conversations=history.list())
            return jsonify(history.read(identifier))
    except HistoryError as exc:
        return jsonify(error=str(exc), code="conversation_unavailable"), exc.status
    except (ProfileConflict, LocalConfigError) as exc:
        return jsonify(
            error=str(exc), code=getattr(exc, "code", "configuration_unavailable")
        ), 409
    except (OSError, sqlite3.Error):
        logger.exception("无法读取或保存 AI 会话历史")
        return jsonify(error="无法读取或保存会话历史，请检查实例数据目录"), 503


@app.route("/ai/attachments", methods=["POST"])
@app.route("/ai/attachments/<identifier>", methods=["GET", "DELETE"])
@require_token
def ai_attachments(identifier=None):
    from arknights_mower.utils.ai_attachments import (
        MAX_UPLOAD_BYTES,
        normalize_attachment,
    )
    from arknights_mower.utils.ai_history import HistoryError
    from arknights_mower.utils.config_backup import LocalConfigError
    from arknights_mower.utils.config_profiles import ProfileConflict

    if not app.config["AI_ASSISTANT_ENABLED"]:
        return jsonify(error="管理员未开启", code="ai_assistant_disabled"), 403
    try:
        with configuration_chat_request(
            request.headers.get("X-Mower-Config-Generation")
        ):
            history = active_chat_history()
            if request.method in {"GET", "HEAD"}:
                return jsonify(history.read_attachment(identifier))
            if request.method == "DELETE":
                history.delete_attachment(identifier)
                return jsonify(ok=True)
            if (
                request.content_length is None
                or request.content_length > MAX_UPLOAD_BYTES + 65536
            ):
                raise HistoryError("文件超过 2 MB 上限", 413)
            upload = request.files.get("file")
            if upload is None:
                raise HistoryError("请选择文件", 400)
            item = normalize_attachment(
                upload.filename, upload.stream.read(MAX_UPLOAD_BYTES + 1)
            )
            return jsonify(history.save_attachment(item))
    except HistoryError as exc:
        return jsonify(error=str(exc)), exc.status
    except (ProfileConflict, LocalConfigError) as exc:
        return jsonify(error=str(exc)), 409
    except (OSError, sqlite3.Error):
        logger.exception("无法保存 AI 附件")
        return jsonify(error="无法保存附件，请检查实例数据目录"), 503


def run_stored_chat(ws, req, user_input):
    from arknights_mower.agent.agent import ask_llm
    from arknights_mower.agent.execution import (
        ChatTurnError,
        Execution,
        ExecutionStopped,
        ModelCallError,
    )

    disconnected = False

    def send(frame):
        nonlocal disconnected
        if not disconnected:
            try:
                ws.send(json.dumps(frame))
            except (ConnectionClosed, OSError):
                disconnected = True

    history = active_chat_history()
    mode = req.get("mode", "chat")
    if mode == "summary":
        user_input = "请整理当前会话摘要草稿，保留目标、已确认事实、未完成事项和操作结果，供我核对。"
    execution = None
    with ExitStack() as registrations:
        try:
            with history.turn(
                req["conversation_id"],
                user_input,
                request_id=req.get("request_id"),
                retry_of=req.get("retry_of"),
                continue_of=req.get("continue_of"),
                continue_instruction=req.get("continue_instruction", ""),
                attachment_ids=req.get("attachment_ids"),
                mode=mode,
            ) as turn:
                execution = Execution(history, turn, send)
                registrations.enter_context(execution.registered())
                send(
                    {
                        "conversation_id": turn.conversation_id,
                        "turn_id": turn.turn_id,
                        "context": turn.context_info,
                        "mode": turn.mode,
                    }
                )
                try:
                    for reply in ask_llm(
                        turn.user_input,
                        context=turn.context,
                        api_key=config.conf.resolved_ai_key,
                        execution=execution,
                    ):
                        execution.check()
                        turn.append(reply)
                        execution.send({"reply": reply})
                    execution.check()
                    if not turn.reply.strip():
                        raise ValueError("没有收到回复，请检查模型配置后重试")
                    turn.complete = True
                except ExecutionStopped:
                    turn.status = "cancelled"
                    turn.reply = turn.reply or execution.draft
                    raise
                except Exception as exc:
                    turn.reply = turn.reply or execution.draft
                    if execution.stopped:
                        turn.status = "cancelled"
                    else:
                        turn.failure = {
                            "code": exc.code
                            if isinstance(exc, ModelCallError)
                            else "execution_error",
                            "message": str(exc)[:2000],
                        }
                    raise
        except Exception as exc:
            if execution:
                execution.finish(str(exc))
                raise ChatTurnError(str(exc), execution.turn) from exc
            raise
        else:
            execution.finish()


@sock.route("/ws/chat")
def ws_chat(ws):
    from arknights_mower.utils.config_backup import LocalConfigError
    from arknights_mower.utils.config_profiles import ProfileConflict

    if not _authorize_websocket(ws):
        return
    if not app.config["AI_ASSISTANT_ENABLED"]:
        ws.send(
            json.dumps(
                {
                    "error": "当前实例暂未开启该功能，请联系管理员。",
                    "code": "ai_assistant_disabled",
                }
            )
        )
        ws.close(reason=4403, message="AI assistant disabled")
        return
    context = []
    while True:
        try:
            data = ws.receive()
        except (ConnectionClosed, OSError):
            break
        if not data:
            break
        try:
            req = json.loads(data)
            if not isinstance(req, dict):
                ws.send(json.dumps({"error": "消息格式无效"}))
                continue
            if req.get("resume") is True:
                from arknights_mower.agent.execution import observe
                from arknights_mower.utils.ai_history import HistoryError

                if set(req) - {
                    "resume",
                    "conversation_id",
                    "request_id",
                    "turn_id",
                    "generation",
                }:
                    raise HistoryError("恢复连接不能提交新消息或操作参数", 400)
                with configuration_chat_request(req.get("generation")):
                    history = active_chat_history()
                    identifier = req.get("conversation_id")
                    turn_id = req.get("turn_id")
                    if req.get("request_id") is not None or identifier is None:
                        accepted = history.turn_for_request(req.get("request_id"))
                        if (
                            identifier is not None
                            and identifier != accepted["conversation"]
                        ):
                            raise HistoryError("请求不属于此会话", 400)
                        if turn_id is not None and (
                            type(turn_id) is not int or turn_id != accepted["id"]
                        ):
                            raise HistoryError("请求不属于此轮对话", 400)
                        identifier, turn_id = accepted["conversation"], accepted["id"]
                    frames = observe(history, identifier, turn_id)
                    try:
                        for frame in frames:
                            ws.send(json.dumps(frame))
                    finally:
                        frames.close()
                continue
            if "message" in req:
                user_input = req["message"]
                if (
                    not isinstance(user_input, str)
                    or not user_input.strip()
                    or len(user_input) > 4000
                ):
                    ws.send(json.dumps({"error": "消息过长或格式无效"}))
                    continue
                with configuration_chat_request(req.get("generation")):
                    from arknights_mower.agent.agent import ask_llm

                    if "conversation_id" in req:
                        run_stored_chat(ws, req, user_input)
                    else:
                        # Older clients retain socket-local context.
                        context = context[-19:]
                        from arknights_mower.utils.ai_history import MAX_REPLY_CHARS

                        chunks = []
                        reply_size = 0
                        for reply in ask_llm(
                            user_input,
                            context=context,
                            api_key=config.conf.resolved_ai_key,
                        ):
                            reply_size += len(reply)
                            if reply_size > MAX_REPLY_CHARS:
                                raise ValueError("回复超过长度上限，请缩小问题范围")
                            chunks.append(reply)
                            ws.send(json.dumps({"reply": reply}))
                        context.extend(
                            [
                                {"role": "user", "content": user_input},
                                {"role": "assistant", "content": "".join(chunks)},
                            ]
                        )
                    ws.send(json.dumps({"done": True}))
        except (ConnectionClosed, OSError):
            break
        except (ProfileConflict, LocalConfigError) as exc:
            try:
                ws.send(
                    json.dumps(
                        {
                            "error": str(exc),
                            "code": getattr(exc, "code", "configuration_unavailable"),
                        }
                    )
                )
                ws.close(reason=4409, message="Configuration unavailable")
            except (ConnectionClosed, OSError):
                pass
            break
        except Exception as e:
            logger.exception(f"WebSocket处理错误：{str(e)}")
            try:
                error = {"error": str(e)}
                if hasattr(e, "turn_status"):
                    error.update(status=e.turn_status, code=e.code)
                ws.send(json.dumps(error))
            except (ConnectionClosed, OSError):
                break


app.register_blueprint(mastery_bp)
app.register_blueprint(task_bp)
app.register_blueprint(db_admin_bp)
app.register_blueprint(software_update_bp)
app.register_blueprint(network_bp)
app.register_blueprint(recruitment_bp)
app.register_blueprint(relay_bp)


def _recycling_reports_running():
    module = sys.modules.get("arknights_mower.utils.recycling_report")
    return bool(module and module.running())


def _configuration_recovery_pending():
    from arknights_mower.utils import crash_recovery

    return crash_recovery.status()["automatic"]


app.register_blueprint(config_backup_bp)
app.config["CONFIG_BACKUP_MAINTENANCE_LOCK"] = maa_maintenance_lock
app.config["CONFIGURATION_ACTIVATED"] = lambda: _stop_mower()
app.config["CONFIG_BACKUP_BUSY"] = lambda: bool(
    (mower_thread and mower_thread.is_alive())
    or chat_active_requests > 0
    or configuration_test_active_requests > 0
    or _recycling_reports_running()
    or _configuration_recovery_pending()
    or active_job()
    or _job_running(maa_update_job)
    or _job_running(maa_resource_update_job)
    or resource_update.running()
)


@contextmanager
def configuration_profile_locks():
    from arknights_mower.__main__ import device_control

    with maa_maintenance_lock, maa_check_lock, device_control.configuration_lock:
        yield


def configuration_profiles_busy():
    from arknights_mower.__main__ import device_control

    _collect_maa_check_result()
    return bool(
        shutdown.closing
        or app.config["CONFIG_BACKUP_BUSY"]()
        or device_control.active
        or _performance_test_status()["status"] == "running"
        or maa_check_job["status"] == "running"
    )


app.config["CONFIG_PROFILES_LOCKS"] = configuration_profile_locks
app.config["CONFIG_PROFILES_BUSY"] = configuration_profiles_busy
app.register_blueprint(config_profiles_bp)
app.register_blueprint(process_control_bp)
app.register_blueprint(ui_state_bp)
app.register_blueprint(gui_bp)
app.register_blueprint(skland_bp)
app.config["WEB_UI_ORIGIN_ALLOWED"] = _diagnostic_delete_origin_allowed
app.register_blueprint(instances_bp)

# Flask CLI handles Ctrl+C itself; atexit enters the same process-owned close.
register_shutdown(shutdown)
atexit.register(shutdown.close)
