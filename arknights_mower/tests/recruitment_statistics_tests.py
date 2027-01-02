"""Offline, independently counted cohorts for recruitment statistics."""

import hashlib
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from arknights_mower.data import recruit_agent
from arknights_mower.solvers import record
from arknights_mower.utils.recruitment_record import RecruitmentRecorder
from arknights_mower.utils.recruitment_statistics import query_statistics

A = ["近战位", "防护", "治疗", "输出", "重装干员"]
B = ["近战位", "特种干员", "快速复活", "防护", "输出"]
C = ["高级资深干员", "资深干员", "支援机械", "近战位", "输出"]


def writer(run="one", at=1000, fingerprint="test-pool"):
    return RecruitmentRecorder(run, clock=lambda: at, data_fingerprint=fingerprint)


def observe(recorder, slot, names=A, star=4, combos=None):
    group_id = recorder.observe_tags(
        slot, {name: (index * 10, 10) for index, name in enumerate(names)}
    )
    if combos is None:
        combos = [{"tags": [names[0]], "stars": star, "char_ids": []}]
    recorder.record_decision(
        slot, "calculated", expected_star=star, combinations=combos
    )
    return group_id


def recruit(recorder, slot=1, selected=None, expected=4, stars=3, operator_tags=None):
    selected = ["治疗", "重装干员"] if selected is None else selected
    recorder.request_start(slot, selected, 540, expected_star=expected)
    recorder.observe_slot(slot, "recruiting")
    recorder.observe_slot(slot, "completed")
    recorder.request_collection(slot)
    recorder.observe_result(
        slot, "char_121_lava", "炎熔", stars, 0.97, operator_tags=operator_tags
    )


def by_tag(result, name):
    return next(tag for tag in result["tags"] if tag["tag"] == name)


def test_empty_samples_are_unknown_rates_and_fixed_four_slots(income_db):
    result = query_statistics()
    assert result["summary"]["results"] == 0
    assert result["coverage"]["complete_tag_groups"] == 0
    assert [row["slot"] for row in result["slots"]] == [1, 2, 3, 4]
    assert all(row["rate"] is None for row in result["tags"])
    assert all(row["rate"] is None for row in result["summary"]["stars"])
    assert result["outcomes"]["suspected_drop_rate"] is None
    assert result["unavailable"] == []
    assert result["slot_usage"]["total"]["observed_seconds"] == 0
    assert result["slot_usage"]["total"]["utilization_rate"] is None


def test_daily_tag_counts_and_recent_groups_use_the_same_deduplicated_samples(
    income_db,
):
    first = observe(writer(), 1, A)
    observe(writer("repeat", 2000), 1, A)
    second = observe(writer("later", 90000), 2, B)
    result = query_statistics()
    days = result["daily"]["days"]
    assert [d["tag_counts"]["近战位"] for d in days] == [1, 1]
    assert all(sum(d["tag_counts"].values()) == 5 * d["tag_groups"] for d in days)
    assert "治疗" not in days[1]["tag_counts"]
    melee = next(row for row in result["tags"] if row["tag"] == "近战位")
    assert [r["tag_group_id"] for r in melee["records"]] == [second, first]
    filtered = query_statistics(slot=1)
    assert sum(d["tag_counts"].get("近战位", 0) for d in filtered["daily"]["days"]) == 1


def test_tag_history_paginates_all_matches_newest_first(income_db):
    from arknights_mower.utils.recruitment_statistics import query_tag_groups

    ids = [
        observe(writer(f"group-{i}", 1000 + i * 300), 1, B if i % 2 else A)
        for i in range(21)
    ]
    through = query_statistics()["tag_history"]["through"]
    first = query_tag_groups("近战位", through)["groups"]
    second = query_tag_groups("近战位", through, offset=20)["groups"]
    assert len(first) == 20
    assert [row["tag_group_id"] for row in first + second] == ids[::-1]


def test_tag_history_pages_keep_the_snapshot_and_count_older_days(income_db):
    from arknights_mower.utils.recruitment_statistics import query_tag_groups

    first = observe(writer(), 1, A)
    observe(writer("repeat", 2000), 1, A)
    second = observe(writer("later", 100 * 86400), 2, B)
    history = query_statistics()["tag_history"]
    assert not history["truncated"]
    assert list(history["earlier_days"].values()) == [
        {"tag_groups": 1, "tag_counts": dict.fromkeys(A, 1)}
    ]
    observe(writer("new", 101 * 86400), 3, A)

    def read(**kwargs):
        return [
            g["tag_group_id"]
            for g in query_tag_groups("近战位", history["through"], **kwargs)["groups"]
        ]

    assert read() == [second, first]
    assert read(offset=1) == [first]
    assert read(slot=2) == [second]
    assert read(start=1500) == [second]
    assert read(end=100 * 86400) == [first]


def test_tag_groups_deduplicate_before_rates_with_independent_slot_denominators(
    income_db,
):
    first = writer()
    observe(first, 1)
    first.observe_tags(1, {name: (index * 10, 10) for index, name in enumerate(A)})
    writer("resumed", 2000).observe_tags(
        1, {name: (index * 10, 10) for index, name in enumerate(A)}
    )
    first.request_refresh(1)
    first.confirm_refresh(1)
    observe(first, 1)
    observe(first, 2, B)

    result = query_statistics()

    assert result["coverage"]["complete_tag_groups"] == 3
    assert result["coverage"]["confirmed_new_groups"] == 1
    assert result["coverage"]["reobserved_tag_groups"] == 1
    assert result["slots"][0]["complete_tag_groups"] == 2
    assert result["slots"][1]["complete_tag_groups"] == 1
    treatment = by_tag(result, "治疗")
    assert treatment["count"] == 2
    assert treatment["rate"] == pytest.approx(2 / 3)
    assert [row["rate"] for row in treatment["slots"]] == [1, 0, None, None]
    assert treatment["source_counts"] == {
        "first_seen": 1,
        "after_collection": 0,
        "after_refresh": 1,
        "unknown": 0,
    }
    assert sum(row["rate"] for row in result["tags"]) == pytest.approx(5)
    assert by_tag(result, "高级资深干员")["count"] == 0


def test_later_reobservation_does_not_move_old_group_inside_date_range(income_db):
    observe(writer("old", 1000), 1)
    observe(writer("new", 2000), 1)

    result = query_statistics(start=1500, end=2500)

    assert result["coverage"]["complete_tag_groups"] == 0
    assert result["coverage"]["reobserved_tag_groups"] == 1
    assert by_tag(result, "治疗")["rate"] is None


def test_pair_and_rare_intervals_use_group_ordinals_not_recognition_count(income_db):
    recorder = writer()
    observe(
        recorder,
        1,
        C,
        1,
        [
            {"tags": ["支援机械"], "stars": 1, "char_ids": []},
            {"tags": ["资深干员"], "stars": 5, "char_ids": []},
            {"tags": ["高级资深干员"], "stars": 6, "char_ids": []},
        ],
    )
    observe(recorder, 1, A)
    observe(recorder, 2, B)
    observe(
        recorder,
        1,
        C,
        1,
        [
            {"tags": ["支援机械"], "stars": 1, "char_ids": []},
            {"tags": ["资深干员"], "stars": 5, "char_ids": []},
            {"tags": ["高级资深干员"], "stars": 6, "char_ids": []},
        ],
    )

    result = query_statistics()

    top = next(row for row in result["rare"] if row["tag"] == "高级资深干员")
    assert top["count"] == 2 and top["rate"] == 0.5
    assert top["average_interval"] == 3
    assert top["max_dry_groups"] == 2
    assert top["groups_since_last"] == 0
    assert result["slots"][0]["rare"][0]["average_interval"] == 2
    assert result["guarantees"]["star_counts"]["6"] == 2
    assert result["guarantees"]["robot_four_plus_groups"] == 2
    assert result["guarantees"]["top_senior_together_groups"] == 2
    assert result["guarantees"]["multiple_combinations_groups"] == 2
    pair = next(
        row for row in result["pairs"] if set(row["tags"]) == {"高级资深干员", "输出"}
    )
    assert pair["count"] == 2 and pair["rate"] == 0.5
    if pair["tags"][0] == "输出":
        assert pair["conditional_left_rate"] == 0.5
        assert pair["conditional_right_rate"] == 1
    else:
        assert pair["conditional_left_rate"] == 1
        assert pair["conditional_right_rate"] == 0.5


def test_refresh_comparison_uses_before_after_snapshots_and_keeps_unpaired(income_db):
    recorder = writer()
    observe(recorder, 1, A, 3)
    recorder.request_refresh(1)
    recorder.confirm_refresh(1)
    observe(recorder, 1, B, 4)
    recorder.request_refresh(1)
    recorder.confirm_refresh(1)
    observe(recorder, 1, C, 6)
    recorder.request_refresh(1)
    recorder.confirm_refresh(1)

    result = query_statistics()

    assert result["refresh"]["confirmed"] == 3
    assert result["refresh"]["paired"] == 2
    assert result["refresh"]["unpaired"] == 1
    assert result["refresh"]["improved"] == 2
    assert result["refresh"]["four_plus_after"] == 2
    assert result["refresh"]["five_plus_after"] == 1
    assert result["refresh"]["top_after"] == 1
    assert result["refresh"]["refreshes_per_four_plus"] == 1


def test_refresh_uses_only_later_events_even_if_clock_moves_back(income_db):
    at = [1000]
    recorder = RecruitmentRecorder("one", clock=lambda: at[0])
    observe(recorder, 1, A, 3)
    at[0] = 2000
    recorder.request_refresh(1)
    recorder.confirm_refresh(1)
    # An inconsistent older link cannot identify the tags shown after confirmation.
    with record._conn() as connection:
        connection.execute(
            "UPDATE recruitment_event SET link_status='same_run',"
            "payload_json=json_set(payload_json,'$.refresh_event_id',"
            "(SELECT event_id FROM recruitment_event WHERE kind='refresh_confirmed')) "
            "WHERE kind='tags_observed'"
        )
        connection.commit()
    assert query_statistics(start=2000, end=2100)["refresh"]["unpaired"] == 1

    at[0] = 1500
    observe(recorder, 1, B, 4)
    result = query_statistics(start=2000, end=2100)
    assert result["refresh"]["paired"] == 1
    assert result["refresh"]["improved"] == 1
    assert result["coverage"]["complete_tag_groups"] == 0


def test_refresh_pairs_are_read_together_and_scoped_to_the_confirmation(
    income_db, monkeypatch
):
    at = [1000]
    recorder = RecruitmentRecorder("one", clock=lambda: at[0])
    for slot in (1, 2):
        observe(recorder, slot, A, 3)
        recorder.request_refresh(slot)
        recorder.confirm_refresh(slot)
    at[0] = 2000
    observe(recorder, 1, B, 4)
    observe(recorder, 2, C, 6)
    recorder.request_refresh(1)
    recorder.confirm_refresh(1)
    observe(recorder, 1, C, 6)

    with record._conn() as connection, monkeypatch.context() as patch:
        statements = []
        connection.set_trace_callback(statements.append)
        patch.setattr(record, "_conn", lambda: connection)
        refresh = query_statistics(start=1000, end=1500)["refresh"]
    assert refresh["confirmed"] == refresh["paired"] == 2
    assert refresh["five_plus_after"] == 1
    assert len([sql for sql in statements if "refresh_event_id" in sql]) == 1
    first = query_statistics(slot=1, end=1500)["refresh"]
    assert first["confirmed"] == first["paired"] == 1
    assert first["four_plus_after"] == 1
    assert first["five_plus_after"] == 0


def test_result_pairing_and_drop_exposures_can_use_start_before_range(income_db):
    at = [1000]
    recorder = RecruitmentRecorder(
        "one", clock=lambda: at[0], data_fingerprint="old-pool"
    )
    observe(recorder, 1)
    recorder.request_start(1, ["治疗", "重装干员"], 540, expected_star=4)
    recorder.observe_slot(1, "recruiting")
    at[0] = 40000
    recorder.observe_result(
        1,
        "char_121_lava",
        "炎熔",
        3,
        0.97,
        operator_tags=["术师干员", "远程位", "群攻"],
    )

    result = query_statistics(start=30000, end=50000)

    assert result["summary"]["starts"] == 0
    assert result["summary"]["results"] == 1
    assert result["outcomes"]["paired"] == 1
    assert result["outcomes"]["suspected_drop_results"] == 1
    assert result["outcomes"]["four_plus_to_three"] == 1
    assert result["outcomes"]["drop_eligible_results"] == 1
    treatment = by_tag(result, "治疗")
    assert treatment["count"] == treatment["selected_count"] == 0
    assert treatment["drop_exposures"] == 1
    assert treatment["suspected_dropped_count"] == 1
    assert treatment["suspected_drop_rate"] == 1


def test_unpaired_and_reobserved_results_do_not_become_no_guarantee_wins(income_db):
    observe(writer("old"), 1)
    recorder = writer("new", 5000)
    recorder.observe_result(1, "char_121_lava", "炎熔", 5, 0.98)
    writer("restart", 6000).observe_result(1, "char_121_lava", "炎熔", 5, 0.98)

    result = query_statistics()

    assert result["summary"]["results"] == 1
    assert result["outcomes"]["unpaired"] == 1
    assert result["outcomes"]["reobserved"] == 1
    assert result["outcomes"]["paired"] == result["outcomes"]["no_guarantee_five"] == 0
    assert result["summary"]["stars"][4]["rate"] == 1


def test_no_guarantee_win_rate_uses_only_eligible_selected_guarantees(income_db):
    first = writer()
    observe(first, 1, A, 3)
    recruit(first, selected=[], expected=3, stars=4)
    second = writer("second")
    observe(second, 2, B, 4)
    recruit(
        second,
        slot=2,
        selected=["快速复活"],
        expected=4,
        stars=4,
        operator_tags=["快速复活", "近战位", "特种干员"],
    )

    result = query_statistics()

    assert result["outcomes"]["paired"] == 2
    assert result["outcomes"]["non_guarantee_samples"] == 1
    assert result["outcomes"]["no_guarantee_four"] == 1
    assert result["outcomes"]["no_guarantee_four_rate"] == 1
    assert result["outcomes"]["above_guarantee"] == 1


@pytest.mark.parametrize("same_fingerprint", [False, True])
def test_historical_drop_assessment_requires_matching_pool_when_snapshot_missing(
    income_db, same_fingerprint
):
    fingerprint = hashlib.sha256(
        json.dumps(recruit_agent, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()
    recorder = writer(fingerprint=fingerprint if same_fingerprint else "another-pool")
    observe(recorder, 1)
    recruit(recorder, selected=["术师干员"], expected=3, stars=3)

    result = query_statistics()

    assert result["outcomes"]["drop_eligible_results"] == int(same_fingerprint)
    assert result["outcomes"]["drop_unknown_results"] == int(not same_fingerprint)
    assert result["outcomes"]["suspected_drop_results"] == 0


def test_dependencies_use_saved_subcombinations_and_known_nine_hour_empty_baseline(
    income_db,
):
    recorder = writer()
    observe(
        recorder,
        1,
        A,
        4,
        [
            {"tags": ["治疗", "重装干员"], "stars": 4, "char_ids": []},
            {"tags": ["治疗"], "stars": 3, "char_ids": []},
            {"tags": ["重装干员"], "stars": 3, "char_ids": []},
        ],
    )
    recorder.request_start(1, ["重装干员", "治疗"], 540, expected_star=4)
    recorder.observe_slot(1, "recruiting")
    second = writer("second")
    observe(second, 2, B, 4, [{"tags": ["快速复活"], "stars": 4, "char_ids": []}])

    result = query_statistics()

    combo = next(
        row for row in result["guarantees"]["dependencies"] if len(row["tags"]) == 2
    )
    assert set(combo["critical_tags"]) == {"治疗", "重装干员"}
    assert combo["selected_count"] == 1
    assert [row["stars"] for row in combo["removals"]] == [3, 3]
    single = next(
        row
        for row in result["guarantees"]["dependencies"]
        if row["tags"] == ["快速复活"]
    )
    assert single["removals"][0]["stars"] is None
    assert single["critical_tags"] == []


def test_group_cohort_later_actions_outside_window_remain_unfinished(income_db):
    observe(
        writer("one", 1000),
        1,
        C,
        6,
        [
            {"tags": ["高级资深干员"], "stars": 6, "char_ids": ["historical-single"]},
        ],
    )
    recorder = writer("one", 2000)
    recruit(
        recorder,
        selected=["高级资深干员"],
        expected=6,
        stars=6,
        operator_tags=["高级资深干员"],
    )

    result = query_statistics(start=500, end=1500)

    assert result["opportunities"]["started_groups"] == 0
    assert result["opportunities"]["unknown_groups"] == 1
    dependency = result["guarantees"]["dependencies"][0]
    assert dependency["count"] == 1
    assert dependency["selected_count"] == 0
    assert dependency["removals"][0]["stars"] == 3
    top = next(item for item in result["rare"] if item["tag"] == "高级资深干员")
    assert top["records"][0]["selected_tags"] is None
    assert top["records"][0]["result"] is None


def test_manual_retention_and_started_opportunity_are_not_double_counted(income_db):
    recorder = writer()
    observe(recorder, 1, C, 6)
    recorder.record_decision(1, "manual_rare_tag", 6)
    observe(recorder, 2, A, 4)
    recruit(
        recorder,
        slot=2,
        selected=["治疗", "重装干员"],
        expected=4,
        stars=4,
        operator_tags=["治疗", "重装干员"],
    )

    result = query_statistics()

    assert result["opportunities"] == {
        "four_plus_groups": 2,
        "started_groups": 1,
        "manual_retained_groups": 1,
        "result_groups": 1,
        "unknown_groups": 0,
    }


def test_global_totals_are_not_cut_to_the_ninety_day_chart(income_db):
    now = datetime(2026, 10, 28, tzinfo=timezone.utc)
    observe(writer("early", (now - timedelta(days=150)).timestamp()), 1, A)
    observe(writer("recent", now.timestamp()), 2, B)

    result = query_statistics()

    assert result["summary"]["complete_tag_groups"] == 2
    assert len(result["daily"]["days"]) == 90
    assert result["daily"]["truncated"] is True
    assert sum(row["tag_groups"] for row in result["daily"]["days"]) == 1


def test_slot_filter_keeps_zero_sample_slots_unknown(income_db):
    observe(writer(), 1, A)
    observe(writer(), 2, B)
    result = query_statistics(slot=2)
    assert result["coverage"]["complete_tag_groups"] == 1
    assert result["slots"][0]["complete_tag_groups"] == 0
    assert result["slots"][1]["complete_tag_groups"] == 1
    assert by_tag(result, "快速复活")["rate"] == 1
    assert by_tag(result, "治疗")["rate"] == 0


def test_half_open_midnight_interval_has_two_days_and_correct_daily_average(income_db):
    local = timezone(timedelta(hours=8))
    start = datetime(2026, 10, 1, tzinfo=local).timestamp()
    end = datetime(2026, 10, 3, tzinfo=local).timestamp()
    first = writer("first", start)
    observe(first, 1)
    recruit(first, operator_tags=["治疗", "重装干员"])
    second = writer("second", start + 86400)
    observe(second, 2)
    recruit(second, slot=2, operator_tags=["治疗", "重装干员"])
    observe(writer("outside", end), 3, B)

    result = query_statistics(start=start, end=end)

    assert [row["date"] for row in result["daily"]["days"]] == [
        "2026-10-01",
        "2026-10-02",
    ]
    assert result["summary"]["period_days"] == 2
    assert result["summary"]["daily_starts"] == 1
    assert result["slots"][0]["daily_starts"] == 0.5
    assert result["slots"][1]["daily_starts"] == 0.5
    assert result["slots"][2]["daily_starts"] is None


def test_guarantee_rate_denominator_excludes_groups_without_calculation(income_db):
    recorder = writer()
    observe(recorder, 1, A, 4)
    recorder.observe_tags(2, {name: (index, 10) for index, name in enumerate(B)})

    result = query_statistics()

    assert result["summary"]["complete_tag_groups"] == 2
    assert result["summary"]["known_guarantee_groups"] == 1
    assert result["summary"]["four_plus_rate"] == 1
    assert result["slots"][0]["four_plus_rate"] == 1
    assert result["slots"][1]["four_plus_rate"] is None


def test_refresh_observed_gains_do_not_require_before_calculation(income_db):
    recorder = writer()
    recorder.observe_tags(1, {name: (index, 10) for index, name in enumerate(A)})
    recorder.request_refresh(1)
    recorder.confirm_refresh(1)
    observe(recorder, 1, C, 6)

    result = query_statistics()["refresh"]

    assert result["confirmed"] == 1
    assert result["paired"] == 0
    assert result["unpaired"] == 1
    assert result["after_tags_samples"] == result["after_guarantee_samples"] == 1
    assert result["top_after"] == result["senior_after"] == 1
    assert result["four_plus_after"] == result["five_plus_after"] == 1
    assert result["top_after_rate"] == result["four_plus_after_rate"] == 1
    assert result["improved_rate"] is None


def test_empty_operator_snapshot_is_unknown_rather_than_all_tags_dropped(income_db):
    recorder = writer()
    observe(recorder, 1)
    recruit(recorder, operator_tags=[])

    result = query_statistics()

    assert result["outcomes"]["drop_unknown_results"] == 1
    assert result["outcomes"]["drop_eligible_results"] == 0
    assert result["outcomes"]["suspected_drop_results"] == 0
    assert by_tag(result, "治疗")["drop_exposures"] == 0


def test_rare_history_preserves_saved_singleton_locks_and_reliable_result(income_db):
    recorder = writer()
    observe(
        recorder,
        1,
        C,
        6,
        [
            {
                "tags": ["高级资深干员", "近战位"],
                "stars": 6,
                "char_ids": ["historic-only-id"],
            },
            {"tags": ["高级资深干员"], "stars": 6, "char_ids": ["first", "second"]},
            {"tags": ["资深干员"], "stars": 5, "char_ids": ["char_121_lava"]},
        ],
    )
    recruit(
        recorder,
        selected=["高级资深干员", "近战位"],
        expected=6,
        stars=6,
        operator_tags=["高级资深干员", "近战位"],
    )
    recorder.observe_tags(2, {name: (index, 10) for index, name in enumerate(C)})
    observe(
        recorder,
        3,
        C,
        6,
        [{"tags": ["高级资深干员"], "stars": 6, "char_ids": ["a", "b"]}],
    )

    result = query_statistics()
    top = next(item for item in result["rare"] if item["tag"] == "高级资深干员")
    rows = {row["slot"]: row for row in top["records"]}
    assert rows[1]["calculation_known"] is True
    assert rows[1]["locked_operators"] == [
        {
            "char_id": "historic-only-id",
            "name": "historic-only-id",
            "tags": ["近战位", "高级资深干员"],
            "stars": 6,
        }
    ]
    assert rows[1]["selected_tags"] == ["高级资深干员", "近战位"]
    assert rows[1]["result"] == {
        "char_id": "char_121_lava",
        "name": "炎熔",
        "stars": 6,
        "observed_at": 1000,
    }
    assert rows[2]["calculation_known"] is False
    assert rows[2]["locked_operators"] is None
    assert rows[2]["selected_tags"] is rows[2]["result"] is None
    assert rows[3]["calculation_known"] is True
    assert rows[3]["locked_operators"] == []


@pytest.mark.parametrize(
    "arguments",
    [
        {"start": float("nan")},
        {"end": float("inf")},
        {"start": 2, "end": 1},
        {"slot": 0},
        {"slot": True},
    ],
)
def test_bad_filters_never_open_database(monkeypatch, arguments):
    read = Mock(side_effect=AssertionError("Invalid filters cannot read data"))
    monkeypatch.setattr(record, "_conn", read)
    with pytest.raises(ValueError):
        query_statistics(**arguments)
    read.assert_not_called()


def test_slot_usage_splits_recruitment_waiting_and_idle_time(income_db):
    at = [1000]
    recorder = RecruitmentRecorder("usage", clock=lambda: at[0])
    recorder.observe_slot(1, "available")
    at[0] = 1600
    recorder.request_start(1, [], 60)
    recorder.observe_slot(1, "recruiting")
    at[0] = 5800
    recorder.observe_slot(1, "completed")
    at[0] = 6400
    recorder.request_collection(1)
    recorder.observe_result(1, "char_121_lava", "炎熔", 3, 0.98)
    at[0] = 7000
    recorder.observe_slot(1, "available")

    usage = query_statistics()["slot_usage"]

    assert usage["total"]["recruiting_seconds"] == 3600
    assert usage["total"]["completed_waiting_seconds"] == 1200
    assert usage["total"]["available_seconds"] == 1200
    assert usage["total"]["observed_seconds"] == 6000
    assert usage["total"]["utilization_rate"] == pytest.approx(0.6)
    assert usage["slots"][1]["utilization_rate"] is None


def test_slot_usage_clips_cross_period_recruitment_and_early_collection(income_db):
    at = [1000]
    recorder = RecruitmentRecorder("usage", clock=lambda: at[0])
    recorder.request_start(1, [], 540)
    recorder.observe_slot(1, "recruiting")
    at[0] = 2800
    recorder.observe_slot(1, "completed")
    at[0] = 3000
    recorder.observe_result(1, "char_121_lava", "炎熔", 3, 0.98)
    at[0] = 4000
    recorder.observe_slot(1, "available")

    usage = query_statistics(start=2000, end=3500)["slot_usage"]["total"]

    assert usage["recruiting_seconds"] == 800
    assert usage["completed_waiting_seconds"] == 200
    assert usage["available_seconds"] == 500
    assert usage["utilization_rate"] == pytest.approx(800 / 1500)


def test_slot_usage_keeps_unknown_and_locked_time_out_of_denominator(income_db):
    at = [1000]
    recorder = RecruitmentRecorder("usage", clock=lambda: at[0])
    recorder.observe_slot(1, "recruiting")
    recorder.observe_slot(2, "locked")
    at[0] = 2000
    recorder.observe_slot(1, "completed")
    recorder.observe_slot(2, "available")
    at[0] = 2500
    recorder.observe_result(1, "char_121_lava", "炎熔", 3, 0.98)
    recorder.request_start(2, [], 60)
    recorder.observe_slot(2, "recruiting")
    at[0] = 3500
    recorder.observe_slot(2, "completed")

    usage = query_statistics()["slot_usage"]["total"]
    selected = query_statistics(slot=1)["slot_usage"]["total"]

    assert usage["unknown_seconds"] == 1000
    assert usage["locked_seconds"] == 1000
    assert usage["observed_seconds"] == 2000
    assert usage["utilization_rate"] == 0.5
    assert selected["unknown_seconds"] == 1000
    assert selected["observed_seconds"] == 500
    assert selected["utilization_rate"] == 0


def test_slot_usage_stops_at_last_observation_and_ignores_collection_attempt(income_db):
    at = [1000]
    recorder = RecruitmentRecorder("usage", clock=lambda: at[0])
    recorder.observe_slot(1, "completed")
    at[0] = 2000
    recorder.request_collection(1)
    at[0] = 3000
    recorder.observe_result(1, "char_121_lava", "炎熔", 3, 0.98)

    usage = query_statistics(start=500, end=10000)["slot_usage"]["total"]

    assert usage["completed_waiting_seconds"] == 2000
    assert usage["available_seconds"] == 0
    assert usage["observed_seconds"] == 2000


def test_slot_usage_running_observation_overrides_estimated_finish(income_db):
    at = [1000]
    recorder = RecruitmentRecorder("usage", clock=lambda: at[0])
    recorder.request_start(1, [], 60)
    recorder.observe_slot(1, "recruiting", permit_count=10)
    at[0] = 5000
    recorder.observe_slot(1, "recruiting", permit_count=9)
    at[0] = 6000
    recorder.observe_slot(1, "completed")

    usage = query_statistics()["slot_usage"]["total"]

    assert usage["recruiting_seconds"] == 3600
    assert usage["unknown_seconds"] == 1400
    assert usage["completed_waiting_seconds"] == 0


def test_slot_usage_rebinding_same_account_breaks_observation_continuity(income_db):
    at = [1000]
    recorder = RecruitmentRecorder("usage", clock=lambda: at[0])
    recorder.observe_slot(1, "available", permit_count=10)
    at[0] = 2000
    recorder.observe_slot(1, "available", permit_count=9)
    with record._conn() as connection:
        connection.execute(
            "UPDATE recruitment_event SET account_uid='same-account',server='1',"
            "payload_json=json_set(payload_json,'$.account_binding_id',"
            "CASE WHEN occurred_at=1000 THEN 'first-binding' ELSE 'second-binding' END)"
        )
        connection.commit()

    usage = query_statistics()["slot_usage"]["total"]

    assert usage["unknown_seconds"] == 1000
    assert usage["available_seconds"] == 0
    assert usage["utilization_rate"] is None


def test_slot_usage_keeps_confirmed_timer_across_recovered_running_observations(
    income_db,
):
    at = [1000]
    first = RecruitmentRecorder("first", clock=lambda: at[0])
    first.request_start(1, [], 60)
    first.observe_slot(1, "recruiting")
    at[0] = 2000
    second = RecruitmentRecorder("second", clock=lambda: at[0])
    second.observe_slot(1, "recruiting")
    at[0] = 3000
    third = RecruitmentRecorder("third", clock=lambda: at[0])
    third.observe_slot(1, "recruiting")
    at[0] = 5000
    third.observe_slot(1, "completed")

    usage = query_statistics()["slot_usage"]["total"]

    assert usage["recruiting_seconds"] == 3600
    assert usage["completed_waiting_seconds"] == 400
    assert usage["unknown_seconds"] == 0

    # Both the start and the last running observation precede the window.
    window = query_statistics(start=4000, end=4800)["slot_usage"]["total"]
    assert window["recruiting_seconds"] == 600
    assert window["completed_waiting_seconds"] == 200
    assert window["unknown_seconds"] == 0


def test_slot_usage_clock_rollback_does_not_count_the_same_time_twice(income_db):
    at = [1000]
    recorder = RecruitmentRecorder("usage", clock=lambda: at[0])
    recorder.observe_slot(1, "available")
    at[0] = 2000
    recorder.request_start(1, [], 60)
    recorder.observe_slot(1, "recruiting")
    at[0] = 1500
    recorder.observe_result(1, "char_121_lava", "炎熔", 3, 0.98)
    at[0] = 2500
    recorder.observe_slot(1, "available")

    usage = query_statistics()["slot_usage"]["total"]

    assert usage["available_seconds"] == 1000
    assert usage["unknown_seconds"] == 500
    assert usage["recruiting_seconds"] == 0
    assert usage["observed_seconds"] == 1000

    window = query_statistics(start=2100, end=2400)["slot_usage"]["total"]
    assert window["available_seconds"] == 0
    assert window["unknown_seconds"] == 300
