import re
from contextlib import nullcontext
from datetime import datetime, timedelta
from typing import Optional

import cv2

from arknights_mower.data import base_room_list
from arknights_mower.solvers.base_mixin import (
    RoomEntryUnconfirmed,
)
from arknights_mower.solvers.base_scheduler.order_planning import (
    DRONE_RESERVE_REACHED,
    ORDER_BACK_FAILURE,
    ORDER_MAP_RETURN_FAILURE,
    ORDER_PAGE_ENTRY_FAILURE,
    ORDER_RETURN_NETWORK_TIMEOUT,
    ORDER_ROOM_EXIT_FAILURE,
    OrderReturnUnresolved,
)
from arknights_mower.utils import config
from arknights_mower.utils import typealias as tp
from arknights_mower.utils.calculated_mood import finish_mood_calculation
from arknights_mower.utils.csleep import csleep
from arknights_mower.utils.device.application import RECOVERABLE_DEVICE_ERRORS
from arknights_mower.utils.device.io_budget import io_timeout
from arknights_mower.utils.device.recovery import (
    input_reconciliation_scope,
    wait_for_recovery,
)
from arknights_mower.utils.device.touch_backend import TouchFailure
from arknights_mower.utils.log import log_parent_context, logger
from arknights_mower.utils.operation_timing import timed_step
from arknights_mower.utils.recognize import RecognizeError, Scene
from arknights_mower.utils.scheduler_task import TaskTypes, find_next_task
from arknights_mower.utils.solver import ObservationTimeout
from arknights_mower.utils.task_presentation import facility_label

ORDER_RETURN_LOGIN_SCENES = (
    Scene.LOGIN_START,
    Scene.LOGIN_MAIN,
    Scene.LOGIN_QUICKLY,
    Scene.LOGIN_INPUT,
    Scene.LOGIN_BILIBILI,
    Scene.LOGIN_CAPTCHA,
    Scene.LOGIN_CANCELLED,
)


class OrderExecutionMixin:
    """读取和调整订单，处理进出贸易站、联网等待与收单。"""

    def _run_order_time_region(self):
        """跑单剩余时间的双端坐标（三处调用点曾各自复制，UI 调整只改这里）。"""
        return (
            (int(self.recog.w * 650 / 2496), int(self.recog.h * 660 / 1404)),
            (int(self.recog.w * 815 / 2496), int(self.recog.h * 710 / 1404)),
        )

    @timed_step("order_navigation")
    def _wait_drone_interface(
        self,
        interval=0.2,
        accelerate_template=None,
        page_template=None,
        *,
        retry_after=0,
    ):
        """等待进入订单或制造详情界面。

        ``accelerate_template`` 用于贸易站专属流程；未指定时制造站/贸易站任一
        加速按钮都视为成功。``page_template`` 用于没有加速按钮的空订单页面，
        且仅在已点击页面入口后才接受，避免把设施信息遮罩后的背景误判为成功。
        """
        templates = (
            (accelerate_template,)
            if accelerate_template is not None
            else ("manufacture_accelerate", "bill_accelerate")
        )
        deadline = None
        if page_template == "order_label" and retry_after:
            # 关闭进驻面板和打开订单页共用期限。基线无反馈时，五次点击各用
            # 1 秒等待和 0.2 秒补读，最多等待 6 秒。
            budget = min(2 * self.performance_profile.transition_timeout, 6.0)
            deadline = self._scheduler_monotonic() + budget
            retry_after = min(retry_after, budget / 2)
        observation = (
            self.observation_deadline(deadline)
            if deadline is not None
            else nullcontext()
        )
        failure = ORDER_PAGE_ENTRY_FAILURE
        try:
            with observation:
                pending = None
                retry_ready = False
                retry_at = 0
                attempts_left = 10
                while attempts_left:
                    if self.find("connecting"):
                        attempts_left -= 1
                        retry_ready = False
                        self.sleep()
                        continue
                    if any(self.find(template) is not None for template in templates):
                        return
                    close = self.find("arrange_check_in_on")
                    action = "close_detail" if close is not None else "open_order"
                    if (
                        page_template is not None
                        and pending == "open_order"
                        and self.find(page_template) is not None
                    ):
                        return
                    if (
                        pending == action
                        and (remaining := retry_at - self._scheduler_monotonic()) > 0
                    ):
                        retry_ready = True
                        self.sleep(min(0.2, remaining))
                        continue
                    attempts_left -= 1
                    if pending == action and not retry_ready:
                        # 等上次点击的反馈；旧面板仍在时先换帧，不连续戳同一入口。
                        retry_ready = True
                        self.sleep(0.2)
                        continue
                    retry_at = self._scheduler_monotonic() + retry_after
                    self.tap(
                        close
                        if close is not None
                        else (self.recog.w * 0.05, self.recog.h * 0.95),
                        interval=interval,
                    )
                    pending, retry_ready = action, False
                # 最后一次点击之后也要读到结果，再交回原有房间恢复流程。
                ready = any(self.find(template) is not None for template in templates)
                if page_template is not None and pending == "open_order":
                    ready = ready or self.find(page_template) is not None
                if not self.find("connecting") and ready:
                    return
        except ObservationTimeout as error:
            if deadline is None or self._scheduler_monotonic() < deadline:
                raise
            raise RecognizeError(failure) from error
        raise RecognizeError(failure)

    def get_run_order_time(self, room, *, read_mood=False) -> datetime | None:
        """读取跑单时刻；展示仅从实际订单页开始，不替代任务执行结果。"""
        request = getattr(self, "_order_read_log_request", None)
        cohort = request[1] if request is not None and request[0] == room else None
        if cohort is None:
            cohort = {
                "id": None,
                "after_switch": False,
                "rooms": [
                    {
                        "room": room,
                        "label": facility_label(room, self.op_data),
                        "status": "pending",
                    }
                ],
            }
        previous = getattr(self, "_active_order_read_log", None)
        self._active_order_read_log = cohort
        scope = (
            log_parent_context({"type": "order-read", "id": cohort["id"]})
            if cohort["id"] is not None
            else nullcontext()
        )
        try:
            with scope:
                return self._read_run_order_time(room, read_mood=read_mood)
        except BaseException as error:
            self._publish_order_read_log(cohort, "failed", str(error))
            self._reset_order_read_log_attempt(cohort)
            if isinstance(error, OrderReturnUnresolved):
                refresh = self._queue_order_refresh(room)
                if refresh is not None:
                    self._retain_failed_task(refresh, str(error), [room])
            raise
        finally:
            if previous is None:
                self.__dict__.pop("_active_order_read_log", None)
            else:
                self._active_order_read_log = previous

    def _read_run_order_time(self, room, *, read_mood=False) -> datetime | None:
        """读取跑单时刻，确认订单暂停时本轮不安排跑单。"""
        from arknights_mower.utils.product_recognition import trade_order_is_paused

        if not read_mood and room in getattr(self, "_confirmed_empty_work_rooms", ()):
            return None
        finish_mood_calculation()
        # 点击进入该房间
        self.enter_room(room)
        pending_order = {}
        if read_mood:
            mood_data = self._read_room_mood(
                room,
                force_mood=True,
                strict_observation=True,
                pending_order=pending_order,
            )
            if not hasattr(self, "_startup_mood_observations"):
                self._startup_mood_observations = {}
            self._startup_mood_observations[room] = self._room_mood_signature(room)
            if room in getattr(self, "_confirmed_empty_work_rooms", ()):
                if pending_order.get("order_pending"):
                    self._log_room_mood(room, mood_data, observation=pending_order)
                self.scene_graph_navigation(Scene.INFRA_MAIN)
                return None
        trade_level = None
        if (
            getattr(getattr(self.recog, "gray", None), "shape", None) == (1080, 1920)
            and self.find("arrange_check_in_on")
            and self.detect_room() == room
        ):
            trade_level = self._observed_trade_level(room, panel="open")
        observed_product = None
        try:
            observed_product = self._observe_trade_strategy(
                room,
                retry_after=3,
                **({"trade_level": trade_level} if trade_level is not None else {}),
            )
        finally:
            if pending_order.get("order_pending"):
                pending_order["state_summary"] = (
                    f"订单类型为{observed_product[0]}"
                    if observed_product
                    else "订单类型未确认"
                )
                self._log_room_mood(room, mood_data, observation=pending_order)
        cohort = self._active_order_read_log
        if cohort["id"] is None:
            for item in cohort["rooms"]:
                item["label"] = facility_label(item["room"], self.op_data)
            self._publish_order_read_log(cohort, "started")
        with log_parent_context({"type": "order-read", "id": cohort["id"]}):
            if observed_product:
                logger.info(observed_product[1], extra={"log_room": room})
            paused = trade_order_is_paused(getattr(self.recog, "img", None))
            remaining = None
            if not paused:
                remaining = self.read_time(
                    self._run_order_time_region(), None, use_digit_reader=True
                )
                if remaining is None:
                    status_scope = (
                        (self.recog.w * 405 // 1920, self.recog.h * 350 // 1080),
                        (self.recog.w * 725 // 1920, self.recog.h * 410 // 1080),
                    )
                    paused = trade_order_is_paused(
                        getattr(self.recog, "img", None)
                    ) or ("订单暂停获取中" in self._product_ocr_text(status_scope))
            if remaining is None:
                if paused:
                    logger.info(
                        f"房间 {self.translate_room(room)} 订单暂停获取，检查是否缺少进驻干员"
                    )
                    if not read_mood:
                        self.scene_graph_navigation(Scene.INFRA_DETAILS)
                        self._read_room_mood(
                            room,
                            force_mood=True,
                            strict_observation=True,
                            observed_facilities={room} if observed_product else set(),
                        )
                    self.scene_graph_navigation(Scene.INFRA_MAIN)
                    self._resolve_order_read_log(cohort, room, "paused")
                    return None
                # 读取失败不能回退为当前时间，否则会误创建立即执行的跑单任务。
                raise RecognizeError("无法读取贸易站订单倒计时，未确认订单暂停")
            execute_time = self._order_completion_time(remaining)
            if not self.op_data.is_order_collection_room(room):
                execute_time -= timedelta(minutes=config.conf.run_order_delay)
            logger.info("下一次进行插拔的时间为：" + execute_time.strftime("%H:%M:%S"))
            self._return_after_order_countdown(room)
            self._resolve_order_read_log(cohort, room, "read")
            return execute_time

    def _recover_trade_room_return(self, room):
        """在两张新画面确认原贸易站的放大页后，点一次游戏内返回箭头。"""
        profile = self.performance_profile
        deadline = self._scheduler_monotonic() + profile.transition_timeout
        self.recog.update()
        previous_detail = False
        tapped = False
        waited = set()
        for _ in range(profile.transition_attempts):
            scene = self.scene()
            if (
                scene in (Scene.INFRA_MAIN, Scene.ORDER_LIST, Scene.INDEX)
                or scene in ORDER_RETURN_LOGIN_SCENES
            ):
                return scene
            if scene in self.waiting_scene and scene != Scene.UNKNOWN:
                if scene in waited or not self.waiting_solver():
                    break
                waited.add(scene)
                previous_detail = False
                continue
            if scene != Scene.INFRA_DETAILS:
                break
            if not tapped:
                arrow = self.find("nav_button")
                detail = (
                    bool(arrow)
                    and not self.find("order_label")
                    and (
                        self.detect_room_type() == "贸易站"
                        and self.detect_room() == room
                    )
                )
                if detail and previous_detail:
                    with input_reconciliation_scope("scene"):
                        self.tap(arrow, x_rate=0.08, interval=profile.poll_interval)
                    tapped = True
                    continue
                previous_detail = detail
            remaining = deadline - self._scheduler_monotonic()
            if remaining <= 0:
                break
            self.sleep(min(profile.poll_interval, remaining))
        raise OrderReturnUnresolved(ORDER_ROOM_EXIT_FAILURE)

    def _return_after_order_countdown(self, room=None):
        """读到订单倒计时后逐页返回，每次按键都以新场景确认结果。"""
        profile = self.performance_profile
        previous = self.__dict__.get("_order_return_unresolved")
        if room is None:
            room = self.__dict__.get("_order_return_room")
        attempts = {previous: 2} if previous is not None else {}
        if previous == Scene.ORDER_LIST:
            # 上一轮已等过按键反馈，本轮重新取帧确认订单页后只补一次返回。
            self.recog.update()
            attempts[Scene.ORDER_LIST] = 1
            previous = None
        if previous == Scene.INFRA_DETAILS and room is not None:
            scene = self._recover_trade_room_return(room)
        else:
            scene = self.scene()
        deadline = self._scheduler_monotonic() + profile.transition_timeout
        waited = set()
        failure = ORDER_MAP_RETURN_FAILURE
        while scene != Scene.INFRA_MAIN:
            if scene in self.waiting_scene and scene != Scene.UNKNOWN:
                if scene in waited or not self.waiting_solver():
                    failure = ORDER_RETURN_NETWORK_TIMEOUT
                    break
                waited.add(scene)
                scene = self.scene()
                continue
            if scene in (Scene.UNKNOWN, Scene.UNDEFINED) or scene == previous:
                remaining = deadline - self._scheduler_monotonic()
                if remaining > 0:
                    self.sleep(min(profile.poll_interval, remaining))
                    scene = self.scene()
                    continue
                if scene in (Scene.UNKNOWN, Scene.UNDEFINED):
                    break
            if attempts.get(scene, 0) >= 2:
                failure = ORDER_BACK_FAILURE
                break
            attempts[scene] = attempts.get(scene, 0) + 1
            previous = scene
            deadline = self._scheduler_monotonic() + profile.transition_timeout
            if scene in ORDER_RETURN_LOGIN_SCENES:
                self.login()
                scene = self.scene()
                continue
            try:
                with input_reconciliation_scope("scene"):
                    if scene == Scene.INFRA_ARRANGE_CONFIRM:
                        # 订单读取没有提交排班的责任，只能点左侧取消。
                        self.tap(
                            (self.recog.w // 3, self.recog.h - 10),
                            interval=profile.poll_interval,
                        )
                    elif scene in (
                        Scene.ORDER_LIST,
                        Scene.INFRA_DETAILS,
                        Scene.INFRA_ARRANGE_ORDER,
                        Scene.RIIC_OPERATOR_SELECT,
                    ):
                        self.back(interval=profile.poll_interval)
                    elif scene == Scene.INDEX:
                        self.tap_index_element("infrastructure")
                    else:
                        break
            except TouchFailure as exc:
                if exc.reconciliation != "scene" or exc.cleanup_failed:
                    raise

                def resume_navigation():
                    self.device.reconnect()
                    self.recog.update()

                csleep(io_timeout(30))
                wait_for_recovery(
                    resume_navigation, retry_errors=RECOVERABLE_DEVICE_ERRORS
                )
                deadline = self._scheduler_monotonic() + profile.transition_timeout
            scene = self.scene()
        if scene != Scene.INFRA_MAIN:
            self._order_return_unresolved = scene
            self._order_return_room = room
            raise OrderReturnUnresolved(failure)
        self.__dict__.pop("_order_return_unresolved", None)
        self.__dict__.pop("_order_return_room", None)

    def adjust_order_time(self, accelerate, room, *, order_tasks=None):
        order_tasks = self.tasks if order_tasks is None else order_tasks
        action_required_task = self._schedule_tasks(order_tasks)
        label = facility_label(room, self.op_data)
        extra = {"log_room": room}
        reserve = 20
        readbacks = 0
        latest_task = None
        try:
            while (
                action_required_task is not None
                and self.get_run_order_adjust_room(action_required_task) == room
            ):
                drone_count = self.digit_reader.get_drone(self.recog.gray)
                if drone_count <= reserve:
                    logger.debug(
                        "%s：当前有 %s 架无人机，未超过保留量 %s 架，停止调整跑单时间",
                        label,
                        drone_count,
                        reserve,
                        extra=extra,
                    )
                    return DRONE_RESERVE_REACHED
                logger.debug("%s 当前无人机数量为 %s", room, drone_count)
                if readbacks == 0:
                    logger.info(
                        "%s：跑单时间过于接近，开始使用无人机加速", label, extra=extra
                    )
                self.tap(accelerate)
                if self.scene() in self.waiting_scene and not self.waiting_solver():
                    return None
                self.tap((self.recog.w * 1320 // 1920, self.recog.h * 502 // 1080))
                if self.scene() in self.waiting_scene and not self.waiting_solver():
                    return None
                self.tap((self.recog.w * 3 // 4, self.recog.h * 4 // 5))
                if self.scene() in self.waiting_scene and not self.waiting_solver():
                    return None

                self._wait_drone_interface(
                    interval=1, accelerate_template="bill_accelerate"
                )

                order_time = self.double_read_time(
                    (
                        (self.recog.w * 650 // 2496, self.recog.h * 660 // 1404),
                        (self.recog.w * 815 // 2496, self.recog.h * 710 // 1404),
                    ),
                    use_digit_reader=True,
                )
                task_time = order_time - timedelta(minutes=config.conf.run_order_delay)
                task = find_next_task(
                    order_tasks,
                    task_type=TaskTypes.RUN_ORDER,
                    meta_data=room,
                    op_data=self.op_data,
                )
                if task is None:
                    break
                # 实读是新的订单截止依据，即使时间数值相同也不能复用旧预览。
                task.__dict__.pop("run_order_network_timing", None)
                task.time = task_time
                latest_task = task
                readbacks += 1
                logger.debug("%s 加速后读回的跑单时间为 %s", room, task_time)
                action_required_task = self._schedule_tasks(order_tasks)
        finally:
            if latest_task is not None:
                logger.info(
                    "%s：无人机加速后已重读订单 %d 次，最新跑单开始时间为 %s",
                    label,
                    readbacks,
                    latest_task.time.strftime("%H:%M:%S"),
                    extra=extra,
                )
        return None

    def _tap_drone_accelerate(
        self,
        accelerate_res: str,
        all_in_res: str,
        max_retry: int = 3,
        interval: float = 1,
    ) -> Optional[tp.Scope]:
        """点击无人机加速按钮并确认加速面板打开，有界重试。

        首次点击可能因界面未响应而未打开面板，此时仍停留在详情页；若不确认
        all_in 出现就继续操作，会在详情页上误触。每次重试前重新识别加速按钮，
        确认仍处于可点击的详情页后再点击。持续失败时抛出异常，让上层保留任务
        并按既有策略退避，而不是把未执行的跑单当成已完成。
        """
        accelerate = self.find(accelerate_res)
        for _ in range(max_retry):
            if accelerate is None:
                break
            self.tap(accelerate, interval=interval)
            all_in = self.find(all_in_res)
            if all_in is not None:
                return all_in
            logger.debug(f"无人机加速面板未出现，重新识别 {accelerate_res} 后重试")
            accelerate = self.find(accelerate_res)
            if accelerate is None:
                # 加速按钮消失通常意味着面板已打开：等一帧再确认 all_in，避免误判
                self.sleep(0.5)
                all_in = self.find(all_in_res)
                if all_in is not None:
                    return all_in
                break
        raise RecognizeError(f"无人机加速面板未出现：未识别到 {all_in_res}")

    def get_order(self, name):
        if name in self.op_data.operators:
            return True, self.op_data.operators[name].arrange_order
        else:
            return False, ["技能", "false"]

    def _wait_for_run_order_network(self, scene, deadline, network_scenes):
        # 同一步导航或收单确认共用联网等待，补点和重新读屏不刷新预算。
        network_scenes.remove(scene)
        started = self._scheduler_monotonic()
        if not self.waiting_solver():
            raise RecognizeError("跑单联网等待超时")
        return deadline + (self._scheduler_monotonic() - started)

    def _reach_run_order_trade_page(
        self, room, *, order_list, deadline=None, network_scenes=None
    ):
        """返回扣除联网等待耗时后的导航截止时间。"""
        profile = self.performance_profile
        if deadline is None:
            deadline = self._scheduler_monotonic() + 3 * profile.transition_timeout
        if network_scenes is None:
            network_scenes = {Scene.CONNECTING, Scene.LOADING}
        retry_at = {}
        reentered = False
        retry_delay = max(1.0, 2 * profile.poll_interval)
        while True:
            with self.observation_deadline(deadline):
                self._observation_remaining()
                scene = self.scene()
            if scene in network_scenes:
                deadline = self._wait_for_run_order_network(
                    scene, deadline, network_scenes
                )
                continue
            with self.observation_deadline(deadline):
                if scene in (Scene.INFRA_DETAILS, Scene.ORDER_LIST) and (
                    self.detect_room() == room and not self.find("double_confirm/main")
                ):
                    if (scene == Scene.ORDER_LIST) == order_list:
                        return deadline
                    if scene == Scene.ORDER_LIST:
                        arrow = self.find("nav_button")
                        action = "退回贸易站"
                        pos = self.get_pos(arrow, x_rate=0.08) if arrow else None
                    elif pos := self.find("arrange_check_in_on"):
                        action = "收起进驻面板"
                    else:
                        action, pos = (
                            "打开订单页",
                            (self.recog.w * 0.05, self.recog.h * 0.95),
                        )
                    now = self._scheduler_monotonic()
                    if pos and now >= retry_at.get(action, 0):
                        # sleep 会清除旧截图。只有新帧仍显示同房入口才允许补点。
                        retry_at[action] = now + retry_delay
                        self.tap(pos, interval=profile.poll_interval)
                        continue
                elif (
                    scene == Scene.INFRA_MAIN
                    and not reentered
                    and self.find("control_central")
                    and not self.find("double_confirm/main")
                ):
                    reentered = True
                    # 地图已证明先前的房内操作不再生效。重进后可再打开目标页面一次。
                    retry_at.clear()
                    logger.info("%s 跑单退到基建总览，重新进入目标贸易站", room)
                    try:
                        self.enter_room(room, max_attempts=1)
                    except RoomEntryUnconfirmed:
                        pass  # 继续观察本次进房结果。
                    continue
                self.sleep(profile.poll_interval)

    def _wait_for_run_order_completion(self, room, seconds):
        ready_at = self._scheduler_monotonic() + seconds
        while True:
            self._reach_run_order_trade_page(room, order_list=True)
            remaining = ready_at - self._scheduler_monotonic()
            if remaining <= 0:
                return
            self.sleep(min(3, remaining))

    def _refresh_run_order_at_zero(self, room):
        gray = self.recog.gray
        height, width = gray.shape[:2]
        try:
            countdown = self.digit_reader.get_time(gray, height, width)
        except (IndexError, cv2.error):
            return False
        if countdown != "00:00:00":
            return False

        logger.info("%s 跑单倒计时已归零，重新打开订单页确认出单", room)
        deadline = (
            self._scheduler_monotonic()
            + 2 * self.performance_profile.transition_timeout
        )
        deadline = self._reach_run_order_trade_page(
            room, order_list=False, deadline=deadline
        )
        self._reach_run_order_trade_page(room, order_list=True, deadline=deadline)
        return True

    def _confirm_order_ready(self, room, scope, *, verify, record):
        if not self.find("order_ready", scope=scope):
            return False

        # 用新画面复核可交付标记。等待订单加成动画时已更新的画面可直接复用。
        scores = self.order_reader.get_buff_scores(self.recog.img) if record else None
        if record and not self.order_reader.has_distinct_buff(scores):
            for _ in range(2):
                self.sleep(0.15)
                new_scores = self.order_reader.get_buff_scores(self.recog.img)
                if self.order_reader.has_distinct_buff(
                    new_scores
                ) or self.order_reader.is_stable(scores, new_scores):
                    break
                scores = new_scores
        else:
            self.recog.update()

        if verify:
            self._reach_run_order_trade_page(room, order_list=True)
        return bool(self.find("order_ready", scope=scope))

    def accept_order(self, *, room=None, verify=False):
        task = getattr(self, "task", None)
        if task is not None and task.type == TaskTypes.RUN_ORDER and task.meta_data:
            self._cache_facility_state_from_current_page(task.meta_data, "trade")
            if room is None:
                room = task.meta_data
        if verify:
            self._reach_run_order_trade_page(room, order_list=True)
        log_room = room
        if not isinstance(log_room, str) or not re.fullmatch(
            r"room_[1-3]_[1-3]", log_room
        ):
            log_room = getattr(self, "last_room", "")
        label = (
            facility_label(log_room, getattr(self, "op_data", None))
            if isinstance(log_room, str) and re.fullmatch(r"room_[1-3]_[1-3]", log_room)
            else "贸易站"
        )
        log_extra = (
            {"log_room": log_room}
            if isinstance(log_room, str) and re.fullmatch(r"room_[1-3]_[1-3]", log_room)
            else {}
        )
        wait = 0
        order_scope = ((450, 675), (600, 750))
        refresh_available = verify
        record = not getattr(task, "run_order_collect_only", False)
        while True:
            ready = self._confirm_order_ready(
                room, order_scope, verify=verify, record=record
            )
            if ready:
                break
            if wait >= 7:
                if not refresh_available or not self._refresh_run_order_at_zero(room):
                    break
                refresh_available = False
                wait = 0
                continue
            self.sleep(0.5)
            if verify:
                self._reach_run_order_trade_page(room, order_list=True)
            wait += 1

        collected = False
        while ready:
            if record:
                self.recog.save_screencap("run_order")
                if room:
                    room_label = (
                        self.translate_room(room)
                        if room in base_room_list
                        else str(room)
                    )
                    self.order_reader.save(
                        self.recog.img,
                        room=room_label,
                        screenshot_source=getattr(self, "device", None),
                        log_group="base-scheduler",
                    )
                else:
                    self.order_reader.save(self.recog.img, log_group="base-scheduler")
                record = False
            if not collected:
                logger.info(f"{label}：正在收取订单", extra=log_extra)
            self.tap((self.recog.w * 0.25, self.recog.h * 0.25), interval=0.5)
            if verify:
                # 一次提交只观察结果，避免在旧帧或动画上重复点收取。
                deadline = (
                    self._scheduler_monotonic()
                    + 3 * self.performance_profile.transition_timeout
                )
                network_scenes = {Scene.CONNECTING, Scene.LOADING}
                while True:
                    deadline = self._reach_run_order_trade_page(
                        room,
                        order_list=True,
                        deadline=deadline,
                        network_scenes=network_scenes,
                    )
                    with self.observation_deadline(deadline):
                        if not self.find("order_ready", scope=order_scope):
                            break
                        self.sleep(self.performance_profile.poll_interval)
            collected = True
            if verify:
                break
            ready = self.find("order_ready", scope=order_scope) is not None
        logger.info(
            f"{label}：" + ("已收取订单" if collected else "未识别到可收取订单"),
            extra=log_extra,
        )
        return collected
