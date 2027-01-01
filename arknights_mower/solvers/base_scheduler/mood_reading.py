from contextlib import ExitStack
from datetime import datetime, timedelta

from arknights_mower.data import agent_list, base_room_list
from arknights_mower.solvers.base_mixin import (
    AgentSelectionNotReady,
    agent_card_selected,
    fixed_selection_profile,
)
from arknights_mower.solvers.base_scheduler.room_observation import _room_roster_size
from arknights_mower.solvers.base_scheduler.room_route import (
    _ROUTABLE_ROOMS,
    _mood_map_route,
)
from arknights_mower.solvers.record import save_exception
from arknights_mower.solvers.staffing_overview import (
    active_overview,
    enter_staffing_room,
    staffing_batch,
)
from arknights_mower.utils import config
from arknights_mower.utils.calculated_mood import finish_mood_calculation
from arknights_mower.utils.character_recognize import (
    estimate_agent_mood,
    idle_card_confirmed,
)
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.device.adb_client.server import SharedADBError
from arknights_mower.utils.device.recovery import DeviceRecoveryError
from arknights_mower.utils.email import send_message
from arknights_mower.utils.log import logger
from arknights_mower.utils.operation_timing import estimate_dorm_minutes
from arknights_mower.utils.recognize import RecognizeError
from arknights_mower.utils.scheduler_task import (
    TaskScope,
    TaskTypes,
    protect_priority_tasks,
    task_view,
)


def _read_training_mood(solver, training_reading, *, rescue=False):
    """总览确认两岗，涉及专精计时、收取和技能保护时核实训练室面板。"""
    from arknights_mower.solvers.mastery_reader import (
        read_room_state,
        reconcile_short,
    )

    automatic = config.conf.mastery_enabled
    if not automatic:
        solver.train_room_state = None
    if training_reading:
        room_state, reading = training_reading
        mood_data = solver.get_agent_from_room("train", None, training_overview=reading)
    elif automatic:
        room_state, mood_data = read_room_state(solver, enter=False, want_mood=True)
    else:
        room_state = read_room_state(solver, enter=False)
        mood_data = solver.get_agent_from_room("train", None)
        trainee = mood_data[1].get("agent", "") if len(mood_data) > 1 else ""
        _stop_if_scheduled_trainee(solver, trainee, room_state, detail_open=True)

    if automatic or rescue:
        solver.train_room_state = room_state
    if automatic:
        reliable = room_state.slots_reliable is True
    else:
        reliable = len(mood_data) == 2
    if reliable:
        solver.last_train_mood_read = solver._scheduler_now()
    if any(item.get("agent") for item in mood_data):
        solver._log_room_mood("train", mood_data)
    if automatic:
        reconcile_short(solver, room_state, defer_collect=False)
    solver.last_train_mood_attempt = solver._scheduler_now()


def _stop_if_scheduled_trainee(
    solver, trainee: str, room_state, *, detail_open=False
) -> None:
    # 进驻不等于开训；只用本次读到的有效训练倒计时阻断排班。
    if (
        room_state is None
        or room_state.read_failed
        or room_state.state != "training"
        or getattr(room_state.panel, "countdown_state", None) != "active"
    ):
        return
    if config.conf.mastery_enabled:
        return
    from arknights_mower.utils.mastery_support_data import trainee_schedule_conflict

    reason = trainee_schedule_conflict(trainee, allow_replacements=False)
    if reason is None:
        return
    message = (
        f"训练室检测到排班冲突：{reason}。为避免工作干员被手动专精占用导致卡表，"
        "已停止 Mower；请结束训练或从非训练室排班中移除该干员后再启动"
    )
    logger.warning(message)
    try:
        send_message(message, subject="训练室排班冲突，Mower 已停止", level="ERROR")
    except Exception as exc:
        logger.warning(f"训练室排班冲突通知发送失败: {exc}")
    # 通用心情读取停在进驻详情浮窗；先关浮窗，再退出训练室。
    try:
        if detail_open:
            solver.back()
        solver.back()
    except Exception as exc:
        logger.warning(f"训练室排班冲突后退出房间失败: {exc}")
    try:
        from arknights_mower.solvers.record import save_current_state

        save_current_state()
    except Exception as exc:
        logger.warning(f"训练室排班冲突后保存状态失败: {exc}")
    config.stop_mower.set()
    raise MowerExit


class MoodReadingMixin:
    """启动和换班时读取房间及干员卡片上的心情。"""

    @staffing_batch
    def _read_startup_moods(self, *, emergency=False):
        """从最后一间已确认的设施打开选人页，保留优先任务的让行点。"""
        if self._read_agent_mood() is False:
            return False
        if emergency and not self._emergency_operation_fits(45):
            return False
        self._initial_card_scan_required = True
        self._read_initial_card_mood()
        return True

    @staffing_batch
    def _read_agent_mood(self, *, rooms=None):
        """只刷新实际位置、心情及训练室状态，不按当前排班生成纠错。"""
        # 暂时规定纠错只适用于主班表
        need_read = {
            v.room
            for v in self.op_data.operators.values()
            if v.need_to_refresh() and v.room in base_room_list
        }
        initial_calculation = (
            getattr(self.op_data, "mood_calculation_enabled", False)
            and self._initial_mood_read_pending()
        )
        startup_observations = {
            room: signature
            for room, signature in getattr(
                self, "_startup_mood_observations", {}
            ).items()
            if signature == self._room_mood_signature(room)
            and all(
                observed_at is not None
                and observed_at
                > self._scheduler_now()
                - timedelta(hours=0.5 if name in ("歌蕾蒂娅", "见行者") else 2.5)
                for name, _, observed_at in signature
            )
        }
        self._startup_mood_observations = (
            startup_observations if self._initial_mood_read_pending() else {}
        )
        if initial_calculation:
            self._initial_mood_room_observations = {
                name
                for signature in startup_observations.values()
                for name, _, _ in signature
            }
        initial_rooms = (
            {room for room in base_room_list if not room.startswith("gaming_")}
            if initial_calculation
            else set()
        )
        if getattr(self.op_data, "mood_calculation_enabled", False):
            need_read = initial_rooms

        force_rooms = {
            room
            for room in getattr(self, "_initial_mood_refresh_rooms", ())
            if (room in self.op_data.plan or room == "train") and room in base_room_list
        }
        # 训练室的首次强制读取由启动待办负责，续行不重新追加。
        force_rooms.update(initial_rooms - {"train"})
        self._initial_mood_refresh_rooms = force_rooms
        need_read.update(force_rooms)
        current_failures = {
            id(task): failure for task, failure in self._roster_restoration_failures()
        }
        restoration_observations = {
            room: (task, failure)
            for room, (task, failure) in getattr(
                self, "_roster_restoration_observations", {}
            ).items()
            if current_failures.get(id(task)) is failure
            and (
                room in self.op_data.plan
                or (room == "factory" and task.type == TaskTypes.WORKSHOP)
            )
            and room in base_room_list
        }
        self._roster_restoration_observations = restoration_observations
        need_read.update(restoration_observations)
        for room in startup_observations.keys() - restoration_observations.keys():
            force_rooms.discard(room)
            need_read.discard(room)

        # 正常心情刷新检查未设为 0 级的训练室，包含未启用专精时的手动训练。
        # 实际扫描仍受房间级 2.5 小时限频保护。
        if (
            not getattr(self.op_data, "mood_calculation_enabled", False)
            or self._initial_mood_read_pending()
        ):
            need_read.add("train")

        if rooms is not None:
            need_read.intersection_update(rooms)

        initial_observation = initial_calculation or self._initial_mood_read_pending()

        facility_levels = getattr(self.op_data, "facility_levels", {})

        def recently_read_occupants(room):
            if room in force_rooms or room in restoration_observations:
                return []
            occupants = [
                operator
                for operator in self.op_data.operators.values()
                if operator.current_room == room
            ]
            now = self._scheduler_now()
            if all(
                operator.time_stamp
                and operator.time_stamp
                > now
                - timedelta(
                    hours=0.5 if operator.name in ("歌蕾蒂娅", "见行者") else 2.5
                )
                for operator in occupants
            ):
                return occupants
            return []

        rescue_startup = getattr(self, "_emergency_startup_pending", False) and (
            config.conf.automatic_rescue_enable or self._emergency_active()
        )
        # 先排除限频内的训练室，避免巡检其他设施时为它移动地图。
        if (
            "train" in need_read
            and "train" not in force_rooms
            and any(
                isinstance(at, datetime)
                and self._scheduler_now() - at < timedelta(hours=2.5)
                for at in (
                    getattr(self, "last_train_mood_read", None),
                    getattr(self, "last_train_mood_attempt", None),
                )
            )
        ):
            need_read.discard("train")
        check_training = "train" in need_read and facility_levels.get("train") != 0
        session = getattr(self, "_overview", None)
        initial_overview = session if initial_observation else None
        training_session = session if check_training else None
        run_order_rooms = set(getattr(self.op_data, "run_order_rooms", ()) or ())
        priority_rooms = sorted(
            room
            for room in need_read & run_order_rooms
            if facility_levels.get(room) != 0
        )
        if check_training and not training_session:
            priority_rooms.append("train")
        priority_count = len(priority_rooms)
        # 跑单设施后先给临近任务让行，再进其余计划贸易站，最后打开总览。
        initial_trade_rooms = set()
        if initial_calculation or initial_overview:
            initial_trade_rooms = run_order_rooms | {
                room
                for room, slots in self.op_data.plan.items()
                if room.startswith("room_")
                and slots
                and getattr(slots[0], "facility", "") == "贸易站"
            }
        ordered_rooms = priority_rooms + sorted(
            need_read - set(priority_rooms),
            key=lambda room: (room not in initial_trade_rooms, room),
        )
        routed_visits = set()
        map_idle = None
        training_detail_pending = False
        for room_index, _ in enumerate(ordered_rooms):
            if room_index == priority_count:
                # 优先设施实读或复用近期结果后，统一检查是否该先执行临近任务。
                if initial_observation and self._yield_initial_mood_to_priority_task():
                    return False
                ordinary_rooms = ordered_rooms[room_index:]
                session = getattr(self, "_overview", None)
                if session:
                    ordered_rooms[room_index:] = session.read_order(
                        ordinary_rooms, initial_trade_rooms
                    )
                    routed_visits = {
                        room
                        for room in ordinary_rooms
                        if not recently_read_occupants(room)
                    }
                elif not getattr(self, "_emergency_startup_pending", False):
                    skipped = {
                        room
                        for room in ordinary_rooms
                        if facility_levels.get(room) == 0
                        or (room in _ROUTABLE_ROOMS and recently_read_occupants(room))
                    }
                    if getattr(self, "_recycle_unavailable", False) is True:
                        skipped.add("recycle")
                    route, routed_visits = _mood_map_route(
                        ordinary_rooms,
                        skipped=skipped,
                        fixed=set(restoration_observations) | initial_trade_rooms,
                    )
                    ordered_rooms[room_index:] = route
            room = ordered_rooms[room_index]
            if (
                initial_overview
                and room_index > priority_count
                and self._yield_initial_mood_to_priority_task()
            ):
                return False
            if facility_levels.get(room) == 0:
                force_rooms.discard(room)
                restoration_observations.pop(room, None)
                continue
            if (
                room == "recycle"
                and getattr(self, "_recycle_unavailable", False) is True
            ):
                force_rooms.discard(room)
                continue
            error_count = 0
            # 其他房间可能先读到已调岗的干员，让原房间的剩余驻员看似都已读过。
            # 重排后仍访问规划时选中的房间，核对完整驻员。
            if room not in routed_visits and (
                occupants := recently_read_occupants(room)
            ):
                for operator in occupants:
                    logger.debug(operator.time_stamp)
                logger.debug(f"{room} 所有干员不满足扫描条件，跳过")
                continue
            if room in restoration_observations and not self.no_pending_task(1):
                continue
            if getattr(
                self, "_emergency_startup_pending", False
            ) and not self._emergency_operation_fits(
                estimate_dorm_minutes(room, 1.5) * 60
            ):
                finish_mood_calculation()
                self.back_to_infrastructure()
                return False
            skip_room_exit = False
            room_entered = False
            # 进入既有有界读房前消费本轮机会；读取失败不在同轮另起一次巡检。
            restoration_observations.pop(room, None)
            finish_mood_calculation()
            # 在打开总览前核对一次地图，训练位有人时自动专精须排除待收取。
            if (
                training_session
                and map_idle is None
                and room not in initial_trade_rooms
            ):
                try:
                    map_idle = (
                        config.conf.mastery_enabled or rescue_startup
                    ) and training_session.training_idle()
                except (RecognizeError, AgentSelectionNotReady):
                    map_idle = False
            training_reading = None
            if room == "train" and training_session and not training_detail_pending:
                try:
                    training_reading = training_session.read_training(
                        map_idle, rescue=rescue_startup
                    )
                except (RecognizeError, AgentSelectionNotReady) as error:
                    logger.debug("进驻总览未确认训练室状态：%s", error)
                if (
                    not training_reading
                    and training_session.room == "train"
                    and room_index + 1 < len(ordered_rooms)
                    and ordered_rooms[room_index + 1] == "factory"
                    and facility_levels.get("factory") != 0
                ):
                    # 加工站就在训练室下方。先读完工作区再进房，避免重滑整页。
                    training_detail_pending = True
                    ordered_rooms.insert(room_index + 2, room)
                    continue
            while True:
                try:
                    if room == "train":
                        if not training_reading:
                            if session := getattr(self, "_overview", None):
                                session.leave()
                                self.op_data.overview_rooms.discard(room)
                            self.enter_room(room, max_attempts=1)
                        room_entered = True
                        _read_training_mood(
                            self, training_reading, rescue=rescue_startup
                        )
                    else:
                        enter_staffing_room(
                            self,
                            room,
                            allow_overview=room not in initial_trade_rooms,
                        )
                        room_entered = True
                        observed = self._read_room_mood(
                            room, force_mood=room in force_rooms
                        )
                        if (
                            initial_overview
                            and observed
                            and all(row.get("observed", True) for row in observed)
                        ):
                            # 让行后只复用驻员、岗位和实读时刻仍相同的房间。
                            self._startup_mood_observations[room] = (
                                self._room_mood_signature(room)
                            )
                        if room == "contact" and room not in (
                            getattr(self.task, "plan", None) or {}
                        ):
                            self._observe_office_refresh()
                    if initial_calculation:
                        self._initial_mood_room_observations.update(
                            op.name
                            for op in self.op_data.operators.values()
                            if op.current_room == room and op.time_stamp is not None
                        )
                    break
                except (MowerExit, DeviceRecoveryError):
                    raise
                except Exception as e:
                    if room == "train":
                        from arknights_mower.solvers.mastery_reader import RoomState

                        self.train_room_state = RoomState("unknown", read_failed=True)
                        logger.warning(f"训练室本次进房或读取失败，跳过本轮巡检：{e}")
                        self.last_train_mood_attempt = self._scheduler_now()
                        if session := active_overview(self, room):
                            session.leave()
                        self.back_to_infrastructure()
                        skip_room_exit = True
                        break
                    if (
                        initial_calculation
                        and room not in self.op_data.plan
                        and not room_entered
                    ):
                        logger.warning(
                            f"初始化设施{room}未建造或无法进入，保留未知状态：{e}"
                        )
                        self.back_to_infrastructure()
                        skip_room_exit = True
                        break
                    save_exception(e)
                    logger.exception(e)
                    if error_count > 3:
                        raise e
                    error_count += 1
                    if session := active_overview(self, room):
                        session.leave()
                    else:
                        self.back()
                    continue
            if not skip_room_exit and not active_overview(self, room):
                self.back()
            if (
                room == "train"
                and initial_observation
                and getattr(self.train_room_state, "slots_reliable", False) is True
            ):
                self._startup_mood_observations[room] = self._room_mood_signature(room)
            force_rooms.discard(room)
            if getattr(self, "_emergency_startup_pending", False):
                self._emergency_replan_releases()
                protect_priority_tasks(
                    self.tasks, op_data=getattr(self, "op_data", None)
                )
                self._emergency_save()

        if (
            initial_observation
            and (len(ordered_rooms) == priority_count or initial_overview)
            and self._yield_initial_mood_to_priority_task()
        ):
            return False

    def _is_startup_priority_task(self, task):
        return task.type == TaskTypes.RUN_ORDER or (
            config.conf.mastery_enabled
            and task.type in (TaskTypes.SKILL_UPGRADE, TaskTypes.SWAP_SUPPORT)
        )

    def _startup_priority_tasks(self):
        tasks = list(getattr(self, "tasks", ()))
        current = getattr(self, "task", None)
        if current is not None and all(task is not current for task in tasks):
            tasks.append(current)
        return [
            task
            for task in task_view(tasks, TaskScope.DISPATCH, self.op_data)
            if self._is_startup_priority_task(task)
        ]

    def _yield_initial_mood_to_priority_task(self):
        imminent_priority_task = any(
            task.time <= self._scheduler_now() + timedelta(minutes=1)
            for task in self._startup_priority_tasks()
        )
        if not imminent_priority_task:
            return False
        logger.info("跑单或训练换人临近，暂停初始化其余设施读取")
        self.back_to_infrastructure()
        return True

    def _read_room_mood(
        self,
        room,
        *,
        force_mood=False,
        strict_observation=False,
        pending_order=None,
        observed_facilities=None,
    ):
        """实读普通房间的驻员与心情，清除已离开房间的缓存驻员。"""
        if room == "recycle" and getattr(self, "_recycle_unavailable", False) is True:
            return
        observation = {} if pending_order is None else pending_order
        capture = (
            room.startswith("room_")
            and room not in (observed_facilities or ())
            and (
                self._product_switching_enabled()
                or getattr(self.op_data, "mood_calculation_enabled", False)
            )
        )
        with ExitStack() as observation_scope:
            observation_args = {}
            if capture:
                observation_args = {
                    "facility_observation": observation,
                    "facility_observation_scope": observation_scope,
                }
                if pending_order is not None:
                    observation_args["defer_trade_order"] = True
            try:
                mood_data = self.get_agent_from_room(
                    room,
                    list(range(_room_roster_size(self.op_data, room)))
                    if room in self.op_data.true_exhaust_room
                    else None,
                    **({"force_mood": True} if force_mood else {}),
                    **({"strict_observation": True} if strict_observation else {}),
                    **(
                        {"observed_facilities": observed_facilities}
                        if observed_facilities is not None
                        else {}
                    ),
                    **observation_args,
                )
            except BaseException:
                if observation:
                    self._log_facility_observation(
                        room,
                        observation,
                        "failed",
                        observation.get("failure_detail", "干员心情读取未完成"),
                    )
                raise
            if pending_order is None or not observation.get("order_pending"):
                self._log_room_mood(room, mood_data, observation=observation or None)
        return mood_data

    def _observe_office_refresh(self, *, staffing_changed=False):
        """驻员读取或换班结束后，从当前画面记录办公室刷新恢复信息。"""
        try:
            from arknights_mower.utils.recruitment_refresh import (
                save_refresh_observation,
            )
            from arknights_mower.utils.recruitment_refresh_reader import (
                read_office_refresh,
            )

            if self.detect_room() != "contact":
                return
            observation = read_office_refresh(self)
            if observation is not None:
                operators = self.op_data.get_current_room("contact", True)
                save_refresh_observation(
                    **observation,
                    operators=[name for name in operators if name]
                    if operators is not None
                    else None,
                    staffing_changed=staffing_changed,
                )
        except (MowerExit, DeviceRecoveryError):
            raise
        except Exception as exc:
            logger.warning("办公室刷新记录保存失败，继续原有任务：%s", exc)

    def _read_initial_card_mood(self):
        """初始化必须尝试有界选人页扫描，不选人或确认换班。"""
        required = getattr(self, "_initial_card_scan_required", False)
        self._initial_card_scan_required = False
        # 自动救急启动沿用其按需扫描约定；普通初始化和演算初始化仍由调用方
        # 固定尝试扫描，确保排班基线不会因临近任务而缺失。
        if (
            not required
            and not getattr(self.op_data, "mood_calculation_enabled", False)
            and not getattr(self, "defer_backup_plan_until_mood_read", False)
        ):
            if not config.conf.automatic_rescue_enable:
                return
            from arknights_mower.utils.emergency_plan import configured_rescue_names

            if not any(
                name not in self.op_data.dorm_mood_estimates
                for name in configured_rescue_names(config.rescue_plan)
            ):
                return
        self._scan_card_moods(initial=True)

    def _read_missing_calculated_moods(self):
        """候选缺少演算基线时补扫一次；相同缺项与位置不重复尝试。"""
        if (
            not getattr(self.op_data, "mood_calculation_enabled", False)
            or self._initial_mood_read_pending()
            or getattr(self, "_card_moods_scanned_this_run", False)
        ):
            return
        model = self.op_data.mood_model
        targets = set(self.op_data.operators) | {
            item.operator for item in config.conf.workshop_settings if item.enabled
        }
        missing = targets - model.moods.keys()
        if not missing:
            return
        observation = tuple(
            (
                name,
                model.observed.get(name),
                model.barriers.get(name),
                model.positions.get(name),
            )
            for name in sorted(missing)
        )
        if observation == getattr(self, "_missing_mood_scan_attempt", None):
            return
        self._scan_card_moods(missing_calculated=missing)
        if getattr(self, "_card_moods_scanned_this_run", False):
            self._missing_mood_scan_attempt = observation

    def _read_missing_workshop_moods(self, *, refresh=False):
        """加工前统一读取候选卡片；日常补读仅处理变化后的未知候选。"""
        if any(
            getattr(task, "workshop_restore", None)
            for task in getattr(self, "tasks", ())
        ):
            return
        from arknights_mower.utils.workshop_limits import workshop_candidate_mood

        if (
            getattr(self, "recog", None) is None
            or self._initial_mood_read_pending()
            or getattr(self, "_workshop_card_moods_scanned_this_run", False)
        ):
            return
        missing = {
            setting.operator
            for setting in config.conf.workshop_settings
            if setting.enabled
            and (
                refresh
                or workshop_candidate_mood(self.op_data, setting.operator) is None
                and (
                    not getattr(self.op_data, "mood_calculation_enabled", False)
                    or setting.operator not in self.op_data.mood_model.moods
                )
            )
        }
        if not missing:
            return

        def observation():
            from arknights_mower.utils.dorm_candidates import card_mood_estimate

            return tuple(
                (
                    name,
                    getattr(op := self.op_data.operators.get(name), "time_stamp", None),
                    getattr(op, "mood", None),
                    getattr(op, "current_room", ""),
                    getattr(op, "current_index", -1),
                    self.op_data.dorm_mood_estimates.get(name),
                    card_mood_estimate(self.op_data, name) is not None,
                )
                for name in sorted(missing)
                if workshop_candidate_mood(self.op_data, name) is None
            )

        if not refresh and observation() == getattr(
            self, "_missing_workshop_mood_scan_attempt", None
        ):
            return
        self._scan_card_moods(workshop=True)
        if getattr(self, "_workshop_card_moods_scanned_this_run", False):
            self._missing_workshop_mood_scan_attempt = observation()
            return True

    @staffing_batch
    @fixed_selection_profile
    def _scan_card_moods(
        self, *, missing_calculated=(), initial=False, workshop=False, mastery=False
    ):
        """升序扫描心情；临近任务阻止进入时返回 False，供依赖解除后继续。"""
        initial = initial or self._initial_mood_read_pending()
        # 启动恢复的离线调用可能只构造了排班数据而没有设备识别器；此时
        # 保留已恢复任务，待真实设备启动后再由完整初始化执行扫描。
        if getattr(self, "recog", None) is None:
            if initial:
                logger.info("初始化选人页心情扫描暂缓：设备识别器尚未就绪")
            return
        if (
            getattr(self.op_data, "mood_calculation_enabled", False)
            and not initial
            and not missing_calculated
            and not workshop
            and not mastery
        ):
            return
        if (
            not workshop
            and not mastery
            and getattr(self, "_card_moods_scanned_this_run", False)
        ):
            return

        room = (
            "factory"
            if workshop
            else next(
                (
                    room
                    for room, slots in self.op_data.plan.items()
                    if slots
                    and getattr(self.op_data, "facility_levels", {}).get(room) != 0
                    and not room.startswith("dorm")
                    and room not in ("train", "factory")
                ),
                None,
            )
        )
        session = getattr(self, "_overview", None)
        if initial and not workshop and not mastery and session and session.room:
            # 选人页的筛选范围与入口设施无关。训练室的两个选人页各有限制。
            if session.room != "train":
                room = session.room
        if room is None or getattr(self.op_data, "facility_levels", {}).get(room) == 0:
            if initial:
                logger.warning("初始化选人页心情扫描未执行：没有可进入的普通设施")
            return

        def can_continue():
            if not workshop and not mastery:
                return self.no_pending_task(1)
            deadline = self._scheduler_now() + timedelta(minutes=1)
            return not any(
                (not mastery or task is not getattr(self, "task", None))
                and task.time <= deadline
                and (mastery or task.type != TaskTypes.WORKSHOP or task.plan)
                for task in task_view(self.tasks, TaskScope.DISPATCH, self.op_data)
            )

        if not initial and not can_continue():
            return False
        if workshop:
            self._workshop_card_moods_scanned_this_run = True
        else:
            self._card_moods_scanned_this_run = True
        if initial:
            logger.info("开始初始化选人页心情扫描")
        known_calculated = (
            set(self.op_data.mood_model.moods)
            if (
                getattr(self.op_data, "mood_calculation_enabled", False) and not initial
            )
            else set()
        )
        protected = (
            getattr(self, "_initial_mood_room_observations", set())
            if initial
            else known_calculated
        )
        deadline = self._scheduler_monotonic() + 45
        estimates = self.op_data.dorm_mood_estimates
        scan_complete = False
        incomplete_reason = "未观测到满心情卡牌"
        unreadable_names = set()
        station_filter = None
        scan_names = set(agent_list)
        station_scope = "全部"
        protected_cards = set()
        refine = None
        if not workshop and not mastery:
            stationed = {
                name for name, op in self.op_data.operators.items() if op.current_room
            }
            # 已知驻员保留房间读数，首张绿色笑脸只为其余未见姓名推断心情。
            scan_names.difference_update(stationed)
            overview = (
                getattr(self, "_initial_overview_moods", None) if initial else None
            )
            if overview is None:
                station_scope = "未进驻"
            else:
                self._initial_overview_moods = None
                # 位置缓存不含漏读房间的驻员。满心情推断和旧心情都不能证明空闲。
                verified = getattr(self, "_initial_verified_rooms", set())
                self.op_data.unverified_idle.clear()
                if any(
                    room not in verified
                    and not room.startswith("gaming_")
                    and self.op_data.facility_levels.get(room) != 0
                    and not (
                        room == "recycle"
                        and getattr(self, "_recycle_unavailable", False)
                    )
                    for room in base_room_list
                ):
                    self.op_data.unverified_idle.update(scan_names)
                refine = {
                    name
                    for name, sample in overview.items()
                    if name in stationed
                    and (op := self.op_data.operators[name]).current_room != "train"
                    and sample == (op.current_room, op.current_index, op.time_stamp)
                }
                protected_cards = (protected | stationed) - refine
                protected = protected_cards
        finish_mood_calculation()
        try:
            if not session or not session.open_card_scan(room):
                if session and (
                    self._scheduler_monotonic() >= deadline
                    or (not initial and not can_continue())
                ):
                    incomplete_reason = "达到扫描时间上限或临近任务"
                    return
                self.enter_room(room, max_attempts=1)
                self.turn_on_room_detail(room)
                for _ in range(4):
                    if self.find("confirm_blue") is not None:
                        break
                    if self._scheduler_monotonic() >= deadline:
                        incomplete_reason = "进入选人页超过 45 秒上限"
                        return
                    self.tap((self.recog.w * 0.82, self.recog.h * 0.2))
                else:
                    raise AgentSelectionNotReady("未进入卡牌观测页，继续正常巡检")
            # 清除选人页暂选，避免原住客置顶的绿色卡片截断心情升序扫描。
            # 返回基建时取消此页，实际驻员不变。
            self.clear_agent_selection(room)
            self.swipe_left(1, "ALL")
            station_filter = self.agent_station_filter()
            self.agent_station_filter(station_scope)
            self.switch_arrange_order("心情", room, True, refresh=False)
            previous = None
            observation = None
            observed_names = set()
            for page_index in range(20):
                if self._scheduler_monotonic() >= deadline or (
                    not initial and not can_continue()
                ):
                    incomplete_reason = "达到扫描时间上限或临近任务"
                    break
                page = self.wait_for_agent_page(
                    before=previous, observation=observation
                )
                if previous is not None and self.same_agent_page(
                    page, previous, allow_unknown=True
                ):
                    incomplete_reason = "翻页后页面未变化"
                    break
                observed_at = self._scheduler_now()
                full_card = False
                for name, scope in page:
                    if agent_card_selected(self.recog.img, scope) is not False:
                        raise AgentSelectionNotReady(
                            "卡牌仍选中或边框不明，取消本轮心情预估"
                        )
                    first_observation = name not in observed_names
                    if name:
                        observed_names.add(name)
                    mood = estimate_agent_mood(self.recog.img, scope)
                    accept = name and name not in protected_cards
                    if accept and refine is not None and name not in refine:
                        accept = idle_card_confirmed(self.recog.img, scope)
                        if not accept:
                            self.op_data.unverified_idle.add(name)
                    if accept:
                        if station_scope == "未进驻" or refine is not None:
                            self.op_data.unverified_idle.discard(name)
                        if mood is None:
                            unreadable_names.add(name)
                            if first_observation:
                                if not getattr(
                                    self.op_data, "mood_calculation_enabled", False
                                ):
                                    estimates.pop(name, None)
                        else:
                            unreadable_names.discard(name)
                            estimates[name] = (mood, observed_at)
                            if (
                                getattr(self.op_data, "mood_calculation_enabled", False)
                                and name not in protected
                            ):
                                self.op_data.mood_model.observe(name, mood, observed_at)
                    if mood == 24:
                        # 心情升序首次出现绿色后，其余姓名只获得短期满值预估。
                        # 绿色之前已观测但不可读的卡牌不被默认值覆盖。
                        estimates.update(
                            (candidate, (24, observed_at, False))
                            for candidate in scan_names
                            if candidate not in observed_names
                        )
                        if getattr(self.op_data, "mood_calculation_enabled", False):
                            for candidate in scan_names:
                                if (
                                    candidate not in observed_names
                                    and candidate not in protected
                                ):
                                    self.op_data.mood_model.observe(
                                        candidate, 24, observed_at
                                    )
                        full_card = True
                        scan_complete = True
                        logger.info(
                            "心情升序遇到绿色笑脸，停止翻页，其余筛选范围内干员按 24 预估"
                        )
                        break
                if (
                    full_card
                    or page_index == 19
                    or self._scheduler_monotonic() >= deadline
                ):
                    if not full_card:
                        incomplete_reason = "达到 20 页或 45 秒扫描上限"
                    break
                previous = page
                _, observation = self.swipe_agent_page(
                    page, "心情升序扫描", return_page=True
                )
        except (
            MowerExit,
            DeviceRecoveryError,
            SharedADBError,
            ConnectionError,
            ConnectionAbortedError,
        ):
            raise
        except Exception as e:
            incomplete_reason = str(e)
            logger.warning(f"卡牌心情预估未完成，继续正常巡检：{e}")
        finally:
            if initial and unreadable_names:
                logger.warning(
                    "初始化选人页有 %s 名干员心情无法识别，未使用满值预估覆盖",
                    len(unreadable_names),
                )
            if initial and not scan_complete:
                logger.warning(
                    "初始化选人页心情扫描未完成：%s；保留已取得的观测，其余保持未知",
                    incomplete_reason,
                )
            self._recovery_plan_dirty = True
            try:
                if station_filter is not None:
                    self.agent_station_filter(station_filter)
            finally:
                self.back_to_infrastructure()
