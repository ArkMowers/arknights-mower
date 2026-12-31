"""Account-specific potential observations and explicit future recruitment binding."""

import copy
from unittest.mock import Mock, patch

import pytest

from arknights_mower.solvers import record
from arknights_mower.utils import recruitment_snapshot as snapshots

pytestmark = pytest.mark.usefixtures("income_db")


def payload(*, uid="saved-account", channel="1", timestamp=100):
    return {
        "code": 0,
        "timestamp": timestamp,
        "_mower_player": {"uid": uid, "channelMasterId": channel},
        "data": {
            "characters": [
                {"id": "char_robot_a", "potentialRank": 0},
                {"id": "char_robot_b", "potentialRank": 5},
                {"id": "char_unknown_rank"},
            ],
            "items": [{"id": "token_a", "count": "2"}, {"id": "token_b", "count": 0}],
        },
    }


def save(value, observed_at=110, *, recorded_at=None):
    with patch.object(
        snapshots,
        "time",
        return_value=observed_at + 0.5 if recorded_at is None else recorded_at,
    ):
        return snapshots.save_potential_snapshot(value, observed_at=observed_at)


def test_snapshot_retains_raw_rank_ownership_items_and_distinct_times():
    value = payload()
    original = copy.deepcopy(value)
    snapshot_id = save(value, observed_at=110, recorded_at=115)

    page = snapshots.query_potential_snapshots("saved-account", "1")
    assert page["has_more"] is False
    assert len(page["snapshots"]) == 1
    row = page["snapshots"][0]
    assert row["snapshot_id"] == snapshot_id
    assert row["source_at"] == 100
    assert row["observed_at"] == 110
    assert row["recorded_at"] == 115
    assert row["roster"] == {
        "char_robot_a": 0,
        "char_robot_b": 5,
        "char_unknown_rank": None,
    }
    assert row["items"] == {"token_a": 2, "token_b": 0}
    assert value == original


def test_repeated_source_evidence_deduplicates_without_rewriting_first_observation():
    value = payload()
    first = save(value, 110)
    value["data"]["characters"].reverse()
    value["data"]["items"].reverse()
    second = save(value, 120)

    assert first == second
    row = snapshots.query_potential_snapshots("saved-account", "1")["snapshots"][0]
    assert row["observed_at"] == 110
    assert row["recorded_at"] == 110.5


def test_same_source_time_with_changed_content_preserves_both_observations():
    value = payload()
    first = save(value, 110)
    value["data"]["characters"][0]["potentialRank"] = 1
    second = save(value, 120)

    assert first != second
    rows = snapshots.query_potential_snapshots("saved-account", "1")["snapshots"]
    assert [row["roster"]["char_robot_a"] for row in rows] == [0, 1]
    assert snapshots.latest_snapshot_before("saved-account", "1", 121) is None


def test_same_time_inventory_change_does_not_invalidate_unchanged_potential():
    value = payload()
    save(value, 110)
    value["data"]["items"][0]["count"] = "3"
    newest = save(value, 120)

    baseline = snapshots.latest_snapshot_before("saved-account", "1", 121)
    assert baseline["snapshot_id"] == newest
    assert baseline["items"]["token_a"] == 3


def test_late_old_source_does_not_replace_fresher_potential_evidence():
    value = payload(timestamp=100)
    fresh = save(value, 110)
    value["timestamp"] = 90
    value["data"]["characters"][0]["potentialRank"] = 4
    save(value, 120)

    rows = snapshots.query_potential_snapshots("saved-account", "1")["snapshots"]
    assert len(rows) == 2
    baseline = snapshots.latest_snapshot_before("saved-account", "1", 130)
    assert baseline["snapshot_id"] == fresh
    assert baseline["effective_at"] == 100


def test_baseline_cannot_use_later_request_later_save_or_future_source():
    first = save(payload(timestamp=90), 100)
    save(payload(timestamp=120), 130, recorded_at=200)
    save(payload(timestamp=125), 170)
    save(payload(timestamp=250), 140)

    baseline = snapshots.latest_snapshot_before("saved-account", "1", 150)
    assert baseline["snapshot_id"] == first
    assert snapshots.latest_snapshot_before("saved-account", "1", 99) is None


def test_accounts_and_channels_are_separate_and_have_stable_selection_keys():
    save(payload(uid="same-uid", channel="1"), 110)
    save(payload(uid="same-uid", channel=2), 120)
    save(payload(uid="another-uid", channel="1"), 130)

    accounts = snapshots.list_snapshot_accounts()
    assert len(accounts) == 3
    assert len({row["account_key"] for row in accounts}) == 3
    assert [row["latest_observed_at"] for row in accounts] == [130, 120, 110]
    assert snapshots.account_identity(payload(uid="same-uid", channel=2)) == {
        "account_uid": "same-uid",
        "channel_id": "2",
        "account_key": snapshots.account_key("same-uid", "2"),
    }
    assert len(snapshots.query_potential_snapshots("same-uid", "1")["snapshots"]) == 1


def test_explicit_binding_is_idempotent_and_switching_starts_a_new_binding():
    save(payload(), 110)
    save(payload(channel="2"), 120)
    assert snapshots.get_account_binding() is None
    first = snapshots.set_account_binding("saved-account", "1", bound_at=130)
    assert snapshots.set_account_binding("saved-account", "1", bound_at=140) == first
    second = snapshots.set_account_binding("saved-account", "2", bound_at=150)
    assert second["binding_id"] != first["binding_id"]
    assert snapshots.get_account_binding() == second
    snapshots.clear_account_binding()
    assert snapshots.get_account_binding() is None
    third = snapshots.set_account_binding("saved-account", "2", bound_at=160)
    assert third["binding_id"] != second["binding_id"]
    assert len(snapshots.list_snapshot_accounts()) == 2


def test_binding_unknown_account_is_rejected_without_replacing_existing_binding():
    save(payload(), 110)
    first = snapshots.set_account_binding("saved-account", "1", bound_at=120)
    with pytest.raises(ValueError, match="尚无潜能快照"):
        snapshots.set_account_binding("unknown-account", "1", bound_at=130)
    assert snapshots.get_account_binding() == first


def test_readers_accept_existing_connection_inside_recording_transaction():
    save(payload(), 110)
    binding = snapshots.set_account_binding("saved-account", "1", bound_at=120)
    with record._conn() as connection:
        connection.execute("BEGIN IMMEDIATE")
        with patch.object(
            record, "_conn", side_effect=AssertionError("Nested connection")
        ):
            assert snapshots.get_account_binding(connection) == binding
            assert (
                snapshots.list_snapshot_accounts(connection)[0]["account_uid"]
                == "saved-account"
            )
            assert snapshots.latest_snapshot_before(
                "saved-account", "1", 130, connection
            )


@pytest.mark.parametrize("rank", [-1, 6, True, "5", None])
def test_invalid_rank_remains_unknown_while_operator_ownership_is_preserved(rank):
    value = payload()
    value["data"]["characters"][0]["potentialRank"] = rank
    save(value)
    roster = snapshots.query_potential_snapshots("saved-account", "1")["snapshots"][0][
        "roster"
    ]
    assert "char_robot_a" in roster
    assert roster["char_robot_a"] is None


@pytest.mark.parametrize(
    "binding",
    [
        None,
        {},
        {"uid": "saved-account"},
        {"uid": "", "channelMasterId": "1"},
        {"uid": "saved-account", "channelMasterId": ""},
    ],
)
def test_missing_identity_never_guesses_account_from_other_saved_snapshots(binding):
    save(payload(), 110)
    value = payload()
    value.pop("_mower_player")
    with pytest.raises(ValueError):
        snapshots.save_potential_snapshot(value, binding=binding, observed_at=120)
    assert snapshots.list_snapshot_accounts()[0]["snapshot_count"] == 1


def test_absent_inventory_is_unknown_and_empty_inventory_remains_observed_empty():
    value = payload()
    value["data"].pop("items")
    save(value, 110)
    value["timestamp"] = 120
    value["data"]["items"] = []
    save(value, 130)
    rows = snapshots.query_potential_snapshots("saved-account", "1")["snapshots"]
    assert [row["items"] for row in rows] == [None, {}]


def test_missing_source_timestamp_retains_each_distinct_request_observation():
    value = payload(timestamp=None)
    first = save(value, 110)
    assert save(value, 110) == first
    assert save(value, 120) != first
    baseline = snapshots.latest_snapshot_before("saved-account", "1", 130)
    assert baseline["source_at"] is None
    assert baseline["effective_at"] == 120


def test_query_pagination_and_observation_time_window_do_not_skip_rows():
    for source in (100, 200, 300):
        save(payload(timestamp=source), source + 10)
    first = snapshots.query_potential_snapshots("saved-account", "1", limit=1)
    assert first["has_more"] is True
    second = snapshots.query_potential_snapshots(
        "saved-account", "1", after_id=first["next_cursor"], limit=1
    )
    assert second["snapshots"][0]["source_at"] == 200
    selected = snapshots.query_potential_snapshots(
        "saved-account", "1", start=210, end=310
    )
    assert [row["source_at"] for row in selected["snapshots"]] == [200]
    with pytest.raises(ValueError):
        snapshots.query_potential_snapshots("saved-account", "1", limit=201)


def test_query_enforces_the_maximum_page_without_losing_the_remaining_history():
    for timestamp in range(100, 305):
        save(payload(timestamp=timestamp), timestamp + 10)

    first = snapshots.query_potential_snapshots("saved-account", "1", limit=200)
    assert len(first["snapshots"]) == 200
    assert first["has_more"] is True
    following = snapshots.query_potential_snapshots(
        "saved-account", "1", after_id=first["next_cursor"], limit=200
    )
    assert len(following["snapshots"]) == 5
    assert following["has_more"] is False
    assert [
        row["source_at"] for row in first["snapshots"] + following["snapshots"]
    ] == list(range(100, 305))
    empty = snapshots.query_potential_snapshots(
        "saved-account", "1", after_id=following["next_cursor"]
    )
    assert empty == {
        "snapshots": [],
        "next_cursor": following["next_cursor"],
        "has_more": False,
    }


@pytest.mark.parametrize(
    "parameters",
    [
        {"account_uid": "bad uid"},
        {"channel_id": True},
        {"limit": 0},
        {"limit": 201},
        {"limit": True},
        {"after_id": -1},
        {"after_id": 2**63},
        {"start": float("inf")},
        {"end": float("nan")},
        {"start": 300, "end": 200},
        {"start": "100"},
    ],
)
def test_invalid_query_arguments_fail_before_database_access(monkeypatch, parameters):
    connection = Mock(side_effect=AssertionError("Unexpected database access"))
    monkeypatch.setattr(record, "_conn", connection)

    with pytest.raises(ValueError):
        snapshots.query_potential_snapshots(
            **{"account_uid": "saved-account", "channel_id": "1", **parameters}
        )

    connection.assert_not_called()


@pytest.mark.parametrize(
    "invalid",
    [
        "duplicate_character",
        "duplicate_item",
        "invalid_count",
        "too_many_characters",
        "too_many_items",
    ],
)
def test_invalid_observation_does_not_replace_saved_history(invalid):
    save(payload(), 110)
    value = payload(timestamp=120)
    if invalid == "duplicate_character":
        value["data"]["characters"].append(value["data"]["characters"][0])
    elif invalid == "duplicate_item":
        value["data"]["items"].append(value["data"]["items"][0])
    elif invalid == "invalid_count":
        value["data"]["items"][0]["count"] = True
    elif invalid == "too_many_characters":
        value["data"]["characters"] = [{"id": f"char_{index}"} for index in range(2001)]
    else:
        value["data"]["items"] = [
            {"id": f"item_{index}", "count": 0} for index in range(8193)
        ]
    with pytest.raises(ValueError):
        save(value, 130)
    assert snapshots.list_snapshot_accounts()[0]["snapshot_count"] == 1
