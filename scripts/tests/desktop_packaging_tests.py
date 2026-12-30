"""Offline checks for the two independent desktop launchers."""

import runpy
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import build_assets


def test_launchers_share_both_dependency_sets_but_load_mower_from_source(tmp_path):
    archives = []

    def pyz(entries):
        archive = SimpleNamespace(name=f"PYZ-{len(archives)}.pyz", entries=entries)
        archives.append(archive)
        return archive

    def analysis(*names):
        return SimpleNamespace(
            pure=[(name, name + ".py", "PYMODULE") for name in names]
        )

    api = SimpleNamespace(PYZ=pyz)
    with patch.dict(sys.modules, {"PyInstaller.building.api": api}):
        (scripts, bootstrap), files = build_assets.desktop_archives(
            analysis("webview", "onnxruntime", "arknights_mower"),
            analysis("webview", "webview_ui", "arknights_mower.utils.path"),
        )

    shared = archives[0]
    assert {name for name, *_ in shared.entries} == {
        "webview",
        "onnxruntime",
        "webview_ui",
    }
    assert files == [("mower.pyz", shared.name, "DATA")]
    assert bootstrap.entries == []
    [(name, script, kind)] = scripts
    assert kind == "PYSOURCE"
    runtime = tmp_path / "多开管理器" / "_internal"
    with (
        patch.object(sys, "_MEIPASS", str(runtime), create=True),
        patch.object(sys, "_pyinstaller_pyz", "embedded", create=True),
    ):
        runpy.run_path(script, run_name=name)
        assert Path(sys._pyinstaller_pyz) == runtime / files[0][0]


def test_windows_pruning_only_removes_the_redundant_destinations():
    root = ("libiconv.dll", "pyzbar/libiconv.dll", "BINARY")
    provider = (
        "onnxruntime/capi/onnxruntime_providers_shared.dll",
        "provider",
        "BINARY",
    )
    maa = ("maa/onnxruntime.dll", "maa", "BINARY")
    runtime = (r"onnxruntime\capi\ONNXRuntime.dll", "runtime", "BINARY")
    extra = ("pyzbar/libiconv.dll", "pyzbar/libiconv.dll", "DATA")
    assert build_assets.windows_runtime_files(
        SimpleNamespace(binaries=[root, runtime], datas=[extra]),
        SimpleNamespace(binaries=[provider, maa], datas=[runtime]),
    ) == [root, provider, maa]
