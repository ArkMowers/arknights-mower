"""在一次读心情或换班中复用进驻总览，离开总览前清除房间定位。"""

from contextlib import contextmanager
from datetime import datetime
from functools import wraps
from itertools import chain
from time import monotonic

from arknights_mower.data import base_room_list
from arknights_mower.solvers.base_mixin import (
    AgentSelectionNotReady,
    agent_card_selected,
)
from arknights_mower.utils import config, segment
from arknights_mower.utils.character_recognize import operator_list
from arknights_mower.utils.log import logger
from arknights_mower.utils.manufacture_product import TRADE_PRODUCTS
from arknights_mower.utils.recognize import RecognizeError, Recognizer, Scene
from arknights_mower.utils.selection_order import selection_slot
from arknights_mower.utils.staffing_overview import (
    FACILITY_ORDER,
    OverviewReading,
    card_product,
    cards,
    detail_title,
    empty_room_card,
    just_reached_scroll_end,
    needs_name_refresh,
    overview_tab,
    read_overview,
    selected,
    single_production_slot,
    switch_names,
    switch_snapshot,
    training_active,
    training_idle_on_map,
    training_slots_match,
    work_titles,
)


class OverviewEntryUnavailable(Exception):
    """首间未能从总览进入，整批换班尚未提交。"""


class OverviewFallbackDeferred(Exception):
    """总览换班尚未提交，剩余时间不足以在关键任务前继续。"""


@contextmanager
def staffing_session(solver, *, dispatch=False, resume=False):
    """每批重新定位房间。调度器接手换班后的页面，独立巡检仍返回地图。"""
    previous = getattr(solver, "_overview", None)
    if isinstance(previous, StaffingOverview) or not isinstance(
        getattr(solver, "recog", None), Recognizer
    ):
        yield
        return
    session = StaffingOverview(solver)
    session.resuming = resume
    solver._overview = session
    try:
        yield
        if not dispatch:
            session.leave()
    finally:
        solver._overview = previous


def staffing_batch(function):
    @wraps(function)
    def run(solver, *args, **kwargs):
        with staffing_session(solver):
            return function(solver, *args, **kwargs)

    return run


def active_overview(solver, room):
    session = getattr(solver, "_overview", None)
    if session and session.room == room:
        return session
    return None


class StaffingOverview:
    def __init__(self, solver):
        self.solver = solver
        self.room = None
        self.resuming = False
        self.pending_plan = None
        self.work_map_checked = False
        self.trade_checks = {}
        self.single_production_slot = False
        self.titles = {
            "central": "控制中枢",
            "contact": "办公室",
            "meeting": "会客室",
            "recycle": "回收站",
            "train": "训练室",
            "factory": "加工站",
            **{f"dormitory_{i}": f"宿舍{i}" for i in range(1, 5)},
        }

    def _transition_frames(self, *, scrolling=False):
        for img, _ in self._transition_observations(scrolling=scrolling):
            yield img

    def _transition_observations(
        self, *, scrolling=False, reserve_next=False, allow_late=False
    ):
        """返回画面和操作截止点。同一轮内还需读回时，为下一帧留出时间。"""
        solver = self.solver
        profile = solver.performance_profile
        # 滚动停稳要比对两帧。多实例取图慢时，给首帧和复核帧预留取图时间。
        # 开始观察前固定截止时间，取图和识别都不能反复续期。
        capture = (config.screenshot_avg or 0) / 1000
        allowance = profile.transition_timeout if scrolling else 0
        if not scrolling and capture > profile.screenshot_interval / 1000:
            allowance = min(profile.transition_timeout, 2 * capture)
        deadline = monotonic() + profile.transition_timeout + allowance
        for attempt in range(profile.transition_attempts):
            started = monotonic()
            if started >= deadline:
                break
            img = solver.recog.img
            captured = monotonic()
            if captured >= deadline:
                # 截止前已开始取图。迟到的画面只用于确认结果，不能据此再点击。
                if allow_late:
                    yield img, None
                return
            last = attempt + 1 == profile.transition_attempts
            tap_before = deadline
            if reserve_next:
                tap_before = (
                    None if last else deadline - max(profile.poll_interval, capture)
                )
            yield img, tap_before
            remaining = deadline - monotonic()
            if remaining <= 0 or last:
                break
            solver.wait_for_next_observation(
                captured - started, min(profile.poll_interval, remaining)
            )

    def leave(self):
        if self.room is None and not self.resuming:
            return
        self.resuming = False
        self.room = None
        solver = self.solver
        if overview_tab(solver.recog.img):
            solver.back(0.4)
            for _ in self._transition_frames():
                if solver.scene() == Scene.INFRA_MAIN:
                    return
        if solver.scene() != Scene.INFRA_MAIN:
            solver.back_to_infrastructure()

    def _prepare_work_titles(self, rooms, *, allow_map=True):
        levels = getattr(self.solver.op_data, "facility_levels", {})
        needed = {
            room for room in rooms if room.startswith("room_") and levels.get(room) != 0
        }
        if self.work_map_checked or needed <= self.titles.keys():
            return
        # 空排班没有岗位对象，仍可从本次启动的排班表取得设施类型。
        source = getattr(self.solver, "source_plan", {})
        primary = source.get(source.get("default", "plan1"), {})
        planned = {}
        for room in base_room_list:
            if not room.startswith("room_") or levels.get(room) == 0:
                continue
            slots = self.solver.op_data.plan.get(room)
            name = getattr(slots[0], "facility", "") if slots else ""
            planned[room] = name or primary.get(room, {}).get("name", "")
        self.titles.update(work_titles(planned=planned))
        if allow_map and not needed <= self.titles.keys():
            # 布局不全时在打开总览前补查一次，避免逐间返回地图。
            self.leave()
            self.work_map_checked = True
            try:
                self._map_work_rooms(planned)
            except RecognizeError as exc:
                logger.debug("未能从基建地图补全进驻总览编号：%s", exc)

    def read_order(self, rooms, direct_rooms, *, allow_map=True):
        """先完成专项进房，再按工作区、休息区的卡片顺序巡检或换班。"""
        # 换班要先判断是否给跑单让行，缺失的设施类型留到实际进房时再查。
        self._prepare_work_titles(set(rooms) - direct_rooms, allow_map=allow_map)
        return sorted(
            rooms,
            key=lambda room: (
                room not in direct_rooms,
                room.startswith("dormitory_"),
                FACILITY_ORDER.get(self.titles.get(room), (len(FACILITY_ORDER), "")),
            ),
        )

    def _map_work_rooms(self, planned):
        solver = self.solver
        for attempt in range(2):
            if solver.scene() != Scene.INFRA_MAIN or not (
                pos := solver.find("control_central")
            ):
                return
            rooms = segment.base(solver.recog.img, pos)
            left = int(rooms["room_2_1"][0][0])
            if left < 0 and not attempt:
                solver.swipe_noinertia(
                    (750, 540), (min(900, 60 - left), 0), interval=0.5
                )
                continue
            self.titles.update(work_titles(solver.recog.img, rooms, planned=planned))
            return

    def enter(self, room):
        solver = self.solver
        if room.startswith("room_") and room not in self.titles:
            self._prepare_work_titles([room])
        if room not in self.titles:
            self.leave()
            return False
        if self.room is None and not (self.resuming and overview_tab(solver.recog.img)):
            if solver.scene() != Scene.INFRA_MAIN or not (
                button := solver.find("infra_overview")
            ):
                return False
            solver.tap(button, interval=0.5)
        self.resuming = False
        new_dorm = room.startswith("dormitory_") and self.room != room
        self.room = room
        self.single_production_slot = False
        self.title = self.titles[room]
        self.tab = "rest" if room.startswith("dormitory_") else "work"
        if not self._open_tab():
            logger.debug("进驻总览未确认 %s 所在页签", room)
        elif (y := self.locate(new_dorm=new_dorm)) is not None:
            self.single_production_slot = single_production_slot(
                solver.recog.img, self.title, y
            )
            return True
        else:
            logger.debug("进驻总览未确认 %s 的位置或选中状态", room)
        self.leave()
        return False

    def _open_tab(self):
        # 地图可能在点击总览后仍可见，不能在这张旧图上直接进房。
        for img in self._transition_frames():
            tab = overview_tab(img)
            if tab == self.tab:
                return True
            if tab:
                return self._switch_tab(img, tab)
        # 慢截图可能用尽切页预算。回到进房流程前重新确认当前页面。
        self.solver.recog.update()
        return False

    def _switch_tab(self, img, tab):
        button = (1700 if self.tab == "rest" else 1450, 55)
        self.solver.tap(button, interval=0.4)
        # 初次打开总览时，即使列表没有滚动，切页点击也可能未生效。
        # 两张不同的新截图都确认旧页且卡片位置相同，才补点一次。
        previous = None
        for frame in self._transition_frames(scrolling=True):
            current = overview_tab(frame)
            if current == self.tab:
                return True
            if frame is img:
                continue
            img = frame
            rows = cards(frame, tab) if current == tab else None
            if rows and rows == previous:
                self.solver.tap(button, interval=0.4)
                return any(
                    overview_tab(fresh) == self.tab
                    for fresh in self._transition_frames()
                )
            previous = rows
        return False

    @staticmethod
    def _same_card_positions(previous, current):
        return previous.keys() == current.keys() and all(
            abs(current[key] - previous[key]) <= 1 for key in previous
        )

    def _after_scroll(self, previous, gesture=None):
        # 抬手后可能仍在滚动。用同一张卡片的连续位置核实停稳，避免点到“添加队列”。
        last = prior_frame = None
        was_selected = False
        unchanged = 0
        for img in self._transition_frames(scrolling=True):
            rows = cards(img, self.tab)
            if gesture and rows == previous:
                unchanged += 1
                if unchanged == 2:
                    # 两次取图都停在原位置，原预算内只补滑一次。
                    self.solver.swipe_noinertia(
                        *gesture, interval=0.35, retry=self.tab == "work"
                    )
                    gesture = None
            else:
                gesture = None
            if not rows or rows == previous:
                last = None
                continue
            highlighted = self.title in rows and selected(
                img, self.title, rows[self.title]
            )
            if last and last.keys() == rows.keys():
                # 只拖动了列表，不能同时发生目标房间的选中状态变化。
                if highlighted != was_selected:
                    return {}, None
                if self._same_card_positions(last, rows):
                    return rows, prior_frame
            was_selected = highlighted
            last = rows
            prior_frame = (img, self.solver.recog.capture_started_at)
        return {}, None

    def _other_selected(self, img, rows):
        return any(
            selected(img, name, top) for name, top in rows.items() if name != self.title
        )

    def _before_switch(
        self, previous, rows, observations, *, readback=False, settled_from=None
    ):
        before_end = set()
        last_at = None
        refreshed_blank = False
        for index, (img, tap_before) in enumerate(observations):
            if index:
                current = cards(img, self.tab)
                if (
                    not self._same_card_positions(rows, current)
                    or detail_title(img) != previous
                    or selected(img, self.title, current[self.title])
                    or (readback and not self._other_selected(img, current))
                ):
                    return None
            prior, prior_at = before_end, last_at
            names, ending, before_end = switch_snapshot(
                img, previous, target=self.title
            )
            last_at = self.solver.recog.capture_started_at
            if names is None:
                if refreshed_blank or not needs_name_refresh(img, previous):
                    return None
                refreshed_blank = True
                continue
            if index and not names:
                return None
            # 末尾约停留一秒才淡出。只用相邻帧确认刚到末尾，给点击留出余量。
            if not index and ending and settled_from is not None:
                # 只在停稳的第二帧碰到长名末尾时，复用第一帧核对同一岗位的滚动进度。
                earlier, prior_at = settled_from
                if (
                    prior_at is not None
                    and 0 <= (datetime.now() - prior_at).total_seconds() < 0.8
                    and detail_title(earlier) == previous
                ):
                    prior = switch_snapshot(earlier, previous, target=self.title)[2]
            if ending and not (
                prior_at is not None
                and last_at is not None
                and prior_at < last_at
                and just_reached_scroll_end(prior, img, ending)
            ):
                continue
            # 补帧已消耗换班余量。只在尚未提交时按总览路径复核，已提交的名单必须读回。
            if (
                index
                and self.pending_plan is not None
                and self.solver._defer_overview_fallback(self.room, self.pending_plan)
            ):
                self.pending_plan = None
                self.room = None
                self.resuming = True
                raise OverviewFallbackDeferred
            if tap_before is None or monotonic() >= tap_before:
                return None
            if ending and not 0 <= (datetime.now() - prior_at).total_seconds() < 0.8:
                continue
            return names
        return None

    def _wait_selected(self, before=None, *, readback=False):
        empty = False
        # 宿舍切换要等名单和白框同步，沿用滚动时两次取图的固定预算。
        dorm_switch = before is not None and self.tab == "rest"
        observations = self._transition_observations(
            scrolling=dorm_switch, reserve_next=readback, allow_late=True
        )
        for img, tap_before in observations:
            rows = cards(img, self.tab)
            y = rows.get(self.title)
            if y is None or not selected(img, self.title, y):
                empty = False
                if (
                    readback
                    and tap_before is not None
                    and y is not None
                    and self._other_selected(img, rows)
                ):
                    # 等待中才看清选中的是另一间。只点一次，沿用当前取帧预算核对名单。
                    before = self._before_switch(
                        detail_title(img),
                        rows,
                        chain(((img, tap_before),), observations),
                        readback=True,
                    )
                    if before is None:
                        return None
                    self.solver.tap((720, y + 36), interval=0)
                    readback = False
                    dorm_switch = self.tab == "rest"
                continue
            if before is not None:
                after = switch_names(img, self.title)
                if after is None or not before.isdisjoint(after):
                    empty = False
                    continue
                # 连续空名单也可能来自上一间。右侧不能确认空房时沿用原复核流程。
                if not before and not after:
                    if empty_room_card(img, self.title, y):
                        return y
                    if (
                        dorm_switch
                        and empty
                        and tap_before is not None
                        and monotonic() < tap_before
                    ):
                        return self._verify_dorm_switch()
                    empty = True
                    continue
            return y
        return None

    def defer_trade_check(self, room, product):
        """仅在后续导航已经拍到该卡片时核对，不额外查地图或滑动。"""
        self._prepare_work_titles([room], allow_map=False)
        title = self.titles.get(room, "")
        if not title.startswith("贸易站"):
            return False
        self.trade_checks[title] = (room, product)
        return True

    def _check_visible_trades(self, img, rows):
        for title in self.trade_checks.keys() & rows.keys():
            product = card_product(img, title, rows[title])
            if not product:
                continue
            room, cached = self.trade_checks.pop(title)
            state = self.solver.op_data.facility_states.get(room, {})
            if state.get("facility") != "trade" or state.get("product") != cached:
                continue
            if product == cached:
                logger.debug("进驻总览核对 %s 订单类型一致", room)
                continue
            self.solver.op_data.update_facility_state(room, "trade", product)
            self.solver._invalidate_order_estimates({room})
            self.solver.op_data.refresh_run_order_rooms()
            logger.info(
                "进驻总览确认 %s 的订单类型已变为%s，原跑单时间失效",
                self.solver.translate_room(room),
                TRADE_PRODUCTS[product].strategy_name,
            )

    def _scroll_gesture(self, rows, toward_top, correcting):
        # 宿舍列表较短。工作区滑过目标时也用短距离反向查找。
        if self.tab == "rest" or correcting:
            return ((1250, 350), (0, 460)) if toward_top else ((1250, 820), (0, -460))

        # 卡片顶沿至少相隔 238 像素。以屏幕上方 40 或底部内侧 40 为边缘卡片
        # 顶沿的目标位置，给下一张卡片留出显示空间。一次最多滑过 720 像素。
        extent = 1040 - min(rows.values()) if toward_top else max(rows.values()) + 40
        distance = max(460, min(720, extent))
        if toward_top:
            return (1250, 180), (0, distance)
        return (1250, 900), (0, -distance)

    def locate(self, *, new_dorm=False, readback=False):
        solver = self.solver
        visited = set()
        last_direction = None
        settled_from = None
        rows = cards(solver.recog.img, self.tab)
        if readback and not rows:
            return self._wait_selected(readback=True)
        for _ in range(10):
            img = solver.recog.img
            if self.trade_checks and self.tab == "work":
                self._check_visible_trades(img, rows)
            if self.title in rows:
                y = rows[self.title]
                if selected(img, self.title, y):
                    if new_dorm:
                        solver.recog.update()
                        return self._wait_selected(set())
                    return y
                if readback and not visited and not self._other_selected(img, rows):
                    # 选人返回时名单可能先于白框出现。再点同一宿舍会误判为切房。
                    return self._wait_selected(readback=True)
                before = None
                previous = detail_title(img)
                if (self.tab == "rest" and previous == "宿舍") or (
                    self.tab == "work" and previous and previous != self.title
                ):
                    # 白框和标题可能先于名单切换。复用点击前的截图核对上一间的名单。
                    before = self._before_switch(
                        previous,
                        rows,
                        self._transition_observations(),
                        settled_from=settled_from,
                    )
                    if before is None:
                        logger.debug(
                            "进驻总览切换到 %s 前未确认原名单或卡片位置", self.title
                        )
                        return None
                solver.tap((720, y + 36), interval=0.4)
                return self._wait_selected(before)
            order = tuple(
                FACILITY_ORDER[name] for name in rows if name in FACILITY_ORDER
            )
            target = FACILITY_ORDER.get(self.title)
            if target is None or not order or order in visited:
                return None
            visited.add(order)
            if min(order) <= target <= max(order):
                return None
            toward_top = target < min(order)
            correcting = last_direction is not None and toward_top != last_direction
            gesture = self._scroll_gesture(rows, toward_top, correcting)
            last_direction = toward_top
            solver.swipe_noinertia(*gesture, interval=0.35)
            rows, settled_from = self._after_scroll(rows, gesture)
        return None

    def open_card_scan(self, room):
        try:
            if self.room != room and not self.enter(room):
                return False
            self.solver._open_room_selection(room)
            return True
        except (RecognizeError, AgentSelectionNotReady) as error:
            logger.debug("进驻总览未核实心情扫描的选人页：%s", error)
            self.leave()
            return False

    def read_training(self, map_idle, *, rescue=False, protection_only=False):
        """总览可确认空闲或保护两岗，专精结算和手动训练冲突仍需房内计时。"""
        from arknights_mower.solvers.mastery_reader import PROTECT_OPERATORS, RoomState

        if not self.enter("train"):
            return None
        reading = self._read_selected(2, False)
        if not reading:
            return None
        model = getattr(self.solver.op_data, "mood_model", None)
        if (
            isinstance(getattr(model, "at", None), datetime)
            and reading.captured_at < model.at
        ):
            return None
        img = self.solver.recog.img
        y = cards(img, "work").get("训练室")
        if y is None or (
            config.conf.mastery_enabled
            and isinstance(getattr(self.solver, "amiya_pending_plan_id", None), int)
        ):
            return None
        support, trainee = reading.slots
        active = bool(rescue and trainee.name and training_active(img, y))
        if not training_slots_match(img, y, reading.slots, active=active):
            return None
        if not active:
            if trainee.name and (
                config.conf.mastery_enabled
                and support.name in PROTECT_OPERATORS
                or (config.conf.mastery_enabled or rescue)
                and not map_idle
            ):
                return None
        elif not protection_only:
            from arknights_mower.utils.mastery_support_data import (
                trainee_schedule_conflict,
            )

            if config.conf.mastery_enabled or trainee_schedule_conflict(
                trainee.name, allow_replacements=False
            ):
                return None
        self.solver.op_data.overview_rooms.add("train")
        return RoomState(
            "training" if active else "empty",
            support_slot=support.name,
            train_slot=trainee.name,
            slots_read=True,
            slots_reliable=True,
            support_mood=support.mood,
            train_mood=trainee.mood,
        ), reading

    def rescue_training(self, targets=None):
        """救急只核对保护状态，不在这里收取训练或更新专精计划。"""
        # 只核对留任时不离开总览。若实际名单已变，不能凭旧记录放行换人。
        expected = idle_training_roster(self.solver) if targets and self.room else None
        keep = targets and training_roster_matches(self.solver, targets, expected)
        try:
            result = self.read_training(
                keep or self.training_idle(), rescue=True, protection_only=True
            )
        except (RecognizeError, AgentSelectionNotReady) as error:
            logger.debug("进驻总览未确认救急训练岗位：%s", error)
            result = None
        if result is not None:
            state, reading = result
            if not keep or (state.support_slot, state.train_slot) == expected:
                return state, self.solver.get_agent_from_room(
                    "train", training_overview=reading
                )
        self.solver.op_data.overview_rooms.discard("train")
        self.leave()
        return None, None

    def training_idle(self):
        solver = self.solver
        self.leave()
        if solver.scene() != Scene.INFRA_MAIN:
            return False
        if training_idle_on_map(solver.recog.img):
            return True
        # 查看左侧生产设施后，训练室可能仍在屏外。
        central = solver.find("control_central")
        if central and central[0][0] > 1100:
            solver.swipe_noinertia((1450, 540), (-800, 0), interval=0.5)
            return solver.scene() == Scene.INFRA_MAIN and training_idle_on_map(
                solver.recog.img
            )
        return False

    def _selected_dorm_names(self):
        solver = self.solver
        try:
            solver._open_room_selection(self.room)
        except (RecognizeError, AgentSelectionNotReady) as error:
            logger.debug("进驻总览未核实宿舍选人页：%s", error)
            return None

        names = {}
        try:
            img = solver.recog.img
            for name, scope in operator_list(img):
                state = agent_card_selected(img, scope)
                if state is None:
                    return None
                if not state:
                    continue
                number = selection_slot(img, scope)
                if not name or number is None or number in names:
                    return None
                names[number] = name
        finally:
            solver.back(interval=0.5)
        # 已选干员可能都在屏外，左栏的查看详情提示也不能证明名单为空。
        if self._wait_selected() is None:
            return None
        return names or None

    def _verify_dorm_switch(self):
        names = self._selected_dorm_names()
        if not names:
            return None
        # 选人页核对房号和选中顺序。回到总览后仍按左栏实读，不用旧空名单更新床位。
        for img in self._transition_frames():
            y = cards(img, self.tab).get(self.title)
            if y is None:
                continue
            reading = read_overview(
                img,
                self.solver.recog.capture_started_at,
                self.title,
                y,
                5,
            )
            if (
                reading is not None
                and {
                    i: slot.name for i, slot in enumerate(reading.slots, 1) if slot.name
                }
                == names
            ):
                return y
        return None

    def _read_selected(self, length, need_product):
        solver = self.solver
        y = self.locate(readback=True)
        model = getattr(solver.op_data, "mood_model", None)
        if (
            y is not None
            and isinstance(getattr(model, "at", None), datetime)
            and isinstance(solver.recog.capture_started_at, datetime)
            and solver.recog.capture_started_at < model.at
        ):
            # 已选中的设施可能复用上一轮截图。旧帧不能校准已经推进的心情。
            solver.recog.update()
            y = self.locate(readback=True)
        if y is not None:
            for attempt in range(2):
                img = solver.recog.img
                reading = read_overview(
                    img,
                    solver.recog.capture_started_at,
                    self.title,
                    y,
                    length,
                    need_product=need_product,
                    work_bars=not solver.op_data.mood_calculation_enabled,
                )
                if reading is not None:
                    return reading
                if attempt or not needs_name_refresh(img, self.title):
                    break
                # 姓名淡出时只补一帧，重新核对房间和整份名单。
                solver.recog.update()
                if cards(solver.recog.img, self.tab).get(self.title) != y:
                    break
        return None

    def read(self, length, need_product):
        reading = self._read_selected(length, need_product)
        if reading is not None:
            self.solver.op_data.overview_rooms.add(self.room)
            return reading
        room = self.room
        logger.debug("进驻总览未核实 %s 的完整读数，进入房间复核", room)
        self.leave()
        self.enter_detail(room)
        return None

    def enter_detail(self, room):
        solver = self.solver
        solver.op_data.overview_rooms.discard(room)
        # 退出总览也消耗时间。提交前按进房路径重新核算，提交后的核对必须完成。
        plan, self.pending_plan = self.pending_plan, None
        if plan is not None and solver._defer_overview_fallback(room, plan):
            raise OverviewFallbackDeferred
        solver.enter_room(room)


def idle_training_roster(solver):
    # 总览看不到技能专精等级，只能沿用可靠且未受保护的空闲记录。
    state = getattr(solver, "train_room_state", None)
    if (
        not state
        or state.state != "empty"
        or not state.slots_reliable
        or not state.slots_read
        or state.read_failed
        or state.protected
        or state.amiya_form_waiting
        or solver._protected_training_slots()
        or not solver._training_observation_matches(state)
    ):
        return None
    return state.support_slot, state.train_slot


def training_roster_matches(solver, targets, roster):
    return (
        roster is not None
        and 0 < len(targets) <= len(roster)
        and all(
            solver._training_slot_matches(i, target, roster[i])
            for i, target in enumerate(targets)
        )
    )


def enter_staffing_room(
    solver,
    room,
    *,
    allow_overview=True,
    training_plan=None,
    pending_plan=None,
    require_overview=False,
) -> OverviewReading | None:
    """仅在训练室无需换人时返回两岗读数，不能用它放行换人。"""
    session = getattr(solver, "_overview", None)
    if session is not None:
        # 总览已定位但选人失败，仍须按直接进房的时间判断能否重试。
        if (
            not allow_overview
            and session.room == room
            and session.pending_plan is not None
        ):
            session.leave()
            session.enter_detail(room)
            return
        session.pending_plan = (
            pending_plan if allow_overview and room != "train" else None
        )
        expected = None
        verify_only = False
        if allow_overview and room == "train":
            if training_plan is None:
                allow_overview = False
            elif config.conf.mastery_enabled or (
                len(training_plan) > 1 and training_plan[1] != "Current"
            ):
                if config.conf.mastery_enabled:
                    expected = idle_training_roster(solver)
                    allow_overview = expected is not None
                # 缓存只决定是否先读总览。未查地图时，两岗实读只能确认留任。
                if allow_overview and (session.room is not None or session.resuming):
                    cached = expected or solver.op_data.get_current_room(room, True)
                    verify_only = training_roster_matches(solver, training_plan, cached)
                if allow_overview and not verify_only:
                    allow_overview = session.training_idle()
        if allow_overview and session.enter(room):
            if expected is None and not verify_only:
                return
            reading = session.read(2, False)
            if reading is None:  # read 已进入房间，调用方继续核实专精状态。
                return
            actual = tuple(slot.name for slot in reading.slots)
            if expected is None or actual == expected:
                if not verify_only:
                    return
                if training_roster_matches(solver, training_plan, actual):
                    return reading
        elif allow_overview and require_overview:
            session.leave()
            session.pending_plan = None
            raise OverviewEntryUnavailable
        session.leave()
        if allow_overview and room != "train":
            session.enter_detail(room)
            return
    solver.enter_room(room)
