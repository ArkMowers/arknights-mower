"""Installation-wide update coordination, independent of config and GUI imports.

Only registered Mower launchers receive shutdown requests. Process information
verifies registered PIDs. State lives in the shared data tmp tree.
"""

import atexit
import errno
import hashlib
import ipaddress
import json
import mmap
import ntpath
import os
import struct
import sys
import tempfile
import threading
import time
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


def frozen():
    return bool(getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"))


def installation_root():
    if not frozen():
        return Path(__file__).resolve().parents[2]
    executable = Path(sys.executable).resolve()
    for parent in executable.parents:
        if parent.suffix == ".app":
            return parent
    return executable.parent


# 打包版和源码版均携带此文件。旧目标缺少协议标记时沿用统一重启。
ROLLING_UPDATE_PROTOCOL = 1


def update_root():
    """更新、实例登记和配置共享安装身份，代码与 OCR 使用实际运行目录。"""
    root = os.environ.get("MOWER_ROLLING_INSTALL")
    return Path(root) if root else installation_root()


def rolling_tasks_allowed():
    """仅放行已由本次滚动更新启动的实例，其他维护操作仍受更新锁保护。"""
    job = os.environ.get("MOWER_ROLLING_JOB")
    if not job or job != os.environ.get("MOWER_RESTART_JOB"):
        return False
    active = state_dir() / "active"
    return (
        read_json(active / "owner.json", {}).get("id") == job
        and read_json(active / "rolling.json", {}).get("id") == job
    )


def state_dir(root=None):
    from .path import get_path

    root = Path(root or update_root()).resolve()
    key = hashlib.sha256(os.fsencode(root)).hexdigest()[:20]
    return get_path("@app/tmp/updates", space="") / key


@contextmanager
def supervision_lock(directory, timeout=15.0, *, child=False, cancelled=None):
    """Lock configuration-space ownership without importing the installation."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    name = "instance-child.lock" if child else "instance.lock"
    with (directory / name).open("a+b") as stream:
        if stream.tell() == 0:
            stream.write(b"0")
            stream.flush()
        deadline = time.monotonic() + timeout
        while True:
            if cancelled is not None and cancelled():
                raise InterruptedError("启动已取消，保留现有实例")
            try:
                stream.seek(0)
                if sys.platform == "win32":
                    import msvcrt

                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise RuntimeError("该配置空间已有运行实例或监督进程") from None
                time.sleep(min(0.1, max(0, deadline - time.monotonic())))
        try:
            yield
        finally:
            stream.seek(0)
            if sys.platform == "win32":
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def wait_for_supervisor_release(record, deadline):
    """Keep source/frozen replacement outside a still-owned installation."""
    directory = record.get("supervision_directory")
    if directory:
        with supervision_lock(directory, timeout=max(0, deadline - time.monotonic())):
            if record.get("kind") == "instance":
                with supervision_lock(
                    directory, timeout=max(0, deadline - time.monotonic()), child=True
                ):
                    pass


def recovery_failure_details(previous, *, reason, message, exit_code=None):
    """Keep the first fault of an active recovery and report its latest failure."""
    now = datetime.now(timezone.utc).isoformat()
    details = {
        "occurred_at": now,
        "reason": reason,
        "trigger_message": message,
        "last_failure_at": now,
        "last_failure_reason": reason,
        "last_failure_message": message,
        "last_exit_code": exit_code,
    }
    if exit_code is not None:
        details["exit_code"] = exit_code
    if (
        isinstance(previous, dict)
        and previous.get("active") is True
        and previous.get("startup") is not True
        and not (
            previous.get("reason") == "worker_exception"
            and reason
            in {
                "process_exit",
                "process_creation",
                "startup_timeout",
                "http_unresponsive",
            }
        )
    ):
        details.pop("exit_code", None)
        for key in ("occurred_at", "reason", "trigger_message", "exit_code"):
            if key in previous:
                details[key] = previous[key]
        details["trigger_message"] = previous.get("trigger_message")
    return details


def read_json(path, default=None, *, preserve_on_permission_error=False):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except PermissionError as error:
        if preserve_on_permission_error:
            raise PermissionError(
                f"无法读取已保存文件：{path}；请检查目录权限，原文件保持不变"
            ) from error
        return default
    except (OSError, ValueError):
        return default


def write_json(path, value, *, indent=None, sync=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=indent)
            if sync:
                stream.flush()
                os.fsync(stream.fileno())
        replace_with_retry(temporary, path)
        if sync and os.name != "nt":
            directory_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        Path(temporary).unlink(missing_ok=True)


def replace_with_retry(source, destination):
    """Atomically replace ``destination``, tolerating transient Windows locks."""
    _retry_windows_file_change(os.replace, source, destination)


def unlink_with_retry(path):
    """Remove an owned file after concurrent Windows readers release it."""
    _retry_windows_file_change(path.unlink, missing_ok=True)


def _retry_windows_file_change(operation, *args, **kwargs):
    """A reader without FILE_SHARE_DELETE can block both replacement and
    deletion, for example while instances() reads a registration on Windows.
    """
    deadline = time.monotonic() + 5
    while True:
        try:
            return operation(*args, **kwargs)
        except OSError as exc:
            winerror = getattr(exc, "winerror", None)
            if sys.platform != "win32" or winerror not in (5, 32):
                raise
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


@contextmanager
def _windows_process_handle(pid, access):
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(access, False, pid)
    try:
        yield kernel, handle
    finally:
        if handle:
            kernel.CloseHandle(handle)


def process_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        # PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE.  An exit code can
        # already be published while Windows is still running process teardown
        # (DLL detach / handle cleanup).  Only a signaled process handle means
        # the process has fully terminated and its resources are releasable.
        with _windows_process_handle(pid, 0x1000 | 0x00100000) as (kernel, handle):
            if not handle:
                return ctypes.get_last_error() == 5  # Access denied: possibly alive.
            kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            kernel.WaitForSingleObject.restype = wintypes.DWORD
            result = kernel.WaitForSingleObject(handle, 0)
            if result == 0:  # WAIT_OBJECT_0: fully terminated.
                return False
            return True  # WAIT_TIMEOUT / WAIT_FAILED: conservatively alive.
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _macos_process_creation_time(pid):
    import ctypes

    # struct proc_bsdinfo ends with two uint64_t start-time fields at byte 120.
    layout = struct.Struct("=120xQQ")
    buffer = ctypes.create_string_buffer(layout.size)
    try:
        query = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidinfo
    except (OSError, AttributeError):
        return None
    query.argtypes = [
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint64,
        ctypes.c_void_p,
        ctypes.c_int,
    ]
    query.restype = ctypes.c_int
    if query(pid, 3, 0, buffer, layout.size) != layout.size:  # PROC_PIDTBSDINFO
        return None
    seconds, microseconds = layout.unpack(buffer)
    return seconds * 1_000_000 + microseconds


def _linux_process_creation_time(pid):
    try:
        stat = Path(f"/proc/{pid}/stat").read_bytes()
        # The parenthesized process name can contain spaces and parentheses.
        fields = stat.rsplit(b")", 1)[1].split()
        return int(fields[19])  # Field 22: clock ticks since boot.
    except (OSError, IndexError, ValueError):
        return None


def _linux_boot_id():
    try:
        return (
            Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
        )
    except (OSError, UnicodeError):
        return None


def process_creation_time(pid):
    """Return the platform's process creation time, when available."""
    if sys.platform == "darwin":
        return _macos_process_creation_time(pid)
    if sys.platform == "linux":
        return _linux_process_creation_time(pid)
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    with _windows_process_handle(pid, 0x1000) as (kernel, handle):
        if not handle:
            return None
        kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [
            ctypes.POINTER(wintypes.FILETIME)
        ] * 4
        kernel.GetProcessTimes.restype = wintypes.BOOL
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel.GetProcessTimes(
            handle, *(ctypes.byref(value) for value in times)
        ):
            return None
        created = times[0]
        return (created.dwHighDateTime << 32) | created.dwLowDateTime


def process_identity(pid):
    created_at = process_creation_time(pid)
    if type(created_at) is not int or created_at <= 0:
        return {}
    if sys.platform == "linux":
        boot_id = _linux_boot_id()
        if not boot_id:
            return {}
        return {"process_created_at": created_at, "process_boot_id": boot_id}
    return {"process_created_at": created_at}


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    # ctypes caches pointer types, so all snapshots must share the entry type.
    class _ProcessEntry(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]


def _windows_process_name(pid):
    """Read the registered PID's image name even without access to its handle."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    for read_entry in (kernel.Process32FirstW, kernel.Process32NextW):
        read_entry.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry)]
        read_entry.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    snapshot = kernel.CreateToolhelp32Snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if snapshot == ctypes.c_void_p(-1).value:
        return None
    try:
        entry = _ProcessEntry(dwSize=ctypes.sizeof(_ProcessEntry))
        present = kernel.Process32FirstW(snapshot, ctypes.byref(entry))
        while present:
            if entry.th32ProcessID == pid:
                return entry.szExeFile or None
            present = kernel.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel.CloseHandle(snapshot)
    return None


def _registration_pid_reused(record):
    pid = record["pid"]
    expected_creation = record.get("process_created_at")
    if type(expected_creation) is int and expected_creation > 0:
        current = process_identity(pid)
        current_creation = current.get("process_created_at")
        if current_creation is not None:
            if sys.platform == "linux":
                expected_boot = record.get("process_boot_id")
                if not isinstance(expected_boot, str) or not expected_boot:
                    return False
                if expected_boot != current["process_boot_id"]:
                    return True
            return current_creation != expected_creation
    if sys.platform != "win32":
        return False
    # Older registrations only know the executable. An inaccessible process can
    # also be proven unrelated if the system snapshot reports a different name.
    executable = record.get("executable")
    if isinstance(executable, str) and (expected_name := ntpath.basename(executable)):
        name = _windows_process_name(pid)
        return bool(name and name.casefold() != expected_name.casefold())
    return False


def registered_process_alive(record):
    """Wait for the registered process even when its HTTP service has closed."""
    return process_alive(record["pid"]) and not _registration_pid_reused(record)


def active_job(directory=None):
    directory = Path(directory or state_dir())
    owner = read_json(directory / "active/owner.json", {})
    return bool(owner and process_alive(owner.get("pid")))


def record_task_stop():
    """Keep a user Stop effective across an already accepted replacement job."""
    order = time.monotonic_ns()
    directory = state_dir()
    try:
        owner = json.loads(
            (directory / "active/owner.json").read_text(encoding="utf-8")
        )
    except FileNotFoundError:
        return
    if (
        not isinstance(owner, dict)
        or type(owner.get("pid")) is not int
        or owner["pid"] <= 0
        or not isinstance(owner.get("id"), str)
        or not owner["id"]
    ):
        raise ValueError("更新作业记录缺少有效的作业标识或进程编号")
    try:
        alive = process_alive(owner["pid"])
    except OverflowError as exc:
        raise ValueError("更新作业的进程编号无效") from exc
    if not alive:
        return
    current = next(
        (
            record
            for record in instances(directory)
            if record.get("pid") == os.getpid() and record.get("kind") == "instance"
        ),
        None,
    )
    if (
        current is not None
        and isinstance(current.get("id"), str)
        and current["id"]
        and Path(current["id"]).name == current["id"]
    ):
        write_json(
            directory / "active/task-stops" / f"{current['id']}.json",
            {"job": owner["id"], "order": order},
            sync=True,
        )


def task_stop_request(record, job_id, directory):
    instance_id = record.get("id")
    if (
        not isinstance(instance_id, str)
        or not instance_id
        or Path(instance_id).name != instance_id
    ):
        return None
    stopped = read_json(
        Path(directory) / "active/task-stops" / f"{instance_id}.json", {}
    )
    return (
        stopped if isinstance(stopped, dict) and stopped.get("job") == job_id else None
    )


def task_stop_requested(record, job_id, directory):
    return task_stop_request(record, job_id, directory) is not None


class LockBusyError(ValueError):
    """Another process owns the requested nonblocking update lock."""


@contextmanager
def submission_lock(directory):
    """Serialize admission, including recovery of a dead updater's active lock."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (directory / "submission.lock").open("a+b") as stream:
        if stream.tell() == 0:
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        try:
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if sys.platform == "win32":
                winerror = getattr(exc, "winerror", None)
                busy = winerror == 33 or (
                    winerror is None and exc.errno in (errno.EACCES, errno.EAGAIN)
                )
            else:
                busy = exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK)
            if busy:
                raise LockBusyError("其他实例正在提交更新任务") from exc
            raise
        try:
            yield
        finally:
            if sys.platform == "win32":
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)


def claim_rolling_shutdown(registration, job):
    """停任务前认领退出请求，与安装器撤回请求互斥。"""
    request = registration.request
    if not job:
        return request.is_file()
    active = registration.directory / "active"
    if read_json(active / "rolling.json", {}).get("id") != job:
        return request.is_file()
    try:
        with submission_lock(registration.directory):
            if read_json(request, {}).get("job") != job:
                return False
            write_json(active / "claimed" / request.name, {"job": job})
            return True
    except LockBusyError:
        return False


@contextmanager
def manager_maintenance_lock(directory=None):
    """Keep software replacement separate from native manager maintenance."""
    with ExitStack() as cleanup:
        try:
            cleanup.enter_context(
                submission_lock(Path(directory or state_dir()) / "manager-maintenance")
            )
        except LockBusyError as exc:
            raise LockBusyError(
                "多开管理器正在维护 MAA 或更新资源，请完成后再更新 Mower"
            ) from exc
        yield


def web_listen_hosts(host: str) -> tuple[str, ...]:
    """Expand a registered IPv4 address for desktop and detached update servers."""
    if host in ("127.0.0.1", "0.0.0.0"):
        return (host,)
    if not isinstance(host, str):
        raise ValueError("监听地址必须是 IPv4 地址")
    address = ipaddress.IPv4Address(host)
    if (
        str(address) != host
        or host.startswith("0.")
        or address.is_multicast
        or address.is_reserved
    ):
        raise ValueError("请填写本机的 IPv4 地址")
    # The window, browser launcher and supervisor always connect over loopback.
    return ("127.0.0.1", host)


def registration_key(record):
    """Stable identity for matching an instance's registration across a restart.

    Space, name and port only mean something together as the identity of an
    instance. Matching on them is independent of the process id, which on some
    Windows launchers differs from the registered ``os.getpid()``.
    """
    return (record.get("space") or "", record.get("name") or "", record.get("port"))


class InstanceScanError(RuntimeError):
    """A complete registration snapshot could not be read safely.

    ``details`` keeps one entry per unreadable path so logs and the UI can show
    every failure instead of only the first one quoted in ``str(exc)``. It never
    takes part in control flow; ``InstanceScanError(message)`` still works.
    """

    def __init__(self, message, *, details=None):
        super().__init__(message)
        self.details = list(details or ())


SCAN_FAILURE_HINT = "常见原因：该文件正被杀毒/同步/备份软件独占，或目录权限不足"


def _safe_file_size(path):
    """文件大小只用来诊断；取不到就返回 None，绝不影响扫描结果。"""
    try:
        size = Path(path).stat().st_size
    except (OSError, ValueError):
        return None
    return size if type(size) is int and size >= 0 else None


def _scan_failure_detail(path, error, kind):
    """Describe one unreadable path without raising or touching control flow."""
    errno_code = getattr(error, "errno", None)
    winerror_code = getattr(error, "winerror", None)
    return {
        "path": str(path),
        "kind": kind,
        "errno": errno_code if type(errno_code) is int else None,
        "winerror": winerror_code if type(winerror_code) is int else None,
        "size": _safe_file_size(path) if kind == "file" else None,
        "error": str(error),
    }


_PLATFORM_CODE_BRACKETS = str.maketrans(
    {
        "[": "",
        "]": "",
        "【": "",
        "】": "",
        "(": "",
        "（": "",
        ")": "",
        "）": "",
    }
)


def _quotes_platform_code(text, label, code):
    """``[Errno 13]`` / ``【ERRNO 13】`` 等写法都算已经渲染出平台错误码。"""
    normalized = text.translate(_PLATFORM_CODE_BRACKETS).lower()
    return f"{label.lower()} {code}" in normalized


def _scan_failure_message(first, failure_count=1):
    """Quote the first failure plus a hint, keeping the established prefix."""
    if first["kind"] == "directory":
        # 「目录无法列举」必须与「某个文件读不了」区分开，否则用户会拿着目录名去查文件。
        subject = f"目录 {first['path']} 无法列举"
    else:
        subject = first["path"]
    hints = [first["error"]]
    errno_code = first["errno"]
    if errno_code is not None and not _quotes_platform_code(
        first["error"], "errno", errno_code
    ):
        # 异常串已经渲染过 [Errno 13]，同一句话里再写一遍只是噪音。
        hints.append(f"errno={errno_code}")
    if first["winerror"] is not None:
        # winerror 始终显式给出：本地化的 [WinError 5] 会把数字藏进中文，grep 不到。
        hints.append(f"winerror={first['winerror']}")
    if first["size"] is not None:
        hints.append(f"文件大小 {first['size']} B")
    message = (
        "无法完整读取实例登记，请稍后重试或检查文件权限："
        f"{subject}（{'，'.join(hints)}）"
    )
    if failure_count > 1:
        message += f"（另有 {failure_count - 1} 个登记读取失败）"
    return f"{message}；{SCAN_FAILURE_HINT}"


_HEARTBEAT = struct.Struct("<dd")


def _heartbeat_snapshot(record):
    # Include the saved time and all status fields. An older registration must
    # never borrow the heartbeat of a replacement or a newly busy instance.
    return json.dumps(record, sort_keys=True).encode("ascii")


def _heartbeat_mapping(snapshot, *, access):
    name = "Local\\mower-heartbeat-" + hashlib.sha256(snapshot).hexdigest()
    return mmap.mmap(-1, _HEARTBEAT.size, tagname=name, access=access)


def _read_heartbeat(record):
    if os.name != "nt" or "heartbeat" not in record:
        return
    try:
        with _heartbeat_mapping(
            _heartbeat_snapshot(record), access=mmap.ACCESS_READ
        ) as shared:
            first, second = _HEARTBEAT.unpack(shared[:])
    except OSError:
        return
    # A missing mapping reads as zeros. A concurrent write can split the pair.
    if first == second and first > 0:
        record["heartbeat"] = first


def instances(directory=None, *, timeout=5, strict=True):
    """Read registrations without treating an unreadable file as a dead process.

    The entire scan shares one retry budget. Update admission and shutdown need
    a complete snapshot; tray rendering can explicitly request a best-effort one.
    """
    directory = Path(directory or state_dir()) / "instances"
    deadline = time.monotonic() + timeout
    while True:
        result = []
        failures = []
        try:
            paths = sorted(p for p in directory.iterdir() if p.suffix == ".json")
        except FileNotFoundError:
            return []
        except OSError as exc:
            paths = []
            failures.append((directory, exc, "directory"))
        for path in paths:
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
                if (
                    not isinstance(record, dict)
                    or type(record.get("pid")) is not int
                    or record["pid"] <= 0
                ):
                    raise ValueError("实例登记缺少有效的进程编号")
                if not process_alive(record["pid"]):
                    path.unlink(missing_ok=True)
                    if record.get("kind") == "ocr-worker":
                        (directory.parent / "shutdown" / path.name).unlink(
                            missing_ok=True
                        )
                elif not _registration_pid_reused(record):
                    _read_heartbeat(record)
                    result.append(record)
                # A replacement can publish to the same launch ID. Exclude the
                # stale snapshot without removing its file or shutdown request.
            except FileNotFoundError:
                pass  # The instance may have removed its registration on exit.
            except (OSError, ValueError) as exc:
                failures.append((path, exc, "file"))
        if not failures:
            return result
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            if not strict:
                return result
            details = [
                _scan_failure_detail(path, error, kind)
                for path, error, kind in failures
            ]
            raise InstanceScanError(
                _scan_failure_message(details[0], len(details)), details=details
            ) from failures[0][1]
        time.sleep(min(0.05, remaining))


def managed_instances(directory=None, data_dir=None):
    data_dir = os.environ.get("MOWER_DATA_DIR", "") if data_dir is None else data_dir
    return [
        record
        for record in instances(directory, timeout=0, strict=False)
        if record.get("kind") == "instance"
        and record.get("managed")
        and record.get("data_dir", "") == data_dir
    ]


def unified_managers(directory=None, data_dir=None):
    data_dir = os.environ.get("MOWER_DATA_DIR", "") if data_dir is None else data_dir
    return [
        record
        for record in instances(directory, timeout=0, strict=False)
        if record.get("kind") == "manager"
        and record.get("unified_tray")
        and record.get("data_dir", "") == data_dir
    ]


def send_instance_command(record, action, directory=None):
    """Address only the registered instance selected by the manager."""
    directory = Path(directory or state_dir())
    if action == "exit":
        write_json(directory / "shutdown" / f"{record['id']}.json", {"manager": True})
    elif action in ("toggle", "browser", "show"):
        write_json(
            directory / "commands" / record["id"] / f"{uuid4().hex}.json",
            {"action": action},
        )
    else:
        raise ValueError(f"Unknown instance command: {action}")


def automatic_update_idle(records):
    """Require fresh, explicit idle observations from every desktop instance."""
    now = time.time()
    return any(r.get("kind") in {"instance", "manager"} for r in records) and all(
        r.get("ready") is True
        and r.get("idle") is True
        and isinstance(r.get("heartbeat"), (int, float))
        and 0 <= now - r.get("heartbeat", 0) <= 5
        for r in records
        if r.get("kind") == "instance"
    )


class RuntimeRegistration:
    def __init__(
        self,
        kind,
        *,
        space="",
        name="",
        port=None,
        running=None,
        directory=None,
        maintenance=True,
    ):
        self.directory = Path(directory) if directory is not None else state_dir()
        launch_id = (
            os.environ.pop("MOWER_LAUNCH_ID", "")
            if kind == "instance" and os.environ.get("MOWER_MANAGED") == "1"
            else ""
        )
        self.id = (
            launch_id
            if len(launch_id) == 32 and all(c in "0123456789abcdef" for c in launch_id)
            else uuid4().hex
        )
        self.path = self.directory / "instances" / f"{self.id}.json"
        self.request = self.directory / "shutdown" / f"{self.id}.json"
        self.running = running or (lambda: False)
        self.idle = lambda: False
        self.running_trade_order = lambda: False
        self.relay_status = None
        self.closed = threading.Event()
        self._publication_lock = threading.Lock()
        self._heartbeat_view = None
        self._published = None
        self.record = {
            "id": self.id,
            "pid": os.getpid(),
            "kind": kind,
            "space": str(space or ""),
            "name": name,
            "port": port,
            "root": str(update_root()),
            "rolling_job": os.environ.get("MOWER_ROLLING_JOB", ""),
            "data_dir": os.environ.get("MOWER_DATA_DIR", ""),
            "executable": sys.executable,
            "argv": list(sys.argv),
            "cwd": os.getcwd(),
            "background": os.environ.get("MOWER_BACKGROUND") == "1",
            "managed": kind == "instance" and os.environ.get("MOWER_MANAGED") == "1",
            "ready": False,
            "restart_job": os.environ.get("MOWER_RESTART_JOB", ""),
            "supervision_directory": os.environ.get("MOWER_SUPERVISOR_DIRECTORY", "")
            if kind == "instance"
            else "",
        }
        self.record.update(process_identity(self.record["pid"]))
        self.thread = threading.Thread(target=self._heartbeat, daemon=True)
        self.publish()
        atexit.register(self._close)
        try:
            self.thread.start()
            if maintenance:
                threading.Thread(
                    target=self._retry_backups, name="mower-backup-cleanup", daemon=True
                ).start()
        except BaseException as exc:
            try:
                self.close()
            except Exception as cleanup:
                exc.add_note(f"实例登记清理失败，退出时重试：{cleanup}")
            raise

    def _retry_backups(self):
        # A copied stdlib runtime has no application backup-cleanup service.
        if not __package__:
            return
        try:
            from arknights_mower.utils.log import logger

            from .software_update_worker import retry_backup_cleanup

            retry_backup_cleanup(self.directory, self.record["root"], logger=logger)
        except Exception:
            # This optional maintenance cannot prevent registration or startup.
            from arknights_mower.utils.log import logger

            logger.warning("历史更新备份暂无法清理")

    def _close_heartbeat(self):
        if self._heartbeat_view is not None:
            self._heartbeat_view.close()
            self._heartbeat_view = None
            self._published = None

    def publish(self, *, heartbeat=False):
        with self._publication_lock:
            if self.closed.is_set():
                return
            self.record.update(
                running=bool(self.running()),
                idle=bool(self.idle()),
                running_trade_order=bool(self.running_trade_order()),
                heartbeat=time.time(),
            )
            if self.relay_status is not None:
                relay = self.relay_status()
                self.record.update(
                    relay_state=relay["state"],
                    relay_message=relay["message"],
                    relay_subdomain=relay["url"]
                    .removeprefix("https://")
                    .partition(".")[0]
                    if relay["state"] == "connected"
                    else "",
                )
            snapshot = self.record.copy()
            if heartbeat and self._heartbeat_view is not None:
                saved_at, published = self._published
                # JSON types matter here. Python dict equality treats 1 as True,
                # but the scanner and automatic update gate distinguish them.
                if (
                    _heartbeat_snapshot({**snapshot, "heartbeat": saved_at})
                    == published
                    and _heartbeat_snapshot(read_json(self.path)) == published
                ):
                    stamp = snapshot["heartbeat"]
                    try:
                        self._heartbeat_view[:] = _HEARTBEAT.pack(stamp, stamp)
                        return
                    except (OSError, ValueError):
                        # A lost mapping needs a fresh file and a new view.
                        pass
            self._close_heartbeat()
            # Reserve the writable mapping before a concurrent scan can see
            # the new file and create the same mapping with read-only access.
            if os.name == "nt" and (
                snapshot["kind"] != "instance" or snapshot["ready"]
            ):
                try:
                    published = _heartbeat_snapshot(snapshot)
                    self._heartbeat_view = _heartbeat_mapping(
                        published, access=mmap.ACCESS_WRITE
                    )
                    self._published = snapshot["heartbeat"], published
                except OSError:
                    # The file remains authoritative when shared memory is unavailable.
                    pass
            try:
                write_json(self.path, snapshot, sync=True)
            except BaseException:
                self._close_heartbeat()
                raise

    def _heartbeat(self):
        while not self.closed.wait(1):
            try:
                self.publish(heartbeat=True)
            except Exception:
                if __package__:
                    from arknights_mower.utils.log import logger

                    logger.exception("实例登记发布失败，下次心跳将重试：%s", self.path)
                elif sys.stderr is not None:
                    # The copied updater runtime has only its redirected stream.
                    import traceback

                    print(
                        f"实例登记发布失败，下次心跳将重试：{self.path}",
                        file=sys.stderr,
                        flush=True,
                    )
                    traceback.print_exc()

    def shutdown_requested(self):
        if not self.request.exists():
            return False
        request = read_json(self.request, {})
        if (
            request.get("job")
            and self.running_trade_order()
            and not (
                request.get("force_restart") is True
                and self.force_restart_requested(self.software_update_shutdown_job())
            )
        ):
            return False
        return (
            not request.get("idle_only")
            or self.record["kind"] != "instance"
            or bool(self.idle())
        )

    def force_restart_requested(self, job):
        if not job:
            return False
        request = read_json(self.request, {})
        return (
            request.get("job") == job
            and request.get("force_restart") is True
            and not request.get("idle_only")
            and read_json(self.directory / "active/force-restart.json", {}).get("id")
            == job
        )

    def automatic_shutdown_requested(self):
        return read_json(self.request, {}).get("idle_only") is True

    def software_update_shutdown_job(self):
        request = read_json(self.request, {})
        job = request.get("job")
        if (
            isinstance(job, str)
            and len(job) == 32
            and all(character in "0123456789abcdef" for character in job)
            and read_json(self.directory / "active/owner.json", {}).get("id") == job
            and (self.directory / "jobs" / job / "job.json").is_file()
        ):
            return job
        return None

    def take_commands(self):
        actions = []
        for path in sorted((self.directory / "commands" / self.id).glob("*.json")):
            command = read_json(path, {})
            path.unlink(missing_ok=True)
            if command.get("action") in ("toggle", "browser", "show"):
                actions.append(command["action"])
        return actions

    def close(self):
        # 关闭失败时保留退出清理机会，退出回调本身不修改回调列表。
        self._close()
        atexit.unregister(self._close)

    def _close(self):
        from shutil import rmtree

        self.closed.set()
        if not self._publication_lock.acquire(timeout=6):
            raise TimeoutError("实例登记仍在发布，保留登记文件，请稍后重试关闭")
        try:
            self._close_heartbeat()
            unlink_with_retry(self.path)
            unlink_with_retry(self.request)
            rmtree(self.directory / "commands" / self.id, ignore_errors=True)
        finally:
            self._publication_lock.release()
        if self.thread.ident is not None:
            self.thread.join(timeout=3)


def hide_macos_dock_icon():
    """The tray process is an accessory app, with no Dock tile."""
    if sys.platform != "darwin":
        return
    try:
        from AppKit import NSApplication, NSApplicationActivationPolicyAccessory

        NSApplication.sharedApplication().setActivationPolicy_(
            NSApplicationActivationPolicyAccessory
        )
    except ImportError:
        pass  # Headless/source installations need not have Cocoa installed.


def detached_options():
    if sys.platform == "win32":
        return {"creationflags": 0x00000008 | 0x00000200 | 0x08000000}
    return {"start_new_session": True}


def hidden_console_options():
    """Hide console tools started by a windowed application on Windows."""
    return {"creationflags": 0x08000000} if sys.platform == "win32" else {}


def launch_environment(record, job_id="", background=False):
    env = os.environ.copy()
    for key in (
        "MOWER_ROLLING_JOB",
        "MOWER_ROLLING_INSTALL",
        "MOWER_ROLLING_COMMIT",
        "MOWER_ROLLING_DATA",
    ):
        env.pop(key, None)
    env.pop("MOWER_RECOVERY_RUN", None)
    env.pop("MOWER_UPDATE_REPLAN", None)
    env.pop("MOWER_UPDATE_TASK_STOPPED", None)
    env.pop("MOWER_UPDATE_TASK_STOP_ORDER", None)
    # A frozen child must initialize its own bootloader/runtime, including after
    # replacement of the bundle. System subprocesses must not inherit private libs.
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    # Set these before starting source Python children. Frozen workers also
    # configure their streams explicitly, since bootloaders may ignore them.
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    for name in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"):
        if name + "_ORIG" in env:
            env[name] = env[name + "_ORIG"]
        else:
            env.pop(name, None)
    # os._Environ normalizes variable names to uppercase on Windows, so a plain
    # copy can change the casing of proxy variables. Normalize them to lowercase
    # so subprocesses and callers see a deterministic environment on every platform.
    for name in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
        matches = [key for key in env if key.lower() == name]
        if matches:
            # requests/urllib prefer the exact lowercase spelling, even when
            # its value is empty. Never let insertion order overwrite it.
            key = name if name in env else name.upper()
            value = env[key] if key in env else env[sorted(matches)[0]]
            for key in matches:
                del env[key]
            env[name] = value
    env.update(
        MOWER_RESTART_JOB=job_id,
        MOWER_BACKGROUND="1" if background else "0",
        MOWER_RESUME_RUN="1" if record.get("running") else "0",
        MOWER_RESTART_PORT=str(record.get("port") or ""),
        MOWER_MANAGED="1" if record.get("managed") else "0",
    )
    if record.get("data_dir"):
        env["MOWER_DATA_DIR"] = record["data_dir"]
    else:
        env.pop("MOWER_DATA_DIR", None)
    return env


@contextmanager
def utf8_output(log_path):
    """Use UTF-8 for worker logs, including windowed/frozen standard streams."""
    original = sys.stdout, sys.stderr
    log = None
    try:
        if any(stream is None for stream in original):
            log = Path(log_path).open("a", encoding="utf-8", buffering=1)
        for name, stream in zip(("stdout", "stderr"), original):
            if stream is None:
                setattr(sys, name, log)
            elif hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="backslashreplace")
        yield
    finally:
        sys.stdout, sys.stderr = original
        if log is not None:
            log.close()
