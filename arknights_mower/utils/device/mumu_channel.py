"""Manage the channel shared by instances of a single Windows MuMu installation."""

import json
import re
import tempfile
from pathlib import Path

from arknights_mower.utils.device.mumu_discovery import MuMuDiscoveryIO
from arknights_mower.utils.device.mumu_layout import manager_candidates

TARGETS = {"apply_channel_arknights": "yxmrfz2", "apply_channel_onmyoji": "yx-yys"}
_FIELD = re.compile(rb'"fchannel"\s*:\s*"([A-Za-z0-9_.-]{1,80})"')
_RECORD = "install_config.mower-channel.json"


class ChannelError(Exception):
    pass


def _read(path: Path) -> bytes:
    if path.is_symlink() or path.is_junction() or not path.is_file():
        raise ChannelError("未找到普通的 MuMu 配置文件或渠道记录。")
    with path.open("rb") as stream:
        raw = stream.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ChannelError("MuMu 配置文件或渠道记录过大。")
    return raw


def _installation() -> Path:
    # The player reads configs/main at instance startup. The other copies can
    # contain the same product metadata even when their channel is different.
    roots = set()
    for value in MuMuDiscoveryIO.registry_paths_for(("MuMuPlayer", "MuMuPlayer-12.0")):
        if not isinstance(value, str):
            raise ChannelError("无法读取 MuMu 安装信息，请检查注册表访问权限。")
        root = Path(value)
        if not root.is_absolute() or root.drive.startswith("\\") or ".." in root.parts:
            raise ChannelError("无法确认 MuMu 的本地安装目录。")
        if root.is_dir():
            roots.add(root)
    if len(roots) != 1:
        raise ChannelError("未找到唯一的 MuMu 普通版安装目录。")
    root = roots.pop()
    if not any(path.is_file() for path in manager_candidates(root)):
        raise ChannelError("安装目录中缺少 MuMu 管理器。")
    return root


def _load():
    root = _installation()
    config = root / "configs" / "main" / "install_config.json"
    record = config.with_name(_RECORD)
    if any(p.is_symlink() or p.is_junction() for p in (*config.parents, record)):
        raise ChannelError("MuMu 渠道路径包含链接，已停止操作。")
    raw = _read(config)
    saved = _read(record) if record.exists() else None
    try:
        product = json.loads(raw.decode("utf-8-sig"))["product"]
        current = product["fchannel"]
        if (
            product["name"] != "MuMuPlayer"
            or not re.fullmatch(r"[56](?:\.\d+)+", product["version"])
            or _FIELD.findall(raw) != [current.encode("ascii")]
        ):
            raise ChannelError("仅支持能识别唯一渠道的 MuMu 5.x 和 6.x 普通版。")
        if Path(product["install_dir"]) != root:
            raise ChannelError("MuMu 配置中的安装目录与注册表不一致。")
        status = {"state": "available", "current": current}
        if saved is not None:
            change = json.loads(saved)
            original, target = change["original"], change["target"]
            if (
                set(change) != {"original", "target"}
                or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", original)
                or target not in TARGETS.values()
                or original == target
            ):
                raise ChannelError("渠道记录异常，已保留原文件。")
            if current not in (original, target):
                raise ChannelError("渠道已被其他程序修改，已保留当前配置和渠道记录。")
            status.update(
                state="applied" if current == target else "interrupted",
                original=original,
            )
    except (ValueError, TypeError, AttributeError, KeyError, RecursionError) as exc:
        raise ChannelError("无法识别 MuMu 安装配置或渠道记录。") from exc
    return status, config, raw, record, saved


def inspect() -> dict:
    return _load()[0]


def update(action: str):
    status, config, raw, record, saved = _load()
    current = status["current"]
    restore = action == "restore_channel"
    if restore:
        if saved is None:
            return
        target = status["original"]
    else:
        target = TARGETS[action]
        if current == target and status["state"] == "applied":
            return
        if saved is not None:
            raise ChannelError("请先恢复原渠道，再切换到其他渠道。")
        if current == target:
            raise ChannelError("当前已经使用该渠道，未修改配置。")

    # Keep the BOM, whitespace and every unrelated setting byte-for-byte.
    field = _FIELD.search(raw)
    changed = raw[: field.start(1)] + target.encode("ascii") + raw[field.end(1) :]
    with tempfile.TemporaryDirectory(dir=config.parent, prefix=".mower-") as staging:
        staged = Path(staging) / "install_config.json"
        if not restore:
            saved = json.dumps({"original": current, "target": target}).encode()
            marker = Path(staging) / _RECORD
            marker.write_bytes(saved)
            # On Windows rename cannot replace another writer's recovery record.
            marker.rename(record)
        if current != target:
            staged.write_bytes(changed)
            if _read(record) != saved or _read(config) != raw:
                raise ChannelError("渠道配置已变化，请重新检测。")
            staged.replace(config)
        if restore:
            if _read(record) != saved or _read(config) != changed:
                raise ChannelError("无法确认渠道已恢复，请重新检测。")
            record.unlink()
