"""Exercise log eviction through live messages and reconnect snapshots."""

import json
import sys

import pytest

from arknights_mower.tests.log_history_tests import facility, parent, snapshot
from arknights_mower.utils.log_stream import LogStream


def test_detail_budgets_precede_global_eviction_and_preserve_arrival_order():
    stream = LogStream(history_limit=2, detail_limit=2, source_limit=5)
    live = stream.subscribe()
    live.messages.get_nowait()
    for row, removed in [
        (facility("a"), []),
        (facility("b"), []),
        ({"msg": "b1", "parent": parent("b")}, []),
        ({"msg": "a1", "parent": parent("a")}, []),
        ({"msg": "a2", "parent": parent("a")}, []),
        ({"msg": "a3", "parent": parent("a")}, [4]),
        ({"msg": "warning", "level": "WARNING", "parent": parent("b")}, [3]),
        ({"msg": "b2", "parent": parent("b")}, [5]),
        (facility("c"), [1, 6]),
        (facility("a"), [2, 7, 8]),
    ]:
        stream.publish(row)
        assert json.loads(live.messages.get_nowait())["evicted"] == removed
    assert [row["seq"] for row in snapshot(stream)["records"]] == [9, 10]


def test_losing_one_transition_can_evict_multiple_waiting_operations():
    stream = LogStream(history_limit=3)
    for row in [
        facility("old"),
        facility("a", msg="Scene 9: waiting"),
        {"msg": "a1", "parent": parent("a")},
        facility("b", msg="Scene 9997: waiting"),
        {"msg": "Scene 9997: waiting", "parent": parent("b")},
        {"msg": "b1", "parent": parent("b")},
        {"msg": "Scene 201: ended", "parent": parent("old")},
    ]:
        stream.publish(row)
    live = stream.subscribe()
    live.messages.get_nowait()
    stream.publish("next")
    assert json.loads(live.messages.get_nowait())["evicted"] == list(range(1, 8))
    assert snapshot(stream)["records"] == [{"msg": "next", "seq": 8}]


def test_long_chain_of_wait_transitions_is_removed_without_recursion():
    stream = LogStream(history_limit=2)
    stream.publish(facility("old"))
    stream.publish(facility("current"))
    for index in range(1500):
        scene = 9 if index % 2 else 9998
        stream.publish({"msg": f"Scene {scene}: waiting", "parent": parent("current")})
    stream.publish({"msg": "Scene 201: ended", "parent": parent("old")})
    live = stream.subscribe()
    live.messages.get_nowait()
    stream.publish("next")
    assert json.loads(live.messages.get_nowait())["evicted"] == [1, *range(3, 1504)]
    assert [row["seq"] for row in snapshot(stream)["records"]] == [2, 1504]


@pytest.mark.parametrize("limit", ["history_limit", "source_limit", "history_bytes"])
def test_empty_window_still_reports_incoming_evictions(limit):
    stream = LogStream(**{limit: 0})
    live = stream.subscribe()
    live.messages.get_nowait()
    for seq, row in enumerate(
        [{"msg": "early", "parent": parent("a")}, facility("a")], 1
    ):
        stream.publish(row)
        message = json.loads(live.messages.get_nowait())
        assert message["records"] == [{**row, "seq": seq}]
        assert message["evicted"] == [seq]
    assert snapshot(stream)["records"] == []


def test_invalid_payload_leaves_no_partial_history_or_wait():
    stream = LogStream(source_limit=1)
    with pytest.raises(TypeError):
        stream.publish({"msg": "Scene 9: waiting", "task": object()})
    assert snapshot(stream)["records"] == []
    assert not stream._history.open_waits
    stream.publish("next")
    assert snapshot(stream)["records"] == [{"msg": "next", "seq": 2}]


def test_exact_byte_budget_includes_escaped_text_and_record_separator():
    rows = ["换班\n🚪", '路径 \\"']
    reference = LogStream()
    for row in rows:
        reference.publish(row)
    raw = reference.subscribe().messages.get_nowait()
    budget = len(raw.encode("utf-8"))

    for size, expected in [(budget, [1, 2]), (budget - 1, [2])]:
        stream = LogStream(history_bytes=size)
        for row in rows:
            stream.publish(row)
        assert [row["seq"] for row in snapshot(stream)["records"]] == expected


@pytest.mark.parametrize("close_first", [True, False])
def test_evicted_wait_bursts_release_storage_while_one_wait_survives(close_first):
    stream = LogStream(history_limit=9)
    for i in range(9):
        stream.publish(facility(str(i)))
    survivor = parent("8")
    for i in range(8):
        for _ in range(200):
            stream.publish({"msg": "Scene 9: waiting", "parent": parent(str(i))})
        stream.publish({"msg": "Scene 9: waiting", "parent": survivor})
        closing = {"msg": "Scene 201: ended", "parent": survivor}
        for row in (closing, "next") if close_first else ("next", closing):
            stream.publish(row)

    records = snapshot(stream)["records"]
    assert [row["msg"] for row in records if row.get("parent") == survivor] == [
        "Scene 9: waiting",
        "Scene 201: ended",
    ] * 8
    waits = stream._history.closed_waits
    assert len(waits) == 8
    assert all(len(starts) == 1 for starts in waits.values())
    if sys.implementation.name == "cpython":
        small_table = sys.getsizeof(dict.fromkeys(range(8)))
        assert max(map(sys.getsizeof, waits.values())) <= small_table
