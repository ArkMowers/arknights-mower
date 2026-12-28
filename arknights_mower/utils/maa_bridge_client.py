"""Binary command output for the MowerBridge connection preset (stdlib only)."""

import os
import socket
import struct
import sys


def main(args):
    # No reconnect command: MaaCore can replay the previous gesture on reconnect.
    if not args or args[0] == "disabled":
        return 1
    try:
        return _run(args)
    except (OSError, ValueError, KeyError, struct.error):
        # The server closes the pipe on rejection. A windowed PyInstaller
        # process must return failure without opening a traceback dialog.
        return 1


def _run(args):
    port, token = os.environ["MOWER_MAA_BRIDGE"].split(":")
    with socket.create_connection(("127.0.0.1", int(port)), timeout=15) as sock:
        sock.sendall(" ".join([token, *args]).encode("ascii") + b"\n")
        with sock.makefile("rb") as stream:
            size = struct.unpack("!I", stream.read(4))[0]
            if not 0 < size <= 8 * 1024 * 1024:
                return 1
            data = stream.read(size)
            if len(data) != size:
                return 1
    if sys.stdout is not None:
        sys.stdout.buffer.write(data)
    else:
        # The windowed Windows launcher has no Python stdout. MaaCore supplies
        # a binary pipe as the process's standard output handle.
        import ctypes
        import msvcrt

        get_handle = ctypes.windll.kernel32.GetStdHandle
        get_handle.restype = ctypes.c_void_p
        handle = get_handle(-11)
        if not handle or handle == ctypes.c_void_p(-1).value:
            return 1
        fd = msvcrt.open_osfhandle(handle, os.O_BINARY | os.O_WRONLY)
        with os.fdopen(fd, "wb") as output:
            output.write(data)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
