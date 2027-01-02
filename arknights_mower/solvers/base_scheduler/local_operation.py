from datetime import datetime, timedelta

from arknights_mower.solvers.local_operation import (
    FOLLOWUP_TASK_META,
    get_required_runs_total,
    get_stage_drain_runs_total,
)
from arknights_mower.solvers.local_operation_execution import run_local_operation
from arknights_mower.solvers.navigation import NavigationSolver
from arknights_mower.solvers.operation import OperationSolver
from arknights_mower.solvers.record import save_current_state
from arknights_mower.utils.activity_observations import (
    observe_activity,
    observed_activity,
)
from arknights_mower.utils.crash_recovery import is_memory_error
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.datetime import get_server_time
from arknights_mower.utils.email import send_message
from arknights_mower.utils.log import logger
from arknights_mower.utils.scheduler_task import SchedulerTask


class LocalOperationMixin:
    """按关卡计划执行本地作战，安排后续任务并处理代理限制。"""

    def clear_local_operation_followups(self):
        existing_count = sum(
            1 for task in self.tasks if task.meta_data == FOLLOWUP_TASK_META
        )
        self.tasks = [
            task for task in self.tasks if task.meta_data != FOLLOWUP_TASK_META
        ]
        self.local_operation_followup_time = None
        if existing_count:
            logger.debug(
                "clear local operation follow-up tasks | count=%s",
                existing_count,
                extra={"log_group": "local-operation"},
            )

    def upsert_local_operation_followup(self, run_at: datetime | None):
        self.clear_local_operation_followups()
        if run_at is None:
            logger.debug(
                "skip local operation follow-up insert because run_at is empty",
                extra={"log_group": "local-operation"},
            )
            return
        self.tasks.append(SchedulerTask(time=run_at, meta_data=FOLLOWUP_TASK_META))
        self.tasks.sort(
            key=lambda task: (bool(getattr(task, "execution_failure", None)), task.time)
        )
        self.local_operation_followup_time = run_at
        logger.debug(
            "schedule local operation follow-up task | run_at=%s",
            run_at.strftime("%Y-%m-%d %H:%M:%S"),
            extra={"log_group": "local-operation"},
        )

    def get_local_operation_stage_target(
        self,
        stage: str,
        simulated_current_ap: int | None,
        threshold_control_failed: bool,
        threshold: int,
        maa_gap: float,
    ):
        ap_cost = self.mower_stage_ap_cost(stage)
        projection = None
        if threshold_control_failed:
            target_total_runs = get_stage_drain_runs_total(
                simulated_current_ap,
                ap_cost,
            )
        else:
            target_total_runs, projection = get_required_runs_total(
                simulated_current_ap,
                threshold,
                maa_gap,
                ap_cost,
            )
        return ap_cost, target_total_runs, projection

    def report_annihilation_agency_locked(self):
        subject = "剿灭代理指挥未解锁"
        body = (
            "本次刷理智跳过了剿灭，继续后面的关卡。"
            "请检查是否已在不使用助战干员的情况下手动通关当期剿灭并达到 400 击杀；"
            "解锁代理指挥后，下次刷理智会自动代理剿灭。"
        )
        today = get_server_time().date()
        if self.annihilation_lock_mail_day == today:
            # 同一游戏日只发一封邮件、归档一次截图，之后每次跳过只写日志。
            logger.error(
                "%s：%s",
                subject,
                body,
                extra={"log_group": "local-operation", "archive_screenshots": False},
            )
            return
        self.annihilation_lock_mail_day = today
        send_message(
            body,
            subject,
            level="ERROR",
            archive_screenshots=True,
            screenshot_source=getattr(self, "device", None),
        )
        try:
            save_current_state()
        except Exception as exc:
            if is_memory_error(exc):
                raise
            logger.warning(
                "未能保存剿灭代理指挥提醒日期：%s",
                exc,
                extra={"log_group": "local-operation"},
            )

    @observed_activity("stage-plan", "mower", stopped_exceptions=(MowerExit,))
    def run_local_operation_stage(
        self,
        stage: str,
        next_task_time: datetime,
        simulated_current_ap: int | None,
        ap_cost: int | None,
        target_total_runs: int | None,
        mode: str,
        threshold: int | None = None,
        inventory_limit_rules=None,
    ):
        remaining_runs = target_total_runs
        executed_any = False
        executed_runs = 0
        observe_activity(self, "stage-plan", "mower", "running", stage=stage)

        while True:
            if next_task_time - self._scheduler_now() < timedelta(minutes=5):
                observe_activity(
                    self,
                    "stage-plan",
                    "mower",
                    "checked",
                    stage=stage,
                    executed_runs=executed_runs,
                    reason="stopped_by_deadline",
                )
                logger.info(
                    "离下一个任务开始不到 5 分钟，结束本次刷关",
                    extra={"log_group": "local-operation"},
                )
                return {
                    "simulated_current_ap": simulated_current_ap,
                    "executed_any": executed_any,
                    "should_break": True,
                }
            if remaining_runs is not None and remaining_runs <= 0:
                observe_activity(
                    self,
                    "stage-plan",
                    "mower",
                    "checked",
                    stage=stage,
                    executed_runs=executed_runs,
                    reason="target_reached",
                )
                logger.debug(
                    "local operation stage completed | stage=%s | mode=%s",
                    stage,
                    mode,
                    extra={"log_group": "local-operation"},
                )
                return {
                    "simulated_current_ap": simulated_current_ap,
                    "executed_any": executed_any,
                    "should_break": False,
                }

            if remaining_runs is not None:
                logger.info(
                    "前往 %s，计划打 %s 次",
                    stage,
                    remaining_runs,
                    extra={"log_group": "local-operation"},
                )
            else:
                logger.info(
                    "前往 %s，打一轮", stage, extra={"log_group": "local-operation"}
                )
            logger.debug(
                "start navigation before operation | stage=%s | mode=%s | simulated_current_ap=%s | ap_cost=%s | remaining_runs=%s",
                stage,
                mode,
                simulated_current_ap,
                ap_cost,
                remaining_runs,
                extra={"log_group": "local-operation"},
            )
            observe_activity(
                self,
                "stage-plan",
                "mower",
                "running",
                stage=stage,
                executed_runs=executed_runs,
            )
            if not NavigationSolver(self.device, self.recog).run(stage):
                observe_activity(
                    self,
                    "stage-plan",
                    "mower",
                    "incomplete",
                    stage=stage,
                    executed_runs=executed_runs,
                    reason="navigation",
                )
                logger.warning(
                    "导航到 %s 失败，跳过这一关",
                    stage,
                    extra={"log_group": "local-operation"},
                )
                return {
                    "simulated_current_ap": simulated_current_ap,
                    "executed_any": executed_any,
                    "should_break": False,
                }

            logger.debug(
                "navigation succeeded, start operation | stage=%s | mode=%s | target_total_runs=%s",
                stage,
                mode,
                remaining_runs,
                extra={"log_group": "local-operation"},
            )
            result = OperationSolver(self.device, self.recog).run(
                next_task_time=next_task_time,
                stage_id=stage,
                target_total_runs=remaining_runs,
                simulated_current_ap=simulated_current_ap,
                ap_cost=ap_cost,
                sanity_threshold=threshold,
                inventory_limit_rules=inventory_limit_rules,
            )
            executed_runs += result["executed_runs"]
            reason = next(
                (
                    flag
                    for flag in (
                        "inventory_unconfirmed",
                        "annihilation_agency_locked",
                        "annihilation_reward_full",
                        "sanity_drain",
                        "stopped_by_deadline",
                        "stopped_by_inventory",
                    )
                    if result.get(flag)
                ),
                "returned",
            )
            observe_activity(
                self,
                "stage-plan",
                "mower",
                "incomplete" if result.get("inventory_unconfirmed") else "checked",
                stage=stage,
                executed_runs=executed_runs,
                reason=reason,
            )
            if result.get("annihilation_reward_full") or result.get(
                "annihilation_agency_locked"
            ):
                observe_activity(
                    self,
                    "annihilation",
                    "mower",
                    "agency_locked"
                    if result.get("annihilation_agency_locked")
                    else "reward_full",
                    stage=stage,
                )
            elif stage == "Annihilation" and result["executed_runs"] > 0:
                observe_activity(
                    self,
                    "annihilation",
                    "mower",
                    "completed",
                    stage=stage,
                    executed_runs=executed_runs,
                )
            logger.debug(
                "local operation stage result | stage=%s | mode=%s | result=%s",
                stage,
                mode,
                result,
                extra={"log_group": "local-operation"},
            )

            simulated_current_ap = (
                simulated_current_ap
                if result["simulated_current_ap"] is None
                else result["simulated_current_ap"]
            )
            if result["executed_runs"] > 0:
                executed_any = True
            if result.get("inventory_unconfirmed", False):
                return {
                    "simulated_current_ap": simulated_current_ap,
                    "executed_any": executed_any,
                    "should_break": True,
                    "inventory_unconfirmed": True,
                }
            locked = result.get("annihilation_agency_locked", False)
            if locked or result.get("annihilation_reward_full", False):
                # A full weekly reward or locked Proxy Command ends only this stage,
                # before any battle, so later stages in this dispatch can still run.
                if locked:
                    self.report_annihilation_agency_locked()
                return {
                    "simulated_current_ap": simulated_current_ap,
                    "executed_any": executed_any,
                    "should_break": False,
                    "annihilation_skipped": True,
                }
            if result["sanity_drain"] or result["stopped_by_deadline"]:
                logger.debug(
                    "stop local operation stage loop | stage=%s | mode=%s | sanity_drain=%s | stopped_by_deadline=%s",
                    stage,
                    mode,
                    result["sanity_drain"],
                    result["stopped_by_deadline"],
                    extra={"log_group": "local-operation"},
                )
                return {
                    "simulated_current_ap": simulated_current_ap,
                    "executed_any": executed_any,
                    "should_break": True,
                }
            if result.get("stopped_by_inventory", False):
                logger.info(
                    "库存达到上限，结束当前本地刷关: %s",
                    stage,
                    extra={"log_group": "local-operation"},
                )
                return {
                    "simulated_current_ap": simulated_current_ap,
                    "executed_any": executed_any,
                    "should_break": False,
                }
            if remaining_runs is None:
                return {
                    "simulated_current_ap": simulated_current_ap,
                    "executed_any": executed_any,
                    "should_break": False,
                }

            next_remaining_runs = result["remaining_runs"]
            if next_remaining_runs is None or next_remaining_runs <= 0:
                return {
                    "simulated_current_ap": simulated_current_ap,
                    "executed_any": executed_any,
                    "should_break": False,
                }
            if result["executed_runs"] <= 0:
                logger.warning(
                    "跳过 %s 剩下的 %s 次作战",
                    stage,
                    next_remaining_runs,
                    extra={"log_group": "local-operation"},
                )
                return {
                    "simulated_current_ap": simulated_current_ap,
                    "executed_any": executed_any,
                    "should_break": False,
                }

            remaining_runs = next_remaining_runs
            if remaining_runs is not None:
                logger.info(
                    "重新前往 %s，还要打 %s 次",
                    stage,
                    remaining_runs,
                    extra={"log_group": "local-operation"},
                )
            else:
                logger.info(
                    "重新前往 %s，打一轮", stage, extra={"log_group": "local-operation"}
                )
            logger.debug(
                "local operation stage has remaining runs, rerun after renavigation | stage=%s | mode=%s | remaining_runs=%s | simulated_current_ap=%s",
                stage,
                mode,
                remaining_runs,
                simulated_current_ap,
                extra={"log_group": "local-operation"},
            )

    def mower_plan_solver(self, one_time=False, *, manual=False):
        return run_local_operation(self, one_time=one_time, manual=manual)
