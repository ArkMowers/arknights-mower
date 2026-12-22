"""MuMu 的应用、Android 用户与显示屏。"""

import re
from dataclasses import dataclass

from arknights_mower.utils.device.mumu_popup import is_mumu_launcher
from arknights_mower.utils.device.recovery import DeviceRecoveryError


def _launcher_component(record: str) -> str:
    match = re.fullmatch(r"ActivityRecord\{\S+ u0 (\S+) [^}]+\}", record)
    if not match:
        return ""
    component = match[1]
    if is_mumu_launcher(component):
        return "app.lawnchair/.LawnchairLauncher"
    if component in {
        "com.mumu.launcher/.Launcher",
        "com.mumu.launcher/com.mumu.launcher.Launcher",
    }:
        return "com.mumu.launcher/.Launcher"
    return ""


def unfocused_mumu_launcher(run) -> str:
    """只有唯一的默认显示屏仍无焦点且桌面正在运行时，才返回桌面组件。"""
    activities = run(
        "dumpsys activity activities | grep -E '^[[:space:]]*(m|top)?ResumedActivity[:=]'"
    ).decode("utf-8")
    resumed = set()
    for line in activities.splitlines():
        match = re.fullmatch(r"\s*(?:m|top)?ResumedActivity[:=]\s*(.+)", line)
        if not match:
            return ""
        resumed.add(_launcher_component(match[1]))
    if len(resumed) != 1 or "" in resumed:
        return ""
    launcher = resumed.pop()

    windows = run(
        "dumpsys window | grep -E "
        "'Display: mDisplayId=|mCurrentFocus=|mTopFocusedDisplayId=|mFocusedApp='"
    ).decode("utf-8")
    lines = [line.strip() for line in windows.splitlines()]
    if not (
        len(lines) == 4
        and "mCurrentFocus=null" in lines
        and "mTopFocusedDisplayId=0" in lines
        and any(re.match(r"Display: mDisplayId=0\b", line) for line in lines)
    ):
        return ""
    for line in lines:
        if line.startswith("mFocusedApp="):
            app = line.removeprefix("mFocusedApp=")
            if app == "null" or _launcher_component(app) == launcher:
                return launcher
    return ""


def android_user(index: int) -> int:
    """MuMu 主应用属于用户 0，首个分身从用户 10 开始。"""
    return index + 9 if index else 0


@dataclass(frozen=True)
class MuMuApp:
    package: str
    index: int

    @classmethod
    def selected(cls, profile):
        index = getattr(profile, "mumu_app_index", None)
        return cls(profile.game_package, index) if index is not None else None

    @property
    def user(self):
        return android_user(self.index)

    def focus(self, run) -> str:
        # 其他分身置顶时，本屏的 mCurrentFocus 为空，mFocusedApp 仍能标识用户和应用。
        output = run("dumpsys window | grep -E 'Display: mDisplayId=|mFocusedApp='")
        display = None
        for line in output.decode("utf-8").splitlines():
            if screen := re.match(r"\s*Display: mDisplayId=(\d+)\b", line):
                display = int(screen[1])
            elif app := re.match(
                r"\s*mFocusedApp=ActivityRecord\{\S+ u(\d+) (\S+)", line
            ):
                if int(app[1]) == self.user and app[2].startswith(self.package + "/"):
                    if not display:
                        raise DeviceRecoveryError(
                            "未找到独立游戏显示屏，请开启 MuMu 后台保活并重启实例。"
                        )
                    return app[2]
        return ""

    def launch(self, run, activity):
        installed = run(f"pm list packages --user {self.user} {self.package}")
        if f"package:{self.package}".encode() not in installed.splitlines():
            raise DeviceRecoveryError(f"MuMu 应用编号 {self.index} 下未找到所选游戏。")
        if self.user:
            result = run(f"am start-user {self.user}")
            if b"Success" not in result:
                raise DeviceRecoveryError(
                    f"无法启动 MuMu 分身 {self.index} 的 Android 用户。"
                )
        result = run(f"am start --user {self.user} -n {self.package}/{activity}")
        if b"Error" in result or b"Exception" in result:
            raise DeviceRecoveryError(f"无法启动 MuMu 应用编号 {self.index}。")

    def stop(self, run):
        run(f"am force-stop --user {self.user} {self.package}")
