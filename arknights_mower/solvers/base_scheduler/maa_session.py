import json
import os
import pathlib

import requests

from arknights_mower.solvers.record import battle_inventory_active, save_exception
from arknights_mower.utils import config, maa_control
from arknights_mower.utils.activity_observations import (
    begin_maa_observations,
    clear_maa_observations,
    observe_maa_callback,
)
from arknights_mower.utils.device.adb_client.server import guard_adb
from arknights_mower.utils.device.io_budget import io_timeout
from arknights_mower.utils.email import maa_template, send_message
from arknights_mower.utils.log import logger
from arknights_mower.utils.maa_callback import (
    REPORT_REQUEST,
    MaaCallbackLog,
    parse_details,
)
from arknights_mower.utils.maa_report import upload_report
from arknights_mower.utils.path import resolve_config_path

# MAA 掉落统计：回调随时可能到达，模块级初值保证首次回调不会因缺名而中断。
stage_drop = {"details": [], "summary": {}}


def _drop_entries(value):
    """掉落条目必须是对象列表；畸形负载不得进入 maa_stop 汇报模板。"""
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def reset_stage_drop():
    """开始新一轮 MAA 前清空掉落统计，供回调累积与 maa_stop 汇报共用。"""
    stage_drop["details"] = []
    stage_drop["summary"] = {}


class MaaSessionMixin:
    """管理 MAA 实例、回调、掉落统计和停止时的通知。"""

    def on_maa_callback(self, msg, details, arg, *, observation_run=None):
        """MAA 回调入口：累积掉落统计、代发上报请求、输出可读日志行。"""
        d = parse_details(details)
        from arknights_mower.solvers.growth import record_growth_callback

        record_growth_callback(self, msg, d, observation_run)
        from arknights_mower.utils.maa_catalyst import record_callback

        record_callback(self, msg, d, observation_run)
        observe_maa_callback(self, msg, d, generation=observation_run)
        logger.debug("MAA 回调 %s %s", msg, d, extra={"log_group": "maa-integration"})
        try:
            self._record_maa_daily_callback(msg, d)
        except Exception:
            logger.exception(
                "保存 MAA 每日任务完成记录失败", extra={"log_group": "maa-integration"}
            )
        try:
            self._record_maa_copilot_callback(msg, d)
            self._record_maa_copilot_callback(msg, d, paradox=True)
        except Exception:
            logger.exception(
                "保存 MAA 自动战斗作业进度失败", extra={"log_group": "maa-integration"}
            )
        if (shop_task := getattr(self, "maa_event_shop_task", None)) is not None:
            shop_task.record(msg, d)
        try:
            self._record_maa_sss_callback(msg, d)
        except Exception:
            logger.exception(
                "保存 MAA 保全派驻进度失败", extra={"log_group": "maa-integration"}
            )
        try:
            self._record_maa_blackflow_callback(msg, d)
        except Exception:
            logger.exception(
                "保存 MAA 黑流树海刷开局完成记录失败",
                extra={"log_group": "maa-integration"},
            )
        if msg == 3:  # AllTasksCompleted follows the final StageDrops receipt.
            battle_inventory_active.clear()
        if msg == 20003 and d.get("what") == "StageDrops":
            try:
                from arknights_mower.utils.maa_inventory import MaaDropInventory

                if getattr(self, "maa_drop_inventory", None) is None:
                    self.maa_drop_inventory = MaaDropInventory()
                self.maa_drop_inventory.record(d)
                self.refresh_maa_inventory_targets()
            except Exception:
                logger.exception(
                    "MAA 掉落入库或停止目标更新失败，请检查库存",
                    extra={"log_group": "maa-integration"},
                )
            inner = d.get("details")
            inner = inner if isinstance(inner, dict) else {}
            drops = _drop_entries(inner.get("drops"))
            stats = _drop_entries(inner.get("stats"))
            if drops:
                stage_drop["details"].append(drops)
            if stats:
                stage_drop["summary"] = stats
        if msg in (10002, 10000, 10004) and type(d.get("taskid")) is int:
            getattr(self, "maa_inventory_tasks", {}).pop(d["taskid"], None)
        if msg == 10001 and d.get("taskchain") == "Fight":
            try:
                self.refresh_maa_inventory_targets()
            except Exception:
                logger.exception(
                    "MAA 库存目标更新失败", extra={"log_group": "maa-integration"}
                )
        if msg == REPORT_REQUEST:
            # 上报在守护线程里进行；此处仍要兜住线程创建失败，回调不得抛错。
            try:
                upload_report(d)
            except Exception as e:
                logger.warning(
                    f"MAA 上报请求处理失败：{e}", extra={"log_group": "maa-integration"}
                )
        if self.maa_callback is None:
            return
        line = self.maa_callback.describe(msg, d)
        if line is not None:
            logger.log(line.level, line.text, extra={"log_group": "maa-integration"})

    def refresh_maa_inventory_targets(self):
        """Update only inventory-bound Fight tasks; preserve all other parameters."""
        tasks = getattr(self, "maa_inventory_tasks", {})
        if not tasks:
            return
        from arknights_mower.utils.maa_stage_inventory import (
            load_inventory_snapshot,
            maa_fight_drop_targets,
        )

        inventory, _ = load_inventory_snapshot()
        for task_id, entry in list(tasks.items()):
            params, rules = entry
            targets = maa_fight_drop_targets(
                params["stage"],
                rules,
                inventory,
                self.maa_drop_inventory.accumulated(task_id),
            )
            updated = {**params, "drops": targets["drops"]}
            if targets["reached"]:
                updated.update(times=0, medicine=0, stone=0, expiring_medicine=0)
            if updated == params:
                continue
            if self.MAA.set_task_params(task_id, updated):
                tasks[task_id] = (updated, rules)
                if targets["reached"] and params["times"]:
                    logger.info(
                        "%s 库存已达上限，结束该关并继续后续任务",
                        params["stage"],
                        extra={"log_group": "maa-integration"},
                    )
            else:
                logger.warning(
                    "%s 库存停止目标未被 MAA 接受",
                    params["stage"],
                    extra={"log_group": "maa-integration"},
                )

    def report_maa_progress(self):
        """按间隔播报 MAA 进度；未到间隔不产生日志行。"""
        if self.maa_callback is None:
            return
        line = self.maa_callback.heartbeat()
        if line is not None:
            logger.log(line.level, line.text, extra={"log_group": "maa-integration"})

    def update_maa_navigation(self, ota_tasks_path):
        """Download navigation atomically, falling back to an intact local cache."""
        from arknights_mower.utils.update_runtime import read_json, write_json

        try:
            logger.debug(
                "开始更新MAA活动关卡导航……", extra={"log_group": "software-update"}
            )
            ota_tasks_url = (
                "https://api.maa.plus/MaaAssistantArknights/api/resource/tasks.json"
            )
            ota_tasks_path.parent.mkdir(parents=True, exist_ok=True)
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36 Edg/133.0.0.0"
            }
            with requests.get(ota_tasks_url, headers=headers, timeout=60) as response:
                response.raise_for_status()
                res = response.content.decode("utf-8")
            tasks = json.loads(res)
            if (
                not isinstance(tasks, dict)
                or not tasks
                or not all(isinstance(task, dict) for task in tasks.values())
            ):
                raise ValueError("MAA 活动导航必须是非空任务定义对象")
            if getattr(config.conf, "maa_growth_enabled", False):
                from arknights_mower.utils.growth_execution import merge_growth_tasks

                tasks = merge_growth_tasks(tasks)
            write_json(ota_tasks_path, tasks)
            logger.info(
                "MAA 活动关卡导航下载完成，等待资源加载确认",
                extra={"log_group": "software-update"},
            )
            return tasks
        except Exception as e:
            logger.error(
                f"MAA活动关卡导航更新失败：{str(e)}",
                extra={"log_group": "software-update", "archive_screenshots": False},
            )
            save_exception(e)

        cached = read_json(ota_tasks_path, None)
        if (
            isinstance(cached, dict)
            and cached
            and getattr(config.conf, "maa_growth_enabled", False)
        ):
            from arknights_mower.utils.growth_execution import merge_growth_tasks

            guarded = merge_growth_tasks(cached)
            if guarded != cached:
                write_json(ota_tasks_path, guarded)
            return guarded
        return cached if isinstance(cached, dict) and cached else None

    def initialize_maa(self, *, on_task_event=None):
        from arknights_mower.utils.maa_backup import (
            MaaCallError,
            VerifiedAsst,
        )
        from arknights_mower.utils.maa_inventory import MaaDropInventory
        from arknights_mower.utils.update_runtime import read_json

        observation_run = begin_maa_observations(self)

        def callback(msg, details, arg):
            if on_task_event is not None and msg in (10000, 10002, 10004):
                on_task_event(msg, parse_details(details))
            return self.on_maa_callback(
                msg, details, arg, observation_run=observation_run
            )

        self.maa_drop_inventory = MaaDropInventory()
        self.maa_inventory_tasks = {}
        self.maa_daily_tasks = {}
        self.maa_copilot_task = None
        self.maa_paradox_task = None
        self.maa_sss_task = None
        self.maa_blackflow_task = None
        self.maa_event_shop_task = None
        battle_inventory_active.set()

        if os.environ.get("MOWER_ANDROID") == "1":
            from mower_android.maa import Asst

            from arknights_mower.utils.maa_runtime import navigation_cache_path

            self.maa_callback = MaaCallbackLog()
            self.MAA = VerifiedAsst(Asst, config.conf.maa_path, callback)
            self.stages = []
            path = pathlib.Path(resolve_config_path(config.conf.maa_path))
            ota_tasks_path = navigation_cache_path(path, android=True)
            navigation = self.update_maa_navigation(ota_tasks_path)
            if getattr(config.conf, "maa_growth_enabled", False):
                from arknights_mower.utils.growth_execution import merge_growth_tasks

                navigation = merge_growth_tasks(navigation or {})
                from arknights_mower.utils.update_runtime import write_json

                write_json(ota_tasks_path, navigation)
            if navigation is not None:
                from arknights_mower.utils.maa_resource_update import (
                    load_android_maa_navigation,
                )

                if not load_android_maa_navigation(path, navigation):
                    raise MaaCallError("load", detail="Android 活动导航加载失败")
                logger.info(
                    "MAA Android 活动关卡导航加载成功",
                    extra={"log_group": "maa-runtime"},
                )
            if not self.MAA.connect():
                raise RuntimeError("安卓 MAA 引擎未连接")
            return
        from arknights_mower.utils.maa_bridge import CONNECTION, selected_profile
        from arknights_mower.utils.maa_runtime import (
            load_maa_with_navigation,
            maa_adb_command,
        )

        conf = config.conf
        path = pathlib.Path(resolve_config_path(conf.maa_path))
        self.maa_callback = MaaCallbackLog()
        selected = selected_profile(conf, self.device)
        options = {"bridge_device": self.device} if selected is not None else {}
        self.MAA = load_maa_with_navigation(
            path, callback, self.update_maa_navigation, **options
        )
        InstanceOptionType = self.MAA.instance_options

        resource = read_json(path / "resource" / "version.json", {})
        resource_version = (
            resource.get("last_updated", "未知")
            if isinstance(resource, dict)
            else "未知"
        )
        from arknights_mower.utils.maa_storage import storage_root

        logger.info(
            "MAA 资源加载成功 | core=%s | resource=%s | path=%s | incremental_path=%s",
            self.MAA.get_version(),
            resource_version,
            path,
            storage_root(path) / "cache",
            extra={"log_group": "maa-runtime"},
        )
        self.stages = []
        touch_set = self.MAA.set_instance_option(
            InstanceOptionType.touch_type,
            "adb" if selected is not None else conf.maa_touch_option,
        )
        if selected is not None and not touch_set:
            raise RuntimeError("MAA 无法使用 MowerBridge 触控模式。")
        adb_path = getattr(self.device.client, "adb_bin", None) or resolve_config_path(
            conf.maa_adb_path
        )
        for name in ("adblite_enabled", "kill_on_adb_exit"):
            option = getattr(InstanceOptionType, name, None)
            if option is not None:
                self.MAA.set_instance_option(option, "0")
        guard_adb(adb_path, timeout=io_timeout(10))
        connection = (
            CONNECTION
            if selected is not None
            else (
                maa_adb_command(adb_path),
                self.device.client.device_id,
                conf.maa_conn_preset,
            )
        )
        if self.MAA.connect(*connection):
            logger.info("MAA 连接成功", extra={"log_group": "maa-runtime"})
        else:
            logger.info("MAA 连接失败", extra={"log_group": "maa-runtime"})
            raise Exception("MAA 连接失败")

    def maa_stop(self, stop=True):
        stopped = None
        if stop:
            stopped = self.MAA.stop()
            clear_maa_observations(self)
        battle_inventory_active.clear()
        logger.debug(stage_drop, extra={"log_group": "maa-runtime"})
        # 有掉落东西再发
        if stage_drop["details"] and not self.drop_send:
            send_message(
                maa_template.render(stage_drop=stage_drop),
                "MAA 作战掉落汇总",
                body_is_html=True,
            )
            self.drop_send = True
        return stopped

    def release_maa(self):
        return maa_control.release(self)
