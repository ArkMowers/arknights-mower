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
    MODEL_HIDDEN_IMPORTS,
    build_maa_bridge,
    desktop_archives,
    get_pyinstaller_common_datas,
    get_rapidocr_datas,
    verify_windows_maa_bridge,
    windows_runtime_files,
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
        *MODEL_HIDDEN_IMPORTS,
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
        "PIL.AvifImagePlugin",
        "PIL._avif",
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
        "PIL.AvifImagePlugin",
        "PIL._avif",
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

launch_archives, shared_modules = desktop_archives(mower_a, manager_a)

mower_exe = EXE(
    *launch_archives,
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


manager_exe = EXE(
    *launch_archives,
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
    shared_modules,
    windows_runtime_files(mower_a, manager_a),
    manager_exe,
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
