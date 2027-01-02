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
            analysis("server", "webview", "arknights_mower"),
            analysis("onnxruntime", "webview_ui", "arknights_mower.utils.path"),
        )

    shared = archives[0]
    assert {name for name, *_ in shared.entries} == {
        "webview",
        "onnxruntime",
    }
    assert files[0] == ("mower.pyz", shared.name, "DATA")
    assert {dest for dest, *_ in files[1:]} == {"server.py", "webview_ui.py"}
    for dest, source, kind in files[1:]:
        assert Path(source) == build_assets.PROJECT_ROOT / dest
        assert kind == "DATA"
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
