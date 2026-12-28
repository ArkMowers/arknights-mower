# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
import os
import subprocess
import sys

import rapidocr

SPEC_DIR = Path(__file__).resolve().parent if "__file__" in globals() else Path.cwd()
if str(SPEC_DIR) not in sys.path:
    sys.path.insert(0, str(SPEC_DIR))

from build_assets import (
    build_maa_bridge,
    get_pyinstaller_common_datas,
    get_rapidocr_datas,
    verify_windows_maa_bridge,
)

block_cipher = None

site_packages = Path(rapidocr.__file__).resolve().parent.parent


mower_a = Analysis(
    ["webview_ui.py"],
    pathex=[],
    binaries=[(build_maa_bridge(), ".")],
    datas=get_pyinstaller_common_datas()
    + [
        (
            f"{site_packages}/onnxruntime/capi/onnxruntime_providers_shared.dll",
            "onnxruntime/capi/",
        ),
        (f"{site_packages}/pyzbar/libzbar-64.dll", "."),
        (f"{site_packages}/pyzbar/libiconv.dll", "."),
    ]
    + get_rapidocr_datas(),
    hiddenimports=[
        "rapidocr.main",
        "quickjs",
        "_quickjs",
        "arknights_mower.utils.instance_supervisor",
        "arknights_mower.utils.crash_recovery",
        "arknights_mower.utils.jpeg_worker",
        "arknights_mower.utils.jpeg_codec",
    ],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "torch",
        "transformers",
        "tokenizers",
        "safetensors",
        "huggingface_hub",
        "accelerate",
        "scipy",
        "skimage",
        "sklearn",
        "opencv_videoio_ffmpeg",
        "sympy",
        "mpmath",
        "setuptools",
        "pkg_resources",
        "pygments",
        "rich",
        "fsspec",
        "xlsxwriter",
        "openpyxl",
        "_pytest",
        "pytest",
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)


def modules_without_project_sources(analysis):
    return [
        entry
        for entry in analysis.pure
        if entry[0].partition(".")[0] != "arknights_mower"
    ]


mower_pyz = PYZ(
    modules_without_project_sources(mower_a),
    mower_a.zipped_data,
    cipher=block_cipher,
)


mower_exe = EXE(
    mower_pyz,
    mower_a.scripts,
    [],
    exclude_binaries=True,
    name="mower",
    uac_admin=False,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon="logo.ico",
)


manager_a = Analysis(
    ["manager.py"],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "setuptools",
        "pkg_resources",
        "sympy",
        "mpmath",
        "pygments",
        "rich",
        "fsspec",
        "xlsxwriter",
        "openpyxl",
        "_pytest",
        "pytest",
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

manager_pyz = PYZ(
    modules_without_project_sources(manager_a),
    manager_a.zipped_data,
    cipher=block_cipher,
)

manager_exe = EXE(
    manager_pyz,
    manager_a.scripts,
    [],
    exclude_binaries=True,
    name="多开管理器",
    uac_admin=False,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon="logo.ico",
)


coll = COLLECT(
    mower_exe,
    mower_a.binaries,
    mower_a.zipfiles,
    mower_a.datas,
    manager_exe,
    manager_a.binaries,
    manager_a.zipfiles,
    manager_a.datas,
    strip=False,
    upx=True,
    upx_exclude=["mower-bridge.exe"],
    name="mower",
)

verify_windows_maa_bridge(Path(coll.name) / "_internal" / "mower-bridge.exe")

# Apply after COLLECT so UPX cannot rewrite CPython's signed DLLs.
openssl_source = os.environ.get("MOWER_OPENSSL_SOURCE")
subprocess.run(
    [
        sys.executable,
        str(SPEC_DIR / "scripts" / "install_windows_openssl.py"),
        *(["--source", openssl_source] if openssl_source else ["--download"]),
        "--bundle",
        coll.name,
    ],
    check=True,
    timeout=300,
)
