"""普通宿舍补位的候选顺序、占床资格及选人页复核范围。"""

from dataclasses import dataclass
from datetime import datetime

from arknights_mower.utils.dorm_candidates import (
    card_mood_estimate,
    dorm_candidate_mood,
)
from arknights_mower.utils.resting_priority import (
    RestingTier,
    crafting_rest_candidates,
    crafting_rest_order,
    is_full_dorm_filler,
    resting_key,
    resting_tier,
)


class DormFillPool:
    """空床和接管共用恢复顺序。满心情垫位只用于空床兜底。"""

    def __init__(self, data, candidates, now, *, estimates=None, rejected=()):
        self.data = data
        self.now = now
        estimated = [
            name
            for name in candidates.estimated_recovering
            if name in data.operators and (estimates is None or name in estimates)
        ]
        names = [
            name
            for name in [*candidates.recovering, *estimated]
            if name not in rejected and not data.operators[name].current_room
        ]
        self.names = names
        needs_check = (
            set(candidates.unknown) | set(candidates.recovering) | set(rejected)
        )
        self.full = [
            name
            for name in candidates.filling
            if name not in needs_check
            and (name not in data.operators or not data.operators[name].current_room)
        ]
        self.limited = set()
        if estimated:
            # 实读候选已经排好序，合并预估后才需要重新排序。
            names.sort(key=lambda name: resting_key(data, name, now))
            self.names = crafting_rest_order(data, names)
            # 只凭预估时，普通替班和候补不能占用未回满住客的床。
            self.limited = set(estimated).difference(
                crafting_rest_candidates(data, estimated)
            )

    def pick_full(self, position, plan, *, group_transitions=None):
        """选择可用于满员兜底的卡片，未登记的姓名仍须由选人页确认。"""
        for name in self.full:
            if self.data.dorm_capacity_allows(
                name, position, plan=plan, group_transitions=group_transitions
            ):
                self.full.remove(name)
                return name
        return None

    def pick(
        self, position, plan, *, occupied=None, preferred=None, group_transitions=None
    ):
        """实际有住客时，只有更高层级或原人选失效才改选接管者。"""
        data = self.data
        names = self.names
        if occupied is not None:
            resident = data.get_current_operator(*position)
            if (
                resident is None
                or occupied.name
                and occupied.name != resident.name
                or data.is_free_room_excluded(resident.name)
            ):
                return None
            full = is_full_dorm_filler(data, resident.name, self.now)
            if preferred in names:
                names = sorted(
                    names,
                    key=lambda name: (
                        resting_key(data, name, self.now)[:2],
                        name != preferred,
                    ),
                )
        for name in names:
            if occupied is None:
                if data.dorm_capacity_allows(
                    name, position, plan=plan, group_transitions=group_transitions
                ):
                    return name
                continue
            if (
                name in self.limited
                and not full
                and resting_tier(data, name, self.now)
                > RestingTier.PRIORITY_REPLACEMENT
            ):
                continue
            if data._slot_takable(
                occupied, requester=name, plan=plan, group_transitions=group_transitions
            ):
                return name
        return None


@dataclass(frozen=True)
class DormFillReview:
    """只重新分配普通补位。空床按缺口选人，接管时保留仍有资格的同级人选。"""

    slots: dict[int, str]
    observed: tuple[str, ...] = ()
    rejected: frozenset[str] = frozenset()

    def open_row(self, row):
        return [
            "Free" if index in self.slots else name for index, name in enumerate(row)
        ]

    def ordered_slots(self, data, room, free, pool):
        """先处理具名接管，以免空床占用另一床唯一能接管的人选。"""

        def priority(index):
            name = self.slots.get(index)
            if name in pool.names and data.get_current_operator(room, index):
                return resting_key(data, name, pool.now)[:2]
            return RestingTier.EXCLUDED, 0

        return sorted(free, key=priority)


def ordinary_fill_slots(data, task, room, agents):
    """返回可以复核的普通床及其接管人选，排除固定换班、跨房调床和确认目标。"""
    # 抢占单回位或隔离换床可能改变补位落点。原补空名单仍供临近跑单时简化使用。
    planned = {
        name
        for row in getattr(task, "dorm_fill_plan", {}).values()
        for name in row
        if name not in ("", "Free", "Current")
    }
    resolved = getattr(task, "dorm_selection_fillers", {}).get(room, {})
    expected = getattr(task, "group_shift_expected", {})
    explicit = getattr(task, "backup_explicit_slots", ())
    slots = {}
    for index, name in enumerate(agents):
        if (room, index) in expected or (room, index) in explicit:
            continue
        if name == "Free":
            slots[index] = ""
            continue
        if name != resolved.get(index) and name not in planned:
            continue
        op = data.operators.get(name)
        if op is None or op.is_high() or op.current_room.startswith("dorm"):
            continue
        if op.current_room:
            source = task.plan.get(op.current_room, ())
            if 0 <= op.current_index < len(source) and source[op.current_index] not in (
                "Current",
                name,
            ):
                # 本批明确离岗的干员仍按整批安排入住。
                continue
        slots[index] = name if name in planned else ""
    return slots


@dataclass(frozen=True)
class DormMoodPage:
    """一次连续宿舍换班内共享首屏读数，不保存截图或点击坐标。"""

    room: str
    visible: frozenset[str]
    samples: dict[str, tuple[float, datetime]]
    occupied: frozenset[str]

    def remaining(self, data, room, candidates, count):
        if room == self.room:
            return ()
        eligible = set(candidates.filling)
        # 新离岗的干员可能进入心情升序首屏。预约解除后首屏内漏读的卡片也要重读。
        if self.occupied & eligible:
            return ()
        for name in self.visible & eligible:
            if (
                name not in self.samples
                or data.dorm_mood_estimates.get(name) != self.samples[name]
            ):
                return ()
        remaining = tuple(
            name
            for name in self.samples
            if name in eligible
            and name not in data.unverified_idle
            and (op := data.operators.get(name)) is not None
            and not op.current_room
            and card_mood_estimate(data, name) is not None
            and (mood := dorm_candidate_mood(data, name)) is not None
            and mood < op.upper_limit
        )
        return remaining if len(remaining) >= count else ()
