"""Detached software installer; source transactions use only the standard library.

Source deployments copy this module and update_runtime.py outside the checkout.
Frozen deployments run a copy of the complete old runtime outside the install.
The old code, virtualenv and frontend remain available for rollback.
"""

import bz2
import hashlib
import json
import os
import posixpath
import re
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import threading
import time
import traceback
import zipfile
from contextlib import ExitStack
from pathlib import Path, PurePosixPath

if __package__:
    from .github_download import git_environment, read_token_file, request_download
    from .update_runtime import (
        InstanceScanError,
        LockBusyError,
        automatic_update_idle,
        detached_options,
        hidden_console_options,
        instances,
        launch_environment,
        read_json,
        registered_process_alive,
        registration_key,
        submission_lock,
        task_stop_request,
        utf8_output,
        wait_for_supervisor_release,
        write_json,
    )
else:
    from github_download import git_environment, read_token_file, request_download
    from update_runtime import (
        InstanceScanError,
        LockBusyError,
        automatic_update_idle,
        detached_options,
        hidden_console_options,
        instances,
        launch_environment,
        read_json,
        registered_process_alive,
        registration_key,
        submission_lock,
        task_stop_request,
        utf8_output,
        wait_for_supervisor_release,
        write_json,
    )

MAX_PACKAGE_BYTES = 2 * 1024**3
MAX_EXTRACTED_BYTES = 8 * 1024**3
MAX_PATCH_FILE = 64 * 1024**2
NPM_LOCKFILE = "ui/package-lock.json"


class UpdateCancelled(Exception):
    """Preparation was cancelled before any instance was stopped."""


class WindowsCommandJob:
    """Contain a command and its descendants until they fully exit."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes

        class BasicLimits(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BasicLimits),
                ("IoInfo", ctypes.c_uint64 * 6),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        class Accounting(ctypes.Structure):
            _fields_ = [
                ("TotalUserTime", ctypes.c_int64),
                ("TotalKernelTime", ctypes.c_int64),
                ("ThisPeriodTotalUserTime", ctypes.c_int64),
                ("ThisPeriodTotalKernelTime", ctypes.c_int64),
                ("TotalPageFaultCount", wintypes.DWORD),
                ("TotalProcesses", wintypes.DWORD),
                ("ActiveProcesses", wintypes.DWORD),
                ("TotalTerminatedProcesses", wintypes.DWORD),
            ]

        self.ctypes, self.Accounting = ctypes, Accounting
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        for name, arguments, result in (
            ("CreateJobObjectW", [ctypes.c_void_p, wintypes.LPCWSTR], wintypes.HANDLE),
            (
                "SetInformationJobObject",
                [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD],
                wintypes.BOOL,
            ),
            (
                "QueryInformationJobObject",
                [
                    wintypes.HANDLE,
                    ctypes.c_int,
                    ctypes.c_void_p,
                    wintypes.DWORD,
                    ctypes.c_void_p,
                ],
                wintypes.BOOL,
            ),
            (
                "AssignProcessToJobObject",
                [wintypes.HANDLE, wintypes.HANDLE],
                wintypes.BOOL,
            ),
            ("TerminateJobObject", [wintypes.HANDLE, wintypes.UINT], wintypes.BOOL),
            ("CloseHandle", [wintypes.HANDLE], wintypes.BOOL),
        ):
            function = getattr(self.kernel, name)
            function.argtypes, function.restype = arguments, result
        self.resume = ctypes.WinDLL("ntdll").NtResumeProcess
        self.resume.argtypes, self.resume.restype = [wintypes.HANDLE], wintypes.LONG
        self.handle = self.kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = 0x00002000  # KILL_ON_JOB_CLOSE
        if not self.kernel.SetInformationJobObject(
            self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)
        ):
            error = ctypes.WinError(ctypes.get_last_error())
            self.kernel.CloseHandle(self.handle)
            raise error

    def start(self, process):
        # A suspended process cannot spawn before it belongs to the Job.
        if not self.kernel.AssignProcessToJobObject(self.handle, process._handle):
            raise self.ctypes.WinError(self.ctypes.get_last_error())
        status = self.resume(process._handle)
        if status:
            raise OSError(status, "无法恢复自有命令进程")

    def close(self, *, timeout=15):
        if self.handle is None:
            return
        try:
            if not self.kernel.TerminateJobObject(self.handle, 1):
                raise self.ctypes.WinError(self.ctypes.get_last_error())
            deadline = time.monotonic() + timeout
            while True:
                accounting = self.Accounting()
                if not self.kernel.QueryInformationJobObject(
                    self.handle,
                    1,
                    self.ctypes.byref(accounting),
                    self.ctypes.sizeof(accounting),
                    None,
                ):
                    raise self.ctypes.WinError(self.ctypes.get_last_error())
                if not accounting.ActiveProcesses:
                    return
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"自有命令的子进程未在 {timeout} 秒内退出")
                time.sleep(0.05)
        finally:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


class SourceChangesError(ValueError):
    """Local checkout edits that can be discarded by an explicit force update."""


def npm_lockfile_without_metadata(content):
    """Compare dependency data while ignoring npm's generated bookkeeping."""
    lockfile = json.loads(content)

    def clean_package(package):
        # These fields do not change the installed dependency graph. Do not
        # strip dependency maps: a dependency can itself be named "peer".
        for key in ("peer", "license", "funding"):
            package.pop(key, None)

    for package in lockfile.get("packages", {}).values():
        clean_package(package)

    def clean_legacy_dependencies(dependencies):
        for package in dependencies.values():
            clean_package(package)
            clean_legacy_dependencies(package.get("dependencies", {}))

    clean_legacy_dependencies(lockfile.get("dependencies", {}))
    return lockfile


def generated_npm_lockfile(git, root, env=None):
    """Return local/committed bytes only for equivalent, regular lockfiles."""
    target = Path(root) / NPM_LOCKFILE
    if target.is_symlink() or not target.is_file():
        return None
    try:
        local = target.read_bytes()
        committed = subprocess.check_output(
            [git, "show", "HEAD:" + NPM_LOCKFILE],
            cwd=root,
            env=env,
            timeout=10,
            **hidden_console_options(),
        )
        if npm_lockfile_without_metadata(local) == npm_lockfile_without_metadata(
            committed
        ):
            return local, committed
    except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
        pass
    return None


def require_clean_source(git, root, env=None, *, force=False, environment=None):
    """Check source edits without rewriting files; return generated lock changes."""
    # Exclude only untracked runtime files, including custom/nested venv names.
    # Tracked edits inside that directory still require explicit force.
    relative = None
    if environment:
        directory = Path(root) / environment
        if directory.is_relative_to(Path(root)) and directory != Path(root):
            relative = directory.relative_to(root).as_posix()
    changes = subprocess.check_output(
        [
            git,
            "-c",
            "core.quotepath=false",
            "status",
            "--porcelain",
            "--untracked-files=normal",
        ]
        + (["--", ".", ":(exclude,literal)" + relative] if relative else []),
        cwd=root,
        env=env,
        text=True,
        encoding="utf-8",
        timeout=10,
        **hidden_console_options(),
    )
    if isinstance(changes, bytes):
        changes = changes.decode("utf-8", errors="replace")
    entries = changes.rstrip().splitlines()
    if relative:
        tracked = subprocess.check_output(
            [
                git,
                "-c",
                "core.quotepath=false",
                "status",
                "--porcelain",
                "--untracked-files=no",
                "--",
                ":(literal)" + relative,
            ],
            cwd=root,
            env=env,
            text=True,
            encoding="utf-8",
            timeout=10,
            **hidden_console_options(),
        )
        entries.extend(tracked.rstrip().splitlines())
    generated = {}
    # Staged edits, deletions, renames and untracked files still require action.
    if " M " + NPM_LOCKFILE in entries:
        content = generated_npm_lockfile(git, root, env)
        if content is not None:
            generated[NPM_LOCKFILE] = content
            entries.remove(" M " + NPM_LOCKFILE)
    if entries and not force:
        preview = "\n".join(entries[:10])
        if len(entries) > 10:
            preview += f"\n……另有 {len(entries) - 10} 项"
        raise SourceChangesError(
            "源码目录有未提交修改或未跟踪文件，可自行处理或使用“强制更新”；"
            "普通更新不会覆盖这些文件：\n" + preview
        )
    return generated


def extract_archive(archive, destination, check_cancelled=lambda: None):
    """Extract official zip/tar layouts; no absolute paths or escaping links."""
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as source:
            members = source.infolist()
            if sum(m.file_size for m in members) > MAX_EXTRACTED_BYTES:
                raise ValueError("安装包解压后过大")
            for member in members:
                check_cancelled()
                name = member.filename
                path = PurePosixPath(name)
                if (
                    path.is_absolute()
                    or ".." in path.parts
                    or "\\" in name
                    or ":" in name
                    or stat.S_ISLNK(member.external_attr >> 16)
                ):
                    raise ValueError(
                        "安装包包含不支持的路径或符号链接，请使用当前 Release 安装包"
                    )
                target = destination.joinpath(*path.parts)
                if member.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with source.open(member) as src, target.open("wb") as dst:
                        while chunk := src.read(1024 * 1024):
                            check_cancelled()
                            dst.write(chunk)
                    mode = (member.external_attr >> 16) & 0o777
                    if mode:
                        target.chmod(mode)
    else:
        with tarfile.open(archive, "r:gz") as source:
            if sum(m.size for m in source.getmembers()) > MAX_EXTRACTED_BYTES:
                raise ValueError("安装包解压后过大")
            for member in source.getmembers():
                check_cancelled()
                source.extract(member, destination, filter="data")


def _bsdiff_number(raw):
    value = raw[7] & 0x7F
    for byte in raw[6::-1]:
        value = value * 256 + byte
    return -value if raw[7] & 0x80 else value


def _bounded_bzip2(raw, limit):
    try:
        decoder = bz2.BZ2Decompressor()
        data = decoder.decompress(raw, max_length=limit + 1)
    except (EOFError, OSError) as error:
        raise ValueError("差异包二进制补丁已损坏") from error
    if len(data) > limit or not decoder.eof or decoder.unused_data:
        raise ValueError("差异包二进制补丁超出大小限制")
    return data


def apply_bsdiff(base, patch, size, check_cancelled=lambda: None):
    """Apply a bounded BSDIFF40 patch using only the detached worker's stdlib."""
    if (
        len(base) > MAX_PATCH_FILE
        or len(patch) > MAX_PATCH_FILE
        or not 0 < size <= MAX_PATCH_FILE
        or len(patch) < 32
        or patch[:8] != b"BSDIFF40"
    ):
        raise ValueError("差异包二进制补丁无效")
    control_size = _bsdiff_number(patch[8:16])
    diff_size = _bsdiff_number(patch[16:24])
    output_size = _bsdiff_number(patch[24:32])
    if (
        control_size < 0
        or diff_size < 0
        or 32 + control_size + diff_size > len(patch)
        or output_size != size
    ):
        raise ValueError("差异包二进制补丁长度无效")
    control = _bounded_bzip2(patch[32 : 32 + control_size], MAX_PATCH_FILE)
    diff = _bounded_bzip2(
        patch[32 + control_size : 32 + control_size + diff_size], size
    )
    extra = _bounded_bzip2(patch[32 + control_size + diff_size :], size)
    output = bytearray(size)
    old_position = new_position = control_position = diff_position = extra_position = 0
    while new_position < size:
        check_cancelled()
        if control_position + 24 > len(control):
            raise ValueError("差异包二进制补丁控制块不完整")
        copy_size, extra_size, seek = (
            _bsdiff_number(
                control[control_position + offset : control_position + offset + 8]
            )
            for offset in (0, 8, 16)
        )
        control_position += 24
        if (
            copy_size < 0
            or extra_size < 0
            or copy_size + extra_size == 0
            and seek == 0
            or new_position + copy_size + extra_size > size
            or diff_position + copy_size > len(diff)
            or extra_position + extra_size > len(extra)
        ):
            raise ValueError("差异包二进制补丁控制块无效")
        for offset in range(copy_size):
            old_index = old_position + offset
            old_byte = base[old_index] if 0 <= old_index < len(base) else 0
            output[new_position + offset] = (
                diff[diff_position + offset] + old_byte
            ) & 0xFF
        new_position += copy_size
        diff_position += copy_size
        output[new_position : new_position + extra_size] = extra[
            extra_position : extra_position + extra_size
        ]
        new_position += extra_size
        extra_position += extra_size
        old_position += copy_size + seek
    if (
        control_position != len(control)
        or diff_position != len(diff)
        or extra_position != len(extra)
    ):
        raise ValueError("差异包二进制补丁包含多余数据")
    return bytes(output)


def apply_ota_archive(
    archive,
    installed,
    destination,
    *,
    from_version,
    to_version,
    platform,
    arch,
    check_cancelled=lambda: None,
):
    """Rebuild a complete portable installation without touching the live tree."""
    installed, destination = Path(installed), Path(destination)
    with zipfile.ZipFile(archive) as package:
        members = package.infolist()
        names = [item.filename for item in members]
        if (
            len(names) != len(set(names))
            or len(names) > 50001
            or "ota.json" not in names
        ):
            raise ValueError("差异包目录无效")
        if package.getinfo("ota.json").file_size > 16 * 1024**2:
            raise ValueError("差异包清单过大")
        manifest = json.loads(package.read("ota.json"))
        format_version = manifest.get("format") if isinstance(manifest, dict) else None
        expected = {
            "kind": "mower-ota",
            "from": from_version.split("+", 1)[0].removeprefix("v"),
            "to": to_version.removeprefix("v"),
            "platform": platform,
            "arch": arch,
        }
        if format_version not in (1, 2) or any(
            manifest.get(k) != v for k, v in expected.items()
        ):
            raise ValueError("差异包版本或平台不匹配")
        files, changed = manifest.get("files"), manifest.get("changed")
        if (
            not isinstance(files, dict)
            or not files
            or len(files) > 50000
            or not isinstance(changed, list)
            or len(changed) != len(set(changed))
            or any(name not in files for name in changed)
        ):
            raise ValueError("差异包文件清单无效")
        patches = manifest.get("patches", {}) if format_version == 2 else {}
        if (
            not isinstance(patches, dict)
            or format_version == 1
            and "patches" in manifest
            or any(name not in changed for name in patches)
        ):
            raise ValueError("差异包二进制补丁清单无效")

        def safe_path(name):
            if not isinstance(name, str) or len(name) > 1024:
                raise ValueError("差异包路径无效")
            path = PurePosixPath(name)
            if (
                path.is_absolute()
                or ".." in path.parts
                or "." in path.parts
                or "\\" in name
                or ":" in name
                or len(path.parts) < 2
                or path.parts[0] != "mower"
                or path.as_posix() != name
            ):
                raise ValueError("差异包包含非法路径")
            return Path(*path.parts)

        for name, item in files.items():
            safe_path(name)
            if not isinstance(item, dict) or item.get("type") not in (
                "file",
                "symlink",
            ):
                raise ValueError("差异包文件类型无效")
            if item["type"] == "file":
                if (
                    set(item) != {"type", "sha256", "mode"}
                    or not isinstance(item["sha256"], str)
                    or len(item["sha256"]) != 64
                    or any(c not in "0123456789abcdef" for c in item["sha256"])
                    or type(item["mode"]) is not int
                    or not 0 <= item["mode"] <= 0o777
                ):
                    raise ValueError("差异包文件摘要或权限无效")
            else:
                link = item.get("target")
                if (
                    set(item) != {"type", "target"}
                    or not isinstance(link, str)
                    or not link
                    or PurePosixPath(link).is_absolute()
                    or "\\" in link
                    or not posixpath.normpath(
                        posixpath.join(posixpath.dirname(name), link)
                    ).startswith("mower/")
                ):
                    raise ValueError("差异包符号链接无效")
        for name, item in patches.items():
            if (
                files[name]["type"] != "file"
                or not isinstance(item, dict)
                or set(item) != {"type", "base_sha256", "sha256", "size"}
                or item["type"] != "bsdiff"
                or type(item["size"]) is not int
                or not 0 < item["size"] <= MAX_PATCH_FILE
                or any(
                    not isinstance(item[key], str)
                    or not re.fullmatch(r"[0-9a-f]{64}", item[key])
                    for key in ("base_sha256", "sha256")
                )
            ):
                raise ValueError("差异包二进制补丁清单无效")
        expected_payload = {
            "payload/" + n
            for n in changed
            if files[n]["type"] == "file" and n not in patches
        }
        expected_patches = {"patch/" + n for n in patches}
        if set(names) != expected_payload | expected_patches | {"ota.json"}:
            raise ValueError("差异包内容与清单不一致")
        if (
            sum(
                package.getinfo(n).file_size
                for n in expected_payload | expected_patches
            )
            > MAX_EXTRACTED_BYTES
        ):
            raise ValueError("差异包解压后过大")
        for member in members:
            if member.flag_bits & 1 or stat.S_ISLNK(member.external_attr >> 16):
                raise ValueError("差异包包含不支持的 ZIP 条目")

        destination.mkdir(parents=True, exist_ok=True)
        total = 0
        for name, item in files.items():
            check_cancelled()
            if item["type"] == "symlink":
                continue
            relative = safe_path(name)
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if name in patches:
                source = installed / Path(*relative.parts[1:])
                if (
                    source.is_symlink()
                    or not source.is_file()
                    or not source.resolve().is_relative_to(installed.resolve())
                    or source.stat().st_size > MAX_PATCH_FILE
                ):
                    raise ValueError("本地版本与二进制补丁起点不一致")
                base = source.read_bytes()
                if hashlib.sha256(base).hexdigest() != patches[name]["base_sha256"]:
                    raise ValueError("本地版本与二进制补丁起点不一致")
                with package.open("patch/" + name) as stream:
                    delta = stream.read(MAX_PATCH_FILE + 1)
                if hashlib.sha256(delta).hexdigest() != patches[name]["sha256"]:
                    raise ValueError("差异包二进制补丁 SHA-256 校验失败")
                rebuilt = apply_bsdiff(
                    base, delta, patches[name]["size"], check_cancelled
                )
                total += len(rebuilt)
                if total > MAX_EXTRACTED_BYTES:
                    raise ValueError("差异包目标超过 8 GiB")
                if hashlib.sha256(rebuilt).hexdigest() != item["sha256"]:
                    raise ValueError("差异包目标文件 SHA-256 校验失败")
                target.write_bytes(rebuilt)
                target.chmod(item["mode"])
                continue
            source = None if name in changed else installed / Path(*relative.parts[1:])
            if source is not None and (
                source.is_symlink()
                or not source.is_file()
                or not source.resolve().is_relative_to(installed.resolve())
            ):
                raise ValueError("本地版本与差异包起点不一致")
            digest = hashlib.sha256()
            with (
                (
                    package.open("payload/" + name)
                    if source is None
                    else source.open("rb")
                ) as input_file,
                target.open("wb") as output_file,
            ):
                while chunk := input_file.read(1024 * 1024):
                    check_cancelled()
                    total += len(chunk)
                    if total > MAX_EXTRACTED_BYTES:
                        raise ValueError("差异包目标超过 8 GiB")
                    digest.update(chunk)
                    output_file.write(chunk)
            if digest.hexdigest() != item["sha256"]:
                raise ValueError("差异包目标文件 SHA-256 校验失败")
            target.chmod(item["mode"])
        for name, item in files.items():
            if item["type"] == "symlink":
                target = destination / safe_path(name)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.symlink_to(item["target"])


class Worker:
    def __init__(self, job_path):
        self.job_path = Path(job_path)
        self.job = read_json(self.job_path)
        self.work = self.job_path.parent
        self.state = Path(self.job["state_dir"])
        self.root = Path(self.job["root"])
        self.env = launch_environment({})
        if self.job.get("tool_path"):
            self.env["PATH"] = self.job["tool_path"]
        if self.job.get("proxy"):
            self.env.update(http_proxy=self.job["proxy"], https_proxy=self.job["proxy"])
        self.status = {
            "id": self.job["id"],
            "status": "running",
            "phase": "preparing",
            "message": "准备更新",
            "version": self.job["version"],
            "log_path": str(self.work / "update.log"),
        }
        self.stopped = []
        self.original = []
        self.backups = []
        self.switched = False
        self.old_commit = None
        self.old_branch = None
        self.bundle_backup = (
            self.root.with_name(f"{self.root.name}.backup-{self.job['id']}")
            if self.root.suffix == ".app"
            else self.root / f".mower-backup-{self.job['id']}"
        )
        self.replacements = []
        self.new_processes = []
        self.rolling_root = None
        self.rolling_processes = []
        self.rolling_ready = {}
        self.recovery_processes = []
        self.venv_dir = self.job.get("venv_dir", ".venv")
        self.environment = self.root / self.venv_dir
        self.source_backup_paths = [
            self.root / "ui/node_modules",
            self.root / "ui/dist",
        ]
        if not self.job.get("in_place_environment"):
            self.source_backup_paths.insert(0, self.environment)
        self.dependencies_started = False
        self.needs_lfs = False
        self.cancellable = True
        self.status["cancellable"] = True
        self.source_stage = self.work / "source"
        self.stage_attempted = False
        self.payload_ready = False
        self.verified_restart = False
        self.dependencies_changed = True
        self.wheels = None
        self.progress_servers = []

    def report(self, phase, message, status="running"):
        self.status.update(
            phase=phase, message=message, status=status, updated_at=time.time()
        )
        write_json(self.state / "status.json", self.status)
        print(message, flush=True)

    def check_cancelled(self):
        if self.cancellable and (self.state / "active/cancel.json").exists():
            raise UpdateCancelled("已取消更新，当前实例继续运行")

    def prepare_rolling(self):
        """准备可独立运行的目标版本。旧版实例清空前不改动安装目录。"""
        if self.job.get("automatic"):
            return
        apps = [r for r in instances(self.state) if r["kind"] == "instance"]
        if len(apps) < 2 or not any(r.get("running_trade_order") for r in apps):
            return

        source = self.job["deployment"] == "source"
        mac = self.root.suffix == ".app"
        payload = self.source_stage if source else self.prepared
        internal = (
            payload
            if source
            else payload / ("Contents/Resources" if mac else "_internal")
        )
        marker = internal / "arknights_mower/utils/update_runtime.py"
        if (
            not marker.is_file()
            or b"ROLLING_UPDATE_PROTOCOL = 1" not in marker.read_bytes().splitlines()
        ):
            return

        self.report("preparing", "准备滚动更新，当前实例继续运行")
        directory = self.work / "rolling"
        program = directory / ("mower.app" if mac else "mower")
        shutil.copytree(
            payload,
            program,
            symlinks=True,
            copy_function=self.copy_package_file,
            ignore=shutil.ignore_patterns(".git", "node_modules", "__pycache__")
            if source
            else None,
        )
        if source:
            self.rolling_python = self.job["python"]
            if self.dependencies_changed:
                venv = directory / "venv"
                self.create_environment(venv)
                self.rolling_python = str(
                    venv
                    / (
                        "Scripts/python.exe"
                        if sys.platform == "win32"
                        else "bin/python"
                    )
                )
                self.install_dependencies(
                    prepared=True, python=self.rolling_python, cwd=program
                )
        elif mac:
            self.verify_macos_signature(program)
        value = directory.lstat()
        write_json(
            self.work / "rolling-copy.json",
            {
                "id": self.job["id"],
                "root": str(self.root),
                "identity": [value.st_dev, value.st_ino],
            },
        )
        self.rolling_root = program

    def wait_for_trade_orders(self):
        """手动更新时让所有实例继续运行，避免其他实例在等待期间错过跑单。"""
        if self.job.get("automatic"):
            return
        waiting = False
        while any(
            record["kind"] == "instance" and record.get("running_trade_order")
            for record in instances(self.state)
        ):
            self.check_cancelled()
            if not waiting:
                self.order_deadline = time.monotonic() + 15 * 60
                self.report(
                    "waiting_orders",
                    "等待跑单和原班恢复完成，所有实例继续运行",
                )
                waiting = True
            if (
                read_json(self.state / "active/force-restart.json", {}).get("id")
                == self.job["id"]
            ):
                return
            if time.monotonic() >= self.order_deadline:
                self.confirm_or_expire_order_wait(self.order_deadline)
                return
            time.sleep(0.5)

    def confirm_or_expire_order_wait(self, deadline):
        """超时与强制确认共用提交锁，先受理的确认必须生效。"""
        active = self.state / "active"
        while True:
            try:
                with submission_lock(self.state):
                    if (
                        read_json(active / "force-restart.json", {}).get("id")
                        == self.job["id"]
                    ):
                        return
                    write_json(active / "orders-expired.json", {"id": self.job["id"]})
                    raise RuntimeError("等待跑单结束超过 15 分钟，已取消安装")
            except LockBusyError:
                if time.monotonic() >= deadline + 5:
                    raise
                time.sleep(0.05)

    def begin_install(self):
        # Serialize the last cancellation check with the authenticated API.
        deadline = time.monotonic() + 5
        while True:
            try:
                with submission_lock(self.state):
                    self.check_cancelled()
                    # 最后一单结束与用户确认可能同时发生。持锁读取，确保已受理的确认生效。
                    self.force_restart = (
                        not self.job.get("automatic")
                        and read_json(self.state / "active/force-restart.json", {}).get(
                            "id"
                        )
                        == self.job["id"]
                    )
                    self.cancellable = False
                    self.status["cancellable"] = False
                    if getattr(self, "rolling_root", None):
                        write_json(
                            self.state / "active/rolling.json", {"id": self.job["id"]}
                        )
                        self.report(
                            "waiting_orders",
                            "正在滚动更新，跑单实例将在收单并恢复原班后重启",
                        )
                    else:
                        write_json(
                            self.state / "active/installing.json",
                            {"id": self.job["id"]},
                        )
                        self.report("prepared", "准备完成，开始保存任务并重启全部实例")
                return
            except ValueError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)

    def github_token(self):
        return read_token_file(self.job.get("network_settings_path"))

    def run_command(
        self,
        args,
        cwd=None,
        timeout=1800,
        env=None,
        cancellable=True,
        github_auth=False,
    ):
        if cancellable:
            self.check_cancelled()
        environment = self.env if env is None else env
        if github_auth:
            command = list(map(str, args))
            if command[0] != self.job.get("git") or not (
                command[1:2] == ["fetch"] or command[1:3] == ["lfs", "fetch"]
            ):
                raise ValueError("GitHub 认证仅用于 Git fetch 和 Git LFS fetch")
            environment = git_environment(environment, self.github_token())
        # Commands and arguments are fixed by the installer. Never use shell=True.
        print("执行：" + " ".join(map(str, args)), flush=True)
        with ExitStack() as cleanup:
            windows_job = None
            options = detached_options()
            if sys.platform == "win32":
                windows_job = WindowsCommandJob()
                cleanup.callback(windows_job.close)
                options["creationflags"] |= 0x00000004  # CREATE_SUSPENDED
            process = subprocess.Popen(
                list(map(str, args)),
                cwd=cwd or self.root,
                env=environment,
                stdin=subprocess.DEVNULL,
                **options,
            )
            if windows_job is not None:
                try:
                    windows_job.start(process)
                except BaseException:
                    process.kill()
                    process.wait(timeout=15)
                    raise
            try:
                deadline = time.monotonic() + timeout
                while True:
                    if cancellable:
                        self.check_cancelled()
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(args, timeout)
                    try:
                        code = process.wait(timeout=min(0.25, remaining))
                        break
                    except subprocess.TimeoutExpired:
                        continue
            except (subprocess.TimeoutExpired, UpdateCancelled):
                # Stop only the owned tree, including npm/cmd grandchildren.
                if windows_job is not None:
                    windows_job.close()
                else:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                process.wait(timeout=15)
                raise
            if code:
                raise subprocess.CalledProcessError(code, args)

    def git_output(self, *args, cwd=None):
        return subprocess.check_output(
            [self.job["git"], *args],
            cwd=cwd or self.root,
            env=self.env,
            text=True,
            encoding="utf-8",
            timeout=60,
            **hidden_console_options(),
        ).strip()

    def prepare_source(self):
        require_clean_source(
            self.job["git"],
            self.root,
            self.env,
            force=self.job.get("force", False),
            environment=self.job.get("source_environment", self.venv_dir),
        )
        self.old_commit = self.git_output("rev-parse", "HEAD")
        self.old_branch = self.git_output("branch", "--show-current")
        write_json(
            self.work / "recovery.json",
            {
                "root": str(self.root),
                "old_commit": self.old_commit,
                "old_branch": self.old_branch,
                "original_python": self.job.get(
                    "original_python", self.job.get("python")
                ),
                "python": self.job.get("python"),
                "backups": [
                    {
                        "target": str(target),
                        "backup": str(self.work / f"runtime-{index}.backup"),
                    }
                    for index, target in enumerate(self.source_backup_paths)
                ],
            },
        )
        self.report("downloading", "获取目标源码")
        if self.job.get("source_prs"):
            raise ValueError("已取消多 PR 合并，请刷新页面后重新选择一个 PR")
        if self.job.get("source_pr"):
            self.fetch_source(
                "refs/heads/" + self.job["source_branch"], self.job["base_commit"]
            )
            self.fetch_source(self.job["ref"], self.job["head_commit"])
            self.merge_source_pull()
        else:
            self.fetch_source(self.job["ref"], self.job["commit"])
        try:
            self.git_output(
                "cat-file",
                "-e",
                self.job["commit"] + ":arknights_mower/utils/update_runtime.py",
            )
        except subprocess.CalledProcessError as exc:
            raise ValueError(
                "目标版本尚未包含软件更新与实例恢复功能，请等待包含此功能的版本发布；当前程序未停止"
            ) from exc
        self.needs_lfs = self.target_uses_lfs()
        if self.needs_lfs:
            try:
                self.run_command([self.job["git"], "lfs", "version"], timeout=10)
            except (OSError, subprocess.SubprocessError) as exc:
                raise ValueError(
                    "目标版本使用 Git LFS，请安装 Git LFS 并确保启动环境可以运行 git lfs；当前实例尚未停止"
                ) from exc
            self.run_command(
                [
                    self.job["git"],
                    "lfs",
                    "fetch",
                    self.job.get("source_url", "origin"),
                    *(
                        [self.job["base_commit"], self.job["head_commit"]]
                        if self.job.get("source_pr")
                        else [self.job["commit"]]
                    ),
                ],
                github_auth=True,
            )
            if self.stage_attempted:
                self.run_command(
                    [self.job["git"], "lfs", "checkout"], cwd=self.source_stage
                )

    def fetch_source(self, ref, expected):
        self.run_command(
            [
                self.job["git"],
                "fetch",
                "--no-tags",
                self.job.get("source_url", "origin"),
                ref,
            ],
            github_auth=True,
        )
        if self.git_output("rev-parse", "FETCH_HEAD^{commit}") != expected:
            raise ValueError("远端版本已改变，请重新检查更新")

    def merge_source_pull(self):
        self.report(
            "preparing",
            f"在临时工作目录合并 PR #{self.job['source_pr']}，当前实例继续运行",
        )
        # Share the existing object database. No temporary clone or history fetch.
        # LFS content is fetched only after the merged tree has been validated.
        git = [
            self.job["git"],
            "-c",
            f"core.hooksPath={self.work / 'no-hooks'}",
            "-c",
            "filter.lfs.process=",
            "-c",
            "filter.lfs.smudge=",
            "-c",
            "filter.lfs.clean=",
            "-c",
            "filter.lfs.required=false",
            "-c",
            "rerere.enabled=false",
        ]
        self.stage_attempted = True
        self.run_command(
            [
                *git,
                "worktree",
                "add",
                "--detach",
                self.source_stage,
                self.job["base_commit"],
            ]
        )
        environment = {
            **self.env,
            "GIT_AUTHOR_NAME": "Mower",
            "GIT_AUTHOR_EMAIL": "mower@localhost",
            "GIT_COMMITTER_NAME": "Mower",
            "GIT_COMMITTER_EMAIL": "mower@localhost",
        }
        try:
            self.run_command(
                [
                    *git,
                    "merge",
                    "--no-ff",
                    "--no-edit",
                    "--no-gpg-sign",
                    "--no-verify-signatures",
                    "-m",
                    f"Merge PR #{self.job['source_pr']} for Mower update",
                    self.job["head_commit"],
                ],
                cwd=self.source_stage,
                env=environment,
            )
        except subprocess.CalledProcessError as exc:
            conflicts = self.git_output(
                "diff", "--name-only", "--diff-filter=U", cwd=self.source_stage
            )
            if conflicts:
                raise ValueError(
                    f"PR #{self.job['source_pr']} 与目标分支存在合并冲突，当前实例未停止：\n{conflicts}"
                ) from exc
            raise ValueError(
                f"PR #{self.job['source_pr']} 合并失败，请查看日志；当前实例未停止"
            ) from exc
        self.job["commit"] = self.git_output("rev-parse", "HEAD", cwd=self.source_stage)
        self.job["version"] = "PR@" + self.job["commit"][:7]
        self.status["version"] = self.job["version"]
        write_json(self.job_path, self.job)
        self.report("preparing", "PR 合并完成：" + self.job["commit"])

    def ensure_installer(self):
        if self.job.get("in_place_environment"):
            self.report("preparing", "检查当前 Python 环境的依赖安装工具")
            try:
                if self.job.get("uv"):
                    self.run_command([self.job["uv"], "--version"], timeout=30)
                else:
                    if self.job.get("pip_available") is False:
                        self.run_command(
                            [self.job["python"], "-m", "ensurepip"], timeout=60
                        )
                    self.run_command(
                        [self.job["python"], "-m", "pip", "--version"], timeout=30
                    )
            except (OSError, subprocess.SubprocessError) as exc:
                raise ValueError(
                    "当前 Python 无法使用依赖安装工具，请查看日志，为此解释器安装 pip 或在启动路径中提供 uv；当前实例尚未停止"
                ) from exc

    def prepare_source_payload(self):
        self.report("preparing", "在临时目录准备目标版本，当前实例继续运行")
        if not self.stage_attempted:
            self.stage_attempted = True
            self.run_command(
                [
                    self.job["git"],
                    "worktree",
                    "add",
                    "--detach",
                    self.source_stage,
                    self.job["commit"],
                ]
            )
        # Only reuse an environment for unchanged, ordinary index requirements.
        # Local paths, included files and VCS requirements need fresh resolution.
        requirements = self.source_stage / "requirements.in"
        current = self.root / "requirements.in"
        lines = requirements.read_text(encoding="utf-8").splitlines()
        simple = all(
            not line.strip()
            or line.lstrip().startswith("#")
            or (
                not line.lstrip().startswith(("-", ".", "/"))
                and not any(char in line for char in ("/", "@", "\\"))
            )
            for line in lines
        )
        inputs = self.git_output(
            "diff", "--name-only", self.old_commit, self.job["commit"]
        )
        changed_inputs = any(
            Path(name).name in ("pyproject.toml", "setup.py", "setup.cfg", "uv.lock")
            or Path(name).name.startswith("requirements")
            for name in inputs.splitlines()
        )
        self.dependencies_changed = not (
            simple
            and not changed_inputs
            and current.is_file()
            and current.read_bytes() == requirements.read_bytes()
        )
        if self.dependencies_changed:
            self.report("dependencies", "下载并准备 Python 依赖，当前实例继续运行")
            self.ensure_installer()
            python = self.job["python"]
            if self.job.get("uv"):
                temporary_env = self.work / "dependency-tools"
                self.run_command(
                    [self.job["uv"], "venv", "--python", python, temporary_env]
                )
                python = temporary_env / (
                    "Scripts/python.exe" if sys.platform == "win32" else "bin/python"
                )
                # uv has no download command. An isolated environment warms its
                # cache without modifying the currently running interpreter.
                self.run_command(
                    [
                        self.job["uv"],
                        "pip",
                        "install",
                        "--python",
                        python,
                        "-r",
                        "requirements.in",
                    ],
                    cwd=self.source_stage,
                    env=self.pip_environment(),
                )
            else:
                self.wheels = self.work / "wheels"
                self.run_command(
                    [
                        python,
                        "-m",
                        "pip",
                        "wheel",
                        "-r",
                        "requirements.in",
                        "--wheel-dir",
                        self.wheels,
                    ],
                    cwd=self.source_stage,
                    env=self.pip_environment(),
                )
                # Install the resolved wheels offline, including direct-URL
                # requirements, rather than fetching those URLs a second time.
                from email.parser import BytesParser

                resolved = []
                for wheel in self.wheels.glob("*.whl"):
                    with zipfile.ZipFile(wheel) as archive:
                        name = next(
                            name
                            for name in archive.namelist()
                            if name.endswith(".dist-info/METADATA")
                        )
                        metadata = BytesParser().parsebytes(archive.read(name))
                        resolved.append(f"{metadata['Name']}=={metadata['Version']}")
                (self.work / "resolved-requirements.txt").write_text(
                    "\n".join(resolved), encoding="utf-8"
                )
        else:
            self.report("dependencies", "Python 依赖清单未变化，保留当前环境")
        self.report("building", "安装前端依赖并构建页面，当前实例继续运行")
        ui = self.source_stage / "ui"
        self.run_command(
            [
                self.job["npm"],
                "ci" if (ui / "package-lock.json").is_file() else "install",
            ],
            cwd=ui,
        )
        self.run_command([self.job["npm"], "run", "build"], cwd=ui)
        self.payload_ready = True

    def cleanup_preparation(self):
        if not self.rolling_processes and (self.work / "rolling").exists():
            shutil.rmtree(self.work / "rolling", ignore_errors=True)
        if self.stage_attempted or self.source_stage.exists():
            try:
                self.run_command(
                    [
                        self.job["git"],
                        "worktree",
                        "remove",
                        "--force",
                        "--force",
                        self.source_stage,
                    ],
                    timeout=120,
                    cancellable=False,
                )
            except subprocess.CalledProcessError:
                # Git removes the worktree registration even when Windows still
                # holds a directory handle during teardown. Retrying git remove
                # then fails with "not a working tree"; clean only our staging
                # directory and give those handles a bounded time to close.
                if sys.platform == "win32" and self.source_stage.is_dir():
                    deadline = time.monotonic() + 5
                    while self.source_stage.exists():
                        try:
                            shutil.rmtree(self.source_stage)
                        except OSError as exc:
                            if (
                                getattr(exc, "winerror", None) not in {5, 32, 33}
                                or time.monotonic() >= deadline
                            ):
                                traceback.print_exc()
                                break
                            time.sleep(0.1)
                else:
                    traceback.print_exc()
            except Exception:
                traceback.print_exc()
        for path in (
            self.work / "dependency-tools",
            self.work / "wheels",
            self.work / "payload",
            getattr(self, "prepared", None),
        ):
            if path and path.exists():
                shutil.rmtree(path, ignore_errors=True)
        if self.job["deployment"] == "release" and self.status["status"] == "cancelled":
            (self.work / self.job["asset"]["name"]).unlink(missing_ok=True)

    def create_environment(self, target=None):
        args = [self.job["base_python"], "-m", "venv"]
        if self.job.get("system_site_packages"):
            args.append("--system-site-packages")
        args.append(str(target or self.environment))
        self.run_command(args)

    def target_uses_lfs(self):
        commit = self.job["commit"]
        paths = self.git_output("ls-tree", "-r", "--name-only", "-z", commit)
        for path in paths.split("\0"):
            if PurePosixPath(path).name != ".gitattributes":
                continue
            contents = self.git_output("show", f"{commit}:{path}")
            for line in contents.splitlines():
                if (
                    not line.lstrip().startswith("#")
                    and "filter=lfs" in line.split()[1:]
                ):
                    return True
        return False

    def prepare_full_package(self, payload_dir):
        asset = self.job["asset"]
        package = self.work / asset["name"]
        manual = self.job.get("manual") is True
        self.report(
            "downloading",
            "准备上传的安装包" if manual else "下载 Release 安装包",
        )
        if not package.exists():
            if manual:
                raise ValueError("上传的安装包不存在，请重新上传")
            # Release workers retain the complete old runtime, including SOCKS
            # dependencies. Source workers never execute this branch.
            import requests

            proxy = self.job.get("proxy")
            with (
                request_download(
                    requests,
                    "get",
                    asset["url"],
                    proxy=self.job.get("github_proxy", ""),
                    token=self.github_token(),
                    headers={"User-Agent": "Mower-Software-Update"},
                    proxies={"http": proxy, "https": proxy} if proxy else None,
                    stream=True,
                    timeout=(10, 10),
                )[0] as response,
                package.open("wb") as out,
            ):
                size = 0
                for chunk in response.iter_content(64 * 1024):
                    self.check_cancelled()
                    size += len(chunk)
                    if size > MAX_PACKAGE_BYTES:
                        raise ValueError("安装包超过 2 GiB 限制")
                    out.write(chunk)
                    self.status.update(current=size, total=asset.get("size", 0))
        if not manual or asset.get("sha256"):
            digest = hashlib.sha256()
            with package.open("rb") as stream:
                while chunk := stream.read(1024 * 1024):
                    self.check_cancelled()
                    digest.update(chunk)
            if digest.hexdigest() != asset["sha256"]:
                raise ValueError("SHA-256 校验失败，未安装")
        self.check_cancelled()
        self.report("extracting", "解压并验证安装包")
        if package.suffix == ".dmg":
            mount = self.work / "mount"
            mount.mkdir()
            try:
                self.run_command(
                    [
                        "/usr/bin/hdiutil",
                        "attach",
                        "-readonly",
                        "-nobrowse",
                        "-mountpoint",
                        mount,
                        package,
                    ],
                    cwd=self.work,
                    timeout=120,
                )
                app = mount / "mower.app"
                if not (app / "Contents/MacOS/mower").is_file():
                    raise ValueError("DMG 中未找到 mower.app")
                shutil.copytree(
                    app,
                    payload_dir / "mower.app",
                    symlinks=True,
                    copy_function=self.copy_package_file,
                )
            finally:
                self.run_command(
                    ["/usr/bin/hdiutil", "detach", mount],
                    cwd=self.work,
                    timeout=120,
                    cancellable=False,
                )
        else:
            extract_archive(package, payload_dir, self.check_cancelled)

    def prepare_ota(self, payload_dir):
        asset = self.job["ota_asset"]
        package = self.work / asset["name"]
        manual = self.job.get("manual") is True
        self.report(
            "downloading",
            "准备上传的 OTA 差异包" if manual else "下载跨版本 OTA 差异包",
        )
        with ExitStack() as stack:
            if manual:
                if not package.is_file():
                    raise ValueError("上传的 OTA 差异包不存在，请重新上传")
                stream = stack.enter_context(package.open("rb"))
                chunks = iter(lambda: stream.read(64 * 1024), b"")
                out = None
            else:
                import requests

                proxy = self.job.get("proxy")
                response, _ = request_download(
                    requests,
                    "get",
                    asset["url"],
                    proxy=self.job.get("github_proxy", ""),
                    token=self.github_token(),
                    headers={"User-Agent": "Mower-Software-Update"},
                    proxies={"http": proxy, "https": proxy} if proxy else None,
                    stream=True,
                    timeout=(10, 10),
                )
                stack.enter_context(response)
                out = stack.enter_context(package.open("wb"))
                chunks = response.iter_content(64 * 1024)
            size = 0
            digest = hashlib.sha256()
            for chunk in chunks:
                self.check_cancelled()
                size += len(chunk)
                if size > MAX_PACKAGE_BYTES:
                    raise ValueError("OTA 包超过 2 GiB 限制")
                if out is not None:
                    out.write(chunk)
                digest.update(chunk)
                self.status.update(current=size, total=asset["size"])
        if size != asset["size"] or digest.hexdigest() != asset["sha256"]:
            raise ValueError("OTA 包大小或 SHA-256 校验失败")
        self.report("extracting", "按当前版本重建并校验完整程序")
        apply_ota_archive(
            package,
            self.root,
            payload_dir,
            from_version=self.job["current_version"],
            to_version=self.job["version"],
            platform=asset["platform"],
            arch=asset["arch"],
            check_cancelled=self.check_cancelled,
        )
        executable = (
            payload_dir
            / "mower"
            / ("mower.exe" if sys.platform == "win32" else "mower")
        )
        if (
            not executable.is_file()
            or not (
                payload_dir / "mower/_internal/arknights_mower/utils/update_runtime.py"
            ).is_file()
        ):
            raise ValueError("OTA 重建的程序结构不完整")

    def prepare_package(self):
        payload_dir = self.work / "payload"
        shutil.rmtree(payload_dir, ignore_errors=True)
        if self.job.get("ota_asset") and self.job.get("manual") is True:
            # Uploaded OTA packages must remain entirely offline. A mismatch
            # leaves the live installation intact instead of fetching a full ZIP.
            self.prepare_ota(payload_dir)
        elif self.job.get("ota_asset"):
            try:
                self.prepare_ota(payload_dir)
            except UpdateCancelled:
                raise
            except Exception as exc:
                # A damaged or mismatched base never stops the old application.
                self.report("downloading", f"OTA 不可用（{exc}），改用完整安装包")
                shutil.rmtree(payload_dir, ignore_errors=True)
        if not payload_dir.exists():
            self.prepare_full_package(payload_dir)
        if self.root.suffix == ".app":
            payload = payload_dir / "mower.app"
            executable = payload / "Contents/MacOS/mower"
        else:
            payload = payload_dir / "mower"
            executable = payload / ("mower.exe" if sys.platform == "win32" else "mower")
        if not executable.is_file() or (
            self.root.suffix != ".app" and not (payload / "_internal").is_dir()
        ):
            raise ValueError("安装包结构不受支持：未找到完整 Mower 运行环境")
        package_root = payload / (
            "Contents/Resources" if self.root.suffix == ".app" else "_internal"
        )
        if not (package_root / "arknights_mower/utils/update_runtime.py").is_file():
            raise ValueError(
                "此安装包尚未包含软件更新与实例恢复功能，请手动安装或等待新版；当前程序未停止"
            )
        # Prepare on the same filesystem as the installation for atomic renames.
        self.prepared = (
            self.root.with_name(f"{self.root.name}.new-{self.job['id']}")
            if self.root.suffix == ".app"
            else self.root / f".mower-new-{self.job['id']}"
        )
        shutil.rmtree(self.prepared, ignore_errors=True)
        shutil.copytree(
            payload, self.prepared, symlinks=True, copy_function=self.copy_package_file
        )
        if any(record["kind"] == "manager" for record in instances(self.state)):
            manager = (
                self.prepared / "Contents/MacOS/manager"
                if self.root.suffix == ".app"
                else self.prepared
                / ("多开管理器.exe" if sys.platform == "win32" else "多开管理器")
            )
            if not manager.is_file():
                raise ValueError("目标安装包缺少正在运行的多开管理器，当前实例尚未停止")
        if self.root.suffix == ".app":
            self.verify_macos_signature(self.prepared)

    def copy_package_file(self, source, target):
        self.check_cancelled()
        return shutil.copy2(source, target)

    def verify_macos_signature(self, bundle):
        self.report("verifying", "检查 macOS 程序签名完整性")
        try:
            self.run_command(
                ["/usr/bin/codesign", "--verify", "--deep", "--strict", bundle],
                cwd=self.work,
                timeout=120,
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise ValueError(
                "macOS 安装包签名完整性检查失败，当前实例尚未停止；"
                "请重新下载官方安装包。签名有效也不代表已通过 Apple 公证或 Gatekeeper 信任检查。"
            ) from error

    def stop_instances(self):
        rolling = bool(getattr(self, "rolling_root", None))
        if not rolling:
            self.report(
                "stopping",
                "保存任务状态并关闭同一安装目录下的 Mower 实例与共享 OCR 进程",
            )
        self.original = instances(self.state)
        if self.job.get("automatic") and not automatic_update_idle(self.original):
            self.original = []
            (self.state / "auto-check.json").unlink(missing_ok=True)
            raise UpdateCancelled(
                "实例已开始执行任务，取消本次自动更新，空闲后重新检查"
            )
        if not any(r["kind"] in {"instance", "manager"} for r in self.original):
            raise ValueError(
                "未找到可恢复的应用，请从桌面启动器或多开管理器打开 Mower 后重试"
            )
        write_json(self.work / "instances-before.json", self.original)

        force_restart = not self.job.get("automatic") and getattr(
            self, "force_restart", False
        )

        def request_shutdown(records):
            for record in records:
                request = {"job": self.job["id"]}
                if self.job.get("automatic"):
                    request["idle_only"] = True
                elif force_restart:
                    request["force_restart"] = True
                write_json(self.state / "shutdown" / f"{record['id']}.json", request)

        # 手动更新也先等实例退出，跑单确认和原班恢复期间仍需共享 OCR。
        applications = [r for r in self.original if r["kind"] == "instance"]
        remaining = [r for r in self.original if r["kind"] != "instance"]
        if rolling and len({registration_key(r) for r in applications}) != len(
            applications
        ):
            raise RuntimeError("实例身份重复，无法分别重启")
        request_shutdown(applications)
        collecting_ocr = rolling
        started = time.monotonic()
        deadline = started + 90
        waiting = False
        while time.monotonic() < deadline:
            self.stopped = [r for r in self.original if not registered_process_alive(r)]
            if rolling:
                if (
                    not force_restart
                    and read_json(self.state / "active/force-restart.json", {}).get(
                        "id"
                    )
                    == self.job["id"]
                ):
                    force_restart = True
                    request_shutdown([r for r in applications if r not in self.stopped])
                    deadline = time.monotonic() + 90
                self.roll_released(applications, deadline)
            if (
                not force_restart
                and not self.job.get("automatic")
                and any(
                    r not in self.stopped
                    and read_json(self.state / "instances" / f"{r['id']}.json", {}).get(
                        "running_trade_order"
                    )
                    for r in applications
                )
            ):
                if not waiting and not rolling:
                    self.report("stopping", "等待正在执行的跑单和原班恢复完成")
                    waiting = True
                order_deadline = getattr(self, "order_deadline", started + 15 * 60)
                if time.monotonic() >= order_deadline:
                    self.confirm_or_expire_order_wait(order_deadline)
                    force_restart = True
                    request_shutdown([r for r in applications if r not in self.stopped])
                deadline = time.monotonic() + 90
            if (collecting_ocr or remaining) and all(
                r in self.stopped for r in applications
            ):
                if collecting_ocr:
                    try:
                        with submission_lock(self.state):
                            write_json(
                                self.state / "active/installing.json",
                                {"id": self.job["id"]},
                            )
                    except LockBusyError:
                        time.sleep(0.1)
                        continue
                    collecting_ocr = False
                    self.report("stopping", "旧版实例已退出，核对新版实例")
                    # 旧实例等单时可能按需启动 OCR。封闭准入后补入名单，保留新版服务。
                    known = {r["id"] for r in self.original}
                    late = [
                        r
                        for r in instances(self.state)
                        if r["kind"] in {"ocr-service", "ocr-worker"}
                        and r["id"] not in known
                        and r.get("rolling_job") != self.job["id"]
                    ]
                    self.original.extend(late)
                    remaining.extend(late)
                request_shutdown(remaining)
                remaining = []
            if len(self.stopped) == len(self.original):
                for record in self.original:
                    if not rolling or record["kind"] != "instance":
                        wait_for_supervisor_release(record, deadline)
                if rolling:
                    while not self.rolling_instances_ready():
                        time.sleep(0.5)
                return
            time.sleep(0.5)
        raise RuntimeError(
            "部分 Mower 实例或共享 OCR 进程未能在 90 秒内退出，已取消安装。"
            "请检查正在执行的任务后重试"
        )

    def roll_released(self, applications, deadline):
        """每个原进程只交接一次，不等待同批其他实例收单。"""
        for record in applications:
            key = registration_key(record)
            if record not in self.stopped or key in self.rolling_ready:
                continue
            wait_for_supervisor_release(record, deadline)
            self.restart([record], verify=False, rolling=True)
            self.rolling_ready[key] = time.monotonic() + 120
            self.report(
                "waiting_orders",
                f"滚动更新已启动 {len(self.rolling_ready)}/{len(applications)} 个新版实例，等待其余实例退出",
            )
        if self.rolling_ready:
            self.rolling_instances_ready()

    def rolling_instances_ready(self):
        ready = {
            registration_key(r)
            for r in instances(self.state)
            if r.get("ready")
            and r.get("rolling_job") == self.job["id"]
            and r.get("restart_job") == self.job["id"]
        }
        missing = self.rolling_ready.keys() - ready
        if any(time.monotonic() >= self.rolling_ready[key] for key in missing):
            raise RuntimeError("滚动更新实例未就绪，准备恢复原版本")
        return not missing

    def released_recovery_records(self):
        released = []
        blocked = 0
        for record in self.stopped:
            if record["kind"] not in {"instance", "manager"}:
                continue
            try:
                wait_for_supervisor_release(record, time.monotonic())
            except (OSError, RuntimeError):
                traceback.print_exc()
                blocked += 1
            else:
                released.append(record)
        return released, blocked

    def install_source(self):
        # Recheck after shutdown: the checkout may have been edited during fetch.
        force = self.job.get("force", False)
        generated = require_clean_source(
            self.job["git"],
            self.root,
            self.env,
            force=force,
            environment=self.job.get("source_environment", self.venv_dir),
        )
        if self.git_output("rev-parse", "HEAD") != self.old_commit:
            raise ValueError("更新准备期间源码发生变化，已取消安装")
        if not force:
            for relative, (local, committed) in generated.items():
                target = self.root / relative
                if target.is_symlink() or target.read_bytes() != local:
                    raise ValueError(f"更新准备期间 {relative} 发生变化，已取消安装")
                # npm's metadata is regenerated; dependency changes never enter
                # this path. Keep checks and fetch strictly read-only.
                target.write_bytes(committed)
        self.report("installing", "切换源码，保留原提交和前端用于失败恢复")
        for index, target in enumerate(self.source_backup_paths):
            if target == self.environment and not self.dependencies_changed:
                continue
            if target.exists():
                backup = self.work / f"runtime-{index}.backup"
                shutil.move(str(target), backup)
                self.backups.append((target, backup))
        self.switched = True
        if force:
            self.report("installing", "强制更新：覆盖本地源码改动，不备份本地修改")
            # Detach first so resetting does not move the user's original branch.
            # reset --hard also replaces untracked files in the target's way;
            # unrelated untracked/ignored runtime files are not globally cleaned.
            self.run_command([self.job["git"], "switch", "--detach", self.old_commit])
            self.run_command([self.job["git"], "reset", "--hard", self.job["commit"]])
        else:
            self.run_command(
                [self.job["git"], "switch", "--detach", self.job["commit"]]
            )
        if self.needs_lfs:
            self.run_command([self.job["git"], "lfs", "checkout"])
        if self.dependencies_changed:
            self.report("dependencies", "安装已准备的 Python 依赖")
            if not self.job.get("in_place_environment"):
                self.create_environment()
            self.dependencies_started = True
            self.install_dependencies(prepared=self.payload_ready)
        if self.payload_ready:
            self.report("installing", "应用已构建的前端页面")
            for name in ("node_modules", "dist"):
                staged = self.source_stage / "ui" / name
                if staged.exists():
                    shutil.move(str(staged), self.root / "ui" / name)
        else:
            raise RuntimeError("目标版本尚未准备完成")

    def pip_environment(self):
        env = self.env.copy()
        if (self.work / "socks.py").is_file():
            # A fresh venv has pip but no PySocks yet. The staged module lets
            # pip download its own SOCKS dependency without using a direct route.
            env["PYTHONPATH"] = os.pathsep.join(
                filter(None, (str(self.work), env.get("PYTHONPATH")))
            )
        return env

    def install_dependencies(self, *, prepared=False, python=None, cwd=None):
        python = python or self.job["python"]
        if self.job.get("uv"):
            command = [self.job["uv"], "pip", "install", "--python", python]
        else:
            command = [python, "-m", "pip", "install"]
        arguments = ["-r", "requirements.in"]
        if prepared:
            if self.wheels:
                arguments = [
                    "--no-index",
                    "--find-links",
                    self.wheels,
                    "-r",
                    self.work / "resolved-requirements.txt",
                ]
            elif self.job.get("uv"):
                arguments = ["--offline", *arguments]
        self.run_command(command + arguments, env=self.pip_environment(), cwd=cwd)

    def install_package(self):
        self.report("installing", "替换程序，保留用户数据和原版本")
        write_json(
            self.work / "recovery.json",
            {
                "root": str(self.root),
                "backup": str(self.bundle_backup),
                "deployment": "release",
            },
        )
        if self.root.suffix == ".app":
            os.replace(self.root, self.bundle_backup)
            try:
                os.replace(self.prepared, self.root)
            except Exception:
                os.replace(self.bundle_backup, self.root)
                raise
        else:
            # Portable packages contain only these owned paths. Config, databases,
            # instances, MAA and other user directories stay exactly where they are.
            owned = (
                "_internal",
                "mower",
                "mower.exe",
                "多开管理器",
                "多开管理器.exe",
                "manager",
            )
            self.bundle_backup.mkdir()
            for name in owned:
                old = self.root / name
                new = self.prepared / name
                if not old.exists() and not new.exists():
                    continue
                backup = self.bundle_backup / name
                if old.exists():
                    os.replace(old, backup)
                self.replacements.append((old, backup))
                if new.exists():
                    os.replace(new, old)

    def command_for(self, record, *, recovery=False, rolling=False):
        if self.job["deployment"] == "source" and (
            rolling or record.get("rolling_job")
        ):
            # 上一次分批启动的实例登记的是副本路径，常规重启和回滚均回到安装目录。
            root = self.rolling_root if rolling else self.root
            args = (
                record["argv"][1:]
                if record.get("argv")
                else [record["space"], record["name"]]
            )
            return [
                self.rolling_python if rolling else self.job["python"],
                str(root / "webview_ui.py"),
                *args,
            ]
        if self.job["deployment"] == "source":
            if recovery and record.get("argv"):
                return [
                    record.get("executable") or self.job["original_python"],
                    *record["argv"],
                ]
            if record.get("argv"):
                return [self.job["python"], *record["argv"]]
            return [
                self.job["python"],
                str(
                    self.root
                    / ("manager.py" if record["kind"] == "manager" else "webview_ui.py")
                ),
            ] + (
                [] if record["kind"] == "manager" else [record["space"], record["name"]]
            )
        root = self.rolling_root if rolling else self.root
        directory = root / "Contents/MacOS" if root.suffix == ".app" else root
        name = (
            "mower"
            if record["kind"] == "instance"
            else ("manager" if self.root.suffix == ".app" else "多开管理器")
        )
        if sys.platform == "win32":
            name += ".exe"
        return [str(directory / name)] + (
            [] if record["kind"] == "manager" else [record["space"], record["name"]]
        )

    def restart(self, records, verify=True, *, recovery=False, rolling=False):
        # 按需计算服务参与更新前关闭；由恢复后的实例按需重建。
        records = [
            record
            for record in records
            if record.get("kind") not in ("ocr-service", "ocr-worker")
        ]
        if not rolling:
            self.report(
                "restarting",
                "恢复原版本实例，等待网页服务就绪"
                if recovery
                else "恢复实例，等待网页服务就绪",
            )
        if rolling:
            processes = self.rolling_processes
        else:
            processes = []
            if recovery:
                self.recovery_processes = processes
            else:
                self.new_processes = processes
        for record in records:
            stop = task_stop_request(record, self.job["id"], self.state)
            if stop is not None:
                record = {**record, "running": False}
            if (
                record["kind"] == "manager"
                and self.job["background"]
                and not record.get("unified_tray")
            ):
                continue
            env = launch_environment(record, self.job["id"], self.job["background"])
            if stop is not None:
                env["MOWER_UPDATE_TASK_STOPPED"] = "1"
                order = stop.get("order")
                if type(order) is int and order > 0:
                    env["MOWER_UPDATE_TASK_STOP_ORDER"] = str(order)
            if record["kind"] == "instance" and record.get("running"):
                env["MOWER_RESUME_MODE"] = "0"
                env["MOWER_UPDATE_REPLAN"] = "1"
            else:
                env.pop("MOWER_RESUME_MODE", None)
                env.pop("MOWER_UPDATE_REPLAN", None)
            if self.job.get("tool_path"):
                env["PATH"] = self.job["tool_path"]
            cwd = (
                self.root
                if record.get("rolling_job")
                else record.get("cwd") or self.root
            )
            if rolling:
                cwd = self.rolling_root
                env.update(
                    MOWER_ROLLING_JOB=self.job["id"],
                    MOWER_ROLLING_INSTALL=str(self.root),
                    MOWER_ROLLING_COMMIT=self.job.get("commit", ""),
                    MOWER_ROLLING_DATA=self.job["data_root"],
                )
            with (self.work / "restart.log").open("ab") as log:
                process = subprocess.Popen(
                    self.command_for(record, recovery=recovery, rolling=rolling),
                    cwd=cwd,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=log,
                    **detached_options(),
                )
            processes.append(process)
        if not verify:
            return
        # Confirm readiness by instance identity rather than process id. Some
        # Windows launchers (for example a venv python.exe) are a launcher that
        # re-execs the real interpreter, so the spawned Popen.pid differs from
        # the registered os.getpid(). Matching identity keeps the wait robust on
        # every platform.
        requested = {
            registration_key(record)
            for record in records
            if not (
                record.get("kind") == "manager"
                and self.job["background"]
                and not record.get("unified_tray")
            )
        }
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            try:
                ready = {
                    registration_key(r)
                    for r in instances(self.state, timeout=0)
                    if r.get("ready") and r.get("restart_job") == self.job["id"]
                }
            except InstanceScanError:
                ready = set()  # Retry within the existing readiness deadline.
            if requested <= ready:
                if not recovery and requested:
                    self.verified_restart = True
                return
            # A Windows venv launcher can exit after re-execing Python. Wait
            # for the replacement process's registration, not the wrapper PID.
            time.sleep(1)
        # Do not replace a runtime while a failed new launcher still has it open.
        current = [
            r for r in instances(self.state) if r.get("restart_job") == self.job["id"]
        ]
        for record in current:
            write_json(
                self.state / "shutdown" / f"{record['id']}.json",
                {"job": self.job["id"]},
            )
        deadline = time.monotonic() + 90
        remaining = current
        while time.monotonic() < deadline:
            remaining = [
                r
                for r in instances(self.state)
                if r.get("restart_job") == self.job["id"]
            ]
            if not remaining and all(p.poll() is not None for p in processes):
                break
            time.sleep(0.5)
        if remaining or any(p.poll() is None for p in processes):
            raise RuntimeError(
                "恢复实例未就绪且无法退出；原版本备份已保留，请退出实例后按更新日志恢复"
            )
        raise RuntimeError(
            (
                "原版本恢复启动失败；详情见 restart.log"
                if recovery
                else "新版本启动失败或不支持更新恢复协议，准备恢复原版本；详情见 restart.log"
            )
        )

    def withdraw_unclaimed_shutdowns(self, deadline):
        """已开始停任务的实例必须完成退出，才能由安装器恢复。"""
        while True:
            try:
                with submission_lock(self.state):
                    claimed = []
                    for record in self.original:
                        name = f"{record['id']}.json"
                        if (self.state / "active/claimed" / name).is_file():
                            claimed.append(record)
                        else:
                            request = self.state / "shutdown" / name
                            if read_json(request, {}).get("job") == self.job["id"]:
                                request.unlink(missing_ok=True)
                    return claimed
            except LockBusyError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)

    def stop_rolling_replacements(self):
        """撤回尚未执行的退出请求。只回收本次启动的进程，保留仍在跑单的旧实例。"""
        deadline = time.monotonic() + 90
        claimed = self.withdraw_unclaimed_shutdowns(deadline)
        order_deadline = time.monotonic() + 15 * 60
        requested = {}
        while time.monotonic() < deadline:
            current = [
                r
                for r in instances(self.state)
                if r.get("restart_job") == self.job["id"]
            ]
            exiting = [r for r in claimed if registered_process_alive(r)]
            if time.monotonic() < order_deadline and (
                any(r.get("running_trade_order") for r in current)
                or any(
                    read_json(self.state / "instances" / f"{r['id']}.json", {}).get(
                        "running_trade_order"
                    )
                    for r in exiting
                )
            ):
                deadline = time.monotonic() + 90
            apps = [r for r in current if r["kind"] == "instance"]
            for record in apps or current:
                if record["id"] not in requested:
                    requested[record["id"]] = record
                    write_json(
                        self.state / "shutdown" / f"{record['id']}.json",
                        {"job": self.job["id"]},
                    )
            if (
                not exiting
                and not current
                and all(
                    p.poll() is not None
                    for p in self.rolling_processes + self.new_processes
                )
            ):
                for record in [*requested.values(), *claimed]:
                    wait_for_supervisor_release(record, deadline)
                self.stopped = [
                    r for r in self.original if not registered_process_alive(r)
                ]
                self.rolling_processes.clear()
                return
            time.sleep(0.5)
        raise RuntimeError(
            "滚动更新期间仍有进程未退出，已保留程序文件和备份，请检查重启日志"
        )

    def retire_rolling_copies(self):
        """旧实例及其 OCR 全部退出且新版本验证成功后，再清理上次使用的副本。"""
        if not self.verified_restart:
            return
        live = {r.get("rolling_job") for r in instances(self.state)}
        for marker in (self.state / "jobs").glob("*/rolling-copy.json"):
            work = marker.parent
            if (
                work == self.work
                or work.name in live
                or not re.fullmatch("[0-9a-f]{32}", work.name)
                or work.is_symlink()
            ):
                continue
            path = work / "rolling"
            record = read_json(marker, {})
            if record.get("root") != str(self.root) or record.get("id") != work.name:
                continue
            if path.exists():
                value = path.lstat()
                if path.is_symlink() or record.get("identity") != [
                    value.st_dev,
                    value.st_ino,
                ]:
                    continue
                shutil.rmtree(path)
            marker.unlink(missing_ok=True)

    def rollback(self):
        self.report("rollback", "安装未完成，恢复原版本")
        if self.job["deployment"] == "source":
            if self.switched:
                self.run_command(
                    [self.job["git"], "switch", "--detach", self.old_commit]
                )
                if self.old_branch:
                    self.run_command([self.job["git"], "switch", self.old_branch])
            for target, backup in reversed(self.backups):
                if target.exists():
                    shutil.rmtree(target)
                shutil.move(str(backup), target)
            if self.job.get("in_place_environment") and self.dependencies_started:
                self.report("rollback", "按原版本依赖清单恢复当前 Python 环境")
                self.install_dependencies()
        elif self.root.suffix == ".app" and self.bundle_backup.exists():
            failed = self.root.with_name(f"{self.root.name}.failed-{self.job['id']}")
            if self.root.exists():
                os.replace(self.root, failed)
            os.replace(self.bundle_backup, self.root)
        else:
            for target, backup in reversed(self.replacements):
                if target.is_dir():
                    shutil.rmtree(target)
                else:
                    target.unlink(missing_ok=True)
                if backup.exists():
                    os.replace(backup, target)

    def final_records(self):
        if self.rolling_root:
            return [r for r in self.original if r["kind"] != "instance"]
        return self.original

    def start_progress_servers(self):
        if __package__:
            from .software_update_progress import ProgressServers
        else:
            from software_update_progress import ProgressServers
        self.progress_servers = ProgressServers(self.state, self.final_records())
        self.progress_servers.start()

    def close_progress_servers(self):
        if self.progress_servers:
            self.progress_servers.close()
            self.progress_servers = []

    def cleanup_verified_backups(self):
        if not self.verified_restart:
            return
        paths = {backup for _, backup in self.backups}
        paths.add(self.bundle_backup)
        packages = []
        if self.job.get("deployment") == "release":
            paths.add(self.work / "runner")
            for asset in (self.job.get("asset"), self.job.get("ota_asset")):
                if asset and Path(asset["name"]).name == asset["name"]:
                    packages.append(asset["name"])
                    paths.add(self.work / asset["name"])
        entries = []
        for path in paths:
            try:
                value = path.lstat()
                entries.append(
                    {
                        "path": str(path.absolute()),
                        "identity": [value.st_dev, value.st_ino],
                    }
                )
            except FileNotFoundError:
                pass
        if not entries:
            return
        write_json(
            self.work / "cleanup.json",
            {
                "verified": True,
                "root": str(self.root.absolute()),
                "id": self.job["id"],
                "deployment": self.job.get("deployment"),
                "packages": packages,
                "paths": entries,
            },
        )
        retry_backup_cleanup(self.state, self.root, [self.work / "cleanup.json"])

    def execute(self):
        finished = threading.Event()

        def heartbeat():
            while not finished.wait(1):
                write_json(
                    self.state / "active/owner.json",
                    {"pid": os.getpid(), "id": self.job["id"]},
                )
                write_json(self.state / "status.json", dict(self.status))

        write_json(
            self.state / "active/owner.json", {"pid": os.getpid(), "id": self.job["id"]}
        )
        thread = threading.Thread(target=heartbeat, daemon=True)
        thread.start()
        try:
            if self.job["deployment"] == "source":
                self.prepare_source()
                self.prepare_source_payload()
            else:
                self.prepare_package()
            self.prepare_rolling()
            if not self.rolling_root:
                self.wait_for_trade_orders()
            self.begin_install()
            self.stop_instances()
            self.start_progress_servers()
            if self.job["deployment"] == "source":
                self.install_source()
            else:
                self.install_package()
            self.close_progress_servers()
            self.restart(self.final_records())
            if self.rolling_ready:
                if not self.rolling_instances_ready():
                    raise RuntimeError("新版实例在安装期间退出，准备恢复原版本")
                self.verified_restart = True
            self.report("done", "更新成功，实例已恢复", "succeeded")
            try:
                self.retire_rolling_copies()
                self.cleanup_verified_backups()
            except Exception:
                # The healthy replacement is committed. A cleanup failure must
                # never roll back over a running process or a partially removed backup.
                traceback.print_exc()
        except Exception as exc:
            cancelled = isinstance(exc, UpdateCancelled) or (
                self.cancellable and (self.state / "active/cancel.json").exists()
            )
            self.cancellable = False
            self.status["cancellable"] = False
            if cancelled:
                self.report("cancelled", "已取消更新，当前实例继续运行", "cancelled")
            else:
                traceback.print_exc()
                message = str(exc)
                try:
                    if self.rolling_root and self.original:
                        self.report(
                            "rollback", "滚动更新未完成，正在停止本次启动的新版实例"
                        )
                        self.stop_rolling_replacements()
                    # Refuse rollback over a process still using the replacement.
                    if any(p.poll() is None for p in self.new_processes):
                        raise RuntimeError(
                            "新实例仍在运行，未覆盖程序；请查看备份和 restart.log 后手动恢复"
                        )
                    if self.original or self.switched or self.replacements:
                        self.rollback()
                        self.close_progress_servers()
                        records, blocked = self.released_recovery_records()
                        if blocked:
                            message = (
                                f"{message.rstrip('。')}。{blocked} 个实例的配置空间"
                                "尚未确认释放，已跳过恢复启动"
                            )
                        self.restart(records, recovery=True)
                except Exception as recovery_error:
                    traceback.print_exc()
                    message += f"；恢复需要处理：{recovery_error}"
                self.report("failed", message, "failed")

        finally:
            self.cancellable = False
            self.status["cancellable"] = False
            self.close_progress_servers()
            self.cleanup_preparation()
            finished.set()
            thread.join()
            for record in self.original:
                (self.state / "shutdown" / f"{record['id']}.json").unlink(
                    missing_ok=True
                )
            shutil.rmtree(self.state / "active", ignore_errors=True)
            write_json(self.state / "status.json", self.status)


def retry_backup_cleanup(directory, root, manifests=None, *, logger=None):
    """Retry committed backups; application callers supply their shared logger."""
    root = Path(root).absolute()
    try:
        with ExitStack() as cleanup:
            try:
                cleanup.enter_context(
                    submission_lock(Path(directory) / "backup-cleanup")
                )
            except LockBusyError:
                return
            for manifest in (
                manifests
                if manifests is not None
                else (Path(directory) / "jobs").glob("*/cleanup.json")
            ):
                record = read_json(manifest, {})
                if record.get("verified") is not True or record.get("root") != str(
                    root
                ):
                    continue
                remaining = []
                for entry in record.get("paths", []):
                    path = Path(entry["path"])
                    # A recorded queue never authorizes deleting arbitrary user data.
                    source_backup = (
                        path.parent == manifest.parent
                        and path.name.startswith("runtime-")
                        and path.name.removeprefix("runtime-")
                        .removesuffix(".backup")
                        .isdigit()
                        and path.name.endswith(".backup")
                    )
                    bundle_backup = path in (
                        root.with_name(f"{root.name}.backup-{record['id']}"),
                        root / f".mower-backup-{record['id']}",
                    )
                    release = record.get("deployment") == "release"
                    runner = release and path == manifest.parent / "runner"
                    package = (
                        release
                        and path.parent == manifest.parent
                        and path.name in record.get("packages", [])
                        and path.name not in {".", ".."}
                    )
                    if not (source_backup or bundle_backup or runner or package):
                        continue
                    try:
                        value = path.lstat()
                        if [value.st_dev, value.st_ino] != entry["identity"]:
                            continue
                        if path.is_symlink() or path.is_file():
                            path.unlink()
                        elif path.is_dir():
                            shutil.rmtree(path)
                    except FileNotFoundError:
                        pass
                    except OSError as exc:
                        remaining.append(entry)
                        message = f"新版本已验证，更新备份或临时文件暂无法清理，下次启动重试：{exc}"
                        if logger is not None:
                            logger.warning(message)
                        else:
                            print(message, flush=True)
                if remaining:
                    write_json(manifest, {**record, "paths": remaining})
                else:
                    manifest.unlink(missing_ok=True)
    except (OSError, ValueError, KeyError, TypeError):
        # Invalid/inaccessible records must not affect the healthy program.
        if logger is not None:
            logger.exception("更新备份清理记录读取失败")
        else:
            traceback.print_exc()


def main(job_path):
    with utf8_output(Path(job_path).parent / "update.log"):
        Worker(job_path).execute()


if __name__ == "__main__":
    main(sys.argv[1])
