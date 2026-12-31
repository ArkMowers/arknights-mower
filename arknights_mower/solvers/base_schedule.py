import copy
import json
import math
import os
import pathlib
from collections import defaultdict, deque
from contextlib import ExitStack
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from tempfile import TemporaryDirectory
from time import monotonic
from typing import TYPE_CHECKING, Literal
from uuid import uuid4

import cv2
import numpy as np
import requests
from packaging.version import InvalidVersion, Version

from arknights_mower.data import (
    agent_branch,
    agent_list,
    agent_profession,
    base_room_list,
    stage_data_full,
    workshop_formula,
)
from arknights_mower.solvers.base_mixin import (
    AgentCardObservationNotReady,
    AgentPageNotAdvanced,
    AgentSelectionNotReady,
    AgentSelectionPageChanged,
    BaseMixin,
    fixed_selection_profile,
)
from arknights_mower.solvers.base_scheduler.arrangement import (
    GroupShiftBlocked,
    MoodArrangementChanged,
    ProductSwitchDeferred,
    ProductSwitchFailed,
    ProductSwitchPriorityDeferred,
    RoomArrangementDeferred,
    RunOrderMissed,
)
from arknights_mower.solvers.base_scheduler.arrangement import (
    RescueReleasePaddingUnavailable as RescueReleasePaddingUnavailable,
)
from arknights_mower.solvers.base_scheduler.backup_transition import (
    BackupTransitionMixin,
)
from arknights_mower.solvers.base_scheduler.dorm_release import DormReleaseMixin
from arknights_mower.solvers.base_scheduler.dorm_selection import DormSelectionMixin
from arknights_mower.solvers.base_scheduler.facility_observation import (
    FacilityObservationMixin,
)
from arknights_mower.solvers.base_scheduler.group_shift import GroupShiftMixin
from arknights_mower.solvers.base_scheduler.maa_tasks import MaaTasksMixin
from arknights_mower.solvers.base_scheduler.mood_reading import MoodReadingMixin
from arknights_mower.solvers.base_scheduler.operator_selection import (
    OperatorSelectionMixin,
    TraineeCardUnavailable,
)
from arknights_mower.solvers.base_scheduler.order_execution import (
    OrderExecutionMixin,
)
from arknights_mower.solvers.base_scheduler.order_planning import (
    ORDER_PAGE_ENTRY_FAILURE,
    OrderPlanningMixin,
    OrderReturnUnresolved,
)
from arknights_mower.solvers.base_scheduler.product_execution import (
    ProductExecutionMixin,
)
from arknights_mower.solvers.base_scheduler.product_planning import ProductPlanningMixin
from arknights_mower.solvers.base_scheduler.rest_planning import RestPlanningMixin
from arknights_mower.solvers.base_scheduler.room_arrangement import RoomArrangementMixin
from arknights_mower.solvers.base_scheduler.room_observation import (
    RoomObservationMixin,
)
from arknights_mower.solvers.base_scheduler.shift_coordination import (
    ShiftCoordinationMixin,
)
from arknights_mower.solvers.base_scheduler.shift_cycle import ShiftCycleMixin
from arknights_mower.solvers.base_scheduler.staffing_batch import StaffingBatchMixin
from arknights_mower.solvers.base_scheduler.staffing_confirmation import (
    RunOrderConfirmationUnresolved,
    StaffingConfirmationMixin,
)
from arknights_mower.solvers.base_scheduler.staffing_correction import (
    StaffingCorrectionMixin,
)
from arknights_mower.solvers.base_scheduler.task_recovery import (
    TaskRecoveryMixin,
)
from arknights_mower.solvers.base_scheduler.task_recovery import (
    TrainingSubmissionUnconfirmed as TrainingSubmissionUnconfirmed,
)
from arknights_mower.solvers.clue_credit import ClueCreditMixin
from arknights_mower.solvers.clue_gift import ClueGiftMixin, clue_card_number
from arknights_mower.solvers.credit import CreditSolver
from arknights_mower.solvers.cultivate_depot import cultivate as cultivateDepotSolver
from arknights_mower.solvers.depotREC import depotREC as DepotSolver
from arknights_mower.solvers.emergency import RESUME_META, EmergencyRecoveryMixin
from arknights_mower.solvers.local_operation import (
    FOLLOWUP_TASK_META,
    get_required_runs_total,
    get_stage_drain_runs_total,
)
from arknights_mower.solvers.local_operation_execution import run_local_operation
from arknights_mower.solvers.mail import MailSolver
from arknights_mower.solvers.monthly_card import MonthlyCardReminder
from arknights_mower.solvers.navigation import NavigationSolver
from arknights_mower.solvers.operation import OperationSolver
from arknights_mower.solvers.reclamation_algorithm import ReclamationAlgorithm
from arknights_mower.solvers.record import (
    apply_workshop_inventory,
    battle_inventory_active,
    claim_copilot_item,
    get_inventory_counts,
    invalidate_workshop_inventory,
    save_current_state,
    save_exception,
    save_log,
    save_maa_sss_progress,
    save_recycling_collection,
    update_recycling_operators,
    workshop_inventory_changed,
)
from arknights_mower.solvers.recruit import RecruitSolver
from arknights_mower.solvers.report import ReportSolver
from arknights_mower.solvers.secret_front import SecretFront
from arknights_mower.solvers.shop import CreditShop, CreditShopIncomplete
from arknights_mower.solvers.skland import SKLand
from arknights_mower.solvers.staffing_overview import (
    active_overview,
    staffing_session,
)
from arknights_mower.utils import (
    config,
    detector,
    maa_control,
    rapidocr,
    round_stop,
    segment,
)
from arknights_mower.utils.activity_observations import (
    begin_maa_observations,
    clear_maa_observations,
    observe_activity,
    observe_maa_callback,
    observed_activity,
    remember_maa_activity,
)
from arknights_mower.utils.calculated_mood import (
    finish_mood_calculation,
    log_mood_calculation,
)
from arknights_mower.utils.crash_recovery import is_memory_error
from arknights_mower.utils.csleep import MowerExit, csleep
from arknights_mower.utils.datetime import (
    format_time,
    get_server_time,
    get_server_weekday,
    is_game_date,
)
from arknights_mower.utils.device.adb_client.server import (
    SharedADBError,
    guard_adb,
)
from arknights_mower.utils.device.device import Device
from arknights_mower.utils.device.io_budget import io_timeout
from arknights_mower.utils.device.recovery import (
    DeviceRecoveryError,
)
from arknights_mower.utils.digit_reader import DigitReader
from arknights_mower.utils.dorm_candidates import (
    dorm_candidate_mood,
    scheduling_mood_reaches,
    unstarted_product_wait,
    vacant_dorm_slots,
)
from arknights_mower.utils.dorm_recovery import (
    has_pending_roommate_readback,
)
from arknights_mower.utils.email import maa_template, send_message, task_template
from arknights_mower.utils.graph import SceneGraphSolver
from arknights_mower.utils.image import cropimg, loadres, thres2
from arknights_mower.utils.log import log_parent_context, logger
from arknights_mower.utils.long_task_windows import (
    MAA_LONG_TASK_TYPES,
    automatic_long_tasks_enabled,
    long_task_schedule,
    long_task_window,
)
from arknights_mower.utils.maa_award import (
    AWARD_CHECKS,
    MONTHLY_EXCHANGES,
)
from arknights_mower.utils.maa_backup import MaaCallError
from arknights_mower.utils.maa_callback import (
    REPORT_REQUEST,
    MaaCallbackLog,
    parse_details,
)
from arknights_mower.utils.maa_report import upload_report
from arknights_mower.utils.manufacture_product import (
    MANUFACTURE_PRODUCTS,
    TRADE_PRODUCTS,
    parse_product_task_meta,
)
from arknights_mower.utils.mastery_support_types import TrainingObservationError
from arknights_mower.utils.network_adaptation import get_network_adaptation
from arknights_mower.utils.operation_timing import (
    estimate_work_minutes,
)
from arknights_mower.utils.operators import (
    TRADE_ORDER_AGENTS,
    Dormitory,
    Operator,
    Operators,
)
from arknights_mower.utils.path import resolve_config_path, temporary_root
from arknights_mower.utils.plan import RIGHT_SIDE_ROOM_CAPACITY
from arknights_mower.utils.product_recognition import manufacture_detail_pause_state
from arknights_mower.utils.recognize import RecognizeError, Recognizer, Scene
from arknights_mower.utils.replacement_check import (
    invalidate_replacement_checks,
    run_replacement_check,
    sync_replacement_checks,
)
from arknights_mower.utils.resource_pkg import refresh_resource_at_boundary
from arknights_mower.utils.resting_priority import (
    has_resting_mood,
)
from arknights_mower.utils.run_order_network import (
    bind_run_order_network,
    finish_run_order_network,
    reconcile_run_order_network,
    run_order_network_scope,
)
from arknights_mower.utils.scene_recovery import (
    SceneRecoveryExhausted,
    recover_base_scene,
)
from arknights_mower.utils.scheduler_task import (
    MAINTENANCE_TASK_TYPES,
    MANUAL_TASK_TYPES,
    ORDINARY_ARRANGEMENT_TYPES,
    SchedulerTask,
    TaskScope,
    TaskTypes,
    adjust_run_order_for_maintenance,
    blocked_run_order_ids,
    estimate_task_duration,
    find_next_task,
    protect_priority_tasks,
    rebalance_plan_swap_dorms,
    remove_queued_task,
    resolve_mastery_backup_tasks,
    retain_mastery_backup_tasks,
    scheduling,
    staffing_recognizer,
    sync_fiammetta_recovery,
    task_view,
    try_add_release_dorm,
    try_workshop_tasks,
)
from arknights_mower.utils.selection_branch import (
    select_visible_branch,
)
from arknights_mower.utils.simulator import restart_simulator
from arknights_mower.utils.skland_log import redact_signing_text
from arknights_mower.utils.staffing_overview import (
    overview_tab,
)
from arknights_mower.utils.task_presentation import (
    build_task_presentation,
    facility_label,
    format_task_log_message,
    format_wait_duration,
)
from arknights_mower.utils.trading_order import TradingOrder
from arknights_mower.utils.workshop_limits import WorkshopSelectionBlocked
from arknights_mower.utils.workshop_ui import (
    CONFIRM_OPERATOR,
    FORMULA_TABS,
    OPEN_FORMULA,
    scale_point,
)

if TYPE_CHECKING:
    from arknights_mower.utils.growth_farming import ChipFarmingTarget

_LONG_IDLE_SECONDS = 300
_MAA_UNLIMITED_MEDICINE = 2**31 - 1


def _is_mastery_busy(operator_name: str) -> bool:
    try:
        from arknights_mower.utils.mastery_db import is_operator_busy

        return is_operator_busy(operator_name)
    except Exception:
        return False


def _maa_client_type(device=None) -> str:
    """推导 MAA 集成协议的客户端类型：官服 Official，B 服 Bilibili。"""
    package = getattr(device, "game_package", None)
    if package in {"com.hypergryph.arknights", "com.hypergryph.arknights.bilibili"}:
        return "Official" if package == "com.hypergryph.arknights" else "Bilibili"
    return "Official" if config.conf.package_type == 1 else "Bilibili"


# 战术分队类（对照 RoguelikeSquadIsProfessional），凹开局直升精二仅对这类分队下发
_PROFESSIONAL_SQUADS = (
    "突击战术分队",
    "堡垒战术分队",
    "远程战术分队",
    "破坏战术分队",
)

# 刷开局期望奖励键，与协议 collectible_mode_start_list 的九项一致
_COLLECTIBLE_START_KEYS = (
    "hot_water",
    "shield",
    "ingot",
    "hope",
    "random",
    "key",
    "dice",
    "ideas",
    "ticket",
)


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


class FriendClueReceiptIncomplete(Exception):
    """接收好友线索时出错，原任务等待新的领取页或会客室观测。"""


# MAA 掉落统计：回调随时可能到达，模块级初值保证首次回调不会因缺名而中断。
stage_drop = {"details": [], "summary": {}}


def _drop_entries(value):
    """掉落条目必须是对象列表；畸形负载不得进入 maa_stop 汇报模板。"""
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def reset_stage_drop():
    """开始新一轮 MAA 前清空掉落统计，供回调累积与 maa_stop 汇报共用。"""
    stage_drop["details"] = []
    stage_drop["summary"] = {}


@dataclass(frozen=True, slots=True)
class _WeeklyPlanSettings:
    key: str
    filter_by_availability: bool | None


@dataclass(frozen=True, slots=True)
class StagePlan:
    stages: list[str]
    growth: "ChipFarmingTarget | None" = None
    limit_fallback: bool = False
    fallback_source: tuple[str | None, int] | None = None
    after_annihilation: tuple[str, ...] = ()

    def limit_rules(self, stage, saved_rules=None):
        if self.limit_fallback:
            return []
        if self.growth:
            return [self.growth.rules[stage]] if stage in self.growth.rules else []
        return saved_rules


@dataclass(slots=True)
class _RoutineDronePause:
    checked_roster: frozenset[tuple[int, str]] | None = None
    observed_roster: frozenset[tuple[int, str]] | None = None

    def can_recheck(self) -> bool:
        return (
            bool(self.observed_roster) and self.observed_roster != self.checked_roster
        )


class BaseSchedulerSolver(
    TaskRecoveryMixin,
    StaffingBatchMixin,
    MoodReadingMixin,
    StaffingCorrectionMixin,
    RestPlanningMixin,
    ShiftCoordinationMixin,
    OrderPlanningMixin,
    OrderExecutionMixin,
    StaffingConfirmationMixin,
    OperatorSelectionMixin,
    DormSelectionMixin,
    RoomArrangementMixin,
    ProductPlanningMixin,
    ProductExecutionMixin,
    MaaTasksMixin,
    FacilityObservationMixin,
    RoomObservationMixin,
    GroupShiftMixin,
    ShiftCycleMixin,
    DormReleaseMixin,
    BackupTransitionMixin,
    ClueCreditMixin,
    ClueGiftMixin,
    EmergencyRecoveryMixin,
    SceneGraphSolver,
    BaseMixin,
):
    """
    收集基建的产物：物资、赤金、信赖
    """

    # MAA 回调日志：每次 initialize_maa 建立新实例，本轮 MAA 的可读进度行来自它。
    maa_callback: MaaCallbackLog | None = None

    def __init__(
        self,
        device: Device = None,
        recog: Recognizer = None,
        *,
        connection_retries: int = 3,
    ) -> None:
        self._monthly_card_reminder = MonthlyCardReminder()
        super().__init__(device, recog, connection_retries=connection_retries)
        self.op_data = None
        self.party_time = None
        self.drone_time = None
        self._routine_drone_pauses: dict[str, _RoutineDronePause] = {}
        self._confirmed_empty_work_rooms: set[str] = set()
        self.reload_time = None
        self.clue_count_limit = 9
        self.enable_party = True
        self.leifeng_mode = False
        self.digit_reader = DigitReader()
        self.error = False
        self.clue_count = 0
        self.task = None
        self.tasks = []
        self.waiting_group_shifts = []
        self.backup_group_task_issued = set()
        self.free_clue = None
        self.credit_fight = None
        self.maa_daily_completed = {}
        self.maa_daily_tasks = {}
        self.display_observations = {}
        self.task_count = 0
        self.refresh_connecting = False
        self.recruit_time = None
        self.last_clue = None
        self.sleeping = False
        self._simulator_closed_for_idle = False
        self._idle_observation_pending = False
        self.operators = {}
        self.last_execution = {"maa": None, "recruit": None, "todo": None}
        self.annihilation_lock_mail_day = None
        self.order_reader = TradingOrder()
        self.sign_in = (datetime.now() - timedelta(days=1, hours=4)).date()
        # 尚无记录时取上一游戏日；本机时钟在 UTC+8 以东时，按本地日期推算可能落在当前游戏日。
        previous_game_day = get_server_time().date() - timedelta(days=1)
        self.daily_report = previous_game_day
        self.daily_skland = previous_game_day
        self.daily_skland_attempt = None
        self.daily_mail = previous_game_day
        self.daily_event_sign_in = previous_game_day
        self.daily_event_sign_in_attempt = None
        self.daily_visit_friend = previous_game_day
        self.daily_visit_friend_attempt = None
        self.maa_copilot_progress = {}
        self.maa_copilot_task = None
        self.maa_paradox_task = None
        self.maa_sss_task = None
        self.maa_blackflow_task = None
        self.maa_event_shop_task = None
        self.ideal_resting_count = 4
        self.choose_error = set()
        self.drop_send = False
        self.global_plan = {}
        self.local_operation_followup_time = None
        self.train_room_state = None
        self.emergency_state = None
        self._emergency_startup_pending = False
        self._startup_run_order_check_pending = True
        self._startup_mood_observations = {}
        workshop_inventory_changed.set()
        self._register_network_wait_observer()

    @property
    def drone_room(self):
        effective = getattr(getattr(self, "op_data", None), "config", None)
        room = getattr(effective, "drone_room", None)
        if room is not None:
            return room or None
        return getattr(self, "_drone_room", None)

    @drone_room.setter
    def drone_room(self, room):
        self._drone_room = room

    @property
    def drone_count_limit(self):
        effective = getattr(getattr(self, "op_data", None), "config", None)
        limit = getattr(effective, "drone_count_limit", None)
        return config.conf.drone_count_limit if limit is None else limit

    def _register_network_wait_observer(self):
        owner = getattr(self, "recog", None)
        if owner is None:
            return
        get_network_adaptation(owner).set_observation_callback(
            self._on_network_wait_observed
        )

    def _on_network_wait_observed(self, event):
        # 只更新待执行任务的参数，队列仍由下一次正常调度排序。
        bind_run_order_network(
            self.tasks,
            self.recog,
            config.conf,
            event.observed_at,
            op_data=getattr(self, "op_data", None),
        )

    @staticmethod
    def _scheduler_now():
        """换班预演、任务恢复和跑单规划使用同一调度时钟。"""
        return datetime.now()

    @staticmethod
    def _scheduler_monotonic():
        """跨房间读取、读单和换人确认共用同一单调时钟。"""
        return monotonic()

    @staticmethod
    def _mastery_busy(name):
        return _is_mastery_busy(name)

    def _protect_priority_tasks(self):
        protect_priority_tasks(
            self.tasks,
            op_data=getattr(self, "op_data", None),
            recog=staffing_recognizer(self),
        )

    def _schedule_tasks(self, tasks=None):
        # 初始化碰撞检查使用临时队列，只有实际派发队列能复用当前画面。
        live = tasks is None or tasks is getattr(self, "tasks", None)
        return scheduling(
            self.tasks if tasks is None else tasks,
            op_data=getattr(self, "op_data", None),
            recog=staffing_recognizer(self) if live else None,
        )

    def find_next_task(
        self,
        compare_time: datetime | None = None,
        task_type="",
        compare_type: Literal["<", "=", ">"] = "<",
        meta_data="",
        *,
        scope=TaskScope.DISPATCH,
        operator_name: str | None = None,
    ):
        """找符合条件的下一个任务

        Args:
            tasks: 任务列表
            compare_time: 截止时间
        """
        return find_next_task(
            self.tasks,
            compare_time,
            task_type,
            compare_type,
            meta_data,
            scope=scope,
            op_data=getattr(self, "op_data", None),
            operator_name=operator_name,
        )

    @property
    def party_time(self):
        return self._party_time

    @party_time.setter
    def party_time(self, value):
        self._party_time = value
        if self.op_data is not None:
            current_party_time = getattr(self.op_data, "party_time", None)
            if current_party_time is None or (
                isinstance(current_party_time, datetime)
                and current_party_time <= datetime.now()
            ):
                self.op_data.party_time = value

    def set_detected_party_time(self, value):
        """写入会客室界面确认过的线索交流状态。

        ``party_time`` 的普通 setter 会保留尚未到期的旧值，避免开始刷新时的
        临时清空让依赖它的副表误切换。界面读取结果不是临时状态：读不到倒计时
        表示交流已经结束，必须覆盖旧预测，哪怕旧预测时间仍在未来。
        """
        self._party_time = value
        if self.op_data is not None:
            self.op_data.party_time = value

    def read_party_time(self):
        """读取线索交流结束时间；空倒计时表示交流已经结束。"""
        remaining = self.read_time(((1768, 438), (1902, 480)), None)
        if remaining is None:
            return None
        return datetime.now() + timedelta(seconds=remaining)

    @staticmethod
    def _room_slot_has_status(gray, top, resource, threshold=0.95):
        # 只匹配心情下方的状态文字，排除头像上的同名提示和右侧倒计时。
        status = gray[top + 132 : top + 174, 1470:1620]
        template = loadres(resource, gray=True)
        if status.shape[0] < template.shape[0] or status.shape[1] < template.shape[1]:
            return False
        return (
            cv2.matchTemplate(status, template, cv2.TM_CCOEFF_NORMED).max() >= threshold
        )

    def read_operator_time(self, room, index, cord):
        """从采集时刻计算倒计时终点。宿舍读时失败时保留待核实的恢复期限。"""
        remaining = self.read_time(cord, None)
        if remaining is None:
            if room.startswith("dorm"):
                raise RecognizeError(f"房间 {room} 第 {index + 1} 槽位恢复倒计时未核实")
            logger.info(
                f"{facility_label(room, getattr(self, 'op_data', None))} "
                f"{index + 1}号位未显示干员倒计时，按非工作状态或心情耗尽处理",
                extra={"log_room": room},
            )
            return datetime.now()
        if (
            not isinstance(remaining, (int, float))
            or not math.isfinite(remaining)
            or remaining < 0
        ):
            raise RecognizeError(f"房间 {room} 第 {index + 1} 槽位倒计时未核实")
        sampled_at = getattr(getattr(self, "recog", None), "capture_started_at", None)
        if not isinstance(sampled_at, datetime):
            sampled_at = datetime.now()
        return sampled_at + timedelta(seconds=remaining)

    def _run_mastery_with_recovery(self, action):
        """本次执行内有限复核，耗尽后交给原任务的失败保留边界。"""
        for attempt in range(3):
            try:
                return action(self)
            except TrainingObservationError:
                if attempt == 2:
                    raise
                logger.warning(
                    "训练状态未确认，本次执行重新进房复核（%s/3）", attempt + 2
                )
                self.back_to_infrastructure()

    def _observe_failed_arrangement_confirmation(self):
        """确认或跑单导航失败后只补一次完整实读，任务阶段仍由原执行流程处理。"""

        pending = self._pending_arrangement_recovery()
        if (
            not pending
            or "_order_return_unresolved" in self.__dict__
            or self.scene() != Scene.INFRA_MAIN
        ):
            return False
        for task, failure, training_slot, stage in pending:
            recovery = getattr(task, "confirmation_recovery_rooms", {})
            navigation = getattr(task, "order_navigation_observations", {})
            for room in failure.get("rooms", ()):
                if stage:
                    if navigation.get(room) == stage or room not in self.op_data.plan:
                        continue
                elif room not in task.plan or recovery.get(room) == "consumed":
                    continue
                observation = SchedulerTask(
                    task_type=task.type, task_plan={room: task.plan.get(room, [])}
                )
                observation.arrangement_retry_room = room
                budget = estimate_task_duration(observation, op_data=self.op_data)
                budget += timedelta(seconds=60 if room.startswith("dorm") else 15)
                if any(
                    pending is not task
                    and pending.time <= datetime.now() + budget
                    and (
                        pending.type
                        in MAINTENANCE_TASK_TYPES
                        | {
                            TaskTypes.RUN_ORDER,
                            TaskTypes.FIAMMETTA,
                            TaskTypes.SKILL_UPGRADE,
                            TaskTypes.SWAP_SUPPORT,
                        }
                        or getattr(pending, "strict_mood_limit", False)
                    )
                    for pending in task_view(
                        self.tasks, TaskScope.DISPATCH, self.op_data
                    )
                ):
                    continue
                # 旧存档按失败原因补齐；同一任务的同一房间不因重登重新获权。
                if stage:
                    navigation[room] = stage
                    task.order_navigation_observations = navigation
                else:
                    recovery[room] = "consumed"
                    task.confirmation_recovery_rooms = recovery
                try:
                    saved = save_current_state()
                except Exception as exc:
                    logger.error("保存确认恢复状态失败，保留原任务：%s", exc)
                    return True
                if saved is not True:
                    logger.error("保存确认恢复状态失败，保留原任务")
                    return True
                current_task = self.task
                self.task = task
                complete = False
                revision = getattr(self.op_data, "room_observations", {}).get(room, 0)
                try:
                    self.enter_room(room)
                    rows = self.get_agent_from_room(room, strict_observation=True)
                    length = RIGHT_SIDE_ROOM_CAPACITY.get(
                        room, len(self.op_data.plan.get(room, ()))
                    )
                    if room == "recycle":
                        length = getattr(self.op_data, "recycle_capacity", length)
                    names = [row["agent"] for row in rows if row["agent"]]
                    complete = (
                        bool(rows)
                        and len(rows) == length
                        and all(row.get("observed", True) for row in rows)
                        and len(names) == len(set(names))
                        and getattr(self.op_data, "room_observations", {}).get(room, 0)
                        > revision
                    )
                    if complete and room == "train" and training_slot is not None:
                        index, target = training_slot
                        occupant = rows[index]["agent"]
                        complete = self._training_slot_matches(
                            index, target, occupant
                        ) or self._submitted_training_occupant_changed(
                            failure, index, occupant
                        )
                except (MowerExit, DeviceRecoveryError, SharedADBError):
                    raise
                except Exception as exc:
                    logger.warning("确认结果补充实读未完成，保留原任务：%s", exc)
                finally:
                    if not complete:
                        # 补读不完整或仍为原驻员时，本次读数不解除失败。
                        failure["snapshot"] = self._task_failure_snapshot(
                            task,
                            failure["rooms"],
                            arrangement_room=failure.get("arrangement_room"),
                        )
                    self.task = current_task
                self.back_to_infrastructure()
                if complete:
                    self._resume_failed_tasks()
                return True
        return False

    def _refresh_backup_dorm_migration(self, task):
        """按实际住客重算仍试图迁走合法固定宿舍替班的旧副表安排。"""
        if (
            task.type != TaskTypes.RE_ORDER
            or task.meta_data != "副表内存收敛"
            or not task.plan
            or not all(room.startswith("dormitory_") for room in task.plan)
            or task.retains_execution
            or task.adjusted
            or task.strict_mood_limit
            or task.mood_limit is not None
            or any(
                getattr(task, flag, False)
                for flag in (
                    "mood_physical_started",
                    "derived_correction_started",
                    "group_shift_expected",
                    "backup_shift_active",
                    "backup_explicit_slots",
                    "product_shift_locked",
                    "product_switched_before_arrangement",
                    "backup_retention_started",
                    "backup_retention_admissions",
                    "backup_retention_releases",
                    "backup_retention_empty_slots",
                    "dorm_recovery_restore",
                    "ordinary_coordination",
                    "exhaust_support",
                    "emergency_staffing",
                    "arrangement_retry_room",
                    "initial_fia",
                    "departure_recovery_names",
                )
            )
            or hasattr(task, "backup_shift_intent")
            or hasattr(task, "backup_shift_conditions")
        ):
            return False
        stale = any(
            (current := self.op_data.get_current_operator(*bed.position)) is not None
            and self.op_data.is_recovery_dorm(bed, current.name)
            and task.plan.get(bed.position[0], [])[
                bed.position[1] : bed.position[1] + 1
            ]
            == [self.op_data.plan[bed.position[0]][bed.position[1]].agent]
            for bed in self.op_data.group_dorm
        )
        if not stale:
            return False
        simulation = copy.copy(self)
        simulation.op_data = self.op_data.project_arrangements([{}])
        simulation.tasks, simulation.waiting_group_shifts = copy.deepcopy(
            (
                [pending for pending in self.tasks if pending is not task],
                [
                    pending
                    for pending in getattr(self, "waiting_group_shifts", ())
                    if pending is not task
                ],
            )
        )
        data = simulation.op_data
        names, slots, _, _ = simulation._dorm_recovery_reservations(simulation.tasks)
        sources = [
            copy.deepcopy(bed)
            for bed in [*data.all_dorms(), *getattr(data, "displaced_dorms", ())]
            if bed.name in data.operators
            and (op := data.operators[bed.name]).is_resting()
            and (op.current_room, op.current_index) == bed.position
        ]
        tracked = {bed.name for bed in sources}
        proposed_names = {
            name
            for row in task.plan.values()
            for name in row
            if name not in ("", "Current", "Free")
        }
        for name in proposed_names - tracked:
            op = data.operators.get(name)
            if (
                op is not None
                and op.is_resting()
                and not op.room.startswith("dorm")
                and not data.is_dorm_replacement(name)
            ):
                sources.append(Dormitory((op.current_room, op.current_index), name))
        task.plan = rebalance_plan_swap_dorms(
            data, sources, reserved_names=names, reserved_slots=slots
        )
        for field in ("group_shift_transitions", "dorm_fill_plan"):
            task.__dict__.pop(field, None)
        logger.debug("固定宿舍替班仍有效，重算原副表宿舍迁移：%s", task.plan)
        return True

    def _refresh_derived_correction(self, task):
        """重算未开始的普通派生纠错及来源明确、岗位职责已失效的宿舍迁移。"""
        if task.type == TaskTypes.RE_ORDER:
            return self._refresh_backup_dorm_migration(task)
        if (
            task.type != TaskTypes.SELF_CORRECTION
            or not getattr(task, "derived_correction", False)
            or task.meta_data
            or any(
                getattr(task, name, False)
                for name in (
                    "derived_correction_started",
                    "group_shift_expected",
                    "backup_shift_active",
                    "backup_explicit_slots",
                    "backup_refresh_rules",
                    "product_shift_locked",
                    "product_switched_before_arrangement",
                    "exhaust_support",
                    "ordinary_coordination",
                    "preferred_replacement_restore",
                    "dorm_recovery_restore",
                    "emergency_staffing",
                    "arrangement_retry_room",
                    "strict_mood_limit",
                )
            )
            or hasattr(task, "backup_shift_intent")
            or hasattr(task, "backup_shift_conditions")
        ):
            return False
        simulation = copy.copy(self)
        simulation.op_data = self.op_data.project_arrangements([])
        simulation.tasks = [pending for pending in self.tasks if pending is not task]
        simulation.task = task
        options = dict(
            skip_dorm=getattr(task, "correction_skip_dorm", False),
            read_rooms=False,
            return_plan=True,
        )
        releasable = []
        if getattr(task, "initial_staffing", False) and getattr(
            self, "waiting_group_shifts", ()
        ):
            transitions = self.op_data.arrangement_group_transitions(task.plan)
            simulation.waiting_group_shifts, releasable = (
                self._initial_staffing_backup_waits(transitions)
            )
        plan = simulation.agent_get_mood(**options)
        if releasable:
            # 重算后仍需包含回班目标，完整换班预演会核对最终回班结果。
            proposed = self.op_data.arrangement_group_transitions(plan or {})
            if any(
                proposed.get(group) is not False
                for pending in releasable
                for group in pending.group_shift_waiting
            ):
                simulation.op_data = self.op_data.project_arrangements([])
                simulation.waiting_group_shifts = self.waiting_group_shifts
                plan = simulation.agent_get_mood(**options)
        task.plan = plan or {}
        for name in ("group_shift_transitions", "dorm_fill_plan"):
            task.__dict__.pop(name, None)
        logger.debug("相关观测已更新，重新计算原纠错任务：%s", task.plan)
        return True

    def _prepare_manual_maintenance(self, info):
        """先执行完提前跑单、原班恢复及换人，再暂停或停服。"""
        windows = [
            task
            for task in self.tasks
            if task.type in MAINTENANCE_TASK_TYPES
            and task.maintenance_info.announcement_id == info.announcement_id
        ]
        if not windows:
            return True
        if not any(
            getattr(task, "maintenance_preparation_pending", False) for task in windows
        ):
            self._schedule_tasks()
        pending = any(
            getattr(task, "maintenance_start", None) == info.start
            or task.type == TaskTypes.SWAP_SUPPORT
            and getattr(task, "advance_support_swap", False)
            and task.time <= info.start
            for task in self.tasks
        )
        has_backup = info.update_type == "major" and any(
            backup.uses_major_maintenance_condition
            for backup in getattr(self.op_data, "backup_plans", ())
        )
        if has_backup:
            for task in windows:
                task.maintenance_preparation_pending = True
            self.backup_plan_solver()
            selection = self._evaluate_backup_selection()
            pending = pending or (
                selection.conditions != self.op_data.plan_condition
                or selection.group_id != self.op_data.backup_group
                or getattr(self, "maintenance_entry_pending", False)
                or any(
                    getattr(task, "backup_shift_active", False)
                    or task.meta_data == "副表内存收敛"
                    or getattr(task, "group_shift_expected", {})
                    or getattr(task, "maintenance_replacement_run", False)
                    or getattr(task, "maintenance_advance_before_backup", False)
                    for task in self.tasks
                )
            )
        for task in windows:
            task.maintenance_preparation_pending = bool(pending)
        return not pending

    def _defer_mastery_start_for_backup(self):
        """待开始的专精保留原任务，等待副表实际换人完成。"""
        task = self.task
        if (
            not config.conf.mastery_enabled
            or task is None
            or task.type != TaskTypes.SKILL_UPGRADE
            or getattr(task, "plan_key", None) is None
        ):
            return
        predecessors = tuple(
            pending
            for pending in [*self.tasks, *getattr(self, "waiting_group_shifts", ())]
            if pending.meta_data == "副表内存收敛" and pending.plan
        )
        if not predecessors:
            return
        from arknights_mower.utils.mastery_db import get_plan_by_id

        try:
            plan = get_plan_by_id(int(task.plan_key))
        except (TypeError, ValueError):
            return
        if plan is None or plan["status"] != "idle":
            return
        task.mastery_backup_predecessors = tuple(
            {
                id(previous): previous
                for previous in (
                    *getattr(task, "mastery_backup_predecessors", ()),
                    *predecessors,
                )
            }.values()
        )
        self._schedule_tasks()
        self.task = self.find_next_task()
        if self.task is not None and self.task.time > datetime.now():
            self.task = None

    def _check_run_order_dispatch(self):
        if getattr(self.task, "type", None) == TaskTypes.RUN_ORDER:
            # 当前任务已对更新线程可见。若更新先取得退出权，保留队列并停止派发。
            with config.run_order_dispatch_lock:
                if config.stop_mower.is_set():
                    raise MowerExit

    def _sync_task_queue(self) -> None:
        from arknights_mower.utils.backup_group_tasks import (
            filter_held_returns,
            sync_group_tasks,
        )

        sync_group_tasks(self)
        filter_held_returns(self.op_data, self.tasks)
        self._refresh_observed_recovery_tasks()
        sync_replacement_checks(self)
        self._resume_failed_tasks()

    def run(self) -> None:
        """
        :param clue_collect: bool, 是否收取线索
        """

        if config.stop_mower.is_set():
            raise MowerExit
        from arknights_mower.solvers.mastery_reader import (
            discard_completed_mastery_tasks,
        )

        discard_completed_mastery_tasks(self)
        self._register_network_wait_observer()
        if config.maintenance_recheck.is_set():
            return
        self._discard_legacy_mood_control_tasks()
        if any(
            task.type in MAINTENANCE_TASK_TYPES
            and task.maintenance_info.active_at(datetime.now())
            and not getattr(task, "maintenance_preparation_pending", False)
            for task in self.tasks
        ):
            config.maintenance_recheck.set()
            return
        self.error = False
        self._sync_task_queue()
        self._card_moods_scanned_this_run = False
        self._workshop_card_moods_scanned_this_run = False
        self.handle_error(True)
        self._emergency_filter_tasks()
        self._schedule_maintenance_backup_check()

        while True:
            if config.stop_mower.is_set():
                raise MowerExit
            discard_completed_mastery_tasks(self)
            if config.maintenance_recheck.is_set():
                return
            self._sync_run_order_tasks()
            if any(getattr(task, "execution_failure", None) for task in self.tasks):
                self._queue_missing_run_order_reads()
            self._resume_waiting_group_shifts()
            self._fill_empty_dorms()
            reconcile_run_order_network(self.tasks, config.conf)
            self._schedule_tasks()
            self.task = self.find_next_task()
            if self.task is None:
                break
            reschedule_time = (self.task.time - datetime.now()).total_seconds()
            if reschedule_time > 300:
                self.task = None
                break
            if reschedule_time <= 0:
                self._check_run_order_dispatch()
                break
            logger.info(f"出现任务调度情况休息{reschedule_time}秒等待下一个任务开始")
            # 休眠可能被新增任务唤醒；返回后重新排序、选择并检查到期时间。
            self._idle_sleep(reschedule_time)
        if self.task is not None and self.task.type in MAINTENANCE_TASK_TYPES:
            config.maintenance_recheck.set()
            return
        if config.maintenance_recheck.is_set():
            return
        if self.party_time is not None and self.party_time < datetime.now():
            self.party_time = None
        if self.free_clue is not None and self.free_clue != get_server_weekday():
            self.free_clue = None
        if self.credit_fight is not None and self.credit_fight != get_server_weekday():
            self.credit_fight = None
        self.todo_task = False
        self.collect_notification = False
        self.planned = False
        if self.op_data is None or self.op_data.operators is None:
            self.initialize_operators()
        if not self._product_switching_enabled():
            self._discard_product_switches()
        self.op_data.correct_dorm(group_transitions=self._pending_group_transitions())
        if not getattr(self, "defer_backup_plan_until_mood_read", False):
            self.backup_plan_solver()
            # 首次启动先随心情读取刷新实际产物；恢复缓存后也以实际状态为准。
            if not self._emergency_frozen():
                self.queue_product_switches()
        self._defer_mastery_start_for_backup()
        logMsg = "||".join([str(t) for t in self.tasks])
        logger.debug("当前任务: " + logMsg)
        save_log(logMsg, "{}" if not self.task else str(self.task), level="INFO")
        if config.maintenance_recheck.is_set():
            return
        dispatched_task = self.task
        self.refresh_connecting = False
        try:
            with run_order_network_scope(self):
                return super().run()
        finally:
            if (
                dispatched_task is not None
                and not getattr(dispatched_task, "run_order_restore_pending", False)
                and not any(task is dispatched_task for task in self.tasks)
            ):
                finish_run_order_network(dispatched_task, getattr(self, "recog", None))

    def _fill_empty_dorms(self, *, primary_planned=False):
        """统一空床入口：日常规划和调度前均检查，不等待五分钟空档或跑单延期事件。"""
        op_data = getattr(self, "op_data", None)
        if (
            self._emergency_frozen()
            or op_data is None
            or self._initial_mood_read_pending()
            or getattr(self, "_initial_staffing_pending", False)
        ):
            return False
        due_fills = [
            task
            for task in task_view(self.tasks, TaskScope.REPLAN)
            if task.type == TaskTypes.FILL_DORM
            and task.time <= datetime.now()
            and not getattr(task, "arrangement_retry_room", None)
            and not getattr(task, "dorm_recovery_restore", [])
            and not getattr(task, "product_shift_locked", False)
            and not getattr(task, "backup_shift_active", False)
            and not getattr(task, "strict_mood_limit", False)
            and set(task.plan) == set(getattr(task, "dorm_fill_plan", task.plan))
        ]
        due_fill_ids = {id(task) for task in due_fills}
        if not due_fills and not vacant_dorm_slots(op_data):
            return False
        if not primary_planned:
            if any(
                task.type
                in (
                    TaskTypes.SHIFT_OFF,
                    TaskTypes.EXHAUST_OFF,
                )
                or task.type == TaskTypes.FILL_DORM
                and id(task) not in due_fill_ids
                or task.time <= datetime.now()
                and task.type
                in (
                    TaskTypes.SHIFT_ON,
                    TaskTypes.FIAMMETTA,
                    TaskTypes.SELF_CORRECTION,
                    TaskTypes.RE_ORDER,
                )
                or task.type == TaskTypes.NOT_SPECIFIC
                and any(room.startswith("dorm") for room in task.plan)
                for task in task_view(self.tasks, TaskScope.DISPATCH, self.op_data)
            ):
                return False
            # 延期补位到期后先释放其预约，给新出现的主班轮休需求让床。
            self.tasks[:] = [
                task for task in self.tasks if id(task) not in due_fill_ids
            ]
            _, reserved_slots, _, _ = self._dorm_recovery_reservations(self.tasks)
            if not due_fills and not vacant_dorm_slots(op_data, reserved_slots):
                return False
            superseded = False
            try:
                if not self._plan_primary_recovery():
                    return False
                if any(
                    task.time <= datetime.now()
                    and (
                        task.type in (TaskTypes.SHIFT_ON, TaskTypes.SHIFT_OFF)
                        or any(room.startswith("dorm") for room in task.plan)
                    )
                    for task in task_view(self.tasks, TaskScope.DISPATCH, self.op_data)
                ):
                    superseded = True
                    return False
            finally:
                if not superseded:
                    self.tasks.extend(
                        task
                        for task in due_fills
                        if not any(queued is task for queued in self.tasks)
                    )
            if due_fills:
                return False
        had_tasks = len(self.tasks)
        _, _, reserved_names, reserved_slots = self._dorm_recovery_reservations(
            self.tasks
        )
        try_add_release_dorm(
            {},
            None,
            op_data,
            self.tasks,
            empty_only=True,
            reserved_names=reserved_names,
            reserved_slots=reserved_slots,
        )
        return len(self.tasks) > had_tasks

    def scene(self) -> int:
        scene = super().scene()
        if (
            scene == Scene.INDEX
            and getattr(getattr(self, "task", None), "type", None)
            == TaskTypes.RUN_ORDER
        ):
            # 本次跑单从登录页进入基建时已经过首页。
            self.refresh_connecting = True
        if reminder := getattr(self, "_monthly_card_reminder", None):
            reminder.observe(scene, self.recog)
        return scene

    def _can_continue_staffing(self):
        """总览仅接续已初始化的换班及无需操作地图的调度收尾。"""
        if (
            self._initial_mood_read_pending()
            or getattr(self, "_startup_run_order_check_pending", False)
            or getattr(self, "_initial_staffing_pending", False)
            or getattr(self, "_emergency_startup_pending", False)
            or "train" in getattr(self, "_initial_mood_refresh_rooms", ())
            or any(
                getattr(t, "execution_failure", None)
                or getattr(t, "arrangement_failures", None)
                for t in self.tasks
            )
        ):
            return False
        if self.task is None:
            return not self.planned or (self.todo_task and self.collect_notification)
        if self.task.type == TaskTypes.NOT_SPECIFIC and not (
            self.task.meta_data or self.task.plan
        ):
            # 宿舍排序后的规划唤醒没有换班名单，也不操作地图。
            return True
        return bool(
            self.task.plan
            and self.task.type in ORDINARY_ARRANGEMENT_TYPES | {TaskTypes.FIAMMETTA}
            and not getattr(self.task, "run_order_restore_pending", False)
        )

    def transition(self) -> None:
        if "_order_return_unresolved" in self.__dict__:
            self._return_after_order_countdown()
            return
        if getattr(self, "_recycling_pending", None):
            if (
                self._recycling_pending.get("recorded")
                or self.scene() == Scene.MATERIEL
            ):
                self._finish_recycling_collection()
                return
            self._recycling_pending = None
        scene = self.scene()
        if (
            scene == Scene.INFRA_MAIN
            or scene == Scene.INFRA_ARRANGE
            and overview_tab(self.recog.img)
        ) and self._can_continue_staffing():
            resume = scene == Scene.INFRA_ARRANGE
            with staffing_session(self, dispatch=True, resume=resume):
                return self.infra_main(from_overview=resume)
        if scene == Scene.INFRA_MAIN:
            return self.infra_main()
        elif scene == Scene.INFRA_TODOLIST:
            return self.todo_list()
        elif scene == Scene.RIIC_OPERATOR_SELECT:
            self.tap_element("confirm_blue")
        elif scene in self.waiting_scene:
            self.waiting_solver()
        else:
            if scene in CLUE_RECEIPT_SCENES:
                pending = [
                    task
                    for task in self.tasks
                    if getattr(task, "clue_receipt_pending", False)
                    and getattr(task, "execution_failure", None)
                ]
                if pending:
                    observation = self._clue_receipt_observation()
                    for task in pending:
                        self._resume_clue_receipt(task, observation)
            self.scene_graph_navigation(Scene.INFRA_MAIN)
            self.last_room = ""
            logger.debug("重设上次房间为空")

    def handle_error(self, force=False, *, idle_deadline: datetime | None = None):
        if config.stop_mower.is_set():
            raise MowerExit
        recover_base_scene(self)
        if self.error or force:
            now = datetime.now()
            preserved_ids = retain_mastery_backup_tasks(
                self.tasks, self.__dict__.setdefault("waiting_group_shifts", [])
            )
            for task in self.tasks:
                if has_pending_roommate_readback(task):
                    preserved_ids.add(id(task))
                if getattr(task, "run_order_restore_pending", False):
                    task.prepare_run_order_restoration()
            if self._emergency_active():
                for task in self.tasks:
                    if (
                        task.type == TaskTypes.RUN_ORDER
                        and task.meta_data
                        and hasattr(task, "emergency_original_roster")
                        and task.time < now - timedelta(minutes=15)
                    ):
                        task.plan = copy.deepcopy(task.emergency_original_roster)
                        task.meta_data = ""
                        task.time = now
                        logger.warning("过期跑单停止插拔，保留原临时驻员恢复")
            # 如果没有任何时间小于当前时间的任务才生成空任务
            if (
                self.find_next_task(now) is None
                and self.find_next_task(task_type=TaskTypes.SKILL_UPGRADE) is None
            ):
                logger.debug("由于出现错误情况，生成一次空任务来执行纠错")
                self.tasks.append(SchedulerTask())
            # 普通任务超过 15 分钟时重建排班；关键预约不因别的房间失败丢失。
            preserved = {
                TaskTypes.SKILL_UPGRADE,
                TaskTypes.SWAP_SUPPORT,
                TaskTypes.REFRESH_TIME,
                TaskTypes.SWITCH_PRODUCT,
                TaskTypes.FIAMMETTA,
            }
            future_preserved = (
                {
                    TaskTypes.RUN_ORDER,
                    TaskTypes.FURNITURE,
                    TaskTypes.DEPOT,
                    TaskTypes.CLUE,
                    TaskTypes.WORKSHOP,
                }
                | MANUAL_TASK_TYPES
                | MAINTENANCE_TASK_TYPES
            )
            if any(
                t.time < now - timedelta(minutes=15)
                and t.type not in preserved
                and id(t) not in preserved_ids
                and not getattr(t, "strict_mood_limit", False)
                and not hasattr(t, "emergency_original_roster")
                and not getattr(t, "run_order_restore_pending", False)
                and not getattr(t, "group_shift_expected", {})
                and not getattr(t, "backup_shift_active", False)
                and not getattr(t, "execution_failure", None)
                and not getattr(t, "execution_retained", False)
                and not getattr(t, "replacement_check", None)
                and not getattr(t, "maintenance_preparation_pending", False)
                and getattr(t, "maintenance_start", None) is None
                for t in self.tasks
            ):
                logger.info(
                    "检测到执行超过15分钟的任务，重建普通排班并保留关键预约与未来显式任务"
                )
                self.tasks = [
                    t
                    for t in self.tasks
                    if t.type in preserved
                    or id(t) in preserved_ids
                    or getattr(t, "strict_mood_limit", False)
                    or (t.type in future_preserved and t.time > now)
                    or hasattr(t, "emergency_original_roster")
                    or getattr(t, "run_order_restore_pending", False)
                    or getattr(t, "group_shift_expected", {})
                    or getattr(t, "backup_shift_active", False)
                    or getattr(t, "execution_failure", None)
                    or getattr(t, "execution_retained", False)
                    or getattr(t, "replacement_check", None)
                    or getattr(t, "maintenance_preparation_pending", False)
                    or getattr(t, "maintenance_start", None) is not None
                ]
                # 清队后补立即空任务——队列只剩远期专精重检时，让下一次
                # run() 走正常 planned 分支重读心情/换班/跑单，而不是睡到远期任务开始
                logger.debug("清队后补立即空任务，下一轮走正常流程重读心情/换班/跑单")
                self.tasks.append(SchedulerTask())
        else:
            now = datetime.now()
            wake_at = now + timedelta(hours=2.5)
            if idle_deadline is not None and now < idle_deadline:
                wake_at = min(wake_at, idle_deadline)
            if self.find_next_task(wake_at) is None:
                logger.debug("%s 前没有其他可派发任务，生成空任务", wake_at)
                self.tasks.append(SchedulerTask(time=wake_at))
        return True

    def _initial_fia_uses_backup(self, task):
        return (
            getattr(task, "initial_fia", False)
            and not self._emergency_frozen()
            and any(
                room.startswith("dorm")
                for backup in self.op_data.backup_plans
                for room in backup.plan
            )
        )

    def _initial_fia_plan(self):
        """在副表副本上选充能名单，充能地点沿用实读宿舍。"""
        data = self.op_data
        if self._emergency_frozen():
            return self.check_fia()
        fia = data.operators.get("菲亚梅塔")
        if not fia or not fia.current_room.startswith("dorm") or fia.current_index < 0:
            return None, None
        if not self._initial_fia_uses_backup(self.task):
            targets, _ = self.check_fia()
            return targets, fia.current_room

        projected = copy.deepcopy(data, {id(data.eval_model): data.eval_model})
        projected._projection_now = datetime.now()
        seen = {tuple(projected.plan_condition)}
        while True:
            selection = self._evaluate_backup_selection(projected)
            conditions = selection.conditions
            if conditions == projected.plan_condition:
                break
            if tuple(conditions) in seen:
                logger.warning("副表条件循环，跳过初始充能")
                return None, None
            seen.add(tuple(conditions))
            if error := projected.swap_plan(
                conditions, refresh=True, backup_group=selection.group_id
            ):
                logger.warning("副表预演失败，跳过初始充能：%s", error)
                return None, None
        planned = projected.operators.get(fia.name)
        if not planned or not planned.room.startswith("dorm"):
            return None, None
        if any(name not in data.operators for name in planned.replacement):
            logger.warning("副表充能名单含未观测干员，跳过初始充能")
            return None, None
        return planned.replacement, fia.current_room

    def plan_fia(self):
        if getattr(self.task, "fia_return_queued", False):
            self.skip()
            return
        if getattr(self.task, "initial_fia", False):
            fia_plan, fia_room = self._initial_fia_plan()
        else:
            fia_plan, fia_room = self.check_fia()
        if fia_room is None or fia_plan is None:
            return
        refreshed = self._refresh_fia_candidate_moods(fia_plan)
        if refreshed and self._initial_fia_uses_backup(self.task):
            updated, room = self._initial_fia_plan()
            if not updated or room != fia_room or not set(updated).issubset(fia_plan):
                logger.info("补读心情后充能名单或宿舍变更，跳过本次充能")
                return
            fia_plan = updated
        configured_full = self._fia_targets_all_full(fia_plan)
        fallback = self._emergency_fia_fallback(fia_plan)
        if fallback is not None:
            self._refresh_fia_candidate_moods(fallback)
            fia_plan = self._emergency_fia_fallback(fia_plan) or []
            logger.info(
                "自动救急：配置的充能干员已满心情，按心情选择正常主班：%s",
                "、".join(f"[[operator:{name}]]" for name in fia_plan) or "暂无候选",
                extra={"log_agents": list(fia_plan)},
            )
        if self._fia_targets_all_full(fia_plan) or (not fia_plan and configured_full):
            logger.info("菲亚充能目标均已满心情，跳过本次充能")
            return
        target = self.op_data.select_fiammetta_target(
            fia_plan, rescue_fallback=fallback is not None
        )
        if target:
            self.tasks.append(
                SchedulerTask(
                    time=self.task.time,
                    task_type=TaskTypes.FIAMMETTA,
                    task_plan={fia_room: [target, "菲亚梅塔"]},
                    meta_data=target,
                    initial_fia=getattr(self.task, "initial_fia", False),
                )
            )
            self.tasks[-1].emergency_fia_fallback = fallback is not None
            charge = self.tasks[-1]
            operator = self.op_data.operators[target]
            if self._emergency_frozen():
                charge.fia_restore_actual_room = True
            # 只记录回班意图，确认充能并恢复原班后再安排提前回班。
            if (
                not self._emergency_frozen()
                and operator.is_high()
                and not operator.room.startswith("dorm")
                and (operator.is_resting() or not operator.current_room)
            ) or any(
                task.type == TaskTypes.SHIFT_ON
                and any(target in row for row in task.plan.values())
                for task in task_view(self.tasks, TaskScope.REPLAN)
            ):
                charge.fia_return_target = target
                charge.fia_return_time = self.task.time + timedelta(seconds=1)
        else:
            logger.info("肥鸭充能干员不足，请添加更多干员！")
            fia_threshold = 0.9 if config.conf.fia_fool else config.conf.fia_threshold
            retry = SchedulerTask(
                time=self.task.time + timedelta(hours=24 * (1 - fia_threshold) / 2),
                task_type=TaskTypes.FIAMMETTA,
            )
            retry.fia_retry_after = retry.time
            self.tasks.append(retry)
            self.tasks.sort(
                key=lambda task: (
                    bool(getattr(task, "execution_failure", None)),
                    task.time,
                )
            )

    def _queue_fia_return(self):
        """原班恢复后独立保留已确认充能所要求的回班。"""
        target = getattr(self.task, "fia_return_target", None)
        if (
            not target
            or not getattr(self.task, "fia_charge_confirmed", False)
            or getattr(self.task, "fia_return_queued", False)
        ):
            return
        from arknights_mower.utils.scheduler_task import (
            _native_return,
            rebalance_closing_dorm_slots,
        )

        operator = self.op_data.operators.get(target)
        if operator is None:
            return
        members = (
            self.op_data.shift_group_members(operator.group)
            if operator.group
            else [target]
        )
        plan = {}
        projected = self.op_data.project_arrangements([])
        _native_return(projected, plan, members)
        projected.commit_group_shifts(projected.arrangement_group_transitions(plan))
        rebalance_closing_dorm_slots(projected, plan, members)
        if not plan:
            return
        task = SchedulerTask(
            time=self.task.fia_return_time,
            task_plan=plan,
            task_type=TaskTypes.SHIFT_ON,
        )
        task.fia_return_target = target
        task.fia_return_time = task.time
        task.execution_retained = True
        self.tasks.append(task)
        self.task.fia_return_queued = True
        logger.info("肥鸭充能及原班恢复完成，保留回班安排：%s", plan)

    def _prepare_fia_return(self, task):
        """充能回班不再等待普通恢复计时，明确回满要求仍须满足。"""
        target = getattr(task, "fia_return_target", None)
        if (
            not target
            or getattr(task, "mood_physical_started", False)
            or getattr(task, "group_shift_expected", {})
        ):
            return
        from arknights_mower.utils.group_recovery import (
            group_recovery_deadline,
            observed_recovery_deadline,
            recovery_mood_complete,
        )

        operator = self.op_data.operators.get(target)
        if operator is None:
            return
        now = datetime.now()
        required, deadline = (
            group_recovery_deadline(self.op_data, operator.group, now=now)
            if operator.group
            else ([target] if operator.rest_in_full else [], None)
        )
        conf = self.op_data.runtime_conf or config.conf
        capped = (
            operator.group in self.op_data.group_recovery_return_time
            and conf.group_mood_gap_max_extra_wait_hours > 0
        )
        unknown = [
            name
            for name in required
            if not recovery_mood_complete(
                self.op_data, self.op_data.operators[name], now
            )
            and observed_recovery_deadline(self.op_data, name, now) is None
            and (self.op_data.operators[name].rest_in_full or not capped)
        ]
        if unknown:
            raise GroupShiftBlocked(
                recovery_names=unknown, recovery_reason="充能回班成员的有效恢复观测"
            )
        task.time = max(
            task.fia_return_time,
            deadline
            if deadline is not None and deadline > now
            else task.fia_return_time,
        )

    def _fia_targets_all_full(self, names):
        return bool(names) and all(
            scheduling_mood_reaches(self.op_data, name, 24) for name in names
        )

    def _refresh_fia_candidate_moods(self, names):
        """补读候选心情，同房只读一次。返回是否进房取得了新观测。"""
        if getattr(self.op_data, "mood_calculation_enabled", False):
            for name in names:
                self.op_data.calculated_mood(name)
            return False
        rooms = {}
        for name in names:
            op = self.op_data.operators[name]
            room = op.current_room
            if (
                room
                and op.current_index >= 0
                and (
                    op.need_to_refresh(r=room)
                    or (op.is_working() and op.depletion_rate == 0)
                )
            ):
                rooms.setdefault(room, set()).add(op.current_index)
        for room, indexes in rooms.items():
            self.enter_room(room)
            self.get_agent_from_room(room, sorted(indexes))
            self.back()
        return bool(rooms)

    @staticmethod
    def _unstarted_fia_charge(task, plan):
        return (
            task.type == TaskTypes.FIAMMETTA
            and bool(task.meta_data)
            and len(plan) == 1
            and next(iter(plan.values())) == [task.meta_data, "菲亚梅塔"]
            and not task.retains_execution
            and not getattr(task, "mood_physical_started", False)
            and not getattr(task, "fia_charge_confirmed", False)
            and not getattr(task, "emergency_original_roster", None)
        )

    def _queue_initial_fia(self):
        """初始化实测满心情后优先充能，沿用目标筛选与原班恢复。"""
        if getattr(self, "_initial_fia_checked", False):
            return False
        self._initial_fia_checked = True
        for task in self.tasks:
            if getattr(task, "initial_fia", False):
                task.initial_fia = False
        targets, room = self.check_fia()
        fia = self.op_data.operators.get("菲亚梅塔")
        if (
            fia is None
            or (dorm_candidate_mood(self.op_data, fia.name) or 0) < 24
            or not fia.current_room.startswith("dorm")
            or fia.current_index < 0
        ):
            return False
        # 已启用的副表可能撤下了菲亚梅塔，启动实读后还可能切回原表。
        if (not targets or not room) and (
            self._emergency_frozen() or not self.op_data.backup_plans
        ):
            return False
        existing = [task for task in self.tasks if task.type == TaskTypes.FIAMMETTA]
        if any(task.retains_execution for task in existing):
            return False
        # 防呆延期不在初始化时强行重试。
        if any(
            getattr(task, "fia_retry_after", datetime.min) > datetime.now()
            for task in existing
        ):
            return False
        if any(task.plan for task in existing):
            now = datetime.now()
            for index, task in enumerate(self.tasks):
                if task.type != TaskTypes.FIAMMETTA or not task.plan or task.time > now:
                    continue
                task.initial_fia = True
                if self._unstarted_fia_charge(
                    task, task.plan
                ) and self._initial_fia_uses_backup(task):
                    # 重新选人时不能沿用旧目标的回班安排。已开始的充能与归位保留原任务。
                    self.tasks[index] = SchedulerTask(
                        time=task.time, task_type=TaskTypes.FIAMMETTA, initial_fia=True
                    )
            return any(getattr(task, "initial_fia", False) for task in self.tasks)
        task = existing[0] if existing else SchedulerTask(task_type=TaskTypes.FIAMMETTA)
        task.time = datetime.now()
        task.initial_fia = True
        self.tasks[:] = [
            queued for queued in self.tasks if queued.type != TaskTypes.FIAMMETTA
        ]
        self.tasks.append(task)
        logger.info("初始化确认菲亚梅塔心情已满，优先执行充能任务")
        return True

    def _refresh_fiammetta_task(self, ready_at):
        """读到新的回满时间后更新充能预约，保留正在执行的充能／回岗任务。"""
        if self._initial_mood_read_pending():
            return
        if ready_at is None:
            self.tasks[:] = [
                task
                for task in self.tasks
                if task.retains_execution
                or task.type != TaskTypes.FIAMMETTA
                or task.plan
                or task is self.task
            ]
            return
        for task in task_view(self.tasks, TaskScope.REPLAN):
            if (
                task.type == TaskTypes.FIAMMETTA
                and not task.plan
                and task is not self.task
            ):
                task.time = max(ready_at, getattr(task, "fia_retry_after", ready_at))

    def craft_material(self):
        first_task = self.task
        if (
            first_task.type == TaskTypes.WORKSHOP
            and not first_task.plan
            and self._read_missing_workshop_moods(refresh=True)
        ):
            try_workshop_tasks(self.op_data, self.tasks)
        restore_plan = {}
        last_agent = None
        processed_agents = set()
        try:
            while True:
                try:
                    agent = self._craft_material(restore_plan)
                    if agent is not None:
                        last_agent = agent
                        processed_agents.add(agent)
                except MowerExit:
                    raise
                except Exception as e:
                    last_agent = None
                    save_exception(e)
                    logger.exception("工厂任务失败: %s", e)
                    break
                # 后续任务按对象身份移除；首个任务在恢复成功后完成收尾。
                if self.task is not first_task:
                    self.tasks[:] = [t for t in self.tasks if t is not self.task]
                if first_task.type != TaskTypes.WORKSHOP or first_task.plan:
                    break
                next_task = self._next_workshop_task(first_task)
                if next_task is None:
                    break
                logger.info(f"连续加工，直接切换至{next_task.meta_data}")
                self.task = next_task
        finally:
            self.task = first_task

        if restore_plan and (
            len(restore_plan) > 1 or restore_plan["factory"] != [last_agent]
        ):
            try:
                logger.info("本轮加工结束，统一恢复干员位置")
                if self.agent_arrange(restore_plan, get_time=True) is False:
                    return
            except MowerExit:
                raise
            except Exception as e:
                save_exception(e)
                logger.exception("加工后恢复干员失败: %s", e)
                return
        if processed_agents:
            if (
                first_task.type == TaskTypes.WORKSHOP
                and not first_task.plan
                and first_task.meta_data in processed_agents
            ):
                # 已完成的加工不再占用任务预约，其他临近任务继续保留。
                self.tasks[:] = [t for t in self.tasks if t is not first_task]
            self.op_data.refresh_idle_dorm_search(
                reason="加工结束后复核恢复需求", names=processed_agents
            )
            if not self._plan_dorm_recovery(scan_moods=False):
                self.plan_metadata()

    def _next_workshop_task(self, first_task):
        # 每次交接重新检查队列，兼容新增/删除任务和专精换人保护。
        tasks = getattr(self, "tasks", [])
        op_data = getattr(self, "op_data", None)
        protect_priority_tasks(tasks, op_data=op_data, recog=staffing_recognizer(self))
        pending = sorted(
            (
                task
                for task in task_view(tasks, TaskScope.DISPATCH, op_data)
                if task is not first_task
            ),
            key=lambda task: task.time,
        )
        if not pending:
            return None
        task = pending[0]
        if (
            task.type == TaskTypes.WORKSHOP
            and not task.plan
            and task.time <= datetime.now()
        ):
            return task
        return None

    def _craft_material(self, restore_plan):
        task = self.task
        from arknights_mower.utils.workshop_automation import workshop_task_snapshot

        snapshot = workshop_task_snapshot(task)
        if snapshot is None:
            logger.info("加工配置已更新，跳过旧的自动加工任务")
            return
        from arknights_mower.utils.workshop_limits import (
            workshop_candidate_mood,
            workshop_material_block_reason,
            workshop_operator_block_reason,
        )

        setting = next(
            (item for item in snapshot.settings if item.operator == task.meta_data),
            None,
        )
        if setting is None:
            logger.info(f"{task.meta_data}不在加工站配置中，调人前跳过")
            return
        if not setting.enabled:
            logger.info(f"{task.meta_data}加工站任务被禁用，调人前跳过")
            return
        operator = self.op_data.operators.get(task.meta_data)
        mood = workshop_candidate_mood(self.op_data, task.meta_data)
        reason = workshop_operator_block_reason(
            self.op_data,
            task.meta_data,
            getattr(self, "tasks", []),
            current_task=task,
            require_known_mood=config.conf.workshop_auto_active
            and setting.source == "mastery",
        ) or workshop_material_block_reason(
            task.meta_data, setting.items, get_inventory_counts(), mood
        )
        if reason:
            logger.info(f"{task.meta_data}加工跳过：{reason}")
            return
        self.enter_room("factory")
        previous_restore_plan = copy.deepcopy(restore_plan)
        if "factory" not in restore_plan:
            restore_plan["factory"] = [
                row["agent"]
                for row in self.get_agent_from_room("factory")
                if row["agent"]
            ] or [task.meta_data]
            # 原本无人时沿用单次加工行为，首位加工干员作为最终留驻干员。
        agent_room = operator.current_room if operator is not None else ""
        agent_index = operator.current_index if operator is not None else -1
        logger.debug(f"本轮加工前工厂干员: {restore_plan['factory']}")
        logger.debug(f"当前加工干员位置: {agent_room}")
        if (
            restore_plan["factory"]
            and task.meta_data not in restore_plan["factory"]
            and agent_room
            and agent_room != "factory"
            and agent_index >= 0
        ):
            restore_plan.setdefault(
                agent_room, ["Current"] * len(self.op_data.plan[agent_room])
            )[agent_index] = task.meta_data
        previous_selection_target = getattr(self, "_workshop_selection_target", None)
        self._workshop_selection_target = task.meta_data
        previous_handoff = getattr(self, "_workshop_room_handoff", False) is True
        self._workshop_room_handoff = True
        try:
            if not (
                previous_restore_plan and agent_room == "factory" and agent_index == 0
            ):
                if self.agent_arrange({"factory": [task.meta_data]}) is False:
                    return
        except WorkshopSelectionBlocked as reason:
            restore_plan.clear()
            restore_plan.update(previous_restore_plan)
            self.back_to_infrastructure()
            logger.info(f"{task.meta_data}加工跳过：{reason}")
            return
        finally:
            self._workshop_selection_target = previous_selection_target
            self._workshop_room_handoff = previous_handoff
        if self.generate_product(task.meta_data, snapshot=snapshot) is False:
            raise RuntimeError("加工执行失败，停止本轮连续换人")
        deer_first = config.conf.workshop_auto_active and any(
            setting.operator == "九色鹿" for setting in snapshot.settings
        )
        if config.conf.workshop_auto_active and (
            not snapshot.is_current() or deer_first
        ):
            # A confirmed batch advances the recipe generation. Continue with
            # remaining mood instead of waiting for the normal fresh-task gate.
            if deer_first:
                try_workshop_tasks(
                    self.op_data, self.tasks, minimum_mood=0, completed_task=task
                )
            else:
                try_workshop_tasks(self.op_data, self.tasks, minimum_mood=0)
        return task.meta_data

    @log_mood_calculation("基建调度")
    def infra_main(self, *, from_overview=False):
        """从基建首页或已确认的进驻总览派发任务。"""
        self._discard_legacy_mood_control_tasks()
        if getattr(self.op_data, "mood_calculation_enabled", False):
            from arknights_mower.utils.calculated_mood import sync_dispatch_model

            synced = sync_fiammetta_recovery(self.op_data, self.tasks)
            sync_dispatch_model(self.op_data, already_synced=synced)
            finish_mood_calculation()
        if not from_overview and self.find("control_central") is None:
            self.back()
            return
        if not self._prepare_infra_dispatch():
            return True
        if self.task is not None:
            return self._dispatch_infra_task()
        if not self.planned:
            return self._plan_infra_tasks()
        if not self.todo_task:
            return self._run_infra_todos()
        if not self.collect_notification:
            return self._collect_infra_notification()
        return self.handle_error()

    def _prepare_infra_dispatch(self) -> bool:
        """复核队列和启动状态。需要下一轮重新选择任务时返回 False。"""
        self._sync_task_queue()
        if self._observe_failed_arrangement_confirmation():
            self.skip()
            return False
        if getattr(self.task, "execution_failure", None) and not getattr(
            self.task, "execution_failure", {}
        ).get("manufacture_staffing_wait"):
            self.task = None
        if not self._product_switching_enabled():
            self._discard_product_switches()
        self._initialize_startup_facilities()
        if self._reconcile_initial_staffing() and getattr(self.task, "type", None) in (
            TaskTypes.RELEASE_DORM,
            TaskTypes.FILL_DORM,
        ):
            # 初始化前选中的清退可能已由主班轮休接管。
            self._protect_priority_tasks()
            self.task = self.find_next_task(datetime.now())
        self._hold_empty_manufacture_switches()
        if self.task is not None and getattr(self.task, "execution_failure", None):
            self.task = self.find_next_task()
            if self.task is not None and self.task.time > datetime.now():
                self.task = None
        if self.task is not None and self.task.type == TaskTypes.SWITCH_PRODUCT:
            # 到期换班先收敛最终阵容，再由该任务执行前置切产物。
            # 独立切换仍留在队列，收敛或换班失败不能丢失其执行责任。
            product_room = parse_product_task_meta(self.task.meta_data)[0]
            due = [
                task
                for task in self.tasks
                if task.type
                in (
                    TaskTypes.SHIFT_ON,
                    TaskTypes.SHIFT_OFF,
                    TaskTypes.EXHAUST_OFF,
                    TaskTypes.SELF_CORRECTION,
                    TaskTypes.RE_ORDER,
                )
                and task.plan
                and task.time <= datetime.now()
                and not getattr(task, "strict_mood_limit", False)
                and not getattr(task, "exhaust_support", False)
                and not getattr(task, "product_shift_locked", False)
                and not getattr(task, "backup_shift_active", False)
                and (
                    product_room in task.plan
                    or self._products_after_arrangement(task.plan)[0].get(product_room)
                    != self.op_data.products.get(product_room)
                )
            ]
            ready = [
                task for task in due if not getattr(task, "execution_failure", None)
            ]
            if ready:
                self.task = min(ready, key=lambda task: task.time)
            elif due:
                rooms = set().union(*(task.plan for task in due))
                rooms.add(parse_product_task_meta(self.task.meta_data)[0])
                self._retain_failed_task(
                    self.task, "等待到期换班确认最终产物", sorted(rooms)
                )
                self.skip()
                return False
        initial_fia_pending = any(
            getattr(task, "initial_fia", False) for task in self.tasks
        )
        if initial_fia_pending:
            self._protect_priority_tasks()
            candidate = next(
                iter(task_view(self.tasks, TaskScope.DISPATCH, self.op_data)), None
            )
            if (
                candidate is not None
                and candidate.time <= datetime.now()
                and getattr(candidate, "initial_fia", False)
            ):
                self.task = candidate
        if (
            getattr(self, "_emergency_startup_pending", False)
            # 初始充能只在实读完成后入队；等待充能结果不再阻挡独立任务。
            and not (
                initial_fia_pending and getattr(self, "_initial_fia_checked", False)
            )
            and not (
                self._emergency_continuation_checkpoint() is not None
                and self.task is not None
                and not self.task.plan
                and self.task.type
                in MANUAL_TASK_TYPES
                | MAINTENANCE_TASK_TYPES
                | {
                    TaskTypes.CLUE,
                    TaskTypes.CLUE_PARTY,
                    TaskTypes.DEPOT,
                    TaskTypes.FURNITURE,
                    TaskTypes.MAA_MALL,
                }
            )
        ) and not (
            getattr(self.task, "strict_mood_limit", False)
            or getattr(self.task, "initial_fia", False)
            or any(task is self.task for task in self._startup_priority_tasks())
        ):
            if self.task is not None:
                # 保留旧安排供实读后重算，但不让它反复派发或挡住独立任务。
                self.task.startup_observation_pending = True
            self.skip()
            return False
        return True

    def _dispatch_infra_task(self):
        if getattr(self.task, "run_order_restore_pending", False):
            self.task.prepare_run_order_restoration()
        # Navigation/reconnection may have consumed the margin since run().
        # Recheck at a safe boundary, before any staff arrangement has started.
        self._protect_priority_tasks()
        blocked_orders = blocked_run_order_ids(
            self.tasks, getattr(self, "op_data", None)
        )
        from arknights_mower.utils.group_recovery import mood_limit_release_yields

        if (
            self.task.time > datetime.now()
            or id(self.task) in blocked_orders
            or not any(task is self.task for task in self.tasks)
            or (
                self.tasks
                and self.tasks[0] is not self.task
                and not mood_limit_release_yields(
                    self.op_data, self.tasks[0], self.task
                )
                and (
                    getattr(self.tasks[0], "emergency_takeover", False)
                    or getattr(self.tasks[0], "strict_mood_limit", False)
                    or getattr(self.tasks[0], "initial_fia", False)
                    or (
                        self.tasks[0].type == TaskTypes.RUN_ORDER
                        and id(self.tasks[0]) not in blocked_orders
                        or config.conf.mastery_enabled
                        and self.tasks[0].type == TaskTypes.SWAP_SUPPORT
                    )
                )
                and (
                    self.task.retains_execution or self.tasks[0].time <= datetime.now()
                )
            )
        ):
            self.task = None
            self.skip()
            return True
        if (
            self.task.type in (TaskTypes.CLUE_PARTY, TaskTypes.CLUE)
            and getattr(self.task, "credit_shop_continuation", None) is None
            and (resume_time := self._clue_flow_resume_time()) is not None
        ):
            # 执行前再次检查，覆盖旧存档及被其他任务拖延的线索任务。
            self.task.time = resume_time
            logger.info(
                "临近 04:00 刷新，线索任务延后至 %s",
                resume_time,
                extra={"log_group": "clue"},
            )
            self.task = None
            self.skip()
            return True
        if not self._emergency_frozen() and not getattr(
            self.task, "initial_fia", False
        ):
            from arknights_mower.utils.group_recovery import mood_limit_group_return

            returning = mood_limit_group_return(self.op_data, self.task, self.tasks)
            if returning is not None:
                self.task = returning
        # 进基建后可能因初始化或纠错重新选中到期跑单。
        self._check_run_order_dispatch()
        product_tasks = []
        remove_current_task = True
        arrangement_deferred = False
        completed_task = None
        inserting_order = self.task.type == TaskTypes.RUN_ORDER and bool(
            self.task.meta_data
        )
        try:
            departure_ready = self._prepare_ordinary_departure(self.task)
            finish_mood_calculation()
            if not departure_ready:
                # 副表或心情变化已取消普通下班需求，重新规划尚未开始的整批安排。
                self.planned = False
            elif getattr(self.task, "replacement_check", None):
                remove_current_task = run_replacement_check(self, self.task)
                self.skip(["todo_task", "collect_notification"])
            elif self.task.meta_data == RESUME_META or (
                getattr(self.task, "emergency_recovery_release", False)
                and not getattr(self.task, "emergency_staffing", False)
            ):
                if self._emergency_active():
                    self._emergency_tick()
            elif self.task.type == TaskTypes.SKILL_UPGRADE:
                from arknights_mower.solvers.mastery import run_mastery_task

                self._run_mastery_with_recovery(run_mastery_task)
                from arknights_mower.utils.workshop_automation import (
                    restore_if_no_plans,
                )

                restore_if_no_plans()
            elif self.task.type == TaskTypes.SWAP_SUPPORT:
                from arknights_mower.solvers.mastery import run_swap_support

                self._run_mastery_with_recovery(run_swap_support)
            elif self.task.type == TaskTypes.FURNITURE:
                from arknights_mower.solvers.furniture import FurnitureDismantler
                from arknights_mower.utils.furniture_task import (
                    FurnitureNavigationError,
                )

                try:
                    FurnitureDismantler(self).run()
                except (MowerExit, FurnitureNavigationError, ConnectionError):
                    raise
                except Exception:
                    # 保护失败、识别异常及提交结果不明都只执行一次。
                    # 先移除再交给通用异常记录，避免下一轮重跑同一任务。
                    self.tasks[:] = [t for t in self.tasks if t is not self.task]
                    raise
            elif self.task.type == TaskTypes.SWITCH_PRODUCT:
                batch_cutoff = datetime.now()
                product_tasks = [
                    task
                    for task in self.tasks
                    if task.type == TaskTypes.SWITCH_PRODUCT
                    and task.time <= batch_cutoff
                    and not getattr(task, "execution_failure", None)
                ]
                self.switch_base_products(product_tasks)
                # 批量切换自行移除已完成任务；失败目标保留原任务。
                remove_current_task = False
            elif (
                self.task.plan
                or getattr(self.task, "group_shift_transitions", {})
                or getattr(self.task, "group_shift_expected", {})
            ):
                get_time = False
                if TaskTypes.SHIFT_OFF == self.task.type or (
                    self.task.type in (TaskTypes.SELF_CORRECTION, TaskTypes.RE_ORDER)
                    or (
                        self.task.type in (TaskTypes.NOT_SPECIFIC, TaskTypes.FILL_DORM)
                        and any(room.startswith("dorm") for room in self.task.plan)
                    )
                ):
                    # 纠偏／迁移／补床都可能更换单回目标；完成后以实际
                    # 读到的床位时间重建派生回班。
                    get_time = True
                if (
                    config.conf.run_order_grandet_mode.back_to_index
                    and TaskTypes.RUN_ORDER == self.task.type
                    and self.task.meta_data
                    and not self.refresh_connecting
                    and config.conf.run_order_buffer_time > 0
                    # 首页往返之外，还要在确认时刻前完成进站、校时和选人。
                    and datetime.now()
                    + timedelta(
                        seconds=45,
                        minutes=estimate_work_minutes(self.task.meta_data),
                    )
                    < self._run_order_confirm_at()
                ):
                    logger.info("跑单前返回主界面以保持登录状态")
                    self.back_to_index()
                    self.refresh_connecting = True
                    return
                self.refresh_connecting = False
                if self.task.type in (
                    TaskTypes.SHIFT_OFF,
                    TaskTypes.SHIFT_ON,
                    TaskTypes.EXHAUST_OFF,
                    TaskTypes.RE_ORDER,
                    TaskTypes.SELF_CORRECTION,
                ):
                    if (
                        getattr(self.task, "preferred_replacement_restore", False)
                        and not self.task.retains_execution
                        and not any(
                            getattr(self.task, flag, False)
                            for flag in (
                                "mood_physical_started",
                                "backup_shift_active",
                                "group_shift_expected",
                                "product_shift_locked",
                            )
                        )
                    ):
                        from arknights_mower.utils.replacement_coordination import (
                            coordination_reservations,
                            preferred_replacement_restore,
                            replacement_dependencies,
                        )

                        protected, slots = coordination_reservations(
                            self.op_data, self.tasks, self.task
                        )
                        protected.update(
                            self._protected_facility_names(include_configured=False)
                        )
                        for pending in self.tasks:
                            if (
                                pending is not self.task
                                and pending.type == TaskTypes.EXHAUST_OFF
                                and pending.time <= datetime.now()
                            ):
                                protected.update(
                                    replacement_dependencies(
                                        self.op_data, pending.meta_data.split(",")
                                    )
                                )
                        self.task.plan = preferred_replacement_restore(
                            self.op_data, _is_mastery_busy, protected, slots
                        )
                        if not self.task.plan:
                            self.tasks[:] = [
                                t for t in self.tasks if t is not self.task
                            ]
                            self.skip()
                            return True
                    if unstarted_product_wait(self.task):
                        # 依赖解除后重新复核整条准备流程；尚未派发时仍保留清理保护。
                        self.task.execution_retained = False
                        self.task.__dict__.pop("product_shift_waiting", None)
                    self._refresh_coordination_support(self.task)
                    self._prepare_correction_recovery(self.task)
                    self._prepare_group_shift(self.task)
                    self._prepare_shift_cycle(self.task)
                    if self.task.time > datetime.now():
                        self.tasks.sort(key=lambda pending: pending.time)
                        self.task = None
                        self.skip()
                        return True
                    self._defer_conflicting_product_shift_slots(self.task)
                    if getattr(self.task, "execution_failure", None):
                        self.skip()
                        return True
                    if (
                        getattr(self.task, "initial_staffing", False)
                        and not getattr(self.task, "derived_correction_started", False)
                        and not hasattr(self.task, "initial_staffing_idle_members")
                    ):
                        from arknights_mower.utils.recovery_execution import (
                            initial_idle_staffing_members,
                        )

                        self.task.initial_staffing_idle_members = (
                            initial_idle_staffing_members(
                                self.op_data, self.task, now=datetime.now()
                            )
                        )
                    if (
                        self.task.plan
                        and getattr(self.task, "exhaust_support", False)
                        and not self._coordination_commit_started(self.task)
                        and not self._coordination_support_valid(
                            self.task.plan, self.task.coordination_request_names
                        )
                    ):
                        if (
                            getattr(self.task, "ordinary_coordination", False)
                            and not getattr(self.task, "backup_shift_active", False)
                            and not getattr(self.task, "group_shift_expected", {})
                            and not self.task.retains_execution
                        ):
                            self.tasks[:] = [
                                t for t in self.tasks if t is not self.task
                            ]
                        else:
                            self._retain_failed_task(
                                self.task,
                                "替班交接条件已经变化",
                                list(self.task.plan),
                            )
                        self.skip()
                        return True
                    self._switch_products_before_arrangement(self.task)
                    self._activate_shift_backup(self.task)
                    self._prepare_group_shift(self.task, remember_targets=True)
                    get_time |= getattr(self.task, "backup_shift_active", False)
                    get_time |= any(room.startswith("dorm") for room in self.task.plan)
                if self.task.type == TaskTypes.RELEASE_DORM:
                    result, get_time = self.arrange_release_dorm()
                    arrangement_deferred = result is False
                else:
                    arrangement_deferred = (
                        self._arrange_with_shift_refresh_rules(self.task, get_time)
                        is False
                    )
                if not arrangement_deferred:
                    arrangement_deferred = not self._complete_group_shift(self.task)
                if not arrangement_deferred:
                    self.task.backup_shift_active = False
                if arrangement_deferred:
                    # 已处理的工作房间从原任务移除；副表覆盖的宿舍也会从
                    # 原任务移除。仅在还有未覆盖的宿舍时保留原任务续行。
                    remove_current_task = not self.task.plan
                    self.skip()
                elif get_time:
                    generated_tasks = []
                    if not self.backup_plan_solver(
                        generated_tasks=generated_tasks,
                    ):
                        self.plan_metadata()
                    else:
                        logger.info("排班表切换已在缓存中收敛为单次最终任务")
                if not arrangement_deferred and getattr(
                    self.task, "product_switched_before_arrangement", False
                ):
                    self._refresh_orders_after_product_switch()
                if not arrangement_deferred and TaskTypes.RE_ORDER == self.task.type:
                    self.skip()
            # 如果任务名称包含干员名,则为动态生成的
            elif self.task.type == TaskTypes.FIAMMETTA:
                self.plan_fia()
            elif self.task.type == TaskTypes.WORKSHOP:
                self.craft_material()
            elif (
                self.task.meta_data.split(",")[0] in agent_list
                and self.task.type == TaskTypes.EXHAUST_OFF
            ):
                remove_current_task = self.overtake_room() is not False
            elif self.task.type == TaskTypes.CLUE_PARTY:
                remove_current_task = self._run_clue_flow() is not False
            elif self.task.type == TaskTypes.CLUE:
                # 手动触发的会客室任务，与定时触发走同一条路径
                remove_current_task = self._run_clue_flow() is not False
            elif self.task.type == TaskTypes.REFRESH_TIME:
                self.plan_run_order(self.task.meta_data)
                self.skip(["todo_task", "collect_notification"])
            elif self.task.type == TaskTypes.DEPOT:
                self.仓库扫描()
            elif self.task.type in MANUAL_TASK_TYPES:
                from arknights_mower.solvers.manual_tasks import run_manual_task

                remove_current_task = run_manual_task(self, self.task)
                self.skip()
            elif self.task.type == TaskTypes.NOT_SPECIFIC:
                pass
            if getattr(self.task, "execution_failure", None):
                remove_current_task = False
            if remove_current_task:
                completed_task = self.task
                resolve_mastery_backup_tasks(self.tasks, (completed_task,))
                self.tasks[:] = [t for t in self.tasks if t is not self.task]
                self._refresh_deferred_product_reservations()
                self._prune_order_read_log_cohorts()
                self._prune_rescue_staffing_logs()
            if (
                not arrangement_deferred
                and self.tasks
                and self.tasks[0].type in [TaskTypes.SHIFT_ON]
            ):
                self.backup_plan_solver()
        except RunOrderMissed as e:
            # 漏单结束本次插拔；新订单使用正常读单流程，不保留失效时间。
            self.tasks[:] = [task for task in self.tasks if task is not self.task]
            self._queue_order_refresh(e.room)
            self.skip()
            self.back_to_infrastructure()
        except OrderReturnUnresolved:
            self.skip()
        except RunOrderConfirmationUnresolved as e:
            self._retain_run_order_restoration(failure=str(e))
            self.skip()
            self.back_to_infrastructure()
        except TrainingObservationError as e:
            self.task.mastery_observation_pending = True
            self._retain_failed_task(self.task, str(e), ["train"])
            self.skip()
            self.back_to_infrastructure()
        except MoodArrangementChanged:
            self.tasks[:] = [task for task in self.tasks if task is not self.task]
            self.planned = False
            self._refresh_deferred_product_reservations()
            self.back_to_infrastructure()
        except RoomArrangementDeferred as e:
            task = self.task
            attempts = (
                getattr(task, "arrangement_retry_count", 0)
                if getattr(task, "arrangement_retry_room", None) == e.room
                else 0
            ) + 1
            if not hasattr(task, "arrangement_retry_due_at"):
                task.arrangement_retry_due_at = task.time
            task.arrangement_retry_room = e.room
            task.arrangement_retry_count = attempts
            if not (
                inserting_order and getattr(task, "run_order_restore_pending", False)
            ):
                isolate_room = (
                    e.room in task.plan
                    and self._is_ordinary_facility_arrangement(task)
                    and (
                        len(task.plan) > 1
                        or getattr(task, "arrangement_failures", None)
                    )
                )
                self._retain_failed_task(
                    task,
                    str(e),
                    [e.room],
                    arrangement_room=e.room if isolate_room else None,
                )
                if e.submitted_training_slot is not None:
                    task.execution_failure["submitted_training_slot"] = (
                        e.submitted_training_slot
                    )
                if e.training_selection_wait is not None:
                    task.execution_failure["training_selection_wait"] = (
                        e.training_selection_wait
                    )
                if isolate_room:
                    self._set_arrangement_dispatch(task)
            self.skip()
            self.back_to_infrastructure()
        except ProductSwitchFailed as e:
            pending = (
                [self.task]
                if self.task.type != TaskTypes.SWITCH_PRODUCT
                else [
                    task
                    for task in self.tasks
                    if task.type == TaskTypes.SWITCH_PRODUCT
                    and task.meta_data.split(",", 1)[0] in e.rooms
                ]
            )
            for task in pending:
                self._retain_failed_task(task, str(e), e.rooms)
            self.skip()
        except GroupShiftBlocked as e:
            self._suspend_group_shift(
                self.task,
                e.groups,
                predecessors=e.predecessors,
                recovery_names=e.recovery_names,
            )
            if e.log_reason:
                logger.info("挂起原定于 %s 的换班，%s", self.task.time, e.log_reason)
            else:
                logger.debug(str(e))
            # Suspended arrangements must not occupy the dispatch queue or
            # prevent the returning groups from receiving their tasks.
            self.plan_metadata()
            self.skip()
        except ProductSwitchPriorityDeferred as e:
            for task in product_tasks or [self.task]:
                task.execution_retained = True
            self._protect_priority_tasks()
            logger.info(str(e))
            self.skip()
        except ProductSwitchDeferred as e:
            pending_ids = {id(task) for task in self.tasks}
            deferred_tasks = [
                task for task in product_tasks or [self.task] if id(task) in pending_ids
            ]
            for task in deferred_tasks:
                reason = e
                if task.type == TaskTypes.SWITCH_PRODUCT and e.room_deferrals:
                    room = task.meta_data.split(",", 1)[0]
                    reason = next(
                        (item for item in e.room_deferrals if room in item.rooms),
                        None,
                    )
                    if reason is None:
                        continue
                if reason.ready_at is not None:
                    task.time = max(task.time, reason.ready_at)
                    logger.info("%s，按实测进度等待至 %s", reason, reason.ready_at)
                else:
                    task.product_shift_waiting = True
                    if reason.dependencies:
                        task.product_shift_predecessors = reason.dependencies
                    self._retain_failed_task(
                        task,
                        str(reason),
                        reason.rooms
                        or tuple(task.plan)
                        or (task.meta_data.split(",", 1)[0],),
                        dependency=True,
                    )
            self._refresh_deferred_product_reservations()
            self.tasks.sort(
                key=lambda task: (
                    bool(getattr(task, "execution_failure", None)),
                    task.time,
                )
            )
            if self._unsubmitted_coordination(self.task):
                self._skip_during_handoff_wait()
            else:
                self.skip()
        except CreditShopIncomplete as e:
            self._retain_credit_shop_failure(self.task, e)
            self.skip()
        except FriendClueReceiptIncomplete as e:
            self._retain_clue_receipt_failure(self.task, e)
            self.skip()
        except (MowerExit, DeviceRecoveryError, SharedADBError) as error:
            self._fail_rescue_staffing_log(self.task, str(error))
            raise
        except Exception as e:
            save_exception(e)
            logger.exception(e)
            if (
                type(e) is ConnectionAbortedError
                or type(e) is AttributeError
                or type(e) is ConnectionError
            ):
                raise e
            else:
                pending = product_tasks or [self.task]
                for task in pending:
                    if inserting_order and getattr(
                        task, "run_order_restore_pending", False
                    ):
                        logger.warning("跑单插拔中断，原任务立即转为恢复原驻员")
                    elif getattr(task, "replacement_check", None):
                        self._retain_failed_task(
                            task, str(e), [task.replacement_check["room"]]
                        )
                    elif (
                        task.plan
                        or task.type == TaskTypes.SWITCH_PRODUCT
                        or task.type in MANUAL_TASK_TYPES
                    ) and any(queued is task for queued in self.tasks):
                        rooms = task.plan or (
                            [task.meta_data.split(",", 1)[0]]
                            if task.type == TaskTypes.SWITCH_PRODUCT
                            else []
                        )
                        self._retain_failed_task(task, str(e), rooms)
                    elif (
                        task.type == TaskTypes.REFRESH_TIME
                        and isinstance(e, RecognizeError)
                        and str(e) == ORDER_PAGE_ENTRY_FAILURE
                        and task.meta_data
                        and any(queued is task for queued in self.tasks)
                    ):
                        # 独立刷新与换班收尾的读单使用相同的失败保留规则。
                        self._retain_failed_task(task, str(e), [task.meta_data])
                    elif not task.plan:
                        self.error = True
                self.skip()
        finally:
            self._product_batch_active = False
            self._prune_rescue_staffing_logs()
        self.task = None
        if self._emergency_active() and not getattr(
            self, "_emergency_startup_pending", False
        ):
            self._emergency_tick(completed_task=completed_task)
        if completed_task is not None and (
            getattr(completed_task, "initial_fia", False)
            and not any(getattr(task, "initial_fia", False) for task in self.tasks)
            or not arrangement_deferred
            and (
                completed_task.type == TaskTypes.RE_ORDER
                or getattr(completed_task, "exhaust_support", False)
                and getattr(completed_task, "ordinary_coordination", False)
                or completed_task.type == TaskTypes.SELF_CORRECTION
                and completed_task.meta_data == "副表内存收敛"
            )
        ):
            # 延期或重启可能已消费切表时的空任务；完成边界补回规划责任。
            # 复用已到期的空任务，远期回班不能代替立即正常规划。
            self._ensure_ordinary_planning_wake()
            self.skip()
            return True

    def _plan_infra_tasks(self):
        if self._emergency_active():
            self._emergency_tick()
            self.planned = True
            # 队列无可派发任务时沿用轮末空闲唤醒，按可执行的复查时间提前。
            if self.find_next_task() is None:
                next_read = None
                if (
                    self._emergency_active()
                    and self._emergency_continuation_checkpoint() is None
                ):
                    next_read = self.emergency_state.get("next_read")
                return self.handle_error(idle_deadline=next_read)
            return True
        try:
            # 如果有任何type 则会最后修正
            if not self._initial_mood_read_pending() and not self.no_pending_task(1):
                self.skip(["planned", "todo_task", "collect_notification"])
            else:
                # 缓存过期才复核心情。缓存清零后 time_stamp 为空，会触发全量读取。
                if getattr(self, "defer_backup_plan_until_mood_read", False):
                    # 首次读取不生成主表纠错；副表确定后才按最终排班规划。
                    if not self._read_startup_moods():
                        # 跑单或训练换人进入临近窗口时，保留初始化门闸，
                        # 先让高优先级任务执行，下一轮继续剩余房间观测。
                        self.skip(["planned", "todo_task", "collect_notification"])
                        return True
                    self.defer_backup_plan_until_mood_read = False
                    if self._queue_initial_fia():
                        self.skip()
                        return True
                    self.backup_plan_solver()
                    self.queue_product_switches()
                    # 先执行副表差异、产物切换或扫描恢复出的训练室任务，
                    # 避免普通纠错覆盖这些任务的明确安排。
                    if not self.no_pending_task(1):
                        self.skip(["planned", "todo_task", "collect_notification"])
                        return True
                    # 初始化可能只排出远期回班，仍按各项待办的时间要求继续调度。
                    if self._reconcile_initial_staffing() and not self.no_pending_task(
                        1
                    ):
                        self.skip(["planned", "todo_task", "collect_notification"])
                        return True
                    mood_result = self.agent_get_mood(skip_dorm=True, read_rooms=False)
                else:
                    mood_result = self.agent_get_mood(skip_dorm=True)
                # 初始化完成后恢复正常规划。
                self.defer_backup_plan_until_mood_read = False
                if mood_result is not None:
                    self.skip(["planned", "todo_task", "collect_notification"])
                    return True
                self.run_order_solver()
                self.plan_solver()
        except OrderReturnUnresolved:
            return
        except (MowerExit, DeviceRecoveryError):
            raise
        except Exception as e:
            save_exception(e)
            logger.exception(e)
            if (
                type(e) is ConnectionAbortedError
                or type(e) is AttributeError
                or type(e) is ConnectionError
            ):
                raise e
            else:
                self.error = True
        self.planned = True

    def _run_infra_todos(self):
        if (
            (self.enable_party or getattr(config.conf, "should_run_mower_mall", False))
            and (
                self.last_clue is None
                or datetime.now() - self.last_clue > timedelta(hours=1)
            )
            and self.no_pending_task(3)
            and self._clue_flow_resume_time() is None
            and not (
                self.enable_party
                and any(
                    getattr(task, "clue_receipt_pending", False) for task in self.tasks
                )
            )
        ):
            clue_started_at = datetime.now()
            try:
                clue_result = (
                    self.clue_new() if self.enable_party else self._run_clue_shop()
                )
            except CreditShopIncomplete as e:
                task = SchedulerTask(time=clue_started_at, task_type=TaskTypes.CLUE)
                self.tasks.append(task)
                self._retain_credit_shop_failure(task, e)
                self.last_clue = datetime.now()
            except FriendClueReceiptIncomplete as e:
                task = SchedulerTask(time=clue_started_at, task_type=TaskTypes.CLUE)
                self.tasks.append(task)
                self._retain_clue_receipt_failure(task, e)
            else:
                if clue_result is not False:
                    self.last_clue = datetime.now()
        drone_room = self.drone_room
        pauses = getattr(self, "_routine_drone_pauses", {})
        pause = pauses.get(drone_room)
        if (
            drone_room is not None
            and drone_room not in self.op_data.run_order_rooms
            and not self._confirmed_empty_manufacture_room(drone_room)
            and (pause is None or pause.can_recheck())
            and (
                self.drone_time is None
                or self.drone_time
                < datetime.now() - timedelta(hours=config.conf.drone_interval)
            )
            and self.no_pending_task(2)
        ):
            if pause is not None:
                pause.checked_roster = pause.observed_roster
            self.drone(drone_room, routine=True)
            if drone_room not in pauses:
                self.drone_time = datetime.now()
                logger.info(f"记录本次无人机使用时间为:{self.drone_time}")
        if self.no_pending_task(2) and (
            self.reload_time is None
            or self.reload_time < datetime.now() - timedelta(hours=config.conf.maa_gap)
        ):
            self.reload()
            logger.info(f"记录本次补货时间为:{datetime.now()}")
        self.todo_task = True

    def _collect_infra_notification(self):
        if self.no_pending_task(1):
            if self.collect_recycling():
                return
            notification = detector.infra_notification(self.recog.img)
            if notification is None:
                self.sleep(1)
                notification = detector.infra_notification(self.recog.img)
            if notification is not None:
                self.tap(notification)
        self.collect_notification = True

    def translate_room(self, room):
        translations = {
            "room": lambda parts: f"B{parts[1]}0{parts[2]}",
            "dormitory": lambda parts: f"{parts[1]}层宿舍",
            "contact": lambda parts: "办公室",
            "central": lambda parts: "控制中枢",
            "factory": lambda parts: "加工站",
            "meeting": lambda parts: "会客室",
            "train": lambda parts: "训练室",
            "recycle": lambda parts: "回收站",
        }

        for keyword, translation_func in translations.items():
            if keyword in room:
                parts = room.split("_")
                return translation_func(parts)

        return room

    def _log_arrangement(self, description, *, task=None, plan=None, log_group=None):
        """只读记录已有任务或尚未入队的安排，不参与规划或派发。"""
        agents = []
        if task is not None:
            snapshot = build_task_presentation(task, self.op_data)
            if not snapshot["title"]:
                snapshot["title"] = (
                    task.meta_data
                    if isinstance(task.meta_data, str) and task.meta_data
                    else task.display_name
                )
            header = f"{description}「{snapshot['title']}」，执行时间 {task.time}"
            if (
                not snapshot["rooms"]
                and isinstance(task.meta_data, str)
                and task.meta_data
                and not snapshot["targets"]
            ):
                if task.type == TaskTypes.SWITCH_PRODUCT:
                    room, target = parse_product_task_meta(task.meta_data)
                    product = (
                        MANUFACTURE_PRODUCTS[target].name
                        if target in MANUFACTURE_PRODUCTS
                        else TRADE_PRODUCTS[target].strategy_name
                    )
                    snapshot["targets"].append(
                        {
                            "id": room,
                            "label": f"{facility_label(room, self.op_data)} → {product}",
                        }
                    )
                elif task.meta_data not in snapshot["title"]:
                    if task.type == TaskTypes.WORKSHOP:
                        agents.append(task.meta_data)
                        header += f"，目标干员：[[operator:{task.meta_data}]]"
                    else:
                        header += f"，任务目标：{task.meta_data}"
        else:
            snapshot = {
                "title": description,
                "rooms": [
                    {
                        "id": room,
                        "label": facility_label(room, self.op_data),
                        "agents": list(agents),
                    }
                    for room, agents in plan.items()
                ],
                "backups": [],
                "targets": [],
                "actions": [],
            }
            header = description
        snapshot["header"] = header
        logger.info(
            format_task_log_message(snapshot, header),
            extra={"log_task": snapshot, "log_agents": agents, "log_group": log_group},
        )

    def _train_mastery_active(self) -> bool:
        """训练室是否受专精管理：自动专精生效，且 DB 有 active 计划或队列有专精任务。

        队列重启后可能没补回来，DB 为准；队列补队覆盖「idle 计划即将排」的竞态窗口。
        """
        if not config.conf.mastery_enabled:
            return False
        try:
            from arknights_mower.utils.mastery_db import get_active_plan

            if get_active_plan() is not None:
                return True
        except Exception:
            pass
        return any(
            task.type in (TaskTypes.SKILL_UPGRADE, TaskTypes.SWAP_SUPPORT)
            for task in self.tasks
        )

    def _train_protected(self) -> bool:
        """复用可靠的空闲保护深读；缺少当前观察时按协助位保守保护。"""
        if not config.conf.mastery_enabled:
            return False
        state = getattr(self, "train_room_state", None)
        # 空闲房间的保护结论来自本次可靠的两槽读取和技能深读。此时不能再用
        # op_data 中的旧协助位推断保护，否则专精已结束仍会把训练位锁作替班。
        if (
            getattr(state, "state", None) == "empty"
            and getattr(state, "slots_read", False) is True
            and getattr(state, "slots_reliable", False) is True
            and getattr(state, "read_failed", False) is not True
            and self._training_observation_matches(state)
        ):
            return getattr(state, "protected", False) is True
        return self.op_data.get_train_support() in ("逻各斯", "艾丽妮")

    def _training_observation_matches(self, state) -> bool:
        """两槽观察必须仍对应实际缓存，换人后的旧空闲观察不能继续放行。"""
        observed = (
            getattr(state, "support_slot", ""),
            getattr(state, "train_slot", ""),
        )
        occupants = [
            op for op in self.op_data.operators.values() if op.current_room == "train"
        ]
        return len(occupants) == sum(bool(name) for name in observed) and all(
            op.current_index in (0, 1) and observed[op.current_index] == op.name
            for op in occupants
        )

    def _training_replacement_allowed(self, operator) -> bool:
        """可靠观察允许未被专精接管的训练室岗位参与普通替班。"""
        if operator.current_room != "train":
            return False
        if any(
            slot.agent == operator.name for slot in self.op_data.plan.get("train", [])
        ):
            return False
        state = getattr(self, "train_room_state", None)
        if not (
            config.conf.mastery_enabled
            and getattr(state, "state", None)
            in ("empty", "training", "waiting_collect")
            and getattr(state, "slots_read", False) is True
            and getattr(state, "slots_reliable", False) is True
            and getattr(state, "read_failed", False) is not True
            and operator.current_index not in self._protected_training_slots()
            and self._training_observation_matches(state)
        ):
            return False
        return True

    def _suppress_train_correction(self, fix_plan: dict) -> None:
        """纠错使用统一训练室保护范围。"""
        if "train" in fix_plan and not config.conf.mastery_enabled:
            self.train_room_state = None
        if self._suppress_facility_arrangement(fix_plan):
            self._notify_train_correction_skipped()

    def _evaluate_backup_selection(self, data=None):
        """副表条件和驻员过滤共用当前训练室保护判断。"""
        if data is None:
            data = self.op_data
        data.training_scheduling_protected = bool(self._protected_training_slots())
        return data.evaluate_backup_selection()

    def _protected_training_slots(self):
        """专精接管的岗位不参与普通排班；开启跟随时保留协助位。"""
        if not config.conf.mastery_enabled:
            return set()
        state = getattr(self, "train_room_state", None)
        protected = (
            self._train_mastery_active()
            or self._train_protected()
            or any(
                getattr(state, field, False) is True
                for field in (
                    "locked",
                    "protected",
                    "read_failed",
                    "amiya_form_waiting",
                )
            )
            or getattr(state, "slots_read", False) is True
            and getattr(state, "slots_reliable", False) is not True
        )
        if not protected:
            return set()
        if getattr(state, "amiya_form_waiting", False) is True:
            return {0, 1}
        return {1} if config.conf.assistant_follows_schedule else {0, 1}

    def _protected_training_names(self, *, include_configured=True):
        """换班可排除配置岗位成员；替班禁用只取实际训练室驻员。"""
        slots = self._protected_training_slots()
        return {
            op.name
            for op in self.op_data.operators.values()
            if op.current_room == "train"
            and op.current_index in slots
            or include_configured
            and op.room == "train"
            and op.index in slots
        }

    def _protected_facility_names(self, *, include_configured=True):
        """返回训练室及本轮停用回收站在对应判断中的保护名单。"""
        names = self._protected_training_names(include_configured=include_configured)
        if getattr(self, "_recycle_unavailable", False) is True:
            names.update(
                op.name
                for op in self.op_data.operators.values()
                if op.room == "recycle" or op.current_room == "recycle"
            )
        return names

    def _disable_recycling(self):
        """一级回收站的两人安排只告警一次，本轮运行不再操作该设施。"""
        if getattr(self, "_recycle_unavailable", False) is True:
            return
        self._recycle_unavailable = True
        logger.warning(
            "一级回收站仅有一个岗位，但排班配置了两名干员；"
            "本轮运行跳过回收站的读取、收取和换人，其他设施继续调度。"
            "请将回收站排班改为一人或升级设施，重新启动后再检查。"
        )

    def _suppress_facility_arrangement(self, plan: dict) -> bool:
        """排除受保护设施及相关驻员，保留其他房间的安排。"""
        notify_training = self._suppress_train_arrangement(plan)
        if (
            getattr(self.op_data, "recycle_capacity", 2) == 1
            and len(plan.get("recycle", ())) > 1
        ):
            self._disable_recycling()
        if getattr(self, "_recycle_unavailable", False) is not True:
            return notify_training
        plan.pop("recycle", None)
        protected = self._protected_facility_names(include_configured=False)
        for room, names in list(plan.items()):
            for index, name in enumerate(names):
                actual = self.op_data.get_current_operator(room, index)
                if name in protected or actual is not None and actual.name in protected:
                    names[index] = "Current"
            if all(name == "Current" for name in names):
                del plan[room]
        return notify_training

    def _suppress_train_arrangement(
        self, fix_plan: dict, *, rescue_staffing=False
    ) -> bool:
        """排除被接管的训练岗位与实际驻员，其他岗位继续换班。"""
        slots = self._protected_training_slots()
        if not slots:
            return False
        protected = self._protected_training_names(include_configured=False)
        removed = "train" in fix_plan and slots == {0, 1}
        for room, names in list(fix_plan.items()):
            changed = False
            for index, name in enumerate(names):
                actual = self.op_data.get_current_operator(room, index)
                if (
                    room == "train"
                    and index in slots
                    or name in protected
                    or actual is not None
                    and actual.name in protected
                ):
                    if (
                        rescue_staffing
                        and name != "Current"
                        and (actual is None or actual.name != name)
                    ):
                        self._emergency_record_training_recheck(room, index, name)
                    names[index] = "Current"
                    changed = True
            if changed and all(name == "Current" for name in names):
                del fix_plan[room]
        return (
            removed
            and not self._train_mastery_active()
            and (
                self._train_protected()
                or getattr(getattr(self, "train_room_state", None), "protected", False)
                is True
            )
        )

    def _notify_train_correction_skipped(self) -> None:
        """训练室受保护导致纠错跳过 → 发节流提醒邮件（⑤ protected，key=协助位:训练位）。

        复用 ⑤ 类型与其 key 约定（铁律 8 通知共 8 类）；与 mastery_reader 的
        _notify_protected（mower 无法开始训练）同 key 去重——同一受保护组合至多一封。
        """
        from arknights_mower.utils.email import send_message
        from arknights_mower.utils.mastery_db import should_notify

        current = self.op_data.get_current_room("train", True)
        support = current[0] if current and current[0] else "未知"
        train_slot = current[1] if current and len(current) > 1 and current[1] else "空"
        key = f"{support}:{train_slot}"
        if should_notify("protected", key):
            msg = (
                f"训练室受保护（协助位 {support}，训练位 {train_slot}），"
                "为保留当前训练位干员的专精减半效果，排班纠错已跳过该训练室。"
                "如需更换训练位干员，请先确认放弃减半效果，再手动清空训练室协助位的减半干员；"
                "mower 下次进入训练室确认保护解除后恢复换人。"
            )
            send_message(msg, subject="训练室受保护，已跳过排班纠错", level="WARNING")

    def _find_workshop_recipe(self, tab, candidates, *, ranked, reject, can_scan):
        """扫描当前页签；有优先级时记住候补所在页，返回前重新确认。"""
        active = dict.fromkeys(candidates)
        observed = {}
        previous = None
        page = 0

        def scroll():
            self.swipe_noinertia(
                (0.5 * self.recog.w, 0.9 * self.recog.h), (0, -700), interval=1
            )

        def visible_recipes(rows):
            visible = {}
            for name, box, valid in rows:
                if name not in active:
                    continue
                if valid:
                    visible[name] = box
                    if not ranked:
                        break
                else:
                    reject(name)
                    del active[name]
                    observed.pop(name, None)
                    visible.pop(name, None)
            return visible

        while active and can_scan():
            rows = self.item_list()
            visible = visible_recipes(rows)
            if visible and not ranked:
                return next(iter(visible.items()))
            for name in visible:
                observed.setdefault(name, page)

            preferred = next(iter(active), None)
            if preferred in visible:
                return preferred, visible[preferred]
            names = tuple(name for name, _, _ in rows)
            logger.debug(f"[workshop-scan] tab={tab} page={page} current_scan={names}")
            if not active or preferred in observed or names == previous:
                break
            previous = names
            scroll()
            page += 1

        target = next((name for name in active if name in observed), None)
        if target is None or not can_scan():
            return None
        if target in visible:
            return target, visible[target]

        # 只保存页码。返回候补所在页后，以当前画面确认名称、可用状态和点击位置。
        self.tap(scale_point(self.recog, FORMULA_TABS["芯片"]), interval=0.2)
        self.tap(scale_point(self.recog, FORMULA_TABS[tab]), interval=0.2)
        for _ in range(observed[target]):
            if not can_scan():
                return None
            scroll()
        if can_scan():
            visible = visible_recipes(self.item_list())
            for name in active:
                if name in visible:
                    return name, visible[name]
        return None

    def generate_product(self, agent: str, *, task=None, snapshot=None):
        """
        Process materials in a factory with specified operators
        Args:
            agent: List of operators that need two production cycles
        """

        from arknights_mower.utils.workshop_automation import (
            restore_if_no_plans,
            workshop_task_snapshot,
        )
        from arknights_mower.utils.workshop_config import workshop_lock
        from arknights_mower.utils.workshop_limits import (
            batch_delta,
            batch_limit,
            blocked_workshop_recipes,
            deer_batch_limit,
            deer_recipe_ready,
            recipe_quantities,
            reject_workshop_recipe,
            workshop_candidate_mood,
        )
        from arknights_mower.utils.workshop_mood import mood_cost, operator_mood_rules

        try:
            if snapshot is None:
                snapshot = workshop_task_snapshot(task)
            if snapshot is None or not snapshot.is_current():
                return
            settings = snapshot.settings
            is_9colored = agent == "九色鹿"
            deer_page_changed = object()

            def deer_gap():
                for attempt in range(3):
                    if attempt:
                        self.sleep()
                        self.recog.update()
                        if self.factory_scene() != Scene.FACTORY_DASHBOARD:
                            return deer_page_changed
                    causality = self.digit_reader.get_deer_causality(self.recog.gray)
                    if causality is not None:
                        return 40 - causality
                logger.error("九色鹿因果数字模板匹配失败，停止加工")
                return None

            operator_setting = next((s for s in settings if s.operator == agent), None)
            if operator_setting is None:
                logger.info(f"当前干员{agent}不在加工站配置中")
                return
            manual_selection = operator_setting.source == "manual" and not is_9colored
            from arknights_mower.utils.workshop_recipes import manual_elite_recipe_order
            from arknights_mower.utils.workshop_recommendation import (
                scope_workshop_items,
            )

            item_list = scope_workshop_items(
                agent, operator_setting.items, workshop_formula
            )
            if not item_list:
                logger.info(f"{agent}没有符合材料范围的加工配置，跳过")
                return
            operator = self.op_data.operators[agent]
            mood = workshop_candidate_mood(self.op_data, agent)
            mood_budget = max(0, min(24, mood)) if mood is not None else 0
            if mood_budget < 1:
                logger.info(f"{agent}心情不足1点，跳过加工任务")
                return
            if getattr(self.op_data, "mood_calculation_enabled", False):
                # 卡片下界只收紧预测，不写入房间实读或刷新观测时间。
                self.op_data.mood_model.moods[agent] = mood_budget
                self.op_data.mood_model.revision += 1
            restore_if_no_plans()
            if not snapshot.is_current():
                return
            mood_rules, mood_rules_known = operator_mood_rules(
                agent,
                assume_maximum=getattr(self.op_data, "mood_calculation_enabled", False),
            )
            unknown_cnt = 0
            inventory_data = get_inventory_counts()
            seen = set()
            group = defaultdict(dict)
            recipe_moods = {}
            for item in item_list:
                for name in item.item_names:
                    if name in seen:
                        logger.warning(
                            f"当前干员{agent}的加工站配置中存在重复材料{item.item_names}，以第一个设置为准"
                        )
                        continue
                    seen.add(name)
                    metadata = workshop_formula[name]
                    if is_9colored and metadata["apCost"] > 4:
                        logger.warning("跳过心情大于4消耗的材料")
                    else:
                        group[metadata["tab"]][name] = item
                        recipe_moods[name] = mood_cost(
                            name, metadata, mood_rules, mood_rules_known
                        )
            blocked_materials = set()
            gap = None

            def available_queue():
                rejected = blocked_workshop_recipes(inventory_data)
                queue = deque()
                for tab, entries in group.items():
                    eligible = {
                        name: setting
                        for name, setting in entries.items()
                        if name not in blocked_materials
                        and name not in rejected
                        and (
                            not is_9colored
                            or gap is None
                            or deer_recipe_ready(workshop_formula[name], gap)
                        )
                        and recipe_moods[name] <= mood_budget
                        and batch_limit(
                            name,
                            workshop_formula[name],
                            setting,
                            inventory_data,
                            operator=agent,
                        )
                        > 0
                    }
                    if not eligible:
                        continue
                    if is_9colored:
                        queue.append((tab, (next(iter(eligible)),)))
                        break
                    if manual_selection and tab == "精英材料":
                        eligible = tuple(
                            manual_elite_recipe_order(
                                eligible, workshop_formula, inventory_data
                            )
                        )
                    queue.append((tab, eligible))
                return queue

            tab_queue = available_queue()
            reset_scan = True
            if not tab_queue:
                logger.info(
                    f"{agent}当前心情{mood_budget:.2f}，没有可加工材料，跳过加工"
                )
                return
            tab_pos = {
                name: scale_point(self.recog, point)
                for name, point in FORMULA_TABS.items()
            }
            current_material = None
            current_name = None
            tasks = ["enter", "select", "process"]
            inf_material = "基建材料"
            deadline = datetime.now() + timedelta(minutes=5)

            def can_scan():
                return snapshot.is_current() and datetime.now() <= deadline

            def selection_log(name):
                quantities = recipe_quantities(name, workshop_formula[name])
                return {
                    "log_room": "factory",
                    "log_event": {
                        "type": "workshop-material",
                        "name": name,
                        "item": quantities[0] if quantities else name,
                    },
                }

            def reject_visible_recipe(name):
                reject_workshop_recipe(name, inventory_data)
                blocked_materials.add(name)
                logger.info(f"检测到{name}不满足条件，跳过", extra=selection_log(name))

            while tasks:
                if not snapshot.is_current():
                    break
                if datetime.now() > deadline:
                    raise Exception("循环运行时间超过 5 分钟，可能卡死")
                scene = self.factory_scene()
                if tasks[0] == "open_formula" and scene in (
                    Scene.FACTORY_ROOM,
                    Scene.INFRA_MAIN,
                ):
                    tasks[0] = "select"
                if scene == Scene.UNKNOWN:
                    unknown_cnt += 1
                    if unknown_cnt > 5:
                        unknown_cnt = 0
                        self.back_to_infrastructure()
                        self.enter_room("factory")
                        if tasks[0] == "open_formula":
                            tasks[0] = "select"
                    else:
                        self.sleep()
                elif scene == Scene.CONNECTING:
                    self.sleep()
                elif self.find("arrange_check_in") or self.find(
                    "arrange_check_in_small"
                ):
                    self.tap(scale_point(self.recog, CONFIRM_OPERATOR), interval=0.5)
                elif scene == Scene.FACTORY_DASHBOARD:
                    if tasks[0] == "enter":
                        if is_9colored:
                            observed_gap = deer_gap()
                            if observed_gap is deer_page_changed:
                                continue
                            gap = observed_gap
                            if gap is None:
                                return
                            logger.debug(f"初次记录九色鹿技能差值{gap}")
                        del tasks[0]
                    elif tasks[0] == "select":
                        if is_9colored:
                            observed_gap = deer_gap()
                            if observed_gap is deer_page_changed:
                                continue
                            gap = observed_gap
                            if gap is None:
                                return
                            tab_queue = available_queue()
                            if not tab_queue:
                                logger.info(
                                    "九色鹿当前因果阶段没有可加工材料，结束加工"
                                )
                                break
                        self.tap(scale_point(self.recog, OPEN_FORMULA), interval=0.5)
                        tasks[0] = "open_formula"
                    elif tasks[0] == "open_formula":
                        # 点击后迟到的工作台帧只继续现有观察，不重复输入或读因果。
                        pass
                    else:
                        add_btn = (self.recog.w * 0.84, self.recog.h * 0.4)
                        inventory_data = get_inventory_counts()
                        batch_count = batch_limit(
                            current_name,
                            current_material,
                            group[current_material["tab"]][current_name],
                            inventory_data,
                            operator=agent,
                        )
                        if batch_count == 0:
                            tasks.insert(0, "select")
                            tab_queue = available_queue()
                            reset_scan = True
                            continue
                        ap_cost = current_material["apCost"]
                        material_tab = current_material["tab"]
                        per_craft_mood = recipe_moods[current_name]
                        batch_count = min(
                            batch_count, int(mood_budget // per_craft_mood)
                        )
                        if batch_count == 0:
                            blocked_materials.add(current_name)
                            tasks.insert(0, "select")
                            tab_queue = available_queue()
                            reset_scan = True
                            continue
                        is_crit = ap_cost == 4 and material_tab == "精英材料"
                        if is_9colored:
                            mood = (
                                mood_budget
                                if getattr(
                                    self.op_data, "mood_calculation_enabled", False
                                )
                                else self.op_data.operators[agent].mood
                            )
                            observed_gap = deer_gap()
                            if observed_gap is deer_page_changed:
                                continue
                            gap = observed_gap
                            if gap is None:
                                return
                            logger.debug(f"九色鹿技能差值{gap}")
                            if gap > 40:
                                logger.error("识别九色鹿阈值出错拉!任务停止")
                                return
                            if 0 <= gap < 5:
                                if mood >= 4:
                                    if not is_crit:
                                        tasks.insert(0, "select")
                                        tab_queue = available_queue()
                                        reset_scan = True
                                        logger.info(
                                            "检测到九色鹿即将暴击，即将切换成暴击用材料"
                                        )
                                        continue
                                else:
                                    logger.info("暴击心情不足，任务结束")
                                    tasks = []
                                    continue
                            if gap >= 5:
                                if is_crit:
                                    tasks.insert(0, "select")
                                    tab_queue = available_queue()
                                    reset_scan = True
                                    logger.info("切换成垫刀材料")
                                    continue
                            batch_count = (
                                1
                                if is_crit
                                else min(batch_count, deer_batch_limit(gap, ap_cost))
                            )
                        produce_btn = (self.recog.w * 0.88, self.recog.h * 0.88)
                        batch_count = int(batch_count)
                        output, _, costs = recipe_quantities(
                            current_name, current_material
                        )
                        product = {"name": current_name, "item": output}
                        logger.info(
                            f"[[operator:{agent}]]加工{current_name}：库存{inventory_data[output]}，"
                            f"上限{group[material_tab][current_name].self_upper_limit}，"
                            f"本批最多{batch_count}次",
                            extra={
                                "log_room": "factory",
                                "log_agents": [agent],
                                "log_event": {"type": "workshop-material", **product},
                            },
                        )
                        # The selected formula starts at one, as in the deer logic.
                        # Never use MAX: mood can allow more than the stock deficit.
                        for _ in range(batch_count - 1):
                            self.tap(add_btn, interval=0.1)
                        warning = self.find("factory_warning")
                        valid = self.item_valid()
                        if warning or not valid:
                            if not valid and not warning:
                                # Retain the rejection across workers with the same stock.
                                reject_workshop_recipe(current_name, inventory_data)
                                blocked_materials.add(current_name)
                                tasks.insert(0, "select")
                                tab_queue = available_queue()
                                reset_scan = True
                                logger.info("检测到当前材料用完，切换其他材料")
                                continue
                            tasks = []
                            logger.info("检测到干员心情见底或材料不足，任务结束")
                            if not getattr(
                                self.op_data, "mood_calculation_enabled", False
                            ):
                                self.op_data.operators[agent].mood = 0
                                self.op_data.operators[
                                    agent
                                ].time_stamp = datetime.now()
                                self.op_data.operators[agent].mood_is_prediction = True
                            continue
                        batches = batch_count
                        mood_event_id = str(uuid4())
                        mood_delta = {agent: -batches * per_craft_mood}
                        submission_attempted = False
                        try:
                            # Only submission holds the config lock; result reads don't.
                            with workshop_lock:
                                if not snapshot.is_current():
                                    break
                                if getattr(
                                    self.op_data, "mood_calculation_enabled", False
                                ):
                                    self.op_data.mood_model.begin_event(
                                        mood_event_id, mood_delta
                                    )
                                    if save_current_state() is False:
                                        self.op_data.mood_model.pending_events.pop(
                                            mood_event_id, None
                                        )
                                        raise RuntimeError(
                                            "加工前无法保存心情事件，取消本次提交"
                                        )
                                submission_attempted = True
                                self.tap(produce_btn, interval=2)
                            for _ in range(11):
                                if (
                                    self.factory_scene()
                                    == Scene.FACTORY_PRODUCT_COLLECT
                                ):
                                    break
                                self.sleep()
                            else:
                                raise ValueError("未确认加工完成")
                            self.recog.save_screencap("workshop")
                            delta = batch_delta(
                                current_name, current_material, batches, operator=agent
                            )
                            apply_workshop_inventory(delta)
                            if getattr(self.op_data, "mood_calculation_enabled", False):
                                self.op_data.mood_model.event(mood_event_id, mood_delta)
                                # 固定成本给出保守预测；条件减耗与返还留待正常读房校准。
                                save_current_state()
                        except Exception:
                            if submission_attempted:
                                uncertain = [output, *costs]
                                if current_material.get("goldCost"):
                                    uncertain.append("龙门币")
                                invalidate_workshop_inventory(
                                    uncertain, keep_last_confirmed=True
                                )
                                send_message(
                                    f"{agent}加工{current_name}后未能确认加工完成，"
                                    "已暂停相关材料的加工，请重新读取仓库。",
                                    subject="材料加工结果未确认",
                                    level="WARNING",
                                )
                            raise
                        # Finish Deer's current fodder/T4 cycle before replacing
                        # its bounded quota or dispatching prepared training.
                        finish_deer_cycle = is_9colored and not is_crit
                        if config.conf.mastery_enabled and not finish_deer_cycle:
                            from arknights_mower.utils.mastery_recommendation import (
                                auto_schedule_mastery_tasks,
                            )

                            try:
                                ready = auto_schedule_mastery_tasks(
                                    inventory=get_inventory_counts()
                                )
                                self._dispatch_scan_start_tasks(ready["scheduled"])
                            except MowerExit:
                                raise
                            except Exception:
                                logger.exception("加工库存已确认，但专精任务派发失败")
                        if config.conf.workshop_auto_active and not finish_deer_cycle:
                            from arknights_mower.utils.workshop_automation import (
                                update_workshop_config,
                            )

                            update_workshop_config()
                        logger.info(
                            f"[[operator:{agent}]]加工{current_name}完成{batches}次，"
                            "库存变化："
                            + "、".join(
                                f"{name}{change:+d}" for name, change in delta.items()
                            ),
                            extra={
                                "log_room": "factory",
                                "log_agents": [agent],
                                "log_event": {
                                    "type": "workshop-result",
                                    "product": product,
                                    "changes": [
                                        {"name": name, "delta": change}
                                        for name, change in delta.items()
                                    ],
                                },
                            },
                        )
                        inventory_data = get_inventory_counts()
                        blocked_materials.clear()
                        mood_budget = max(0, mood_budget - batches * per_craft_mood)
                        if is_9colored:
                            gap = None
                        if not getattr(self.op_data, "mood_calculation_enabled", False):
                            operator.mood = mood_budget
                            operator.time_stamp = datetime.now()
                            operator.mood_is_prediction = True
                        tab_queue = available_queue()
                        if not tab_queue:
                            logger.info(
                                f"{agent}当前心情{mood_budget:.2f}，已无可加工材料，结束加工"
                            )
                            break
                        tasks.insert(0, "select")
                        reset_scan = True
                elif scene == Scene.FACTORY_FORMULA:
                    if tasks[0] == "open_formula":
                        tasks[0] = "select"
                    if tasks[0] in ["enter", "process"]:
                        self.back()
                    else:
                        if reset_scan:
                            # 重新切换材料则重头开始
                            self.tap(tab_pos["芯片"], interval=0.2)
                            self.tap(tab_pos[inf_material], interval=0.2)
                            logger.debug("切换到基建材料页")
                            reset_scan = False
                        if not tab_queue:
                            logger.info("没有任何材料满足条件，任务结束")
                            tasks = []
                            continue
                        tab, candidates = tab_queue.popleft()
                        self.tap(tab_pos[tab], interval=0.2)
                        logger.info(f"开始检索{tab}的材料")
                        selected = self._find_workshop_recipe(
                            tab,
                            candidates,
                            ranked=manual_selection and tab == "精英材料",
                            reject=reject_visible_recipe,
                            can_scan=can_scan,
                        )
                        if selected is not None:
                            current_name, pos = selected
                            current_material = workshop_formula[current_name]
                            logger.info(
                                f"检测到{current_name}满足条件，开始加工",
                                extra=selection_log(current_name),
                            )
                            self.tap(
                                (
                                    (pos[0][0] + pos[1][0]) / 2,
                                    (pos[0][1] + pos[1][1]) / 2,
                                ),
                                interval=0.5,
                            )
                            del tasks[0]
                        elif is_9colored and any(
                            name in blocked_materials for name in candidates
                        ):
                            tab_queue = available_queue()
                            reset_scan = True

                elif scene == Scene.FACTORY_PRODUCT_COLLECT:
                    self.recog.save_screencap("workshop")
                    self.back()
                elif scene == Scene.FACTORY_ROOM:
                    self.tap((self.recog.w * 0.1, self.recog.h * 0.95), 0.5)
                elif scene == Scene.INFRA_MAIN:
                    self.enter_room("factory")
                self.recog.update()
            self.back()
            self.back_to_infrastructure()
        except MowerExit:
            raise
        except Exception as e:
            save_exception(e)
            logger.exception(e)
            return False

    def _report_missed_order(self, room, remaining):
        if remaining is None:
            summary = "未确认出单"
            subject = "贸易站跑单结果未确认"
            logger.warning(
                "%s：%s 等待后未出现可收取订单",
                summary,
                room,
                extra={"archive_screenshots": True},
            )
        else:
            summary = "检测到漏单"
            subject = "贸易站漏单提醒"
            logger.error(
                "%s：%s 订单倒计时 %s 秒超出跑单窗口",
                summary,
                room,
                remaining,
                extra={"archive_screenshots": True},
            )
        save_exception(Exception(summary))
        room_label = self.translate_room(room) if room in base_room_list else str(room)
        send_message(
            f"{summary}：{room_label}。",
            subject=subject,
            level="WARNING",
            archive_screenshots=True,
            screenshot_source=getattr(self, "device", None),
        )
        self.reset_room_time(room)

    def _room_mood_signature(self, room):
        return tuple(
            sorted(
                (operator.name, operator.current_index, operator.time_stamp)
                for operator in self.op_data.operators.values()
                if operator.current_room == room
            )
        )

    def _initialize_startup_facilities(self):
        """进入基建后统一检查启动设施，沿用完整初始化及救急恢复顺序。"""
        if not getattr(self, "_state_restore_complete", True):
            return
        self._update_replan_pending = False
        self._check_startup_run_orders()
        if getattr(self, "_emergency_startup_pending", False):
            if (
                self.task is not None
                and self.task.type == TaskTypes.NOT_SPECIFIC
                and not self.task.plan
                and not self.task.meta_data
            ):
                self.tasks[:] = [task for task in self.tasks if task is not self.task]
                self.task = None
            self._emergency_startup()
            self._refresh_observed_recovery_tasks()
            if self._emergency_active() and not self._emergency_startup_pending:
                self._emergency_tick()
        elif "train" in getattr(self, "_initial_mood_refresh_rooms", ()):
            self._read_agent_mood(rooms={"train"} | set(self.op_data.run_order_rooms))

    @staticmethod
    def _merge_refresh_rules(left, right):
        drained = left[0] or right[0]
        active = [rule[1] for rule in (left, right) if rule[1][0]]
        rooms = (
            list(dict.fromkeys(room for _, targets in active for room in targets))
            if all(targets for _, targets in active)
            else []
        )
        return drained, [bool(active), rooms]

    def _capture_shift_refresh_rules(self, task, previous):
        """仅任务保留旧刷新规则，实际换人前不触发回调。"""
        rules = getattr(task, "backup_refresh_rules", {})
        for name, old in previous.items():
            current = (
                self.op_data.config.is_refresh_drained(name),
                self.op_data.config.is_refresh_trading(name),
            )
            if old != current or name in rules:
                rules[name] = self._merge_refresh_rules(
                    rules.get(name, (False, [False, []])), old
                )
        if rules:
            task.backup_refresh_rules = rules

    def _arrange_with_shift_refresh_rules(self, task, get_time):
        """旧规则只在本任务的实际换人期间生效，延期和失败均恢复配置值。"""
        rules = getattr(task, "backup_refresh_rules", {})
        try:
            for name, old in rules.items():
                op = self.op_data.operators.get(name)
                if op is None:
                    continue
                current = (
                    self.op_data.config.is_refresh_drained(name),
                    self.op_data.config.is_refresh_trading(name),
                )
                op.refresh_drained, op.refresh_order_room = self._merge_refresh_rules(
                    old, current
                )
            if getattr(task, "derived_correction", False):
                task.derived_correction_started = True
            if getattr(task, "backup_retention_admissions", ()) or getattr(
                task, "backup_retention_releases", ()
            ):
                task.backup_retention_started = True
            with log_parent_context(
                self._rescue_staffing_log_parent(task)
                if task is getattr(self, "task", None)
                else None
            ):
                return self.agent_arrange(task.plan, get_time)
        finally:
            for name in rules:
                op = self.op_data.operators.get(name)
                if op is not None:
                    op.refresh_drained = self.op_data.config.is_refresh_drained(name)
                    op.refresh_order_room = self.op_data.config.is_refresh_trading(name)

    def _exhaust_task_signatures(self, *, tasks=None):
        """动态用尽预约依赖生效岗位和组配置，不依赖临时驻员或心情读数。"""
        signatures = {}
        for task in task_view(self.tasks if tasks is None else tasks, TaskScope.REPLAN):
            if (
                task.type != TaskTypes.EXHAUST_OFF
                or task.plan
                or getattr(task, "backup_group_request", None)
            ):
                continue
            names = set(task.meta_data.split(","))
            for name in tuple(names):
                op = self.op_data.operators.get(name)
                if op is not None and op.group:
                    names.update(self.op_data.groups.get(op.group, []))
            members = []
            for name in sorted(names):
                op = self.op_data.operators.get(name)
                if op is None:
                    members.append((name, None))
                    continue
                slots = self.op_data.plan.get(op.room, [])
                facility = (
                    slots[op.index].facility if 0 <= op.index < len(slots) else None
                )
                members.append(
                    (
                        name,
                        op.room,
                        op.index,
                        op.group,
                        tuple(op.replacement),
                        op.is_high(),
                        op.exhaust_require,
                        op.workaholic,
                        op.rest_in_full,
                        op.lower_limit,
                        op.upper_limit,
                        facility,
                        self.op_data.products.get(op.room),
                    )
                )
            signatures[id(task)] = tuple(members)
        return signatures

    def _invalidate_changed_exhaust_tasks(self, previous, *, tasks=None):
        tasks = self.tasks if tasks is None else tasks
        current = self._exhaust_task_signatures(tasks=tasks)
        invalid = {
            task_id
            for task_id, signature in previous.items()
            if task_id in current and current[task_id] != signature
        }
        if invalid:
            tasks[:] = [task for task in tasks if id(task) not in invalid]
            if tasks is self.tasks:
                logger.info(
                    "副表生效后移除 %s 条配置已改变的动态用尽预约", len(invalid)
                )
            else:
                logger.debug("换班预演忽略 %s 条配置已改变的动态用尽预约", len(invalid))
        return bool(invalid)

    def _advance_orders_before_maintenance(self, conditions, backup_group=None):
        """先完成维护主班的跑单替班任务，或原有停服前跑单批次。"""
        entering = any(
            active
            and (
                not previous
                or backup_group is not None
                and backup_group != self.op_data.backup_group
                and not backup.uses_condition(
                    "major_maintenance_remaining_hours", self.op_data.backup_group
                )
            )
            and backup.uses_condition(
                "major_maintenance_remaining_hours",
                backup_group or self.op_data.backup_group,
            )
            for active, previous, backup in zip(
                conditions, self.op_data.plan_condition, self.op_data.backup_plans
            )
        )
        if not entering:
            self.maintenance_entry_pending = False
            return False
        projected = copy.deepcopy(
            self.op_data, {id(self.op_data.eval_model): self.op_data.eval_model}
        )
        if error := projected.swap_plan(conditions, backup_group=backup_group):
            raise ValueError(f"维护副表预演失败：{error}")
        if projected.run_order_paused:
            pending = [
                task
                for task in self.tasks
                if getattr(task, "maintenance_replacement_run", False)
            ]
            if not pending and not getattr(self, "maintenance_entry_pending", False):
                plans = {}
                for room, index in sorted(projected.maintenance_primary_slots):
                    if (
                        not room.startswith("room")
                        or projected.products.get(room) == "orundum"
                        or projected.facility_states.get(room, {}).get("product")
                        == "orundum"
                    ):
                        continue
                    slot = projected.plan[room][index]
                    replacement = next(
                        (
                            name
                            for name in slot.all_replacements
                            if name in TRADE_ORDER_AGENTS and name != slot.agent
                        ),
                        None,
                    )
                    if replacement is None:
                        continue
                    plans.setdefault(room, ["Current"] * len(projected.plan[room]))[
                        index
                    ] = replacement
                    if replacement not in self.op_data.operators:
                        self.op_data.add(Operator(replacement, ""))
                self._invalidate_order_estimates(plans)
                for room, names in plans.items():
                    task = SchedulerTask(
                        task_plan={room: names},
                        task_type=TaskTypes.RUN_ORDER,
                        meta_data=room,
                        adjusted=True,
                    )
                    task.maintenance_advance_before_backup = True
                    task.maintenance_replacement_run = True
                    pending.append(task)
                    self.tasks.append(task)
                if pending:
                    self.tasks.sort(
                        key=lambda task: (
                            bool(getattr(task, "execution_failure", None)),
                            task.time,
                        )
                    )
                    logger.info("先用维护主班的跑单替班加速订单，恢复原班后再切表")
            self.maintenance_entry_pending = bool(pending)
            return self.maintenance_entry_pending
        blocked_orders = blocked_run_order_ids(self.tasks, self.op_data)
        pending = [
            task
            for task in task_view(self.tasks, TaskScope.DISPATCH, self.op_data)
            if getattr(task, "maintenance_advance_before_backup", False)
            and id(task) not in blocked_orders
        ]
        if not pending and not getattr(self, "maintenance_entry_pending", False):
            pending = adjust_run_order_for_maintenance(
                self.tasks,
                config.conf.run_order_delay,
                advance_time=datetime.now(),
                op_data=self.op_data,
            )
            for task in pending:
                task.maintenance_advance_before_backup = True
            if pending:
                self.tasks.sort(
                    key=lambda task: (
                        bool(getattr(task, "execution_failure", None)),
                        task.time,
                    )
                )
                logger.info("提前执行停服前跑单任务，完成后再切换维护副表")
        self.maintenance_entry_pending = bool(pending)
        return self.maintenance_entry_pending

    def _schedule_maintenance_backup_check(self):
        if self._emergency_frozen():
            return
        op_data = getattr(self, "op_data", None)
        if not isinstance(op_data, Operators):
            return
        deadline = op_data.next_major_maintenance_check()
        checks = [
            task
            for task in self.tasks
            if task.type == TaskTypes.NOT_SPECIFIC
            and task.meta_data == "maintenance_backup_check"
        ]
        # 保留已到期检查，避免睡眠刚结束就删除尚未执行的唤醒。
        if any(task.time <= datetime.now() for task in checks):
            return
        if deadline is not None and len(checks) == 1 and checks[0].time == deadline:
            return
        check_ids = {id(task) for task in checks}
        self.tasks[:] = [task for task in self.tasks if id(task) not in check_ids]
        if deadline is not None:
            self.tasks.append(
                SchedulerTask(time=deadline, meta_data="maintenance_backup_check")
            )
            self.tasks.sort(
                key=lambda task: (
                    bool(getattr(task, "execution_failure", None)),
                    task.time,
                )
            )

    def _ensure_ordinary_planning_wake(self, custom_task_time=None):
        followup = SchedulerTask(time=custom_task_time)
        if any(
            task is not getattr(self, "task", None)
            and type(task) is type(followup)
            and task.time <= followup.time
            and vars(task) == {**vars(followup), "time": task.time}
            for task in task_view(self.tasks, TaskScope.DISPATCH, self.op_data)
        ):
            return None
        self.tasks.append(followup)
        return followup

    def initialize_operators(self):
        self._confirmed_empty_work_rooms = set()
        self.op_data = Operators(
            self.global_plan,
            facility_levels=getattr(self, "source_plan", {}).get("facility_levels"),
        )
        Operators.current_room_changed_callback = self.current_room_changed
        return self.op_data.init_and_validate()

    def check_fia(self):
        if self._emergency_frozen():
            state = self.emergency_state
            targets = state.get("fia_targets", [])
            if not targets:
                return None, None
            fia = self.op_data.operators.get("菲亚梅塔")
            for room, row in state.get("dorm_layout", {}).items():
                if "菲亚梅塔" in row:
                    index = row.index("菲亚梅塔")
                    if (
                        fia is not None
                        and self.op_data.plan[room][index].agent == "菲亚梅塔"
                        and (fia.current_room, fia.current_index) == (room, index)
                    ):
                        return targets, room
            return None, None
        if "菲亚梅塔" in self.op_data.operators.keys() and self.op_data.operators[
            "菲亚梅塔"
        ].room.startswith("dormitory"):
            return self.op_data.operators[
                "菲亚梅塔"
            ].replacement, self.op_data.operators["菲亚梅塔"].room
        return None, None

    def scene_graph_navigation(
        self, scene, *, restart_on_unknown=False, stop_when=None
    ):
        # 上层恢复仍须先取消读单后迟到的暂选，才能交回通用场景图。
        if "_order_return_unresolved" in self.__dict__:
            self._return_after_order_countdown()
            if scene == Scene.INFRA_MAIN:
                return
        return super().scene_graph_navigation(
            scene, restart_on_unknown=restart_on_unknown, stop_when=stop_when
        )

    def collect_recycling(self):
        """Collect only a visible ready marker in the recycling facility."""
        if getattr(self, "_recycle_unavailable", False) is True:
            return False
        central = self.find("control_central")
        if central is None:
            return False
        room = segment.base(
            self.recog.img,
            central,
            right_side_room_order=config.conf.right_side_room_order,
        )["recycle"]
        (left, top), _, (right, bottom), _ = room
        if left < 0 or top < 0 or right > 1920 or bottom > 1080:
            return False
        # The ready hexagon is cyan and overlaps the facility's upper-right edge.
        size = max(24, round((bottom - top) * 0.65))
        region = self.recog.img[
            max(0, round(top) - size // 4) : round(top) + size,
            round(right) - size : min(1920, round(right) + size // 4),
        ]
        hsv = cv2.cvtColor(region, cv2.COLOR_RGB2HSV)
        ready = cv2.inRange(hsv, (80, 80, 120), (100, 255, 255))
        if cv2.countNonZero(ready) < size * size * 0.08:
            return False
        self._tap_recycling_collection((int(right - size / 3), int(top + size / 3)))
        return True

    def _handle_room_entry_reward(self, room):
        if room != "recycle" or self.scene() != Scene.MATERIEL:
            return False
        if not getattr(self, "_recycling_pending", None):
            self._recycling_pending = {"id": str(uuid4())}
        self._finish_recycling_collection()
        return True

    def _tap_recycling_collection(self, pos):
        if getattr(self, "_recycle_unavailable", False) is True:
            return
        self._recycling_pending = {"id": str(uuid4())}
        self.tap(pos)
        for attempt in range(3):
            if self.scene() == Scene.MATERIEL:
                self._finish_recycling_collection()
                return True
            if attempt < 2:
                self.sleep(0.25)
        self._recycling_pending = None
        return False

    def _read_recycling_operators(self):
        if getattr(self, "_recycle_unavailable", False) is True:
            return None
        self.scene_graph_navigation(Scene.INFRA_MAIN)
        self.enter_room("recycle")
        if self.detect_room() != "recycle":
            return None
        self.turn_on_room_detail("recycle")
        names = []
        tops = (
            (135,) if getattr(self.op_data, "recycle_capacity", 2) == 1 else (135, 344)
        )
        for top in tops:
            if self.find("infra_no_operator", scope=((1288, top), (1869, top + 191))):
                continue
            name = self.read_screen(
                cropimg(self.recog.gray, ((1460, top + 25), (1785, top + 80))),
                type="name",
            )
            if not name or name in names:
                return None
            names.append(name)
        return names

    def _finish_recycling_collection(self):
        from arknights_mower.utils.recycling import (
            read_recycling_materials,
            recycling_notifications_overlap_reward_row,
        )

        event = self._recycling_pending
        if not event.get("recorded"):
            event.setdefault("at", datetime.now().timestamp())
            materials = None
            notification_deadline = None
            notification_waits = 0
            for attempt in range(5):
                observed = read_recycling_materials(self.recog.img)
                # 读不全且提示可能遮住奖励时，等待提示消失；整次确认共用五秒预算。
                while (
                    observed is None
                    and notification_waits < 10
                    and recycling_notifications_overlap_reward_row(self.recog.img)
                ):
                    if notification_deadline is None:
                        notification_deadline = monotonic() + 5
                    remaining = notification_deadline - monotonic()
                    if remaining <= 0:
                        break
                    self.sleep(min(0.5, remaining))
                    notification_waits += 1
                    observed = read_recycling_materials(self.recog.img)
                if observed:
                    materials = observed
                    break
                if attempt < 4:
                    self.sleep(0.3)
            if materials is None:
                self.recog.save_screencap("recycling")
                logger.error("回收站材料未完整识别，记录保留为未知，请查看收取截图")
            save_recycling_collection(event["id"], event["at"], None, materials)
            event["recorded"] = True
        if self.scene() == Scene.MATERIEL:
            self.tap((960, 960))
            if self.scene() == Scene.MATERIEL:
                return
        try:
            names = self._read_recycling_operators()
        except (MowerExit, DeviceRecoveryError, SharedADBError):
            raise
        except Exception as exc:
            logger.warning(f"回收站进驻干员读取失败，保留未知：{exc}")
            names = None
        if names is not None:
            update_recycling_operators(event["id"], names)
        else:
            logger.warning("回收站进驻干员未确认，本次收取记录保留未知")
        from arknights_mower.utils.recycling_report import report_recycling_collection

        report_recycling_collection(event["id"])
        self._recycling_pending = None
        self.scene_graph_navigation(Scene.INFRA_MAIN)

    def todo_list(self) -> None:
        """处理基建 Todo 列表"""
        tapped = False
        collect = {
            "bill": "订单",
            "factory": "制造站产物",
            "trust": "信赖",
            "recycle": "回收站产物",
        }
        if self.last_execution["todo"] is None or self.last_execution[
            "todo"
        ] <= datetime.now() - timedelta(minutes=15):
            for res, name in collect.items():
                if (
                    res == "recycle"
                    and getattr(self, "_recycle_unavailable", False) is True
                ):
                    continue
                if pos := self.find(f"infra_collect_{res}"):
                    logger.info(f"收取{name}")
                    if res == "recycle":
                        if self._tap_recycling_collection(pos):
                            self.last_execution["todo"] = datetime.now()
                            return
                    else:
                        self.tap(pos)
                    tapped = True
            self.last_execution["todo"] = datetime.now()
        if not tapped:
            # 点击右上角的通知图标
            # 可能被产物收取提示挡住，所以直接点位置
            self.tap((1840, 140))
            # 启动时可能已停在收取面板。心情实读或更新重排前关面板仍须保留待办。
            if not self._initial_mood_read_pending() and not getattr(
                self, "_update_replan_pending", False
            ):
                self.todo_task = True

    def _run_clue_flow(self):
        task = getattr(self, "task", None)
        if getattr(task, "credit_shop_continuation", None) is not None:
            result = self._continue_clue_shop(task)
        else:
            try:
                result = self.clue_new()
            except CreditShopIncomplete:
                self.last_clue = datetime.now()
                raise
            if result is False:
                self._retain_clue_access_record_failure(task)
            else:
                self.last_clue = datetime.now()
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
        if task.time > datetime.now():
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

    def _clue_receive_credit_capped(self):
        """确认接收页底部显示今日接受信用已达上限。"""
        if self.scene() != Scene.CLUE_RECEIVE:
            return False
        if rapidocr.engine is None:
            rapidocr.initialize_ocr()
        result = rapidocr.engine(
            cropimg(self.recog.img, ((1275, 900), (1920, 975))),
            use_det=True,
            use_cls=False,
            use_rec=True,
        )[0]
        return any(
            score >= 0.9 and "".join(text.split()) == "今日接受信用已达上限"
            for _, text, score in result or []
        )

    def clue_new(self):
        if getattr(self, "_clue_access_record_exhausted", False):
            self.recog.update()
            if not self._clue_access_record_cleared():
                return False
            self._clue_access_record_exhausted = False
        receiving_friend_clue = False
        try:
            settlement_checked = None
            logger.info("基建：线索", extra={"log_group": "clue"})
            self.scene_graph_navigation(Scene.INFRA_MAIN)
            if (
                getattr(self, "_clue_access_record_exhausted", False)
                and not self._clue_access_record_cleared()
            ):
                return False
            self.enter_room("meeting", log_group="clue")

            clue_size = (162, 216)
            clue_top_left = {
                "daily": (1118, 334),
                "receive": (1305, 122),
                "give_away": (30, 208),
                # 摆放线索界面，线索框的左上角
                1: (72, 228),
                2: (374, 334),
                3: (679, 198),
                4: (1003, 265),
                5: (495, 660),
                6: (805, 573),
                7: (154, 608),
            }
            dot_offset = (168, -8)
            main_offset = (425, 0)
            main_time_offset = (443, 257)

            def va(a, b):
                return a[0] + b[0], a[1] + b[1]

            def tl2p(top_left):
                return top_left, va(top_left, clue_size)

            def is_orange(dot):
                orange_dot = (255, 104, 1)
                return all([abs(dot[i] - orange_dot[i]) < 3 for i in range(3)])

            clue_scope = {}
            for index, top_left in clue_top_left.items():
                clue_scope[index] = tl2p(top_left)
            clue_dots = {}
            main_dots = {}
            main_time = {}
            main_scope = {}
            for i in range(1, 8):
                clue_dots[i] = va(clue_top_left[i], dot_offset)
                main_dots[i] = va(clue_dots[i], main_offset)
                main_time[i] = va(clue_top_left[i], main_time_offset)
                main_scope[i] = tl2p(va(clue_top_left[i], main_offset))

            class ClueTaskManager:
                def __init__(self):
                    # 操作顺序：信息板信用、领取每日线索、接收好友线索、摆线索、送线索、更新线索交流结束时间
                    self.task_list = [
                        "message_board",
                        "daily",
                        "receive",
                        "place",
                        "give_away",
                        "party_time",
                    ]
                    self.task = self.task_list[0]

                def complete(self, task):
                    task = task or self.task
                    if task in self.task_list:
                        self.task_list.remove(task)
                    self.task = self.task_list[0] if self.task_list else None

            tm_thres = 0.6

            def clue_cls(scope):
                scope_dict = clue_scope if isinstance(scope, str) else main_scope
                img = cropimg(self.recog.img, scope_dict[scope])
                for i in range(1, 8):
                    res = loadres(f"clue/{i}")
                    result = cv2.matchTemplate(img, res, cv2.TM_CCOEFF_NORMED)
                    min_val, max_val, min_loc, max_loc = cv2.minMaxLoc(result)
                    if max_val > tm_thres:
                        return i
                return None

            exit_pos = (1239, 144)

            ctm = ClueTaskManager()

            clue_status = {}
            placed_clues = frozenset()

            def place_index():
                for cl, st in clue_status.items():
                    if st in ["available", "self", "available_self_only"]:
                        return cl, st
                return None, None

            def detect_unlock():
                unlock_pos = self.find("clue/button_unlock")
                if unlock_pos is None:
                    return None
                color = self.get_color(self.get_pos(unlock_pos))
                if all(color > [252] * 3):
                    return unlock_pos
                return None

            while ctm.task:
                receiving_friend_clue = False
                scene = self.scene()

                if scene == Scene.INFRA_DETAILS:
                    logger.debug("INFRA_DETAILS", extra={"log_group": "clue"})
                    if ctm.task == "message_board":
                        if not config.conf.clue_message_board_enable:
                            self._prepare_clue_room()
                            ctm.complete("message_board")
                            continue
                        if self._clue_credit_enabled():
                            if get_server_weekday() == 6:
                                logger.info(
                                    "上周信息板结算将在周一 04:00 过期，准备打开信息板领取，本次不领取本周信用",
                                    extra={"log_group": "clue"},
                                )
                                settlement_checked = self._collect_clue_message_board(
                                    collect_current=False
                                )
                                if (
                                    getattr(
                                        self, "_clue_access_record_exhausted", False
                                    )
                                    and not self._clue_access_record_cleared()
                                ):
                                    return False
                                if not settlement_checked:
                                    self.scene_graph_navigation(Scene.INFRA_MAIN)
                                    if (
                                        getattr(
                                            self, "_clue_access_record_exhausted", False
                                        )
                                        and not self._clue_access_record_cleared()
                                    ):
                                        return False
                                    self.enter_room("meeting", log_group="clue")
                            else:
                                self._prepare_clue_room()
                            ctm.complete("message_board")
                            continue
                        # 普通领取与按需领取共用打开流程，领取规则保持原样。
                        bottom_left = (680, 1000)
                        logger.info(
                            "信息板按需领取未生效，按常规流程打开信息板领取可用信用",
                            extra={"log_group": "clue"},
                        )
                        if self._open_clue_message_board():
                            if collect := self.find("clue/message_board_collect"):
                                logger.info(
                                    "领取信息板信用", extra={"log_group": "clue"}
                                )
                                self.tap(collect)
                                for _ in range(6):
                                    self.sleep(0.5)
                                    self.recog.update()
                                    if not self.find("clue/message_board_collect"):
                                        # 领取后弹「领取物资」确认页，点任意位置关掉
                                        self.tap(bottom_left)
                                        break

                            self.back()
                            # 等淡出结束、确实回到房间详情页再往下走，否则后续的
                            # tap((330, 1000)) 会打在还在淡出的信息板上
                            for _ in range(4):
                                self.recog.update()
                                if self.scene() == Scene.INFRA_DETAILS:
                                    break
                                self.sleep(0.5)
                        if (
                            getattr(self, "_clue_access_record_exhausted", False)
                            and not self._clue_access_record_cleared()
                        ):
                            return False
                        ctm.complete("message_board")
                    elif ctm.task == "party_time":
                        self.wait_product_complete(log_group="clue")
                        if pos := self.find("clue/check_party"):
                            logger.debug("tap", extra={"log_group": "clue"})
                            self.tap(pos)
                        party_time = self.read_party_time()
                        if party_time is not None and party_time > datetime.now():
                            self.set_detected_party_time(party_time)
                            logger.info(
                                f"线索交流结束时间：{self.party_time}",
                                extra={"log_group": "clue"},
                            )
                            if not find_next_task(
                                self.tasks,
                                task_type=TaskTypes.CLUE_PARTY,
                                scope=TaskScope.PENDING,
                            ):
                                self.tasks.append(
                                    SchedulerTask(
                                        time=self._clue_flow_resume_time(
                                            self.party_time
                                        )
                                        or self.party_time - timedelta(milliseconds=1),
                                        task_type=TaskTypes.CLUE_PARTY,
                                    )
                                )
                        else:
                            self.set_detected_party_time(None)
                            logger.info(
                                "线索交流未开启或已结束", extra={"log_group": "clue"}
                            )
                        # party_time 是副表表达式可引用的状态。界面确认状态后立即
                        # 重算，不能等下一轮调度，否则跃跃等会客室副表不会及时触发。
                        self.backup_plan_solver()
                        ctm.complete("party_time")
                    else:
                        # 点击左下角，关闭进驻信息，进入线索界面
                        self.tap((330, 1000))

                elif scene == Scene.CLUE_ACCESS_RECORD:
                    if not self._wait_clue_message_board():
                        self._clue_access_record_exhausted = True
                        return False

                elif scene == Scene.CLUE_MESSAGE_BOARD:
                    # 停在信息板页面上：退回房间详情，后面的任务都在那里继续。
                    # 兜底用——message_board 分支正常会自己退出来，这里接住
                    # 淡出中途被识别成信息板、或者上一次没退干净的情况
                    logger.debug("CLUE_MESSAGE_BOARD", extra={"log_group": "clue"})
                    self.back()

                elif scene == Scene.INFRA_CONFIDENTIAL:
                    logger.debug("INFRA_CONFIDENTIAL", extra={"log_group": "clue"})
                    if ctm.task == "message_board":
                        # 进房后可能已在线索板，先返回房间处理信息板，再继续领取和摆放。
                        self.back()
                    elif ctm.task == "daily":
                        # 检查是否领过线索
                        daily_scope = ((1815, 200), (1895, 250))
                        if self.find("clue/badge_new", scope=daily_scope):
                            self.tap((1800, 270))
                        else:
                            ctm.complete("daily")
                    elif ctm.task == "receive":
                        receive_scope = ((1815, 360), (1895, 410))
                        if self.find("clue/badge_new", scope=receive_scope):
                            self.ctap((1800, 430))
                        else:
                            ctm.complete("receive")
                    elif ctm.task == "place":
                        if fast_place := self.find("clue/fast_place"):
                            logger.info("快速摆放线索", extra={"log_group": "clue"})
                            self.tap(fast_place, interval=2)
                            if unlock_pos := detect_unlock():
                                self.tap(unlock_pos)
                        ctm.complete("place")
                    elif ctm.task == "give_away":
                        observed_placed = self._read_placed_clue_numbers()
                        # 取帧时可能已进入赠送页，不能用非线索板的空结果覆盖已确认编号。
                        if observed_placed is None:
                            logger.debug(
                                "读取板上编号时页面已切换，保留上次结果：%s",
                                sorted(placed_clues),
                                extra={"log_group": "clue"},
                            )
                            continue
                        placed_clues = observed_placed
                        logger.debug(
                            "线索板已摆放编号：%s",
                            sorted(placed_clues),
                            extra={"log_group": "clue"},
                        )
                        self.ctap((1799, 578))
                    elif ctm.task == "party_time":
                        self.back()

                elif scene == Scene.CLUE_DAILY:
                    logger.debug("CLUE_DAILY", extra={"log_group": "clue"})
                    if not self.find(
                        "clue/icon_notification", scope=((1400, 0), (1920, 400))
                    ) and (clue := clue_cls("daily")):
                        logger.info(
                            f"领取今日线索（{clue}号）", extra={"log_group": "clue"}
                        )
                        self.tap_element("clue/button_get")
                        ctm.complete("daily")
                    else:
                        # 今日线索已领取，点X退出
                        self.tap((1484, 152))

                elif scene == Scene.CLUE_RECEIVE:
                    logger.debug("CLUE_RECEIVE", extra={"log_group": "clue"})
                    if ctm.task != "receive":
                        self.ctap(exit_pos)
                        continue
                    receiving_friend_clue = True
                    self.wait_product_complete(log_group="clue")
                    if self.scene() != Scene.CLUE_RECEIVE:
                        continue
                    if clue := clue_cls("receive"):
                        # 接收页的板位左移，须确认七张真实卡片，空槽数字不算已填满。
                        board_full = all(
                            clue_card_number(
                                cropimg(
                                    self.recog.img,
                                    (
                                        va(clue_top_left[number], (-16, -16)),
                                        va(clue_top_left[number], (178, 232)),
                                    ),
                                )
                            )
                            == number
                            for number in range(1, 8)
                        )
                        if board_full and self._clue_receive_credit_capped():
                            logger.info(
                                "线索板已填满，今日接受信用已达上限，暂不领取剩余好友线索",
                                extra={"log_group": "clue"},
                            )
                            ctm.complete("receive")
                            self.tap(exit_pos)
                            continue
                        name_scope = ((1580, 220), (1880, 255))
                        name_img = cropimg(self.recog.gray, name_scope)
                        name_img = cv2.copyMakeBorder(
                            name_img, 48, 48, 48, 48, cv2.BORDER_REPLICATE
                        )
                        sender_rows = rapidocr.engine(
                            name_img,
                            use_det=True,
                            use_cls=False,
                            use_rec=True,
                        )[0]
                        name = (sender_rows[0][1] or "").strip() if sender_rows else ""
                        logger.info(
                            f"接收{name or '好友'}的{clue}号线索",
                            extra={"log_group": "clue"},
                        )
                        self.tap(name_scope)
                    else:
                        ctm.complete("receive")
                        self.tap(exit_pos)

                elif scene == Scene.CLUE_PLACE:
                    logger.debug("CLUE_PLACE", extra={"log_group": "clue"})
                    cl, st = place_index()
                    if cl is None:
                        if unlock_pos := detect_unlock():
                            self.tap(unlock_pos)
                        else:
                            ctm.complete("place")
                            self.tap(exit_pos)
                        continue
                    if self.get_color((1328 + 77 * cl, 114))[0] < 150:
                        # 右上角 1-7
                        self.tap(clue_scope[cl])
                        continue
                    receive = st in ["available", "self"]
                    filter_receive = (1900, 45)
                    filter_self = (1610, 70)
                    filter_pos = filter_receive if receive else filter_self
                    if not all(self.get_color(filter_pos) > [252] * 3):
                        self.tap(filter_pos)
                        continue
                    clue_pos = ((1305, 208), (1305, 503), (1305, 797))
                    clue_list = []
                    for cp in clue_pos:
                        clue_img = cropimg(self.recog.img, tl2p(cp))
                        res = loadres(f"clue/{cl}")
                        result = cv2.matchTemplate(clue_img, res, cv2.TM_CCOEFF_NORMED)
                        min_val, max_val, min_loc, max_loc = cv2.minMaxLoc(result)
                        if max_val > tm_thres:
                            name_scope = (va(cp, (274, 99)), va(cp, (580, 134)))
                            name_img = cropimg(self.recog.gray, name_scope)
                            name_img = cv2.copyMakeBorder(
                                name_img, 48, 48, 48, 48, cv2.BORDER_REPLICATE
                            )
                            name = rapidocr.engine(
                                name_img,
                                use_det=True,
                                use_cls=False,
                                use_rec=True,
                            )[0][0][1]
                            if name:
                                name = name.strip()
                            time_scope = (va(cp, (45, 222)), va(cp, (168, 255)))
                            time_hsv = cropimg(self.recog.img, time_scope)
                            time_hsv = cv2.cvtColor(time_hsv, cv2.COLOR_RGB2HSV)
                            if 165 < time_hsv[0][0][0] < 175:
                                time_img = thres2(
                                    cropimg(self.recog.gray, time_scope), 180
                                )
                                time_img = cv2.copyMakeBorder(
                                    time_img, 48, 48, 48, 48, cv2.BORDER_REPLICATE
                                )
                                time = rapidocr.engine(
                                    time_img,
                                    use_det=True,
                                    use_cls=False,
                                    use_rec=True,
                                )[0][0][1]
                                if time:
                                    time = time.strip()
                            else:
                                time = None
                            clue_list.append(
                                {"name": name, "time": time, "scope": tl2p(cp)}
                            )
                        else:
                            break
                    if clue_list:
                        list_name = "接收库" if receive else "自有库"
                        logger.debug(
                            f"{cl}号线索{list_name}：{clue_list}",
                            extra={"log_group": "clue"},
                        )
                        selected = None
                        for c in clue_list:
                            if c["time"]:
                                selected = c
                                break
                        selected = selected or clue_list[0]
                        remaining_days = (
                            (selected["time"] or "").removeprefix("剩余").strip()
                        )
                        logger.info(
                            f"准备从{list_name}选取{cl}号线索，来源："
                            f"{selected['name'] or '未识别'}"
                            + (
                                f"，剩余天数：{remaining_days}"
                                if remaining_days
                                else ""
                            ),
                            extra={"log_group": "clue"},
                        )
                        self.tap(selected["scope"])
                        if clue_status[cl] == "available":
                            clue_status[cl] = "friend"
                        elif clue_status[cl] == "available_self_only":
                            clue_status[cl] = "self_only"
                        elif clue_status[cl] == "self":
                            clue_status[cl] = "friend"
                        else:
                            clue_status[cl] = None
                    else:
                        if clue_status[cl] == "available":
                            clue_status[cl] = "available_self_only"
                        elif clue_status[cl] == "available_self_only":
                            clue_status[cl] = None
                        elif clue_status[cl] == "self":
                            clue_status[cl] = "self_only"
                        else:
                            clue_status[cl] = None

                elif scene == Scene.CLUE_GIVE_AWAY:
                    self.wait_product_complete(log_group="clue")
                    self.recog.update()
                    capacity = self._read_clue_gift_capacity()
                    if capacity is not None:
                        self.clue_count = capacity[0]
                    give_away_true = self.leifeng_mode or (
                        capacity is not None and capacity[0] > self.clue_count_limit
                    )
                    if give_away_true and (
                        fast_giveaway := self.find("clue/fast_giveaway")
                    ):
                        logger.info("快速送出线索", extra={"log_group": "clue"})
                        self.tap(fast_giveaway)
                    self._give_one_placed_clue(placed_clues)
                    ctm.complete("give_away")
                    self.tap((1868, 54))

                elif scene == Scene.CLUE_SUMMARY:
                    logger.debug("CLUE_SUMMARY", extra={"log_group": "clue"})
                    self.back()
                elif scene == Scene.INFRA_ARRANGE_ORDER:
                    self.back()
                elif scene in self.waiting_scene:
                    logger.debug("waiting_scene", extra={"log_group": "clue"})
                    self.waiting_solver()

                else:
                    self.scene_graph_navigation(Scene.INFRA_MAIN)
                    if (
                        getattr(self, "_clue_access_record_exhausted", False)
                        and not self._clue_access_record_cleared()
                    ):
                        return False
                    self.enter_room("meeting", log_group="clue")
            if self._clue_credit_enabled():
                shop_result = self._run_clue_shop(settlement_checked=settlement_checked)
            else:
                shop_result = self._run_clue_shop()
            if shop_result is False:
                return False
        except CreditShopIncomplete:
            raise
        except (MowerExit, DeviceRecoveryError, SharedADBError):
            raise
        except Exception as e:
            save_exception(e)
            logger.exception(e, extra={"log_group": "clue"})
            if receiving_friend_clue:
                raise FriendClueReceiptIncomplete(f"接收好友线索中断：{e}") from e
            return

    def drone(
        self,
        room: str,
        not_customize=False,
        not_return=False,
        adjust_time=False,
        skip_enter=False,
        order_tasks=None,
        *,
        routine=False,
    ):
        if self.op_data.is_orundum_trade_room(room):
            logger.info("卖玉贸易站不使用无人机加速：%s", room)
            return False
        if not adjust_time:
            logger.info("基建：无人机加速")
        retain_reserve = not not_customize
        # 点击进入该房间
        if not skip_enter:
            self.enter_room(room)
        # 进入房间详情

        self.tap((self.recog.w * 0.05, self.recog.h * 0.95), interval=3)
        # 关闭掉房间总览
        self._wait_drone_interface(interval=3)

        accelerate = self.find("manufacture_accelerate")
        pause = (
            getattr(self, "_routine_drone_pauses", {}).get(room) if routine else None
        )
        paused = None
        reason = None
        if pause is not None:
            for sample in range(3):
                if sample:
                    self.sleep(0.2)
                    accelerate = self.find("manufacture_accelerate")
                if self.find("connecting") or self.detect_room() != room:
                    continue
                if accelerate:
                    paused = manufacture_detail_pause_state(self.recog.img)
                    if paused is not None:
                        break
                elif (
                    self.find("bill_accelerate") and self.detect_room_type() == "贸易站"
                ):
                    break
            else:
                reason = "未确认制造已恢复"
        elif routine and accelerate:
            paused = manufacture_detail_pause_state(self.recog.img)
        if reason is None and accelerate:
            self._cache_facility_state_from_current_page(room, "manufacture")
        if paused is True:
            if pause is None:
                # 暂停前的缓存名单无法证明当前进驻情况。
                self._routine_drone_pauses[room] = _RoutineDronePause()
            reason = "制造暂停"
        if reason is not None:
            logger.info(
                "%s%s，等待驻员或生产状态变化后再进行定期无人机加速",
                self.translate_room(room),
                reason,
                extra={"log_room": room},
            )
            self.scene_graph_navigation(Scene.INFRA_MAIN)
            return
        if accelerate:
            if pause is not None:
                del self._routine_drone_pauses[room]
            drone_count = self.digit_reader.get_drone(self.recog.gray)
            logger.info(f"当前无人机数量为：{drone_count}")
            if drone_count < self.drone_count_limit or (
                retain_reserve and drone_count == self.drone_count_limit
            ):
                logger.info(
                    f"无人机数量{drone_count}未满足加速条件，阈值为{self.drone_count_limit}->停止"
                )
                return
            logger.info("制造站加速")
            all_in_scope = self._tap_drone_accelerate(
                "manufacture_accelerate", "all_in"
            )
            if retain_reserve:
                self._confirm_drone_count(drone_count - self.drone_count_limit)
            else:
                self.tap(all_in_scope)
                self.tap(accelerate, y_rate=1)
        else:
            product = (
                self._fixed_trade_product(room) or self._read_trade_product_card()[0]
            )
            self.op_data.update_facility_state(room, "trade", product)
            if pause is not None:
                del self._routine_drone_pauses[room]
            if self.op_data.is_orundum_trade_room(room):
                self.scene_graph_navigation(Scene.INFRA_MAIN)
                return False
            accelerate = self.find("bill_accelerate")
            while accelerate and not adjust_time:
                logger.info("贸易站加速")
                all_in_scope = self._tap_drone_accelerate("bill_accelerate", "all_in")
                self.tap(all_in_scope)
                self.tap((self.recog.w * 0.75, self.recog.h * 0.8))
                if self.scene() in self.waiting_scene:
                    if not self.waiting_solver():
                        return
                self.recog.update()
                self.accept_order(room=room)
                if not (
                    self.drone_room is None
                    or (
                        self.drone_room == room and room in self.op_data.run_order_rooms
                    )
                ):
                    break
                if not_customize:
                    drone_count = self.digit_reader.get_drone(self.recog.gray)
                    logger.info(f"当前无人机数量为：{drone_count}")
                    if drone_count < self.drone_count_limit:
                        logger.info(f"无人机数量小于{self.drone_count_limit}->停止")
                        break
                accelerate = self.find("bill_accelerate")
            if adjust_time:
                return self.adjust_order_time(
                    accelerate,
                    room,
                    **({"order_tasks": order_tasks} if order_tasks is not None else {}),
                )
        if not_return:
            return
        self.scene_graph_navigation(Scene.INFRA_MAIN)

    # 用于制造站切换产物，请注意在调用该函数前有足够的无人机，并补足相应制造站产物，目前仅支持中级作战记录与赤金之间的切换
    # def 制造站切换产物(self, room: str, 目标产物: str, not_customize=False, not_return=False):
    #     # 点击进入该房间
    #     self.enter_room(room)
    #     while self.get_infra_scene() == 9:
    #         time.sleep(1)
    #         self.recog.update()
    #     # 进入房间详情
    #     self.tap((self.recog.w * 0.05, self.recog.h * 0.95), interval=3)
    #     # 关闭掉房间总览
    #     error_count = 0
    #     while self.find('manufacture_accelerate') is None:
    #         if error_count > 5:
    #             raise Exception('未成功进入制造详情界面')
    #         self.tap((self.recog.w * 0.05, self.recog.h * 0.95), interval=3)
    #         error_count += 1
    #     accelerate = self.find('manufacture_accelerate')
    #     无人机数量 = self.digit_reader.get_drone(self.recog.gray, self.recog.h, self.recog.w)
    #     if accelerate:
    #         self.tap_element('manufacture_accelerate')
    #         self.recog.update()
    #         剩余制造加速总时间 = self.digit_reader.识别制造加速总剩余时间(self.recog.gray, self.recog.h, self.recog.w)
    #         # logger.info(f'制造站 B{room[5]}0{room[7]} 剩余制造总时间为 {剩余制造加速总时间}')
    #         时 = int(剩余制造加速总时间[0:3])
    #         if 时 > 118: 当前产物 = '经验'
    #         else:   当前产物 = '赤金'
    #         if 当前产物 == 目标产物:
    #             logger.info('返回基建主界面')
    #             while self.get_infra_scene() != 201:
    #                 if self.find('index_infrastructure') is not None:
    #                     self.tap_element('index_infrastructure')
    #                 elif self.find('12cadpa') is not None:
    #                     self.device.tap((self.recog.w // 2, self.recog.h // 2))
    #                 else:
    #                     self.back()
    #                 self.recog.update()
    #         else:
    #             logger.info(f'制造站 B{room[5]}0{room[7]} 当前产物为{当前产物}，切换产物为{目标产物}')
    #             需要无人机数 = 0
    #             while 需要无人机数 < 10:
    #                 总分钟数 = int(剩余制造加速总时间[4:6]) + 60 * 时
    #                 if 当前产物 == '赤金':
    #                     需要无人机数 = (总分钟数 % 72) // 3 + 1
    #                 elif 当前产物 == '经验':
    #                     需要无人机数 = (总分钟数 % 180) // 3 + 1
    #                 else:
    #                     logger.warning('目前不支持该产物切换策略，尚待完善')
    #                     logger.info('返回基建主界面')
    #                     while self.get_infra_scene() != 201:
    #                         if self.find('index_infrastructure') is not None:
    #                             self.tap_element('index_infrastructure')
    #                         elif self.find('12cadpa') is not None:
    #                             self.device.tap((self.recog.w // 2, self.recog.h // 2))
    #                         else:
    #                             self.back()
    #                         self.recog.update()
    #                 if 需要无人机数 > 无人机数量 - 10:
    #                     logger.warning(f'''
    #                     切换产物需要无人机{需要无人机数}个，当前仅有{无人机数量}个，
    #                     无法切换产物，建议该任务至少在{(需要无人机数 - 无人机数量 + 10) * 3.5 // 3}分钟后再执行
    #                     ''')
    #                     logger.info('返回基建主界面')
    #                     while self.get_infra_scene() != 201:
    #                         if self.find('index_infrastructure') is not None:
    #                             self.tap_element('index_infrastructure')
    #                         elif self.find('12cadpa') is not None:
    #                             self.device.tap((self.recog.w // 2, self.recog.h // 2))
    #                         else:
    #                             self.back()
    #                         self.recog.update()
    #                 else:
    #                     logger.warning(f'需要加无人机{需要无人机数}个')
    #                     for 次数 in range(需要无人机数):
    #                         self.tap((self.recog.w * 1320 // 1920, self.recog.h * 502 // 1080), interval=0.05)
    #                     self.recog.update()
    #                     剩余制造加速总时间 = self.digit_reader.识别制造加速总剩余时间(
    #                         self.recog.gray, self.recog.h, self.recog.w)
    #                     # logger.info(f'制造站 B{room[5]}0{room[7]} 剩余制造总时间为 {剩余制造加速总时间}')
    #                 总分钟数 = int(剩余制造加速总时间[4:6]) + 60 * 时
    #                 if 当前产物 == '赤金':
    #                     需要无人机数 = (总分钟数 % 72) // 3 + 1
    #                 elif 当前产物 == '经验':
    #                     需要无人机数 = (总分钟数 % 180) // 3 + 1
    #                 else:
    #                     logger.warning('目前不支持该产物切换策略，尚待完善')
    #                     logger.info('返回基建主界面')
    #                     while self.get_infra_scene() != 201:
    #                         if self.find('index_infrastructure') is not None:
    #                             self.tap_element('index_infrastructure')
    #                         elif self.find('12cadpa') is not None:
    #                             self.device.tap((self.recog.w // 2, self.recog.h // 2))
    #                         else:
    #                             self.back()
    #                         self.recog.update()
    #             self.tap((self.recog.w * 3 // 4, self.recog.h * 4 // 5), interval=3)    # 确认加速
    #             self.tap((self.recog.w * 9 // 10, self.recog.h // 2), interval=1)     # 点击当前产品
    #             if 目标产物 == '经验':
    #                 self.tap((self.recog.w // 2, self.recog.h // 2), interval=1)    # 点击中级作战记录
    #             elif 目标产物 == '赤金':
    #                 self.tap((self.recog.w // 10, self.recog.h // 3), interval=1)   # 进入贵金属分类
    #                 self.tap((self.recog.w // 2, self.recog.h // 4), interval=1)    # 点击赤金
    #             self.tap((self.recog.w * 3 // 4, self.recog.h * 2 // 7), interval=1)    # 点击最多
    #             self.tap((self.recog.w * 3 // 4, self.recog.h * 5 // 6), interval=1)    # 确认数量
    #             self.tap((self.recog.w * 3 // 4, self.recog.h * 7 // 10), interval=1)   # 确认更改

    def _open_check_in_detail(self):
        """训练室主页面点 arrange_check_in（屏幕左侧 ~(101,441)）开进驻信息浮窗。

        旧代码 tap((0.25w, 0.95h))=(480,1026)——该坐标在训练室落在左下角技能/进度
        面板，弹出技能详情浮窗而非进驻信息浮窗（Scene -1 空转 7s 后出房重进）。
        与 turn_on_room_detail 同源：找不到模板就 sleep 等动画重扫。
        """
        if pos := self.find("arrange_check_in"):
            self.tap(pos, interval=0.5)
        elif pos := self.find("arrange_check_in_small"):
            self.tap(pos, interval=0.5)
        else:
            self.sleep()

    def _stationary_selection_button(self):
        buttons = self._profession_filter_buttons(stationary_only=True)
        if len(buttons) != 1:
            return None, None
        resource, x, y = buttons[0]
        h, w = loadres(resource).shape[:2]
        return resource, ((x, y), (x + w, y + h))

    def _require_training_selection(self, index):
        expected = "confirm_train" if index == 1 else "confirm_blue"
        interval, attempts = self.selection_transition_timing()
        deadline = monotonic() + (attempts - 1) * interval
        for attempt in range(attempts):
            if attempt:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    break
                self.sleep(min(interval, remaining))
            if self.recog.img.shape != (1080, 1920, 3):
                continue
            self.require_agent_selection_page()
            resource, pos = self._stationary_selection_button()
            if resource is None:
                continue
            if resource != expected:
                raise AgentSelectionPageChanged(
                    "训练室选人页与所点岗位不符，返回房间重试"
                )
            return pos
        raise AgentSelectionNotReady("训练室选人页的确认按钮未稳定，返回房间重试")

    def choose_train(self, agents: list[str], fast_mode=True, choose_error=0):
        target = None
        submitted = None
        clicks = 0
        retry_at = 0.0
        unknown_cnt = 0
        deadline = monotonic() + 120
        while monotonic() < deadline:
            scene = self.scene()
            if scene == Scene.UNKNOWN:
                unknown_cnt += 1
                if unknown_cnt > 5:
                    unknown_cnt = 0
                    target = None
                    self.back_to_infrastructure()
                    self.enter_room("train")
                else:
                    self.sleep()
            elif scene == Scene.CONNECTING:
                self.sleep(1)
            elif scene == Scene.INFRA_MAIN:
                target = None
                self.enter_room("train")
            elif scene == Scene.INFRA_DETAILS or (
                active_overview(self, "train") and overview_tab(self.recog.img)
            ):
                if not active_overview(self, "train") and not (
                    self.find("room_detail") or self.find("arrange_check_in_on")
                ):
                    self._open_check_in_detail()
                    continue
                remaining = retry_at - monotonic()
                if target is not None and remaining > 0:
                    self.sleep(min(remaining, 1))
                    continue
                observed = self.get_agent_from_room(
                    "train", departing_plan=agents, submitted_training_slot=submitted
                )
                occupants = BaseSchedulerSolver._observed_room_names(
                    "train", observed, RIGHT_SIDE_ROOM_CAPACITY["train"]
                )
                logger.debug("训练室两槽实际驻员：%s", occupants)
                missing = next(
                    (
                        (index, name)
                        for index, name in enumerate(agents)
                        if not BaseSchedulerSolver._training_slot_matches(
                            index, name, occupants[index]
                        )
                    ),
                    None,
                )
                if missing is None:
                    return
                if missing != target:
                    clicks = 0
                target, submitted = missing, None
                if clicks >= 2:
                    raise AgentSelectionNotReady("未能打开训练室选人页，返回房间重试")
                idx, _ = target
                retry_at = monotonic() + 10
                clicks += 1
                if active_overview(self, "train"):
                    self._open_room_selection("train", training_slot=idx)
                else:
                    self.tap((self.recog.w * 0.82, self.recog.h * 0.18 * (idx + 1)))
            elif scene == Scene.TRAIN_FINISH:
                self.tap((self.recog.w * 0.05, self.recog.h * 0.95), interval=0.5)
            elif scene == Scene.TRAIN_MAIN:
                self._open_check_in_detail()
            elif scene in (Scene.INFRA_ARRANGE_ORDER, Scene.RIIC_OPERATOR_SELECT):
                if target is None:
                    self.back()
                    continue
                idx, name = target
                self._require_training_selection(idx)
                label = name if name in ("", "Free") else f"[[operator:{name}]]"
                logger.info(
                    "正在安排 %s 进驻训练室%s",
                    label,
                    "协助位" if idx == 0 else "训练位",
                    extra={
                        "log_room": "train",
                        "log_agents": [name] if name not in ("", "Free") else [],
                        "log_event": {
                            "type": "training-selection",
                            "positions": [{"agent": name, "index": idx}]
                            if name
                            else [],
                        },
                    },
                )
                options = {"choose_error": choose_error} if choose_error else {}
                if idx == 0:
                    self.choose_agent([name], "train", fast_mode, **options)
                else:
                    self.choose_train_ope(name, **options)
                self.tap_confirm("train", training_slot=idx)
                submitted, target = target, None
            else:
                target = None
                self.back_to_infrastructure()
        raise AgentSelectionNotReady("训练室选人超时，返回房间重试")

    @fixed_selection_profile
    def choose_train_ope(self, ope: str, choose_error=0):
        from arknights_mower.utils.selection_branch import branch_filter_state

        order = self.detect_arrange_order("train_trainee")
        if (
            not choose_error
            and ope not in ("Free", "Current", "阿米娅")
            and order is not None
            and order[0] in ("等级", "稀有度")
            and self._select_visible_trainee(ope)
        ):
            self.last_room = "train"
            return
        if order is None or order[0] == "信赖值":
            self.switch_arrange_order("等级", "train_trainee", refresh=False)
        profession = "ALL"
        branch = None
        if ope != "阿米娅" and ope not in ["Current", "Free"]:
            profession = agent_profession[ope]
            self.profession_filter(profession)
            if not choose_error and branch_filter_state(
                getattr(self.recog, "img", None), profession
            ) == (False, False):
                if self._select_visible_trainee(ope, sidebar_open=True):
                    self.last_room = "train"
                    return
                if self.op_data.profession_filter:
                    branch = agent_branch.get(ope)
        if ope in ("Free", "阿米娅"):
            self.profession_filter("ALL")
        # 训练卡片延伸到屏幕右侧，职业栏会遮住末列姓名。
        self._close_profession_filter()
        right_swipe = 0
        max_swipe = 50
        observation = None
        previous_page = None
        narrowed = False
        named_target = ope != "Free"
        profession_pages = []
        while True:
            try:
                candidates = [ope] if named_target else self.get_free_list([])
                sel, ret = self.scan_agent(
                    candidates,
                    max_agent_count=1,
                    train=True,
                    observation=observation,
                    respect_train_selection=ope != "Free",
                )
                observation = None
                if sel and (sel == [ope] or ope == "Free"):
                    ope = sel[0]
                    break
                if (
                    branch
                    and any(name and scope for name, scope in ret)
                    and not any(
                        self.same_agent_page(ret, page, allow_unknown=True)
                        for page in profession_pages
                    )
                ):
                    # 首屏和之后的两个不同页面；同一手势重试、尾页回弹均不算新页。
                    profession_pages.append(tuple(ret))
                if branch and len(profession_pages) == 3:
                    self._set_profession_filter_open(True)
                    narrowed = select_visible_branch(self, profession, branch)
                    branch = None
                    if not narrowed:
                        self.profession_filter("ALL")
                        self.profession_filter(profession)
                    self._close_profession_filter()
                    right_swipe = 0
                    previous_page = observation = None
                    continue
                if right_swipe >= max_swipe:
                    raise AgentPageNotAdvanced("训练干员搜索达到上限，返回房间重试")
                if (
                    not self.low_frame_rate_mode
                    and right_swipe >= 3
                    and ret == previous_page
                ):
                    if not narrowed and getattr(self, "choose_error", None) is not None:
                        self.choose_error.add(ope)
                    raise AgentPageNotAdvanced("训练干员列表已到末尾，返回房间重试")
                previous_page = ret
                moved, observation = self.swipe_agent_page(
                    ret, [ope], train=True, return_page=True
                )
                right_swipe += moved
            except (AgentPageNotAdvanced, AgentCardObservationNotReady) as error:
                if not narrowed:
                    if isinstance(error, AgentPageNotAdvanced):
                        raise TraineeCardUnavailable(
                            ope,
                            getattr(self, "op_data", None),
                            error,
                            candidates=None if named_target else tuple(candidates),
                        ) from error
                    raise
                self.require_agent_selection_page()
                self.profession_filter(profession)
                self._close_profession_filter()
                narrowed = False
                right_swipe = 0
                previous_page = observation = None
        if named_target:
            # 训练位一次只选一人；在当前列表的新帧核对姓名与蓝框即可结束。
            try:
                verified = self.verify_agent([ope], "train", train=True)
            except AgentSelectionPageChanged:
                raise
            except AgentSelectionNotReady:
                verified = False
            if verified:
                self.last_room = "train"
                return
            self.require_agent_selection_page()
            if not self.find("confirm_train"):
                raise AgentSelectionNotReady("训练选人页尚未确认，返回房间重试")
        if narrowed:
            self.profession_filter(profession)
            self._close_profession_filter()
        else:
            self.swipe_left(right_swipe, special_filter=profession, train=True)
        self.ctap((1280, 60), 0.3)
        self.ctap((1280, 60), 0.3)
        logger.debug("验证训练位干员选择")
        if not self.verify_agent([ope], "train", train=True):
            logger.debug([ope])
            raise Exception("检测到干员选择错误，重新选择")
        self.last_room = "train"

    def _select_visible_trainee(self, name, *, sidebar_open=False):
        img = getattr(self.recog, "_img", None)
        if not isinstance(img, np.ndarray):
            return False
        button_x = 1554 if sidebar_open else 1669
        if self._profession_filter_buttons(stationary_only=True) != (
            ("confirm_train", button_x, 997),
        ):
            return False
        try:
            page = self.agent_page_reader(train=True)(img)
        except (cv2.error, ValueError):
            self.require_agent_selection_page()
            return False
        target = [card for card in page if card[0] == name]
        if len(target) != 1 or (
            sidebar_open and not self._cards_before_profession_sidebar(target)
        ):
            return False
        self.require_agent_selection_page()
        if self.find("connecting"):
            raise AgentSelectionNotReady("训练选人页仍在连接，返回房间重试")
        try:
            selected, _ = self.scan_agent(
                [name],
                max_agent_count=1,
                train=True,
                observation=self.observe_agent_page(page, train=True),
                respect_train_selection=True,
                exclude_sidebar=sidebar_open,
            )
            if selected and self.wait_for_arranged_agents(
                [name], train=True, quick_check=True
            ):
                self.require_agent_selection_page()
                return True
        except AgentSelectionPageChanged:
            raise
        except AgentSelectionNotReady:
            pass
        self.require_agent_selection_page()
        if not self.find("confirm_train"):
            raise AgentSelectionNotReady("训练选人页尚未确认，返回房间重试")
        return False

    def _reconcile_room_observation(
        self, room, observed, *, group_transitions=None, expected_agents=None
    ):
        """提交已确认岗位的驻员归属、离宿结果及恢复责任。"""
        slots = {
            index: item["agent"]
            for index, item in enumerate(observed)
            if item.get("observed", True)
        }
        complete = len(slots) == len(observed)
        if room.startswith("room_") and observed:
            empty_rooms = getattr(self, "_confirmed_empty_work_rooms", None)
            if any(slots.values()):
                if empty_rooms is not None:
                    empty_rooms.discard(room)
            elif complete:
                if empty_rooms is None:
                    self._confirmed_empty_work_rooms = empty_rooms = set()
                empty_rooms.add(room)
        task = self.task
        if expected_agents is not None and room.startswith("dorm"):
            # 两人充能等短名单会清空其余床位，读房仍返回完整宿舍。
            expected_agents = expected_agents + [""] * (
                len(self.op_data.plan[room]) - len(expected_agents)
            )
        confirmed_release = (
            room.startswith("dorm")
            and complete
            and task is not None
            and (task.plan.get(room) if expected_agents is None else expected_agents)
            == [item["agent"] for item in observed]
        )
        for name, operator in self.op_data.operators.items():
            if (
                operator.current_room != room
                or not complete
                and operator.current_index not in slots
                or slots.get(operator.current_index) == name
            ):
                continue
            confirmed_departure = confirmed_release or (
                room.startswith("dorm")
                and complete
                and getattr(task, "strict_mood_limit", False)
                and task.meta_data == name
                and self.op_data.has_rest_mood_limit(name)
                and getattr(task, "mood_limit", None) in (None, operator.upper_limit)
            )
            retain_dorm_sample = (
                confirmed_departure
                and name not in slots.values()
                and operator.time_stamp is not None
                and has_resting_mood(operator)
                and not operator.mood_is_prediction
            )
            if room.startswith("dorm"):
                _, bed = self.op_data.get_dorm_by_name(
                    name, group_transitions=group_transitions
                )
                if bed is not None and bed.name == name:
                    bed.reset()
                if (
                    getattr(self.task, "strict_mood_limit", False)
                    and self.task.meta_data == name
                ):
                    operator.rest_mood_release_limit = operator.upper_limit
            operator.current_room, operator.current_index = "", -1
            if (
                confirmed_release
                and name not in slots.values()
                and getattr(task, "strict_mood_limit", False)
                and task.meta_data == name
                and self.op_data.has_rest_mood_limit(name)
                and getattr(task, "mood_limit", None) in (None, operator.upper_limit)
            ):
                self._cancel_released_group_shift_targets(name)
            if retain_dorm_sample:
                # 离宿保留原实读及采样时间，待命后停止沿用宿舍恢复速度。
                operator.depletion_rate = 0
            else:
                operator.time_stamp = None
            if name == "菲亚梅塔":
                self._refresh_fiammetta_task(None)
            if self.task is not None and self.task.type != TaskTypes.SHIFT_OFF:
                release_task = self.find_next_task(
                    task_type=TaskTypes.RELEASE_DORM, operator_name=name
                )
                if release_task and self.task is not release_task:
                    release_task.remove_release_dorm_operator(name)
                    if not release_task.plan:
                        remove_queued_task(self.tasks, release_task)
            logger.info(
                f"重设 [[operator:{name}]] 至空闲",
                extra={
                    "log_room": room,
                    "log_agents": [name],
                    "log_event": {"type": "operator-reset-idle"},
                },
            )
        if getattr(self.task, "emergency_staffing", False) and isinstance(
            self.emergency_state, dict
        ):
            targets = self.emergency_state.get("staffing_plan", {}).get(room, [])
            confirmed = [
                name if slots.get(index) == name else "Current"
                for index, name in enumerate(targets)
            ]
            self._emergency_sync_compensation({room: confirmed})
        if room.startswith("dorm") and slots:
            self._recovery_plan_dirty = True
        pause = getattr(self, "_routine_drone_pauses", {}).get(room)
        if pause is not None and observed:
            roster = frozenset((index, name) for index, name in slots.items() if name)
            if complete:
                pause.observed_roster = roster
                if not roster:
                    pause.checked_roster = roster
            elif pause.observed_roster is not None and roster - pause.observed_roster:
                pause.observed_roster = roster.union(
                    (index, name)
                    for index, name in pause.observed_roster
                    if index not in slots
                )
        if not complete:
            logger.warning("%s 名单识别未决，保留未确认驻员与床位缓存", room)
            return
        # 完整空房间同样产生成功观测；部分名单只更新已确认岗位。
        observations = getattr(self.op_data, "room_observations", {})
        observations[room] = observations.get(room, 0) + 1
        self.op_data.room_observations = observations
        if getattr(self, "defer_backup_plan_until_mood_read", False):
            self._initial_verified_rooms = getattr(
                self, "_initial_verified_rooms", set()
            )
            self._initial_verified_rooms.add(room)
        self._observe_rescue_staffing_log(room, observed)

    def refresh_current_room(self, room, current_index=None):
        _current_room = self.op_data.get_current_room(room, current_index=current_index)
        if _current_room is None:
            self.get_agent_from_room(room)
            _current_room = self.op_data.get_current_room(room, True)
        return _current_room

    def get_order_remaining_time(self):
        if self.task.type == TaskTypes.RUN_ORDER and self.task.meta_data:
            self._reach_run_order_trade_page(self.task.meta_data, order_list=True)
        else:
            self._wait_drone_interface()
        # 订单剩余时间
        execute_time = self.double_read_time(
            self._run_order_time_region(),
            use_digit_reader=True,
        )
        return round((execute_time - datetime.now()).total_seconds(), 1)

    def _cancel_pending_shift_on(self, name):
        """实际上岗只撤销本人的旧工作目标，保留宿舍迁移和其他人的动作。"""
        locks_changed = False
        for task in task_view(self.tasks, TaskScope.REPLAN):
            if (
                task is getattr(self, "task", None)
                or task.type != TaskTypes.SHIFT_ON
                or getattr(task, "group_shift_expected", {})
                or not any(
                    name in names
                    for plan in (task.plan, getattr(task, "backup_shift_intent", {}))
                    for room, names in plan.items()
                    if not room.startswith("dorm")
                )
            ):
                continue
            if hasattr(task, "backup_shift_intent") and not getattr(
                task, "backup_shift_active", False
            ):
                task.plan = copy.deepcopy(task.backup_shift_intent)
                del task.backup_shift_intent
                del task.backup_shift_conditions
            task.plan = {
                room: names
                if room.startswith("dorm")
                else ["Current" if agent == name else agent for agent in names]
                for room, names in task.plan.items()
                if room.startswith("dorm")
                or any(agent not in (name, "Current") for agent in names)
            }
            locked = getattr(task, "product_shift_locked", False)
            locks_changed |= locked
            # 只剩清床动作时也移除，不能留下无人回班的旧清床任务。
            if not any(
                agent not in ("Current", "Free", "")
                for names in task.plan.values()
                for agent in names
            ):
                self.tasks[:] = [queued for queued in self.tasks if queued is not task]
            elif locked:
                slots = {
                    (room, index)
                    for room, names in task.plan.items()
                    for index, agent in enumerate(names)
                    if agent != "Current"
                }
                self._reserve_deferred_product_shift(task, slots)
            logger.info(f"{name}已重新上岗，撤销其旧上班安排")
        if locks_changed:
            self._refresh_deferred_product_reservations()

    def current_room_changed(self, instance, *, started_working=False):
        if self._initial_mood_read_pending():
            return
        # 构造干员及副表演算也可能设置位置；仅实际登记对象的上岗使预约失效。
        if self.op_data.operators.get(instance.name) is not instance:
            return
        if started_working:
            self._cancel_pending_shift_on(instance.name)
        if not self.op_data.first_init:
            logger.info(f"{instance.name} 房间变动")
            if instance.refresh_order_room[0]:
                ref_rooms = (
                    instance.refresh_order_room[1]
                    if instance.refresh_order_room[1]
                    else list(self.op_data.run_order_rooms.keys())
                )
                for ref_room in ref_rooms:
                    self.refresh_run_order_time(ref_room)
            if (
                instance.name in self.op_data.operators
                and self.op_data.operators[instance.name].refresh_drained
            ):
                self.refresh_drained_time()

    def refresh_drained_time(self):
        logger.debug("刷新用尽倒计时")
        invalidate_replacement_checks(self)
        solved = []
        for agent in self.op_data.exhaust_agent:
            if agent in solved:
                continue
            logger.debug(f"开始检查{agent}")
            shift_off = self.find_next_task(
                datetime.now() + timedelta(minutes=1),
                task_type=TaskTypes.EXHAUST_OFF,
                operator_name=agent,
                compare_type=">",
                scope=TaskScope.REPLAN,
            )
            if shift_off:
                logger.info(f"移除 {shift_off.meta_data} 用尽下班任务以刷新时间")
                exhausts = shift_off.meta_data.split(",")
                solved.extend(exhausts)
                remove_queued_task(self.tasks, shift_off)
                for o in exhausts:
                    self.op_data.operators[o].time_stamp = None
                self.task
            else:
                self.op_data.operators[agent].time_stamp = None
        if solved:
            self.tasks.append(
                (
                    SchedulerTask(
                        time=datetime.now(),
                        task_plan={},
                        task_type=TaskTypes.NOT_SPECIFIC,
                    )
                )
            )

    def refresh_run_order_time(self, room):
        logger.debug("检测到插拔房间人员变动！")
        for pending in task_view(self.tasks, TaskScope.REPLAN):
            if pending.type != TaskTypes.RUN_ORDER or pending.meta_data != room:
                continue
            if pending is self.task or any(
                getattr(pending, field, False)
                for field in (
                    "run_order_original_roster",
                    "run_order_restore_pending",
                    "emergency_original_roster",
                    "maintenance_replacement_run",
                    "maintenance_advance_before_backup",
                )
            ):
                return
            remove_queued_task(self.tasks, pending)
            self._queue_order_refresh(room)
            logger.info("实际驻员变化，重新读取 %s 的跑单时间", room)
            return

    def skip(self, task_names="All"):
        if task_names == "All":
            task_names = ["planned", "collect_notification", "todo_task"]
        if "planned" in task_names:
            self.planned = True
        if "todo_task" in task_names:
            self.todo_task = True
        if "collect_notification" in task_names:
            self.collect_notification = True

    def no_pending_task(self, minute=0):
        return self.find_next_task(datetime.now() + timedelta(minutes=minute)) is None

    def reload(self):
        """按生效排班表配置的源石碎片房间补货，不读取当前产物。"""
        error = False
        pending_targets = {}
        for task in self.tasks:
            pending_targets.update(getattr(task, "pending_product_targets", {}))
            if task.type == TaskTypes.SWITCH_PRODUCT:
                room, target = parse_product_task_meta(task.meta_data)
                pending_targets[room] = target
        for room, product in self.op_data.products.items():
            if not room.startswith("room_") or product not in (
                "orirock",
                "orirock_device",
            ):
                continue
            if room in pending_targets and pending_targets[room] != product:
                logger.info(
                    "%s正在等待切换产物，本轮不补充旧配方队列",
                    self.translate_room(room),
                )
                continue
            try:
                self.enter_room(room)
                self._wait_drone_interface(
                    interval=0.25, accelerate_template="manufacture_accelerate"
                )
                logger.info(
                    f"开始搓玉补货:{room}（{MANUFACTURE_PRODUCTS[product].name}）"
                )
                self._fill_manufacture_queue(material_limited=True)
                self.scene_graph_navigation(Scene.INFRA_MAIN)
            except MowerExit:
                raise
            except Exception as e:
                save_exception(e)
                logger.exception(e)
                error = True
                self.recog.update()
                back_count = 0
                while self.scene() != Scene.INFRA_MAIN:
                    self.back()
                    back_count += 1
                    if back_count > 3:
                        raise e
        if not error:
            self.reload_time = datetime.now()

    def on_maa_callback(self, msg, details, arg, *, observation_run=None):
        """MAA 回调入口：累积掉落统计、代发上报请求、输出可读日志行。"""
        d = parse_details(details)
        from arknights_mower.solvers.growth import record_growth_callback

        record_growth_callback(self, msg, d, observation_run)
        from arknights_mower.utils.maa_catalyst import record_callback

        record_callback(self, msg, d, observation_run)
        observe_maa_callback(self, msg, d, generation=observation_run)
        logger.debug("MAA 回调 %s %s", msg, d, extra={"log_group": "maa-integration"})
        try:
            self._record_maa_daily_callback(msg, d)
        except Exception:
            logger.exception(
                "保存 MAA 每日任务完成记录失败", extra={"log_group": "maa-integration"}
            )
        try:
            self._record_maa_copilot_callback(msg, d)
            self._record_maa_copilot_callback(msg, d, paradox=True)
        except Exception:
            logger.exception(
                "保存 MAA 自动战斗作业进度失败", extra={"log_group": "maa-integration"}
            )
        if (shop_task := getattr(self, "maa_event_shop_task", None)) is not None:
            shop_task.record(msg, d)
        try:
            self._record_maa_sss_callback(msg, d)
        except Exception:
            logger.exception(
                "保存 MAA 保全派驻进度失败", extra={"log_group": "maa-integration"}
            )
        try:
            self._record_maa_blackflow_callback(msg, d)
        except Exception:
            logger.exception(
                "保存 MAA 黑流树海刷开局完成记录失败",
                extra={"log_group": "maa-integration"},
            )
        if msg == 3:  # AllTasksCompleted follows the final StageDrops receipt.
            battle_inventory_active.clear()
        if msg == 20003 and d.get("what") == "StageDrops":
            try:
                from arknights_mower.utils.maa_inventory import MaaDropInventory

                if getattr(self, "maa_drop_inventory", None) is None:
                    self.maa_drop_inventory = MaaDropInventory()
                self.maa_drop_inventory.record(d)
                self.refresh_maa_inventory_targets()
            except Exception:
                logger.exception(
                    "MAA 掉落入库或停止目标更新失败，请检查库存",
                    extra={"log_group": "maa-integration"},
                )
            inner = d.get("details")
            inner = inner if isinstance(inner, dict) else {}
            drops = _drop_entries(inner.get("drops"))
            stats = _drop_entries(inner.get("stats"))
            if drops:
                stage_drop["details"].append(drops)
            if stats:
                stage_drop["summary"] = stats
        if msg in (10002, 10000, 10004) and type(d.get("taskid")) is int:
            getattr(self, "maa_inventory_tasks", {}).pop(d["taskid"], None)
        if msg == 10001 and d.get("taskchain") == "Fight":
            try:
                self.refresh_maa_inventory_targets()
            except Exception:
                logger.exception(
                    "MAA 库存目标更新失败", extra={"log_group": "maa-integration"}
                )
        if msg == REPORT_REQUEST:
            # 上报在守护线程里进行；此处仍要兜住线程创建失败，回调不得抛错。
            try:
                upload_report(d)
            except Exception as e:
                logger.warning(
                    f"MAA 上报请求处理失败：{e}", extra={"log_group": "maa-integration"}
                )
        if self.maa_callback is None:
            return
        line = self.maa_callback.describe(msg, d)
        if line is not None:
            logger.log(line.level, line.text, extra={"log_group": "maa-integration"})

    def refresh_maa_inventory_targets(self):
        """Update only inventory-bound Fight tasks; preserve all other parameters."""
        tasks = getattr(self, "maa_inventory_tasks", {})
        if not tasks:
            return
        from arknights_mower.utils.maa_stage_inventory import (
            load_inventory_snapshot,
            maa_fight_drop_targets,
        )

        inventory, _ = load_inventory_snapshot()
        for task_id, entry in list(tasks.items()):
            params, rules = entry
            targets = maa_fight_drop_targets(
                params["stage"],
                rules,
                inventory,
                self.maa_drop_inventory.accumulated(task_id),
            )
            updated = {**params, "drops": targets["drops"]}
            if targets["reached"]:
                updated.update(times=0, medicine=0, stone=0, expiring_medicine=0)
            if updated == params:
                continue
            if self.MAA.set_task_params(task_id, updated):
                tasks[task_id] = (updated, rules)
                if targets["reached"] and params["times"]:
                    logger.info(
                        "%s 库存已达上限，结束该关并继续后续任务",
                        params["stage"],
                        extra={"log_group": "maa-integration"},
                    )
            else:
                logger.warning(
                    "%s 库存停止目标未被 MAA 接受",
                    params["stage"],
                    extra={"log_group": "maa-integration"},
                )

    def report_maa_progress(self):
        """按间隔播报 MAA 进度；未到间隔不产生日志行。"""
        if self.maa_callback is None:
            return
        line = self.maa_callback.heartbeat()
        if line is not None:
            logger.log(line.level, line.text, extra={"log_group": "maa-integration"})

    def update_maa_navigation(self, ota_tasks_path):
        """Download navigation atomically, falling back to an intact local cache."""
        from arknights_mower.utils.update_runtime import read_json, write_json

        try:
            logger.debug(
                "开始更新MAA活动关卡导航……", extra={"log_group": "software-update"}
            )
            ota_tasks_url = (
                "https://api.maa.plus/MaaAssistantArknights/api/resource/tasks.json"
            )
            ota_tasks_path.parent.mkdir(parents=True, exist_ok=True)
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36 Edg/133.0.0.0"
            }
            with requests.get(ota_tasks_url, headers=headers, timeout=60) as response:
                response.raise_for_status()
                res = response.content.decode("utf-8")
            tasks = json.loads(res)
            if (
                not isinstance(tasks, dict)
                or not tasks
                or not all(isinstance(task, dict) for task in tasks.values())
            ):
                raise ValueError("MAA 活动导航必须是非空任务定义对象")
            if getattr(config.conf, "maa_growth_enabled", False):
                from arknights_mower.utils.growth_execution import merge_growth_tasks

                tasks = merge_growth_tasks(tasks)
            write_json(ota_tasks_path, tasks)
            logger.info(
                "MAA 活动关卡导航下载完成，等待资源加载确认",
                extra={"log_group": "software-update"},
            )
            return tasks
        except Exception as e:
            logger.error(
                f"MAA活动关卡导航更新失败：{str(e)}",
                extra={"log_group": "software-update", "archive_screenshots": False},
            )
            save_exception(e)

        cached = read_json(ota_tasks_path, None)
        if (
            isinstance(cached, dict)
            and cached
            and getattr(config.conf, "maa_growth_enabled", False)
        ):
            from arknights_mower.utils.growth_execution import merge_growth_tasks

            guarded = merge_growth_tasks(cached)
            if guarded != cached:
                write_json(ota_tasks_path, guarded)
            return guarded
        return cached if isinstance(cached, dict) and cached else None

    def initialize_maa(self, *, on_task_event=None):
        from arknights_mower.utils.maa_backup import (
            MaaCallError,
            VerifiedAsst,
        )
        from arknights_mower.utils.maa_inventory import MaaDropInventory
        from arknights_mower.utils.update_runtime import read_json

        observation_run = begin_maa_observations(self)

        def callback(msg, details, arg):
            if on_task_event is not None and msg in (10000, 10002, 10004):
                on_task_event(msg, parse_details(details))
            return self.on_maa_callback(
                msg, details, arg, observation_run=observation_run
            )

        self.maa_drop_inventory = MaaDropInventory()
        self.maa_inventory_tasks = {}
        self.maa_daily_tasks = {}
        self.maa_copilot_task = None
        self.maa_paradox_task = None
        self.maa_sss_task = None
        self.maa_blackflow_task = None
        self.maa_event_shop_task = None
        battle_inventory_active.set()

        if os.environ.get("MOWER_ANDROID") == "1":
            from mower_android.maa import Asst

            from arknights_mower.utils.maa_runtime import navigation_cache_path

            self.maa_callback = MaaCallbackLog()
            self.MAA = VerifiedAsst(Asst, config.conf.maa_path, callback)
            self.stages = []
            path = pathlib.Path(resolve_config_path(config.conf.maa_path))
            ota_tasks_path = navigation_cache_path(path, android=True)
            navigation = self.update_maa_navigation(ota_tasks_path)
            if getattr(config.conf, "maa_growth_enabled", False):
                from arknights_mower.utils.growth_execution import merge_growth_tasks

                navigation = merge_growth_tasks(navigation or {})
                from arknights_mower.utils.update_runtime import write_json

                write_json(ota_tasks_path, navigation)
            if navigation is not None:
                from arknights_mower.utils.maa_resource_update import (
                    load_android_maa_navigation,
                )

                if not load_android_maa_navigation(path, navigation):
                    raise MaaCallError("load", detail="Android 活动导航加载失败")
                logger.info(
                    "MAA Android 活动关卡导航加载成功",
                    extra={"log_group": "maa-runtime"},
                )
            if not self.MAA.connect():
                raise RuntimeError("安卓 MAA 引擎未连接")
            return
        from arknights_mower.utils.maa_bridge import CONNECTION, selected_profile
        from arknights_mower.utils.maa_runtime import (
            load_maa_with_navigation,
            maa_adb_command,
        )

        conf = config.conf
        path = pathlib.Path(resolve_config_path(conf.maa_path))
        self.maa_callback = MaaCallbackLog()
        selected = selected_profile(conf, self.device)
        options = {"bridge_device": self.device} if selected is not None else {}
        self.MAA = load_maa_with_navigation(
            path, callback, self.update_maa_navigation, **options
        )
        InstanceOptionType = self.MAA.instance_options

        resource = read_json(path / "resource" / "version.json", {})
        resource_version = (
            resource.get("last_updated", "未知")
            if isinstance(resource, dict)
            else "未知"
        )
        from arknights_mower.utils.maa_storage import storage_root

        logger.info(
            "MAA 资源加载成功 | core=%s | resource=%s | path=%s | incremental_path=%s",
            self.MAA.get_version(),
            resource_version,
            path,
            storage_root(path) / "cache",
            extra={"log_group": "maa-runtime"},
        )
        self.stages = []
        touch_set = self.MAA.set_instance_option(
            InstanceOptionType.touch_type,
            "adb" if selected is not None else conf.maa_touch_option,
        )
        if selected is not None and not touch_set:
            raise RuntimeError("MAA 无法使用 MowerBridge 触控模式。")
        adb_path = getattr(self.device.client, "adb_bin", None) or resolve_config_path(
            conf.maa_adb_path
        )
        for name in ("adblite_enabled", "kill_on_adb_exit"):
            option = getattr(InstanceOptionType, name, None)
            if option is not None:
                self.MAA.set_instance_option(option, "0")
        guard_adb(adb_path, timeout=io_timeout(10))
        connection = (
            CONNECTION
            if selected is not None
            else (
                maa_adb_command(adb_path),
                self.device.client.device_id,
                conf.maa_conn_preset,
            )
        )
        if self.MAA.connect(*connection):
            logger.info("MAA 连接成功", extra={"log_group": "maa-runtime"})
        else:
            logger.info("MAA 连接失败", extra={"log_group": "maa-runtime"})
            raise Exception("MAA 连接失败")

    def append_maa_task(self, type, *, mall_action=None):
        if type == "StartUp":
            self.MAA.append_task(
                "StartUp",
                {"client_type": _maa_client_type(getattr(self, "device", None))},
            )
        elif type == "Fight":
            from arknights_mower.utils.config_backup import backup_lock
            from arknights_mower.utils.growth_farming import active_chip_farming_target
            from arknights_mower.utils.maa_stage_inventory import (
                SUPPLY_PRESETS,
                load_inventory_snapshot,
                maa_fight_drop_targets,
                supports_auto_supply,
            )

            with backup_lock:
                settings = self.maybe_switch_expired_activity_plan()
                conf = config.conf
                _plan = conf.maa_weekly_plan[get_server_weekday()]
                use_all_medicine = is_game_date(
                    getattr(conf, "medicine_use_all_date", None)
                )
            logger.info(
                f"现在服务器是{_plan.weekday}", extra={"log_group": "maa-integration"}
            )
            growth = active_chip_farming_target(
                _plan.weekday, settings.filter_by_availability if settings else None
            )
            if growth and growth.rules:
                stages = (
                    ["Annihilation"] if "Annihilation" in _plan.stage else []
                ) + list(growth.rules)
                plan = StagePlan(stages, growth=growth)
            else:
                plan = self.apply_maa_stage_inventory_rules(_plan.stage)

            saved_rules = (
                copy.deepcopy(conf.maa_stage_limit_rules)
                if conf.maa_stage_inventory_enable
                else []
            )
            inventory = {} if plan.limit_fallback else load_inventory_snapshot()[0]
            if not hasattr(self, "maa_inventory_tasks"):
                self.maa_inventory_tasks = {}
            auto_supply = any(
                stage in SUPPLY_PRESETS for stage in plan.stages
            ) and supports_auto_supply(self.MAA.get_version())
            for stage in plan.stages:
                rules = plan.limit_rules(stage, saved_rules)
                targets = maa_fight_drop_targets(stage, rules, inventory)
                if targets["reached"]:
                    continue
                # 低级关可能不掉落库存目标材料。绑定上限时保留原关号。
                fight_stage = (
                    stage.split("-")[0]
                    if auto_supply and stage in SUPPLY_PRESETS and not targets["bound"]
                    else stage
                )
                logger.info(
                    f"提交关卡:{fight_stage}", extra={"log_group": "maa-integration"}
                )
                params = {
                    "stage": fight_stage,
                    "medicine": _MAA_UNLIMITED_MEDICINE
                    if use_all_medicine
                    else _plan.medicine,
                    "stone": 999 if conf.maa_eat_stone else 0,
                    "times": 999,
                    "series": 0,
                    "report_to_penguin": conf.maa_report_to_penguin,
                    "client_type": _maa_client_type(getattr(self, "device", None)),
                    "penguin_id": conf.maa_penguin_id,
                    "DrGrandet": False,
                    "server": "CN",
                    "medicine_expire_days": max(0, conf.medicine_expire_days),
                    "report_to_yituliu": conf.maa_report_to_yituliu,
                    "yituliu_id": conf.maa_yituliu_id,
                }
                if targets["bound"]:
                    params.update(drops=targets["drops"])
                task_id = self.MAA.append_task("Fight", params)
                remember_maa_activity(
                    self, task_id, "Fight", "stage-plan", stage=fight_stage
                )
                if targets["bound"] and task_id:
                    self.maa_inventory_tasks[task_id] = (params, rules)
                self.stages.append(fight_stage)
                logger.info(
                    "MAA 已接受关卡:%s | task_id=%s",
                    fight_stage,
                    task_id,
                    extra={"log_group": "maa-integration"},
                )

        elif type == "Mall":
            conf = config.conf
            params = {
                "shopping": mall_action == "shopping"
                if mall_action
                else getattr(
                    conf,
                    "should_run_maa_mall",
                    getattr(conf, "maa_mall_enable", True)
                    and getattr(conf, "maa_mall_mode", "maa") == "maa",
                ),
                "buy_first": conf.maa_mall_buy.split(","),
                "blacklist": conf.maa_mall_blacklist.split(","),
                "credit_fight": not mall_action
                and conf.maa_credit_fight
                and "" not in self.stages
                and self.credit_fight is None
                and not self._maa_daily_done("credit_fight"),
                "formation_index": max(0, min(4, conf.credit_fight.squad)),
                "force_shopping_if_credit_full": conf.maa_mall_ignore_blacklist_when_full,
                "visit_friends": mall_action == "visit_friends"
                if mall_action
                else getattr(
                    conf,
                    "should_run_maa_visit_friend",
                    getattr(conf, "visit_friend_enable", False)
                    and getattr(conf, "visit_friend_mode", "maa") == "maa",
                ),
                "only_buy_discount": conf.maa_mall_only_buy_discount,
                "reserve_max_credit": conf.maa_mall_reserve_max_credit,
            }
            params["visit_friends"] = params[
                "visit_friends"
            ] and not self._maa_daily_done("visit_friends")
            task_id = self.MAA.append_task("Mall", params)
            self._remember_maa_daily_task(
                task_id,
                "Mall",
                [key for key in ("visit_friends", "credit_fight") if params[key]],
            )
        elif type == "Award":
            params = {
                "award": True,
                "mail": getattr(config.conf, "maa_mail", False),
                **{
                    key: getattr(config.conf, f"maa_{key}", False)
                    and not self._maa_daily_done(key)
                    for key in AWARD_CHECKS
                },
            }
            try:
                task_id = self.MAA.append_task("Award", params)
            except MaaCallError as error:
                if (
                    error.operation != "append_task"
                    or error.task_type != "Award"
                    or not any(params[key] for key in MONTHLY_EXCHANGES)
                ):
                    raise
                logger.warning(
                    "MAA 拒绝带凭证兑换的领取奖励任务，本次仅领取常规奖励，请更新 MAA 核心和资源",
                    extra={"log_group": "maa-integration"},
                )
                params = {k: v for k, v in params.items() if k not in MONTHLY_EXCHANGES}
                task_id = self.MAA.append_task("Award", params)
            if params["award"]:
                remember_maa_activity(self, task_id, "Award", "mission")
            self._remember_maa_daily_task(
                task_id,
                "Award",
                [key for key in AWARD_CHECKS if params.get(key)],
            )

    def maybe_switch_expired_activity_plan(self) -> _WeeklyPlanSettings | None:
        """Read the active plan and its growth setting after any due switch."""
        try:
            from arknights_mower.utils.config.weekly_plan_loader import (
                get_weekly_plan_manager,
            )
            from arknights_mower.utils.config_backup import backup_lock

            with backup_lock:
                manager = get_weekly_plan_manager()
                manager.maybe_switch_expired_activity_plan()
                key = manager.get_active_plan_key()
                return _WeeklyPlanSettings(
                    key, manager.get_growth_chip_farming().get(key)
                )
        except Exception:
            logger.exception(
                "检测活动结束并切换刷理智周计划失败，继续使用当前方案",
                extra={"log_group": "weekly-plan-editor", "archive_screenshots": False},
            )
            return None

    def maa_stop(self, stop=True):
        stopped = None
        if stop:
            stopped = self.MAA.stop()
            clear_maa_observations(self)
        battle_inventory_active.clear()
        logger.debug(stage_drop, extra={"log_group": "maa-runtime"})
        # 有掉落东西再发
        if stage_drop["details"] and not self.drop_send:
            send_message(
                maa_template.render(stage_drop=stage_drop),
                "MAA 作战掉落汇总",
                body_is_html=True,
            )
            self.drop_send = True
        return stopped

    def release_maa(self):
        return maa_control.release(self)

    def append_maa_theme_task(self):
        """将主题恢复追加到当前队列，由调用者统一启动并处理停止。"""
        conf = config.conf
        if not conf.maa_restore_theme_enable or self.MAA is None:
            return
        theme = conf.maa_restore_theme.strip()
        if not theme:
            logger.warning(
                "未选择目标主题，跳过恢复主题", extra={"log_group": "maa-integration"}
            )
            return
        if config.stop_maa.is_set() or config.stop_mower.is_set():
            return
        try:
            version = self.MAA.get_version()
            try:
                supported = Version(version) >= Version("6.17.3")
            except InvalidVersion:
                supported = False
            if not supported:
                logger.warning(
                    f"恢复主题需要 MAA v6.17.3 或更高版本，当前为 {version}，跳过恢复",
                    extra={"log_group": "maa-integration"},
                )
                return
            if not self.MAA.append_task("SwitchTheme", {"themes": [theme]}):
                logger.warning(
                    "添加恢复主题任务失败，请检查 MAA 核心及配套资源版本",
                    extra={"log_group": "maa-integration"},
                )
                return
            logger.info(
                f"已将恢复游戏主题加入 MAA 任务队列：{theme}",
                extra={"log_group": "maa-integration"},
            )
        except MowerExit:
            raise
        except Exception:
            logger.exception(
                "添加恢复主题任务失败，继续原定任务",
                extra={"log_group": "maa-integration"},
            )

    def maa_plan_solver(
        self,
        tasks="All",
        one_time=False,
        *,
        manual=False,
        long_task=None,
        mall_action=None,
        outer_idle_loop=False,
    ):
        with maa_control.execution(), ExitStack() as run_files:
            result = self._run_maa_plan(
                tasks,
                one_time,
                manual=manual,
                long_task=long_task,
                mall_action=mall_action,
                outer_idle_loop=outer_idle_loop,
                run_files=run_files,
            )
        # 正常休息已经离开 MAA 执行范围，唤醒故障仍交回设备恢复。
        if result is True and not manual and not outer_idle_loop:
            self.rest_until_next_task()
        return result

    def _run_maa_plan(
        self,
        tasks,
        one_time,
        *,
        manual,
        long_task,
        mall_action,
        outer_idle_loop,
        run_files,
    ):
        """清日常"""
        copilot_run = None
        copilot_dir = None
        copilot_token = None
        copilot_conf = None
        paradox = False
        sss_run = None
        blackflow_run = None
        large_task_started = False
        shop_started = False
        daily_all = tasks == "All" and not one_time
        try:
            from arknights_mower.solvers.manual_tasks import (
                long_task_deadline,
                manual_task_deadline,
                resume_dorm_releases,
            )

            def release_copilot_attempt():
                if copilot_token is None:
                    return
                progress = (
                    self.maa_paradox_progress if paradox else self.maa_copilot_progress
                )
                if progress.get("attempt", {}).get("token") == copilot_token:
                    self._finish_copilot_item(
                        progress, copilot_token, "released", paradox=paradox
                    )

            run_files.callback(release_copilot_attempt)
            running_long_task = False
            long_limit = datetime.now() + timedelta(hours=24)

            refresh_deferred = False

            def defer_refresh(refresh):
                nonlocal refresh_deferred
                refresh_deferred = True
                return self._defer_maa_for_refresh(refresh, manual=manual)

            def deadline():
                if manual:
                    return manual_task_deadline(self)
                if running_long_task:
                    return long_task_deadline(self, long_limit)
                return self.tasks[0].time

            def large_task_start_allowed():
                if config.stop_mower.is_set():
                    raise MowerExit
                if (refresh := self._maa_refresh_deadline()) is not None:
                    defer_refresh(refresh)
                    return False
                return (
                    not config.stop_maa.is_set()
                    and (deadline() - datetime.now()).total_seconds() > 30
                )

            if config.stop_mower.is_set():
                raise MowerExit
            if (refresh := self._maa_refresh_deadline()) is not None:
                return defer_refresh(refresh)

            record_execution = not one_time and (
                not manual or tasks == "All" or "Fight" in tasks
            )
            self.drop_send = False
            conf = config.conf
            if (
                not one_time
                and not manual
                and tasks
                and len(self.tasks) > 0
                and (deadline() - datetime.now()).total_seconds() < 300
            ):
                logger.info(
                    "距离下次基建任务不足5分钟，跳过MAA日常任务",
                    extra={"log_group": "maa-integration"},
                )
                return
            if (
                not one_time
                and not manual
                and self.last_execution["maa"] is not None
                and (
                    delta := (
                        timedelta(hours=conf.maa_gap)
                        + self.last_execution["maa"]
                        - datetime.now()
                    )
                )
                > timedelta()
            ):
                logger.info(
                    f"{format_time(delta.total_seconds())}后开始做日常任务",
                    extra={"log_group": "maa-integration"},
                )
            elif not tasks or tasks == "All" and not self.has_maa_daily_tasks():
                logger.info(
                    "没有启用的 MAA 日常任务，跳过日常",
                    extra={"log_group": "maa-integration"},
                )
            else:
                if tasks == "All":
                    tasks = ["StartUp"]
                    if getattr(
                        conf,
                        "should_run_maa_stage_plan",
                        getattr(conf, "stage_plan_enable", True)
                        and getattr(conf, "stage_plan_runner", "maa") == "maa",
                    ):
                        tasks.append("Fight")
                    if getattr(
                        conf,
                        "should_run_maa_mall_task",
                        (
                            getattr(conf, "maa_mall_enable", True)
                            and getattr(conf, "maa_mall_mode", "maa") == "maa"
                        )
                        or (
                            getattr(conf, "visit_friend_enable", False)
                            and getattr(conf, "visit_friend_mode", "maa") == "maa"
                        )
                        or getattr(conf, "maa_credit_fight", False),
                    ):
                        tasks.append("Mall")
                    tasks.append("Award")
                if "Fight" in tasks and not one_time:
                    from arknights_mower.solvers.event_rerun import run_event_rerun

                    try:
                        rerun_played = run_event_rerun(self, deadline)
                    except SceneRecoveryExhausted:
                        logger.warning("复刻SS活动的场景恢复次数已用完，结束本轮刷理智")
                        return
                    if rerun_played is not None:
                        if (
                            config.maintenance_recheck.is_set()
                            or (deadline() - datetime.now()).total_seconds() < 300
                        ):
                            return False if manual else None
                        if (refresh := self._maa_refresh_deadline()) is not None:
                            return defer_refresh(refresh)
                send_message("启动MAA", subject="准备启动 MAA")
                self.back_to_index()
                # 任务及参数请参考 docs/集成文档.md
                self.initialize_maa()
                for maa_task in tasks:
                    if mall_action:
                        self.append_maa_task(maa_task, mall_action=mall_action)
                    else:
                        self.append_maa_task(maa_task)
                self.append_maa_theme_task()
                if (refresh := self._maa_refresh_deadline()) is not None:
                    self.maa_stop()
                    return defer_refresh(refresh)
                if config.stop_mower.is_set():
                    raise MowerExit
                if config.stop_maa.is_set():
                    self.maa_stop()
                    return not manual
                self.MAA.start()
                stop_time = None
                if one_time:
                    stop_time = datetime.now() + timedelta(minutes=5)
                else:
                    reset_stage_drop()

                logger.info("MAA 启动", extra={"log_group": "maa-integration"})
                hard_stop = False
                while self.MAA.running():
                    self.report_maa_progress()
                    self.recog.update()
                    self.recog.save_screencap(None)
                    # 单次任务默认5分钟
                    if one_time and stop_time < datetime.now():
                        self.maa_stop()
                        hard_stop = True
                    # 5分钟之前就停止
                    elif (
                        not one_time
                        and (deadline() - datetime.now()).total_seconds() < 300
                    ):
                        self.maa_stop()
                        hard_stop = True
                    elif config.stop_maa.is_set() or config.stop_mower.is_set():
                        self.maa_stop()
                        hard_stop = True
                    else:
                        self.sleep(5)
                if config.stop_mower.is_set():
                    raise MowerExit
                # MAA 运行期间只保存截图，没有连续执行 Mower 场景识别。
                self.recog.reset_after_external_control()
                if hard_stop and manual:
                    return False
                if hard_stop:
                    hard_stop_msg = "MAA任务未完成，等待3分钟后按空闲设置处理"
                    logger.info(hard_stop_msg, extra={"log_group": "maa-integration"})
                    send_message(hard_stop_msg, subject="MAA 任务未完成")
                    self.sleep(180)
                    next_task = self.find_next_task()
                    remaining_time = (
                        (next_task.time - datetime.now()).total_seconds()
                        if next_task is not None
                        else 0
                    )
                    if self._get_idle_action(remaining_time) not in ("exit", "close"):
                        self.device.exit()
                        self.device.check_current_focus()
                        self.recog.update()
                        # 返回游戏主页时完成登录，空闲处理再按设置切回安卓首页。
                        self.back_to_index()
                elif record_execution:
                    if daily_all and getattr(
                        getattr(config.conf, "maa_event_shop", None), "enable", False
                    ):
                        shop_started = True
                        if self.run_maa_event_shop(deadline, manual=manual) is False:
                            return False
                    logger.info(
                        "记录MAA 本次执行时间", extra={"log_group": "maa-integration"}
                    )
                    self.last_execution["maa"] = datetime.now()
                    logger.info(
                        self.last_execution["maa"],
                        extra={"log_group": "maa-integration"},
                    )
                    if "Mall" in tasks and self._maa_daily_done("credit_fight"):
                        self.maa_stop(False)
                elif not manual:
                    send_message("MAA单次任务停止", subject="MAA 单次任务停止")
                    if (
                        self.find_next_task(datetime.now() + timedelta(minutes=15))
                        is None
                    ):
                        logger.debug(
                            "MAA单次任务结束15分钟内没有其他任务，新增单次任务防止漏单",
                            extra={"log_group": "maa-integration"},
                        )
                        self.tasks.insert(0, SchedulerTask(time=datetime.now()))
            conf = config.conf
            now = datetime.now()
            selected_long = long_task
            if not manual:
                selected_long, cutoff, _ = long_task_schedule(conf, now)
                long_limit = min(long_limit, cutoff)
                if (
                    cutoff - now < timedelta(minutes=9)
                    or selected_long == "garrison"
                    or outer_idle_loop
                    and selected_long not in MAA_LONG_TASK_TYPES
                ):
                    selected_long = None
            running_long_task = True
            if selected_long and (refresh := self._maa_refresh_deadline()) is not None:
                return defer_refresh(refresh)
            if selected_long and deadline() - datetime.now() < timedelta(seconds=30):
                selected_long = None
            paradox = selected_long == "paradox"
            from arknights_mower.utils.maa_long_task import blackflow_preserved_run

            if (
                selected_long == "rogue"
                and conf.maa_rg_theme == "BlackFlow"
                and blackflow_preserved_run(conf.rogue) is not None
            ):
                blackflow_run = self._maa_blackflow_run(conf.rogue)
                if blackflow_run.get("completed") is True:
                    selected_long = None
            if selected_long in ("copilot", "paradox"):
                from arknights_mower.utils.config_backup import backup_lock

                with backup_lock:
                    copilot_conf = getattr(config.conf, selected_long)
                    copilot_run = self._maa_copilot_run(copilot_conf, paradox=paradox)
            if selected_long == "sss":
                sss_run = self._maa_sss_run(conf.sss)
            if (
                selected_long in ("rogue", "rcl")
                or (
                    sss_run is not None
                    and not sss_run["failed"]
                    and sss_run["next"] < len(conf.sss.scripts)
                )
                or (
                    copilot_run is not None
                    and not copilot_run["failed"]
                    and copilot_run["next"] < len(copilot_conf.scripts)
                )
            ):
                logger.info(
                    "准备开始 MAA 大型任务", extra={"log_group": "maa-integration"}
                )
                send_message("启动 MAA 大型任务", subject="准备启动 MAA 大型任务")
                while True:
                    if config.stop_mower.is_set():
                        raise MowerExit
                    if config.stop_maa.is_set():
                        break
                    if (refresh := self._maa_refresh_deadline()) is not None:
                        return defer_refresh(refresh)
                    if copilot_run is not None:
                        token = uuid4().hex
                        with backup_lock:
                            conf = config.conf
                            if not manual:
                                current_long, cutoff, _ = long_task_schedule(
                                    conf, datetime.now()
                                )
                                if current_long != selected_long:
                                    break
                                long_limit = min(long_limit, cutoff)
                            copilot_conf = getattr(conf, selected_long)
                            claim = claim_copilot_item(
                                copilot_conf, copilot_run["key"], token, paradox=paradox
                            )
                        if claim is None:
                            break
                        copilot_token = token
                        copilot_run = claim
                        copilot_index = claim["next"]
                        if paradox:
                            self.maa_paradox_progress = claim
                        else:
                            self.maa_copilot_progress = claim
                    self.release_maa()
                    if not paradox:
                        self.initialize_maa()
                    if selected_long not in ("sss", "rcl"):
                        from arknights_mower.utils.device.io_budget import (
                            device_io_budget,
                        )

                        large_task_started = True
                        navigation_end = monotonic() + 60

                        def navigation_remaining():
                            if config.stop_mower.is_set():
                                raise MowerExit
                            if (
                                config.stop_maa.is_set()
                                or (deadline() - datetime.now()).total_seconds() <= 30
                            ):
                                raise InterruptedError
                            seconds = navigation_end - monotonic()
                            if seconds <= 0:
                                raise TimeoutError("MAA 大型任务启动前导航超时")
                            return min(
                                seconds,
                                (deadline() - datetime.now()).total_seconds() - 30,
                            )

                        try:
                            with device_io_budget(navigation_remaining):
                                self.recog.reset_after_external_control()
                                self.back_to_index()
                                if paradox:
                                    ready = self.to_operator_list()
                                else:
                                    self.scene_graph_navigation(Scene.TERMINAL_MAIN)
                                    navigation_remaining()
                                    if selected_long == "copilot":
                                        from arknights_mower.utils.maa_copilot import (
                                            copilot_navigation_target,
                                        )

                                        target = copilot_navigation_target(
                                            copilot_conf.scripts[copilot_index]
                                        )
                                        navigator = NavigationSolver(
                                            self.device, self.recog
                                        )
                                        ready = navigator.run(target)
                                        navigation_remaining()
                                        if ready:
                                            ready = navigator.confirm_selected_stage()
                                        if ready:
                                            navigation_remaining()
                                            navigator.back()
                                    else:
                                        ready = self.scene() == Scene.TERMINAL_MAIN
                                navigation_remaining()
                                if not ready:
                                    if paradox:
                                        raise ValueError(
                                            "未确认干员列表，未启动悖论模拟"
                                        )
                                    if selected_long == "copilot":
                                        raise ValueError(
                                            "未确认作业关卡详情，请检查导航关卡名与 Mower AI 配置"
                                        )
                                    raise ValueError(
                                        "未确认终端首页，未启动 MAA 大型任务"
                                    )
                        except InterruptedError:
                            break
                        if paradox:
                            self.initialize_maa()
                        if config.stop_mower.is_set():
                            raise MowerExit
                        if (
                            config.stop_maa.is_set()
                            or (deadline() - datetime.now()).total_seconds() <= 30
                        ):
                            break
                    else:
                        self.recog.reset_after_external_control()
                        self.back_to_index()
                    if not large_task_start_allowed():
                        break
                    large_task_interrupted = False
                    if selected_long == "rogue":
                        professional = conf.rogue.squad in _PROFESSIONAL_SQUADS
                        rogue_params = {
                            "theme": conf.maa_rg_theme,
                            "squad": conf.rogue.squad,
                            "roles": conf.rogue.roles,
                            "core_char": conf.rogue.core_char,
                            "use_support": conf.rogue.use_support,
                            "use_nonfriend_support": conf.rogue.use_nonfriend_support,
                            "mode": conf.rogue.mode,
                            "starts_count": 9999999,
                            "investments_count": 9999999,
                            "difficulty": conf.rogue.difficulty,
                            "investment_enabled": conf.rogue.investment_enabled,
                            "refresh_trader_with_dice": (
                                conf.maa_rg_theme == "Mizuki"
                                and conf.rogue.refresh_trader_with_dice
                            ),
                        }
                        if conf.rogue.investment_enabled:
                            rogue_params["investment_with_more_score"] = (
                                conf.maa_rg_theme != "BlackFlow"
                                and conf.rogue.investment_with_more_score
                                and conf.rogue.mode == 1
                            )
                            rogue_params["stop_when_investment_full"] = (
                                conf.rogue.stop_when_investment_full
                                and conf.rogue.mode == 1
                            )
                        if conf.maa_rg_theme != "Phantom" and conf.rogue.mode == 0:
                            rogue_params["stop_at_final_boss"] = (
                                conf.rogue.stop_at_final_boss
                            )
                        if conf.rogue.mode == 0:
                            rogue_params["stop_at_max_level"] = (
                                conf.rogue.stop_at_max_level
                            )
                        if (
                            conf.maa_rg_theme == "Sami"
                            and conf.rogue.mode == 5
                            and conf.rogue.expected_collapsal_paradigms
                        ):
                            rogue_params["expected_collapsal_paradigms"] = (
                                conf.rogue.expected_collapsal_paradigms
                            )
                        if conf.rogue.mode == 4:
                            rogue_params["collectible_mode_shopping"] = (
                                conf.rogue.collectible_mode_shopping
                            )
                            rogue_params["collectible_mode_squad"] = (
                                conf.rogue.collectible_mode_squad
                            )
                            # 协议值语义：直升需与战术分队类同步，只凹仅受主题/策略限制
                            rogue_params["start_with_elite_two"] = (
                                conf.rogue.start_with_elite_two
                                and professional
                                and conf.maa_rg_theme in ("Mizuki", "Sami")
                            )
                            rogue_params["only_start_with_elite_two"] = (
                                conf.rogue.only_start_with_elite_two
                                and conf.maa_rg_theme in ("Mizuki", "Sami")
                            )
                            # 勾选「只凹开局干员直升精二」时不刷奖励，撤销下发
                            elite_two_only = (
                                conf.rogue.only_start_with_elite_two
                                and conf.rogue.start_with_elite_two
                                and conf.maa_rg_theme != "Phantom"
                                and professional
                            )
                            if not elite_two_only:
                                rogue_params["collectible_mode_start_list"] = {
                                    key: conf.rogue.collectible_mode_start_list.get(
                                        key, False
                                    )
                                    for key in _COLLECTIBLE_START_KEYS
                                }
                        if conf.rogue.mode == 6:
                            rogue_params["monthly_squad_auto_iterate"] = (
                                conf.rogue.monthly_squad_auto_iterate
                            )
                            if conf.rogue.monthly_squad_auto_iterate:
                                rogue_params["monthly_squad_check_comms"] = (
                                    conf.rogue.monthly_squad_check_comms
                                )
                        if conf.rogue.mode == 7:
                            rogue_params["deep_exploration_auto_iterate"] = (
                                conf.rogue.deep_exploration_auto_iterate
                            )
                        if (
                            conf.maa_rg_theme == "Sami"
                            and conf.rogue.mode == 4
                            and conf.rogue.first_floor_foldartal
                        ):
                            rogue_params["first_floor_foldartal"] = (
                                conf.rogue.first_floor_foldartal
                            )
                        if (
                            conf.maa_rg_theme == "Sami"
                            and conf.rogue.mode == 4
                            and conf.rogue.squad == "生活至上分队"
                            and conf.rogue.start_foldartal_list
                        ):
                            rogue_params["start_foldartal_list"] = (
                                conf.rogue.start_foldartal_list
                            )
                        if (
                            conf.maa_rg_theme == "BlackFlow"
                            and conf.rogue.mode == 30001
                        ):
                            # 协议固定刷襁褓动物策略，仅目标品种可选
                            rogue_params["blackflow_strategy"] = "baby_animal"
                            rogue_params["blackflow_cultivation_target"] = (
                                conf.rogue.blackflow_cultivation_target
                            )
                        if (
                            conf.maa_rg_theme == "JieGarden"
                            and conf.rogue.mode == 20001
                        ):
                            rogue_params["find_playTime_target"] = (
                                conf.rogue.find_playtime_target
                            )
                        recruits = getattr(conf.rogue, "core_char_list", [])
                        if recruits:
                            rogue_params["core_char_list"] = [
                                item.model_dump() for item in recruits
                            ]
                        if conf.maa_rg_theme == "Sami":
                            for key in (
                                "use_foldartal",
                                "check_collapsal_paradigms",
                                "double_check_collapsal_paradigms",
                            ):
                                value = getattr(conf.rogue, key, None)
                                checking = getattr(
                                    conf.rogue, "check_collapsal_paradigms", None
                                )
                                if checking is None:
                                    checking = conf.rogue.mode == 5
                                if value is not None and (
                                    key != "double_check_collapsal_paradigms"
                                    or checking
                                ):
                                    rogue_params[key] = value
                        if (
                            conf.maa_rg_theme == "Sarkaz"
                            and conf.rogue.mode == 1
                            and conf.rogue.squad in ("点刺成锭分队", "后勤分队")
                        ):
                            seed = getattr(conf.rogue, "start_with_seed", "")
                            if seed:
                                rogue_params["start_with_seed"] = seed
                        if conf.maa_rg_theme == "BlackFlow":
                            if conf.rogue.mode == 0:
                                rogue_params["blackflow_strategy"] = "ending1"
                            if conf.rogue.mode == 30003:
                                for key, default in (
                                    ("blackflow_start_animals", []),
                                    ("blackflow_start_rewards", 0),
                                    ("blackflow_start_utopia", False),
                                    ("collectible_mode_squad", ""),
                                ):
                                    rogue_params[key] = getattr(
                                        conf.rogue, key, default
                                    )
                                if rogue_params["blackflow_start_utopia"]:
                                    rogue_params["blackflow_start_reward_priority"] = (
                                        conf.rogue.blackflow_start_reward_priority
                                    )
                                if getattr(conf.rogue, "collectible_mode_roles", ""):
                                    rogue_params["collectible_mode_roles"] = (
                                        conf.rogue.collectible_mode_roles
                                    )
                                preparation = getattr(
                                    conf.rogue, "collectible_mode_core_char_list", []
                                )
                                if preparation:
                                    rogue_params["collectible_mode_core_char_list"] = [
                                        item.model_dump() for item in preparation
                                    ]
                            flight_prefix = None
                            if conf.rogue.mode == 0 and getattr(
                                conf.rogue, "blackflow_fast_flight", False
                            ):
                                flight_prefix = ""
                                rogue_params.pop("blackflow_strategy", None)
                            elif conf.rogue.mode == 30003 and getattr(
                                conf.rogue, "blackflow_start_run_fast_flight", False
                            ):
                                flight_prefix = "collectible_mode_"
                            if flight_prefix is not None:
                                rogue_params[flight_prefix + "squad"] = "特勤分队"
                                rogue_params[flight_prefix + "roles"] = "稳扎稳打"
                                rogue_params[flight_prefix + "core_char_list"] = [
                                    {"name": "机械师", "use_support": False}
                                ]
                                if not flight_prefix:
                                    rogue_params["core_char"] = "机械师"
                                    rogue_params["use_support"] = False
                        if not large_task_start_allowed():
                            break
                        task_id = self.MAA.append_task("Roguelike", rogue_params)
                        if (
                            blackflow_run is not None
                            and type(task_id) is int
                            and task_id > 0
                        ):
                            self.maa_blackflow_task = (task_id, blackflow_run)
                    elif selected_long in ("copilot", "paradox"):
                        from arknights_mower.utils.maa_copilot import (
                            build_copilot_params,
                            build_paradox_params,
                        )

                        if paradox:
                            params = build_paradox_params(
                                copilot_conf.scripts[copilot_index], copilot_index
                            )
                        else:
                            if copilot_dir is None:
                                copilot_dir = pathlib.Path(
                                    run_files.enter_context(
                                        TemporaryDirectory(
                                            dir=temporary_root(), prefix="copilot-"
                                        )
                                    )
                                )
                            params = build_copilot_params(
                                copilot_conf, copilot_dir, index=copilot_index
                            )
                            params["copilot_list"][0]["nav_name_override"] = target
                        if not large_task_start_allowed():
                            break
                        task_id = self.MAA.append_task(
                            "ParadoxCopilot" if paradox else "Copilot", params
                        )
                        if not task_id:
                            raise ValueError("MAA 未接受作业，请检查核心版本和作业文件")
                        setattr(
                            self,
                            "maa_paradox_task" if paradox else "maa_copilot_task",
                            (task_id, copilot_run["key"], copilot_index, copilot_token),
                        )
                    elif selected_long == "sss":
                        from arknights_mower.utils.maa_sss import build_sss_params

                        sss_index = sss_run["next"]
                        completed_before = sss_run["completed"]
                        item = conf.sss.scripts[sss_index]
                        params = build_sss_params(item)
                        if self.to_sss(item.type, item.ec):
                            raise ValueError("保全派驻导航失败")
                        if not large_task_start_allowed():
                            break
                        task_id = self.MAA.append_task("SSSCopilot", params)
                        self.maa_sss_task = {
                            "id": task_id,
                            "position": (sss_run["key"], sss_index, completed_before),
                            "times": item.times,
                            "passed": False,
                            "settled": False,
                        }
                    elif selected_long == "rcl":
                        self.to_reclamation(conf.maa_rcl_theme, conf.rcl.mode)
                        rcl_params = {
                            "theme": conf.maa_rcl_theme,
                            "mode": conf.rcl.mode,
                        }
                        if conf.maa_rcl_theme == "Tales":
                            if conf.rcl.mode == 0:
                                rcl_params["clear_store"] = getattr(
                                    conf.rcl, "clear_store", False
                                )
                            elif conf.rcl.mode == 1:
                                for key in (
                                    "tools_to_craft",
                                    "increment_mode",
                                    "num_craft_batches",
                                ):
                                    rcl_params[key] = getattr(conf.rcl, key)
                        if not large_task_start_allowed():
                            break
                        self.MAA.append_task("Reclamation", rcl_params)
                    if not large_task_start_allowed():
                        self.maa_stop()
                        break
                    logger.info("启动", extra={"log_group": "maa-integration"})
                    large_task_started = True
                    self.MAA.start()
                    while self.MAA.running():
                        csleep(5)
                        if config.stop_mower.is_set():
                            raise MowerExit
                        self.report_maa_progress()
                        self.recog.update()
                        self.recog.save_screencap(None)
                        if config.stop_mower.is_set():
                            raise MowerExit
                        if (
                            deadline() - datetime.now() < timedelta(seconds=30)
                            or config.stop_maa.is_set()
                        ):
                            self.maa_stop()
                            large_task_interrupted = True
                            break
                    if config.stop_mower.is_set():
                        raise MowerExit
                    self.recog.reset_after_external_control()
                    more_copilot = (
                        copilot_token is not None
                        and copilot_token
                        == getattr(self, "_completed_copilot_attempt", None)
                    )
                    more_sss = (
                        sss_run is not None
                        and (sss_run["next"], sss_run["completed"])
                        != (sss_index, completed_before)
                        and not sss_run["failed"]
                        and sss_run["next"] < len(conf.sss.scripts)
                    )
                    if (
                        (more_copilot or more_sss)
                        and not config.stop_maa.is_set()
                        and not config.stop_mower.is_set()
                        and not large_task_interrupted
                        and deadline() - datetime.now() > timedelta(seconds=30)
                    ):
                        continue
                    break

                if refresh_deferred:
                    return False

            elif not outer_idle_loop:
                if selected_long == "ra":
                    self.back_to_index()
                    ra_solver = ReclamationAlgorithm(self.device, self.recog)
                    try:
                        ra_solver.run(deadline() - datetime.now())
                    finally:
                        resume_dorm_releases(self)
                elif selected_long == "sf":
                    self.back_to_index()
                    sf_solver = SecretFront(self.device, self.recog)
                    try:
                        sf_solver.run(deadline() - datetime.now())
                    finally:
                        resume_dorm_releases(self)

            if not manual and (refresh := self._maa_refresh_deadline()) is not None:
                defer_refresh(refresh)
            self.release_maa()
        except MowerExit:
            maa_control.stop_for_mower_exit(self, large_task_started, shop_started)
            raise
        except (DeviceRecoveryError, SharedADBError):
            try:
                if getattr(self, "MAA", None) is not None:
                    self.maa_stop()
                    logger.info("停止MAA", extra={"log_group": "maa-integration"})
            finally:
                self.release_maa()
            raise
        except Exception as e:
            if sss_run is not None:
                sss_run["failed"] = True
                try:
                    save_maa_sss_progress(sss_run)
                except Exception:
                    logger.exception(
                        "保存 MAA 保全派驻进度失败",
                        extra={"log_group": "maa-integration"},
                    )
            if copilot_token is not None:
                try:
                    self._finish_copilot_item(
                        copilot_run, copilot_token, "failed", paradox=paradox
                    )
                except Exception:
                    logger.exception(
                        "保存 MAA 自动战斗作业进度失败",
                        extra={"log_group": "maa-integration"},
                    )
            save_exception(e)
            logger.exception(e, extra={"log_group": "maa-integration"})
            if getattr(self, "MAA", None) is not None:
                try:
                    self.MAA.stop()
                except (MowerExit, DeviceRecoveryError, SharedADBError):
                    raise
                except Exception:
                    logger.exception(
                        "MAA 异常后的任务清理失败，保留原始调用错误",
                        extra={"log_group": "maa-integration"},
                    )
            self.release_maa()
            battle_inventory_active.clear()
            send_message(str(e), "MAA 调用出错", level="ERROR")
            if manual:
                raise
            if large_task_started:
                resume_dorm_releases(self)
                large_task_started = False
            running_long_task = False
            self.recog.last_scene = None
        else:
            battle_inventory_active.clear()
            if large_task_started:
                resume_dorm_releases(self)
                large_task_started = False
        finally:
            if large_task_started:
                resume_dorm_releases(self)
            self.release_maa()
            battle_inventory_active.clear()
        return True

    def skland_plan_solver(self):
        today = get_server_time().date()
        solver = None
        try:
            solver = SKLand()
            completed = solver.start()
        except MowerExit:
            raise
        except Exception as e:
            secrets = getattr(solver, "_log_secrets", ()) if solver else ()
            message = (
                f"森空岛签到失败（{type(e).__name__}）："
                f"{redact_signing_text(e, *secrets)}"
            )
            save_log(message, level="ERROR")
            logger.error(
                message,
                extra={"log_group": "local-operation", "archive_screenshots": False},
            )
            send_message(message, subject="森空岛签到失败", level="ERROR")
            completed = False
        if completed is None:
            return False
        self.daily_skland_attempt = today
        if completed:
            self.daily_skland = today
        save_current_state()
        return completed

    def recruit_plan_solver(self):
        if self.last_execution[
            "recruit"
        ] is None or datetime.now() > self.last_execution["recruit"] + timedelta(
            hours=config.conf.recruit_gap
        ):
            logger.info("开始定时公开招募", extra={"log_group": "recruitment"})
            RecruitSolver(self.device, self.recog).run()

            self.last_execution["recruit"] = datetime.now()
            logger.info(
                f"下一次公开招募执行时间在{config.conf.recruit_gap}小时之后",
                extra={"log_group": "recruitment"},
            )

    def apply_maa_stage_inventory_rules(
        self, stages, *, fallback_order=None
    ) -> StagePlan:
        conf = config.conf
        original = list(stages)
        if not conf.maa_stage_inventory_enable:
            return StagePlan(original)

        from arknights_mower.utils.maa_stage_inventory import (
            default_materials_for_stage,
            load_inventory_snapshot,
            reached_stage_limit_materials,
            select_stages_by_inventory,
        )

        if not conf.maa_stage_limit_rules and not conf.maa_stage_ratio_rules:
            return StagePlan(select_stages_by_inventory(original)["stages"])

        inventory, updated_at = load_inventory_snapshot()
        selection = select_stages_by_inventory(
            original,
            limit_rules=conf.maa_stage_limit_rules,
            ratio_rules=conf.maa_stage_ratio_rules,
            inventory=inventory,
            fallback_order=fallback_order,
        )
        if selection["limit_fallback"]:
            logger.info(
                "所有关卡均已达到库存上限，本轮按原计划顺序刷取",
                extra={"log_group": "weekly-plan-editor"},
            )
        for stage in selection["limit_skipped"]:
            materials = reached_stage_limit_materials(
                stage, conf.maa_stage_limit_rules, inventory
            )
            stage_metadata = next(
                (item for item in stage_data_full if item.get("id") == stage), None
            )
            drops = [
                item["name"]
                for item in default_materials_for_stage(stage, stage_metadata)
                if item["name"] != item["id"]
            ]
            logger.info(
                "%s库存已达到设定上限，本轮跳过%s",
                "、".join(materials) or "对应材料",
                stage,
                extra={
                    "log_group": "weekly-plan-editor",
                    "log_event": {
                        "type": "stage-inventory-limit",
                        "stage": {"code": stage, "drops": drops},
                    },
                },
            )
        for decision in selection["ratio_decisions"]:
            logger.debug(
                "库存比例选关 | rule=%s | selected=%s | candidates=%s",
                decision["name"],
                decision["selected"],
                decision["candidates"],
                extra={"log_group": "weekly-plan-editor"},
            )
            ratios = [item["ratio"] for item in decision["candidates"]]
            ratio_text = ":".join(
                str(int(value)) if value.is_integer() else str(value)
                for value in ratios
            )
            rule = (
                f"比例规则「{decision['name']}」"
                if decision["name"].strip()
                else "比例规则"
            )
            comparison = (
                f"相同（{ratio_text}）"
                if all(value == ratios[0] for value in ratios)
                else f"为 {ratio_text}"
            )
            stage = decision["selected"]
            stage_metadata = next(
                (item for item in stage_data_full if item.get("id") == stage), None
            )
            drops = [
                item["name"]
                for item in default_materials_for_stage(stage, stage_metadata)
                if item["name"] != item["id"]
            ]
            logger.info(
                f"{rule}的刷取比例{comparison}，优先刷取库存相对不足的材料，本轮选择 {stage}",
                extra={
                    "log_group": "weekly-plan-editor",
                    "log_event": {
                        "type": "stage-inventory-ratio",
                        "stage": {"code": stage, "drops": drops},
                    },
                },
            )
        logger.debug(
            "库存选关完成 | snapshot=%s | original=%s | selected=%s",
            updated_at,
            original,
            selection["stages"],
            extra={"log_group": "weekly-plan-editor"},
        )
        self._log_stage_inventory_plan(selection["stages"])
        return StagePlan(
            selection["stages"], limit_fallback=selection["limit_fallback"]
        )

    @staticmethod
    def _log_stage_inventory_plan(stages):
        """按实际结果显示刷取顺序，特殊关卡只转换名称，不虚构固定掉落。"""
        from arknights_mower.utils.maa_stage_inventory import (
            default_materials_for_stage,
        )

        aliases = {"Annihilation": "当期剿灭", "": "上次作战"}
        entries = []
        for stage in stages:
            stage_metadata = next(
                (item for item in stage_data_full if item.get("id") == stage), None
            )
            drops = (
                []
                if stage in aliases
                else [
                    item["name"]
                    for item in default_materials_for_stage(stage, stage_metadata)
                    if item["name"] != item["id"]
                ]
            )
            entries.append(
                {"code": stage, "label": aliases.get(stage, stage), "drops": drops}
            )
        message = (
            "接下来计划依次刷取" + " → ".join(item["label"] for item in entries)
            if entries
            else "当前没有待刷关卡"
        )
        logger.info(
            message,
            extra={
                "log_group": "weekly-plan-editor",
                "log_event": {"type": "stage-inventory-plan", "stages": entries},
            },
        )

    def mower_stage_plan(
        self,
        excluded_stages=(),
        attempted_growth=(),
        *,
        initial_plan: StagePlan | None = None,
        skipped_annihilation=False,
    ) -> StagePlan:
        from arknights_mower.utils.config_backup import backup_lock
        from arknights_mower.utils.growth_farming import active_chip_farming_target

        with backup_lock:
            settings = self.maybe_switch_expired_activity_plan()
            weekday = get_server_weekday()
            plan = config.conf.maa_weekly_plan[weekday]
        growth = None
        if settings and type(settings.filter_by_availability) is bool:
            growth = active_chip_farming_target(
                plan.weekday, settings.filter_by_availability
            )
        if growth and growth.rules:
            stages = [
                stage
                for stage in growth.rules
                if (growth.char_id, stage) not in attempted_growth
            ]
            if stages:
                if (
                    "Annihilation" in plan.stage
                    and "Annihilation" not in excluded_stages
                ):
                    stages.insert(0, "Annihilation")
                return StagePlan(stages, growth=growth)
        excluded = set(excluded_stages) | {stage for _, stage in attempted_growth}
        stages = [
            stage.strip()
            for stage in plan.stage
            if isinstance(stage, str)
            and stage.strip()
            and stage.strip() not in excluded
        ]
        source = (settings.key if settings else None, weekday)
        fallback_order = None if initial_plan is None and not excluded else ()
        if initial_plan is not None and initial_plan.fallback_source == source:
            if not stages:
                return StagePlan([])
            if initial_plan.limit_fallback:
                remaining = [stage for stage in initial_plan.stages if stage in stages]
                if remaining:
                    return replace(initial_plan, stages=remaining)
            elif skipped_annihilation:
                fallback_order = initial_plan.after_annihilation
        selection = self.apply_maa_stage_inventory_rules(
            stages, fallback_order=fallback_order
        )
        if selection.limit_fallback:
            return replace(selection, fallback_source=source)
        if initial_plan is None and selection.stages == ["Annihilation"]:
            return replace(
                selection,
                fallback_source=source,
                after_annihilation=tuple(
                    stage for stage in stages if stage != "Annihilation"
                ),
            )
        return selection

    def mower_stage_ap_cost(self, stage_id: str) -> int | None:
        stage_meta = next(
            (item for item in stage_data_full if item.get("id") == stage_id),
            None,
        )
        if stage_meta is None:
            return self._ap_fallback_or_none()
        ap_cost = stage_meta.get("apCost")
        if not isinstance(ap_cost, int) or ap_cost <= 0:
            return self._ap_fallback_or_none()
        return ap_cost

    def _ap_fallback_or_none(self) -> int | None:
        from arknights_mower.utils.config import conf

        fallback = conf.ap_fallback
        if isinstance(fallback, int) and fallback > 0:
            return fallback
        return None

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
            if next_task_time - datetime.now() < timedelta(minutes=5):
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

    def mail_plan_solver(self):
        if config.conf.check_mail_enable:
            MailSolver(self.device, self.recog).run()
        return True

    def event_sign_in_plan_solver(self):
        if not config.conf.event_sign_in_enable:
            if self.daily_event_sign_in_attempt is not None:
                self.daily_event_sign_in_attempt = None
                save_current_state()
            return False
        today = get_server_time().date()
        if self.daily_event_sign_in >= today:
            return False

        from arknights_mower.solvers.event_sign_in import EventSignInSolver

        completed = EventSignInSolver(self.device, self.recog).run()
        self.daily_event_sign_in_attempt = today
        if completed:
            self.daily_event_sign_in = today
        save_current_state()
        return completed

    def report_plan_solver(self):
        if config.conf.report_enable:
            return ReportSolver(self.device, self.recog).run()

    def visit_friend_plan_solver(self):
        if config.conf.visit_friend_enable and config.conf.visit_friend_mode == "mower":
            if self._clue_credit_enabled():
                if config.stop_mower.is_set():
                    raise MowerExit
                solver = CreditSolver(self.device, self.recog)
                visit_day = get_server_time().date()
                try:
                    return solver.run()
                finally:
                    # 只记录实际执行过的游戏日；保留原返回值、异常及重试行为。
                    self.daily_visit_friend_attempt = visit_day
                    try:
                        save_current_state()
                    except Exception:
                        logger.exception(
                            "保存访友尝试日期失败",
                            extra={"log_group": "local-operation"},
                        )
            return CreditSolver(self.device, self.recog).run()

    def sign_in_plan_solver(self):
        if not config.conf.sign_in.enable:
            return
        try:
            import sign_in

            sign_in_solver = sign_in.SignInSolver(self.device, self.recog)
            return sign_in_solver.run()
        except MowerExit:
            raise
        except Exception as e:
            save_exception(e)
            logger.exception(e, extra={"log_group": "local-operation"})
            return True

    @observed_activity("depot", "mower", stopped_exceptions=(MowerExit,))
    def 仓库扫描(self):
        from arknights_mower.utils.depot import restore_cached_inventory

        parent = {"type": "depot-scan", "id": uuid4().hex}

        def log_status(status, *, phase="updated"):
            summary = f"仓库扫描 · {status}"
            logger.info(
                summary,
                extra={
                    "log_group": "depot-recognition",
                    "log_event": {
                        **parent,
                        "phase": phase,
                        "anchor": phase == "started",
                        "summary": summary,
                    },
                    "log_parent": None,
                },
            )

        def keep_cached_inventory():
            observe_activity(self, "depot", "mower", "incomplete", reason="cloud_sync")
            logger.warning(
                "森空岛同步未成功，跳过本次仓库扫描",
                extra={"log_group": "depot-recognition"},
            )
            restore_cached_inventory()
            log_status("森空岛库存同步失败", phase="failed")
            return False

        log_status("正在同步森空岛库存", phase="started")
        try:
            with log_parent_context(parent):
                try:
                    synchronized = cultivateDepotSolver().start(force_inventory=True)
                except (MowerExit, DeviceRecoveryError, SharedADBError):
                    raise
                except Exception as error:
                    logger.debug("森空岛库存同步异常（%s）", type(error).__name__)
                    synchronized = False
                if not synchronized:
                    return keep_cached_inventory()
                log_status("正在进入游戏内仓库")
                scanner = DepotSolver(self.device, self.recog)
                if not scanner.run(report_progress=log_status):
                    observe_activity(
                        self, "depot", "mower", "incomplete", reason="scan_unconfirmed"
                    )
                    log_status("扫描结果未确认", phase="failed")
                    return False
                item_count = len(scanner.结果字典)
        except MowerExit:
            log_status("已停止扫描", phase="stopped")
            raise
        except (DeviceRecoveryError, SharedADBError):
            log_status("设备异常，扫描中断", phase="failed")
            raise
        except Exception as e:
            observe_activity(self, "depot", "mower", "error", reason="exception")
            save_exception(e)
            logger.exception(
                "仓库扫描失败：%s",
                e,
                extra={"log_group": "depot-recognition", "log_parent": parent},
            )
            log_status("扫描未完成", phase="failed")
            return False
        log_status(
            f"已更新库存，识别 {item_count} 种物品"
            if item_count
            else "已更新库存，无需额外数量扫描",
            phase="completed",
        )
        self._auto_schedule_mastery_after_scan()
        observe_activity(self, "depot", "mower", "completed")
        return True

    def _auto_schedule_mastery_after_scan(self):
        try:
            from arknights_mower.utils.mastery_db import retry_failed_plans

            retried = retry_failed_plans()
            if retried > 0:
                logger.info(
                    f"仓库扫描: 已重置 {retried} 个失败的专精计划为待执行",
                    extra={"log_group": "growth-planning"},
                )

            from arknights_mower.utils.mastery_recommendation import (
                auto_schedule_mastery_tasks,
            )

            res = auto_schedule_mastery_tasks()
            logger.debug(
                "仓库扫描: 专精调度完毕, "
                f"scheduled={len(res.get('scheduled', []))}, "
                f"skipped={len(res.get('skipped', []))}",
                extra={"log_group": "growth-planning"},
            )

            # 扫描确认材料后，复用单个开始任务的派发入口。
            if config.conf.mastery_enabled:
                self._dispatch_scan_start_tasks(res.get("scheduled", []))

            from arknights_mower.utils.workshop_automation import update_workshop_config

            update_workshop_config()
        except Exception as e:
            logger.exception(
                f"自动安排专精/合成配置失败: {e}",
                extra={"log_group": "growth-planning", "archive_screenshots": False},
            )

    def _dispatch_scan_start_tasks(self, scheduled):
        """训练室没有训练或专精任务时，仅派发首个材料就绪的待执行计划。

        候选由 auto_schedule_mastery_tasks 核算，计划按 priority、id 选择。
        已有安排中、训练中、待收取的计划或已观测的占用均阻止新开始任务；
        跳过已观测保护不允许的干员，重复触发保留已排任务及时间。
        材料等待计划仍优先于其他待执行计划。
        """
        if not scheduled or not config.conf.mastery_enabled:
            return
        from arknights_mower.solvers.mastery_reader import (
            _notify_protected,
            _protected_trainee_matches,
            _schedule_scan_start,
        )
        from arknights_mower.utils.mastery_db import (
            get_all_plans,
            get_material_waiting_plan,
        )

        plans = get_all_plans()  # 非终态，按 priority, id 排序
        if any(
            plan["status"] in ("arranging", "training", "waiting_collect")
            for plan in plans
        ):
            return
        room = getattr(self, "train_room_state", None)
        if getattr(room, "state", None) in (
            "training",
            "waiting_collect",
        ) and not getattr(room, "collected", False):
            return
        current = getattr(self, "task", None)
        waiting_starts = {
            str(task.mastery_mood_wait["plan_id"])
            for task in getattr(self, "tasks", [])
            if task.type == TaskTypes.SKILL_UPGRADE
            and getattr(task, "execution_failure", None)
            and getattr(task, "mastery_mood_wait", None)
        }
        waiting_starts.update(
            str(task.plan_key)
            for task in getattr(self, "tasks", [])
            if task.type == TaskTypes.SKILL_UPGRADE
            and getattr(task, "execution_failure", None)
            and getattr(task, "mastery_trainee_wait", None)
        )
        if any(
            task is not current
            and task.type in (TaskTypes.SKILL_UPGRADE, TaskTypes.SWAP_SUPPORT)
            and not (
                task.type == TaskTypes.SKILL_UPGRADE
                and getattr(task, "execution_failure", None)
                and (
                    getattr(task, "mastery_mood_wait", None)
                    or getattr(task, "mastery_trainee_wait", None)
                )
            )
            for task in getattr(self, "tasks", [])
        ):
            return

        confirmed = {
            (entry.get("char_id"), entry.get("skill_index")): entry
            for entry in scheduled
        }
        waiting = get_material_waiting_plan(plans)
        if waiting is not None:
            plans = [waiting]
        protection_notified = False
        for plan in plans:
            if plan["status"] != "idle" or str(plan["id"]) in waiting_starts:
                continue
            key = (plan["char_id"], plan["skill_index"])
            entry = confirmed.get(key)
            if entry is None:
                continue
            if getattr(
                room, "protected", False
            ) is True and not _protected_trainee_matches(plan, room):
                if not protection_notified:
                    _notify_protected(self, room)
                    protection_notified = True
                continue
            step_level = entry.get("current_level", 0) + 1
            _schedule_scan_start(self, plan, step_level=step_level)
            logger.info(
                "已为 1 个材料足够的空闲专精计划安排开始训练",
                extra={"log_group": "growth-planning"},
            )
            return

    def _sync_idle_device(self):
        """接收空闲生命周期操作后设备控制持有的设备对象。"""
        if control := getattr(self.device, "session_control", None):
            device = control.start().unwrap()
            self.device = device
            self.recog.device = device

    def _stop_after_round(self, body=""):
        if not round_stop.finish_if_requested():
            return
        message = "本轮任务结束，已按要求停止"
        logger.info(message)
        try:
            if body:
                stopped_body = (
                    f"<p>以下是停止前尚未执行的任务，重新启动前不会自动执行。</p>{body}"
                )
                send_message(stopped_body, message, body_is_html=True)
            else:
                send_message(message, message)
        except Exception:
            logger.exception("发送本轮结束停止通知失败")
        raise MowerExit

    def _idle_sleep(
        self,
        remaining_time,
        allow_wakeup=True,
        *,
        round_end=False,
        cancelled=None,
        next_task_time=None,
    ):
        """等待任务并统一维护 `sleeping` 与连续场景观测边界。

        普通等待响应调度器唤醒；维护等待响应停止或当前暂停的明确取消。
        长时间等待开始前释放缓存画面和本地 OCR 模型。
        成功恢复时清理标准画面帧、场景和计时；设备恢复失败时保留待完成的识别复位。
        主循环成功恢复设备后完成复位；取消与错误始终复位 `sleeping`。
        """
        restoration_failures = (
            self._run_order_restoration_failures()
            if allow_wakeup and remaining_time > 0
            else None
        )
        emergency_checkpoint = (
            self._emergency_continuation_checkpoint()
            if allow_wakeup and remaining_time > 0
            else None
        )
        release_idle_memory = remaining_time > _LONG_IDLE_SECONDS
        self.sleeping = True
        try:
            end_time = datetime.now() + timedelta(seconds=remaining_time)
            while True:
                if datetime.now() >= end_time:
                    if next_task_time is None or automatic_long_tasks_enabled(
                        config.conf
                    ):
                        break
                    # 原大型任务时段已停用，继续等到队列中的任务到期。
                    end_time = next_task_time
                    next_task_time = None
                    continue
                if config.software_update_shutdown_requested():
                    config.stop_mower.set()
                    raise MowerExit
                if cancelled is not None and cancelled():
                    break
                if round_end:
                    self._stop_after_round()
                refresh_resource_at_boundary()
                if allow_wakeup and config.wake_scheduler.is_set():
                    config.wake_scheduler.clear()
                    break
                if release_idle_memory and not config.stop_mower.is_set():
                    self.recog.release_frame()
                    rapidocr.release_idle_local_model()
                    release_idle_memory = False
                csleep(min(1, (end_time - datetime.now()).total_seconds()))
            if config.software_update_shutdown_requested():
                config.stop_mower.set()
            if config.stop_mower.is_set():
                raise MowerExit
            if round_end:
                self._stop_after_round()
            self._idle_observation_pending = True
            if restoration_failures is not None:
                self._idle_run_order_restoration_failures = restoration_failures
            if emergency_checkpoint is not None:
                self._idle_emergency_checkpoint = emergency_checkpoint
            refresh_resource_at_boundary()
            if allow_wakeup and config.maintenance_recheck.is_set():
                # 先交回主循环检查维护，保留关闭标记和待恢复的观察责任。
                config.wake_scheduler.clear()
                return
            if (
                config.conf.close_simulator_when_idle
                and self._simulator_closed_for_idle
            ):
                logger.info("休眠结束，启动自动关闭的模拟器")
                if not restart_simulator(stop=False, start=True):
                    raise ConnectionError("休眠结束后模拟器启动失败")
                # 启动成功即结束本轮的主动启动，后续连接故障交由正常重连恢复。
                self._simulator_closed_for_idle = False
                self._sync_idle_device()
                self.device.reconnect()
            BaseSchedulerSolver._complete_idle_observation(self)
        except MowerExit:
            self.__dict__.pop("_idle_run_order_restoration_failures", None)
            self.__dict__.pop("_idle_emergency_checkpoint", None)
            raise
        finally:
            self.sleeping = False

    def _complete_idle_observation(self):
        """画面成功复位后，完成原有正常等待的补充观察责任。"""
        self.recog.reset_after_external_control()
        failures = self.__dict__.pop("_idle_run_order_restoration_failures", None)
        if failures is not None:
            self._request_run_order_restoration_observations(failures)
        checkpoint = self.__dict__.pop("_idle_emergency_checkpoint", None)
        if checkpoint is not None:
            self._request_emergency_continuation_observation(checkpoint)
        self._idle_observation_pending = False

    def _refresh_workshop_inventory(self):
        """Reconcile committed drops after external control and before idle sleep."""
        from arknights_mower.utils.workshop_automation import (
            refresh_workshop_after_inventory_change,
        )

        if (
            not workshop_inventory_changed.is_set()
            or battle_inventory_active.is_set()
            or config.stop_mower.is_set()
            or getattr(self, "MAA", None) is not None
            or getattr(self, "op_data", None) is None
            or any(
                getattr(task, "emergency_staffing", False)
                for task in task_view(self.tasks, TaskScope.DISPATCH, self.op_data)
            )
            or any(task.type == TaskTypes.WORKSHOP and task.plan for task in self.tasks)
        ):
            return
        if not refresh_workshop_after_inventory_change():
            return
        if not self.find_next_task(datetime.now() + timedelta(minutes=5)):
            self._read_missing_calculated_moods()
            self._read_missing_workshop_moods()
            try_workshop_tasks(self.op_data, self.tasks)
            self._schedule_tasks()

    def rest_until_next_task(self, *, window_observed_at=None):
        """完成本轮任务后，休息到下个可派发任务或大型任务时段开始。

        发休息通知、累计任务计数、并真正睡到下个任务。
        maa_plan_solver / mower_plan_solver / __main__ 主循环此前各自复制了
        一份几乎相同的实现，其中两份漏掉了 `sleeping`，正是 /status 卡在
        working 的根因。现在全部收口到这里，只有 `_idle_sleep` 一个状态写入点。
        """
        if config.maintenance_recheck.is_set():
            first = self.find_next_task()
            if first is None or first.time > datetime.now():
                self._stop_after_round()
            return
        opening_before_cleanup = None
        if config.conf.maa_rg_enable:
            _, opening_before_cleanup = long_task_window(
                config.conf, window_observed_at or datetime.now()
            )
        from arknights_mower.solvers.mastery_reader import (
            discard_completed_mastery_tasks,
        )

        discard_completed_mastery_tasks(self)
        from arknights_mower.solvers.growth import run_growth

        run_growth(self)
        self._refresh_workshop_inventory()
        self._refresh_observed_recovery_tasks()
        if any(getattr(task, "execution_failure", None) for task in self.tasks):
            # 本轮末尾可能已有新观测，或刚完成最后一单；休眠前恢复派发责任。
            self._resume_failed_tasks()
            self._queue_missing_run_order_reads()
            self._schedule_tasks()
        self._schedule_maintenance_backup_check()
        # 保留任务的原时间不代表当前可执行；休眠预算沿用关键任务避让顺序。
        self._protect_priority_tasks()
        first = self.find_next_task()
        now = datetime.now()
        if first is None or (
            opening_before_cleanup is not None
            and automatic_long_tasks_enabled(config.conf)
            and opening_before_cleanup <= now
        ):
            self._stop_after_round()
            return
        wake_at = first.time
        if config.conf.maa_rg_enable:
            _, opening = long_task_window(config.conf, now)
            if opening is not None:
                wake_at = min(wake_at, opening)
        remaining_time = (wake_at - now).total_seconds()
        if remaining_time <= 0:
            return
        for pending in self.tasks:
            if failure := getattr(pending, "execution_failure", None):
                if failure.get("dependency", False):
                    continue
                logger.warning(
                    "未完成任务暂停派发：原时间=%s，任务=%s，原因=%s",
                    pending.time,
                    pending.display_name,
                    failure["reason"],
                )
        self.handle_idle_action(remaining_time)
        timezone_offset = config.conf.timezone_offset
        self.task_count += 1
        logger.info(f"第{self.task_count}次任务结束")
        body = task_template.render(
            tasks=[obj.format(timezone_offset) for obj in self.tasks],
            base_scheduler=self,
        )
        self._stop_after_round(body)
        window_opens_first = wake_at < first.time
        presentation = (
            {}
            if window_opens_first
            else build_task_presentation(first, getattr(self, "op_data", None))
        )
        forecast_now = datetime.now()
        display_remaining = max(0, (wake_at - forecast_now).total_seconds())
        next_time = wake_at.strftime(
            "%m-%d %H:%M:%S" if wake_at.date() != forecast_now.date() else "%H:%M:%S"
        )
        header = f"休息 {format_wait_duration(display_remaining)}，至 {next_time}"
        agents = []
        if window_opens_first:
            header += "，随后进入大型任务执行时段"
        elif presentation["title"]:
            header += f"，随后执行「{presentation['title']}」"
        if (
            not window_opens_first
            and first.type == TaskTypes.EXHAUST_OFF
            and not presentation["rooms"]
            and isinstance(first.meta_data, str)
            and first.meta_data
        ):
            agents = first.meta_data.split(",")
            header += "，目标干员：" + "、".join(
                f"[[operator:{name}]]" for name in agents
            )
        logger.info(
            header
            if window_opens_first
            else format_task_log_message(presentation, header),
            extra={
                "log_agents": agents,
                "log_task": {
                    **presentation,
                    "header": header,
                    "wait_seconds": display_remaining,
                },
            },
        )
        send_message(
            body,
            f"休息 {format_time(display_remaining)}，到{(wake_at + timedelta(hours=timezone_offset)).strftime('%H:%M:%S')}开始工作",
            body_is_html=True,
        )
        remaining_time = max(0, (wake_at - datetime.now()).total_seconds())
        if window_opens_first:
            self._idle_sleep(remaining_time, round_end=True, next_task_time=first.time)
        else:
            self._idle_sleep(remaining_time, round_end=True)
        if config.maintenance_recheck.is_set():
            return
        self.check_current_focus()

    def _get_idle_action(self, remaining_time=0):
        shared = (
            getattr(getattr(config.conf, "device", None), "mumu_app_index", None)
            is not None
        )
        if (
            not shared
            and config.conf.close_simulator_when_idle
            and remaining_time > _LONG_IDLE_SECONDS
        ):
            return "close"
        if config.conf.exit_game_when_idle and remaining_time > _LONG_IDLE_SECONDS:
            return "exit"
        if not shared and config.conf.return_home_when_idle:
            return "home"
        return "idle"

    def handle_idle_action(self, remaining_time=0):
        if getattr(self, "_simulator_closed_for_idle", False):
            return
        action = self._get_idle_action(remaining_time)
        if action == "close":
            if restart_simulator(start=False):
                self._simulator_closed_for_idle = True
            else:
                self._sync_idle_device()
                logger.warning(
                    "空闲关闭模拟器失败，继续等待；请检查所选实例和管理程序。"
                )
        elif action == "exit":
            self.device.exit()
        elif action == "home":
            self.device.return_home()
