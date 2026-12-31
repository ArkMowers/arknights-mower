"""公招位请求的鉴权、一次性派发和库存结算，全部使用隔离数据库。"""

from time import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask

from arknights_mower.solvers import record
from arknights_mower.solvers import recruit_actions as executor
from arknights_mower.utils import recruitment_actions as actions
from arknights_mower.utils import recruitment_refresh as refresh
from arknights_mower.utils.recruitment_record import RecruitmentRecorder, query_events
from arknights_mower.views import recruitment


@pytest.fixture
def web(income_db, monkeypatch):
    app = Flask(__name__)
    app.token = "recruit-test"
    app.register_blueprint(recruitment.recruitment_bp)
    monkeypatch.setattr(recruitment, "_schedule_recruit", Mock(return_value=True))
    return app.test_client()


@pytest.fixture
def data(income_db):
    with record._conn() as db:
        db.executemany(
            "INSERT INTO inventory VALUES (?,?)", [("招聘许可", 3), ("加急许可", 1)]
        )
        db.commit()
    recorder = RecruitmentRecorder()
    recorder.observe_tags(
        1,
        {
            tag: (550 + i * 80, 520)
            for i, tag in enumerate(["近战位", "治疗", "远程位", "输出", "先锋干员"])
        },
    )
    recorder.observe_slot(2, "recruiting", remaining_seconds=60)
    recorder.observe_slot(3, "completed")
    recorder.observe_slot(4, "locked")
    return recorder


def request(slot, action, **kwargs):
    return dict(
        slot=slot,
        action=action,
        version=actions.snapshot()["slots"][slot - 1].get("version"),
        **kwargs,
    )


@pytest.mark.parametrize(
    "verb,path", [("get", ""), ("head", ""), ("post", ""), ("delete", "/1")]
)
@pytest.mark.parametrize("token", [None, "invalid"])
def test_auth_before_storage(web, monkeypatch, verb, path, token):
    db = Mock(side_effect=AssertionError())
    monkeypatch.setattr(record, "_conn", db)
    result = getattr(web, verb)(
        "/recruitment/actions" + path, headers={"token": token} if token else {}
    )
    assert result.status_code == 403
    db.assert_not_called()
    recruitment._schedule_recruit.assert_not_called()


def test_check_blocks_only_its_slot_until_withdrawn(web, data):
    url = "/recruitment/actions"
    headers = {"token": "recruit-test"}
    check = request(1, "check")
    before = actions.snapshot()
    for malformed in (
        {"action": "check"},
        dict(check, slot=0),
        dict(check, parent_id=2),
        dict(check, tags=[]),
        dict(check, rush=True),
    ):
        assert web.post(url, headers=headers, json=malformed).status_code == 400
    result = web.post(url, headers=headers, json=check)
    assert result.status_code == 200
    assert result.json["stock"] == before["stock"]
    assert result.json["slots"] == before["slots"]
    (entry,) = result.json["actions"]
    assert entry["action"] == "check" and entry["status"] == "queued"
    assert web.post(url, headers=headers, json=check).status_code == 409
    hire = request(1, "hire", tags=[])
    assert web.post(url, headers=headers, json=hire).status_code == 409
    recruitment._schedule_recruit.assert_called_once_with()
    other = web.post(url, headers=headers, json=request(2, "check"))
    assert other.status_code == 200
    remaining = web.delete(f"{url}/{entry['id']}", headers=headers).json["actions"]
    assert [a["slot"] for a in remaining] == [2]
    action_id = remaining[0]["id"]
    assert actions.claim(action_id)["slot"] == 2
    assert actions.claim(action_id) is None
    assert web.post(url, headers=headers, json=hire).status_code == 200
    assert web.post(url, headers=headers, json=check).status_code == 409


@pytest.mark.parametrize(
    "slot,tickets,readable",
    [
        (1, 3, True),
        (1, 0, True),
        (1, 3, False),
        (2, 3, True),
        (2, 3, False),
        (3, 3, True),
        (4, 3, True),
    ],
)
def test_check_only_reads_requested_slot(
    income_db, monkeypatch, caplog, slot, tickets, readable
):
    from arknights_mower.solvers import recruit

    caplog.set_level("INFO", logger=executor.logger.name)
    recorder = RecruitmentRecorder()
    solver = Mock()
    solver.scene.side_effect = lambda: (
        executor.Scene.RECRUIT_TAGS
        if solver.tap.called and not solver.back.called
        else executor.Scene.RECRUIT_MAIN
    )
    solver.wait_for_scene_stable.return_value = True
    solver._tag_observations = None
    solver._record.side_effect = lambda method, *args, **kwargs: getattr(
        recorder, method
    )(*args, **kwargs)
    slots = ["begin_recruit", "job_requirements", "recruit_done", "recruit_lock"]
    solver.find_scope = {"recruit/" + name: [(0, 0), (10, 10)] for name in slots}
    solver.segments = {i: [(i * 100, 100)] for i in range(1, 5)}
    solver.find.side_effect = lambda name, scope: (
        scope[0] if name == "recruit/" + slots[solver.recruit_index - 1] else None
    )
    solver.get_ticket_number.return_value = tickets
    solver.get_recruit_tag.return_value = (
        {
            t: (500 + i * 30, 520)
            for i, t in enumerate(["近战位", "远程位", "医疗干员", "输出", "生存"])
        }
        if readable
        else False
    )

    timer = Mock(return_value=3500 if readable else None)
    monkeypatch.setattr(recruit, "read_recruit_slot_remaining", timer)
    solver._observe_recruiting_slot.side_effect = lambda: (
        recruit.RecruitSolver._observe_recruiting_slot(solver)
    )
    before = actions.snapshot()["slots"]
    actions.submit(request(slot, "check"))
    assert executor.run_actions(solver) == {slot}
    after = actions.snapshot()
    assert not after["actions"]
    states = ["available", "recruiting", "completed", "locked"]
    for i, row in enumerate(after["slots"]):
        if i == slot - 1:
            assert row["state"] == states[i]
        else:
            assert row == before[i]
    if slot == 2:
        assert (after["slots"][1]["observed_finish_at"] is not None) == readable
        assert solver._observe_recruiting_slot.call_count == 1
        timer.assert_called_once_with(solver.recog._img, (200, 100))
    else:
        timer.assert_not_called()
    if slot == 1:
        assert bool(after["slots"][0]["tags"]) == bool(tickets and readable)
    assert bool(after["errors"]) == (not readable or not tickets)
    checks = [
        record
        for record in caplog.records
        if record.levelname == "INFO" and record.getMessage().startswith("手动检查")
    ]
    if readable and tickets:
        results = [
            "空闲，标签为近战位、远程位、医疗干员、输出、生存",
            "正在招募，剩余 0:58:20",
            "招募完成，等待收取",
            "未解锁",
        ]
        assert [record.getMessage() for record in checks] == [
            f"手动检查{slot}号公招位：{results[slot - 1]}"
        ]
        assert checks[0].log_group == "recruitment"
    else:
        assert not checks
    solver._observe_refresh_stock.assert_called_once()
    if slot == 1 and tickets:
        solver.tap.assert_called_once_with((100, 100))
        solver.back.assert_called_once()
    else:
        solver.tap.assert_not_called()
    solver._transition.assert_not_called()
    solver.recruit_result.assert_not_called()
    assert executor.run_actions(solver) == set()


def test_reserve_append_and_undo(web, data):
    url = "/recruitment/actions"
    headers = {"token": "recruit-test"}
    assert web.get(url, headers=headers).status_code == 200
    assert web.post(url, headers=headers, json={}).status_code == 400
    payload = request(1, "hire", tags=["近战位"])
    result = web.post(url, headers=headers, json=payload)
    assert result.status_code == 200
    recruitment._schedule_recruit.assert_called_once_with()
    assert result.json["stock"]["hire"]["count"] == 2
    action = result.json["actions"][0]["id"]
    assert web.post(url, headers=headers, json=payload).status_code == 409
    result = web.post(url, headers=headers, json=request(1, "rush", parent_id=action))
    assert result.json["stock"]["rush"]["count"] == 0
    assert result.json["stock"]["hire"]["count"] == 2
    delete = f"{url}/{action}"
    assert web.delete(delete, headers=headers).status_code == 409
    assert (
        web.delete(delete + "?rush=1", headers=headers).json["stock"]["rush"]["count"]
        == 1
    )
    assert web.delete(delete + "?rush=1", headers=headers).status_code == 409
    assert web.delete(delete, headers=headers).json["stock"]["hire"]["count"] == 3


def test_hire_preserves_calculator_duration_through_execution(web, data):
    data.observe_tags(
        1,
        {
            tag: (500 + i * 100, 540)
            for i, tag in enumerate(
                ["特种干员", "近战位", "治疗", "输出", "高级资深干员"]
            )
        },
    )
    headers = {"token": "recruit-test"}
    url = "/recruitment/actions"
    for tags, minutes in [
        (["特种干员"], 60),
        (["高级资深干员"], 230),
        ([], 230),
        (["特种干员"], True),
        (["输出"], 230),
    ]:
        assert (
            web.post(
                url,
                headers=headers,
                json=request(1, "hire", tags=tags, minutes=minutes),
            ).status_code
            == 400
        )
    response = web.post(
        url, headers=headers, json=request(1, "hire", tags=["特种干员"], minutes=230)
    )
    assert response.status_code == 200
    item = actions.claim(response.json["actions"][0]["id"])
    assert item["minutes"] == 230
    solver = Mock(recruit_index=1, ticket_number=3, tags={}, agent_choose={})
    solver.scene.return_value = executor.Scene.RECRUIT_TAGS

    def start():
        choice = solver.agent_choose[1]
        assert choice["minutes"] == 230 and choice["level"] == 1
        assert "THRM-EX" in {agent["name"] for agent in choice["result"]}
        choice["choosed"] = True
        item["attempted"] = True

    solver._transition.side_effect = start
    executor._hire(solver, item, {})
    solver._transition.assert_called_once()


def test_unbinding_does_not_reactivate_old_commands(data):
    from arknights_mower.tests.recruitment_manual_tests import bind_account
    from arknights_mower.utils import recruitment_manual as manual
    from arknights_mower.utils import recruitment_snapshot

    item = _pending_choice()
    manual.choose(item["id"], ["输出"])
    actions.submit(request(3, "collect"))
    (action_id,) = actions.waiting()
    bind_account()
    recruitment_snapshot.clear_account_binding()
    assert actions.claim(action_id) is None
    assert manual.get_queued_for_slot(1) is None
    assert actions.snapshot()["actions"] == []


@pytest.mark.parametrize("recognized", [True, False])
def test_unconfirmed_rush_dismisses_unknown_dialog_once(data, monkeypatch, recognized):
    actions.submit(request(2, "rush"))
    solver = Mock()
    solver.scene.side_effect = [
        executor.Scene.RECRUIT_MAIN,
        executor.Scene.UNKNOWN,
        executor.Scene.RECRUIT_MAIN,
    ]
    solver.segments = {2: [(970, 270)]}
    solver._observe_recruiting_slot.return_value = 60
    monkeypatch.setattr(
        executor, "_locate", lambda _, name: name == "recruit/job_requirements"
    )
    monkeypatch.setattr(executor, "rush_button", lambda *_: (5, 5))
    monkeypatch.setattr(
        executor, "confirm_rush", lambda *_: (6, 6) if recognized else None
    )
    if recognized:
        monkeypatch.setattr(
            actions,
            "check_running",
            Mock(side_effect=[None, None, None, actions.Conflict("操作已变化")]),
        )
    executor.run_actions(solver)
    solver.tap.assert_called_once_with((5, 5))
    solver.back.assert_called_once_with()
    assert actions.snapshot()["errors"]
    assert actions.snapshot()["stock"]["rush"]["count"] == 1


def test_claim_only_once_and_reconcile_partial_success(data):
    actions.submit(request(1, "hire", tags=[]))
    action_id = actions.waiting()[0]
    actions.submit(request(1, "rush", parent_id=action_id))
    item = actions.claim(action_id)
    assert item["rush"] and actions.claim(action_id) is None
    with pytest.raises(actions.Conflict):
        actions.cancel(action_id, True)
    actions.spent(item, "hire")
    assert actions.snapshot()["stock"]["hire"]["count"] == 2
    actions.finish(item, "加急失败")
    state = actions.snapshot()
    assert state["stock"]["rush"]["count"] == 1
    assert state["stock"]["hire"]["count"] == 2
    assert state["errors"][0]["error"] == "加急失败"
    with record._conn() as db:
        assert db.execute(
            "SELECT count FROM inventory WHERE item_name='招聘许可'"
        ).fetchone() == (3,)
        db.execute(
            "INSERT INTO workshop_inventory_updates VALUES('招聘许可',?)", (time() + 1,)
        )
        db.execute("UPDATE inventory SET count=2 WHERE item_name='招聘许可'")
        db.commit()
    assert actions.snapshot()["stock"]["hire"]["count"] == 2


def test_stale_and_unavailable(data):
    with pytest.raises(actions.Conflict):
        actions.submit(request(4, "refresh"))
    with pytest.raises(actions.Conflict):
        actions.submit(request(2, "collect"))
    with pytest.raises(ValueError):
        actions.submit(request(1, "hire", tags=["高级资深干员"]))
    actions.submit(request(1, "refresh"))
    data.observe_slot(1, "locked")
    assert actions.claim(actions.waiting()[0]) is None
    assert not actions.waiting()
    assert actions.snapshot()["errors"]


def test_automatic_hire_uses_only_confirmed_starts_and_does_not_charge_twice(data):
    data.request_start(1, ["输出"], 540, permit_count=3, automatic=True)
    assert actions.snapshot()["stock"]["hire"]["count"] == 3
    data.observe_slot(1, "recruiting")
    data.observe_slot(1, "recruiting")
    assert actions.snapshot()["stock"]["hire"]["count"] == 2
    with record._conn() as db:
        db.execute("UPDATE inventory SET count=2 WHERE item_name='招聘许可'")
        db.execute(
            "INSERT INTO workshop_inventory_updates VALUES('招聘许可',?)", (time() + 1,)
        )
        db.commit()
    assert actions.snapshot()["stock"]["hire"]["count"] == 2


@pytest.mark.parametrize("readable,remaining", [(True, 0), (False, 0), (False, None)])
def test_refresh_identifies_new_tags_once_and_only_after_confirmation(
    data, readable, remaining
):
    actions.submit(request(1, "refresh"))
    solver = Mock()
    solver._record = Mock(
        side_effect=lambda method, *args, **kwargs: getattr(data, method)(
            *args, **kwargs
        )
    )
    solver.scene.return_value = executor.Scene.RECRUIT_MAIN
    solver._tag_observations = None
    solver.find_scope = {"recruit/begin_recruit": [(25, 25), (40, 40)]}
    solver.segments = {1: [(25, 270)]}
    solver.get_ticket_number.return_value = 3

    def read_stock():
        assert solver.scene() == executor.Scene.RECRUIT_MAIN
        available = remaining if solver.back.called else 1
        if available is not None:
            refresh.save_refresh_observation(
                source="recruit",
                observed_at=time(),
                available=available,
                remaining_seconds=300,
            )
            return {"available": available}

    solver._observe_refresh_stock.side_effect = read_stock
    solver.tap.side_effect = lambda *_: setattr(
        solver.scene, "return_value", executor.Scene.RECRUIT_TAGS
    )
    solver.back.side_effect = lambda: setattr(
        solver.scene, "return_value", executor.Scene.RECRUIT_MAIN
    )
    before = actions.snapshot()["slots"][0]
    tags = {tag["tag"]: (tag["x"], tag["y"]) for tag in before["tags"]}
    after = {**tags}
    after["辅助干员"] = after.pop("输出")
    solver.get_recruit_tag.side_effect = [tags, after if readable else False]
    solver.wait_for_scene_stable.return_value = True
    assert executor.run_actions(solver) == {1}
    assert solver.tap.call_count == 3
    solver.back.assert_called_once_with()
    assert solver._observe_refresh_stock.call_count == 2
    snapshot = actions.snapshot()
    statistics = refresh.query_refresh_statistics()
    assert statistics["spent_count"] == 1
    for current in (snapshot["office"], statistics["latest"]):
        if remaining is None:
            assert current is None
        else:
            assert current["available"] == remaining
    latest = snapshot["slots"][0]
    assert latest["version"] != before["version"]
    if not readable:
        assert actions.snapshot()["errors"][0]["action"] == "refresh"
        assert latest["state"] == "available"
        assert latest["tag_group_id"] is None and latest["tags"] is None
        with pytest.raises(actions.Conflict):
            actions.submit(request(1, "hire", tags=["输出"]))
        with pytest.raises(actions.Conflict):
            actions.submit(request(1, "refresh"))
        actions.submit(request(1, "check"))
        assert actions.snapshot()["actions"][0]["action"] == "check"
        assert len(query_events(kind="refresh_confirmed")["events"]) == 1
        return
    assert not actions.snapshot()["errors"]
    assert latest["tag_group_id"] != before["tag_group_id"]
    assert {t["tag"] for t in latest["tags"]} == set(after)
    assert actions.snapshot()["stock"]["hire"]["count"] == 3


@pytest.fixture
def collection_solver(data):
    def collect():
        data.observe_result(1, "char_122_beagle", "米格鲁", 3, 0.87)

    solver = Mock()
    solver.recruit_result.side_effect = collect
    solver._record.side_effect = lambda method, *a, **kw: getattr(data, method)(
        *a, **kw
    )
    solver._tag_observations = None
    solver.agent_choose = {}
    solver.tags = {}
    solver.segments = {1: [(25, 270)]}
    solver.find_scope = {
        "recruit/" + name: [(10, 10), (40, 40)]
        for name in (
            "begin_recruit",
            "job_requirements",
            "recruit_done",
            "recruit_lock",
        )
    }
    solver.get_ticket_number.return_value = 3
    solver.wait_for_scene_stable.return_value = True
    return solver


def test_hire_and_rush_reads_next_tags_without_starting_again(
    data, collection_solver, monkeypatch
):
    before = actions.snapshot()["slots"][0]
    tags = {tag["tag"]: (tag["x"], tag["y"]) for tag in before["tags"]}
    after = {**tags}
    after["辅助干员"] = after.pop("输出")
    actions.submit(request(1, "hire", tags=[]))
    actions.submit(request(1, "rush", parent_id=actions.waiting()[0]))
    solver = collection_solver
    solver.get_recruit_tag.side_effect = [tags, after]
    main = executor.Scene.RECRUIT_MAIN
    solver.scene.side_effect = [
        main,
        executor.Scene.RECRUIT_TAGS,
        main,
        executor.Scene.RECRUIT_AGENT,
        main,
    ]
    solver.find.side_effect = [(1, 1), None, (2, 2), (3, 3), (4, 4)]
    monkeypatch.setattr(executor, "rush_button", lambda *_: (5, 5))
    monkeypatch.setattr(executor, "confirm_rush", lambda *_: (6, 6))

    def start():
        data.request_start(1, [], 540, 3)
        data.observe_slot(1, "recruiting", remaining_seconds=32399)
        solver.agent_choose[1]["choosed"] = True
        solver.agent_choose[1]["action"]["attempted"] = True

    solver._transition.side_effect = start
    assert executor.run_actions(solver) == {1}
    state = actions.snapshot()
    assert not state["errors"]
    slot = state["slots"][0]
    assert slot["last_result"]["name"] == "米格鲁"
    assert slot["state"] == "available"
    assert {t["tag"] for t in slot["tags"] or []} == set(after)
    assert slot["tag_group_id"] != before["tag_group_id"]
    solver._transition.assert_called_once()
    solver.back.assert_called_once()
    assert state["stock"]["hire"]["count"] == 2
    assert state["stock"]["rush"]["count"] == 0
    events = query_events(slot=1)["events"]
    kinds = [event["kind"] for event in events]
    assert kinds.count("rush_confirmed") == 1
    start = kinds.index("start_confirmed")
    rush = kinds.index("rush_confirmed")
    assert start < rush < kinds.index("collection_requested")
    assert events[rush]["recruitment_id"] == events[start]["recruitment_id"]
    assert events[rush]["link_status"] == "same_run"


def test_already_finished_slot_skips_rush_record(collection_solver, monkeypatch):
    collect = Mock()
    monkeypatch.setattr(executor, "_collect", collect)
    monkeypatch.setattr(executor, "_locate", lambda *_: (10, 10))
    executor._rush(collection_solver, {"slot": 1})
    collect.assert_called_once()
    assert not query_events(kind="rush_confirmed")["events"]


def test_unreadable_next_tags_do_not_repeat_collection_or_reuse_tags(
    data, collection_solver
):
    data.observe_slot(1, "completed")
    actions.submit(request(1, "collect"))
    solver = collection_solver
    main = executor.Scene.RECRUIT_MAIN
    solver.scene.side_effect = [main, executor.Scene.RECRUIT_AGENT, main]
    solver.find.side_effect = [(1, 1), (2, 2)]
    solver.get_recruit_tag.return_value = False
    assert executor.run_actions(solver) == {1}
    assert executor.run_actions(solver) == set()
    solver.get_recruit_tag.assert_called_once()
    solver.back.assert_called_once()
    solver._transition.assert_not_called()
    state = actions.snapshot()
    assert not state["errors"]
    assert state["slots"][0]["tags"] is None
    assert state["slots"][0]["last_result"]["name"] == "米格鲁"
    assert state["stock"]["hire"]["count"] == 3
    assert state["stock"]["rush"]["count"] == 1


def test_refresh_never_confirms_changed_tags(data):
    actions.submit(request(1, "refresh"))
    solver = Mock()
    solver.scene.return_value = executor.Scene.RECRUIT_MAIN
    solver._observe_refresh_stock.return_value = {"available": 1}
    solver.find_scope = {"recruit/begin_recruit": [(10, 10), (30, 30)]}
    solver.segments = {1: [(25, 270)]}
    solver.get_recruit_tag.return_value = {
        x: (550, 560) for x in ("高级资深干员", "输出", "近战位", "防护", "治疗")
    }
    executor.run_actions(solver)
    assert "标签已变化" in actions.snapshot()["errors"][0]["error"]
    solver.tap.assert_called_once()


def _pending_choice():
    from arknights_mower.utils import recruitment_manual as manual

    slot = actions.snapshot()["slots"][0]
    tags = [t["tag"] for t in slot["tags"]]
    item, _ = manual.save_pending(
        1,
        slot["tag_group_id"],
        "manual_rare_tag",
        tags,
        [
            {
                "tags": ["输出"],
                "stars": 3,
                "candidates": [
                    {"name": "翎羽", "char_id": "char_192_falco", "stars": 3}
                ],
            }
        ],
    )
    return item


@pytest.mark.parametrize(
    "observed,keep",
    [
        ("unchanged", True),
        ("unreadable", True),
        ("changed", False),
        ("recruit_done", False),
        ("recruit_lock", False),
        ("job_requirements", False),
    ],
)
def test_check_reconciles_unsubmitted_manual_choice(data, monkeypatch, observed, keep):
    from arknights_mower.utils import recruitment_manual as manual

    item = _pending_choice()
    before = actions.snapshot()
    actions.submit(request(1, "check"))
    with pytest.raises(manual.ManualSelectionConflict):
        manual.choose(item["id"], ["输出"])
    solver = Mock()
    solver.scene.return_value = executor.Scene.RECRUIT_MAIN
    solver._observe_recruiting_slot.return_value = 13726
    solver.get_ticket_number.return_value = 3
    solver._tag_observations = None
    solver._record.side_effect = lambda method, *args, **kwargs: getattr(data, method)(
        *args, **kwargs
    )
    tags = list(reversed(item["tags"]))
    if observed == "changed":
        tags[0] = "生存"
    solver.get_recruit_tag.return_value = (
        {}
        if observed == "unreadable"
        else {t: (500 + i * 30, 520) for i, t in enumerate(tags)}
    )
    state = (
        "begin_recruit"
        if observed in ("unchanged", "changed", "unreadable")
        else observed
    )
    monkeypatch.setattr(executor, "_locate", lambda _, name: name == "recruit/" + state)
    assert executor.run_actions(solver) == {1}
    after = actions.snapshot()
    assert after["manual"] == ([item] if keep else [])
    assert after["stock"] == before["stock"]
    assert bool(after["errors"]) == (observed == "unreadable")
    solver._apply_manual_choice.assert_not_called()
    solver.recruit_result.assert_not_called()


def test_manual_rush_undo_only_returns_expedited_permit(data):
    from arknights_mower.utils import recruitment_manual as manual

    item = _pending_choice()
    manual.choose(item["id"], ["输出"])
    with pytest.raises(actions.Conflict):
        actions.submit(request(1, "check"))
    actions.submit(request(1, "rush", manual_id=item["id"]))
    state = actions.snapshot()
    assert state["stock"]["hire"]["count"] == 2
    assert state["stock"]["rush"]["count"] == 0
    with pytest.raises(manual.ManualSelectionConflict):
        manual.cancel(item["id"])
    actions.cancel(state["actions"][0]["id"], False)
    assert actions.snapshot()["stock"]["rush"]["count"] == 1
    assert actions.snapshot()["stock"]["hire"]["count"] == 2
    manual.mark_applied(item["id"])
    assert actions.snapshot()["stock"]["hire"]["count"] == 2


def test_binding_change_cannot_use_queued_action(data):
    actions.submit(request(2, "rush"))
    action_id = actions.waiting()[0]
    with record._conn() as db:
        db.execute(
            "INSERT INTO recruitment_account_binding VALUES(1,'u','1',?, 'new')",
            (time(),),
        )
        db.commit()
    assert actions.claim(action_id) is None
    assert actions.snapshot()["actions"] == []
    assert actions.snapshot()["stock"]["rush"]["count"] == 1


def test_restart_retains_queue_without_replaying_running_action(data):
    actions.submit(request(2, "rush"))
    actions.claim(actions.waiting()[0])
    actions.submit(request(3, "collect"))
    scheduler = SimpleNamespace(tasks=[])
    actions.restore_pending(scheduler)
    actions.restore_pending(scheduler)
    assert len(scheduler.tasks) == 1
    assert scheduler.tasks[0].meta_data == "recruit_actions"
    assert [a["slot"] for a in actions.snapshot()["actions"]] == [3]


def test_queued_collection_does_not_follow_a_new_recruitment(data):
    data.observe_slot(1, "completed")
    actions.submit(request(1, "collect"))
    (action_id,) = actions.waiting()
    data.observe_slot(1, "recruiting", remaining_seconds=5400)
    solver = Mock()
    assert executor.run_actions(solver) == set()
    assert not solver.mock_calls
    state = actions.snapshot()
    assert state["slots"][0]["state"] == "recruiting"
    assert not state["errors"] and not state["actions"]
    with record._conn() as db:
        assert (
            db.execute(
                "SELECT status FROM recruitment_action WHERE id=?", (action_id,)
            ).fetchone()[0]
            == "skipped"
        )


def test_collection_requires_a_saved_observation_to_clear_the_old_slot(
    data, collection_solver
):
    data.observe_slot(1, "completed")
    actions.submit(request(1, "collect"))
    solver = collection_solver
    solver.scene.return_value = executor.Scene.RECRUIT_MAIN
    solver.find.side_effect = lambda name, scope: (
        scope[0] if name == "recruit/job_requirements" else None
    )
    solver._observe_recruiting_slot.return_value = 600
    assert executor.run_actions(solver) == {1}
    solver.tap.assert_not_called()
    assert actions.snapshot()["errors"][0]["error"] == "未能保存公招位状态"


def test_collection_confirms_button_on_fresh_frame_once(data, collection_solver):
    data.observe_slot(1, "completed")
    actions.submit(request(1, "collect"))
    solver = collection_solver
    main = executor.Scene.RECRUIT_MAIN
    solver.scene.side_effect = [main, main, executor.Scene.RECRUIT_AGENT, main]
    solver.find.side_effect = [None, None, None, (100, 200), (110, 210)]
    solver.get_ticket_number.return_value = 0
    assert executor.run_actions(solver) == {1}
    solver.recog.update.assert_called_once()
    solver.tap.assert_called_once_with((100, 200))
    solver.recruit_result.assert_called_once()
    state = actions.snapshot()
    assert not state["errors"]
    assert state["slots"][0]["state"] == "available"
    assert state["slots"][0]["last_result"]["name"] == "米格鲁"


@pytest.mark.parametrize("remaining", [7350, None])
def test_collection_rechecks_running_slot_without_claiming_a_result(
    data, collection_solver, monkeypatch, remaining
):
    from arknights_mower.solvers import recruit

    data.observe_slot(1, "completed")
    before = actions.snapshot()
    actions.submit(request(1, "collect"))
    solver = collection_solver
    solver.scene.return_value = executor.Scene.RECRUIT_MAIN
    solver.find.side_effect = lambda name, scope: (
        scope[0] if name == "recruit/job_requirements" else None
    )
    monkeypatch.setattr(recruit, "read_recruit_slot_remaining", lambda *_: remaining)
    solver._observe_recruiting_slot.side_effect = lambda: (
        recruit.RecruitSolver._observe_recruiting_slot(solver)
    )
    assert executor.run_actions(solver) == {1}
    after = actions.snapshot()
    slot = after["slots"][0]
    assert slot["state"] == "recruiting"
    assert slot["last_result"] is None
    assert slot["selected_tags"] is None
    assert slot["version"] != before["slots"][0]["version"]
    if remaining:
        assert slot["observed_finish_at"] - slot["countdown_observed_at"] == remaining
        assert not after["errors"]
    else:
        assert slot["observed_finish_at"] is None
        assert after["errors"][0]["slot"] == 1
    assert after["slots"][1:] == before["slots"][1:]
    assert after["stock"] == before["stock"]
    assert not after["actions"]
    solver.tap.assert_not_called()
    solver.recruit_result.assert_not_called()


@pytest.mark.parametrize("state", ["available", "locked"])
def test_collection_rechecks_changed_slot_without_spending(
    data, collection_solver, state
):
    data.observe_slot(1, "completed")
    before = actions.snapshot()
    actions.submit(request(1, "collect"))
    solver = collection_solver
    solver.scene.return_value = executor.Scene.RECRUIT_MAIN
    marker = "recruit/begin_recruit" if state == "available" else "recruit/recruit_lock"
    solver.find.side_effect = lambda name, scope: scope[0] if name == marker else None
    tags = {
        name: (550 + i * 80, 520)
        for i, name in enumerate(["快速复活", "医疗干员", "重装干员", "输出", "近战位"])
    }
    solver.get_recruit_tag.return_value = tags
    assert executor.run_actions(solver) == {1}
    after = actions.snapshot()
    assert after["slots"][0]["state"] == state
    assert after["slots"][0]["last_result"] is None
    assert after["stock"] == before["stock"]
    assert not after["errors"]
    assert not after["actions"]
    if state == "available":
        solver.tap.assert_called_once()
        solver.back.assert_called_once()
        assert {t["tag"] for t in after["slots"][0]["tags"]} == set(tags)
    else:
        solver.tap.assert_not_called()
    solver.recruit_result.assert_not_called()
    solver._transition.assert_not_called()


def test_estimated_collection_requires_visible_button(data):
    RecruitmentRecorder(clock=lambda: time() - 100).observe_slot(
        2, "recruiting", remaining_seconds=10
    )
    actions.submit(request(2, "collect"))
    solver = Mock()
    solver.scene.return_value = executor.Scene.RECRUIT_MAIN
    solver.find.return_value = None
    solver.find_scope = {
        "recruit/recruit_done": [(10, 10)],
        "recruit/job_requirements": [(1, 1)],
        "recruit/recruit_lock": [(1, 1)],
        "recruit/begin_recruit": [(1, 1)],
    }
    solver.segments = {2: [(970, 270)]}
    assert executor.run_actions(solver) == {2}
    solver.tap.assert_not_called()
    assert actions.snapshot()["errors"][0]["slot"] == 2
    assert actions.snapshot()["errors"][0]["action"] == "collect"
    assert actions.snapshot()["errors"][0]["error"] == "未能识别公招位状态"
