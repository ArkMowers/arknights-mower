"""MuMu 应用分身的 Android 用户与显示屏。"""

import re
from dataclasses import dataclass

from arknights_mower.utils.device.recovery import DeviceRecoveryError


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
