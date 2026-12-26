"""Bounded reads must still verify the complete native ADB executable."""

import hashlib
import io
import subprocess
from collections import OrderedDict

import pytest

from arknights_mower.utils.device.adb_client import server

BLOCK = 128 * 1024
IMAGE = b"\x7fELF" + bytes(range(251)) * 1600


@pytest.mark.parametrize("size", [BLOCK - 1, BLOCK, BLOCK + 1, len(IMAGE)])
def test_identity_hashes_every_byte_across_short_reads(monkeypatch, tmp_path, size):
    path = tmp_path / "adb"
    content = IMAGE[:size]
    path.write_bytes(content)

    class FragmentedFile(io.BytesIO):
        def read(self, n=-1):
            assert 0 < n <= BLOCK
            return super().read(n)

        def readinto(self, buffer):
            assert 0 < len(buffer) <= BLOCK
            return super().readinto(buffer[:17003])

    monkeypatch.setattr(
        server, "open", lambda *a, **kw: FragmentedFile(content), raising=False
    )
    identity = server._adb_executable_identity(path)
    assert identity[-1] == hashlib.sha256(content).digest()


@pytest.mark.parametrize("delta", [-1, 1])
def test_stream_length_must_match_even_if_file_state_is_restored(
    monkeypatch, tmp_path, delta
):
    path = tmp_path / "adb"
    path.write_bytes(IMAGE[:BLOCK])
    state = server._adb_file_state(str(path))
    monkeypatch.setattr(server, "_adb_file_state", lambda path: state)
    path.write_bytes(IMAGE[: BLOCK + delta])
    assert server._adb_executable_identity(path) is None


def test_cached_version_rechecks_tail_even_with_unchanged_metadata(
    monkeypatch, tmp_path
):
    path = tmp_path / "adb"
    path.write_bytes(IMAGE)
    identity = server._adb_executable_identity(path)
    monkeypatch.setattr(server, "_ADB_VERSION_CACHE", OrderedDict({identity: 41}))
    monkeypatch.setattr(
        subprocess, "Popen", lambda *a, **kw: pytest.fail("unexpected CLI")
    )
    observations = 0

    def observe(path_name):
        nonlocal observations
        observations += 1
        if observations == 3:
            with path.open("r+b") as stream:
                stream.seek(-1, io.SEEK_END)
                stream.write(b"\xff")
        return identity[:-1]

    monkeypatch.setattr(server, "_adb_file_state", observe)
    with pytest.raises(server.SharedADBError, match="版本检查期间发生变化"):
        server.adb_client_version(str(path), timeout=5)


def test_failed_block_read_rejects_partial_identity_and_closes_file(
    monkeypatch, tmp_path
):
    path = tmp_path / "adb"
    path.write_bytes(IMAGE)

    class InterruptedFile(io.BytesIO):
        def readinto(self, buffer):
            if self.tell():
                raise OSError("read interrupted")
            return super().readinto(buffer[:BLOCK])

    stream = InterruptedFile(IMAGE)
    monkeypatch.setattr(server, "_is_native_adb", lambda path: True)
    monkeypatch.setattr(
        server, "open", lambda *a, **kw: io.BufferedReader(stream), raising=False
    )
    assert server._adb_executable_identity(path) is None
    assert stream.closed
