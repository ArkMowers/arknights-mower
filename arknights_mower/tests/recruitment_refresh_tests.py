"""Offline office-refresh accounting through persisted observations and uses."""

import json
from uuid import uuid4

import pytest

from arknights_mower.solvers import record
from arknights_mower.utils import recruitment_actions
from arknights_mower.utils.recruitment_refresh import (
    query_refresh_statistics,
    save_refresh_observation,
)
from arknights_mower.utils.recruitment_snapshot import get_account_binding
from arknights_mower.utils.recruitment_statistics import query_statistics


def observe(at, available, remaining=None, *, progress=None, **extra):
    return save_refresh_observation(
        available=available,
        remaining_seconds=remaining,
        observed_at=at,
        progress_percent=progress,
        source=extra.pop("source", "office"),
        **extra,
    )


def spend(at, slot=1, *, confirmed=True):
    with record._conn() as connection:
        binding = get_account_binding(connection)
        payload = {"account_binding_id": binding["binding_id"]} if binding else {}
        connection.execute(
            "INSERT INTO recruitment_event (event_id,schema_version,kind,slot,run_id,"
            "occurred_at,payload_json,source,link_status,account_uid,server) "
            "VALUES (?,1,'refresh_confirmed',?,'office-test',?,?,'mower',?,?,?)",
            (
                uuid4().hex,
                slot,
                at,
                json.dumps(payload),
                "same_run" if confirmed else "recovered_unverified",
                binding["account_uid"] if binding else None,
                binding["channel_id"] if binding else None,
            ),
        )
        connection.commit()


def bind(uid, epoch):
    with record._conn() as connection:
        connection.execute(
            "INSERT OR REPLACE INTO recruitment_account_binding "
            "(id,account_uid,channel_id,bound_at,binding_id) VALUES (1,?,'1',0,?)",
            (uid, epoch),
        )
        connection.commit()


def test_empty_refresh_history_has_unknown_recovery_and_current(income_db):
    result = query_refresh_statistics()
    assert result["latest"] is None
    assert result["recovered_count"] is None
    assert result["estimated_full_seconds"] is None
    assert result["estimated_missed_refreshes"] is None
    assert result["coverage"]["observations"] == 0


def test_counter_capacity_survives_snapshot_and_limits_recovery(income_db):
    from arknights_mower.utils.recruitment_actions import snapshot

    observe(1000, 0, 50, progress=50, capacity=1)
    observe(1100, 1, capacity=1)
    assert snapshot()["office"]["capacity"] == 1
    result = query_refresh_statistics()
    assert result["latest"]["capacity"] == 1
    assert result["estimated_full_seconds"] == 50
    assert result["estimated_missed_refreshes"] == 0.5
    observe(1200, 1, 30, capacity=2)
    changed = query_refresh_statistics()
    assert changed["estimated_full_seconds"] == 50
    assert changed["latest"]["estimated_cycle_seconds"] is None
    assert changed["coverage"]["unestimated_intervals"] == 1
    assert changed["coverage"]["recovery_intervals"] == 2
    with pytest.raises(ValueError):
        observe(1300, 2, capacity=1)


def test_legacy_observation_keeps_original_capacity(income_db, monkeypatch):
    observe(1000, 3)
    with record._conn() as connection:
        connection.execute(
            "ALTER TABLE recruitment_refresh_observation DROP COLUMN capacity"
        )
        connection.commit()
    monkeypatch.setattr(record, "_tables_created", False)
    assert query_refresh_statistics()["latest"]["capacity"] == 3
    observe(1100, 2, capacity=2)
    assert query_refresh_statistics()["latest"]["capacity"] == 2


def test_real_office_values_persist_and_recruit_observation_retains_office_context(
    income_db,
):
    observe(1000, 0, 19063, progress=44, operators=["梓兰"])
    observe(1060, 0, 19003, source="recruit")

    current = query_refresh_statistics(start=1, end=2)["latest"]

    assert current["available"] == 0
    assert current["progress_percent"] is None
    assert current["remaining_seconds"] == 19003
    assert current["next_refresh_at"] == 20063
    assert current["estimated_cycle_seconds"] == pytest.approx(19063 / 0.56)
    assert current["operators"] == ["梓兰"]
    assert current["office_observation"]["progress_percent"] == 44
    assert current["office_observation"]["observed_at"] == 1000


def test_current_counter_requires_a_read_after_a_confirmed_use(income_db):
    def check_counter(expected):
        for reading in (
            recruitment_actions.snapshot()["office"],
            query_refresh_statistics()["latest"],
        ):
            assert (reading["available"] if reading else None) == expected

    bind("one", "one-a")
    observe(1000, 1, 300)
    bind("two", "two-a")
    spend(1100)
    bind("one", "one-a")
    check_counter(1)
    spend(1150, confirmed=False)
    check_counter(1)
    spend(1200, slot=3)
    check_counter(None)
    observe(1200, 0, 100)
    check_counter(0)
    assert query_refresh_statistics()["spent_count"] == 1


def test_balance_counts_recovery_even_when_refresh_was_used_between_visits(income_db):
    observe(1000, 1, 300, progress=50)
    spend(1200)
    observe(1600, 1, 300, progress=50)

    result = query_refresh_statistics()

    assert result["recovered_count"] == 1
    assert result["spent_count"] == 1
    assert result["estimated_full_seconds"] == 0
    assert result["estimated_missed_refreshes"] == 0


def test_full_time_starts_at_predicted_recovery_and_ends_at_observed_use(income_db):
    observe(1000, 2, 300, progress=50)
    observe(2200, 3)
    spend(2400)
    observe(2500, 2, 500, progress=17)

    result = query_refresh_statistics()

    assert result["recovered_count"] == 1
    assert result["estimated_full_seconds"] == 1100
    assert result["estimated_missed_refreshes"] == pytest.approx(1100 / 600)
    assert result["coverage"]["estimated_intervals"] == 2


def test_refresh_filter_clips_full_time_but_assigns_balance_to_later_reading(income_db):
    observe(1000, 2, 300, progress=50)
    observe(2200, 3)

    early = query_refresh_statistics(start=1200, end=1800)
    later = query_refresh_statistics(start=1800, end=2300)

    assert early["recovered_count"] is None
    assert early["estimated_full_seconds"] == 500
    assert later["recovered_count"] == 1
    assert later["estimated_full_seconds"] == 400
    assert early["latest"]["available"] == later["latest"]["available"] == 3


def test_recovery_spans_staffing_change_but_new_speed_applies_after_observation(
    income_db,
):
    observe(1000, 1, 300, progress=50, operators=["梓兰"])
    observe(2000, 2, 150, progress=50, operators=["伊桑"], staffing_changed=True)
    observe(2600, 3, operators=["伊桑"])

    result = query_refresh_statistics()

    assert result["recovered_count"] == 2
    assert result["coverage"]["unestimated_intervals"] == 1
    assert result["estimated_full_seconds"] == 450
    assert result["estimated_missed_refreshes"] == pytest.approx(1.5)
    assert result["latest"]["estimated_cycle_seconds"] == 300


def test_source_change_does_not_reset_office_speed(income_db):
    observe(1000, 2, 300, progress=50, operators=["梓兰"])
    observe(1100, 2, 200, source="recruit")
    observe(2200, 3, source="recruit")

    result = query_refresh_statistics()

    assert result["estimated_full_seconds"] == 900
    assert result["latest"]["operators"] == ["梓兰"]
    assert result["latest"]["estimated_cycle_seconds"] == 600


def test_multiple_recovery_cycles_reach_capacity_before_the_next_visit(income_db):
    observe(1000, 0, 450, progress=25)
    observe(3000, 3)

    result = query_refresh_statistics()

    assert result["recovered_count"] == 3
    assert result["estimated_full_seconds"] == 350
    assert result["estimated_missed_refreshes"] == pytest.approx(350 / 600)


def test_observed_new_rate_does_not_rewrite_previous_interval(income_db):
    observe(1000, 1, 300, progress=50, operators=["梓兰"])
    observe(2000, 2, 100, progress=50, operators=["梓兰"])

    result = query_refresh_statistics()

    assert result["recovered_count"] == 1
    assert result["estimated_full_seconds"] is None
    assert result["coverage"]["unestimated_intervals"] == 1
    assert result["latest"]["estimated_cycle_seconds"] == 200


def test_countdown_disagreement_skips_full_time_estimate(income_db):
    observe(1000, 0, 300, progress=50)
    observe(1100, 0, 400, source="recruit")

    result = query_refresh_statistics()

    assert result["recovered_count"] == 0
    assert result["estimated_full_seconds"] is None
    assert result["coverage"]["unestimated_intervals"] == 1


@pytest.mark.parametrize("start", [None, 2000])
def test_changed_countdown_invalidates_old_period_before_later_full_observation(
    income_db, start
):
    observe(1000, 1, 300, progress=50)
    observe(1100, 1, 900, source="recruit")
    observe(5000, 3, source="recruit")

    result = query_refresh_statistics(start=start)

    assert result["recovered_count"] == 2
    assert result["estimated_full_seconds"] is None
    assert result["latest"]["estimated_cycle_seconds"] is None


def test_missing_countdown_preserves_known_cycle_for_later_observations(income_db):
    observe(1000, 1, 300, progress=50)
    observe(1100, 1, None, source="recruit")
    observe(1200, 1, 100, source="recruit")

    current = query_refresh_statistics()

    assert current["latest"]["estimated_cycle_seconds"] == 600
    assert current["coverage"]["unestimated_intervals"] == 1

    observe(2000, 3, source="recruit")
    later = query_refresh_statistics()

    assert later["recovered_count"] == 2
    assert later["estimated_full_seconds"] == 100
    assert later["estimated_missed_refreshes"] == pytest.approx(100 / 600)
    assert later["latest"]["estimated_cycle_seconds"] == 600


def test_one_known_recovery_can_reach_capacity_without_a_cycle_estimate(income_db):
    observe(1000, 2, 300, source="recruit")
    observe(2000, 3, source="recruit")

    result = query_refresh_statistics()

    assert result["recovered_count"] == 1
    assert result["estimated_full_seconds"] == 700
    assert result["estimated_missed_refreshes"] is None


def test_stock_drop_without_confirmed_use_is_not_zero_recovery_or_full_time(income_db):
    observe(1000, 3)
    spend(1200, confirmed=False)
    observe(1500, 1, 300)

    result = query_refresh_statistics()

    assert result["recovered_count"] is None
    assert result["estimated_full_seconds"] is None
    assert result["spent_count"] == 0


def test_full_time_can_be_estimated_without_inventing_recovery_speed(income_db):
    observe(1000, 3)
    observe(2000, 3)

    result = query_refresh_statistics()

    assert result["recovered_count"] == 0
    assert result["estimated_full_seconds"] == 1000
    assert result["estimated_missed_refreshes"] is None


def test_account_binding_and_rebinding_keep_separate_intervals(income_db):
    bind("one", "one-a")
    observe(1000, 1, 300, progress=50)
    bind("two", "two-a")
    observe(1200, 3)
    bind("one", "one-b")
    observe(1500, 2, 300, progress=50)

    result = query_refresh_statistics()

    assert result["account_bound"] is True
    assert result["coverage"]["observations"] == 2
    assert result["recovered_count"] is None
    assert result["latest"]["available"] == 2


def test_no_binding_reads_unbound_history_instead_of_last_bound_account(income_db):
    observe(1000, 3)
    bind("one", "one-a")
    observe(1200, 1, 300, progress=50)
    with record._conn() as connection:
        connection.execute("DELETE FROM recruitment_account_binding")
        connection.commit()
    assert query_refresh_statistics()["latest"] is None
    observe(1500, 2, 100)
    result = query_refresh_statistics()
    assert result["latest"]["available"] == 2
    assert result["recovered_count"] is None


def test_bound_game_event_breaks_two_unbound_office_observations(income_db):
    observe(1000, 3)
    bind("one", "one-a")
    spend(1200)
    with record._conn() as connection:
        connection.execute("DELETE FROM recruitment_account_binding")
        connection.commit()
    observe(1500, 3)

    result = query_refresh_statistics()

    assert result["latest"]["available"] == 3
    assert result["recovered_count"] is None
    assert result["estimated_full_seconds"] is None


def test_clock_rollback_breaks_intervals_until_observation_time_catches_up(income_db):
    observe(1000, 3)
    observe(2000, 3)
    observe(1500, 3)
    observe(2500, 3)
    observe(3000, 3)

    result = query_refresh_statistics()

    assert result["estimated_full_seconds"] == 1500
    assert result["coverage"]["estimated_intervals"] == 2
    assert result["latest"]["observed_at"] == 3000


def test_current_reading_does_not_project_history_after_last_visit(income_db):
    observe(1000, 2, 300, progress=50)
    result = query_refresh_statistics(start=500, end=10000)
    assert result["latest"]["next_refresh_at"] == 1300
    assert result["estimated_full_seconds"] is None
    assert result["recovered_count"] is None


def test_statistics_slot_filter_keeps_shared_refresh_history(income_db):
    observe(1000, 2, 300, progress=50)
    spend(1100, slot=4)
    observe(1600, 2, 300, progress=50)

    first = query_statistics(start=1000, end=2000, slot=1)["office"]
    fourth = query_statistics(start=1000, end=2000, slot=4)["office"]

    assert first == fourth
    assert first["recovered_count"] == 1
    assert first["spent_count"] == 1


@pytest.mark.parametrize("value", [-1, 4, True])
def test_invalid_refresh_count_is_not_saved(income_db, value):
    with pytest.raises(ValueError):
        observe(1000, value)
    assert query_refresh_statistics()["coverage"]["observations"] == 0
