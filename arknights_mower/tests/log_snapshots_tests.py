"""实时日志的两个快照时机共享字段顺序，分别使用当时的正文。"""

import json
import logging
import os
import subprocess
import sys
from copy import deepcopy
from logging.handlers import QueueListener
from pathlib import Path
from queue import Queue
from unittest.mock import Mock

import pytest


def _record(message, fields):
    record = logging.LogRecord(
        "mower", logging.WARNING, "example.py", 1, message, (), None
    )
    record.asctime = "2026-10-01 12:34:56"
    for key, value in fields.items():
        setattr(record, f"log_{key}", value)
    return record


def _size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def _fields():
    return {
        "task": {"header": "下个任务", "rooms": [{"agents": ["芬"]}]},
        "recruitment": {"event": "tags", "tags": ["治疗"], "rarity": None},
        "backups": [{"name": "副表", "active": False}],
        "inventory": {"items": [{"name": "龙门币", "count": 0}]},
        "event": {"type": "operator-reset-idle"},
        "parent": {"type": "recruitment-slot", "id": "slot", "slot": 1},
    }


def test_archive_rechecks_the_final_message_after_producer_mutation(monkeypatch):
    from arknights_mower.utils import log

    fields = _fields()
    expected = deepcopy(fields)
    message = "文" * (16384 - sum(map(_size, expected.values())))
    source = _record(message, fields)
    source.archive_screenshots = True
    pending, delivered = Queue(), Queue()
    store = Mock()
    store.mark_error.return_value = "A"
    monkeypatch.setattr(log, "get_screenshot_store", lambda: store)
    monkeypatch.setattr(log, "frontend_log_queue", delivered)

    log.LiveQueueHandler(pending).handle(source)
    # 在消费者启动前修改调用方保留的嵌套对象。
    fields["task"]["rooms"][0]["agents"].clear()
    fields["recruitment"]["tags"].clear()
    fields["backups"][0]["active"] = True
    fields["inventory"]["items"].clear()
    fields["event"].clear()
    fields["parent"]["slot"] = 4
    prepared = pending.get_nowait()
    for key, value in expected.items():
        assert getattr(prepared, f"log_{key}") == value
    assert source.log_parent["slot"] == 4

    pending.put(prepared)
    listener = QueueListener(pending, log.Handler())
    listener.start()
    try:
        result = delivered.get(timeout=3)
    finally:
        listener.stop()
    assert result["msg"] == message + "（已保存前后截图，记录编号 A）"
    assert "parent" not in result
    assert prepared.log_parent == expected["parent"]
    for key in ("task", "recruitment", "backups", "inventory", "event"):
        assert result[key] == expected[key]
    assert source.getMessage() == message
    assert store.mark_error.call_count == 1


@pytest.mark.parametrize("cutoff", range(1, 7))
def test_each_field_fits_at_its_exact_limit_and_has_priority_over_later_fields(cutoff):
    from arknights_mower.utils import log

    fields = _fields()
    keys = list(fields)
    admitted = keys[:cutoff]
    message = "文" * (16384 - sum(_size(fields[k]) for k in admitted))
    prepared = log.LiveQueueHandler(Queue()).prepare(_record(message, fields))
    assert [key for key in keys if hasattr(prepared, f"log_{key}")] == admitted
    result = log._build_log_record(prepared, message)
    assert [key for key in result if key in fields] == admitted
    short = log._build_log_record(prepared, message, "增")
    assert [key for key in short if key in fields] == admitted[:-1]


def test_skip_whole_oversized_and_invalid_fields_without_charging_later_ones():
    from arknights_mower.utils import log

    fields = _fields()
    fields["inventory"]["items"] *= 512
    fields["task"] = {"cycle": None}
    fields["task"]["cycle"] = fields["task"]
    fields["recruitment"]["tags"] = []
    fields["backups"][0]["active"] = 1
    message = "文" * (16384 - _size(fields["event"]) - _size(fields["parent"]))
    prepared = log.LiveQueueHandler(Queue()).prepare(_record(message, fields))
    for key in ("task", "recruitment", "backups", "inventory"):
        assert not hasattr(prepared, f"log_{key}")
    result = log._build_log_record(prepared, message)
    assert result["event"] == fields["event"]
    assert result["parent"] == fields["parent"]


def test_observation_summary_must_still_match_after_archiving():
    from arknights_mower.utils import log

    message = "正在读取心情"
    event = {
        "type": "facility-observation",
        "id": "read",
        "room": "room_1_2",
        "label": "制造站",
        "phase": "started",
        "anchor": True,
        "summary": message,
        "agents": ["芬"],
    }
    source = _record(message, {"event": {**event, "unpublished": "discard"}})
    prepared = log.LiveQueueHandler(Queue()).prepare(source)
    assert prepared.log_event == event
    assert "event" not in log._build_log_record(prepared, message, "（已归档）")
    assert source.log_event["unpublished"] == "discard"


def test_inventory_accepts_zero_but_operation_drops_require_positive_counts():
    from arknights_mower.utils.log_snapshots import live_snapshots

    items = [{"name": "固源岩", "count": 0, "private": "不应传输"}]
    fields = {
        "inventory": {"items": items},
        "event": {"type": "operation-drops", "items": items},
    }
    record = _record("更新库存", fields)
    first = live_snapshots(record, record.msg)
    items[0]["count"] = 2
    second = live_snapshots(record, record.msg)
    assert first == {"inventory": {"items": [{"name": "固源岩", "count": 0}]}}
    assert second["event"] == {
        "type": "operation-drops",
        "items": [{"name": "固源岩", "count": 2}],
    }


def test_event_type_uses_plain_text_for_dispatch_and_history(monkeypatch):
    from arknights_mower.utils import log
    from arknights_mower.utils.log_stream import LogStream

    class EventName(str):
        __hash__ = None

        def __str__(self):
            return "operator-reset-idle"

    parent = {"type": "recruitment-slot", "id": "slot", "slot": 1}
    kind = EventName(parent["type"])
    event = {**parent, "type": kind, "phase": "started"}
    source = _record("开始公招", {"event": event, "parent": parent})
    prepared = log.LiveQueueHandler(Queue()).prepare(source)
    assert source.log_event["type"] is kind
    assert type(prepared.log_event["type"]) is str
    delivered = Queue()
    monkeypatch.setattr(log, "frontend_log_queue", delivered)
    log.Handler().emit(prepared)
    stream = LogStream()
    stream.publish(delivered.get_nowait())
    history = json.loads(stream.subscribe().messages.get_nowait())
    assert history["records"][0]["event"] == {**parent, "phase": "started"}


def test_snapshot_validation_does_not_start_the_logging_runtime(tmp_path):
    # 在独立解释器中检查，避免依赖同一组测试的导入顺序。
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            """
import sys
from types import SimpleNamespace
from arknights_mower.utils.log_snapshots import live_snapshots

record = SimpleNamespace(log_event={"type": "operator-reset-idle"})
assert live_snapshots(record, "空闲") == {"event": record.log_event}
assert "arknights_mower.utils.log" not in sys.modules
assert "arknights_mower.utils.config" not in sys.modules
""",
        ],
        cwd=Path(__file__).parents[2],
        env={**os.environ, "MOWER_DATA_DIR": str(tmp_path)},
        check=True,
        timeout=15,
    )
