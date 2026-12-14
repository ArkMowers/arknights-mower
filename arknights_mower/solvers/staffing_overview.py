"""在一次读心情或换班中复用进驻总览，离开总览前清除房间定位。"""

from functools import wraps

from arknights_mower.solvers.base_mixin import (
    AgentSelectionNotReady,
    agent_card_selected,
)
from arknights_mower.utils import segment
from arknights_mower.utils.character_recognize import operator_list
from arknights_mower.utils.log import logger
from arknights_mower.utils.recognize import RecognizeError, Recognizer, Scene
from arknights_mower.utils.selection_order import selection_slot
from arknights_mower.utils.staffing_overview import (
    cards,
    dorm_names,
    needs_name_refresh,
    overview_tab,
    read_overview,
    selected,
    work_titles,
)

_ORDER = (
    "控制中枢",
    "会客室",
    "制造站",
    "贸易站",
    "发电站",
    "办公室",
    "训练室",
    "加工站",
    "宿舍",
)


def _order(title):
    for i, prefix in enumerate(_ORDER):
        if title.startswith(prefix):
            return i, title
    return None


def staffing_batch(function):
    @wraps(function)
    def run(solver, *args, **kwargs):
        # 经验速率需要同一岗位的连续精读，不能用总览的整数心情替代。
        if not isinstance(getattr(solver, "recog", None), Recognizer) or not getattr(
            solver.op_data, "mood_calculation_enabled", False
        ):
            return function(solver, *args, **kwargs)
        previous = getattr(solver, "_overview", None)
        session = StaffingOverview(solver)
        solver._overview = session
        try:
            result = function(solver, *args, **kwargs)
            session.leave()
            return result
        finally:
            solver._overview = previous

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
        self.titles = {
            "central": "控制中枢",
            "contact": "办公室",
            **{f"dormitory_{i}": f"宿舍{i}" for i in range(1, 5)},
        }

    def leave(self):
        if self.room is None:
            return
        self.room = None
        solver = self.solver
        if overview_tab(solver.recog.img):
            solver.back(0.4)
        if solver.scene() != Scene.INFRA_MAIN:
            solver.back_to_infrastructure()

    def _map_work_rooms(self):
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
            self.titles.update(work_titles(solver.recog.img, rooms))
            return

    def enter(self, room):
        solver = self.solver
        if room.startswith("room_") and room not in self.titles:
            self.leave()
            self._map_work_rooms()
        if room not in self.titles:
            self.leave()
            return False
        if self.room is None:
            if solver.scene() != Scene.INFRA_MAIN or not (
                button := solver.find("infra_overview")
            ):
                return False
            solver.tap(button, interval=0.5)
        new_dorm = room.startswith("dormitory_") and self.room != room
        self.room = room
        self.title = self.titles[room]
        self.tab = "rest" if room.startswith("dormitory_") else "work"
        tab = overview_tab(solver.recog.img)
        if tab and tab != self.tab:
            solver.tap((1700 if self.tab == "rest" else 1450, 55), interval=0.4)
        if self.locate(new_dorm=new_dorm) is not None:
            return True
        self.leave()
        return False

    def locate(self, *, new_dorm=False):
        solver = self.solver
        visited = set()
        for _ in range(10):
            img = solver.recog.img
            rows = cards(img, self.tab)
            if self.title in rows:
                y = rows[self.title]
                if visited:
                    # 拖动后先确认房间不再移动，避免标题下方的“添加队列”滑到点击位置。
                    solver.recog.update()
                    img = solver.recog.img
                    if cards(img, self.tab).get(self.title) != y:
                        return None
                if selected(img, self.title, y):
                    # 左栏只写“宿舍”。初次定位不能凭已亮起的白框认领现有名单。
                    return None if new_dorm else y
                before = dorm_names(img) if self.tab == "rest" else set()
                if before is None:
                    return None
                solver.tap((720, y + 36), interval=0.4)
                img = solver.recog.img
                y = cards(img, self.tab).get(self.title)
                if y is None or not selected(img, self.title, y):
                    return None
                if before:
                    after = dorm_names(img)
                    if after is None or not before.isdisjoint(after):
                        return None
                return y
            order = tuple(index for name in rows if (index := _order(name)) is not None)
            if not order or order in visited:
                return None
            visited.add(order)
            if _order(self.title) < min(order):
                solver.swipe_noinertia((1250, 350), (0, 460), interval=0.35)
            elif _order(self.title) > max(order):
                solver.swipe_noinertia((1250, 820), (0, -460), interval=0.35)
            else:
                return None
        return None

    def _selection_names(self):
        solver = self.solver
        try:
            solver._open_room_selection(self.room)
        except (RecognizeError, AgentSelectionNotReady) as error:
            logger.debug("进驻总览未核实选人页：%s", error)
            return None

        img = solver.recog.img
        names = {}
        try:
            for name, scope in operator_list(img):
                state = agent_card_selected(img, scope)
                if state is None:
                    return None
                if state:
                    number = selection_slot(img, scope)
                    if not name or number is None or number in names:
                        return None
                    names[number] = name
        finally:
            solver.back(interval=0.5)
        img = solver.recog.img
        y = cards(img, self.tab).get(self.title)
        if y is None or not selected(img, self.title, y):
            return None
        return names

    def read(self, length, need_product):
        solver = self.solver
        y = self.locate()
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
                    selection_names=self._selection_names,
                )
                if reading is not None:
                    return reading
                if attempt or not needs_name_refresh(img):
                    break
                # 姓名淡出时只补一帧，重新核对房间和整份名单。
                solver.recog.update()
                if cards(solver.recog.img, self.tab).get(self.title) != y:
                    break
        room = self.room
        logger.debug("进驻总览未核实 %s 的完整读数，进入房间复核", room)
        self.leave()
        solver.enter_room(room)
        return None


def enter_staffing_room(solver, room, *, allow_overview=True):
    session = getattr(solver, "_overview", None)
    if session is not None:
        if allow_overview and session.enter(room):
            return
        session.leave()
    solver.enter_room(room)
