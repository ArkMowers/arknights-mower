"""根据岗位交接、宿舍顺序和地图可见范围规划换人和心情读取路线。"""

import math
from collections import Counter
from datetime import datetime
from functools import cache

from arknights_mower.data import base_room_list
from arknights_mower.solvers.base_scheduler.arrangement import _assigned_operator_names
from arknights_mower.utils.dorm_candidates import scheduling_mood_observation
from arknights_mower.utils.operators import Operators
from arknights_mower.utils.plan import RIGHT_SIDE_ROOM_CAPACITY
from arknights_mower.utils.resting_priority import has_resting_mood

_PRODUCTION_ROOMS = frozenset(
    room for room in base_room_list if room.startswith("room_")
)


_ROUTABLE_ROOMS = (
    _PRODUCTION_ROOMS | RIGHT_SIDE_ROOM_CAPACITY.keys() | {"central"}
) - {"train"}


def _needs_map_drag(previous: str, room: str) -> bool:
    if previous in RIGHT_SIDE_ROOM_CAPACITY:
        # 从会客室返回地图后，B103 和 B303 仍露在屏幕左侧。
        if previous == "meeting" and room in ("room_1_3", "room_3_3"):
            return False
        return room in _PRODUCTION_ROOMS
    return previous in _PRODUCTION_ROOMS and room in RIGHT_SIDE_ROOM_CAPACITY


def _same_map_entry(first: str, other: str) -> bool:
    """从未知地图位置出发时，只互换横向边界相同的首站。"""
    if first == other:
        return True
    if first in _PRODUCTION_ROOMS and other in _PRODUCTION_ROOMS:
        _, first_floor, first_column = first.split("_")
        _, other_floor, other_column = other.split("_")
        return first_column == other_column and {first_floor, other_floor} == {"1", "3"}
    return {first, other} <= {"factory", "contact", "recycle"}


def _shortest_map_route(
    rooms: list[str], dependencies: dict[str, set[str]], *, keep_last: bool
) -> list[str]:
    """从首个设施出发，在满足原岗位和末房要求的路线中选择拖图最少的一条。"""
    original = sum(_needs_map_drag(a, b) for a, b in zip(rooms, rooms[1:]))
    if not original:
        return rooms
    middle = rooms[1:-1] if keep_last else rooms[1:]
    bits = {room: 1 << i for i, room in enumerate(middle)}
    required = {
        room: sum(bits.get(source, 0) for source in dependencies[room])
        for room in middle
    }
    # 同一可见范围共享搜索结果。最后一位表示走到固定终点是否要拖图。
    end_bit = 1 << len(middle)
    drags = {
        room: sum(
            1 << i
            for i, target in enumerate(rooms[1:])
            if _needs_map_drag(room, target)
        )
        for room in rooms
    }

    @cache
    def visit(pending, drag_mask, budget):
        if not pending:
            return () if budget or not drag_mask & end_bit else None
        for room, bit in bits.items():
            if not pending & bit or required[room] & pending:
                continue
            cost = int(bool(drag_mask & bit))
            if cost <= budget:
                tail = visit(pending ^ bit, drags[room], budget - cost)
                if tail is not None:
                    return (room, *tail)
        return None

    for budget in range(original):
        path = visit(end_bit - 1, drags[rooms[0]], budget)
        if path is not None:
            return [rooms[0], *path, *(rooms[-1:] if keep_last else ())]
    return rooms


def _mood_map_route(
    rooms: list[str], *, skipped: set[str], fixed: set[str]
) -> tuple[list[str], set[str]]:
    """在宿舍及专项设施之间减少拖图，保留每段首站和专项设施前的末站。"""
    ordered = rooms.copy()
    routed_visits = set()
    positions = []
    for index, room in enumerate([*rooms, None]):
        if room in skipped:
            continue
        if room in _ROUTABLE_ROOMS and room not in fixed:
            positions.append(index)
            continue
        if len(positions) > 2:
            stops = [rooms[position] for position in positions]
            route = _shortest_map_route(
                stops, {stop: set() for stop in stops}, keep_last=room is not None
            )
            if route != stops:
                routed_visits.update(route)
                for position, stop in zip(positions, route):
                    ordered[position] = stop
        positions.clear()
    return ordered, routed_visits


def _work_room_order(work, dependencies):
    pending = list(work)
    ordered = []
    while pending:
        ready = next(
            (room for room in pending if not dependencies[room].intersection(pending)),
            None,
        )
        if ready is None:
            break
        pending.remove(ready)
        ordered.append(ready)
    return ordered, pending


@cache
def _extra_detour_drags(old, new):
    if old == new:
        return 0, 0
    outbound = any(
        _needs_map_drag(new, room) and not _needs_map_drag(old, room)
        for room in _ROUTABLE_ROOMS
    )
    inbound = any(
        _needs_map_drag(room, new) and not _needs_map_drag(room, old)
        for room in _ROUTABLE_ROOMS
    )
    return outbound, inbound


def _handoff_room_order(original, work, dependencies, hours):
    """按离岗紧迫程度尝试下一房，保留能承受整程和逐站插队的路线。"""
    choices = [[room] for room in original]
    can_improve = False
    first = 0
    while first < len(original):
        after = first
        while after < len(original) and original[after] in hours:
            after += 1
        if after - first > 1:
            window = original[first:after]
            preferred = sorted(window, key=hours.__getitem__)
            choices[first:after] = [preferred] * len(window)
            can_improve = can_improve or preferred != window
        first = after + 1
    if not can_improve:
        return original

    dorms = original[len(work) :]

    @cache
    def resumed(pending):
        ready, cyclic = _work_room_order(
            (room for room in work if room in pending), dependencies
        )
        return ready + cyclic + dorms

    @cache
    def return_cost(pending):
        """此处插队后，比较两条路线回程及其后任意多次插队的最大拖图差。"""
        old_pending = tuple(original[len(original) - len(pending) :])
        if pending == old_pending:
            return 0
        old, new = resumed(old_pending), resumed(pending)
        extra = _extra_detour_drags(old[0], new[0])[1]
        for old_from, old_to, new_from, new_to in zip(old, old[1:], new, new[1:]):
            direct = _needs_map_drag(new_from, new_to) - _needs_map_drag(
                old_from, old_to
            )
            detour = (
                _extra_detour_drags(old_from, new_from)[0]
                + _extra_detour_drags(old_to, new_to)[1]
            )
            extra += max(direct, detour)
        return extra

    @cache
    def visit(pending, previous, extra):
        if not pending:
            return () if extra <= 0 else None
        index = len(original) - len(pending)
        old = original[index]
        for room in choices[index]:
            if room not in pending:
                continue
            if len(choices[index]) > 1 and dependencies[room].intersection(pending):
                continue
            if index == 0 and not _same_map_entry(old, room):
                continue
            direct = extra
            if index:
                direct += _needs_map_drag(previous, room) - _needs_map_drag(
                    original[index - 1], old
                )
            rest = tuple(r for r in pending if r != room)
            # 首次让出后余房按原计划续做，每一段仍可再次让出。
            if (
                rest
                and index < len(work)
                and direct + _extra_detour_drags(old, room)[0] + return_cost(rest) > 0
            ):
                continue
            tail = visit(rest, room, direct)
            if tail is not None:
                return (room, *tail)
        return None

    route = visit(tuple(original), "", 0)
    return list(route) if route is not None else original


def _arrangement_room_order(
    plan: dict,
    op_data: Operators,
    *,
    prefer_visible: bool = True,
    allow_open_end=False,
    shift_off=False,
    overview=None,
) -> list[str]:
    """总览按卡片顺序换班，直接进房时先补原工作设施并减少拖图。"""
    if overview is not None:
        return overview.read_order(plan, set(), allow_map=False)
    work = [room for room in plan if not room.startswith("dormitory_")]
    dependencies = {room: set() for room in work}
    for room in work:
        for name in plan[room]:
            operator = op_data.operators.get(name)
            source = operator.current_room if operator is not None else ""
            if source != room and source in dependencies:
                dependencies[room].add(source)
    ordered, pending = _work_room_order(work, dependencies)
    rooms = (
        ordered
        + pending
        + sorted(
            (room for room in plan if room.startswith("dormitory_")),
            key=lambda room: int(room.split("_")[1]),
        )
    )
    if not prefer_visible or len(ordered) < 2:
        return rooms
    counts = Counter(
        name
        for names in plan.values()
        for name in names
        if name not in ("Current", "Free", "_", "")
    )
    movable = {
        room
        for room in ordered
        if room in _ROUTABLE_ROOMS
        and plan[room]
        and all(counts[name] == 1 for name in plan[room])
    }
    open_end = (
        allow_open_end and len(movable) == len(rooms) and "central" not in movable
    )
    start = 0
    for end in range(1, len(rooms)):
        if end == len(rooms) - 1 or rooms[end] not in movable:
            if end - start >= (2 if open_end else 3):
                rooms[start : end + 1] = _shortest_map_route(
                    rooms[start : end + 1], dependencies, keep_last=not open_end
                )
            start = end
    if shift_off:
        hours = _planned_handoff_hours(plan, ordered, counts, op_data)
        if not open_end:
            hours.pop(rooms[-1], None)
        return _handoff_room_order(rooms, work, dependencies, hours)
    return rooms


def _handoff_hours_to_limit(op, data, now, calculated_rates):
    same_slot = not getattr(op, "_projected_work_position_changed", False)
    if calculated_rates is not None and same_slot and op.lower_limit == 0:
        deadline = op.working_zero_deadline(now)
        if deadline is not None:
            return (deadline - now).total_seconds() / 3600
    observation = scheduling_mood_observation(data, op.name, now)
    if observation is None:
        return None
    mood, stamp = observation
    if calculated_rates is not None:
        if mood <= op.lower_limit:
            return 0.0
        rate = calculated_rates.get(op.name)
        if rate is None or not math.isfinite(rate):
            return None
        return (mood - op.lower_limit) / rate if rate > 0 else math.inf
    if (
        not same_slot
        or stamp != op.time_stamp
        or op.mood_is_prediction
        or not has_resting_mood(op, now)
    ):
        return None
    if op.lower_limit > 0 and op.mood <= op.lower_limit:
        return 0.0
    if op.exhaust_time is not None and op.mood != 24:
        return max(0.0, (op.exhaust_time - now).total_seconds() / 3600)
    if mood <= op.lower_limit:
        return 0.0
    if not math.isfinite(op.depletion_rate) or op.depletion_rate <= 0:
        return None
    elapsed = (now - stamp).total_seconds() / 3600
    return max(0.0, (op.mood - op.lower_limit) / op.depletion_rate - elapsed)


def _planned_handoff_hours(plan, ordered, counts, data):
    """从本次已排定的交接中找出即将离岗的主班，每间房取最早到下限的时长。"""
    work_targets = _assigned_operator_names(plan)
    beds = {
        name
        for room, names in plan.items()
        if room.startswith("dormitory_")
        for name in names
        if counts[name] == 1
    }
    occupants = {}
    for op in data.operators.values():
        if op.current_room in plan and op.current_index >= 0:
            row = occupants.setdefault(op.current_room, {})
            row[op.current_index] = op if op.current_index not in row else None
    departing = {}
    for room in ordered:
        if room not in _ROUTABLE_ROOMS:
            continue
        workers = []
        row = occupants.get(room, {})
        # 确认工作房时，短名单会清空已观察到的末尾岗位。
        targets = dict.fromkeys(row)
        targets.update(enumerate(plan[room]))
        for index, target in targets.items():
            op = row.get(index)
            if op is None:
                break
            if target == "Current":
                if counts[op.name]:
                    break
            elif target is not None and counts[target] != 1:
                break
            elif (
                op.is_high()
                and op.name not in work_targets
                and not op.workaholic
                and not op.room.startswith("dormitory_")
                and (op.room == room or op.name in beds)
            ):
                workers.append(op)
        else:
            if workers:
                departing[room] = workers
    if len(departing) < 2:
        return {}
    now = getattr(data, "_projection_now", None) or datetime.now()
    rates = data.calculated_mood_rates(now) if data.mood_calculation_enabled else None
    hours = {}
    for room, workers in departing.items():
        times = [_handoff_hours_to_limit(op, data, now, rates) for op in workers]
        if 0 in times:
            hours[room] = 0.0
        elif None not in times:
            hours[room] = min(times)
    return hours
