"""Run fixed MuMu maintenance commands with Windows consent."""

import ctypes
import json
import os
import tempfile
from contextlib import ExitStack, contextmanager
from ctypes import wintypes
from pathlib import Path
from threading import Thread

from arknights_mower.utils import update_runtime as runtime


class ElevationError(Exception):
    pass


def _directory():
    return runtime.state_dir() / "mumu-settings"


@contextmanager
def maintenance(*, probe=False):
    """Reserve writes while the caller still holds its startup admission lock."""
    with ExitStack() as stack:
        try:
            directory = _directory()
            stack.enter_context(runtime.submission_lock(directory))
            pending = directory / "pending.json"
            try:
                record = json.loads(pending.read_text(encoding="utf-8"))
            except FileNotFoundError:
                pass
            else:
                if (
                    not isinstance(record, dict)
                    or type(record.get("pid")) is not int
                    or record["pid"] <= 0
                ):
                    raise ValueError("invalid process record")
                if runtime.registered_process_alive(record):
                    raise ElevationError(
                        "上次 MuMu 设置仍在执行，请等待操作结束后重新检测。"
                    )
                pending.unlink()
            active = directory / "active"
            if not probe:
                pid = os.getpid()
                active.write_text(
                    json.dumps({"pid": pid, **runtime.process_identity(pid)}),
                    encoding="utf-8",
                )
            stack.callback(active.unlink, missing_ok=True)
            if not probe and any(directory.glob("device-*.lock")):
                raise ElevationError(
                    "正在操作设备，请等待设备操作结束后再修改 MuMu 设置。"
                )
        except runtime.LockBusyError as exc:
            raise ElevationError("正在修改 MuMu 设置，请稍后重试。") from exc
        except (OSError, ValueError, OverflowError) as exc:
            raise ElevationError(
                "无法确认 MuMu 设置操作是否结束，请检查运行目录。"
            ) from exc
        yield


def maintenance_active() -> bool:
    # Ordinary starts in different instances must not compete for the write lock.
    directory = _directory()
    if (
        not (directory / "active").exists()
        and not (directory / "pending.json").exists()
    ):
        return False
    try:
        with maintenance(probe=True):
            return False
    except ElevationError:
        return True


@contextmanager
def device_operation():
    """Allow overlapping device operations, but exclude a settings writer."""
    with ExitStack() as stack:
        try:
            directory = _directory()
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            # Both sides publish before checking. Windows removes this file on close,
            # including process exit. Separate readers never wait for one another.
            stack.enter_context(
                tempfile.NamedTemporaryFile(
                    dir=directory, prefix="device-", suffix=".lock"
                )
            )
        except OSError as exc:
            raise ElevationError("无法登记设备操作，请检查运行目录。") from exc
        if maintenance_active():
            raise ElevationError("正在修改 MuMu 设置，请稍后操作设备。")
        yield


def system_directory() -> Path:
    directory = ctypes.create_unicode_buffer(32768)
    length = ctypes.windll.kernel32.GetSystemDirectoryW(directory, len(directory))
    if not 0 < length < len(directory):
        raise OSError("GetSystemDirectoryW")
    return Path(directory.value)


class _ShellExecuteInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("fMask", wintypes.ULONG),
        ("hwnd", wintypes.HWND),
        ("lpVerb", wintypes.LPCWSTR),
        ("lpFile", wintypes.LPCWSTR),
        ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR),
        ("nShow", ctypes.c_int),
        ("hInstApp", wintypes.HINSTANCE),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", wintypes.LPCWSTR),
        ("hkeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD),
        ("hIcon", wintypes.HANDLE),
        ("hProcess", wintypes.HANDLE),
    ]


def _wait_for_exit(kernel, process, pending):
    try:
        # WAIT_TIMEOUT leaves the process handle valid. Only WAIT_OBJECT_0 confirms exit.
        while (result := kernel.WaitForSingleObject(process, 30000)) == 258:
            continue
        if result == 0:
            pending.unlink(missing_ok=True)
    finally:
        kernel.CloseHandle(process)


def run_elevated(script: str) -> int:
    directory = system_directory()
    info = _ShellExecuteInfo(
        cbSize=ctypes.sizeof(_ShellExecuteInfo),
        fMask=0x40 | 0x100,  # SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC
        lpVerb="runas",
        lpFile=str(directory / "WindowsPowerShell/v1.0/powershell.exe"),
        lpParameters=f'-NoLogo -NoProfile -NonInteractive -Command "{script}"',
        lpDirectory=str(directory),
        nShow=0,
    )
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    if not shell.ShellExecuteExW(ctypes.byref(info)):
        if ctypes.get_last_error() == 1223:
            raise ElevationError("已取消管理员授权。")
        raise ElevationError("无法启动 Windows PowerShell，请检查系统权限。")
    if not info.hProcess:
        raise ElevationError("无法确认授权结果，请重新检测。")
    process = wintypes.HANDLE(info.hProcess)
    kernel = ctypes.windll.kernel32
    close = True
    try:
        code = wintypes.DWORD()
        if kernel.WaitForSingleObject(process, 30000) != 0:
            # The elevated process can outlive both the request and this desktop.
            kernel.GetProcessId.restype = wintypes.DWORD
            pid = kernel.GetProcessId(process)
            pending = _directory() / "pending.json"
            try:
                if not pid:
                    raise OSError("GetProcessId")
                runtime.write_json(
                    pending,
                    {
                        "pid": pid,
                        "executable": info.lpFile,
                        **runtime.process_identity(pid),
                    },
                    sync=True,
                )
            except OSError:
                # Preserve the reservation if only the original handle can confirm exit.
                pending.with_name("active").replace(pending)
                Thread(
                    target=_wait_for_exit, args=(kernel, process, pending), daemon=True
                ).start()
                close = False
                raise ElevationError(
                    "等待操作超时。请保持当前窗口打开，等操作结束后重新检测。"
                ) from None
            raise ElevationError("等待操作超时，结果未知，请在操作结束后重新检测。")
        if not kernel.GetExitCodeProcess(process, ctypes.byref(code)):
            raise ElevationError("无法确认授权结果，请重新检测。")
        return code.value
    finally:
        if close:
            kernel.CloseHandle(process)
