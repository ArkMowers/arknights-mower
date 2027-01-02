"""Windows release checks for the standalone MAA command helper."""

import sys
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import build_assets


@pytest.mark.parametrize("compiler", ["gcc", "clang"])
def test_windows_build_links_gcc_runtime_only_for_mingw(
    tmp_path, monkeypatch, compiler
):
    def locate(name):
        return str(tmp_path / f"{name}.exe") if name == compiler else None

    run = Mock()
    monkeypatch.setattr(build_assets.sys, "platform", "win32")
    monkeypatch.setattr(build_assets.shutil, "which", locate)
    monkeypatch.setattr(build_assets.subprocess, "run", run)
    helper = build_assets.build_maa_bridge(tmp_path)
    assert helper == str(tmp_path / "mower-bridge.exe")
    args = run.call_args.args[0]
    assert args[0] == locate(compiler)
    assert ("-static-libgcc" in args) == (compiler == "gcc")
    assert "-lws2_32" in args


@pytest.mark.parametrize(
    "table", ["DIRECTORY_ENTRY_IMPORT", "DIRECTORY_ENTRY_DELAY_IMPORT"]
)
def test_windows_helper_rejects_external_runtime_dll(monkeypatch, table):
    pe = SimpleNamespace(
        DIRECTORY_ENTRY_IMPORT=[
            SimpleNamespace(dll=name)
            for name in (
                b"KERNEL32.dll",
                b"WS2_32.dll",
                b"api-ms-win-crt-runtime-l1-1-0.dll",
                b"msvcrt.dll",
            )
        ],
        DIRECTORY_ENTRY_DELAY_IMPORT=[],
    )
    module = SimpleNamespace(PE=lambda _: nullcontext(pe))
    monkeypatch.setitem(sys.modules, "pefile", module)
    build_assets.verify_windows_maa_bridge("mower-bridge.exe")
    getattr(pe, table).append(SimpleNamespace(dll=b"libgcc_s_seh-1.dll"))
    with pytest.raises(RuntimeError, match="libgcc_s_seh-1"):
        build_assets.verify_windows_maa_bridge("mower-bridge.exe")


def test_windows_helper_requires_readable_imports(monkeypatch):
    module = SimpleNamespace(PE=lambda _: nullcontext(SimpleNamespace()))
    monkeypatch.setitem(sys.modules, "pefile", module)
    with pytest.raises(RuntimeError, match="Missing Windows runtime imports"):
        build_assets.verify_windows_maa_bridge("mower-bridge.exe")
