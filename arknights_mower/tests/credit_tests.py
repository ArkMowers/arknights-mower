from threading import Event
from unittest.mock import Mock

import numpy as np
import pytest

from arknights_mower.solvers.credit import (
    CLUE_NEXT_REGION,
    ORANGE_RATIO,
    CreditSolver,
    count_orange,
    region_size,
)
from arknights_mower.utils import config, solver
from arknights_mower.utils.config.conf import Conf
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.device.recovery import DeviceRecoveryError
from arknights_mower.utils.image import loadres
from arknights_mower.utils.recognize import Scene

ORANGE_THRESHOLD = region_size(CLUE_NEXT_REGION) * ORANGE_RATIO


def test_active_orange_button_passes_orange_ratio():
    # 橙色「访问下位」按钮（clue_next.png）作为激活态，橙色应占到区域 15% 以上
    active = count_orange(loadres("clue_next"))
    assert active >= ORANGE_THRESHOLD


def test_gray_disabled_button_below_orange_ratio():
    # 灰/禁用态按钮（clue_next_black.png，截自用户实际灰色的访问下位）几乎没有橙色
    disabled = count_orange(loadres("clue_next_black"))
    assert disabled < ORANGE_THRESHOLD


def test_count_orange_boundary_rejects_non_orange():
    # 纯色 / 无橙色的图不应误判为「橙色按钮亮着」
    assert count_orange(loadres("friend_list")) < ORANGE_THRESHOLD


@pytest.fixture
def visit(monkeypatch):
    monkeypatch.setattr(config, "stop_mower", Event())
    monkeypatch.setattr(solver, "csleep", Mock())
    subject = CreditSolver(Mock(), Mock())
    subject.recog.gray = np.zeros((1080, 1920), dtype=np.uint8)
    subject.recog.img = np.zeros((1080, 1920, 3), dtype=np.uint8)
    subject.recog.find.return_value = None
    return subject


def test_delayed_entry_and_disabled_next_confirm_completion(visit):
    def frames():
        yield Scene.FRIEND_LIST
        yield Scene.FRIEND_LIST
        template = loadres("friend_visit", True)
        h, w = template.shape
        visit.recog.gray[220 : 220 + h, 1460 : 1460 + w] = template
        yield Scene.FRIEND_LIST
        visit.recog.find.side_effect = lambda res, *_: res == "clue_next_black"
        yield Scene.FRIEND_VISITING

    visit.recog.get_scene.side_effect = frames()
    assert visit.run() is True
    visit.device.tap.assert_called_once()


@pytest.mark.parametrize(
    ("scene", "reason"),
    [
        (Scene.FRIEND_LIST, "检查好友列表 5 次后仍未进入好友基建"),
        (Scene.FRIEND_VISITING, "等待 5 次后仍无法确认“访问下位”按钮是否可用"),
    ],
)
def test_unconfirmed_visit_is_not_success(visit, scene, reason, caplog):
    visit.recog.get_scene.side_effect = [scene] * 7
    assert visit.run() is False
    assert solver.csleep.call_count == 5
    assert f"{reason}。本次访友结束，未记为完成" in caplog.messages
    visit.device.tap.assert_not_called()
    visit.device.exit.assert_not_called()


def test_visit_does_not_restart_game_again_after_return_to_loading(
    visit, monkeypatch, caplog
):
    conf = Conf()
    conf.waiting_scene.LOADING = (1, 1)
    monkeypatch.setattr(config, "conf", conf)
    visit.recog.get_scene.side_effect = [Scene.LOADING] * 8
    assert visit.run() is False
    visit.device.exit.assert_called_once_with()
    assert (
        "已尝试重新进入游戏 1 次，仍无法继续。本次“访问好友”已结束" in caplog.messages
    )
    visit.device.tap.assert_not_called()


@pytest.mark.parametrize(
    ("deadline", "exit_seconds", "exits", "focus_checks", "elapsed"),
    [
        (1.25, 0, 0, 1, 1),
        (4, 0, 0, 1, 1),
        (4.5, 1, 1, 1, 4.5),
        (5, 0.5, 1, 2, 4.5),
    ],
)
def test_visit_loading_restart_respects_observation_deadline(
    visit, monkeypatch, deadline, exit_seconds, exits, focus_checks, elapsed
):
    seconds = 0

    def advance(delay):
        nonlocal seconds
        seconds += delay

    conf = Conf()
    conf.waiting_scene.LOADING = (1, 1)
    monkeypatch.setattr(config, "conf", conf)
    monkeypatch.setattr(solver, "time", Mock(monotonic=lambda: seconds))
    monkeypatch.setattr(solver, "csleep", advance)
    visit.device.exit.side_effect = lambda: advance(exit_seconds)
    visit.recog.get_scene.side_effect = lambda: (
        Scene.FRIEND_VISITING
        if visit.recog.check_current_focus.call_count == 2
        else Scene.LOADING
    )
    visit.recog.find.side_effect = lambda res, *_: res == "clue_next_black"
    with visit.observation_deadline(deadline):
        assert visit.run() is (focus_checks == 2)
    assert seconds == elapsed
    assert visit.device.exit.call_count == exits
    assert visit.recog.check_current_focus.call_count == focus_checks
    visit.device.tap.assert_not_called()


def test_stalled_navigation_respects_outer_deadline_and_next_visit_can_finish(
    visit, monkeypatch, caplog
):
    elapsed = 0

    def advance(seconds):
        nonlocal elapsed
        elapsed += seconds
        assert elapsed <= 1.5

    monkeypatch.setattr(solver, "time", Mock(monotonic=lambda: elapsed))
    monkeypatch.setattr(solver, "csleep", advance)
    visit.recog.get_scene.side_effect = [Scene.INDEX] * 6
    with visit.observation_deadline(1.5):
        assert visit.run() is False
    assert elapsed == 1.5
    assert "本次“访问好友”已超时，跳过这项任务的剩余操作" in caplog.messages
    visit.device.exit.assert_not_called()
    visit.device.reconnect.assert_not_called()
    visit.recog.get_scene.side_effect = [Scene.FRIEND_VISITING]
    visit.recog.find.side_effect = lambda res, *_: res == "visit_limit"
    assert visit.run() is True


@pytest.mark.parametrize("error", [MowerExit, DeviceRecoveryError])
def test_visit_propagates_stop_and_device_failure(visit, error):
    visit.recog.get_scene.side_effect = error
    with pytest.raises(error):
        visit.run()
    visit.device.exit.assert_not_called()
