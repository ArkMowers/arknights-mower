"""Independent evidence for recruitment rules, snapshot changes and unknown history."""

import json
from uuid import uuid4

import pytest

from arknights_mower.solvers import record
from arknights_mower.utils import recruitment_snapshot as snapshots
from arknights_mower.utils.recruitment_rewards import query_rewards

ROBOT = "char_285_medic2"
OTHER = "char_286_cast3"
UID, CHANNEL = "reward-player", "1"


def save(
    monkeypatch,
    at,
    ranks=None,
    *,
    source_at=None,
    items=None,
    uid=UID,
    recorded_at=None,
):
    monkeypatch.setattr(
        snapshots, "time", lambda: at if recorded_at is None else recorded_at
    )
    return snapshots.save_potential_snapshot(
        {
            "code": 0,
            "timestamp": at if source_at is None else source_at,
            "_mower_player": {"uid": uid, "channelMasterId": CHANNEL},
            "data": {
                "characters": [
                    {"id": cid, "level": 1, "potentialRank": rank}
                    for cid, rank in (
                        ranks if ranks is not None else {ROBOT: 0}
                    ).items()
                ],
                **({"items": items} if items is not None else {}),
            },
        },
        observed_at=at,
    )


def bind():
    return snapshots.set_account_binding(UID, CHANNEL, bound_at=10)


def emit(
    at,
    *,
    stars=1,
    cid=ROBOT,
    slot=1,
    baseline=None,
    uid=UID,
    provenance="user_bound",
    kind="result_observed",
):
    event_id = uuid4().hex
    payload = {
        "char_id": cid,
        "name": cid,
        "stars": stars,
        "potential_snapshot_id": baseline,
    }
    if provenance is not None:
        payload["account_provenance"] = provenance
    with record._conn() as connection:
        connection.execute(
            "INSERT INTO recruitment_event(event_id,schema_version,kind,slot,run_id,occurred_at,"
            "payload_json,source,link_status,account_uid,server) VALUES (?,1,?,?,?, ?,?,'native','same_run',?,?)",
            (
                event_id,
                kind,
                slot,
                uuid4().hex,
                at,
                json.dumps(payload),
                uid,
                CHANNEL if uid else None,
            ),
        )
        connection.commit()
    return event_id


def robot(result, cid=ROBOT):
    return next(
        row for row in result["potential"]["operators"] if row["char_id"] == cid
    )


def test_no_binding_reports_unknown_certificates_and_unattributed_results(income_db):
    emit(20, uid=None, provenance=None)
    result = query_rewards()
    assert result["account_bound"] is False
    assert result["coverage"]["unattributed_results"] == 1
    assert result["certificates"]["green"] == {"min": None, "max": None}
    assert result["certificates"]["exchange_yellow"] is None
    assert result["details"] == []


@pytest.mark.parametrize(
    "stars,first_green,first_yellow,repeat_green,repeat_yellow,seventh_yellow",
    [
        (1, (0, 1), (0, 1), (1, 1), (0, 0), (0, 0)),
        (2, (0, 1), (0, 1), (1, 1), (0, 0), (0, 0)),
        (3, (0, 5), (0, 1), (5, 5), (0, 0), (0, 0)),
        (4, (0, 30), (0, 1), (30, 30), (0, 0), (0, 0)),
        (5, (0, 0), (1, 8), (0, 0), (5, 8), (8, 8)),
        (6, (0, 0), (1, 15), (0, 0), (10, 15), (15, 15)),
    ],
)
def test_standard_acquisition_count_ranges_do_not_use_potential(
    income_db,
    monkeypatch,
    stars,
    first_green,
    first_yellow,
    repeat_green,
    repeat_yellow,
    seventh_yellow,
):
    snapshot_id = save(monkeypatch, 10, {ROBOT: 5})
    bind()
    for at in range(20, 27):
        emit(at, stars=stars, baseline=snapshot_id)
    first = query_rewards(start=20, end=21)["details"][0]
    second = query_rewards(start=21, end=22)["details"][0]
    seventh = query_rewards(start=26, end=27)["details"][0]
    assert tuple(first["green"].values()) == first_green
    assert tuple(first["yellow"].values()) == first_yellow
    assert tuple(second["green"].values()) == repeat_green
    assert tuple(second["yellow"].values()) == repeat_yellow
    assert tuple(seventh["yellow"].values()) == seventh_yellow
    assert first["before_potential"] == 6
    assert seventh["standard_acquisitions_before_min"] == 6


def test_prior_acquisitions_include_other_slots_and_before_filter(
    income_db, monkeypatch
):
    save(monkeypatch, 10)
    bind()
    emit(15, stars=4, slot=2)
    emit(20, stars=4, slot=1)
    result = query_rewards(start=20, end=21, slot=1)
    assert result["coverage"]["results"] == 1
    assert result["coverage"]["exact_certificate_results"] == 1
    assert result["certificates"]["green"] == {"min": 30, "max": 30}
    assert result["certificates"]["yellow"] == {"min": 0, "max": 0}


def test_reobserved_results_and_other_accounts_never_advance_current_account_count(
    income_db, monkeypatch
):
    save(monkeypatch, 10)
    bind()
    emit(12, stars=6)
    for at in range(13, 19):
        emit(at, stars=6, kind="result_reobserved")
        emit(at, stars=6, uid="another-player")
    emit(20, stars=6)
    result = query_rewards(start=20)
    assert result["coverage"]["results"] == 1
    assert result["details"][0]["standard_acquisitions_before_min"] == 1
    assert result["certificates"]["yellow"] == {"min": 10, "max": 15}


def test_backward_event_time_does_not_import_future_timestamp_acquisitions(
    income_db, monkeypatch
):
    save(monkeypatch, 10)
    bind()
    for at in range(100, 106):
        emit(at, stars=5)
    emit(50, stars=5)
    result = query_rewards(start=50, end=51)
    assert result["details"][0]["standard_acquisitions_before_min"] == 0
    assert result["certificates"]["yellow"] == {"min": 1, "max": 8}


@pytest.mark.parametrize(
    "stars,green,yellow",
    [(1, 1, 0), (2, 1, 0), (3, 5, 0), (4, 0, 1), (5, 0, 5), (6, 0, 10)],
)
def test_full_potential_token_value_stays_separate_from_certificate_income(
    income_db, monkeypatch, stars, green, yellow
):
    snapshot_id = save(monkeypatch, 10, {ROBOT: 5})
    bind()
    emit(20, stars=stars, baseline=snapshot_id)
    result = query_rewards()
    assert result["certificates"]["token_value"] == {
        "green": green,
        "yellow": yellow,
        "eligible_results": 1,
        "unknown_results": 0,
    }
    assert result["certificates"]["exchange_green"] is None
    assert result["certificates"]["exchange_yellow"] is None
    assert result["coverage"]["uncertain_certificate_results"] == 1


def test_post_result_snapshot_never_replaces_frozen_missing_baseline(
    income_db, monkeypatch
):
    save(monkeypatch, 10)
    bind()
    emit(20)
    save(monkeypatch, 30, {ROBOT: 5})
    result = query_rewards()
    assert result["details"][0]["before_potential"] is None
    assert result["coverage"]["results_with_baseline"] == 0
    assert result["certificates"]["token_value"]["unknown_results"] == 1


@pytest.mark.parametrize(
    "case", ["other-account", "future-observation", "future-recording", "future-source"]
)
def test_baseline_must_match_account_and_exist_before_result(
    income_db, monkeypatch, case
):
    save(monkeypatch, 10)
    bind()
    snapshot_id = save(
        monkeypatch,
        30 if case == "future-observation" else 15,
        {ROBOT: 5},
        uid="other" if case == "other-account" else UID,
        source_at=30 if case == "future-source" else 15,
        recorded_at=30 if case == "future-recording" else 15,
    )
    emit(20, baseline=snapshot_id)
    result = query_rewards()
    assert result["coverage"]["results_with_baseline"] == 0
    assert result["details"][0]["token_green"] is None


def test_observed_potential_changes_and_slot_estimates_are_distinct(
    income_db, monkeypatch
):
    save(monkeypatch, 10, {ROBOT: 0})
    bind()
    emit(15, slot=1)
    emit(20, slot=2)
    save(monkeypatch, 30, {ROBOT: 3})
    emit(35, slot=1)
    all_slots = query_rewards()
    first_slot = query_rewards(slot=1)
    assert all_slots["potential"]["observed_increase"] == 3
    assert first_slot["potential"]["observed_increase"] == 3
    assert all_slots["potential"]["estimated_recruitment_increase"] == 2
    assert first_slot["potential"]["estimated_recruitment_increase"] == 1
    assert all_slots["potential"]["estimated_robot_recruitment_increase"] == 2
    assert robot(first_slot)["recruitment_results"] == 2
    assert robot(first_slot)["first_potential"] == 1
    assert robot(first_slot)["last_potential"] == 4


def test_period_baseline_does_not_reintroduce_earlier_recruitments(
    income_db, monkeypatch
):
    save(monkeypatch, 10)
    bind()
    emit(15)
    save(monkeypatch, 30, {ROBOT: 2})
    result = query_rewards(start=20, end=31)
    assert result["coverage"]["snapshots"] == 1
    assert result["coverage"]["results"] == 0
    assert result["potential"]["observed_increase"] == 2
    assert result["potential"]["estimated_recruitment_increase"] == 0
    assert robot(result)["recruitment_results"] == 0


def test_first_ownership_is_separate_from_potential_upgrades(income_db, monkeypatch):
    save(monkeypatch, 10)
    bind()
    save(monkeypatch, 30, {ROBOT: 0, OTHER: 2})
    result = query_rewards()
    assert result["potential"]["new_operators"] == 1
    assert result["potential"]["observed_increase"] == 2
    assert robot(result, OTHER)["newly_owned"] is True
    assert robot(result, OTHER)["first_owned"] is False
    assert robot(result, OTHER)["last_potential"] == 3
    assert result["potential"]["estimated_recruitment_increase"] == 0


@pytest.mark.parametrize("rank", [None, 1])
def test_unknown_or_decreasing_potential_does_not_become_a_gain(
    income_db, monkeypatch, rank
):
    save(monkeypatch, 10, {ROBOT: 3})
    bind()
    emit(15)
    save(monkeypatch, 30, {ROBOT: rank})
    result = query_rewards()
    assert result["potential"]["observed_increase"] == 0
    assert result["potential"]["estimated_recruitment_increase"] == 0
    assert result["coverage"]["unknown_potential_intervals"] == 1
    assert robot(result)["unknown_intervals"] == 1


def test_same_source_time_conflicting_rosters_do_not_create_an_order(
    income_db, monkeypatch
):
    save(monkeypatch, 10)
    save(monkeypatch, 11, {ROBOT: 2}, source_at=10)
    bind()
    save(monkeypatch, 30, {ROBOT: 3})
    result = query_rewards()
    assert result["potential"]["observed_increase"] == 0
    assert result["coverage"]["unknown_potential_intervals"] == 1


def test_same_source_time_items_only_changes_do_not_add_potential_steps(
    income_db, monkeypatch
):
    save(monkeypatch, 10, items=[{"id": "4004", "count": 1}])
    save(monkeypatch, 11, source_at=10, items=[{"id": "4004", "count": 2}])
    bind()
    save(monkeypatch, 30, {ROBOT: 1})
    result = query_rewards()
    assert result["coverage"]["snapshots"] == 2
    assert result["coverage"]["unknown_potential_intervals"] == 0
    assert result["potential"]["observed_increase"] == 1


def test_late_old_source_does_not_manufacture_potential_progress(
    income_db, monkeypatch
):
    save(monkeypatch, 10)
    bind()
    save(monkeypatch, 20, {ROBOT: 3})
    save(monkeypatch, 30, {ROBOT: 2}, source_at=15)
    result = query_rewards()
    assert result["potential"]["observed_increase"] == 0
    assert result["coverage"]["unknown_potential_intervals"] >= 1


def test_disappearing_operator_is_not_newly_acquired_when_roster_recovers(
    income_db, monkeypatch
):
    save(monkeypatch, 10, {ROBOT: 3, OTHER: 0})
    bind()
    save(monkeypatch, 20, {OTHER: 0})
    save(monkeypatch, 30, {ROBOT: 3, OTHER: 0})
    emit(35)
    save(monkeypatch, 40, {ROBOT: 4, OTHER: 0})
    result = query_rewards()
    assert result["potential"]["new_operators"] == 0
    assert result["potential"]["observed_increase"] == 1
    assert robot(result)["unknown_intervals"] == 2
    assert robot(result)["newly_owned"] is False


def test_potential_rollback_recovery_cannot_be_counted_again(income_db, monkeypatch):
    save(monkeypatch, 10, {ROBOT: 3})
    bind()
    save(monkeypatch, 20, {ROBOT: 1})
    save(monkeypatch, 30, {ROBOT: 2})
    save(monkeypatch, 40, {ROBOT: 3})
    save(monkeypatch, 50, {ROBOT: 4})
    result = query_rewards(start=25)
    assert result["potential"]["observed_increase"] == 1
    assert robot(result)["unknown_intervals"] == 2
    assert robot(result)["last_potential"] == 5


def test_same_time_baseline_conflict_does_not_guess_token_value(income_db, monkeypatch):
    baseline = save(monkeypatch, 10, {ROBOT: 5})
    save(monkeypatch, 11, {ROBOT: 0}, source_at=10)
    bind()
    emit(20, baseline=baseline)
    result = query_rewards()
    assert result["coverage"]["results_with_baseline"] == 0
    assert result["certificates"]["token_value"]["eligible_results"] == 0


def test_details_are_bounded_without_truncating_totals(income_db, monkeypatch):
    save(monkeypatch, 10)
    bind()
    for at in range(20, 80):
        emit(at, stars=3)
    result = query_rewards()
    assert result["coverage"]["results"] == 60
    assert len(result["details"]) == 50
    assert result["coverage"]["details_truncated"] is True
    assert result["details"][0]["occurred_at"] == 79
    assert result["certificates"]["green"] == {"min": 295, "max": 300}
    assert result["coverage"]["exact_certificate_results"] == 59


def test_exclusive_end_excludes_snapshot_and_result_at_boundary(income_db, monkeypatch):
    save(monkeypatch, 10)
    bind()
    emit(20)
    save(monkeypatch, 20, {ROBOT: 1})
    result = query_rewards(end=20)
    assert result["coverage"]["results"] == 0
    assert result["coverage"]["snapshots"] == 1
    assert result["potential"]["observed_increase"] == 0
