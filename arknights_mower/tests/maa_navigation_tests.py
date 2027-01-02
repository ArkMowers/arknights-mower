"""Activity navigation survives MAA task-directory precedence."""

import json
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import arknights_mower.solvers.base_schedule as base_schedule
from arknights_mower.solvers.base_scheduler import maa_parameters, maa_session
from arknights_mower.tests.maa_process_helpers import fake_sdk_worker
from arknights_mower.utils.config.conf import Conf
from arknights_mower.utils.maa_storage import storage_root


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.setattr("arknights_mower.utils.maa_process.MaaProcess", fake_sdk_worker)
    installed = tmp_path / "resource" / "tasks" / "tasks.json"
    installed.parent.mkdir(parents=True)
    installed.write_text('{"FightBegin": {"algorithm": "JustReturn"}}')
    hotfix = storage_root(tmp_path) / "cache/resource/tasks/hotfix/ocr_replace.json"
    hotfix.parent.mkdir(parents=True)
    hotfix.write_text('{"BattleStageNameHotfix": {"ocrReplace": [["YVV", "YW"]]}}')
    legacy = storage_root(tmp_path) / "cache/resource/tasks.json"
    legacy.write_text('{"Expired-8": {"algorithm": "JustReturn"}}')
    navigation = storage_root(tmp_path) / "cache/resource/tasks/tasks.json"
    payload = {"YW-8": {"algorithm": "JustReturn", "sub": ["YW-8@YW-OpenOpt"]}}
    response = MagicMock()
    response.__enter__.return_value.content = json.dumps(payload).encode()
    get = MagicMock(return_value=response)
    monkeypatch.setattr(maa_session.requests, "get", get)
    monkeypatch.setattr(maa_session, "save_exception", MagicMock())
    monkeypatch.setattr(maa_session, "send_message", MagicMock())
    monkeypatch.setattr(maa_parameters, "get_server_weekday", lambda: 0)
    monkeypatch.setattr(maa_session, "battle_inventory_active", threading.Event())
    monkeypatch.setattr(base_schedule.config, "stop_maa", threading.Event())
    monkeypatch.setenv("MOWER_ANDROID", "0")
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(
        base_schedule.config,
        "conf",
        Conf(
            maa_path=str(tmp_path),
            maa_adb_path="configured-adb",
            maa_conn_preset="General",
            maa_stage_inventory_enable=False,
            maa_weekly_plan=[
                {"weekday": day, "stage": ["YW-8"], "medicine": 0}
                for day in ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
            ],
        ),
    )
    from arknights_mower.utils import maa_stage_inventory

    monkeypatch.setattr(
        maa_stage_inventory, "load_inventory_snapshot", lambda: ({}, None)
    )
    asst = MagicMock()
    asst.return_value.get_version.return_value = "v6.test"
    (tmp_path / "MaaCore.dll").write_bytes(b"offline core")
    monkeypatch.setattr(
        "arknights_mower.utils.maa_runtime.read_installed_version",
        MagicMock(return_value="v6.test"),
    )
    loaded = {}

    def load(*, path, incremental_path, user_dir):
        loaded.clear()
        for root in (path, incremental_path):
            resource = Path(root) / "resource"
            directory = resource / "tasks"
            files = list(directory.rglob("*.json")) if directory.is_dir() else []
            if not directory.is_dir() and (resource / "tasks.json").is_file():
                files = [resource / "tasks.json"]
            layer = {}
            for file in files:
                tasks = json.loads(file.read_text(encoding="utf-8"))
                if layer.keys() & tasks.keys():
                    return False
                layer.update(tasks)
            loaded.update(layer)
        return True

    asst.load.side_effect = load
    asst.return_value.connect.return_value = True
    asst.return_value.running.return_value = False
    asst.return_value.append_task.side_effect = lambda kind, params: (
        17 if kind != "Fight" or params["stage"] in loaded else 0
    )
    monkeypatch.setitem(sys.modules, "asst", MagicMock())
    monkeypatch.setitem(sys.modules, "asst.asst", SimpleNamespace(Asst=asst))
    monkeypatch.setitem(
        sys.modules,
        "asst.utils",
        SimpleNamespace(InstanceOptionType=SimpleNamespace(touch_type=2), Message=int),
    )
    guard = MagicMock()
    monkeypatch.setattr(maa_session, "guard_adb", guard)
    solver = object.__new__(base_schedule.BaseSchedulerSolver)
    solver.MAA = None
    solver.device = SimpleNamespace(
        client=SimpleNamespace(adb_bin="verified-adb", device_id="USB-123")
    )
    solver.maybe_switch_expired_activity_plan = MagicMock()
    yield SimpleNamespace(
        target=tmp_path,
        solver=solver,
        asst=asst,
        navigation=navigation,
        payload=payload,
        response=response,
        get=get,
        guard=guard,
        loaded=loaded,
        hotfix=hotfix,
        legacy=legacy,
        installed=installed,
    )
    if solver.MAA is not None:
        solver.MAA.stop()


def test_navigation_loads_with_existing_hotfix_directory_and_dispatches(runtime):
    runtime.navigation.write_text('{"Previous-8": {"algorithm": "JustReturn"}}')
    before = {
        p: p.read_bytes() for p in (runtime.hotfix, runtime.legacy, runtime.installed)
    }
    runtime.solver.initialize_maa()
    runtime.solver.append_maa_task("Fight")
    assert json.loads(runtime.navigation.read_text(encoding="utf-8")) == runtime.payload
    assert "YW-8" in runtime.loaded
    assert "Previous-8" not in runtime.loaded
    assert "BattleStageNameHotfix" in runtime.loaded
    assert runtime.solver.stages == ["YW-8"]
    assert {p: p.read_bytes() for p in before} == before
    runtime.guard.assert_called_once_with("verified-adb", timeout=10)


@pytest.fixture
def android(runtime, monkeypatch):
    monkeypatch.setenv("MOWER_ANDROID", "1")
    bridge = MagicMock()
    maa = SimpleNamespace(Asst=runtime.asst)
    monkeypatch.setitem(sys.modules, "mower_android", SimpleNamespace(maa=maa))
    monkeypatch.setitem(sys.modules, "mower_android.maa", maa)
    monkeypatch.setitem(
        sys.modules, "mower_android.bridge", SimpleNamespace(Bridge=lambda: bridge)
    )
    runtime.asst.return_value.append_task.side_effect = None
    runtime.asst.return_value.append_task.return_value = 34
    base_schedule.config.conf.maa_weekly_plan[0].stage = ["1-7"]
    runtime.installed.write_text(
        json.dumps(
            {
                "ToChapterNew": {
                    "algorithm": "JustReturn",
                    "next": ["ClickChapterNew", "Stop"],
                },
                "ClickChapterNew": {"algorithm": "OcrDetect", "text": ["乐章收录"]},
            }
        ),
        encoding="utf-8",
    )
    yield bridge
    runtime.solver.release_maa()


@pytest.mark.parametrize("source", ["download", "cache", "offline"])
def test_android_fight_requires_chapter_entry_before_swiping(runtime, android, source):
    original = runtime.installed.read_bytes()
    cache = runtime.target / "cache/resource/tasks.json"
    if source == "cache":
        cache.parent.mkdir(parents=True)
        cache.write_text(json.dumps(runtime.payload), encoding="utf-8")
    if source != "download":
        runtime.get.side_effect = RuntimeError("offline")

    runtime.solver.initialize_maa()
    runtime.solver.append_maa_task("Fight")

    # A stale terminal frame must not match Stop and advance to SwipeUpToEpisode.
    expected = {} if source == "offline" else runtime.payload
    android.call.assert_called_once_with(
        "maa_navigation",
        tasks={**expected, "ToChapterNew": {"next": ["ClickChapterNew"]}},
    )
    assert runtime.asst.return_value.append_task.call_args.args[1]["stage"] == "1-7"
    assert runtime.installed.read_bytes() == original
    if source == "offline":
        assert not cache.exists()
    else:
        assert json.loads(cache.read_text(encoding="utf-8")) == runtime.payload


@pytest.mark.parametrize("source", ["installed", "download"])
def test_android_respects_updated_chapter_navigation(runtime, android, source):
    changed = {"ToChapterNew": {"next": ["NewChapterEntry"]}}
    if source == "installed":
        runtime.installed.write_text(json.dumps(changed), encoding="utf-8")
    else:
        runtime.payload.update(changed)
        runtime.response.__enter__.return_value.content = json.dumps(
            runtime.payload
        ).encode()
    runtime.solver.initialize_maa()
    android.call.assert_called_once_with("maa_navigation", tasks=runtime.payload)


def test_duplicate_cached_tasks_are_reported_as_resource_load_failure(runtime):
    duplicate = runtime.hotfix.parent / "duplicate.json"
    duplicate.write_bytes(runtime.hotfix.read_bytes())
    with pytest.raises(RuntimeError, match="MAA.*资源加载失败"):
        runtime.solver.initialize_maa()
    runtime.asst.assert_not_called()


@pytest.mark.parametrize(
    "previous", [None, b'{"Previous-8": {"algorithm": "JustReturn"}}\n']
)
def test_rejected_download_restores_previous_navigation(runtime, previous):
    if previous is not None:
        runtime.navigation.write_bytes(previous)
    runtime.asst.load.return_value = False
    runtime.asst.load.side_effect = None
    with pytest.raises(RuntimeError, match="MAA.*资源加载失败"):
        runtime.solver.initialize_maa()
    if previous is None:
        assert not runtime.navigation.exists()
    else:
        assert runtime.navigation.read_bytes() == previous
    runtime.guard.assert_not_called()
    runtime.asst.return_value.connect.assert_not_called()
    assert runtime.hotfix.exists()
    assert runtime.legacy.exists()


def test_older_resource_layout_downloads_navigation_to_root_cache(runtime):
    runtime.installed.unlink()
    runtime.installed.parent.rmdir()
    runtime.hotfix.unlink()
    runtime.hotfix.parent.rmdir()
    runtime.navigation.parent.rmdir()
    (runtime.installed.parents[1] / "tasks.json").write_text('{"FightBegin": {}}')
    runtime.solver.initialize_maa()
    assert json.loads(runtime.legacy.read_text(encoding="utf-8")) == runtime.payload
    assert not runtime.navigation.exists()
    assert "YW-8" in runtime.loaded


@pytest.mark.parametrize("reject_load", [False, True])
def test_refresh_uses_layout_after_worker_cleanup(runtime, monkeypatch, reject_load):
    runtime.installed.unlink()
    runtime.installed.parent.rmdir()
    prior_legacy = runtime.legacy.read_bytes()
    prior_split = b'{"Split-8": {}}'
    runtime.navigation.write_bytes(prior_split)

    def switch_to_split_layout(_target):
        runtime.installed.parent.mkdir()
        runtime.installed.write_text('{"FightBegin": {}}', encoding="utf-8")

    monkeypatch.setattr(
        "arknights_mower.utils.maa_process.close_idle_maa_processes",
        switch_to_split_layout,
    )
    if reject_load:

        def reject(**kwargs):
            assert json.loads(runtime.navigation.read_bytes()) == runtime.payload
            return False

        runtime.asst.load.side_effect = reject
        with pytest.raises(RuntimeError, match="MAA.*资源加载失败"):
            runtime.solver.initialize_maa()
        assert runtime.navigation.read_bytes() == prior_split
    else:
        runtime.solver.initialize_maa()
        runtime.solver.append_maa_task("Fight")
        assert runtime.solver.stages == ["YW-8"]
        assert json.loads(runtime.navigation.read_bytes()) == runtime.payload

    runtime.get.assert_called_once()
    assert runtime.legacy.read_bytes() == prior_legacy


def test_native_read_access_time_does_not_prevent_navigation_restore(runtime):
    previous = b'{"Previous-8": {"algorithm": "JustReturn"}}\n'
    runtime.navigation.write_bytes(previous)

    def reject(**kwargs):
        value = runtime.navigation.stat()
        os.utime(
            runtime.navigation,
            ns=(value.st_atime_ns + 1_000_000_000, value.st_mtime_ns),
        )
        return False

    runtime.asst.load.side_effect = reject
    with pytest.raises(RuntimeError, match="MAA.*资源加载失败"):
        runtime.solver.initialize_maa()
    assert runtime.navigation.read_bytes() == previous
    runtime.guard.assert_not_called()


def test_loading_failure_does_not_overwrite_independently_replaced_navigation(runtime):
    independent = b'{"Independent": {"algorithm": "JustReturn"}}'
    runtime.navigation.write_text('{"Previous": {}}')

    def reject(**kwargs):
        replacement = runtime.navigation.with_suffix(".replacement")
        replacement.write_bytes(independent)
        replacement.replace(runtime.navigation)
        return False

    runtime.asst.load.side_effect = reject
    with pytest.raises(RuntimeError, match="MAA.*资源加载失败"):
        runtime.solver.initialize_maa()
    assert runtime.navigation.read_bytes() == independent


def test_other_mower_reader_skips_navigation_download_and_allows_connection(runtime):
    from arknights_mower.utils.maa_process import installation_lease

    previous = b'{"Previous": {}}'
    runtime.navigation.write_bytes(previous)
    with installation_lease(runtime.target):
        runtime.solver.initialize_maa()
    assert runtime.navigation.read_bytes() == previous
    runtime.get.assert_not_called()
    runtime.asst.return_value.connect.assert_called_once()


@pytest.mark.parametrize("reject_load", [False, True])
def test_denied_navigation_snapshot_skips_refresh_and_checks_resources(
    runtime, monkeypatch, reject_load
):
    from arknights_mower.utils.maa_process import installation_lease, navigation_lease
    from arknights_mower.utils.maa_update import MaaUpdateError

    previous = b'{"YW-8": {"algorithm": "JustReturn"}}'
    runtime.navigation.write_bytes(previous)
    original_open = Path.open
    original_load = runtime.asst.load.side_effect

    def deny_snapshot(path, mode="r", *args, **kwargs):
        if path == runtime.navigation and mode == "rb":
            raise PermissionError(13, "denied", str(path))
        return original_open(path, mode, *args, **kwargs)

    def load(**kwargs):
        with pytest.raises(MaaUpdateError, match="其他实例"):
            navigation_lease(runtime.target)
        with pytest.raises(MaaUpdateError, match="其他实例"):
            installation_lease(runtime.target, exclusive=True)
        return not reject_load and original_load(**kwargs)

    runtime.asst.load.side_effect = load
    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", deny_snapshot)
        if reject_load:
            with pytest.raises(RuntimeError, match="MAA.*资源加载失败"):
                runtime.solver.initialize_maa()
            runtime.guard.assert_not_called()
            runtime.asst.return_value.connect.assert_not_called()
        else:
            runtime.solver.initialize_maa()
            runtime.solver.append_maa_task("Fight")
            assert runtime.solver.stages == ["YW-8"]
            runtime.asst.return_value.connect.assert_called_once()
            runtime.solver.release_maa()

    runtime.asst.load.assert_called_once()
    runtime.get.assert_not_called()
    assert runtime.navigation.read_bytes() == previous
    with (
        navigation_lease(runtime.target),
        installation_lease(runtime.target, exclusive=True),
    ):
        pass


def test_denied_snapshot_prevents_growth_task_rewrite(runtime, monkeypatch):
    from arknights_mower.utils.maa_backup import MaaCallError
    from arknights_mower.utils.maa_process import installation_lease, navigation_lease

    monkeypatch.setattr(base_schedule.config.conf, "maa_growth_enable", True)
    previous = b'{"YW-8": {"algorithm": "JustReturn"}}'
    runtime.navigation.write_bytes(previous)
    original_open = Path.open
    denied = False

    def deny_once(path, mode="r", *args, **kwargs):
        nonlocal denied
        if path == runtime.navigation and mode == "rb" and not denied:
            denied = True
            raise PermissionError(13, "denied", str(path))
        return original_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", deny_once)
    with pytest.raises(MaaCallError, match="干员培养"):
        runtime.solver.initialize_maa()

    assert denied
    assert runtime.navigation.read_bytes() == previous
    runtime.get.assert_not_called()
    runtime.asst.load.assert_not_called()
    runtime.guard.assert_not_called()
    runtime.asst.return_value.connect.assert_not_called()
    with (
        navigation_lease(runtime.target),
        installation_lease(runtime.target, exclusive=True),
    ):
        pass


def test_loaded_client_allows_private_navigation_refresh_and_dispatch(
    runtime, monkeypatch
):
    from arknights_mower.utils.maa_update import MaaUpdateError

    runtime.navigation.write_bytes(b'{"Previous": {}}')
    client_navigation = runtime.target / "cache/resource/tasks/tasks.json"
    client_navigation.parent.mkdir(parents=True)
    client_payload = b'{"Standalone-8": {}}'
    client_navigation.write_bytes(client_payload)
    guard = MagicMock(side_effect=MaaUpdateError("MAA 核心仍被其他进程使用"))
    monkeypatch.setattr("arknights_mower.utils.maa_process.maa_client_guard", guard)

    runtime.solver.initialize_maa()
    runtime.solver.append_maa_task("Fight")

    runtime.get.assert_called_once()
    assert json.loads(runtime.navigation.read_bytes()) == runtime.payload
    assert runtime.solver.stages == ["YW-8"]
    assert client_navigation.read_bytes() == client_payload


def test_loaded_client_protects_aliased_navigation(runtime, monkeypatch):
    from arknights_mower.utils.maa_update import MaaUpdateError

    client_tasks = runtime.target / "cache/resource/tasks"
    client_tasks.parent.mkdir(parents=True)
    if os.name == "nt":
        from _winapi import CreateJunction

        CreateJunction(str(runtime.navigation.parent), str(client_tasks))
    else:
        client_tasks.symlink_to(runtime.navigation.parent, target_is_directory=True)
    client_navigation = client_tasks / "tasks.json"
    client_payload = b'{"Standalone-8": {}}'
    client_navigation.write_bytes(client_payload)
    guard = MagicMock(side_effect=MaaUpdateError("Client occupied"))
    monkeypatch.setattr("arknights_mower.utils.maa_process.maa_client_guard", guard)

    runtime.solver.initialize_maa()

    assert client_navigation.read_bytes() == client_payload
    runtime.get.assert_not_called()
    runtime.asst.return_value.connect.assert_called_once()


def test_concurrent_navigation_refresh_uses_cache_without_download(runtime):
    from arknights_mower.utils.maa_process import installation_lease, navigation_lease

    target = runtime.target
    previous = b'{"Previous": {}}'
    runtime.navigation.write_bytes(previous)
    with navigation_lease(target), installation_lease(target):
        runtime.solver.initialize_maa()
    runtime.get.assert_not_called()
    assert runtime.navigation.read_bytes() == previous
    runtime.asst.return_value.connect.assert_called_once()


def test_navigation_refresh_allows_readers_and_serializes_other_refreshes(runtime):
    from arknights_mower.utils.maa_process import installation_lease, navigation_lease

    response = runtime.response

    def get(*args, **kwargs):
        with installation_lease(runtime.target):
            pass
        with pytest.raises(RuntimeError, match="其他实例"):
            navigation_lease(runtime.target)
        return response

    runtime.get.side_effect = get
    runtime.solver.initialize_maa()
    assert json.loads(runtime.navigation.read_bytes()) == runtime.payload
    runtime.get.assert_called_once()


def test_oversized_previous_navigation_is_preserved_without_downloading(runtime):
    previous = b" " * (4 * 1024 * 1024 + 1)
    runtime.navigation.write_bytes(previous)
    with pytest.raises(RuntimeError, match="大小限制"):
        runtime.solver.initialize_maa()
    assert runtime.navigation.read_bytes() == previous
    runtime.get.assert_not_called()


def test_growth_rules_override_downloaded_tasks_and_cached_fallback(runtime):
    base_schedule.config.conf.maa_growth_enable = True
    original = runtime.installed.read_bytes()
    runtime.payload["OperProgress@Dualchip"] = {
        "algorithm": "JustReturn",
        "action": "ClickRect",
    }
    runtime.response.__enter__.return_value.content = json.dumps(
        runtime.payload
    ).encode()
    runtime.solver.initialize_maa()
    assert runtime.loaded["OperProgress@Dualchip"]["action"] == "DoNothing"
    assert runtime.loaded["OperProgress@Dualchip"]["templThreshold"] == 2.0
    assert runtime.loaded["MowerGrowthCatalyst@Purchase"]["next"] == [
        "CreditShop-Bought"
    ]
    assert "YW-8" in runtime.loaded
    runtime.solver.MAA.stop()
    runtime.solver.release_maa()
    runtime.navigation.write_text(json.dumps(runtime.payload))
    runtime.get.side_effect = RuntimeError("offline")
    runtime.solver.initialize_maa()
    assert runtime.loaded["OperProgress@Dualchip"]["templThreshold"] == 2.0
    assert runtime.loaded["MowerGrowthCatalyst@Begin"]["text"] == ["凭证交易所"]
    assert (
        json.loads(runtime.navigation.read_text(encoding="utf-8"))[
            "OperProgress@Dualchip"
        ]["action"]
        == "DoNothing"
    )
    assert runtime.installed.read_bytes() == original


@pytest.mark.parametrize("offline", [False, True])
def test_batch_purchase_quantity_reaches_sdk_resource_loader(runtime, offline):
    from arknights_mower.utils.maa_catalyst import task_quantity

    base_schedule.config.conf.maa_growth_enable = True
    if offline:
        runtime.navigation.write_text(json.dumps(runtime.payload))
        runtime.get.side_effect = RuntimeError("offline")
    with task_quantity(5):
        runtime.solver.initialize_maa()
    assert "MowerGrowthCatalyst5@Begin" in runtime.loaded
    assert "MowerGrowthCatalyst@Begin" not in runtime.loaded
    assert runtime.loaded["MowerGrowthCatalyst5@Purchase"]["text"] == ["5"]
    assert runtime.loaded["MowerGrowthCatalyst5@Increase4"]["next"] == [
        "MowerGrowthCatalyst5@Purchase"
    ]
    assert runtime.loaded["OperProgress@Dualchip"]["templThreshold"] == 2.0
