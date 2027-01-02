from arknights_mower.solvers.daily_solver import DailySolver
from arknights_mower.utils.activity_observations import (
    activity_observation,
    finish_running_observations,
)
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.log import logger
from arknights_mower.utils.recognize import Scene


def observe_mission(scheduler, run):
    """手动领奖和作战后的领奖共用同一检查结果。"""
    with activity_observation(
        scheduler, "mission", "mower", stopped_exceptions=(MowerExit,)
    ):
        if run() is False:
            finish_running_observations(
                scheduler, "mower", key="mission", outcome="incomplete"
            )


class MissionSolver(DailySolver):
    """每日与每周任务"""

    def run(self) -> bool:
        self.daily = False
        logger.info("Start: 任务")
        return self.run_daily("领取任务奖励")

    def transition(self) -> bool:
        if (scene := self.scene()) == Scene.MISSION_DAILY:
            if self.daily:
                self.tap_element("mission_weekly")
                return
            if pos := self.find("mission_collect"):
                logger.info("任务：一键收取任务")
                self.tap(pos)
                return
            self.sleep(1)
            if pos := self.find("mission_collect"):
                logger.info("任务：一键收取任务")
                self.tap(pos)
                return
            self.daily = True
            return

        if scene == Scene.MISSION_TRAINEE:
            if self.daily:
                self.tap_element("mission_weekly")
            else:
                self.tap_element("mission_daily")
            return

        if scene == Scene.MISSION_WEEKLY:
            if not self.daily:
                self.tap_element("mission_daily")
                return
            if pos := self.find("mission_collect"):
                logger.info("任务：一键收取任务")
                self.tap(pos)
                return
            self.sleep(1)
            if pos := self.find("mission_collect"):
                logger.info("任务：一键收取任务")
                self.tap(pos)
                return
            return True

        if scene in self.waiting_scene:
            self.waiting_solver()
            return

        self.scene_graph_navigation(Scene.MISSION_DAILY)
