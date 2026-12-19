"""Run fixed MuMu maintenance commands with Windows consent."""

import ctypes
from ctypes import wintypes
from pathlib import Path


class ElevationError(Exception):
    pass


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
    try:
        code = wintypes.DWORD()
        if kernel.WaitForSingleObject(process, 30000) != 0:
            raise ElevationError("等待操作超时，结果未知，请稍后重新检测。")
        if not kernel.GetExitCodeProcess(process, ctypes.byref(code)):
            raise ElevationError("无法确认授权结果，请重新检测。")
        return code.value
    finally:
        kernel.CloseHandle(process)
