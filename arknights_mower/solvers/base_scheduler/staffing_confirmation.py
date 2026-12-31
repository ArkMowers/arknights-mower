from contextlib import ExitStack, contextmanager
from datetime import timedelta

from arknights_mower.solvers.base_mixin import (
    AgentSelectionNotReady,
    AgentSelectionPageChanged,
    RoomEntryUnconfirmed,
)
from arknights_mower.solvers.record import save_current_state
from arknights_mower.solvers.staffing_overview import active_overview
from arknights_mower.utils import config
from arknights_mower.utils.calculated_mood import finish_mood_calculation
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.log import logger
from arknights_mower.utils.operation_timing import timed_step
from arknights_mower.utils.recognize import RecognizeError, Scene
from arknights_mower.utils.run_order_network import (
    run_order_buffer_seconds,
    run_order_entry_seconds,
    run_order_network_allowance,
)
from arknights_mower.utils.scheduler_task import TaskTypes
from arknights_mower.utils.solver import ObservationTimeout
from arknights_mower.utils.staffing_overview import overview_tab
from arknights_mower.utils.task_presentation import facility_label


class RunOrderConfirmationUnresolved(RecognizeError):
    """换人提交仍未核实，保留原任务的原班恢复责任。"""

    def __init__(self, room):
        super().__init__(f"干员确认结果仍未确定：{room}，等待新的驻员观测")
        self.room = room


class StaffingConfirmationMixin:
    """提交换班、培训室和跑单选人，核实确认结果并维护跑单等待期限。"""

    def _same_run_order_restoration(self, room, target):
        pending = getattr(self.task, "run_order_confirmation_pending", None)
        return bool(
            pending
            and pending["room"] == room
            and pending["restoring"]
            and getattr(self.task, "run_order_restore_pending", False)
            and pending["target"]
            == target
            == getattr(self.task, "run_order_original_roster", {}).get(room)
        )

    def _prepare_run_order_confirmation(self, room, target):
        if room.startswith("dorm"):
            return
        if pending := getattr(self.task, "run_order_confirmation_pending", None):
            if pending["exhausted"] and self._same_run_order_restoration(room, target):
                # 相同原班沿用已耗尽的提交期限；重选不增加观察时间。
                return
            raise RunOrderConfirmationUnresolved(room)
        allowance = run_order_network_allowance(self.task, config.conf)
        if (
            not getattr(config.conf, "run_order_network_adaptive", False)
            or allowance <= 0
            or self._emergency_frozen()
        ):
            return
        self.task.run_order_confirmation_pending = {
            "room": room,
            "target": list(target),
            "restoring": list(target)
            == getattr(self.task, "run_order_original_roster", {}).get(room),
            "allowance": allowance,
            "submitted": False,
            "expires_at": None,
            "exhausted": False,
        }

    def _run_order_confirmation_deadline(self, *, start=False):
        pending = self.task.run_order_confirmation_pending
        if pending["expires_at"] is None:
            if not start:
                return None
            pending["expires_at"] = self._scheduler_now() + timedelta(
                seconds=pending["allowance"]
            )
            recovery = getattr(self.task, "confirmation_recovery_rooms", {})
            recovery[pending["room"]] = "consumed"
            self.task.confirmation_recovery_rooms = recovery
            # 单调期限只保存在本次进程，存档仅保存绝对时间与未决责任。
            self._run_order_confirmation_clock = (
                pending,
                self._scheduler_monotonic() + pending["allowance"],
            )
            try:
                if save_current_state() is False:
                    raise RecognizeError("无法保存干员确认观察期限，保留原任务")
            except BaseException:
                pending["exhausted"] = True
                raise
            logger.info(
                "%s 干员确认结果尚未核实，追加最多%s秒观察，页面变化不重新计时",
                pending["room"],
                f"{pending['allowance']:g}",
            )
        clock = self.__dict__.get("_run_order_confirmation_clock")
        if clock is None or clock[0] is not pending:
            remaining = max(
                0,
                min(
                    pending["allowance"],
                    (pending["expires_at"] - self._scheduler_now()).total_seconds(),
                ),
            )
            clock = (pending, self._scheduler_monotonic() + remaining)
            self._run_order_confirmation_clock = clock
        return clock[1]

    @contextmanager
    def _run_order_confirmation_observation(self):
        pending = self.task.run_order_confirmation_pending
        deadline = self._run_order_confirmation_deadline(start=True)
        try:
            if pending["exhausted"] or self._scheduler_monotonic() >= deadline:
                raise ObservationTimeout("干员确认观察已超时")
            with self.observation_deadline(deadline):
                yield deadline
        except ObservationTimeout as exc:
            pending["exhausted"] = True
            raise RunOrderConfirmationUnresolved(pending["room"]) from exc

    def _observe_run_order_confirmation(
        self, room, template, observation, *, submitted_insertion
    ):
        pending = getattr(self.task, "run_order_confirmation_pending", None)
        if (
            not pending
            and submitted_insertion
            and template == "confirm_blue"
            and self.task.type == TaskTypes.RUN_ORDER
            and self.task.meta_data == room
            and not self.task.adjusted
            and config.conf.run_order_buffer_time > 0
            and getattr(self.task, "run_order_restore_pending", False)
        ):
            # 选人页可能晚于实际换入才消失。回房后由安排流程实读全部岗位，再决定能否继续收单。
            self._return_from_run_order_selection(room, observation)
            return True
        if not pending or not pending["submitted"] or pending["room"] != room:
            return False
        deadline = observation.enter_context(self._run_order_confirmation_observation())
        while True:
            remaining = deadline - self._scheduler_monotonic()
            if remaining <= 0:
                raise ObservationTimeout("干员确认观察已超时")
            if self.find("connecting"):
                if not self.waiting_solver(restart_on_timeout=False):
                    raise ObservationTimeout("干员确认联网观察已超时")
                continue
            if any(
                self.find(other, score=0.9)
                for other in ("confirm_blue", "confirm_train", "arrange_confirm")
                if other != template
            ) or self.find("room_detail"):
                return True
            if self.find(template, score=0.9):
                if template == "confirm_blue" and room.startswith("room_"):
                    self._return_from_run_order_selection(
                        room, observation, deadline=deadline
                    )
                else:
                    self.back(interval=min(0.2, remaining))
                return True
            self.sleep(
                min(self.performance_profile.screenshot_interval / 1000, remaining)
            )

    def _verify_run_order_confirmation(self, room, current, target):
        pending = getattr(self.task, "run_order_confirmation_pending", None)
        if not pending or pending["room"] != room:
            return current
        if not pending["submitted"]:
            self.task.__dict__.pop("run_order_confirmation_pending", None)
            return current

        def confirmed(rows):
            return (
                len(rows) == len(pending["target"])
                and all(item.get("observed", True) for item in rows)
                and [item["agent"] for item in rows] == pending["target"]
            )

        if not confirmed(current):
            try:
                with self._run_order_confirmation_observation() as deadline:
                    while not confirmed(current):
                        remaining = deadline - self._scheduler_monotonic()
                        if remaining <= 0:
                            raise ObservationTimeout("干员确认观察已超时")
                        self.sleep(
                            min(
                                self.performance_profile.screenshot_interval / 1000,
                                remaining,
                            )
                        )
                        # 后续联网或实读中断时，不能用上一帧的完整名单授权重选。
                        current = []
                        if self.find("connecting"):
                            if not self.waiting_solver(restart_on_timeout=False):
                                raise ObservationTimeout("干员确认联网观察已超时")
                        current = self.get_agent_from_room(room)
            except RunOrderConfirmationUnresolved:
                names = [row.get("agent") for row in current]
                named = [name for name in names if name]
                if (
                    self._same_run_order_restoration(room, target)
                    and len(current) == len(target)
                    and all(row.get("observed", True) for row in current)
                    and all(isinstance(name, str) for name in names)
                    and not any(name in ("Free", "Current") for name in named)
                    and len(named) == len(set(named))
                    and self.find("room_detail")
                ):
                    # 完整实读已知未恢复时，交回房间原有的有限重选。
                    # 同一原班的迟到提交不改变目标；旧换入和未知读数仍等待。
                    return current
                raise
        self.task.__dict__.pop("run_order_confirmation_pending", None)
        self.__dict__.pop("_run_order_confirmation_clock", None)
        agents = [item["agent"] for item in current if item["agent"]]
        names = "、".join(f"[[operator:{name}]]" for name in agents)
        label = facility_label(room, self.op_data)
        message = (
            f"已确认 {names} 进驻 {label}" if agents else f"已确认 {label} 无人进驻"
        )
        logger.info(message, extra={"log_room": room, "log_agents": agents})
        return current

    @contextmanager
    def _read_run_order_confirmation(self):
        pending = getattr(self.task, "run_order_confirmation_pending", None)
        if pending and pending["expires_at"] is not None and not pending["exhausted"]:
            with self._run_order_confirmation_observation():
                yield
        else:
            yield

    def _selection_frame_current(self, frame, image):
        return (
            frame.is_current(self, image)
            and self.task.type in (TaskTypes.SHIFT_ON, TaskTypes.SHIFT_OFF)
            and self._is_ordinary_facility_arrangement(self.task)
            and not self.low_frame_rate_mode
            and self._scheduler_now() - frame.capture_started_at
            < timedelta(milliseconds=self.performance_profile.screenshot_interval)
        )

    def _verified_selection_button(self, room, frame):
        """核对名单后，首次输入前再检查前台、按钮和画面时效。"""
        image, frame.image = frame.image, None
        if (
            frame.room != room
            or not self._selection_frame_current(frame, image)
            or self.recog.check_current_focus() is not False
            or not frame.is_current(self, image)
        ):
            return None
        resource, pos = self._stationary_selection_button()
        if (
            resource != "confirm_blue"
            or self.find("double_confirm/main")
            or self.find("arrange_confirm")
            or not self._selection_frame_current(frame, image)
        ):
            return None
        return pos, image

    @timed_step("confirm")
    def tap_confirm(
        self, room, new_plan=None, *, training_slot=None, selection_frame=None
    ):
        try:
            with ExitStack() as observation:
                return self._tap_confirm(
                    room, new_plan, observation, training_slot, selection_frame
                )
        except RunOrderConfirmationUnresolved:
            # 追加观察已结束，沿用一次正常退页实读；不再获得额外等待。
            if self.find("room_detail"):
                if (
                    self.task.type == TaskTypes.RUN_ORDER
                    and room.startswith("room_")
                    and (self.detect_room() != room or self.find("double_confirm/main"))
                ):
                    raise
                return
            scene = self.scene()
            if (
                self.task.type == TaskTypes.RUN_ORDER
                and room.startswith("room_")
                and scene in (Scene.INFRA_ARRANGE_ORDER, Scene.RIIC_OPERATOR_SELECT)
                and not self.find("double_confirm/main")
                and not getattr(observation, "room_return_attempted", False)
            ):
                deadline = (
                    self._scheduler_monotonic()
                    + self.performance_profile.transition_timeout
                )
                self.back(interval=0.2)
                if self._wait_for_run_order_room_or_confirmation(room, deadline):
                    return
            if scene == Scene.INFRA_ARRANGE:
                self.back(interval=0.2)
                return
            raise

    def _tap_confirm(
        self, room, new_plan, observation, training_slot=None, selection_frame=None
    ):
        if new_plan is None:
            new_plan = {}
        if selection_frame is None or training_slot is not None:
            self.recog.update()
        elif config.stop_mower.is_set():
            raise MowerExit
        self._validate_coordination_commit()
        finish_mood_calculation()
        verified_button = None
        if selection_frame is not None and training_slot is None:
            verified_button = self._verified_selection_button(room, selection_frame)
            if verified_button is None:
                self.recog.update()
        if (
            self.task.type == TaskTypes.RUN_ORDER
            and not self.task.adjusted
            and room in self.op_data.run_order_rooms
            and self.task.meta_data
            and len(new_plan) == 1
            and config.conf.run_order_buffer_time > 0
        ):
            confirm_at = self._run_order_confirm_at()
            wait_confirm = (confirm_at - self._scheduler_now()).total_seconds()
            if wait_confirm > 0:
                logger.info(f"等待跑单 {wait_confirm:.1f} 秒")
                if getattr(self.task, "run_order_restore_pending", False):
                    # 只有尚未点过确认的暂选可以在重启后续跑。
                    self.task.run_order_waiting = (
                        room,
                        confirm_at
                        + timedelta(
                            seconds=run_order_buffer_seconds(self.task, config.conf)
                        ),
                    )
                    if save_current_state() is False:
                        logger.warning("未能保存跑单等待状态，继续本轮跑单")
                    wait_confirm = max(
                        0, (confirm_at - self._scheduler_now()).total_seconds()
                    )
                try:
                    self._wait_for_run_order_selection(room, wait_confirm)
                except MowerExit:
                    raise
                except BaseException:
                    self.task.__dict__.pop("run_order_waiting", None)
                    raise
        templates = ("confirm_blue", "confirm_train", "arrange_confirm")
        if training_slot is not None:
            templates = (templates[training_slot], "arrange_confirm")
        elif active_overview(self, room):
            templates = ("confirm_blue", "arrange_confirm")
        confirmed_at = None
        for template in templates:
            verify_slot = training_slot is not None and template != "arrange_confirm"
            clicks = 0
            retry_ready = False
            submission_observed = False
            for _ in range(12):
                if self.find("connecting"):
                    verified_button = None
                    retry_ready = False
                    submission_observed = clicks > 0
                    wait_options = {}
                    if clicks and self.task.type != TaskTypes.RUN_ORDER:
                        profile = self.performance_profile
                        wait_options["first_check"] = max(
                            profile.poll_interval, profile.screenshot_interval / 1000
                        )
                    if not self.waiting_solver(**wait_options):
                        # 联网超时已重启游戏；先完成登录，调用方再实读驻员。
                        self.back_to_infrastructure()
                        raise RecognizeError("干员确认联网等待超时，返回房间重试")
                overview = active_overview(self, room)
                if clicks and overview and overview_tab(self.recog.img):
                    # 先交回总览核对驻员，不能在已返回的画面上补点或退页。
                    return confirmed_at
                verified_image = None
                if verified_button is not None:
                    pos, verified_image = verified_button
                    verified_button = None
                elif verify_slot and not clicks:
                    pos = self._require_training_selection(training_slot)
                elif (
                    clicks
                    and template != "arrange_confirm"
                    and (overview or verify_slot)
                ):
                    # 补点只核对当前帧。按钮淡出时沿用外层等待，继续观察总览和二次确认。
                    resource, pos = self._stationary_selection_button()
                    if resource != template:
                        pos = None
                    elif self.find("arrange_confirm"):
                        break
                else:
                    pos = (
                        self.find(template, score=0.9)
                        if clicks
                        else self.find(template)
                    )
                if pos is None:
                    if not clicks:
                        break
                    # 总览换班二次确认后，选人页按钮可能短暂重现。继续等总览，不能提前读驻员。
                    if not (template == "arrange_confirm" and overview) and any(
                        self.find(destination)
                        for destination in templates
                        if destination != template
                    ):
                        break
                    if (
                        self.task.type == TaskTypes.RUN_ORDER
                        and room.startswith("room_")
                        and self.scene() == Scene.INFRA_MAIN
                    ):
                        self._return_from_run_order_selection(room, observation)
                        break
                    if any(
                        self.find(destination)
                        for destination in (
                            "room_detail",
                            "arrange_check_in",
                            "arrange_check_in_small",
                            "arrange_check_in_on",
                            "recycle/dashboard",
                        )
                    ):
                        return confirmed_at
                    # 按钮消失但目标页尚未出现也是过渡帧，不能漏掉迟到的二次确认。
                    retry_ready = False
                    self.sleep(0.2)
                    continue
                if submission_observed:
                    if (
                        self.task.type == TaskTypes.RUN_ORDER
                        and template == "confirm_blue"
                        and room.startswith("room_")
                    ):
                        self._return_from_run_order_selection(room, observation)
                    else:
                        self.back(interval=0.2)
                    break
                if clicks and not retry_ready:
                    # 可能仍是点击前的旧帧；再观察一次才判断点击未生效。
                    retry_ready = True
                    self.sleep(0.2)
                    continue
                if clicks >= 4:
                    if self._observe_run_order_confirmation(
                        room,
                        template,
                        observation,
                        submitted_insertion=room in new_plan,
                    ):
                        break
                    raise RecognizeError("干员确认点击未生效，返回房间重试")
                if verify_slot and clicks:
                    self.require_agent_selection_page()
                target = (
                    (self.recog.w // 3 * 2, self.recog.h - 10)
                    if template == "arrange_confirm"
                    else pos
                )
                # 首次提交前撤销可续跑标记，复用换班或联网确认的存档。
                waiting = self.task.__dict__.pop("run_order_waiting", None)
                pending = getattr(self.task, "run_order_confirmation_pending", None)
                if (
                    getattr(self.op_data, "mood_calculation_enabled", False)
                    or getattr(self.task, "exhaust_support", False)
                ) and not getattr(self.task, "mood_physical_started", False):
                    self._validate_coordination_commit()
                    finish_mood_calculation()
                    retained = getattr(self.task, "execution_retained", False)
                    self.task.mood_physical_started = True
                    self.task.execution_retained = True
                    try:
                        if save_current_state() is False:
                            raise RecognizeError("无法保存换班执行状态，取消首次提交")
                    except BaseException:
                        self.task.mood_physical_started = False
                        self.task.execution_retained = retained
                        raise
                    if verified_image is not None and self._selection_frame_current(
                        selection_frame, verified_image
                    ):
                        # 存档期间可能切出游戏。恢复前台会清空旧帧，点击前再核对耗时。
                        self.recog.check_current_focus()
                elif waiting and not pending and save_current_state() is False:
                    raise RecognizeError("无法保存跑单确认提交状态，取消本次提交")
                if pending and not pending["submitted"]:
                    pending["submitted"] = True
                    try:
                        if save_current_state() is False:
                            raise RecognizeError(
                                "无法保存干员确认提交状态，取消本次提交"
                            )
                    except BaseException:
                        pending["submitted"] = False
                        raise
                # 首次提交前的存档可能耗尽截图间隔。保留已写入的状态，重新定位按钮。
                if verified_image is not None and not self._selection_frame_current(
                    selection_frame, verified_image
                ):
                    self.recog.update()
                    continue
                confirmed_at = self._scheduler_now()
                self.tap(target, interval=0.2)
                clicks += 1
                retry_ready = False
            else:
                if self._observe_run_order_confirmation(
                    room,
                    template,
                    observation,
                    submitted_insertion=clicks > 0 and room in new_plan,
                ):
                    continue
                raise RecognizeError("干员确认画面仍未稳定，返回房间重试")
        return confirmed_at

    def _return_from_run_order_selection(self, room, observation, *, deadline=None):
        if self.find("arrange_confirm"):
            return
        observation.room_return_attempted = True
        timeout = self.performance_profile.transition_timeout
        for attempt in range(2):
            started = self._scheduler_monotonic()
            transition_deadline = started + timeout
            if deadline is not None:
                transition_deadline = min(deadline, transition_deadline)
                if transition_deadline <= started:
                    break
            if (
                self.scene() in (Scene.INFRA_ARRANGE_ORDER, Scene.RIIC_OPERATOR_SELECT)
                and self.find("confirm_blue", score=0.9)
                and not self.find("double_confirm/main")
            ):
                self.back(interval=min(0.2, transition_deadline - started))
            if self._wait_for_run_order_room_or_confirmation(room, transition_deadline):
                return
            if (
                attempt
                or self.scene()
                not in (Scene.INFRA_ARRANGE_ORDER, Scene.RIIC_OPERATOR_SELECT)
                or not self.find("confirm_blue", score=0.9)
                or self.find("confirm")
                or self.find("double_confirm/main")
            ):
                break

        pending = getattr(self.task, "run_order_confirmation_pending", None)
        if (
            deadline is None
            and pending
            and pending["room"] == room
            and pending["submitted"]
            and not pending["exhausted"]
        ):
            deadline = observation.enter_context(
                self._run_order_confirmation_observation()
            )
        if deadline is not None:
            if self._wait_for_run_order_room_or_confirmation(room, deadline):
                return
            raise ObservationTimeout("提交换人后回房超时")
        raise RecognizeError(f"提交换人后未确认回到{self.translate_room(room)}")

    def _wait_for_run_order_room_or_confirmation(self, room, deadline):
        poll_interval = self.performance_profile.poll_interval
        reentered = False
        while True:
            self._observation_remaining()
            scene = self.scene()
            if scene != Scene.CONNECTING and (
                self.find("arrange_confirm")
                or (
                    scene == Scene.INFRA_DETAILS
                    and self.detect_room() == room
                    and not self.find("double_confirm/main")
                )
            ):
                return self._scheduler_monotonic() <= deadline
            remaining = deadline - self._scheduler_monotonic()
            if remaining <= 0:
                return False
            if (
                not reentered
                and scene == Scene.INFRA_MAIN
                and self.find("control_central")
                and not self.find("double_confirm/main")
            ):
                reentered = True
                try:
                    with self.observation_deadline(deadline):
                        self.enter_room(room, max_attempts=1)
                except ObservationTimeout:
                    self._observation_remaining()
                    return False
                except RoomEntryUnconfirmed:
                    # 进房画面仍可能迟到，沿用本次返回的剩余观察时间。
                    pass
                continue
            if scene == Scene.CONNECTING:
                try:
                    with self.observation_deadline(deadline):
                        if self.waiting_solver(restart_on_timeout=False):
                            continue
                except ObservationTimeout:
                    self._observation_remaining()
                return False
            self.sleep(min(poll_interval, remaining))

    def _run_order_confirm_at(self):
        task = self.task
        start = getattr(task, "run_order_calibrated_time", task.time)
        return start + timedelta(
            seconds=run_order_entry_seconds(task, config.conf)
            - run_order_buffer_seconds(task, config.conf)
        )

    def _run_order_selection_matches(self, target, *, periodic):
        # 卡片显示顺序不代表进驻顺序。多人跑单按卡片上的岗位序号核对。
        slots = {}
        options = {"ordered": False, "slot_numbers": slots} if len(target) > 1 else {}
        if periodic:
            # 即使联网只出现在名单读取的某一帧，也要按中断恢复核对全部岗位。
            options["interrupt_on_connecting"] = True
        actual = self.wait_for_arranged_agents(target, quick_check=True, **options)
        if actual is None:
            return False
        if len(target) <= 1:
            return True
        # 原页复核只在读到错位时重选。中断后须重新确认全部岗位。
        return all(
            slots.get(name, index if periodic else None) == index
            for index, name in enumerate(target, 1)
        )

    def _wait_for_run_order_selection(self, room, seconds):
        started = self._scheduler_monotonic()
        ready_at = started + seconds
        recheck_interval = 60
        recheck_at = started + recheck_interval
        retry_by = None
        profile = self.performance_profile
        # 截图均值只用于安排确认前的取图，不改变确认时刻。
        capture = min(profile.transition_timeout, (config.screenshot_avg or 0) / 1000)
        selection = (Scene.INFRA_ARRANGE_ORDER, Scene.RIIC_OPERATOR_SELECT)
        transition = (Scene.CONNECTING, Scene.LOADING, Scene.UNKNOWN, Scene.UNDEFINED)
        deadline = None
        while True:
            scene = self.scene()
            if (
                scene in selection
                and self.find("confirm_blue")
                and not self.find("double_confirm/main")
                and not self.find("arrange_confirm")
            ):
                now = self._scheduler_monotonic()
                # 长时间停在选人页时每分钟复核一次，临近确认不再主动发起复核。
                if retry_by is not None and now >= retry_by:
                    retry_by = None
                    recheck_at = now + recheck_interval
                check_by = retry_by or now + 3 * profile.transition_timeout
                periodic = (
                    deadline is None and now >= recheck_at and check_by < ready_at
                )
                if periodic or deadline is not None:
                    with self.observation_deadline(check_by if periodic else deadline):
                        target = [name for name in self.task.plan[room] if name]
                        try:
                            self.require_agent_selection_page()
                            matches = self._run_order_selection_matches(
                                target, periodic=periodic
                            )
                        except (AgentSelectionNotReady, ObservationTimeout) as error:
                            if not periodic:
                                raise
                            if isinstance(error, AgentSelectionPageChanged):
                                deadline = check_by
                                network_scenes = {Scene.CONNECTING, Scene.LOADING}
                                retry_by = None
                            elif (
                                retry_by is None
                                and self._scheduler_monotonic() < check_by
                            ):
                                # 原页名单暂时不稳，在本轮期限内再读一次。
                                retry_by = check_by
                            else:
                                # 两次都没读稳，保留暂选名单，按原时刻等待确认。
                                retry_by = None
                                recheck_at = (
                                    self._scheduler_monotonic() + recheck_interval
                                )
                            self.recog.update()
                            continue
                        if not matches:
                            self.choose_agent(
                                self.task.plan[room], room, fast_mode=False
                            )
                    deadline = None
                    retry_by = None
                    recheck_at = self._scheduler_monotonic() + recheck_interval
                    if periodic and matches:
                        # 复核耗时计入本轮等待，避免错过确认前的取图时刻。
                        pause = (
                            min(now + 3, ready_at - capture)
                            - self._scheduler_monotonic()
                        )
                        if pause > 0:
                            self.sleep(pause)
                    continue
                remaining = ready_at - now
                if remaining <= 0:
                    return
                # 仅在选人页仍符合预期且尚未到确认时刻时，刷新同场景计时。
                self.recog.last_scene_time = self._scheduler_now()
                # 核对提前结束时，等到确认时刻再取新帧，避免按旧画面点击。
                if remaining > capture:
                    remaining -= capture
                self.sleep(min(3, remaining))
                continue

            if deadline is None:
                # 离开选人页或实际遇到联网遮罩后，恢复时必须确认全部岗位。
                deadline = retry_by or min(
                    ready_at
                    + min(
                        profile.transition_timeout,
                        run_order_buffer_seconds(self.task, config.conf) / 2,
                    ),
                    self._scheduler_monotonic() + 3 * profile.transition_timeout,
                )
                retry_by = None
                network_scenes = {Scene.CONNECTING, Scene.LOADING}
                logger.info("%s 跑单确认前选人页已变化，恢复暂选名单", room)
            if scene in network_scenes:
                deadline = self._wait_for_run_order_network(
                    scene, deadline, network_scenes
                )
                continue
            if scene in transition or scene in selection:
                with self.observation_deadline(deadline):
                    self.sleep(profile.poll_interval)
                continue
            deadline = self._reach_run_order_trade_page(
                room, order_list=False, deadline=deadline, network_scenes=network_scenes
            )
            with self.observation_deadline(deadline):
                self.turn_on_room_detail(room)
                self._open_room_selection(room)
                self.choose_agent(
                    self.task.plan[room], room, fast_mode=False, fresh_room_entry=True
                )
            deadline = None
            recheck_at = self._scheduler_monotonic() + recheck_interval
