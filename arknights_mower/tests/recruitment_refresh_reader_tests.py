"""Read saved recruitment and office screens with the shipped OCR models."""

import socket
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from arknights_mower.utils import recruitment_refresh_reader as reader
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.device.io_budget import device_io_budget, io_timeout
from arknights_mower.utils.image import bytes2img

FIXTURES = Path(__file__).with_name("fixtures")


@pytest.fixture(autouse=True)
def offline_io(monkeypatch):
    forbidden = Mock(side_effect=AssertionError("external I/O is forbidden"))
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    yield
    forbidden.assert_not_called()


@pytest.fixture(scope="module")
def local_engine():
    return reader.rapidocr.create_engine(threads=2)


def make_solver(frame=None):
    if frame is None:
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    forbidden = Mock(side_effect=AssertionError("reading must not change the screen"))
    return SimpleNamespace(
        recog=SimpleNamespace(img=frame, update=forbidden),
        tap=forbidden,
        back=forbidden,
        sleep=forbidden,
    )


@pytest.mark.parametrize(
    "filename,source,seconds,percent",
    [
        ("recruit_refresh_20261031.png", "recruit", 19096, None),
        ("office_refresh_20261031.png", "office", 19063, 44),
        ("office_refresh_detail_20261031.png", "office", 18691, 45),
    ],
)
def test_recorded_screens_read_available_count_timer_and_progress(
    monkeypatch, local_engine, filename, source, seconds, percent
):
    monkeypatch.setattr(reader.rapidocr, "engine", local_engine)
    monkeypatch.setattr(reader, "time", lambda: 1793430000.0)
    frame = bytes2img((FIXTURES / filename).read_bytes())
    solver = make_solver(frame)
    read = (
        reader.read_office_refresh
        if source == "office"
        else reader.read_recruit_refresh
    )

    assert read(solver) == {
        "source": source,
        "observed_at": 1793430000.0,
        "available": 0,
        "capacity": 3,
        "remaining_seconds": seconds,
        "progress_percent": percent,
    }
    solver.recog.update.assert_not_called()


def test_recorded_screen_reads_each_slot_countdown(monkeypatch, local_engine):
    monkeypatch.setattr(reader.rapidocr, "engine", local_engine)
    frame = bytes2img((FIXTURES / "recruit_refresh_20261031.png").read_bytes())
    origins = [(25, 270), (970, 270), (25, 690), (970, 690)]

    assert [
        reader.read_recruit_slot_remaining(frame, origin) for origin in origins
    ] == [
        None,
        9513,
        None,
        9537,
    ]


def text_result(text, score=0.99):
    return ([[text, score]], None)


@pytest.mark.parametrize(
    "text,score,expected",
    [
        ("00:00:00", 0.99, 0),
        ("09：00：00", 0.99, 32400),
        ("09:00:01", 0.99, None),
        ("00:60:00", 0.99, None),
        ("00:11:60", 0.99, None),
        ("00:00", 0.99, None),
        ("00:20:31", 0.8, None),
    ],
)
def test_slot_countdown_requires_confident_game_time(
    monkeypatch, text, score, expected
):
    engine = Mock(return_value=text_result(text, score))
    monkeypatch.setattr(reader.rapidocr, "engine", engine)

    assert (
        reader.read_recruit_slot_remaining(make_solver().recog.img, (25, 270))
        == expected
    )
    engine.assert_called_once()


@pytest.mark.parametrize("session_budget,maximum", [(10, 0.5), (0.1, 0.1)])
def test_slot_countdown_bounds_shared_ocr(monkeypatch, session_budget, maximum):
    def engine(*_args, **_kwargs):
        assert 0 < io_timeout(60) <= maximum
        return text_result("01:30:00")

    monkeypatch.setattr(reader.rapidocr, "engine", engine)
    with device_io_budget(lambda: session_budget):
        assert (
            reader.read_recruit_slot_remaining(make_solver().recog.img, (25, 270))
            == 5400
        )


@pytest.mark.parametrize(
    "text,score", [("03", 0.99), ("4/3", 0.99), ("2/1", 0.99), ("0/3", 0.3)]
)
def test_unreadable_counter_does_not_become_zero(monkeypatch, text, score):
    engine = Mock(return_value=text_result(text, score))
    monkeypatch.setattr(reader.rapidocr, "engine", engine)
    assert reader.read_office_refresh(make_solver()) is None
    assert engine.call_count == 1


@pytest.mark.parametrize("capacity", [1, 2, 3])
def test_full_counter_has_no_running_timer(monkeypatch, capacity):
    engine = Mock(return_value=text_result(f"{capacity}/{capacity}"))
    monkeypatch.setattr(reader.rapidocr, "engine", engine)
    result = reader.read_office_refresh(make_solver())
    assert result["available"] == result["capacity"] == capacity
    assert result["remaining_seconds"] is None
    assert result["progress_percent"] is None
    engine.assert_called_once()


def test_partial_read_preserves_available_count(monkeypatch):
    engine = Mock(
        side_effect=[text_result("1/3"), text_result("05:61:03"), text_result("101%")]
    )
    monkeypatch.setattr(reader.rapidocr, "engine", engine)
    result = reader.read_office_refresh(make_solver())
    assert result["available"] == 1
    assert result["remaining_seconds"] is None
    assert result["progress_percent"] is None


def test_zero_countdown_is_a_valid_observation(monkeypatch):
    engine = Mock(
        side_effect=[text_result("2/3"), text_result("00:00:00"), text_result("100%")]
    )
    monkeypatch.setattr(reader.rapidocr, "engine", engine)
    result = reader.read_office_refresh(make_solver())
    assert result["remaining_seconds"] == 0
    assert result["progress_percent"] == 100


def test_cancel_propagates_and_other_read_failure_returns_without_retry(monkeypatch):
    engine = Mock(side_effect=MowerExit)
    monkeypatch.setattr(reader.rapidocr, "engine", engine)
    with pytest.raises(MowerExit):
        reader.read_office_refresh(make_solver())
    engine.assert_called_once()
    engine.reset_mock(side_effect=True)
    engine.side_effect = RuntimeError("OCR unavailable")
    assert reader.read_office_refresh(make_solver()) is None
    engine.assert_called_once()


def test_wrong_frame_size_never_calls_ocr(monkeypatch):
    engine = Mock(side_effect=AssertionError("wrong frame"))
    monkeypatch.setattr(reader.rapidocr, "engine", engine)
    assert reader.read_office_refresh(make_solver(np.zeros((50, 50, 3)))) is None
    engine.assert_not_called()
