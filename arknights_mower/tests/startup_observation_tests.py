"""普通启动遇到不完整的干员观测时，先实读并保存，再派发任务。"""

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from arknights_mower.tests.process_crash_recovery_tests import (
    configure_simulate,
    isolate_main_run,
    pending_tasks,
)
from arknights_mower.tests.process_crash_recovery_tests import (
    notice as _notice,
)
from arknights_mower.tests.process_crash_recovery_tests import (
    observed_scheduler as _observed_scheduler,
)
from arknights_mower.tests.process_crash_recovery_tests import (
    offline as _offline,
)
from arknights_mower.utils import crash_recovery, update_runtime
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.device.recovery import DeviceRecoveryError

notice = _notice
offline = _offline
observed_scheduler = _observed_scheduler


@pytest.fixture
def startup(offline, observed_scheduler, notice, monkeypatch):
    update_runtime.write_json(notice, {"active": False, "phase": "resolved"})
    solver = observed_scheduler
    original, future = pending_tasks()
    original.plan = {"central": ["夕"]}
    original.run_order_original_roster = {"central": ["夕"]}
    original.run_order_restore_pending = True
    solver.tasks = [original, future]
    assert offline.record.save_current_state()
    solver.tasks = []
    configure_simulate(offline, monkeypatch, solver)
    isolate_main_run(offline, monkeypatch)
    monkeypatch.setattr(offline.main, "_main", offline.main.simulate)
    boundary = Mock(side_effect=MowerExit)
    monkeypatch.setattr(offline.main, "refresh_resource_at_boundary", boundary)
    solver._read_room_mood = Mock()
    yield solver
    offline.io.assert_not_called()


@pytest.mark.parametrize(
    "mode, missing",
    [
        ("0", "mood"),
        ("0", "time_stamp"),
        ("0", "depletion_rate"),
        ("1", "_current_room"),
        ("3", "current_index"),
    ],
)
def test_incomplete_operator_observation_is_replaced_before_dispatch(
    offline, startup, mode, missing, monkeypatch
):
    solver = startup
    saved = offline.record.load_state(strict=True)
    del vars(saved["operators"]["夕"])[missing]
    if mode == "1":
        saved["tasks"] = []
    crash_recovery.request_resume(mode)
    write = Mock(wraps=offline.record.save_current_state)
    monkeypatch.setattr(offline.record, "save_current_state", write)
    observed_at = datetime.now()

    def read(room, *, force_mood, strict_observation):
        assert force_mood and strict_observation
        assert not solver._state_restore_complete
        assert solver.defer_backup_plan_until_mood_read
        write.assert_not_called()
        if room == "central":
            op = solver.op_data.operators["夕"]
            op.current_room, op.current_index = room, 0
            op.time_stamp, op.mood = observed_at, 17

    solver._read_room_mood.side_effect = read

    def dispatch():
        assert solver._state_restore_complete
        assert crash_recovery.pending_start_type() is None
        assert solver._read_room_mood.call_count == len(solver.op_data.plan)
        write.assert_called_once_with()
        restored = offline.record.load_state(strict=True)
        op = restored["operators"]["夕"]
        assert (op.mood, op.time_stamp) == (17, observed_at)
        assert (op.current_room, op.current_index) == ("central", 0)
        if mode == "1":
            assert restored["tasks"] == []
        else:
            compensation, appointment = restored["tasks"]
            assert compensation.run_order_restore_pending
            assert compensation.run_order_original_roster == {"central": ["夕"]}
            assert appointment.time == saved["tasks"][1].time
        raise MowerExit

    offline.main.refresh_resource_at_boundary.side_effect = dispatch
    offline.main.main(saved)
    offline.main.refresh_resource_at_boundary.assert_called_once_with()


@pytest.mark.parametrize("fault", ["read", "write", "core", "stop", "memory"])
def test_incomplete_startup_preserves_original_snapshot(
    offline, startup, monkeypatch, fault
):
    solver = startup
    saved = offline.record.load_state(strict=True)
    del saved["operators"]["夕"].time_stamp
    crash_recovery.request_resume("3")
    if fault == "core":
        del saved["operators"]["夕"].group
    assert offline.record.save_state_to_db(saved)

    def original_blob():
        with offline.record._conn() as db:
            return db.execute("SELECT state FROM saved_state").fetchone()[0]

    before = original_blob()
    write = Mock(return_value=False)
    monkeypatch.setattr(offline.record, "save_current_state", write)
    errors = {
        "read": RuntimeError("missing room"),
        "stop": MowerExit(),
        "memory": MemoryError(),
    }
    if fault in errors:
        solver._read_room_mood.side_effect = [None, errors[fault]]
    if fault == "stop":
        offline.main.main(saved)
    elif fault == "memory":
        with pytest.raises(MemoryError):
            offline.main.main(saved)
    else:
        with pytest.raises(crash_recovery.SnapshotRestoreError) as raised:
            offline.main.main(saved)
        assert raised.value.__cause__ is not None
    assert write.call_count == (1 if fault == "write" else 0)
    assert not solver._state_restore_complete
    offline.main.refresh_resource_at_boundary.assert_not_called()
    assert crash_recovery.pending_start_type() == "3"
    assert before == original_blob()


def test_device_error_during_startup_observation_uses_device_recovery(
    offline, startup, monkeypatch
):
    saved = offline.record.load_state(strict=True)
    del saved["operators"]["夕"].time_stamp
    fault = DeviceRecoveryError("device unavailable")
    startup.back_to_infrastructure.side_effect = [fault, None]
    resume = Mock()
    monkeypatch.setattr(offline.main, "_resume_device_dispatch", resume)
    offline.main.main(saved)
    resume.assert_called_once_with(startup, fault)
    offline.main.initialize.assert_called_once()
    offline.main.refresh_resource_at_boundary.assert_called_once_with()


def test_complete_observation_keeps_backup_plan_failure_outside_snapshot_retry(
    offline, startup
):
    saved = offline.record.load_state(strict=True)
    startup.op_data.backup_plans = [SimpleNamespace(name="副表")]
    startup.backup_plan_solver = Mock(side_effect=ValueError("invalid plan"))
    with pytest.raises(ValueError, match="invalid plan"):
        offline.main.main(saved)
    startup._read_room_mood.assert_not_called()
    offline.main.refresh_resource_at_boundary.assert_not_called()
