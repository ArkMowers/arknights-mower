"""场景重叠时保留首个匹配，并区分明确的未知场景和未命中。"""

from pathlib import Path
from unittest.mock import Mock

import cv2
import numpy as np
import pytest

from arknights_mower.utils import recognize
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.image import loadres
from arknights_mower.utils.recognize import Recognizer
from arknights_mower.utils.scene import Scene

SELECTION = Path(__file__).parent / "fixtures" / "selection"


@pytest.mark.parametrize("method", ["get_scene", "get_train_scene"])
def test_room_detail_close_button_needs_no_feature_search(method):
    frame = (SELECTION / "training_trainee_transition_20261123.jpg").read_bytes()
    recog = Recognizer(None, frame)
    assert getattr(recog, method)() == Scene.INFRA_DETAILS
    assert recog._matcher is None


@pytest.mark.parametrize(
    "frame",
    ["trade_restore_original_20261029.jpg", "dorm4_sidebar_open_20261123.jpg"],
)
def test_stationary_selection_needs_no_feature_search(frame):
    recog = Recognizer(None, (SELECTION / frame).read_bytes())
    assert recog.get_scene() == Scene.INFRA_ARRANGE_ORDER
    assert recog._matcher is None


@pytest.mark.parametrize(
    ("marker", "expected"),
    [
        ("connecting", Scene.CONNECTING),
        ("nav_bar", Scene.NAVIGATION_BAR),
        ("arrange_check_in_on", Scene.INFRA_DETAILS),
        ("arrange_confirm", Scene.INFRA_ARRANGE_CONFIRM),
        ("arrange_order_options", Scene.RIIC_OPERATOR_SELECT),
    ],
)
def test_stationary_selection_preserves_overlapping_markers(marker, expected):
    recog = observation(marker)
    recog.start((SELECTION / "trade_restore_original_20261029.jpg").read_bytes())
    assert recog.get_scene() == expected


@pytest.mark.parametrize("change", ["title", "button", "both_buttons", "dialog"])
def test_ambiguous_selection_still_consults_normal_scene_rules(change):
    recog = observation("arrange_order_options_scene")
    recog.start((SELECTION / "trade_restore_original_20261029.jpg").read_bytes())
    if change == "title":
        recog.img[:220, 207:405] = 0
    elif change == "button":
        recog.img[990:, 1724:] = 0
    elif change == "both_buttons":
        button = loadres("confirm_blue")
        h, w = button.shape[:2]
        recog.img[990 : 990 + h, 1609 : 1609 + w] = button
    else:
        recog.find.side_effect = lambda name, **_: (
            name
            in (
                "double_confirm/main",
                "arrange_order_options_scene",
            )
        )
    assert recog.get_scene() == Scene.INFRA_ARRANGE_ORDER
    recog.find.assert_any_call("arrange_order_options_scene", threshold=0.90)


def observation(*visible):
    device = Mock(spec=["check_current_focus"])
    device.check_current_focus.return_value = False
    recog = Recognizer(device)
    recog.find = Mock(side_effect=lambda name, **_: name in visible)
    recog._is_terminal_main = Mock(return_value=False)
    return recog


@pytest.mark.parametrize(
    ("hue", "expected"),
    [
        (9, Scene.SHOP_CREDIT),
        (10, Scene.UNKNOWN),
        (18, Scene.UNKNOWN),
        (19, Scene.SHOP_CREDIT),
    ],
)
def test_credit_countdown_decides_scene_without_focus_recovery(hue, expected):
    recog = observation("credit_shop_countdown", "shop_credit_2")
    recog._img = np.zeros((1080, 1920, 3), dtype=np.uint8)
    pixel = np.array([[[hue, 255, 255]]], dtype=np.uint8)
    recog._img[870, 1530] = cv2.cvtColor(pixel, cv2.COLOR_HSV2RGB)[0, 0]

    assert recog.get_scene() == expected
    assert recog.find.call_args.args == ("credit_shop_countdown",)
    recog.device.check_current_focus.assert_not_called()


def test_unmatched_frame_checks_focus_after_last_factory_marker():
    recog = observation()
    recog._gray = np.full((1080, 1920), 80, dtype=np.uint8)
    recog.detect_index_scene = Mock(return_value=False)
    recog.check_announcement = Mock(return_value=False)

    assert recog.get_scene() == Scene.UNKNOWN
    recog.find.assert_any_call("factory_tag")
    recog.device.check_current_focus.assert_called_once_with()


def test_next_frame_uses_current_access_record_template_before_navigation(monkeypatch):
    image = np.zeros((1080, 1920, 3), dtype=np.uint8)
    nav = loadres("nav_bar")
    h, w = nav.shape[:2]
    image[:h, 655 : 655 + w] = nav
    title = loadres("clue/access_record_title", True)
    h, w = title.shape
    image[300 : 300 + h, 845 : 845 + w][title != 0] = 255
    ok, raw = cv2.imencode(".png", cv2.cvtColor(image, cv2.COLOR_RGB2BGR))
    assert ok
    frame = raw.tobytes()
    recog = Recognizer(None, frame)
    assert recog.get_scene() == Scene.CLUE_ACCESS_RECORD

    def updated_template(name, gray=False):
        if name == "clue/access_record_title":
            return np.fliplr(title).copy()
        return loadres(name, gray)

    monkeypatch.setattr(recognize, "loadres", updated_template)
    assert recog.get_scene() == Scene.CLUE_ACCESS_RECORD
    recog.clear()
    recog.start(frame)
    assert recog.get_scene() == Scene.NAVIGATION_BAR


@pytest.mark.parametrize(
    "marker", ["arrange_check_in", "room_detail", "infra_overview"]
)
def test_loading_logo_takes_precedence_over_infra_features(marker):
    recog = observation(marker, "loading")

    assert recog.get_scene() == Scene.LOADING
    recog.device.check_current_focus.assert_not_called()


@pytest.mark.parametrize(
    ("visible", "expected"),
    [
        (("room_detail", "infra_overview"), Scene.INFRA_DETAILS),
        (("infra_overview",), Scene.INFRA_MAIN),
        (("room_detail", "loading2"), Scene.INFRA_DETAILS),
        (("connecting", "room_detail", "loading"), Scene.CONNECTING),
        (("order_label", "infra_overview", "loading"), Scene.ORDER_LIST),
        (("infra_todo", "loading"), Scene.INFRA_TODOLIST),
    ],
)
def test_loading_check_preserves_other_scene_priorities(visible, expected):
    recog = observation(*visible)

    assert recog.get_scene() == expected


def test_scoped_and_threshold_matches_keep_their_search_parameters():
    recog = observation("ope_recover_originite_on", "double_confirm/main")

    assert recog.get_scene() == Scene.OPERATOR_RECOVER_ORIGINITE
    recog.find.assert_any_call("infra_todo", scope=((0, 1013), (241, 1080)))
    recog.find.assert_any_call("arrange_order_options_scene", threshold=0.90)
    recog.find.assert_called_with(
        "ope_recover_originite_on", scope=((1530, 120), (1850, 190))
    )


def test_factory_order_title_rechecks_overlays_and_resets_loading_count():
    recog = observation("order_label", "nav_bar", "factory_dashboard")
    recog.loading_time = 3
    recog.check_loading_time = Mock()

    assert recog.get_factory_scene() == Scene.NAVIGATION_BAR
    assert recog.loading_time == 0
    recog.check_loading_time.assert_not_called()
    recog.find.assert_called_with("nav_bar")


def test_cached_scene_can_be_invalidated_by_freeze_check():
    recog = observation("connecting")
    recog.scene = Scene.INDEX
    recog.check_freeze = Mock(side_effect=lambda _: recog.clear())

    assert recog.get_scene() == Scene.UNDEFINED
    recog.find.assert_not_called()
    recog.check_freeze.assert_called_once()


def test_interrupted_probe_does_not_mark_frame_unknown_or_start_focus_recovery():
    recog = observation()
    recog.find.side_effect = MowerExit

    with pytest.raises(MowerExit):
        recog.get_scene()

    assert recog.scene == Scene.UNDEFINED
    recog.device.check_current_focus.assert_not_called()
