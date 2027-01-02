import cv2

from arknights_mower.solvers.clue_gift import clue_card_number
from arknights_mower.solvers.shop import CreditShop, CreditShopIncomplete
from arknights_mower.utils import config
from arknights_mower.utils.recognize import Scene
from arknights_mower.utils.scheduler_task import TaskTypes

CLUE_RECEIPT_SCENES = frozenset(
    (
        Scene.INFRA_CONFIDENTIAL,
        Scene.CLUE_DAILY,
        Scene.CLUE_RECEIVE,
        Scene.CLUE_PLACE,
        Scene.CLUE_GIVE_AWAY,
        Scene.CLUE_SUMMARY,
        Scene.CLUE_MESSAGE_BOARD,
        Scene.CLUE_ACCESS_RECORD,
    )
)


class ClueFlowMixin:
    """处理好友线索领取、访问记录和信用商店的任务续办。"""

    def _run_clue_flow(self):
        task = getattr(self, "task", None)
        if getattr(task, "credit_shop_continuation", None) is not None:
            result = self._continue_clue_shop(task)
        else:
            try:
                result = self.clue_new()
            except CreditShopIncomplete:
                self.last_clue = self._scheduler_now()
                raise
            if result is False:
                self._retain_clue_access_record_failure(task)
            else:
                self.last_clue = self._scheduler_now()
        if result is False:
            return False
        self.skip(["collect_notification"])

    def _clue_receipt_observation(self):
        revision = getattr(self.op_data, "room_observations", {}).get("meeting", 0)
        scene = getattr(self.recog, "scene", None)
        frame = getattr(self.recog, "_img", None)
        if frame is None or scene not in CLUE_RECEIPT_SCENES:
            scene = None
        card = None
        if scene == Scene.CLUE_RECEIVE:
            try:
                card = clue_card_number(frame[122:338, 1305:1467])
            except (OSError, cv2.error):
                # 原异常可能正是模板无法读取，保留失败任务时只记未知编号。
                pass
        return {"room": revision, "scene": scene, "card": card}

    @staticmethod
    def _resume_clue_receipt(task, current):
        previous = task.execution_failure["snapshot"]
        if (
            current["room"] > previous["room"]
            or current["scene"] not in (None, previous["scene"])
            or current["card"] not in (None, previous["card"])
        ):
            del task.execution_failure
            del task.clue_receipt_pending
            task.execution_retained = True

    def _retain_clue_receipt_failure(self, task, error):
        task.clue_receipt_pending = True
        self._retain_failed_task(
            task, str(error), ("meeting",), dependency=True, log_group="clue"
        )

    def _retain_clue_access_record_failure(self, task):
        if task is not None and task.type in (TaskTypes.CLUE, TaskTypes.CLUE_PARTY):
            task.__dict__.pop("credit_shop_pending", None)
            task.clue_access_record_pending = True
            self._retain_failed_task(
                task,
                "访问记录关闭未确认",
                ("meeting",),
                dependency=True,
                log_group="clue",
            )

    def _continue_clue_shop(self, task):
        result = self._run_clue_shop(resume=task.credit_shop_continuation)
        if result is False:
            self._retain_clue_access_record_failure(task)
        else:
            task.__dict__.pop("credit_shop_pending", None)
            task.__dict__.pop("credit_shop_continuation", None)
        return result

    def _resume_queued_clue_shop(self):
        task = next(
            (
                task
                for task in getattr(self, "tasks", ())
                if task.type in (TaskTypes.CLUE, TaskTypes.CLUE_PARTY)
                and getattr(task, "credit_shop_continuation", None) is not None
            ),
            None,
        )
        if task is None:
            return False
        if task.time > self._scheduler_now():
            return True
        if pending := getattr(task, "credit_shop_pending", None):
            if self.scene() not in (
                Scene.SHOP_CREDIT,
                Scene.SHOP_CREDIT_CONFIRM,
                Scene.MATERIEL,
            ):
                self.scene_graph_navigation(Scene.SHOP_CREDIT)
            if not CreditShop.can_resume(
                self.recog,
                pending,
                periodic_continuation=(
                    task.credit_shop_continuation if self.task is None else None
                ),
            ):
                return True
            task.__dict__.pop("execution_failure", None)
        elif getattr(task, "execution_failure", None):
            return True
        try:
            result = self._continue_clue_shop(task)
        except CreditShopIncomplete as error:
            self._retain_credit_shop_failure(task, error)
        else:
            if result is not False:
                self.tasks[:] = [queued for queued in self.tasks if queued is not task]
        return True

    def _run_clue_shop(self, *, settlement_checked=None, resume=None):
        on_demand = (
            resume["on_demand"] if resume is not None else self._clue_credit_enabled()
        )
        if on_demand:
            kwargs = {"settlement_checked": settlement_checked}
            if resume is None:
                kwargs["resume_queued"] = self._resume_queued_clue_shop
            else:
                kwargs["resume"] = resume
            return self._run_on_demand_clue_shop(**kwargs)
        conf = config.conf
        if getattr(
            conf,
            "should_run_mower_mall",
            getattr(conf, "maa_mall_enable", True)
            and getattr(conf, "maa_mall_mode", "maa") == "mower",
        ):
            if resume is None and self._resume_queued_clue_shop():
                return
            shop_solver = CreditShop(self.device, self.recog)
            try:
                if resume is None:
                    shop_solver.run()
                else:
                    shop_solver.run(resume=resume.get("reward"))
            except CreditShopIncomplete as e:
                e.continuation = {"on_demand": False, "reward": e.pending_reward}
                raise
            self.scene_graph_navigation(Scene.INFRA_MAIN)
