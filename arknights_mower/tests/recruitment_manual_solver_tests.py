"""Offline solver behaviour for user-selected rare recruitment tags."""

import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from flask import Flask

from arknights_mower.solvers import record, recruit
from arknights_mower.utils import recruitment_actions as actions
from arknights_mower.utils import recruitment_manual as manual
from arknights_mower.utils.recognize import Recognizer, Scene
from arknights_mower.utils.recruitment_record import RecruitmentRecorder, query_events
from arknights_mower.views import recruitment

TAG_NAMES = ["近卫干员", "医疗干员", "爆发", "生存", "元素"]


def tag_positions():
    return {
        name: (560 + index % 3 * 256, 550 + index // 3 * 110)
        for index, name in enumerate(TAG_NAMES)
    }


def make_solver(run_id="manual-one", now=1793102400.0):
    recog = Recognizer(Mock())
    recog._img = np.zeros((1080, 1920, 3), dtype=np.uint8)
    solver = recruit.RecruitSolver(Mock(), recog)
    solver._recorder = RecruitmentRecorder(
        run_id=run_id,
        clock=lambda: now,
        app_version="test-program",
        resource_version="test-resource",
        data_fingerprint="test-pool",
    )
    solver.tap = Mock()
    solver.tap_element = Mock()
    solver.back = Mock()
    solver.sleep = Mock()
    solver.find = Mock(
        side_effect=lambda name, **_: (
            ((10, 10), (20, 20)) if name == "recruit/job_requirements" else None
        )
    )
    solver.get_ticket_number = Mock(return_value=5)
    solver.get_recruit_time = Mock(side_effect=lambda mode: 9 if mode == "hour" else 0)
    solver.wait_for_scene_stable = Mock(return_value=True)
    for index, (x, y) in enumerate(tag_positions().values()):
        recog._img[y, x, 0] = index
    solver.tag_not_choosed = Mock(
        side_effect=lambda image: (
            TAG_NAMES[image[0, 0, 0]]
            not in solver.agent_choose[solver.recruit_index]["tags"]
        )
    )
    return solver


def combination(tags, stars, candidates=None):
    if candidates is None:
        candidates = [{"char_id": "char_103_angel", "name": "能天使", "stars": stars}]
    return {"tags": list(tags), "stars": stars, "candidates": candidates}


def queued_entry(
    slot=1,
    group="g" * 32,
    tags=None,
    selected=("爆发",),
    stars=6,
    candidates=None,
    clock=1000,
):
    tags = list(tags or TAG_NAMES)
    entry = combination(selected, stars, candidates)
    item, created = manual.save_pending(
        slot,
        group,
        "manual_rare_tag",
        tags,
        [entry],
        recommended=entry,
        expected_star=stars,
        clock=lambda: clock,
    )
    assert created
    return manual.choose(item["id"], list(selected), clock=lambda: clock + 100)


def dual_choice_entry(selected=("爆发",), clock=1000):
    combos = [combination(("爆发",), 6), combination(("生存",), 4)]
    item, created = manual.save_pending(
        1,
        "h" * 32,
        "manual_rare_tag",
        TAG_NAMES,
        combos,
        recommended=combos[0],
        expected_star=6,
        clock=lambda: clock,
    )
    assert created
    return manual.choose(item["id"], list(selected), clock=lambda: clock + 100)


def stored(entry_id):
    with record._conn() as connection:
        row = connection.execute(
            "SELECT status,status_detail,applied_at FROM recruitment_manual_selection "
            "WHERE id = ?",
            (entry_id,),
        ).fetchone()
    return {"status": row[0], "status_detail": row[1], "applied_at": row[2]}


def events(kind):
    return query_events(kind=kind)["events"]


def prepare_tag_page(solver, positions=None, monkeypatch=None):
    solver.scene = Mock(return_value=Scene.RECRUIT_TAGS)
    solver.get_recruit_tag = Mock(return_value=positions or tag_positions())
    solver._load_manual_entries()


def policy_solver():
    """只保留 recruit_tags 决策路径所需的求解器状态。"""
    solver = recruit.RecruitSolver.__new__(recruit.RecruitSolver)
    solver.recruit_order = [6, 5, 1, 4, 3, 2]
    solver.recruit_order_index = 2
    solver.recruit_index = 1
    solver.agent_choose = {}
    solver.back = Mock()
    solver._tag_group_ids = {1: "g" * 32}
    solver._manual_entries = {}
    results = {star: [] for star in range(1, 7)}
    results[6] = [
        {
            "tag": ("输出",),
            "result": [{"id": "char_103_angel", "name": "能天使", "star": 6}],
        }
    ]
    solver.recruit_cal = Mock(return_value=results)
    return solver


def test_queued_selection_is_applied_and_marked(income_db, monkeypatch):
    monkeypatch.setattr(recruit.config.conf, "recruitment_permit", 0)
    entry = queued_entry()
    solver = make_solver()
    prepare_tag_page(solver)

    solver.transition()

    assert solver.agent_choose[1]["tags"] == ["爆发"]
    assert solver.agent_choose[1]["result"] == [
        {"id": "char_103_angel", "name": "能天使", "star": 6}
    ]
    assert solver.agent_choose[1]["choosed"] is True
    solver.tap_element.assert_called_once_with("recruit/start_recruit")
    assert solver.recruit_index == 2
    assert solver.ticket_number == 4
    assert manual.get_queued_for_slot(1) is None
    assert stored(entry["id"])["status"] == "applied"
    assert stored(entry["id"])["applied_at"] is not None
    started = events("start_requested")
    assert len(started) == 1
    assert started[0]["payload"]["selected_tags"] == ["爆发"]
    assert started[0]["payload"]["expected_star"] == 6
    assert started[0]["payload"]["duration_minutes"] == 540


def tag_frame(solver, names):
    # 使用实际模板和选中状态判断，只替换设备画面。
    del solver.tag_not_choosed
    for name, (x, y) in zip(names, tag_positions().values()):
        template = recruit.tag_template[name]
        h, w = template.shape[:2]
        solver.recog._img[y : y + h, x : x + w] = template


@pytest.mark.parametrize(
    "damage", ["missing", "duplicate", "black", "blank", "selected"]
)
def test_unreadable_tags_keep_rare_choice_and_scan_next_slot(income_db, damage):
    names = ["高级资深干员", "近战位", "输出", "先锋干员", "费用回复"]
    entry = queued_entry(tags=names, selected=(names[0],))
    solver = make_solver()
    tag_frame(solver, names)
    assert list(solver.get_recruit_tag()) == names
    if damage == "missing":
        solver.get_recruit_tag = Mock(
            return_value=dict(zip(names[1:], tag_positions().values()))
        )
    elif damage == "selected":
        solver.tag_not_choosed = Mock(return_value=False)
    else:
        solver.recog._img[550:620, 560:775] = {
            "duplicate": recruit.tag_template["近战位"],
            "black": 0,
            "blank": recruit.tag_template[names[0]][0, 0],
        }[damage]
    solver.check_current_focus = Mock()
    solver.recog.update = Mock()
    solver._observe_refresh_stock = Mock()
    solver.scene = Mock(return_value=Scene.RECRUIT_MAIN)

    def locate(name, **kwargs):
        if solver.recruit_index == 2 and name == "recruit/recruit_lock":
            return (10, 10)
        if name == "recruit/begin_recruit":
            return (20, 20)
        if name == "recruit/refresh":
            return (30, 30)

    def enter(pos):
        assert pos == (20, 20) and solver.tap.call_count == 1
        solver.scene.return_value = Scene.RECRUIT_TAGS

    solver.find.side_effect = locate
    solver.tap.side_effect = enter
    solver.back.side_effect = lambda: setattr(
        solver.scene, "return_value", Scene.RECRUIT_MAIN
    )
    assert solver.run() == ({}, {})
    assert manual.get_queued_for_slot(1) == entry
    assert [event["slot"] for event in events("recognition_failed")] == [1]
    assert [event["slot"] for event in events("slot_observed")] == [1, 2]
    for kind in ("tags_observed", "refresh_requested", "start_requested"):
        assert not events(kind)
    solver.tap_element.assert_not_called()
    solver.back.assert_called_once()


@pytest.mark.parametrize("action", ["hire", "refresh"])
def test_targeted_action_requires_readable_text_even_when_five_tags_match(
    income_db, action, monkeypatch
):
    monkeypatch.setattr(
        recruit,
        "tag_template",
        {"新手": recruit.tag_template["新手"], **recruit.tag_template},
    )
    names = ["新手", "近战位", "输出", "先锋干员", "费用回复"]
    solver = make_solver()
    tag_frame(solver, names)
    solver._recorder.observe_tags(1, dict(zip(names, tag_positions().values())))
    slot = actions.snapshot()["slots"][0]
    params = {"tags": []} if action == "hire" else {}
    actions.submit(dict(slot=1, action=action, version=slot["version"], **params))
    # 纯黑格对所有模板都得零分，不能使用模型中的第一个标签。
    solver.recog._img[550:620, 560:775] = 0
    solver.scene_graph_navigation = Mock()
    solver._observe_refresh_stock = Mock(return_value={"available": 1})
    solver.scene = Mock(
        side_effect=lambda: (
            Scene.RECRUIT_TAGS
            if solver.tap.called and not solver.back.called
            else Scene.RECRUIT_MAIN
        )
    )
    solver.find.side_effect = lambda name, **_: (20, 20)
    solver.run_actions()
    assert not events("refresh_requested")
    assert not events("start_requested")
    assert [event["slot"] for event in events("recognition_failed")] == [1]
    assert actions.snapshot()["errors"][0]["slot"] == 1
    solver.tap.assert_called_once_with((20, 20))
    solver.tap_element.assert_not_called()


def test_tied_tag_templates_do_not_depend_on_model_order(monkeypatch):
    solver = make_solver()
    tag_frame(solver, TAG_NAMES)
    monkeypatch.setitem(
        recruit.tag_template, "新手", recruit.tag_template[TAG_NAMES[0]]
    )
    assert solver.get_recruit_tag() is False
    assert solver._tag_observations is None


def test_restart_only_schedules_submitted_manual_choices(income_db):
    entry = queued_entry(slot=3)
    scheduler = SimpleNamespace(tasks=[])
    actions.restore_pending(scheduler)
    actions.restore_pending(scheduler)
    assert [task.meta_data for task in scheduler.tasks] == ["recruit_actions"]
    manual.cancel(entry["id"])
    solver = make_solver()
    solver.scene_graph_navigation = Mock()
    solver.run_actions()
    solver.scene_graph_navigation.assert_not_called()
    solver.tap.assert_not_called()
    solver.tap_element.assert_not_called()


@pytest.mark.parametrize("state", ["available", "completed", "cancelled", "changed"])
def test_targeted_task_never_automates_other_slots(income_db, state):
    entry = queued_entry(slot=3)
    solver = make_solver()
    solver.scene_graph_navigation = Mock()
    solver.check_current_focus = Mock()
    solver.recog.update = Mock()
    solver._observe_refresh_stock = Mock()
    solver.scene = Mock(return_value=Scene.RECRUIT_MAIN)
    solver.recruit_tags = Mock(side_effect=AssertionError("不应执行自动招募"))
    positions = tag_positions()
    if state == "changed":
        positions["防护"] = positions.pop("爆发")
    solver.get_recruit_tag = Mock(return_value=positions)
    button = "recruit/recruit_done" if state == "completed" else "recruit/begin_recruit"

    def locate(name, **kwargs):
        assert solver.recruit_index == 3
        if name == "recruit/job_requirements" and solver.tap_element.called:
            return (10, 10)
        if name == button:
            return (20, 20)

    solver.find = Mock(side_effect=locate)

    def enter(pos):
        if state == "cancelled":
            manual.cancel(entry["id"])
        solver.scene.return_value = Scene.RECRUIT_TAGS

    def leave(*args):
        assert solver._slot_log_parent["slot"] == 3
        solver.scene.return_value = Scene.RECRUIT_MAIN

    solver.tap.side_effect = enter
    solver.tap_element.side_effect = leave
    solver.back.side_effect = leave
    solver.run_actions()
    assert solver._slot_log_parent is None
    solver.recruit_tags.assert_not_called()
    if state == "available":
        solver.tap_element.assert_called_once_with("recruit/start_recruit")
        assert stored(entry["id"])["status"] == "applied"
    else:
        solver.tap_element.assert_not_called()
        assert stored(entry["id"])["status"] == (
            "cancelled" if state == "cancelled" else "stale"
        )
        if state == "completed":
            solver.tap.assert_not_called()
        else:
            solver.back.assert_called_once_with()


@pytest.mark.parametrize("cancelled", [False, True])
@pytest.mark.parametrize("returned", [False, True])
def test_manual_choices_require_main_between_slots(income_db, cancelled, returned):
    first = queued_entry(slot=2)
    second = queued_entry(slot=3, group="h" * 32)
    solver = make_solver()
    solver.scene_graph_navigation = Mock()
    solver.check_current_focus = Mock()
    solver.recog.update = Mock()
    solver._observe_refresh_stock = Mock()
    solver.scene = Mock(return_value=Scene.RECRUIT_MAIN)
    solver.wait_for_scene_stable.side_effect = lambda target: solver.scene() == target
    opened = []
    started = []

    def locate(name, **kwargs):
        if name == "recruit/begin_recruit":
            return (solver.recruit_index, 10)
        if name == "recruit/job_requirements" and started:
            return (10, 10)

    def enter(pos):
        opened.append(pos[0])
        if pos[0] == 2 and cancelled:
            manual.cancel(first["id"])
        solver.scene.return_value = Scene.RECRUIT_TAGS

    def back():
        # 第一次返回没有生效。两位的标签相同，不能靠比对标签区分。
        if returned and solver.back.call_count > 1:
            solver.scene.return_value = Scene.RECRUIT_MAIN

    def start(name):
        started.append(opened[-1])
        solver.scene.return_value = Scene.RECRUIT_MAIN

    solver.find.side_effect = locate
    solver.tap.side_effect = enter
    solver.back.side_effect = back
    solver.tap_element.side_effect = start
    solver.get_recruit_tag = Mock(
        side_effect=[tag_positions() if cancelled else False, tag_positions()]
    )
    solver.run_actions()

    assert opened == ([2, 3] if returned else [2])
    assert started == ([3] if returned else [])
    assert stored(second["id"])["status"] == ("applied" if returned else "queued")
    assert [e["slot"] for e in events("start_requested")] == ([3] if returned else [])
    assert bool(events("tags_observed")) == (cancelled or returned)
    assert {e["slot"] for e in events("tags_observed")} <= set(opened)


def test_manual_choice_changes_duration_without_changing_tags(income_db):
    entry = dual_choice_entry()
    chosen = manual.choose(entry["id"], ["爆发"], minutes=230)
    assert chosen["duration_minutes"] == 230
    assert chosen["expected_star"] == 1
    solver = make_solver()
    solver.get_recruit_time = Mock(side_effect=lambda mode: 3 if mode == "hour" else 50)
    prepare_tag_page(solver)
    solver.transition()
    solver.tap_element.assert_called_once_with("recruit/start_recruit")
    assert events("start_requested")[0]["payload"]["duration_minutes"] == 230
    assert "THRM-EX" in [op["name"] for op in solver.agent_choose[1]["result"]]


@pytest.mark.parametrize("selected", [["新手"], ["新手", "狙击干员"]])
def test_manual_starter_choice_uses_one_hour_without_saved_combo(
    income_db, monkeypatch, selected
):
    tags = ["新手", "支援机械", "治疗", "远程位", "狙击干员"]
    item, _ = manual.save_pending(
        1,
        "g" * 32,
        "manual_rare_tag",
        tags,
        [combination(["支援机械"], 1), combination(["治疗"], 3)],
    )
    app = Flask(__name__)
    app.token = "manual-starter"
    app.register_blueprint(recruitment.recruitment_bp)
    web = app.test_client()
    monkeypatch.setattr(recruitment, "_schedule_recruit", Mock(return_value=True))

    def submit(choice, minutes):
        return web.post(
            "/recruitment/manual",
            headers={"token": app.token},
            json={"id": item["id"], "tags": choice, "minutes": minutes},
        )

    assert submit(["新手", "治疗"], 60).status_code == 400
    assert submit(["治疗"], 60).status_code == 400
    assert submit(["新手"], 540).status_code == 400
    assert submit(["新手", "先锋干员"], 60).status_code == 400
    assert stored(item["id"])["status"] == "awaiting_choice"
    response = submit(selected, 60)
    assert response.status_code == 200
    assert response.json["item"]["expected_star"] == 2
    assert manual.get_queued_for_slot(1)["duration_minutes"] == 60

    solver = make_solver()
    prepare_tag_page(solver, dict(zip(tags, tag_positions().values())))
    solver.tag_not_choosed.side_effect = lambda image: (
        tags[image[0, 0, 0]] not in selected
    )
    solver.get_recruit_time.side_effect = lambda mode: 1 if mode == "hour" else 0
    solver.transition()
    solver.tap_element.assert_called_once_with("recruit/start_recruit")
    assert stored(item["id"])["status"] == "applied"
    request = events("start_requested")[0]["payload"]
    assert request["selected_tags"] == selected
    assert request["duration_minutes"] == 60
    assert request["expected_star"] == 2
    if "狙击干员" in selected:
        assert [op["name"] for op in request["candidates"]] == ["巡林者"]


def test_manual_choice_rejects_unexpected_selected_tag(income_db):
    entry = queued_entry()
    solver = make_solver()
    prepare_tag_page(solver)
    solver.tag_not_choosed = Mock(return_value=False)
    solver.transition()
    solver.back.assert_called_once_with()
    solver.tap_element.assert_not_called()
    assert stored(entry["id"])["status"] == "queued"


def test_changed_tag_group_marks_selection_stale(income_db):
    entry = queued_entry()
    solver = make_solver()
    changed = dict(tag_positions())
    changed.pop("元素")
    changed["防护"] = (560, 770)
    solver.scene = Mock(return_value=Scene.RECRUIT_TAGS)
    solver.get_recruit_tag = Mock(return_value=changed)
    solver.recruit_tags = Mock()
    solver._load_manual_entries()

    solver.transition()

    assert stored(entry["id"])["status"] == "stale"
    assert stored(entry["id"])["status_detail"] == "tag_group_changed"
    assert solver.agent_choose == {}
    solver.recruit_tags.assert_called_once()


def test_awaiting_choice_with_same_tags_survives_tag_observation(income_db):
    item, _ = manual.save_pending(
        1,
        "a" * 32,
        "manual_five_star",
        TAG_NAMES,
        [combination(("爆发",), 5)],
        recommended=combination(("爆发",), 5),
        expected_star=5,
    )
    solver = make_solver()
    solver.recruit_tags = Mock()
    solver.scene = Mock(return_value=Scene.RECRUIT_TAGS)
    solver.get_recruit_tag = Mock(return_value=tag_positions())
    solver._load_manual_entries()

    solver.transition()

    assert stored(item["id"])["status"] == "awaiting_choice"
    assert solver.agent_choose == {}
    solver.recruit_tags.assert_called_once()


def test_awaiting_choice_with_changed_tags_becomes_stale(income_db):
    item, _ = manual.save_pending(
        1,
        "a" * 32,
        "manual_five_star",
        TAG_NAMES,
        [combination(("爆发",), 5)],
        recommended=combination(("爆发",), 5),
        expected_star=5,
    )
    changed = dict(tag_positions())
    changed.pop("元素")
    changed["防护"] = (560, 770)
    solver = make_solver()
    solver.recruit_tags = Mock()
    solver.scene = Mock(return_value=Scene.RECRUIT_TAGS)
    solver.get_recruit_tag = Mock(return_value=changed)
    solver._load_manual_entries()

    solver.transition()

    assert stored(item["id"])["status"] == "stale"
    assert stored(item["id"])["status_detail"] == "tag_group_changed"


def test_manual_three_star_choice_is_not_refreshed(income_db, monkeypatch):
    monkeypatch.setattr(recruit.config.conf, "recruitment_permit", 30)
    entry = queued_entry(
        stars=3,
        selected=("爆发",),
        candidates=[{"char_id": "char_121_lava", "name": "炎熔", "stars": 3}],
    )
    solver = make_solver()
    solver.scene = Mock(return_value=Scene.RECRUIT_TAGS)
    solver.get_recruit_tag = Mock(return_value=tag_positions())
    solver.find = Mock(
        side_effect=lambda name, **_: (
            ((10, 10), (20, 20))
            if name in {"recruit/refresh", "recruit/job_requirements"}
            else None
        )
    )
    solver._load_manual_entries()

    solver.transition()

    assert all(
        call.args[0] != "recruit/refresh"
        for call in solver.find.call_args_list
        if call.args
    )
    assert events("refresh_requested") == []
    solver.tap_element.assert_called_once_with("recruit/start_recruit")
    assert stored(entry["id"])["status"] == "applied"


@pytest.mark.parametrize(
    "target",
    ["recruit/job_requirements", "recruit/recruit_lock", "recruit/recruit_done"],
)
def test_occupied_slot_marks_selection_stale(income_db, target):
    entry = queued_entry()
    solver = make_solver()
    solver.scene = Mock(return_value=Scene.RECRUIT_MAIN)
    solver.find = Mock(
        side_effect=lambda name, **_: ((10, 10), (20, 20)) if name == target else None
    )
    solver._load_manual_entries()

    solver.transition()

    assert stored(entry["id"])["status"] == "stale"
    assert stored(entry["id"])["status_detail"] == "slot_state_changed"
    assert manual.get_queued_for_slot(1) is None


def test_no_permit_keeps_selection_queued_with_detail(income_db):
    entry = queued_entry()
    solver = make_solver()
    solver.get_ticket_number = Mock(return_value=0)
    prepare_tag_page(solver)

    solver.transition()

    assert stored(entry["id"])["status"] == "queued"
    assert stored(entry["id"])["status_detail"] == "no_permit"
    assert solver.recruit_index == 2
    solver.tap_element.assert_not_called()
    assert manual.get_queued_for_slot(1)["id"] == entry["id"]


def test_unstable_start_scene_keeps_selection_queued(income_db, monkeypatch):
    monkeypatch.setattr(recruit.config.conf, "recruitment_permit", 0)
    entry = queued_entry()
    solver = make_solver()
    solver.wait_for_scene_stable = Mock(return_value=False)
    prepare_tag_page(solver)

    solver.transition()

    assert stored(entry["id"])["status"] == "queued"
    assert solver.recruit_index == 1
    assert solver.agent_choose[1]["choosed"] is False
    assert events("start_requested")

    solver.wait_for_scene_stable = Mock(return_value=True)
    solver.transition()

    solver.tap_element.assert_called_once_with("recruit/start_recruit")
    assert stored(entry["id"])["status"] == "applied"
    assert solver.recruit_index == 2
    assert len(events("start_requested")) == 1


def test_unconfirmed_manual_start_does_not_reopen_available_slot(income_db):
    entry = queued_entry()
    solver = make_solver()
    prepare_tag_page(solver)
    solver.wait_for_scene_stable = Mock(return_value=False)
    solver.transition()
    solver.scene.return_value = Scene.RECRUIT_MAIN
    solver._observe_refresh_stock = Mock()
    solver.find = Mock(
        side_effect=lambda name, **_: (
            (20, 20) if name == "recruit/begin_recruit" else None
        )
    )
    solver.transition()
    solver.tap.assert_not_called()
    solver.tap_element.assert_called_once_with("recruit/start_recruit")
    assert stored(entry["id"])["status"] == "queued"
    assert solver.recruit_index == 2


def test_start_confirmation_marks_applied_once(income_db, monkeypatch):
    monkeypatch.setattr(recruit.config.conf, "recruitment_permit", 0)
    entry = queued_entry()
    solver = make_solver()
    solver.find = Mock(
        side_effect=lambda name, **_: (
            ((10, 10), (20, 20)) if name == "recruit/job_requirements" else None
        )
    )
    applied = Mock(side_effect=manual.mark_applied)
    monkeypatch.setattr(recruit.recruitment_manual, "mark_applied", applied)
    prepare_tag_page(solver)

    solver.transition()

    applied.assert_called_once_with(entry["id"])
    assert stored(entry["id"])["status"] == "applied"
    assert stored(entry["id"])["applied_at"] is not None
    assert events("start_confirmed")


@pytest.mark.parametrize("read_error", [None, RuntimeError("unreadable slot")])
def test_return_to_main_without_running_slot_keeps_manual_choice(
    income_db, monkeypatch, read_error
):
    monkeypatch.setattr(recruit.config.conf, "recruitment_permit", 0)
    entry = queued_entry()
    solver = make_solver()
    solver.find = Mock(side_effect=read_error, return_value=None)
    prepare_tag_page(solver)

    solver.transition()

    assert stored(entry["id"])["status"] == "queued"
    assert stored(entry["id"])["applied_at"] is None
    assert manual.get_queued_for_slot(1)["id"] == entry["id"]
    assert events("start_confirmed") == []
    solver.tap_element.assert_called_once_with("recruit/start_recruit")
    solver.sleep.assert_not_called()
    assert solver.recruit_index == 2

    # 下轮再次看到原标签时继续执行，看到招募中状态后才结束待执行选择。
    later = make_solver(run_id="manual-two", now=1793103000.0)
    later.find = Mock(
        side_effect=lambda name, **_: (
            ((10, 10), (20, 20)) if name == "recruit/job_requirements" else None
        )
    )
    prepare_tag_page(later)
    later.transition()

    assert stored(entry["id"])["status"] == "applied"
    assert manual.get_queued_for_slot(1) is None
    assert len(events("start_confirmed")) == 1
    later.tap_element.assert_called_once_with("recruit/start_recruit")
    later.sleep.assert_not_called()


def test_cache_read_failure_keeps_existing_flow(monkeypatch):
    solver = make_solver()
    monkeypatch.setattr(
        recruit.recruitment_manual,
        "list_active",
        Mock(side_effect=sqlite3.OperationalError("disk")),
    )

    solver._load_manual_entries()

    assert solver._manual_entries == {}


def test_run_start_cache_keeps_active_rows_per_slot(income_db):
    item, _ = manual.save_pending(
        1,
        "a" * 32,
        "manual_five_star",
        TAG_NAMES,
        [combination(("爆发",), 5)],
        recommended=combination(("爆发",), 5),
        expected_star=5,
    )
    queued = queued_entry(slot=2, group="b" * 32)
    solver = make_solver()

    solver._load_manual_entries()

    assert set(solver._manual_entries) == {1, 2}
    assert solver._manual_entries[1]["id"] == item["id"]
    assert solver._manual_entries[1]["status"] == "awaiting_choice"
    assert solver._manual_entries[2]["id"] == queued["id"]
    assert solver._manual_entries[2]["status"] == "queued"


def test_save_failure_keeps_existing_rare_notification(income_db, monkeypatch):
    solver = policy_solver()
    notify = Mock()
    monkeypatch.setattr(recruit, "send_message", notify)
    monkeypatch.setattr(
        recruit.recruitment_manual,
        "save_pending",
        Mock(side_effect=sqlite3.OperationalError("disk")),
    )

    solver.recruit_tags({"高级资深干员": (0, 0), "输出": (1, 1)})

    notify.assert_called_once()
    assert solver.recruit_index == 2
    solver.back.assert_called_once_with()
    assert solver.agent_choose == {}
    assert events("decision") == []


def test_pending_notification_is_sent_once_per_tag_group(income_db, monkeypatch):
    solver = policy_solver()
    notify = Mock()
    monkeypatch.setattr(recruit, "send_message", notify)
    tags = {"高级资深干员": (0, 0), "输出": (1, 1)}

    solver.recruit_tags(tags)
    assert notify.call_count == 1
    assert solver.recruit_index == 2

    solver.recruit_index = 1
    solver.recruit_tags(tags)
    assert notify.call_count == 1
    with record._conn() as connection:
        rows = connection.execute(
            "SELECT COUNT(*) FROM recruitment_manual_selection"
        ).fetchone()
    assert rows[0] == 1


def test_cancelled_before_tag_page_is_not_applied(income_db):
    entry = queued_entry()
    solver = make_solver()
    solver._load_manual_entries()
    manual.cancel(entry["id"])
    solver.scene = Mock(return_value=Scene.RECRUIT_TAGS)
    solver.get_recruit_tag = Mock(return_value=tag_positions())
    solver.recruit_tags = Mock()

    solver.transition()

    assert solver.agent_choose == {}
    assert solver._manual_entries == {}
    assert events("start_requested") == []
    solver.tap_element.assert_not_called()
    solver.recruit_tags.assert_called_once()


def test_changed_selection_before_tag_page_uses_latest(income_db, monkeypatch):
    monkeypatch.setattr(recruit.config.conf, "recruitment_permit", 0)
    entry = dual_choice_entry(("爆发",))
    solver = make_solver()
    solver._load_manual_entries()
    manual.choose(entry["id"], ["生存"])
    solver.scene = Mock(return_value=Scene.RECRUIT_TAGS)
    solver.get_recruit_tag = Mock(return_value=tag_positions())

    solver.transition()

    assert solver.agent_choose[1]["tags"] == ["生存"]
    assert solver.agent_choose[1]["level"] == 4
    started = events("start_requested")
    assert started[0]["payload"]["selected_tags"] == ["生存"]
    assert started[0]["payload"]["expected_star"] == 4
    assert stored(entry["id"])["status"] == "applied"


@pytest.mark.parametrize("edit", ["cancel", "tags", "minutes"])
def test_edit_during_final_screen_check_prevents_manual_start(income_db, edit):
    entry = dual_choice_entry()
    solver = make_solver()
    prepare_tag_page(solver)
    original = solver.tag_not_choosed.side_effect

    def compare(image):
        if TAG_NAMES[image[0, 0, 0]] == "元素":
            if edit == "cancel":
                manual.cancel(entry["id"])
            elif edit == "tags":
                manual.choose(entry["id"], ["生存"])
            else:
                manual.choose(entry["id"], ["爆发"], minutes=230)
        return original(image)

    solver.tag_not_choosed.side_effect = compare
    solver.transition()
    solver.tap_element.assert_not_called()
    solver.back.assert_called_once_with()
    assert events("start_requested") == []
    assert stored(entry["id"])["status"] == (
        "cancelled" if edit == "cancel" else "queued"
    )


def test_manual_start_blocks_changes_until_confirmation(income_db, monkeypatch):
    entry = dual_choice_entry()
    with record._conn() as db:
        db.execute("INSERT INTO inventory VALUES ('招聘许可',3)")
        db.commit()
    app = Flask(__name__)
    app.token = "start-test"
    app.register_blueprint(recruitment.recruitment_bp)
    web = app.test_client()
    headers = {"token": app.token}
    schedule = Mock(return_value=True)
    monkeypatch.setattr(recruitment, "_schedule_recruit", schedule)
    solver = make_solver()
    prepare_tag_page(solver)
    changes = []

    def attempt_edit(*_):
        changes.append(
            web.delete(
                f"/recruitment/manual/{entry['id']}", headers=headers
            ).status_code
        )
        changes.append(
            web.post(
                "/recruitment/manual",
                headers=headers,
                json={"id": entry["id"], "tags": ["生存"]},
            ).status_code
        )
        return True

    solver.tap_element.side_effect = attempt_edit
    solver.wait_for_scene_stable.side_effect = attempt_edit
    solver.transition()
    assert changes == [409, 409, 409, 409]
    schedule.assert_not_called()
    solver.tap_element.assert_called_once_with("recruit/start_recruit")
    assert stored(entry["id"])["status"] == "applied"
    assert events("start_requested")[0]["payload"]["selected_tags"] == ["爆发"]
    assert len(events("start_confirmed")) == 1
    assert actions.snapshot()["stock"]["hire"]["count"] == 2


def test_unstable_start_reserves_until_next_observation(income_db):
    entry = queued_entry()
    solver = make_solver()
    prepare_tag_page(solver)
    solver.wait_for_scene_stable.return_value = False
    solver.transition()
    with pytest.raises(manual.ManualSelectionConflict):
        manual.cancel(entry["id"])
    solver.scene.return_value = Scene.RECRUIT_MAIN
    solver._observe_refresh_stock = Mock()
    solver.find = Mock(return_value=None)
    solver.transition()
    assert manual.cancel(entry["id"])["status"] == "cancelled"
    solver.tap_element.assert_called_once()


def test_interrupted_start_releases_claim_and_rechecks_slot_after_restart(income_db):
    entry = queued_entry()
    solver = make_solver()
    prepare_tag_page(solver)
    solver.wait_for_scene_stable.return_value = False
    solver.transition()
    assert manual.get_queued_for_slot(1)["status_detail"] == "starting"
    actions.restore_pending(SimpleNamespace(tasks=[]))
    assert manual.get_queued_for_slot(1)["status_detail"] is None
    later = make_solver(run_id="resumed")
    later.scene = Mock(return_value=Scene.RECRUIT_MAIN)
    later.scene_graph_navigation = Mock()
    later.check_current_focus = Mock()
    later.recog.update = Mock()
    later._observe_refresh_stock = Mock()
    later._observe_recruiting_slot = Mock()
    later.run_actions()
    later.tap.assert_not_called()
    later.tap_element.assert_not_called()
    assert stored(entry["id"])["status"] == "stale"


def test_start_claim_failure_never_clicks(income_db, monkeypatch):
    entry = queued_entry()
    solver = make_solver()
    prepare_tag_page(solver)
    monkeypatch.setattr(
        manual, "claim_start", Mock(side_effect=sqlite3.OperationalError("locked"))
    )
    solver.transition()
    solver.tap_element.assert_not_called()
    assert not events("start_requested")
    assert manual.cancel(entry["id"])["status"] == "cancelled"


def test_cancelled_before_start_does_not_consume_permit(income_db, monkeypatch):
    monkeypatch.setattr(recruit.config.conf, "recruitment_permit", 0)
    entry = queued_entry()
    solver = make_solver()
    cancelled = []

    def read_time(mode):
        if not cancelled:
            manual.cancel(entry["id"])
            cancelled.append(True)
        return 9 if mode == "hour" else 0

    solver.get_recruit_time = Mock(side_effect=read_time)
    prepare_tag_page(solver)

    solver.transition()

    assert solver.tap_element.call_count == 0
    assert events("start_requested") == []
    assert solver.ticket_number == 5
    assert solver.recruit_index == 2
    solver.back.assert_called_once_with()
    assert solver.agent_choose == {}
    assert stored(entry["id"])["status"] == "cancelled"


def test_changed_selection_before_start_skips_start(income_db, monkeypatch):
    monkeypatch.setattr(recruit.config.conf, "recruitment_permit", 0)
    entry = dual_choice_entry(("爆发",))
    solver = make_solver()
    changed = []

    def read_time(mode):
        if not changed:
            manual.choose(entry["id"], ["生存"])
            changed.append(True)
        return 9 if mode == "hour" else 0

    solver.get_recruit_time = Mock(side_effect=read_time)
    prepare_tag_page(solver)

    solver.transition()

    assert solver.tap_element.call_count == 0
    assert events("start_requested") == []
    assert solver.recruit_index == 2
    assert solver.agent_choose == {}
    queued = manual.get_queued_for_slot(1)
    assert queued["id"] == entry["id"]
    assert queued["selected_tags"] == ["生存"]


@pytest.mark.parametrize("tags, minutes", [(["生存"], 540), (["爆发"], 230)])
def test_reselection_after_first_tap_never_combines_two_choices(
    income_db, tags, minutes
):
    entry = dual_choice_entry()
    solver = make_solver()
    prepare_tag_page(solver)
    solver.tag_not_choosed = Mock(return_value=True)
    solver.transition()
    solver.tap.assert_called_once_with(tag_positions()["爆发"])
    manual.choose(entry["id"], tags, minutes=minutes)
    solver.tag_not_choosed.return_value = False
    solver.transition()
    solver.back.assert_called_once_with()
    solver.tap_element.assert_not_called()
    assert events("start_requested") == []
    assert manual.get_queued_for_slot(1)["selected_tags"] == tags
    assert manual.get_queued_for_slot(1)["duration_minutes"] == minutes


def test_queue_read_failure_preserves_regular_recruitment(monkeypatch):
    solver = make_solver()
    monkeypatch.setattr(
        record, "_conn", Mock(side_effect=sqlite3.OperationalError("locked"))
    )
    solver.check_current_focus = Mock()
    solver.transition = Mock(return_value=True)
    assert solver.run() == ({}, {})
    solver.transition.assert_called_once_with()


def test_cancelled_during_time_adjustment_abandons_choice_on_retry(income_db):
    entry = queued_entry()
    solver = make_solver()
    solver.get_recruit_time = Mock(side_effect=lambda mode: 8 if mode == "hour" else 0)
    cancelled = []

    def adjust(*args, **kwargs):
        if not cancelled:
            manual.cancel(entry["id"])
            cancelled.append(True)

    solver.choose_time = Mock(side_effect=adjust)
    prepare_tag_page(solver)

    solver.transition()

    assert solver.tap_element.call_count == 0

    solver.get_recruit_time = Mock(side_effect=lambda mode: 9 if mode == "hour" else 0)
    solver.recruit_tags = Mock()
    solver.transition()

    assert events("start_requested") == []
    assert solver._manual_entries == {}
    assert stored(entry["id"])["status"] == "cancelled"
    solver.tap_element.assert_not_called()


def test_main_scene_no_permit_records_detail_for_queued_selection(income_db):
    entry = queued_entry()
    solver = make_solver()
    solver.scene = Mock(return_value=Scene.RECRUIT_MAIN)
    solver.get_ticket_number = Mock(return_value=0)
    solver.find = Mock(
        side_effect=lambda name, **_: (
            ((10, 10), (20, 20)) if name == "recruit/begin_recruit" else None
        )
    )
    solver._load_manual_entries()

    solver.transition()

    assert stored(entry["id"])["status"] == "queued"
    assert stored(entry["id"])["status_detail"] == "no_permit"
    assert solver.recruit_index == 2


def test_dual_tag_selection_uses_highest_calculable_guarantee(income_db, monkeypatch):
    monkeypatch.setattr(recruit.config.conf, "recruitment_permit", 0)
    combos = [combination(("爆发",), 6), combination(("生存",), 4)]
    item, _ = manual.save_pending(
        1,
        "i" * 32,
        "manual_rare_tag",
        TAG_NAMES,
        combos,
        recommended=combos[0],
        expected_star=6,
    )
    manual.choose(item["id"], ["爆发", "生存"])
    solver = make_solver()
    prepare_tag_page(solver)

    solver.transition()

    assert solver.agent_choose[1]["tags"] == ["爆发", "生存"]
    assert solver.agent_choose[1]["level"] == 6
    started = events("start_requested")
    assert started[0]["payload"]["selected_tags"] == ["爆发", "生存"]
    assert started[0]["payload"]["expected_star"] == 6
    assert started[0]["payload"]["duration_minutes"] == 540
    assert stored(item["id"])["status"] == "applied"
