"""每个 ADB 客户端只保留一条按需读取焦点的连接。"""

from __future__ import annotations

import re
from enum import StrEnum
from secrets import token_hex
from threading import Lock
from time import monotonic
from typing import TYPE_CHECKING

from arknights_mower.utils.csleep import check_cancelled
from arknights_mower.utils.device.io_budget import device_io_budget, io_timeout
from arknights_mower.utils.log import logger

if TYPE_CHECKING:
    from arknights_mower.utils.device.adb_client.core import Client
    from arknights_mower.utils.device.adb_client.socket import Socket


class FocusQuery(StrEnum):
    WINDOW = "dumpsys window | grep mCurrentFocus"
    APP = "dumpsys window | grep -E 'Display: mDisplayId=|mFocusedApp='"
    # 只取连续六行。调用方仍须确认末行是 FocusRequests，并逐项验证应用和窗口。
    INPUT = "dumpsys input | sed -n '/^  FocusedDisplayId:/ {N;N;N;N;N;p;}'"
    TOP_WINDOW = (
        "dumpsys window | grep -E "
        "'Display: mDisplayId=|mCurrentFocus=|mTopFocusedDisplayId='"
    )
    RESTORE = (
        "dumpsys window | grep -E "
        "'Display: mDisplayId=|mCurrentFocus=|mTopFocusedDisplayId=|mFocusedApp="
        "|mTopFullscreenOpaque(OrDimming)?WindowState='"
    )

    def supports_displays(self, output: bytes) -> bool:
        lines = output.splitlines()
        if self is FocusQuery.WINDOW:
            return bool(lines) and all(
                re.fullmatch(rb"\s*mCurrentFocus=(?:null|Window\{.+\})\s*", line)
                for line in lines
            )
        # 数量相同也可能有错位的记录，须按显示屏逐对核对。
        if not lines or len(lines) % 2:
            return False
        return all(
            re.match(rb"\s*Display: mDisplayId=\d+\b", lines[i])
            and re.fullmatch(
                rb"\s*mFocusedApp=(?:null|ActivityRecord\{\S+ u\d+ \S+ [^}]+\})\s*",
                lines[i + 1],
            )
            for i in range(0, len(lines), 2)
        )


_MAX_REPLY = 64 * 1024
_MARKER = re.compile(rb"^mower-focus:", re.MULTILINE)
_LOG_LIMIT = 512


def focus_excerpt(output: bytes | str) -> str:
    """只转义响应开头，控制字符和截断标记都计入日志长度。"""
    sample = output[:_LOG_LIMIT]
    if isinstance(sample, bytes):
        sample = sample.decode("utf-8", errors="backslashreplace")
    text = repr(sample)
    if len(text) > _LOG_LIMIT or len(output) > _LOG_LIMIT:
        suffix = "…（已截断）"
        return text[: _LOG_LIMIT - len(suffix)] + suffix
    return text


class FocusDiagnostics:
    """每台设备保留最近的焦点摘要和各类查询的异常原因。"""

    def __init__(self):
        self._issues: dict[FocusQuery, str] = {}
        self._last_focus = None

    def result(self, source: str, focus: str) -> str:
        # 仅合并连续相同的日志，每次判断仍使用本次查询的完整结果。
        observation = (source, focus[:160])
        if observation != self._last_focus:
            self._last_focus = observation
            summary = observation[1] or "未确认"
            if not summary.isprintable():
                summary = repr(summary)[:160]
            logger.debug("ADB 焦点查询（%s）：%s", source, summary)
        return focus

    def record(
        self, query: FocusQuery, reason: str | None, output: bytes | str
    ) -> None:
        if reason is None:
            self._issues.pop(query, None)
        elif self._issues.get(query) != reason:
            self._issues[query] = reason
            logger.debug(
                "ADB 焦点异常（%s）：%s，响应=%s",
                query.name,
                reason,
                focus_excerpt(output),
            )

    def decode(self, query: FocusQuery, output: bytes) -> str:
        try:
            return output.decode("utf-8")
        except UnicodeDecodeError:
            self.record(query, "无法解码 UTF-8", output)
            raise


def _read_focus(stream: Socket) -> bytes:
    tag = token_hex(16).encode("ascii") + b"\n"
    stream.sendall(tag)
    reply = bytearray()
    while len(reply) < _MAX_REPLY:
        chunk = stream.recv(min(4096, _MAX_REPLY - len(reply)))
        if not chunk:
            raise ConnectionError("ADB 焦点响应中断")
        reply.extend(chunk)
        # 窗口标题也可能含有标记文本。只认行首，并拒绝旧标记后拼接的新响应。
        if reply.endswith(b"\n") and (marker := _MARKER.search(reply)):
            if reply[marker.end() :] != tag:
                raise ConnectionError("ADB 焦点响应标记不匹配")
            return bytes(memoryview(reply)[: marker.start()])
    raise ConnectionError("ADB 焦点响应超过字节上限")


class FocusStream:
    def __init__(self):
        self._lock = Lock()
        self._stream: Socket | None = None
        self._binding = None
        self._disabled = False
        self._displays = False

    def close(self):
        stream, self._stream = self._stream, None
        if stream is not None:
            stream.close()

    def run(self, client: Client, query: FocusQuery) -> bytes:
        deadline = monotonic() + 10
        target = (client.device_id, client.adb_bin)

        def remaining():
            check_cancelled()
            client._check_open()
            if client._focus is not self or target != (
                client.device_id,
                client.adb_bin,
            ):
                raise ConnectionError("ADB 焦点查询期间设备连接已更换")
            seconds = deadline - monotonic()
            if seconds <= 0:
                raise TimeoutError("ADB 焦点查询超时")
            return seconds

        with device_io_budget(remaining):
            # 并发观察各自取新值，不能交错读取同一条流。
            if self._lock.acquire(blocking=False):
                try:
                    result = self._query(client, query, target)
                    if result is not None:
                        return result
                finally:
                    self._lock.release()
            io_timeout(10)
            return client._run_once(query.value)

    def _query(self, client: Client, query: FocusQuery, target) -> bytes | None:
        binding = (target, query)
        if self._binding != binding:
            self.close()
            self._binding = binding
            self._disabled = False
            self._displays = query is not FocusQuery.INPUT
        if self._disabled:
            return None
        try:
            stream = self._stream
            if stream is None:
                command = query.value
                if self._displays:
                    command = command.replace(
                        "dumpsys window ", "dumpsys window displays "
                    )
                logger.debug("建立 ADB 焦点查询连接（%s）", query.name)
                # 设备端只读请求标记。没有请求时阻塞在 read，关闭连接即退出。
                stream = client.stream(
                    f'exec:while read -r tag; do {command}; echo "mower-focus:$tag"; done'
                )
                self._stream = stream
            output = _read_focus(stream)
        except (ConnectionError, TimeoutError) as exc:
            self.close()
            io_timeout(10)
            self._disabled = True
            logger.debug("改用单次 ADB 焦点查询：%s", focus_excerpt(str(exc)))
            return None
        except BaseException:
            self.close()
            raise
        if self._displays and not query.supports_displays(output):
            # 旧系统的 displays 子命令可能不提供焦点。后续请求复用完整查询。
            self.close()
            self._displays = False
            logger.debug(
                "显示屏焦点字段缺失或格式异常，改用完整窗口查询（%s），响应=%s",
                query.name,
                focus_excerpt(output),
            )
            return None
        return output
