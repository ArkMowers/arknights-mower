"""报错归档的容量准入、延时日志和列表读取。"""

import json
import time
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from threading import TIMEOUT_MAX, Event, current_thread
from unittest.mock import Mock
from zipfile import ZipFile

import pytest

from arknights_mower.tests.screenshot_pipeline_tests import wait_until
from arknights_mower.utils import diagnostics, screenshot


@pytest.fixture
def store(tmp_path):
    store = screenshot.ScreenshotStore(
        tmp_path / "screenshot", lambda: 1, logger=Mock(), archive_limit_mb=lambda: 10
    )
    yield store
    assert not store.close()["remaining_threads"]


def archive(store, timestamp):
    path = store.folder / "errors" / str(timestamp)
    path.mkdir(parents=True)
    (path / "event.json").write_text(json.dumps({"time_ns": timestamp}), "utf-8")
    return path


def test_impossible_frame_keeps_other_archive_and_discloses_omission(store):
    now = time.time_ns()
    old = archive(store, now - 1800 * 10**9)
    (old / "logs.json").write_text("[]", "utf-8")
    (old / "old.jpg").write_bytes(b"x" * 35_152)
    store.start()
    identifier = store.mark_error(now, "画面异常")
    current = old.parent / identifier
    manifest = current / "event.json"
    wait_until(manifest.is_file)
    frame = b"x" * 225_975
    for _ in range(46):
        store.submit(frame)
    wait_until(lambda: store.stats()["pending_count"] == 0)
    assert len(list(current.glob("*.jpg"))) == 46
    assert store._archive_size(current) + len(frame) > 10 * 1024**2
    assert old.exists()
    last = store.submit(frame)
    wait_until(lambda: store.stats()["pending_count"] == 0)
    assert old.exists()
    assert not (current / Path(last).name).exists()
    assert json.loads(manifest.read_bytes())["truncated"]
    assert store._archive_bytes == store._archive_size(current) + store._archive_size(
        old
    )
    store.logger.warning.assert_called_once()
    with (
        diagnostics.export_bundle(
            store.folder.parent / "log",
            store.folder,
            datetime.fromtimestamp(now / 10**9),
            identifier,
        ) as data,
        ZipFile(data) as bundle,
    ):
        assert "部分截图或日志已省略" in bundle.read("readme.txt").decode()


def test_replacement_uses_net_growth_but_reserves_temporary_space(store, monkeypatch):
    current = archive(store, time.time_ns())
    previous = current / "logs.json"
    previous.write_bytes(b"x" * 128)
    size = store._archive_size(current)
    store.archive_limit_mb = lambda: (size + 16) / 1024**2
    with store._archive_lock:
        check = store._ensure_archive_capacity_locked
        assert check(16, current.name, temporary_bytes=144)
        monkeypatch.setattr(screenshot, "MAX_ARCHIVE_BYTES", size + 143)
        assert not check(16, current.name, temporary_bytes=144)


def test_copy_rechecks_released_space_before_retiring_oldest(store):
    now = time.time_ns()
    old = archive(store, now - 1800 * 10**9)
    active = archive(store, now)
    removed = old / "old.jpg"
    removed.write_bytes(b"x" * 2000)
    store.archive_limit_mb = lambda: 3000 / 1024**2
    store.cleanup()
    removed.unlink()
    source = store.folder / "123.png"
    source.write_bytes(b"y" * 2000)
    store._copy_to_archive(source, active / source.name)
    assert (active / source.name).read_bytes() == source.read_bytes()
    assert (old / "event.json").is_file()
    assert store._archive_bytes == sum(map(store._archive_size, [active, old]))


def test_partial_delete_invalidates_cached_usage(store, monkeypatch):
    old = archive(store, time.time_ns())
    image = old / "old.jpg"
    image.write_bytes(b"x" * 512)
    store.cleanup()

    def partial_delete(folder):
        assert folder == old
        image.unlink()
        raise PermissionError("归档清单被占用")

    with monkeypatch.context() as patch:
        patch.setattr(screenshot.shutil, "rmtree", partial_delete)
        with pytest.raises(PermissionError):
            store.delete_error_archive(old.name)
    assert store._archive_bytes is None
    store.cleanup()
    assert store._archive_bytes == (old / "event.json").stat().st_size


@pytest.mark.parametrize("restart", [True, False])
def test_distant_log_deadline_preserves_new_work_and_shutdown(
    store, monkeypatch, restart
):
    # 模拟校时前的报错，超出本平台单次等待上限。
    now = time.time_ns()
    future = now + (int(TIMEOUT_MAX) + 600) * 10**9
    waiting = Event()
    wait = store._ready.wait
    waits = []

    def observe(timeout=None):
        if current_thread().name == "screenshot-archiver" and timeout is not None:
            waits.append(timeout)
            waiting.set()
        return wait(timeout)

    monkeypatch.setattr(store._ready, "wait", observe)
    if restart:
        archive(store, future)
    else:
        store.mark_error(future, "校时前")
    store.start()
    assert waiting.wait(3)
    assert 0 < waits[0] <= TIMEOUT_MAX
    identifier = store.mark_error(now, "校时后")
    errors = store.folder / "errors"
    wait_until((errors / identifier / "event.json").is_file)
    assert not (errors / str(future) / "logs.json").exists()
    assert store.stats()["archive_log_pending_count"] == 2


def test_bad_manifests_do_not_hide_valid_archives(store):
    for ts, raw in enumerate(
        (
            "{}",
            "[]",
            "null",
            '{"time_ns":"bad"}',
            '{"time_ns":true}',
            '{"time_ns":1e400}',
            '{"time_ns":123,"error_count":1e400}',
            "[" * 6000 + "0" + "]" * 6000,
        )
    ):
        (archive(store, ts) / "event.json").write_text(raw, "utf-8")
    older = archive(store, 123)
    (older / "event.json").write_text('{"time_ns":"123"}', "utf-8")
    archive(store, 456)
    assert [e["id"] for e in diagnostics.error_events(store.folder)] == ["456", "123"]


def test_expiry_between_manifest_and_images_keeps_healthy_archive(store, monkeypatch):
    now = time.time_ns()
    expired = archive(store, now - 169 * 3600 * 10**9)
    live = archive(store, now)
    (live / "123.png").write_bytes(b"image")
    iterdir = Path.iterdir

    def expire_before_listing(path):
        if path == expired:
            store.cleanup()
            assert not expired.exists()
        return iterdir(path)

    monkeypatch.setattr(Path, "iterdir", expire_before_listing)
    events = diagnostics.error_events(store.folder)
    assert [e["id"] for e in events] == [live.name]
    assert events[0]["screenshots"] == [f"errors/{live.name}/123.png"]


def archive_idle(store):
    with store._lock:
        return not store._archive_queue and not store._archive_writers


def test_rollback_does_not_advance_the_merged_log_snapshot(store):
    now = time.time_ns()
    first = now - 450 * 10**9
    for offset in (0, 240, 60):
        assert store.mark_error(first + offset * 10**9, "校时") == str(first)
    assert store._log_archive_queue == [(first + 545 * 10**9, str(first))]
    store.start()
    folder = store.folder / "errors" / str(first)
    wait_until(lambda: archive_idle(store))
    assert (
        json.loads((folder / "event.json").read_bytes())["last_error_ns"]
        == first + 240 * 10**9
    )
    assert not (folder / "logs.json").exists()


def test_external_release_allows_truncation_marker(store):
    now = time.time_ns()
    old = archive(store, now - 1800 * 10**9)
    current = archive(store, now)
    released = old / "old.jpg"
    released.write_bytes(b"x" * 512)
    store_size = store._archive_size(old) + store._archive_size(current)
    store.archive_limit_mb = lambda: store_size / 1024**2
    store.cleanup()
    released.unlink()
    source = store.folder / "123.png"
    source.write_bytes(b"x" * 1000)
    store._copy_to_archive(source, current / source.name)
    assert not (current / source.name).exists()
    assert json.loads((current / "event.json").read_bytes())["truncated"]
    assert store._archive_bytes == sum(map(store._archive_size, [current, old]))


def test_disappearing_file_does_not_clear_other_files_from_usage(store, monkeypatch):
    retained = Mock()
    retained.stat.return_value.st_size = 123
    removed = Mock()
    removed.stat.side_effect = FileNotFoundError
    with monkeypatch.context() as patch:
        patch.setattr(
            screenshot.os, "scandir", lambda _: nullcontext([retained, removed])
        )
        assert store._archive_size(store.folder) == 123


@pytest.fixture
def resume_archiver(store):
    resume = Event()
    archiver = store._archiver

    def delayed_archiver():
        if resume.wait(5):
            archiver()

    store._archiver = delayed_archiver
    yield resume.set
    resume.set()


@pytest.mark.parametrize(
    "frames, with_old, kept",
    [
        ((5000, 5000), True, 1),
        ((6000, 6000), True, 1),
        ((5000, 5000), False, 1),
        ((9950,), False, 0),
    ],
)
@pytest.mark.parametrize("queue_first", [False, True])
def test_images_before_first_manifest_preserve_evidence(
    store, resume_archiver, frames, with_old, kept, queue_first
):
    now = time.time_ns()
    if with_old:
        old = archive(store, now - 1800 * 10**9)
        (old / "logs.json").write_bytes(b"[]")
    store.archive_limit_mb = lambda: 10_000 / 1024**2
    store.retention_hours = lambda: 0
    if not queue_first:
        store.start()
    identifier = store.mark_error(now, "延迟写入清单")
    for size in frames:
        store.submit(b"x" * size)
    if queue_first:
        store.start()
    wait_until(lambda: store.stats()["pending_count"] == 0)
    resume_archiver()
    wait_until(lambda: archive_idle(store))
    current = store.folder / "errors" / identifier
    if with_old:
        assert old.exists()
    assert len(list(current.glob("*.jpg"))) == kept
    event = json.loads((current / "event.json").read_bytes())
    assert event["truncated"] and event["error_count"] == 1
    store.logger.warning.assert_called_once()


@pytest.mark.parametrize(
    "bad", ["{", "null", '{"time_ns":1e400}', r'{"message":"\ud800"}']
)
def test_bad_manifest_does_not_interrupt_same_frame(store, monkeypatch, bad):
    now = time.time_ns()
    store.start()
    # 校时回拨会产生两个时间重叠、但未合并的报错窗口。
    errors = store.folder / "errors"
    full = errors / store.mark_error(now - 10**9, "已满")
    healthy = errors / store.mark_error(now - 2 * 10**9, "正常")
    wait_until(lambda: archive_idle(store))
    manifest = full / "event.json"
    manifest.write_text(bad, "utf-8")
    (full / "1.jpg").write_bytes(b"x" * 4200)
    monkeypatch.setattr(
        screenshot, "MAX_ARCHIVE_BYTES", screenshot.ARCHIVE_METADATA_RESERVE + 4400
    )
    data = b"x" * 512
    filename = store.submit(data)
    wait_until(lambda: store.stats()["pending_count"] == 0)
    assert (store.folder / filename).read_bytes() == data
    assert (healthy / Path(filename).name).read_bytes() == data
    assert not (full / Path(filename).name).exists()
    assert manifest.read_text("utf-8") == bad
    assert store.stats()["failed"] == 0
    assert store.stats()["saved"] == 1
    store.logger.warning.assert_called_once()


@pytest.mark.parametrize("extra", [0, 1])
def test_pending_manifest_reserves_encoded_bytes(store, resume_archiver, extra):
    store.archive_limit_mb = lambda: 1
    now = time.time_ns()
    message = "中文🌱\\udcff\n\udcff"
    # 区分原文中的反斜杠与无法直接编码的字符，按最终文件字节设置边界。
    expected = (
        json.dumps(screenshot._first_event(now, message), ensure_ascii=False)
        .replace("\udcff", r"\udcff")
        .encode("utf-8")
    )
    store.start()
    folder = store.folder / "errors" / store.mark_error(now, message)
    filename = store.submit(b"x" * (1024**2 - len(expected) + extra))
    wait_until(lambda: store.stats()["pending_count"] == 0)
    resume_archiver()
    wait_until(lambda: archive_idle(store))
    assert store.stats()["failed"] == 0
    assert store.stats()["saved"] == 1
    assert (store.folder / filename).is_file()
    raw = (folder / "event.json").read_bytes()
    event = json.loads(raw.decode("utf-8"))
    assert event["message"] == message
    assert (folder / Path(filename).name).exists() == (extra == 0)
    if extra:
        assert event["truncated"]
    else:
        assert raw == expected
    assert store._archive_bytes == store._archive_size(folder) <= 1024**2


def test_surrogate_message_does_not_interrupt_other_archive(store):
    store.archive_limit_mb = lambda: 1
    store.retention_hours = lambda: 0
    now = time.time_ns()
    store.start()
    errors = store.folder / "errors"
    first = errors / store.mark_error(now, "\udcff")
    wait_until(lambda: archive_idle(store))
    store.submit(b"x" * (880 * 1024))
    wait_until(lambda: store.stats()["pending_count"] == 0)
    store.retention_hours = lambda: 1
    healthy = errors / store.mark_error(now - 10**9, "正常")
    wait_until(lambda: archive_idle(store))
    filename = store.submit(b"y" * (48 * 1024))
    wait_until(lambda: store.stats()["pending_count"] == 0)
    assert store.stats()["failed"] == 0
    assert store.stats()["saved"] == 2
    assert (store.folder / filename).is_file()
    assert (healthy / Path(filename).name).is_file()
    assert (first / Path(filename).name).is_file()
    assert json.loads((first / "event.json").read_bytes())["message"] == "\udcff"


def test_restart_recovers_fully_escaped_message(store):
    now = time.time_ns()
    message = "\ud800" * 4096
    store.start()
    identifier = store.mark_error(now, message)
    wait_until(lambda: archive_idle(store))
    assert not store.close()["remaining_threads"]

    recovered = screenshot.ScreenshotStore(store.folder, lambda: 1, logger=Mock())
    try:
        recovered.start()
        assert recovered.mark_error(now + 10**9, "后续报错") == identifier
        wait_until(lambda: archive_idle(recovered))
        manifest = store.folder / "errors" / identifier / "event.json"
        event = json.loads(manifest.read_bytes())
        assert event["message"] == message
        assert event["error_count"] == 2
    finally:
        assert not recovered.close()["remaining_threads"]


def test_invalid_last_error_time_cannot_expire_recent_archive(store):
    now = time.time_ns()
    recent = archive(store, now)
    (recent / "event.json").write_text(
        json.dumps({"time_ns": now, "last_error_ns": True}), "utf-8"
    )
    store.cleanup()
    assert recent.exists()


def test_invalid_manifest_after_listing_still_exports_retained_images(store):
    now = time.time_ns()
    folder = archive(store, now)
    (folder / f"{now}.png").write_bytes(b"image")
    assert len(diagnostics.error_events(store.folder)) == 1
    (folder / "event.json").write_text("null", "utf-8")
    with (
        diagnostics.export_bundle(
            store.folder.parent / "log",
            store.folder,
            datetime.fromtimestamp(now / 10**9),
            str(now),
        ) as data,
        ZipFile(data) as bundle,
    ):
        assert any(n.endswith(".png") for n in bundle.namelist())
