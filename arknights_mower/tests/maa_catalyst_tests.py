"""Custom-only catalyst admission, payment receipts and stale-cloud recovery."""

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from arknights_mower.solvers import growth as runner
from arknights_mower.solvers import record
from arknights_mower.utils import config
from arknights_mower.utils import maa_catalyst as catalyst
from arknights_mower.utils.depot import cloud_inventory_snapshot

pytestmark = pytest.mark.usefixtures("income_db")


@pytest.fixture
def stock(monkeypatch):
    monkeypatch.setattr(config, "conf", config.Conf(maa_growth_enable=True))
    monkeypatch.setattr(config, "stop_mower", config.Event())
    monkeypatch.setattr(config, "stop_maa", config.Event())
    record.battle_inventory_active.clear()
    record.save_inventory_counts({"芯片助剂": 3, "采购凭证": 180})


def test_custom_purchase_stops_at_one_item_without_manufacturing():
    tasks = catalyst.custom_tasks()
    assert tasks[catalyst.ENTRY]["text"] == ["凭证交易所"]
    assert tasks["MowerGrowthCatalyst@Purchase"]["text"] == ["1"]
    payment = tasks[catalyst.payment_entry(1)]
    assert payment["fullMatch"] is True
    assert payment["action"] == "ClickRect"
    x, y, width, height = payment["specificRect"]
    assert 872 <= x < x + width <= 1009 and 556 <= y < y + height <= 604
    assert "购买物品" not in [
        word for task in tasks.values() for word in task.get("text", [])
    ]
    assert tasks["MowerGrowthCatalyst@Purchase"]["next"] == [catalyst.RECEIPT]
    assert catalyst.RECEIPT == "CreditShop-Bought"
    assert catalyst.RECEIPT not in tasks
    assert tasks["MowerGrowthCatalyst@Swipe"]["maxTimes"] == 5
    for task in tasks.values():
        assert set(
            task.get("next", []) + task.get("exceededNext", [])
        ) <= tasks.keys() | {catalyst.RECEIPT}
    serialized = json.dumps(tasks)
    assert "MowerCatalystBalance" not in serialized
    assert "ChooseMax" not in serialized
    assert "OperProgress" not in serialized
    assert "Mfg" not in serialized


@pytest.mark.parametrize("count", [2, 5, 99])
def test_batch_task_sets_and_verifies_exact_quantity(count):
    tasks = catalyst.custom_tasks(count)
    prefix = catalyst.entry_for_count(count).removesuffix("Begin")
    assert tasks[prefix + "Purchase"]["text"] == [str(count)]
    increases = [task for name, task in tasks.items() if "@Increase" in name]
    assert len(increases) == count - 1
    for task in increases:
        x, y, width, height = task["specificRect"]
        # Bounds of the plus button on the 1280 × 720 purchase dialog.
        assert 962 <= x < x + width <= 1026
        assert 406 <= y < y + height <= 457
    assert tasks[prefix + "Find"]["next"] == []
    assert tasks[prefix + "Select"]["next"] == [prefix + "Increase1"]
    assert tasks[prefix + f"Increase{count - 1}"]["next"] == [prefix + "Purchase"]
    assert tasks[prefix + "Purchase"]["next"] == [catalyst.RECEIPT]
    for task in tasks.values():
        assert set(
            task.get("next", []) + task.get("exceededNext", [])
        ) <= tasks.keys() | {catalyst.RECEIPT}


def test_quantity_scope_loads_only_current_tasks_and_restores_after_error(tmp_path):
    from arknights_mower.utils import growth_execution as execution

    path = tmp_path / "resource/tasks/tasks.json"
    execution.prepare_guard(tmp_path, split=True)
    with pytest.raises(RuntimeError):
        with catalyst.task_quantity(5):
            execution.prepare_guard(tmp_path, split=True)
            tasks = json.loads(path.read_text())
            assert catalyst.entry_for_count(5) in tasks
            assert catalyst.ENTRY not in tasks
            raise RuntimeError("test scope")
    assert catalyst.ENTRY in catalyst.custom_tasks()


def test_purchase_receipt_charges_once_and_failure_needs_new_observation(stock):
    token = catalyst.begin_purchase("test")
    assert catalyst.finish_purchase(token, success=True)
    assert not catalyst.finish_purchase(token, success=True)
    assert record.get_inventory_counts(["芯片助剂", "采购凭证"]) == {
        "芯片助剂": 4,
        "采购凭证": 90,
    }
    token = catalyst.begin_purchase("test")
    assert catalyst.finish_purchase(token)
    assert record.get_inventory_counts(["芯片助剂", "采购凭证"]) == {
        "芯片助剂": 4,
        "采购凭证": 90,
    }
    assert catalyst.begin_purchase("test") is None
    assert record.get_growth_preview_inventory("test")[0] == {}
    assert (
        record.get_growth_preview_inventory("other")[0] == record.get_inventory_counts()
    )
    sync_stock(snapshot(vouchers=0, owned=5))
    assert not catalyst.finish_purchase(token, success=True)
    available, _ = record.get_growth_preview_inventory("test")
    assert (available["芯片助剂"], available["采购凭证"]) == (5, 0)


def test_restart_does_not_replay_a_potentially_paid_purchase(stock):
    assert catalyst.begin_purchase("test")
    assert catalyst.begin_purchase("test") is None
    assert record.get_inventory_counts() == {"芯片助剂": 3, "采购凭证": 180}
    assert catalyst.begin_purchase("test") is None


def test_startup_recovers_purchase_even_without_another_purchase_target(stock):
    catalyst.begin_purchase("test")
    catalyst.recover_purchase()
    assert record.get_inventory_counts() == {"芯片助剂": 3, "采购凭证": 180}
    catalyst.recover_purchase()
    assert catalyst.begin_purchase("test") is None


def snapshot(vouchers=180, owned=3, uid="test"):
    return {
        "_mower_player": {"uid": uid},
        "data": {
            "characters": [],
            "items": [
                {"id": "32001", "count": owned},
                {"id": "4006", "count": vouchers},
            ],
        },
    }


def sync_stock(payload, at=9999999999, *, force=False):
    counts, at = cloud_inventory_snapshot(
        {**payload, "_mower_inventory_observed_at": at}
    )
    record.save_inventory_counts(
        counts,
        scanned_counts={},
        cloud_counts=counts,
        cloud_at=at,
        inventory_uid=payload["_mower_player"]["uid"],
        force_cloud=force,
    )


@pytest.mark.parametrize("quantity_type", [str, int])
def test_old_cloud_and_force_refresh_keep_both_sides_of_payment(stock, quantity_type):
    token = catalyst.begin_purchase("test")
    catalyst.finish_purchase(token, success=True)
    sync_stock(snapshot(), force=True)
    assert record.get_inventory_counts(["芯片助剂", "采购凭证"]) == {
        "芯片助剂": 4,
        "采购凭证": 90,
    }
    sync_stock(
        snapshot(vouchers=quantity_type(90), owned=quantity_type(4)), at=10000000000
    )
    with record._conn() as conn:
        assert not catalyst._read(conn)["pending"]


def test_next_unaccepted_purchase_retains_previous_cloud_protection(stock):
    catalyst.finish_purchase(catalyst.begin_purchase("test"), success=True)
    token = catalyst.begin_purchase("test")
    catalyst.finish_purchase(token, payment_possible=False)
    sync_stock(snapshot())
    assert record.get_inventory_counts(["芯片助剂", "采购凭证"]) == {
        "芯片助剂": 4,
        "采购凭证": 90,
    }


def test_cloud_convergence_cannot_overwrite_next_purchase_receipt(stock, monkeypatch):
    catalyst.finish_purchase(catalyst.begin_purchase("test"), success=True)
    token = catalyst.begin_purchase("test")
    read, resume = threading.Event(), threading.Event()
    original_write = catalyst._write

    def paused_write(conn, value):
        if threading.current_thread().name.startswith("catalyst-cloud"):
            read.set()
            assert resume.wait(3)
        return original_write(conn, value)

    monkeypatch.setattr(catalyst, "_write", paused_write)
    with (
        ThreadPoolExecutor(1, thread_name_prefix="catalyst-cloud") as cloud,
        ThreadPoolExecutor(1) as callback,
    ):
        sync = cloud.submit(sync_stock, snapshot(vouchers=90, owned=4))
        try:
            assert read.wait(3)
            receipt = callback.submit(catalyst.finish_purchase, token, success=True)
            try:
                receipt.result(timeout=0.2)
            except TimeoutError:
                pass
        finally:
            resume.set()
        sync.result(timeout=4)
        assert receipt.result(timeout=4)
    catalyst.recover_purchase()
    assert record.get_inventory_counts(["芯片助剂", "采购凭证"]) == {
        "芯片助剂": 5,
        "采购凭证": 0,
    }
    assert not catalyst.finish_purchase(token, success=True)
    sync_stock(snapshot(vouchers=90, owned=4), at=10000000000)
    assert record.get_inventory_counts(["芯片助剂", "采购凭证"]) == {
        "芯片助剂": 5,
        "采购凭证": 0,
    }


@pytest.fixture
def solver(stock, monkeypatch):
    from arknights_mower.solvers.base_schedule import BaseSchedulerSolver

    solver = object.__new__(BaseSchedulerSolver)
    solver.back = MagicMock()
    solver.maa_catalyst_run = None
    monkeypatch.setattr(
        catalyst,
        "read_shop_balances",
        lambda _: record.get_inventory_counts(["芯片助剂", "采购凭证"]),
    )
    solver.MAA = None
    solver.scene_graph_navigation = MagicMock()
    solver.find_next_task = MagicMock(return_value=None)
    solver.recog = MagicMock()
    solver.sleep = MagicMock()
    core = MagicMock()
    core.append_task.return_value = 7
    core.running.return_value = False

    def initialize():
        solver.MAA = core
        solver._maa_activity_generation = object()

    solver.initialize_maa = initialize
    return solver, core


def emit(
    solver,
    message=20002,
    *,
    taskid=7,
    chain="Custom",
    node=catalyst.RECEIPT,
    generation=None,
    first=None,
    previous="",
):
    solver.on_maa_callback(
        message,
        json.dumps(
            {
                "taskid": taskid,
                "taskchain": chain,
                "subtask": "ProcessTask",
                "details": {"task": node},
                "first": first,
                "pre_task": previous,
            }
        ).encode(),
        None,
        observation_run=generation or solver._maa_activity_generation,
    )


def test_real_callback_and_run_only_submit_custom_and_record_confirmed_purchase(solver):
    solver, core = solver

    def running():
        if solver.maa_catalyst_run is None:
            return False
        emit(solver, generation=object(), first=["MowerGrowthCatalyst@Purchase"])
        emit(solver, taskid=8, first=["MowerGrowthCatalyst@Purchase"])
        emit(solver, chain="OperProgress", first=["MowerGrowthCatalyst@Purchase"])
        emit(solver, node="MowerGrowthCatalyst@Purchase")
        assert record.get_inventory_counts() == {"芯片助剂": 3, "采购凭证": 180}
        emit(solver, message=20001, first=["MowerGrowthCatalyst@Purchase"])
        assert record.get_inventory_counts(["芯片助剂", "采购凭证"]) == {
            "芯片助剂": 4,
            "采购凭证": 90,
        }
        emit(solver, first=["MowerGrowthCatalyst@Purchase"])
        return False

    core.running.side_effect = running
    assert runner.purchase_catalyst(
        solver,
        {"uid": "test", "catalyst_purchase": 1, "catalyst_target": 4},
        datetime.now() + timedelta(minutes=5),
    )
    assert [c.args[1]["task_names"] for c in core.append_task.call_args_list] == [
        [catalyst.ENTRY],
        ["MowerGrowthCatalyst@Purchase"],
    ]
    assert record.get_inventory_counts(["芯片助剂", "采购凭证"]) == {
        "芯片助剂": 4,
        "采购凭证": 90,
    }
    core.close.assert_called_once()
    assert solver.MAA is None
    assert solver.maa_catalyst_run is None
    assert not record.battle_inventory_active.is_set()
    solver.recog.reset_after_external_control.assert_called_once()


def test_real_batch_callback_accounts_for_all_items_once(solver):
    solver, core = solver
    record.save_inventory_counts({"芯片助剂": 0, "采购凭证": 450})

    def running():
        if solver.maa_catalyst_run is None:
            return False
        emit(solver, node=catalyst.RECEIPT, first=["MowerGrowthCatalyst@Begin"])
        emit(solver, node=catalyst.RECEIPT)
        emit(solver, node="Purchase", first=["MowerGrowthCatalyst5@Select"])
        assert record.get_inventory_counts() == {"芯片助剂": 0, "采购凭证": 450}
        emit(solver, node=catalyst.RECEIPT, first=["MowerGrowthCatalyst5@Select"])
        emit(solver, node=catalyst.RECEIPT, first=["MowerGrowthCatalyst5@Select"])
        return False

    core.running.side_effect = running
    assert runner.purchase_catalyst(
        solver,
        {"uid": "test", "catalyst_purchase": 5, "catalyst_target": 5},
        datetime.now() + timedelta(minutes=5),
    )
    assert [c.args[1]["task_names"] for c in core.append_task.call_args_list] == [
        [catalyst.entry_for_count(5)],
        ["MowerGrowthCatalyst5@Select"],
    ]
    assert record.get_inventory_counts(["芯片助剂", "采购凭证"]) == {
        "芯片助剂": 5,
        "采购凭证": 0,
    }


def test_custom_completion_without_obtained_receipt_cannot_credit_inventory(solver):
    solver, core = solver
    core.running.side_effect = lambda: (emit(solver, message=10002), False)[1]
    assert not runner.purchase_catalyst(
        solver,
        {"uid": "test", "catalyst_purchase": 1, "catalyst_target": 4},
        datetime.now() + timedelta(minutes=5),
    )
    assert record.get_inventory_counts() == {"芯片助剂": 3, "采购凭证": 180}
    assert not runner.purchase_catalyst(
        solver,
        {"uid": "test", "catalyst_purchase": 1, "catalyst_target": 4},
        datetime.now() + timedelta(minutes=5),
    )
    assert core.append_task.call_count == 2


@pytest.mark.parametrize(
    "previous,started,known",
    [
        # MAA reports the predecessor of the last matched step.
        ("Increase1", False, True),
        ("Increase2", True, False),
        ("Increase2", False, False),
        ("Increase1", True, False),
    ],
)
def test_process_error_retains_stock_and_holds_stock_only_after_possible_payment(
    solver, previous, started, known
):
    solver, core = solver
    record.save_inventory_counts({"芯片助剂": 0, "采购凭证": 841})
    entry = ["MowerGrowthCatalyst3@Select"]

    def running():
        if solver.maa_catalyst_run is None:
            return False
        if started:
            emit(solver, 20001, node="Purchase", first=entry)
        emit(
            solver,
            20000,
            node=None,
            first=entry,
            previous="MowerGrowthCatalyst3@" + previous,
        )
        return False

    core.running.side_effect = running
    action = {"uid": "test", "catalyst_purchase": 3, "catalyst_target": 3}
    deadline = datetime.now() + timedelta(minutes=5)
    assert not runner.purchase_catalyst(solver, action, deadline)
    assert record.get_inventory_counts() == {"芯片助剂": 0, "采购凭证": 841}
    assert ("芯片助剂" in record.get_growth_preview_inventory("test")[0]) == known
    if not known:
        assert catalyst.begin_purchase("test", 1) is None
    assert not runner.purchase_catalyst(solver, action, deadline)
    assert core.append_task.call_count == 2


def test_unaccepted_task_keeps_known_inventory_and_blocks_unchanged_retry(solver):
    solver, core = solver
    core.append_task.side_effect = RuntimeError("unsupported task")
    with pytest.raises(RuntimeError, match="unsupported"):
        runner.purchase_catalyst(
            solver,
            {"uid": "test", "catalyst_purchase": 1, "catalyst_target": 4},
            datetime.now() + timedelta(minutes=5),
        )
    assert record.get_inventory_counts() == {"芯片助剂": 3, "采购凭证": 180}
    assert not runner.purchase_catalyst(
        solver,
        {"uid": "test", "catalyst_purchase": 1, "catalyst_target": 4},
        datetime.now() + timedelta(minutes=5),
    )
    assert core.append_task.call_count == 1
    core.close.assert_called_once()


def test_stop_during_accepted_task_preserves_last_balances(solver):
    solver, core = solver

    def running():
        config.stop_maa.set()
        return True

    core.running.side_effect = running
    assert not runner.purchase_catalyst(
        solver,
        {"uid": "test", "catalyst_purchase": 1, "catalyst_target": 4},
        datetime.now() + timedelta(minutes=5),
    )
    assert record.get_inventory_counts() == {"芯片助剂": 3, "采购凭证": 180}
    core.stop.assert_called()
    core.close.assert_called_once()


def test_due_task_after_navigation_does_not_block_a_later_purchase(solver):
    solver, core = solver
    solver.scene_graph_navigation.side_effect = lambda _: setattr(
        solver.find_next_task, "return_value", SimpleNamespace(time=datetime.now())
    )
    assert not runner.purchase_catalyst(
        solver,
        {"uid": "test", "catalyst_purchase": 1, "catalyst_target": 4},
        datetime.now() + timedelta(minutes=5),
    )
    core.append_task.assert_not_called()
    solver.find_next_task.return_value = None
    solver.scene_graph_navigation.side_effect = None
    core.running.side_effect = lambda: (
        emit(solver, first=["MowerGrowthCatalyst@Purchase"]),
        False,
    )[1]
    assert runner.purchase_catalyst(
        solver,
        {"uid": "test", "catalyst_purchase": 1, "catalyst_target": 4},
        datetime.now() + timedelta(minutes=5),
    )


@pytest.mark.parametrize("reason", ["off", "due", "stop", "deadline"])
def test_purchase_yields_without_spending_or_starting_maa(solver, reason):
    solver, core = solver
    deadline = datetime.now() + timedelta(minutes=5)
    if reason == "off":
        config.conf.maa_growth_enable = False
    elif reason == "due":
        solver.find_next_task.return_value = SimpleNamespace(time=datetime.now())
    elif reason == "stop":
        config.stop_maa.set()
    else:
        deadline = datetime.now() - timedelta(seconds=1)
    assert not runner.purchase_catalyst(
        solver, {"uid": "test", "catalyst_purchase": 1, "catalyst_target": 4}, deadline
    )
    core.append_task.assert_not_called()
    assert record.get_inventory_counts() == {"芯片助剂": 3, "采购凭证": 180}


@pytest.mark.parametrize("legacy", [False, True])
def test_interruption_requires_fresh_complete_inventory_for_the_same_account(
    stock, legacy
):
    token = catalyst.begin_purchase("test")
    catalyst.finish_purchase(token)
    if legacy:
        with record._conn() as conn:
            conn.execute("DELETE FROM inventory")
            value = catalyst._read(conn)
            value.update(status="failed", evidence=catalyst._evidence(conn))
            value.pop("inventory_after")
            catalyst._write(conn, value)
            conn.commit()
    sync_stock(snapshot(vouchers=589, owned=0), at=1)
    partial = snapshot(vouchers=589)
    partial["data"]["items"] = partial["data"]["items"][1:]
    sync_stock(partial)
    sync_stock(snapshot(uid="other", vouchers=589, owned=0), at=2)
    assert catalyst.begin_purchase("test") is None
    assert "芯片助剂" not in record.get_growth_preview_inventory("test")[0]
    sync_stock(snapshot(vouchers=589, owned=0))
    assert record.get_inventory_counts(["芯片助剂", "采购凭证"]) == {
        "芯片助剂": 0,
        "采购凭证": 589,
    }
    assert catalyst.begin_purchase("test")


def test_depot_read_can_release_legacy_receipt_after_balances_were_already_synced(
    stock,
):
    balances = {"芯片助剂": 0, "采购凭证": 589}
    record.save_inventory_counts(
        balances, scanned_counts={}, cloud_counts=balances, cloud_at=200
    )
    with record._conn() as conn:
        catalyst._write(
            conn,
            {
                "uid": "test",
                "token": "old",
                "count": 3,
                "status": "failed",
                "pending": False,
                "expected": {},
                "evidence": {
                    "stock": [["芯片助剂", None, 100], ["采购凭证", None, 100]]
                },
            },
        )
        conn.commit()
    record.workshop_inventory_changed.clear()
    sync_stock(snapshot(vouchers=589, owned=0), at=200)
    assert record.workshop_inventory_changed.is_set()
    available, _ = record.get_growth_preview_inventory("test")
    assert (available["芯片助剂"], available["采购凭证"]) == (0, 589)
    assert not catalyst.finish_purchase("old", success=True)


@pytest.mark.parametrize(
    "live,paid,expected",
    [
        ((3, 90), 0, (3, 90)),
        ((2, 180), 1, (3, 90)),
        ((0, 180), 0, (0, 180)),
        (None, 0, (0, 360)),
    ],
)
def test_repeated_stale_cloud_cannot_spend_beyond_live_shortage(
    solver, monkeypatch, live, paid, expected
):
    solver, core = solver
    before = {"芯片助剂": 0, "采购凭证": 360}
    record.save_inventory_counts(before)
    catalyst.finish_purchase(catalyst.begin_purchase("test", 3))
    for at in (9999999999, 10000000000):
        sync_stock(snapshot(owned=0, vouchers=360), at=at)

    def read(frame):
        assert core.append_task.call_count == 1
        solver.recog.update.assert_called_once()
        if live is not None:
            return {"芯片助剂": live[0], "采购凭证": live[1]}

    monkeypatch.setattr(catalyst, "read_shop_balances", read)

    def running():
        if solver.maa_catalyst_run:
            assert solver.maa_catalyst_run["count"] == paid
            emit(solver, first=["MowerGrowthCatalyst@Purchase"])
            emit(solver, first=["MowerGrowthCatalyst@Purchase"])
        return False

    core.running.side_effect = running
    action = {"uid": "test", "catalyst_purchase": 3, "catalyst_target": 3}
    assert runner.purchase_catalyst(
        solver, action, datetime.now() + timedelta(minutes=5)
    ) == (live is not None)
    assert core.append_task.call_count == (2 if paid else 1)
    if paid:
        assert core.append_task.call_args.args[1] == {
            "task_names": ["MowerGrowthCatalyst@Purchase"]
        }
    solver.scene_graph_navigation.assert_called_once()
    sync_stock(snapshot(owned=0, vouchers=360), at=10000000001, force=True)
    assert record.get_inventory_counts(list(before)) == dict(zip(before, expected))


def test_read_actual_purchase_dialog_and_reject_missing_red_balance(monkeypatch):
    from arknights_mower.utils import rapidocr
    from arknights_mower.utils.image import bytes2img

    monkeypatch.setenv("MOWER_OCR_MODE", "local")
    monkeypatch.setattr(rapidocr, "engine", None)
    frame = bytes2img(
        (Path(__file__).parent / "fixtures/catalyst/quantity-dialog.png").read_bytes()
    )
    assert catalyst.read_shop_balances(frame) == {"芯片助剂": 0, "采购凭证": 841}
    frame[:70] = 0
    assert catalyst.read_shop_balances(frame) is None


def test_partial_cloud_snapshot_does_not_supply_missing_exchange_balances():
    from arknights_mower.utils.depot import cloud_inventory_snapshot

    data = snapshot()
    data["_mower_inventory_observed_at"] = 10
    data["data"]["items"] = [{"id": "4006", "count": "0"}]
    counts, _ = cloud_inventory_snapshot(data)
    assert counts["采购凭证"] == 0
    assert "芯片助剂" not in counts


def test_no_growth_candidate_never_visits_shop_for_an_interrupted_purchase(
    solver, monkeypatch
):
    from arknights_mower.utils import mastery_recommendation

    solver, core = solver
    solver.device = SimpleNamespace(client=object())
    data = snapshot()
    monkeypatch.setattr(runner, "publish_progress", lambda: None)
    monkeypatch.setattr(mastery_recommendation, "get_cultivate_snapshot", lambda: data)
    monkeypatch.setattr(mastery_recommendation, "get_skill_data", lambda: {})
    available = []

    def candidates(*args, **kwargs):
        available.append(args[5])
        return []

    monkeypatch.setattr(runner, "candidates", candidates)
    token = catalyst.begin_purchase("test")
    catalyst.finish_purchase(token)
    runner.run_growth(solver)
    runner.run_growth(solver)
    assert available == [{}, {}]
    solver.device.client = object()
    runner.run_growth(solver)
    record.save_inventory_counts(
        {"芯片助剂": 4}, scanned_counts={"芯片助剂": 4}, scanned_at=9999999999
    )
    runner.run_growth(solver)
    assert available[-2:] == [{}, {}]
    assert catalyst.begin_purchase("test") is None
    core.append_task.assert_not_called()
    solver.scene_graph_navigation.assert_not_called()


@pytest.mark.parametrize("force", [False, True])
def test_shop_readback_survives_lower_stale_vouchers_until_both_counts_match(
    stock, force
):
    balances = {"芯片助剂": 3, "采购凭证": 941}
    record.save_inventory_counts(balances)
    with record._conn() as conn:
        catalyst._write(
            conn,
            {
                "uid": "test",
                "status": "reconciled",
                "pending": True,
                "expected": balances,
                "shop_observed": True,
            },
        )
        conn.commit()
    sync_stock(snapshot(vouchers="841", owned="3"), force=force)
    assert record.get_inventory_counts(list(balances)) == balances
    sync_stock(snapshot(vouchers=941, owned=3), at=10000000000)
    with record._conn() as conn:
        assert not catalyst._read(conn)["pending"]
