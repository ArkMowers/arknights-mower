"""Offline export checks for bounded snapshots and concurrent downloads."""

import random
import sqlite3
from contextlib import closing
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from arknights_mower.tests.config_backup_tests import client as client
from arknights_mower.tests.config_backup_tests import storage as storage
from arknights_mower.utils import config_backup as backup
from arknights_mower.views import config_backup as view

URL = "/config-backup/export"
AUTH = {"token": "old-token"}


def test_export_bounds_reads_and_keeps_short_reads(storage, client, monkeypatch):
    config = storage("@app/config/binary")
    history = storage("@app/tmp/depotmerged.csv")
    storage("@app/config/gui.yml").write_text("backup_limit_mib: 128\n")
    config.write_bytes(b"abcd")
    history.write_bytes(b"line\n" * 30000)
    original = Path.open
    reads = set()

    class ShortReader(BytesIO):
        def read(self, size=-1):
            assert 0 < size <= 64 * 1024
            return super().read(min(size, 8191))

    def open_file(path, mode="r", *args, **kwargs):
        if mode == "rb" and path in (config, history):
            reads.add(path)
            with original(path, mode) as source:
                return ShortReader(source.read())
        return original(path, mode, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", open_file)
        with client.get(URL, headers=AUTH) as response:
            assert response.status_code == 200
            files, tmp = backup.read_archive(response.data, include_tmp=True)

    assert reads == {config, history}
    assert files["binary"] == config.read_bytes()
    assert tmp[history.name] == history.read_bytes()


def test_export_freezes_history_before_compression(storage, client, monkeypatch):
    history = storage("@app/tmp/depotresult.csv")
    original = b"row\n" * 33000
    history.write_bytes(original)
    database = storage("@app/tmp/data.db")
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("INSERT INTO reports VALUES (zeroblob(200000))")
    original_open = ZipFile.open
    changed = False

    def open_member(archive, name, mode="r", *args, **kwargs):
        nonlocal changed
        if mode == "w" and not changed:
            changed = True
            with history.open("ab") as writer:
                writer.write(b"later\n")
        return original_open(archive, name, mode, *args, **kwargs)

    monkeypatch.setattr(ZipFile, "open", open_member)
    with client.get(URL, headers=AUTH, buffered=False) as first:
        with client.get(URL, headers=AUTH) as second:
            _, later = backup.read_archive(second.data, include_tmp=True)
        _, earlier = backup.read_archive(first.data, include_tmp=True)
    assert earlier[history.name] == original
    assert later[history.name] == original + b"later\n"
    assert earlier["data.db"] == later["data.db"]


@pytest.mark.parametrize("over", [False, True])
def test_export_enforces_combined_limit_at_chunk_boundary(
    storage, client, monkeypatch, over
):
    history = storage("@app/tmp/depotmerged.csv")
    history.write_bytes(b"a" * (2 * 65536 + over))
    config_dir = storage("@app/config")
    limit = sum(p.stat().st_size for p in config_dir.iterdir() if p.is_file())
    limit += storage("@app/tmp/data.db").stat().st_size + 2 * 65536
    monkeypatch.setattr(backup, "get_backup_limit_bytes", lambda: limit)
    with client.get(URL, headers=AUTH) as response:
        if over:
            assert response.status_code == 409
            assert "配置和数据内容超过" in response.json["message"]
        else:
            assert response.status_code == 200
            _, tmp = backup.read_archive(response.data, include_tmp=True)
            assert tmp[history.name] == history.read_bytes()


@pytest.mark.parametrize("change", ["grow", "shrink", "write failure", "none"])
def test_export_streams_database_and_cleans_snapshot(
    client, storage, tmp_path, monkeypatch, change
):
    database = storage("@app/tmp/data.db")
    with closing(sqlite3.connect(database)) as writer, writer:
        writer.execute("INSERT INTO reports VALUES (zeroblob(200000))")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(backup, "temporary_root", lambda: scratch)
    original = ZipFile.open
    snapshots = []

    def open_member(archive, name, mode="r", *args, **kwargs):
        if mode == "w" and name.filename == "tmp/data.db":
            (snapshot,) = scratch.glob("*/data.db")
            snapshots.append(snapshot)
            if change == "grow":
                with snapshot.open("ab") as stream:
                    stream.write(b"x")
            elif change == "shrink":
                with snapshot.open("r+b") as stream:
                    stream.truncate(1000)
            elif change == "write failure":
                raise OSError("cannot write ZIP")
        return original(archive, name, mode, *args, **kwargs)

    monkeypatch.setattr(ZipFile, "open", open_member)
    if change == "write failure":
        with pytest.raises(OSError, match="cannot write ZIP"):
            backup.export_archive()
    else:
        with client.get(URL, headers=AUTH) as response:
            if change == "none":
                assert response.status_code == 200
                with ZipFile(BytesIO(response.data)) as archive:
                    assert archive.testzip() is None
                    info = archive.getinfo("tmp/data.db")
                    assert info.file_size == database.stat().st_size
                    assert info.compress_type == ZIP_DEFLATED
                    assert info.date_time[0] != 1980
            else:
                assert response.status_code == 409
                assert "快照大小" in response.json["message"]
    assert len(snapshots) == 1
    assert not list(scratch.iterdir())


def test_export_closes_stream_if_send_file_fails(client, monkeypatch):
    streams = []

    def fail(stream, **kwargs):
        streams.append(stream)
        raise OSError("send failed")

    monkeypatch.setattr(view, "send_file", fail)
    monkeypatch.setitem(client.application.config, "TESTING", True)
    with pytest.raises(OSError, match="send failed"):
        client.get(URL, headers=AUTH)
    assert len(streams) == 1
    assert streams[0].closed


@pytest.mark.parametrize(
    "method,byte_range,status",
    [
        ("GET", None, 200),
        ("HEAD", None, 200),
        ("GET", "0-3", 206),
        ("HEAD", "0-3", 206),
        ("GET", "999999999-", 416),
    ],
)
def test_download_stream_lifetime(
    client, storage, monkeypatch, method, byte_range, status
):
    storage("@app/tmp/report.csv").write_bytes(random.Random(0).randbytes(32768))
    streams = []
    original = view.send_file

    def send(stream, **kwargs):
        streams.append(stream)
        return original(stream, **kwargs)

    monkeypatch.setattr(view, "send_file", send)
    headers = dict(AUTH)
    if byte_range:
        headers["Range"] = f"bytes={byte_range}"
    with client.open(URL, method=method, headers=headers, buffered=False) as response:
        assert response.status_code == status
        if status != 416:
            assert response.headers["Cache-Control"] == "no-store"
            assert response.mimetype == "application/zip"
            if status == 206:
                assert response.content_length == 4
            if method == "HEAD":
                assert response.data == b""
            else:
                chunk = next(iter(response.response))
                assert chunk.startswith(b"PK\x03\x04")
                if status == 200:
                    assert len(chunk) < response.content_length
    response.close()
    assert len(streams) == 1
    assert streams[0].closed
