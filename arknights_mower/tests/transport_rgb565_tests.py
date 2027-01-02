"""Memory and ownership of successive RGB565 ADB frames."""

import sys
import tracemalloc

import pytest

from arknights_mower.tests.memory_test_support import rerun_if_tracing
from arknights_mower.tests.screenshot_fixtures import PIXELS, gzip_frame
from arknights_mower.utils.device.screenshot import decode_adb_frame


@pytest.mark.skipif(sys.byteorder != "little", reason="Big endian needs a byte swap")
def test_rgb565_expansion_does_not_allocate_an_extra_channel(request):
    if rerun_if_tracing("pytest", f"{request.node.path}::{request.node.name}"):
        return

    header = bytes.fromhex("80070000 38040000 04000000 01000000")
    raw = header + bytes.fromhex("00fc") * PIXELS
    compressed = gzip_frame(raw)
    previous = decode_adb_frame(compressed, header_size=16)
    previous[-1, -1] = 0

    tracemalloc.start()
    try:
        frame = decode_adb_frame(compressed, header_size=16)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert frame[-1, -1].tolist() == [255, 130, 0]
    assert previous[-1, -1].tolist() == [0, 0, 0]
    # Allow half a channel for zlib state and other small decoder allocations.
    assert peak < len(raw) + frame.nbytes + PIXELS // 2
