"""Read recent Android process exits without logging the raw system dump."""

import re
import time
from datetime import datetime

from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.device.io_budget import (
    budget_sleep,
    device_io_budget,
    io_timeout,
)
from arknights_mower.utils.log import logger

# Android ApplicationExitInfo 的退出原因，保留数值以便核对其他版本。
_REASONS = {
    0: "原因未知",
    1: "进程自行退出",
    2: "收到信号",
    3: "内存不足",
    4: "应用异常崩溃",
    5: "原生崩溃",
    6: "应用无响应",
    7: "初始化失败",
    8: "权限变更",
    9: "资源占用过高",
    10: "用户请求停止",
    11: "所属 Android 用户已停止",
    12: "依赖进程退出",
    13: "其他系统原因",
}


def _recent_exit(data: bytes, package: str, elapsed: float):
    # 以设备时钟为准。仅采用主用户在上次游戏前台确认后产生的主进程记录。
    clock, _, dump = data.decode("utf-8", "replace").partition("\n")
    stamp_format = "%Y-%m-%d %H:%M:%S.%f"
    now = datetime.strptime(clock.strip(), stamp_format)
    latest = None
    for block in re.split(r"(?m)^[ \t]*ApplicationExitInfo #\d+:", dump)[1:]:
        # Android 12 每行一个字段，后续版本可能在同一行列出多个字段。
        header = block.partition("description=")[0]
        fields = dict(re.findall(r"(?<!\S)(user|process|reason)=(\S+)", header))
        if fields.get("process") != package or fields.get("user") != "0":
            continue
        reason = fields.get("reason", "")
        timestamp = re.search(
            r"(?<!\S)timestamp=(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3})\b", header
        )
        if not timestamp or not re.fullmatch(r"[0-9]{1,3}", reason):
            continue
        try:
            stamp = datetime.strptime(timestamp[1], stamp_format)
        except ValueError:
            continue
        if 0 <= (now - stamp).total_seconds() <= min(elapsed, 120):
            if latest is None or stamp > latest[0]:
                latest = stamp, int(reason)
    return latest


def report_game_exit(client, package: str, last_focus: float) -> None:
    """主进程消失时至多读取一次退出历史。查询失败不触发设备恢复。"""
    if not re.fullmatch(r"[a-zA-Z0-9_.]+", package) or io_timeout(1) < 1:
        return
    deadline = time.monotonic() + 1

    def remaining():
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError
        return left

    budget_sleep(0)
    try:
        # Client.run 会记录短响应。系统输出可能含路径和应用提供的描述。
        with device_io_budget(remaining), client.session() as session:
            elapsed = time.monotonic() - last_focus
            data = session.exec(
                f"date '+%Y-%m-%d %H:%M:%S.%3N'; dumpsys activity exit-info {package} | head -c 32768"
            )
        record = _recent_exit(data, package, elapsed)
    except MowerExit:
        raise
    except Exception:
        record = None
    budget_sleep(0)
    if record is None:
        logger.debug("未找到游戏主进程，未取得对应的 Android 退出记录")
        return
    stamp, reason = record
    logger.info(
        "未找到游戏主进程，Android 最近的退出记录为 %s，原因：%s（%d）",
        stamp.isoformat(sep=" ", timespec="milliseconds"),
        _REASONS.get(reason, "其他退出原因"),
        reason,
    )
