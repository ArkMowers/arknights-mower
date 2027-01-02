from __future__ import annotations

import os
import socket
from threading import Lock

from arknights_mower.utils.device.io_budget import io_timeout
from arknights_mower.utils.device.manager_io import (
    MAX_COMMAND_OUTPUT,
    CommandOutputLimit,
)
from arknights_mower.utils.log import logger


class Socket:
    """Connect ADB server with socket"""

    def __init__(self, server: tuple[str, int], timeout: float) -> None:
        try:
            self.owner_pid = os.getpid()
            self._close_lock = Lock()
            self._interrupted = False
            self.sock = None
            self.timeout = timeout
            self.sock = socket.create_connection(server, timeout=io_timeout(timeout))
            io_timeout(timeout)
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except ConnectionRefusedError as e:
            logger.error(f"ConnectionRefusedError: {server}")
            raise e
        except BaseException:
            self.close()
            raise

    def __enter__(self) -> Socket:
        return self

    def __exit__(self, exc_type, exc_value, exc_traceback) -> None:
        self.close()

    def __del__(self) -> None:
        self.close()

    def close(self) -> None:
        """Detach once and interrupt a blocking send/receive before closing."""
        self.interrupt()

    def interrupt(self):
        """Windows requires closing the socket to reliably wake blocked I/O."""
        if getattr(self, "owner_pid", None) != os.getpid():
            return
        with self._close_lock:
            if self._interrupted:
                return
            self._interrupted = True
            sock, self.sock = self.sock, None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            finally:
                sock.close()

    def recv_all(self, chunklen: int = 65536) -> bytes:
        # 短命令通常一次读完，收到第二段才分配拼接缓冲区。
        block = min(chunklen, 4096)
        first = self.recv(min(block, MAX_COMMAND_OUTPUT))
        if not first:
            return first
        data = None
        size = len(first)
        while chunk := self.recv(
            min(block if size < block else chunklen, MAX_COMMAND_OUTPUT + 1 - size)
        ):
            size += len(chunk)
            if size > MAX_COMMAND_OUTPUT:
                raise CommandOutputLimit("ADB 命令响应超过字节上限")
            if data is None:
                data = bytearray(first)
            data.extend(chunk)
        return first if data is None else bytes(data)

    def recv_exactly(self, size: int) -> bytes:
        buf = bytearray(size)
        pos = 0
        while pos < size:
            target = memoryview(buf)[pos:] if pos else buf
            received = self.recv_into(target, size - pos)
            if not received:
                raise ConnectionError("recv_exactly %d bytes failed" % size)
            pos += received
        return bytes(buf)

    def recv_response(self) -> bytes:
        """read a chunk of length indicated by 4 hex digits"""
        len = int(self.recv_exactly(4), 16)
        if len == 0:
            return b""
        return self.recv_exactly(len)

    def check_okay(self) -> None:
        """check if first 4 bytes is "OKAY" """
        result = self.recv_exactly(4)
        if result != b"OKAY":
            raise ConnectionError(self.recv_response())

    def _connection(self) -> socket.socket:
        sock = self.sock
        if sock is None:
            raise ConnectionError("ADB 连接已关闭")
        sock.settimeout(io_timeout(self.timeout))
        return sock

    def recv(self, len: int) -> bytes:
        data = self._connection().recv(len)
        io_timeout(self.timeout)
        return data

    def send(self, data: bytes) -> Socket:
        """send data to server"""
        return self.sendall(data)

    def sendall(self, data: bytes | memoryview) -> Socket:
        """send data to server"""
        try:
            sock = self._connection()
        except Exception as exc:
            exc.input_not_sent = True
            raise
        sock.sendall(data)
        io_timeout(self.timeout)
        return self

    def recv_into(self, buffer, nbytes: int) -> int:
        received = self._connection().recv_into(buffer, nbytes)
        io_timeout(self.timeout)
        return received
