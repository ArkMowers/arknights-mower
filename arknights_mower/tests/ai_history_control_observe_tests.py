"""Control and resume must not depend on rendering unrelated chat history."""

import json
import sqlite3

import pytest

from arknights_mower.agent import execution
from arknights_mower.tests.ai_history_tests import (
    chat_profiles as chat_profiles,
)
from arknights_mower.tests.ai_history_tests import (
    chat_socket,
    headers,
    post_control,
)
from arknights_mower.tests.ai_history_tests import (
    history as history,
)
from arknights_mower.tests.ai_history_tests import (
    storage as storage,
)
from arknights_mower.tests.config_profile_chat_tests import chat
from arknights_mower.utils.ai_history import HistoryError, HistoryStore


def test_control_and_resume_survive_unreadable_old_attachment(history):
    server, _, _, store = history
    file = store.save_attachment(
        {"kind": "text", "name": "old.txt", "truncated": False, "content": "old"}
    )
    with store.turn(None, "old", attachment_ids=[file["id"]]) as old:
        old.complete = True
    identifier = old.conversation_id
    with store.turn(identifier, "current", request_id="current") as turn:
        with store._db() as db:
            db.execute("UPDATE attachments SET payload='{' WHERE id=?", (file["id"],))
        response = server.app.test_client().get(
            f"/ai/conversations/{identifier}", headers=headers()
        )
        assert response.status_code == 503
        run = execution.Execution(store, turn, lambda _: None)
        with run.registered():
            stopped = post_control(server, identifier, turn.turn_id, action="stop")
            assert stopped.status_code == 200 and run.stopped
            frames = execution.observe(store, identifier)
            try:
                assert next(frames)["snapshot"]["turn_id"] == turn.turn_id
                assert run.observers == 1
            finally:
                frames.close()
            assert run.observers == 0
        turn.status = "cancelled"
        turn.append("partial")
    socket = chat_socket(resume=True, request_id="current")
    chat(server, socket)
    assert socket.sent == [
        {
            "snapshot": {
                "conversation_id": identifier,
                "turn_id": turn.turn_id,
                "assistant": "partial",
                "draft": "",
                "events": [],
                "mode": "chat",
                "status": "cancelled",
                "failure": {},
            }
        }
    ]


def test_live_control_requires_ownership_and_matching_turn(history):
    server, _, _, store = history
    other = HistoryStore("foreign")
    with store.turn(None, "running") as turn:
        identifier = turn.conversation_id
        run = execution.Execution(store, turn, lambda _: None)
        with run.registered():
            with pytest.raises(HistoryError) as error:
                execution.control(other, identifier, turn.turn_id, "stop")
            assert error.value.status == 404
            for cid, tid, status in (
                ("unknown", turn.turn_id, 400),
                ("0" * 32, turn.turn_id, 404),
                (identifier, turn.turn_id + 1, 409),
            ):
                assert (
                    post_control(server, cid, tid, action="stop").status_code == status
                )
            assert not run.stopped
    assert (
        post_control(server, identifier, turn.turn_id, action="stop").status_code == 409
    )
    store.delete(identifier)
    assert (
        post_control(server, identifier, turn.turn_id, action="stop").status_code == 404
    )


def test_control_does_not_skip_an_unavailable_ownership_check(history, monkeypatch):
    server, _, _, store = history
    with store.turn(None, "running") as turn:
        run = execution.Execution(store, turn, lambda _: None)
        with run.registered(), monkeypatch.context() as patch:

            def unavailable(*args, **kwargs):
                raise sqlite3.OperationalError("storage unavailable")

            patch.setattr(sqlite3, "connect", unavailable)
            response = post_control(
                server, turn.conversation_id, turn.turn_id, action="stop"
            )
            assert response.status_code == 503
            assert not run.stopped


def test_resume_keeps_request_binding_while_newer_turn_is_preparing(history):
    server, _, _, store = history
    with store.turn(None, "one", request_id="first") as first:
        first.append("answer")
        first.complete = True
    identifier = first.conversation_id
    with store.turn(identifier, "two") as second:
        with pytest.raises(HistoryError, match="正在准备") as error:
            next(execution.observe(store, identifier))
        assert error.value.status == 409
        mismatch = chat_socket(resume=True, request_id="first", turn_id=second.turn_id)
        chat(server, mismatch)
        assert "不属于" in mismatch.sent[-1]["error"]
        bound = chat_socket(resume=True, request_id="first")
        chat(server, bound)
        assert bound.sent[0]["snapshot"]["assistant"] == "answer"
        assert bound.sent[0]["snapshot"]["status"] == "complete"


def test_resume_rejects_invalid_missing_and_foreign_turns(history):
    store = history[3]
    with store.turn(None, "one") as one, store.turn(None, "two") as two:
        pass
    identifier = one.conversation_id
    for value in (True, 1.0, "1", 0, -1):
        with pytest.raises(HistoryError) as error:
            next(execution.observe(store, identifier, value))
        assert error.value.status == 400
    for value in (two.turn_id, 2**63):
        with pytest.raises(HistoryError, match="已被清理") as error:
            next(execution.observe(store, identifier, value))
        assert error.value.status == 404
    with store._db() as db:
        db.execute("DELETE FROM turns WHERE conversation=?", (identifier,))
    with pytest.raises(HistoryError, match="暂无执行记录"):
        next(execution.observe(store, identifier))
    store.delete(identifier)
    with pytest.raises(HistoryError, match="不存在"):
        next(execution.observe(store, identifier))


@pytest.mark.parametrize("field", ["events", "failure"])
def test_resume_decodes_only_the_requested_turn_and_reports_its_errors(history, field):
    store = history[3]
    with store.turn(None, "one") as old:
        old.complete = True
    with store.turn(old.conversation_id, "two") as target:
        target.failure = {"code": "model_timeout", "message": "timeout"}
        target.events = [{"type": "tool", "status": "verified"}]
        store.save_progress(target)
    with store._db() as db:
        db.execute(f"UPDATE turns SET {field}='{{' WHERE id=?", (old.turn_id,))
    snapshot = next(execution.observe(store, old.conversation_id))["snapshot"]
    assert snapshot["events"] == target.events
    assert snapshot["failure"] == target.failure
    with pytest.raises(json.JSONDecodeError):
        next(execution.observe(store, old.conversation_id, old.turn_id))


@pytest.mark.parametrize("change", ["newer", "delete", "foreign"])
def test_resume_rechecks_ownership_without_switching_turns(
    history, monkeypatch, change
):
    store = history[3]
    with store.turn(None, "first") as first:
        first.append("original")
        first.complete = True
    identifier = first.conversation_id
    latest = store.latest_turn_id

    def change_after_lookup(cid):
        selected = latest(cid)
        if change == "newer":
            with store.turn(cid, "second") as second:
                second.append("newer")
                second.complete = True
        elif change == "delete":
            store.delete(cid)
        else:
            with store._db() as db:
                db.execute(
                    "UPDATE conversations SET profile='other' WHERE id=?", (cid,)
                )
        return selected

    monkeypatch.setattr(store, "latest_turn_id", change_after_lookup)
    frames = execution.observe(store, identifier)
    if change == "newer":
        snapshot = next(frames)["snapshot"]
        assert snapshot["turn_id"] == first.turn_id
        assert snapshot["assistant"] == "original"
    else:
        with pytest.raises(HistoryError, match="不存在") as error:
            next(frames)
        assert error.value.status == 404
