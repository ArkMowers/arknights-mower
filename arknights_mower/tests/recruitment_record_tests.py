"""Offline raw recruitment persistence, continuity and bounded queries."""

import sqlite3
from contextlib import contextmanager
from unittest.mock import Mock, patch

import pytest

from arknights_mower.solvers import record
from arknights_mower.utils import recruitment_record as raw
from arknights_mower.utils import recruitment_snapshot as snapshots


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = tmp_path / "data.db"
    monkeypatch.setattr(record, "_tables_created", False)
    with sqlite3.connect(path) as connection:
        record._ensure_tables(connection)

    @contextmanager
    def connect():
        with sqlite3.connect(path) as connection:
            yield connection

    monkeypatch.setattr(record, "_conn", connect)
    return path


def tags():
    return [
        {"tag": name, "x": 550 + index * 10, "y": 550, "score": 0.98}
        for index, name in enumerate(["近战位", "治疗", "防护", "输出", "重装干员"])
    ]


def recorder(run="one", now=1000):
    return raw.RecruitmentRecorder(
        run,
        clock=lambda: now,
        app_version="test",
        resource_version="resource-test",
        data_fingerprint="pool-fingerprint",
    )


def events(kind=None, slot=None):
    return raw.query_events(kind=kind, slot=slot)["events"]


def test_constructor_does_not_access_user_files(monkeypatch):
    connect = Mock(side_effect=AssertionError("不应访问用户数据库"))
    monkeypatch.setattr(record, "_conn", connect)
    recorder()
    connect.assert_not_called()


def test_tag_evidence_preserves_order_scores_identity_and_versions(db):
    writer = recorder()
    original = tags()
    group_id = writer.observe_tags(2, original, permit_count=17)
    original[0]["tag"] = "修改调用者副本"
    assert writer.observe_tags(2, tags(), permit_count=17) == group_id
    observed = events("tags_observed")
    assert len(observed) == 1
    event = observed[0]
    assert event["slot"] == 2
    assert event["tag_group_id"] == group_id
    assert event["source"] == "mower"
    assert event["schema_version"] == 1
    assert event["app_version"] == "test"
    assert event["resource_version"] == "resource-test"
    assert event["data_fingerprint"] == "pool-fingerprint"
    assert event["account_uid"] is None and event["server"] is None
    assert event["payload"] == {
        "tags": tags(),
        "complete": True,
        "source": "first_seen",
        "continuity": "unpaired",
        "permit_count": 17,
        "refresh_event_id": None,
    }


def test_equal_tags_in_different_slots_are_separate_groups(db):
    writer = recorder()
    first = writer.observe_tags(1, tags())
    second = writer.observe_tags(4, tags())
    assert first != second
    assert len(events("tags_observed")) == 2


def test_confirmed_refresh_creates_new_group_even_with_identical_tags(db):
    writer = recorder()
    before = writer.observe_tags(1, tags())
    request = writer.request_refresh(1)
    assert writer.request_refresh(1) == request
    writer.confirm_refresh(1)
    writer.confirm_refresh(1)
    after = writer.observe_tags(1, tags())
    assert before != after
    assert writer.observe_tags(1, tags()) == after
    assert len(events("refresh_requested")) == 1
    assert len(events("refresh_confirmed")) == 1
    assert len(events("tags_observed")) == 2
    assert events("tags_observed")[-1]["payload"]["source"] == "after_refresh"


def test_refresh_click_alone_does_not_create_confirmed_refresh(db):
    writer = recorder()
    group_id = writer.observe_tags(1, tags())
    writer.request_refresh(1)
    assert writer.observe_tags(1, tags()) == group_id
    assert not events("refresh_confirmed")


def test_restart_after_refresh_confirmation_does_not_claim_continuous_new_tags(db):
    old = recorder("old")
    before = old.observe_tags(1, tags())
    old.request_refresh(1)
    old.confirm_refresh(1)
    new = recorder("new")
    assert new.observe_tags(1, tags()) == before
    observed = events("tags_observed")[-1]
    assert observed["link_status"] == "recovered_unverified"
    assert observed["payload"]["source"] == "unknown"
    assert observed["payload"]["refresh_event_id"] is None
    assert (
        observed["payload"]["candidate_refresh_event_id"]
        == events("refresh_confirmed")[0]["event_id"]
    )


def test_restart_before_refresh_confirmation_does_not_upgrade_continuity(db):
    old = recorder("old")
    old.observe_tags(1, tags())
    old.request_refresh(1)
    current = recorder("current")
    current.observe_tags(1, tags())
    current.confirm_refresh(1)
    current.observe_tags(1, tags())
    assert events("refresh_confirmed")[0]["link_status"] == "recovered_unverified"
    observed = events("tags_observed")[-1]
    assert observed["link_status"] == "recovered_unverified"
    assert observed["payload"]["source"] == "unknown"
    assert observed["payload"]["refresh_event_id"] is None


def test_changed_group_cannot_confirm_an_old_refresh_request(db):
    writer = recorder()
    writer.observe_tags(1, tags())
    request_id = writer.request_refresh(1)
    changed = tags()
    changed[0]["tag"] = "远程位"
    writer.observe_tags(1, changed)
    writer.confirm_refresh(1)
    assert events("refresh_confirmed") == []
    assert events("refresh_requested")[0]["event_id"] == request_id


def test_pending_refresh_for_changed_group_is_a_distinct_request(db):
    writer = recorder()
    writer.observe_tags(1, tags())
    first = writer.request_refresh(1)
    changed = tags()
    changed[0]["tag"] = "远程位"
    writer.observe_tags(1, changed)
    second = writer.request_refresh(1)
    assert first != second
    assert len(events("refresh_requested")) == 2


def test_start_needs_observed_recruiting_state_and_request_is_idempotent(db):
    writer = recorder()
    group_id = writer.observe_tags(3, tags())
    first = writer.request_start(3, ["治疗", "重装干员"], 540, 4, permit_count=12)
    assert writer.request_start(3, ["治疗", "重装干员"], 540, 4) == first
    assert not events("start_confirmed")
    writer.observe_slot(3, "recruiting", permit_count=11)
    writer.observe_slot(3, "recruiting", permit_count=11)
    confirmed = events("start_confirmed")
    assert len(confirmed) == 1
    assert len(events("start_requested")) == 1
    assert len(events("slot_observed")) == 1
    assert confirmed[0]["tag_group_id"] == group_id
    assert (
        confirmed[0]["recruitment_id"] == events("start_requested")[0]["recruitment_id"]
    )
    assert confirmed[0]["link_status"] == "same_run"


@pytest.mark.parametrize("change", ["tags", "duration", "group"])
def test_changed_start_request_is_not_suppressed_by_old_pending_request(db, change):
    writer = recorder()
    writer.observe_tags(1, tags())
    first = writer.request_start(1, [], 540, 3)
    selected, duration = [], 540
    if change == "tags":
        selected = ["输出"]
    elif change == "duration":
        duration = 230
    else:
        changed = tags()
        changed[0]["tag"] = "远程位"
        writer.observe_tags(1, changed)
    second = writer.request_start(1, selected, duration, 3)
    assert first != second
    requests = events("start_requested")
    assert len(requests) == 2
    if change == "group":
        assert requests[-1]["payload"]["supersedes_request_event_id"] is None
    else:
        assert requests[-1]["payload"]["supersedes_request_event_id"] == first


@pytest.mark.parametrize("later_observation", ["new_tags", "completed", "locked"])
def test_observation_breaks_stale_pending_start_without_deleting_history(
    db, later_observation
):
    writer = recorder()
    writer.observe_tags(1, tags())
    request_id = writer.request_start(1, [], 540, 3)
    if later_observation == "new_tags":
        changed = tags()
        changed[0]["tag"] = "远程位"
        writer.observe_tags(1, changed)
    else:
        writer.observe_slot(1, later_observation)
    writer.observe_slot(1, "recruiting")
    assert events("start_confirmed") == []
    assert events("start_requested")[0]["event_id"] == request_id


def test_old_result_and_new_start_in_same_slot_are_not_joined(db):
    writer = recorder()
    writer.observe_slot(1, "completed")
    writer.request_collection(1)
    writer.observe_result(1, "char_121_lava", "炎熔", 3, 0.97)
    first_result = events("result_observed")[0]
    assert first_result["recruitment_id"] is None
    writer.observe_slot(1, "available")
    writer.observe_tags(1, tags())
    writer.request_start(1, ["重装干员", "治疗"], 540, 4)
    writer.observe_slot(1, "recruiting")
    assert events("start_confirmed")[0]["recruitment_id"] is not None
    assert events("tags_observed")[0]["payload"]["source"] == "after_collection"
    assert events("result_observed")[0] == first_result


def test_restarted_result_retains_candidate_relation_without_confirmed_join(db):
    old = recorder("old")
    old.observe_tags(1, tags())
    old.request_start(1, [], 540, 3)
    old.observe_slot(1, "recruiting")
    candidate_id = events("start_confirmed")[0]["recruitment_id"]
    current = recorder("current", now=40000)
    current.observe_slot(1, "completed")
    current.request_collection(1)
    current.observe_result(1, "char_121_lava", "炎熔", 3, 0.98)
    result = events("result_observed")[0]
    assert result["recruitment_id"] is None
    assert result["tag_group_id"] is None
    assert result["link_status"] == "recovered_unverified"
    assert result["payload"]["candidate_recruitment_id"] == candidate_id


def test_repeated_result_and_restart_reobservation_keep_distinct_evidence(db):
    first = recorder()
    first.request_collection(2)
    result_id = first.observe_result(2, "char_121_lava", "炎熔", 3, 0.95)
    assert first.observe_result(2, "char_121_lava", "炎熔", 3, 0.95) == result_id
    assert len(events("result_observed")) == 1
    second = recorder("second")
    second.observe_result(2, "char_121_lava", "炎熔", 3, 0.96)
    assert len(events("result_observed")) == 1
    repeated = events("result_reobserved")[0]
    assert repeated["payload"]["candidate_duplicate_event_id"] == result_id
    assert repeated["link_status"] == "recovered_unverified"


def test_completed_collection_allows_a_later_identical_operator(db):
    writer = recorder()
    writer.request_collection(2)
    writer.observe_result(2, "char_121_lava", "炎熔", 3, 0.95)
    writer.observe_slot(2, "available")
    writer.request_collection(2)
    writer.observe_result(2, "char_121_lava", "炎熔", 3, 0.96)
    assert len(events("result_observed")) == 2


def test_restarted_same_tags_retain_group_without_claiming_new_sample(db):
    first = recorder()
    group_id = first.observe_tags(1, tags())
    second = recorder("second")
    assert second.observe_tags(1, tags()) == group_id
    assert second.observe_tags(1, tags()) == group_id
    observations = events("tags_observed")
    assert len(observations) == 2
    assert observations[-1]["link_status"] == "recovered_unverified"


def test_delayed_tags_after_collection_do_not_claim_fresh_group_across_restart(db):
    old = recorder("old")
    old.observe_result(1, "char_121_lava", "炎熔", 3, 0.95)
    old.observe_slot(1, "available", permit_count=0)
    current = recorder("current")
    current.observe_tags(1, tags())
    observed = events("tags_observed")[0]
    assert observed["payload"]["source"] == "unknown"
    assert observed["link_status"] == "recovered_unverified"


def test_decisions_preserve_pool_combinations_and_failure_reason(db):
    writer = recorder()
    writer.observe_tags(1, tags())
    combinations = [
        {"tags": ["治疗", "重装干员"], "stars": 4, "char_ids": ["char_148_nearl"]}
    ]
    writer.record_decision(1, "calculated", 4, ["治疗", "重装干员"], combinations)
    writer.record_decision(1, "calculated", 4, ["治疗", "重装干员"], combinations)
    writer.recognition_failed(1, "result", "profession_unreadable")
    writer.recognition_failed(1, "result", "profession_unreadable")
    assert len(events("decision")) == 1
    assert events("decision")[0]["payload"]["combinations"] == combinations
    assert len(events("recognition_failed")) == 1
    assert not events("result_observed")


def test_write_failures_are_nonfatal_and_reported_once(monkeypatch):
    monkeypatch.setattr(
        record, "_conn", Mock(side_effect=sqlite3.OperationalError("locked"))
    )
    warning = Mock()
    monkeypatch.setattr(raw.logger, "warning", warning)
    writer = recorder()
    assert writer.observe_tags(1, tags()) is None
    assert writer.request_start(1, [], 540) is None
    assert writer.observe_result(1, "char_121_lava", "炎熔", 3, 0.95) is None
    warning.assert_called_once()


def test_event_and_slot_checkpoint_roll_back_together_on_mid_transaction_failure(
    db, monkeypatch
):
    normal_connect = record._conn

    class FailCheckpoint:
        def __init__(self, connection):
            self.connection = connection

        def execute(self, sql, *parameters):
            if sql.startswith("INSERT INTO recruitment_slot_state"):
                raise sqlite3.OperationalError("checkpoint unavailable")
            return self.connection.execute(sql, *parameters)

        def commit(self):
            return self.connection.commit()

    @contextmanager
    def fail_after_event_insert():
        with normal_connect() as connection:
            yield FailCheckpoint(connection)

    writer = recorder()
    with monkeypatch.context() as fault:
        fault.setattr(record, "_conn", fail_after_event_insert)
        assert writer.observe_tags(1, tags()) is None
    with sqlite3.connect(db) as connection:
        assert (
            connection.execute("SELECT COUNT(*) FROM recruitment_event").fetchone()[0]
            == 0
        )
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM recruitment_slot_state"
            ).fetchone()[0]
            == 0
        )
    assert writer.observe_tags(1, tags())
    assert len(events("tags_observed")) == 1


def test_queries_use_insertion_cursor_filters_and_observation_times(db):
    recorder("one", 1000).observe_slot(1, "available")
    recorder("two", 500).observe_slot(2, "locked")
    recorder("three", 1500).observe_slot(1, "recruiting")
    first = raw.query_events(limit=2)
    assert [event["occurred_at"] for event in first["events"]] == [1000, 500]
    assert first["has_more"] is True
    following = raw.query_events(after_id=first["next_cursor"], limit=2)
    assert [event["occurred_at"] for event in following["events"]] == [1500]
    assert following["has_more"] is False
    filtered = raw.query_events(slot=1, kind="slot_observed", start=1000, end=1500)
    assert len(filtered["events"]) == 1
    assert filtered["events"][0]["occurred_at"] == 1000


@pytest.mark.parametrize(
    "parameters",
    [
        {"after_id": True},
        {"after_id": -1},
        {"limit": 0},
        {"limit": 201},
        {"slot": 0},
        {"slot": 5},
        {"slot": True},
        {"kind": "arbitrary"},
        {"start": float("nan")},
        {"end": float("inf")},
        {"start": 1000, "end": 1000},
        {"start": "2026-10-28"},
    ],
)
def test_bad_query_parameters_fail_before_database_access(monkeypatch, parameters):
    connect = Mock(side_effect=AssertionError("参数错误时不应访问数据库"))
    monkeypatch.setattr(record, "_conn", connect)
    with pytest.raises(ValueError):
        raw.query_events(**parameters)
    connect.assert_not_called()


def test_overview_empty_history_retains_four_unknown_slots(db, monkeypatch):
    monkeypatch.setattr(raw, "time", lambda: 2000.0)

    overview = raw.query_overview()

    assert overview["generated_at"] == 2000.0
    assert overview["recent_events"] == []
    assert [slot["slot"] for slot in overview["slots"]] == [1, 2, 3, 4]
    for slot in overview["slots"]:
        assert slot["state"] == "unknown"
        assert slot["observed_at"] is None
        assert slot["tags"] is None
        assert slot["last_result"] is None


@pytest.mark.parametrize("remaining_seconds", [None, 120])
def test_overview_preserves_observed_recruiting_after_planned_end(
    db, monkeypatch, remaining_seconds
):
    now = [1000.0]
    writer = raw.RecruitmentRecorder("same", clock=lambda: now[0])
    writer.observe_slot(2, "available")
    now[0] = 1001
    group = writer.observe_tags(2, tags())
    now[0] = 1002
    writer.request_start(2, ["重装干员", "治疗"], 540, 4)
    now[0] = 1003
    writer.observe_slot(2, "recruiting", remaining_seconds=remaining_seconds)
    monkeypatch.setattr(raw, "time", lambda: 100000.0)

    slot = raw.query_overview()["slots"][1]

    assert slot["state"] == "recruiting"
    assert slot["observed_at"] == 1003
    assert slot["tag_group_id"] == group
    assert slot["tags"] == tags()
    assert slot["tag_observed_at"] == 1001
    assert slot["selected_tags"] == ["重装干员", "治疗"]
    assert slot["duration_minutes"] == 540
    assert slot["started_at"] == 1003
    assert slot["expected_finish_at"] == 33403
    assert slot["observed_finish_at"] == (1123 if remaining_seconds else None)
    assert slot["countdown_observed_at"] == (1003 if remaining_seconds else None)


def test_overview_running_slot_uses_observed_countdown_without_a_start_record(db):
    writer = recorder(now=2000)
    writer.observe_slot(
        3, "recruiting", remaining_seconds=300, countdown_observed_at=1999.5
    )
    writer.observe_slot(
        3, "recruiting", remaining_seconds=146, countdown_observed_at=2000
    )
    writer.observe_slot(3, "recruiting")

    slot = raw.query_overview()["slots"][2]
    assert slot["state"] == "recruiting"
    assert slot["started_at"] is None
    assert slot["expected_finish_at"] is None
    assert slot["observed_finish_at"] == 2146
    assert slot["countdown_observed_at"] == 2000
    readings = [event["payload"] for event in events("slot_observed")]
    assert [reading["remaining_seconds"] for reading in readings] == [300, 146]
    assert [reading["countdown_observed_at"] for reading in readings] == [1999.5, 2000]

    writer.observe_slot(3, "completed")
    completed = raw.query_overview()["slots"][2]
    assert completed["state"] == "completed"
    assert completed["observed_finish_at"] is None
    assert completed["countdown_observed_at"] is None


@pytest.mark.parametrize(
    "remaining_seconds,observed_at",
    [(True, 1000), (-1, 1000), (9 * 60 * 60 + 1, 1000), (10, float("inf"))],
)
def test_invalid_countdown_warns_without_losing_slot_observation(
    db, monkeypatch, remaining_seconds, observed_at
):
    warning = Mock()
    monkeypatch.setattr(raw.logger, "warning", warning)

    recorder().observe_slot(
        1,
        "recruiting",
        remaining_seconds=remaining_seconds,
        countdown_observed_at=observed_at,
    )

    warning.assert_called_once_with("%s号招募位剩余时间记录无效，跳过本次读数", 1)
    assert "remaining_seconds" not in events("slot_observed")[0]["payload"]
    slot = raw.query_overview()["slots"][0]
    assert slot["state"] == "recruiting"
    assert slot["observed_finish_at"] is None
    assert slot["countdown_observed_at"] is None


def test_overview_cross_run_slot_observation_does_not_attach_old_tags_or_timer(db):
    previous = recorder("previous")
    previous.observe_tags(1, tags())
    previous.request_start(1, ["治疗"], 540, 3)
    previous.observe_slot(1, "recruiting", remaining_seconds=600)
    recorder("resumed", 2000).observe_slot(1, "recruiting")

    slot = raw.query_overview()["slots"][0]

    assert slot["state"] == "recruiting"
    assert slot["observed_at"] == 2000
    assert slot["link_status"] == "recovered_unverified"
    assert slot["tags"] is None
    assert slot["selected_tags"] is None
    assert slot["started_at"] is None
    assert slot["expected_finish_at"] is None
    assert slot["observed_finish_at"] is None
    assert slot["countdown_observed_at"] is None


@pytest.mark.parametrize("remaining", [30892, 7200, None])
def test_recovered_forecast_requires_matching_finish_without_relinking(db, remaining):
    previous = recorder("previous", 1000)
    previous.observe_tags(3, tags())
    previous.request_start(3, [], 540, 3)
    previous.observe_slot(3, "recruiting")
    recorder("resumed", 2507).observe_slot(3, "recruiting", remaining_seconds=remaining)
    slot = raw.query_overview()["slots"][2]
    assert slot["link_status"] == "recovered_unverified"
    assert slot["selected_tags"] is None
    assert slot["expected_finish_at"] is None
    assert slot["tags"] is None
    if remaining == 30892:
        assert slot.get("forecast") == {"selected_tags": [], "duration_minutes": 540}
    else:
        assert slot.get("forecast") is None


def test_recovered_forecast_cannot_cross_an_empty_slot_even_with_matching_time(db):
    previous = recorder("previous", 1000)
    previous.observe_tags(3, tags())
    previous.request_start(3, ["治疗"], 540, 3)
    previous.observe_slot(3, "recruiting")
    recorder("empty", 1800).observe_slot(3, "available")
    recorder("resumed", 2507).observe_slot(3, "recruiting", remaining_seconds=30892)
    assert raw.query_overview()["slots"][2].get("forecast") is None


def test_overview_new_empty_slot_hides_previous_tags_until_seen_again(db):
    writer = recorder()
    writer.observe_tags(3, tags())
    writer.observe_slot(3, "available")

    slot = raw.query_overview()["slots"][2]

    assert slot["state"] == "available"
    assert slot["tags"] is None
    assert slot["tag_group_id"] is None


def test_overview_unverified_repeated_result_does_not_inherit_new_round_details(db):
    recorder("previous").observe_result(1, "char_121_lava", "炎熔", 3, 0.95)
    current = recorder("current", now=2000)
    current.observe_tags(1, tags())
    current.request_start(1, ["治疗"], 540, 3)
    current.observe_slot(1, "recruiting")
    current.observe_result(1, "char_121_lava", "炎熔", 3, 0.96)

    slot = raw.query_overview()["slots"][0]

    assert slot["state"] == "completed"
    assert slot["link_status"] == "recovered_unverified"
    assert slot["last_result"]["name"] == "炎熔"
    assert slot["tags"] is None
    assert slot["selected_tags"] is None
    assert slot["started_at"] is None


def test_overview_new_round_never_reuses_previous_start_selection(db):
    writer = recorder()
    writer.observe_tags(1, tags())
    writer.request_start(1, ["重装干员", "治疗"], 540, 4)
    writer.observe_slot(1, "recruiting")
    writer.observe_slot(1, "completed")
    writer.observe_result(1, "char_148_nearl", "临光", 5, 0.98)
    writer.observe_slot(1, "available")
    replacement = tags()
    replacement[0]["tag"] = "远程位"
    group = writer.observe_tags(1, replacement)

    slot = raw.query_overview()["slots"][0]

    assert slot["state"] == "available"
    assert slot["tag_group_id"] == group
    assert slot["tags"] == replacement
    assert slot["selected_tags"] is None
    assert slot["duration_minutes"] is None
    assert slot["started_at"] is None
    assert slot["last_result"] == {
        "char_id": "char_148_nearl",
        "name": "临光",
        "stars": 5,
        "observed_at": 1000,
        "quality": "template_match_unvalidated",
    }


def test_overview_page_evidence_keeps_unpaired_tags_and_results_separate(db):
    writer = recorder()
    writer.observe_tags(2, tags())
    writer.observe_result(3, "char_121_lava", "炎熔", 3, 0.95)
    writer.observe_slot(4, "locked")

    slots = raw.query_overview()["slots"]

    assert slots[1]["state"] == "available"
    assert slots[1]["tags"] == tags()
    assert slots[2]["state"] == "completed"
    assert slots[2]["tags"] is None
    assert slots[2]["last_result"]["name"] == "炎熔"
    assert slots[3]["state"] == "locked"
    assert slots[3]["tags"] is None


def test_overview_recent_events_are_latest_fifty_in_insertion_order(db):
    for index in range(65):
        recorder(f"run-{index}", now=1000 - index).observe_slot(1, "available")

    recent = raw.query_overview()["recent_events"]

    assert len(recent) == 50
    assert [event["id"] for event in recent] == list(range(65, 15, -1))
    assert recent[0]["occurred_at"] == 936
    assert recent[0]["payload"]["state"] == "available"


def save_potential(
    uid="account-a", channel="1", observed_at=500, source_at=None, recorded_at=None
):
    with patch.object(
        snapshots, "time", lambda: observed_at if recorded_at is None else recorded_at
    ):
        return snapshots.save_potential_snapshot(
            {
                "code": 0,
                "timestamp": observed_at if source_at is None else source_at,
                "data": {"characters": [{"id": "char_121_lava", "potentialRank": 0}]},
            },
            binding={"uid": uid, "channelMasterId": channel},
            observed_at=observed_at,
        )


def bind_account(uid="account-a", channel="1", bound_at=700):
    return snapshots.set_account_binding(uid, channel, bound_at=bound_at)


def test_existing_cloud_snapshot_does_not_automatically_assign_recruitment_account(db):
    save_potential()
    result_id = recorder().observe_result(1, "char_121_lava", "炎熔", 3, 0.98)

    result = events("result_observed")[0]
    assert result["event_id"] == result_id
    assert result["account_uid"] is None
    assert result["server"] is None
    assert "account_provenance" not in result["payload"]
    assert "account_binding_id" not in result["payload"]
    assert result["payload"]["potential_snapshot_id"] is None


def test_explicit_account_binding_is_recorded_with_the_result_baseline(db):
    baseline = save_potential()
    binding = bind_account()
    writer = recorder()
    writer.observe_tags(1, tags())
    writer.request_start(1, [], 540, 3)
    writer.observe_slot(1, "recruiting")
    writer.request_collection(1)
    writer.observe_result(1, "char_121_lava", "炎熔", 3, 0.98)

    for event in events():
        assert event["account_uid"] == "account-a"
        assert event["server"] == "1"
        assert event["payload"]["account_provenance"] == "user_bound"
        assert event["payload"]["account_binding_id"] == binding["binding_id"]
    assert events("result_observed")[0]["payload"]["potential_snapshot_id"] == baseline


@pytest.mark.parametrize(("uid", "channel"), [("account-b", "1"), ("account-a", "2")])
def test_account_change_discards_previous_pending_operations_tags_and_result(
    db, uid, channel
):
    save_potential()
    save_potential(uid, channel)
    bind_account()
    writer = recorder()
    group_a = writer.observe_tags(1, tags())
    writer.request_start(1, [], 540, 3)
    writer.request_refresh(1)
    writer.request_collection(1)
    old_result = writer.observe_result(1, "char_121_lava", "炎熔", 3, 0.98)

    bind_account(uid, channel, bound_at=900)
    writer.observe_slot(1, "recruiting")
    writer.confirm_refresh(1)
    new_result = writer.observe_result(1, "char_121_lava", "炎熔", 3, 0.98)
    group_b = writer.observe_tags(1, tags())

    assert events("start_confirmed") == []
    assert events("refresh_confirmed") == []
    assert new_result != old_result
    assert group_b != group_a
    result = events("result_observed")[-1]
    assert result["account_uid"] == uid
    assert result["server"] == channel
    assert result["recruitment_id"] is None
    assert result["payload"]["continuity"] == "unpaired"
    assert result["payload"]["collection_request_event_id"] is None
    assert "candidate_duplicate_event_id" not in result["payload"]
    assert events("tags_observed")[-1]["payload"]["source"] == "first_seen"


def test_clearing_binding_discards_previous_account_checkpoint(db):
    save_potential()
    bind_account()
    writer = recorder()
    original = writer.observe_result(2, "char_121_lava", "炎熔", 3, 0.98)
    snapshots.clear_account_binding()

    unbound = writer.observe_result(2, "char_121_lava", "炎熔", 3, 0.98)

    assert unbound != original
    assert events("result_reobserved") == []
    result = events("result_observed")[-1]
    assert result["account_uid"] is None and result["server"] is None
    assert result["payload"]["potential_snapshot_id"] is None
    assert "account_provenance" not in result["payload"]


def test_repeating_same_account_binding_preserves_pending_and_result_deduplication(db):
    save_potential()
    first_binding = bind_account()
    writer = recorder()
    group = writer.observe_tags(1, tags())
    request = writer.request_start(1, [], 540, 3)
    repeated_binding = bind_account(bound_at=900)
    writer.observe_slot(1, "recruiting")

    assert repeated_binding["binding_id"] == first_binding["binding_id"]
    assert events("start_confirmed")[0]["payload"]["request_event_id"] == request
    assert writer.observe_tags(1, tags()) == group
    result = writer.observe_result(1, "char_121_lava", "炎熔", 3, 0.98)
    bind_account(bound_at=950)
    assert writer.observe_result(1, "char_121_lava", "炎熔", 3, 0.98) == result


def test_returning_to_same_account_after_cancellation_starts_a_new_binding(db):
    save_potential()
    first_binding = bind_account()
    writer = recorder()
    old_group = writer.observe_tags(1, tags())
    snapshots.clear_account_binding()
    rebound = bind_account(bound_at=900)

    assert rebound["binding_id"] != first_binding["binding_id"]
    assert writer.observe_tags(1, tags()) != old_group


def test_result_baseline_excludes_future_observations_sources_and_other_accounts(db):
    baseline = save_potential(observed_at=100)
    save_potential(observed_at=210, source_at=190)
    save_potential(observed_at=190, source_at=210)
    save_potential(observed_at=180, recorded_at=210)
    save_potential("account-b", observed_at=199)
    bind_account(bound_at=150)

    recorder(now=200).observe_result(1, "char_121_lava", "炎熔", 3, 0.98)

    assert events("result_observed")[0]["payload"]["potential_snapshot_id"] == baseline


def test_bound_result_without_prior_snapshot_preserves_an_unknown_baseline(db):
    save_potential(observed_at=200)
    bind_account(bound_at=150)

    recorder(now=175).observe_result(1, "char_121_lava", "炎熔", 3, 0.98)

    result = events("result_observed")[0]
    assert result["account_uid"] == "account-a"
    assert result["payload"]["potential_snapshot_id"] is None


def test_binding_created_after_an_observation_does_not_assign_its_account(db):
    save_potential(observed_at=100)
    bind_account(bound_at=250)

    recorder(now=200).observe_result(1, "char_121_lava", "炎熔", 3, 0.98)

    result = events("result_observed")[0]
    assert result["account_uid"] is None and result["server"] is None
    assert "account_provenance" not in result["payload"]
    assert result["payload"]["potential_snapshot_id"] is None


def test_result_baseline_is_frozen_when_later_snapshot_evidence_is_added(db):
    baseline = save_potential(observed_at=100)
    bind_account(bound_at=150)
    recorder(now=200).observe_result(1, "char_121_lava", "炎熔", 3, 0.98)
    later = save_potential(observed_at=190, recorded_at=220)

    assert later != baseline
    assert events("result_observed")[0]["payload"]["potential_snapshot_id"] == baseline


def test_binding_read_failure_is_nonfatal_and_warns_once(db, monkeypatch):
    warning = Mock()
    monkeypatch.setattr(raw.logger, "warning", warning)
    monkeypatch.setattr(
        snapshots,
        "get_account_binding",
        Mock(side_effect=sqlite3.OperationalError("binding unavailable")),
    )
    writer = recorder()

    assert writer.observe_tags(1, tags()) is None
    assert writer.observe_result(1, "char_121_lava", "炎熔", 3, 0.98) is None
    assert events() == []
    warning.assert_called_once()


def test_overview_hides_previous_binding_slots_and_results_but_keeps_recent_history(db):
    save_potential()
    save_potential("account-b")
    bind_account()
    writer = recorder()
    writer.observe_tags(1, tags())
    old_result = writer.observe_result(2, "char_121_lava", "炎熔", 3, 0.98)
    bind_account("account-b", bound_at=900)

    overview = raw.query_overview()

    assert all(slot["state"] == "unknown" for slot in overview["slots"])
    assert all(slot["last_result"] is None for slot in overview["slots"])
    assert any(event["event_id"] == old_result for event in overview["recent_events"])
    writer.observe_slot(2, "available")
    assert raw.query_overview()["slots"][1]["last_result"] is None


def test_unbound_overview_does_not_display_previously_bound_account(db):
    save_potential()
    writer = recorder()
    writer.observe_slot(1, "locked")
    bind_account()
    writer.observe_tags(1, tags())
    writer.observe_result(2, "char_121_lava", "炎熔", 3, 0.98)
    snapshots.clear_account_binding()

    overview = raw.query_overview()

    assert overview["slots"][0]["state"] == "locked"
    assert overview["slots"][0]["tags"] is None
    assert overview["slots"][1]["last_result"] is None


def test_rebinding_previous_account_does_not_restore_old_slot_state(db):
    save_potential()
    bind_account()
    recorder().observe_slot(1, "recruiting")
    snapshots.clear_account_binding()
    bind_account(bound_at=900)

    assert raw.query_overview()["slots"][0]["state"] == "unknown"
