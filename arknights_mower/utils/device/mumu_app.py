"""MuMu 的应用、Android 用户与显示屏。"""

import re
from dataclasses import dataclass

from arknights_mower.utils.device.io_budget import budget_sleep
from arknights_mower.utils.device.mumu_popup import is_mumu_launcher
from arknights_mower.utils.device.recovery import DeviceRecoveryError
from arknights_mower.utils.log import logger


def _component(record: str) -> str:
    match = re.fullmatch(r"ActivityRecord\{\S+ u0 (\S+) [^}]+\}", record)
    if not match:
        return ""
    package, _, activity = match[1].partition("/")
    if activity.startswith("."):
        activity = package + activity
    return f"{package}/{activity}"


def can_restore_mumu_game(run, game: str) -> bool:
    """单屏无焦点时，仅允许从已确认的桌面或目标游戏请求恢复前台。"""
    budget_sleep(0)
    activities = run(
        "dumpsys activity activities | grep -E '^[[:space:]]*(m|top)?ResumedActivity[:=]'"
    ).decode("utf-8")
    budget_sleep(0)
    resumed = set()
    for line in activities.splitlines():
        match = re.fullmatch(r"\s*(?:m|top)?ResumedActivity[:=]\s*(.+)", line)
        if not match:
            return False
        resumed.add(_component(match[1]))
    if len(resumed) != 1 or "" in resumed:
        logger.debug("MuMu 未找到唯一的主用户前台活动")
        return False
    active = resumed.pop()
    launcher = (
        is_mumu_launcher(active)
        or active == "com.mumu.launcher/com.mumu.launcher.Launcher"
    )
    if not launcher and active != game:
        logger.debug("MuMu 前台活动不属于已知桌面或目标游戏的启动界面")
        return False

    windows = run(
        "dumpsys window | grep -E "
        "'Display: mDisplayId=|mCurrentFocus=|mTopFocusedDisplayId=|mFocusedApp='"
    ).decode("utf-8")
    budget_sleep(0)
    lines = [line.strip() for line in windows.splitlines()]
    if not (
        len(lines) == 4
        and "mCurrentFocus=null" in lines
        and "mTopFocusedDisplayId=0" in lines
        and any(re.match(r"Display: mDisplayId=0\b", line) for line in lines)
    ):
        logger.debug("MuMu 复查时未确认只有默认屏且窗口焦点仍为空")
        return False
    for line in lines:
        if line.startswith("mFocusedApp="):
            app = line.removeprefix("mFocusedApp=")
            if (launcher and app == "null") or _component(app) == active:
                logger.debug(
                    "MuMu 已确认桌面" if launcher else "MuMu 已确认目标游戏活动"
                )
                return True
    logger.debug("MuMu 窗口信息与前台活动不符")
    return False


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
