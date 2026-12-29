"""Build the Finder launcher for the manager shipped inside mower.app."""

import plistlib
import shutil
import subprocess
from pathlib import Path


def build_manager_launcher(dist):
    root = Path(__file__).resolve().parents[1]
    app = Path(dist) / "manager.app"
    contents = app / "Contents"
    executable = contents / "MacOS/manager"
    executable.parent.mkdir(parents=True, exist_ok=True)
    (contents / "Resources").mkdir(exist_ok=True)
    shutil.copyfile(root / "logo.icns", contents / "Resources/logo.icns")
    with (contents / "Info.plist").open("wb") as stream:
        plistlib.dump(
            {
                "CFBundleExecutable": executable.name,
                "CFBundleIdentifier": "com.arkmowers.arknights-mower.manager",
                "CFBundleName": "manager",
                "CFBundleDisplayName": "Mower 多开管理器",
                "CFBundleIconFile": "logo.icns",
                "CFBundlePackageType": "APPL",
                "CFBundleVersion": "1",
            },
            stream,
        )
    subprocess.run(
        [
            "clang",
            "-Os",
            "-mmacosx-version-min=11.0",
            "-fobjc-arc",
            "-framework",
            "Cocoa",
            str(root / "scripts/macos_manager.m"),
            "-o",
            str(executable),
        ],
        check=True,
        timeout=60,
    )
    subprocess.run(
        ["codesign", "--force", "--sign", "-", str(app)], check=True, timeout=60
    )
