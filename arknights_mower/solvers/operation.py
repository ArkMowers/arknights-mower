from collections.abc import Callable
from datetime import datetime
from time import monotonic
from typing import Optional

import cv2

from arknights_mower.models import secret_front
from arknights_mower.solvers.local_operation import (
    DEFAULT_STAGE_DURATION_SECONDS,
    compute_next_threshold_time,
)
from arknights_mower.solvers.record import (
    EVENT_RERUN_PROXY_LOCKED,
    apply_workshop_inventory,
    battle_inventory_active,
    get_inventory_counts,
    get_stage_operation_duration,
    record_operation_batch,
)
from arknights_mower.utils import config
from arknights_mower.utils import typealias as tp
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.datetime import is_game_date
from arknights_mower.utils.device.recovery import DeviceRecoveryError
from arknights_mower.utils.graph import SceneGraphSolver
from arknights_mower.utils.image import cropimg, thres2
from arknights_mower.utils.log import logger
from arknights_mower.utils.maa_stage_inventory import (
    load_inventory_snapshot,
    stage_limit_status,
)
from arknights_mower.utils.operation_drops import read_operation_drops
from arknights_mower.utils.recognize import Scene


class OperationSolver(SceneGraphSolver):
    use_sanity_potion: bool | None = None
    before_single_battle: Callable[[], bool] | None = None
    on_single_battle_settlement: Callable[[], None] | None = None
    on_single_battle_failure: Callable[[str], None] | None = None

    def run(
        self,
        stop_time: datetime | None = None,
        *,
        stage_id: str | None = None,
        next_task_time: datetime | None = None,
        target_total_runs: int | None = None,
        simulated_current_ap: int | None = None,
        ap_cost: int | None = None,
        sanity_threshold: int | None = None,
        stage_duration_seconds: int | None = None,
        inventory_limit_rules=None,
        use_sanity_potion: bool | None = None,
        before_single_battle: Callable[[], bool] | None = None,
        on_single_battle_settlement: Callable[[], None] | None = None,
        on_single_battle_failure: Callable[[str], None] | None = None,
    ):
        self.use_sanity_potion = use_sanity_potion
        self.before_single_battle = before_single_battle
        self.on_single_battle_settlement = on_single_battle_settlement
        self.on_single_battle_failure = on_single_battle_failure
        self.single_battle_started = False
        self.single_battle_confirmed_at = None
        self.single_battle_scene_rechecked = False
        if before_single_battle is not None:
            target_total_runs = 1
        battle_inventory_active.set()
        try:
            logger.info("Start: 代理作战")
            logger.debug("start operation solver")
            self.stage_id = stage_id
            self.inventory_limit_rules = inventory_limit_rules
            self.next_task_time = next_task_time or stop_time
            self.target_total_runs = target_total_runs
            # Seeded once from SKLand before entering operation; after that we only
            # simulate AP locally based on successful runs and do not refetch SKLand.
            self.simulated_current_ap = simulated_current_ap
            self.ap_cost = ap_cost
            self.sanity_threshold = sanity_threshold
            self.sanity_drain = False
            self.annihilation_reward_full = False
            self.annihilation_agency_locked = False
            self.stopped_by_deadline = False
            self.stopped_by_inventory = False
            self.inventory_unconfirmed = False
            self.executed_runs = 0
            self.remaining_runs = (
                None if target_total_runs is None else max(0, int(target_total_runs))
            )
            self.last_batch_duration_seconds = None
            self.estimated_stage_duration_seconds = (
                stage_duration_seconds
                or get_stage_operation_duration(
                    stage_id or "",
                    DEFAULT_STAGE_DURATION_SECONDS,
                )
            )
            logger.debug(
                "operation context | stage_id=%s | next_task_time=%s | target_total_runs=%s | simulated_current_ap=%s | ap_cost=%s | sanity_threshold=%s | estimated_stage_duration_seconds=%s",
                self.stage_id,
                self.next_task_time.strftime("%Y-%m-%d %H:%M:%S")
                if self.next_task_time is not None
                else None,
                self.target_total_runs,
                self.simulated_current_ap,
                self.ap_cost,
                self.sanity_threshold,
                self.estimated_stage_duration_seconds,
            )

            while True:
                if self._inventory_limit_reached():
                    self.stopped_by_inventory = True
                    break
                if self.remaining_runs is not None and self.remaining_runs <= 0:
                    logger.debug(
                        "stop operation loop because remaining_runs reached zero | stage_id=%s | executed_runs=%s",
                        self.stage_id,
                        self.executed_runs,
                    )
                    break
                if (
                    self.ap_cost is not None
                    and self.simulated_current_ap is not None
                    and self.simulated_current_ap < self.ap_cost
                ):
                    self.sanity_drain = True
                    logger.info(
                        "估算剩余理智为 %s，不够再打一次 %s（每次消耗 %s 理智），结束本次刷关",
                        self.simulated_current_ap,
                        self.stage_id,
                        self.ap_cost,
                    )
                    logger.debug(
                        "stop operation loop because simulated ap is below stage cost | stage_id=%s | simulated_current_ap=%s | ap_cost=%s",
                        self.stage_id,
                        self.simulated_current_ap,
                        self.ap_cost,
                    )
                    break
                if self._should_stop_for_deadline():
                    self.stopped_by_deadline = True
                    logger.info(
                        "离下一个任务开始的时间不够再打一次 %s，结束本次刷关",
                        self.stage_id,
                    )
                    logger.debug(
                        "stop operation loop because next task deadline is too close | stage_id=%s | now=%s | next_task_time=%s | estimated_stage_duration_seconds=%s",
                        self.stage_id,
                        datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        self.next_task_time.strftime("%Y-%m-%d %H:%M:%S")
                        if self.next_task_time is not None
                        else None,
                        self.estimated_stage_duration_seconds,
                    )
                    break

                self._prepare_batch_state()
                logger.debug(
                    "operation batch start | stage_id=%s | desired_repeat_times=%s | remaining_runs=%s | simulated_current_ap=%s",
                    self.stage_id,
                    self.desired_repeat_times,
                    self.remaining_runs,
                    self.simulated_current_ap,
                )
                super().run()

                if self.current_batch_success:
                    self.executed_runs += self.current_batch_repeat_count
                    if self.remaining_runs is not None:
                        self.remaining_runs = max(
                            0, self.remaining_runs - self.current_batch_repeat_count
                        )
                    if (
                        self.ap_cost is not None
                        and self.simulated_current_ap is not None
                    ):
                        self.simulated_current_ap = max(
                            0,
                            self.simulated_current_ap
                            - self.current_batch_repeat_count * self.ap_cost,
                        )
                    self.last_batch_duration_seconds = (
                        self.current_batch_duration_seconds
                    )
                    if (
                        self.stage_id
                        and self.current_batch_started_at is not None
                        and self.current_batch_finished_at is not None
                        and self.ap_cost is not None
                    ):
                        record_operation_batch(
                            stage_id=self.stage_id,
                            run_count=self.current_batch_repeat_count,
                            ap_cost=self.ap_cost,
                            started_at=self.current_batch_started_at,
                            finished_at=self.current_batch_finished_at,
                            duration_seconds=self.current_batch_duration_seconds,
                        )
                    if self.remaining_runs is None:
                        logger.info(
                            "%s 本轮完成 %s 次作战",
                            self.stage_id,
                            self.current_batch_repeat_count,
                        )
                    else:
                        logger.info(
                            "%s 本轮完成 %s 次作战，还剩 %s 次",
                            self.stage_id,
                            self.current_batch_repeat_count,
                            self.remaining_runs,
                        )
                    logger.debug(
                        "operation batch success | stage_id=%s | batch_repeat_count=%s | batch_duration_seconds=%.2f | executed_runs=%s | remaining_runs=%s | simulated_current_ap=%s",
                        self.stage_id,
                        self.current_batch_repeat_count,
                        self.current_batch_duration_seconds,
                        self.executed_runs,
                        self.remaining_runs,
                        self.simulated_current_ap,
                    )
                else:
                    logger.debug(
                        "operation batch ended without success | stage_id=%s | sanity_drain=%s | repeat_count=%s",
                        self.stage_id,
                        self.sanity_drain,
                        self.current_batch_repeat_count,
                    )
                    break

                if self.inventory_unconfirmed:
                    break
                if self._inventory_limit_reached():
                    self.stopped_by_inventory = True
                    break
                if self.target_total_runs is None and not is_game_date(
                    getattr(config.conf, "medicine_use_all_date", None)
                ):
                    logger.debug(
                        "stop operation loop because target_total_runs is not limited | stage_id=%s",
                        self.stage_id,
                    )
                    break

            next_threshold_time = None
            if (
                self.simulated_current_ap is not None
                and self.sanity_threshold is not None
            ):
                next_threshold_time = compute_next_threshold_time(
                    self.simulated_current_ap,
                    self.sanity_threshold,
                )

            result = {
                "executed_runs": self.executed_runs,
                "sanity_drain": self.sanity_drain,
                "annihilation_reward_full": self.annihilation_reward_full,
                "annihilation_agency_locked": self.annihilation_agency_locked,
                "next_threshold_time": next_threshold_time,
                "stopped_by_deadline": self.stopped_by_deadline,
                "stopped_by_inventory": self.stopped_by_inventory,
                "inventory_unconfirmed": self.inventory_unconfirmed,
                "last_batch_duration_seconds": self.last_batch_duration_seconds,
                "simulated_current_ap": self.simulated_current_ap,
                "remaining_runs": self.remaining_runs,
            }
            logger.debug(
                "operation finished | stage_id=%s | result=%s", self.stage_id, result
            )
            return result
        finally:
            battle_inventory_active.clear()

    def _inventory_limit_reached(self):
        rules = self.inventory_limit_rules
        if rules is None:
            if not config.conf.maa_stage_inventory_enable:
                return False
            rules = config.conf.maa_stage_limit_rules
        if not self.stage_id:
            return False
        inventory, _ = load_inventory_snapshot()
        return stage_limit_status(self.stage_id, rules, inventory)[1]

    def _record_batch_drops(self):
        if self.current_batch_inventory_recorded:
            return
        try:
            previous = None
            confirmed = None
            for attempt in range(3):
                if attempt:
                    self.sleep(0.5)
                observed = (
                    read_operation_drops(self.recog.img, self.stage_id)
                    if self.scene() == Scene.OPERATOR_FINISH
                    else None
                )
                if observed and observed == previous:
                    confirmed = observed
                    break
                previous = observed
            if confirmed is None:
                self.inventory_unconfirmed = True
                logger.warning(
                    "作战掉落未能稳定识别，未修改库存，结束本次刷关，请读取仓库校准",
                    extra={"archive_screenshots": True},
                )
                return
            unknown = confirmed.keys() - get_inventory_counts(list(confirmed)).keys()
            apply_workshop_inventory(confirmed)
            self.current_batch_inventory_recorded = True
            logger.debug("本地作战确认掉落：%s", confirmed)
            logger.info(
                "本次Mower刷理智掉落结果已计入库存：%s",
                "、".join(f"{name}×{count}" for name, count in confirmed.items()),
                extra={
                    "log_event": {
                        "type": "operation-drops",
                        "items": [
                            {"name": name, "count": count}
                            for name, count in confirmed.items()
                        ],
                    }
                },
            )
            if unknown:
                logger.warning(
                    "掉落材料缺少库存基线，未估算总库存，请读取仓库: %s",
                    "、".join(sorted(unknown)),
                )
        except (MowerExit, DeviceRecoveryError):
            raise
        except Exception:
            self.inventory_unconfirmed = True
            logger.exception("本地作战掉落入库失败，结束本次刷关，请检查库存")

    def _prepare_batch_state(self):
        self.auto_repeat = True
        self.repeat_button_attempts = 0
        self.current_batch_success = False
        self.current_batch_inventory_recorded = False
        self.current_batch_repeat_count = 1
        self.current_batch_started_at = None
        self.current_batch_finished_at = None
        self.current_batch_duration_seconds = 0.0
        affordable_repeat_times = None
        if (
            self.ap_cost is not None
            and self.ap_cost > 0
            and self.simulated_current_ap is not None
        ):
            affordable_repeat_times = max(
                1, min(6, self.simulated_current_ap // self.ap_cost)
            )
        if self.remaining_runs is None:
            self.desired_repeat_times = max(
                1, min(6, int(getattr(config.conf, "operation_repeat_times", 6) or 6))
            )
        else:
            self.desired_repeat_times = max(
                1,
                min(
                    6,
                    int(getattr(config.conf, "operation_repeat_times", 6) or 6),
                    int(self.remaining_runs or 1),
                ),
            )
        if affordable_repeat_times is not None:
            self.desired_repeat_times = max(
                1,
                min(self.desired_repeat_times, affordable_repeat_times),
            )
        logger.info(
            "prepared operation batch state | stage_id=%s | desired_repeat_times=%s | affordable_repeat_times=%s | remaining_runs=%s | simulated_current_ap=%s",
            self.stage_id,
            self.desired_repeat_times,
            affordable_repeat_times,
            self.remaining_runs,
            self.simulated_current_ap,
        )

    def _should_stop_for_deadline(self) -> bool:
        if self.next_task_time is None:
            return False
        return (
            datetime.now().timestamp() + self.estimated_stage_duration_seconds
            > self.next_task_time.timestamp()
        )

    def _mark_battle_started(self):
        if self.current_batch_started_at is None:
            self.current_batch_started_at = datetime.now()

    def _finish_batch(self, success: bool):
        self.current_batch_success = success
        self.current_batch_finished_at = datetime.now()
        if self.current_batch_started_at is None:
            self.current_batch_started_at = self.current_batch_finished_at
        self.current_batch_duration_seconds = max(
            0.0,
            (
                self.current_batch_finished_at - self.current_batch_started_at
            ).total_seconds(),
        )

    def number(self, scope: tp.Scope, height: Optional[int] = None):
        img = cropimg(self.recog.gray, scope)
        if height:
            scale = 25 / height
            img = cv2.resize(img, None, None, scale, scale)
        img = thres2(img, 127)
        contours, _ = cv2.findContours(img, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        rect = [cv2.boundingRect(c) for c in contours]
        rect.sort(key=lambda c: c[0])

        value = 0
        for x, y, w, h in rect:
            if w < 5 or h < 5:
                continue
            digit = cropimg(img, ((x, y), (x + w, y + h)))
            digit = cv2.copyMakeBorder(
                digit, 10, 10, 10, 10, cv2.BORDER_CONSTANT, None, (0,)
            )
            score = []
            for i in range(10):
                im = secret_front[i]
                result = cv2.matchTemplate(digit, im, cv2.TM_SQDIFF_NORMED)
                min_val, _, _, _ = cv2.minMaxLoc(result)
                score.append(min_val)
            value = value * 10 + score.index(min(score))
        return value

    def repeat_slot_scope(self, repeat_times: int) -> tp.Scope:
        y = 291 + (6 - repeat_times) * 93
        return (1445, y), (1555, y + 90)

    def best_repeat_option(
        self, desired_repeat_times: Optional[int] = None
    ) -> tuple[int, tp.Scope]:
        desired = (
            self.desired_repeat_times
            if desired_repeat_times is None
            else desired_repeat_times
        )
        desired = max(1, min(6, int(desired)))
        for repeat_times in range(desired, 0, -1):
            scope = self.repeat_slot_scope(repeat_times)
            if repeat_times > 1 and self.find("operation/+", scope=scope):
                continue
            img = cropimg(self.recog.gray, scope)
            img = thres2(img, 200)
            if repeat_times > 1 and cv2.countNonZero(img) < 60:
                continue
            return repeat_times, scope
        return 1, self.repeat_slot_scope(1)

    def transition(self):
        if (scene := self.scene()) == Scene.OPERATOR_BEFORE:
            if self.before_single_battle is not None and self.find("ope_agency_lock"):
                if self.on_single_battle_failure and not self.single_battle_started:
                    self.on_single_battle_failure(EVENT_RERUN_PROXY_LOCKED)
                return True
            if self.recog.gray[907][1600] < 127:
                self.tap((1776, 908))
                return
            if self.auto_repeat:
                if self.repeat_button_attempts == 0:
                    self.repeat_button_attempts += 1
                    self.tap((1501, 891), interval=0.5)
                    return
                if self.find("operation/x3") or self.find("operation/x4"):
                    repeat_times, scope = self.best_repeat_option(
                        self.desired_repeat_times
                    )
                    self.current_batch_repeat_count = repeat_times
                    logger.info(
                        "选择连战次数：目标 %s，实际 %s",
                        self.desired_repeat_times,
                        repeat_times,
                    )
                    self.tap(self.get_pos(scope), interval=0.5)
                    self.auto_repeat = False
                    self.repeat_button_attempts = 0
                    return
                repeat = self.number(((1515, 870), (1545, 910)), 28)
                logger.debug(
                    "operation repeat_status: repeat=%s auto_repeat=%s attempts=%s",
                    repeat,
                    self.auto_repeat,
                    self.repeat_button_attempts,
                )
                if repeat > 1:
                    self.current_batch_repeat_count = repeat
                    logger.info(
                        "选择连战次数：目标 %s，实际 %s",
                        self.desired_repeat_times,
                        repeat,
                    )
                    logger.debug(
                        "choose operation repeat by legacy detector | desired=%s | actual=%s",
                        self.desired_repeat_times,
                        repeat,
                    )
                    # self.tap((1500, 910), interval=0.5) # 疑似多余点击
                    self.tap((1500, 801), interval=0.5)
                    self.auto_repeat = False
                    self.repeat_button_attempts = 0
                    return
                self.current_batch_repeat_count = 1
                logger.info(
                    "没有找到连战次数选项，本轮只打 1 次（目标 %s 次）",
                    self.desired_repeat_times,
                )
                logger.debug(
                    "fallback to single run because repeat selector is unavailable | desired=%s",
                    self.desired_repeat_times,
                )
                self.auto_repeat = False
                self.repeat_button_attempts = 0
            if self.before_single_battle is not None:
                if self.single_battle_started:
                    return True
                if self.number(((1515, 870), (1545, 910)), 28) != 1:
                    logger.warning("无法确认单次代理，结束 %s 的准备", self.stage_id)
                    if self.on_single_battle_failure:
                        self.on_single_battle_failure("未能确认代理次数为一次")
                    return True
                self.current_batch_repeat_count = 1
            self._mark_battle_started()
            self.tap_element("ope_start", interval=2)
        elif scene == Scene.OPERATOR_SELECT:
            if self.before_single_battle is not None:
                if self.single_battle_started:
                    if monotonic() - self.single_battle_confirmed_at >= 15:
                        logger.warning("%s 确认开战后仍停在编队界面", self.stage_id)
                        return True
                    self.sleep(0.5)
                    return
                if not self.before_single_battle():
                    return True
                self.single_battle_started = True
                self.single_battle_confirmed_at = monotonic()
            self.tap((1655, 781))
        elif scene == Scene.OPERATOR_FINISH:
            if self.current_batch_started_at is None:
                # A settlement left open before this run has no owned receipt.
                logger.warning("跳过未由本批次启动的作战结算，不重复入库")
                self.tap((310, 330))
                return
            if (
                self.on_single_battle_settlement is not None
                and self.single_battle_started
            ):
                self.on_single_battle_settlement()
            self._record_batch_drops()
            self._finish_batch(True)
            logger.debug(
                "operation scene finish | stage_id=%s | repeat_count=%s",
                self.stage_id,
                self.current_batch_repeat_count,
            )
            self.tap((310, 330))
            return True
        elif scene == Scene.OPERATOR_FAILED:
            if self.on_single_battle_failure and self.single_battle_started:
                self.on_single_battle_failure("代理作战失败")
            self._finish_batch(False)
            logger.warning("%s 代理作战失败", self.stage_id)
            logger.debug(
                "operation scene failed | stage_id=%s | repeat_count=%s",
                self.stage_id,
                self.current_batch_repeat_count,
            )
            self.tap((310, 330))
            return True
        elif scene == Scene.OPERATOR_ONGOING:
            if self.find("ope_agency_fail"):
                self.tap((121, 79))
            else:
                self.sleep(10)
        elif scene == Scene.OPERATOR_GIVEUP:
            self._finish_batch(False)
            logger.warning("%s 放弃行动", self.stage_id)
            logger.debug(
                "operation scene giveup | stage_id=%s | repeat_count=%s",
                self.stage_id,
                self.current_batch_repeat_count,
            )
            confirmed = self.tap_element("double_confirm/main", x_rate=1)
            if (
                confirmed
                and self.on_single_battle_failure
                and self.single_battle_started
            ):
                self.on_single_battle_failure("代理作战已放弃行动")
            return True
        elif scene == Scene.OPERATOR_RECOVER_POTION:
            if self.use_sanity_potion is True or (
                self.use_sanity_potion is None
                and is_game_date(getattr(config.conf, "medicine_use_all_date", None))
            ):
                logger.info("使用理智药")
                self.tap((1635, 865))
                return
            use_medicine = (
                self.use_sanity_potion is None and config.conf.medicine_expire_days > 0
            )
            if use_medicine:
                img = cropimg(self.recog.img, ((1015, 515), (1170, 560)))
                img = cv2.cvtColor(img, cv2.COLOR_RGB2HSV)
                img = cv2.inRange(img, (170, 0, 0), (174, 255, 255))
                use_medicine = cv2.countNonZero(img) > 3000
            if use_medicine:
                logger.info("使用即将过期的理智药")
                self.tap((1635, 865))
                return
            self.sanity_drain = True
            self._finish_batch(False)
            logger.info("理智不足，不使用理智药，结束本次刷关")
            logger.debug(
                "stop operation because sanity potion is not allowed | stage_id=%s",
                self.stage_id,
            )
            return True
        elif scene == Scene.OPERATOR_RECOVER_ORIGINITE:
            self.sanity_drain = True
            self._finish_batch(False)
            logger.info("理智不足，不使用源石恢复理智，结束本次刷关")
            logger.debug(
                "stop operation because originite recovery dialog appeared | stage_id=%s",
                self.stage_id,
            )
            return True
        elif scene == Scene.OPERATOR_ELIMINATE:
            logger.debug(
                "entered OPERATOR_ELIMINATE | stage_id=%s | repeat_count=%s",
                self.stage_id,
                self.current_batch_repeat_count,
            )
            if self.find("ope_agency_lock"):
                # 与本周已满相同，只结束剿灭这一关；调度负责提示用户和发邮件。
                self.annihilation_agency_locked = True
                self._finish_batch(False)
                return True
            # 模板按四位数字整体评分，只差一位时仍可能命中；读出 1800 才算本周已满。
            if scope := self.find("1800"):
                reward = self.number(scope, 43)
                if reward == 1800:
                    logger.info("本周剿灭已完成")
                    # 只结束剿灭这一关；理智没有消耗，调度继续后面的关卡。
                    self.annihilation_reward_full = True
                    self._finish_batch(False)
                    return True
                logger.debug(
                    "annihilation weekly reward reading | stage_id=%s | reward=%s",
                    self.stage_id,
                    reward,
                )
            if pos := self.find("ope_elimi_agency"):
                logger.debug("found ope_elimi_agency button | pos=%s", pos)
                self.tap(pos, interval=0.5)
                return
            logger.debug("ope_elimi_agency button not found, fallback to ope_start")
            self._mark_battle_started()
            self.tap_element("ope_start", interval=2)
        elif scene == Scene.OPERATOR_ELIMINATE_AGENCY:
            logger.debug(
                "entered OPERATOR_ELIMINATE_AGENCY | stage_id=%s | tap confirm",
                self.stage_id,
            )
            self._mark_battle_started()
            self.tap_element("ope_elimi_agency_confirm", interval=2)
        elif scene in self.waiting_scene:
            self.waiting_solver()
        elif (
            self.before_single_battle is not None
            and self.single_battle_started
            and not self.single_battle_scene_rechecked
        ):
            # 作战画面可能误匹配基建待办事项。每次单关作战只复核一次，不点击。
            self.single_battle_scene_rechecked = True
            return
        else:
            self._finish_batch(False)
            logger.warning("代理作战时遇到无法处理的界面")
            logger.debug(
                "stop operation because scene is unexpected | stage_id=%s | scene=%s",
                self.stage_id,
                scene,
            )
            return True
