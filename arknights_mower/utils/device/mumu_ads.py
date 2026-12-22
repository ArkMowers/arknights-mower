"""Explicit, local MuMu maintenance. Never run as part of device discovery."""

import json
import os
import tempfile
import threading
from pathlib import Path

from arknights_mower.utils.device import (
    mumu_channel,
    mumu_hosts,
    mumu_updates,
    mumu_windows,
)

_MARKER = b"Mower MuMu startup image placeholder\r\n"
_operation = threading.Lock()
_inspection = threading.Lock()
ACTIONS = (
    "status",
    "apply_startup",
    "restore_startup",
    "apply_updates",
    "restore_updates",
    *mumu_channel.TARGETS,
    "restore_channel",
    *(
        f"{verb}_{group}"
        for group in mumu_hosts.GROUPS
        for verb in ("apply", "restore")
    ),
)


class AdSettingsError(Exception):
    pass


def _linked(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _cache(root: Path):
    candidates = []
    for name in ("MuMuPlayer", "MuMuPlayer-12.0"):
        profile = root / name
        config = profile / "install_config.json"
        if _linked(root) or _linked(profile) or _linked(config):
            raise AdSettingsError("MuMu 配置路径包含链接，已停止操作。")
        for parent in (profile / "data", profile):
            image = parent / "startupImage"
            backup = parent / "startupImage.mower-backup"
            if _linked(parent):
                raise AdSettingsError("开屏目录包含链接，已停止操作。")
            if image.exists() or backup.exists():
                candidates.append((config, image, backup))
    if len(candidates) != 1:
        raise AdSettingsError(
            "无法确定唯一的 MuMu 开屏目录，请先启动一次 MuMu 并退出。"
        )
    config, image, backup = candidates[0]
    if _linked(image) or _linked(backup):
        raise AdSettingsError("开屏路径包含链接，已停止操作。")
    version = ""
    try:
        with config.open("rb") as stream:
            raw = stream.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError("MuMu startup configuration too large")
        product = json.loads(raw.decode("utf-8-sig"))["product"]
        version = product["version"]
        if not isinstance(version, str) or not all(
            p.isdecimal() for p in version.split(".")
        ):
            version = ""
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        pass
    if backup.is_dir():
        if not image.exists():
            return image, backup, version, "interrupted"
        if (
            image.is_file()
            and image.stat().st_size == len(_MARKER)
            and image.read_bytes() == _MARKER
        ):
            return image, backup, version, "applied"
    elif (
        not backup.exists()
        and image.is_dir()
        and version.startswith(("4.", "5.", "6."))
    ):
        return image, backup, version, "available"
    raise AdSettingsError("版本不支持，或开屏目录和备份状态异常。已保留原文件。")


def _update_cache(root: Path, enable: bool):
    image, backup, _, state = _cache(root)
    if enable and state == "available":
        # Stage the complete marker before moving the user's directory.
        with tempfile.TemporaryDirectory(dir=image.parent) as staging:
            marker = Path(staging) / "placeholder"
            marker.write_bytes(_MARKER)
            image.rename(backup)
            try:
                # Windows rename refuses to overwrite a newly created destination.
                marker.rename(image)
            except OSError:
                if not image.exists():
                    backup.rename(image)
                raise
    elif not enable and state in ("applied", "interrupted"):
        if state == "applied":
            image.unlink()
        backup.rename(image)
        if not image.is_dir() or _linked(image) or backup.exists():
            raise AdSettingsError("无法确认开屏目录已恢复，请重新检测。")
    elif state == "interrupted":
        raise AdSettingsError("上次操作中断，请先恢复开屏目录。")


def _status(root: Path, hosts: Path) -> dict:
    result = {"updates": mumu_updates.inspect()}
    try:
        _, _, version, state = _cache(root)
        result["startup"] = {"state": state, "version": version}
    except (OSError, AdSettingsError) as exc:
        result["startup"] = {
            "state": "blocked",
            "reason": str(exc)
            if isinstance(exc, AdSettingsError)
            else "无法读取开屏目录。",
        }
    try:
        result["channel"] = mumu_channel.inspect()
    except (OSError, mumu_channel.ChannelError) as exc:
        result["channel"] = {
            "state": "blocked",
            "reason": str(exc)
            if isinstance(exc, mumu_channel.ChannelError)
            else "无法读取 MuMu 渠道配置。",
        }
    for group in mumu_hosts.GROUPS:
        try:
            result[group] = {"state": mumu_hosts.inspect(hosts, group)[0]}
        except (OSError, mumu_hosts.HostsError):
            result[group] = {
                "state": "blocked",
                "reason": "hosts 不可读、格式不支持或已有相关条目，已保留原文件。",
            }
    return result


def operate(action: str) -> dict:
    if action not in ACTIONS:
        raise ValueError("Unknown MuMu operation")
    lock = _inspection if action == "status" else _operation
    if not lock.acquire(blocking=False):
        raise AdSettingsError("正在处理另一项 MuMu 设置，请稍后检测。")
    try:
        root = Path(os.environ["APPDATA"]) / "Netease"
        hosts = mumu_windows.system_directory() / "drivers" / "etc" / "hosts"
        if action == "status":
            return _status(root, hosts)
        verb, key, *_ = action.split("_")
        enable = verb == "apply"
        if key == "startup":
            _update_cache(root, enable)
        elif key == "updates":
            mumu_updates.update(enable)
        elif key == "channel":
            try:
                mumu_channel.update(action)
            except PermissionError as exc:
                raise AdSettingsError(
                    "无法写入 MuMu 安装目录。请关闭模拟器实例并检查 configs\\main 的修改权限。"
                ) from exc
        else:
            mumu_hosts.update(hosts, key, enable)
        result = _status(root, hosts)
        # The restored directory is verified even if MuMu's version is unknown.
        if action == "restore_startup" and result[key]["state"] == "blocked":
            return result
        if key == "updates":
            # Removal is verified in the helper even after an uninstall.
            if enable and result[key]["state"] != "applied":
                raise AdSettingsError(
                    result[key].get("reason", "未能确认更新限制已生效。")
                )
            if not enable and result[key]["state"] in ("applied", "interrupted"):
                raise AdSettingsError("更新限制仍然存在，请重新检测。")
            return result
        if result[key]["state"] != ("applied" if enable else "available") or (
            action in mumu_channel.TARGETS
            and result[key].get("current") != mumu_channel.TARGETS[action]
        ):
            raise AdSettingsError("操作后无法确认文件状态，请重新检测。")
        return result
    except (
        mumu_hosts.HostsError,
        mumu_channel.ChannelError,
        mumu_updates.FirewallError,
        mumu_windows.ElevationError,
    ) as exc:
        raise AdSettingsError(str(exc)) from exc
    except (KeyError, OSError) as exc:
        raise AdSettingsError(
            "无法访问文件，请退出 MuMu 并检查目录权限后重新检测。"
        ) from exc
    finally:
        lock.release()
