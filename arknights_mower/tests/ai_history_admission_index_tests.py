"""Stored chat admission and attachment retention through the user-facing routes."""

import sqlite3
from contextlib import closing
from types import SimpleNamespace
from uuid import UUID

import pytest
from langchain_core.messages import AIMessageChunk

from arknights_mower.tests.ai_attachment_tests import upload
from arknights_mower.tests.ai_execution_tests import run_chat
from arknights_mower.tests.ai_execution_tests import runtime as runtime
from arknights_mower.tests.ai_history_tests import chat_profiles as chat_profiles
from arknights_mower.tests.ai_history_tests import headers
from arknights_mower.tests.ai_history_tests import history as history
from arknights_mower.tests.ai_history_tests import storage as storage
from arknights_mower.utils import ai_history


@pytest.mark.parametrize("instance_full,skew", [(False, 300), (False, 0), (True, 300)])
def test_new_conversation_must_survive_retention_before_dispatch(
    runtime, monkeypatch, instance_full, skew
):
    _, _, _, store, install = runtime
    now = 1_800_000_000
    monkeypatch.setattr(ai_history, "time", SimpleNamespace(time=lambda: now))
    file_id = upload(runtime).json["id"]
    # A new ID that sorts last also exposes an exact timestamp tie.
    monkeypatch.setattr(ai_history, "uuid4", lambda: UUID(int=1))
    count = (
        ai_history.MAX_INSTANCE_CONVERSATIONS
        if instance_full
        else ai_history.MAX_CONVERSATIONS
    )
    with store._db() as db:
        db.executemany(
            "INSERT INTO conversations(id,profile,title,updated) VALUES(?,?,?,?)",
            [
                (
                    UUID(int=i + 2).hex,
                    f"other-{i // ai_history.MAX_CONVERSATIONS}"
                    if instance_full
                    else store.profile_id,
                    "previous",
                    now + skew,
                )
                for i in range(count)
            ],
        )

    request = {"attachment_ids": [file_id], "request_id": "retry-after-clock-reset"}
    model = install([AIMessageChunk(content="saved")])
    rejected = run_chat(runtime, **request)
    assert len(rejected.sent) == 1
    assert "历史容量已满" in rejected.sent[0]["error"]
    assert not model.inputs
    with closing(sqlite3.connect(store.path)) as db:
        assert db.execute("SELECT count(*) FROM conversations").fetchone() == (count,)
        assert not db.execute("SELECT 1 FROM turns").fetchone()
        assert not db.execute("SELECT 1 FROM turn_attachments").fetchone()
        assert db.execute("SELECT id,claimed FROM attachments").fetchall() == [
            (file_id, 0)
        ]

    now += skew + 1
    accepted = run_chat(runtime, **request)
    assert accepted.sent[-1] == {"done": True}
    identifier = accepted.sent[0]["conversation_id"]
    assert store.turn_for_request(request["request_id"])["conversation"] == identifier
    assert store.read(identifier)["turns"][0]["assistant"] == "saved"
    assert "error" in run_chat(runtime, **request).sent[-1]
    assert len(model.inputs) == 1


def test_existing_history_indexes_attachment_references_and_keeps_shared_files(runtime):
    server, _, _, store, install = runtime
    client = server.app.test_client()
    file_id = upload(runtime).json["id"]
    install([AIMessageChunk(content="first")], [AIMessageChunk(content="next")])
    first = run_chat(runtime, attachment_ids=[file_id]).sent[0]["conversation_id"]
    # Reopen a populated database from before the reverse index was introduced.
    with closing(sqlite3.connect(store.path)) as db, db:
        db.execute("DROP INDEX IF EXISTS turn_attachments_by_attachment")
    url = "/ai/conversations/"
    response = client.get(url + first, headers=headers())
    assert response.json["turns"][0]["attachments"][0]["id"] == file_id
    with closing(sqlite3.connect(store.path)) as db:
        columns = db.execute("PRAGMA index_info(turn_attachments_by_attachment)")
        assert [row[2] for row in columns] == ["attachment_id"]

    second = run_chat(runtime, attachment_ids=[file_id]).sent[0]["conversation_id"]
    for identifier, status in [(first, 200), (second, 404)]:
        assert client.delete(url + identifier, headers=headers()).status_code == 200
        preview = client.get("/ai/attachments/" + file_id, headers=headers())
        assert preview.status_code == status
    with closing(sqlite3.connect(store.path)) as db:
        assert not db.execute("SELECT 1 FROM attachments").fetchone()
        assert not db.execute("PRAGMA foreign_key_check").fetchone()
