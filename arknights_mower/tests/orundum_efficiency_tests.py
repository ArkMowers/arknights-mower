from datetime import datetime
from unittest.mock import MagicMock

import pytest
import requests

from arknights_mower.utils import orundum_efficiency as rates


@pytest.fixture
def feed(monkeypatch):
    monkeypatch.setattr(rates, "_expires", 0)
    monkeypatch.setattr(rates, "_groups", {})
    request = MagicMock()
    monkeypatch.setattr(rates.requests, "get", request)
    return request


@pytest.fixture
def activity(feed):
    group = {
        "Activity": {
            "UtcStartTime": "2026/12/16 04:00:00",
            "UtcExpireTime": "2026/12/26 03:59:59",
            "TimeZone": 8,
        },
        "Stages": [
            {"Value": "UR-5", "Drop": "每理智0.7玉"},
            {"Value": "UR-6", "Drop": "30012"},
            {"Value": "UR-7", "Drop": "搓玉效率0.98"},
            {"Value": "UR-8", "Drop": "每理智0.5玉", "OrundumEfficiency": "0.85"},
            {"Value": "UR-9", "OrundumEfficiency": None, "orundumEfficiency": 1.02},
            None,
        ],
    }
    groups = {"bad": {"Stages": []}, "SSReopen": group}
    feed.return_value.__enter__.return_value.json.return_value = {
        "Official": {"sideStoryStage": groups}
    }
    start = datetime.fromisoformat("2026-12-15T20:00:00+00:00").timestamp()
    end = datetime.fromisoformat("2026-12-25T19:59:59+00:00").timestamp()
    return start, end


def test_active_groups_only_and_expiry_during_cache(feed, activity):
    start, end = activity
    assert rates.current_efficiencies(start - 1) == {}
    for now in (start, end):
        assert rates.current_efficiencies(now) == {
            "UR-5": 0.7,
            "UR-7": 0.98,
            "UR-8": 0.85,
            "UR-9": 1.02,
        }
    assert rates.current_efficiencies(end + 1) == {}
    feed.assert_called_once_with(rates._STAGE_URL, timeout=(2, 3))


@pytest.mark.parametrize("value", [True, "NaN", "inf", -1, "0", [], "0.9玉", {}])
def test_invalid_values_are_not_displayed(value):
    assert rates._efficiency({"OrundumEfficiency": value}) is None


def test_timeout_and_malformed_feed_are_optional(feed, monkeypatch):
    now = 100
    monkeypatch.setattr(rates, "monotonic", lambda: now)
    feed.side_effect = requests.Timeout()
    assert rates.current_efficiencies(0) == {}
    assert rates.current_efficiencies(0) == {}
    feed.assert_called_once()
    now += 61
    feed.side_effect = None
    feed.return_value.__enter__.return_value.json.return_value = {"Official": None}
    assert rates.current_efficiencies(0) == {}
    assert feed.call_count == 2


def test_refresh_timeout_keeps_only_still_open_cached_stages(
    feed, activity, monkeypatch
):
    now = 100
    monkeypatch.setattr(rates, "monotonic", lambda: now)
    _, end = activity
    saved = rates.current_efficiencies(end - 3601)
    assert saved["UR-9"] == 1.02
    now += 3601
    feed.side_effect = requests.Timeout()
    assert rates.current_efficiencies(end) == saved
    assert rates.current_efficiencies(end + 1) == {}
    assert feed.call_count == 2
