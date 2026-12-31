"""Offline storage for user-selected rare recruitment tags."""

import sqlite3
from unittest.mock import Mock, patch

import pytest

from arknights_mower.solvers import record
from arknights_mower.utils import recruitment_manual as manual
from arknights_mower.utils import recruitment_snapshot as snapshots

TAGS = ["高级资深干员", "资深干员", "近战位", "输出", "生存"]


def combination(tags=("高级资深干员", "输出"), stars=6, candidates=None):
    if candidates is None:
        candidates = [{"char_id": "char_103_angel", "name": "能天使", "stars": stars}]
    return {"tags": list(tags), "stars": stars, "candidates": candidates}


def combos():
    return [
        combination(),
        combination(("高级资深干员",), 6),
        combination(("资深干员",), 5),
        combination(("近战位",), 4),
        combination(("输出",), 4),
    ]


def save_pending(slot=1, group="a" * 32, reason="manual_rare_tag", clock=lambda: 1000):
    return manual.save_pending(
        slot,
        group,
        reason,
        TAGS,
        combos(),
        recommended=combination(),
        expected_star=6,
        clock=clock,
    )


def save_potential(uid="account-a", channel="1", observed_at=500):
    with patch.object(snapshots, "time", lambda: observed_at):
        return snapshots.save_potential_snapshot(
            {
                "code": 0,
                "timestamp": observed_at,
                "data": {"characters": [{"id": "char_121_lava", "potentialRank": 0}]},
            },
            binding={"uid": uid, "channelMasterId": channel},
            observed_at=observed_at,
        )


def bind_account(uid="account-a", channel="1", bound_at=700):
    save_potential(uid, channel)
    return snapshots.set_account_binding(uid, channel, bound_at=bound_at)


def raw_rows():
    with record._conn() as connection:
        return connection.execute(
            "SELECT slot,status,status_detail,selected_tags_json,duration_minutes,"
            "expected_star,account_uid,server,account_binding_id,created_at,"
            "updated_at,applied_at FROM recruitment_manual_selection ORDER BY id"
        ).fetchall()


def test_save_pending_stores_public_item_and_binding(income_db):
    bind_account()
    item, created = save_pending()

    assert created is True
    assert set(item) == {
        "id",
        "slot",
        "status",
        "reason",
        "tag_group_id",
        "tags",
        "observed_at",
        "expected_star",
        "selected_tags",
        "duration_minutes",
        "combinations",
        "recommended",
        "status_detail",
        "created_at",
        "updated_at",
    }
    assert item["id"] > 0
    assert item["slot"] == 1
    assert item["status"] == "awaiting_choice"
    assert item["reason"] == "manual_rare_tag"
    assert item["tag_group_id"] == "a" * 32
    assert item["tags"] == TAGS
    assert item["observed_at"] == item["created_at"] == 1000
    assert item["expected_star"] == 6
    assert item["selected_tags"] is None
    assert item["duration_minutes"] is None
    assert item["combinations"] == combos()
    assert item["recommended"] == combination()
    assert item["status_detail"] is None
    assert manual.list_active() == [item]
    row = raw_rows()[0]
    assert row[6:9] == ("account-a", "1", snapshots.get_account_binding()["binding_id"])


def test_pending_dedupes_by_slot_and_tag_group(income_db):
    first, first_created = save_pending(clock=lambda: 1000)
    second, second_created = save_pending(clock=lambda: 1200)

    assert first_created is True
    assert second_created is False
    assert second["id"] == first["id"]
    assert second["status"] == "awaiting_choice"
    assert len(raw_rows()) == 1


def test_new_tag_group_replaces_other_active_rows_for_same_slot(income_db):
    first, _ = save_pending(group="a" * 32, clock=lambda: 1000)
    second, created = save_pending(group="b" * 32, clock=lambda: 1100)

    assert created is True
    assert second["id"] != first["id"]
    assert second["status"] == "awaiting_choice"
    assert second["status_detail"] is None
    assert [row[0:3] for row in raw_rows()] == [
        (1, "stale", "tag_group_replaced"),
        (1, "awaiting_choice", None),
    ]
    assert manual.list_active() == [second]
    with pytest.raises(manual.ManualSelectionConflict):
        manual.choose(first["id"], ["输出"])


def test_new_tag_group_replaces_queued_selection(income_db):
    first, _ = save_pending(group="a" * 32, clock=lambda: 1000)
    manual.choose(first["id"], ["输出"], clock=lambda: 1050)
    second, created = save_pending(group="b" * 32, clock=lambda: 1100)

    assert created is True
    assert [row[0:3] for row in raw_rows()] == [
        (1, "stale", "tag_group_replaced"),
        (1, "awaiting_choice", None),
    ]
    assert manual.get_queued_for_slot(1) is None
    assert [item["id"] for item in manual.list_active()] == [second["id"]]


def test_new_tag_group_only_replaces_rows_of_the_same_slot(income_db):
    first, _ = save_pending(slot=1, group="a" * 32, clock=lambda: 1000)
    other, _ = save_pending(slot=2, group="b" * 32, clock=lambda: 1050)
    third, created = save_pending(slot=1, group="c" * 32, clock=lambda: 1100)

    assert created is True
    assert [row[1] for row in raw_rows()] == [
        "stale",
        "awaiting_choice",
        "awaiting_choice",
    ]
    assert [item["id"] for item in manual.list_active()] == [third["id"], other["id"]]
    assert first["id"] != third["id"]


def test_failed_new_pending_does_not_replace_active_rows(income_db):
    first, _ = save_pending(group="a" * 32, clock=lambda: 1000)

    with pytest.raises(ValueError):
        manual.save_pending(
            1,
            "b" * 32,
            "manual_rare_tag",
            TAGS,
            [combination(("其他",), 6)],
            expected_star=6,
            clock=lambda: 1100,
        )

    assert raw_rows()[0][1:3] == ("awaiting_choice", None)
    assert manual.list_active() == [first]


def test_pending_dedupe_is_scoped_to_account_binding(income_db):
    unbound, unbound_created = save_pending(clock=lambda: 1000)
    assert unbound_created is True

    bind_account()
    bound, bound_created = save_pending(clock=lambda: 1100)

    assert bound_created is True
    assert bound["id"] != unbound["id"]
    assert [item["id"] for item in manual.list_active()] == [bound["id"]]

    repeated, repeated_created = save_pending(clock=lambda: 1200)
    assert repeated_created is False
    assert repeated["id"] == bound["id"]

    # 未绑定的旧行属于其他绑定，不能被当前绑定的新行替换。
    with record._conn() as connection:
        unbound_status = connection.execute(
            "SELECT status FROM recruitment_manual_selection WHERE id = ?",
            (unbound["id"],),
        ).fetchone()[0]
    assert unbound_status == "awaiting_choice"


def test_new_tag_group_does_not_replace_other_account_rows(income_db):
    unbound, _ = save_pending(slot=1, group="a" * 32, clock=lambda: 1000)
    bind_account()
    bound, created = save_pending(slot=1, group="b" * 32, clock=lambda: 1100)

    assert created is True
    assert [item["id"] for item in manual.list_active()] == [bound["id"]]
    with record._conn() as connection:
        unbound_status = connection.execute(
            "SELECT status FROM recruitment_manual_selection WHERE id = ?",
            (unbound["id"],),
        ).fetchone()[0]
    assert unbound_status == "awaiting_choice"


def test_active_list_only_returns_current_account_binding(income_db):
    unbound, _ = save_pending(clock=lambda: 1000)
    assert [item["id"] for item in manual.list_active()] == [unbound["id"]]

    binding = bind_account()
    assert manual.list_active() == []
    bound, _ = save_pending(group="b" * 32, clock=lambda: 1100)
    assert [item["id"] for item in manual.list_active()] == [bound["id"]]

    snapshots.clear_account_binding()
    assert [item["id"] for item in manual.list_active()] == [unbound["id"]]

    bind_account("account-b", "1", bound_at=1300)
    assert manual.list_active() == []
    assert binding["binding_id"]


def test_user_actions_reject_other_account_rows(income_db):
    unbound, _ = save_pending(clock=lambda: 1000)
    bind_account()

    with pytest.raises(manual.ManualSelectionNotFound):
        manual.choose(unbound["id"], ["输出"])
    with pytest.raises(manual.ManualSelectionNotFound):
        manual.cancel(unbound["id"])


def test_choose_queues_selection_with_duration_and_expected_star(income_db):
    item, _ = save_pending()
    chosen = manual.choose(item["id"], ["高级资深干员", "输出"], clock=lambda: 1200)

    assert chosen["status"] == "queued"
    assert chosen["selected_tags"] == ["高级资深干员", "输出"]
    assert chosen["duration_minutes"] == 540
    assert chosen["expected_star"] == 6
    assert chosen["status_detail"] is None
    assert chosen["updated_at"] == 1200
    row = raw_rows()[0]
    assert row[1:6] == ("queued", None, '["高级资深干员", "输出"]', 540, 6)


def test_choose_uses_highest_calculable_subset_for_dual_rare_tags(income_db):
    item, _ = save_pending()
    chosen = manual.choose(item["id"], ["高级资深干员", "资深干员"], clock=lambda: 1200)

    assert chosen["status"] == "queued"
    assert chosen["selected_tags"] == ["高级资深干员", "资深干员"]
    assert chosen["expected_star"] == 6
    assert chosen["duration_minutes"] == 540


def test_choose_high_star_subset_wins_over_robot_duration(income_db):
    tags = ["高级资深干员", "资深干员", "支援机械", "输出", "生存"]
    robot = combination(
        ("支援机械",), 1, [{"char_id": "char_123", "name": "小车", "stars": 1}]
    )
    senior = combination(("高级资深干员",), 6)
    item, _ = manual.save_pending(
        1,
        "d" * 32,
        "manual_rare_tag",
        tags,
        [senior, robot],
        recommended=senior,
        expected_star=6,
    )
    chosen = manual.choose(item["id"], ["高级资深干员", "支援机械"], clock=lambda: 1200)

    assert chosen["selected_tags"] == ["高级资深干员", "支援机械"]
    assert chosen["expected_star"] == 6
    assert chosen["duration_minutes"] == 540
    assert raw_rows()[0][4] == 540


def test_choose_prefers_exact_combination_over_higher_subset(income_db):
    exact = combination(("近战位", "输出"), 3)
    subset = combination(("近战位",), 6)
    item, _ = manual.save_pending(
        1,
        "e" * 32,
        "manual_rare_tag",
        TAGS,
        [subset, exact],
        recommended=exact,
        expected_star=6,
    )
    chosen = manual.choose(item["id"], ["近战位", "输出"], clock=lambda: 1200)

    assert chosen["expected_star"] == 3
    assert chosen["duration_minutes"] == 540


def test_one_star_combination_uses_short_duration(income_db):
    item, _ = manual.save_pending(
        2,
        "c" * 32,
        "manual_rare_tag",
        TAGS,
        [
            combination(
                ("生存",), 1, [{"char_id": "char_123", "name": "小车", "stars": 1}]
            )
        ],
        recommended=combination(("生存",), 1),
        expected_star=1,
    )
    chosen = manual.choose(item["id"], ["生存"])

    assert chosen["status"] == "queued"
    assert chosen["duration_minutes"] == 230
    assert chosen["expected_star"] == 1


def test_repeated_choose_keeps_selection_and_changed_selection_updates(income_db):
    item, _ = save_pending()
    manual.choose(item["id"], ["高级资深干员", "输出"], clock=lambda: 1200)
    again = manual.choose(item["id"], ["输出", "高级资深干员"], clock=lambda: 1300)

    assert again["status"] == "queued"
    assert set(again["selected_tags"]) == {"高级资深干员", "输出"}
    assert again["updated_at"] == 1300
    changed = manual.choose(item["id"], ["资深干员"], clock=lambda: 1400)
    assert changed["updated_at"] == 1400
    assert changed["selected_tags"] == ["资深干员"]
    assert changed["expected_star"] == 5
    assert changed["duration_minutes"] == 540


@pytest.mark.parametrize(
    "tags",
    [
        [],
        ["输出", "输出"],
        ["不存在的tag"],
        ["生存"],
    ],
)
def test_choose_rejects_invalid_or_incomplete_selection(income_db, tags):
    item, _ = save_pending()
    with pytest.raises(ValueError):
        manual.choose(item["id"], tags)
    assert manual.list_active()[0]["status"] == "awaiting_choice"


def test_choose_rejects_unknown_and_finished_rows(income_db):
    item, _ = save_pending()
    manual.cancel(item["id"])

    with pytest.raises(manual.ManualSelectionNotFound):
        manual.choose(999, ["输出"])
    with pytest.raises(manual.ManualSelectionConflict):
        manual.choose(item["id"], ["输出"])


def test_cancel_only_accepts_active_rows(income_db):
    item, _ = save_pending()
    cancelled = manual.cancel(item["id"], clock=lambda: 1200)

    assert cancelled["status"] == "cancelled"
    assert cancelled["updated_at"] == 1200
    assert manual.list_active() == []
    with pytest.raises(manual.ManualSelectionConflict):
        manual.cancel(item["id"])
    with pytest.raises(manual.ManualSelectionNotFound):
        manual.cancel(999)


def test_mark_applied_and_stale_use_status_compare_and_set(income_db):
    item, _ = save_pending()
    manual.choose(item["id"], ["输出"], clock=lambda: 1200)

    applied = manual.mark_applied(item["id"], clock=lambda: 1300)
    assert applied["status"] == "applied"
    assert applied["status_detail"] is None
    assert raw_rows()[0][-1] == 1300

    repeated = manual.mark_applied(item["id"], clock=lambda: 1350)
    assert repeated["status"] == "applied"
    assert repeated["updated_at"] == 1300
    assert raw_rows()[0][-1] == 1300

    after_stale = manual.mark_stale(
        item["id"], "slot_state_changed", clock=lambda: 1400
    )
    assert after_stale["status"] == "applied"
    assert after_stale["updated_at"] == 1300

    second, _ = save_pending(slot=2, group="b" * 32)
    stale = manual.mark_stale(second["id"], "tag_group_changed")
    assert stale["status"] == "stale"
    assert stale["status_detail"] == "tag_group_changed"
    assert manual.list_active() == []


def test_set_status_detail_keeps_status_and_is_validated(income_db):
    item, _ = save_pending()
    manual.choose(item["id"], ["输出"])
    updated = manual.set_status_detail(item["id"], "no_permit", clock=lambda: 1400)

    assert updated["status"] == "queued"
    assert updated["status_detail"] == "no_permit"
    assert manual.get_queued_for_slot(1)["status_detail"] == "no_permit"

    with pytest.raises(ValueError):
        manual.set_status_detail(item["id"], "")
    with pytest.raises(manual.ManualSelectionNotFound):
        manual.set_status_detail(999, "no_permit")


def test_repeated_choose_clears_no_permit_detail(income_db):
    item, _ = save_pending()
    manual.choose(item["id"], ["输出"], clock=lambda: 1200)
    manual.set_status_detail(item["id"], "no_permit", clock=lambda: 1300)

    again = manual.choose(item["id"], ["输出"], clock=lambda: 1400)

    assert again["status"] == "queued"
    assert again["status_detail"] is None
    assert again["updated_at"] == 1400


def test_queued_lookup_is_scoped_to_binding_and_slot(income_db):
    first, _ = save_pending(slot=1, group="a" * 32, clock=lambda: 1000)
    manual.choose(first["id"], ["输出"], clock=lambda: 1100)
    waiting, _ = save_pending(slot=2, group="b" * 32, clock=lambda: 1200)

    assert manual.get_queued_for_slot(1)["id"] == first["id"]
    assert manual.get_queued_for_slot(2) is None
    assert manual.get_queued_for_slots() == {1: manual.get_queued_for_slot(1)}

    bind_account()
    assert manual.get_queued_for_slots() == {}
    assert waiting["status"] == "awaiting_choice"


def test_queued_lookup_returns_only_the_replaced_slot_selection(income_db):
    older, _ = save_pending(group="a" * 32, clock=lambda: 1000)
    manual.choose(older["id"], ["输出"], clock=lambda: 1100)
    newer, _ = save_pending(group="b" * 32, clock=lambda: 1200)
    manual.choose(newer["id"], ["近战位"], clock=lambda: 1300)

    queued = manual.get_queued_for_slots()

    assert [row[1:3] for row in raw_rows()] == [
        ("stale", "tag_group_replaced"),
        ("queued", None),
    ]
    assert list(queued) == [1]
    assert queued[1]["id"] == newer["id"]


def test_active_list_keeps_newest_row_per_slot_and_excludes_finished_rows(income_db):
    saved = [
        save_pending(
            slot=(index % 4) + 1,
            group=f"{index:032x}",
            clock=lambda index=index: 1000 + index,
        )[0]
        for index in range(8)
    ]
    # 4 号位最新一条被取消后，该位没有可执行记录。
    manual.cancel(saved[-1]["id"])

    active = manual.list_active()

    assert [item["slot"] for item in active] == [3, 2, 1]
    assert [item["id"] for item in active] == [
        saved[6]["id"],
        saved[5]["id"],
        saved[4]["id"],
    ]
    assert all(item["status"] == "awaiting_choice" for item in active)


def test_active_list_returns_at_most_twenty_rows(income_db):
    # 接口上限与同位移除不变量相互独立，直接构造超出上限的存储状态验证查询边界。
    with record._conn() as connection:
        for index in range(23):
            connection.execute(
                "INSERT INTO recruitment_manual_selection "
                "(slot,tag_group_id,reason,expected_star,tags_json,"
                "combinations_json,recommended_json,selected_tags_json,"
                "duration_minutes,status,status_detail,account_uid,server,"
                "account_binding_id,created_at,updated_at,applied_at) "
                "VALUES (?,?,?,?,?,?,NULL,NULL,NULL,?,NULL,NULL,NULL,NULL,?,?,NULL)",
                (
                    (index % 4) + 1,
                    f"{index:032x}",
                    "manual_rare_tag",
                    6,
                    '["输出"]',
                    "[]",
                    "awaiting_choice",
                    1000 + index,
                    1000 + index,
                ),
            )
        connection.commit()

    active = manual.list_active()

    assert len(active) == 20
    assert [item["created_at"] for item in active] == list(range(1022, 1002, -1))


@pytest.mark.parametrize(
    "arguments",
    [
        {"slot": 0},
        {"slot": 5},
        {"slot": "1"},
        {"group": ""},
        {"group": "bad group"},
        {"group": "x" * 65},
        {"reason": "unknown"},
        {"tags": []},
        {"tags": TAGS + ["额外"]},
        {"tags": ["输出", "输出"]},
        {"tags": "输出"},
        {"combinations": []},
        {"combinations": [combination()] * 26},
        {"combinations": [{"tags": ["输出"], "stars": 9, "candidates": []}]},
        {"combinations": [{"tags": ["其他"], "stars": 6, "candidates": []}]},
        {"combinations": [{"tags": ["输出"], "stars": 6, "candidates": [{}] * 25}]},
        {"expected_star": 7},
        {"recommended": {"tags": ["其他"], "stars": 6, "candidates": []}},
    ],
)
def test_save_pending_rejects_invalid_input(income_db, arguments):
    values = {
        "slot": 1,
        "group": "a" * 32,
        "reason": "manual_rare_tag",
        "tags": TAGS,
        "combinations": [combination()],
        "expected_star": 6,
        "recommended": combination(),
    }
    values.update(arguments)

    with pytest.raises(ValueError):
        manual.save_pending(
            values["slot"],
            values["group"],
            values["reason"],
            values["tags"],
            values["combinations"],
            recommended=values["recommended"],
            expected_star=values["expected_star"],
        )
    assert raw_rows() == []


def test_storage_failure_propagates_for_route_mapping(income_db, monkeypatch):
    monkeypatch.setattr(
        record, "_conn", Mock(side_effect=sqlite3.OperationalError("x"))
    )

    with pytest.raises(sqlite3.OperationalError):
        manual.list_active()
