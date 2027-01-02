"""macOS、Linux 与 Windows MAA 下载/更新支持。

运行库使用官方 macOS runtime 包；Python API 则通过 HTTP Range 读取 Windows
arm64 ZIP 的中央目录，只提取其中的 ``Python`` 目录，避免下载完整 Windows 包。
Linux 按当前架构下载单个官方 ``tar.gz`` 完整包。
Windows 未安装 MAA 时下载完整包；x64 已有安装优先应用官方 OTA 增量包，
没有对应增量包时回退到完整包；ARM64 始终使用完整包替换。
"""

from __future__ import annotations

import ctypes
import gc
import hashlib
import importlib
import io
import json
import ntpath
import os
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Callable
from urllib.parse import quote, urlsplit
from zipfile import BadZipFile, ZipFile, ZipInfo

import requests
from packaging.version import InvalidVersion, Version

from arknights_mower.utils.github_download import (
    get_token,
    request_download,
    request_github,
)
from arknights_mower.utils.maa_backup import (
    maa_in_use,
    maa_instances_alive,
    update_transaction,
)
from arknights_mower.utils.zip_safe import is_unsafe_zip_member

MAA_REPOSITORY = "MaaAssistantArknights/MaaAssistantArknights"
LATEST_RELEASE_API = f"https://api.github.com/repos/{MAA_REPOSITORY}/releases/latest"
MAA_VERSION_API_URLS = (
    "https://api.maa.plus/MaaAssistantArknights/api/version/{channel}.json",
    "https://api2.maa.plus/MaaAssistantArknights/api/version/{channel}.json",
)
MIRRORCHYAN_RELEASE_API = "https://mirrorchyan.com/api/resources/MAA/latest"
REQUEST_TIMEOUT = (10, 60)
DOWNLOAD_CHUNK_SIZE = 1024 * 1024
RANGE_CACHE_SIZE = 256 * 1024
PRESERVED_USER_ENTRIES = ("cache", "config", "config.json")
WINDOWS_PRESERVED_USER_ENTRIES = (
    "achievement",
    "cache",
    "config",
    "config.json",
    "data",
    "debug",
    "Res/Backgrounds/Wallpapers",
)
MAA_CORE_LIBRARY_NAMES = (
    "libMaaCore.dylib",
    "MaaCore.dll",
    "libMaaCore.so",
)

ProgressCallback = Callable[[str, int, int, str], None]


class MaaUpdateError(RuntimeError):
    """MAA 下载或更新流程中的可展示错误。"""


class MaaRollbackError(MaaUpdateError):
    """Keep the update workspace when prior files cannot be restored."""


def _windows_extended_path(path):
    """Normalize a Windows filesystem path before adding its long-path prefix."""
    value = ntpath.abspath(os.fspath(path))
    if value.startswith("\\\\?\\"):
        return value
    if value.startswith("\\\\"):
        return "\\\\?\\UNC\\" + value[2:]
    return "\\\\?\\" + value


@contextmanager
def update_workspace(target, prefix):
    from arknights_mower.utils.maa_storage import storage_root

    root = storage_root(target) / "updates"
    # Keep installation identities unchanged; only filesystem I/O uses this form.
    if sys.platform == "win32":
        root = Path(_windows_extended_path(root))
    root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=prefix, dir=root))
    try:
        yield work
    except MaaRollbackError:
        raise
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise
    else:
        shutil.rmtree(work, ignore_errors=True)


@dataclass(frozen=True)
class ReleaseAsset:
    name: str
    url: str
    size: int
    sha256: str = ""


@dataclass(frozen=True)
class MaaRelease:
    tag: str
    runtime: ReleaseAsset | None
    python_source: ReleaseAsset | None = None
    source: str = "github"
    channel: str = "stable"
    package_type: str = "full"

    def as_dict(self) -> dict[str, Any]:
        return {
            "tag": self.tag,
            "source": self.source,
            "channel": self.channel,
            "package_type": self.package_type,
            "runtime": (
                {"name": self.runtime.name, "size": self.runtime.size}
                if self.runtime is not None
                else None
            ),
            "python_source": (
                {
                    "name": self.python_source.name,
                    "size": self.python_source.size,
                }
                if self.python_source is not None
                else None
            ),
        }


@dataclass(frozen=True)
class MirrorChyanCdkStatus:
    valid: bool
    expired: bool
    code: int
    expires_at: int
    message: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "expired": self.expired,
            "code": self.code,
            "expires_at": self.expires_at,
            "message": self.message,
        }


def _emit(
    callback: ProgressCallback | None,
    phase: str,
    current: int,
    total: int,
    message: str,
) -> None:
    if callback is not None:
        callback(phase, current, total, message)


def _asset_from_payload(payload: dict[str, Any]) -> ReleaseAsset:
    name = payload.get("name")
    url = payload.get("browser_download_url")
    size = payload.get("size")
    if not isinstance(name, str) or not isinstance(url, str):
        raise MaaUpdateError("MAA Release 资源信息不完整")
    digest = payload.get("digest", "")
    checksum = (
        digest[7:].lower()
        if isinstance(digest, str) and digest.startswith("sha256:")
        else ""
    )
    if checksum and (
        len(checksum) != 64 or any(c not in "0123456789abcdef" for c in checksum)
    ):
        raise MaaUpdateError("MAA Release SHA-256 信息无效")
    return ReleaseAsset(name=name, url=url, size=int(size or 0), sha256=checksum)


def normalize_linux_arch(machine: str | None = None) -> str:
    """把 ``platform.machine()`` 转换为 MAA Linux 资源使用的架构名。"""
    machine_name = (machine or platform.machine()).strip().lower().replace("-", "_")
    aliases = {
        "x86_64": "x86_64",
        "amd64": "x86_64",
        "aarch64": "aarch64",
        "arm64": "aarch64",
    }
    try:
        return aliases[machine_name]
    except KeyError:
        raise MaaUpdateError(
            f"MAA 暂不支持当前 Linux 架构：{machine_name or '未知'}"
        ) from None


def normalize_windows_arch(machine: str | None = None) -> str:
    """把 ``platform.machine()`` 转换为 MAA Windows 资源使用的架构名。"""
    machine_name = (machine or platform.machine()).strip().lower().replace("-", "_")
    aliases = {
        "x86_64": "x64",
        "amd64": "x64",
        "aarch64": "arm64",
        "arm64": "arm64",
    }
    try:
        return aliases[machine_name]
    except KeyError:
        raise MaaUpdateError(
            f"MAA 暂不支持当前 Windows 架构：{machine_name or '未知'}"
        ) from None


def normalize_update_channel(channel: str | None = None) -> str:
    """把用户选择转换为 MAA / Mirror酱使用的版本通道。"""
    normalized = str(channel or "stable").strip().lower()
    if normalized not in {"stable", "beta"}:
        raise MaaUpdateError(f"未知的 MAA 版本通道：{normalized or '未知'}")
    return normalized


def is_maa_version_newer(latest: str, installed: str) -> bool:
    """按 MAA 使用的 SemVer 版本号判断是否存在更新。"""
    try:
        return Version(latest.strip()) > Version(installed.strip())
    except (AttributeError, InvalidVersion):
        raise MaaUpdateError("MAA 版本号格式无效，请检查安装目录") from None


def parse_release(
    payload: dict[str, Any],
    system: str = "darwin",
    machine: str | None = None,
    channel: str = "stable",
    installed_version: str = "",
) -> MaaRelease:
    """从 GitHub Release JSON 中选择当前系统需要的安装包。"""
    tag = payload.get("tag_name")
    assets = payload.get("assets")
    if not isinstance(tag, str) or not tag.strip():
        raise MaaUpdateError("MAA 最新 Release 缺少版本号")
    if not isinstance(assets, list):
        raise MaaUpdateError("MAA 最新 Release 缺少资源列表")

    system = system.lower()
    channel = normalize_update_channel(channel)
    expected_ota = ""
    if system == "darwin":
        expected_runtime = f"MAA-{tag.strip()}-macos-runtime-universal.zip"
        expected_python = f"MAA-{tag.strip()}-win-arm64.zip"
    elif system == "android":
        if normalize_linux_arch(machine) != "aarch64":
            raise MaaUpdateError("安卓版仅支持 ARM64")
        expected_runtime = f"MAAComponent-{tag.strip()}-android-arm64.tar.gz"
        expected_python = None
    elif system == "linux":
        arch = normalize_linux_arch(machine)
        expected_runtime = f"MAA-{tag.strip()}-linux-{arch}.tar.gz"
        expected_python = None
    elif system == "windows":
        arch = normalize_windows_arch(machine)
        expected_runtime = f"MAA-{tag.strip()}-win-{arch}.zip"
        expected_ota = (
            f"MAAComponent-OTA-{installed_version.strip()}_{tag.strip()}-win-{arch}.zip"
            if arch == "x64" and installed_version.strip()
            else ""
        )
        expected_python = None
    else:
        raise MaaUpdateError("当前系统不使用 Mower 的 MAA 下载流程")

    runtime_payload = None
    ota_payload = None
    python_payload = None
    for item in assets:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            continue
        name = item["name"]
        if name == expected_runtime:
            runtime_payload = item
        elif expected_ota and name.casefold() == expected_ota.casefold():
            ota_payload = item
        elif expected_python is not None and name == expected_python:
            python_payload = item

    if runtime_payload is None:
        if system == "android":
            raise MaaUpdateError("官方发布中没有 Android ARM64 组件包")
        if system == "linux":
            raise MaaUpdateError(f"MAA 最新 Release 中没有 Linux {arch} 完整包")
        if system == "windows":
            raise MaaUpdateError(f"MAA 最新 Release 中没有 Windows {arch} 完整包")
        raise MaaUpdateError("MAA 最新 Release 中没有 macOS universal runtime 包")
    if expected_python is not None and python_payload is None:
        raise MaaUpdateError("MAA 最新 Release 中没有 Windows arm64 包")
    selected_runtime = ota_payload if ota_payload is not None else runtime_payload
    return MaaRelease(
        tag=tag.strip(),
        runtime=_asset_from_payload(selected_runtime),
        python_source=(
            _asset_from_payload(python_payload) if python_payload is not None else None
        ),
        channel=channel,
        package_type="ota" if ota_payload is not None else "full",
    )


def get_latest_release(
    session: requests.Session | None = None,
    system: str = "darwin",
    machine: str | None = None,
    channel: str = "stable",
    installed_version: str = "",
) -> MaaRelease:
    """按 MAA 正式版 / 公测版通道读取 GitHub Release 信息。"""
    client = session or requests.Session()
    if os.environ.get("MOWER_ANDROID") == "1":
        system, machine = "android", "arm64"
    channel = normalize_update_channel(channel)
    if get_token():
        endpoint = (
            LATEST_RELEASE_API
            if channel == "stable"
            else f"https://api.github.com/repos/{MAA_REPOSITORY}/releases?per_page=100"
        )
        try:
            with request_github(
                client, "get", endpoint, timeout=REQUEST_TIMEOUT
            ) as response:
                response.raise_for_status()
                payload = response.json()
            if channel == "beta":
                payload = next(row for row in payload if not row.get("draft"))
            return parse_release(
                payload,
                system=system,
                machine=machine,
                channel=channel,
                installed_version=installed_version,
            )
        except (requests.RequestException, ValueError, StopIteration, TypeError) as exc:
            raise MaaUpdateError(
                "获取 MAA 版本失败，请检查 GitHub Token、配额和网络代理"
            ) from exc
    for url_template in MAA_VERSION_API_URLS:
        try:
            response = client.get(
                url_template.format(channel=channel),
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            payload = response.json()
        except (requests.RequestException, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        version = payload.get("version")
        details = payload.get("details")
        if not isinstance(version, str) or not isinstance(details, dict):
            continue
        release_payload = dict(details)
        release_payload.setdefault("tag_name", version)
        if release_payload.get("tag_name") != version:
            continue
        if system == "android":
            # Select the SAME channel version as desktop, then obtain the official
            # Android component and its GitHub digest from that exact release.
            response = request_github(
                client,
                "get",
                f"https://api.github.com/repos/{MAA_REPOSITORY}/releases/tags/{quote(version, safe='')}",
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            release_payload = response.json()
            if release_payload.get("tag_name") != version:
                raise MaaUpdateError("MAA 渠道版本与组件发布版本不一致")
        return parse_release(
            release_payload,
            system=system,
            machine=machine,
            channel=channel,
            installed_version=installed_version,
        )

    if channel == "stable":
        try:
            response = request_github(
                client,
                "get",
                LATEST_RELEASE_API,
                headers={"Accept": "application/vnd.github+json"},
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            payload = response.json()
        except (requests.RequestException, ValueError) as e:
            raise MaaUpdateError(f"获取 MAA 正式版本失败：{e}") from e
        if isinstance(payload, dict):
            return parse_release(
                payload,
                system=system,
                machine=machine,
                channel=channel,
                installed_version=installed_version,
            )
    channel_label = "公测版" if channel == "beta" else "正式版"
    raise MaaUpdateError(f"获取 MAA {channel_label}失败")


_MIRRORCHYAN_ERRORS = {
    1001: "Mirror酱请求参数错误",
    7001: "Mirror酱 CDK 已过期，请使用新的 CDK。",
    7002: "Mirror酱 CDK 无效，请检查输入是否正确。",
    7003: "Mirror酱 CDK 今日下载次数已达上限。",
    7004: "Mirror酱 CDK 与 MAA 资源不匹配。",
    7005: "Mirror酱 CDK 已失效（已被封禁）。",
    8001: "Mirror酱中没有对应平台的 MAA 资源",
    8002: "Mirror酱不支持请求的系统",
    8003: "Mirror酱不支持请求的架构",
    8004: "Mirror酱不支持请求的更新通道",
}


def mirrorchyan_sp_id() -> str:
    """生成只用于 Mirror酱设备区分的稳定散列，不发送原始机器信息。"""
    identity = f"arknights-mower:{platform.node()}:{uuid.getnode()}"
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:32]


def _request_mirrorchyan(
    token: str,
    os_name: str,
    arch: str,
    channel: str,
    session: requests.Session,
    sp_id: str,
    current_version: str = "",
) -> tuple[int, dict[str, Any]]:
    params = {
        "cdk": token,
        "user_agent": "arknights_mower",
        "os": os_name,
        "arch": arch,
        "channel": channel,
        "sp_id": sp_id,
    }
    if current_version.strip():
        params["current_version"] = current_version.strip()
    try:
        response = session.get(
            MIRRORCHYAN_RELEASE_API,
            params=params,
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        payload = response.json()
    except (requests.RequestException, ValueError):
        # requests 的异常字符串可能包含带 cdk 的完整查询 URL，避免向日志传递。
        raise MaaUpdateError("连接 Mirror酱服务失败") from None
    if not isinstance(payload, dict):
        raise MaaUpdateError("Mirror酱返回了无效数据")
    try:
        code = int(payload.get("code"))
    except (TypeError, ValueError):
        raise MaaUpdateError("Mirror酱返回了无效状态码") from None
    data = payload.get("data")
    return code, data if isinstance(data, dict) else {}


def _mirrorchyan_expired_time(data: dict[str, Any]) -> int:
    value = data.get("cdk_expired_time")
    if isinstance(value, bool):
        return 0
    try:
        expires_at = int(value)
    except (TypeError, ValueError):
        return 0
    return max(expires_at, 0)


def get_mirrorchyan_cdk_status(
    token: str,
    session: requests.Session | None = None,
    system: str = "darwin",
    machine: str | None = None,
    channel: str = "stable",
    now: float | None = None,
) -> MirrorChyanCdkStatus:
    """查询 Mirror酱 CDK 状态及有效期，不在错误中回显 CDK。"""
    if os.environ.get("MOWER_ANDROID") == "1" or system == "android":
        raise MaaUpdateError("Android 暂不支持 Mirror酱，请使用 GitHub 官方源")
    token = token.strip()
    if not token:
        return MirrorChyanCdkStatus(
            valid=False,
            expired=False,
            code=7002,
            expires_at=0,
            message=_MIRRORCHYAN_ERRORS[7002],
        )

    system = system.lower()
    channel = normalize_update_channel(channel)
    if system == "darwin":
        os_name, arch = "macos", "arm64"
    elif system == "linux":
        os_name, arch = "linux", normalize_linux_arch(machine)
    elif system == "windows":
        os_name, arch = "win", normalize_windows_arch(machine)
    else:
        raise MaaUpdateError("当前系统不使用 Mower 的 MAA 下载流程")

    client = session or requests.Session()
    code, data = _request_mirrorchyan(
        token,
        os_name,
        arch,
        channel,
        client,
        mirrorchyan_sp_id(),
    )
    expires_at = _mirrorchyan_expired_time(data)
    expired = code == 7001 or (
        expires_at > 0 and expires_at <= int(time.time() if now is None else now)
    )
    if expired:
        return MirrorChyanCdkStatus(
            valid=False,
            expired=True,
            code=7001 if code == 0 else code,
            expires_at=expires_at,
            message=_MIRRORCHYAN_ERRORS[7001],
        )
    if code != 0:
        return MirrorChyanCdkStatus(
            valid=False,
            expired=False,
            code=code,
            expires_at=expires_at,
            message=_MIRRORCHYAN_ERRORS.get(code, "Mirror酱服务返回业务错误"),
        )
    return MirrorChyanCdkStatus(
        valid=True,
        expired=False,
        code=0,
        expires_at=expires_at,
        message="Mirror酱 CDK 有效",
    )


def _get_mirrorchyan_asset(
    token: str,
    os_name: str,
    arch: str,
    channel: str,
    session: requests.Session,
    sp_id: str,
    current_version: str = "",
) -> tuple[str, ReleaseAsset | None, str]:
    code, data = _request_mirrorchyan(
        token,
        os_name,
        arch,
        channel,
        session,
        sp_id,
        current_version,
    )
    if code != 0:
        raise MaaUpdateError(_MIRRORCHYAN_ERRORS.get(code, "Mirror酱服务返回业务错误"))
    expires_at = _mirrorchyan_expired_time(data)
    if expires_at and expires_at <= int(time.time()):
        raise MaaUpdateError(_MIRRORCHYAN_ERRORS[7001])
    if not data:
        raise MaaUpdateError("Mirror酱返回的 MAA 资源信息不完整")

    version = data.get("version_name")
    if not isinstance(version, str) or not version.strip():
        raise MaaUpdateError("Mirror酱返回的 MAA 下载信息不完整")
    if current_version.strip() and not is_maa_version_newer(version, current_version):
        # MirrorChyan omits the URL when the submitted version needs no update.
        return version, None, "full"
    url = data.get("url")
    size = data.get("filesize")
    checksum = data.get("sha256")
    if not isinstance(url, str):
        raise MaaUpdateError("Mirror酱返回的 MAA 下载信息不完整")
    update_type = "full" if data.get("update_type") == "full" else "ota"
    if update_type == "ota" and not current_version.strip():
        raise MaaUpdateError("Mirror酱返回了缺少当前版本的 MAA 增量包")
    if urlsplit(url).scheme != "https":
        raise MaaUpdateError("Mirror酱返回了无效的 MAA 下载地址")

    platform_label = f"{os_name}-{arch}"
    suffix = ".tar.gz" if os_name == "linux" else ".zip"
    asset_name = (
        f"MAAComponent-OTA-{current_version.strip()}_{version}-{platform_label}{suffix}"
        if update_type == "ota"
        else f"MAA-{version}-{platform_label}{suffix}"
    )
    return (
        version,
        ReleaseAsset(
            name=asset_name,
            url=url,
            size=int(size or 0),
            sha256=checksum if isinstance(checksum, str) else "",
        ),
        update_type,
    )


def get_mirrorchyan_release(
    token: str,
    session: requests.Session | None = None,
    system: str = "darwin",
    machine: str | None = None,
    channel: str = "stable",
    installed_version: str = "",
) -> MaaRelease:
    """通过 Mirror酱取得当前系统所需的 MAA 更新包。"""
    if os.environ.get("MOWER_ANDROID") == "1" or system == "android":
        raise MaaUpdateError("Android 暂不支持 Mirror酱，请使用 GitHub 官方源")
    token = token.strip()
    if not token:
        raise MaaUpdateError("请填写 Mirror酱 CDK")
    client = session or requests.Session()
    sp_id = mirrorchyan_sp_id()
    system = system.lower()
    channel = normalize_update_channel(channel)
    if system in {"linux", "windows"}:
        if system == "linux":
            os_name = "linux"
            arch = normalize_linux_arch(machine)
        else:
            os_name = "win"
            arch = normalize_windows_arch(machine)
        version, asset, package_type = _get_mirrorchyan_asset(
            token,
            os_name,
            arch,
            channel,
            client,
            sp_id,
            installed_version if system == "windows" and arch == "x64" else "",
        )
        return MaaRelease(
            tag=version,
            runtime=asset,
            source="mirrorchyan",
            channel=channel,
            package_type=package_type,
        )
    if system != "darwin":
        raise MaaUpdateError("当前系统不使用 Mower 的 MAA 下载流程")

    mac_version, mac_asset, _ = _get_mirrorchyan_asset(
        token,
        "macos",
        "arm64",
        channel,
        client,
        sp_id,
    )
    win_version, win_asset, _ = _get_mirrorchyan_asset(
        token,
        "win",
        "arm64",
        channel,
        client,
        sp_id,
    )
    if mac_version != win_version:
        raise MaaUpdateError("Mirror酱的 macOS 与 Windows MAA 版本不一致")
    return MaaRelease(
        tag=mac_version,
        runtime=mac_asset,
        python_source=win_asset,
        source="mirrorchyan",
        channel=channel,
    )


class HTTPRangeReader(io.RawIOBase):
    """将支持 Range 的 HTTP 资源包装成 ZipFile 可用的只读 seek 流。"""

    def __init__(
        self,
        url: str,
        session: requests.Session | None = None,
        progress: Callable[[int], None] | None = None,
        cache_size: int = RANGE_CACHE_SIZE,
    ) -> None:
        super().__init__()
        self._session = session or requests.Session()
        self._progress = progress
        self._cache_size = cache_size
        self._position = 0
        self._cache_start = 0
        self._cache = b""
        # A release URL signed for GET can reject HEAD even for a public ZIP.
        try:
            response, request_url = request_download(
                self._session,
                "get",
                url,
                headers={"Range": "bytes=0-0"},
                stream=True,
                timeout=REQUEST_TIMEOUT,
            )
        except requests.RequestException as e:
            raise self._request_error("读取 MAA Python 包信息失败", e) from None
        with response:
            self._length = self._archive_length(response, 0, 1)
            # Pin the selected station or the direct download's signed GET URL.
            self._url = request_url if request_url != url else response.url

    @staticmethod
    def _request_error(
        message: str, error: requests.RequestException
    ) -> MaaUpdateError:
        # Request exception messages may include the entire signed URL.
        detail = (
            f"HTTP {error.response.status_code}"
            if isinstance(error, requests.HTTPError) and error.response is not None
            else type(error).__name__
        )
        return MaaUpdateError(f"{message}：{detail}")

    @staticmethod
    def _archive_length(response: requests.Response, start: int, end: int) -> int:
        if response.status_code != 206:
            raise MaaUpdateError(
                "MAA 下载服务器未响应 Range 请求，已停止以避免下载完整 Windows 包"
            )
        content_range = response.headers.get("Content-Range", "").strip(" \t")
        try:
            length = int(content_range.partition("/")[2])
        except ValueError:
            raise MaaUpdateError("MAA Python 包没有提供有效的文件大小") from None
        if length < end or content_range != f"bytes {start}-{end - 1}/{length}":
            raise MaaUpdateError("MAA 下载服务器返回了错误的 Range 数据")
        return length

    @property
    def length(self) -> int:
        return self._length

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._position

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        if whence == os.SEEK_SET:
            position = offset
        elif whence == os.SEEK_CUR:
            position = self._position + offset
        elif whence == os.SEEK_END:
            position = self._length + offset
        else:
            raise ValueError(f"无效的 seek whence：{whence}")
        if position < 0:
            raise ValueError("seek 位置不能为负数")
        self._position = position
        return position

    def _cache_contains(self, start: int, end: int) -> bool:
        cache_end = self._cache_start + len(self._cache)
        return bool(self._cache) and self._cache_start <= start and end <= cache_end

    def _fetch(self, start: int, end: int) -> bytes:
        try:
            with request_github(
                self._session,
                "get",
                self._url,
                headers={"Range": f"bytes={start}-{end - 1}"},
                stream=True,
                timeout=REQUEST_TIMEOUT,
            ) as response:
                response.raise_for_status()
                if self._archive_length(response, start, end) != self._length:
                    raise MaaUpdateError("MAA Python 包大小在下载期间发生变化")
                data = response.content
        except requests.RequestException as e:
            raise self._request_error("按需下载 MAA Python 文件失败", e) from None
        if len(data) != end - start:
            raise MaaUpdateError("MAA Python 包分段下载不完整")
        if self._progress is not None:
            self._progress(len(data))
        return data

    def read(self, size: int = -1) -> bytes:
        if self._position >= self._length or size == 0:
            return b""
        if size is None or size < 0:
            size = self._length - self._position
        end = min(self._length, self._position + size)
        start = self._position

        if self._cache_contains(start, end):
            offset = start - self._cache_start
            data = self._cache[offset : offset + (end - start)]
        else:
            block_start = start // self._cache_size * self._cache_size
            block_end = min(self._length, block_start + self._cache_size)
            if end <= block_end and end - start <= self._cache_size:
                self._cache_start = block_start
                self._cache = self._fetch(block_start, block_end)
                offset = start - block_start
                data = self._cache[offset : offset + (end - start)]
            else:
                data = self._fetch(start, end)
                self._cache = b""
        self._position += len(data)
        return data


def _safe_parts(info: ZipInfo) -> tuple[str, ...]:
    if is_unsafe_zip_member(info.filename) or "\\" in info.filename:
        raise MaaUpdateError(f"MAA 压缩包包含非法路径：{info.filename}")
    return PurePosixPath(info.filename).parts


def _prepare_output_path(destination: Path, parts: tuple[str, ...]) -> Path:
    output = destination.joinpath(*parts)
    output.parent.mkdir(parents=True, exist_ok=True)
    return output


def _extract_member(archive: ZipFile, info: ZipInfo, output: Path) -> None:
    mode = info.external_attr >> 16
    if info.is_dir():
        output.mkdir(parents=True, exist_ok=True)
        return
    if stat.S_ISLNK(mode):
        link_target = archive.read(info).decode("utf-8")
        link_path = PurePosixPath(link_target)
        if link_path.is_absolute() or ".." in link_path.parts:
            raise MaaUpdateError(f"MAA 压缩包包含非法符号链接：{info.filename}")
        if output.exists() or output.is_symlink():
            output.unlink()
        output.symlink_to(link_target)
        return
    with archive.open(info) as source, output.open("wb") as target:
        shutil.copyfileobj(source, target, DOWNLOAD_CHUNK_SIZE)
    permissions = mode & 0o777
    if permissions:
        output.chmod(permissions)


def extract_runtime(
    archive_path: Path,
    destination: Path,
    callback: ProgressCallback | None = None,
) -> None:
    """解压 runtime 包，并去掉官方 ZIP 的版本根目录。"""
    try:
        with ZipFile(archive_path) as archive:
            infos = archive.infolist()
            file_infos = [info for info in infos if not info.is_dir()]
            if not file_infos:
                raise MaaUpdateError("MAA macOS runtime 包为空")
            roots = {_safe_parts(info)[0] for info in file_infos}
            if len(roots) != 1:
                raise MaaUpdateError("MAA macOS runtime 包目录结构异常")
            root = roots.pop()
            total = sum(info.file_size for info in file_infos)
            current = 0
            for index, info in enumerate(infos):
                parts = _safe_parts(info)
                if not parts or parts[0] != root:
                    raise MaaUpdateError("MAA macOS runtime 包目录结构异常")
                relative_parts = parts[1:]
                if not relative_parts:
                    continue
                output = _prepare_output_path(destination, relative_parts)
                _extract_member(archive, info, output)
                if not info.is_dir():
                    current += info.file_size
                if index % 100 == 0 or index == len(infos) - 1:
                    _emit(
                        callback,
                        "extracting_runtime",
                        current,
                        total,
                        "正在解压 macOS 运行库",
                    )
    except BadZipFile as e:
        raise MaaUpdateError("MAA macOS runtime 下载包已损坏") from e


def extract_windows_package(
    archive_path: Path,
    destination: Path,
    callback: ProgressCallback | None = None,
) -> None:
    """安全解压 Windows 完整包，兼容根目录或单层版本目录结构。"""
    try:
        with ZipFile(archive_path) as archive:
            infos = archive.infolist()
            file_infos = [info for info in infos if not info.is_dir()]
            if not file_infos:
                raise MaaUpdateError("MAA Windows 完整包为空")
            file_parts = [_safe_parts(info) for info in file_infos]
            roots = {parts[0] for parts in file_parts}
            strip_root = len(roots) == 1 and all(len(parts) > 1 for parts in file_parts)
            entries: list[tuple[ZipInfo, tuple[str, ...]]] = []
            seen: set[tuple[str, ...]] = set()
            for info in infos:
                parts = _safe_parts(info)
                relative_parts = parts[1:] if strip_root and parts else parts
                if not relative_parts:
                    continue
                mode = info.external_attr >> 16
                if stat.S_ISLNK(mode):
                    raise MaaUpdateError(
                        f"MAA Windows 完整包包含符号链接：{info.filename}"
                    )
                if not info.is_dir():
                    if relative_parts in seen:
                        raise MaaUpdateError(
                            f"MAA Windows 完整包包含重复路径：{info.filename}"
                        )
                    seen.add(relative_parts)
                entries.append((info, relative_parts))

            total = sum(info.file_size for info in file_infos)
            current = 0
            for info, parts in entries:
                output = _prepare_output_path(destination, parts)
                _extract_member(archive, info, output)
                if not info.is_dir():
                    current += info.file_size
                _emit(
                    callback,
                    "extracting_windows",
                    current,
                    total,
                    "正在解压 Windows MAA 完整包",
                )
    except BadZipFile as e:
        raise MaaUpdateError("MAA Windows 完整包已损坏") from e
    except OSError as e:
        raise MaaUpdateError(f"MAA Windows 完整包解压失败：{e}") from e

    _validate_windows_installation(destination)


def _validate_windows_installation(destination: Path) -> None:
    required = (
        destination / "MaaCore.dll",
        destination / "MAA.exe",
        destination / "MAA.Updater.exe",
        destination / "resource",
        destination / "Python",
    )
    if not all(path.is_file() for path in required[:3]) or not all(
        path.is_dir() for path in required[3:]
    ):
        raise MaaUpdateError(
            "MAA Windows 完整包缺少 MaaCore、MAA.exe、更新程序、resource 或 Python"
        )
    missing = missing_maa_resource_files(destination)
    if missing:
        raise MaaUpdateError(
            f"MAA 安装资源不完整，缺少 {len(missing)} 个文件，例如 {missing[0]}；请使用完整包修复"
        )


def missing_maa_resource_files(
    target: Path, *, resource_root: Path | None = None
) -> list[str]:
    """Apply the client's filelist resource-presence check, without native loading."""
    manifest = target / "filelist.txt"
    try:
        with manifest.open("rb") as stream:
            content = stream.read(4 * 1024 * 1024 + 1)
    except FileNotFoundError:
        return []
    except OSError as error:
        raise MaaUpdateError(f"MAA 文件清单无法读取：{error}") from error
    if len(content) > 4 * 1024 * 1024:
        raise MaaUpdateError("MAA 文件清单超过大小限制")
    try:
        lines = content.decode("utf-8-sig").splitlines()
    except UnicodeError as error:
        raise MaaUpdateError("MAA 文件清单编码无效") from error
    missing = []
    for line in lines:
        parts = _windows_ota_parts(line)
        if parts is None or Path(parts[-1]).suffix.lower() in {".dll", ".exe", ".py"}:
            continue
        path = target.joinpath(*parts)
        if resource_root is not None and parts[0].lower() == "resource":
            path = resource_root.joinpath(*parts[1:])
        if not path.is_file():
            missing.append("/".join(parts))
    return missing


def _windows_ota_parts(value: str) -> tuple[str, ...] | None:
    """按 MAA Windows 客户端规则解析 OTA 相对路径。"""
    normalized = value.strip().replace("\\", "/")
    if not normalized:
        return None
    # MAA 生成器的旧版清单可能包含目录项，官方客户端会忽略。
    if normalized.endswith("/"):
        return None
    if is_unsafe_zip_member(normalized):
        raise MaaUpdateError(f"MAA Windows OTA 包含非法路径：{value}")
    parts = PurePosixPath(normalized).parts
    return tuple(part for part in parts if part not in {"", "."}) or None


def _windows_ota_remove_entries(archive: ZipFile) -> list[tuple[str, ...]]:
    names = {info.filename.casefold(): info for info in archive.infolist()}
    remove_entries: list[str] = []
    remove_info = names.get("removelist.txt")
    changes_info = names.get("changes.json")
    if remove_info is None and changes_info is None:
        raise MaaUpdateError("MAA Windows OTA 包缺少 removelist.txt 或 changes.json")
    try:
        if remove_info is not None:
            remove_entries.extend(
                archive.read(remove_info).decode("utf-8-sig").splitlines()
            )
        if changes_info is not None:
            changes = json.loads(archive.read(changes_info).decode("utf-8-sig"))
            if not isinstance(changes, dict):
                raise ValueError("changes.json 必须是对象")
            deleted = changes.get("deleted", [])
            if not isinstance(deleted, list) or not all(
                isinstance(item, str) for item in deleted
            ):
                raise ValueError("deleted 必须是字符串列表")
            remove_entries.extend(deleted)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as e:
        raise MaaUpdateError(f"MAA Windows OTA 包删除清单无效：{e}") from e

    result: list[tuple[str, ...]] = []
    seen: set[tuple[str, ...]] = set()
    for entry in remove_entries:
        parts = _windows_ota_parts(entry)
        if parts is None:
            continue
        key = tuple(part.casefold() for part in parts)
        if key in seen:
            continue
        seen.add(key)
        result.append(parts)
    return result


def apply_windows_ota_package(
    archive_path: Path,
    destination: Path,
    callback: ProgressCallback | None = None,
    *,
    data_entries: frozenset[str] = frozenset(),
) -> None:
    """在已复制的 Windows MAA 目录上应用官方 OTA 差异包。"""
    control_files = {"removelist.txt", "changes.json"}
    try:
        with ZipFile(archive_path) as archive:
            removals = _windows_ota_remove_entries(archive)
            payload: list[tuple[ZipInfo, tuple[str, ...]]] = []
            seen: set[tuple[str, ...]] = set()
            for info in archive.infolist():
                parts = _safe_parts(info)
                if len(parts) == 1 and parts[0].casefold() in control_files:
                    continue
                if not parts:
                    continue
                mode = info.external_attr >> 16
                if stat.S_ISLNK(mode):
                    raise MaaUpdateError(
                        f"MAA Windows OTA 包包含符号链接：{info.filename}"
                    )
                if not info.is_dir():
                    key = tuple(part.casefold() for part in parts)
                    if key in seen:
                        raise MaaUpdateError(
                            f"MAA Windows OTA 包包含重复路径：{info.filename}"
                        )
                    seen.add(key)
                payload.append((info, parts))

            for parts in removals:
                _reject_protected_core_entry(parts[0], data_entries)
            for _, parts in payload:
                _reject_protected_core_entry(parts[0], data_entries)

            total = len(removals) + sum(
                1 for info, _parts in payload if not info.is_dir()
            )
            current = 0
            for parts in removals:
                _remove_path(destination.joinpath(*parts))
                current += 1
                _emit(
                    callback,
                    "applying_windows_ota",
                    current,
                    total,
                    "正在应用 Windows MAA OTA 增量包",
                )
            for info, parts in payload:
                output = destination.joinpath(*parts)
                if info.is_dir():
                    output.mkdir(parents=True, exist_ok=True)
                    continue
                if output.exists() or output.is_symlink():
                    _remove_path(output)
                output = _prepare_output_path(destination, parts)
                _extract_member(archive, info, output)
                current += 1
                _emit(
                    callback,
                    "applying_windows_ota",
                    current,
                    total,
                    "正在应用 Windows MAA OTA 增量包",
                )
    except BadZipFile as e:
        raise MaaUpdateError("MAA Windows OTA 包已损坏") from e
    except OSError as e:
        raise MaaUpdateError(f"应用 MAA Windows OTA 包失败：{e}") from e

    _validate_windows_installation(destination)


def _safe_tar_parts(name: str) -> tuple[str, ...]:
    if not name or "\\" in name:
        raise MaaUpdateError(f"MAA Linux 包包含非法路径：{name}")
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts:
        raise MaaUpdateError(f"MAA Linux 包包含非法路径：{name}")
    return tuple(part for part in path.parts if part not in {"", "."})


def _linux_tar_entries(
    archive: tarfile.TarFile,
) -> list[tuple[tarfile.TarInfo, tuple[str, ...]]]:
    raw_entries = [
        (member, _safe_tar_parts(member.name)) for member in archive.getmembers()
    ]
    file_parts = [
        parts for member, parts in raw_entries if not member.isdir() and parts
    ]
    if not file_parts:
        raise MaaUpdateError("MAA Linux 完整包为空")

    roots = {parts[0] for parts in file_parts}
    strip_root = len(roots) == 1 and all(len(parts) > 1 for parts in file_parts)
    entries: list[tuple[tarfile.TarInfo, tuple[str, ...]]] = []
    seen: set[tuple[str, ...]] = set()
    symlink_paths: set[tuple[str, ...]] = set()
    for member, parts in raw_entries:
        relative_parts = parts[1:] if strip_root and parts else parts
        if not relative_parts:
            continue
        if relative_parts in seen:
            raise MaaUpdateError(f"MAA Linux 包包含重复路径：{member.name}")
        seen.add(relative_parts)
        if member.issym():
            link_parts = _safe_tar_parts(member.linkname)
            if not link_parts or PurePosixPath(member.linkname).is_absolute():
                raise MaaUpdateError(f"MAA Linux 包包含非法符号链接：{member.name}")
            symlink_paths.add(relative_parts)
        elif member.islnk() or not (member.isdir() or member.isfile()):
            raise MaaUpdateError(f"MAA Linux 包包含不支持的文件类型：{member.name}")
        entries.append((member, relative_parts))

    for parts in seen:
        if any(parts[: len(link)] == link for link in symlink_paths if parts != link):
            raise MaaUpdateError("MAA Linux 包包含指向子路径的符号链接")
    return entries


def extract_linux_package(
    archive_path: Path,
    destination: Path,
    callback: ProgressCallback | None = None,
    android: bool = False,
) -> None:
    """安全解压 Linux ``tar.gz`` 完整包，并兼容可选的单层版本根目录。"""
    try:
        with tarfile.open(archive_path, mode="r:*") as archive:
            entries = _linux_tar_entries(archive)
            total = sum(member.size for member, _ in entries if member.isfile())
            current = 0
            for member, parts in entries:
                if member.issym():
                    continue
                output = _prepare_output_path(destination, parts)
                if member.isdir():
                    output.mkdir(parents=True, exist_ok=True)
                    output.chmod(member.mode & 0o777)
                    continue
                source = archive.extractfile(member)
                if source is None:
                    raise MaaUpdateError(f"MAA Linux 包中的文件读取失败：{member.name}")
                with source, output.open("wb") as target:
                    shutil.copyfileobj(source, target, DOWNLOAD_CHUNK_SIZE)
                output.chmod(member.mode & 0o777)
                current += member.size
                _emit(
                    callback,
                    "extracting_linux",
                    current,
                    total,
                    "正在解压 Linux MAA 完整包",
                )

            for member, parts in entries:
                if not member.issym():
                    continue
                output = _prepare_output_path(destination, parts)
                if output.exists() or output.is_symlink():
                    _remove_path(output)
                output.symlink_to(member.linkname)
    except (tarfile.TarError, OSError) as e:
        raise MaaUpdateError(f"MAA Linux 完整包解压失败：{e}") from e

    if android:
        if (
            not (destination / "libMaaCore.so").is_file()
            or not (destination / "libMaaAndroidNativeControlUnit.so").is_file()
            or not (destination / "resource").is_dir()
        ):
            raise MaaUpdateError("Android 组件缺少核心、原生控制器或资源")
        return
    required = (
        destination / "libMaaCore.so",
        destination / "resource",
        destination / "Python",
    )
    if not required[0].is_file() or not all(path.is_dir() for path in required[1:]):
        raise MaaUpdateError("MAA Linux 完整包缺少 MaaCore、resource 或 Python")


def _extract_python_from_zip(
    archive: ZipFile,
    destination: Path,
    callback: ProgressCallback | None,
) -> None:
    selected: list[tuple[ZipInfo, tuple[str, ...]]] = []
    for info in archive.infolist():
        parts = _safe_parts(info)
        if parts and parts[0] == "Python":
            selected.append((info, parts))
    if not selected:
        raise MaaUpdateError("MAA Windows arm64 包中没有 Python 文件夹")
    total = sum(info.file_size for info, _ in selected if not info.is_dir())
    current = 0
    for info, parts in selected:
        output = _prepare_output_path(destination, parts)
        _extract_member(archive, info, output)
        if not info.is_dir():
            current += info.file_size
        _emit(
            callback,
            "extracting_python",
            current,
            total,
            "正在准备 Python API 文件",
        )


def extract_python_folder(
    asset: ReleaseAsset,
    destination: Path,
    session: requests.Session | None = None,
    callback: ProgressCallback | None = None,
) -> int:
    """按需读取远程 ZIP，只下载并解压根目录下的 Python 文件夹。"""
    downloaded = 0

    def on_range(size: int) -> None:
        nonlocal downloaded
        downloaded += size
        _emit(
            callback,
            "downloading_python",
            downloaded,
            0,
            "正在按需读取 Windows 包中的 Python 文件夹",
        )

    reader = HTTPRangeReader(asset.url, session=session, progress=on_range)
    try:
        with ZipFile(reader) as archive:
            _extract_python_from_zip(archive, destination, callback)
    except BadZipFile as e:
        raise MaaUpdateError("MAA Windows arm64 包目录读取失败") from e
    finally:
        reader.close()
    return downloaded


def extract_python_archive(
    archive_path: Path,
    destination: Path,
    callback: ProgressCallback | None = None,
) -> None:
    """从已经完整下载的 Windows arm64 包中提取 Python 文件夹。"""
    try:
        with ZipFile(archive_path) as archive:
            _extract_python_from_zip(archive, destination, callback)
    except BadZipFile as e:
        raise MaaUpdateError("MAA Windows arm64 下载包已损坏") from e


def _extract_dmg(
    archive_path: Path,
    destination: Path,
    callback: ProgressCallback | None,
) -> None:
    try:
        with ZipFile(archive_path) as archive:
            dmg_infos = [
                info
                for info in archive.infolist()
                if not info.is_dir()
                and _safe_parts(info)
                and info.filename.lower().endswith(".dmg")
            ]
            if len(dmg_infos) != 1:
                raise MaaUpdateError("Mirror酱 macOS 包中没有唯一的 DMG 文件")
            info = dmg_infos[0]
            current = 0
            with archive.open(info) as source, destination.open("wb") as target:
                while chunk := source.read(DOWNLOAD_CHUNK_SIZE):
                    target.write(chunk)
                    current += len(chunk)
                    _emit(
                        callback,
                        "extracting_mirror_dmg",
                        current,
                        info.file_size,
                        "正在从 Mirror酱包中提取 DMG",
                    )
    except BadZipFile as e:
        raise MaaUpdateError("Mirror酱 macOS 下载包已损坏") from e


def _copy_tree_with_progress(
    source: Path,
    destination: Path,
    callback: ProgressCallback | None,
) -> None:
    items = list(source.rglob("*"))
    total = sum(
        item.stat().st_size
        for item in items
        if not item.is_symlink() and item.is_file()
    )
    current = 0
    destination.mkdir(parents=True, exist_ok=True)
    for index, item in enumerate(items):
        relative = item.relative_to(source)
        output = destination / relative
        if item.is_symlink():
            output.parent.mkdir(parents=True, exist_ok=True)
            output.symlink_to(os.readlink(item))
        elif item.is_dir():
            output.mkdir(parents=True, exist_ok=True)
        elif item.is_file():
            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, output)
            current += item.stat().st_size
        if index % 100 == 0 or index == len(items) - 1:
            _emit(
                callback,
                "extracting_mirror_runtime",
                current,
                total,
                "正在从 MAA.app 分离运行库与资源",
            )


def _create_runtime_library_aliases(destination: Path) -> None:
    aliases = {
        "libopencv_world4.dylib": "libopencv_world4.*.dylib",
        "libonnxruntime.dylib": "libonnxruntime.*.dylib",
    }
    for alias, pattern in aliases.items():
        alias_path = destination / alias
        if alias_path.exists() or alias_path.is_symlink():
            continue
        candidates = sorted(
            path for path in destination.glob(pattern) if path.name != alias
        )
        if candidates:
            alias_path.symlink_to(candidates[-1].name)


def extract_mirror_macos_package(
    archive_path: Path,
    destination: Path,
    work_dir: Path,
    callback: ProgressCallback | None = None,
) -> None:
    """从 Mirror酱的 macOS GUI ZIP/DMG 中分离 MaaCore 运行库和 resource。"""
    dmg_path = work_dir / "MAA-macos.dmg"
    mount_point = work_dir / "dmg-mount"
    _extract_dmg(archive_path, dmg_path, callback)
    mount_point.mkdir()
    attached = False
    try:
        try:
            subprocess.run(
                [
                    "/usr/bin/hdiutil",
                    "attach",
                    "-readonly",
                    "-nobrowse",
                    "-mountpoint",
                    str(mount_point),
                    str(dmg_path),
                ],
                check=True,
                capture_output=True,
                timeout=120,
            )
            attached = True
        except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
            raise MaaUpdateError("挂载 Mirror酱 MAA DMG 失败") from None

        apps = sorted(mount_point.glob("*.app"))
        if len(apps) != 1:
            raise MaaUpdateError("Mirror酱 MAA DMG 中没有唯一的 .app")
        contents = apps[0] / "Contents"
        resource = contents / "Resources" / "resource"
        frameworks = contents / "Frameworks"
        if not resource.is_dir() or not frameworks.is_dir():
            raise MaaUpdateError("Mirror酱 MAA.app 缺少运行资源")

        _copy_tree_with_progress(resource, destination / "resource", callback)
        dylibs = sorted(frameworks.glob("*.dylib"))
        if not dylibs:
            raise MaaUpdateError("Mirror酱 MAA.app 缺少 MaaCore 动态库")
        for dylib in dylibs:
            shutil.copy2(dylib, destination / dylib.name)
        _create_runtime_library_aliases(destination)

        if not (destination / "libMaaCore.dylib").is_file():
            raise MaaUpdateError("Mirror酱 MAA.app 中没有 libMaaCore.dylib")
    finally:
        if attached:
            try:
                subprocess.run(
                    ["/usr/bin/hdiutil", "detach", str(mount_point)],
                    check=True,
                    capture_output=True,
                    timeout=60,
                )
            except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
                try:
                    subprocess.run(
                        ["/usr/bin/hdiutil", "detach", "-force", str(mount_point)],
                        check=False,
                        capture_output=True,
                        timeout=60,
                    )
                except (OSError, subprocess.TimeoutExpired):
                    pass


def download_asset(
    asset: ReleaseAsset,
    destination: Path,
    session: requests.Session | None = None,
    callback: ProgressCallback | None = None,
    phase: str = "downloading_runtime",
    message: str = "正在下载 macOS 运行库",
) -> int:
    """流式下载一个完整 Release asset。"""
    client = session or requests.Session()
    part_path = destination.with_suffix(destination.suffix + ".part")
    downloaded = 0
    digest = hashlib.sha256()
    try:
        with request_download(
            client,
            "get",
            asset.url,
            stream=True,
            timeout=REQUEST_TIMEOUT,
        )[0] as response:
            total = int(response.headers.get("Content-Length") or asset.size or 0)
            with part_path.open("wb") as target:
                for chunk in response.iter_content(DOWNLOAD_CHUNK_SIZE):
                    if not chunk:
                        continue
                    target.write(chunk)
                    digest.update(chunk)
                    downloaded += len(chunk)
                    _emit(
                        callback,
                        phase,
                        downloaded,
                        total,
                        message,
                    )
    except requests.RequestException as e:
        raise MaaUpdateError(f"下载 MAA 包失败：{e}") from e
    finally:
        if part_path.exists() and downloaded == 0:
            part_path.unlink()
    if asset.size and downloaded != asset.size:
        part_path.unlink(missing_ok=True)
        raise MaaUpdateError(f"MAA 下载包不完整：{downloaded}/{asset.size} 字节")
    if asset.sha256 and digest.hexdigest().lower() != asset.sha256.lower():
        part_path.unlink(missing_ok=True)
        raise MaaUpdateError("MAA 下载包 SHA-256 校验失败")
    os.replace(part_path, destination)
    return downloaded


def _remove_path(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.exists():
        shutil.rmtree(path)


def preserve_user_data(
    current_install: Path,
    staged_install: Path,
    callback: ProgressCallback | None = None,
    entries: tuple[str, ...] = PRESERVED_USER_ENTRIES,
) -> list[str]:
    """把旧目录中的缓存/配置复制到新目录，程序文件仍全部使用新版本。"""
    preserved = []
    for name in entries:
        source = current_install / name
        if not source.exists() and not source.is_symlink():
            continue
        destination = staged_install / name
        if source.is_symlink():
            if destination.exists() or destination.is_symlink():
                _remove_path(destination)
            destination.symlink_to(os.readlink(source))
        elif source.is_dir():
            shutil.copytree(source, destination, dirs_exist_ok=True, symlinks=True)
        else:
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
        preserved.append(name)
        _emit(
            callback,
            "preserving_user_data",
            len(preserved),
            len(entries),
            "正在保留 MAA 缓存与配置",
        )
    return preserved


def backup_path_for(target: Path | str) -> Path:
    path = Path(target).expanduser()
    if os.environ.get("MOWER_ANDROID") == "1":
        return path.with_name(path.name + ".old")
    return path / ".old"


def _core_entry_key(name: str) -> str:
    return name.rstrip(" .").casefold()


def _protected_core_entry(name: str, data_entries: frozenset[str]) -> bool:
    key = _core_entry_key(name)
    return key == ".old" or key.startswith(".mower-previous-") or key in data_entries


def _core_data_entries(target: Path) -> frozenset[str]:
    from arknights_mower.utils.maa_storage import protected_storage_paths

    roots = (target.resolve(), target.absolute())
    protected = set()
    for directory in protected_storage_paths(target):
        if directory in roots:
            raise MaaUpdateError(
                "Mower 数据或 MAA 运行目录与 MAA 安装目录相同，无法安全更新 MAA"
            )
        root = next(
            (candidate for candidate in roots if directory.is_relative_to(candidate)),
            None,
        )
        if root is None:
            continue
        name = directory.relative_to(root).parts[0]
        if _protected_core_entry(name, frozenset({"python", "resource"})):
            raise MaaUpdateError(
                f"Mower 数据或 MAA 运行目录位于 MAA 程序或备份目录内，无法安全更新：{directory}"
            )
        protected.add(_core_entry_key(name))
    return frozenset(protected)


def _reject_protected_core_entry(name: str, data_entries: frozenset[str]) -> None:
    if _protected_core_entry(name, data_entries):
        raise MaaUpdateError(f"MAA 更新包与 Mower 数据或备份路径冲突：{name}")


def replace_with_backup(
    staged: Path, target: Path, work_dir: Path, *, installation: Path | None = None
) -> Path:
    """在安装目录的 ``.old`` 保存原文件，再换入已完成的 staging 目录。

    保留上一次备份直到替换成功，替换失败时恢复原安装及备份。
    """
    android = os.environ.get("MOWER_ANDROID") == "1"
    if installation is None and not android:
        return _replace_core_with_backup(staged, target, work_dir)
    if android:
        backup = backup_path_for(target)
    else:
        backup_root = backup_path_for(installation)
        if backup_root.is_symlink():
            raise MaaUpdateError("MAA .old 备份目录不能是符号链接")
        backup = backup_root / target.relative_to(installation)
    backup.parent.mkdir(parents=True, exist_ok=True)
    previous_backup = work_dir / "previous.old"
    had_previous_backup = backup.exists() or backup.is_symlink()
    target_moved = copy_started = previous_saved = False

    try:
        if had_previous_backup:
            if android:
                os.replace(backup, previous_backup)
            else:
                _copy_install_entry(backup, previous_backup)
                previous_saved = True
                _remove_path(backup)
        if target.exists() or target.is_symlink():
            os.replace(target, backup)
            target_moved = True
        if android:
            os.replace(staged, target)
        else:
            copy_started = True
            _copy_install_entry(staged, target)
    except BaseException:
        try:
            if not android and copy_started and target.exists():
                _remove_path(target)
            if target_moved and not target.exists() and backup.exists():
                os.replace(backup, target)
            if (
                had_previous_backup
                and (android or previous_saved)
                and previous_backup.exists()
            ):
                if backup.exists() or backup.is_symlink():
                    _remove_path(backup)
                if android:
                    os.replace(previous_backup, backup)
                else:
                    _copy_install_entry(previous_backup, backup)
        except BaseException as error:
            raise MaaRollbackError(
                f"MAA 回滚未完成，请保留安装和备份，并检查权限；更新现场保留在 {work_dir}"
            ) from error
        raise
    return backup


def _replace_core_with_backup(staged: Path, target: Path, work_dir: Path) -> Path:
    backup = backup_path_for(target)
    previous = target / f".mower-previous-{uuid.uuid4().hex}"
    data_entries = _core_data_entries(target)
    incoming = list(staged.iterdir())
    for entry in incoming:
        _reject_protected_core_entry(entry.name, data_entries)
    moved, installed = [], []
    previous_moved = backup_created = False
    target.mkdir(parents=True, exist_ok=True)
    try:
        if backup.is_symlink():
            raise MaaUpdateError("MAA .old 备份目录不能是符号链接")
        if backup.exists():
            os.replace(backup, previous)
            previous_moved = True
        backup.mkdir()
        backup_created = True
        for entry in list(target.iterdir()):
            if _protected_core_entry(entry.name, data_entries):
                continue
            os.replace(entry, backup / entry.name)
            moved.append(entry.name)
        for entry in incoming:
            destination = target / entry.name
            if destination.exists() or destination.is_symlink():
                raise MaaUpdateError(f"MAA 更新包与安装目录现有路径冲突：{destination}")
            installed.append(entry.name)
            _copy_install_entry(entry, destination)
    except BaseException:
        try:
            for name in reversed(installed):
                _remove_path(target / name)
            for name in reversed(moved):
                os.replace(backup / name, target / name)
            if backup_created and backup.is_dir() and not backup.is_symlink():
                backup.rmdir()
            if previous_moved:
                os.replace(previous, backup)
        except BaseException as error:
            raise MaaRollbackError(
                f"MAA 回滚未完成，请保留安装和备份，并检查权限；更新现场保留在 {work_dir}"
            ) from error
        raise
    if previous_moved:
        try:
            _remove_path(previous)
        except OSError:
            from arknights_mower.utils.log import logger

            logger.warning("MAA 已更新，较早备份无法清理，保留在 %s", previous)
    return backup


def _copy_install_entry(source, destination):
    # Copy into the existing installation so new Windows files inherit its ACL;
    # moving a private temporary tree can retain the elevated creator's ACL.
    if source.is_symlink():
        destination.symlink_to(os.readlink(source), target_is_directory=source.is_dir())
    elif source.is_dir():
        shutil.copytree(source, destination, symlinks=True)
    else:
        shutil.copy2(source, destination)


def _find_maa_core_library(target: Path | str) -> Path | None:
    path = Path(target).expanduser()
    if path.is_file():
        if path.name in MAA_CORE_LIBRARY_NAMES:
            return path
        path = path.parent
    if not path.is_dir():
        return None
    for name in MAA_CORE_LIBRARY_NAMES:
        candidate = path / name
        if candidate.is_file():
            return candidate
    return None


def has_maa_installation(target: Path | str) -> bool:
    """根据 MAA 核心或 Windows 入口文件判断目录内是否已有 MAA。"""
    path = Path(target).expanduser()
    known_names = {
        name.lower() for name in (*MAA_CORE_LIBRARY_NAMES, "MAA.exe", "MAA.Updater.exe")
    }
    if path.is_file():
        return path.name.lower() in known_names
    if not path.is_dir():
        return False
    return any(
        child.is_file() and child.name.lower() in known_names
        for child in path.iterdir()
    )


def _close_dynamic_library(handle: int, *, strict: bool = False) -> None:
    try:
        import _ctypes

        close = getattr(
            _ctypes,
            "FreeLibrary" if os.name == "nt" else "dlclose",
            None,
        )
        if close is None:
            raise OSError("当前平台不支持释放 MAA 核心")
        close(handle)
    except (ImportError, OSError):
        if strict:
            raise


def read_installed_version(target: Path | str, *, fresh: bool = False) -> str:
    """直接调用安装目录中 MaaCore 的版本接口，不依赖更新记录文件。

    ``fresh`` 在独立子进程中读取核心，避免复用旧映像或注册重复的原生类。
    """
    if os.environ.get("MOWER_ANDROID") == "1":
        from mower_android.managed import installed_version

        return installed_version(target)
    library_path = _find_maa_core_library(target)
    if library_path is None:
        return ""

    if fresh:
        from arknights_mower.utils.maa_check import (
            MAA_CHECK_TIMEOUT,
            maa_check_command,
            parse_maa_check_output,
        )

        try:
            result = subprocess.run(
                maa_check_command(
                    {
                        "version_only": True,
                        "core_path": str(library_path.absolute()),
                        "maa_path": str(Path(target).expanduser().absolute()),
                    }
                ),
                capture_output=True,
                text=True,
                timeout=MAA_CHECK_TIMEOUT,
            )
            parsed = parse_maa_check_output(
                result.stdout, result.stderr, result.returncode
            )
            if not isinstance(parsed["message"], str):
                return ""
            version = parsed["message"].strip()
            if (
                result.returncode != 0
                or parsed["status"] != "success"
                or len(version) > 128
                or any(ord(char) < 32 for char in version)
            ):
                return ""
            return version
        except (
            OSError,
            subprocess.TimeoutExpired,
            UnicodeError,
            AttributeError,
            TypeError,
        ):
            return ""

    library = None
    get_version = None
    try:
        library = ctypes.CDLL(str(library_path))
        get_version = library.AsstGetVersion
        get_version.argtypes = []
        get_version.restype = ctypes.c_char_p
        raw_version = get_version()
        if not raw_version:
            return ""
        version = raw_version.decode("utf-8").strip()
        if not version or len(version) > 128 or any(ord(char) < 32 for char in version):
            return ""
        return version
    except (AttributeError, OSError, UnicodeDecodeError, ValueError):
        return ""
    finally:
        get_version = None
        if library is not None:
            handle = library._handle
            library = None
            _close_dynamic_library(handle)


def _maa_sdk_referenced(asst_class) -> bool:
    for obj in gc.get_objects():
        if isinstance(asst_class, type) and isinstance(obj, asst_class):
            return True
        sdk_class = obj if isinstance(obj, type) else type(obj)
        if sdk_class.__module__ != "asst.asst" or sdk_class.__name__ != "Asst":
            continue
        # A previously imported SDK can retain raw instances or its own opens.
        if obj is not sdk_class or (
            sdk_class is not asst_class
            and vars(sdk_class).get("_Asst__lib") is not None
        ):
            return True
    return False


def _maa_core_image_mapped(address: int) -> bool:
    """Query mapping state without opening or dereferencing the native image."""
    if platform.system() == "Linux":
        regions = Path("/proc/self/maps").read_text().splitlines()
        if not regions:
            raise OSError("无法读取进程映像映射")
        for line in regions:
            region = line.split()[0]
            start, end = (int(value, 16) for value in region.split("-"))
            if start <= address < end:
                return True
        return False
    if platform.system() == "Windows":
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        query = kernel.GetModuleHandleExW
        query.argtypes = [
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        query.restype = ctypes.c_int
        module = ctypes.c_void_p()
        # FROM_ADDRESS | UNCHANGED_REFCOUNT: observe without acquiring an open.
        if query(0x00000004 | 0x00000002, address, ctypes.byref(module)):
            return True
        error = ctypes.get_last_error()
        if error == 126:  # ERROR_MOD_NOT_FOUND
            return False
        raise OSError(error, "无法查询 MAA 核心映像")
    raise OSError("当前平台无法验证 MAA 核心卸载")


@update_transaction
def clear_loaded_maa_cache(target: Path | str) -> None:
    """释放 Mower 进程内已经读取的 MAA 实例、模块和导入路径。"""
    if os.environ.get("MOWER_ANDROID") == "1":
        return  # Native core is isolated in the Android service; restart activates updates.
    if maa_in_use():
        raise MaaUpdateError("MAA 正在使用中，不能释放核心")
    from arknights_mower.utils.maa_process import close_idle_maa_processes

    close_idle_maa_processes(target)
    main_module = sys.modules.get("arknights_mower.__main__")
    scheduler = getattr(main_module, "base_scheduler", None)
    if scheduler is not None:
        scheduler.MAA = None

    # Asst.load 把 MaaCore 保存在类属性中。关闭所有已知打开后仍需验证映像
    # 已卸载；GNU_UNIQUE、NODELETE 或额外打开均可使成功关闭后的映像继续驻留。
    gc.collect()
    asst_module = sys.modules.get("asst.asst")
    asst_class = getattr(asst_module, "Asst", None)
    if maa_instances_alive() or _maa_sdk_referenced(asst_class):
        raise MaaUpdateError("MAA 旧实例仍有引用，不能释放核心，请重启 Mower")
    if asst_class is not None and vars(asst_class).get("_mower_core_unusable"):
        raise MaaUpdateError("MAA 核心释放未完成，请重启 Mower")
    library = getattr(asst_class, "_Asst__lib", None)
    handle = getattr(library, "_handle", None)
    loads = getattr(asst_class, "_mower_core_loads", None)
    if library is not None and (
        not isinstance(loads, tuple) or loads[0] is not library or not loads[2]
    ):
        raise MaaUpdateError("MAA 核心句柄来源无法确认，请重启 Mower")
    if library is not None and platform.system() == "Darwin":
        raise MaaUpdateError("macOS MAA 核心包含不能安全重载的原生类，请重启 Mower")
    address = None
    if library is not None:
        try:
            address = ctypes.cast(library.AsstGetVersion, ctypes.c_void_p).value
            if not address or not _maa_core_image_mapped(address):
                raise OSError("未找到已加载的 MAA 核心映像")
        except (AttributeError, OSError, TypeError, ValueError) as error:
            raise MaaUpdateError("无法验证 MAA 核心卸载，请重启 Mower") from error
    if asst_class is not None and library is not None:
        asst_class._mower_core_unusable = True
        setattr(asst_class, "_Asst__lib", None)
        delattr(asst_class, "_mower_core_loads")
    if isinstance(handle, int) and handle:
        for _ in range(loads[1]):
            _close_dynamic_library(handle, strict=True)
    if address is not None:
        try:
            if _maa_core_image_mapped(address):
                raise OSError("MAA 核心映像仍驻留")
        except (OSError, ValueError) as error:
            raise MaaUpdateError("MAA 核心卸载未确认，请重启 Mower") from error

    for module_name in list(sys.modules):
        if module_name == "asst" or module_name.startswith("asst."):
            sys.modules.pop(module_name, None)

    python_paths = {str(Path(target).expanduser() / "Python")}
    loaded_path = getattr(library, "_name", None)
    if isinstance(loaded_path, str):
        python_paths.add(str(Path(loaded_path).parent / "Python"))
    sys.path[:] = [entry for entry in sys.path if entry not in python_paths]
    importlib.invalidate_caches()
    gc.collect()


@update_transaction
def install_latest_maa(
    target: Path | str,
    callback: ProgressCallback | None = None,
    session: requests.Session | None = None,
    source: str = "github",
    mirror_token: str = "",
    system: str = "darwin",
    machine: str | None = None,
    channel: str = "stable",
) -> dict[str, Any]:
    """下载或更新 MAA，切换成功后把原文件保留在安装目录内的 ``.old``。"""
    if maa_in_use():
        raise MaaUpdateError("MAA 正在使用中，请等待当前 MAA 任务结束后再更新")
    if os.environ.get("MOWER_ANDROID") == "1":
        from mower_android.managed import install_update

        return install_update(
            target, callback, session, source, mirror_token, system, machine, channel
        )
    target_path = Path(target).expanduser()
    if not target_path.name or target_path == target_path.parent:
        raise MaaUpdateError("MAA 目录无效")
    if target_path.exists() and not target_path.is_dir():
        raise MaaUpdateError("MAA 目录指向的不是文件夹")

    target_path.parent.mkdir(parents=True, exist_ok=True)
    client = session or requests.Session()
    system = system.lower()
    channel = normalize_update_channel(channel)
    installed_before = has_maa_installation(target_path)
    operation = "更新" if installed_before else "下载"
    installed_version = ""
    repair_installation = False
    if system not in {"darwin", "linux", "windows"}:
        raise MaaUpdateError("当前系统不使用 Mower 的 MAA 下载流程")
    if system == "linux":
        arch = normalize_linux_arch(machine)
    elif system == "windows":
        arch = normalize_windows_arch(machine)
        if installed_before:
            installed_version = read_installed_version(target_path, fresh=True)
            try:
                _validate_windows_installation(target_path)
            except MaaUpdateError:
                repair_installation = True
            repair_installation = (
                repair_installation
                or not installed_version
                or (target_path / "pending-update-failure.txt").exists()
            )
    else:
        arch = ""
    if source not in {"github", "mirrorchyan"}:
        raise MaaUpdateError(f"未知的 MAA {operation}源")
    channel_label = "公测版" if channel == "beta" else "正式版"
    if source == "mirrorchyan":
        _emit(
            callback,
            "checking",
            0,
            0,
            f"正在通过 Mirror酱获取 MAA {channel_label}{operation}信息",
        )
        release = get_mirrorchyan_release(
            mirror_token,
            client,
            system=system,
            machine=machine,
            channel=channel,
            installed_version="" if repair_installation else installed_version,
        )
    else:
        _emit(
            callback,
            "checking",
            0,
            0,
            f"正在通过 GitHub 获取 MAA {channel_label}{operation}信息",
        )
        release = get_latest_release(
            client,
            system=system,
            machine=machine,
            channel=channel,
            installed_version="" if repair_installation else installed_version,
        )

    if release.runtime is None:
        if (
            repair_installation
            or not installed_version
            or is_maa_version_newer(release.tag, installed_version)
        ):
            raise MaaUpdateError("MAA 更新缺少下载资源")
        return {
            "updated": False,
            "version": installed_version,
            "installed_version": installed_version,
            "source": release.source,
            "channel": release.channel,
            "package_type": release.package_type,
            "operation": "update",
            "platform": system,
            "arch": arch,
            "target": str(target_path),
            "backup": "",
            "runtime_downloaded": 0,
            "python_downloaded": 0,
            "python_full_size": 0,
            "preserved": [],
        }

    if repair_installation and release.package_type != "full":
        raise MaaUpdateError("MAA 安装已损坏，更新源必须提供完整包，不能使用 OTA 修复")

    data_entries = _core_data_entries(target_path)
    target_path.mkdir(parents=True, exist_ok=True)
    from arknights_mower.utils.maa_process import maa_installation_transaction

    with (
        maa_installation_transaction(target_path),
        update_workspace(target_path, "core-") as temp,
    ):
        work_dir = Path(temp)
        archive_path = work_dir / release.runtime.name
        staged = work_dir / "new"
        staged.mkdir()

        if system == "linux":
            runtime_downloaded = download_asset(
                release.runtime,
                archive_path,
                session=client,
                callback=callback,
                phase="downloading_linux",
                message=(
                    f"正在通过 Mirror酱为 MAA {operation}下载 Linux {arch} 完整包"
                    if release.source == "mirrorchyan"
                    else f"正在为 MAA {operation}下载 Linux {arch} 完整包"
                ),
            )
            extract_linux_package(archive_path, staged, callback=callback)
            python_downloaded = 0
            python_full_size = 0
        elif system == "windows":
            windows_package_label = (
                "OTA 增量包" if release.package_type == "ota" else "完整包"
            )
            runtime_downloaded = download_asset(
                release.runtime,
                archive_path,
                session=client,
                callback=callback,
                phase="downloading_windows",
                message=(
                    f"正在通过 Mirror酱下载 Windows {arch} {windows_package_label}"
                    if release.source == "mirrorchyan"
                    else f"正在下载 Windows {arch} {windows_package_label}"
                ),
            )
            if release.package_type == "ota":
                if not installed_before:
                    raise MaaUpdateError("Windows MAA 首次安装不能使用 OTA 增量包")
                _emit(
                    callback,
                    "preparing_windows_ota",
                    0,
                    0,
                    "正在准备 Windows MAA OTA 更新副本",
                )
                shutil.copytree(
                    target_path,
                    staged,
                    dirs_exist_ok=True,
                    ignore=lambda path, names: (
                        {
                            name
                            for name in names
                            if _protected_core_entry(name, data_entries)
                        }
                        if Path(path) == target_path
                        else set()
                    ),
                )
                apply_windows_ota_package(
                    archive_path,
                    staged,
                    callback=callback,
                    data_entries=data_entries,
                )
            else:
                extract_windows_package(archive_path, staged, callback=callback)
            python_downloaded = 0
            python_full_size = 0
        elif release.source == "mirrorchyan":
            runtime_downloaded = download_asset(
                release.runtime,
                archive_path,
                session=client,
                callback=callback,
                phase="downloading_mirror_macos",
                message=f"正在通过 Mirror酱为 MAA {operation}下载 macOS 完整包",
            )
            extract_mirror_macos_package(
                archive_path,
                staged,
                work_dir,
                callback=callback,
            )
            if release.python_source is None:
                raise MaaUpdateError("Mirror酱没有返回 Windows arm64 Python 来源包")
            python_archive = work_dir / release.python_source.name
            python_downloaded = download_asset(
                release.python_source,
                python_archive,
                session=client,
                callback=callback,
                phase="downloading_mirror_python",
                message=(
                    f"正在通过 Mirror酱为 MAA {operation}下载 Windows arm64 Python 来源包"
                ),
            )
            python_full_size = release.python_source.size
            extract_python_archive(python_archive, staged, callback=callback)
        else:
            runtime_downloaded = download_asset(
                release.runtime,
                archive_path,
                session=client,
                callback=callback,
                message=f"正在为 MAA {operation}下载 macOS 运行库",
            )
            extract_runtime(archive_path, staged, callback=callback)
            if release.python_source is None:
                raise MaaUpdateError(
                    "GitHub Release 没有返回 Windows arm64 Python 来源包"
                )
            python_downloaded = extract_python_folder(
                release.python_source,
                staged,
                session=client,
                callback=callback,
            )
            python_full_size = release.python_source.size
        if system == "windows" and release.package_type == "ota":
            preserved = []
        else:
            for entry in staged.iterdir():
                _reject_protected_core_entry(entry.name, data_entries)
            user_entries = (
                WINDOWS_PRESERVED_USER_ENTRIES
                if system == "windows"
                else PRESERVED_USER_ENTRIES
            )
            preserved = preserve_user_data(
                target_path,
                staged,
                callback=callback,
                entries=tuple(
                    entry
                    for entry in user_entries
                    if not _protected_core_entry(entry.split("/", 1)[0], data_entries)
                ),
            )

        _emit(
            callback,
            "installing",
            0,
            0,
            (
                (
                    "正在安装 Windows MAA OTA 增量更新"
                    if release.package_type == "ota"
                    else "正在安装已下载的 Windows MAA 完整包"
                )
                if system == "windows"
                else (
                    "正在备份旧版本并完成 MAA 更新"
                    if installed_before
                    else "正在安装已下载的 MAA"
                )
            ),
        )
        if system == "windows" and installed_before:
            # Mower 空闲时可以保持主进程运行；切换目录前只释放它持有的
            # MaaCore/Python 句柄。若仍有外部 MAA 进程占用文件，os.replace 会
            # 失败并保留原安装。
            clear_loaded_maa_cache(target_path)
        try:
            backup = replace_with_backup(staged, target_path, work_dir)
        except OSError as e:
            raise MaaUpdateError(f"完成 MAA {operation}时替换目录失败：{e}") from e

    return {
        "updated": True,
        "version": release.tag,
        "source": release.source,
        "channel": release.channel,
        "package_type": release.package_type,
        "operation": "update" if installed_before else "download",
        "platform": system,
        "arch": arch,
        "target": str(target_path),
        "backup": str(backup),
        "runtime_downloaded": runtime_downloaded,
        "python_downloaded": python_downloaded,
        "python_full_size": python_full_size,
        "preserved": preserved,
    }
