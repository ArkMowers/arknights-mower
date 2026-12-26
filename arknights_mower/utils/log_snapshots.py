"""为实时日志复制可显示字段，按发送顺序分配正文以外的字符额度。"""

import json

from arknights_mower.utils.log_history import ID_ONLY_LOG_PARENT_TYPES

LIVE_LOG_MESSAGE_LIMIT = 16 * 1024
LIVE_LOG_RECRUITMENT_LIMIT = 4096
_MAX_SAFE_INTEGER = 9_007_199_254_740_991


def _text(value, limit=256):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= limit


def _count(value):
    return type(value) is int and 0 <= value <= _MAX_SAFE_INTEGER


def _matches_message(summary, message):
    return (
        _text(summary, 1024)
        and summary == message
        and "\n" not in summary
        and "\r" not in summary
    )


def _task_snapshot(value, message):
    """任务预告与正文共用实时长度预算；无效或超限时退回完整文本的既有处理。"""
    if not isinstance(value, dict):
        return None
    try:
        encoded = json.dumps(
            value, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        )
        if len(message) + len(encoded) > LIVE_LOG_MESSAGE_LIMIT:
            return None
        return json.loads(encoded)
    except (TypeError, ValueError, OverflowError, RecursionError, RuntimeError):
        return None


def _recruitment_snapshot(value, _message):
    """公招标签独立快照，并与正文、任务预告共用实时长度预算。"""
    if not isinstance(value, dict):
        return None
    event = value.get("event")
    rarity = value.get("rarity")
    if not isinstance(event, str) or event not in ("tags", "start", "rare"):
        return None
    if rarity is not None and (type(rarity) is not int or not 1 <= rarity <= 6):
        return None
    if "combinations" in value:
        if event != "rare" or "tags" in value or rarity is None:
            return None
        combinations = value["combinations"]
        if not isinstance(combinations, list) or not 1 <= len(combinations) <= 25:
            return None
        groups = []
        for combination in combinations:
            if not isinstance(combination, dict):
                return None
            tags = combination.get("tags")
            level = combination.get("rarity")
            if not isinstance(tags, list) or not 1 <= len(tags) <= 3:
                return None
            if any(not _text(tag, 32) for tag in tags):
                return None
            if type(level) is not int or not 1 <= level <= 6:
                return None
            groups.append({"tags": list(tags), "rarity": level})
        snapshot = {"event": event, "rarity": rarity, "combinations": groups}
    else:
        tags = value.get("tags")
        if not isinstance(tags, list) or not 1 <= len(tags) <= 5:
            return None
        if any(not _text(tag, 32) for tag in tags):
            return None
        snapshot = {"event": event, "tags": list(tags), "rarity": rarity}
    return snapshot


def _backups_snapshot(value, _message):
    """保存副表完整名称，与其他实时字段共用长度预算。"""
    if not isinstance(value, list) or not 1 <= len(value) <= 128:
        return None
    result = []
    for item in value:
        if not isinstance(item, dict):
            return None
        name = item.get("name")
        active = item.get("active")
        if not _text(name, 128) or type(active) is not bool:
            return None
        result.append({"name": name, "active": active})
    return result


def _training_positions(value):
    if (
        not isinstance(value, list)
        or not 1 <= len(value) <= 2
        or any(
            not isinstance(item, dict)
            or type(item.get("index")) is not int
            or item["index"] not in (0, 1)
            or not _text(item.get("agent"))
            for item in value
        )
        or len({item["index"] for item in value}) != len(value)
    ):
        return None
    return [{"agent": item["agent"], "index": item["index"]} for item in value]


def parent_snapshot(value):
    """保留日志记录明确关联的任务。"""
    if not isinstance(value, dict):
        return None

    if not _text(value.get("id"), 128):
        return None
    if value.get("type") in ID_ONLY_LOG_PARENT_TYPES:
        return {key: value[key] for key in ("type", "id")}
    if value.get("type") == "recruitment-slot":
        slot = value.get("slot")
        if type(slot) is not int or not 1 <= slot <= 4:
            return None
        return {key: value[key] for key in ("type", "id", "slot")}
    if value.get("type") == "facility-arrangement":
        if not _text(value.get("room"), 128):
            return None
        return {key: value[key] for key in ("type", "id", "room")}
    if value.get("type") != "rescue-staffing":
        return None
    scoped = "room" in value or "attempt" in value
    if scoped and not (
        _text(value.get("room"), 128) and _text(value.get("attempt"), 128)
    ):
        return None
    keys = ("type", "id", "room", "attempt") if scoped else ("type", "id")
    return {key: value[key] for key in keys}


def _counted_items(items, *, allow_zero):
    if not isinstance(items, list) or not 1 <= len(items) <= 512:
        return None
    result = []
    for item in items:
        if not isinstance(item, dict) or not _text(item.get("name")):
            return None
        count = item.get("count")
        if not _count(count) or (count == 0 and not allow_zero):
            return None
        result.append({"name": item["name"], "count": count})
    return result


def _inventory_snapshot(value, _message):
    if isinstance(value, dict):
        items = _counted_items(value.get("items"), allow_zero=True)
        if items is not None:
            return {"items": items}


def _material(value):
    if (
        isinstance(value, dict)
        and _text(value.get("name"))
        and _text(value.get("item"))
    ):
        return {"name": value["name"], "item": value["item"]}


def _operator_reset_idle(event, _message):
    return {"type": "operator-reset-idle"}


def _recruitment_slot(event, _message):
    phase = event.get("phase")
    if (slot := parent_snapshot(event)) is not None and (
        "phase" not in event or phase in ("started", "completed", "failed", "stopped")
    ):
        if "phase" in event:
            slot["phase"] = phase
        return slot


def _facility_idle(event, _message):
    agents = event.get("agents")
    if (
        _text(event.get("id"), 128)
        and _text(event.get("room"), 128)
        and isinstance(agents, list)
        and 1 <= len(agents) <= 5
        and all(_text(name) and name not in ("Current", "Free", "_") for name in agents)
        and len(set(agents)) == len(agents)
    ):
        return {
            "type": "facility-idle",
            "id": event["id"],
            "room": event["room"],
            "agents": list(agents),
        }


def _workshop_material(event, _message):
    if (material := _material(event)) is not None:
        return {"type": "workshop-material", **material}


def _workshop_result(event, _message):
    changes = event.get("changes")
    if (
        isinstance(changes, list)
        and 1 <= len(changes) <= 512
        and all(
            isinstance(item, dict)
            and _text(item.get("name"))
            and type(item.get("delta")) is int
            and 0 < abs(item["delta"]) <= _MAX_SAFE_INTEGER
            for item in changes
        )
    ):
        workshop_result = {
            "type": "workshop-result",
            "changes": [
                {"name": item["name"], "delta": item["delta"]} for item in changes
            ],
        }
        if (product := _material(event.get("product"))) is not None:
            workshop_result["product"] = product
        return workshop_result


def _rescue_staffing(event, _message):
    rooms = event.get("rooms")
    phase = event.get("phase")
    if (
        _text(event.get("id"), 128)
        and phase in ("queued", "started", "completed", "failed")
        and type(event.get("anchor")) is bool
        and event["anchor"] == (phase == "queued")
        and isinstance(rooms, list)
        and 1 <= len(rooms) <= 32
        and all(
            isinstance(item, dict)
            and _text(item.get("room"), 128)
            and _text(item.get("label"), 128)
            and isinstance(item.get("agents"), list)
            and len(item["agents"]) <= 5
            and all(
                isinstance(name, str) and len(name) <= 256 for name in item["agents"]
            )
            and item.get("status") in ("pending", "active", "completed", "unconfirmed")
            for item in rooms
        )
        and len({item["room"] for item in rooms}) == len(rooms)
        and (
            phase != "completed" or all(item["status"] == "completed" for item in rooms)
        )
        and (
            "detail" not in event
            or (phase == "failed" and _text(event["detail"], 2048))
        )
    ):
        return {
            "type": "rescue-staffing",
            **{key: event[key] for key in ("id", "phase", "anchor")},
            "rooms": [
                {
                    "room": item["room"],
                    "label": item["label"],
                    "agents": list(item["agents"]),
                    "status": item["status"],
                }
                for item in rooms
            ],
            **({"detail": event["detail"]} if "detail" in event else {}),
        }


def _facility_arrangement(event, message):
    agents = event.get("agents")
    positions = _training_positions(event.get("positions"))
    summary = event.get("summary")
    if (
        all(_text(event.get(key), 128) for key in ("id", "room", "label"))
        and event.get("phase") in ("started", "updated", "completed", "failed")
        and (event["phase"] != "updated" or event.get("anchor") is False)
        and (
            "anchor" not in event
            or (
                type(event["anchor"]) is bool
                and event["anchor"] == (event["phase"] == "started")
            )
        )
        and isinstance(agents, list)
        and len(agents) <= 5
        and all(_text(name) for name in agents)
        and (
            "positions" not in event
            or (
                event["room"] == "train"
                and positions is not None
                and all(item["agent"] in agents for item in positions)
            )
        )
    ):
        return {
            "type": "facility-arrangement",
            **{key: event[key] for key in ("id", "phase", "room", "label")},
            "agents": list(agents),
            **({"anchor": event["anchor"]} if "anchor" in event else {}),
            **({"positions": positions} if positions is not None else {}),
            **({"summary": summary} if _matches_message(summary, message) else {}),
        }


def _facility_observation(event, message):
    phase = event.get("phase")
    summary = event.get("summary")
    agents = event.get("agents")
    if (
        all(_text(event.get(key), 128) for key in ("id", "room", "label"))
        and phase in ("started", "completed", "failed")
        and type(event.get("anchor")) is bool
        and event["anchor"] == (phase == "started")
        and _matches_message(summary, message)
        and isinstance(agents, list)
        and len(agents) <= 5
        and all(_text(name) for name in agents)
    ):
        return {
            **{
                key: event[key]
                for key in (
                    "type",
                    "id",
                    "room",
                    "label",
                    "phase",
                    "anchor",
                    "summary",
                )
            },
            "agents": list(agents),
        }


def _mood_or_depot_progress(event, message):
    mood = event["type"] == "mood-calculation"
    phase = event.get("phase")
    summary = event.get("summary")
    if (
        _text(event.get("id"), 128)
        and (not mood or _text(event.get("label"), 128))
        and (
            phase in ("started", "updated", "completed", "failed")
            or (not mood and phase == "stopped")
        )
        and type(event.get("anchor")) is bool
        and event["anchor"] == (phase == "started")
        and _matches_message(summary, message)
    ):
        return {
            **{key: event[key] for key in ("type", "id", "phase", "anchor", "summary")},
            **({"label": event["label"]} if mood else {}),
            **(
                {"elapsed_us": event["elapsed_us"]}
                if mood
                and phase in ("completed", "failed")
                and _count(event.get("elapsed_us"))
                else {}
            ),
        }


def _production_switch(event, _message):
    phase = event.get("phase")
    if (
        all(_text(event.get(key), 128) for key in ("id", "room", "label"))
        and _text(event.get("product"))
        and event.get("facility") in ("manufacture", "trade")
        and phase in ("started", "waiting", "completed", "failed")
        and type(event.get("anchor")) is bool
        and event["anchor"] == (phase == "started")
        and ("previous" not in event or _text(event["previous"]))
        and (
            "detail" not in event
            or (phase in ("waiting", "failed") and _text(event["detail"], 2048))
        )
        and (phase != "waiting" or "detail" in event)
    ):
        return {
            "type": "production-switch",
            **{
                key: event[key]
                for key in (
                    "id",
                    "phase",
                    "anchor",
                    "room",
                    "label",
                    "facility",
                    "product",
                )
            },
            **({"previous": event["previous"]} if "previous" in event else {}),
            **({"detail": event["detail"]} if "detail" in event else {}),
        }


def _order_read(event, _message):
    rooms = event.get("rooms")
    phase = event.get("phase")
    if (
        _text(event.get("id"), 128)
        and phase in ("started", "updated", "completed", "failed")
        and type(event.get("anchor")) is bool
        and event["anchor"] == (phase == "started")
        and type(event.get("after_switch")) is bool
        and isinstance(rooms, list)
        and 1 <= len(rooms) <= 32
        and all(
            isinstance(item, dict)
            and _text(item.get("room"), 128)
            and _text(item.get("label"), 128)
            and item.get("status") in ("pending", "read", "paused")
            for item in rooms
        )
        and len({item["room"] for item in rooms}) == len(rooms)
        and (
            phase not in ("started", "updated")
            or any(item["status"] == "pending" for item in rooms)
        )
        and (phase != "completed" or all(item["status"] != "pending" for item in rooms))
        and (
            "detail" not in event
            or (phase == "failed" and _text(event["detail"], 2048))
        )
    ):
        return {
            "type": "order-read",
            **{key: event[key] for key in ("id", "phase", "anchor", "after_switch")},
            "rooms": [
                {key: item[key] for key in ("room", "label", "status")}
                for item in rooms
            ],
            **({"detail": event["detail"]} if "detail" in event else {}),
        }


def _training_selection(event, _message):
    positions = _training_positions(event.get("positions"))
    if positions is not None:
        return {"type": "training-selection", "positions": positions}


def _stage_inventory_rule(event, _message):
    stage = event.get("stage")
    if (
        isinstance(stage, dict)
        and _text(stage.get("code"), 64)
        and isinstance(stage.get("drops"), list)
        and len(stage["drops"]) <= 64
        and all(_text(name) for name in stage["drops"])
    ):
        return {
            "type": event["type"],
            "stage": {"code": stage["code"], "drops": list(stage["drops"])},
        }


def _stage_inventory_plan(event, _message):
    stages = event.get("stages")
    aliases = {"Annihilation": "当期剿灭", "": "上次作战"}
    if (
        isinstance(stages, list)
        and len(stages) <= 128
        and all(
            isinstance(item, dict)
            and isinstance(item.get("code"), str)
            and (item["code"] == "" or _text(item["code"], 64))
            and _text(item.get("label"), 64)
            and item["label"] == aliases.get(item["code"], item["code"])
            and isinstance(item.get("drops"), list)
            and len(item["drops"]) <= 64
            and all(_text(name) for name in item["drops"])
            and (item["code"] not in aliases or not item["drops"])
            for item in stages
        )
    ):
        return {
            "type": "stage-inventory-plan",
            "stages": [
                {
                    "code": item["code"],
                    "label": item["label"],
                    "drops": list(item["drops"]),
                }
                for item in stages
            ],
        }


def _operation_drops(event, _message):
    items = _counted_items(event.get("items"), allow_zero=False)
    if items is not None:
        return {"type": "operation-drops", "items": items}


def _base_report(event, _message):
    items = event.get("items")
    if (
        _text(event.get("date"), 32)
        and isinstance(items, list)
        and 1 <= len(items) <= 64
        and all(
            isinstance(item, dict)
            and _text(item.get("name"))
            and "value" in item
            and (item.get("value") is None or _count(item["value"]))
            and _text(item.get("unit"), 32)
            and _text(item.get("item"))
            for item in items
        )
    ):
        return {
            "type": "base-report",
            "date": event["date"],
            "items": [
                {key: item[key] for key in ("name", "value", "unit", "item")}
                for item in items
            ],
        }


_EVENT_SNAPSHOTS = {
    "operator-reset-idle": _operator_reset_idle,
    "recruitment-slot": _recruitment_slot,
    "facility-idle": _facility_idle,
    "workshop-material": _workshop_material,
    "workshop-result": _workshop_result,
    "rescue-staffing": _rescue_staffing,
    "facility-arrangement": _facility_arrangement,
    "facility-observation": _facility_observation,
    "mood-calculation": _mood_or_depot_progress,
    "depot-scan": _mood_or_depot_progress,
    "production-switch": _production_switch,
    "order-read": _order_read,
    "training-selection": _training_selection,
    "stage-inventory-limit": _stage_inventory_rule,
    "stage-inventory-ratio": _stage_inventory_rule,
    "stage-inventory-plan": _stage_inventory_plan,
    "operation-drops": _operation_drops,
    "base-report": _base_report,
}


def _event_snapshot(event, message):
    if not isinstance(event, dict):
        return None
    kind = event.get("type")
    if type(kind) is not str:
        if not issubclass(type(kind), str):
            return None
        # 分派和历史归组都用普通字符串，避免跨线程调用来源对象的哈希或格式化方法。
        kind = str.__str__(kind)
        event = {**event, "type": kind}
    snapshot = _EVENT_SNAPSHOTS.get(kind)
    if snapshot is not None:
        return snapshot(event, message)


# 字段顺序就是共享额度的优先级。一个字段放不下，后面的较短字段仍可保留。
_DISPLAY_FIELDS = (
    ("inventory", _inventory_snapshot),
    ("event", _event_snapshot),
    ("parent", lambda value, _: parent_snapshot(value)),
)
_LIVE_FIELDS = (
    ("task", _task_snapshot),
    ("recruitment", _recruitment_snapshot),
    ("backups", _backups_snapshot),
    *_DISPLAY_FIELDS,
)
LOG_ATTRIBUTES = tuple(("log_" + key, key) for key, _ in _LIVE_FIELDS)


def _size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def _snapshots(record, message, fields, remaining):
    result = {}
    for key, normalize in fields:
        value = getattr(record, "log_" + key, None)
        if value is None:
            continue
        snapshot = normalize(value, message)
        if snapshot is None:
            continue
        size = _size(snapshot)
        if key == "recruitment" and size > LIVE_LOG_RECRUITMENT_LIMIT:
            continue
        if size <= remaining:
            result[key] = snapshot
            remaining -= size
    return result


def live_snapshots(record, message):
    """入队时隔离调用方的可变对象，发送时按含归档提示的最终正文重新校验。"""
    return _snapshots(
        record, message, _LIVE_FIELDS, LIVE_LOG_MESSAGE_LIMIT - len(message)
    )


def display_snapshots(record, message, *existing):
    """仅校验库存、事件和父任务，扣除已保留的任务、公招和副表快照。"""
    used = sum(_size(value) for value in existing if value is not None)
    return _snapshots(
        record, message, _DISPLAY_FIELDS, LIVE_LOG_MESSAGE_LIMIT - len(message) - used
    )
