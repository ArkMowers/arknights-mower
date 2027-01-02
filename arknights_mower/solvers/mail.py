from arknights_mower.solvers.daily_solver import DailySolver
from arknights_mower.utils import config
from arknights_mower.utils.log import logger
from arknights_mower.utils.recognize import Scene


class MailSolver(DailySolver):
    def run(self) -> bool:
        self.touched = False
        logger.info("Start: 领取邮件")
        return self.run_daily("领取邮件")

    def transition(self) -> bool:
        if (scene := self.scene()) == Scene.MAIL:
            if self.touched:
                return True
            self.touched = True
            self.tap_element("read_mail")
            if not config.conf.mail_skip_clear_read:
                self.sleep(0.25)
                # 清除已读邮件
                self.tap((1340, 1000))
        elif scene in self.waiting_scene:
            self.waiting_solver()
        else:
            self.scene_graph_navigation(Scene.MAIL)
