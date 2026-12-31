import copy
from dataclasses import dataclass
from datetime import datetime, timedelta

import numpy as np

from arknights_mower.data import agent_branch, agent_profession
from arknights_mower.solvers.base_mixin import (
    AgentCardObservationNotReady,
    AgentPageNotAdvanced,
    AgentSelectionNotReady,
    AgentSelectionPageChanged,
    agent_card_selected,
    fixed_selection_profile,
    selection_shows_power_plant,
    selection_title_matches,
)
from arknights_mower.solvers.record import get_inventory_counts
from arknights_mower.utils.device.device import Device
from arknights_mower.utils.dorm_recovery import DormRecoveryPaddingUnavailable
from arknights_mower.utils.log import logger
from arknights_mower.utils.operation_timing import timed_step
from arknights_mower.utils.operators import Operator
from arknights_mower.utils.recognize import Recognizer, Scene
from arknights_mower.utils.resting_priority import (
    RestingTier,
    crafting_rest_candidates,
    has_resting_mood,
    resting_key,
    resting_mood,
    resting_tier,
)
from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes
from arknights_mower.utils.selection_branch import (
    branch_filter_state,
    select_visible_branch,
)
from arknights_mower.utils.selection_order import (
    selection_slot,
    stationary_selection_confirm,
)
from arknights_mower.utils.station_filter import (
    station_filter_on_entry,
    station_filter_shows_all,
)
from arknights_mower.utils.task_presentation import facility_label
from arknights_mower.utils.workshop_limits import WorkshopSelectionBlocked


class TraineeCardUnavailable(AgentPageNotAdvanced):
    def __init__(self, name, op_data, error, *, candidates=None):
        from arknights_mower.utils.schedule_roster import cached_training_requirement

        self.name = name
        self.candidates = candidates
        self.source = None
        if name == "Free":
            super().__init__(f"训练位未找到可进驻的空闲干员。{error}")
            return
        operator = getattr(op_data, "operators", {}).get(name)
        details = [f"训练位选人时未识别到{name}的可选卡片。"]
        if (
            operator is not None
            and operator.current_room
            and operator.current_index >= 0
        ):
            self.source = operator.current_room, operator.current_index
            details.append(
                f"最近记录在{facility_label(operator.current_room, op_data)}第"
                f"{operator.current_index + 1}位。"
            )
        requirement = cached_training_requirement(name)
        if requirement:
            details.append(f"本地练度记录：{requirement}")
        else:
            details.append(
                "请核对游戏中的基础技能是否达到 7 级，以及是否还有技能未专三。"
            )
        super().__init__("".join(details) + f" {error}")

    def selection_wait(self, solver, task):
        from arknights_mower.utils.training_selection_recovery import (
            training_selection_wait,
        )

        source = self.source
        if source and source[0] in solver._blocked_arrangement_rooms(task, "train"):
            source = None
        return training_selection_wait(
            solver, task, self.name, source=source, candidates=self.candidates
        )


@dataclass(eq=False, slots=True)
class _ArrangementFrame:
    task: SchedulerTask
    room: str
    names: tuple[str, ...]
    recognizer: Recognizer
    device: Device
    touch_control: object | None
    image: np.ndarray | None
    gray: np.ndarray
    capture_started_at: datetime

    def matches_plan(self, task):
        return task is not None and tuple(task.plan.get(self.room, ())) == self.names

    def is_current(self, solver, image):
        # 识别器记录抓屏请求时间，这一秒包括取图和点击前的核验。
        return (
            image is not None
            and solver.task is self.task
            and self.matches_plan(solver.task)
            and self.room not in getattr(self.task, "dorm_recovery_restore", ())
            and solver.recog is self.recognizer
            and solver.device is self.device is self.recognizer.device
            and getattr(self.device, "control", None) is self.touch_control
            and self.recognizer._img is image
            and self.recognizer._gray is self.gray
            and self.recognizer.capture_started_at == self.capture_started_at
            and 0
            <= (solver._scheduler_now() - self.capture_started_at).total_seconds()
            <= 1
        )


class OperatorSelectionMixin:
    """按岗位、职业和筛选条件选取干员，核对提交前的名单。"""

    def _check_workshop_selection_mood(self, name, mood):
        """选择加工干员前复用当前卡片，低心情取消换入，未知沿用入站实读。"""
        from arknights_mower.utils.workshop_automation import workshop_task_snapshot
        from arknights_mower.utils.workshop_limits import workshop_material_block_reason

        if name != self.task.meta_data or mood is None:
            return
        observed_at = self._scheduler_now()
        self.op_data.dorm_mood_estimates[name] = (mood, observed_at)
        mood = int(mood)
        if getattr(self.op_data, "mood_calculation_enabled", False):
            self.op_data.mood_model.observe(name, mood, observed_at)
        snapshot = workshop_task_snapshot(self.task)
        setting = (
            next((item for item in snapshot.settings if item.operator == name), None)
            if snapshot is not None
            else None
        )
        if setting is None:
            raise WorkshopSelectionBlocked("加工配置已更新")
        reason = workshop_material_block_reason(
            name, setting.items, get_inventory_counts(), mood
        )
        if mood < 1 or reason:
            raise WorkshopSelectionBlocked(reason or "心情不足1点")

    def _select_sorted_dorm_targets(self, targets, *, mood_check, mood_estimates):
        if not isinstance(getattr(self.recog, "_img", None), np.ndarray):
            return []
        chosen = []
        visible = set(targets)
        for name in targets:
            if name not in visible:
                continue
            if chosen:
                self.recog.update()
            if self.find("connecting"):
                break
            if self._profession_filter_buttons(stationary_only=True) != (
                ("confirm_blue", 1724, 990),
            ):
                break
            self.require_agent_selection_page()
            page = self.current_search_page(full_scan=True)
            if page is None:
                break
            visible = {candidate for candidate, _ in page.page}
            matches = [scope for candidate, scope in page.page if candidate == name]
            if (
                len(matches) != 1
                or matches[0][1][0] > 1790
                or agent_card_selected(page.image, matches[0]) is None
            ):
                break
            hits, _ = self.scan_agent(
                [name],
                observation=page,
                mood_check=mood_check,
                mood_estimates=mood_estimates,
            )
            if not hits:
                break
            chosen.extend(hits)
        return chosen

    def _ranked_first_page_order(
        self,
        room,
        profession,
        target,
        selected,
        page,
        order,
        *,
        profession_page,
        product,
    ):
        """从已确认的排序页选择能容纳目标完整名次区间的排序。"""
        criterion, ascending = order
        if criterion != "技能" and (criterion != "效率" or not product):
            return None
        img = getattr(self.recog, "_img", None)
        if not isinstance(img, np.ndarray) or img.shape != (1080, 1920, 3):
            return None
        visible = self._cards_before_profession_sidebar(page)
        if not visible or not all(
            name
            and abs(scope[0][0] - (630 + i // 2 * 216)) < 30
            and abs(scope[0][1] - (488 + i % 2 * 421)) < 10
            for i, (name, scope) in enumerate(visible)
        ):
            return None
        names = [name for name, _ in visible]
        if len(set(names)) != len(names):
            return None
        available = len(names) - len(selected)
        if available < 1 or set(names[: len(selected)]) != selected:
            return None
        facility = {
            "meeting": "MEETING",
            "contact": "HIRE",
            "recycle": "RECYCLE",
            "factory": "WORKSHOP",
        }.get(room)
        if not facility and room.startswith("room_"):
            facility = next(
                (
                    game_type
                    for title, game_type in (
                        ("manufacture", "MANUFACTURE"),
                        ("trade", "TRADING"),
                        ("power", "POWER"),
                    )
                    if selection_title_matches(img, title)
                ),
                None,
            )
        if not facility:
            return None
        from arknights_mower.utils.selection_skill_rank import (
            selection_efficiency_rank,
            selection_skill_rank,
        )

        def lookup(name, by):
            if by == "技能":
                return selection_skill_rank(facility, profession, name, selected)
            return selection_efficiency_rank(
                facility, profession, name, selected, product=product
            )

        rank = lookup(target, criterion)
        if not rank:
            return None
        choice = order
        if profession_page:
            if rank[ascending][0] <= available:
                return None
            if rank[not ascending][1] <= available:
                choice = (criterion, not ascending)
            elif criterion == "技能" and product:
                efficiency = lookup(target, "效率")
                if not efficiency:
                    return None
                choice = next(
                    (
                        ("效率", direction)
                        for direction in (False, True)
                        if efficiency[direction][1] <= available
                    ),
                    None,
                )
                if choice is None:
                    return None
            else:
                return None
            if branch_filter_state(img, profession) != (False, False) or any(
                agent_profession.get(name) != profession
                for name in names[len(selected) :]
            ):
                return None
            # 已经亮起同一职业时，旧的滚动位置可能保留，需实证列表起点。
            unselected = names[len(selected) :]
            first = lookup(unselected[0], criterion)
            if not first:
                return None
            start, end = first[ascending]
            if start != 1 or end > available:
                return None
            for name in unselected[1:end]:
                member = lookup(name, criterion)
                if not member or member[ascending] != (start, end):
                    return None
        elif rank[ascending][1] > available:
            return None
        if any(
            agent_card_selected(img, scope) is not (name in selected)
            for name, scope in visible
        ):
            return None
        if self.detect_arrange_order(room) != order:
            return None
        self.require_agent_selection_page()
        return choice if station_filter_shows_all(img, self.read_screen) else None

    def _skill_profession_page(self, room, profession, order, selected, page, *, first):
        img = getattr(self.recog, "_img", None)
        if (
            not room.startswith("room_")
            or profession == "ALL"
            or order[0] != "技能"
            or not isinstance(img, np.ndarray)
            or img.shape != (1080, 1920, 3)
            or self.detect_arrange_order(room) != order
            or branch_filter_state(img, profession) != (False, False)
            or self._profession_filter_buttons(stationary_only=True)
            != (("confirm_blue", 1609, 990),)
        ):
            return None
        visible = self._cards_before_profession_sidebar(page)
        names = tuple(name for name, _ in visible)
        if (
            len(names) < 5
            or not all(names)
            or len(set(names)) != len(names)
            or (first and set(names[: len(selected)]) != set(selected))
            or any(
                abs(scope[0][0] - (630 + i // 2 * 216)) > 30
                or abs(scope[0][1] - (488 + i % 2 * 421)) > 10
                or agent_card_selected(img, scope) is not (name in selected)
                or (name not in selected and agent_profession.get(name) != profession)
                for i, (name, scope) in enumerate(visible)
            )
        ):
            return None
        facility = next(
            (
                name
                for name in ("manufacture", "trade", "power")
                if selection_title_matches(img, name)
            ),
            None,
        )
        if not facility:
            return None
        self.require_agent_selection_page()
        # 相同的已识别进驻标题才可复用，名称和坐标不跨选人输入保存。
        label = np.packbits(np.min(img[35:82, 1600:1715], axis=2) > 180).tobytes()
        prefix = names[: len(selected)] if first else tuple(selected)
        return (facility, profession, order, prefix, label), names

    def _remember_skill_successor(self, first, room, page):
        pairs = self.__dict__.get("_profession_search_pages")
        if pairs is None or not first:
            return
        key, left = first
        _, profession, order, selected, _ = key
        second = self._skill_profession_page(
            room, profession, order, selected, page, first=False
        )
        if not second or second[0] != key:
            return
        right = second[1]
        overlap = next(
            (
                n
                for n in range(min(len(left), len(right)) - 1, 1, -1)
                if left[-n:] == right[:n]
            ),
            0,
        )
        if not overlap or not set(left).isdisjoint(right[overlap:]):
            return
        key = (*key, left[-3:])
        if key not in pairs and not station_filter_shows_all(
            self.recog.img, self.read_screen
        ):
            return
        if key not in pairs and len(pairs) >= 24:
            pairs.pop(next(iter(pairs)))
        pairs[key] = left + right[overlap:]

    def _select_visible_profession_target(
        self, room, order, profession, target, selected, observation
    ):
        if observation is None or observation.image is not getattr(
            self.recog, "_img", None
        ):
            return False
        candidate = observation.page
        if self.low_frame_rate_mode:
            page = self.wait_for_agent_page(
                full_scan=False, observation=observation, exclude_sidebar=True
            )
            if not self.same_agent_page(page, candidate):
                return False
        else:
            page = observation.consume(self.recog, full_scan=False, train=False)
            if not page:
                return False
        img = self.recog.img
        self.require_agent_selection_page()
        if (
            self.find("connecting")
            or self.detect_arrange_order(room) != order
            or self._profession_filter_buttons(stationary_only=True)
            != (("confirm_blue", 1609, 990),)
            or branch_filter_state(img, profession) != (False, False)
        ):
            return False
        names = [name for name, _ in page]
        if (
            target not in names
            or len(set(names)) != len(names)
            or set(names[: len(selected)]) != selected
            or any(
                agent_card_selected(img, scope) is not (name in selected)
                or (name not in selected and agent_profession.get(name) != profession)
                for name, scope in page
            )
            or self.recog.img is not img
        ):
            return False
        self._select_named_card(
            target,
            page[names.index(target)][1],
            interval=0.2 if self.low_frame_rate_mode else 0,
        )
        return True

    def _selection_confirm(self):
        """仅判断普通选人页是否到位及侧栏状态，点击仍需单独定位。"""
        img = getattr(getattr(self, "recog", None), "_img", None)
        return stationary_selection_confirm(img) or self.find("confirm_blue")

    def _entry_resident_scopes(self, frame, image, residents, *, full_scan):
        """普通换班撤人前，核对进页原帧上的全部姓名、蓝框和连续序号。"""
        if (
            frame is None
            or frame.image is not image
            or not self._selection_frame_current(frame, image)
            or self.recog.scene != Scene.INFRA_ARRANGE_ORDER
            or not stationary_selection_confirm(image)
            or self.find("connecting")
            or self.find("loading")
        ):
            return None
        self.require_agent_selection_page()
        observation = self.current_search_page(full_scan=full_scan)
        if not observation or observation.image is not image:
            return None
        scopes = {}
        numbers = set()
        for name, scope in observation.page:
            resident = name in residents
            if name in scopes or agent_card_selected(image, scope) is not resident:
                return None
            scopes[name] = scope
            if resident:
                numbers.add(selection_slot(image, scope))
        if numbers != set(range(1, len(residents) + 1)):
            return None
        if not self._verified_selection_button(frame.room, frame):
            return None
        return scopes

    def _prepare_named_station_filter(self) -> str | None:
        """“未进驻”可能让名单为空，须在清空暂选和读卡之前处理。"""
        frame = getattr(getattr(self, "recog", None), "_img", None)
        current = station_filter_on_entry(frame, self.read_screen)
        if current != "未进驻":
            return current
        self.require_agent_selection_page()
        if self.find("connecting") or not self._selection_confirm():
            raise AgentSelectionNotReady("选人页尚未就绪，无法解除进驻筛选")
        return self.agent_station_filter("全部")

    @timed_step("selection")
    @fixed_selection_profile
    def choose_agent(
        self,
        agents: list[str],
        room: str,
        fast_mode=True,
        train_index=0,
        preserve_dorm_occupants=False,
        choose_error=0,
        dorm_mood_candidates=None,
        recovery_padding=False,
        fresh_room_entry=False,
        two_slot_room=False,
        selection_product=None,
    ) -> _ArrangementFrame | bool | None:
        """放弃暂选返回 False。普通换班可将最终核验帧交给紧邻的首次确认。"""
        max_swipe = 50
        task = getattr(self, "task", None)
        named_dorm_entry = (
            fresh_room_entry
            and room.startswith("dorm")
            and fast_mode
            and not choose_error
            and not preserve_dorm_occupants
            and not recovery_padding
            and bool(agents)
            and all(name not in ("", "Free", "Current") for name in agents)
            and self._is_ordinary_facility_arrangement(task)
            and getattr(task, "type", None)
            not in (TaskTypes.RE_ORDER, TaskTypes.FILL_DORM, TaskTypes.RELEASE_DORM)
        )
        if getattr(task, "emergency_staffing", False):
            fast_mode = False
        # 记录进页时的任务与设备。后续若切换筛选或排序，不能用新画面冒充进页帧。
        resident_frame = None
        if (
            fresh_room_entry
            and room.startswith("room_")
            and fast_mode
            and not choose_error
            and getattr(task, "type", None) in (TaskTypes.SHIFT_ON, TaskTypes.SHIFT_OFF)
            and not self.low_frame_rate_mode
        ):
            resident_frame = self._arrangement_frame(
                room,
                tuple(agents),
                self._scheduler_now()
                - timedelta(milliseconds=self.performance_profile.screenshot_interval),
                task,
            )
        station_filter = None
        if any(name not in ("", "Free", "Current") for name in agents):
            station_filter = self._prepare_named_station_filter()
        review = (
            self.refresh_dorm_selection_candidates(agents, room)
            if not preserve_dorm_occupants and not recovery_padding
            else None
        )
        mood_fallback = (
            self.prepare_dorm_selection(
                agents,
                room,
                preserve_dorm_occupants=preserve_dorm_occupants,
                review=review,
            )
            if dorm_mood_candidates is None or review is not None
            else dorm_mood_candidates
        )
        if not preserve_dorm_occupants:
            self._check_group_shift_targets(agents, room, reason="选人前恢复原任务目标")
        if (
            review is not None
            and fast_mode
            and not choose_error
            and self._is_ordinary_facility_arrangement(task)
        ):
            # 心情升序首屏可能看不到原住客。取消暂选后由换班入口实读核对床位。
            current = self.op_data.get_current_room(room, True)
            if current == agents + [""] * (len(current) - len(agents)):
                self._update_facility_arrangement_log(room, agents)
                self._cancel_unchanged_dorm_selection()
                logger.info(f"{room} 补位复核后名单与床位未变，保留原驻员")
                return False
        fallback_selected = []
        padding_selected = []
        selection_mood_check = (
            self._check_workshop_selection_mood
            if room == "factory"
            and task is not None
            and task.type == TaskTypes.WORKSHOP
            and not task.plan
            and getattr(self, "_workshop_selection_target", None) == task.meta_data
            and task.meta_data in agents
            else None
        )
        if (
            room.startswith("dorm")
            and not preserve_dorm_occupants
            and not recovery_padding
            and getattr(task, "type", None) != TaskTypes.FIAMMETTA
        ):
            selection_mood_check = self._dorm_entry_mood_check(agents, room)
        # Free 已尝试满心情和未登记空闲者兜底，明确留空的位置不参与选人。
        room_targets = agents
        occupied_slots = [index for index, name in enumerate(agents) if name]
        if "" in agents:
            fast_mode = False
            agents = [item for item in agents if item != ""]

        def fill_free(name):
            index = agents.index("Free")
            agents[index] = name
            room_targets[occupied_slots[index]] = name

        agent = copy.deepcopy(agents)
        exists = []
        if fast_mode:
            current_room = self.op_data.get_current_room(room, True)
        is_dorm = room.startswith("dorm")
        default_order = ("心情", True) if is_dorm else ("工作状态", False)

        def name_search_order(name):
            if not name or name in ("Current", "Free"):
                return default_order
            _, (criterion, ascending) = self.get_order(name)
            if is_dorm and not (
                name in self.op_data.operators
                and self.op_data.operators[name].room.startswith("dormitory")
            ):
                return "心情", True
            if criterion == "信赖值":
                return default_order
            if isinstance(ascending, str):
                ascending = ascending == "true"
            return criterion, ascending

        entry_order = search_order = self.detect_arrange_order(room)
        assistant_page = None
        if (
            room == "train"
            and train_index == 0
            and fast_mode
            and not choose_error
            and len(agents) == 1
            and agents[0] not in ("", "Current", "Free")
            and current_room
            and not current_room[0]
            and agents[0] not in current_room
            and search_order is not None
            and search_order[0] != "信赖值"
            and isinstance(getattr(self.recog, "_img", None), np.ndarray)
        ):
            buttons = self._profession_filter_buttons(stationary_only=True)
            if len(buttons) == 1 and buttons[0][0] == "confirm_blue":
                page = self.current_search_page(full_scan=buttons[0][1] > 1650)
                if page and sum(name == agents[0] for name, _ in page.page) == 1:
                    self.require_agent_selection_page()
                    assistant_page = page
        entry_frame = getattr(self.recog, "_img", None) if fresh_room_entry else None
        if search_order is None or search_order[0] == "信赖值":
            entry_frame = None
            # 信赖排序用百分比覆盖姓名。差量撤人、识别卡片及读序号前先恢复姓名。
            wanted = next(
                (name for name in agents if name not in ("", "Current", "Free")), None
            )
            search_order = default_order if is_dorm else name_search_order(wanted)
            self.switch_arrange_order(
                search_order[0], room, search_order[1], refresh=False
            )
        sidebar_covers_cards = False
        dorm_scopes = {}
        verified_recovery_slots = 0
        if assistant_page is not None:
            sidebar_covers_cards = not assistant_page.full_scan
        elif (
            named_dorm_entry
            and fast_mode
            and not mood_fallback
            and "Free" not in agents
            and isinstance(entry_frame, np.ndarray)
            and self._profession_filter_buttons(stationary_only=True)
            == (("confirm_blue", 1609, 990),)
            and [
                label
                for i, label in enumerate(self.profession_labels)
                if self._profession_highlighted((1918, 135 + 110 * i))
            ]
            == ["ALL"]
        ):
            self.require_agent_selection_page()
            sidebar_covers_cards = True
        elif fresh_room_entry and not is_dorm and agents and "Free" not in agents:
            confirm = self._selection_confirm()
            if not confirm:
                entry_frame = None
            sidebar_covers_cards = not confirm or confirm[0][0] <= 1650
            if not room.startswith("room") and not (
                confirm
                and sidebar_covers_cards
                and self._profession_highlighted((1918, 135))
            ):
                self.profession_filter()
                sidebar_covers_cards = False
        else:
            self.profession_filter()
        if fast_mode:
            if room.startswith("dorm"):
                # 缓存只提供名单，差量取消必须使用页面实际卡片顺序。
                # 意外入住或缺人时完整重选，不能把错人当作原宿管保留。
                residents = [n for n in current_room if n]
                if sidebar_covers_cards:
                    try:
                        current_room = self.wait_for_arranged_agents(
                            residents,
                            ordered=False,
                            full_scan=False,
                            visible_only=True,
                            card_scopes=dorm_scopes,
                        )
                    except AgentSelectionPageChanged:
                        raise
                    except AgentSelectionNotReady:
                        current_room = None
                    if current_room is None or any(
                        not (scope := dorm_scopes.get(name)) or scope[1][0] > 1790
                        for name in residents
                    ):
                        self.profession_filter()
                        sidebar_covers_cards = False
                if not sidebar_covers_cards:
                    try:
                        current_room = self.wait_for_arranged_agents(
                            residents, ordered=False
                        )
                    except AgentSelectionPageChanged:
                        raise
                    except AgentSelectionNotReady:
                        current_room = None
                if current_room is None:
                    logger.info(f"{room} 实际已选名单与缓存不一致，改为完整选人")
                    fast_mode = False
                    current_room = []
            # 如果空位置进房间会被向前挤
            # 训练室的协助位和训练位固定，空协助位不能让训练位前移。
            if room != "train":
                current_room = sorted(current_room, key=lambda x: x == "")
            differences = []
            for i in range(len(current_room)):
                if current_room[i] not in agents:
                    differences.append(i)
                else:
                    exists.append(current_room[i])
            if room == "train":
                differences = [x for x in differences if x == train_index]
            differences = [pos for pos in differences if current_room[pos]]
            if differences and is_dorm and sidebar_covers_cards:
                points = [dorm_scopes[current_room[pos]] for pos in differences]
            elif differences and fresh_room_entry and room.startswith("room"):
                residents = [name for name in current_room if name]
                scopes = self._entry_resident_scopes(
                    resident_frame,
                    entry_frame,
                    residents,
                    full_scan=not sidebar_covers_cards,
                )
                if scopes is None:
                    scopes = {}
                    actual = self.wait_for_arranged_agents(
                        residents,
                        ordered=False,
                        full_scan=not sidebar_covers_cards,
                        visible_only=True,
                        card_scopes=scopes,
                    )
                    if actual is None:
                        scopes.clear()
                points = [scopes.get(current_room[pos]) for pos in differences]
                if any(
                    scope is None or (sidebar_covers_cards and scope[1][0] > 1790)
                    for scope in points
                ):
                    fast_mode = False
                    exists.clear()
                    points = []
            else:
                points = [
                    (
                        self.recog.w * self.agent_selection_positions[pos][0],
                        self.recog.h * self.agent_selection_positions[pos][1],
                    )
                    for pos in differences
                ]
            resident_frame = None
            for point in points:
                entry_frame = None
                self.tap(point, interval=0.2 if self.low_frame_rate_mode else 0)
            agent = [x for x in agents if x not in exists]
            if (
                recovery_padding
                and preserve_dorm_occupants
                and is_dorm
                and not choose_error
                and len(set(current_room)) == len(current_room) == 5
                and 1 < len(agents) < 5
                and "Free" not in agents
                and len(agent) <= 1
                and set(exists) == set(agents[: len(exists)])
                and self.verified_recovery_prefix(current_room, agents[: len(exists)])
            ):
                verified_recovery_slots = len(exists)
        room_name = self.translate_room(room)
        if agent:
            logger.info(
                f"安排干员：{'、'.join(agent)} → {room_name}",
                extra={"log_room": room, "log_agents": list(agent)},
            )
        else:
            logger.debug(f"{room_name} 没有需要新安排的干员")
        production = room.startswith("room")
        search_branches = bool(self.op_data.profession_filter)
        first_time = True
        free_num = agent.count("Free")
        agent = [name for name in agent if name != "Free"]
        right_swipe = 0
        logger.debug(f"上次进入房间为：{self.last_room},本次房间为：{room}")
        if not agents and not fast_mode:
            self.clear_agent_selection(room)
        last_special_filter = "ALL"
        observation = assistant_page
        previous_page = None
        last_scanned_page = ()
        profession_pages = (
            self.__dict__.get("_profession_search_pages") if production else None
        )
        pending_skill_page = None
        exhausted_filters = set()
        tried_branches = set()
        probed_pages = set()
        ranked_targets = set()
        active_branch = None

        def target_profession(name):
            profession = agent_profession.get(name)
            if (
                name == "阿米娅"
                or (production and not search_branches)
                or profession not in self.profession_labels
                or profession in exhausted_filters
            ):
                return "ALL"
            return profession

        def uses_tail_search(name):
            return (
                not self.low_frame_rate_mode
                and fast_mode
                and is_dorm
                and target_profession(name) != "ALL"
                and name in self.op_data.operators
                and self.op_data.operators[name].is_resting()
                and name not in self.choose_error
            )

        def set_search_profession(
            profession, *, clear_branch=False, visible_target=None
        ):
            nonlocal last_special_filter, sidebar_covers_cards, active_branch
            nonlocal right_swipe, observation, previous_page, pending_skill_page
            pending_skill_page = None
            if clear_branch and profession != "ALL":
                self.profession_filter("ALL")
            self.profession_filter(profession)
            last_special_filter = profession
            sidebar_covers_cards = True
            active_branch = None
            right_swipe = 0
            previous_page = observation = None
            if profession != "ALL":
                observation = self.current_search_page(
                    full_scan=False,
                    before=last_scanned_page,
                    profession=profession,
                    visible_target=visible_target,
                )

        def broaden_search(target):
            profession = last_special_filter
            if active_branch:
                logger.debug(f"{active_branch}分支未找到{target}，返回职业列表继续查找")
                set_search_profession(profession, clear_branch=True)
            else:
                logger.debug(f"{profession}筛选未找到{target}，改用全部职业继续查找")
                exhausted_filters.add(profession)
                set_search_profession("ALL")

        def recover_unreadable_filter(target):
            if not search_branches or last_special_filter == "ALL":
                return False
            self.require_agent_selection_page()
            if not self.find("confirm_blue") and not (
                room == "train" and self.find("confirm_train")
            ):
                return False
            broaden_search(target)
            return True

        def recover_station_filter(restrictions):
            nonlocal station_filter, right_swipe, observation, previous_page
            if station_filter == "全部":
                return False
            self.recog.update()
            self.require_agent_selection_page()
            if self.find("connecting") or not self.find("confirm_blue"):
                return False
            try:
                current = self.agent_station_filter()
            except AgentSelectionPageChanged:
                raise
            except AgentSelectionNotReady:
                return False
            if current not in restrictions:
                return False
            station_filter = self.agent_station_filter("全部")
            previous_page = observation = None
            if right_swipe or not fresh_room_entry:
                right_swipe, observation = self.swipe_left(
                    1, last_special_filter, return_page=True
                )
            logger.debug(f"已解除进驻筛选“{current}”，继续查找{agent}")
            return True

        named_slots = (
            {name: slot for slot, name in enumerate(agents)}
            if production and len(agent) > 1
            else None
        )

        def scan_named():
            nonlocal last_scanned_page, pending_skill_page
            first, pending_skill_page = pending_skill_page, None
            chosen, last_scanned_page = self.scan_agent(
                agent,
                full_scan=not sidebar_covers_cards,
                exclude_sidebar=sidebar_covers_cards,
                target_slots=named_slots,
                observation=observation,
                mood_check=selection_mood_check,
                mood_estimates=self.op_data.dorm_mood_estimates
                if is_dorm and preserve_dorm_occupants
                else None,
            )
            if first:
                self._remember_skill_successor(first, room, last_scanned_page)
            return chosen, last_scanned_page

        def swipe_search_page(page, *, full_scan, first=None):
            nonlocal pending_skill_page
            pending_skill_page = None
            if (
                first is None
                and profession_pages is not None
                and not active_branch
                and last_special_filter != "ALL"
                and right_swipe == 0
                and search_order[0] == "技能"
                and self._is_ordinary_facility_arrangement(task)
            ):
                selected = set(agents) - set(agent) - {"", "Free", "Current"}
                first = self._skill_profession_page(
                    room, last_special_filter, search_order, selected, page, first=True
                )
            moved, after = self.swipe_agent_page(
                page, agent, full_scan=full_scan, return_page=True
            )
            if first and moved == 1:
                if after and after.page:
                    self._remember_skill_successor(first, room, after.page)
                else:
                    pending_skill_page = first
            return moved, after

        if agent:
            if not fast_mode:
                self.clear_agent_selection(room)
            elif (
                production
                and entry_frame is not None
                and entry_frame is getattr(self.recog, "_img", None)
            ):
                observation = self.current_search_page(
                    full_scan=not sidebar_covers_cards
                )
            try:
                scan_named()
            except AgentCardObservationNotReady:
                if not (is_dorm and sidebar_covers_cards):
                    raise
                self.require_agent_selection_page()
            observation = None
            if is_dorm and sidebar_covers_cards and agent:
                # 右栏外仍可能有目标；按原有全宽名单重新定位后再切职业。
                self.profession_filter()
                sidebar_covers_cards = False
                scan_named()
                observation = None
            if assistant_page is not None and agent:
                self.profession_filter()
                sidebar_covers_cards = False
                assistant_page = None
            if any(
                (op := self.op_data.operators.get(name)) is not None
                and getattr(op, "current_room", "") not in ("", room)
                and getattr(op, "current_index", -1) >= 0
                for name in agent
            ) and recover_station_filter(("未进驻",)):
                scan_named()
                observation = None
        while agent:
            if uses_tail_search(agent[0]):
                # 同职业先顺路找普通目标，再跳末页。
                profession = target_profession(agent[0])
                for index, name in enumerate(agent[1:], 1):
                    if target_profession(name) == profession and not uses_tail_search(
                        name
                    ):
                        agent.insert(0, agent.pop(index))
                        break

            target = agent[0]
            profession = target_profession(target)
            branch = (
                agent_branch.get(target)
                if search_branches and profession != "ALL"
                else None
            )
            if active_branch and (
                branch != active_branch or profession != last_special_filter
            ):
                set_search_profession(
                    profession, clear_branch=profession == last_special_filter
                )
            order = name_search_order(target)
            use_rank = (
                (production or room in ("meeting", "contact", "recycle", "factory"))
                and search_branches
                and profession != "ALL"
                and not active_branch
                and not choose_error
                and not getattr(task, "emergency_staffing", False)
                and target not in ranked_targets
                and (fresh_room_entry or fast_mode)
                and right_swipe == 0
            )
            selected = set(agents) - set(agent) - {"", "Free", "Current"}
            # 侧栏前能完整显示五列。扣除已选卡片后，小分支直接筛选。
            tail_search = (
                uses_tail_search(target)
                and not active_branch
                and not (
                    branch
                    and not choose_error
                    and sum(label == branch for label in agent_branch.values())
                    + len(selected)
                    <= 10
                )
            )
            if (
                use_rank
                and order != search_order
                and profession != last_special_filter
                and self._ranked_first_page_order(
                    room,
                    profession,
                    target,
                    selected,
                    last_scanned_page,
                    search_order,
                    profession_page=False,
                    product=selection_product,
                )
            ):
                ranked_targets.add(target)
                previous_filter = last_special_filter
                try:
                    set_search_profession(profession)
                except AgentSelectionPageChanged:
                    raise
                except AgentSelectionNotReady:
                    self.require_agent_selection_page()
                    set_search_profession(previous_filter)
                else:
                    try:
                        changed, _ = scan_named()
                    except AgentCardObservationNotReady:
                        self.require_agent_selection_page()
                        changed = target not in agent
                    observation = None
                    if changed:
                        continue
            if not active_branch and search_order != order:
                prefiltered = (
                    production
                    and fresh_room_entry
                    and fast_mode
                    and first_time
                    and not choose_error
                    and self._is_ordinary_facility_arrangement(task)
                    and last_special_filter == "ALL"
                    and profession != "ALL"
                    and target in self.op_data.profession_filter
                    and search_order == entry_order
                    and search_order[0] in ("工作状态", "心情")
                    and isinstance(getattr(self.recog, "_img", None), np.ndarray)
                )
                if prefiltered:
                    # 配置要求切到此职业。先看原排序同一页的实名卡，再决定是否改排序。
                    try:
                        set_search_profession(profession, visible_target=target)
                        visible = (
                            {name for name, _ in observation.page}
                            if observation
                            else set()
                        )
                        found = self._select_visible_profession_target(
                            room,
                            search_order,
                            profession,
                            target,
                            selected,
                            observation,
                        )
                    except AgentSelectionPageChanged:
                        raise
                    except AgentSelectionNotReady:
                        self.require_agent_selection_page()
                        if last_special_filter != profession:
                            set_search_profession("ALL")
                            prefiltered = False
                    else:
                        if found:
                            agent.remove(target)
                            first_time = False
                            observation = None
                            if visible.intersection(agent):
                                try:
                                    scan_named()
                                except AgentCardObservationNotReady:
                                    self.require_agent_selection_page()
                            continue
                    if prefiltered and branch_filter_state(
                        getattr(self.recog, "_img", None), profession
                    ) != (False, False):
                        last_special_filter = None
                self.switch_arrange_order(order[0], room, order[1], refresh=False)
                search_order = order
                previous_page = observation = None
                if production and target not in self.op_data.profession_filter:
                    # 切换排序后先选可见目标，配置了职业筛选的干员直接进入对应职业。
                    changed, _ = scan_named()
                    if changed:
                        first_time = False
                        continue
                elif (
                    is_dorm
                    and fast_mode
                    and not choose_error
                    and target not in self.choose_error
                    and not self.low_frame_rate_mode
                    and last_special_filter == "ALL"
                    and profession != "ALL"
                    and not sidebar_covers_cards
                ):
                    chosen = self._select_sorted_dorm_targets(
                        [
                            name
                            for name in agent
                            if name not in self.choose_error
                            and target_profession(name) == profession
                        ],
                        mood_check=selection_mood_check,
                        mood_estimates=self.op_data.dorm_mood_estimates
                        if preserve_dorm_occupants
                        else None,
                    )
                    if chosen:
                        for name in chosen:
                            agent.remove(name)
                        first_time = False
                        continue
                if profession == last_special_filter and not prefiltered:
                    right_swipe, observation = self.swipe_left(
                        right_swipe, last_special_filter, return_page=True
                    )
            first_time = False
            if profession != last_special_filter:
                set_search_profession(profession)

            if (
                tail_search
                and observation
                and any(name == target for name, _ in observation.page)
            ):
                tail_search = False
            if tail_search:
                before = observation.page if observation else last_scanned_page
                right_swipe = 1
                try:
                    observation = self.resting_tail_page(target, before)
                except AgentCardObservationNotReady:
                    # 尚未点选卡片，确认仍在选人页才允许重置职业筛选。
                    self.recog.update()
                    self.require_agent_selection_page()
                    if self.find("connecting") or not self.find("confirm_blue"):
                        raise
                    self.choose_error.add(target)
                    set_search_profession(profession, clear_branch=True)
                    continue
            try:
                changed, ret = scan_named()
            except AgentCardObservationNotReady:
                if recover_unreadable_filter(target):
                    continue
                raise
            observation = None
            if tail_search and target in agent:
                self.choose_error.add(target)
                right_swipe, observation = self.swipe_left(
                    right_swipe, last_special_filter, return_page=True
                )
                previous_page = None
                continue
            if changed:
                if production and profession != "ALL":
                    agent.sort(
                        key=lambda name: (
                            target_profession(name) != profession,
                            bool(active_branch)
                            and agent_branch.get(name) != active_branch,
                        )
                    )
                continue
            if (
                use_rank
                and target not in ranked_targets
                and (
                    ranked_order := self._ranked_first_page_order(
                        room,
                        profession,
                        target,
                        selected,
                        ret,
                        search_order,
                        profession_page=True,
                        product=selection_product,
                    )
                )
            ):
                ranked_targets.add(target)
                criterion, ascending = ranked_order
                logger.debug(
                    f"{room} {profession} 按{criterion}{'升序' if ascending else '降序'}首屏查找{target}"
                )
                try:
                    self.switch_arrange_order(criterion, room, ascending, refresh=False)
                    page = self.wait_for_agent_page(
                        full_scan=False, before=ret, exclude_sidebar=True
                    )
                except AgentSelectionPageChanged:
                    raise
                except AgentSelectionNotReady:
                    page = ()
                stable_image = self.recog.img if page else None
                target_scopes = [scope for name, scope in page if name == target]
                self.require_agent_selection_page()
                if (
                    len(target_scopes) == 1
                    and self.detect_arrange_order(room) == ranked_order
                    and branch_filter_state(self.recog.img, profession)
                    == (False, False)
                    and target
                    in self.observe_agent_moods(
                        page, [target], None, False, mood_check=selection_mood_check
                    )
                    and self.recog.img is stable_image
                ):
                    try:
                        self._select_named_card(
                            target,
                            target_scopes[0],
                            interval=0.2 if self.low_frame_rate_mode else 0,
                        )
                    except AgentCardObservationNotReady:
                        self.require_agent_selection_page()
                    else:
                        search_order = ranked_order
                        agent.remove(target)
                        continue
                self.switch_arrange_order(
                    search_order[0], room, search_order[1], refresh=False
                )
                observation = previous_page = None
                continue
            if (
                isinstance(branch, str)
                and branch
                and not active_branch
                and not choose_error
                and (right_swipe == 0 or (profession, branch) in probed_pages)
                and (profession, branch) not in tried_branches
            ):
                first = None
                probe = False
                if (
                    (profession, branch) not in probed_pages
                    and right_swipe == 0
                    and search_order[0] == "技能"
                    and profession_pages
                    and self._is_ordinary_facility_arrangement(task)
                ):
                    tail = tuple(name for name, _ in ret[-3:])
                    if any(
                        key[1] == profession
                        and key[2] == search_order
                        and set(key[3]) == selected
                        and key[-1] == tail
                        and self.next_page_may_contain(ret, history, target)
                        for key, history in profession_pages.items()
                    ):
                        first = self._skill_profession_page(
                            room, profession, search_order, selected, ret, first=True
                        )
                        probe = first is not None and self.next_page_may_contain(
                            ret, profession_pages.get((*first[0], tail), ()), target
                        )
                if probe:
                    probed_pages.add((profession, branch))
                    try:
                        moved, observation = swipe_search_page(
                            ret, full_scan=False, first=first
                        )
                    except (AgentPageNotAdvanced, AgentCardObservationNotReady):
                        self.require_agent_selection_page()
                    else:
                        right_swipe += moved
                        continue
                tried_branches.add((profession, branch))
                if select_visible_branch(self, profession, branch):
                    active_branch = branch
                    right_swipe = 0
                    sidebar_covers_cards = True
                    previous_page = None
                    observation = self.current_search_page(
                        full_scan=False,
                        before=ret,
                        profession=profession,
                        branch=branch,
                    )
                else:
                    set_search_profession(profession, clear_branch=True)
                continue
            try:
                if right_swipe >= max_swipe or (
                    not self.low_frame_rate_mode
                    and right_swipe >= 3
                    and ret == previous_page
                ):
                    raise AgentPageNotAdvanced("干员列表已到末尾，返回房间重试")
                previous_page = ret
                moved, observation = swipe_search_page(
                    ret, full_scan=not sidebar_covers_cards
                )
                right_swipe += moved
            except AgentCardObservationNotReady:
                if recover_unreadable_filter(target):
                    continue
                raise
            except AgentPageNotAdvanced:
                if sidebar_covers_cards or (search_branches and profession != "ALL"):
                    self.require_agent_selection_page()
                if sidebar_covers_cards:
                    self._close_profession_filter()
                    sidebar_covers_cards = False
                    try:
                        changed, _ = scan_named()
                    except AgentCardObservationNotReady:
                        if recover_unreadable_filter(target):
                            continue
                        raise
                    if changed:
                        continue
                if search_branches and profession != "ALL":
                    broaden_search(target)
                    continue
                restrictions = ("未进驻", "宿舍锁定") if production else ("未进驻",)
                if recover_station_filter(restrictions):
                    continue
                self.choose_error.add(target)
                if choose_error >= 2 and room == "train":
                    logger.warning(
                        f"训练位干员列表中未找到{target}，请检查特别关注设置"
                    )
                raise

        # 未核实空闲的卡片不会更新预估，旧值不能作为当前页的停搜依据。
        pending_idle = getattr(self.op_data, "unverified_idle", ())
        if free_num and recovery_padding:
            from arknights_mower.utils.dorm_skills import is_single_recovery_manager

            self.profession_filter("ALL")
            last_special_filter = "ALL"
            right_swipe = self.swipe_left(right_swipe, last_special_filter)
            self.switch_arrange_order("心情", room, False)
            candidates = [
                name
                for name in self.get_dorm_candidates(agents, room=room).filling
                if not getattr(self.op_data.operators.get(name), "current_room", "")
                and not is_single_recovery_manager(name)
            ]
            estimates = self.op_data.dorm_mood_estimates
            observation = None
            for page_index in range(max_swipe + 1):
                if not candidates:
                    raise DormRecoveryPaddingUnavailable()
                chosen, page = self.scan_agent(
                    candidates.copy(),
                    max_agent_count=free_num,
                    observation=observation,
                    mood_estimates=estimates,
                    require_full_mood=True,
                    verify_idle=True,
                    mood_check=self._allow_dorm_filler_mood,
                )
                padding_selected.extend(chosen)
                for name in chosen:
                    fill_free(name)
                    candidates.remove(name)
                free_num -= len(chosen)
                if not free_num:
                    break
                # 降序页面出现合格黄脸后，后续没有满心情者可补足垫位。
                if page_index == max_swipe or any(
                    name in candidates
                    and name not in pending_idle
                    and (estimate := estimates.get(name)) is not None
                    and estimate[0] < 24
                    for name, _ in page
                ):
                    raise DormRecoveryPaddingUnavailable()
                try:
                    moved, observation = self.swipe_agent_page(
                        page, candidates, return_page=True
                    )
                    right_swipe += moved
                except AgentSelectionPageChanged:
                    raise
                except AgentSelectionNotReady:
                    raise DormRecoveryPaddingUnavailable() from None

        # 安排空闲干员
        if free_num:
            if free_num == len(agents):
                self.clear_agent_selection(room)
            if last_special_filter != "ALL":
                # Free 搜索的目标就是 ALL；真实切换本身会复位列表，
                # 无需先恢复原职业再切一次 ALL。
                self.profession_filter("ALL")
                last_special_filter = "ALL"
                right_swipe = 0
            elif not first_time:
                right_swipe = self.swipe_left(right_swipe, last_special_filter)
            self.switch_arrange_order("心情", room, "true")
            # 满心情兜底按游戏心情顺序选人，普通补床仍遵守宿舍层级。
            free_list = (
                list(mood_fallback)
                if mood_fallback
                else self.get_free_list(agents, room=room)
            )
            idle_fallback = not free_list
            if idle_fallback:
                free_list = self.get_free_list(agents, include_full=True, room=room)
            if mood_fallback or idle_fallback:
                right_swipe = self.swipe_left(right_swipe, last_special_filter)
            selection_time = self._scheduler_now()
            estimates = getattr(self.op_data, "dorm_mood_estimates", None)
            # 有可保留的实读满心情住客时，先筛选低心情卡片，避免满员试住。
            resident_names = list(getattr(self.task, "dorm_mood_residents", ()))
            if self.task is not None and self.task.type == TaskTypes.RELEASE_DORM:
                resident_names.extend(self.task.meta_data.split(","))
            retainable = [
                name
                for name in dict.fromkeys(resident_names)
                if name in free_list
                and (op := self.op_data.operators.get(name)) is not None
                and op.current_room == room
                and has_resting_mood(op)
                and resting_mood(op) >= op.upper_limit
                and not self.op_data.has_rest_mood_limit(name)
            ]
            screening = bool(
                mood_fallback and estimates is not None and len(retainable) >= free_num
            )
            rejected = set()

            def allow_free_card(name, mood):
                if self._allow_dorm_filler_mood(name, mood):
                    return True
                rejected.add(name)
                return False

            observation = None
            previous_page = None
            while free_num:
                if room.startswith("dorm"):
                    capacity_plan = dict(getattr(self.task, "plan", {}) or {})
                    capacity_plan[room] = room_targets
                    bed_position = (room, occupied_slots[agents.index("Free")])
                    free_list = [
                        name
                        for name in free_list
                        if name not in rejected
                        and self.op_data.dorm_capacity_allows(
                            name,
                            bed_position,
                            plan=capacity_plan,
                            group_transitions=getattr(
                                self.task, "group_shift_transitions", {}
                            ),
                        )
                    ]
                    if not free_list and not idle_fallback:
                        idle_fallback = True
                        free_list = self.get_free_list(
                            agents, include_full=True, room=room
                        )
                        right_swipe = self.swipe_left(right_swipe, last_special_filter)
                        observation, previous_page = None, None
                        continue
                if not free_list or right_swipe > max_swipe:
                    raise Exception("没有找到足够的可用宿舍候选干员")
                # scan_agent 按屏幕顺序点击，单纯排序名单不能保证层级和心情顺序。
                # 一次只允许选择当前最高优先级、最低已知心情的候选。
                if not (mood_fallback or idle_fallback):
                    first_key = resting_key(self.op_data, free_list[0], selection_time)
                    candidates = [
                        name
                        for name in free_list
                        if resting_key(self.op_data, name, selection_time) == first_key
                    ]
                else:
                    candidates = (
                        list(free_list) if mood_fallback or idle_fallback else free_list
                    )
                crafting = set(crafting_rest_candidates(self.op_data, free_list))
                if crafting:
                    boundary = next(
                        i for i, name in enumerate(free_list) if name in crafting
                    )
                    permitted = set(free_list[:boundary] if boundary else free_list[:1])
                    candidates = [name for name in candidates if name in permitted]
                selected_name, ret = self.scan_agent(
                    candidates,
                    max_agent_count=1
                    if room.startswith("dorm")
                    and any(
                        resting_tier(self.op_data, name)
                        <= RestingTier.PRIORITY_REPLACEMENT
                        for name in candidates
                    )
                    else free_num,
                    full_scan=last_special_filter == "ALL",
                    observation=observation,
                    mood_estimates=estimates,
                    skip_full_mood=screening,
                    verify_idle=is_dorm,
                    mood_check=allow_free_card if is_dorm else None,
                )
                observation = None
                if screening and not selected_name:
                    visible = [
                        name
                        for name, _ in ret
                        if name in candidates
                        and name not in pending_idle
                        and name not in rejected
                    ]
                    # 心情升序的首个合格候选已是满条，其后的候选不必逐个试住。
                    if (
                        visible
                        and (estimate := estimates.get(visible[0])) is not None
                        and estimate[0] >= 24
                    ):
                        self.op_data.stop_idle_dorm_search()
                        resolved = agents.copy()
                        for index, name in enumerate(resolved):
                            current = self.op_data.get_current_operator(
                                room, occupied_slots[index]
                            )
                            if (
                                name == "Free"
                                and current is not None
                                and current.name in retainable
                                and current.name in free_list
                                and current.name not in resolved
                            ):
                                resolved[index] = current.name
                        actual_room = self.op_data.get_current_room(room, True)
                        retained = room_targets.copy()
                        for slot, name in zip(occupied_slots, resolved):
                            retained[slot] = name
                        if retained == actual_room:
                            agents[:] = resolved
                            room_targets[:] = retained
                            self._cancel_unchanged_dorm_selection()
                            pending = getattr(self.task, "idle_dorm_search_names", {})
                            pending.setdefault(room, set()).update(retainable)
                            self.task.idle_dorm_search_names = pending
                            logger.info("候选均已满心情，放弃暂选并保留原驻员")
                            return False
                        # 同房仍需换人时直接选当前页的合格候选，不再找回原住者。
                        screening = False
                        continue
                if mood_fallback or idle_fallback:
                    fallback_selected.extend(selected_name)
                free_num -= len(selected_name)
                changed = bool(selected_name)
                while len(selected_name) > 0:
                    fill_free(selected_name[0])
                    free_list.remove(selected_name[0])
                    selected_name.remove(selected_name[0])
                if free_num == 0:
                    break
                elif changed or rejected.intersection(candidates):
                    right_swipe = self.swipe_left(right_swipe, last_special_filter)
                else:
                    if right_swipe >= max_swipe:
                        raise AgentSelectionNotReady(
                            "空闲干员搜索达到上限，返回房间重试"
                        )
                    if (
                        not self.low_frame_rate_mode
                        and right_swipe >= 3
                        and ret == previous_page
                    ):
                        raise AgentSelectionNotReady(
                            "空闲干员列表已到末尾，返回房间重试"
                        )
                    previous_page = ret
                    moved, observation = self.swipe_agent_page(
                        ret,
                        free_list,
                        full_scan=last_special_filter == "ALL",
                        return_page=True,
                    )
                    right_swipe += moved
        if not preserve_dorm_occupants and self._check_group_shift_targets(
            room_targets, room, reason="选人页最终名单与 Free 解析"
        ):
            # 页面已经选择过兜底人员，恢复名单后必须实际清空重选再校验。
            return self.choose_agent(
                room_targets,
                room,
                fast_mode=False,
                train_index=train_index,
                choose_error=choose_error,
                dorm_mood_candidates=mood_fallback,
                recovery_padding=recovery_padding,
            )
        if room != "train" and not recovery_padding:
            # 单个训练岗位和单回临时阵容不替换房间的完整目标。
            self._update_facility_arrangement_log(room, agents)
        verification_started_at = self._scheduler_now()
        verified = 0 < verified_recovery_slots == len(agents)
        if len(agents) == 1 and (
            room in ("factory", "contact")
            or (room == "train" and train_index == 0)
            or (production and selection_shows_power_plant(self.recog.img))
        ):
            # 发电站须在蓝框校验的同一帧仍能读出标题，房间配置不能证明实际容量。
            verified = (
                self.wait_for_arranged_agents(
                    agents, full_scan=False, visible_only=True
                )
                == agents
            ) and (not production or selection_shows_power_plant(self.recog.img))
        # 重排按完整已选名单的位置点击，不能保留最后一名干员的职业筛选。
        # 单回暂留名单没有 Free，也必须在重排和校验前恢复全部职业。
        if not verified and assistant_page is not None:
            self.profession_filter()
        elif not verified and last_special_filter != "ALL":
            self.profession_filter("ALL")
            last_special_filter = "ALL"
            right_swipe = 0
        # 排序
        reordered = False
        slot_numbers = {}
        target_slots = {name: slot for slot, name in enumerate(agents, 1)}
        full_room = (
            (production and (len(agents) == 3 or (two_slot_room and len(agents) == 2)))
            or ((is_dorm or room == "central") and len(agents) == 5)
            or (room in ("meeting", "recycle") and len(agents) == 2)
        )
        if fresh_room_entry and full_room and not right_swipe:
            card_scopes = {}
            self.wait_for_arranged_agents(
                agents,
                ordered=False,
                full_scan=False,
                slot_numbers=slot_numbers,
                visible_only=True,
                card_scopes=card_scopes,
            )
            verified = slot_numbers == target_slots
            if (
                not verified
                and slot_numbers.keys() == target_slots.keys()
                and set(slot_numbers.values()) == set(target_slots.values())
            ):
                ordered = sorted(slot_numbers, key=slot_numbers.get)
                retained = 0
                for name in ordered:
                    if name == agents[retained]:
                        retained += 1
                suffix = [card_scopes.get(name) for name in agents[retained:]]
                if all(scope is not None and scope[1][0] <= 1790 for scope in suffix):
                    if len(suffix) * 2 < len(agents) + 1:
                        for scope in suffix:
                            self.tap_reorder_card(scope)
                        verified = self.fill_visible_selection_suffix(
                            agents, retained, wait_for_feedback=True
                        )
                    else:
                        self.reorder_selected_agents(agents, ordered)
                        numbers = {}
                        self.wait_for_arranged_agents(
                            agents,
                            ordered=False,
                            full_scan=False,
                            slot_numbers=numbers,
                            visible_only=True,
                            quick_check=False,
                        )
                        verified = numbers == target_slots
                    if not verified:
                        self.require_agent_selection_page()
                        return self.choose_agent(
                            room_targets,
                            room,
                            fast_mode=False,
                            train_index=train_index,
                            preserve_dorm_occupants=preserve_dorm_occupants,
                            choose_error=choose_error,
                            dorm_mood_candidates=mood_fallback,
                            recovery_padding=recovery_padding,
                            two_slot_room=two_slot_room,
                        )
        if len(agents) != 1 and not verified:
            self.switch_arrange_order("技能", room)
            # 未翻页时先定位目标卡片，名字匹配后无需再切筛选复位。
            exists = None
            slot_numbers.clear()
            if right_swipe == 0:
                can_fill_last = (
                    fresh_room_entry and fast_mode and production and full_room
                )
                try:
                    exists = self.wait_for_arranged_agents(
                        agents,
                        ordered=False,
                        slot_numbers=slot_numbers,
                        quick_check=can_fill_last,
                    )
                except AgentSelectionPageChanged:
                    raise
                except AgentSelectionNotReady:
                    logger.debug("当前已选名单尚不能确认，筛选复位后再校验")
                if (
                    exists is None
                    and can_fill_last
                    and self.fill_visible_selection_suffix(agents, len(agents) - 1)
                ):
                    exists = agents.copy()
                    slot_numbers.update(target_slots)
            if exists is None:
                right_swipe, observation = self.swipe_left(
                    right_swipe, last_special_filter, return_page=True
                )
                exists = self.wait_for_arranged_agents(
                    agents,
                    ordered=False,
                    observation=observation,
                    slot_numbers=slot_numbers,
                )
            if exists is None:
                if fast_mode and room.startswith("room") and agents:
                    self.require_agent_selection_page()
                    logger.info("生产房差量选人名单不符，在当前选人页完整重选一次")
                    return self.choose_agent(
                        room_targets,
                        room,
                        fast_mode=False,
                        train_index=train_index,
                        preserve_dorm_occupants=preserve_dorm_occupants,
                        choose_error=choose_error,
                        dorm_mood_candidates=mood_fallback,
                        recovery_padding=recovery_padding,
                    )
                raise Exception("检测到干员选择错误，重新选择")
            selected_names = (
                "、".join(f"[[operator:{name}]]" for name in exists) or "无干员"
            )
            # 临时阵容只补一名新人时，原五床已在切换排序前核清，仍须核对最终序号。
            verified = not agents or (
                (full_room or verified_recovery_slots > 0)
                and slot_numbers == target_slots
            )
            pending = "" if verified else "，待排序核对"
            logger.info(
                f"{facility_label(room, self.op_data)}：选人页当前选中：{selected_names}{pending}",
                extra={"log_room": room, "log_agents": list(exists)},
            )
            # 只有每张已选卡片的序号都符合目标，才能直接确认岗位顺序。
            if not verified:
                self.reorder_selected_agents(agents, exists)
                reordered = True
        # 仅交接满员序号或单岗位蓝框已核实的画面。后续重排仍独立取帧。
        verified_in_place = verified and not verified_recovery_slots
        if not verified:
            logger.debug("验证干员选择..")
            self.switch_arrange_order("技能", room)
            verify_options = {"ordered": False} if reordered else {}
            if right_swipe == 0:
                try:
                    verified = self.verify_agent(agents, room, **verify_options)
                except AgentSelectionPageChanged:
                    raise
                except AgentSelectionNotReady:
                    logger.debug("当前已选顺序尚不能确认，筛选复位后再校验")
            if verified is False:
                _, observation = self.swipe_left(
                    right_swipe, last_special_filter, return_page=True
                )
                verified = self.verify_agent(
                    agents, room, observation=observation, **verify_options
                )
            if verified is None and reordered:
                self.reorder_selected_agents(agents, exists, confirm_each=True)
                verified = True
        if not verified:
            logger.debug(agents)
            logger.debug(room)
            raise Exception("检测到干员选择错误，重新选择")
        self.last_room = room
        for name in padding_selected:
            if name not in self.op_data.operators:
                self.op_data.add(Operator(name, ""))
        if fallback_selected and self.task is not None:
            # 查找机会由所有宿舍共享，必须等实际读回心情才判定耗尽。
            pending = getattr(self.task, "idle_dorm_search_names", {})
            pending.setdefault(room, set()).update(fallback_selected)
            self.task.idle_dorm_search_names = pending
        for name in fallback_selected:
            if name not in self.op_data.operators:
                self.op_data.add(Operator(name, ""))
            self.op_data.operators[name].dorm_mood_fallback = room
            self.op_data.operators[name].dorm_mood_peers = {
                peer: self.op_data.operators[peer].time_stamp
                for peer in mood_fallback
                if peer != name and peer in self.op_data.operators
            }
            logger.info(f"按心情升序补入{name}；读满后停止连续试住，个人上限仍强制离宿")

        if (
            verified_in_place
            and fresh_room_entry
            and fast_mode
            and not choose_error
            and not recovery_padding
            and not preserve_dorm_occupants
            and getattr(task, "type", None) in (TaskTypes.SHIFT_ON, TaskTypes.SHIFT_OFF)
            and not self.low_frame_rate_mode
        ):
            return self._arrangement_frame(
                room, tuple(agents), verification_started_at, task
            )

    def _cancel_unchanged_dorm_selection(self):
        """放弃未提交的暂选，确认返回房间后再由调用者核对实际驻员。"""
        for _ in range(8):
            self.recog.update()
            scene = self.scene()
            if scene == Scene.INFRA_ARRANGE and getattr(self, "_overview", None):
                return
            if scene in (Scene.INFRA_DETAILS, Scene.CTRLCENTER_ASSISTANT):
                return
            if scene == Scene.INFRA_ARRANGE_ORDER:
                self.back(interval=0.5)
            elif scene == Scene.INFRA_ARRANGE_CONFIRM:
                self.tap((self.recog.w // 3, self.recog.h - 10), interval=0.5)
            elif scene in self.waiting_scene:
                self.sleep(0.5)
            else:
                raise AgentSelectionNotReady("放弃宿舍暂选时未确认房间界面")
        raise AgentSelectionNotReady("放弃宿舍暂选后未在有限次数内返回房间")
