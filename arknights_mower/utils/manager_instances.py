"""Stopped-process configuration and lifecycle operations for the manager."""

import copy
import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
from contextlib import ExitStack, contextmanager, nullcontext
from functools import cached_property
from pathlib import Path
from time import monotonic
from urllib.parse import urlencode
from uuid import uuid4

import yaml
from yamlcore import CoreDumper, CoreLoader

from . import manager_common
from . import update_runtime as runtime
from .device import mumu_windows
from .device_compatibility import omit_empty_mumu_binding_fields
from .manager_tools import ManagerTools, maintenance_lease
from .mower_relay import settings as relay_settings
from .mower_relay.protocol import public_origin, valid_subdomain
from .network import desktop_listen_hosts
from .path import get_path
from .resource_update_job import ResourceUpdateJob


def instance_directory(space):
    return get_path("@app", space=space).resolve()


def instance_key(space):
    return os.path.normcase(str(instance_directory(space)))


def _registration_key(record):
    root = record.get("data_dir") or get_path("@app", space="")
    return instance_key(str(Path(root) / (record.get("space") or "")))


class _DisplayRegistrations:
    """Group one list refresh by directory. Actions still scan live registrations."""

    def __init__(self, records):
        self._records = records

    def __iter__(self):
        # Fixed ports can be reserved by instances in other directories.
        return iter(self._records)

    @cached_property
    def by_directory(self):
        # Empty lists and rows without paths need no directory resolution.
        groups = {}
        for record in self._records:
            groups.setdefault(_registration_key(record), []).append(record)
        return groups


def read_instance_config(space):
    destination = instance_directory(space) / "config/conf.yml"
    source = (
        destination if destination.exists() else destination.parent.parent / "conf.yml"
    )
    raw = (
        yaml.load(source.read_text(encoding="utf-8"), Loader=CoreLoader)
        if source.exists()
        else {}
    )
    if raw is None:
        raw = {}
    if not isinstance(raw, dict) or not isinstance(raw.get("webview", {}), dict):
        raise ValueError("实例配置格式不正确，请检查 conf.yml")
    return destination, raw


def _maintenance_permission(raw):
    updates = raw.get("updates_enabled")
    extra_settings = raw.get("extra_settings_visible", False)
    if type(extra_settings) is not bool:
        raise ValueError("更新与维护开关必须是布尔值")
    if "updates_enabled" in raw and type(updates) is not bool:
        raise ValueError("旧版允许更新开关必须是布尔值")
    return updates if "updates_enabled" in raw else extra_settings


def read_webview(space):
    destination, raw = read_instance_config(space)
    settings = raw.get("webview", {})
    token = settings.get("token", "")
    port = settings.get("port", 0)
    assistant = raw.get("ai_assistant_enabled")
    extra_settings = _maintenance_permission(raw)
    automatic = raw.get("start_automatically", False)
    if type(automatic) is not bool:
        raise ValueError("启动后自动开始任务必须是布尔值")
    if not isinstance(token, str):
        raise ValueError("Token 必须是文本")
    if type(port) is not int or not 0 <= port <= 65535:
        raise ValueError("端口必须是 1 至 65535 的整数，或留空")
    if assistant is not None and type(assistant) is not bool:
        raise ValueError("Mower AI 助手开关必须是布尔值")
    return (
        destination,
        raw,
        {
            "token": token,
            "port": port or None,
            "ai_assistant_enabled": assistant is True,
            "start_automatically": automatic,
            "extra_settings_visible": extra_settings,
        },
    )


def validate_settings(settings, *, partial=False):
    allowed = {
        "token",
        "port",
        "ai_assistant_enabled",
        "start_automatically",
        "extra_settings_visible",
    }
    if not partial:
        allowed.add("relay")
    if (
        not isinstance(settings, dict)
        or not settings
        or set(settings) - allowed
        or (not partial and not {"token", "port"} <= set(settings))
    ):
        raise ValueError("不支持的实例配置项")
    result = dict(settings)
    if "token" in result and not isinstance(result["token"], str):
        raise ValueError("Token 必须是文本")
    if "port" in result:
        if result["port"] in (None, ""):
            result["port"] = 0
        if type(result["port"]) is not int or not 0 <= result["port"] <= 65535:
            raise ValueError("端口必须是 1 至 65535 的整数，或留空")
    if (
        "ai_assistant_enabled" in result
        and type(result["ai_assistant_enabled"]) is not bool
    ):
        raise ValueError("Mower AI 助手开关必须是布尔值")
    if (
        "start_automatically" in result
        and type(result["start_automatically"]) is not bool
    ):
        raise ValueError("启动后自动开始任务必须是布尔值")
    if (
        "extra_settings_visible" in result
        and type(result["extra_settings_visible"]) is not bool
    ):
        raise ValueError("更新与维护开关必须是布尔值")
    return result


def _stored_mumu_app(raw):
    from .config import Conf

    device = raw.get("device")
    if isinstance(device, dict) and device.get("mumu_app_index") is not None:
        return Conf(**raw).device
    return None


def _mumu_app_target(profile):
    if profile.mumu_app_index is None:
        return None
    return profile.model_dump(
        include={
            "preset_id",
            "installation_path",
            "manager_path",
            "config_path",
            "adb_path",
            "instance_id",
            "instance_name",
            "instance_uuid",
            "topology_fingerprint",
            "last_serial",
            "mumu_created_timestamp",
            "mumu_app_index",
            "game_package",
            "screenshot_backend",
            "touch_backend",
        }
    )


def _device_operation():
    return mumu_windows.device_operation() if sys.platform == "win32" else nullcontext()


class InstanceTargetChangedError(ValueError):
    """The submitted instance identity no longer matches the shared list."""


class InstanceController(ManagerTools):
    def __init__(self, storage_path=None, ready=None):
        self._ready = ready
        self._lock = threading.RLock()
        self._operation_depth = 0
        self._maintenance_job = {"status": "idle"}
        self._resource_update = ResourceUpdateJob(install_guard=maintenance_lease)
        self._maa_check = {}
        self._mumu_app_tests = {}
        self._storage_path = (
            Path(storage_path)
            if storage_path is not None
            else get_path("@app/instances.json", space="")
        )
        self.instances = self._load()

    @property
    def _control_directory(self):
        return runtime.state_dir() / "manager-controls"

    def _load(self):
        try:
            result = json.loads(self._storage_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        if not isinstance(result, list) or any(
            not isinstance(i, dict)
            or not isinstance(i.get("name"), str)
            or not isinstance(i.get("path"), str)
            for i in result
        ):
            raise ValueError("实例列表格式不正确，请检查 instances.json")
        return result

    @contextmanager
    def _operation(self):
        with self._lock:
            if self._operation_depth:
                yield
                return
            with runtime.submission_lock(self._control_directory):
                self._operation_depth += 1
                try:
                    self.instances = self._load()
                    yield
                finally:
                    self._operation_depth -= 1

    def _save(self, instances):
        runtime.write_json(self._storage_path, instances, sync=True)
        self.instances = instances
        self._mumu_app_tests.clear()

    def _records(self):
        records = runtime.instances(timeout=0)
        for file in self._control_directory.glob("*.json"):
            pending = json.loads(file.read_text(encoding="utf-8"))
            if (
                not isinstance(pending, dict)
                or type(pending.get("pid")) is not int
                or pending["pid"] <= 0
                or not isinstance(pending.get("id"), str)
                or len(pending["id"]) != 32
                or any(c not in "0123456789abcdef" for c in pending["id"])
            ):
                raise ValueError("实例启动记录格式不正确，请检查管理器运行目录")
            if runtime.registered_process_alive(pending):
                records.append(pending)
            else:
                file.unlink(missing_ok=True)
                if not any(r.get("id") == pending["id"] for r in records):
                    (runtime.state_dir() / "shutdown" / f"{pending['id']}.json").unlink(
                        missing_ok=True
                    )
        return [r for r in records if r.get("kind") == "instance"]

    def _matching(self, instance, records):
        if not instance["path"]:
            return []
        key = instance_key(instance["path"])
        if isinstance(records, _DisplayRegistrations):
            return records.by_directory.get(key, [])
        return [r for r in records if _registration_key(r) == key]

    def _editable(self, instance, records):
        if self._matching(instance, records):
            raise ValueError("实例进程运行期间不能修改配置，请先停止实例")
        if runtime.active_job():
            raise ValueError("软件更新或进程操作期间不能修改实例配置")

    def _start_settings(self, instance, records):
        if runtime.active_job():
            raise ValueError("软件更新或进程操作期间无法启动新实例")
        if not instance["path"] or instance["path"].startswith("-"):
            raise ValueError("请先选择实例保存目录")
        if self._matching(instance, records):
            raise ValueError("实例正在运行或启动中，不能重复启动")
        self._check_maintenance_start(instance)
        destination, raw, settings = read_webview(instance["path"])
        hosts = desktop_listen_hosts(destination.parent, settings["token"])
        if profile := _stored_mumu_app(raw):
            document = manager_common.read_document(self._common_path)
            values = manager_common.instance_values(
                document, instance_directory(instance["path"])
            )
            manager_common.validate_mumu_template(profile, values)
        if port := settings["port"]:
            if any(r.get("port") == port for r in records):
                raise ValueError(f"端口 {port} 已被其他实例使用")
            for host in hosts:
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                    if sys.platform == "win32":
                        probe.setsockopt(
                            socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1
                        )
                    try:
                        probe.bind((host, port))
                    except OSError as error:
                        raise ValueError(
                            f"{host} 的端口 {port} 已被占用或不可用"
                        ) from error
        return settings

    def get_instances(self):
        with self._operation():
            records = _DisplayRegistrations(self._records())
            result = []
            for instance in self.instances:
                item = dict(
                    instance,
                    token="",
                    port=None,
                    ai_assistant_enabled=False,
                    start_automatically=False,
                    extra_settings_visible=False,
                    editable=False,
                    can_start=False,
                    can_stop=False,
                    can_open_browser=False,
                    state="stopped",
                    reason="",
                )
                matches = self._matching(instance, records)
                if matches:
                    item["state"] = (
                        "running"
                        if any(r.get("ready") for r in matches)
                        else "starting"
                    )
                    if any(
                        (runtime.state_dir() / "shutdown" / f"{r['id']}.json").exists()
                        for r in matches
                    ):
                        item["state"] = "stopping"
                    item["can_stop"] = (
                        all(r.get("managed") for r in matches)
                        and item["state"] != "stopping"
                    )
                    item["can_open_browser"] = item["state"] == "running" and all(
                        r.get("managed") for r in matches
                    )
                try:
                    self._editable(instance, records)
                    item["editable"] = True
                except (OSError, ValueError) as error:
                    item["reason"] = str(error)
                try:
                    if instance["path"]:
                        _, _, settings = read_webview(instance["path"])
                        item.update(settings)
                        relay_path = (
                            instance_directory(instance["path"]) / "relay/settings.json"
                        )
                        item["relay"] = relay_settings.public_settings(relay_path)
                        if (
                            item["can_open_browser"]
                            and len(matches) == 1
                            and item["relay"]["enabled"]
                            and item["token"]
                            and matches[0].get("token_hash")
                            == hashlib.sha256(item["token"].encode()).hexdigest()
                        ):
                            peer = matches[0]
                            subdomain = peer.get("relay_subdomain")
                            if peer.get(
                                "relay_state", "connected"
                            ) == "connected" and valid_subdomain(subdomain):
                                item["relay_url"] = (
                                    public_origin(subdomain)
                                    + "/#"
                                    + urlencode({"token": item["token"]})
                                )
                            elif peer.get("relay_state") in {
                                "connecting",
                                "reconnecting",
                                "stopped",
                                "error",
                            }:
                                item["relay_message"] = peer.get("relay_message", "")
                    self._start_settings(instance, records)
                    item["can_start"] = True
                except (OSError, ValueError, yaml.YAMLError) as error:
                    item["reason"] = str(error)
                result.append(item)
            return result

    def mark_ready(self):
        if self._ready is not None:
            self._ready.set()

    @property
    def _common_path(self):
        return self._storage_path.parent / "config/manager-common.json"

    def get_common_settings(self):
        with self._operation():
            document = self._connection_document()
            return {
                "values": document["values"],
                "fields": manager_common.fields(),
                "mumu_ads_available": sys.platform == "win32",
            }

    def mumu_ad_settings(self, action):
        from .device import mumu_ads

        if sys.platform != "win32":
            raise ValueError("MuMu 广告设置仅适用于 Windows。")
        if not isinstance(action, str) or action not in mumu_ads.ACTIONS:
            raise ValueError("不支持该 MuMu 设置操作。")
        with ExitStack() as stack:
            if action != "status":
                with self._operation():
                    records = self._records()
                    if any(self._matching(item, records) for item in self.instances):
                        raise ValueError("请先停止管理器中的实例并退出 MuMu。")
                    stack.enter_context(mumu_windows.maintenance())
            return mumu_ads.operate(action)

    def _connection_document(self, *, persist=True, skip_invalid=False):
        from .config import Conf
        from .config.device_profile import LEGACY_PROFILE_FIELDS

        document = manager_common.read_document(self._common_path)
        configurations = []
        missing_shared = (
            manager_common.SHARED_CONNECTION_KEYS - document["values"].keys()
        )
        shared = manager_common.SHARED_CONNECTION_KEYS
        legacy_paths = {"device.installation_path", "device.manager_path"}
        legacy_patch = {}
        if document["version"] == 0 and legacy_paths & document["values"].keys():
            for name, selected in document["values"].items():
                if name in manager_common.MANAGER_ONLY_KEYS:
                    continue
                if "." in name:
                    parent, child = name.split(".", 1)
                    legacy_patch.setdefault(parent, {})[child] = selected
                else:
                    legacy_patch[name] = selected
        bindings = {}
        for instance in self.instances:
            if not instance["path"]:
                continue
            key = manager_common.policy_key(instance_directory(instance["path"]))
            if document["version"] >= 1 and key in document["independent_instances"]:
                if not missing_shared or document["independent_instances"][key]:
                    continue
            try:
                destination, raw = read_instance_config(instance["path"])
                configuration = Conf(**raw)
                upgrading_shared = (
                    document["version"] >= 1
                    and key in document["independent_instances"]
                )
                if upgrading_shared:
                    configuration = manager_common.apply_settings(
                        configuration, document["values"], preserve_mumu_template=True
                    )
            except (OSError, ValueError, yaml.YAMLError):
                if skip_invalid:
                    continue
                raise
            explicit = (
                set(manager_common.TEMPLATE_KEYS) | {"waiting_scene"}
                if upgrading_shared or document["version"] == 0
                else set()
            )
            for field in shared:
                current = raw
                for part in field.split("."):
                    if not isinstance(current, dict) or part not in current:
                        break
                    current = current[part]
                else:
                    explicit.add(field)
            for path, targets in LEGACY_PROFILE_FIELDS.items():
                current = raw
                for part in path:
                    if not isinstance(current, dict) or part not in current:
                        break
                    current = current[part]
                else:
                    explicit.update(
                        f"device.{name}"
                        for name in targets
                        if f"device.{name}" in shared
                    )
            if "low_frame_rate_mode" in raw:
                explicit.add("performance_mode")
            if "enable" in raw.get("tap_to_launch_game", {}):
                explicit.add("tap_to_launch_game.mode")
            configurations.append(
                (key, configuration, explicit, destination, raw, upgrading_shared)
            )

        def value(configuration, path):
            for part in path.split("."):
                configuration = getattr(configuration, part)
            return (
                configuration.model_dump(mode="json")
                if hasattr(configuration, "model_dump")
                else configuration
            )

        changed = (
            document["version"] == 0 or bool(configurations) or bool(missing_shared)
        )
        if document["version"] == 0 or missing_shared:
            baseline = Conf()
            for _, candidate, _, _, _, _ in configurations:
                try:
                    manager_common.validate_settings(
                        {name: value(candidate, name) for name in shared}
                    )
                except ValueError:
                    continue
                baseline = candidate
                break
            template_baseline = baseline
            if legacy_patch:
                if baseline.device.mumu_app_index is not None:
                    template_baseline = baseline.updated(
                        {"device": {"mumu_app_index": None}}
                    )
                template_baseline = template_baseline.updated(legacy_patch)
            for key in sorted(shared):
                source = (
                    template_baseline
                    if key in manager_common.TEMPLATE_KEYS
                    else baseline
                )
                document["values"].setdefault(key, value(source, key))
            document["version"] = max(1, document["version"])
        for (
            key,
            configuration,
            explicit,
            destination,
            raw,
            upgrading_shared,
        ) in configurations:
            migrate_binding = (
                legacy_patch and configuration.device.mumu_app_index is None
            )
            if migrate_binding:
                previous = configuration.updated(legacy_patch)
                data = configuration.model_dump()
                for name, selected in previous.device.model_dump().items():
                    if (
                        f"device.{name}" not in shared
                        or f"device.{name}" in manager_common.TEMPLATE_KEYS
                    ):
                        data["device"][name] = selected
                configuration = Conf(**data)
                explicit -= legacy_paths & document["values"].keys()
            independent = any(
                value(configuration, field) != document["values"][field]
                for field in explicit
            )
            try:
                manager_common.validate_settings(
                    {name: value(configuration, name) for name in shared}
                )
                manager_common.apply_settings(
                    configuration, document["values"], independent=independent
                )
            except ValueError:
                independent = True
            document["independent_instances"][key] = independent
            if independent and (migrate_binding or upgrading_shared):
                from . import managed_device

                preserved = copy.deepcopy(raw)
                values = (
                    managed_device.snapshot(configuration)
                    if upgrading_shared
                    else {
                        name: configuration.model_dump()[name]
                        for name in ("device", "simulator", "adb", "package_type")
                    }
                )
                for name, selected in values.items():
                    preserved[name] = (
                        {**preserved[name], **selected}
                        if isinstance(preserved.get(name), dict)
                        and isinstance(selected, dict)
                        else selected
                    )
                if preserved != raw:
                    bindings[destination] = preserved
        if changed:
            manager_common.validate_settings(document["values"])
            if persist:
                originals = {
                    path: path.read_bytes() if path.exists() else None
                    for path in (*bindings, self._common_path)
                }
                attempted = []
                try:
                    for path, raw in bindings.items():
                        attempted.append(path)
                        self._write_config(path, raw)
                    attempted.append(self._common_path)
                    runtime.write_json(self._common_path, document, sync=True)
                except BaseException:
                    failures = []
                    for path in reversed(attempted):
                        try:
                            original = originals[path]
                            if original is None:
                                path.unlink(missing_ok=True)
                            elif not path.exists() or path.read_bytes() != original:
                                self._write_config_bytes(path, original)
                        except OSError as error:
                            failures.append(error)
                    if failures:
                        raise OSError(
                            "配置迁移失败且无法完整恢复，请检查文件权限"
                        ) from failures[0]
                    raise
        return document

    def _connection_state(self, instance, raw, document):
        from .config import Conf

        key = manager_common.policy_key(instance_directory(instance["path"]))
        independent = document["independent_instances"].get(key, False)
        shared_values = copy.deepcopy(document["values"])
        stored = Conf(**raw)
        effective = manager_common.apply_settings(
            stored,
            manager_common.instance_values(document, key),
            preserve_mumu_template=True,
        )
        policy = dict(
            independent_configuration=independent,
            shared_values=shared_values,
            instance_override=copy.deepcopy(
                manager_common.instance_override(document, key)
            ),
            local_values={
                name: getattr(stored, name)
                for name in manager_common.LOCAL_OVERRIDE_KEYS
            },
        )
        return effective, independent, policy

    def add(self, name, path=None, targets=None):
        if (
            not isinstance(name, str)
            or not name.strip()
            or (path is not None and not isinstance(path, str))
        ):
            raise ValueError("实例名称不能为空，保存目录必须是文本")
        with self._operation():
            self._check_targets(targets)
            if path is None:
                path = self._default_instance_path()
            self._save([*self.instances, {"name": name, "path": path}])

    def _default_instance_path(self):
        root = self._storage_path.parent.resolve() / "instances"
        reserved = {
            instance_key(item["path"]) for item in self.instances if item["path"]
        }
        for number in range(1, 10001):
            candidate = root / f"instance-{number}"
            if instance_key(str(candidate)) not in reserved and not os.path.lexists(
                candidate
            ):
                return str(candidate)
        raise ValueError("没有可用的默认实例目录，请手动指定保存目录")

    def _check_targets(self, targets):
        if targets is not None and targets != [
            {key: item[key] for key in ("name", "path")} for item in self.instances
        ]:
            raise InstanceTargetChangedError("实例列表已变化，请刷新列表后重试")

    def _target_instance(self, idx, target=None):
        if target is not None and (
            type(idx) is not int
            or not 0 <= idx < len(self.instances)
            or target != {key: self.instances[idx][key] for key in ("name", "path")}
        ):
            raise InstanceTargetChangedError("实例已变化，请刷新列表后重试")
        return self.instances[idx]

    def remove(self, idx, target=None):
        with self._operation():
            instance = self._target_instance(idx, target)
            self._editable(instance, self._records())
            self._save([i for n, i in enumerate(self.instances) if n != idx])

    def rename(self, idx, name, target=None):
        if not isinstance(name, str) or not name.strip():
            raise ValueError("实例名称不能为空")
        self._update(idx, {"name": name}, target)

    def set_path(self, idx, path, target=None):
        if not isinstance(path, str) or not path.strip():
            raise ValueError("实例保存目录不能为空")
        if not Path(path).is_absolute():
            raise ValueError("请填写 Mower 所在主机上的完整目录路径")
        self._update(idx, {"path": path}, target)

    def _update(self, idx, changes, target=None):
        with self._operation():
            instance = self._target_instance(idx, target)
            records = self._records()
            self._editable(instance, records)
            updated = copy.deepcopy(self.instances)
            updated[idx].update(changes)
            self._editable(updated[idx], records)
            self._save(updated)

    def update_settings(self, idx, settings, target=None):
        settings = validate_settings(settings)
        with self._operation():
            instance = self._target_instance(idx, target)
            self._editable(instance, self._records())
            self._write_settings(instance, settings)

    def _write_settings(self, instance, settings):
        if "relay" not in settings and settings.get("token") != "":
            return self._write_instance_config(instance, settings)
        if not instance["path"]:
            raise ValueError("请先选择实例保存目录")
        relay_path = instance_directory(instance["path"]) / "relay/settings.json"
        current = relay_settings.load(relay_path)
        values = dict(settings)
        changes = values.pop("relay", {"enabled": False})
        updated = relay_settings.prepare(
            current, changes, token_ready=bool(values.get("token"))
        )
        if updated == current:
            return self._write_instance_config(instance, values)
        original = relay_path.read_bytes() if relay_path.exists() else None
        self._write_config_bytes(
            relay_path, json.dumps(updated, ensure_ascii=False).encode()
        )
        try:
            self._write_instance_config(instance, values)
        except Exception:
            if original is None:
                relay_path.unlink()
            else:
                self._write_config_bytes(relay_path, original)
            raise
        return True

    def _write_instance_config(self, instance, settings):
        if not instance["path"]:
            raise ValueError("请先选择实例保存目录")
        destination, raw = read_instance_config(instance["path"])
        current = {
            key: raw.get(key)
            if key
            in {
                "ai_assistant_enabled",
                "start_automatically",
                "extra_settings_visible",
            }
            else raw.get("webview", {}).get(key)
            for key in settings
        }
        if (
            destination.is_file()
            and "updates_enabled" not in raw
            and current == settings
            and all(
                type(current[key]) is type(value) for key, value in settings.items()
            )
        ):
            return False
        connection = {
            key: settings[key] for key in ("token", "port") if key in settings
        }
        if connection:
            raw.setdefault("webview", {}).update(connection)
        if "ai_assistant_enabled" in settings:
            raw["ai_assistant_enabled"] = settings["ai_assistant_enabled"]
        if "start_automatically" in settings:
            raw["start_automatically"] = settings["start_automatically"]
        if "extra_settings_visible" in settings:
            raw["extra_settings_visible"] = settings["extra_settings_visible"]
        elif "updates_enabled" in raw:
            raw["extra_settings_visible"] = _maintenance_permission(raw)
        raw.pop("updates_enabled", None)
        self._write_config(destination, raw)
        return True

    def _write_config(self, destination, raw):
        self._write_config_bytes(
            destination,
            yaml.dump(
                omit_empty_mumu_binding_fields(raw),
                Dumper=CoreDumper,
                allow_unicode=True,
            ).encode("utf-8"),
        )

    def _write_config_bytes(self, destination, content):
        destination.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=destination.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            runtime.replace_with_retry(temporary, destination)
        finally:
            Path(temporary).unlink(missing_ok=True)

    @staticmethod
    def _settings_snapshot(configuration):
        from . import managed_device

        return {
            **managed_device.snapshot(configuration),
            **{
                key: getattr(configuration, key)
                for key in manager_common.LOCAL_OVERRIDE_KEYS
            },
        }

    def _editor_snapshot(self, configuration, policy):
        defaults = {
            field["key"]: field["default"]
            for field in manager_common.FIELDS
            if field["key"] in manager_common.MANAGER_ONLY_KEYS
        }
        values = manager_common.effective_values(
            policy["shared_values"], override=policy["instance_override"]
        )
        return {
            **self._settings_snapshot(configuration),
            **{
                key: values.get(key, defaults[key])
                for key in manager_common.MANAGER_ONLY_KEYS
            },
        }

    @staticmethod
    def _validate_device_policy(policy):
        if policy is None:
            return
        if (
            not isinstance(policy, dict)
            or set(policy)
            not in (
                {"independent_configuration", "original_policy"},
                {"independent_configuration", "original_policy", "instance_override"},
            )
            or type(policy["independent_configuration"]) is not bool
        ):
            raise ValueError("独立连接配置格式不正确")
        if "instance_override" in policy:
            manager_common.validate_override(policy["instance_override"])

    def get_device_settings(self, idx, target):
        from . import managed_device

        with self._operation():
            instance = self._target(idx, target)
            self._editable(instance, self._records())
            if not instance["path"]:
                raise ValueError("请先选择实例保存目录")
            document = self._connection_document()
            _, raw = read_instance_config(instance["path"])
            configuration, independent, policy = self._connection_state(
                instance, raw, document
            )
            return {
                "values": self._editor_snapshot(configuration, policy),
                "fields": managed_device.fields()
                + [
                    copy.deepcopy(field)
                    for field in manager_common.FIELDS
                    if field["key"] in manager_common.MANAGER_ONLY_KEYS
                ],
                "instance_override": policy["instance_override"],
                "override_keys": sorted(
                    manager_common.LOCAL_OVERRIDE_KEYS
                    | manager_common.MANAGER_ONLY_KEYS
                ),
                "independent_configuration": independent,
                "original_policy": policy,
                "shared_keys": sorted(manager_common.SHARED_CONNECTION_KEYS),
            }

    @staticmethod
    def _device_changes(changes):
        from . import managed_device

        if not isinstance(changes, dict):
            raise ValueError("不支持的设备配置项")
        manager_changes = {
            key: value
            for key, value in changes.items()
            if key in manager_common.MANAGER_ONLY_KEYS
        }
        manager_common.validate_settings(manager_changes)
        ordinary_changes = {
            key: value
            for key, value in changes.items()
            if key not in manager_common.MANAGER_ONLY_KEYS
        }
        manager_common.validate_settings(
            {
                key: value
                for key, value in ordinary_changes.items()
                if key in manager_common.LOCAL_OVERRIDE_KEYS
            }
        )
        patch = (
            managed_device.validate_patch(ordinary_changes) if ordinary_changes else {}
        )
        return manager_changes, ordinary_changes, patch

    @staticmethod
    def _with_explicit_device_serial(configuration, serial):
        profile = configuration.device
        if serial is not None and (
            profile.preset_id
            in {"macos.bluestacks_air", "manual.other", "manual.physical"}
            or (
                profile.preset_id == "macos.mumu_pro"
                and not profile.topology_fingerprint
            )
        ):
            # A newly selected manual endpoint may equal the previous target's
            # address, which Conf.updated clears when the binding changes.
            return configuration.updated({"device": {"last_serial": serial}})
        return configuration

    def _device_draft(self, current, raw, desired, current_policy, override, patch):
        from . import managed_device
        from .config import Conf

        device = patch.get("device", {})
        explicit_serial = device.get("last_serial")
        baseline = current
        if not desired:
            baseline = Conf(**raw)
            # 取消指定后，测试与保存都使用下次托管启动的通用模板和后端。
            if "mumu_app_index" in device and device["mumu_app_index"] is None:
                baseline = baseline.updated({"device": {"mumu_app_index": None}})
            baseline = manager_common.apply_settings(
                baseline,
                manager_common.effective_values(
                    current_policy["shared_values"], override=override
                ),
            )
        if (
            "instance_name" in device
            and device["instance_name"] != baseline.device.instance_name
        ):
            device["last_serial"] = ""
            for name in managed_device.DERIVED_IDENTITY_FIELDS:
                if name != "mumu_created_timestamp":
                    device.setdefault(name, "")
        selected = self._with_explicit_device_serial(
            baseline.updated(patch), explicit_serial
        )
        if (
            current.device.mumu_app_index is not None
            and selected.device.mumu_app_index is None
            and "mumu_app_index" not in device
        ):
            raise ValueError("模拟器实例已变更，请重新指定 MuMu 应用分身或取消指定")
        return baseline, selected

    def update_device_settings(self, idx, changes, target, original, policy=None):
        from . import managed_device
        from .config import Conf

        self._validate_device_policy(policy)
        manager_changes, ordinary_changes, patch = self._device_changes(changes)
        if not changes and policy is None:
            raise ValueError("请选择需要保存的设备配置")
        derived = managed_device.DERIVED_IDENTITY_FIELDS
        submitted_identity = {
            key: value
            for key, value in patch.get("device", {}).items()
            if key in derived
        }
        candidates = None
        if any(submitted_identity.values()):
            discovery_changes = {
                key: value
                for key, value in changes.items()
                if key not in {f"device.{name}" for name in derived}
            }
            candidates = self.discover_device_settings(
                idx,
                discovery_changes,
                target,
                original,
                policy,
            ).get("candidates", [])
        with self._operation():
            instance = self._target(idx, target)
            self._editable(instance, self._records())
            if not instance["path"]:
                raise ValueError("请先选择实例保存目录")
            document = self._connection_document()
            destination, raw = read_instance_config(instance["path"])
            current, independent, current_policy = self._connection_state(
                instance, raw, document
            )
            if original != self._editor_snapshot(current, current_policy):
                raise ValueError("设备配置已变化，请重新打开编辑器")
            if policy is not None and policy["original_policy"] != current_policy:
                raise ValueError("独立连接配置已变化，请重新打开编辑器")
            desired = (
                independent if policy is None else policy["independent_configuration"]
            )
            override = manager_common.validate_override(
                policy.get("instance_override", current_policy["instance_override"])
                if policy is not None
                else current_policy["instance_override"]
            )
            if set(ordinary_changes) & (
                manager_common.LOCAL_OVERRIDE_KEYS - set(override["local_keys"])
            ):
                raise ValueError("请先为该配置项选择使用本实例值")
            if manager_changes.keys() - override["manager_values"].keys():
                raise ValueError("请先为该配置项选择使用本实例值")
            override["manager_values"].update(manager_changes)
            if not desired and set(changes) & (
                manager_common.SHARED_CONNECTION_KEYS | {"device.last_serial"}
            ):
                raise ValueError("共享连接参数只能在公共配置中修改，请先启用独立配置")
            baseline, selected = self._device_draft(
                current, raw, desired, current_policy, override, patch
            )
            manual_serial = patch.get("device", {}).get("mumu_manual_serial")
            if manual_serial:
                if selected.device.mumu_manual_serial != manual_serial:
                    raise ValueError("请先选择并保存 MuMu 实例，再填写手动连接地址")
                if manual_serial != baseline.device.mumu_manual_serial:
                    with _device_operation():
                        identity = managed_device.inspect_mumu_identity(selected.device)
                    selected = selected.updated(
                        {
                            "device": {
                                "mumu_created_timestamp": identity.mumu_created_timestamp
                            }
                        }
                    )
            app_target = _mumu_app_target(selected.device)
            if (
                app_target is not None
                and app_target != _mumu_app_target(current.device)
                and self._mumu_app_tests.get((idx, instance["name"], destination))
                != app_target
            ):
                raise ValueError(
                    "请先对所选 MuMu 应用分身进行连接测试，测试通过后再保存"
                )
            proposed = self._settings_snapshot(selected)
            if submitted_identity:
                ordinary_patch = copy.deepcopy(patch)
                for key in derived:
                    ordinary_patch.get("device", {}).pop(key, None)
                automatic = baseline.updated(ordinary_patch).device.model_dump()
                if any(proposed["device"][key] != automatic[key] for key in derived):
                    if not candidates or not any(
                        (desired or candidate.get("shared_template_matches") is True)
                        and all(
                            proposed["device"].get(key) == value
                            for key, value in candidate.get("binding", {}).items()
                            if key not in {"last_serial", "game_package_confirmed"}
                        )
                        and all(
                            key in candidate.get("binding", {})
                            for key, value in submitted_identity.items()
                            if value
                        )
                        for candidate in candidates
                    ):
                        raise ValueError(
                            "实例识别信息由检测结果维护，请重新检测并选择实例"
                        )
            if not desired:
                # Validate the binding against shared launch values, but retain
                # local connection values and their synchronized legacy aliases.
                stored = self._settings_snapshot(Conf(**raw))
                for name in (
                    manager_common.SHARED_CONNECTION_KEYS - manager_common.TEMPLATE_KEYS
                ):
                    # 分身编号与 IPC 必须成对落盘，否则实例配置无法独立加载。
                    if selected.device.mumu_app_index is not None and name in {
                        "device.screenshot_backend",
                        "device.touch_backend",
                    }:
                        continue
                    parts = name.split(".")
                    source, destination_values = stored, proposed
                    for part in parts[:-1]:
                        source, destination_values = (
                            source[part],
                            destination_values[part],
                        )
                    destination_values[parts[-1]] = source[parts[-1]]
                proposed = self._settings_snapshot(Conf(**proposed))
            for name in manager_common.LOCAL_OVERRIDE_KEYS - set(
                override["local_keys"]
            ):
                proposed[name] = getattr(Conf(**raw), name)
            # Preserve unknown private fields while synchronizing legacy aliases.
            for key, value in proposed.items():
                raw[key] = (
                    {**raw[key], **value}
                    if isinstance(raw.get(key), dict) and isinstance(value, dict)
                    else value
                )
            original_bytes = destination.read_bytes() if destination.exists() else None
            common_bytes = (
                self._common_path.read_bytes() if self._common_path.exists() else None
            )
            try:
                self._write_config(destination, raw)
                if (
                    desired != independent
                    or override != current_policy["instance_override"]
                ):
                    key = manager_common.policy_key(
                        instance_directory(instance["path"])
                    )
                    document["independent_instances"][key] = desired
                    if override != current_policy["instance_override"]:
                        document["version"] = 2
                        document.setdefault("instance_overrides", {})[key] = override
                    runtime.write_json(self._common_path, document, sync=True)
            except BaseException:
                failures = []
                for path, content in (
                    (destination, original_bytes),
                    (self._common_path, common_bytes),
                ):
                    try:
                        if content is None:
                            path.unlink(missing_ok=True)
                        elif not path.exists() or path.read_bytes() != content:
                            self._write_config_bytes(path, content)
                    except OSError as error:
                        failures.append(error)
                if failures:
                    raise OSError(
                        "配置保存失败且无法完整恢复，请检查文件权限"
                    ) from failures[0]
                raise
            self._mumu_app_tests.pop((idx, instance["name"], destination), None)
            return {"ok": True}

    def discover_device_settings(self, idx, changes, target, original, policy=None):
        return self._inspect_device_settings(idx, changes, target, original, policy)

    def test_device_settings(self, idx, changes, target, original, policy=None):
        return self._inspect_device_settings(
            idx, changes, target, original, policy, test_connection=True
        )

    def _inspect_device_settings(
        self, idx, changes, target, original, policy=None, *, test_connection=False
    ):
        from . import managed_device

        with self._operation():
            instance = self._target(idx, target)
            self._editable(instance, self._records())
            if not instance["path"]:
                raise ValueError("请先选择实例保存目录")
            document = self._connection_document()
            destination, raw = read_instance_config(instance["path"])
            if test_connection:
                test_key = (idx, instance["name"], destination)
                pending = object()
                self._mumu_app_tests[test_key] = pending
            self._validate_device_policy(policy)
            manager_changes, ordinary_changes, patch = self._device_changes(changes)
            current, independent, current_policy = self._connection_state(
                instance, raw, document
            )
            if original != self._editor_snapshot(current, current_policy):
                raise ValueError("设备配置已变化，请重新打开编辑器")
            if policy is not None and policy["original_policy"] != current_policy:
                raise ValueError("独立连接配置已变化，请重新打开编辑器")
            desired = (
                independent if policy is None else policy["independent_configuration"]
            )
            override = manager_common.validate_override(
                policy.get("instance_override", current_policy["instance_override"])
                if policy is not None
                else current_policy["instance_override"]
            )
            if set(ordinary_changes) & (
                manager_common.LOCAL_OVERRIDE_KEYS - set(override["local_keys"])
            ):
                raise ValueError("请先为该配置项选择使用本实例值")
            if manager_changes.keys() - override["manager_values"].keys():
                raise ValueError("请先为该配置项选择使用本实例值")
            override["manager_values"].update(manager_changes)
            if not desired and set(changes) & (
                manager_common.SHARED_CONNECTION_KEYS | {"device.last_serial"}
            ):
                raise ValueError("共享连接参数只能在公共配置中修改，请先启用独立配置")
            _, configuration = self._device_draft(
                current, raw, desired, current_policy, override, patch
            )
            app_target = _mumu_app_target(configuration.device)
        with _device_operation():
            result = (
                managed_device.test_connection(configuration)
                if test_connection
                else managed_device.discover(configuration)
            )
        if not desired and not test_connection:
            result = managed_device.project_shared_candidates(
                result, current_policy["shared_values"]
            )
        with self._operation():
            self._editable(self._target(idx, target), self._records())
            # 设备检查期间不持有管理器锁，过期的测试结果不能覆盖新结果。
            if test_connection and self._mumu_app_tests.get(test_key) is pending:
                if result.get("ok") is True and app_target is not None:
                    self._mumu_app_tests[test_key] = app_target
                else:
                    self._mumu_app_tests.pop(test_key)
        return result

    def _validate_shared_mumu_templates(self, document, values):
        if not any(
            values.get(key) != document["values"].get(key)
            for key in manager_common.TEMPLATE_KEYS
        ):
            return
        for instance in self.instances:
            if not instance["path"]:
                continue
            key = instance_key(instance["path"])
            if document["independent_instances"].get(key, False):
                continue
            _, raw = read_instance_config(instance["path"])
            if profile := _stored_mumu_app(raw):
                manager_common.validate_mumu_template(profile, values, instance["name"])

    def update_all_settings(self, changes, targets, common=None):
        if not isinstance(changes, list) or (not changes and common is None):
            raise ValueError("请选择需要保存的实例配置")
        if common is not None:
            if not isinstance(common, dict) or set(common) != {"values", "original"}:
                raise ValueError("公共配置格式不正确")
            common_values = manager_common.validate_settings(common["values"])
        selected = {}
        for change in changes:
            if (
                not isinstance(change, dict)
                or set(change) != {"idx", "settings"}
                or type(change["idx"]) is not int
                or change["idx"] < 0
                or change["idx"] in selected
            ):
                raise ValueError("批量实例配置格式不正确")
            selected[change["idx"]] = validate_settings(
                change["settings"], partial=True
            )
        with self._operation():
            current = [
                {"name": item["name"], "path": item["path"]} for item in self.instances
            ]
            if targets != current:
                raise InstanceTargetChangedError("实例列表已变化，请重新打开批量配置")
            if any(idx >= len(current) for idx in selected):
                raise ValueError("批量配置包含无效实例")
            if common is not None:
                if runtime.active_job():
                    raise ValueError("软件更新或进程操作期间不能修改公共配置")
                if (
                    manager_common.read_settings(self._common_path)
                    != common["original"]
                ):
                    raise ValueError("公共配置已变化，请重新打开批量配置")
            results, seen = [], set()
            deadline = monotonic() + 10
            records = self._records()
            if common is not None:
                document = manager_common.read_document(self._common_path)
                if document["version"] >= 1:
                    document = self._connection_document()
                    for key in manager_common.SHARED_CONNECTION_KEYS:
                        common_values.setdefault(key, document["values"][key])
                self._validate_shared_mumu_templates(document, common_values)
                document["values"] = common_values
                runtime.write_json(
                    self._common_path,
                    document if document["version"] else common_values,
                    sync=True,
                )
            blocked = ""
            for position, (idx, settings) in enumerate(sorted(selected.items())):
                instance = self.instances[idx]
                item = {
                    "idx": idx,
                    "name": instance["name"],
                    "status": "failed",
                    "message": "",
                }
                results.append(item)
                if monotonic() >= deadline:
                    blocked = "批量配置已达到时间上限，未执行"
                if blocked:
                    item["message"] = blocked
                    continue
                try:
                    if position:
                        records = self._records()
                except (OSError, ValueError, runtime.InstanceScanError) as error:
                    blocked = f"无法读取实例状态，未执行：{error}"
                    item["message"] = blocked
                    continue
                try:
                    self._editable(instance, records)
                    if not instance["path"]:
                        raise ValueError("未选择实例保存目录")
                    key = instance_key(instance["path"])
                    if key in seen:
                        raise ValueError("保存目录重复，已跳过")
                    seen.add(key)
                except (OSError, ValueError) as error:
                    item.update(status="skipped", message=str(error))
                    continue
                if monotonic() >= deadline:
                    blocked = "批量配置已达到时间上限，未执行"
                    item["message"] = blocked
                    continue
                try:
                    changed = self._write_settings(instance, settings)
                except (OSError, ValueError, yaml.YAMLError) as error:
                    item["message"] = str(error)
                else:
                    item.update(
                        status="updated", message="已更新" if changed else "已符合设置"
                    )
            return {"ok": True, "results": results, "common_saved": common is not None}

    def start(self, idx, target=None):
        try:
            with self._operation():
                instance = self._target_instance(idx, target)
                records = self._records()
                matches = self._matching(instance, records)
                if matches:
                    if runtime.active_job():
                        raise ValueError("软件更新或进程操作期间无法打开实例窗口")
                    if not all(r.get("managed") for r in matches):
                        raise ValueError("该实例不是由多开管理器启动")
                    if any(
                        (runtime.state_dir() / "shutdown" / f"{r['id']}.json").exists()
                        for r in matches
                    ):
                        raise ValueError("实例正在停止，无法打开窗口")
                    ready = next((r for r in matches if r.get("ready")), None)
                    if ready is None:
                        raise ValueError("实例尚未就绪，请稍后打开窗口")
                    runtime.send_instance_command(ready, "show")
                    return {"ok": True}
                if sys.platform == "win32" and mumu_windows.maintenance_active():
                    raise ValueError("正在修改 MuMu 设置，请稍后启动实例。")
                settings = self._start_settings(instance, records)
                self._connection_document()
                frozen = getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS")
                executable = Path(sys.executable).resolve().parent / (
                    "mower.exe" if sys.platform == "win32" else "mower"
                )
                command = (
                    [str(executable)]
                    if frozen
                    else [
                        sys.executable,
                        str(runtime.installation_root() / "webview_ui.py"),
                    ]
                )
                command += [instance["path"], instance["name"]]
                launch_id = uuid4().hex
                common_settings = manager_common.instance_values(
                    manager_common.read_document(self._common_path),
                    instance_directory(instance["path"]),
                )
                env = runtime.launch_environment(
                    {"data_dir": os.environ.get("MOWER_DATA_DIR", ""), "managed": True},
                    background=common_settings.get("startup_mode") == "background",
                )
                for name in tuple(env):
                    if name.startswith("MOWER_SUPERVISOR_") or name in (
                        "MOWER_RECOVERY_RUN",
                        "MOWER_RESUME_MODE",
                    ):
                        env.pop(name)
                env.update(
                    MOWER_LAUNCH_ID=launch_id,
                    MOWER_MANAGER_PORT=str(settings["port"] or 0),
                )
                process = subprocess.Popen(
                    command,
                    cwd=runtime.installation_root(),
                    env=env,
                    **runtime.hidden_console_options(),
                )
                pending = dict(
                    id=launch_id,
                    pid=process.pid,
                    kind="instance",
                    executable=command[0],
                    space=instance["path"],
                    data_dir=env.get("MOWER_DATA_DIR", ""),
                    managed=True,
                    ready=False,
                    port=settings["port"],
                )
                pending.update(runtime.process_identity(process.pid))
                key = hashlib.sha256(
                    instance_key(instance["path"]).encode()
                ).hexdigest()
                try:
                    runtime.write_json(
                        self._control_directory / f"{key}.json", pending, sync=True
                    )
                except BaseException as error:
                    try:
                        process.terminate()
                        try:
                            process.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(timeout=5)
                    except BaseException as cleanup_error:
                        error.add_note(f"关闭未登记的实例进程失败：{cleanup_error}")
                    raise
                threading.Thread(target=process.wait, daemon=True).start()
            return {"ok": True}
        except runtime.InstanceScanError as error:
            return {"ok": False, "code": "instance_scan_failed", "message": str(error)}
        except (OSError, ValueError, yaml.YAMLError) as error:
            return {"ok": False, "message": str(error)}

    def stop(self, idx, target=None):
        try:
            with self._operation():
                instance = self._target_instance(idx, target)
                matches = self._matching(instance, self._records())
                if any(not r.get("managed") for r in matches):
                    raise ValueError("该实例不是由多开管理器启动，请在实例中退出程序")
                for record in matches:
                    runtime.send_instance_command(record, "exit")
            return {"ok": True}
        except runtime.InstanceScanError as error:
            return {"ok": False, "code": "instance_scan_failed", "message": str(error)}
        except (OSError, ValueError) as error:
            return {"ok": False, "message": str(error)}

    def open_browser(self, idx, target):
        return self._open_instance_page(idx, target, action="browser")

    def open_instance_page(self, idx, target, mode=None, remember=False):
        return self._open_instance_page(idx, target, mode=mode, remember=remember)

    def _ready_instance_page(self, instance, records):
        matches = self._matching(instance, records)
        if not matches or any(not r.get("managed") for r in matches):
            raise ValueError("请先通过多开管理器启动此实例")
        if any(
            (runtime.state_dir() / "shutdown" / f"{r['id']}.json").exists()
            for r in matches
        ):
            raise ValueError("实例正在停止，无法打开网页")
        ready = next((r for r in matches if r.get("ready")), None)
        if ready is None:
            raise ValueError("实例尚未就绪，请稍后重试")
        return ready

    def _page_mode(self, mode, remember):
        if type(remember) is not bool:
            raise ValueError("记住打开方式必须是布尔值")
        if remember and mode is None:
            raise ValueError("请选择需要记住的实例页面打开方式")
        if mode is not None:
            manager_common.validate_settings({"instance_page_mode": mode})
        document = manager_common.read_document(self._common_path)
        return document, mode or document["values"].get("instance_page_mode")

    def _remember_page_mode(self, document, mode):
        if document["values"].get("instance_page_mode") == mode:
            return
        updated = copy.deepcopy(document)
        updated["values"]["instance_page_mode"] = mode
        runtime.write_json(
            self._common_path,
            updated if updated["version"] >= 1 else updated["values"],
            sync=True,
        )

    def _open_instance_page(
        self, idx, target, *, action=None, mode=None, remember=False
    ):
        try:
            with self._operation():
                if (
                    type(idx) is not int
                    or not 0 <= idx < len(self.instances)
                    or target
                    != {key: self.instances[idx][key] for key in ("name", "path")}
                ):
                    raise ValueError("实例已变化，请刷新后重试")
                ready = self._ready_instance_page(self.instances[idx], self._records())
                if action is None:
                    document, selected_mode = self._page_mode(mode, remember)
                    if mode is None:
                        selected_mode = manager_common.instance_values(
                            document, instance_directory(self.instances[idx]["path"])
                        ).get("instance_page_mode")
                    if selected_mode is None:
                        return {
                            "ok": False,
                            "needs_mode": True,
                            "message": "请选择实例页面打开方式",
                        }
                    if remember:
                        self._remember_page_mode(document, selected_mode)
                    action = "show" if selected_mode == "webview" else "browser"
                runtime.send_instance_command(ready, action)
            return {"ok": True}
        except (OSError, ValueError, runtime.InstanceScanError) as error:
            return {"ok": False, "message": str(error)}

    def open_instance_pages(self, targets, mode=None, remember=False):
        try:
            with self._operation():
                if targets is None:
                    raise ValueError("请提供当前实例列表")
                self._check_targets(targets)
                document, selected_mode = self._page_mode(mode, remember)
                deadline = monotonic() + 10
                records = self._records()
                available = []
                for idx, instance in enumerate(self.instances):
                    try:
                        self._ready_instance_page(instance, records)
                        available.append(idx)
                    except ValueError:
                        pass
                instance_modes = {
                    idx: mode
                    or manager_common.instance_values(
                        document, instance_directory(self.instances[idx]["path"])
                    ).get("instance_page_mode")
                    for idx in available
                }
                if any(instance_modes[idx] is None for idx in available):
                    return {
                        "ok": False,
                        "needs_mode": True,
                        "message": "请选择实例页面打开方式",
                    }
                results, blocked, remembered = [], "", False
                for idx, instance in enumerate(self.instances):
                    item = dict(
                        idx=idx, name=instance["name"], status="skipped", message=""
                    )
                    results.append(item)
                    if blocked or monotonic() >= deadline:
                        blocked = (
                            blocked or "打开实例页面已达到时间上限，请检查结果后重试"
                        )
                        item.update(status="failed", message=blocked)
                        continue
                    try:
                        records = self._records()
                    except (OSError, ValueError, runtime.InstanceScanError) as error:
                        blocked = str(error)
                        item.update(status="failed", message=blocked)
                        continue
                    try:
                        ready = self._ready_instance_page(instance, records)
                    except ValueError as error:
                        item["message"] = str(error)
                        continue
                    row_mode = instance_modes.get(idx)
                    if row_mode is None:
                        item["message"] = "尚未选择实例页面打开方式，请重试"
                        continue
                    if monotonic() >= deadline:
                        blocked = "打开实例页面已达到时间上限，请检查结果后重试"
                        item.update(status="failed", message=blocked)
                        continue
                    if remember and not remembered:
                        try:
                            self._remember_page_mode(document, selected_mode)
                            remembered = True
                        except (OSError, ValueError) as error:
                            blocked = str(error)
                            item.update(status="failed", message=blocked)
                            continue
                    if monotonic() >= deadline:
                        blocked = "打开实例页面已达到时间上限，请检查结果后重试"
                        item.update(status="failed", message=blocked)
                        continue
                    try:
                        runtime.send_instance_command(
                            ready, "show" if row_mode == "webview" else "browser"
                        )
                        item["status"] = "opened"
                    except (OSError, ValueError) as error:
                        item.update(status="failed", message=str(error))
                return {
                    "ok": all(item["status"] != "failed" for item in results),
                    "results": results,
                }
        except (OSError, ValueError, runtime.InstanceScanError) as error:
            return {"ok": False, "message": str(error)}

    def control_instances(self, action, targets):
        if (
            not isinstance(action, str)
            or action not in {"start", "stop"}
            or not isinstance(targets, list)
            or not targets
        ):
            raise ValueError("请选择实例及启动或停止操作")
        with self._operation():
            seen = set()
            for target in targets:
                if (
                    not isinstance(target, dict)
                    or set(target) != {"idx", "name", "path"}
                    or type(target["idx"]) is not int
                    or target["idx"] in seen
                ):
                    raise ValueError("批量操作的实例列表无效")
                seen.add(target["idx"])
                self._target_instance(
                    target["idx"], {"name": target["name"], "path": target["path"]}
                )
            results = []
            deadline = monotonic() + 10
            scan_error = None
            for target in targets:
                idx = target["idx"]
                item = {"idx": idx, "name": target["name"]}
                if scan_error is not None:
                    results.append({**item, "status": "failed", "message": scan_error})
                    continue
                if monotonic() >= deadline:
                    results.append(
                        {
                            **item,
                            "status": "skipped",
                            "message": "本批操作已达时限，尚未派发此实例",
                        }
                    )
                    continue
                try:
                    records = self._records()
                except runtime.InstanceScanError as error:
                    scan_error = str(error)
                    results.append({**item, "status": "failed", "message": scan_error})
                    continue
                instance = self.instances[idx]
                if action == "start":
                    try:
                        self._start_settings(instance, records)
                    except (OSError, ValueError, yaml.YAMLError) as error:
                        results.append(
                            {**item, "status": "skipped", "message": str(error)}
                        )
                        continue
                elif not self._matching(instance, records):
                    results.append(
                        {**item, "status": "skipped", "message": "实例已停止"}
                    )
                    continue
                if monotonic() >= deadline:
                    results.append(
                        {
                            **item,
                            "status": "skipped",
                            "message": "本批操作已达时限，尚未派发此实例",
                        }
                    )
                    continue
                result = getattr(self, action)(
                    idx, {"name": target["name"], "path": target["path"]}
                )
                if result.get("code") == "instance_scan_failed":
                    scan_error = result["message"]
                results.append(
                    {
                        **item,
                        "status": "dispatched" if result["ok"] else "failed",
                        "message": (
                            "已派发启动请求" if action == "start" else "已派发停止请求"
                        )
                        if result["ok"]
                        else result["message"],
                    }
                )
            return {
                "ok": all(row["status"] != "failed" for row in results),
                "results": results,
            }

    def start_all(self, targets=None):
        return self._bulk("start", targets=targets)

    def stop_all(self, targets=None):
        return self._bulk("stop", targets=targets)

    def _bulk(self, action, *, targets=None):
        with self._operation():
            self._check_targets(targets)
            results = []
            indices = range(len(self.instances))
            for idx in indices:
                if action == "start":
                    records = self._records()
                    try:
                        self._start_settings(self.instances[idx], records)
                    except (OSError, ValueError, yaml.YAMLError):
                        continue
                    # 复用 start 的再次检查；大量实例时会增加登记扫描和端口探测开销。
                results.append(getattr(self, action)(idx))
        failures = [r["message"] for r in results if not r["ok"]]
        return {"ok": not failures, "message": "；".join(dict.fromkeys(failures))}
