import shutil
import subprocess
import sys
from importlib.metadata import distribution
from pathlib import Path, PureWindowsPath

PROJECT_ROOT = Path(__file__).resolve().parent

# NumPy 1.x model pickles import these compatibility modules by name at load time.
MODEL_HIDDEN_IMPORTS = ["numpy.core.multiarray", "numpy.core.numeric"]


def _require_path(relative_path: str) -> str:
    path = PROJECT_ROOT / relative_path
    if not path.is_file():
        raise FileNotFoundError(f"required build asset is missing: {path}")
    return str(path)


def _find_npm_executable() -> str:
    for candidate in ("npm.cmd", "npm"):
        resolved = shutil.which(candidate)
        if resolved:
            return resolved
    raise FileNotFoundError("npm executable not found in PATH")


def ensure_frontend_built():
    ui_dir = PROJECT_ROOT / "ui"
    package_json = ui_dir / "package.json"
    if not package_json.exists():
        raise FileNotFoundError(f"frontend package.json is missing: {package_json}")

    if sys.platform.startswith("win"):
        subprocess.run(
            ["cmd", "/c", "npm", "run", "build"],
            cwd=ui_dir,
            check=True,
        )
        return

    npm_executable = _find_npm_executable()
    subprocess.run([npm_executable, "run", "build"], cwd=ui_dir, check=True)


def _is_ignored_build_dir(name: str) -> bool:
    return name in ("tests", "__pycache__")


def _collect_arknights_mower_datas():
    # 打包整个 arknights_mower 包，但跳过 tests/ 与 __pycache__ 等与运行无关的目录。
    # datas 以 (源文件, 目标目录) 逐文件给出，目标目录必须保留包内相对结构，
    # 否则 PyInstaller 只取文件名、把所有文件扁平化到包根目录。
    src_root = PROJECT_ROOT / "arknights_mower"
    result = []
    for path in sorted(src_root.rglob("*")):
        if path.is_dir():
            continue
        rel = path.relative_to(src_root).as_posix()
        if any(_is_ignored_build_dir(part) for part in rel.split("/")):
            continue
        parent = Path(rel).parent.as_posix()
        dest = "arknights_mower" if parent == "." else f"arknights_mower/{parent}"
        result.append((str(path), dest))
    return result


def _collect_ui_dist_datas():
    # ui/dist 逐文件收集，含预压缩 .gz 副本——server.py 运行时按
    # Accept-Encoding 返回它们，发布版 gzip 才能生效。
    src_root = PROJECT_ROOT / "ui" / "dist"
    result = []
    for path in sorted(src_root.rglob("*")):
        if path.is_dir():
            continue
        rel = path.relative_to(src_root).as_posix()
        parent = Path(rel).parent.as_posix()
        dest = "./ui/dist" if parent == "." else f"./ui/dist/{parent}"
        result.append((str(path), dest))
    return result


def get_rapidocr_datas():
    import rapidocr

    for filename in ("PP-OCRv6_det_tiny.onnx", "PP-OCRv6_rec_tiny.onnx"):
        _require_path(f"arknights_mower/models/rapidocr/{filename}")

    install_dir = Path(rapidocr.__file__).resolve().parent
    result = []
    # 检测与识别模型由 Mower 自带；只收集 SDK 配置和实际使用的方向分类模型。
    for relative in (
        "config.yaml",
        "default_models.yaml",
        "models/ch_ppocr_mobile_v2.0_cls_mobile.onnx",
    ):
        path = install_dir / relative
        if not path.is_file():
            raise FileNotFoundError(f"required RapidOCR asset is missing: {path}")
        destination = (Path("rapidocr") / Path(relative).parent).as_posix()
        result.append((str(path), destination))
    return result


def get_pyinstaller_common_datas():
    ensure_frontend_built()
    orjson_licenses = [
        (str(path.locate()), path.parent.as_posix())
        for path in distribution("orjson").files or ()
        if path.parent.name == "licenses"
    ]
    if not orjson_licenses:
        raise FileNotFoundError("orjson wheel license files are missing")
    return [
        *[(src, dst) for src, dst in _collect_arknights_mower_datas()],
        *orjson_licenses,
        (_require_path("logo.png"), "."),
        (_require_path("CHANGELOG.md"), "."),
        *[(src, dst) for src, dst in _collect_ui_dist_datas()],
    ]


def desktop_archives(*analyses):
    """Keep both launchers independent of each other, including in the update runner."""
    from PyInstaller.building.api import PYZ

    # OTA replaces mower.pyz in full when a single byte changes. Keep the
    # top-level application modules alongside the other Mower sources.
    sources = ("server", "webview_ui")
    shared = PYZ(
        [
            entry
            for analysis in analyses
            for entry in analysis.pure
            if entry[0].partition(".")[0] != "arknights_mower"
            and entry[0] not in sources
        ]
    )
    # The bootloader requires a PYZ entry. Redirect its reader before the
    # bootstrap script supplied by the empty PYZ installs the import hooks.
    select = ("mower_archive", _require_path("scripts/mower_archive.py"), "PYSOURCE")
    files = [(f"{name}.py", _require_path(f"{name}.py"), "DATA") for name in sources]
    return ([select], PYZ([])), [("mower.pyz", shared.name, "DATA"), *files]


def windows_runtime_files(*analyses):
    # The CPU Python binding includes its own ONNX runtime. Keep the provider
    # DLL and the root copy of libiconv next to libzbar-64.dll.
    excluded = {"onnxruntime/capi/onnxruntime.dll", "pyzbar/libiconv.dll"}
    return [
        entry
        for analysis in analyses
        for entries in (analysis.binaries, analysis.datas)
        for entry in entries
        if PureWindowsPath(entry[0]).as_posix().lower() not in excluded
    ]


def build_maa_bridge(directory=None):
    """Build the single-command helper for the current desktop platform."""
    directory = Path(directory or PROJECT_ROOT / "build")
    directory.mkdir(parents=True, exist_ok=True)
    windows = sys.platform == "win32"
    output = directory / ("mower-bridge.exe" if windows else "mower-bridge")
    source = PROJECT_ROOT / "scripts" / "maa_bridge_client.c"
    compiler = (shutil.which("gcc") or shutil.which("clang")) if windows else "cc"
    if not compiler:
        raise RuntimeError("Building MowerBridge on Windows requires GCC or Clang.")
    args = [compiler, "-O2", "-std=c11", str(source), "-o", str(output)]
    if windows:
        if Path(compiler).stem.lower() == "gcc":
            args.append("-static-libgcc")
        args.append("-lws2_32")
    subprocess.run(args, check=True, timeout=60)
    return str(output)


def verify_windows_maa_bridge(executable):
    """Check the collected helper without relying on the build host's PATH."""
    import pefile

    with pefile.PE(str(executable)) as pe:
        imports = {
            entry.dll.decode("ascii").lower()
            for table in ("DIRECTORY_ENTRY_IMPORT", "DIRECTORY_ENTRY_DELAY_IMPORT")
            for entry in getattr(pe, table, ())
        }
    if not {"kernel32.dll", "ws2_32.dll"} <= imports:
        raise RuntimeError(f"Missing Windows runtime imports in {executable}")
    allowed = {"kernel32.dll", "ws2_32.dll", "msvcrt.dll", "ucrtbase.dll"}
    unexpected = sorted(
        name for name in imports - allowed if not name.startswith("api-ms-win-crt-")
    )
    if unexpected:
        raise RuntimeError(f"Unexpected DLL dependencies in {executable}: {unexpected}")
