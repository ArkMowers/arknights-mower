import math
from contextlib import ExitStack, nullcontext
from datetime import datetime, timedelta
from functools import partial

import cv2
import numpy as np

from arknights_mower.data import agent_list
from arknights_mower.solvers.base_mixin import BaseMixin
from arknights_mower.solvers.base_scheduler.task_recovery import (
    TrainingSubmissionUnconfirmed,
)
from arknights_mower.solvers.record import save_agent_action
from arknights_mower.solvers.staffing_overview import active_overview
from arknights_mower.utils import config
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.image import cropimg, loadres
from arknights_mower.utils.log import logger
from arknights_mower.utils.operation_timing import timed_step
from arknights_mower.utils.operators import FACILITY_TYPE_IDS, Operator, Operators
from arknights_mower.utils.plan import RIGHT_SIDE_ROOM_CAPACITY
from arknights_mower.utils.recognize import RecognizeError, Scene
from arknights_mower.utils.resident_timer import resident_timer_is_blank
from arknights_mower.utils.scheduler_task import TaskTypes
from arknights_mower.utils.selection_order import read_room_occupancy, room_occupancy


def _room_roster_size(op_data: Operators, room: str) -> int:
    if room in RIGHT_SIDE_ROOM_CAPACITY:
        if room == "recycle" and getattr(op_data, "recycle_capacity", 2) == 1:
            return 1
        return RIGHT_SIDE_ROOM_CAPACITY[room]
    return len(op_data.plan.get(room, ())) or (
        5 if room.startswith("dorm") or room == "central" else 3
    )


class RoomObservationMixin:
    """从房间列表和进驻总览读取驻员、心情与计时，核实培训室岗位和宿舍入住。"""

    @staticmethod
    def _training_slot_matches(index, target, occupant):
        return (
            occupant == target
            or target == "Current"
            or target == "Free"
            and (index == 0 or bool(occupant))
        )

    def reset_room_time(self, room):
        for _operator in self.op_data.operators.keys():
            if self.op_data.operators[_operator].room == room:
                self.op_data.operators[_operator].time_stamp = None

    @timed_step("room_detail")
    def turn_on_room_detail(self, room):
        for enter_times in range(3):
            pending = False
            for retry_times in range(19):
                if self.find("connecting"):
                    self.sleep()
                elif room == "recycle" and self.find("recycle/dashboard"):
                    # 材料转化页没有进驻信息按钮，先回到房间视图。
                    self.back()
                elif pos := self.find("room_detail"):
                    # 取面板内部的白色，避开左边缘；标题出现后仍可能处于展开动画中。
                    if all(self.get_color((1250, 1)) > [252] * 3):
                        return
                    logger.debug("等待进驻详情面板展开")
                    self.sleep(interval=0.5)
                elif (pos := self.find("arrange_check_in")) or (
                    pos := self.find("arrange_check_in_small")
                ):
                    if pending:
                        pending = False
                        self.sleep(0.2)
                    else:
                        self.tap(pos, interval=0.2)
                        pending = True
                else:
                    self.sleep()
            if (
                not self.find("connecting")
                and self.find("room_detail")
                and all(self.get_color((1250, 1)) > [252] * 3)
            ):
                return
            for back_time in range(3):
                if pos := self.find("control_central"):
                    break
                self.back()
            if not pos:
                self.back_to_infrastructure()
            self.enter_room(room)
        self.reset_room_time(room)
        raise Exception("未成功进入房间")

    def _room_list_at_end(self, bottom):
        point = (1800, 925 if bottom else 138)
        card_top = 532 if bottom else 344
        return (
            self.get_color(point)[0] <= 51
            and self.get_color((1800, card_top - 1))[0] >= 140
            and self.get_color((1800, card_top))[0] <= 70
        )

    def _require_room_list(self):
        if config.stop_mower.is_set():
            raise MowerExit
        if self.find("confirm") or self.find("double_confirm/main"):
            raise RecognizeError("读取房间名单时出现确认弹窗，返回场景导航处理")
        if not self.find("room_detail"):
            raise RecognizeError("读取房间名单时已离开房间详情，重新定位")

    def scroll_room_operators(self, *, bottom, room=None, read_near_bottom=None):
        """定位名单端点。未指定方向时接受当前端点，中段先定位到上端。"""
        requested = bottom
        rechecked_room = False
        previous_near = None
        swipes = 0
        retry_at = 0
        while True:
            self._require_room_list()
            if bottom is None and self._room_list_at_end(True):
                end = True
            else:
                bottom = bool(bottom)
                end = bottom if self._room_list_at_end(bottom) else None
            if end is not None:
                if room is not None and self.detect_room() != room:
                    if not rechecked_room:
                        rechecked_room = True
                        previous_near = None
                        bottom = requested
                        self.recog.update()
                        continue
                    raise RecognizeError(f"读取名单端点时未确认房间 {room}")
                return end
            if swipes and read_near_bottom is not None:
                frame = self.recog.img
                column = frame[:, 1800, 0]
                offset = next(
                    (
                        dy
                        for dy in range(1, 7)
                        if all(
                            column[top + dy - 1] >= 140 and column[top + dy] <= 70
                            for top in (323, 532, 741)
                        )
                    ),
                    None,
                )
                stamp = getattr(self.recog, "capture_started_at", None)
                if (
                    offset is not None
                    and isinstance(stamp, datetime)
                    and all(self.get_color((1250, 1)) > [252] * 3)
                    and self.detect_room() == room
                ):
                    if (
                        previous_near is not None
                        and previous_near[0] == offset
                        and previous_near[1] < stamp
                        and previous_near[2] is not frame
                        and read_near_bottom(offset)
                    ):
                        return True
                    previous_near = (offset, stamp, frame)
                else:
                    previous_near = None
            remaining = retry_at - self._scheduler_monotonic()
            if remaining > 0:
                self.sleep(min(remaining, self.performance_profile.poll_interval))
                continue
            if swipes == 6:
                break
            previous_near = None
            # 在驻员卡片范围内完成整段手势，避开上方标题和底部进驻人数栏。
            start_y = 746 if bottom else 260
            self.swipe(
                (self.recog.w * 0.8, self.recog.h * start_y / 1080),
                (0, (-1 if bottom else 1) * self.recog.h * 0.45),
                duration=220
                if bottom and swipes == 0 and not self.low_frame_rate_mode
                else 500,
                interval=0,
            )
            self.recog.update()
            swipes += 1
            retry_at = self._scheduler_monotonic() + 1
        raise RecognizeError("房间名单滚动六次仍未到达边界，返回房间重试")

    def _require_training_detail(self):
        if self.train_scene() != Scene.INFRA_DETAILS or self.detect_room() != "train":
            raise RecognizeError("未确认训练室进驻详情，不更新驻员缓存")

    def _observe_training_room(self, read_time_index, departing_plan, force_mood):
        """暂存两槽观察；未知姓名和错误场景不产生实际驻员副作用。"""
        for _ in range(6):
            scene = self.train_scene()
            if scene == Scene.INFRA_DETAILS:
                RoomObservationMixin._require_training_detail(self)
                break
            if scene == Scene.TRAIN_MAIN:
                self._open_check_in_detail()
            elif scene in (Scene.CONNECTING, Scene.UNKNOWN):
                self.sleep(0.25)
            else:
                raise RecognizeError("读取训练室驻员时场景不符")
        else:
            raise RecognizeError("训练室进驻详情未在有限重试内打开")
        self.wait_product_complete()

        def read_names():
            RoomObservationMixin._require_training_detail(self)
            names = []
            for index in range(RIGHT_SIDE_ROOM_CAPACITY["train"]):
                top = 135 + 209 * index
                slot_scope = ((1288, top), (1869, top + 191))
                if self.find("infra_no_operator", scope=slot_scope):
                    name = ""
                else:
                    name_scope = ((1460, top + 25), (1785, top + 80))
                    name = self.read_screen(
                        cropimg(self.recog.gray, name_scope), type="name"
                    )
                    if name not in agent_list:
                        break
                    if name in names:
                        raise RecognizeError("训练室两槽读到重复姓名，保留原驻员")
                names.append(name)
            return names

        for attempt in range(3):
            names = read_names()
            if len(names) == RIGHT_SIDE_ROOM_CAPACITY["train"]:
                break
            if attempt < 2:
                self.sleep(0.25)
        else:
            raise RecognizeError(
                f"训练室第 {len(names) + 1} 槽位姓名未识别，保留原驻员"
            )

        observed = []
        roster_frame = self.recog.gray
        for index, name in enumerate(names):
            data = {"agent": name, "mood": -1, "update_time": False}
            if name:
                agent = self.op_data.operators.get(name)
                update_time = (
                    getattr(self.op_data, "mood_calculation_enabled", False)
                    or agent is None
                    or force_mood
                    or agent.need_to_refresh(r="train")
                    or (self.tasks and self.tasks[0].type == TaskTypes.SHIFT_ON)
                    or index in read_time_index
                    or (
                        departing_plan is not None
                        and index < len(departing_plan)
                        and departing_plan[index] != "Current"
                        and name not in departing_plan
                    )
                    or (agent.current_room, agent.current_index) != ("train", index)
                )
                mood = (
                    self.read_accurate_mood(
                        cropimg(
                            roster_frame,
                            ((1470, 219 + 209 * index), (1780, 220 + 209 * index)),
                        )
                    )
                    if update_time
                    else agent.current_mood()
                )
                if (
                    not isinstance(mood, (int, float))
                    or not math.isfinite(mood)
                    or not 0 <= mood <= 24
                ):
                    raise RecognizeError(f"训练室第 {index + 1} 槽位心情未核实")
                data.update(
                    mood=mood,
                    update_time=update_time,
                    sample_mood=mood if update_time else agent.mood,
                )
                if index in read_time_index:
                    if mood == 24:
                        data["time"] = self._scheduler_now()
                    else:
                        data["time"] = self.read_operator_time(
                            "train",
                            index,
                            ((1650, 270 + 210 * index), (1780, 305 + 210 * index)),
                        )
                        if (
                            self.recog.gray is not roster_frame
                            and read_names() != names
                        ):
                            raise RecognizeError(
                                "训练室倒计时与驻员名单不符，保留原驻员"
                            )
            observed.append(data)
        RoomObservationMixin._require_training_detail(self)
        return observed

    def _ordinary_work_room(self, room):
        return room.startswith("room_") and getattr(self.task, "type", None) in (
            TaskTypes.SELF_CORRECTION,
            TaskTypes.SHIFT_ON,
            TaskTypes.SHIFT_OFF,
        )

    def _count_visible_room_names(self, gray, count, capacity, visible, sampled=None):
        if (
            type(count) is not int
            or not 0 <= count <= len(visible)
            or any(
                gray[top - 1, 1800] < 140 or gray[top, 1800] > 70 for _, top in visible
            )
        ):
            return None
        # 姓名从左侧开始，空位图标居中。先数有字的卡片，收不齐时直接读两端。
        occupied = {
            i for i, top in visible if gray[top + 25 : top + 80, 1460:1532].max() > 200
        }
        if len(occupied) != count:
            return None
        names = [""] * capacity
        if len(occupied) < len(visible):
            # 端点已对齐，只在图标原位的两个像素误差内核对完整图案。
            icon = loadres("infra_no_operator", gray=True)
            h, w = icon.shape
            for i, top in visible:
                if i in occupied:
                    continue
                patch = gray[top + 36 : top + 40 + h, 1539 : 1543 + w]
                if cv2.matchTemplate(patch, icon, cv2.TM_CCOEFF_NORMED).max() < 0.9:
                    return None
        for i, top in visible:
            if i not in occupied:
                continue
            name = self.read_screen(gray[top + 25 : top + 80, 1460:1785], type="name")
            if name not in agent_list:
                name = ""
            if sampled is not None:
                sampled[i] = name
            if not name:
                return None
            if name in names:
                raise RecognizeError(f"同一帧的两个岗位都读到{name}，重新读取名单")
            names[i] = name
        return names

    def _overview_work_moods(self, room, reading, read_time_index):
        """返回可细化的用尽心情。无法核实所需期限时返回 None，转入房间精读。"""
        estimates = {}
        for i, slot in enumerate(reading.slots):
            if not slot.name or (i not in read_time_index and slot.name != "菲亚梅塔"):
                continue
            if slot.mood and slot.seconds is None:
                return None
            if i not in read_time_index or slot.name not in self.op_data.exhaust_agent:
                continue
            lower = self.op_data.operators[slot.name].lower_limit
            # 下限为零时直接使用归零倒计时。只在接近非零下限时细化心情。
            if lower == 0 or slot.mood > lower + 2:
                continue
            if not self.op_data.mood_calculation_enabled:
                continue
            estimate = self._overview_exhaust_mood(room, reading, i)
            if estimate is None:
                return None
            estimates[i] = estimate
        return estimates

    def _overview_exhaust_mood(self, room, reading, index):
        """倒计时与同房其他驻员均不同时，按用尽干员的消耗速率细化整数心情。"""
        slot = reading.slots[index]
        if not slot.seconds or not 0 < slot.mood < 24:
            return None
        others = [s.seconds for s in reading.slots if s.name and s.name != slot.name]
        if not others or any(not t or t == slot.seconds for t in others):
            return None
        if self.op_data.get_current_room(room, True) != [s.name for s in reading.slots]:
            return None
        from arknights_mower.utils.calculated_mood import sync_model

        model = sync_model(self.op_data, reading.captured_at)
        moods, rates = model.snapshot(reading.captured_at)
        rate = rates.get(slot.name) if slot.name in moods else None
        if rate is None or rate <= 0:
            return None
        mood = rate * slot.seconds / 3600
        if slot.mood <= mood < slot.mood + 1:
            return mood
        return None

    def get_agent_from_room(
        self,
        room,
        read_time_index=None,
        related_operators=None,
        *,
        departing_plan=None,
        force_mood=False,
        strict_observation=False,
        expected_agents=None,
        submitted_training_slot=None,
        training_overview=None,
        observed_facilities: set[str] | None = None,
        facility_observation=None,
        facility_observation_scope: ExitStack | None = None,
        defer_trade_order=False,
        read_dorm_evidence=False,
        record_dorm_evidence=False,
        confirmation=None,
    ):
        """读取实际驻员；姓名未决槽位标记 observed=False，不据此确认离岗。

        expected_agents 仅核验本次执行名单，不改写任务的最终名单。
        """
        if room == "recycle" and getattr(self, "_recycle_unavailable", False) is True:
            return []
        require_mood_sample = strict_observation and force_mood
        calculated_mood = getattr(self.op_data, "mood_calculation_enabled", False)
        force_mood = force_mood or calculated_mood
        length = _room_roster_size(self.op_data, room)
        overview = None
        training_observation = None
        if room == "train":

            def read_training():
                nonlocal overview
                if session := active_overview(self, room):
                    overview = session.read(length, False)
                    if overview:
                        return None
                return RoomObservationMixin._observe_training_room(
                    self, read_time_index or [], departing_plan, force_mood
                )

            if training_overview is not None and submitted_training_slot is None:
                overview = training_overview
            else:
                training_observation = read_training()
            if submitted_training_slot is not None:
                index, target = submitted_training_slot
                interval, attempts = self.selection_transition_timing()
                deadline = self._scheduler_monotonic() + (attempts - 1) * interval
                for attempt in range(attempts):
                    if RoomObservationMixin._training_slot_matches(
                        index,
                        target,
                        overview.slots[index].name
                        if overview
                        else training_observation[index]["agent"],
                    ):
                        break
                    remaining = deadline - self._scheduler_monotonic()
                    if attempt + 1 == attempts or remaining <= 0:
                        raise TrainingSubmissionUnconfirmed(index, target)
                    self.sleep(min(interval, remaining))
                    training_observation = read_training()
        # 只观察真实读房；初始化试住和肥鸭临时换位不产生新的休息周期。
        released_support = None
        if self._can_refresh_idle_dorm_search():
            released_support = self.op_data.get_current_operator("train", 0)
        retain_dorm_time = room.startswith("dorm")
        read_dorm_evidence = read_dorm_evidence or record_dorm_evidence
        if retain_dorm_time and departing_plan is not None:
            departing_plan = departing_plan + [""] * (
                len(self.op_data.plan[room]) - len(departing_plan)
            )
        group_transitions = (
            self._execution_group_transitions() if retain_dorm_time else {}
        )
        recovery_context = (
            {"group_transitions": group_transitions} if group_transitions else {}
        )
        if read_time_index is None:
            read_time_index = []
        if related_operators is None:
            related_operators = {}
        swap_target = None
        swap_recorded_at = None
        swap_target_snapshot = None
        swap_moods = {}
        if (
            related_operators
            and self.task is not None
            and self.task.type == TaskTypes.FIAMMETTA
            and self.task.meta_data in self.op_data.operators
        ):
            swap_target = self.task.meta_data
            swap_recorded_at = self._scheduler_now()
            target = self.op_data.operators[swap_target]
            swap_target_snapshot = {
                "agent_current_room": target.current_room,
                "is_high": target.is_high(),
                "agent_group": target.group,
            }
        if (
            room == "meeting"
            and not active_overview(self, room)
            and not self.leifeng_mode
        ):
            self.sleep(0.5)
            self.recog.update()
            clue_res = self.read_screen(
                self.recog.img, limit=10, cord=((439, 987), (577, 1033))
            )
            if clue_res != 11:
                self.clue_count = clue_res
                logger.info(
                    f"当前拥有线索数量为{self.clue_count}", extra={"log_group": "clue"}
                )
        after_roster = {}
        refresh = (
            facility_observation is not None
            or observed_facilities is None
            or room not in observed_facilities
        )
        exhaust_moods = {}
        if room != "train" and (session := active_overview(self, room)):
            capture_product = (
                refresh
                and room.startswith("room_")
                and (calculated_mood or self._product_switching_enabled())
            )
            overview = session.read(length, capture_product)
            if overview and not retain_dorm_time and room != "factory":
                if room != "recycle":
                    exhaust_moods = self._overview_work_moods(
                        room, overview, read_time_index
                    )
                if exhaust_moods is None or self._emergency_handoff_needs_detail(
                    room, overview
                ):
                    session.leave()
                    session.enter_detail(room)
                    overview = None
            if overview and capture_product:
                facility = FACILITY_TYPE_IDS[session.title[:-1]]
                occupied = any(slot.name for slot in overview.slots)
                self.op_data.update_facility_state(room, facility)
                if facility != "manufacture":
                    getattr(self, "_routine_drone_pauses", {}).pop(room, None)
                observed = facility == "power"
                if not observed:
                    if occupied and overview.product:
                        observed = self._read_room_facility_product(
                            room,
                            facility,
                            overview.product,
                            facility_observation,
                            facility_observation_scope,
                        )
                    elif facility_observation is not None:
                        if facility == "trade":
                            summary = "无人进驻，跳过订单读取"
                        else:
                            summary = "无人进驻，跳过产物读取"
                        self._start_facility_observation(
                            room,
                            facility_observation,
                            facility_observation_scope,
                            summary,
                        )
                if observed and observed_facilities is not None:
                    observed_facilities.add(room)
        if overview is None and refresh:
            observation_args = (
                {"after_roster": after_roster} if room.startswith("room_") else {}
            )
            if facility_observation is not None:
                observation_args.update(
                    facility_observation=facility_observation,
                    facility_observation_scope=facility_observation_scope,
                )
                if defer_trade_order:
                    observation_args["defer_trade_order"] = True
            observed = self.refresh_facility_state(room, **observation_args)
            if observed and observed_facilities is not None:
                observed_facilities.add(room)
        detail = training_observation is None and overview is None
        if detail:
            self.turn_on_room_detail(room)
        # 如果是宿舍则全读取
        if room.startswith("dorm"):
            if self.task is not None and self.task.type == TaskTypes.FIAMMETTA:
                # 充能时菲亚梅塔会被临时换到任务指定的槽位，
                # 与静态排班中的位置无关；保留 agent_arrange 传入的
                # 实际槽位，否则无法采样并记录本次充能对象。
                read_time_index = list(dict.fromkeys(read_time_index))
            else:
                dorm_read_time_index = [
                    i
                    for i, obj in enumerate(self.op_data.plan.get(room, []))
                    if obj.agent in ("Free", "菲亚梅塔")
                ]
                read_time_index = list(
                    dict.fromkeys([*read_time_index, *dorm_read_time_index])
                )
        if detail:
            self.wait_product_complete()
        if detail and strict_observation and room in (observed_facilities or ()):
            panel = self._work_room_panel(room)
            if panel is not None:
                if panel != "open":
                    raise RecognizeError(
                        f"未确认{self.translate_room(room)}已展开的进驻面板"
                    )
                after_roster.update(
                    frame=getattr(self.recog, "_img", None),
                    captured_at=getattr(self.recog, "capture_started_at", None),
                )
        if after_roster:
            self._check_room_roster_frame(room, after_roster)
        # 小房间沿用进入详情时的房间核验。五岗的名单端点另行核验房号。
        recog = getattr(self, "recog", None) if detail else None
        counted_gray = getattr(recog, "gray", None)
        counted_rgb = getattr(recog, "_img", None)
        counted_at = getattr(recog, "capture_started_at", None)

        def same_capture(gray, rgb, stamp):
            return (
                gray is getattr(recog, "gray", None)
                and rgb is getattr(recog, "_img", None)
                and stamp == getattr(recog, "capture_started_at", None)
            )

        maximum = length
        if room.startswith("room_"):
            maximum = 3
        elif room.startswith("dorm") or room == "central":
            maximum = 5
        length = min(length, maximum)
        if room.startswith("room_") and not self.op_data.plan.get(room):
            # 初始化也会扫描未排班的工作间，清晰的人数栏给出实有岗位数。
            actual = read_room_occupancy(counted_gray)
            count = None
            if actual is not None and actual[1] <= maximum:
                count, length = actual
        else:
            count = (
                room_occupancy(counted_gray, length)
                if training_observation is None
                else None
            )

        def visible_work_slots(gray):
            if (
                room.startswith("room_")
                and isinstance(gray, np.ndarray)
                and gray.shape == (1080, 1920)
            ):
                for i in reversed(range(length, maximum)):
                    top = 135 + 209 * i
                    if gray[top - 1, 1800] >= 140 and gray[top, 1800] <= 70:
                        return i + 1
            return length

        if (
            length < maximum
            and (on_screen := visible_work_slots(counted_gray)) > length
        ):
            # 排班和人数栏都可能少一岗。后面仍有对齐的实卡时，逐槽读到该卡。
            length, count = on_screen, None
        if count is None and length < maximum:
            # 短排班不能把实有的后续岗位当作离岗。容量有出入时仍逐槽核对。
            actual = read_room_occupancy(counted_gray)
            if actual is not None and length < actual[1] <= maximum:
                length = actual[1]
        first_end = None
        if detail and length == 5:
            first_end = self.scroll_room_operators(bottom=None, room=room)
        elif detail and length > 3:
            self.scroll_room_operators(bottom=False)
        lower_visible = ((2, 323), (3, 532), (4, 741))
        visible = (
            lower_visible
            if first_end is True
            else [(i, 135 + i * 209) for i in range(min(length, 4))]
        )
        counted_names = None
        sampled_names = {}
        if detail and (length <= 3 or isinstance(first_end, bool)):
            if not same_capture(counted_gray, counted_rgb, counted_at):
                counted_gray = getattr(recog, "gray", None)
                counted_rgb = getattr(recog, "_img", None)
                counted_at = getattr(recog, "capture_started_at", None)
                count = room_occupancy(counted_gray, length)
            if count is not None:
                counted_names = RoomObservationMixin._count_visible_room_names(
                    self, counted_gray, count, length, visible, sampled_names
                )

        slot_x = (1288, 1869)
        slot_y = [(135, 326), (344, 535), (553, 744), (532, 723), (741, 932)]
        offsets = [0] * len(slot_y)
        if counted_names is not None:
            for i, top in visible:
                offsets[i] = top - slot_y[i][0]
                slot_y[i] = (top, top + 191)
        slot_p = [tuple(zip(slot_x, y)) for y in slot_y]
        # 姓名从 x≈1470 开始；整张槽位卡片含头像和心情条，模板只保留
        # 左上角 265×46 像素时会截断长姓名。空槽检测仍使用完整槽位范围。
        name_x = (1460, 1785)
        name_p = [tuple(zip(name_x, (top + 25, top + 80))) for top, _ in slot_y]
        time_x = (1650, 1780)
        time_y = [(270, 305), (480, 515), (690, 725), (668, 703), (877, 912)]
        time_p = [
            ((time_x[0], top + dy), (time_x[1], bottom + dy))
            for (top, bottom), dy in zip(time_y, offsets)
        ]
        mood_p = [
            ((1470, y + dy), (1780, y + dy + 1))
            for y, dy in zip((219, 428, 637, 615, 823), offsets)
        ]
        lower_frame = None
        lower_gray = lower_captured_at = None
        lower_empty = {}
        at_bottom = False

        def save_lower_frame(offset=0):
            nonlocal lower_frame, lower_gray, lower_captured_at, lower_empty
            # 保留校准后的名单像素，后续仍使用各岗位原有的姓名、心情和计时坐标。
            lower_frame = self.recog.img[offset:]
            lower_gray = self.recog.gray[offset:]
            lower_captured_at = getattr(self.recog, "capture_started_at", None)
            lower_empty = {
                i: bool(
                    self.find(
                        "infra_no_operator",
                        scope=tuple((x, y + offset) for x, y in slot_p[i]),
                    )
                )
                for i in (3, 4)
            }

        if first_end is True and counted_names is None:
            save_lower_frame()
            self.scroll_room_operators(bottom=False, room=room)

        short_fallback = (
            counted_names is None
            and maximum <= 3
            and isinstance(counted_rgb, np.ndarray)
            and isinstance(counted_at, datetime)
            and isinstance(counted_gray, np.ndarray)
            and counted_gray.shape == (1080, 1920)
        )

        def check_roster_frame(current_slot=None):
            nonlocal counted_gray, counted_rgb, counted_at
            if same_capture(counted_gray, counted_rgb, counted_at):
                return
            self._require_room_list()
            gray = self.recog.gray
            rgb = getattr(recog, "_img", None)
            stamp = getattr(recog, "capture_started_at", None)
            verified_panel = (
                after_roster
                and rgb is not None
                and (rgb is not counted_rgb or stamp != counted_at)
                and after_roster["frame"] is rgb
                and after_roster["captured_at"] == stamp
            )
            if (
                (isinstance(first_end, bool) and not self._room_list_at_end(first_end))
                or self.find("connecting")
                or (not verified_panel and self.detect_room() != room)
            ):
                raise RecognizeError(f"换帧后未确认房间 {room} 的进驻面板，重新读房")
            if length < maximum and visible_work_slots(gray) > length:
                raise RecognizeError(f"换帧后房间 {room} 出现额外岗位，重新读房")
            if counted_names is not None:
                expected = [""] * length
                for j, _ in visible:
                    expected[j] = counted_names[j]
                matches = room_occupancy(gray, length) == count and (
                    RoomObservationMixin._count_visible_room_names(
                        self,
                        gray,
                        sum(bool(name) for name in expected),
                        length,
                        visible,
                    )
                    == expected
                )
            else:
                # 人数栏看不清时，只复核前面已实读的岗位和正在重读的岗位。
                known_slots = [
                    (j, row["agent"])
                    for j, row in enumerate(result)
                    if row.get("observed", True)
                ]
                if current_slot is not None:
                    known_slots.append(current_slot)
                matches = all(
                    self.read_screen(cropimg(gray, name_p[j]), type="name") == name
                    if name
                    else self.find("infra_no_operator", scope=slot_p[j])
                    for j, name in known_slots
                )
            if not matches or not same_capture(gray, rgb, stamp):
                raise RecognizeError(f"换帧后未能核实房间 {room} 的原名单，重新读房")
            sampled_names.clear()
            counted_gray, counted_rgb, counted_at = gray, rgb, stamp

        def open_lower_slots(anchor=None):
            nonlocal at_bottom, lower_frame
            lower_frame = None
            if anchor:

                def read_near_bottom(offset):
                    # 第三岗在下端上移到 y323，必须与上端已经实读的同一人对应。
                    name_scope = ((1460, 348 + offset), (1785, 403 + offset))
                    if (
                        self.read_screen(
                            cropimg(self.recog.gray, name_scope), type="name"
                        )
                        != anchor
                    ):
                        return False
                    save_lower_frame(offset)
                    return True

                self.scroll_room_operators(
                    bottom=True, room=room, read_near_bottom=read_near_bottom
                )
            else:
                self.scroll_room_operators(
                    bottom=True, room=room if length == 5 else None
                )
            at_bottom = True

        def frame_seconds(i, frame):
            try:
                return BaseMixin._time_seconds(
                    self.read_screen(frame, type="time", cord=time_p[i])
                )
            except (ValueError, OverflowError):
                return None

        def read_slot_time(i, name, *, same_frame_only=False):
            if overview is not None:
                return overview.captured_at + timedelta(
                    seconds=overview.slots[i].seconds or 0
                )
            fourth_work_slot = i == 3 and not retain_dorm_time
            if (
                not same_frame_only
                and not isinstance(first_end, bool)
                and counted_names is None
                and not fourth_work_slot
            ):
                deadline = self.read_operator_time(room, i, time_p[i])
                if short_fallback:
                    if after_roster:
                        self._check_room_roster_frame(room, after_roster, sampled=True)
                    check_roster_frame((i, name))
                return deadline
            saved = i >= 3 and lower_frame is not None
            captured_at = (
                lower_captured_at
                if saved
                else getattr(self.recog, "capture_started_at", None)
            )
            if isinstance(captured_at, datetime):
                seconds = (
                    data["recovery_seconds"]
                    if "recovery_seconds" in data
                    else frame_seconds(i, lower_frame if saved else self.recog.img)
                )
                if seconds is not None and seconds >= 0:
                    if "measured_mood" in data:
                        data["recovery_seconds"] = seconds
                    try:
                        return captured_at + timedelta(seconds=seconds)
                    except OverflowError:
                        pass
            if same_frame_only:
                return None
            if saved:
                open_lower_slots()
            if fourth_work_slot:
                # 第四岗可能只露出半行计时，重试耗尽也不能据此判定干员已耗尽。
                seconds = self.read_time(time_p[i], None)
                captured_at = getattr(self.recog, "capture_started_at", None)
                if seconds is None or not isinstance(captured_at, datetime):
                    raise RecognizeError(f"房间 {room} 第 4 岗的耗尽倒计时未核实")
                deadline = captured_at + timedelta(seconds=seconds)
            else:
                deadline = self.read_operator_time(room, i, time_p[i])
            if counted_names is not None:
                if after_roster:
                    self._check_room_roster_frame(room, after_roster, sampled=True)
                check_roster_frame()
                return deadline
            # 重试会重新截图；只接受仍属于原房间、原端点、同一干员的倒计时。
            self._require_room_list()
            if (
                not self._room_list_at_end(i >= 3)
                or self.detect_room() != room
                or self.find("infra_no_operator", scope=slot_p[i])
                or self.read_screen(cropimg(self.recog.gray, name_p[i]), type="name")
                != name
            ):
                raise RecognizeError(
                    f"计时重读后未确认房间 {room} 第 {i + 1} 岗的{name}"
                )
            return deadline

        initial_overview = None
        if (
            calculated_mood
            and overview is not None
            and self._initial_mood_read_pending()
        ):
            # 空表也表示本次初始化使用过进驻总览。只细化仍在原岗位的同一次读数。
            initial_overview = getattr(self, "_initial_overview_moods", None)
            if initial_overview is None:
                self._initial_overview_moods = initial_overview = {}

        # 核实整间名单后一起更新模型，避免按换人途中的临时阵容计算技能。
        batch_dorm = retain_dorm_time and calculated_mood
        recovery_deadlines = {} if batch_dorm else None
        room_writes = []
        first_sample = None

        def apply_reading(function, *args, **kwargs):
            if calculated_mood:
                room_writes.append(partial(function, *args, **kwargs))
                return None
            return function(*args, **kwargs)

        def recovery_bed_at(index, name):
            return next(
                (
                    bed
                    for bed in self.op_data.all_dorms()
                    if bed.position == (room, index)
                    and self.op_data.is_recovery_dorm(bed, name, **recovery_context)
                ),
                None,
            )

        def update_operator(args, kwargs, previous_position, working_time, row):
            name, mood, _, index, update_time = args
            agent = self.op_data.operators[name]
            high_no_time = self.op_data.update_detail(*args, **kwargs)
            if (
                initial_overview is not None
                and update_time
                and (
                    overview.slots[index].seconds
                    or room in ("factory", "recycle")
                    and 0 < mood < 24
                )
            ):
                initial_overview[name] = (room, index, agent.time_stamp)
            if working_time is not None:
                agent.exhaust_time = working_time
                row["time"] = working_time
            RoomObservationMixin._record_dorm_admission(
                self, name, room, index, previous_position
            )
            pending = getattr(self.task, "idle_dorm_search_names", {}).get(room, set())
            if update_time and name in pending:
                pending.discard(name)
                if mood >= agent.upper_limit:
                    self.op_data.stop_idle_dorm_search()
            row["depletion_rate"] = agent.depletion_rate
            return high_no_time

        def refresh_timer(index, row, refresh_fia):
            self.op_data.refresh_dorm_time(room, index, row, **recovery_context)
            if refresh_fia:
                self._refresh_fiammetta_task(row["time"])

        true_exhaust_rooms = getattr(self.op_data, "true_exhaust_room", ("central",))
        result = []
        observation_complete = True
        reread_fourth = False
        while len(result) < length:
            i = len(result)
            if length == 5 and config.stop_mower.is_set():
                raise MowerExit
            if (
                detail
                and counted_names is None
                and i >= 3
                and not at_bottom
                and lower_frame is None
            ):
                open_lower_slots(
                    result[2]["agent"] if i == 3 and first_end is False else None
                )
            data = {}
            _name = ""
            slot_observed = False
            if training_observation is not None:
                _name = training_observation[i]["agent"]
                slot_observed = True
            elif overview is not None:
                _name = overview.slots[i].name
                slot_observed = True
            elif counted_names is not None:
                if after_roster:
                    self._check_room_roster_frame(room, after_roster)
                check_roster_frame()
                _name = counted_names[i]
                gray = counted_gray
                saved = False
                slot_observed = True
            else:
                for read_try in range(3):
                    if after_roster:
                        self._check_room_roster_frame(room, after_roster)
                    if short_fallback:
                        check_roster_frame()
                    saved = i >= 3 and lower_frame is not None
                    empty = (
                        lower_empty[i]
                        if saved
                        else self.find("infra_no_operator", scope=slot_p[i])
                    )
                    if empty:
                        _name = ""
                        slot_observed = True
                        break
                    gray = lower_gray if saved else self.recog.gray
                    if (
                        not saved
                        and i in sampled_names
                        and same_capture(counted_gray, counted_rgb, counted_at)
                    ):
                        _name = sampled_names.pop(i)
                    else:
                        _name = self.read_screen(cropimg(gray, name_p[i]), type="name")
                    if _name != "":
                        slot_observed = True
                        break
                    if read_try < 2:
                        logger.debug(
                            f"房间 {room} 第 {i + 1} 槽位干员未识别或置信度过低，等待 0.25s 原地重试 ({read_try + 1}/2)"
                        )
                        if saved:
                            open_lower_slots()
                        else:
                            self.sleep(0.25)
                            if isinstance(first_end, bool):
                                self.scroll_room_operators(bottom=i >= 3, room=room)
                if after_roster:
                    self._check_room_roster_frame(room, after_roster, sampled=True)
                if short_fallback:
                    check_roster_frame((i, _name) if slot_observed else None)
                    gray = counted_gray
                if _name and any(row["agent"] == _name for row in result):
                    raise RecognizeError(f"房间 {room} 的驻员姓名重复，重新核对岗位")
            if room == "recycle" and i == 1 and not slot_observed:
                self.op_data.recycle_capacity = 1
                if len(self.op_data.plan.get(room, ())) > 1:
                    self._disable_recycling()
                break
            observation_complete = observation_complete and slot_observed
            if not slot_observed:
                data["observed"] = False
            if strict_observation and not slot_observed:
                raise RecognizeError(
                    f"房间 {room} 第 {i + 1} 槽位未核实，不能恢复进程崩溃后的调度"
                )
            _mood = 24
            # 如果房间不为空
            update_time = False
            working_time = None
            slot_deadline = None
            resting_in_central = False
            unconfirmed_full_mood = False
            if _name != "":
                if _name not in self.op_data.operators.keys() and _name in agent_list:
                    self.op_data.add(Operator(_name, ""))

                agent = self.op_data.operators[_name]
                previous_position = (agent.current_room, agent.current_index)
                should_read_mood = (
                    force_mood
                    or self.op_data.operators[_name].need_to_refresh(r=room)
                    or (self.tasks and self.tasks[0].type == TaskTypes.SHIFT_ON)
                    or i in read_time_index
                    or (
                        departing_plan is not None
                        and i < len(departing_plan)
                        and departing_plan[i] != "Current"
                        and _name not in departing_plan
                    )
                    or previous_position != (room, i)
                )
                if (
                    room.startswith("dorm")
                    and self.task is not None
                    and self.task.type == TaskTypes.FIAMMETTA
                    and self.task.meta_data
                    and not force_mood
                    and departing_plan is None
                ):
                    fia_read_names = {"菲亚梅塔"}
                    if self.task.meta_data:
                        fia_read_names.add(self.task.meta_data)
                    should_read_mood = _name in fia_read_names and i in read_time_index
                refresh_fia = retain_dorm_time and _name == "菲亚梅塔"
                if refresh_fia:
                    # 充能后归位也要实读，不能沿用交换前心情或原槽位的倒计时。
                    should_read_mood = True
                    if i not in read_time_index:
                        read_time_index.append(i)
                evidence = retain_dorm_time and read_dorm_evidence and slot_observed
                measured = None
                release_bar = (
                    retain_dorm_time
                    and slot_observed
                    and isinstance(first_end, bool)
                    and getattr(self, "_release_dorm_readings", None) is not None
                )
                if overview is not None:
                    slot = overview.slots[i]
                    measured = exhaust_moods.get(i, slot.mood)
                    if not retain_dorm_time and slot.bar_mood is not None:
                        measured = slot.bar_mood
                    if retain_dorm_time:
                        data["measured_mood"] = measured
                        # 总览只显示整数，单回速度区间须容纳整点以内的取整误差。
                        data["mood_error"] = 1
                        data["room_recovery_rate"] = overview.recovery_rate
                        if slot.bar_mood is not None:
                            data["bar_mood"] = slot.bar_mood
                        if slot.seconds:
                            data["recovery_seconds"] = slot.seconds
                            slot_deadline = read_slot_time(i, _name)
                        if evidence and (should_read_mood or record_dorm_evidence):
                            should_read_mood = True
                            data["mood_sampled"] = True
                elif detail and (should_read_mood or evidence or release_bar):
                    measured = self.read_accurate_mood(cropimg(gray, mood_p[i]))
                    if (
                        retain_dorm_time
                        and slot_observed
                        and type(measured) in (int, float)
                        and 0 <= measured <= 24
                    ):
                        data["measured_mood"] = measured
                        if isinstance(first_end, bool):
                            if measured == 24:
                                clock = cropimg(gray, time_p[i])
                                unconfirmed_full_mood = not resident_timer_is_blank(
                                    clock, time_p[i][0][1]
                                )
                            if (evidence and measured < 24) or (
                                unconfirmed_full_mood
                                and (evidence or i in read_time_index)
                                and (clock.max() > 200 or time_p[i][0][1] == 898)
                            ):
                                frame = lower_frame if saved else self.recog.img
                                data["recovery_seconds"] = frame_seconds(i, frame)
                            if data.get("recovery_seconds"):
                                slot_deadline = read_slot_time(
                                    i, _name, same_frame_only=True
                                )
                            if unconfirmed_full_mood:
                                # 条宽已取整。同帧计时可用于床位期限，不能据此写入满心情。
                                if not data.get("recovery_seconds"):
                                    data.pop("measured_mood")
                            elif evidence and (
                                should_read_mood or record_dorm_evidence
                            ):
                                should_read_mood = True
                                data["mood_sampled"] = True
                if training_observation is not None:
                    _mood = training_observation[i]["mood"]
                    update_time = training_observation[i]["update_time"]
                elif should_read_mood and not unconfirmed_full_mood:
                    _mood = measured
                    update_time = True
                    if (strict_observation or calculated_mood) and (
                        not isinstance(_mood, (int, float))
                        or not math.isfinite(_mood)
                        or not 0 <= _mood <= 24
                    ):
                        if require_mood_sample:
                            raise RecognizeError(
                                f"房间 {room} 第 {i + 1} 槽位心情未核实"
                            )
                        _mood, update_time = agent.mood, False
                else:
                    _mood = (
                        agent.current_mood(self._scheduler_now())
                        if calculated_mood
                        else agent.current_mood()
                    )
                    if unconfirmed_full_mood and _mood == 24:
                        _mood = -1
                edge_fourth = i == 3 and (offsets[i] > 0 or reread_fourth)
                requested_fourth_work = (
                    i == 3 and not retain_dorm_time and i in read_time_index
                )
                full_work_mood = (
                    _mood == 24
                    and not room.startswith("dorm")
                    and room not in ("train", "recycle")
                )
                full_work_deadline = (
                    full_work_mood
                    and i in read_time_index
                    and getattr(agent, "exhaust_require", False)
                    and _mood <= agent.lower_limit + 2
                )
                needs_time = False
                verify_working_zero = (
                    training_observation is None
                    and update_time
                    and _mood == 0
                    and _name != "菲亚梅塔"
                    and (
                        room in ("central", "contact", "meeting")
                        or room.startswith("room_")
                    )
                )
                if verify_working_zero:
                    if overview is not None:
                        working_time = read_slot_time(i, _name)
                    elif self._room_slot_has_status(
                        gray, slot_y[i][0], "infra_distracted"
                    ):
                        sampled_at = (
                            lower_captured_at
                            if saved
                            else self.recog.capture_started_at
                        )
                        if isinstance(sampled_at, datetime):
                            working_time = sampled_at
                        elif i == 3:
                            raise RecognizeError(f"房间 {room} 第 4 岗的采集时刻未核实")
                        else:
                            working_time = self._scheduler_now()
                    else:
                        needs_time = i != 3 or requested_fourth_work
                elif full_work_deadline:
                    needs_time = True
                elif requested_fourth_work:
                    # 上端第 4 岗可能只露出半张卡，换端核实后再决定是否记录满心情的期限。
                    needs_time = 0 <= _mood <= 24 and (
                        offsets[i] > 0
                        or not full_work_mood
                        or room not in true_exhaust_rooms
                    )
                elif (
                    overview is not None
                    or isinstance(first_end, bool)
                    or counted_names is not None
                    or short_fallback
                ) and (unconfirmed_full_mood or 0 <= _mood < 24):
                    # 读时可能换帧。先核实本岗所需的倒计时，再写心情、驻员和床位。
                    needs_time = i in read_time_index or (
                        update_time and _name == "菲亚梅塔"
                    )
                    if retain_dorm_time and _name != "菲亚梅塔":
                        bed = recovery_bed_at(i, _name)
                        if bed is not None:
                            retained = (
                                previous_position == (room, i)
                                and bed.name == _name
                                and bed.time is not None
                            )
                            needs_time = not retained and (
                                needs_time or update_time or unconfirmed_full_mood
                            )
                resting_in_central = (
                    room == "central"
                    and detail
                    and update_time
                    and 0 < _mood <= 24
                    and resident_timer_is_blank(
                        cropimg(gray, time_p[i]), time_p[i][0][1]
                    )
                    and self._room_slot_has_status(
                        gray, slot_y[i][0], "infra_resting", threshold=0.90
                    )
                )
                if needs_time and slot_deadline is None and not resting_in_central:
                    slot_deadline = read_slot_time(
                        i, _name, same_frame_only=edge_fourth
                    )
                    if edge_fourth and slot_deadline is None:
                        if reread_fourth:
                            raise RecognizeError(f"房间 {room} 第 4 岗的倒计时未核实")
                        # 上端第四张卡的计时可能被遮挡。换端核实名单后重读整张卡。
                        first_end = self.scroll_room_operators(bottom=True)
                        if same_capture(counted_gray, counted_rgb, counted_at):
                            raise RecognizeError(f"房间 {room} 的下端画面未刷新")
                        visible = lower_visible
                        check_roster_frame()
                        dy = offsets[i]
                        offsets[i] = 0
                        slot_y[i] = tuple(y - dy for y in slot_y[i])
                        for scopes in (slot_p, name_p, time_p, mood_p):
                            scopes[i] = tuple((x, y - dy) for x, y in scopes[i])
                        reread_fourth = True
                        continue
                    if verify_working_zero:
                        working_time = slot_deadline
                if require_mood_sample and unconfirmed_full_mood:
                    # 重连后必须取得新的心情采样。带读秒或被遮挡的满条仍未核实。
                    raise RecognizeError(f"房间 {room} 第 {i + 1} 槽位心情未核实")
                if verify_working_zero and after_roster:
                    self._check_room_roster_frame(room, after_roster, sampled=True)
                if (
                    facility_observation
                    and update_time
                    and isinstance(_mood, (int, float))
                    and math.isfinite(_mood)
                    and 0 <= _mood <= 24
                ):
                    facility_observation["moods"][i + 1] = _mood
                # 估算值只用于本次读数，保留与原采样时间配对的心情，避免重复扣减。
                sample_mood = _mood if update_time else agent.mood
                if training_observation is not None:
                    sample_mood = training_observation[i]["sample_mood"]
                update_args = (
                    _name,
                    sample_mood,
                    room,
                    i,
                    update_time,
                )
                related_operator = related_operators.get(i)
                record_kwargs = {}
                if update_time:
                    if (
                        _mood == 0
                        and working_time is not None
                        and working_time <= self._scheduler_now()
                    ):
                        record_kwargs["mood_event"] = "exhausted"
                    if _name == "菲亚梅塔" and related_operator:
                        record_kwargs = {
                            "related_operator": related_operator,
                            "mood_event": "fiammetta_charge",
                        }
                        if swap_recorded_at is not None:
                            record_kwargs["recorded_at"] = swap_recorded_at + timedelta(
                                seconds=1
                            )
                    if (
                        swap_recorded_at is not None
                        and _name == "菲亚梅塔"
                        and related_operator == swap_target
                    ):
                        swap_moods["before"] = _mood
                        swap_fia_snapshot = {
                            "agent_current_room": agent.current_room,
                            "is_high": agent.is_high(),
                            "agent_group": agent.group,
                        }
                    elif swap_recorded_at is not None and _name == swap_target:
                        record_kwargs = {
                            "related_operator": "菲亚梅塔",
                            "mood_event": "fiammetta_after",
                            "recorded_at": swap_recorded_at + timedelta(seconds=1),
                        }
                        swap_moods["after"] = _mood
                # 充能临时进出宿舍只更新心情采样，不清零工作消耗速度，
                # 也不把宿舍恢复或充能跳变计入工作消耗速度。
                charge_transition = (
                    self.task is not None
                    and self.task.type == TaskTypes.FIAMMETTA
                    and bool(self.task.plan)
                    and (
                        room.startswith("dorm") or agent.current_room.startswith("dorm")
                    )
                )
                if charge_transition:
                    record_kwargs["preserve_depletion_rate"] = True
                if resting_in_central:
                    record_kwargs["learn_work_rate"] = False
                elif overview is not None and update_time:
                    # 整数心情跨档不能证明实际消耗了一整点。
                    record_kwargs["learn_work_rate"] = overview.slots[
                        i
                    ].work_rate_sample
                    record_kwargs["sampled_at"] = overview.captured_at
                record_kwargs.update(recovery_context)
                if calculated_mood:
                    # 工作间按本次读房统一采样；进房读宿舍时保留各床位的采样时刻。
                    sampled_at = (
                        overview.captured_at if overview else self._scheduler_now()
                    )
                    first_sample = first_sample or sampled_at
                    if batch_dorm and update_time and slot_deadline is not None:
                        # 床位期限可能已按个人上限折算，心情演算只使用本次读到的回满倒计时。
                        recovery_deadlines[_name] = slot_deadline
                    if update_time:
                        record_kwargs["sampled_at"] = (
                            sampled_at if batch_dorm else first_sample
                        )
                high_no_time = apply_reading(
                    update_operator,
                    update_args,
                    record_kwargs,
                    previous_position,
                    working_time,
                    data,
                )
                if batch_dorm:
                    bed = recovery_bed_at(i, _name)
                    retained_bed = (
                        bed
                        if bed is not None
                        and previous_position == (room, i)
                        and bed.name == _name
                        and bed.time is not None
                        else None
                    )
                    high_no_time = (
                        i
                        if bed is not None and retained_bed is None and update_time
                        else None
                    )
                if (
                    training_observation is None
                    and high_no_time is not None
                    and high_no_time not in read_time_index
                ):
                    logger.debug(
                        f"检测到高效组休息时间数据不存在:{room},{high_no_time}"
                    )
                    read_time_index.append(high_no_time)
            else:
                _mood = -1
            data["agent"] = _name
            data["mood"] = _mood
            if (
                retain_dorm_time
                and _name != "菲亚梅塔"
                and _name in self.op_data.operators
            ):
                if batch_dorm:
                    bed = retained_bed
                else:
                    _, bed = self.op_data.get_dorm_by_name(_name, **recovery_context)
                if bed is not None and bed.name == _name and bed.time is not None:
                    ready_at = bed.time
                    # 满条仍在读秒时，已读到的 24 点期限优先于旧记录。
                    if (
                        unconfirmed_full_mood
                        and agent.upper_limit == 24
                        and slot_deadline is not None
                    ):
                        ready_at = slot_deadline
                    elif (
                        not unconfirmed_full_mood
                        and slot_deadline is not None
                        and data.get("recovery_seconds")
                    ):
                        remaining = timedelta(seconds=data["recovery_seconds"])
                        sampled_at = slot_deadline - remaining
                        if bed.time <= sampled_at and 0 <= measured < agent.upper_limit:
                            # 旧期限已到，但这张图上仍低于个人上限，按同帧心情和倒计时换算。
                            ready_at = sampled_at + remaining * (
                                (agent.upper_limit - measured) / (24 - measured)
                            )
                    data["time"] = ready_at
                    apply_reading(setattr, bed, "time", ready_at)
                    result.append(data)
                    continue
            if (
                i in read_time_index
                and not resting_in_central
                and _name != ""
                and room != "recycle"
                and not (
                    overview
                    and room in ("factory", "train")
                    and overview.slots[i].seconds is None
                )
                and (_mood >= 0 or unconfirmed_full_mood)
                and (
                    not full_work_mood
                    or full_work_deadline
                    or room not in true_exhaust_rooms
                )
            ):
                if training_observation is not None:
                    data["time"] = training_observation[i]["time"]
                elif working_time is not None:
                    data["time"] = working_time
                elif slot_deadline is not None:
                    data["time"] = slot_deadline
                elif _mood == 24 or room in ["meeting", "factory"] and not update_time:
                    data["time"] = self._scheduler_now()
                else:
                    logger.debug(f"开始记录时间:{room},{i}")
                    data["time"] = read_slot_time(i, _name)
                    if after_roster:
                        self._check_room_roster_frame(room, after_roster, sampled=True)
                refresh_fia = refresh_fia and (update_time or unconfirmed_full_mood)
                apply_reading(refresh_timer, i, data, refresh_fia)
                logger.debug(f"停止记录时间:{str(data)}")
            result.append(data)
        if (
            observation_complete
            and swap_target_snapshot is not None
            and "before" in swap_moods
            and "after" in swap_moods
        ):
            if swap_moods["after"] == 24:
                apply_reading(setattr, self.task, "fia_charge_confirmed", True)
            apply_reading(
                save_agent_action,
                swap_target,
                swap_target_snapshot["agent_current_room"],
                room,
                swap_target_snapshot["is_high"],
                swap_target_snapshot["agent_group"],
                swap_moods["before"],
                related_operator="菲亚梅塔",
                mood_event="fiammetta_before",
                current_time=swap_recorded_at,
            )
            # 充能技能以满心情触发；补记自身交换前的 24，展示时间
            # 与实读的交换后心情相差一秒，不改写实际采样或恢复计时。
            apply_reading(
                save_agent_action,
                "菲亚梅塔",
                swap_fia_snapshot["agent_current_room"],
                room,
                swap_fia_snapshot["is_high"],
                swap_fia_snapshot["agent_group"],
                24,
                related_operator=swap_target,
                mood_event="fiammetta_charge",
                current_time=swap_recorded_at,
            )
        if after_roster:
            self._check_room_roster_frame(room, after_roster)
        if counted_names is not None or short_fallback:
            check_roster_frame()
        empty_roster = (
            bool(result)
            and observation_complete
            and not any(item["agent"] for item in result)
        )
        facility = after_roster.get("facility")
        if facility and empty_roster and facility_observation is not None:
            facility_observation["state_summary"] = (
                "无人进驻，跳过订单读取"
                if facility == "trade"
                else "无人进驻，跳过产物读取"
            )
        if facility and not empty_roster:
            observed = False
            if facility == "manufacture":
                if facility_observation is not None:
                    facility_observation["failure_detail"] = "产物详情读取未完成"
                observed = self._read_room_facility_product(
                    room,
                    facility,
                    self._visible_manufacture_product(),
                    facility_observation,
                    facility_observation_scope,
                )
            elif not defer_trade_order:
                if facility_observation is not None:
                    facility_observation["failure_detail"] = "订单详情读取未完成"
                observed = self._read_room_trade_strategy(
                    room,
                    after_roster["panel"],
                    facility_observation,
                    facility_observation_scope,
                )
            if observed and observed_facilities is not None:
                observed_facilities.add(room)
        if (
            empty_roster
            and room.startswith("room_")
            and room == self.drone_room
            and self._work_room_facility(room) is None
            and (
                (overview is not None and session.title.startswith("制造站"))
                or (
                    isinstance(counted_rgb, np.ndarray)
                    and self.detect_room() == room
                    and self.detect_room_type() == "制造站"
                )
            )
        ):
            # 旧排班可能缺少类型。即使未启用产物刷新，也要跳过空制造站的定期加速。
            self.op_data.update_facility_state(room, "manufacture")
        if (
            calculated_mood
            and overview is not None
            and self.op_data.mood_model.at is not None
            and overview.captured_at < self.op_data.mood_model.at
        ):
            raise RecognizeError(f"房间 {room} 的总览截图早于心情演算时刻，重新读房")
        confirmed_at = None
        if confirmation and observation_complete:
            clicked_at, submitted = confirmation
            if self._room_matches_arrangement(room, submitted, result):
                confirmed_at = clicked_at
        batch = (
            self.op_data.mood_model.apply_room_readings(
                self.op_data,
                first_sample or self._scheduler_now(),
                recovery_deadlines=recovery_deadlines,
                confirmed_at=confirmed_at,
            )
            if calculated_mood
            else nullcontext()
        )
        with batch as recovery_moods:
            for write in room_writes:
                write()
            self._reconcile_room_observation(
                room, result, expected_agents=expected_agents, **recovery_context
            )
            if (
                retain_dorm_time
                and observation_complete
                and self.task is not None
                and self.task.type != TaskTypes.FIAMMETTA
            ):
                from arknights_mower.utils.dorm_recovery import (
                    reconcile_recovery_marker,
                )

                reconcile_recovery_marker(
                    self.op_data,
                    room,
                    result,
                    recovery_moods=recovery_moods
                    if overview is not None and recovery_deadlines
                    else None,
                )
        if released_support is not None and (
            not released_support.current_room or released_support.is_resting()
        ):
            self.op_data.refresh_idle_dorm_search(
                reason="专精协助位干员已释放", names=[released_support.name]
            )
        if room == "train":
            self.last_train_mood_read = self._scheduler_now()
        return result

    def _record_dorm_admission(self, name, room, index, previous_position):
        """实际入住后区分普通补床与集中恢复正式批次。"""
        if not room.startswith("dorm"):
            return
        task = getattr(self, "task", None)
        names = getattr(task, "plan", {}).get(room, [])
        if index >= len(names) or names[index] not in (name, "Free"):
            return
        op = self.op_data.operators[name]
        from arknights_mower.utils.urgent_recovery import recovery_owner

        requested = set(getattr(task, "urgent_recovery_request_names", ()))
        if (
            name in requested
            and getattr(task, "urgent_recovery_support_names", ())
            and recovery_owner(self.op_data, op, requested)
        ):
            self.op_data.urgent_recovery_supporters[name] = list(
                task.urgent_recovery_support_names
            )
        ordinary_plan = getattr(task, "dorm_fill_plan", {}).get(room, [])
        if (
            getattr(task, "type", None) in (TaskTypes.FILL_DORM, TaskTypes.RELEASE_DORM)
            or any(name in row for row in getattr(task, "dorm_fill_plan", {}).values())
            or index < len(ordinary_plan)
            and ordinary_plan[index] in (name, "Free")
            or getattr(task, "simple_dorm_fill", False)
        ):
            if (
                previous_position != (room, index)
                and not (previous_position[0] or "").startswith("dorm")
                and not op.is_high()
                and self.op_data.is_dynamic_dorm_position(
                    room,
                    index,
                    name,
                    group_transitions=self._execution_group_transitions(),
                )
            ):
                op.temporary_dorm_fill = True
        elif getattr(task, "type", None) in (
            TaskTypes.SHIFT_OFF,
            TaskTypes.EXHAUST_OFF,
        ):
            op.temporary_dorm_fill = False
