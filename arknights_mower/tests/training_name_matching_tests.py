"""训练室姓名匹配保留完整分母、原模板顺序和卡片边界。"""

import cv2
import numpy as np
import pytest

from arknights_mower.utils import character_recognize as recognition


@pytest.fixture
def training_model(monkeypatch):
    monkeypatch.setattr(recognition, "OP_TRAIN", {})
    monkeypatch.setattr(recognition, "OP_SELECT", {})
    recognition._packed_training_names.cache_clear()
    recognition._match_name_template.cache_clear()
    yield recognition.OP_TRAIN
    recognition._packed_training_names.cache_clear()
    recognition._match_name_template.cache_clear()


def match(sample, right_align=False):
    return recognition._match_name_template(
        True, sample.shape, sample.tobytes(), right_align=right_align
    )


@pytest.mark.parametrize("right_align", [False, True])
@pytest.mark.parametrize("offset", range(5))
def test_template_tail_counts_toward_norm_and_ties_keep_order(
    monkeypatch, training_model, right_align, offset
):
    # 长模板的前半与样本完全相同，短模板只缺几个白点。忽略后半会选错。
    original = np.zeros((42, 200), np.uint8)
    left = 177 if right_align else 4
    original[6:26, left : left + 18] = 255
    longer = original.copy()
    tail = 15 if right_align else 160
    longer[6:26, tail : tail + 18] = 255
    shorter = original.copy()
    shorter[6, left : left + 6] = 0
    training_model.update({"长": longer, "甲": shorter, "乙": shorter.copy()})
    sample = np.pad(original, ((offset, 4 - offset), (4 - offset, offset)))

    checked = []
    opencv_match = cv2.matchTemplate

    def record(image, template, method):
        checked.append(template)
        return opencv_match(image, template, method)

    monkeypatch.setattr(cv2, "matchTemplate", record)
    assert match(sample, right_align) == "甲"
    assert len(checked) == 2
    for template in checked:
        np.testing.assert_array_equal(template, shorter)


def test_training_resource_switch_rebuilds_both_alignments(monkeypatch, training_model):
    template = np.zeros((42, 200), np.uint8)
    template[4:23, 5:35] = 255
    left = np.pad(template, 2)
    right = np.pad(np.roll(template, 160, axis=1), 2)
    for name in ("甲", "乙", "甲"):
        monkeypatch.setattr(recognition, "_load_models", lambda: ({}, {name: template}))
        recognition.reload_resource_models()
        assert match(left) == name
        assert match(right, True) == name
        assert match(right) == ""
        assert match(left, True) == ""


def test_close_training_candidates_keep_both_for_opencv(training_model):
    points = np.random.default_rng(812).permutation(32 * 190)
    sample = np.zeros((42, 200), np.uint8)
    sample[5:37, 5:195].flat[points[:1000]] = 255
    # 归一化分数分别为 0.75 和 0.75000595，两者均需按原序复核。
    for name, count, overlap in [("甲", 1000, 750), ("乙", 1008, 753)]:
        template = np.zeros_like(sample)
        template[5:37, 5:195].flat[points[:overlap]] = 255
        template[5:37, 5:195].flat[points[1000 : 1000 + count - overlap]] = 255
        training_model[name] = template
    padded = np.pad(sample, 2)
    assert recognition._training_name_candidates(padded, False) == ["甲", "乙"]


@pytest.mark.parametrize("overlap", [599, 600, 601])
def test_opencv_decides_strict_training_threshold(training_model, overlap):
    points = np.random.default_rng(812).permutation(32 * 190)
    sample = np.zeros((42, 200), np.uint8)
    template = np.zeros_like(sample)
    sample[5:37, 5:195].flat[points[:1000]] = 255
    template[5:37, 5:195].flat[points[:overlap]] = 255
    template[5:37, 5:195].flat[points[1000 : 2000 - overlap]] = 255
    training_model.update({"空": np.zeros_like(template), "甲": template})
    padded = np.pad(sample, 2)
    score = float(cv2.matchTemplate(padded, template, cv2.TM_CCORR_NORMED).max())
    assert score == pytest.approx(overlap / 1000, abs=1e-5)
    assert match(padded) == ("甲" if score > 0.6 else "")
    assert match(np.zeros_like(padded)) == ""


@pytest.mark.parametrize(
    "variant",
    ["template_gray", "sample_gray", "size", "left", "right", "top", "bottom"],
)
def test_other_formats_and_varying_window_counts_use_full_matching(
    training_model, monkeypatch, variant
):
    template = np.zeros((42, 200), np.uint8)
    template[6:28, 5:60] = 255
    sample = np.pad(template, 2)
    if variant == "template_gray":
        template[6, 5] = 180
    elif variant == "sample_gray":
        sample[8, 7] = 180
    elif variant == "size":
        template = template[:, :-1]
    else:
        outside = {"left": (6, 3), "right": (6, 200), "top": (3, 6), "bottom": (42, 6)}
        sample[outside[variant]] = 255
    training_model["甲"] = template
    monkeypatch.setattr(
        cv2, "batchDistance", lambda *a, **kw: pytest.fail("窗口白点数或模板格式不符")
    )
    assert match(sample) == "甲"


@pytest.mark.parametrize(
    "front,width,expected",
    [(1, 160, None), (1, 161, 705), (1175, 199, 1917), (1, 200, None)],
)
def test_clipped_edge_runs_and_strict_card_width(front, width, expected):
    # 两端只要求可见范围内同色。最左姓名框可以越过检测线起点。
    frame = np.full((1080, 1920 * 2, 3), 86, np.uint8)[:, ::2]
    frame[479, 545 + front : 545 + front + width] = 85
    page = recognition.operator_list_train(frame)
    if expected is None:
        assert page == ()
    else:
        assert page == (("", ((expected - 175, 479), (expected, 506))),)


@pytest.mark.parametrize(
    "break_at,valid", [(19, False), (20, True), (164, True), (165, False)]
)
def test_interrupted_card_requires_black_runs_at_both_edges(break_at, valid):
    frame = np.full((1080, 1920, 3), 86, np.uint8)
    frame[895, 600:775] = 85
    # 一个白点不能独自构成新边缘。两端连续黑色至少分别有 20 和 10 像素。
    frame[895, 600 + break_at] = 86
    page = recognition.operator_list_train(frame)
    assert page == ((("", ((598, 895), (773, 922))),) if valid else ())


@pytest.mark.parametrize("last", [194, 195, 199])
def test_special_focus_keeps_pixels_wrapped_from_the_left(training_model, last):
    template = np.zeros((42, 200), np.uint8)
    template[8:24, :8] = 255
    template[8:24, last - 7 : last + 1] = 255
    training_model["甲"] = template
    aligned = np.roll(template, 194 - last, axis=1)
    np.testing.assert_array_equal(
        recognition._right_aligned_training_name(template), aligned
    )
    assert match(np.pad(aligned, 2), True) == "甲"


@pytest.mark.parametrize("top", [479, 895])
@pytest.mark.parametrize("seeded", [False, True])
def test_page_reader_rechecks_leftmost_training_name_pixels(top, seeded):
    from arknights_mower.solvers.base_mixin import BaseMixin

    # 最短可见黑段从扫描线第二个像素开始，姓名框左侧 15 列在扫描线之外。
    frame = np.full((1080, 1920, 3), 86, np.uint8)
    frame[top, 546:707] = 85
    template = recognition.OP_TRAIN["山"]
    x, y, width, height = cv2.boundingRect(template)
    glyph = template[y : y + min(height, 26), x : x + width]
    region = frame[top + 1 : top + 1 + len(glyph), 530 : 530 + width]
    region[glyph > 0] = 255
    scope = ((530, top), (705, top + 27))
    page = (("山", scope),)
    assert recognition.operator_list_train(frame) == page
    if seeded:
        read = BaseMixin.agent_page_reader(train=True, seed_image=frame, seed_page=page)
    else:
        read = BaseMixin.agent_page_reader(train=True)
        assert read(frame) == page
    changed = frame.copy()
    changed[top + 1 : top + 27, 530:545] = 86
    assert recognition.operator_list_train(changed) == (("", scope),)
    assert read(changed) == (("", scope),)
