"""日常任务的场景循环和嵌套导航共用一次执行预算。"""

from time import monotonic

from arknights_mower.utils.csleep import check_cancelled
from arknights_mower.utils.graph import SceneGraphSolver
from arknights_mower.utils.log import logger
from arknights_mower.utils.scene_recovery import (
    SceneRecoveryExhausted,
    scene_restart_scope,
)
from arknights_mower.utils.solver import ObservationTimeout


class DailySolver(SceneGraphSolver):
    def run_daily(self, name: str) -> bool:
        # 单项执行不超过手动日常的五分钟准入余量。自动日常另有九分钟准入检查。
        try:
            with self.observation_deadline(monotonic() + 300), scene_restart_scope():
                check_cancelled()
                self._observation_remaining()
                return bool(super().run())
        except (ObservationTimeout, SceneRecoveryExhausted) as exc:
            # 点击后可能在等待刷新前耗尽预算，后续任务必须重新读屏。
            self.recog.update()
            if isinstance(exc, ObservationTimeout):
                logger.warning("本次“%s”已超时，跳过这项任务的剩余操作", name)
            else:
                logger.warning(
                    "已尝试重新进入游戏 1 次，仍无法继续。本次“%s”已结束", name
                )
            return False

    def scene(self) -> int:
        # 导航可能连续识别同一页面且没有输入或等待。
        check_cancelled()
        self._observation_remaining()
        return super().scene()
