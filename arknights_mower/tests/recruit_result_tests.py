from pathlib import Path
from unittest.mock import Mock, call

import cv2
import numpy as np
import pytest

from arknights_mower.data import agent_profession
from arknights_mower.solvers import recruit
from arknights_mower.utils import solver as base_solver
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.recognize import RecognizeError, Recognizer, Scene


@pytest.fixture(autouse=True)
def isolated_recruitment_recording(monkeypatch):
    monkeypatch.setattr(recruit, "RecruitmentRecorder", Mock())


def result_frame(name, left=750):
    path = Path(__file__).parent / f"fixtures/recruit_result_{name}.png"
    crop = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    assert crop is not None
    frame = np.zeros((1080, 1920), dtype=np.uint8)
    frame[730:860, left : left + crop.shape[1]] = crop
    return frame


def low_confidence_result_frame():
    frame = result_frame("lava_ready_20261002")
    # 遮住姓名本身，避免低分样本依赖右侧信物的亮度。
    frame[755:800, 900:1160] = 0
    return frame


def make_solver(state="animation"):
    device = Mock()
    recog = Recognizer(device)
    # 日志调度-20261002-065219.zip：职业、姓名与信物区域。
    # animation: 1790895139359432800.jpg; ready: 1790895140736340800.jpg。
    recog._gray = result_frame(f"lava_{state}_20261002")
    solver = recruit.RecruitSolver(device, recog)
    solver.scene = Mock(return_value=Scene.RECRUIT_AGENT)
    solver.tap = Mock()
    return solver


def profession_icon(expected):
    return Mock(
        side_effect=lambda resource: (
            ((790, 749), (890, 849))
            if resource == f"recruit/riic_res/{agent_profession[expected]}"
            else None
        )
    )


def test_result_without_profession_keeps_display_open():
    solver = make_solver()
    solver.sleep = Mock()
    assert solver.find("recruit/agent_token") is not None
    assert all(solver.find(name) is None for name in recruit.job_list)

    assert solver.transition() is True

    assert solver.sleep.call_args_list == [call(1)] * 4
    assert solver.result_agent == {}
    assert solver.recruit_index == 1
    solver.tap.assert_not_called()


def test_ready_result_is_recorded_before_one_dismissal():
    solver = make_solver("ready")
    solver.sleep = Mock()
    records_at_tap = []
    solver.tap.side_effect = lambda *_: records_at_tap.append(dict(solver.result_agent))

    solver.transition()

    assert solver.result_agent == {1: "炎熔"}
    assert records_at_tap == [{1: "炎熔"}]
    solver.tap.assert_called_once_with((500, 500))
    solver.sleep.assert_not_called()


def test_visible_caster_matches_only_eligible_names_at_global_width(monkeypatch):
    solver = make_solver("ready")
    match = cv2.matchTemplate
    widths = []

    def track_match(image, template, method):
        if method == cv2.TM_CCORR_NORMED:
            widths.append(template.shape[1])
        return match(image, template, method)

    monkeypatch.setattr(cv2, "matchTemplate", track_match)
    solver.transition()

    eligible = sum(
        agent_profession[recruit.recruit_agent[key]["name"]] == "CASTER"
        for key in recruit.recruit_res_template
    )
    global_width = max(t.shape[1] for t in recruit.recruit_res_template.values())
    assert widths == [global_width] * eligible
    assert solver.result_agent == {1: "炎熔"}


def test_blank_name_retries_same_slot_until_clear():
    solver = make_solver("ready")
    ready = solver.recog.gray.copy()
    solver.recog._gray[730:860, 900:1800] = 0
    solver.sleep = Mock(side_effect=lambda _: setattr(solver.recog, "_gray", ready))
    solver.transition()
    solver.sleep.assert_called_once_with(1)
    assert solver.result_agent == {1: "炎熔"}
    solver.tap.assert_called_once_with((500, 500))


@pytest.mark.parametrize(
    ("sigma", "matched_profession"), [(4, "PIONEER"), (10, "TANK")]
)
def test_weak_profession_icon_requires_agreement_with_full_name_pool(
    sigma, matched_profession
):
    solver = make_solver()
    frame = np.zeros((1080, 1920), dtype=np.uint8)
    icon = recruit.loadres("recruit/riic_res/PIONEER", True)
    frame[749:849, 790:890] = icon
    name = recruit.recruit_res_template["char_222_bpipe"]
    h, w = name.shape
    frame[853 - h : 853, 902 : 902 + w] = name
    blurred = frame.copy()
    blurred[749:849, 790:890] = cv2.GaussianBlur(icon, (0, 0), sigma)
    solver.recog._gray = blurred
    assert [job for job in recruit.job_list if solver.find(job)] == [
        f"recruit/riic_res/{matched_profession}"
    ]

    def reveal_icon(_):
        assert solver.result_agent == {}
        solver.tap.assert_not_called()
        solver.recog._gray = frame

    solver.sleep = Mock(side_effect=reveal_icon)
    solver.transition()

    assert solver.result_agent == {1: "风笛"}
    if matched_profession == "PIONEER":
        solver.sleep.assert_not_called()
    else:
        solver.sleep.assert_called_once_with(1)
    solver.tap.assert_called_once_with((500, 500))


@pytest.mark.parametrize(
    ("fixture", "expected", "date", "left"),
    [
        ("12f", "12F", "20261211", 750),
        ("mayer", "梅尔", "20261104", 750),
        ("pinecone", "松果", "20261104", 750),
        ("adnachiel", "安德切尔", "20261104", 750),
        ("ansel", "安赛尔", "20261104", 750),
        ("beanstalk", "豆苗", "20260926", 890),
        ("jessica", "杰西卡", "20260926", 890),
    ],
)
def test_screenshot_results_are_recorded_before_dismissal(
    fixture, expected, date, left
):
    solver = make_solver()
    solver.recog._gray = result_frame(f"{fixture}_{date}", left)
    if left == 890:
        # 旧样本仅保留姓名区域，职业图标位置由外部替身提供。
        solver.find = profession_icon(expected)
    solver.sleep = Mock()
    records_at_tap = []
    solver.tap.side_effect = lambda *_: records_at_tap.append(dict(solver.result_agent))

    solver.transition()

    assert solver.result_agent == {1: expected}
    assert records_at_tap == [{1: expected}]
    solver.tap.assert_called_once_with((500, 500))
    solver.sleep.assert_not_called()


def test_obscured_middle_character_does_not_confirm_a_short_name():
    solver = make_solver()
    frame = result_frame("jessica_20260926", 890)
    frame[749:849, 790:890] = recruit.loadres("recruit/riic_res/SNIPER", True)
    # 遮暗“西”后，仍需保留“卡”的笔画，避免把“杰”误认成“黑”。
    frame[730:860, 1022:1137] //= 2
    solver.recog._gray = frame
    solver.sleep = Mock()

    solver.transition()

    assert solver.result_agent == {}
    solver.tap.assert_not_called()


@pytest.mark.parametrize("light_x", [1040, 1540])
def test_short_name_keeps_nearby_marks_but_ignores_distant_light(light_x):
    solver = make_solver()
    frame = np.zeros((1080, 1920), dtype=np.uint8)
    frame[749:849, 790:890] = recruit.loadres("recruit/riic_res/SPECIAL", True)
    name = recruit.recruit_res_template["char_272_strong"]
    height, width = name.shape
    frame[853 - height : 853, 902 : 902 + width] = name
    frame[749:849, light_x : light_x + 100] = 255
    solver.recog._gray = frame
    solver.sleep = Mock()

    solver.transition()

    if light_x == 1040:
        assert solver.result_agent == {}
        solver.tap.assert_not_called()
    else:
        assert solver.result_agent == {1: "孑"}
        solver.tap.assert_called_once_with((500, 500))
        solver.sleep.assert_not_called()


@pytest.mark.parametrize(
    "expected",
    [
        "梅",
        "梅尔",
        "红",
        "红云",
        "红豆",
        "黑",
        "黑角",
        "阿",
        "阿消",
        "山",
        "远山",
        "Lancet-2",
        "Castle-3",
        "THRM-EX",
        "CONFESS-47",
        "GALLUS²",
    ],
)
def test_complete_name_wins_over_contained_name(expected):
    solver = make_solver()
    frame = np.zeros((1080, 1920), dtype=np.uint8)
    operator_id = next(
        key for key, value in recruit.recruit_agent.items() if value["name"] == expected
    )
    template = recruit.recruit_res_template[operator_id]
    height, width = template.shape
    # 所有文字共用底线，保留矮字形在裁剪区域内较大的纵向偏移。
    frame[853 - height : 853, 902 : 902 + width] = template
    solver.recog._gray = frame
    # 职业图标位置固定，姓名仍由生产模板匹配。
    solver.find = profession_icon(expected)

    solver.transition()

    assert solver.result_agent == {1: expected}
    solver.tap.assert_called_once_with((500, 500))


def test_gallus_superscript_above_letters_can_be_hidden_at_crop_edge():
    template = recruit.recruit_res_template["char_4227_gallus"]
    _, _, stats, _ = cv2.connectedComponentsWithStats(template)
    *letters, superscript = sorted(stats[1:], key=lambda box: box[0])
    assert len(letters) == 6
    x, y, _, height, _ = superscript
    top = min(box[1] for box in letters)
    assert y < top
    assert y + height < template.shape[0] * 0.6

    # 上标不可见、字母紧贴识别区上沿时，仍能按原有的六个字母识别。
    solver = make_solver()
    frame = np.zeros((1080, 1920), dtype=np.uint8)
    letters_only = template[top:, :x]
    frame[730 : 730 + letters_only.shape[0], 902 : 902 + x] = letters_only
    solver.recog._gray = frame
    solver.find = profession_icon("GALLUS²")

    result, retry_soon = solver._read_result()
    assert result is not None and result[:2] == ("GALLUS²", "char_4227_gallus")
    assert retry_soon is False


def test_recorded_integer_slot_is_not_recognized_again():
    solver = make_solver()
    solver.result_agent = {1: "炎熔"}
    solver.find = Mock(side_effect=AssertionError("已记录的结果不应重新识别"))

    solver.transition()

    solver.find.assert_not_called()
    assert solver.result_agent == {1: "炎熔"}
    solver.tap.assert_called_once()


@pytest.mark.parametrize(
    "fault", ["blank", "ambiguous_icon", "wrong_icon", "no_candidate", "tied_names"]
)
def test_unreadable_result_keeps_previous_slots_and_display(monkeypatch, fault):
    solver = make_solver("ready")
    solver.result_agent = {2: "梅尔"}
    solver.sleep = Mock()
    if fault == "blank":
        solver.recog._gray[730:860, 900:1800] = 0
    elif fault == "ambiguous_icon":
        # 职业图标识别同时接受术师和狙击。
        find = solver.find
        solver.find = lambda resource: (
            ((800, 755), (900, 855)) if resource.endswith("/SNIPER") else find(resource)
        )
    elif fault == "wrong_icon":
        solver.find = profession_icon("松果")
    elif fault == "no_candidate":
        monkeypatch.setattr(recruit, "recruit_res_template", {})
    else:
        lava = next(
            key for key, data in recruit.recruit_agent.items() if data["name"] == "炎熔"
        )
        monkeypatch.setitem(recruit.recruit_agent, "second", {"name": "同形姓名"})
        monkeypatch.setitem(
            recruit.recruit_res_template, "second", recruit.recruit_res_template[lava]
        )

    assert solver.transition() is True

    assert solver.result_agent == {2: "梅尔"}
    assert solver.sleep.call_args_list == [call(1)] * 4
    solver.tap.assert_not_called()


@pytest.mark.parametrize("unknown_profession", [None, "NEW_PROFESSION"])
def test_result_keeps_names_with_missing_or_new_profession(
    monkeypatch, unknown_profession
):
    solver = make_solver("ready")
    if unknown_profession is None:
        monkeypatch.delitem(agent_profession, "炎熔")
    else:
        monkeypatch.setitem(agent_profession, "炎熔", unknown_profession)
    solver.transition()
    assert solver.result_agent == {1: "炎熔"}
    solver.tap.assert_called_once()


@pytest.mark.parametrize("error", [MowerExit(), RuntimeError("截图失败")])
def test_recognition_failure_propagates_without_dismissal(error):
    solver = make_solver()
    solver.find = Mock(side_effect=error)

    with pytest.raises(type(error)) as caught:
        solver.transition()

    assert caught.value is error
    assert solver.result_agent == {}
    solver.tap.assert_not_called()


def test_name_matching_failure_does_not_dismiss(monkeypatch):
    solver = make_solver("ready")
    monkeypatch.setattr(
        recruit, "cropimg", Mock(side_effect=ValueError("姓名裁剪失败"))
    )

    with pytest.raises(ValueError, match="姓名裁剪失败"):
        solver.transition()

    assert solver.result_agent == {}
    solver.tap.assert_not_called()


COLLECT_BUTTON = (440, 550)


def prepare_run(monkeypatch, solver, scenes):
    # 先从主界面点开 1 号位，随后按用例提供的帧识别结果。
    solver.scene = Mock(side_effect=[Scene.RECRUIT_MAIN, *scenes])
    solver._observe_refresh_stock = Mock()
    find = solver.find

    def locate(name, *args, **kwargs):
        if name == "recruit/recruit_lock":
            return ((400, 120), (540, 220)) if solver.tap.called else None
        if name == "recruit/recruit_done":
            return COLLECT_BUTTON
        if name == "recruit/job_requirements":
            return None
        return find(name, *args, **kwargs)

    solver.find = Mock(side_effect=locate)
    solver.check_current_focus = Mock()
    solver.add_recruit_param = Mock()
    solver.recog.update = Mock()
    notify = Mock()
    monkeypatch.setattr(recruit, "send_message", notify)
    return notify


@pytest.mark.parametrize("ready_attempt", [2, 4, 5])
def test_run_retries_animation_then_records_ready_frame(monkeypatch, ready_attempt):
    solver = make_solver()
    notify = prepare_run(
        monkeypatch,
        solver,
        [Scene.RECRUIT_AGENT, Scene.RECRUIT_MAIN],
    )
    observations = []

    def next_frame(interval):
        observations.append(
            (interval, dict(solver.result_agent), solver.tap.call_count)
        )

    wait = Mock(side_effect=next_frame)
    monkeypatch.setattr(base_solver, "csleep", wait)

    def refresh_frame():
        if wait.call_count == ready_attempt - 1:
            solver.recog._gray = result_frame("lava_ready_20261002")

    solver.recog.update.side_effect = refresh_frame

    assert solver.run() == ({}, {1: "炎熔"})

    assert observations == [(1, {}, 1)] * (ready_attempt - 1)
    assert solver.tap.call_args_list == [call(COLLECT_BUTTON), call((500, 500))]
    notify.assert_called_once()


@pytest.mark.parametrize(
    ("observations", "intervals", "recognized"),
    [
        (("low", "ready"), (0.5,), True),
        (("low", "low", "low", "ready"), (0.5, 0.5, 0.5), True),
        (("low",) * 7 + ("ready",), (0.5,) * 6 + (1,), True),
        (("low",) * 8, (0.5,) * 6 + (1,), False),
        (("low", "animation", "animation", "low", "ready"), (0.5, 0.5, 1, 0.5), True),
        (("animation",) + ("low",) * 7, (1,) + (0.5,) * 6, False),
    ],
)
def test_low_confidence_result_rechecks_at_half_second_intervals(
    monkeypatch, caplog, observations, intervals, recognized
):
    frames = {
        "animation": result_frame("lava_animation_20261002"),
        "low": low_confidence_result_frame(),
        "ready": result_frame("lava_ready_20261002"),
    }
    solver = make_solver()
    solver.recog._gray = frames[observations[0]]
    solver.result_agent = {2: "梅尔"}
    prepare_run(monkeypatch, solver, [Scene.RECRUIT_AGENT, Scene.RECRUIT_MAIN])

    def check_pending(_):
        assert solver.result_agent == {2: "梅尔"}
        solver.tap.assert_called_once_with(COLLECT_BUTTON)

    wait = Mock(side_effect=check_pending)
    monkeypatch.setattr(base_solver, "csleep", wait)

    def refresh_frame():
        position = min(wait.call_count, len(observations) - 1)
        solver.recog._gray = frames[observations[position]]

    solver.recog.update.side_effect = refresh_frame
    records_at_tap = []
    solver.tap.side_effect = lambda *_: records_at_tap.append(dict(solver.result_agent))

    expected = {2: "梅尔", 1: "炎熔"} if recognized else {2: "梅尔"}
    assert solver.run() == ({}, expected)
    assert wait.call_args_list == [call(interval) for interval in intervals]
    if recognized:
        assert records_at_tap == [{2: "梅尔"}, expected]
        assert solver.tap.call_args_list == [call(COLLECT_BUTTON), call((500, 500))]
    else:
        failure = next(
            record
            for record in caplog.records
            if f"连续{len(observations)}次未能确认公招干员" in record.getMessage()
        )
        assert failure.levelname == "WARNING"
        assert failure.archive_screenshots is True
        assert any(
            "开包姓名匹配" in record.getMessage() and "炎熔" in record.getMessage()
            for record in caplog.records
        )
        assert solver.recruit_index == 1
        solver.tap.assert_called_once_with(COLLECT_BUTTON)


@pytest.mark.parametrize(("score", "wait_interval"), [(0.5, 1), (0.65, None)])
def test_low_confidence_result_keeps_strict_score_boundaries(
    monkeypatch, score, wait_interval
):
    solver = make_solver("ready")
    match_template = cv2.matchTemplate
    monkeypatch.setattr(
        recruit,
        "recruit_res_template",
        {"char_121_lava": recruit.recruit_res_template["char_121_lava"]},
    )

    def score_name(image, template, method):
        if method == cv2.TM_CCORR_NORMED:
            return np.array([[score]], dtype=np.float64)
        return match_template(image, template, method)

    monkeypatch.setattr(cv2, "matchTemplate", score_name)
    solver.sleep = Mock()

    if wait_interval is None:
        solver.transition()
        solver.sleep.assert_not_called()
        assert solver.result_agent == {1: "炎熔"}
        solver.tap.assert_called_once_with((500, 500))
    else:
        assert solver.transition() is True
        assert solver.sleep.call_args_list == [call(wait_interval)] * 4
        assert solver.result_agent == {}
        solver.tap.assert_not_called()


def test_run_stops_after_five_result_attempts_without_final_wait(monkeypatch):
    solver = make_solver()
    notify = prepare_run(
        monkeypatch,
        solver,
        [Scene.RECRUIT_AGENT, Scene.RECRUIT_MAIN],
    )
    wait = Mock()
    monkeypatch.setattr(base_solver, "csleep", wait)

    assert solver.run() == ({}, {})

    assert solver.scene.call_count == 2
    assert (
        sum(args[0] == recruit.job_list[0] for args, _ in solver.find.call_args_list)
        == 5
    )
    assert wait.call_args_list == [call(1)] * 4
    assert solver.recog.update.call_count == 6
    assert solver.recruit_index == 1
    solver.tap.assert_called_once_with(COLLECT_BUTTON)
    notify.assert_not_called()


@pytest.mark.parametrize("error", [MowerExit(), RuntimeError("截图失败")])
@pytest.mark.parametrize("interval", [1, 0.5])
def test_failure_during_result_wait_propagates_without_dismissal(
    monkeypatch, error, interval
):
    solver = make_solver()
    if interval == 0.5:
        solver.recog._gray = low_confidence_result_frame()
    notify = prepare_run(monkeypatch, solver, [Scene.RECRUIT_AGENT])
    wait = Mock(side_effect=error)
    monkeypatch.setattr(base_solver, "csleep", wait)

    with pytest.raises(type(error)) as caught:
        solver.run()

    assert caught.value is error
    wait.assert_called_once_with(interval)
    solver.recog.update.assert_called_once()
    assert solver.result_agent == {}
    solver.tap.assert_called_once_with(COLLECT_BUTTON)
    notify.assert_not_called()


def test_exhausted_result_attempts_preserve_previous_records(monkeypatch):
    solver = make_solver()
    solver.result_agent = {2: "炎熔"}
    notify = prepare_run(monkeypatch, solver, [Scene.RECRUIT_AGENT])
    monkeypatch.setattr(base_solver, "csleep", Mock())

    assert solver.run() == ({}, {2: "炎熔"})

    assert solver.recruit_index == 1
    solver.tap.assert_called_once_with(COLLECT_BUTTON)
    notify.assert_called_once()


def test_other_recognition_failures_keep_shared_retry_behavior(monkeypatch):
    solver = make_solver()
    notify = prepare_run(monkeypatch, solver, [Scene.RECRUIT_AGENT] * 5)
    solver._read_result = Mock(side_effect=RecognizeError("截图识别失败"))
    wait = Mock()
    monkeypatch.setattr(base_solver, "csleep", wait)

    assert solver.run() == ({}, {})

    assert solver.scene.call_count == 6
    assert solver._read_result.call_count == 5
    assert wait.call_args_list == [call(3)] * 5
    assert solver.result_agent == {}
    solver.tap.assert_called_once_with(COLLECT_BUTTON)
    notify.assert_not_called()
