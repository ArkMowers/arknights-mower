"""Decode raw ADB frames and capture them within one bounded socket session."""

import re
import socket
import struct
import sys
import time
import zlib

import numpy as np

from arknights_mower.utils.device.adb_client.server import ADB_SERVER_ADDRESS, guard_adb
from arknights_mower.utils.device.capture_time import CaptureRequest
from arknights_mower.utils.device.io_budget import io_timeout

WIDTH, HEIGHT = 1920, 1080
MAX_RAW_BYTES = 16 + WIDTH * HEIGHT * 4
MAX_COMPRESSED_BYTES = MAX_RAW_BYTES + 64 * 1024
CAPTURE_TIMEOUT = 10
SCREENCAP_COMMAND = "screencap 2>/dev/null | gzip -1"


class FrameOutputTimeout(TimeoutError):
    """ADB 已受理截图命令，但等待首字节满 10 秒仍无输出。"""


class FrameWaitLimited(TimeoutError):
    """截图命令未返回首字节，但剩余时间不足以确认完整超时。"""


class ADBCaptureSession:
    """Reuse a verified header layout only for this bound capture session."""

    def __init__(self, adb_path: str, serial: str):
        self.adb_path = adb_path
        self.serial = serial
        self._header_size = None

    def capture_frame(self) -> np.ndarray:
        try:
            frame, header_size = _capture_adb_frame(
                self.adb_path, self.serial, header_size=self._header_size
            )
        except BaseException:
            self._header_size = None
            raise
        self._header_size = header_size
        return frame


def decode_adb_frame(compressed: bytes, *, header_size: int) -> np.ndarray:
    """Return RGB from an Android raw screencap gzip member, never crop it.

    AOSP screencap writes three uint32 words before Android 8.1 and adds a
    color-space uint32 in Android 8.1+. Rows contain width * bytesPerPixel;
    the GraphicBuffer stride padding is not written into the stream.
    The caller must supply the verified layout: inferring it from length
    would confuse a truncated modern frame with a complete legacy frame.
    """
    if header_size not in (12, 16):
        raise ValueError("ADB 截图帧头版本未知")
    if not compressed or len(compressed) > MAX_COMPRESSED_BYTES:
        raise ValueError("ADB gzip 压缩帧数据长度无效")
    try:
        decoder = zlib.decompressobj(wbits=31)
        raw = decoder.decompress(compressed, MAX_RAW_BYTES + 1)
    except zlib.error as exc:
        raise ValueError("ADB gzip 帧无法解压") from exc
    if len(raw) > MAX_RAW_BYTES:
        raise ValueError("ADB gzip 解压帧超过字节上限")
    if not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
        raise ValueError("ADB gzip 帧被截断或包含多余数据")
    if len(raw) < 12:
        raise ValueError("ADB 截图帧头被截断")
    width, height, pixel_format = struct.unpack_from("<III", raw)
    if (width, height) != (WIDTH, HEIGHT):
        raise ValueError(f"ADB 实际帧尺寸错误：{width}×{height}，需要 1920×1080")
    channels = {1: 4, 2: 4, 3: 3, 4: 2, 5: 4}.get(pixel_format)
    if channels is None:
        raise ValueError(f"ADB 截图像素格式不支持：{pixel_format}")
    if len(raw) != header_size + width * height * channels:
        raise ValueError("ADB 截图像素长度与帧头不一致")
    if header_size == 16 and struct.unpack_from("<I", raw, 12)[0] not in (0, 1, 2):
        raise ValueError("ADB 截图颜色空间无效")
    pixels = np.frombuffer(raw, np.uint8, offset=header_size).reshape(
        height, width, channels
    )
    if pixel_format == 3:
        return pixels.copy()

    import cv2

    if pixel_format in (1, 2):
        return cv2.cvtColor(pixels, cv2.COLOR_RGBA2RGB)
    if pixel_format == 5:
        return cv2.cvtColor(pixels, cv2.COLOR_BGRA2RGB)

    # OpenCV reads native-endian words from the little-endian RGB565 payload.
    if sys.byteorder == "big":
        pixels = pixels[:, :, ::-1]
    rgb = cv2.cvtColor(pixels, cv2.COLOR_BGR5652RGB)
    # Replicate the high bits to preserve the existing RGB565 expansion.
    for channel, bits in zip(rgb.transpose(2, 0, 1), (5, 6, 5)):
        channel |= channel >> bits
    return rgb


def _adb_output(serial, command, limit, remaining, *, on_request=None):
    """One selected transport, one command, capped reads and no socket retries."""
    with socket.create_connection(
        ADB_SERVER_ADDRESS, timeout=remaining()
    ) as connection:

        def receive(length):
            output = bytearray()
            while len(output) < length:
                connection.settimeout(remaining())
                data = connection.recv(length - len(output))
                remaining()
                if not data:
                    raise ConnectionError("ADB 截图协议响应被截断")
                output.extend(data)
            return bytes(output)

        def request(service, before_send=None):
            payload = service.encode("utf-8")
            if len(payload) > 65535:
                raise ValueError("ADB 截图请求长度超过协议上限")
            connection.settimeout(remaining())
            if before_send is not None:
                before_send()
            connection.sendall(f"{len(payload):04x}".encode() + payload)
            status = receive(4)
            if status == b"FAIL":
                length = receive(4)
                if re.fullmatch(rb"[0-9a-fA-F]{4}", length) is None:
                    raise ConnectionError("ADB 截图错误响应长度无效")
                size = int(length, 16)
                if size > 4096:
                    raise ConnectionError("ADB 截图错误响应超过字节上限")
                message = receive(size).decode("utf-8", "replace")
                raise ConnectionError(f"ADB 截图请求失败：{message}")
            if status != b"OKAY":
                raise ConnectionError("ADB 截图协议响应状态无效")

        request(f"host:transport:{serial}")
        request(f"exec:{command}", on_request)
        accepted_at = time.monotonic()
        output = bytearray()
        while True:
            timeout = remaining()
            connection.settimeout(timeout)
            try:
                data = connection.recv(min(65536, limit + 1 - len(output)))
            except TimeoutError as exc:
                if command == SCREENCAP_COMMAND and not output:
                    if (
                        timeout < CAPTURE_TIMEOUT
                        or time.monotonic() < accepted_at + CAPTURE_TIMEOUT
                    ):
                        raise FrameWaitLimited("ADB 截图首字节等待不足 10 秒") from exc
                    raise FrameOutputTimeout(
                        "ADB 截图命令已受理，等待图像数据超时"
                    ) from exc
                raise
            remaining()
            if not data:
                return bytes(output)
            output.extend(data)
            if len(output) > limit:
                raise ValueError("ADB 截图响应超过字节上限")


def capture_adb_frame(
    adb_path: str, serial: str, *, confirm_timeout=False
) -> np.ndarray:
    """Capture the pinned target within one deadline and fixed memory bounds.

    The SDK selects the raw header layout, avoiding the ambiguous four-byte
    truncation of a modern header. AOSP first added the color-space word in
    Android 8.1 (SDK 27); Android 8.0 still writes the legacy three words.
    The existing shared server is only observed, never started or restarted.
    """
    return _capture_adb_frame(adb_path, serial, confirm_timeout=confirm_timeout)[0]


def _capture_adb_frame(adb_path, serial, *, header_size=None, confirm_timeout=False):
    if not serial.strip():
        raise ValueError("ADB 截图必须明确指定设备 serial")
    # Only the DroidCast recovery probe reserves time for setup and a full
    # first-byte wait. All reads and decoding share the original deadline.
    capture_timeout = io_timeout(
        2 * CAPTURE_TIMEOUT if confirm_timeout else CAPTURE_TIMEOUT
    )
    deadline = time.monotonic() + capture_timeout

    def remaining():
        timeout = io_timeout(
            min(CAPTURE_TIMEOUT, capture_timeout, deadline - time.monotonic())
        )
        if timeout <= 0:
            raise TimeoutError("ADB gzip 截图执行或读取超时")
        return timeout

    guard_adb(adb_path, timeout=remaining())
    if header_size is None:
        sdk_output = _adb_output(serial, "getprop ro.build.version.sdk", 64, remaining)
        if re.fullmatch(rb"[1-9][0-9]{0,3}\s*", sdk_output) is None:
            raise ValueError("ADB 无法确认 Android SDK 版本，不能验证截图帧头")
        header_size = 16 if int(sdk_output) >= 27 else 12
    capture = CaptureRequest()
    compressed = _adb_output(
        serial,
        SCREENCAP_COMMAND,
        MAX_COMPRESSED_BYTES,
        remaining,
        on_request=capture.start,
    )
    remaining()
    frame = decode_adb_frame(compressed, header_size=header_size)
    remaining()
    return capture.received(frame), header_size
