import copy
from datetime import datetime, timedelta
from typing import Literal
from uuid import uuid4

from arknights_mower.solvers.base_mixin import AgentSelectionNotReady
from arknights_mower.solvers.base_scheduler.arrangement import (
    MoodArrangementChanged,
    ProductSwitchDeferred,
    RoomArrangementDeferred,
    RunOrderMissed,
    _requires_direct_retry,
)
from arknights_mower.solvers.base_scheduler.operator_selection import (
    TraineeCardUnavailable,
    _ArrangementFrame,
)
from arknights_mower.solvers.base_scheduler.order_planning import (
    ORDER_SELECTION_BUTTON_LOST,
    ORDER_SELECTION_NETWORK_LOOP,
    ORDER_SELECTION_NETWORK_TIMEOUT,
    ORDER_SELECTION_UNKNOWN,
    SELECTION_ENTRY_FAILURE,
)
from arknights_mower.solvers.base_scheduler.room_observation import RoomObservationMixin
from arknights_mower.solvers.base_scheduler.staffing_confirmation import (
    RunOrderConfirmationUnresolved,
)
from arknights_mower.solvers.base_scheduler.task_recovery import (
    TrainingSubmissionUnconfirmed,
)
from arknights_mower.solvers.record import save_exception
from arknights_mower.solvers.staffing_overview import (
    OverviewEntryUnavailable,
    OverviewFallbackDeferred,
    active_overview,
    enter_staffing_room,
)
from arknights_mower.utils import config
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.device.adb_client.server import SharedADBError
from arknights_mower.utils.device.recovery import DeviceRecoveryError
from arknights_mower.utils.dorm_recovery import (
    DirectDormArrival,
    continuing_roommate,
    dorm_departures_sampled,
    recovery_managers,
    recovery_order_target,
    remember_roommate_target,
)
from arknights_mower.utils.log import log_parent_context, logger
from arknights_mower.utils.operation_timing import record_selection_retry, timed_room
from arknights_mower.utils.operators import TRADE_ORDER_AGENTS
from arknights_mower.utils.recognize import RecognizeError, Scene
from arknights_mower.utils.run_order_network import run_order_entry_seconds
from arknights_mower.utils.scheduler_task import (
    TaskTypes,
    blocked_run_order_ids,
    fiammetta_charge_target,
)
from arknights_mower.utils.selection_order import room_shows_two_slots
from arknights_mower.utils.staffing_overview import dorm_selection_x, selection_title
from arknights_mower.utils.task_presentation import facility_label
from arknights_mower.utils.workshop_limits import WorkshopSelectionBlocked


class RoomArrangementMixin:
    """进入单个房间并执行换人，核对实读名单和离开房间的结果。"""

    @staticmethod
    def _observed_room_names(room, observed, minimum_slots):
        required = observed[:minimum_slots]
        if len(observed) < minimum_slots or any(
            not item.get("observed", True) for item in required
        ):
            raise RecognizeError(f"房间 {room} 的驻员名单未读全，重新核对岗位")
        occupants = [item["agent"] for item in required if item["agent"]]
        if len(set(occupants)) != len(occupants):
            raise RecognizeError(f"房间 {room} 的驻员姓名重复，重新核对岗位")
        return [
            item["agent"] if item.get("observed", True) else None for item in observed
        ]

    def _room_matches_arrangement(self, room, targets, observed):
        charging = (
            room.startswith("dorm")
            and self.task.type == TaskTypes.FIAMMETTA
            and len(targets) == 2
            and "菲亚梅塔" in targets
        )
        slots = len(targets)
        if room != "train" and not charging:
            slots = max(
                slots, len(observed), len(self.op_data.get_current_room(room, True))
            )
        names = self._observed_room_names(room, observed, slots)
        if room == "train":
            return all(
                RoomObservationMixin._training_slot_matches(index, target, name)
                for index, (target, name) in enumerate(zip(targets, names))
            )
        return "Free" not in targets and names[:slots] == targets + [""] * (
            slots - len(targets)
        )

    def _open_room_selection(self, room, *, training_slot=None):
        profile = self.performance_profile
        for _ in range(2):
            if overview := active_overview(self, room):
                y = overview.locate()
                if y is None or self.find("connecting"):
                    raise RecognizeError("打开选人页前未核实进驻总览中的目标房间")
                x = 1188 if training_slot == 1 else 1020
                if room.startswith("dorm"):
                    x = dorm_selection_x(self.recog.img, y)
                    if x is None:
                        raise RecognizeError("宿舍没有可打开普通选人页的床位")
                point = (x, y + 95)
            else:
                self._require_room_list()
                if self.find("connecting") or self.detect_room() != room:
                    raise RecognizeError("打开选人页前未确认目标房间，返回房间重试")
                point = (self.recog.w * 0.82, self.recog.h * 0.2)
            deadline = self._scheduler_monotonic() + profile.transition_timeout
            title_pending = False
            self.tap(point, interval=0)
            if profile.low_frame_rate:
                self.sleep(min(1.0, profile.screenshot_interval / 1000))
            else:
                self.recog.update()
            while True:
                if self.find("double_confirm/main") or self.find("arrange_confirm"):
                    raise RecognizeError("打开选人页时出现确认弹窗，返回房间重试")
                if (
                    not self.find("connecting")
                    and (
                        self.find("confirm_train")
                        if training_slot == 1
                        else self._selection_confirm()
                    )
                    and self.scene()
                    in (Scene.INFRA_ARRANGE_ORDER, Scene.RIIC_OPERATOR_SELECT)
                ):
                    if training_slot is not None:
                        self._require_training_selection(training_slot)
                    else:
                        self.require_agent_selection_page()
                    if not overview or training_slot == 1:
                        return
                    # 确认按钮可能先于左侧标题到位。已进入选人页后只取新帧，不再点头像。
                    title = selection_title(self.recog.img)
                    if title == overview.title:
                        return
                    if title:
                        raise RecognizeError("选人页房间与进驻总览不符，返回房间复核")
                    title_pending = True
                remaining = deadline - self._scheduler_monotonic()
                if remaining <= 0:
                    if title_pending:
                        raise RecognizeError("选人页房间标题未就绪，返回房间复核")
                    break
                self.sleep(min(profile.poll_interval, remaining))
        raise RecognizeError("未确认进入干员选人页，返回房间重试")

    def _wait_for_run_order_selection_page(self):
        """跑单入口未就绪时只观察，保留原按钮匹配和房间恢复。"""
        unready = (Scene.UNKNOWN, Scene.UNDEFINED, Scene.CONNECTING)
        scene = self.scene()
        if scene not in unready:
            return

        deadline = None
        network_waited = False
        while scene in unready:
            if scene == Scene.CONNECTING:
                if network_waited:
                    raise AgentSelectionNotReady(ORDER_SELECTION_NETWORK_LOOP)
                network_waited = True
                if not self.waiting_solver(restart_on_timeout=False):
                    raise AgentSelectionNotReady(ORDER_SELECTION_NETWORK_TIMEOUT)
            else:
                if deadline is None:
                    profile = self.performance_profile
                    deadline = self._scheduler_monotonic() + profile.transition_timeout
                    poll_interval = profile.poll_interval
                remaining = deadline - self._scheduler_monotonic()
                if remaining <= 0:
                    raise AgentSelectionNotReady(ORDER_SELECTION_UNKNOWN)
                self.sleep(min(poll_interval, remaining))
            scene = self.scene()

        if self.find("confirm_blue") is None:
            raise AgentSelectionNotReady(ORDER_SELECTION_BUTTON_LOST)

    @staticmethod
    def _is_ordinary_facility_arrangement(task):
        return not getattr(task, "emergency_staffing", False) and getattr(
            task, "type", None
        ) not in (
            TaskTypes.RUN_ORDER,
            TaskTypes.FIAMMETTA,
            TaskTypes.WORKSHOP,
            TaskTypes.SKILL_UPGRADE,
            TaskTypes.SWAP_SUPPORT,
        )

    def _arrangement_overview(self):
        task = self.task
        rescue = getattr(task, "emergency_staffing", False)
        if (
            task is not None
            and not getattr(task, "run_order_restore_pending", False)
            and task.type != TaskTypes.SWITCH_PRODUCT
            and (
                task.type == TaskTypes.FIAMMETTA
                or (rescue and task.type == TaskTypes.NOT_SPECIFIC)
                or self._is_ordinary_facility_arrangement(task)
            )
        ):
            return getattr(self, "_overview", None)
        return None

    @timed_room
    def agent_arrange_room(
        self,
        new_plan,
        room,
        plan,
        skip_enter=False,
        get_time=False,
        *,
        overview_route: Literal["first", "direct"] | None = None,
        facility_observations=None,
    ):
        if room not in plan:
            return new_plan
        previous = getattr(self, "_active_facility_log", None)
        event = {
            "type": "facility-arrangement",
            "id": uuid4().hex,
            "phase": "started",
            "anchor": False,
            "room": room,
            "label": facility_label(room, self.op_data),
            "agents": [
                name for name in plan[room] if name not in ("", "_", "Current", "Free")
            ],
        }
        self._active_facility_log = event
        previous_scope = getattr(self, "_active_rescue_facility_scope", None)
        task = getattr(self, "task", None)
        task_type = getattr(task, "type", None)
        if (
            task_type == TaskTypes.RUN_ORDER
            and getattr(task, "meta_data", None) == room
            and not getattr(task, "run_order_collect_only", False)
            and not getattr(task, "run_order_restore_pending", False)
        ):
            order_agents = [
                name for name in event["agents"] if name in TRADE_ORDER_AGENTS
            ]
            if order_agents:
                event["run_order_agents"] = order_agents
        scope = self._rescue_staffing_log_parent(task, room, plan, event["id"])
        self._active_rescue_facility_scope = scope
        restoring_order = task_type == TaskTypes.RUN_ORDER and (
            getattr(task, "run_order_restore_pending", False)
            or room in getattr(task, "emergency_original_roster", {})
        )
        parent = scope
        if parent is None and (
            self._is_ordinary_facility_arrangement(task)
            or task_type == TaskTypes.FIAMMETTA
            or event.get("run_order_agents")
            or restoring_order
        ):
            parent = {"type": "facility-arrangement", "id": event["id"], "room": room}
        previous_idle = getattr(self, "_active_facility_idle_evidence", None)
        idle_evidence = {} if facility_observations is not None else None
        self._active_facility_idle_evidence = idle_evidence
        with log_parent_context(parent):
            try:
                result = self._arrange_room(
                    new_plan,
                    room,
                    plan,
                    skip_enter,
                    get_time,
                    **({"overview_route": overview_route} if overview_route else {}),
                )
                if idle_evidence and "targets" in idle_evidence:
                    facility_observations[room] = (event["id"], idle_evidence)
                return result
            except BaseException as error:
                if scope is not None:
                    self._fail_rescue_staffing_log(self.task, str(error))
                raise
            finally:
                if event["phase"] == "started" and event["anchor"]:
                    event["phase"] = "failed"
                    event["anchor"] = False
                    self._log_facility_arrangement(event)
                    if scope is not None:
                        self._fail_rescue_staffing_log(self.task)
                self._prune_rescue_staffing_logs()
                if previous is None:
                    self.__dict__.pop("_active_facility_log", None)
                else:
                    self._active_facility_log = previous
                if previous_scope is None:
                    self.__dict__.pop("_active_rescue_facility_scope", None)
                else:
                    self._active_rescue_facility_scope = previous_scope
                if previous_idle is None:
                    self.__dict__.pop("_active_facility_idle_evidence", None)
                else:
                    self._active_facility_idle_evidence = previous_idle

    def _remember_facility_idle_origin(self, room, observed):
        evidence = getattr(self, "_active_facility_idle_evidence", None)
        event = getattr(self, "_active_facility_log", None)
        if (
            evidence is not None
            and "before" not in evidence
            and event is not None
            and event["room"] == room
        ):
            # 保留换人前的实读，后续临时阵容不覆盖原驻员。
            evidence["before"] = tuple(
                item["agent"] if item.get("observed", True) else None
                for item in observed
            )

    def _start_facility_arrangement_log(self, room, agents):
        event = getattr(self, "_active_facility_log", None)
        if (
            event is None
            or event["room"] != room
            or event["phase"] != "started"
            or event["anchor"]
        ):
            return
        event["label"] = facility_label(room, self.op_data)
        event["anchor"] = True
        event["agents"] = [
            name for name in agents if name not in ("", "_", "Current", "Free")
        ]
        self._start_rescue_staffing_log(getattr(self, "task", None), room, event["id"])
        if room == "train":
            positions = [
                {"agent": name, "index": index}
                for index, name in enumerate(agents)
                if name not in ("", "_", "Current", "Free")
            ]
            if positions:
                event["positions"] = positions
        if event.get("run_order_agents"):
            self._log_facility_arrangement(event)
            return
        target = fiammetta_charge_target(getattr(self, "task", None), room, agents)
        if target is not None:
            self._log_facility_arrangement(
                {
                    **event,
                    "summary": (
                        f"正在安排[[operator:菲亚梅塔]]为[[operator:{target}]]充能"
                        f"（{event['label']}）"
                    ),
                }
            )
            return
        logger.info(
            event["label"],
            extra={
                "log_event": copy.deepcopy(event),
                "log_room": room,
                "log_agents": list(event["agents"]),
            },
        )

    def _update_facility_arrangement_log(self, room, agents):
        event = getattr(self, "_active_facility_log", None)
        if (
            event is None
            or event["room"] != room
            or event["phase"] != "started"
            or not event["anchor"]
        ):
            return
        names = [name for name in agents if name not in ("", "_", "Current", "Free")]
        positions = (
            [
                {"agent": name, "index": index}
                for index, name in enumerate(agents)
                if name not in ("", "_", "Current", "Free")
            ]
            if room == "train"
            else None
        )
        if event["agents"] == names and event.get("positions") == (positions or None):
            return
        event["agents"] = names
        if positions:
            event["positions"] = positions
        else:
            event.pop("positions", None)
        # 名单更新沿用原入口；内部仍保持 started，等待读房确认完成。
        self._log_facility_arrangement({**event, "phase": "updated", "anchor": False})

    def _log_facility_arrangement(self, event):
        phase = event["phase"]
        order_agents = event.get("run_order_agents")
        if order_agents:
            if phase != "completed" or all(
                name in event["agents"] for name in order_agents
            ):
                names = "、".join(f"[[operator:{name}]]" for name in order_agents)
                prefix = {
                    "started": "正在",
                    "updated": "正在",
                    "completed": "已在",
                    "failed": "尚未确认在",
                }[phase]
                event["summary"] = f"{prefix} {event['label']} 安排 {names} 跑单"
            else:
                event.pop("summary", None)
        message = event.get("summary")
        if message is None:
            names = "、".join(f"[[operator:{name}]]" for name in event["agents"])
            if names:
                prefix = {
                    "started": "正在安排",
                    "updated": "正在安排",
                    "completed": "已安排",
                    "failed": "尚未确认",
                }[phase]
                if event.get("positions"):
                    message = (
                        prefix
                        + " "
                        + "、".join(
                            f"[[operator:{item['agent']}]] 进驻训练室"
                            + ("协助位" if item["index"] == 0 else "训练位")
                            for item in event["positions"]
                        )
                    )
                else:
                    message = f"{prefix} {names} 进驻 {event['label']}"
            else:
                prefix = {
                    "started": "正在调整",
                    "updated": "正在调整",
                    "completed": "已确认",
                    "failed": "尚未确认",
                }[phase]
                message = f"{prefix} {event['label']} 驻员安排"
        logger.info(
            message,
            extra={
                "log_event": copy.deepcopy(event),
                "log_room": event["room"],
                "log_agents": list(event["agents"]),
            },
        )

    def _confirm_facility_arrangement_log(
        self, room, agents, observed=None, *, unconfirmed=None
    ):
        event = getattr(self, "_active_facility_log", None)
        if (
            event is not None
            and event["room"] == room
            and event["phase"] == "started"
            and event["anchor"]
        ):
            event["phase"] = "failed" if unconfirmed else "completed"
            event["anchor"] = False
            event["agents"] = [
                name for name in agents if name not in ("", "_", "Current", "Free")
            ]
            task = getattr(self, "task", None)
            target = fiammetta_charge_target(task, room, agents)
            if unconfirmed:
                event.pop("run_order_agents", None)
                event["summary"] = f"{event['label']}：{unconfirmed}"
            elif (
                target is not None
                and observed is not None
                and len(observed) >= len(agents)
                and all(
                    item.get("observed", True) and item["agent"] == name
                    for item, name in zip(observed, agents)
                )
            ):
                event["summary"] = (
                    f"已在{event['label']}安排[[operator:菲亚梅塔]]充能[[operator:{target}]]"
                )
            if room == "train":
                positions = [
                    {"agent": name, "index": index}
                    for index, name in enumerate(agents)
                    if name not in ("", "_", "Current", "Free")
                ]
                if positions:
                    event["positions"] = positions
                else:
                    event.pop("positions", None)
            self._log_facility_arrangement(event)
            self._finish_rescue_staffing_room_log(task, room, event["id"])
            evidence = getattr(self, "_active_facility_idle_evidence", None)
            if evidence is not None:
                evidence["targets"] = tuple(agents)
                if observed is not None:
                    evidence["after"] = (
                        tuple(item["agent"] for item in observed)
                        if len(observed) == len(agents)
                        and all(item.get("observed", True) for item in observed)
                        else None
                    )

    def _arrange_room(
        self,
        new_plan,
        room,
        plan,
        skip_enter=False,
        get_time=False,
        *,
        overview_route: Literal["first", "direct"] | None = None,
    ):
        self._prepare_group_shift_execution_targets(self.task)
        self._suppress_dispatchable_arrangement(self.task, plan)
        if room not in plan:
            return new_plan
        restoring_order = getattr(self.task, "run_order_restore_pending", False)
        finished = False
        # 延期重试也先读实际驻员，避免确认已成功却重复选人／充能。
        choose_error = int(_requires_direct_retry(self.task, room))
        retry_limit = 1 if room == "train" else 3
        checked = False
        reconcile_after_confirmation = False
        reconcile_after_selection = False
        submitted_training_slot = None
        allow_direct_recovery = True
        check_recovery_on_retry = can_correct_recovery = False
        continued = None
        correction_observation = None
        office_staffing_changed = False
        while not finished:
            confirmation_pending = False
            selection_attempted = False
            selection_changed = True
            final_observation = None
            training_overview = None
            entry_intent = None
            read_current_recovery = False
            departure_observed = False
            try:
                error_count = 0
                if not skip_enter:
                    allow_overview = (
                        not choose_error
                        and overview_route != "direct"
                        and self._arrangement_overview() is not None
                    )
                    rescue_state = None
                    if (
                        room == "train"
                        and allow_overview
                        and getattr(self.task, "emergency_staffing", False)
                    ):
                        rescue_state, final_observation = (
                            self._overview.rescue_training(plan[room])
                        )
                        # 救急核对失败后直接读面板，不能按普通换班放行协助位。
                        allow_overview = False
                    if rescue_state is None:
                        training_overview = enter_staffing_room(
                            self,
                            room,
                            allow_overview=allow_overview,
                            require_overview=overview_route == "first" and not checked,
                            pending_plan=plan if not new_plan and not checked else None,
                            **(
                                {"training_plan": plan[room]} if room == "train" else {}
                            ),
                        )
                    if room == "train":
                        self.task.training_skipped_slots = set()
                        if training_overview is not None:
                            final_observation = self.get_agent_from_room(
                                room, training_overview=training_overview
                            )
                    if room == "train" and (
                        rescue_state is not None or not active_overview(self, room)
                    ):
                        # 实读房态决定可换岗位；自动专精开启时顺路核对专精记录。
                        from arknights_mower.solvers.mastery_reader import (
                            _compute_protected,
                            read_room_state,
                            reconcile_short,
                        )

                        try:
                            room_state = rescue_state or read_room_state(
                                self, enter=False
                            )
                        except Exception as e:
                            logger.warning(f"训练室状态读取失败: {e}")
                            room_state = None
                        self.train_room_state = (
                            room_state
                            if config.conf.mastery_enabled
                            or getattr(self.task, "emergency_staffing", False)
                            else None
                        )
                        if getattr(self.task, "emergency_staffing", False) and (
                            self._emergency_protect_training(plan, room_state)
                        ):
                            self.task.training_skipped_slots.update(
                                range(len(plan[room]))
                            )
                            self._emergency_protect_training(
                                self.emergency_state.setdefault("staffing_plan", {}),
                                room_state,
                            )
                            del plan[room]
                            self._prepare_group_shift_execution_targets(self.task)
                            if not active_overview(self, room):
                                self.back()
                            return new_plan
                        if config.conf.mastery_enabled:
                            if room_state is None:
                                from arknights_mower.solvers.mastery_reader import (
                                    RoomState,
                                )

                                self.train_room_state = RoomState(read_failed=True)
                            self.task.training_skipped_slots.update(
                                self._protected_training_slots()
                            )
                            self._suppress_dispatchable_arrangement(self.task, plan)
                            self._prepare_group_shift_execution_targets(self.task)
                            if room not in plan:
                                if not active_overview(self, room):
                                    self.back()
                                return new_plan
                        if getattr(room_state, "amiya_form_waiting", False) is True:
                            self.task.training_skipped_slots.update(
                                range(len(plan[room]))
                            )
                            del plan[room]
                            self._prepare_group_shift_execution_targets(self.task)
                            if not active_overview(self, room):
                                self.back()
                            return new_plan
                        if (
                            rescue_state is None
                            and room_state is not None
                            and config.conf.mastery_enabled
                        ):
                            # 短动作排班路径内联：顺路核实/帮收/重置/更新状态，并据截图
                            # 修正 DB（空闲×DB active 冲突 → 重置 idle，以截图为准）。不
                            # 开始训练；退出训练室由本 gate 的跳过/冻结分支统一负责。
                            # 方案 C：defer_collect=True——待收取格若队列已有任一
                            # 专精任务则跳过收集（留给队列任务收，避免残留任务空闲房
                            # 触发开始训练）；队列空时照常收集兜底。
                            collected = False
                            try:
                                # 返回是否收集——收集后房间物理变空闲（面板全空），
                                # gate 用 ① 的槽位 + 状态设空闲 + 按空闲规则重算保护，
                                # 不再重读 read_room_state；没收集时状态/保护都没变。
                                collected = reconcile_short(
                                    self, room_state, defer_collect=True
                                )
                            except Exception as e:
                                logger.warning(f"训练室顺路更新状态失败: {e}")
                            if room_state.state == "waiting_collect" and collected:
                                if room_state.slots_read:
                                    # ① 在 TRAIN_MAIN 读过槽位（收集不挪人）→ 复用 +
                                    # 状态设空闲 + 按空闲规则重算保护（深读保留）
                                    room_state.state = "empty"
                                    room_state.protected = _compute_protected(
                                        self, room_state
                                    )
                                else:
                                    # ① 在 TRAIN_FINISH 横幅页首次进房，未读槽位 →
                                    # 收集后面板回到主页面，重读拿进驻数据 + 保护
                                    try:
                                        room_state = read_room_state(self, enter=False)
                                    except Exception:
                                        room_state = None
                                self.train_room_state = (
                                    room_state if config.conf.mastery_enabled else None
                                )
                        if config.conf.mastery_enabled:
                            self.task.training_skipped_slots.update(
                                self._protected_training_slots()
                            )
                            self._suppress_dispatchable_arrangement(self.task, plan)
                        elif room_state is None or room_state.locked:
                            # 未启用专精时也不能替换正在训练的训练位。
                            if len(plan[room]) > 1:
                                plan[room][1] = "Current"
                                self.task.training_skipped_slots.add(1)
                            if all(name == "Current" for name in plan[room]):
                                del plan[room]
                        self._prepare_group_shift_execution_targets(self.task)
                        if room not in plan:
                            if not active_overview(self, room):
                                self.back()
                            return new_plan
                skip_enter = False
                ordinary_work_room = self._ordinary_work_room(room)
                if not ordinary_work_room and not active_overview(self, room):
                    self.turn_on_room_detail(room)
                self._start_facility_arrangement_log(room, plan[room])
                if room == "recycle":
                    final_observation = self.get_agent_from_room(room)
                    self._suppress_dispatchable_arrangement(self.task, plan)
                    self._prepare_group_shift_execution_targets(self.task)
                    if room not in plan:
                        if not active_overview(self, room):
                            self.back()
                        return new_plan
                observation_context = (
                    {"expected_agents": plan[room]} if room.startswith("dorm") else {}
                )
                if room.startswith("room_") and self.task.type != TaskTypes.RUN_ORDER:
                    observation_context["observed_facilities"] = set()
                if restoring_order and getattr(
                    self.task, "run_order_confirmation_pending", None
                ):
                    # 旧换入的目标独立于恢复计划；旧原班不能证明换入已取消。
                    actual = self.get_agent_from_room(room)
                    self._verify_run_order_confirmation(room, actual, plan[room])
                if reconcile_after_confirmation:
                    refresh_indexes = []
                    if check_recovery_on_retry:
                        observation_context["read_dorm_evidence"] = True
                        if can_correct_recovery:
                            observation_context["record_dorm_evidence"] = True
                    if (
                        room.startswith("dorm")
                        and self.task.type != TaskTypes.FIAMMETTA
                    ):
                        self.op_data.invalidate_dorm_time(room)
                        refresh_indexes = self.op_data.get_refresh_index(
                            room,
                            plan[room],
                            group_transitions=self._execution_group_transitions(plan),
                        )
                    observed = self.get_agent_from_room(
                        room, refresh_indexes, **observation_context
                    )
                    final_observation = observed
                    reconcile_after_confirmation = False
                    selection_was_attempted = reconcile_after_selection
                    reconcile_after_selection = False
                    if (
                        room not in getattr(self.task, "dorm_recovery_restore", ())
                        and self.task.type != TaskTypes.FIAMMETTA
                        and self._room_matches_arrangement(room, plan[room], observed)
                    ):
                        if check_recovery_on_retry:
                            from arknights_mower.utils.dorm_recovery import (
                                verify_final_recovery,
                            )

                            if verify_final_recovery(
                                self.op_data,
                                room,
                                plan[room],
                                observed,
                                group_transitions=self._execution_group_transitions(
                                    plan
                                ),
                                can_repair=allow_direct_recovery,
                                continued=continued,
                            ) and self._can_correct_dorm_recovery(room, plan):
                                allow_direct_recovery = False
                                correction_observation = observed
                                skip_enter = True
                                continue
                        logger.info(f"{room} 确认后实际驻员已符合目标，结束排班")
                        self._complete_room_arrangement(
                            new_plan,
                            room,
                            plan,
                            observed=observed,
                            office_staffing_changed=office_staffing_changed,
                        )
                        if selection_was_attempted:
                            self.record_selection_success()
                        finished = True
                        break
                error_count = 0
                if not checked:
                    roster = self.op_data.get_current_room(room, True)
                    if len(plan[room]) > len(roster):
                        extra = plan[room][len(roster) :]
                        message = (
                            f"{room} 排班超出当前设施的 {len(roster)} 个岗位：{extra}；"
                            "请检查主表、副表与游戏设施岗位数是否一致"
                        )
                        logger.error(message)
                        config.stop_mower.set()
                        raise MowerExit(message)
                    normal_order = (
                        self.task.type == TaskTypes.RUN_ORDER
                        and self.task.meta_data == room
                        and any(name in TRADE_ORDER_AGENTS for name in plan[room])
                        and not self._emergency_frozen()
                    )
                    if normal_order or getattr(
                        self.task, "run_order_restore_pending", False
                    ):
                        final_observation = self.get_agent_from_room(room)
                        actual = [
                            item["agent"] if item.get("observed", True) else ""
                            for item in final_observation
                        ]
                        if (
                            normal_order
                            and not getattr(
                                self.task, "run_order_restore_pending", False
                            )
                            and len(actual) == len(roster) == len(plan[room])
                            and actual
                            and len(set(actual)) == len(actual)
                            and all(
                                name not in ("", "Free", "Current") for name in actual
                            )
                            and all(
                                target == "Current" or target == current
                                for target, current in zip(plan[room], actual)
                            )
                        ):
                            self.task.__dict__.pop("run_order_staffing_wait", None)
                            logger.info("%s 实际驻员已符合跑单目标，直接处理订单", room)
                            self._confirm_facility_arrangement_log(
                                room, actual, final_observation
                            )
                            return new_plan
                        if normal_order and (
                            len(actual) != len(roster)
                            or not actual
                            or len(set(actual)) != len(actual)
                            or any(
                                name in ("", "Free", "Current", *TRADE_ORDER_AGENTS)
                                for name in actual
                            )
                        ):
                            logger.warning(
                                "%s 跑单前实际驻员不完整或仍含跑单干员：%s，先执行普通纠错",
                                room,
                                actual,
                            )
                            self.task.run_order_staffing_wait = True
                            self._retain_failed_task(
                                self.task,
                                "跑单等待实际驻员纠正",
                                [room],
                                dependency=True,
                            )
                            self.planned = False
                            self.back_to_infrastructure()
                            return False
                    if normal_order:
                        self.task.__dict__.pop("run_order_staffing_wait", None)
                    if (
                        self.task.type == TaskTypes.RUN_ORDER
                        and not getattr(self.task, "run_order_restore_pending", False)
                        and any(
                            any(char in item for item in plan[room])
                            for char in TRADE_ORDER_AGENTS
                        )
                        and not room.startswith("dormitory")
                        and room != "train"
                    ):
                        new_plan[room] = (
                            actual.copy()
                            if normal_order
                            else self.refresh_current_room(room)
                        )
                    if fiammetta_charge_target(self.task, room, plan[room]):
                        new_plan[room] = self.refresh_current_room(room)
                        target = self.op_data.operators[plan[room][0]]
                        working_room = (
                            target.current_room
                            if self._emergency_frozen()
                            else target.room
                        )
                        if working_room and working_room != room:
                            new_plan[working_room] = self.op_data.get_current_room(
                                working_room, True
                            )
                    if room != "train" and (
                        "Current" in plan[room] or "" in plan[room]
                    ):
                        if "Current" in plan[room]:
                            if final_observation is None:
                                entry_read = {}
                                # 解析 Current 本来就要读房。把原床目标的到满时间一起读出，
                                # 已经转移时可直接安排纠正，避免先提交一次已知给错的名单。
                                if (
                                    room.startswith("dorm")
                                    and self.task.type != TaskTypes.FIAMMETTA
                                    and not getattr(
                                        self.task, "simple_dorm_fill", False
                                    )
                                ):
                                    intended = [
                                        old if n == "Current" else n
                                        for old, n in zip(roster, plan[room])
                                    ]
                                    continued = continuing_roommate(
                                        self.op_data, room, intended
                                    )
                                    if continued:
                                        entry_intent = (tuple(intended), continued)
                                    if intended == roster and all(roster):
                                        transitions = self._execution_group_transitions(
                                            {**plan, room: intended}
                                        )
                                        read_current_recovery = (
                                            recovery_order_target(
                                                self.op_data,
                                                room,
                                                intended,
                                                group_transitions=transitions,
                                            )
                                            is not None
                                        )
                                    if read_current_recovery:
                                        entry_read["record_dorm_evidence"] = True
                                    elif (
                                        continued
                                        or len(
                                            recovery_managers(
                                                self.op_data,
                                                room,
                                                intended,
                                                update_cache=False,
                                            )
                                        )
                                        > 1
                                        or any(
                                            name == "Current" and not old
                                            for name, old in zip(plan[room], roster)
                                        )
                                    ):
                                        observation_context["read_dorm_evidence"] = True
                                if room.startswith("dorm") and get_time:
                                    self.op_data.invalidate_dorm_time(room)
                                    if read_current_recovery:
                                        entry_read["read_time_index"] = (
                                            self.op_data.get_refresh_index(
                                                room,
                                                intended,
                                                group_transitions=transitions,
                                            )
                                        )
                                final_observation = self.get_agent_from_room(
                                    room,
                                    departing_plan=plan[room],
                                    **entry_read,
                                    **observation_context,
                                )
                                departure_observed = not room.startswith("dorm")
                                self._remember_facility_idle_origin(
                                    room, final_observation
                                )
                            _current_room = self._observed_room_names(
                                room, final_observation, len(plan[room])
                            )
                            if _current_room != roster:
                                entry_intent = None
                                read_current_recovery = False
                        for current_idx, _name in enumerate(plan[room]):
                            if _name == "Current":
                                plan[room][current_idx] = (
                                    _current_room[current_idx]
                                    if _current_room[current_idx] != ""
                                    else "Free"
                                )
                            if _name == "" and not (
                                getattr(self.task, "emergency_staffing", False)
                                or getattr(self.task, "emergency_dorm", False)
                                or (room, current_idx)
                                in getattr(
                                    self.task, "backup_retention_empty_slots", {}
                                )
                                or (
                                    self._emergency_frozen()
                                    and self.task.type
                                    in (TaskTypes.RUN_ORDER, TaskTypes.FIAMMETTA)
                                )
                            ):
                                plan[room][current_idx] = "Free"
                    if (
                        room in self.op_data.run_order_rooms
                        and len(new_plan) == 0
                        and self.task.type != TaskTypes.RUN_ORDER
                    ):
                        if plan[room] != self.op_data.get_current_room(room):
                            self.refresh_run_order_time(room)
                self._update_facility_arrangement_log(room, plan[room])
                checked = True
                confirmation_pending = True
                dorm_mood_candidates = None
                if room.startswith("dorm"):
                    dorm_mood_candidates = self.prepare_dorm_selection(plan[room], room)
                marked_recovery = False
                multiple_recovery_sources = False
                previous_roommate = getattr(self.task, "dorm_roommate_targets", {}).get(
                    room
                )
                if (
                    room.startswith("dorm")
                    and self.task.type != TaskTypes.FIAMMETTA
                    and not getattr(self.task, "simple_dorm_fill", False)
                ):
                    multiple_recovery_sources = (
                        len(
                            recovery_managers(
                                self.op_data, room, plan[room], update_cache=False
                            )
                        )
                        > 1
                    )
                    if multiple_recovery_sources:
                        continued = None
                    else:
                        # 同一原任务可能在确认后重登。只保存要核对谁，归属仍由新名单实读决定。
                        continued = continuing_roommate(
                            self.op_data,
                            room,
                            plan[room],
                            previous=entry_intent or previous_roommate,
                        )
                        marked_recovery = continued is not None or any(
                            getattr(
                                self.op_data.operators.get(n), "dorm_recovery_room", ""
                            )
                            == room
                            for n in plan[room]
                        )
                    remember_roommate_target(self.task, room, plan[room], continued)
                recovery = self.ensure_dorm_recovery_order(
                    room,
                    plan[room],
                    fast_mode=choose_error <= 0,
                    allow_direct=allow_direct_recovery,
                    get_time=get_time,
                    correction_observation=correction_observation
                    or (
                        final_observation
                        if read_current_recovery
                        or (continued and observation_context.get("read_dorm_evidence"))
                        else None
                    ),
                    continued=continued,
                )
                correction_observation = None
                recovery_ordered = bool(recovery)
                check_recovery_on_retry = (
                    marked_recovery
                    or multiple_recovery_sources
                    or isinstance(recovery, (DirectDormArrival, list))
                )
                if isinstance(recovery, DirectDormArrival):
                    final_observation = recovery.observed
                    departure_observed = dorm_departures_sampled(
                        final_observation, plan[room]
                    )
                elif isinstance(recovery, list):
                    final_observation = recovery
                    departure_observed = dorm_departures_sampled(recovery, plan[room])
                can_correct_recovery = allow_direct_recovery and (
                    isinstance(recovery, DirectDormArrival)
                    or marked_recovery
                    and not recovery
                )
                if check_recovery_on_retry:
                    observation_context["read_dorm_evidence"] = True
                if can_correct_recovery:
                    # 同帧心情条已经读出，记下采样，纠正前离宿者无需再读一遍。
                    observation_context["record_dorm_evidence"] = True
                read_time_index = []
                related_operators = {}
                fia_arrangement = (
                    self.task is not None
                    and self.task.type == TaskTypes.FIAMMETTA
                    and "菲亚梅塔" in plan[room]
                )
                if fia_arrangement:
                    fia_index = plan[room].index("菲亚梅塔")
                    # 菲亚梅塔的读数代表目标交换前心情；目标自身的
                    # 读数代表交换后心情，两点在历史曲线上相差一秒。
                    read_time_index.append(fia_index)
                    if self.task is not None and self.task.meta_data:
                        related_operators[fia_index] = self.task.meta_data
                        if self.task.meta_data in plan[room]:
                            read_time_index.append(
                                plan[room].index(self.task.meta_data)
                            )
                    read_time_index = sorted(set(read_time_index))
                    logger.debug("准备读取菲亚梅塔与充能目标交换后的心情")
                elif get_time or recovery_ordered:
                    recovery_context = (
                        {"group_transitions": self._execution_group_transitions(plan)}
                        if room.startswith("dorm")
                        else {}
                    )
                    refresh_indexes = self.op_data.get_refresh_index(
                        room,
                        plan[room],
                        **recovery_context,
                    )
                    if recovery_ordered:
                        refresh_indexes = sorted(
                            set(refresh_indexes)
                            | {
                                i
                                for i, slot in enumerate(self.op_data.plan[room])
                                if slot.agent == "Free"
                            }
                        )
                    if (
                        getattr(self.task, "emergency_dorm", False)
                        and "菲亚梅塔" in plan[room]
                    ):
                        refresh_indexes = sorted(
                            set(refresh_indexes) | {plan[room].index("菲亚梅塔")}
                        )
                    read_time_index = list(
                        dict.fromkeys([*read_time_index, *refresh_indexes])
                    )

                current_room = self.op_data.get_current_room(room, True)
                if choose_error and len(new_plan) > 1:
                    self.op_data.operators["菲亚梅塔"].time_stamp = None
                    self.op_data.operators[plan[room][0]].time_stamp = None
                if choose_error and related_operators:
                    final_observation = self.get_agent_from_room(
                        room, read_time_index, related_operators, **observation_context
                    )
                elif final_observation is None and (
                    choose_error
                    or previous_roommate
                    and previous_roommate[0] == tuple(plan[room])
                    or current_room == plan[room]
                    or not fia_arrangement
                    and current_room
                    == plan[room] + [""] * (len(current_room) - len(plan[room]))
                ):
                    if (
                        room.startswith("dorm")
                        and not fia_arrangement
                        and (choose_error or get_time)
                    ):
                        self.op_data.invalidate_dorm_time(room)
                        read_time_index = self.op_data.get_refresh_index(
                            room,
                            plan[room],
                            group_transitions=self._execution_group_transitions(plan),
                        )
                    final_observation = self.get_agent_from_room(
                        room, read_time_index, **observation_context
                    )
                if submitted_training_slot is not None:
                    index, target = submitted_training_slot
                    if (
                        index < len(plan[room])
                        and plan[room][index] == target
                        and not self._training_slot_matches(
                            index, target, final_observation[index]["agent"]
                        )
                    ):
                        raise TrainingSubmissionUnconfirmed(index, target)
                    submitted_training_slot = None
                same = final_observation is not None and self._room_matches_arrangement(
                    room, plan[room], final_observation
                )
                if training_overview is not None and not same:
                    raise RecognizeError(
                        "训练室留任核对结果与排班不符，重新检查专精状态"
                    )
                if choose_error and same:
                    confirmed_names = [
                        name
                        for name in plan[room]
                        if name not in ("Free", "Current", "")
                    ]
                    label = facility_label(room, self.op_data)
                    logger.debug("%s重试复核计划：%s", label, plan[room])
                    result = (
                        f"{'、'.join(f'[[operator:{name}]]' for name in confirmed_names)}"
                        "已在计划位置，跳过重复选人"
                        if confirmed_names
                        else "按当前计划无需重复选人"
                    )
                    logger.info(
                        f"重试时重新读取{label}：{result}",
                        extra={"log_room": room, "log_agents": confirmed_names},
                    )
                if (
                    not same
                    and (
                        self._emergency_active()
                        and room.startswith("dorm")
                        and self.task.type == TaskTypes.RELEASE_DORM
                        and getattr(self.task, "strict_mood_limit", False)
                        or self._can_refresh_idle_dorm_search()
                        and self.task.type != TaskTypes.RUN_ORDER
                        and room != "train"
                        or fia_arrangement
                    )
                    and (
                        fia_arrangement
                        or not departure_observed
                        and (
                            final_observation is None
                            or any(
                                not item.get("observed", True)
                                or item["agent"]
                                and item["agent"] not in plan[room]
                                for item in final_observation
                            )
                        )
                    )
                ):
                    cold_dorm = (
                        multiple_recovery_sources
                        and get_time
                        and final_observation is None
                        and not any(
                            bed.time is not None
                            for bed in self.op_data.all_dorms()
                            if bed.position[0] == room
                        )
                    )
                    departure_read = {}
                    if cold_dorm:
                        # 固定床是否需要读期限，取决于首读时实际在床的干员。
                        departure_read["read_time_index"] = [
                            i
                            for i in read_time_index
                            if self.op_data.plan[room][i].agent == "Free"
                        ]
                    before = self.get_agent_from_room(
                        room,
                        departing_plan=plan[room],
                        **departure_read,
                        **observation_context,
                    )
                    self._remember_facility_idle_origin(room, before)
                    if (
                        not fia_arrangement
                        and len(before) >= len(current_room)
                        and all(item.get("observed", True) for item in before)
                        and self._room_matches_arrangement(room, plan[room], before)
                    ):
                        same = True
                        if room.startswith("dorm") and get_time and not cold_dorm:
                            self.op_data.invalidate_dorm_time(room)
                            before = self.get_agent_from_room(
                                room, read_time_index, **observation_context
                            )
                            same = self._room_matches_arrangement(
                                room, plan[room], before
                            )
                        final_observation = before
                if not same:
                    # 换入前校准确认时刻；窗口失败后的新实测仍须重新校准。
                    if (
                        self.task.type == TaskTypes.RUN_ORDER
                        and not self.task.adjusted
                        and len(new_plan) == 1
                        and config.conf.run_order_buffer_time > 0
                        and (
                            choose_error <= 0
                            or not getattr(
                                self.task, "run_order_restore_pending", False
                            )
                        )
                    ):
                        remaining_time = self.get_order_remaining_time()
                        if (
                            0
                            < remaining_time
                            < run_order_entry_seconds(self.task, config.conf) + 600
                        ):
                            calibrated = (
                                self._scheduler_now()
                                + timedelta(seconds=remaining_time)
                                - timedelta(
                                    seconds=run_order_entry_seconds(
                                        self.task, config.conf
                                    )
                                )
                            )
                            if self.task.retains_execution:
                                self.task.run_order_calibrated_time = calibrated
                            else:
                                self.task.time = calibrated
                            logger.info(f"订单倒计时 {remaining_time}秒")
                            self._reach_run_order_trade_page(room, order_list=False)
                            self.turn_on_room_detail(room)
                        else:
                            self._report_missed_order(room, remaining_time)
                            raise RunOrderMissed(room)
                    if room == "train":
                        # idx1 冻结已在 gate L1 按锁定状态处理好（Current），
                        # 不再依赖 find_next_task(SKILL_UPGRADE) 的脆弱信号。
                        selection_attempted = True
                        self.choose_train(
                            plan[room],
                            fast_mode=choose_error <= 0,
                            choose_error=choose_error,
                        )
                    else:
                        fresh_room_entry = False
                        two_slot_room = False
                        entry_tap_limit = 4
                        final_tap_timing = None
                        while self._selection_confirm() is None:
                            if error_count >= entry_tap_limit:
                                if final_tap_timing is not None:
                                    deadline, poll_interval = final_tap_timing
                                    if (
                                        remaining := deadline
                                        - self._scheduler_monotonic()
                                    ) > 0:
                                        self.sleep(min(poll_interval, remaining))
                                        continue
                                raise Exception(SELECTION_ENTRY_FAILURE)
                            guarded_selection = self._is_ordinary_facility_arrangement(
                                self.task
                            )
                            # 读取设施详情可能收起进驻面板，选人前按需重新展开。
                            if (
                                error_count == 0
                                and not active_overview(self, room)
                                and (
                                    ordinary_work_room
                                    or (
                                        guarded_selection
                                        and room.startswith("room_")
                                        and not self.find("room_detail")
                                    )
                                )
                            ):
                                self.turn_on_room_detail(room)
                            if room.startswith("room") and len(plan[room]) == 2:
                                two_slot_room = (
                                    room_shows_two_slots(
                                        getattr(self.recog, "_img", None)
                                    )
                                    and self.detect_room() == room
                                )
                            if guarded_selection or active_overview(self, room):
                                self._open_room_selection(room)
                            else:
                                if (
                                    self.task.type == TaskTypes.RUN_ORDER
                                    and error_count == entry_tap_limit - 1
                                ):
                                    entry_profile = self.performance_profile
                                    final_tap_timing = (
                                        self._scheduler_monotonic()
                                        + entry_profile.transition_timeout,
                                        entry_profile.poll_interval,
                                    )
                                self.tap((self.recog.w * 0.82, self.recog.h * 0.2))
                            error_count += 1
                            fresh_room_entry = True
                        # 跑单及原班恢复等待未知／联网画面结束，再开始选人。
                        if self.task.type == TaskTypes.RUN_ORDER:
                            self._wait_for_run_order_selection_page()
                        elif self.scene() == Scene.UNDEFINED:
                            raise RecognizeError("选人页场景观测已失效，返回房间重试")
                        if normal_order and not getattr(
                            self.task, "run_order_restore_pending", False
                        ):
                            self.task.run_order_original_roster = copy.deepcopy(
                                new_plan
                            )
                            self.task.run_order_restore_pending = True
                        selection_attempted = True
                        selection_product = None
                        if (
                            ordinary_work_room
                            and fresh_room_entry
                            and room
                            in observation_context.get("observed_facilities", ())
                        ):
                            selection_product = self.op_data.facility_states.get(
                                room, {}
                            ).get("product")
                        selection = self.choose_agent(
                            plan[room],
                            room,
                            fast_mode=choose_error <= 0,
                            preserve_dorm_occupants=recovery_ordered,
                            choose_error=choose_error,
                            dorm_mood_candidates=dorm_mood_candidates,
                            fresh_room_entry=fresh_room_entry,
                            two_slot_room=two_slot_room,
                            selection_product=selection_product,
                        )
                        selection_changed = selection is not False
                        if selection_changed:
                            confirmation_pending = True
                            self._prepare_run_order_confirmation(room, plan[room])
                            if session := active_overview(self, room):
                                session.pending_plan = None
                            if room == "contact":
                                office_staffing_changed = True
                            if isinstance(selection, _ArrangementFrame):
                                clicked_at = self.tap_confirm(
                                    room, new_plan, selection_frame=selection
                                )
                            else:
                                clicked_at = self.tap_confirm(room, new_plan)
                            if (
                                self.task.type != TaskTypes.FIAMMETTA
                                and getattr(
                                    self.op_data, "mood_calculation_enabled", False
                                )
                                and isinstance(clicked_at, datetime)
                            ):
                                observation_context["confirmation"] = (
                                    clicked_at,
                                    plan[room],
                                )
                    if room.startswith("dorm") and not fia_arrangement:
                        # 放弃暂选不改变同住加成，保留现有恢复计时。
                        if selection_changed:
                            if "confirmation" in observation_context:
                                self.op_data.mood_model.advance(
                                    observation_context["confirmation"][0]
                                )
                            self.op_data.invalidate_dorm_time(room)
                        read_time_index = self.op_data.get_refresh_index(
                            room,
                            plan[room],
                            group_transitions=self._execution_group_transitions(plan),
                        )
                    if len(new_plan) > 1:
                        self.op_data.operators["菲亚梅塔"].time_stamp = None
                        self.op_data.operators[plan[room][0]].time_stamp = None
                    with self._read_run_order_confirmation():
                        if related_operators:
                            current = self.get_agent_from_room(
                                room,
                                read_time_index,
                                related_operators,
                                **observation_context,
                            )
                        else:
                            current = self.get_agent_from_room(
                                room, read_time_index, **observation_context
                            )
                    current = self._verify_run_order_confirmation(
                        room, current, plan[room]
                    )
                    if not self._room_matches_arrangement(room, plan[room], current):
                        logger.error(
                            "房间 %s 实读驻员 %s，目标 %s",
                            room,
                            [item["agent"] for item in current],
                            plan[room],
                        )
                        raise Exception("检测到安排干员未成功")
                    final_observation = current
                elif choose_error == 0:
                    logger.info(f"任务与当前房间相同，跳过安排{room}人员")
                if check_recovery_on_retry and final_observation:
                    from arknights_mower.utils.dorm_recovery import (
                        verify_final_recovery,
                    )

                    if verify_final_recovery(
                        self.op_data,
                        room,
                        plan[room],
                        final_observation,
                        continued=continued,
                        group_transitions=self._execution_group_transitions(plan),
                        can_repair=can_correct_recovery,
                        attempted=room
                        in getattr(self.task, "dorm_recovery_restore", ()),
                    ) and self._can_correct_dorm_recovery(room, plan):
                        # 读数能证明单回给错了人才修复；一次最终安排最多补一次常规排序。
                        allow_direct_recovery = False
                        correction_observation = final_observation
                        skip_enter = True
                        continue
                if self.scene() in self.waiting_scene:
                    if not self.waiting_solver():
                        return
                self._complete_room_arrangement(
                    new_plan,
                    room,
                    plan,
                    settle_entry=choose_error == 0 and not selection_attempted,
                    confirmed_without_selection=same and not selection_attempted,
                    observed=final_observation,
                    office_staffing_changed=office_staffing_changed,
                )
                if selection_attempted or choose_error > 0:
                    self.record_selection_success()
                finished = True
            except OverviewFallbackDeferred:
                return False
            except (
                OverviewEntryUnavailable,
                MowerExit,
                DeviceRecoveryError,
                SharedADBError,
                RoomArrangementDeferred,
                MoodArrangementChanged,
                ProductSwitchDeferred,
                RunOrderMissed,
                RunOrderConfirmationUnresolved,
                WorkshopSelectionBlocked,
            ):
                raise
            except Exception as e:
                correction_observation = None
                skip_enter = False
                if isinstance(e, TrainingSubmissionUnconfirmed):
                    submitted_training_slot = e.slot
                pending = getattr(self.task, "run_order_confirmation_pending", None)
                if pending and not pending["submitted"]:
                    self.task.__dict__.pop("run_order_confirmation_pending", None)
                save_exception(e)
                logger.exception(e)
                record_selection_retry()
                if selection_attempted and (
                    isinstance(e, AgentSelectionNotReady)
                    or "检测到干员选择错误" in str(e)
                    or "检测到安排干员未成功" in str(e)
                    or (isinstance(e, RecognizeError) and str(e).startswith("干员确认"))
                ):
                    self.record_selection_failure()
                if (
                    getattr(self.task, "run_order_restore_pending", False)
                    and self.task.meta_data
                    and not restoring_order
                ):
                    # 首次换入失败交回任务补偿边界，后续只恢复实测原班。
                    raise
                choose_error += 1
                self.recog.update()
                if confirmation_pending:
                    reconcile_after_confirmation = True
                    reconcile_after_selection = selection_attempted
                # 跑单和肥鸭有临时换入／恢复的连续步骤，保留原有原地重试。
                queued = (
                    self.task is not None
                    and self.task.type
                    not in (
                        TaskTypes.RUN_ORDER,
                        TaskTypes.FIAMMETTA,
                        TaskTypes.SKILL_UPGRADE,
                        TaskTypes.SWAP_SUPPORT,
                    )
                    and any(task is self.task for task in getattr(self, "tasks", []))
                )
                blocked_orders = (
                    blocked_run_order_ids(self.tasks, self.op_data) if queued else set()
                )
                urgent = (
                    queued
                    and not getattr(self.task, "dorm_recovery_restore", [])
                    and any(
                        task is not self.task
                        and id(task) not in blocked_orders
                        and task.type
                        in (
                            TaskTypes.FIAMMETTA,
                            TaskTypes.RUN_ORDER,
                            TaskTypes.SWAP_SUPPORT,
                            TaskTypes.SKILL_UPGRADE,
                        )
                        and task.time <= self._scheduler_now() + timedelta(minutes=1)
                        for task in self.tasks
                    )
                )
                if queued:
                    deferred = RoomArrangementDeferred(
                        room, e, submitted_training_slot=submitted_training_slot
                    )
                    if (
                        isinstance(e, TraineeCardUnavailable)
                        and self._is_ordinary_facility_arrangement(self.task)
                        and submitted_training_slot is None
                    ):
                        deferred.training_selection_wait = e.selection_wait(
                            self, self.task
                        )
                    if (
                        choose_error > retry_limit
                        or urgent
                        or (deferred.training_selection_wait or {}).get("source")
                    ):
                        raise deferred from e
                if choose_error > retry_limit:
                    raise e
                # 确认后的失败统一返回再读实际驻员，由下一轮决定是否重选。
                back_count = 0
                while (scene := self.scene()) != Scene.INFRA_MAIN:
                    if scene in self.waiting_scene:
                        if not self.waiting_solver():
                            self.back_to_infrastructure()
                            if self.scene() != Scene.INFRA_MAIN:
                                if queued:
                                    raise deferred from e
                                raise e
                            break
                    else:
                        self.back(interval=0.5)
                    back_count += 1
                    if back_count > 3:
                        if queued:
                            raise deferred from e
                        raise e
                continue
        return new_plan

    def _complete_room_arrangement(
        self,
        new_plan,
        room,
        plan,
        *,
        settle_entry=False,
        confirmed_without_selection=False,
        observed=None,
        office_staffing_changed=False,
    ):
        # 收尾返回仍属本轮安排；超时交回房间恢复，实读复核后再提交完成。
        if room == "contact":
            self._observe_office_refresh(staffing_changed=office_staffing_changed)
        keep_workshop = room == "factory" and (
            getattr(self, "_workshop_room_handoff", False) is True
        )
        if (
            not active_overview(self, room)
            and not keep_workshop
            and (len(new_plan) != 1 or config.conf.run_order_buffer_time <= 0)
        ):
            early_feedback = room != "train" and self._is_ordinary_facility_arrangement(
                self.task
            )
            deadline = None
            should_exit = True
            if settle_entry and (room == "central" or room.startswith("room_")):
                # 返回前复核当前房间，和退出确认共用一次预算。
                deadline = (
                    self._scheduler_monotonic()
                    + self.performance_profile.transition_timeout
                )
                should_exit = self._wait_for_room_entry_before_exit(
                    room, deadline=deadline
                )
            if should_exit:
                interval = 0.5
                if early_feedback:
                    profile = self.performance_profile
                    if deadline is None:
                        deadline = (
                            self._scheduler_monotonic()
                            + profile.transition_timeout
                            + interval
                        )
                    interval = min(interval, 0.75 * profile.screenshot_interval / 1000)
                self.back(interval)
                try:
                    self._wait_for_room_exit(
                        deadline=deadline,
                        early_feedback=early_feedback,
                        retry_room=room
                        if room in ("meeting", "factory", "contact")
                        or (early_feedback and confirmed_without_selection)
                        else None,
                    )
                except RecognizeError as exc:
                    if getattr(self, "_emergency_handoff", False):
                        raise RoomArrangementDeferred(room, exc) from exc
                    raise
        remember_roommate_target(self.task, room)
        if room in getattr(self.task, "dorm_recovery_restore", []):
            self.task.dorm_recovery_restore.remove(room)
        if getattr(self.task, "arrangement_retry_room", None) == room:
            del self.task.arrangement_retry_room
            del self.task.arrangement_retry_count
        self._confirm_facility_arrangement_log(room, plan[room], observed)
        if observed and getattr(self, "_release_dorm_readings", None) is not None:
            self._release_dorm_readings[room] = observed
        if (
            room.startswith("dorm")
            and getattr(self.op_data, "idle_dorm_release_suspended", False)
            and room in getattr(self.task, "idle_dorm_search_names", {})
        ):
            # 本次保留或补位自己的读回属于暂停收尾，不能用来立即解除暂停。
            self.op_data.idle_dorm_release_observations = dict(
                self.op_data.room_observations
            )
        del plan[room]

    def _wait_for_room_entry_before_exit(self, room, *, deadline):
        """跳过换人时，一次新帧确认目标房间即可返回。"""
        poll_interval = self.performance_profile.screenshot_interval / 1000
        while True:
            self.recog.update()
            scene = self.scene()
            if scene == Scene.INFRA_MAIN:
                return False
            confirmed = (
                scene in (Scene.INFRA_DETAILS, Scene.CTRLCENTER_ASSISTANT)
                and self.detect_room() == room
            )
            remaining = deadline - self._scheduler_monotonic()
            if remaining <= 0:
                raise RecognizeError("返回前未确认目标房间，保留本房间安排")
            if confirmed:
                return True
            self.sleep(min(poll_interval, remaining))

    def _wait_for_room_exit(
        self, *, deadline=None, early_feedback=False, retry_room=None
    ):
        """确认已发送的返回键生效，再把地图交给下一次房间操作。"""
        profile = self.performance_profile
        started = self._scheduler_monotonic()
        if deadline is None:
            deadline = started + profile.transition_timeout
        while True:
            self.recog.update()
            scene = self.scene()
            if scene == Scene.INFRA_MAIN:
                return
            if (
                retry_room is not None
                and scene == Scene.INFRA_DETAILS
                and self._scheduler_monotonic() - started
                >= profile.screenshot_interval / 1000
                and self.detect_room() == retry_room
                and self._scheduler_monotonic() < deadline
            ):
                # 进驻信息页仍显示原房间，只在本次退出中补发一次返回键。
                retry_room = None
                self.back(0)
                continue
            remaining = deadline - self._scheduler_monotonic()
            if remaining <= 0:
                raise RecognizeError("换人后未确认返回基建全局视角")
            poll_interval = (
                profile.poll_interval
                if early_feedback
                else profile.screenshot_interval / 1000
            )
            self.sleep(min(poll_interval, remaining))
