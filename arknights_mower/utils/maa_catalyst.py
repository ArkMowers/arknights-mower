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
RECEIPT = "MowerGrowthCatalyst@Obtained"
TASK_QUANTITY = ContextVar("maa_catalyst_quantity", default=1)
MAX_PURCHASE = 99
BALANCE_ENTRY = "MowerCatalystBalance@Begin"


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
            "next": ["MowerGrowthCatalyst@Quantity"],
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
        "MowerGrowthCatalyst@Quantity": {
            "algorithm": "OcrDetect",
            "text": ["1"],
            "fullMatch": True,
            "roi": [876, 405, 85, 51],
            "next": ["MowerGrowthCatalyst@Purchase"],
        },
        "MowerGrowthCatalyst@Purchase": {
            "algorithm": "OcrDetect",
            "text": ["购买物品"],
            "roi": [872, 556, 137, 48],
            "action": "ClickSelf",
            "postDelay": 1000,
            "maxTimes": 1,
            "exceededNext": [],
            "next": [RECEIPT],
        },
        RECEIPT: {
            "algorithm": "OcrDetect",
            "text": ["获得物资"],
            "fullMatch": True,
            "roi": [560, 135, 160, 45],
            "action": "ClickRect",
            "specificRect": [645, 665, 1, 1],
            "postDelay": 1500,
            "next": [],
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
    result[prefix + "Quantity"]["text"] = [str(count)]
    if count > 1:
        result[prefix + "Find"]["next"] = [prefix + "Increase1"]
    for step in range(1, count):
        result[prefix + f"Increase{step}"] = {
            "algorithm": "JustReturn",
            "action": "ClickRect",
            "specificRect": [988, 425, 12, 12],
            "postDelay": 200,
            "maxTimes": 1,
            "exceededNext": [],
            "next": [
                prefix + (f"Increase{step + 1}" if step + 1 < count else "Quantity")
            ],
        }
    # Reuse shop navigation, ending at the open item dialog without a payment edge.
    for step in ("Begin", "RedTickets", "Find", "Swipe"):
        node = tasks["MowerGrowthCatalyst@" + step].copy()
        node["next"] = (
            []
            if step == "Find"
            else [
                name.replace("MowerGrowthCatalyst@", "MowerCatalystBalance@")
                for name in node["next"]
            ]
        )
        result["MowerCatalystBalance@" + step] = node
    return result


def entry_for_count(count):
    if type(count) is not int or not 1 <= count <= MAX_PURCHASE:
        raise ValueError("芯片助剂单次兑换数量必须为一至99个")
    return ENTRY if count == 1 else f"MowerGrowthCatalyst{count}@Begin"


def receipt_for_count(count):
    return entry_for_count(count).removesuffix("Begin") + "Obtained"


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

    record._mark_workshop_inventory(conn, (CATALYST, VOUCHER))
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


def balance_request(uid):
    from arknights_mower.solvers import record

    with record._conn() as conn:
        value = _read(conn)
        if not _needs_balance(value, uid):
            return None
        observations = tuple(
            conn.execute(
                "SELECT item_name, observed_at FROM workshop_inventory_updates "
                "WHERE item_name IN (?, ?) ORDER BY item_name",
                (CATALYST, VOUCHER),
            )
        )
        return value["token"], observations


def record_shop_balances(uid, token, balances):
    from arknights_mower.solvers import record

    with record._conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        value = _read(conn)
        if not _needs_balance(value, uid) or value["token"] != token:
            return False
        conn.executemany(
            "INSERT INTO inventory(item_name, count) VALUES (?, ?) "
            "ON CONFLICT(item_name) DO UPDATE SET count=excluded.count",
            balances.items(),
        )
        conn.executemany(
            "DELETE FROM workshop_inventory_pending WHERE item_name=?",
            [(name,) for name in balances],
        )
        record._mark_workshop_inventory(conn, balances)
        value.update(
            status="reconciled", expected=balances, pending=True, shop_observed=True
        )
        if balances == value.get("before"):
            value.update(status="failed", evidence=_evidence(conn))
        _write(conn, value)
        conn.commit()
    record.workshop_inventory_changed.set()
    return True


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

    if (
        line(img[177:214, 180:301]) != CATALYST
        or line(img[552:606, 830:1013]) != "购买物品"
    ):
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


def preserve_cloud(snapshot):
    from arknights_mower.solvers import record

    uid = str(snapshot.get("_mower_player", {}).get("uid", ""))
    with record._conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        value = _read(conn)
        if (
            value
            and value["uid"] == uid
            and (
                value["status"] == "unconfirmed"
                or (value["status"] == "running" and not value.get("pending"))
            )
        ):
            return {CATALYST, VOUCHER}
        if not value or value["uid"] != uid or not value.get("pending"):
            return set()
        counts = {
            item["id"]: int(item["count"])
            for item in snapshot["data"].get("items") or ()
            if item["id"] in ("4006", "32001")
            and str(item.get("count", "")).isdecimal()
        }
        current = dict(conn.execute("SELECT item_name, count FROM inventory"))
        expected = value["expected"]
        if value.get("shop_observed"):
            caught_up = all(
                key in counts and counts[key] == current.get(name)
                for key, name in (("4006", VOUCHER), ("32001", CATALYST))
            )
        else:
            caught_up = (
                "4006" in counts
                and expected[VOUCHER] is not None
                and counts["4006"] <= expected[VOUCHER]
                and (
                    current.get(CATALYST) is None
                    or counts.get("32001") == current[CATALYST]
                )
            )
        if caught_up:
            value["pending"] = False
            _write(conn, value)
            conn.commit()
            return set()
    return {CATALYST, VOUCHER}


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
    entry = entry_for_count(run["count"])
    prefix = entry.removesuffix("Begin")
    same_entry = payload.get("first") == [entry]
    details = payload.get("details")
    node = details.get("task") if isinstance(details, dict) else None
    if message in (20001, 20002) and node in ("Purchase", prefix + "Purchase"):
        run.update(payment_started=True, failed_before_purchase=False)
    elif message == 20000 and same_entry and not run.get("payment_started"):
        previous = payload.get("pre_task")
        run["failed_before_purchase"] = previous in (
            prefix + step for step in ("Begin", "RedTickets", "Find", "Swipe")
        ) or previous in (f"{prefix}Increase{step}" for step in range(1, run["count"]))
    elif message in (20001, 20002) and (
        node == receipt_for_count(run["count"]) or (node == "Obtained" and same_entry)
    ):
        run["confirmed"] = finish_purchase(run["token"], success=True)
