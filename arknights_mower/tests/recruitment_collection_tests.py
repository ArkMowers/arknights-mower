"""Exercise recruitment observations through the real solver and isolated SQLite."""

import sqlite3
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock

import cv2
import numpy as np
import pytest

from arknights_mower.solvers import record, recruit
from arknights_mower.utils import recruitment_actions as actions
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.recognize import RecognizeError, Recognizer, Scene
from arknights_mower.utils.recruitment_record import RecruitmentRecorder, query_events

TAG_NAMES = ["近卫干员", "医疗干员", "爆发", "生存", "元素"]


def make_solver(run_id="one", result_state=None):
    recog = Recognizer(Mock())
    recog._img = np.zeros((1080, 1920, 3), dtype=np.uint8)
    if result_state:
        path = Path(__file__).parent / (
            f"fixtures/recruit_result_lava_{result_state}_20261002.png"
        )
        crop = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
        assert crop is not None
        recog._gray = np.zeros((1080, 1920), dtype=np.uint8)
        recog._gray[730:860, 750:1920] = crop
    solver = recruit.RecruitSolver(Mock(), recog)
    solver._recorder = RecruitmentRecorder(
        run_id=run_id,
        clock=lambda: 1793102400.0,
        app_version="test-program",
        resource_version="test-resource",
        data_fingerprint="test-pool",
    )
    solver.tap = Mock()
    solver.tap_element = Mock()
    solver.back = Mock()
    solver.sleep = Mock()
    solver.get_ticket_number = Mock(return_value=39)
    solver.wait_for_scene_stable = Mock(return_value=True)
    return solver


def tag_positions():
    return {
        name: (560 + index % 3 * 256, 550 + index // 3 * 110)
        for index, name in enumerate(TAG_NAMES)
    }


def prepare_start(solver, monkeypatch, visible=True, error=None):
    monkeypatch.setattr(recruit.config.conf, "recruitment_permit", 0)
    solver.tags[solver.recruit_index] = tag_positions()
    solver.agent_choose[solver.recruit_index] = {
        "tags": [],
        "result": [{"id": "", "name": "随机三星干员", "star": 3}],
        "level": 3,
        "choosed": False,
    }
    solver.scene = Mock(return_value=Scene.RECRUIT_TAGS)
    solver.get_recruit_time = Mock(side_effect=lambda mode: 9 if mode == "hour" else 0)

    def find(name, **_):
        if name == "recruit/job_requirements":
            if error is not None:
                raise error
            if visible:
                return ((100, 100), (200, 200))
        return None

    solver.find = Mock(side_effect=find)


def events(kind=None, slot=None):
    return query_events(kind=kind, slot=slot, limit=200)["events"]


@pytest.mark.parametrize(
    "version_json", ["[]", "null", '{"res_version": []}', "invalid"]
)
def test_unavailable_recording_metadata_does_not_block_solver_construction(
    monkeypatch, version_json
):
    resource = Mock()
    resource.read_text.return_value = version_json
    monkeypatch.setattr(recruit, "resource_pkg_path", Mock(return_value=resource))
    connect = Mock(
        side_effect=AssertionError("Construction must not open the database")
    )
    monkeypatch.setattr(record, "_conn", connect)

    solver = recruit.RecruitSolver(Mock(), Recognizer(Mock()))

    assert solver._recorder.resource_version is None
    connect.assert_not_called()


@pytest.mark.parametrize("slot", [1, 2, 3, 4])
def test_real_tag_regions_keep_order_scores_and_slot(income_db, slot):
    solver = make_solver()
    image = cv2.imread(
        str(Path(__file__).parent / "fixtures/recruit_tags_20260926.png")
    )
    assert image.shape == (220, 770, 3)
    solver.recog._img[520:740, 530:1300] = image
    solver.recruit_index = slot
    solver.scene = Mock(return_value=Scene.RECRUIT_TAGS)
    solver.tag_not_choosed = Mock(return_value=True)
    solver.recruit_tags = Mock()

    solver.transition()
    solver.transition()

    observed = events("tags_observed", slot)
    assert len(observed) == 1
    assert observed[0]["payload"]["complete"] is True
    assert observed[0]["payload"]["source"] == "first_seen"
    tags = observed[0]["payload"]["tags"]
    assert [tag["tag"] for tag in tags] == TAG_NAMES
    assert all(tag["score"] > 0.9 for tag in tags)
    assert [(tag["x"], tag["y"]) for tag in tags] == list(tag_positions().values())


@pytest.mark.parametrize("background", [0, 49, 255])
def test_blank_tag_with_button_edges_cannot_match_text(background):
    solver = make_solver()
    image = cv2.imread(
        str(Path(__file__).parent / "fixtures/recruit_tags_20260926.png")
    )
    region = solver.recog._img[520:740, 530:1300]
    region[:] = image
    # 只遮住第一个按钮，保留边框、阴影和其他四个标签。
    region[20:90, 33:250] = background
    assert solver.get_recruit_tag() is False
    assert solver._tag_observations is None
    region[:] = image
    assert list(solver.get_recruit_tag()) == TAG_NAMES


def test_confirmed_refresh_preserves_identical_new_tag_group(income_db):
    solver = make_solver()
    solver.scene = Mock(return_value=Scene.RECRUIT_TAGS)
    solver.get_recruit_tag = Mock(side_effect=lambda: tag_positions())

    def choose(_):
        solver.agent_choose[1] = {"level": 3}

    solver.recruit_tags = Mock(side_effect=choose)
    solver.find = Mock(return_value=((100, 100), (200, 200)))
    solver.transition()
    solver.transition()
    solver.scene = Mock(
        side_effect=[Scene.REFRESH_TAGS, Scene.RECRUIT_TAGS, Scene.RECRUIT_MAIN]
    )
    solver.transition()
    solver.scene = Mock(return_value=Scene.RECRUIT_TAGS)
    solver.transition()

    groups = events("tags_observed")
    assert len(groups) == 2
    assert groups[0]["tag_group_id"] != groups[1]["tag_group_id"]
    assert [group["payload"]["source"] for group in groups] == [
        "first_seen",
        "after_refresh",
    ]
    assert len(events("refresh_requested")) == len(events("refresh_confirmed")) == 1
    assert (
        groups[1]["payload"]["refresh_event_id"]
        == events("refresh_confirmed")[0]["event_id"]
    )


def test_failed_tag_read_after_refresh_ends_at_that_slot(income_db):
    solver = make_solver()
    solver._observe_refresh_stock = Mock()
    solver.tags[1] = tag_positions()
    solver.agent_choose[1] = {"level": 3}
    solver.find = Mock(
        side_effect=lambda name, **_: (
            (10, 20) if name in ("recruit/refresh", "recruit/begin_recruit") else None
        )
    )
    solver.scene = Mock(
        side_effect=[
            Scene.RECRUIT_TAGS,
            Scene.REFRESH_TAGS,
            Scene.RECRUIT_MAIN,
            Scene.RECRUIT_MAIN,
            Scene.RECRUIT_TAGS,
            Scene.RECRUIT_MAIN,
            Scene.RECRUIT_TAGS,
        ]
    )
    solver.get_recruit_tag = Mock(side_effect=[False, tag_positions()])
    solver.recruit_tags = Mock()

    solver.transition()  # 请求刷新
    solver.transition()  # 确认并回到主界面
    solver.transition()  # 重新打开第一位
    solver.transition()  # 标签不完整
    assert solver.recruit_index == 2
    assert solver.refresh is False
    solver.back.assert_called_once()
    solver.transition()
    solver.transition()

    assert [event["slot"] for event in events("refresh_confirmed")] == [1]
    assert [event["slot"] for event in events("recognition_failed")] == [1]
    assert [event["slot"] for event in events("tags_observed")] == [2]
    assert events("tags_observed")[0]["payload"]["source"] == "first_seen"
    solver.recruit_tags.assert_called_once_with(tag_positions())


@pytest.mark.parametrize("visible", [False, True])
def test_main_scene_alone_does_not_confirm_recruitment(income_db, monkeypatch, visible):
    solver = make_solver()
    prepare_start(solver, monkeypatch, visible)

    solver.transition()

    requested = events("start_requested")
    assert len(requested) == 1
    assert requested[0]["payload"]["duration_minutes"] == 540
    assert requested[0]["payload"]["selected_tags"] == []
    assert len(events("start_confirmed")) == int(visible)
    solver.tap_element.assert_called_once_with("recruit/start_recruit")
    assert solver.recruit_index == 2


def test_failed_start_then_visible_running_reuses_one_request(income_db, monkeypatch):
    solver = make_solver()
    prepare_start(solver, monkeypatch)
    solver.wait_for_scene_stable.return_value = False

    solver.transition()
    solver.transition()
    assert len(events("start_requested")) == 1
    assert events("start_confirmed") == []

    solver.scene = Mock(return_value=Scene.RECRUIT_MAIN)
    solver.transition()

    assert len(events("start_confirmed")) == 1
    assert (
        events("start_confirmed")[0]["recruitment_id"]
        == events("start_requested")[0]["recruitment_id"]
    )
    assert solver.tap_element.call_count == 2


@pytest.mark.parametrize(
    "error", [RecognizeError("unreadable"), RuntimeError("failed")]
)
def test_extra_start_observation_failure_does_not_repeat_game_action(
    income_db, monkeypatch, error
):
    solver = make_solver()
    prepare_start(solver, monkeypatch, error=error)

    solver.transition()

    solver.tap_element.assert_called_once_with("recruit/start_recruit")
    assert solver.recruit_index == 2
    assert events("start_confirmed") == []
    assert events("recognition_failed")[0]["payload"]["stage"] == "start_confirmation"


def test_cancellation_during_extra_start_observation_still_propagates(
    income_db, monkeypatch
):
    solver = make_solver()
    prepare_start(solver, monkeypatch, error=MowerExit())

    with pytest.raises(MowerExit):
        solver.transition()

    solver.tap_element.assert_called_once_with("recruit/start_recruit")
    assert events("start_confirmed") == []


@pytest.mark.parametrize("reading", [620, 0, None])
def test_running_slot_returns_reading_for_action_validation(
    income_db, monkeypatch, reading
):
    solver = make_solver()
    solver.recruit_index = 2
    monkeypatch.setattr(
        recruit, "read_recruit_slot_remaining", Mock(return_value=reading)
    )
    assert solver._observe_recruiting_slot() == reading


@pytest.mark.parametrize(
    "reading",
    [620, 0, None, RuntimeError("OCR unavailable"), TimeoutError("OCR timed out")],
)
def test_running_slot_records_optional_countdown_and_continues(
    income_db, monkeypatch, reading
):
    solver = make_solver()
    solver.recruit_index = 2
    solver.recog.capture_started_at = datetime.fromtimestamp(1793102398.0)
    solver.recog.start = Mock(side_effect=AssertionError("must use the current frame"))
    solver.scene = Mock(return_value=Scene.RECRUIT_MAIN)
    solver.find = Mock(return_value=((100, 20), (300, 100)))
    solver._observe_refresh_stock = Mock()
    read = Mock()
    if isinstance(reading, Exception):
        read.side_effect = reading
    else:
        read.return_value = reading
    monkeypatch.setattr(recruit, "read_recruit_slot_remaining", read)
    warning, error = Mock(), Mock()
    monkeypatch.setattr(recruit.logger, "warning", warning)
    monkeypatch.setattr(recruit.logger, "error", error)

    solver.transition()

    args, kwargs = read.call_args
    assert args[0] is solver.recog._img
    assert args[1] == (970, 270) and not kwargs
    assert read.call_count == 1
    [observation] = events("slot_observed", slot=2)
    assert observation["payload"]["state"] == "recruiting"
    if type(reading) is int:
        assert observation["payload"]["remaining_seconds"] == reading
        assert observation["payload"]["countdown_observed_at"] == 1793102398.0
        warning.assert_not_called()
    else:
        assert "remaining_seconds" not in observation["payload"]
        warning.assert_called_once()
        assert "剩余时间识别失败" in warning.call_args.args[0]
    assert solver.recruit_index == 3
    solver.recog.start.assert_not_called()
    solver.tap.assert_not_called()
    solver.tap_element.assert_not_called()
    solver.sleep.assert_not_called()
    error.assert_not_called()


def test_start_confirmation_reads_countdown_on_return_to_main(income_db, monkeypatch):
    solver = make_solver()
    prepare_start(solver, monkeypatch)
    read = Mock(return_value=32399)
    monkeypatch.setattr(recruit, "read_recruit_slot_remaining", read)

    solver.transition()

    read.assert_called_once()
    [observation] = events("slot_observed")
    assert observation["payload"]["remaining_seconds"] == 32399
    assert len(events("start_confirmed")) == 1
    solver.tap_element.assert_called_once_with("recruit/start_recruit")
    assert solver.recruit_index == 2


def test_old_result_and_new_start_in_same_slot_remain_separate(income_db, monkeypatch):
    old = RecruitmentRecorder(run_id="previous", clock=lambda: 1793000000.0)
    old.observe_tags(1, tag_positions())
    old.request_start(1, [], 540, expected_star=3)
    old.observe_slot(1, "recruiting")
    previous_id = events("start_requested")[0]["recruitment_id"]

    solver = make_solver(result_state="ready")
    find_result = solver.find
    solver.scene = Mock(return_value=Scene.RECRUIT_MAIN)
    solver.find = Mock(
        side_effect=lambda name, **_: (
            ((300, 250), (600, 340)) if name == "recruit/recruit_done" else None
        )
    )
    solver.transition()
    solver.find = find_result
    solver.scene = Mock(return_value=Scene.RECRUIT_AGENT)
    solver.transition()

    result = events("result_observed")[0]
    assert result["payload"]["char_id"] == "char_121_lava"
    assert result["payload"]["stars"] == 3
    assert set(result["payload"]["operator_tags"]) == {"术师干员", "远程位", "群攻"}
    assert result["recruitment_id"] is None
    assert result["link_status"] == "recovered_unverified"
    assert result["payload"]["candidate_recruitment_id"] == previous_id

    solver.scene = Mock(return_value=Scene.RECRUIT_MAIN)
    solver.find = Mock(
        side_effect=lambda name, **_: (
            ((340, 200), (590, 300)) if name == "recruit/begin_recruit" else None
        )
    )
    solver.transition()
    solver.scene = Mock(return_value=Scene.RECRUIT_TAGS)
    solver.get_recruit_tag = Mock(side_effect=lambda: tag_positions())
    solver.recruit_tags = Mock()
    solver.transition()
    assert events("tags_observed")[-1]["payload"]["source"] == "after_collection"
    prepare_start(solver, monkeypatch)
    solver.transition()

    assert events("start_requested")[-1]["recruitment_id"] != previous_id
    assert len(events("result_observed")) == 1


def test_result_is_saved_before_dismissal_and_reobserved_after_restart(income_db):
    solver = make_solver(result_state="ready")
    solver.scene = Mock(return_value=Scene.RECRUIT_AGENT)
    saved_at_tap = []
    solver.tap.side_effect = lambda *_: saved_at_tap.append(
        len(events("result_observed"))
    )

    solver.transition()
    solver.transition()

    assert saved_at_tap == [1, 1]
    assert len(events("result_observed")) == 1
    resumed = make_solver(run_id="resumed", result_state="ready")
    resumed.scene = Mock(return_value=Scene.RECRUIT_AGENT)
    resumed.transition()
    recovered = events("result_reobserved")
    assert len(recovered) == 1
    assert (
        recovered[0]["payload"]["candidate_duplicate_event_id"]
        == events("result_observed")[0]["event_id"]
    )
    assert recovered[0]["link_status"] == "recovered_unverified"


@pytest.mark.parametrize("leftover", [Scene.RECRUIT_AGENT, Scene.SKIP])
def test_failed_collection_never_moves_result_page_to_first_slot(
    income_db, monkeypatch, leftover
):
    recorder = RecruitmentRecorder()
    recorder.observe_slot(3, "completed")
    actions.submit(
        dict(
            action="collect", slot=3, version=actions.snapshot()["slots"][2]["version"]
        )
    )
    solver = make_solver()
    solver.check_current_focus = Mock()
    solver.recog.update = Mock()
    solver.scene_graph_navigation = Mock()
    solver._observe_refresh_stock = Mock()
    solver.scene = Mock(return_value=Scene.RECRUIT_MAIN)
    monkeypatch.setattr(recruit, "send_message", Mock())
    monkeypatch.setattr(recruit, "_unowned_recruit_names", Mock(return_value=set()))

    def locate(name, **kwargs):
        if name == "recruit/recruit_done" and solver.recruit_index == 3:
            return (5, 5)
        if name == "recruit/recruit_lock":
            return (10, 10)

    def tap(pos):
        solver.scene.return_value = leftover if pos == (5, 5) else Scene.RECRUIT_MAIN

    solver.tap.side_effect = tap
    solver.find = Mock(side_effect=locate)
    solver._read_result = Mock(
        side_effect=[(None, False)] * 5 + [(("米格鲁", "char_122_beagle", 0.91), False)]
    )
    assert solver.run() == ({}, {})
    solver.tap.assert_called_once_with((5, 5))
    assert [e["slot"] for e in events("collection_requested")] == [3]
    if leftover == Scene.RECRUIT_AGENT:
        assert [e["slot"] for e in events("recognition_failed")] == [3]
    assert events("result_observed") == []
    assert actions.snapshot()["errors"][0]["slot"] == 3
    assert solver.scene() == leftover

    later = make_solver(run_id="two")
    later.check_current_focus = Mock()
    later.recog.update = Mock()
    later.scene = Mock(side_effect=[leftover])
    later._read_result = Mock(return_value=(("米格鲁", "char_122_beagle", 0.91), False))
    assert later.run() == ({}, {})
    later._read_result.assert_not_called()
    later.tap_element.assert_not_called()
    later.tap.assert_not_called()
    assert not events("result_observed")
    assert not events("recognition_failed", slot=1)


def test_regular_collection_after_skip_keeps_opened_slot(income_db, monkeypatch):
    solver = make_solver()
    solver.check_current_focus = Mock()
    solver.recog.update = Mock()
    solver._observe_refresh_stock = Mock()
    solver.scene = Mock(
        side_effect=[
            Scene.RECRUIT_MAIN,
            Scene.SKIP,
            Scene.RECRUIT_AGENT,
            Scene.RECRUIT_MAIN,
        ]
    )
    monkeypatch.setattr(recruit, "send_message", Mock())
    monkeypatch.setattr(recruit, "_unowned_recruit_names", Mock(return_value=set()))

    def locate(name, **kwargs):
        if name == "recruit/recruit_done" and not solver.tap.called:
            return (5, 5)
        if name == "recruit/recruit_lock" and solver.tap.called:
            return (10, 10)

    solver.find = Mock(side_effect=locate)
    solver._read_result = Mock(
        side_effect=[(None, False), (("米格鲁", "char_122_beagle", 0.91), False)]
    )
    assert solver.run() == ({}, {1: "米格鲁"})
    solver.tap_element.assert_called_once_with("skip")
    assert [e["slot"] for e in events("collection_requested")] == [1]
    assert [e["slot"] for e in events("result_observed")] == [1]


@pytest.mark.parametrize("action", ["check", "refresh", "collect"])
@pytest.mark.parametrize("returned", [False, True])
def test_regular_scan_requires_main_after_targeted_tags(
    income_db, monkeypatch, action, returned
):
    recorder = RecruitmentRecorder()
    tags = tag_positions()
    if action == "collect":
        recorder.observe_slot(3, "completed")
    else:
        recorder.observe_tags(3, tags)
    actions.submit(
        dict(action=action, slot=3, version=actions.snapshot()["slots"][2]["version"])
    )
    solver = make_solver()
    solver.check_current_focus = Mock()
    solver.recog.update = Mock()
    solver.scene_graph_navigation = Mock()
    solver._observe_refresh_stock = Mock(return_value={"available": 1})
    solver.scene = Mock(return_value=Scene.RECRUIT_MAIN)
    solver.get_recruit_tag = Mock(return_value=tags)
    solver.wait_for_scene_stable.side_effect = lambda target: solver.scene() == target
    solver._read_result = Mock(
        return_value=(("米格鲁", "char_122_beagle", 0.91), False)
    )
    monkeypatch.setattr(recruit, "send_message", Mock())
    monkeypatch.setattr(recruit, "_unowned_recruit_names", Mock(return_value=set()))

    def locate(name, **kwargs):
        if solver.recruit_index == 1 and name == "recruit/recruit_lock":
            return (10, 10)
        if solver.recruit_index == 3:
            if name == "recruit/recruit_done" and action == "collect":
                return (5, 5)
            if name == "recruit/begin_recruit" or name == "recruit/refresh_comfirm":
                return (6, 6)
            if name == "recruit/refresh":
                return (7, 7)

    def tap(pos):
        solver.scene.return_value = {
            (5, 5): Scene.RECRUIT_AGENT,
            (500, 500): Scene.RECRUIT_MAIN,
            (6, 6): Scene.RECRUIT_TAGS,
            (7, 7): Scene.REFRESH_TAGS,
        }[pos]

    solver.find = Mock(side_effect=locate)
    solver.tap.side_effect = tap
    if returned:
        solver.back.side_effect = lambda: setattr(
            solver.scene, "return_value", Scene.RECRUIT_MAIN
        )
    solver.recruit_tags = Mock(side_effect=AssertionError("不应自动处理 3 号位的标签"))
    solver.run()
    assert bool(events("slot_observed", slot=1)) == returned
    assert not events("tags_observed", slot=1)
    assert not events("start_requested")
    solver.tap_element.assert_not_called()
    assert len(events("result_observed", slot=3)) == (action == "collect")
    assert len(events("refresh_confirmed", slot=3)) == (action == "refresh")
    assert not actions.snapshot()["actions"]


@pytest.mark.parametrize("scene", [Scene.RECRUIT_TAGS, Scene.REFRESH_TAGS])
@pytest.mark.parametrize("returned", [True, False])
def test_new_run_leaves_inherited_tags_before_scanning(income_db, scene, returned):
    solver = make_solver()
    solver.check_current_focus = Mock()
    solver.recog.update = Mock()
    solver._observe_refresh_stock = Mock()
    solver.scene = Mock(return_value=scene)
    solver.find = Mock(
        side_effect=lambda name, **_: (
            (10, 10) if name == "recruit/recruit_lock" else None
        )
    )
    solver.get_recruit_tag = Mock(side_effect=AssertionError("没有定位公招位"))
    solver.tap_element.side_effect = AssertionError("不应确认刷新")

    def back():
        if solver.scene() == Scene.REFRESH_TAGS:
            solver.scene.return_value = Scene.RECRUIT_TAGS
        elif returned:
            solver.scene.return_value = Scene.RECRUIT_MAIN

    solver.back.side_effect = back
    solver.wait_for_scene_stable.side_effect = lambda target: solver.scene() == target
    assert solver.run() == ({}, {})
    assert bool(events("slot_observed", slot=1)) == returned
    assert solver.back.call_count == (2 if scene == Scene.REFRESH_TAGS else 1)
    assert not events("tags_observed")
    assert not events("result_observed")
    assert not events("start_requested")
    solver.tap.assert_not_called()


def test_unreadable_result_records_failure_without_invented_operator(income_db):
    solver = make_solver(result_state="animation")
    solver.scene = Mock(return_value=Scene.RECRUIT_AGENT)
    solver.recog.update = Mock()

    assert solver.transition() is True

    assert events("result_observed") == []
    assert events("recognition_failed")[0]["payload"]["stage"] == "result"
    solver.tap.assert_not_called()


def test_database_failure_never_repeats_or_blocks_dismissal(income_db, monkeypatch):
    solver = make_solver(result_state="ready")
    solver.scene = Mock(return_value=Scene.RECRUIT_AGENT)
    monkeypatch.setattr(
        record, "_conn", Mock(side_effect=sqlite3.OperationalError("disk full"))
    )

    solver.transition()

    assert solver.result_agent == {1: "炎熔"}
    solver.tap.assert_called_once_with((500, 500))


def test_manual_high_tier_keeps_tags_and_calculation_without_start(
    income_db, monkeypatch
):
    solver = make_solver()
    solver.scene = Mock(return_value=Scene.RECRUIT_TAGS)
    solver.get_recruit_tag = Mock(
        return_value={
            "高级资深干员": (560, 550),
            "近卫干员": (816, 550),
            "输出": (1072, 550),
            "生存": (560, 660),
            "防护": (816, 660),
        }
    )
    monkeypatch.setattr(recruit, "send_message", Mock())

    solver.transition()

    assert len(events("tags_observed")) == 1
    decisions = events("decision")
    assert decisions[0]["payload"]["reason"] == "calculated"
    assert decisions[0]["payload"]["combinations"]
    assert any(row["stars"] == 6 for row in decisions[0]["payload"]["combinations"])
    assert decisions[-1]["payload"]["reason"] == "manual_rare_tag"
    assert events("start_requested") == []
    solver.back.assert_called_once()
