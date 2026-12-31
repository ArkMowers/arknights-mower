import socket
import stat
from pathlib import Path

from .update_runtime import web_listen_hosts

WEB_BIND_FILE = "web-bind.txt"
_MAX_BIND_CHARS = 64


def desktop_listen_hosts(config_dir: Path, token: str) -> tuple[str, ...]:
    """Read the instance's local binding choice only at launch or admission."""
    if not token.strip():
        return ("127.0.0.1",)
    source = config_dir / WEB_BIND_FILE
    try:
        try:
            mode = source.lstat().st_mode
        except FileNotFoundError:
            # Only an absent override retains the existing token-enabled default.
            return ("0.0.0.0",)
        if not stat.S_ISREG(mode):
            raise ValueError
        with source.open(encoding="utf-8-sig") as stream:
            value = stream.read(_MAX_BIND_CHARS + 1)
        if len(value) > _MAX_BIND_CHARS:
            raise ValueError
        return web_listen_hosts(value.strip() or "127.0.0.1")
    except (OSError, ValueError) as error:
        raise ValueError(
            f"无法读取有效的监听地址。请在实例目录的 config/{WEB_BIND_FILE} 中只填写一个本机 IPv4 地址，"
            "仅允许本机直连时请填写 127.0.0.1。"
        ) from error


def is_port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.1)
        return s.connect_ex(("localhost", port)) == 0


def get_new_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("localhost", 0))
        return s.getsockname()[1]
