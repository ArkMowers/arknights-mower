"""Registration matching through the desktop manager's list and action entry points."""

from contextlib import nullcontext
from unittest.mock import Mock

import pytest

from arknights_mower.utils import manager_instances as controls
from arknights_mower.utils import update_runtime as runtime
from manager import Api


@pytest.fixture
def listing(tmp_path, monkeypatch):
    records = []
    monkeypatch.setattr(runtime, "state_dir", lambda: tmp_path / "runtime")
    monkeypatch.setattr(runtime, "instances", lambda **kwargs: records.copy())
    monkeypatch.setattr(runtime, "active_job", lambda: False)
    return Api(tmp_path / "instances.json", window=object()), records


def test_refresh_resolves_each_registration_once_and_keeps_all_matches(
    listing, tmp_path, monkeypatch
):
    manager, records = listing
    manager.add("first", str(tmp_path / "first"))
    manager.add("alias", str(tmp_path / "first" / ".." / "first"))
    manager.add("second", str(tmp_path / "second"))
    first = tmp_path / "other" / ".." / "first"
    second = tmp_path / "other" / ".." / "second"
    records.extend(
        [
            dict(
                kind="instance", id="live", space=str(first), managed=True, ready=True
            ),
            dict(
                kind="instance",
                id="pending",
                data_dir=str(tmp_path),
                space="first",
                managed=False,
            ),
            dict(kind="instance", id="next", data_dir=str(second), managed=True),
        ]
    )
    resolve = Mock(wraps=controls.instance_key)
    monkeypatch.setattr(controls, "instance_key", resolve)

    rows = manager.get_instances()

    assert [row["state"] for row in rows] == ["running", "running", "starting"]
    for row in rows[:2]:
        assert not row["can_stop"] and not row["can_open_browser"]
    assert rows[2]["can_stop"] and not rows[2]["can_open_browser"]
    assert all(not row["editable"] and not row["can_start"] for row in rows)
    paths = [args[0] for args, _ in resolve.call_args_list]
    assert paths.count(str(first)) == paths.count(str(second)) == 1


def test_refresh_rechecks_fixed_port_reserved_by_another_directory(
    listing, tmp_path, monkeypatch
):
    manager, records = listing
    manager.add("target", str(tmp_path / "target"))
    manager.update_settings(0, {"token": "", "port": 58001})
    records.append(
        dict(kind="instance", id="other", space=str(tmp_path / "other"), port=58001)
    )
    probe = Mock()
    sockets = Mock()
    sockets.socket.return_value = nullcontext(probe)
    monkeypatch.setattr(controls, "socket", sockets)

    row = manager.get_instances()[0]
    assert row["state"] == "stopped" and row["editable"]
    assert not row["can_start"] and "端口 58001 已被其他实例使用" in row["reason"]
    sockets.socket.assert_not_called()

    records.clear()
    assert manager.get_instances()[0]["can_start"]
    probe.bind.assert_called_once_with(("127.0.0.1", 58001))


def test_refresh_and_actions_recheck_registration_changes(
    listing, tmp_path, monkeypatch
):
    manager, records = listing
    path = str(tmp_path / "target")
    manager.add("first", path)
    records.append(
        dict(kind="instance", id="live", space=path, managed=True, ready=True)
    )
    assert manager.get_instances()[0]["can_open_browser"]

    records.clear()
    assert not manager.open_browser(0, manager.instances[0].copy())["ok"]
    assert not (runtime.state_dir() / "commands").exists()
    assert manager.get_instances()[0]["editable"]

    records.append(dict(kind="instance", id="new", space=path, managed=False))
    choose = Mock(side_effect=AssertionError("cannot select a live directory"))
    monkeypatch.setattr("manager.choose_instance_directory", choose)
    with pytest.raises(ValueError, match="进程运行"):
        manager.select_path(0)
    assert not manager.get_instances()[0]["can_stop"]
    records.clear()
    monkeypatch.setattr(runtime, "active_job", lambda: True)
    row = manager.get_instances()[0]
    assert not row["can_start"] and not row["editable"]
    assert "软件更新" in row["reason"]


def test_registration_path_failure_cannot_look_like_a_stopped_instance(
    listing, tmp_path, monkeypatch
):
    manager, records = listing
    inaccessible = str(tmp_path / "unavailable")
    records.append(dict(kind="instance", id="live", space=inaccessible))
    resolve = controls.instance_key

    def resolve_path(path):
        if path == inaccessible:
            raise PermissionError("unavailable")
        return resolve(path)

    monkeypatch.setattr(controls, "instance_key", resolve_path)
    manager.add("blank", "")
    assert not manager.get_instances()[0]["can_start"]
    manager.add("target", str(tmp_path / "target"))
    with pytest.raises(PermissionError, match="unavailable"):
        manager.get_instances()
