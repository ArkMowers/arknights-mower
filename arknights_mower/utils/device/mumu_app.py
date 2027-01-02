"""MuMu 的应用、Android 用户与显示屏。"""

import re
from dataclasses import dataclass

from arknights_mower.utils.device.adb_client.focus import (
    FocusDiagnostics,
    FocusQuery,
    focus_excerpt,
)
from arknights_mower.utils.device.io_budget import budget_sleep
from arknights_mower.utils.device.mumu_popup import is_mumu_launcher
from arknights_mower.utils.device.recovery import DeviceRecoveryError
from arknights_mower.utils.log import logger


def _component(record: str) -> str:
    match = re.fullmatch(r"ActivityRecord\{\S+ u0 (\S+) [^}]+\}", record)
    return _expand_component(match[1]) if match else ""


def _expand_component(component: str) -> str:
    package, _, activity = component.partition("/")
    if activity.startswith("."):
        activity = package + activity
    return f"{package}/{activity}"


def mumu_game_has_input_focus(
    run, game: str, diagnostics: FocusDiagnostics | None = None
) -> bool:
    """仅在默认屏的应用和窗口都能确认游戏时跳过完整窗口树查询。"""
    output = run(FocusQuery.INPUT)
    budget_sleep(0)
    diagnostics = diagnostics or FocusDiagnostics()
    try:
        text = diagnostics.decode(FocusQuery.INPUT, output)
    except UnicodeDecodeError:
        return False
    lines = [line.strip() for line in text.splitlines()]
    if (
        len(lines) != 6
        or not lines[0].startswith("FocusedDisplayId: ")
        or lines[1] != "FocusedApplications:"
        or lines[3] != "FocusedWindows:"
        or lines[5] != "FocusRequests:"
    ):
        diagnostics.record(FocusQuery.INPUT, "输入焦点字段缺失或数量异常", output)
        return False
    app = re.fullmatch(
        r"displayId=(\d+), name='ActivityRecord\{\w+ u(\d+) (\S+) t\d+\}', dispatchingTimeout=\d+ms",
        lines[2],
    )
    window = re.fullmatch(r"displayId=(\d+), name='[0-9a-fA-F]+ (.+)'", lines[4])
    display = lines[0].removeprefix("FocusedDisplayId: ")
    if not app or not window:
        diagnostics.record(FocusQuery.INPUT, "无法解析焦点应用或窗口", output)
        return False
    if display != app[1] or display != window[1]:
        reason = "焦点显示屏不一致"
    elif app[3] != window[2]:
        reason = "焦点应用与窗口不一致"
    elif app[3] == game and app[2] != "0":
        reason = "游戏焦点不属于主用户"
    else:
        reason = None
    diagnostics.record(FocusQuery.INPUT, reason, output)
    return reason is None and display == "0" and app[3] == game


def read_mumu_window(run, diagnostics: FocusDiagnostics | None = None) -> str:
    diagnostics = diagnostics or FocusDiagnostics()
    output = diagnostics.decode(FocusQuery.RESTORE, run(FocusQuery.RESTORE))
    budget_sleep(0)
    return output


def _launcher(component: str) -> bool:
    return (
        is_mumu_launcher(component)
        or component == "com.mumu.launcher/com.mumu.launcher.Launcher"
    )


def mumu_restore_candidate(output: str, game: str) -> tuple[str, str] | None:
    """返回主用户的焦点应用和全屏窗口。空值表示缺少该项，冲突时拒绝恢复。"""
    fields = {}
    for line in output.splitlines():
        key, sep, value = line.strip().partition("=")
        if not sep or key in fields:
            return None
        fields[key] = value
    opaque = fields.pop("mTopFullscreenOpaqueWindowState", "null")
    dimming = fields.pop("mTopFullscreenOpaqueOrDimmingWindowState", "null")
    if (
        len(fields) != 4
        or fields.get("mCurrentFocus") != "null"
        or fields.get("mTopFocusedDisplayId") != "0"
        or not re.match(r"0(?:\s|$)", fields.get("Display: mDisplayId", ""))
    ):
        return None
    app = fields.get("mFocusedApp", "")
    focused = _component(app)
    if app != "null" and focused != game and not _launcher(focused):
        return None

    # 全屏窗口上方若有使背景变暗的弹窗，两条记录会指向不同的窗口。
    if opaque != dimming:
        return None
    if opaque == "null":
        return focused, ""
    match = re.fullmatch(r"Window\{\S+ u0 (\S+)\}", opaque)
    if not match:
        return None
    fullscreen = _expand_component(match[1])
    if focused and focused != fullscreen:
        return None
    if fullscreen != game and not _launcher(fullscreen):
        return None
    return focused, fullscreen


def can_restore_mumu_game(
    run, game: str, *, candidate: tuple[str, str] | None = None
) -> bool:
    """在查进程前后分别核对前台活动和窗口，最后一次读取窗口。"""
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
    launcher = _launcher(active)
    if not launcher and active != game:
        logger.debug("MuMu 前台活动不属于已知桌面或目标游戏的启动界面")
        return False

    if candidate is None:
        window = read_mumu_window(run)
        candidate = mumu_restore_candidate(window, game)
        if candidate is None:
            logger.debug(
                "ADB 焦点异常（RESTORE）：启动前无法确认单屏无焦点窗口所属的应用，响应=%s",
                focus_excerpt(window),
            )
            return False
    focused, fullscreen = candidate
    if active == (focused or fullscreen) or (
        launcher and not focused and not fullscreen
    ):
        logger.debug("MuMu 已确认桌面" if launcher else "MuMu 已确认目标游戏活动")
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

    def focus(self, run, diagnostics: FocusDiagnostics | None = None) -> str:
        # 其他分身置顶时，本屏的 mCurrentFocus 为空，mFocusedApp 仍能标识用户和应用。
        diagnostics = diagnostics or FocusDiagnostics()
        output = diagnostics.decode(FocusQuery.APP, run(FocusQuery.APP))
        display = None
        component = ""
        reason = "缺少显示屏或焦点应用字段"
        for line in output.splitlines():
            line = line.strip()
            if screen := re.match(r"Display: mDisplayId=(\d+)\b", line):
                display = int(screen[1])
            if not line.startswith("mFocusedApp="):
                continue
            # 每个显示屏仅使用一次。找到目标后仍需排除后续冲突记录。
            screen_id, display = display, None
            reason = None
            if screen_id is not None and line == "mFocusedApp=null":
                continue
            app = re.fullmatch(
                r"mFocusedApp=ActivityRecord\{\S+ u(\d+) ([^\s}]+)(?: [^}]*)?\}", line
            )
            if screen_id is None or not app:
                diagnostics.record(FocusQuery.APP, "焦点应用与显示屏无法配对", output)
                raise DeviceRecoveryError("无法确认 MuMu 焦点应用所属的显示屏。")
            if int(app[1]) != self.user or not app[2].startswith(self.package + "/"):
                continue
            if not screen_id or component:
                diagnostics.record(FocusQuery.APP, "游戏没有唯一的独立显示屏", output)
                raise DeviceRecoveryError(
                    "未找到唯一的独立游戏显示屏，请开启 MuMu 后台保活并重启实例。"
                )
            component = app[2]
        diagnostics.record(FocusQuery.APP, reason, output)
        return component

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
