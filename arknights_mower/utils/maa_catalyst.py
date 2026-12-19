"""Purchase the exact catalyst shortage through a bounded MAA Custom task."""

import json
import re
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import uuid4

CATALYST = "芯片助剂"
VOUCHER = "采购凭证"
PRICE = 90
ENTRY = "MowerGrowthCatalyst@Begin"
RECEIPT = "CreditShop-Bought"
TASK_QUANTITY = ContextVar("maa_catalyst_quantity", default=1)
MAX_PURCHASE = 99


def custom_tasks(count=None):
    """Build the exact-quantity Custom chain for this resource-loading scope."""
    count = TASK_QUANTITY.get() if count is None else count
    entry_for_count(count)
    tasks = {
        ENTRY: {
            "algorithm": "OcrDetect",
            "text": ["凭证交易所"],
            "roi": [730, 38, 215, 134],
            "action": "ClickSelf",
            "postDelay": 1000,
            "next": ["MowerGrowthCatalyst@RedTickets"],
        },
        "MowerGrowthCatalyst@RedTickets": {
            "algorithm": "OcrDetect",
            "text": ["采购凭证区"],
            "roi": [49, 451, 176, 78],
            "action": "ClickSelf",
            "postDelay": 1000,
            "next": ["MowerGrowthCatalyst@Find", "MowerGrowthCatalyst@Swipe"],
        },
        "MowerGrowthCatalyst@Find": {
            "algorithm": "FeatureMatch",
            "template": "items/32001.png",
            "detector": "BRISK",
            "count": 20,
            "roi": [318, 139, 956, 484],
            "action": "ClickSelf",
            "postDelay": 800,
            "next": [],
        },
        "MowerGrowthCatalyst@Swipe": {
            "algorithm": "JustReturn",
            "action": "Swipe",
            "specificRect": [1057, 355, 20, 20],
            "rectMove": [286, 355, 20, 20],
            "specialParams": [400, 1, 2, 0],
            "postDelay": 1500,
            "maxTimes": 5,
            "exceededNext": [],
            "next": ["MowerGrowthCatalyst@Find", "MowerGrowthCatalyst@Swipe"],
        },
        "MowerGrowthCatalyst@Purchase": {
            "algorithm": "OcrDetect",
            "text": [str(count)],
            "fullMatch": True,
            "roi": [876, 405, 85, 51],
            "action": "ClickRect",
            "specificRect": [905, 570, 22, 12],
            "postDelay": 1000,
            "maxTimes": 1,
            "exceededNext": [],
            "next": [RECEIPT],
        },
    }

    result = {}
    prefix = entry_for_count(count).removesuffix("Begin")
    for name, definition in tasks.items():
        definition = json.loads(json.dumps(definition))
        for field in ("next", "exceededNext"):
            if field in definition:
                definition[field] = [
                    value.replace("MowerGrowthCatalyst@", prefix)
                    for value in definition[field]
                ]
        result[name.replace("MowerGrowthCatalyst@", prefix)] = definition
    if count > 1:
        result[prefix + "Select"] = {
            "algorithm": "OcrDetect",
            "text": ["1"],
            "fullMatch": True,
            "roi": [876, 405, 85, 51],
            "next": [prefix + "Increase1"],
        }
    for step in range(1, count):
        result[prefix + f"Increase{step}"] = {
            "algorithm": "JustReturn",
            "action": "ClickRect",
            "specificRect": [988, 425, 12, 12],
            "postDelay": 200,
            "maxTimes": 1,
            "exceededNext": [],
            "next": [
                prefix + (f"Increase{step + 1}" if step + 1 < count else "Purchase")
            ],
        }
    return result


def entry_for_count(count, step="Begin"):
    if type(count) is not int or not 1 <= count <= MAX_PURCHASE:
        raise ValueError("芯片助剂单次兑换数量必须为一至99个")
    batch = "" if count == 1 else str(count)
    return f"MowerGrowthCatalyst{batch}@{step}"


def payment_entry(count):
    return entry_for_count(count, "Purchase" if count == 1 else "Select")


@contextmanager
def task_quantity(count):
    entry_for_count(count)
    token = TASK_QUANTITY.set(count)
    try:
        yield
    finally:
        TASK_QUANTITY.reset(token)


def _read(conn):
    row = conn.execute(
        "SELECT payload FROM growth_catalyst_execution WHERE id=1"
    ).fetchone()
    return json.loads(row[0]) if row else None


def _write(conn, value):
    conn.execute(
        "INSERT INTO growth_catalyst_execution (id, payload) VALUES (1, ?) "
        "ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",
        (json.dumps(value, ensure_ascii=False),),
    )


def _evidence(conn):
    from arknights_mower.utils import config
    from arknights_mower.utils.maa_backup import installation_identity
    from arknights_mower.utils.path import get_path

    stock = dict(conn.execute("SELECT item_name, count FROM inventory"))
    times = dict(
        conn.execute("SELECT item_name, observed_at FROM workshop_inventory_updates")
    )
    return {
        "stock": [
            [name, stock.get(name), times.get(name)] for name in (CATALYST, VOUCHER)
        ],
        "installation": json.loads(
            json.dumps(installation_identity(get_path(config.conf.maa_path)))
        ),
    }


def begin_purchase(uid, count=1):
    from arknights_mower.solvers import record

    entry_for_count(count)
    with record._conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        previous = _read(conn)
        if previous and previous["status"] == "running":
            _await_balance(conn, previous)
            conn.commit()
            return None
        if _needs_balance(previous, uid):
            return None
        if (
            previous
            and previous["uid"] == uid
            and previous["status"] == "failed"
            and previous["count"] == count
            and previous["evidence"] == _evidence(conn)
        ):
            return None
        stock = dict(conn.execute("SELECT item_name, count FROM inventory"))
        if CATALYST not in stock or stock.get(VOUCHER, 0) < PRICE * count:
            return None
        value = {
            "uid": uid,
            "token": uuid4().hex,
            "count": count,
            "status": "running",
            "before": {name: stock[name] for name in (CATALYST, VOUCHER)},
            "pending": bool(
                previous and previous["uid"] == uid and previous.get("pending")
            ),
            "expected": previous.get("expected", {}) if previous else {},
            "shop_observed": bool(
                previous
                and previous["uid"] == uid
                and previous.get("pending")
                and previous.get("shop_observed")
            ),
        }
        _write(conn, value)
        conn.commit()
        return value["token"]


def recover_purchase():
    from arknights_mower.solvers import record

    with record._conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        value = _read(conn)
        if not value or value["status"] != "running":
            return
        _await_balance(conn, value)
        conn.commit()
    record.workshop_inventory_changed.set()


def cancel_purchase(token):
    """Release an unsubmitted attempt when dispatch yields before MAA startup."""
    from arknights_mower.solvers import record

    with record._conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        value = _read(conn)
        if value and value["token"] == token and value["status"] == "running":
            if value.get("pending"):
                value["status"] = "completed"
                _write(conn, value)
            else:
                conn.execute("DELETE FROM growth_catalyst_execution WHERE id=1")
            conn.commit()


def _await_balance(conn, value):
    from arknights_mower.solvers import record

    value["inventory_after"] = record._mark_workshop_inventory(
        conn, (CATALYST, VOUCHER)
    )
    value["status"] = "unconfirmed"
    _write(conn, value)


def _needs_balance(value, uid):
    if not value or value["uid"] != uid:
        return False
    if value["status"] == "unconfirmed":
        return True
    # Older versions deleted both balances when a receipt was missing.
    stock = value.get("evidence", {}).get("stock", [])
    return (
        value["status"] == "failed"
        and len(stock) == 2
        and all(row[1] is None for row in stock)
    )


def unconfirmed_balance_items(conn, uid):
    return (CATALYST, VOUCHER) if _needs_balance(_read(conn), uid) else ()


def read_shop_balances(frame):
    import cv2

    from arknights_mower.utils import rapidocr

    img = cv2.resize(frame, (1280, 720))
    if rapidocr.engine is None:
        rapidocr.initialize_ocr()

    def line(region):
        rows = rapidocr.engine(
            cv2.resize(region, None, fx=2, fy=2),
            use_det=False,
            use_cls=False,
            use_rec=True,
        )[0]
        if rows and len(rows) == 1 and rows[0][1] >= 0.90:
            return rows[0][0].replace(" ", "")
        return ""

    if line(img[177:214, 180:301]) != CATALYST:
        return None
    owned = re.fullmatch(r"已有([0-9]+)", line(img[200:234, 1037:1170]))
    # The red certificate and the next purple currency delimit the entire balance.
    hsv = cv2.cvtColor(img[30:40], cv2.COLOR_RGB2HSV)
    red = cv2.inRange(hsv, (168, 120, 80), (179, 255, 255)).nonzero()[1]
    purple = cv2.inRange(hsv, (115, 65, 80), (139, 255, 255)).nonzero()[1]
    if owned is None or not red.size or not purple.size:
        return None
    right = purple[purple > red.max()]
    if not right.size or right.min() - red.max() < 12:
        return None
    vouchers = line(img[24:55, red.max() + 1 : right.min()])
    if re.fullmatch(r"[0-9]+", vouchers):
        return {CATALYST: int(owned[1]), VOUCHER: int(vouchers)}
    return None


def _save_balances(conn, balances, observed_at=None):
    from arknights_mower.solvers import record

    record._write_inventory_counts(conn, balances)
    conn.executemany(
        "DELETE FROM workshop_inventory_pending WHERE item_name=?",
        [(name,) for name in balances],
    )
    record._mark_workshop_inventory(conn, balances, observed_at)


def prepare_payment(token, target, balances):
    """Record the open dialog and bind its remaining shortage to this receipt."""
    from arknights_mower.solvers import record

    with record._conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        value = _read(conn)
        if not value or value["token"] != token or value["status"] != "running":
            return None
        missing = max(0, target - balances[CATALYST])
        count = (
            min(missing, MAX_PURCHASE) if balances[VOUCHER] >= PRICE * missing else 0
        )
        _save_balances(conn, balances)
        value.update(
            before=balances, expected=balances, pending=True, shop_observed=True
        )
        if count:
            value["count"] = count
        else:
            value["status"] = "reconciled"
        _write(conn, value)
        conn.commit()
    record.workshop_inventory_changed.set()
    return count


def finish_purchase(token, *, success=False, payment_possible=True):
    from arknights_mower.solvers import record

    with record._conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        value = _read(conn)
        if not value or value["token"] != token or value["status"] != "running":
            return False
        if success:
            record._apply_inventory_delta(
                conn, {CATALYST: value["count"], VOUCHER: -PRICE * value["count"]}
            )
            stock = dict(conn.execute("SELECT item_name, count FROM inventory"))
            value.update(
                status="completed",
                expected={name: stock.get(name) for name in (CATALYST, VOUCHER)},
                pending=True,
            )
            _write(conn, value)
        elif payment_possible:
            _await_balance(conn, value)
        else:
            value.update(status="failed", evidence=_evidence(conn))
            _write(conn, value)
        conn.commit()
    record.workshop_inventory_changed.set()
    return True


def protect_cloud_balances(conn, uid, counts, observed_at, blocked):
    """Reconcile the exchange and both quantities inside the inventory write transaction."""

    value = _read(conn)
    if not value or value["uid"] != uid:
        return set()
    pair = {CATALYST, VOUCHER}
    if _needs_balance(value, uid):
        if blocked.intersection(pair) or not all(
            type(counts.get(n)) is int and counts[n] >= 0 for n in pair
        ):
            return pair
        markers = dict(
            conn.execute(
                "SELECT item_name, observed_at FROM workshop_inventory_updates WHERE item_name IN (?, ?)",
                (CATALYST, VOUCHER),
            )
        )
        # A legacy failed receipt stores the interruption times in its evidence.
        if value["status"] == "failed":
            cutoff = max((row[2] or 0 for row in value["evidence"]["stock"]), default=0)
        else:
            cutoff = value.get("inventory_after", max(markers.values(), default=0))
        if observed_at <= cutoff or any(t > observed_at for t in markers.values()):
            return pair
        balances = {name: counts[name] for name in pair}
        _save_balances(conn, balances, observed_at)
        value.update(status="reconciled", pending=False, expected=balances)
        _write(conn, value)
        return pair

    if value["status"] == "running" and not value.get("pending"):
        return pair
    if not value.get("pending"):
        return set()
    current = dict(conn.execute("SELECT item_name, count FROM inventory"))
    if value.get("shop_observed"):
        caught_up = all(
            name in counts and counts[name] == current.get(name) for name in pair
        )
    else:
        expected = value["expected"]
        caught_up = (
            VOUCHER in counts
            and expected[VOUCHER] is not None
            and counts[VOUCHER] <= expected[VOUCHER]
            and (
                current.get(CATALYST) is None
                or counts.get(CATALYST) == current[CATALYST]
            )
        )
    if caught_up:
        value["pending"] = False
        _write(conn, value)
        return set()
    return pair


def record_callback(solver, message, payload, generation):
    run = getattr(solver, "maa_catalyst_run", None)
    if (
        not isinstance(run, dict)
        or run.get("confirmed")
        or generation is not run["generation"]
        or generation is not getattr(solver, "_maa_activity_generation", None)
        or payload.get("taskchain") != "Custom"
        or type(payload.get("taskid")) is not int
        or payload["taskid"] != run["task_id"]
        or payload.get("subtask") != "ProcessTask"
    ):
        return
    count = run["count"]
    entry = payment_entry(count)
    prefix = entry[: entry.index("@") + 1]
    same_entry = payload.get("first") == [entry]
    details = payload.get("details")
    node = details.get("task") if isinstance(details, dict) else None
    if message in (20001, 20002) and node in ("Purchase", prefix + "Purchase"):
        run.update(payment_started=True, failed_before_purchase=False)
    elif message == 20000 and same_entry and not run.get("payment_started"):
        previous = payload.get("pre_task")
        # MAA reports the predecessor of the last matched step. Once the
        # final increment matched, a missing callback cannot rule out payment.
        run["failed_before_purchase"] = previous == prefix + "Select" or previous in (
            f"{prefix}Increase{step}" for step in range(1, count - 1)
        )
    elif message in (20001, 20002) and node == RECEIPT and same_entry:
        run["confirmed"] = finish_purchase(run["token"], success=True)
