"""A stopped write can be proposed again only if dispatch was ruled out."""

import json
from unittest.mock import Mock

import pytest
from langchain_core.messages import AIMessageChunk

from arknights_mower.agent import execution
from arknights_mower.tests.ai_execution_tests import events, run_chat, tool_call
from arknights_mower.tests.ai_execution_tests import runtime as runtime
from arknights_mower.tests.ai_history_tests import chat_profiles as chat_profiles
from arknights_mower.tests.ai_history_tests import history as history
from arknights_mower.tests.ai_history_tests import post_control
from arknights_mower.tests.ai_history_tests import storage as storage
from arknights_mower.utils import ai_history, mastery_db

ROUTE = {"profession": "先锋", "supports_json": '[{"name":"桃金娘"}]'}


def propose_route(runtime, **options):
    runtime[-1](
        [tool_call("set_route", ROUTE)],
        [AIMessageChunk(content="已处理")],
    )
    return run_chat(runtime, **options)


def saved_operation(store, turn_id):
    with ai_history.HistoryStore(store.profile_id)._db() as db:
        row = db.execute(
            "SELECT operations FROM turns WHERE id=?", (turn_id,)
        ).fetchone()
    [operation] = json.loads(row[0])
    return operation["status"]


def stop_on_running(server):
    def stop(socket, event):
        if event.get("type") == "tool" and event.get("status") == "running":
            response = post_control(
                server,
                socket.sent[0]["conversation_id"],
                event["turn_id"],
                action="stop",
            )
            assert response.status_code == 200

    return stop


@pytest.mark.parametrize("restart", ["continue_of", "retry_of"])
@pytest.mark.parametrize("stage", ["approved", "running"])
def test_stop_before_dispatch_requires_fresh_approval(
    runtime, monkeypatch, restart, stage
):
    server, _, _, store, _ = runtime
    mastery_db.save_route("先锋", "[]")
    write = Mock(wraps=mastery_db.save_confirmed_route)
    monkeypatch.setattr(mastery_db, "save_confirmed_route", write)
    with monkeypatch.context() as scoped:
        if stage == "approved":
            approve = execution.Execution.approve

            def approve_then_stop(run, operation):
                approved = approve(run, operation)
                assert approved
                run.control("stop")
                return approved

            scoped.setattr(execution.Execution, "approve", approve_then_stop)
        first = propose_route(
            runtime, on_event=stop_on_running(server) if stage == "running" else None
        )

    identifier = first.sent[0]["conversation_id"]
    old = next(e for e in events(first) if e["type"] == "approval")
    saved = store.read(identifier)["turns"][-1]
    write.assert_not_called()
    assert mastery_db.get_route("先锋")["supports"] == "[]"
    assert saved["status"] == "cancelled"
    assert saved_operation(store, saved["id"]) == "not_executed"
    [event] = saved["events"]
    assert event["id"] == old["id"] and event["status"] == "not_executed"
    assert event in events(first)

    def check_new_approval(socket, event):
        if event.get("type") == "approval":
            write.assert_not_called()
            assert event["approval_id"] != old["approval_id"]
            response = post_control(
                server,
                identifier,
                event["turn_id"],
                action="approve",
                approval_id=old["approval_id"],
                digest=old["digest"],
            )
            assert response.status_code == 409

    second = propose_route(
        runtime,
        conversation=identifier,
        on_event=check_new_approval,
        **{restart: saved["id"]},
    )
    assert second.sent[-1] == {"done": True}
    assert sum(e["type"] == "approval" for e in events(second)) == 1
    write.assert_called_once()
    assert json.loads(mastery_db.get_route("先锋")["supports"]) == json.loads(
        ROUTE["supports_json"]
    )
    assert saved_operation(store, second.sent[0]["turn_id"]) == "verified"


@pytest.mark.parametrize("restart", ["continue_of", "retry_of"])
def test_stop_inside_write_remains_an_attempt(runtime, monkeypatch, restart):
    _, _, _, store, _ = runtime
    save = mastery_db.save_confirmed_route

    def save_then_stop(*args):
        save(*args)
        raise execution.ExecutionStopped("stopped before returning the result")

    write = Mock(side_effect=save_then_stop)
    monkeypatch.setattr(mastery_db, "save_confirmed_route", write)
    first = propose_route(runtime)
    identifier = first.sent[0]["conversation_id"]
    turn_id = first.sent[0]["turn_id"]
    assert saved_operation(store, turn_id) == "attempted"
    assert json.loads(mastery_db.get_route("先锋")["supports"]) == json.loads(
        ROUTE["supports_json"]
    )
    second = propose_route(runtime, conversation=identifier, **{restart: turn_id})
    assert not any(e["type"] == "approval" for e in events(second))
    assert any(e.get("status") == "not_repeated" for e in events(second))
    write.assert_called_once()


@pytest.mark.parametrize(
    "blocked,retained", [("attempted", "proposed"), ("not_executed", "attempted")]
)
def test_failed_journal_update_keeps_last_committed_state(
    runtime, monkeypatch, blocked, retained
):
    server, _, _, store, _ = runtime
    write = Mock(wraps=mastery_db.save_confirmed_route)
    monkeypatch.setattr(mastery_db, "save_confirmed_route", write)
    with store._db() as db:
        db.execute(f"""
            CREATE TRIGGER fail_progress BEFORE UPDATE OF operations ON turns
            WHEN json_extract(NEW.operations, '$[0].status') = '{blocked}'
            BEGIN SELECT RAISE(ABORT, 'cannot save operation'); END
        """)
    first = propose_route(runtime, on_event=stop_on_running(server))
    identifier = first.sent[0]["conversation_id"]
    turn_id = first.sent[0]["turn_id"]
    write.assert_not_called()
    assert "cannot save operation" in first.sent[-1]["error"]
    assert saved_operation(store, turn_id) == retained
    assert not any(e.get("status") == "not_executed" for e in events(first))
    with store._db() as db:
        db.execute("DROP TRIGGER fail_progress")
    second = propose_route(runtime, conversation=identifier, retry_of=turn_id)
    assert second.sent[-1] == {"done": True}
    if retained == "proposed":
        assert any(e["type"] == "approval" for e in events(second))
        write.assert_called_once()
    else:
        assert any(e.get("status") == "not_repeated" for e in events(second))
        write.assert_not_called()
