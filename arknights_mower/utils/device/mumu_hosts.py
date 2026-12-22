"""A fixed Windows hosts change, isolated from the Mower process."""

import hashlib
import re
from pathlib import Path

from arknights_mower.utils.device import mumu_windows

GROUPS = {
    "messages": (b"mumu.nie.netease.com", b"g.fp.ps.netease.com"),
    "telemetry": (
        b"report.mumu.nie.netease.com",
        b"shence-api.mumu.163.com",
        b"sentry.netease.com",
    ),
}
_LIMIT = 1024 * 1024


def _block(group: str) -> bytes:
    lines = [b"# Mower MuMu " + group.encode("ascii")]
    lines.extend(b"127.0.0.1 " + domain for domain in GROUPS[group])
    return b"\r\n" + b"\r\n".join(lines) + b"\r\n"


class HostsError(Exception):
    pass


def inspect(path: Path, group: str) -> tuple[str, str]:
    if path.is_symlink() or path.is_junction() or not path.is_file():
        raise HostsError("hosts 路径异常。")
    with path.open("rb") as file:
        data = file.read(_LIMIT + 1)
    if len(data) > _LIMIT or b"\0" in data:
        raise HostsError("hosts 大小或编码不支持。")
    block = _block(group)
    remainder = data.replace(block, b"", 1)
    tag = b"# Mower MuMu " + group.encode("ascii")
    if len(remainder) > _LIMIT - len(block) or tag.lower() in remainder.lower():
        raise HostsError("Mower 的 hosts 条目已变化，请手动核对。")
    for line in remainder.lower().splitlines():
        fields = line.partition(b"#")[0].split()
        if any(host.rstrip(b".") in GROUPS[group] for host in fields[1:]):
            raise HostsError("hosts 已有相关域名，请手动核对。")
    state = "applied" if remainder != data else "available"
    return state, hashlib.sha256(data).hexdigest()


# Only constants and a validated digest enter the command. The elevated process
# resolves its own system path and never loads a script from the installation.
_EDIT = r"""
$ErrorActionPreference = 'Stop'
$path = [IO.Path]::Combine([Environment]::SystemDirectory, 'drivers\etc\hosts')
if ([IO.File]::GetAttributes($path) -band [IO.FileAttributes]::ReparsePoint) { exit 2 }
$file = [IO.File]::Open($path, 'Open', 'Read', 'Read, Delete')
try {
    if ($file.Length -gt 1048576) { exit 2 }
    $sha = [Security.Cryptography.SHA256]::Create()
    $hash = [BitConverter]::ToString($sha.ComputeHash($file)).Replace('-', '')
    if ($hash -ne '__DIGEST__') { exit 2 }
    $file.Position = 0
    $bytes = [IO.BinaryReader]::new($file).ReadBytes([int]$file.Length)
    $encoding = [Text.Encoding]::GetEncoding(28591)
    $text = $encoding.GetString($bytes)
    $block = $encoding.GetString([byte[]](__BLOCK__))
    if (__ENABLE__) {
        $new = $text + $block
    } else {
        $index = $text.IndexOf($block, [StringComparison]::Ordinal)
        if ($index -lt 0) { exit 2 }
        $prefix = $text.Substring(0, $index)
        $suffix = $text.Substring($index + $block.Length)
        if ($suffix -and $prefix -and !$prefix.EndsWith([char]10) -and
            !$suffix.StartsWith([char]13) -and !$suffix.StartsWith([char]10)) {
            $prefix += [Environment]::NewLine
        }
        $new = $prefix + $suffix
    }
    if ($new.Length -eq $text.Length) { exit 2 }
    $temp = $path + '.' + [IO.Path]::GetRandomFileName()
    $out = [IO.File]::Open($temp, 'CreateNew', 'Write', 'None')
    try {
        try {
            $data = $encoding.GetBytes($new)
            $out.Write($data, 0, $data.Length)
            $out.Flush($true)
        } finally { $out.Dispose() }
        [IO.File]::Replace($temp, $path, [System.Management.Automation.Language.NullString]::Value)
    } finally { [IO.File]::Delete($temp) }
} finally { $file.Dispose() }
exit 0
"""


def _script(group: str, enable: bool, digest: str) -> str:
    if not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("Invalid digest")
    return (
        _EDIT.replace("__DIGEST__", digest)
        .replace("__BLOCK__", ",".join(map(str, _block(group))))
        .replace("__ENABLE__", "$true" if enable else "$false")
    )


def _run_elevated(script: str):
    if mumu_windows.run_elevated(script):
        raise HostsError("hosts 已变化或写入失败，请检查文件并重新检测。")


def update(hosts: Path, group: str, enable: bool):
    state, digest = inspect(hosts, group)
    if (state == "applied") != enable:
        _run_elevated(_script(group, enable, digest))
