"""截图的内存预览、后台存储和独立过期清理。

识别端提交内存帧，不等待编码或磁盘。预览编码只保留一个待处理槽位，
历史队列同时限制原始帧及编码后 JPEG 的数量与字节数。
"""

import heapq
import json
import logging
import math
import os
import secrets
import shutil
import stat
import time
from collections import Counter, deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from threading import TIMEOUT_MAX, Condition, Event, Lock, Thread
from typing import Callable, Literal, NamedTuple

import numpy as np

from arknights_mower.utils.log_retention import RUNTIME_LOG_RETENTION_HOURS
from arknights_mower.utils.screenshot_cleanup import (
    HOUR_FOLDER,
    IMPORTANT_FOLDERS,
    ScreenshotCleanup,
    screenshot_timestamp,
)

_ERROR_WINDOW_NS = 5 * 60 * 10**9
_MAX_ARCHIVE_WAIT_NS = int(TIMEOUT_MAX) * 10**9
_RECENT_FRAME_LIMIT = 16
_RECENT_BYTE_LIMIT = 32 * 1024**2
_LOG_RETENTION_NS = RUNTIME_LOG_RETENTION_HOURS * 3600 * 10**9
MAX_ARCHIVE_BYTES = 512 * 1024**2
ARCHIVE_METADATA_RESERVE = 128 * 1024
MAX_ARCHIVE_LOG_BYTES = 8 * 1024**2
# 报错归档已满时限频：这条 WARNING 仍要提醒用户，但每 10 分钟至多一条。
ARCHIVE_LIMIT_WARNING_INTERVAL = 600
_STATUS_FIELDS = (
    "pending_count",
    "pending_bytes",
    "saved",
    "failed",
    "dropped",
    "cleanup_failed",
    "preview_replaced",
    "preview_failed",
    "archive_dropped",
    "archive_buffer_dropped",
)


@dataclass(eq=False)
class Screenshot:
    filename: str
    data: bytes | np.ndarray
    captured_ns: int
    queued_at: float
    preview: bool
    important: bool
    capture_owner: object | None = field(default=None, repr=False)
    configuration_ref: object | None = field(default=None, repr=False)
    capture_started_at: float | None = field(default=None, repr=False)
    capture_wall_ns: int | None = field(default=None, repr=False)
    _encoding: bool = field(default=False, init=False, repr=False)
    _encode_error: str | None = field(default=None, init=False, repr=False)
    _pending_bytes: int | None = field(default=None, init=False, repr=False)

    @property
    def size(self):
        return self.data.nbytes if isinstance(self.data, np.ndarray) else len(self.data)


def _newer_than(published: Screenshot | None, frame: Screenshot) -> bool:
    """Preview capture time only moves forward, so backlog cannot age the slot."""
    return published is None or published.captured_ns < frame.captured_ns


def _finite_number(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("报错归档清单含非有限数值")
    return value


def read_archive_event(path: Path, *, limit=-1):
    """逐条验证清单，避免非有限数值使浏览器无法解析整份列表。"""
    with path.open(encoding="utf-8") as source:
        try:
            event = json.loads(
                source.read(limit),
                parse_float=_finite_number,
                parse_constant=_finite_number,
            )
        except RecursionError as exc:
            raise ValueError("报错归档清单嵌套过深") from exc
    if not isinstance(event, dict):
        raise ValueError("报错归档清单应为对象")
    return event


def _encode_archive_event(event) -> bytes:
    # 先生成 JSON，再仅将 UTF-8 无法编码的孤立代理字符写成 \uXXXX。
    # 预估、首次写入和更新都保留正常文本的原始字节，读回时也能还原报错内容。
    return json.dumps(event, ensure_ascii=False).encode(
        "utf-8", errors="backslashreplace"
    )


def _archive_time(value):
    if isinstance(value, bool):
        raise ValueError("报错归档时间无效")
    return int(value)


def archive_event_times(event):
    """兼容旧清单中的数字字符串。"""
    first = _archive_time(event["time_ns"])
    return first, _archive_time(event.get("last_error_ns", first))


class _ErrorWindow(NamedTuple):
    start: int
    end: int
    archive_id: str
    # 写图线程可能先于归档线程到达，首份清单落盘后释放其内容。
    pending: dict | None = None


def _first_event(timestamp, message):
    return {
        "time_ns": timestamp,
        "message": message,
        "byte_limit": MAX_ARCHIVE_BYTES,
        "error_count": 1,
        "last_error_ns": timestamp,
    }


def _same_image(path: Path, data: bytes) -> bool:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size != len(data):
        return False
    # Compare in blocks so a duplicate never needs a second full JPEG in memory.
    block = 64 * 1024
    with path.open("rb") as source, memoryview(data) as image:
        for offset in range(0, len(data), block):
            if source.read(block) != image[offset : offset + block]:
                return False
        return not source.read(1)


class ScreenshotStore:
    def __init__(
        self,
        folder: Path,
        retention_hours: Callable[[], float],
        logger: logging.Logger | None = None,
        cleanup_interval: float = 3600,
        *,
        max_pending_count: int = 128,
        max_pending_bytes: int = 64 * 1024**2,
        max_recent_count: int = _RECENT_FRAME_LIMIT,
        max_recent_bytes: int = _RECENT_BYTE_LIMIT,
        encoder: Callable | None = None,
        writer: Callable | None = None,
        clock: Callable[[], float] | None = None,
        wall_time_ns: Callable[[], int] | None = None,
        cleanup_batch_size: int = 100,
        archive_limit_mb: Callable[[], float] | None = None,
    ):
        if (
            min(
                max_pending_count, max_pending_bytes, max_recent_count, max_recent_bytes
            )
            <= 0
        ):
            raise ValueError("截图数量和字节数上限必须大于 0")
        if cleanup_interval <= 0:
            raise ValueError("截图清理间隔必须大于 0")
        self.folder = Path(folder)
        self.retention_hours = retention_hours
        if logger is None:
            from arknights_mower.utils.log import logger

        self.logger = logger
        self.cleanup_interval = cleanup_interval
        self.max_pending_count = max_pending_count
        self.max_pending_bytes = max_pending_bytes
        self.max_recent_count = max_recent_count
        self.max_recent_bytes = max_recent_bytes
        self.archive_limit_mb = archive_limit_mb or (lambda: 5120)
        self._archive_bytes: int | None = None
        self._last_archive_limit_log = float("-inf")
        self._recent_frames: deque[Screenshot] = deque()
        self._recent_bytes = 0
        # 任务出队或取得窗口快照后仍可能等待归档锁。最后一个写入者退出时释放删除标记。
        self._archive_writers: Counter[str] = Counter()
        self._deleted_archives: set[str] = set()
        self._encoder = encoder
        self._encoding_workers = None
        if encoder is None:
            from arknights_mower.utils.screenshot_encoding import ScreenshotEncoding

            self._encoding_workers = ScreenshotEncoding()
        self._write_frame = writer
        self._clock = clock or (lambda: time.monotonic())
        self._wall_time_ns = wall_time_ns or (lambda: time.time_ns())
        self._cleanup = ScreenshotCleanup(
            self.folder,
            retention_hours,
            time_ns=self._wall_time_ns,
            batch_size=cleanup_batch_size,
        )
        self._cleanup_scanned = 0
        self._cleanup_deleted = 0
        self._cleanup_batches = 0
        self._cleanup_complete = True
        self._active: Screenshot | None = None
        self._capture_ms = 0.0
        self._encode_ms = 0.0
        self._preview_encode_ms = 0.0
        self._encode_failed = 0
        self._preview_failed = 0
        self._latest_persisted_at: float | None = None
        self._preview_pending: Screenshot | None = None
        self._preview_active: Screenshot | None = None
        self._preview_replaced = 0
        self._shutdown_dropped = 0
        self._shutdown_preview_dropped = 0
        self._shutdown_archive_dropped = 0
        self._archive_dropped = 0
        self._queue: deque[Screenshot] = deque()
        self._lock = Lock()
        self._ready = Condition(self._lock)
        self._cleanup_lock = Lock()
        self._archive_lock = Lock()
        self._stop = Event()
        self._flush_deadline: float | None = None
        self._threads: list[Thread] = []
        self._latest: Screenshot | None = None
        self._last_saved = ""
        self._last_saved_size = None
        self._history_written_bytes = 0
        self._history_linked_bytes = 0
        self._last_timestamp = 0
        self._pending_count = 0
        self._pending_bytes = 0
        self._saved = 0
        self._failed = 0
        self._dropped = 0
        self._dropped_bytes = 0
        self._dropped_important = 0
        self._reported_dropped = 0
        self._last_drop_log = float("-inf")
        self._write_ms = 0.0
        self._queue_wait_ms = 0.0
        self._cleanup_ms = 0.0
        self._cleanup_failed = 0
        self._last_error_log = float("-inf")
        self._last_reported_state = (0,) * len(_STATUS_FIELDS)
        self._error_windows: list[_ErrorWindow] = []
        self._archive_queue: deque[
            tuple[int, int, str, str, int, deque[Screenshot]]
        ] = deque()
        self._archive_buffer_bytes = 0
        self._archive_buffer_dropped = 0
        self._log_archive_queue: list[tuple[int, str]] = []

    def start(self):
        with self._lock:
            if self._threads or self._stop.is_set():
                return
            self._recover_error_windows()
            for name, target in (
                ("screenshot-preview", self._preview_encoder),
                ("screenshot-writer", self._writer),
                ("screenshot-cleaner", self._cleaner),
                ("screenshot-archiver", self._archiver),
            ):
                thread = Thread(name=name, target=target, daemon=True)
                self._threads.append(thread)
                thread.start()

    def _recover_error_windows(self):
        """重启后继续归档尚未结束的报错窗口。调用时持有 _lock。"""
        root = self.folder / "errors"
        if not root.exists():
            return
        now = self._wall_time_ns()
        with os.scandir(root) as entries:
            for entry in entries:
                if self._stop.is_set():
                    return
                if not entry.is_dir(follow_symlinks=False) or not entry.name.isdigit():
                    continue
                folder = Path(entry.path)
                try:
                    # 4096 字符的报错消息在 JSON 中每个字符最多占 6 个字符。
                    event = read_archive_event(folder / "event.json", limit=32 * 1024)
                    timestamp, last_error = archive_event_times(event)
                except (OSError, ValueError, KeyError, TypeError, OverflowError):
                    continue
                if last_error < now - _LOG_RETENTION_NS:
                    continue
                if last_error + 2 * _ERROR_WINDOW_NS >= now:
                    self._error_windows.append(
                        _ErrorWindow(
                            timestamp - _ERROR_WINDOW_NS,
                            last_error + _ERROR_WINDOW_NS,
                            folder.name,
                        )
                    )
                    self._archive_queue.append(
                        (
                            timestamp - _ERROR_WINDOW_NS,
                            last_error,
                            folder.name,
                            event.get("message", "运行出错"),
                            0,
                            deque(),
                        )
                    )
                if not (folder / "logs.json").exists():
                    heapq.heappush(
                        self._log_archive_queue,
                        (
                            max(now, last_error + _ERROR_WINDOW_NS + 5 * 10**9),
                            folder.name,
                        ),
                    )

    def close(self, timeout=5):
        """Drain history until the deadline, then discard waiting work.

        Owned encoding children stop within the flush budget. An OS write
        may still leave a daemon worker until that call returns.
        A subsequent close can join it, but never reopens admission.
        """
        # Shutdown uses real time even when metric clocks are frozen in tests.
        deadline = time.monotonic() + max(0, timeout)
        reap_budget = min(0.2, max(0, timeout) / 2)
        with self._ready:
            if not self._stop.is_set():
                self._flush_deadline = deadline - reap_budget
                self._stop.set()
                self._shutdown_preview_dropped += int(self._preview_pending is not None)
                self._preview_pending = None
                # 唤醒空闲写盘线程；不向已满队列插入退出标记。
                self._ready.notify_all()
        for thread in self._threads:
            thread.join(max(0, deadline - reap_budget - time.monotonic()))
        if self._encoding_workers is not None:
            try:
                self._encoding_workers.close(deadline=deadline)
            except Exception as exc:
                self._report_error("截图编码进程关闭失败", exc)
        for thread in self._threads:
            thread.join(max(0, deadline - time.monotonic()))
        # A manual cleanup may still be in an OS call. Do not wait on its lock.
        if self._cleanup_lock.acquire(blocking=False):
            try:
                self._cleanup.close()
            finally:
                self._cleanup_lock.release()
        with self._lock:
            self._flush_deadline = min(self._flush_deadline, time.monotonic())
            self._recent_frames.clear()
            self._recent_bytes = 0
            self._shutdown_archive_dropped += len(self._archive_queue) + len(
                self._log_archive_queue
            )
            for task in self._archive_queue:
                self._release_archive_buffer_locked(task[5])
            self._archive_queue.clear()
            self._log_archive_queue.clear()
            self._error_windows.clear()
            self._shutdown_dropped += len(self._queue)
            for frame in self._queue:
                self._release_pending(frame)
            self._queue.clear()
            self._ready.notify_all()
            remaining = [thread.name for thread in self._threads if thread.is_alive()]
        remaining_encoding = (
            self._encoding_workers.remaining_workers()
            if self._encoding_workers is not None
            else []
        )
        result = {
            "remaining_threads": remaining,
            "remaining_encoding_workers": remaining_encoding,
            **self.stats(),
        }
        if (
            remaining
            or remaining_encoding
            or result["shutdown_dropped"]
            or result["shutdown_archive_dropped"]
        ):
            self.logger.warning("截图关闭状态 %s", result)
        return result

    def _flush_expired(self):
        return (
            self._flush_deadline is not None
            and time.monotonic() >= self._flush_deadline
        )

    def submit(self, img, sub_folder=None) -> str:
        # cv2.imencode 返回可变 ndarray；只复制编码数据，不复制识别用的整帧。
        size = img.nbytes if isinstance(img, np.ndarray) else len(img)
        if size > 1920 * 1080 * 4:
            raise ValueError("JPEG 截图超过单帧上限")
        return self._submit(bytes(img), sub_folder)

    def submit_frame(
        self,
        img,
        sub_folder=None,
        *,
        capture_ms=None,
        capture_owner=None,
        configuration_ref=None,
        capture_started_at=None,
        capture_wall_ns=None,
    ) -> str:
        """Copy a bounded RGB/gray snapshot; never run encoding or disk I/O here."""
        if (
            not isinstance(img, np.ndarray)
            or img.dtype != np.uint8
            or img.ndim not in (2, 3)
            or (img.ndim == 3 and img.shape[2] != 3)
            or not 0 < img.nbytes <= 1920 * 1080 * 3
        ):
            raise ValueError("截图必须是最多 1920×1080 像素的 uint8 RGB 或灰度帧")
        return self._submit(
            img,
            sub_folder,
            capture_ms=capture_ms,
            capture_owner=capture_owner,
            configuration_ref=configuration_ref,
            capture_started_at=capture_started_at,
            capture_wall_ns=capture_wall_ns,
        )

    def _submit(
        self,
        data,
        sub_folder,
        *,
        capture_ms=None,
        capture_owner=None,
        configuration_ref=None,
        capture_started_at=None,
        capture_wall_ns=None,
    ):
        if sub_folder and (
            Path(sub_folder).name != sub_folder
            or sub_folder in {".", ".."}
            or "\\" in sub_folder
        ):
            raise ValueError("截图子目录必须是单个目录名")
        with self._lock:
            if self._stop.is_set():
                raise RuntimeError("截图存储已关闭")
            if isinstance(data, np.ndarray):
                # Copy under the admission lock so concurrent producers cannot
                # allocate an unbounded number of pending snapshots.
                data = data.copy()
                data.flags.writeable = False
            if capture_ms is not None:
                self._capture_ms = capture_ms
            captured_ns = max(self._wall_time_ns(), self._last_timestamp + 1)
            self._last_timestamp = captured_ns
            folder = sub_folder or datetime.fromtimestamp(captured_ns / 10**9).strftime(
                "%Y%m%d-%H"
            )
            filename = f"{folder}/{captured_ns}.jpg"
            frame = Screenshot(
                filename,
                data,
                captured_ns,
                self._clock(),
                not sub_folder,
                sub_folder in IMPORTANT_FOLDERS,
                capture_owner,
                configuration_ref,
                capture_started_at,
                capture_wall_ns,
            )
            if frame.preview:
                if isinstance(data, bytes):
                    if _newer_than(self._latest, frame):
                        self._latest = frame
                    if self._preview_pending is not None:
                        self._preview_replaced += 1
                        self._preview_pending = None
                else:
                    if self._preview_pending is not None:
                        self._preview_replaced += 1
                    self._preview_pending = frame
                    self._ready.notify_all()
            save_history = self.retention_hours() > 0
            if save_history:
                self._recent_frames.clear()
                self._recent_bytes = 0
            elif isinstance(data, bytes):
                self._remember_frame(frame)
            # Raw snapshots share the bounded writer queue even when their
            # destination is only the encoded pre-error memory cache.
            persist = (
                save_history
                or sub_folder == "mastery"
                or isinstance(data, np.ndarray)
                or self._in_error_window(captured_ns)
            )
            if persist and self._make_room(frame):
                self._pending_count += 1
                self._pending_bytes += frame.size
                frame._pending_bytes = frame.size
                self._queue.append(frame)
                self._ready.notify_all()
        self._report_dropped()
        return filename

    def _remember_frame(self, frame):
        """Retain encoded frames in capture order. The caller holds _lock."""
        if self._flush_expired():
            return
        frames = [
            recent
            for recent in self._recent_frames
            if recent.captured_ns != frame.captured_ns
        ]
        frames.append(frame)
        self._recent_frames = deque(sorted(frames, key=lambda item: item.captured_ns))
        self._recent_bytes = sum(recent.size for recent in self._recent_frames)
        while self._recent_frames and (
            self._last_timestamp - self._recent_frames[0].captured_ns > _ERROR_WINDOW_NS
            or len(self._recent_frames) > self.max_recent_count
            or self._recent_bytes > self.max_recent_bytes
        ):
            self._recent_bytes -= self._recent_frames.popleft().size

    def _preview_encoder(self):
        while True:
            with self._ready:
                self._ready.wait_for(
                    lambda: self._preview_pending is not None or self._stop.is_set()
                )
                if self._stop.is_set():
                    self._preview_pending = None
                    return
                frame = self._preview_active = self._preview_pending
                self._preview_pending = None
            try:
                self._encode(frame, preview=True)
            except Exception as exc:
                with self._lock:
                    self._preview_failed += 1
                self._report_error("截图预览编码失败", exc)
            finally:
                with self._lock:
                    self._preview_active = None
                del frame

    def _encode(self, frame, *, preview=False):
        with self._ready:
            while frame._encoding:
                # The owner publishes this frame. Preview stays available for
                # a newer slot instead of waiting for another worker's encoder.
                if preview or self._flush_expired():
                    return None
                remaining = (
                    None
                    if self._flush_deadline is None
                    else max(0, self._flush_deadline - time.monotonic())
                )
                self._ready.wait(timeout=remaining)
            if frame._encode_error is not None:
                raise RuntimeError(frame._encode_error)
            if isinstance(frame.data, bytes):
                return frame
            if self._flush_expired():
                return None
            frame._encoding = True
            raw = frame.data
        started = self._clock()
        data = b""
        error = None
        try:
            if self._encoding_workers is None:
                data = bytes(self._encoder(raw))
            else:
                data = self._encoding_workers.encode(
                    raw,
                    preview=preview,
                    deadline=self._flush_deadline,
                )
            if not data or len(data) > 1920 * 1080 * 4:
                raise ValueError("JPEG 编码结果为空或超过单帧上限")
        except Exception as exc:
            # Retaining the exception would also retain the encoder's RGB
            # argument through its traceback, including in asynchronous logs.
            error = str(exc)
            data = b""
        finally:
            del raw
        with self._ready:
            if frame._pending_bytes is not None:
                if self._flush_expired():
                    if frame is not self._active:
                        self._queue.remove(frame)
                    self._release_pending(frame)
                    self._shutdown_dropped += 1
                elif not self._make_room(frame, size=len(data)):
                    if frame is not self._active:
                        self._queue.remove(frame)
                    self._release_pending(frame)
                else:
                    self._pending_bytes += len(data) - frame._pending_bytes
                    frame._pending_bytes = len(data)
            frame.data = data
            frame._encode_error = error
            frame._encoding = False
            elapsed = (self._clock() - started) * 1000
            if preview:
                self._preview_encode_ms = elapsed
            else:
                self._encode_ms = elapsed
            if error is not None:
                self._encode_failed += 1
            elif (
                frame.preview
                and not self._stop.is_set()
                and _newer_than(self._latest, frame)
            ):
                self._latest = frame
            self._ready.notify_all()
        # Raise outside the encoder's except block so the new exception has no
        # __context__ pointing back to the released RGB array.
        if error is not None:
            raise RuntimeError(error)
        return frame

    def _release_pending(self, frame):
        """Release an admitted history charge once. The caller holds _lock."""
        if frame._pending_bytes is not None:
            self._pending_count -= 1
            self._pending_bytes -= frame._pending_bytes
            frame._pending_bytes = None

    def _record_drop(self, frame: Screenshot, *, size=None):
        self._dropped += 1
        self._dropped_bytes += frame.size if size is None else size
        self._dropped_important += int(frame.important)

    def _make_room(self, frame: Screenshot, *, size=None) -> bool:
        # 调用时持有 _lock，容量同时计入等待中和正在写入的截图。
        incoming_size = frame.size if size is None else size
        count = self._pending_count + int(frame._pending_bytes is None)
        size = self._pending_bytes + incoming_size - (frame._pending_bytes or 0)

        def fits():
            return count <= self.max_pending_count and size <= self.max_pending_bytes

        if fits():
            return True
        evicted = []
        if incoming_size <= self.max_pending_bytes:
            for waiting in self._queue:
                if (
                    waiting is frame
                    or waiting.important
                    or any(
                        window.start <= waiting.captured_ns <= window.end
                        for window in self._error_windows
                    )
                ):
                    continue
                evicted.append(waiting)
                count -= 1
                size -= waiting.size
                if fits():
                    break
        if not fits():
            # 已在写入的图、关键截图不能淘汰；保持原队列，跳过新图。
            self._record_drop(frame, size=incoming_size)
            return False
        for waiting in evicted:
            self._queue.remove(waiting)
            self._release_pending(waiting)
            self._record_drop(waiting)
        return True

    def _report_dropped(self):
        now = time.monotonic()
        with self._lock:
            if (
                self._dropped == self._reported_dropped
                or now - self._last_drop_log < 30
            ):
                return
            self._reported_dropped = self._dropped
            self._last_drop_log = now
            dropped = self._dropped
            important = self._dropped_important
        self.logger.warning(
            "截图待写容量不足，累计跳过 %s 张（关键截图 %s 张），内存预览继续更新",
            dropped,
            important,
        )

    def latest(self) -> Screenshot | None:
        with self._lock:
            return self._latest

    @staticmethod
    def _buffered_bytes(buffered) -> int:
        """归档任务缓冲引用的字节数；同一帧按任务分别计入。"""
        return sum(frame.size for frame in buffered)

    def _retain_archive_buffer_locked(self, buffered) -> None:
        """预留归档任务的画面引用；调用方必须持有 _ready。

        预算以任务引用为单位：同一帧被多个任务保留时按任务分别计入。
        预留会让总数超过 max_recent_bytes 时省略本任务的缓存画面，并按被
        省略的引用数累加 archive_buffer_dropped。
        """
        reserved = self._buffered_bytes(buffered)
        if self._archive_buffer_bytes + reserved > self.max_recent_bytes:
            self._archive_buffer_dropped += len(buffered)
            buffered.clear()
            return
        self._archive_buffer_bytes += reserved

    def _release_archive_buffer_locked(self, buffered, reserved=None) -> None:
        """释放一个归档任务预留的画面引用；调用方必须持有 _ready。

        释放会清空该任务的缓冲，因此重复释放不再扣减，计数也不会变成负数。
        归档线程逐帧消费后缓冲已空，此时传入消费前记录的 reserved 预量。
        """
        if reserved is None:
            reserved = self._buffered_bytes(buffered)
        buffered.clear()
        if reserved:
            self._archive_buffer_bytes -= reserved
            if self._archive_buffer_bytes < 0:
                self._archive_buffer_bytes = 0

    def _assert_archive_buffer_locked(self) -> None:
        """核对预算计数与排队任务引用一致且非负；调用方必须持有 _ready。

        归档线程已取出的任务仍计入预算但不在 _archive_queue 中，因此本检查
        只在该线程没有在途任务时成立，供聚焦测试和诊断使用。
        """
        reserved = sum(self._buffered_bytes(task[5]) for task in self._archive_queue)
        assert self._archive_buffer_bytes >= 0, self._archive_buffer_bytes
        assert self._archive_buffer_bytes == reserved, (
            self._archive_buffer_bytes,
            reserved,
        )

    def _in_error_window(self, captured_ns: int) -> bool:
        """调用时持有 _lock。关闭通常保存时只入队必要画面。"""
        return any(
            int(window.archive_id) <= captured_ns <= window.end
            for window in self._error_windows
        )

    def mark_error(self, timestamp_ns: int, message: str) -> str:
        """同一截图窗口内的错误合并归档，并延长至末次报错后五分钟。"""
        with self._ready:
            if self._stop.is_set():
                return str(timestamp_ns)
            self._error_windows = [
                window
                for window in self._error_windows
                if window.end >= timestamp_ns - _ERROR_WINDOW_NS
            ]
            existing = next(
                (
                    window
                    for window in reversed(self._error_windows)
                    if int(window.archive_id) <= timestamp_ns
                    and window.end >= timestamp_ns - _ERROR_WINDOW_NS
                    and window.archive_id not in self._deleted_archives
                ),
                None,
            )
            window_end = timestamp_ns + _ERROR_WINDOW_NS
            message = message[:4096]
            if existing is None:
                archive_id = str(timestamp_ns)
                scan_start = timestamp_ns - _ERROR_WINDOW_NS
                if (
                    archive_id in self._deleted_archives
                    or max(
                        len(self._error_windows),
                        len(self._archive_queue),
                        len(self._log_archive_queue),
                    )
                    >= self.max_pending_count
                ):
                    self._archive_dropped += 1
                    return archive_id
                self._error_windows.append(
                    _ErrorWindow(
                        scan_start,
                        window_end,
                        archive_id,
                        _first_event(timestamp_ns, message),
                    )
                )
            else:
                archive_id = existing.archive_id
                if len(self._archive_queue) >= self.max_pending_count:
                    self._archive_dropped += 1
                    return archive_id
                scan_start = max(existing.end + 1, timestamp_ns - _ERROR_WINDOW_NS)
                # 迟到的报错不能让同一归档的日志快照提前落盘。
                window_end = max(existing.end, window_end)
                self._error_windows.remove(existing)
                self._error_windows.append(existing._replace(end=window_end))
                self._log_archive_queue = [
                    item for item in self._log_archive_queue if item[1] != archive_id
                ]
                heapq.heapify(self._log_archive_queue)
            buffered = deque()
            if self.retention_hours() <= 0:
                before = [
                    frame
                    for frame in self._recent_frames
                    if scan_start <= frame.captured_ns <= timestamp_ns
                ]
                after = [
                    frame
                    for frame in self._recent_frames
                    if timestamp_ns
                    < frame.captured_ns
                    <= timestamp_ns + _ERROR_WINDOW_NS
                ]
                buffered = deque((*before, *after))
            # 已接收的归档画面保留至处理结束；容量不足时仅省略新任务的
            # 缓存画面，错误记录和后续截图仍沿用原有归档流程。
            self._retain_archive_buffer_locked(buffered)
            self._archive_queue.append(
                (scan_start, timestamp_ns, archive_id, message, 1, buffered)
            )
            heapq.heappush(
                self._log_archive_queue,
                (window_end + 5 * 10**9, archive_id),
            )
            self._ready.notify_all()
        return archive_id

    def delete_error_archive(self, archive_id: str) -> bool:
        """删除单条报错归档，并阻止进行中的后台写入重建它。"""
        with self._archive_lock:
            return self._delete_error_archive_locked(archive_id)

    def _delete_error_archive_locked(
        self, archive_id: str, *, require_manifest: bool = True
    ) -> bool:
        destination = self.folder / "errors" / archive_id
        if not destination.is_dir() or (
            require_manifest and not (destination / "event.json").is_file()
        ):
            return False
        size = self._archive_size(destination) if self._archive_bytes is not None else 0
        try:
            shutil.rmtree(destination)
            if self._archive_bytes is not None:
                self._archive_bytes = max(0, self._archive_bytes - size)
        except OSError:
            # 删除可能已经完成一部分，下次检查重新核算。
            self._archive_bytes = None
            raise
        finally:
            with self._ready:
                if self._archive_writers[archive_id]:
                    self._deleted_archives.add(archive_id)
                self._error_windows = [
                    window
                    for window in self._error_windows
                    if window.archive_id != archive_id
                ]
                retained = deque()
                for item in self._archive_queue:
                    if item[2] == archive_id:
                        self._release_archive_buffer_locked(item[5])
                    else:
                        retained.append(item)
                self._archive_queue = retained
                self._log_archive_queue = [
                    item for item in self._log_archive_queue if item[1] != archive_id
                ]
                heapq.heapify(self._log_archive_queue)
                self._ready.notify_all()
        return True

    def _finish_archive_write_locked(self, archive_id: str) -> None:
        self._archive_writers[archive_id] -= 1
        if not self._archive_writers[archive_id]:
            del self._archive_writers[archive_id]
            self._deleted_archives.discard(archive_id)

    @staticmethod
    def _archive_size(folder: Path) -> int:
        try:
            with os.scandir(folder) as entries:
                size = 0
                for entry in entries:
                    try:
                        if entry.is_file(follow_symlinks=False):
                            size += entry.stat(follow_symlinks=False).st_size
                    except FileNotFoundError:
                        # 单个文件在枚举后被移除，其余文件仍占用空间。
                        continue
                return size
        except FileNotFoundError:
            return 0

    def _archive_candidates_locked(self):
        root = self.folder / "errors"
        if not root.exists():
            return []
        candidates = []
        with os.scandir(root) as entries:
            for entry in entries:
                if (
                    not entry.is_dir(follow_symlinks=False)
                    or not entry.name.isascii()
                    or not entry.name.isdigit()
                ):
                    continue
                try:
                    event = read_archive_event(Path(entry.path) / "event.json")
                    last_error = _archive_time(event.get("last_error_ns", entry.name))
                except (OSError, ValueError, TypeError, AttributeError, OverflowError):
                    last_error = int(entry.name)
                candidates.append((last_error, int(entry.name), entry.name))
        return sorted(candidates)

    def _refresh_archive_usage_locked(self):
        self._archive_bytes = None
        candidates = self._archive_candidates_locked()
        self._archive_bytes = sum(
            self._archive_size(self.folder / "errors" / archive_id)
            for _, _, archive_id in candidates
        )
        return candidates

    def _pending_event_locked(self, archive_id):
        # 窗口的增删由 _lock 保护；只有持有 _archive_lock 的写入者修改清单。
        with self._lock:
            for window in self._error_windows:
                if window.archive_id == archive_id:
                    return window.pending
        return None

    def _ensure_archive_capacity_locked(
        self,
        additional: int,
        protected_id: str,
        *,
        kind: Literal["manifest", "image", "logs"] = "manifest",
        temporary_bytes=None,
    ):
        destination = self.folder / "errors" / protected_id
        image = kind == "image"
        reserve = ARCHIVE_METADATA_RESERVE if image else 0
        peak_additional = additional if temporary_bytes is None else temporary_bytes
        current = self._archive_size(destination)
        limit = self.archive_limit_mb() * 1024**2

        def reject(*, single=False):
            self._mark_archive_truncated_locked(
                protected_id,
                omitted_log_bytes=peak_additional if kind == "logs" else None,
            )
            reason = (
                f"单条归档上限为 {MAX_ARCHIVE_BYTES / 1024**2:g} MiB"
                if single
                else f"报错归档总容量上限为 {limit / 1024**2:g} MiB"
            )
            item = {"manifest": "归档清单", "image": "截图", "logs": "日志快照"}[kind]
            self._archive_limit_warning(f"{reason}，本次未保存{item}")
            return False

        # 单条计入临时文件峰值。即使清空其他归档也容不下净增量时，保留旧档。
        if current + peak_additional + reserve > MAX_ARCHIVE_BYTES:
            return reject(single=True)
        if not limit:
            return True
        if current + additional > limit:
            return reject()
        candidates = ()
        if self._archive_bytes is None or self._archive_bytes + additional > limit:
            # 外部可能已释放空间，删除前按现存文件重新核算。
            candidates = self._refresh_archive_usage_locked()
        if image and current + additional + reserve > limit:
            # 写图线程可能抢先写入空目录，首帧也须为清单留出空间。
            # 启动前直接落盘的孤立图片仍由归档线程在写清单时复核。
            pending = self._pending_event_locked(protected_id)
            if pending and (self._archive_bytes or self._threads):
                initial = _encode_archive_event(pending)
                if current + additional + len(initial) > limit:
                    return reject()
        if self._archive_bytes + additional <= limit:
            return True
        for _, _, archive_id in candidates:
            if archive_id == protected_id:
                continue
            self._delete_error_archive_locked(archive_id, require_manifest=False)
            if self._archive_bytes + additional <= limit:
                return True
        return reject()

    def _mark_archive_truncated_locked(self, archive_id, *, omitted_log_bytes=None):
        manifest = self.folder / "errors" / archive_id / "event.json"
        if not manifest.exists():
            pending = self._pending_event_locked(archive_id)
            if pending:
                pending["truncated"] = True
            return
        try:
            event = read_archive_event(manifest)
            if event.get("truncated") and omitted_log_bytes is None:
                return
            archive_event_times(event)
            event["truncated"] = True
            if omitted_log_bytes == 0:
                # 日志补写成功后仍需保留可能由漏存截图产生的截断标记。
                event.pop("omitted_log_bytes", None)
            elif omitted_log_bytes is not None:
                event["omitted_log_bytes"] = omitted_log_bytes
            contents = _encode_archive_event(event)
        except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
            # 无效清单保持原样，继续处理同一帧的其他归档。
            return
        previous = manifest.stat().st_size
        limit = self.archive_limit_mb() * 1024**2
        peak = self._archive_size(manifest.parent) + len(contents)
        if peak > MAX_ARCHIVE_BYTES or (limit and peak > limit):
            return
        if limit:
            # 首次标记前核对外部增删，标记本身不能触发淘汰。
            self._refresh_archive_usage_locked()
            if self._archive_bytes + len(contents) > limit:
                return
        temporary = manifest.with_suffix(".json.tmp")
        try:
            temporary.write_bytes(contents)
            os.replace(temporary, manifest)
            if self._archive_bytes is not None:
                self._archive_bytes += len(contents) - previous
        finally:
            temporary.unlink(missing_ok=True)

    def _archive_limit_warning(self, message):
        now = time.monotonic()
        if now - self._last_archive_limit_log >= ARCHIVE_LIMIT_WARNING_INTERVAL:
            self._last_archive_limit_log = now
            self.logger.warning(
                f"{message}。任务可继续执行",
                extra={"log_group": "", "log_parent": None},
            )

    def _archive_frame(self, frame: Screenshot) -> bool:
        if self._flush_expired():
            return False
        if isinstance(frame.data, np.ndarray):
            frame = self._encode(frame)
            if frame is None:
                return False
        with self._lock:
            self._error_windows = [
                window
                for window in self._error_windows
                if window.end >= frame.captured_ns - _ERROR_WINDOW_NS
            ]
            archive_ids = [
                window.archive_id
                for window in self._error_windows
                if window.start <= frame.captured_ns <= window.end
            ]
            if not archive_ids:
                return False
            self._archive_writers.update(archive_ids)
        archived = False
        try:
            for archive_id in archive_ids:
                destination = (
                    self.folder / "errors" / archive_id / Path(frame.filename).name
                )
                try:
                    with self._archive_lock:
                        if (
                            self._flush_expired()
                            or archive_id in self._deleted_archives
                        ):
                            continue
                        if destination.exists():
                            archived = True
                            continue
                        if not self._ensure_archive_capacity_locked(
                            frame.size, archive_id, kind="image"
                        ):
                            continue
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        temporary = destination.with_suffix(destination.suffix + ".tmp")
                        try:
                            if self._flush_expired():
                                return archived
                            temporary.write_bytes(frame.data)
                            os.replace(temporary, destination)
                            if self._archive_bytes is not None:
                                self._archive_bytes += frame.size
                            archived = True
                        finally:
                            temporary.unlink(missing_ok=True)
                except OSError as exc:
                    self._report_error("归档报错截图失败", exc)
        finally:
            with self._lock:
                for archive_id in archive_ids:
                    self._finish_archive_write_locked(archive_id)
        return archived

    def _copy_to_archive(self, source: Path, destination: Path):
        with self._archive_lock:
            if (
                self._flush_expired()
                or destination.parent.name in self._deleted_archives
                or not destination.parent.is_dir()
            ):
                return
            if destination.exists():
                return
            size = source.stat().st_size
            if not self._ensure_archive_capacity_locked(
                size, destination.parent.name, kind="image"
            ):
                return
            temporary = destination.with_suffix(destination.suffix + ".tmp")
            try:
                if self._flush_expired():
                    return
                shutil.copy2(source, temporary)
                os.replace(temporary, destination)
                if self._archive_bytes is not None:
                    self._archive_bytes += size
            finally:
                temporary.unlink(missing_ok=True)

    def _archiver(self):
        while True:
            with self._ready:
                while True:
                    if self._flush_expired():
                        return
                    if self._archive_queue:
                        start, end, archive_id, message, increment, buffered = (
                            self._archive_queue.popleft()
                        )
                        deadline = None
                        break
                    remaining = None
                    if self._log_archive_queue:
                        deadline, archive_id = self._log_archive_queue[0]
                        remaining_ns = deadline - time.time_ns()
                        if remaining_ns <= 0:
                            heapq.heappop(self._log_archive_queue)
                            break
                        # 校时后截止时间可能很远。只限制本次等待，唤醒后重查堆顶。
                        remaining = min(remaining_ns, _MAX_ARCHIVE_WAIT_NS) / 10**9
                    if self._stop.is_set():
                        # A future snapshot must still cover the complete error
                        # window. Its manifest schedules it again after restart.
                        return
                    self._ready.wait(timeout=remaining)
                self._archive_writers[archive_id] += 1
            if deadline is not None:
                try:
                    self._save_error_logs(archive_id)
                finally:
                    with self._lock:
                        self._finish_archive_write_locked(archive_id)
                continue
            destination = self.folder / "errors" / archive_id
            # 归档线程逐帧消费缓冲，释放时要按消费前的预量扣减。
            reserved = self._buffered_bytes(buffered)
            try:
                with self._archive_lock:
                    if self._flush_expired():
                        with self._lock:
                            self._shutdown_archive_dropped += 1
                        continue
                    if archive_id in self._deleted_archives:
                        continue
                    destination.mkdir(parents=True, exist_ok=True)
                    manifest = destination / "event.json"
                    exists = manifest.exists()
                    pending = self._pending_event_locked(archive_id)
                    omitted = pending and pending.get("truncated")
                    if exists:
                        event = read_archive_event(manifest)
                    elif increment:
                        event = _first_event(int(archive_id), message)
                        event["last_error_ns"] = max(event["time_ns"], end)
                    else:
                        continue
                    if increment and exists:
                        event["error_count"] = int(event.get("error_count", 1)) + 1
                        event.pop("omitted_log_bytes", None)
                        _, last_error = archive_event_times(event)
                        event["last_error_ns"] = max(last_error, end)
                        old_logs = destination / "logs.json"
                        if old_logs.exists():
                            old_size = old_logs.stat().st_size
                            old_logs.unlink()
                            if self._archive_bytes is not None:
                                self._archive_bytes -= old_size
                    contents = _encode_archive_event(event)
                    previous_size = manifest.stat().st_size if exists else 0
                    if not self._ensure_archive_capacity_locked(
                        max(0, len(contents) - previous_size),
                        archive_id,
                        temporary_bytes=len(contents),
                    ):
                        if not exists:
                            self._delete_error_archive_locked(
                                archive_id, require_manifest=False
                            )
                        continue
                    temporary = destination / "event.json.tmp"
                    try:
                        if self._flush_expired():
                            with self._lock:
                                self._shutdown_archive_dropped += 1
                            continue
                        temporary.write_bytes(contents)
                        os.replace(temporary, manifest)
                        if self._archive_bytes is not None:
                            self._archive_bytes += len(contents) - previous_size
                        if pending:
                            pending.clear()
                        if omitted:
                            self._mark_archive_truncated_locked(archive_id)
                    finally:
                        temporary.unlink(missing_ok=True)
                while buffered:
                    if self._flush_expired():
                        with self._lock:
                            self._shutdown_archive_dropped += 1
                        return
                    self._archive_frame(buffered.popleft())
                scan_end = min(end + _ERROR_WINDOW_NS, time.time_ns())
                if start > scan_end:
                    continue
                hour = datetime.fromtimestamp(start / 10**9).replace(
                    minute=0, second=0, microsecond=0
                )
                last_hour = datetime.fromtimestamp(scan_end / 10**9)
                hour_folders = set()
                while hour <= last_hour:
                    hour_folders.add(hour.strftime("%Y%m%d-%H"))
                    hour += timedelta(hours=1)
                for folder in self.folder.iterdir():
                    if self._flush_expired():
                        return
                    if not folder.is_dir() or folder.name == "errors":
                        continue
                    if (
                        HOUR_FOLDER.fullmatch(folder.name)
                        and folder.name not in hour_folders
                    ):
                        continue
                    for timestamp, name in self._images(folder):
                        if start <= timestamp <= scan_end:
                            try:
                                self._copy_to_archive(folder / name, destination / name)
                            except FileNotFoundError:
                                continue
                for timestamp, name in self._images(self.folder):
                    if start <= timestamp <= scan_end:
                        try:
                            self._copy_to_archive(
                                self.folder / name, destination / name
                            )
                        except FileNotFoundError:
                            continue
            except (
                OSError,
                ValueError,
                KeyError,
                TypeError,
                AttributeError,
                OverflowError,
            ) as exc:
                self._report_error("归档报错截图失败", exc)
            finally:
                with self._lock:
                    self._finish_archive_write_locked(archive_id)
                    self._release_archive_buffer_locked(buffered, reserved)

    def _save_error_logs(self, archive_id: str):
        from arknights_mower.utils.diagnostics import _log_rows, screenshots_between

        destination = self.folder / "errors" / archive_id
        try:
            event = read_archive_event(destination / "event.json")
            timestamp, last_error = archive_event_times(event)
            # 在归档线程复核空间，避免启动时反复读取仍然放不下的日志。
            omitted = event.get("omitted_log_bytes")
            if type(omitted) is int and 0 < omitted <= MAX_ARCHIVE_LOG_BYTES:
                limit = self.archive_limit_mb() * 1024**2 or MAX_ARCHIVE_BYTES
                if self._archive_size(destination) + omitted > min(
                    limit, MAX_ARCHIVE_BYTES
                ):
                    return
            start = datetime.fromtimestamp((timestamp - _ERROR_WINDOW_NS) / 10**9)
            end = datetime.fromtimestamp((last_error + _ERROR_WINDOW_NS) / 10**9)
            rows = _log_rows(
                self.folder.parent / "log",
                start,
                end,
                screenshots_between(destination, start, end),
            )
            contents = bytearray(b"[")
            truncated = False
            for row in rows:
                if row["screenshot"]:
                    row["screenshot"] = f"errors/{archive_id}/{row['screenshot']}"
                item = json.dumps(row, ensure_ascii=False).encode("utf-8")
                if len(contents) + len(item) + 2 > MAX_ARCHIVE_LOG_BYTES:
                    truncated = True
                    break
                if len(contents) > 1:
                    contents.extend(b",")
                contents.extend(item)
            contents.extend(b"]")
            with self._archive_lock:
                if self._flush_expired():
                    with self._lock:
                        self._shutdown_archive_dropped += 1
                    return
                if archive_id in self._deleted_archives:
                    return
                saved = destination / "logs.json"
                previous_size = saved.stat().st_size if saved.exists() else 0
                if not self._ensure_archive_capacity_locked(
                    max(0, len(contents) - previous_size),
                    archive_id,
                    kind="logs",
                    temporary_bytes=len(contents),
                ):
                    return
                temporary = destination / "logs.json.tmp"
                try:
                    if self._flush_expired():
                        with self._lock:
                            self._shutdown_archive_dropped += 1
                        return
                    temporary.write_bytes(contents)
                    os.replace(temporary, saved)
                    if self._archive_bytes is not None:
                        self._archive_bytes += len(contents) - previous_size
                    if omitted is not None:
                        self._mark_archive_truncated_locked(
                            archive_id, omitted_log_bytes=0
                        )
                    elif truncated:
                        self._mark_archive_truncated_locked(archive_id)
                    if truncated:
                        self._archive_limit_warning(
                            f"报错归档的日志快照超过 {MAX_ARCHIVE_LOG_BYTES / 1024**2:g} MiB，已截断"
                        )
                finally:
                    temporary.unlink(missing_ok=True)
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            OverflowError,
        ) as exc:
            self._report_error("归档报错日志失败", exc)

    def last_saved(self) -> str:
        with self._lock:
            return self._last_saved

    def stats(self) -> dict:
        with self._lock:
            now = self._clock()
            pending = list(self._queue)
            if self._active is not None and self._active._pending_bytes is not None:
                pending.append(self._active)
            raw = [frame for frame in pending if isinstance(frame.data, np.ndarray)]
            return {
                # 包含正在写入的一帧，因此慢磁盘下也能观察真实待写占用。
                "pending_count": self._pending_count,
                "preview_pending_count": int(self._preview_pending is not None),
                "preview_replaced": self._preview_replaced,
                "shutdown_dropped": self._shutdown_dropped,
                "shutdown_preview_dropped": self._shutdown_preview_dropped,
                "shutdown_archive_dropped": self._shutdown_archive_dropped,
                "archive_pending_count": len(self._archive_queue),
                "archive_log_pending_count": len(self._log_archive_queue),
                "archive_window_count": len(self._error_windows),
                "archive_dropped": self._archive_dropped,
                "archive_buffer_bytes": self._archive_buffer_bytes,
                "archive_buffer_dropped": self._archive_buffer_dropped,
                "preview_active_count": int(self._preview_active is not None),
                "preview_pending_bytes": (
                    self._preview_pending.size if self._preview_pending else 0
                ),
                "preview_active_bytes": (
                    self._preview_active.size if self._preview_active else 0
                ),
                "oldest_preview_pending_age": max(
                    (
                        max(0, now - frame.queued_at)
                        for frame in (self._preview_pending, self._preview_active)
                        if frame is not None
                    ),
                    default=0,
                ),
                "raw_pending_count": len(raw),
                "raw_pending_bytes": sum(frame.size for frame in raw),
                "oldest_pending_age": max(
                    (max(0, now - frame.queued_at) for frame in pending), default=0
                ),
                "preview_age": (
                    max(0, now - self._latest.queued_at) if self._latest else None
                ),
                "latest_persisted_age": (
                    max(0, now - self._latest_persisted_at)
                    if self._latest_persisted_at is not None
                    else None
                ),
                "capture_ms": round(self._capture_ms, 2),
                "encode_ms": round(self._encode_ms, 2),
                "preview_encode_ms": round(self._preview_encode_ms, 2),
                "encode_failed": self._encode_failed,
                "encode_worker_count": (
                    len(self._encoding_workers.remaining_workers())
                    if self._encoding_workers is not None
                    else 0
                ),
                "preview_failed": self._preview_failed,
                "pending_bytes": self._pending_bytes,
                "max_pending_count": self.max_pending_count,
                "max_pending_bytes": self.max_pending_bytes,
                "saved": self._saved,
                "history_written_bytes": self._history_written_bytes,
                "history_linked_bytes": self._history_linked_bytes,
                "failed": self._failed,
                "dropped": self._dropped,
                "dropped_bytes": self._dropped_bytes,
                "dropped_important": self._dropped_important,
                "write_ms": round(self._write_ms, 2),
                "queue_wait_ms": round(self._queue_wait_ms, 2),
                "cleanup_ms": round(self._cleanup_ms, 2),
                "cleanup_scanned": self._cleanup_scanned,
                "cleanup_deleted": self._cleanup_deleted,
                "cleanup_batches": self._cleanup_batches,
                "cleanup_complete": self._cleanup_complete,
                "cleanup_failed": self._cleanup_failed,
            }

    def _report_error(self, message, exc):
        # 持续写盘失败时避免反过来挤爆日志队列；失败总数仍逐次累加。
        now = time.monotonic()
        with self._lock:
            if now - self._last_error_log < 30:
                return
            self._last_error_log = now
        self.logger.error("%s: %s", message, exc)

    def _link_duplicate(self, frame: Screenshot, temporary: Path) -> bool:
        """只复用上一张普通截图。校验临时链接本身，避免清理或替换源文件影响判断。"""
        if not frame.preview or frame.size != self._last_saved_size:
            return False
        previous = self.folder / self._last_saved
        try:
            # Windows shares the read-only attribute across all names. Such a
            # temporary link cannot be removed without modifying the source.
            if os.name == "nt" and not previous.lstat().st_mode & stat.S_IWRITE:
                return False
            os.link(previous, temporary, follow_symlinks=False)
        except (OSError, NotImplementedError):
            return False
        matches = False
        try:
            matches = _same_image(temporary, frame.data)
        except OSError:
            pass
        finally:
            # 不能在已有链接上覆盖写入，否则会连带修改之前的截图。
            if not matches:
                temporary.unlink(missing_ok=True)
        return matches

    def _write(self, frame: Screenshot):
        destination = self.folder / frame.filename
        # A previous writer may have left a link at the timestamp-based path.
        # Only publish or clean up a temporary name created by this write.
        temporary = destination.with_name(f"{secrets.token_hex(12)}.tmp")
        created = False
        try:
            for attempt in range(2):
                destination.parent.mkdir(parents=True, exist_ok=True)
                try:
                    if self._flush_expired():
                        return False
                    linked = self._link_duplicate(frame, temporary)
                    if linked:
                        created = True
                        if self._flush_expired():
                            return False
                    else:
                        with temporary.open("xb") as output:
                            created = True
                            if self._flush_expired():
                                return False
                            output.write(frame.data)
                    break
                except FileNotFoundError:
                    # 清理线程可能刚删除了这个空目录，重建后再试一次。
                    if attempt:
                        raise
            os.replace(temporary, destination)
            # POSIX rename may leave both names when they already refer to
            # the same file. A new independent file is always moved.
            created = linked and os.name != "nt"
            if frame.preview:
                with self._lock:
                    if linked:
                        self._history_linked_bytes += frame.size
                    else:
                        self._history_written_bytes += frame.size
            return True
        finally:
            if created:
                temporary.unlink(missing_ok=True)

    def _writer(self):
        while True:
            with self._ready:
                self._ready.wait_for(lambda: self._queue or self._stop.is_set())
                if not self._queue or self._flush_expired():
                    return
                frame = self._active = self._queue.popleft()
            try:
                started = self._clock()
                write_started = None
                write_enabled = False
                try:
                    save_history = (
                        self.retention_hours() > 0
                        or frame.filename.startswith("mastery/")
                    )
                    encoded = self._encode(frame)
                    try:
                        if encoded is None:
                            with self._lock:
                                if frame._pending_bytes is not None:
                                    self._shutdown_dropped += 1
                            continue
                        if frame._pending_bytes is None:
                            continue
                        if self._flush_expired():
                            with self._lock:
                                self._shutdown_dropped += 1
                            continue
                        if save_history:
                            write_started = self._clock()
                            if (self._write_frame or self._write)(encoded) is False:
                                with self._lock:
                                    self._shutdown_dropped += 1
                                continue
                            self._archive_frame(encoded)
                            write_enabled = True
                        else:
                            with self._lock:
                                self._remember_frame(encoded)
                            if not self._archive_frame(encoded):
                                if self._flush_expired():
                                    with self._lock:
                                        self._shutdown_dropped += 1
                                continue
                            write_enabled = True
                    finally:
                        del encoded
                except Exception as exc:
                    with self._lock:
                        self._failed += 1
                    self._report_error(f"截图写入失败 {frame.filename}", exc)
                else:
                    with self._lock:
                        self._saved += 1
                        if write_enabled:
                            self._latest_persisted_at = frame.queued_at
                        if frame.preview and self.retention_hours() > 0:
                            self._last_saved = frame.filename
                            self._last_saved_size = frame.size
                finally:
                    with self._lock:
                        self._release_pending(frame)
                        self._active = None
                        if write_enabled:
                            self._queue_wait_ms = (started - frame.queued_at) * 1000
                        if write_started is not None:
                            self._write_ms = (self._clock() - write_started) * 1000
            finally:
                del frame

    # Diagnostics also reads legacy second-resolution filenames.
    _timestamp = staticmethod(screenshot_timestamp)

    def _images(self, folder):
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if self._flush_expired():
                        return
                    if entry.is_file(follow_symlinks=False):
                        timestamp = self._timestamp(entry.name)
                        if timestamp is not None:
                            yield timestamp, entry.name
        except FileNotFoundError:
            return

    def _cleanup_error(self, exc):
        with self._lock:
            self._cleanup_failed += 1
        self._report_error("清理截图失败", exc)

    def _clean_error_archives(self):
        with self._archive_lock:
            limit = self.archive_limit_mb() * 1024**2
            cutoff = self._wall_time_ns() - _LOG_RETENTION_NS
            # 定期重新扫描，兼容程序外部增删归档文件以及运行中修改上限。
            candidates = self._refresh_archive_usage_locked()
            for last_error, _, archive_id in candidates:
                if self._stop.is_set():
                    break
                if last_error < cutoff or (limit > 0 and self._archive_bytes > limit):
                    self._delete_error_archive_locked(
                        archive_id, require_manifest=False
                    )

    def cleanup(self):
        """Run one bounded batch, independently of preview and admission."""
        with self._cleanup_lock:
            started = self._clock()
            result = {"scanned": 0, "deleted": 0, "complete": True, "errors": ()}
            try:
                if not self._stop.is_set():
                    result = self._cleanup.step()
                for error in result["errors"]:
                    self._cleanup_error(error)
                self._clean_error_archives()
            except Exception as exc:
                self._cleanup_error(exc)
            finally:
                if self._stop.is_set():
                    self._cleanup.close()
                with self._lock:
                    self._cleanup_ms = (self._clock() - started) * 1000
                    self._cleanup_scanned += result["scanned"]
                    self._cleanup_deleted += result["deleted"]
                    self._cleanup_batches += 1
                    self._cleanup_complete = result["complete"]
            return result

    def _report_status(self):
        stats = self.stats()
        state = tuple(stats[field] for field in _STATUS_FIELDS)
        # 清理耗时自然波动不代表截图活动，空闲时不重复打印全零统计。
        if stats["pending_count"] or state != self._last_reported_state:
            self.logger.debug("截图存储状态 %s", stats)
        self._last_reported_state = state

    def _cleaner(self):
        last_cleanup = float("-inf")
        last_report = float("-inf")
        last_archive_limit = None
        poll_interval = min(30, self.cleanup_interval)
        try:
            while not self._stop.is_set():
                archive_limit = self.archive_limit_mb()
                if (
                    not self._cleanup_complete
                    or self._clock() - last_cleanup >= self.cleanup_interval
                    or archive_limit != last_archive_limit
                ):
                    self.cleanup()
                    if self._cleanup_complete:
                        last_cleanup = self._clock()
                        last_archive_limit = archive_limit
                if self._clock() - last_report >= poll_interval:
                    self._report_status()
                    last_report = self._clock()
                if self._stop.wait(poll_interval if self._cleanup_complete else 0.01):
                    return
        finally:
            with self._cleanup_lock:
                self._cleanup.close()
