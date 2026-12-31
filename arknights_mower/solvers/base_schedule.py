import copy
import json
import math
import os
import pathlib
import re
from collections import Counter, defaultdict, deque
from contextlib import ExitStack, nullcontext
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from functools import cache, lru_cache, partial
from tempfile import TemporaryDirectory
from time import monotonic
from typing import TYPE_CHECKING, Literal
from uuid import uuid4

import cv2
import numpy as np
import requests
from packaging.version import InvalidVersion, Version

from arknights_mower.data import (
    agent_branch,
    agent_list,
    agent_profession,
    base_room_list,
    stage_data_full,
    workshop_formula,
)
from arknights_mower.solvers.base_mixin import (
    AgentCardObservationNotReady,
    AgentPageNotAdvanced,
    AgentSelectionNotReady,
    AgentSelectionPageChanged,
    BaseMixin,
    agent_card_selected,
    fixed_selection_profile,
    selection_shows_power_plant,
    selection_title_matches,
)
from arknights_mower.solvers.base_scheduler.arrangement import (
    GroupShiftBlocked,
    ProductSwitchDeferred,
    _assigned_operator_names,
    _merge_dorm_arrangement,
    _merge_plan_overlay,
    _merge_shift_transition,
    _requires_direct_retry,
)
from arknights_mower.solvers.base_scheduler.backup_transition import (
    BackupTransitionMixin,
)
from arknights_mower.solvers.base_scheduler.dorm_release import DormReleaseMixin
from arknights_mower.solvers.base_scheduler.facility_observation import (
    FacilityObservationMixin,
)
from arknights_mower.solvers.base_scheduler.group_shift import GroupShiftMixin
from arknights_mower.solvers.base_scheduler.order_execution import (
    OrderExecutionMixin,
)
from arknights_mower.solvers.base_scheduler.order_planning import (
    ORDER_PAGE_ENTRY_FAILURE,
    ORDER_SELECTION_BUTTON_LOST,
    ORDER_SELECTION_NETWORK_LOOP,
    ORDER_SELECTION_NETWORK_TIMEOUT,
    ORDER_SELECTION_UNKNOWN,
    SELECTION_ENTRY_FAILURE,
    OrderPlanningMixin,
    OrderReturnUnresolved,
)
from arknights_mower.solvers.base_scheduler.room_observation import (
    RoomObservationMixin,
    _room_roster_size,
)
from arknights_mower.solvers.base_scheduler.shift_cycle import ShiftCycleMixin
from arknights_mower.solvers.base_scheduler.staffing_confirmation import (
    RunOrderConfirmationUnresolved,
    StaffingConfirmationMixin,
)
from arknights_mower.solvers.base_scheduler.task_recovery import (
    TaskRecoveryMixin,
    TrainingSubmissionUnconfirmed,
)
from arknights_mower.solvers.clue_credit import ClueCreditMixin
from arknights_mower.solvers.clue_gift import ClueGiftMixin, clue_card_number
from arknights_mower.solvers.credit import CreditSolver
from arknights_mower.solvers.cultivate_depot import cultivate as cultivateDepotSolver
from arknights_mower.solvers.depotREC import depotREC as DepotSolver
from arknights_mower.solvers.emergency import RESUME_META, EmergencyRecoveryMixin
from arknights_mower.solvers.local_operation import (
    FOLLOWUP_TASK_META,
    get_required_runs_total,
    get_stage_drain_runs_total,
)
from arknights_mower.solvers.local_operation_execution import run_local_operation
from arknights_mower.solvers.mail import MailSolver
from arknights_mower.solvers.monthly_card import MonthlyCardReminder
from arknights_mower.solvers.navigation import NavigationSolver
from arknights_mower.solvers.operation import OperationSolver
from arknights_mower.solvers.reclamation_algorithm import ReclamationAlgorithm
from arknights_mower.solvers.record import (
    apply_copilot_result,
    apply_workshop_inventory,
    battle_inventory_active,
    claim_copilot_item,
    finish_copilot_item,
    get_inventory_counts,
    invalidate_workshop_inventory,
    load_maa_blackflow_progress,
    load_maa_sss_progress,
    maa_event_shop_completed,
    mark_maa_event_shop_complete,
    prepare_copilot_progress,
    save_current_state,
    save_exception,
    save_log,
    save_maa_blackflow_progress,
    save_maa_sss_progress,
    save_recycling_collection,
    update_recycling_operators,
    workshop_inventory_changed,
)
from arknights_mower.solvers.recruit import RecruitSolver
from arknights_mower.solvers.report import ReportSolver
from arknights_mower.solvers.secret_front import SecretFront
from arknights_mower.solvers.shop import CreditShop, CreditShopIncomplete
from arknights_mower.solvers.skland import SKLand
from arknights_mower.solvers.staffing_overview import (
    OverviewEntryUnavailable,
    OverviewFallbackDeferred,
    active_overview,
    enter_staffing_room,
    idle_training_roster,
    staffing_batch,
    staffing_session,
    training_roster_matches,
)
from arknights_mower.utils import (
    config,
    detector,
    maa_control,
    rapidocr,
    round_stop,
    segment,
)
from arknights_mower.utils import typealias as tp
from arknights_mower.utils.activity_observations import (
    begin_maa_observations,
    clear_maa_observations,
    observe_activity,
    observe_maa_callback,
    observed_activity,
    remember_maa_activity,
)
from arknights_mower.utils.calculated_mood import (
    finish_mood_calculation,
    log_mood_calculation,
)
from arknights_mower.utils.character_recognize import (
    estimate_agent_mood,
    idle_card_confirmed,
)
from arknights_mower.utils.config.conf import has_maa_award_tasks
from arknights_mower.utils.crash_recovery import is_memory_error
from arknights_mower.utils.csleep import MowerExit, csleep
from arknights_mower.utils.datetime import (
    format_time,
    get_server_time,
    get_server_weekday,
    is_game_date,
)
from arknights_mower.utils.device.adb_client.server import (
    SharedADBError,
    guard_adb,
)
from arknights_mower.utils.device.device import Device
from arknights_mower.utils.device.io_budget import io_timeout
from arknights_mower.utils.device.recovery import (
    DeviceRecoveryError,
)
from arknights_mower.utils.digit_reader import DigitReader
from arknights_mower.utils.dorm_candidates import (
    dorm_candidate_mood,
    dorm_candidates,
    dorm_mood_snapshot,
    dorm_task_reservations,
    product_wait_resting_replacements,
    retained_task_reservations,
    scheduling_mood_observation,
    scheduling_mood_reaches,
    unstarted_product_wait,
    vacant_dorm_slots,
)
from arknights_mower.utils.dorm_filling import (
    DormFillPool,
    DormFillReview,
    DormMoodPage,
    ordinary_fill_slots,
)
from arknights_mower.utils.dorm_recovery import (
    DirectDormArrival,
    DormRecoveryPaddingUnavailable,
    continuing_roommate,
    dorm_departures_sampled,
    has_pending_roommate_readback,
    recovery_managers,
    recovery_order_target,
    remember_roommate_target,
)
from arknights_mower.utils.email import maa_template, send_message, task_template
from arknights_mower.utils.emergency_recovery import recovery_target_reached
from arknights_mower.utils.graph import SceneGraphSolver
from arknights_mower.utils.image import cropimg, loadres, thres2
from arknights_mower.utils.log import log_parent_context, logger
from arknights_mower.utils.long_task_windows import (
    MAA_LONG_TASK_TYPES,
    automatic_long_tasks_enabled,
    long_task_schedule,
    long_task_window,
)
from arknights_mower.utils.maa_award import (
    AWARD_CHECKS,
    DAILY_REWARDS,
    MONTHLY_EXCHANGES,
    TICKET_MILESTONES,
    maa_check_done,
)
from arknights_mower.utils.maa_backup import MaaCallError
from arknights_mower.utils.maa_callback import (
    REPORT_REQUEST,
    MaaCallbackLog,
    blackflow_boss_stop_reached,
    parse_details,
)
from arknights_mower.utils.maa_report import upload_report
from arknights_mower.utils.manufacture_product import (
    DRONE_SECONDS,
    MANUFACTURE_PRODUCTS,
    TRADE_PRODUCTS,
    current_unit_remaining,
    drone_plan,
    parse_product_task_meta,
    product_switch_seconds,
    product_task_meta,
)
from arknights_mower.utils.mastery_support_types import TrainingObservationError
from arknights_mower.utils.network_adaptation import get_network_adaptation
from arknights_mower.utils.operation_timing import (
    estimate_dorm_minutes,
    estimate_work_minutes,
    record_dorm_recovery,
    record_selection_retry,
    timed_room,
    timed_step,
)
from arknights_mower.utils.operators import (
    TRADE_ORDER_AGENTS,
    Dormitory,
    Operator,
    Operators,
)
from arknights_mower.utils.path import resolve_config_path, temporary_root
from arknights_mower.utils.plan import RIGHT_SIDE_ROOM_CAPACITY
from arknights_mower.utils.product_recognition import manufacture_detail_pause_state
from arknights_mower.utils.recognize import RecognizeError, Recognizer, Scene
from arknights_mower.utils.replacement_check import (
    invalidate_replacement_checks,
    run_replacement_check,
    sync_replacement_checks,
)
from arknights_mower.utils.resource_pkg import refresh_resource_at_boundary
from arknights_mower.utils.resting_priority import (
    RestingTier,
    crafting_rest_candidates,
    has_resting_mood,
    resting_key,
    resting_mood,
    resting_tier,
)
from arknights_mower.utils.run_order_network import (
    base_ready_for_run_order,
    bind_run_order_network,
    finish_run_order_network,
    reconcile_run_order_network,
    run_order_entry_seconds,
    run_order_network_allowance,
    run_order_network_scope,
    with_run_order_network,
)
from arknights_mower.utils.scene_recovery import (
    SceneRecoveryExhausted,
    recover_base_scene,
)
from arknights_mower.utils.scheduler_task import (
    MAINTENANCE_TASK_TYPES,
    MANUAL_TASK_TYPES,
    ORDINARY_ARRANGEMENT_TYPES,
    SchedulerTask,
    TaskScope,
    TaskTypes,
    adjust_run_order_for_maintenance,
    blocked_run_order_ids,
    blocking_staffing_priority,
    defer_dorm_before_priority_task,
    estimate_task_duration,
    fiammetta_charge_target,
    find_next_task,
    plan_dorm_fill,
    plan_dorm_isolation,
    prioritize_new_dorm_recovery,
    protect_priority_tasks,
    rebalance_plan_swap_dorms,
    remove_queued_task,
    resolve_mastery_backup_tasks,
    retain_mastery_backup_tasks,
    scheduling,
    simplify_dorm_fill,
    staffing_recognizer,
    sync_fiammetta_recovery,
    task_view,
    try_add_release_dorm,
    try_workshop_tasks,
)
from arknights_mower.utils.selection_branch import (
    branch_filter_state,
    select_visible_branch,
)
from arknights_mower.utils.selection_order import (
    room_shows_two_slots,
    selection_slot,
    stationary_selection_confirm,
)
from arknights_mower.utils.simulator import restart_simulator
from arknights_mower.utils.skland_log import redact_signing_text
from arknights_mower.utils.staffing_overview import (
    dorm_selection_x,
    overview_tab,
    selection_title,
)
from arknights_mower.utils.station_filter import (
    station_filter_on_entry,
    station_filter_shows_all,
)
from arknights_mower.utils.task_presentation import (
    build_task_presentation,
    facility_label,
    format_task_log_message,
    format_wait_duration,
)
from arknights_mower.utils.trading_order import TradingOrder
from arknights_mower.utils.workshop_limits import WorkshopSelectionBlocked
from arknights_mower.utils.workshop_ui import (
    CONFIRM_OPERATOR,
    FORMULA_TABS,
    OPEN_FORMULA,
    scale_point,
)

if TYPE_CHECKING:
    from arknights_mower.utils.growth_farming import ChipFarmingTarget

_LONG_IDLE_SECONDS = 300
_MAA_UNLIMITED_MEDICINE = 2**31 - 1


def _is_mastery_busy(operator_name: str) -> bool:
    try:
        from arknights_mower.utils.mastery_db import is_operator_busy

        return is_operator_busy(operator_name)
    except Exception:
        return False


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
        solver.last_train_mood_read = datetime.now()
    if any(item.get("agent") for item in mood_data):
        solver._log_room_mood("train", mood_data)
    if automatic:
        reconcile_short(solver, room_state, defer_collect=False)
    solver.last_train_mood_attempt = datetime.now()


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


def _add_group_to_fix_plan(fix_plan: dict, op_data: Operators, group: str) -> None:
    """把组内真正不在岗的成员写进 fix_plan；已在静态槽位的成员跳过。

    已在岗成员写进去只是 no-op：arrange 逐房间对比后「任务与当前房间相同，
    跳过」。当唯一真实修复项（如训练室）被 _suppress_train_correction 抑制时，
    no-op 项撑起 fix_plan 永不收敛 → 排班死循环。
    """
    for name in op_data.groups[group]:
        agent = op_data.operators[name]
        if agent.room == agent.current_room and agent.index == agent.current_index:
            continue
        if agent.room not in fix_plan:
            fix_plan[agent.room] = ["Current"] * len(op_data.plan[agent.room])
        fix_plan[agent.room][agent.index] = name


def _maa_client_type(device=None) -> str:
    """推导 MAA 集成协议的客户端类型：官服 Official，B 服 Bilibili。"""
    package = getattr(device, "game_package", None)
    if package in {"com.hypergryph.arknights", "com.hypergryph.arknights.bilibili"}:
        return "Official" if package == "com.hypergryph.arknights" else "Bilibili"
    return "Official" if config.conf.package_type == 1 else "Bilibili"


# 战术分队类（对照 RoguelikeSquadIsProfessional），凹开局直升精二仅对这类分队下发
_PROFESSIONAL_SQUADS = (
    "突击战术分队",
    "堡垒战术分队",
    "远程战术分队",
    "破坏战术分队",
)

# 刷开局期望奖励键，与协议 collectible_mode_start_list 的九项一致
_COLLECTIBLE_START_KEYS = (
    "hot_water",
    "shield",
    "ingot",
    "hope",
    "random",
    "key",
    "dice",
    "ideas",
    "ticket",
)


class RunOrderMissed(Exception):
    """本次跑单已错过倒计时窗口，交回调度重新读单规划。"""

    def __init__(self, room):
        super().__init__("检测到漏单！")
        self.room = room


CLUE_RECEIPT_SCENES = frozenset(
    (
        Scene.INFRA_CONFIDENTIAL,
        Scene.CLUE_DAILY,
        Scene.CLUE_RECEIVE,
        Scene.CLUE_PLACE,
        Scene.CLUE_GIVE_AWAY,
        Scene.CLUE_SUMMARY,
        Scene.CLUE_MESSAGE_BOARD,
        Scene.CLUE_ACCESS_RECORD,
    )
)


class FriendClueReceiptIncomplete(Exception):
    """接收好友线索时出错，原任务等待新的领取页或会客室观测。"""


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


class RoomArrangementDeferred(RuntimeError):
    """房间重试暂未成功，保留剩余任务并把调度权交回队列。"""

    def __init__(self, room, error, *, submitted_training_slot=None):
        super().__init__(str(error))
        self.room = room
        self.submitted_training_slot = submitted_training_slot
        self.training_selection_wait = None


class RescueReleasePaddingUnavailable(RoomArrangementDeferred):
    """救急清退缺少菲亚梅塔前的补位干员。"""


class MoodArrangementChanged(RuntimeError):
    """首次提交前的普通换班条件变化，取消暂选后重新规划。"""


# MAA 掉落统计：回调随时可能到达，模块级初值保证首次回调不会因缺名而中断。
stage_drop = {"details": [], "summary": {}}


def _drop_entries(value):
    """掉落条目必须是对象列表；畸形负载不得进入 maa_stop 汇报模板。"""
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def reset_stage_drop():
    """开始新一轮 MAA 前清空掉落统计，供回调累积与 maa_stop 汇报共用。"""
    stage_drop["details"] = []
    stage_drop["summary"] = {}


class ProductSwitchFailed(RuntimeError):
    def __init__(self, message, rooms):
        super().__init__(message)
        self.rooms = tuple(rooms)


class ProductSwitchPriorityDeferred(Exception):
    """整批操作尚未开始，等待已有关键任务完成后重新准入。"""


@dataclass(frozen=True, slots=True)
class _WeeklyPlanSettings:
    key: str
    filter_by_availability: bool | None


@dataclass(frozen=True, slots=True)
class StagePlan:
    stages: list[str]
    growth: "ChipFarmingTarget | None" = None
    limit_fallback: bool = False
    fallback_source: tuple[str | None, int] | None = None
    after_annihilation: tuple[str, ...] = ()

    def limit_rules(self, stage, saved_rules=None):
        if self.limit_fallback:
            return []
        if self.growth:
            return [self.growth.rules[stage]] if stage in self.growth.rules else []
        return saved_rules


@dataclass(slots=True)
class _RoutineDronePause:
    checked_roster: frozenset[tuple[int, str]] | None = None
    observed_roster: frozenset[tuple[int, str]] | None = None

    def can_recheck(self) -> bool:
        return (
            bool(self.observed_roster) and self.observed_roster != self.checked_roster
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
            and 0 <= (datetime.now() - self.capture_started_at).total_seconds() <= 1
        )


class BaseSchedulerSolver(
    TaskRecoveryMixin,
    OrderPlanningMixin,
    OrderExecutionMixin,
    StaffingConfirmationMixin,
    FacilityObservationMixin,
    RoomObservationMixin,
    GroupShiftMixin,
    ShiftCycleMixin,
    DormReleaseMixin,
    BackupTransitionMixin,
    ClueCreditMixin,
    ClueGiftMixin,
    EmergencyRecoveryMixin,
    SceneGraphSolver,
    BaseMixin,
):
    """
    收集基建的产物：物资、赤金、信赖
    """

    # MAA 回调日志：每次 initialize_maa 建立新实例，本轮 MAA 的可读进度行来自它。
    maa_callback: MaaCallbackLog | None = None

    def __init__(
        self,
        device: Device = None,
        recog: Recognizer = None,
        *,
        connection_retries: int = 3,
    ) -> None:
        self._monthly_card_reminder = MonthlyCardReminder()
        super().__init__(device, recog, connection_retries=connection_retries)
        self.op_data = None
        self.party_time = None
        self.drone_time = None
        self._routine_drone_pauses: dict[str, _RoutineDronePause] = {}
        self._confirmed_empty_work_rooms: set[str] = set()
        self.reload_time = None
        self.clue_count_limit = 9
        self.enable_party = True
        self.leifeng_mode = False
        self.digit_reader = DigitReader()
        self.error = False
        self.clue_count = 0
        self.task = None
        self.tasks = []
        self.waiting_group_shifts = []
        self.backup_group_task_issued = set()
        self.free_clue = None
        self.credit_fight = None
        self.maa_daily_completed = {}
        self.maa_daily_tasks = {}
        self.display_observations = {}
        self.task_count = 0
        self.refresh_connecting = False
        self.recruit_time = None
        self.last_clue = None
        self.sleeping = False
        self._simulator_closed_for_idle = False
        self._idle_observation_pending = False
        self.operators = {}
        self.last_execution = {"maa": None, "recruit": None, "todo": None}
        self.annihilation_lock_mail_day = None
        self.order_reader = TradingOrder()
        self.sign_in = (datetime.now() - timedelta(days=1, hours=4)).date()
        # 尚无记录时取上一游戏日；本机时钟在 UTC+8 以东时，按本地日期推算可能落在当前游戏日。
        previous_game_day = get_server_time().date() - timedelta(days=1)
        self.daily_report = previous_game_day
        self.daily_skland = previous_game_day
        self.daily_skland_attempt = None
        self.daily_mail = previous_game_day
        self.daily_event_sign_in = previous_game_day
        self.daily_event_sign_in_attempt = None
        self.daily_visit_friend = previous_game_day
        self.daily_visit_friend_attempt = None
        self.maa_copilot_progress = {}
        self.maa_copilot_task = None
        self.maa_paradox_task = None
        self.maa_sss_task = None
        self.maa_blackflow_task = None
        self.maa_event_shop_task = None
        self.ideal_resting_count = 4
        self.choose_error = set()
        self.drop_send = False
        self.global_plan = {}
        self.local_operation_followup_time = None
        self.train_room_state = None
        self.emergency_state = None
        self._emergency_startup_pending = False
        self._startup_run_order_check_pending = True
        self._startup_mood_observations = {}
        workshop_inventory_changed.set()
        self._register_network_wait_observer()

    @property
    def drone_room(self):
        effective = getattr(getattr(self, "op_data", None), "config", None)
        room = getattr(effective, "drone_room", None)
        if room is not None:
            return room or None
        return getattr(self, "_drone_room", None)

    @drone_room.setter
    def drone_room(self, room):
        self._drone_room = room

    @property
    def drone_count_limit(self):
        effective = getattr(getattr(self, "op_data", None), "config", None)
        limit = getattr(effective, "drone_count_limit", None)
        return config.conf.drone_count_limit if limit is None else limit

    def _register_network_wait_observer(self):
        owner = getattr(self, "recog", None)
        if owner is None:
            return
        get_network_adaptation(owner).set_observation_callback(
            self._on_network_wait_observed
        )

    def _on_network_wait_observed(self, event):
        # 只更新待执行任务的参数，队列仍由下一次正常调度排序。
        bind_run_order_network(
            self.tasks,
            self.recog,
            config.conf,
            event.observed_at,
            op_data=getattr(self, "op_data", None),
        )

    @staticmethod
    def _scheduler_now():
        """换班预演、任务恢复和跑单规划使用同一调度时钟。"""
        return datetime.now()

    @staticmethod
    def _scheduler_monotonic():
        """跨房间读取、读单和换人确认共用同一单调时钟。"""
        return monotonic()

    @staticmethod
    def _mastery_busy(name):
        return _is_mastery_busy(name)

    def _protect_priority_tasks(self):
        protect_priority_tasks(
            self.tasks,
            op_data=getattr(self, "op_data", None),
            recog=staffing_recognizer(self),
        )

    def _schedule_tasks(self, tasks=None):
        # 初始化碰撞检查使用临时队列，只有实际派发队列能复用当前画面。
        live = tasks is None or tasks is getattr(self, "tasks", None)
        return scheduling(
            self.tasks if tasks is None else tasks,
            op_data=getattr(self, "op_data", None),
            recog=staffing_recognizer(self) if live else None,
        )

    def find_next_task(
        self,
        compare_time: datetime | None = None,
        task_type="",
        compare_type: Literal["<", "=", ">"] = "<",
        meta_data="",
        *,
        scope=TaskScope.DISPATCH,
        operator_name: str | None = None,
    ):
        """找符合条件的下一个任务

        Args:
            tasks: 任务列表
            compare_time: 截止时间
        """
        return find_next_task(
            self.tasks,
            compare_time,
            task_type,
            compare_type,
            meta_data,
            scope=scope,
            op_data=getattr(self, "op_data", None),
            operator_name=operator_name,
        )

    @property
    def party_time(self):
        return self._party_time

    @party_time.setter
    def party_time(self, value):
        self._party_time = value
        if self.op_data is not None:
            current_party_time = getattr(self.op_data, "party_time", None)
            if current_party_time is None or (
                isinstance(current_party_time, datetime)
                and current_party_time <= datetime.now()
            ):
                self.op_data.party_time = value

    def set_detected_party_time(self, value):
        """写入会客室界面确认过的线索交流状态。

        ``party_time`` 的普通 setter 会保留尚未到期的旧值，避免开始刷新时的
        临时清空让依赖它的副表误切换。界面读取结果不是临时状态：读不到倒计时
        表示交流已经结束，必须覆盖旧预测，哪怕旧预测时间仍在未来。
        """
        self._party_time = value
        if self.op_data is not None:
            self.op_data.party_time = value

    def read_party_time(self):
        """读取线索交流结束时间；空倒计时表示交流已经结束。"""
        remaining = self.read_time(((1768, 438), (1902, 480)), None)
        if remaining is None:
            return None
        return datetime.now() + timedelta(seconds=remaining)

    @staticmethod
    def _room_slot_has_status(gray, top, resource, threshold=0.95):
        # 只匹配心情下方的状态文字，排除头像上的同名提示和右侧倒计时。
        status = gray[top + 132 : top + 174, 1470:1620]
        template = loadres(resource, gray=True)
        if status.shape[0] < template.shape[0] or status.shape[1] < template.shape[1]:
            return False
        return (
            cv2.matchTemplate(status, template, cv2.TM_CCOEFF_NORMED).max() >= threshold
        )

    def read_operator_time(self, room, index, cord):
        """从采集时刻计算倒计时终点。宿舍读时失败时保留待核实的恢复期限。"""
        remaining = self.read_time(cord, None)
        if remaining is None:
            if room.startswith("dorm"):
                raise RecognizeError(f"房间 {room} 第 {index + 1} 槽位恢复倒计时未核实")
            logger.info(
                f"{facility_label(room, getattr(self, 'op_data', None))} "
                f"{index + 1}号位未显示干员倒计时，按非工作状态或心情耗尽处理",
                extra={"log_room": room},
            )
            return datetime.now()
        if (
            not isinstance(remaining, (int, float))
            or not math.isfinite(remaining)
            or remaining < 0
        ):
            raise RecognizeError(f"房间 {room} 第 {index + 1} 槽位倒计时未核实")
        sampled_at = getattr(getattr(self, "recog", None), "capture_started_at", None)
        if not isinstance(sampled_at, datetime):
            sampled_at = datetime.now()
        return sampled_at + timedelta(seconds=remaining)

    def _run_mastery_with_recovery(self, action):
        """本次执行内有限复核，耗尽后交给原任务的失败保留边界。"""
        for attempt in range(3):
            try:
                return action(self)
            except TrainingObservationError:
                if attempt == 2:
                    raise
                logger.warning(
                    "训练状态未确认，本次执行重新进房复核（%s/3）", attempt + 2
                )
                self.back_to_infrastructure()

    def _observe_failed_arrangement_confirmation(self):
        """确认或跑单导航失败后只补一次完整实读，任务阶段仍由原执行流程处理。"""

        pending = self._pending_arrangement_recovery()
        if (
            not pending
            or "_order_return_unresolved" in self.__dict__
            or self.scene() != Scene.INFRA_MAIN
        ):
            return False
        for task, failure, training_slot, stage in pending:
            recovery = getattr(task, "confirmation_recovery_rooms", {})
            navigation = getattr(task, "order_navigation_observations", {})
            for room in failure.get("rooms", ()):
                if stage:
                    if navigation.get(room) == stage or room not in self.op_data.plan:
                        continue
                elif room not in task.plan or recovery.get(room) == "consumed":
                    continue
                observation = SchedulerTask(
                    task_type=task.type, task_plan={room: task.plan.get(room, [])}
                )
                observation.arrangement_retry_room = room
                budget = estimate_task_duration(observation, op_data=self.op_data)
                budget += timedelta(seconds=60 if room.startswith("dorm") else 15)
                if any(
                    pending is not task
                    and pending.time <= datetime.now() + budget
                    and (
                        pending.type
                        in MAINTENANCE_TASK_TYPES
                        | {
                            TaskTypes.RUN_ORDER,
                            TaskTypes.FIAMMETTA,
                            TaskTypes.SKILL_UPGRADE,
                            TaskTypes.SWAP_SUPPORT,
                        }
                        or getattr(pending, "strict_mood_limit", False)
                    )
                    for pending in task_view(
                        self.tasks, TaskScope.DISPATCH, self.op_data
                    )
                ):
                    continue
                # 旧存档按失败原因补齐；同一任务的同一房间不因重登重新获权。
                if stage:
                    navigation[room] = stage
                    task.order_navigation_observations = navigation
                else:
                    recovery[room] = "consumed"
                    task.confirmation_recovery_rooms = recovery
                try:
                    saved = save_current_state()
                except Exception as exc:
                    logger.error("保存确认恢复状态失败，保留原任务：%s", exc)
                    return True
                if saved is not True:
                    logger.error("保存确认恢复状态失败，保留原任务")
                    return True
                current_task = self.task
                self.task = task
                complete = False
                revision = getattr(self.op_data, "room_observations", {}).get(room, 0)
                try:
                    self.enter_room(room)
                    rows = self.get_agent_from_room(room, strict_observation=True)
                    length = RIGHT_SIDE_ROOM_CAPACITY.get(
                        room, len(self.op_data.plan.get(room, ()))
                    )
                    if room == "recycle":
                        length = getattr(self.op_data, "recycle_capacity", length)
                    names = [row["agent"] for row in rows if row["agent"]]
                    complete = (
                        bool(rows)
                        and len(rows) == length
                        and all(row.get("observed", True) for row in rows)
                        and len(names) == len(set(names))
                        and getattr(self.op_data, "room_observations", {}).get(room, 0)
                        > revision
                    )
                    if complete and room == "train" and training_slot is not None:
                        index, target = training_slot
                        occupant = rows[index]["agent"]
                        complete = self._training_slot_matches(
                            index, target, occupant
                        ) or self._submitted_training_occupant_changed(
                            failure, index, occupant
                        )
                except (MowerExit, DeviceRecoveryError, SharedADBError):
                    raise
                except Exception as exc:
                    logger.warning("确认结果补充实读未完成，保留原任务：%s", exc)
                finally:
                    if not complete:
                        # 补读不完整或仍为原驻员时，本次读数不解除失败。
                        failure["snapshot"] = self._task_failure_snapshot(
                            task,
                            failure["rooms"],
                            arrangement_room=failure.get("arrangement_room"),
                        )
                    self.task = current_task
                self.back_to_infrastructure()
                if complete:
                    self._resume_failed_tasks()
                return True
        return False

    def _refresh_backup_dorm_migration(self, task):
        """按实际住客重算仍试图迁走合法固定宿舍替班的旧副表安排。"""
        if (
            task.type != TaskTypes.RE_ORDER
            or task.meta_data != "副表内存收敛"
            or not task.plan
            or not all(room.startswith("dormitory_") for room in task.plan)
            or task.retains_execution
            or task.adjusted
            or task.strict_mood_limit
            or task.mood_limit is not None
            or any(
                getattr(task, flag, False)
                for flag in (
                    "mood_physical_started",
                    "derived_correction_started",
                    "group_shift_expected",
                    "backup_shift_active",
                    "backup_explicit_slots",
                    "product_shift_locked",
                    "product_switched_before_arrangement",
                    "backup_retention_started",
                    "backup_retention_admissions",
                    "backup_retention_releases",
                    "backup_retention_empty_slots",
                    "dorm_recovery_restore",
                    "ordinary_coordination",
                    "exhaust_support",
                    "emergency_staffing",
                    "arrangement_retry_room",
                    "initial_fia",
                    "departure_recovery_names",
                )
            )
            or hasattr(task, "backup_shift_intent")
            or hasattr(task, "backup_shift_conditions")
        ):
            return False
        stale = any(
            (current := self.op_data.get_current_operator(*bed.position)) is not None
            and self.op_data.is_recovery_dorm(bed, current.name)
            and task.plan.get(bed.position[0], [])[
                bed.position[1] : bed.position[1] + 1
            ]
            == [self.op_data.plan[bed.position[0]][bed.position[1]].agent]
            for bed in self.op_data.group_dorm
        )
        if not stale:
            return False
        simulation = copy.copy(self)
        simulation.op_data = self.op_data.project_arrangements([{}])
        simulation.tasks, simulation.waiting_group_shifts = copy.deepcopy(
            (
                [pending for pending in self.tasks if pending is not task],
                [
                    pending
                    for pending in getattr(self, "waiting_group_shifts", ())
                    if pending is not task
                ],
            )
        )
        data = simulation.op_data
        names, slots, _, _ = simulation._dorm_recovery_reservations(simulation.tasks)
        sources = [
            copy.deepcopy(bed)
            for bed in [*data.all_dorms(), *getattr(data, "displaced_dorms", ())]
            if bed.name in data.operators
            and (op := data.operators[bed.name]).is_resting()
            and (op.current_room, op.current_index) == bed.position
        ]
        tracked = {bed.name for bed in sources}
        proposed_names = {
            name
            for row in task.plan.values()
            for name in row
            if name not in ("", "Current", "Free")
        }
        for name in proposed_names - tracked:
            op = data.operators.get(name)
            if (
                op is not None
                and op.is_resting()
                and not op.room.startswith("dorm")
                and not data.is_dorm_replacement(name)
            ):
                sources.append(Dormitory((op.current_room, op.current_index), name))
        task.plan = rebalance_plan_swap_dorms(
            data, sources, reserved_names=names, reserved_slots=slots
        )
        for field in ("group_shift_transitions", "dorm_fill_plan"):
            task.__dict__.pop(field, None)
        logger.debug("固定宿舍替班仍有效，重算原副表宿舍迁移：%s", task.plan)
        return True

    def _refresh_derived_correction(self, task):
        """重算未开始的普通派生纠错及来源明确、岗位职责已失效的宿舍迁移。"""
        if task.type == TaskTypes.RE_ORDER:
            return self._refresh_backup_dorm_migration(task)
        if (
            task.type != TaskTypes.SELF_CORRECTION
            or not getattr(task, "derived_correction", False)
            or task.meta_data
            or any(
                getattr(task, name, False)
                for name in (
                    "derived_correction_started",
                    "group_shift_expected",
                    "backup_shift_active",
                    "backup_explicit_slots",
                    "backup_refresh_rules",
                    "product_shift_locked",
                    "product_switched_before_arrangement",
                    "exhaust_support",
                    "ordinary_coordination",
                    "preferred_replacement_restore",
                    "dorm_recovery_restore",
                    "emergency_staffing",
                    "arrangement_retry_room",
                    "strict_mood_limit",
                )
            )
            or hasattr(task, "backup_shift_intent")
            or hasattr(task, "backup_shift_conditions")
        ):
            return False
        simulation = copy.copy(self)
        simulation.op_data = self.op_data.project_arrangements([])
        simulation.tasks = [pending for pending in self.tasks if pending is not task]
        simulation.task = task
        options = dict(
            skip_dorm=getattr(task, "correction_skip_dorm", False),
            read_rooms=False,
            return_plan=True,
        )
        releasable = []
        if getattr(task, "initial_staffing", False) and getattr(
            self, "waiting_group_shifts", ()
        ):
            transitions = self.op_data.arrangement_group_transitions(task.plan)
            simulation.waiting_group_shifts, releasable = (
                self._initial_staffing_backup_waits(transitions)
            )
        plan = simulation.agent_get_mood(**options)
        if releasable:
            # 重算后仍需包含回班目标，完整换班预演会核对最终回班结果。
            proposed = self.op_data.arrangement_group_transitions(plan or {})
            if any(
                proposed.get(group) is not False
                for pending in releasable
                for group in pending.group_shift_waiting
            ):
                simulation.op_data = self.op_data.project_arrangements([])
                simulation.waiting_group_shifts = self.waiting_group_shifts
                plan = simulation.agent_get_mood(**options)
        task.plan = plan or {}
        for name in ("group_shift_transitions", "dorm_fill_plan"):
            task.__dict__.pop(name, None)
        logger.debug("相关观测已更新，重新计算原纠错任务：%s", task.plan)
        return True

    def _prepare_manual_maintenance(self, info):
        """先执行完提前跑单、原班恢复及换人，再暂停或停服。"""
        windows = [
            task
            for task in self.tasks
            if task.type in MAINTENANCE_TASK_TYPES
            and task.maintenance_info.announcement_id == info.announcement_id
        ]
        if not windows:
            return True
        if not any(
            getattr(task, "maintenance_preparation_pending", False) for task in windows
        ):
            self._schedule_tasks()
        pending = any(
            getattr(task, "maintenance_start", None) == info.start
            or task.type == TaskTypes.SWAP_SUPPORT
            and getattr(task, "advance_support_swap", False)
            and task.time <= info.start
            for task in self.tasks
        )
        has_backup = info.update_type == "major" and any(
            backup.uses_major_maintenance_condition
            for backup in getattr(self.op_data, "backup_plans", ())
        )
        if has_backup:
            for task in windows:
                task.maintenance_preparation_pending = True
            self.backup_plan_solver()
            selection = self._evaluate_backup_selection()
            pending = pending or (
                selection.conditions != self.op_data.plan_condition
                or selection.group_id != self.op_data.backup_group
                or getattr(self, "maintenance_entry_pending", False)
                or any(
                    getattr(task, "backup_shift_active", False)
                    or task.meta_data == "副表内存收敛"
                    or getattr(task, "group_shift_expected", {})
                    or getattr(task, "maintenance_replacement_run", False)
                    or getattr(task, "maintenance_advance_before_backup", False)
                    for task in self.tasks
                )
            )
        for task in windows:
            task.maintenance_preparation_pending = bool(pending)
        return not pending

    def _defer_mastery_start_for_backup(self):
        """待开始的专精保留原任务，等待副表实际换人完成。"""
        task = self.task
        if (
            not config.conf.mastery_enabled
            or task is None
            or task.type != TaskTypes.SKILL_UPGRADE
            or getattr(task, "plan_key", None) is None
        ):
            return
        predecessors = tuple(
            pending
            for pending in [*self.tasks, *getattr(self, "waiting_group_shifts", ())]
            if pending.meta_data == "副表内存收敛" and pending.plan
        )
        if not predecessors:
            return
        from arknights_mower.utils.mastery_db import get_plan_by_id

        try:
            plan = get_plan_by_id(int(task.plan_key))
        except (TypeError, ValueError):
            return
        if plan is None or plan["status"] != "idle":
            return
        task.mastery_backup_predecessors = tuple(
            {
                id(previous): previous
                for previous in (
                    *getattr(task, "mastery_backup_predecessors", ()),
                    *predecessors,
                )
            }.values()
        )
        self._schedule_tasks()
        self.task = self.find_next_task()
        if self.task is not None and self.task.time > datetime.now():
            self.task = None

    def _check_run_order_dispatch(self):
        if getattr(self.task, "type", None) == TaskTypes.RUN_ORDER:
            # 当前任务已对更新线程可见。若更新先取得退出权，保留队列并停止派发。
            with config.run_order_dispatch_lock:
                if config.stop_mower.is_set():
                    raise MowerExit

    def _sync_task_queue(self) -> None:
        from arknights_mower.utils.backup_group_tasks import (
            filter_held_returns,
            sync_group_tasks,
        )

        sync_group_tasks(self)
        filter_held_returns(self.op_data, self.tasks)
        self._refresh_observed_recovery_tasks()
        sync_replacement_checks(self)
        self._resume_failed_tasks()

    def run(self) -> None:
        """
        :param clue_collect: bool, 是否收取线索
        """

        if config.stop_mower.is_set():
            raise MowerExit
        from arknights_mower.solvers.mastery_reader import (
            discard_completed_mastery_tasks,
        )

        discard_completed_mastery_tasks(self)
        self._register_network_wait_observer()
        if config.maintenance_recheck.is_set():
            return
        self._discard_legacy_mood_control_tasks()
        if any(
            task.type in MAINTENANCE_TASK_TYPES
            and task.maintenance_info.active_at(datetime.now())
            and not getattr(task, "maintenance_preparation_pending", False)
            for task in self.tasks
        ):
            config.maintenance_recheck.set()
            return
        self.error = False
        self._sync_task_queue()
        self._card_moods_scanned_this_run = False
        self._workshop_card_moods_scanned_this_run = False
        self.handle_error(True)
        self._emergency_filter_tasks()
        self._schedule_maintenance_backup_check()

        while True:
            if config.stop_mower.is_set():
                raise MowerExit
            discard_completed_mastery_tasks(self)
            if config.maintenance_recheck.is_set():
                return
            self._sync_run_order_tasks()
            if any(getattr(task, "execution_failure", None) for task in self.tasks):
                self._queue_missing_run_order_reads()
            self._resume_waiting_group_shifts()
            self._fill_empty_dorms()
            reconcile_run_order_network(self.tasks, config.conf)
            self._schedule_tasks()
            self.task = self.find_next_task()
            if self.task is None:
                break
            reschedule_time = (self.task.time - datetime.now()).total_seconds()
            if reschedule_time > 300:
                self.task = None
                break
            if reschedule_time <= 0:
                self._check_run_order_dispatch()
                break
            logger.info(f"出现任务调度情况休息{reschedule_time}秒等待下一个任务开始")
            # 休眠可能被新增任务唤醒；返回后重新排序、选择并检查到期时间。
            self._idle_sleep(reschedule_time)
        if self.task is not None and self.task.type in MAINTENANCE_TASK_TYPES:
            config.maintenance_recheck.set()
            return
        if config.maintenance_recheck.is_set():
            return
        if self.party_time is not None and self.party_time < datetime.now():
            self.party_time = None
        if self.free_clue is not None and self.free_clue != get_server_weekday():
            self.free_clue = None
        if self.credit_fight is not None and self.credit_fight != get_server_weekday():
            self.credit_fight = None
        self.todo_task = False
        self.collect_notification = False
        self.planned = False
        if self.op_data is None or self.op_data.operators is None:
            self.initialize_operators()
        if not self._product_switching_enabled():
            self._discard_product_switches()
        self.op_data.correct_dorm(group_transitions=self._pending_group_transitions())
        if not getattr(self, "defer_backup_plan_until_mood_read", False):
            self.backup_plan_solver()
            # 首次启动先随心情读取刷新实际产物；恢复缓存后也以实际状态为准。
            if not self._emergency_frozen():
                self.queue_product_switches()
        self._defer_mastery_start_for_backup()
        logMsg = "||".join([str(t) for t in self.tasks])
        logger.debug("当前任务: " + logMsg)
        save_log(logMsg, "{}" if not self.task else str(self.task), level="INFO")
        if config.maintenance_recheck.is_set():
            return
        dispatched_task = self.task
        self.refresh_connecting = False
        try:
            with run_order_network_scope(self):
                return super().run()
        finally:
            if (
                dispatched_task is not None
                and not getattr(dispatched_task, "run_order_restore_pending", False)
                and not any(task is dispatched_task for task in self.tasks)
            ):
                finish_run_order_network(dispatched_task, getattr(self, "recog", None))

    def _fill_empty_dorms(self, *, primary_planned=False):
        """统一空床入口：日常规划和调度前均检查，不等待五分钟空档或跑单延期事件。"""
        op_data = getattr(self, "op_data", None)
        if (
            self._emergency_frozen()
            or op_data is None
            or self._initial_mood_read_pending()
            or getattr(self, "_initial_staffing_pending", False)
        ):
            return False
        due_fills = [
            task
            for task in task_view(self.tasks, TaskScope.REPLAN)
            if task.type == TaskTypes.FILL_DORM
            and task.time <= datetime.now()
            and not getattr(task, "arrangement_retry_room", None)
            and not getattr(task, "dorm_recovery_restore", [])
            and not getattr(task, "product_shift_locked", False)
            and not getattr(task, "backup_shift_active", False)
            and not getattr(task, "strict_mood_limit", False)
            and set(task.plan) == set(getattr(task, "dorm_fill_plan", task.plan))
        ]
        due_fill_ids = {id(task) for task in due_fills}
        if not due_fills and not vacant_dorm_slots(op_data):
            return False
        if not primary_planned:
            if any(
                task.type
                in (
                    TaskTypes.SHIFT_OFF,
                    TaskTypes.EXHAUST_OFF,
                )
                or task.type == TaskTypes.FILL_DORM
                and id(task) not in due_fill_ids
                or task.time <= datetime.now()
                and task.type
                in (
                    TaskTypes.SHIFT_ON,
                    TaskTypes.FIAMMETTA,
                    TaskTypes.SELF_CORRECTION,
                    TaskTypes.RE_ORDER,
                )
                or task.type == TaskTypes.NOT_SPECIFIC
                and any(room.startswith("dorm") for room in task.plan)
                for task in task_view(self.tasks, TaskScope.DISPATCH, self.op_data)
            ):
                return False
            # 延期补位到期后先释放其预约，给新出现的主班轮休需求让床。
            self.tasks[:] = [
                task for task in self.tasks if id(task) not in due_fill_ids
            ]
            _, reserved_slots, _, _ = self._dorm_recovery_reservations(self.tasks)
            if not due_fills and not vacant_dorm_slots(op_data, reserved_slots):
                return False
            superseded = False
            try:
                if not self._plan_primary_recovery():
                    return False
                if any(
                    task.time <= datetime.now()
                    and (
                        task.type in (TaskTypes.SHIFT_ON, TaskTypes.SHIFT_OFF)
                        or any(room.startswith("dorm") for room in task.plan)
                    )
                    for task in task_view(self.tasks, TaskScope.DISPATCH, self.op_data)
                ):
                    superseded = True
                    return False
            finally:
                if not superseded:
                    self.tasks.extend(
                        task
                        for task in due_fills
                        if not any(queued is task for queued in self.tasks)
                    )
            if due_fills:
                return False
        had_tasks = len(self.tasks)
        _, _, reserved_names, reserved_slots = self._dorm_recovery_reservations(
            self.tasks
        )
        try_add_release_dorm(
            {},
            None,
            op_data,
            self.tasks,
            empty_only=True,
            reserved_names=reserved_names,
            reserved_slots=reserved_slots,
        )
        return len(self.tasks) > had_tasks

    def scene(self) -> int:
        scene = super().scene()
        if (
            scene == Scene.INDEX
            and getattr(getattr(self, "task", None), "type", None)
            == TaskTypes.RUN_ORDER
        ):
            # 本次跑单从登录页进入基建时已经过首页。
            self.refresh_connecting = True
        if reminder := getattr(self, "_monthly_card_reminder", None):
            reminder.observe(scene, self.recog)
        return scene

    def _can_continue_staffing(self):
        """总览仅接续已初始化的换班及无需操作地图的调度收尾。"""
        if (
            self._initial_mood_read_pending()
            or getattr(self, "_startup_run_order_check_pending", False)
            or getattr(self, "_initial_staffing_pending", False)
            or getattr(self, "_emergency_startup_pending", False)
            or "train" in getattr(self, "_initial_mood_refresh_rooms", ())
            or any(
                getattr(t, "execution_failure", None)
                or getattr(t, "arrangement_failures", None)
                for t in self.tasks
            )
        ):
            return False
        if self.task is None:
            return not self.planned or (self.todo_task and self.collect_notification)
        if self.task.type == TaskTypes.NOT_SPECIFIC and not (
            self.task.meta_data or self.task.plan
        ):
            # 宿舍排序后的规划唤醒没有换班名单，也不操作地图。
            return True
        return bool(
            self.task.plan
            and self.task.type in ORDINARY_ARRANGEMENT_TYPES | {TaskTypes.FIAMMETTA}
            and not getattr(self.task, "run_order_restore_pending", False)
        )

    def transition(self) -> None:
        if "_order_return_unresolved" in self.__dict__:
            self._return_after_order_countdown()
            return
        if getattr(self, "_recycling_pending", None):
            if (
                self._recycling_pending.get("recorded")
                or self.scene() == Scene.MATERIEL
            ):
                self._finish_recycling_collection()
                return
            self._recycling_pending = None
        scene = self.scene()
        if (
            scene == Scene.INFRA_MAIN
            or scene == Scene.INFRA_ARRANGE
            and overview_tab(self.recog.img)
        ) and self._can_continue_staffing():
            resume = scene == Scene.INFRA_ARRANGE
            with staffing_session(self, dispatch=True, resume=resume):
                return self.infra_main(from_overview=resume)
        if scene == Scene.INFRA_MAIN:
            return self.infra_main()
        elif scene == Scene.INFRA_TODOLIST:
            return self.todo_list()
        elif scene == Scene.RIIC_OPERATOR_SELECT:
            self.tap_element("confirm_blue")
        elif scene in self.waiting_scene:
            self.waiting_solver()
        else:
            if scene in CLUE_RECEIPT_SCENES:
                pending = [
                    task
                    for task in self.tasks
                    if getattr(task, "clue_receipt_pending", False)
                    and getattr(task, "execution_failure", None)
                ]
                if pending:
                    observation = self._clue_receipt_observation()
                    for task in pending:
                        self._resume_clue_receipt(task, observation)
            self.scene_graph_navigation(Scene.INFRA_MAIN)
            self.last_room = ""
            logger.debug("重设上次房间为空")

    def _exhaust_coordination_members(self, request_names):
        """展开原请求的绑组，供用尽下班和救急识别同一前置交接。"""
        members = []
        for name in request_names:
            op = self.op_data.operators.get(name)
            members.extend(
                self.op_data.shift_group_members(op.group)
                if op and op.group
                else [name]
            )
        return list(dict.fromkeys(members))

    @staticmethod
    def _exhaust_support_matches(task, members):
        return getattr(task, "exhaust_support", False) and not members.isdisjoint(
            getattr(task, "coordination_request_names", ())
        )

    def _skip_during_handoff_wait(self):
        # 普通排班仍按下一项可派发任务的时间检查收取通知。救急期间由救急流程收取。
        if self._emergency_active():
            self.skip()
        else:
            self.skip(["planned", "todo_task"])

    def overtake_room(self):
        request_names = list(
            getattr(self.task, "coordination_request_names", ())
            or self.task.meta_data.split(",")
        )
        if not request_names:
            return
        candidates = self._exhaust_coordination_members(request_names)
        if getattr(
            self.task, "ordinary_coordination", False
        ) and not self._ordinary_coordination_needed(request_names):
            return
        logger.debug(f"更新下班小组信息为{candidates}")
        resting_members = [
            self.op_data.operators[name]
            for name in candidates
            if not self.op_data.operators[name].room.startswith("dorm")
            and not self.op_data.operators[name].workaholic
            and (
                not self.op_data.operators[name].multi_group
                or self.op_data.operators[name].shift_group
                in self.op_data.shift_request_groups(request_names)
                or name in request_names
                and self.op_data.operators[name].independent_rest
            )
        ]
        if resting_members and all(op.is_resting() for op in resting_members):
            logger.info(f"{self.task.meta_data} 已完成用尽下班，继续正常规划")
            return
        if self._has_pending_exhausted_shift(candidates, request_names=request_names):
            logger.debug("用尽下班已有完整待执行恢复安排：%s", candidates)
            return
        members = set(candidates)
        support = next(
            (
                pending
                for pending in self.tasks
                if pending is not self.task
                and self._exhaust_support_matches(pending, members)
            ),
            None,
        )
        if support is not None:
            if not any(queued is self.task for queued in self.tasks):
                self.tasks.append(self.task)
            self.task.coordination_request_names = list(request_names)
            self._retain_failed_task(
                self.task, "等待已排定的替班交接", list(support.plan), dependency=True
            )
            self._skip_during_handoff_wait()
            return
        # 在candidate 中，计算出需要的high free 和 Low free 数量
        # 只计算无法直接接管的主力床位。低优、替班和临时休息干员会让床，
        # 不能在这里阻止整个大组尝试下班。
        current_resting = self.op_data.active_high_resting_count()
        plan = {}
        self.get_resting_plan(
            candidates, [], plan, current_resting, request_names=request_names
        )
        if len(plan.items()) > 0:
            re_order_dorm_plan = self._reorder_dorm_recovery(plan)
            if re_order_dorm_plan:
                logger.debug(f"合并宿舍任务{re_order_dorm_plan}")
                _merge_dorm_arrangement(plan, re_order_dorm_plan)
            task = SchedulerTask(
                datetime.now(), task_plan=plan, task_type=TaskTypes.SHIFT_OFF
            )
            if getattr(self.task, "ordinary_coordination", False):
                task.ordinary_coordination = True
            if getattr(task, "ordinary_coordination", False) or getattr(
                self.task, "urgent_recovery_request_names", ()
            ):
                task.coordination_request_names = list(request_names)
            from arknights_mower.utils.urgent_recovery import PENDING_FIELDS

            for field in PENDING_FIELDS:
                if hasattr(self.task, field):
                    setattr(task, field, copy.deepcopy(getattr(self.task, field)))
            if hasattr(self.task, "backup_group_request"):
                task.backup_group_request = self.task.backup_group_request
            self.tasks.append(task)
        else:
            support = self._plan_exhaust_support(
                candidates,
                urgent=not getattr(self.task, "ordinary_coordination", False),
                request_names=request_names,
            )
            if support:
                self._log_arrangement("用尽下班优先协调替班和床位", plan=support)
                support_task = SchedulerTask(
                    task_plan=support, task_type=TaskTypes.SELF_CORRECTION
                )
                support_task.exhaust_support = True
                if hasattr(self.task, "backup_group_request"):
                    support_task.backup_group_request = self.task.backup_group_request
                support_task.ordinary_coordination = getattr(
                    self.task, "ordinary_coordination", False
                )
                self.tasks.append(support_task)
                support_task.coordination_request_names = list(request_names)
                if not support_task.ordinary_coordination:
                    from arknights_mower.utils.urgent_recovery import (
                        prepare_urgent_support,
                    )

                    prepare_urgent_support(self.op_data, support_task, request_names)
                    if hasattr(support_task, "urgent_recovery_request_names"):
                        self.task.urgent_recovery_request_names = list(
                            support_task.urgent_recovery_request_names
                        )
                # 前置安排完成后才释放原请求，不重建其任务时刻。
                if not any(queued is self.task for queued in self.tasks):
                    self.tasks.append(self.task)
                self.task.coordination_request_names = list(request_names)
                self._retain_failed_task(
                    self.task, "等待替班交接完成", list(support), dependency=True
                )
            else:
                msg = f"无法完成 {self.task.meta_data} 的排班：没有同时满足替班和床位的方案"
                logger.warning(msg)
                self.task.coordination_request_names = list(request_names)
                if not any(queued is self.task for queued in self.tasks):
                    self.tasks.append(self.task)
                self._retain_failed_task(self.task, msg, [])
            self._skip_during_handoff_wait()

    def _coordination_admission_plan(self, data, candidates, *, request_names=None):
        request_names = list(candidates if request_names is None else request_names)
        candidates = list(
            dict.fromkeys(
                [
                    *candidates,
                    *(
                        name
                        for group in data.shift_request_groups(request_names)
                        for name in data.shift_group_members(group)
                    ),
                ]
            )
        )
        simulation = copy.copy(self)
        simulation.op_data = data.project_arrangements([])
        simulation._coordination_projection = True
        simulation.tasks = [
            copy.deepcopy(task)
            for task in self.tasks
            if task is not getattr(self, "task", None)
        ]
        result = {}
        simulation.get_resting_plan(
            list(candidates),
            [],
            result,
            data.active_high_resting_count(),
            request_names=request_names,
        )
        if not result:
            return None
        reorder = simulation._reorder_dorm_recovery(result)
        if reorder:
            _merge_dorm_arrangement(result, reorder)
        return result

    def _coordination_admission(self, data, candidates, *, request_names=None):
        result = self._coordination_admission_plan(
            data, candidates, request_names=request_names
        )
        return data.project_arrangements([result]) if result else None

    def _queue_ordinary_coordination_admission(self, task):
        """召回已确认后接续具名下班安排，由实际入宿登记恢复保护。"""
        saved = getattr(task, "coordination_admission_plan", None)
        if not saved or not getattr(task, "ordinary_coordination", False):
            return
        names = list(getattr(task, "urgent_recovery_request_names", ()))
        request_names = list(getattr(task, "coordination_request_names", ()) or names)
        if not names or not getattr(task, "urgent_recovery_support_names", ()):
            task.__dict__.pop("coordination_admission_plan", None)
            return
        if any(
            pending.type == TaskTypes.SHIFT_OFF
            and set(getattr(pending, "urgent_recovery_request_names", ())) == set(names)
            for pending in self.tasks
        ):
            task.__dict__.pop("coordination_admission_plan", None)
            return
        plan = (
            self._coordination_admission_plan(
                self.op_data, names, request_names=request_names
            )
            or saved
        )
        departure = SchedulerTask(
            time=task.time, task_plan=plan, task_type=TaskTypes.SHIFT_OFF
        )
        departure.ordinary_coordination = True
        departure.coordination_request_names = request_names
        from arknights_mower.utils.urgent_recovery import PENDING_FIELDS

        for field in PENDING_FIELDS:
            if hasattr(task, field):
                setattr(departure, field, copy.deepcopy(getattr(task, field)))
        self.tasks.append(departure)
        task.__dict__.pop("coordination_admission_plan", None)

    def _coordination_support_valid(
        self, plan, candidates, *, request_names=None, now=None
    ):
        from arknights_mower.utils.replacement_coordination import (
            coordination_reservations,
            recall_can_sustain,
        )

        data = self.op_data
        if now is not None:
            # 当前实际阵容先推进到提交时点，之后才投影前置交接和受援入宿。
            data = data.project_arrangements([], now=now)
        request_names = list(candidates if request_names is None else request_names)
        conditions = getattr(self.task, "backup_shift_conditions", None)
        if conditions is not None and list(conditions) != data.plan_condition:
            data = data.project_arrangements([])
            if data.swap_plan(conditions, refresh=True):
                return False
        reserved, slots = coordination_reservations(
            data, self.tasks, getattr(self, "task", None)
        )
        if any(
            name != "Current" and ((room, index) in slots or name in reserved)
            for room, row in plan.items()
            for index, name in enumerate(row)
        ):
            return False
        from arknights_mower.utils.backup_group_tasks import (
            forced_group_cover_reservations,
        )

        forced_names, forced_slots = forced_group_cover_reservations(data)
        if any(
            name != "Current"
            and ((room, index) in forced_slots or name in forced_names)
            and (
                (actual := data.get_current_operator(room, index)) is None
                or actual.name != name
            )
            for room, row in plan.items()
            for index, name in enumerate(row)
        ):
            return False
        supported = data.project_arrangements([plan])
        admitted = self._coordination_admission(
            supported, candidates, request_names=request_names
        )
        if admitted is None:
            return False
        if any(
            (
                admitted.operators[name].current_room,
                admitted.operators[name].current_index,
            )
            != (data.operators[name].current_room, data.operators[name].current_index)
            for name in forced_names
        ):
            return False
        recalled = {
            op.name
            for op in data.operators.values()
            if op.is_high()
            and not op.room.startswith("dorm")
            and admitted.operators[op.name].is_working()
            and (
                op.is_resting()
                or op.is_working()
                and (op.current_room, op.current_index) != (op.room, op.index)
                and (
                    admitted.operators[op.name].current_room,
                    admitted.operators[op.name].current_index,
                )
                == (op.room, op.index)
            )
        }
        if recalled:
            urgent = getattr(self.task, "exhaust_support", False) and not getattr(
                self.task, "ordinary_coordination", False
            )
            if not recall_can_sustain(
                data,
                admitted,
                recalled,
                candidates,
                urgent=urgent,
                now=getattr(data, "_projection_now", None) or datetime.now(),
                request_names=request_names,
                reserved_names=reserved,
                reserved_slots=slots,
            ):
                return False
        if now is not None and getattr(self.task, "exhaust_support", False):
            # 沿用首次提交前的入宿预演。后续明确要换走的住客无需临时清房锁单回。
            self.task.temporary_recovery_targets = {
                (room, index, op.name)
                for room, row in plan.items()
                if room.startswith("dorm")
                for index in range(len(row))
                if (op := supported.get_current_operator(room, index)) is not None
                and (after := admitted.get_current_operator(room, index)) is not None
                and after.name != op.name
            }
        return True

    def _plan_exhaust_support(self, candidates, *, urgent=False, request_names=None):
        from arknights_mower.utils.exhaust_replacement import plan_exhaust_support
        from arknights_mower.utils.replacement_coordination import (
            coordination_reservations,
        )
        from arknights_mower.utils.urgent_recovery import urgent_support_blocked

        excluded = self._protected_facility_names()
        request_names = list(candidates if request_names is None else request_names)
        request_names = [name for name in request_names if name not in excluded]
        candidates = list(
            dict.fromkeys(
                [
                    *(name for name in candidates if name not in excluded),
                    *(
                        name
                        for group in self.op_data.shift_request_groups(request_names)
                        for name in self.op_data.shift_group_members(group)
                        if name not in excluded
                    ),
                ]
            )
        )
        recall_blocked = urgent_support_blocked(
            self.op_data, candidates, self.tasks, getattr(self, "task", None)
        )

        # 召回筛选和最终分床检查共用刚验证的预演。改变安排会生成新的预演对象。
        @lru_cache(maxsize=1)
        def can_rest(data):
            admitted = self._coordination_admission(
                data, candidates, request_names=request_names
            )
            if admitted is None:
                return None
            from arknights_mower.utils.replacement_coordination import (
                recall_can_sustain,
            )

            recalled = {
                op.name
                for op in self.op_data.operators.values()
                if op.is_high()
                and not op.room.startswith("dorm")
                and admitted.operators[op.name].is_working()
                and (
                    op.is_resting()
                    or op.is_working()
                    and (op.current_room, op.current_index) != (op.room, op.index)
                    and (
                        admitted.operators[op.name].current_room,
                        admitted.operators[op.name].current_index,
                    )
                    == (op.room, op.index)
                )
            }
            if not recalled:
                return True
            now = getattr(self.op_data, "_projection_now", None) or datetime.now()
            return recall_can_sustain(
                self.op_data,
                admitted,
                recalled,
                candidates,
                urgent=urgent,
                now=now,
                request_names=request_names,
                reserved_names=protected,
                reserved_slots=slots,
            )

        protected, slots = coordination_reservations(
            self.op_data, self.tasks, getattr(self, "task", None)
        )
        protected.update(self._protected_facility_names(include_configured=False))
        fia, _ = self.check_fia()
        return plan_exhaust_support(
            self.op_data,
            candidates,
            can_rest,
            _is_mastery_busy,
            protected,
            fia,
            slots,
            urgent=urgent,
            recall_blocked=recall_blocked,
            recall_viability=can_rest,
            excluded_names=excluded,
            request_names=request_names,
        )

    def _schedule_group_coordination(self, candidates):
        """普通互斥继续等待；仅完整可执行的交接进入安排队列。"""
        if getattr(self, "_coordination_projection", False):
            return
        names = list(dict.fromkeys(candidates))
        if any(
            getattr(task, "exhaust_support", False)
            and set(getattr(task, "coordination_request_names", ())) == set(names)
            for task in self.tasks
        ):
            return
        support = self._plan_exhaust_support(names, request_names=names)
        if not support:
            return
        task = SchedulerTask(task_plan=support, task_type=TaskTypes.SELF_CORRECTION)
        task.exhaust_support = True
        task.coordination_request_names = names
        task.ordinary_coordination = True
        self.tasks.append(task)

    def _discard_legacy_mood_control_tasks(self):
        """撤销旧版未开始的提前下班和预测唤醒，保留已开始的执行责任。"""
        removed = {
            id(task)
            for task in self.tasks
            if (
                getattr(task, "mood_control_event", None)
                or getattr(task, "mood_control_evidence", None)
            )
            and not task.retains_execution
            and not getattr(task, "mood_physical_started", False)
        }
        if not removed:
            return
        self.tasks[:] = [task for task in self.tasks if id(task) not in removed]
        if id(getattr(self, "task", None)) in removed:
            self.task = None
        self.planned = False

    def _discard_legacy_ordinary_requests(self):
        """旧版普通互斥占位请求回归普通规划，实际换班和用尽任务保留。"""
        previous = len(self.tasks)
        self.tasks[:] = [
            task
            for task in self.tasks
            if not (
                task.type == TaskTypes.EXHAUST_OFF
                and getattr(task, "ordinary_coordination", False)
                and not task.plan
            )
        ]
        if len(self.tasks) != previous and not any(
            task.type == TaskTypes.NOT_SPECIFIC
            and not task.plan
            and not task.meta_data
            and task.time <= datetime.now()
            for task in self.tasks
        ):
            self.tasks.append(SchedulerTask())

    def _ordinary_coordination_needed(self, names):
        from arknights_mower.utils.backup_group_tasks import forced_work_groups

        working = forced_work_groups(self.op_data)
        protected = self._protected_facility_names()
        request_groups = set(self.op_data.shift_request_groups(names))
        names = list(
            dict.fromkeys(
                [
                    *names,
                    *(
                        name
                        for group in request_groups
                        for name in self.op_data.shift_group_members(group)
                    ),
                ]
            )
        )
        for name in names:
            op = self.op_data.operators.get(name)
            if (
                op is None
                or not op.is_high()
                or op.multi_group
                and not op.independent_rest
                and not op.shift_group
                or op.group
                and not self.op_data.is_group_shift_anchor(op)
                or op.group
                and op.group not in request_groups
                or op.is_resting()
                or self.op_data.is_standby(name)
                or op.current_room in ("factory", "train")
                or op.room in ("factory", "train")
                or name in protected
                or name in self.op_data.reserved_product_replacements
                or name in self.op_data.exhaust_agent
                or op.group in self.op_data.exhaust_group
                or op.group in working
                or self._resting_tier(op) == RestingTier.EXCLUDED
            ):
                continue
            mood = dorm_candidate_mood(
                self.op_data,
                name,
                getattr(self.op_data, "_projection_now", None) or datetime.now(),
            )
            if mood is None or mood > self.op_data.resting_mood_threshold(op):
                continue
            if mood < op.upper_limit and (
                self.op_data.custom_mood_limits(name) is not None
                or op.upper_limit - mood >= 2
            ):
                return True
        return False

    def _prepare_ordinary_departure(self, task):
        """普通下班先应用真实状态触发的副表，再复核每个请求。"""
        if (
            task.type != TaskTypes.SHIFT_OFF
            or task.retains_execution
            or getattr(task, "mood_physical_started", False)
            or not getattr(task, "ordinary_coordination", False)
            or getattr(task, "backup_shift_active", False)
            or getattr(task, "group_shift_expected", {})
            or getattr(task, "product_shift_locked", False)
            or getattr(task, "backup_explicit_slots", ())
        ):
            return True
        if not getattr(task, "backup_shift_active", False):
            self.backup_plan_solver()
        if not any(queued is task for queued in self.tasks):
            return False
        requests = {}
        for name in task.coordination_request_names:
            op = self.op_data.operators.get(name)
            if op is None:
                return False
            key = ("group", op.group) if op.group else ("operator", name)
            requests[key] = self.op_data.groups[op.group] if op.group else [name]
        return bool(requests) and all(
            self._ordinary_coordination_needed(names) for names in requests.values()
        )

    def _coordination_commit_started(self, task):
        """仅提交标记或初始位置到已确认原岗的变化证明支援已经开始。"""
        if getattr(task, "mood_physical_started", False) or getattr(
            task, "urgent_recovery_started", False
        ):
            return True
        initial = getattr(task, "urgent_recovery_initial_positions", {})
        return any(
            name in initial
            and (op := self.op_data.operators.get(name)) is not None
            and initial[name] != (op.current_room, op.current_index)
            and (op.current_room, op.current_index) == (op.room, op.index)
            for name in getattr(task, "urgent_recovery_support_names", ())
        )

    def _validate_coordination_commit(self):
        """首次提交前复核完整支援；已确认的部分交接继续按原剩余安排恢复。"""
        task = self.task
        coordination = task is not None and getattr(task, "exhaust_support", False)
        if coordination and self._coordination_commit_started(task):
            return
        if coordination:
            names = getattr(task, "coordination_request_names", ())
            if not names or not self._coordination_support_valid(
                task.plan, names, now=datetime.now()
            ):
                task.coordination_commit_pending = True
                raise ProductSwitchDeferred(
                    "首次提交前替班交接条件已经变化", rooms=tuple(task.plan)
                )
        validator = self
        if coordination and task.retains_execution:
            # 失败保留不证明已经提交；只读副本重查原有进房心情门槛。
            validator = copy.copy(self)
            validator.task = copy.copy(task)
            validator.task.execution_retained = False
            validator.task.__dict__.pop("execution_failure", None)
        try:
            validator._validate_calculated_arrangement()
        except MoodArrangementChanged as error:
            if not coordination:
                raise
            task.coordination_commit_pending = True
            raise ProductSwitchDeferred(str(error), rooms=tuple(task.plan)) from error

    def _validate_calculated_arrangement(self):
        """首次提交前用正常进房读数复核本次计算心情派生的条件。"""
        task = self.task
        if (
            not getattr(self.op_data, "mood_calculation_enabled", False)
            or task is None
            or task.retains_execution
            or getattr(task, "mood_physical_started", False)
            or getattr(task, "backup_shift_active", False)
            or getattr(task, "backup_explicit_slots", ())
            or getattr(task, "product_shift_locked", False)
            or getattr(task, "dorm_recovery_restore", ())
            or getattr(task, "run_order_restore_pending", False)
        ):
            return
        from arknights_mower.utils.backup_group_tasks import forced_work_return
        from arknights_mower.utils.calculated_mood import sync_model
        from arknights_mower.utils.group_recovery import group_recovery_deadline
        from arknights_mower.utils.recovery_execution import (
            arrangement_recovery_required_members,
        )

        now = datetime.now()
        sync_model(self.op_data, now)
        if task.type == TaskTypes.RELEASE_DORM:
            for name in task.release_dorm_targets():
                op = self.op_data.operators.get(name)
                target = getattr(task, "mood_limit", None)
                if target is None and op is not None:
                    target = op.upper_limit
                mood = self.op_data.calculated_mood(name, now)
                if mood is None or target is None or mood < target:
                    raise MoodArrangementChanged("进房心情未达到离宿目标")
            return
        if task.type not in (
            TaskTypes.SHIFT_ON,
            TaskTypes.SHIFT_OFF,
            TaskTypes.EXHAUST_OFF,
            TaskTypes.SELF_CORRECTION,
        ):
            return
        if task.type == TaskTypes.SHIFT_OFF and getattr(
            task, "ordinary_coordination", False
        ):
            groups = []
            for name in task.coordination_request_names:
                op = self.op_data.operators.get(name)
                if op is not None:
                    groups.append(self.op_data.groups[op.group] if op.group else [name])
            if not groups or not all(
                self._ordinary_coordination_needed(names) for names in groups
            ):
                raise MoodArrangementChanged("心情观测已改变普通下班条件")
        group_deadline = cache(partial(group_recovery_deadline, self.op_data, now=now))
        for room, names in task.plan.items():
            if room.startswith("dorm"):
                continue
            for index, name in enumerate(names):
                op = self.op_data.operators.get(name)
                if op is None or (op.current_room, op.current_index) == (room, index):
                    continue
                if (op.room, op.index) == (room, index) and forced_work_return(
                    self.op_data, name
                ):
                    continue
                required = arrangement_recovery_required_members(
                    self.op_data,
                    name,
                    now=now,
                    require_mood_limit=getattr(task, "mood_limit_return_name", None)
                    != name,
                    bypass_automatic_wait=task.type == TaskTypes.EXHAUST_OFF
                    or getattr(task, "exhaust_support", False),
                    group_deadline=group_deadline,
                )
                if any(
                    (mood := self.op_data.calculated_mood(member, now)) is None
                    or mood < self.op_data.operators[member].upper_limit
                    for member in required
                ):
                    raise MoodArrangementChanged("进房心情未达到本轮回班要求")
                slots = self.op_data.plan.get(room, [])
                primary = (
                    self.op_data.operators.get(slots[index].agent)
                    if index < len(slots)
                    else None
                )
                if self.op_data.replacement_exhausted(name, now, operator=primary):
                    raise MoodArrangementChanged("选人期间替班心情跨过下限")

    def _filter_ordinary_exhaust_departures(self, task, intent, effective):
        """用尽副表取消普通组下班时，保留其他组及明确副表安排。"""
        if (
            not getattr(task, "ordinary_coordination", False)
            or getattr(task, "backup_shift_active", False)
            or getattr(task, "group_shift_expected", {})
            or getattr(task, "product_shift_locked", False)
        ):
            return False
        blocked, kept = set(), set()
        blocked_requests, blocked_groups = set(), set()
        explicit = set(getattr(task, "backup_explicit_slots", ()))
        explicit_names = set()
        for room, index in explicit:
            slots = self.op_data.plan.get(room, [])
            if index < len(slots):
                explicit_names.add(slots[index].agent)
            row = intent.get(room, [])
            if index < len(row):
                explicit_names.add(row[index])
        for name in task.coordination_request_names:
            op = effective.operators.get(name)
            if op is None:
                continue
            members = (
                set(effective.shift_group_members(op.group)) if op.group else {name}
            )
            if members & explicit_names:
                kept.update(members)
            elif name in effective.exhaust_agent or op.group in effective.exhaust_group:
                blocked.update(members)
                blocked_requests.add(name)
                if op.group:
                    blocked_groups.add(op.group)
            else:
                kept.update(members)
        if not blocked_requests:
            return False
        remaining_transitions = self.op_data.arrangement_group_transitions(intent)
        remaining_transitions.update({group: False for group in blocked_groups})
        kept.update(
            name
            for name in blocked
            if self.op_data.operators[name].multi_group
            and self.op_data.resting_binding_groups(
                self.op_data.operators[name], remaining_transitions
            )
        )
        blocked.difference_update(kept)
        removed_covers = set()
        for room, names in list(intent.items()):
            for index, name in enumerate(names):
                if (room, index) in explicit:
                    continue
                current = self.op_data.get_current_operator(room, index)
                if (
                    current is not None
                    and current.name in blocked
                    and (current.room, current.index) == (room, index)
                    or room.startswith("dorm")
                    and name in blocked
                    and not self.op_data.operators[name].is_resting()
                ):
                    if name in self.op_data.operators and name not in blocked:
                        removed_covers.add(name)
                    names[index] = "Current"
            if all(name == "Current" for name in names):
                del intent[room]
        assigned = _assigned_operator_names(intent)
        for room, names in list(intent.items()):
            if not room.startswith("dorm"):
                continue
            for index, name in enumerate(names):
                current = self.op_data.get_current_operator(room, index)
                if (
                    name == "Free"
                    and (room, index) not in explicit
                    and current is not None
                    and current.name in removed_covers - assigned
                ):
                    names[index] = "Current"
            if all(name == "Current" for name in names):
                del intent[room]
        task.coordination_request_names = [
            name
            for name in task.coordination_request_names
            if name not in blocked_requests
        ]
        task.ordinary_exhaust_blocked_groups = (
            set(getattr(task, "ordinary_exhaust_blocked_groups", ())) | blocked_groups
        )
        task.group_shift_transitions = {
            group: resting
            for group, resting in getattr(task, "group_shift_transitions", {}).items()
            if group not in blocked_groups
        }
        return True

    def _unsubmitted_coordination(self, task):
        return (
            getattr(task, "exhaust_support", False)
            and getattr(task, "coordination_commit_pending", False)
            and not self._coordination_commit_started(task)
            and not any(
                getattr(task, flag, False)
                for flag in (
                    "backup_shift_active",
                    "backup_explicit_slots",
                    "product_shift_locked",
                    "product_switched_before_arrangement",
                )
            )
        )

    def _refresh_coordination_support(self, task):
        refresh_unsubmitted = self._unsubmitted_coordination(task) and not getattr(
            task, "execution_failure", None
        )
        if (
            not getattr(task, "exhaust_support", False)
            or self._coordination_commit_started(task)
            or getattr(task, "coordination_commit_pending", False)
            and not refresh_unsubmitted
            or getattr(task, "backup_shift_active", False)
            or getattr(task, "group_shift_expected", {})
            and not refresh_unsubmitted
        ):
            return
        names = [
            name
            for name in task.coordination_request_names
            if name in self.op_data.operators
        ]
        planner = self
        if refresh_unsubmitted:
            planner = copy.copy(self)
            planner.task = task
            planner.op_data = self.op_data.project_arrangements([], now=datetime.now())
        if (
            not names
            or getattr(task, "ordinary_coordination", False)
            and not planner._ordinary_coordination_needed(names)
        ):
            task.plan = {}
        else:
            # 只有尚未提交的支援可重建；已执行及显式承诺保留剩余安排。
            plan = planner._plan_exhaust_support(
                names,
                urgent=not getattr(task, "ordinary_coordination", False),
                request_names=names,
            )
            # 空安排表示替班和床位已可用，原请求能直接下班。只有 None 表示无解。
            if refresh_unsubmitted and plan is None:
                raise ProductSwitchDeferred(
                    "尚无完整可执行的替班交接", rooms=tuple(task.plan)
                )
            task.plan = plan or {}
        if refresh_unsubmitted:
            for field in (
                "group_shift_expected",
                "group_shift_transitions",
                "coordination_admission_plan",
                "temporary_recovery_targets",
                "coordination_commit_pending",
            ):
                task.__dict__.pop(field, None)
            task.execution_retained = False
        from arknights_mower.utils.urgent_recovery import prepare_urgent_support

        prepare_urgent_support(self.op_data, task, names)
        if not task.plan:
            task.__dict__.pop("coordination_admission_plan", None)
        if hasattr(task, "backup_shift_intent"):
            task.backup_shift_intent = copy.deepcopy(task.plan)

    def _plan_preferred_replacements(self):
        from arknights_mower.utils.replacement_coordination import (
            coordination_reservations,
            preferred_replacement_restore,
            replacement_dependencies,
        )

        protected, slots = coordination_reservations(
            self.op_data, self.tasks, getattr(self, "task", None)
        )
        protected.update(self._protected_facility_names(include_configured=False))
        for task in self.tasks:
            if task.type == TaskTypes.EXHAUST_OFF and task.time <= datetime.now():
                protected.update(
                    replacement_dependencies(self.op_data, task.meta_data.split(","))
                )
            if task.type == TaskTypes.SHIFT_OFF:
                protected.update(_assigned_operator_names(task.plan))
        plan = preferred_replacement_restore(
            self.op_data, _is_mastery_busy, protected, slots
        )
        if plan and not any(
            getattr(task, "preferred_replacement_restore", False) for task in self.tasks
        ):
            task = SchedulerTask(task_plan=plan, task_type=TaskTypes.SELF_CORRECTION)
            task.preferred_replacement_restore = True
            self.tasks.append(task)

    def handle_error(self, force=False, *, idle_deadline: datetime | None = None):
        if config.stop_mower.is_set():
            raise MowerExit
        recover_base_scene(self)
        if self.error or force:
            now = datetime.now()
            preserved_ids = retain_mastery_backup_tasks(
                self.tasks, self.__dict__.setdefault("waiting_group_shifts", [])
            )
            for task in self.tasks:
                if has_pending_roommate_readback(task):
                    preserved_ids.add(id(task))
                if getattr(task, "run_order_restore_pending", False):
                    task.prepare_run_order_restoration()
            if self._emergency_active():
                for task in self.tasks:
                    if (
                        task.type == TaskTypes.RUN_ORDER
                        and task.meta_data
                        and hasattr(task, "emergency_original_roster")
                        and task.time < now - timedelta(minutes=15)
                    ):
                        task.plan = copy.deepcopy(task.emergency_original_roster)
                        task.meta_data = ""
                        task.time = now
                        logger.warning("过期跑单停止插拔，保留原临时驻员恢复")
            # 如果没有任何时间小于当前时间的任务才生成空任务
            if (
                self.find_next_task(now) is None
                and self.find_next_task(task_type=TaskTypes.SKILL_UPGRADE) is None
            ):
                logger.debug("由于出现错误情况，生成一次空任务来执行纠错")
                self.tasks.append(SchedulerTask())
            # 普通任务超过 15 分钟时重建排班；关键预约不因别的房间失败丢失。
            preserved = {
                TaskTypes.SKILL_UPGRADE,
                TaskTypes.SWAP_SUPPORT,
                TaskTypes.REFRESH_TIME,
                TaskTypes.SWITCH_PRODUCT,
                TaskTypes.FIAMMETTA,
            }
            future_preserved = (
                {
                    TaskTypes.RUN_ORDER,
                    TaskTypes.FURNITURE,
                    TaskTypes.DEPOT,
                    TaskTypes.CLUE,
                    TaskTypes.WORKSHOP,
                }
                | MANUAL_TASK_TYPES
                | MAINTENANCE_TASK_TYPES
            )
            if any(
                t.time < now - timedelta(minutes=15)
                and t.type not in preserved
                and id(t) not in preserved_ids
                and not getattr(t, "strict_mood_limit", False)
                and not hasattr(t, "emergency_original_roster")
                and not getattr(t, "run_order_restore_pending", False)
                and not getattr(t, "group_shift_expected", {})
                and not getattr(t, "backup_shift_active", False)
                and not getattr(t, "execution_failure", None)
                and not getattr(t, "execution_retained", False)
                and not getattr(t, "replacement_check", None)
                and not getattr(t, "maintenance_preparation_pending", False)
                and getattr(t, "maintenance_start", None) is None
                for t in self.tasks
            ):
                logger.info(
                    "检测到执行超过15分钟的任务，重建普通排班并保留关键预约与未来显式任务"
                )
                self.tasks = [
                    t
                    for t in self.tasks
                    if t.type in preserved
                    or id(t) in preserved_ids
                    or getattr(t, "strict_mood_limit", False)
                    or (t.type in future_preserved and t.time > now)
                    or hasattr(t, "emergency_original_roster")
                    or getattr(t, "run_order_restore_pending", False)
                    or getattr(t, "group_shift_expected", {})
                    or getattr(t, "backup_shift_active", False)
                    or getattr(t, "execution_failure", None)
                    or getattr(t, "execution_retained", False)
                    or getattr(t, "replacement_check", None)
                    or getattr(t, "maintenance_preparation_pending", False)
                    or getattr(t, "maintenance_start", None) is not None
                ]
                # 清队后补立即空任务——队列只剩远期专精重检时，让下一次
                # run() 走正常 planned 分支重读心情/换班/跑单，而不是睡到远期任务开始
                logger.debug("清队后补立即空任务，下一轮走正常流程重读心情/换班/跑单")
                self.tasks.append(SchedulerTask())
        else:
            now = datetime.now()
            wake_at = now + timedelta(hours=2.5)
            if idle_deadline is not None and now < idle_deadline:
                wake_at = min(wake_at, idle_deadline)
            if self.find_next_task(wake_at) is None:
                logger.debug("%s 前没有其他可派发任务，生成空任务", wake_at)
                self.tasks.append(SchedulerTask(time=wake_at))
        return True

    def _initial_fia_uses_backup(self, task):
        return (
            getattr(task, "initial_fia", False)
            and not self._emergency_frozen()
            and any(
                room.startswith("dorm")
                for backup in self.op_data.backup_plans
                for room in backup.plan
            )
        )

    def _initial_fia_plan(self):
        """在副表副本上选充能名单，充能地点沿用实读宿舍。"""
        data = self.op_data
        if self._emergency_frozen():
            return self.check_fia()
        fia = data.operators.get("菲亚梅塔")
        if not fia or not fia.current_room.startswith("dorm") or fia.current_index < 0:
            return None, None
        if not self._initial_fia_uses_backup(self.task):
            targets, _ = self.check_fia()
            return targets, fia.current_room

        projected = copy.deepcopy(data, {id(data.eval_model): data.eval_model})
        projected._projection_now = datetime.now()
        seen = {tuple(projected.plan_condition)}
        while True:
            selection = self._evaluate_backup_selection(projected)
            conditions = selection.conditions
            if conditions == projected.plan_condition:
                break
            if tuple(conditions) in seen:
                logger.warning("副表条件循环，跳过初始充能")
                return None, None
            seen.add(tuple(conditions))
            if error := projected.swap_plan(
                conditions, refresh=True, backup_group=selection.group_id
            ):
                logger.warning("副表预演失败，跳过初始充能：%s", error)
                return None, None
        planned = projected.operators.get(fia.name)
        if not planned or not planned.room.startswith("dorm"):
            return None, None
        if any(name not in data.operators for name in planned.replacement):
            logger.warning("副表充能名单含未观测干员，跳过初始充能")
            return None, None
        return planned.replacement, fia.current_room

    def plan_fia(self):
        if getattr(self.task, "fia_return_queued", False):
            self.skip()
            return
        if getattr(self.task, "initial_fia", False):
            fia_plan, fia_room = self._initial_fia_plan()
        else:
            fia_plan, fia_room = self.check_fia()
        if fia_room is None or fia_plan is None:
            return
        refreshed = self._refresh_fia_candidate_moods(fia_plan)
        if refreshed and self._initial_fia_uses_backup(self.task):
            updated, room = self._initial_fia_plan()
            if not updated or room != fia_room or not set(updated).issubset(fia_plan):
                logger.info("补读心情后充能名单或宿舍变更，跳过本次充能")
                return
            fia_plan = updated
        configured_full = self._fia_targets_all_full(fia_plan)
        fallback = self._emergency_fia_fallback(fia_plan)
        if fallback is not None:
            self._refresh_fia_candidate_moods(fallback)
            fia_plan = self._emergency_fia_fallback(fia_plan) or []
            logger.info(
                "自动救急：配置的充能干员已满心情，按心情选择正常主班：%s",
                "、".join(f"[[operator:{name}]]" for name in fia_plan) or "暂无候选",
                extra={"log_agents": list(fia_plan)},
            )
        if self._fia_targets_all_full(fia_plan) or (not fia_plan and configured_full):
            logger.info("菲亚充能目标均已满心情，跳过本次充能")
            return
        target = self.op_data.select_fiammetta_target(
            fia_plan, rescue_fallback=fallback is not None
        )
        if target:
            self.tasks.append(
                SchedulerTask(
                    time=self.task.time,
                    task_type=TaskTypes.FIAMMETTA,
                    task_plan={fia_room: [target, "菲亚梅塔"]},
                    meta_data=target,
                    initial_fia=getattr(self.task, "initial_fia", False),
                )
            )
            self.tasks[-1].emergency_fia_fallback = fallback is not None
            charge = self.tasks[-1]
            operator = self.op_data.operators[target]
            if self._emergency_frozen():
                charge.fia_restore_actual_room = True
            # 只记录回班意图，确认充能并恢复原班后再安排提前回班。
            if (
                not self._emergency_frozen()
                and operator.is_high()
                and not operator.room.startswith("dorm")
                and (operator.is_resting() or not operator.current_room)
            ) or any(
                task.type == TaskTypes.SHIFT_ON
                and any(target in row for row in task.plan.values())
                for task in task_view(self.tasks, TaskScope.REPLAN)
            ):
                charge.fia_return_target = target
                charge.fia_return_time = self.task.time + timedelta(seconds=1)
        else:
            logger.info("肥鸭充能干员不足，请添加更多干员！")
            fia_threshold = 0.9 if config.conf.fia_fool else config.conf.fia_threshold
            retry = SchedulerTask(
                time=self.task.time + timedelta(hours=24 * (1 - fia_threshold) / 2),
                task_type=TaskTypes.FIAMMETTA,
            )
            retry.fia_retry_after = retry.time
            self.tasks.append(retry)
            self.tasks.sort(
                key=lambda task: (
                    bool(getattr(task, "execution_failure", None)),
                    task.time,
                )
            )

    def _queue_fia_return(self):
        """原班恢复后独立保留已确认充能所要求的回班。"""
        target = getattr(self.task, "fia_return_target", None)
        if (
            not target
            or not getattr(self.task, "fia_charge_confirmed", False)
            or getattr(self.task, "fia_return_queued", False)
        ):
            return
        from arknights_mower.utils.scheduler_task import (
            _native_return,
            rebalance_closing_dorm_slots,
        )

        operator = self.op_data.operators.get(target)
        if operator is None:
            return
        members = (
            self.op_data.shift_group_members(operator.group)
            if operator.group
            else [target]
        )
        plan = {}
        projected = self.op_data.project_arrangements([])
        _native_return(projected, plan, members)
        projected.commit_group_shifts(projected.arrangement_group_transitions(plan))
        rebalance_closing_dorm_slots(projected, plan, members)
        if not plan:
            return
        task = SchedulerTask(
            time=self.task.fia_return_time,
            task_plan=plan,
            task_type=TaskTypes.SHIFT_ON,
        )
        task.fia_return_target = target
        task.fia_return_time = task.time
        task.execution_retained = True
        self.tasks.append(task)
        self.task.fia_return_queued = True
        logger.info("肥鸭充能及原班恢复完成，保留回班安排：%s", plan)

    def _prepare_fia_return(self, task):
        """充能回班不再等待普通恢复计时，明确回满要求仍须满足。"""
        target = getattr(task, "fia_return_target", None)
        if (
            not target
            or getattr(task, "mood_physical_started", False)
            or getattr(task, "group_shift_expected", {})
        ):
            return
        from arknights_mower.utils.group_recovery import (
            group_recovery_deadline,
            observed_recovery_deadline,
            recovery_mood_complete,
        )

        operator = self.op_data.operators.get(target)
        if operator is None:
            return
        now = datetime.now()
        required, deadline = (
            group_recovery_deadline(self.op_data, operator.group, now=now)
            if operator.group
            else ([target] if operator.rest_in_full else [], None)
        )
        conf = self.op_data.runtime_conf or config.conf
        capped = (
            operator.group in self.op_data.group_recovery_return_time
            and conf.group_mood_gap_max_extra_wait_hours > 0
        )
        unknown = [
            name
            for name in required
            if not recovery_mood_complete(
                self.op_data, self.op_data.operators[name], now
            )
            and observed_recovery_deadline(self.op_data, name, now) is None
            and (self.op_data.operators[name].rest_in_full or not capped)
        ]
        if unknown:
            raise GroupShiftBlocked(
                recovery_names=unknown, recovery_reason="充能回班成员的有效恢复观测"
            )
        task.time = max(
            task.fia_return_time,
            deadline
            if deadline is not None and deadline > now
            else task.fia_return_time,
        )

    def _fia_targets_all_full(self, names):
        return bool(names) and all(
            scheduling_mood_reaches(self.op_data, name, 24) for name in names
        )

    def _refresh_fia_candidate_moods(self, names):
        """补读候选心情，同房只读一次。返回是否进房取得了新观测。"""
        if getattr(self.op_data, "mood_calculation_enabled", False):
            for name in names:
                self.op_data.calculated_mood(name)
            return False
        rooms = {}
        for name in names:
            op = self.op_data.operators[name]
            room = op.current_room
            if (
                room
                and op.current_index >= 0
                and (
                    op.need_to_refresh(r=room)
                    or (op.is_working() and op.depletion_rate == 0)
                )
            ):
                rooms.setdefault(room, set()).add(op.current_index)
        for room, indexes in rooms.items():
            self.enter_room(room)
            self.get_agent_from_room(room, sorted(indexes))
            self.back()
        return bool(rooms)

    @staticmethod
    def _unstarted_fia_charge(task, plan):
        return (
            task.type == TaskTypes.FIAMMETTA
            and bool(task.meta_data)
            and len(plan) == 1
            and next(iter(plan.values())) == [task.meta_data, "菲亚梅塔"]
            and not task.retains_execution
            and not getattr(task, "mood_physical_started", False)
            and not getattr(task, "fia_charge_confirmed", False)
            and not getattr(task, "emergency_original_roster", None)
        )

    def _queue_initial_fia(self):
        """初始化实测满心情后优先充能，沿用目标筛选与原班恢复。"""
        if getattr(self, "_initial_fia_checked", False):
            return False
        self._initial_fia_checked = True
        for task in self.tasks:
            if getattr(task, "initial_fia", False):
                task.initial_fia = False
        targets, room = self.check_fia()
        fia = self.op_data.operators.get("菲亚梅塔")
        if (
            fia is None
            or (dorm_candidate_mood(self.op_data, fia.name) or 0) < 24
            or not fia.current_room.startswith("dorm")
            or fia.current_index < 0
        ):
            return False
        # 已启用的副表可能撤下了菲亚梅塔，启动实读后还可能切回原表。
        if (not targets or not room) and (
            self._emergency_frozen() or not self.op_data.backup_plans
        ):
            return False
        existing = [task for task in self.tasks if task.type == TaskTypes.FIAMMETTA]
        if any(task.retains_execution for task in existing):
            return False
        # 防呆延期不在初始化时强行重试。
        if any(
            getattr(task, "fia_retry_after", datetime.min) > datetime.now()
            for task in existing
        ):
            return False
        if any(task.plan for task in existing):
            now = datetime.now()
            for index, task in enumerate(self.tasks):
                if task.type != TaskTypes.FIAMMETTA or not task.plan or task.time > now:
                    continue
                task.initial_fia = True
                if self._unstarted_fia_charge(
                    task, task.plan
                ) and self._initial_fia_uses_backup(task):
                    # 重新选人时不能沿用旧目标的回班安排。已开始的充能与归位保留原任务。
                    self.tasks[index] = SchedulerTask(
                        time=task.time, task_type=TaskTypes.FIAMMETTA, initial_fia=True
                    )
            return any(getattr(task, "initial_fia", False) for task in self.tasks)
        task = existing[0] if existing else SchedulerTask(task_type=TaskTypes.FIAMMETTA)
        task.time = datetime.now()
        task.initial_fia = True
        self.tasks[:] = [
            queued for queued in self.tasks if queued.type != TaskTypes.FIAMMETTA
        ]
        self.tasks.append(task)
        logger.info("初始化确认菲亚梅塔心情已满，优先执行充能任务")
        return True

    def _refresh_fiammetta_task(self, ready_at):
        """读到新的回满时间后更新充能预约，保留正在执行的充能／回岗任务。"""
        if self._initial_mood_read_pending():
            return
        if ready_at is None:
            self.tasks[:] = [
                task
                for task in self.tasks
                if task.retains_execution
                or task.type != TaskTypes.FIAMMETTA
                or task.plan
                or task is self.task
            ]
            return
        for task in task_view(self.tasks, TaskScope.REPLAN):
            if (
                task.type == TaskTypes.FIAMMETTA
                and not task.plan
                and task is not self.task
            ):
                task.time = max(ready_at, getattr(task, "fia_retry_after", ready_at))

    def craft_material(self):
        first_task = self.task
        if (
            first_task.type == TaskTypes.WORKSHOP
            and not first_task.plan
            and self._read_missing_workshop_moods(refresh=True)
        ):
            try_workshop_tasks(self.op_data, self.tasks)
        restore_plan = {}
        last_agent = None
        processed_agents = set()
        try:
            while True:
                try:
                    agent = self._craft_material(restore_plan)
                    if agent is not None:
                        last_agent = agent
                        processed_agents.add(agent)
                except MowerExit:
                    raise
                except Exception as e:
                    last_agent = None
                    save_exception(e)
                    logger.exception("工厂任务失败: %s", e)
                    break
                # 后续任务按对象身份移除；首个任务在恢复成功后完成收尾。
                if self.task is not first_task:
                    self.tasks[:] = [t for t in self.tasks if t is not self.task]
                if first_task.type != TaskTypes.WORKSHOP or first_task.plan:
                    break
                next_task = self._next_workshop_task(first_task)
                if next_task is None:
                    break
                logger.info(f"连续加工，直接切换至{next_task.meta_data}")
                self.task = next_task
        finally:
            self.task = first_task

        if restore_plan and (
            len(restore_plan) > 1 or restore_plan["factory"] != [last_agent]
        ):
            try:
                logger.info("本轮加工结束，统一恢复干员位置")
                if self.agent_arrange(restore_plan, get_time=True) is False:
                    return
            except MowerExit:
                raise
            except Exception as e:
                save_exception(e)
                logger.exception("加工后恢复干员失败: %s", e)
                return
        if processed_agents:
            if (
                first_task.type == TaskTypes.WORKSHOP
                and not first_task.plan
                and first_task.meta_data in processed_agents
            ):
                # 已完成的加工不再占用任务预约，其他临近任务继续保留。
                self.tasks[:] = [t for t in self.tasks if t is not first_task]
            self.op_data.refresh_idle_dorm_search(
                reason="加工结束后复核恢复需求", names=processed_agents
            )
            if not self._plan_dorm_recovery(scan_moods=False):
                self.plan_metadata()

    def _next_workshop_task(self, first_task):
        # 每次交接重新检查队列，兼容新增/删除任务和专精换人保护。
        tasks = getattr(self, "tasks", [])
        op_data = getattr(self, "op_data", None)
        protect_priority_tasks(tasks, op_data=op_data, recog=staffing_recognizer(self))
        pending = sorted(
            (
                task
                for task in task_view(tasks, TaskScope.DISPATCH, op_data)
                if task is not first_task
            ),
            key=lambda task: task.time,
        )
        if not pending:
            return None
        task = pending[0]
        if (
            task.type == TaskTypes.WORKSHOP
            and not task.plan
            and task.time <= datetime.now()
        ):
            return task
        return None

    def _craft_material(self, restore_plan):
        task = self.task
        from arknights_mower.utils.workshop_automation import workshop_task_snapshot

        snapshot = workshop_task_snapshot(task)
        if snapshot is None:
            logger.info("加工配置已更新，跳过旧的自动加工任务")
            return
        from arknights_mower.utils.workshop_limits import (
            workshop_candidate_mood,
            workshop_material_block_reason,
            workshop_operator_block_reason,
        )

        setting = next(
            (item for item in snapshot.settings if item.operator == task.meta_data),
            None,
        )
        if setting is None:
            logger.info(f"{task.meta_data}不在加工站配置中，调人前跳过")
            return
        if not setting.enabled:
            logger.info(f"{task.meta_data}加工站任务被禁用，调人前跳过")
            return
        operator = self.op_data.operators.get(task.meta_data)
        mood = workshop_candidate_mood(self.op_data, task.meta_data)
        reason = workshop_operator_block_reason(
            self.op_data,
            task.meta_data,
            getattr(self, "tasks", []),
            current_task=task,
            require_known_mood=config.conf.workshop_auto_active
            and setting.source == "mastery",
        ) or workshop_material_block_reason(
            task.meta_data, setting.items, get_inventory_counts(), mood
        )
        if reason:
            logger.info(f"{task.meta_data}加工跳过：{reason}")
            return
        self.enter_room("factory")
        previous_restore_plan = copy.deepcopy(restore_plan)
        if "factory" not in restore_plan:
            restore_plan["factory"] = [
                row["agent"]
                for row in self.get_agent_from_room("factory")
                if row["agent"]
            ] or [task.meta_data]
            # 原本无人时沿用单次加工行为，首位加工干员作为最终留驻干员。
        agent_room = operator.current_room if operator is not None else ""
        agent_index = operator.current_index if operator is not None else -1
        logger.debug(f"本轮加工前工厂干员: {restore_plan['factory']}")
        logger.debug(f"当前加工干员位置: {agent_room}")
        if (
            restore_plan["factory"]
            and task.meta_data not in restore_plan["factory"]
            and agent_room
            and agent_room != "factory"
            and agent_index >= 0
        ):
            restore_plan.setdefault(
                agent_room, ["Current"] * len(self.op_data.plan[agent_room])
            )[agent_index] = task.meta_data
        previous_selection_target = getattr(self, "_workshop_selection_target", None)
        self._workshop_selection_target = task.meta_data
        previous_handoff = getattr(self, "_workshop_room_handoff", False) is True
        self._workshop_room_handoff = True
        try:
            if not (
                previous_restore_plan and agent_room == "factory" and agent_index == 0
            ):
                if self.agent_arrange({"factory": [task.meta_data]}) is False:
                    return
        except WorkshopSelectionBlocked as reason:
            restore_plan.clear()
            restore_plan.update(previous_restore_plan)
            self.back_to_infrastructure()
            logger.info(f"{task.meta_data}加工跳过：{reason}")
            return
        finally:
            self._workshop_selection_target = previous_selection_target
            self._workshop_room_handoff = previous_handoff
        if self.generate_product(task.meta_data, snapshot=snapshot) is False:
            raise RuntimeError("加工执行失败，停止本轮连续换人")
        deer_first = config.conf.workshop_auto_active and any(
            setting.operator == "九色鹿" for setting in snapshot.settings
        )
        if config.conf.workshop_auto_active and (
            not snapshot.is_current() or deer_first
        ):
            # A confirmed batch advances the recipe generation. Continue with
            # remaining mood instead of waiting for the normal fresh-task gate.
            if deer_first:
                try_workshop_tasks(
                    self.op_data, self.tasks, minimum_mood=0, completed_task=task
                )
            else:
                try_workshop_tasks(self.op_data, self.tasks, minimum_mood=0)
        return task.meta_data

    @log_mood_calculation("基建调度")
    def infra_main(self, *, from_overview=False):
        """从基建首页或已确认的进驻总览派发任务。"""
        self._discard_legacy_mood_control_tasks()
        if getattr(self.op_data, "mood_calculation_enabled", False):
            from arknights_mower.utils.calculated_mood import sync_dispatch_model

            synced = sync_fiammetta_recovery(self.op_data, self.tasks)
            sync_dispatch_model(self.op_data, already_synced=synced)
            finish_mood_calculation()
        if not from_overview and self.find("control_central") is None:
            self.back()
            return
        if not self._prepare_infra_dispatch():
            return True
        if self.task is not None:
            return self._dispatch_infra_task()
        if not self.planned:
            return self._plan_infra_tasks()
        if not self.todo_task:
            return self._run_infra_todos()
        if not self.collect_notification:
            return self._collect_infra_notification()
        return self.handle_error()

    def _prepare_infra_dispatch(self) -> bool:
        """复核队列和启动状态。需要下一轮重新选择任务时返回 False。"""
        self._sync_task_queue()
        if self._observe_failed_arrangement_confirmation():
            self.skip()
            return False
        if getattr(self.task, "execution_failure", None) and not getattr(
            self.task, "execution_failure", {}
        ).get("manufacture_staffing_wait"):
            self.task = None
        if not self._product_switching_enabled():
            self._discard_product_switches()
        self._initialize_startup_facilities()
        if self._reconcile_initial_staffing() and getattr(self.task, "type", None) in (
            TaskTypes.RELEASE_DORM,
            TaskTypes.FILL_DORM,
        ):
            # 初始化前选中的清退可能已由主班轮休接管。
            self._protect_priority_tasks()
            self.task = self.find_next_task(datetime.now())
        self._hold_empty_manufacture_switches()
        if self.task is not None and getattr(self.task, "execution_failure", None):
            self.task = self.find_next_task()
            if self.task is not None and self.task.time > datetime.now():
                self.task = None
        if self.task is not None and self.task.type == TaskTypes.SWITCH_PRODUCT:
            # 到期换班先收敛最终阵容，再由该任务执行前置切产物。
            # 独立切换仍留在队列，收敛或换班失败不能丢失其执行责任。
            product_room = parse_product_task_meta(self.task.meta_data)[0]
            due = [
                task
                for task in self.tasks
                if task.type
                in (
                    TaskTypes.SHIFT_ON,
                    TaskTypes.SHIFT_OFF,
                    TaskTypes.EXHAUST_OFF,
                    TaskTypes.SELF_CORRECTION,
                    TaskTypes.RE_ORDER,
                )
                and task.plan
                and task.time <= datetime.now()
                and not getattr(task, "strict_mood_limit", False)
                and not getattr(task, "exhaust_support", False)
                and not getattr(task, "product_shift_locked", False)
                and not getattr(task, "backup_shift_active", False)
                and (
                    product_room in task.plan
                    or self._products_after_arrangement(task.plan)[0].get(product_room)
                    != self.op_data.products.get(product_room)
                )
            ]
            ready = [
                task for task in due if not getattr(task, "execution_failure", None)
            ]
            if ready:
                self.task = min(ready, key=lambda task: task.time)
            elif due:
                rooms = set().union(*(task.plan for task in due))
                rooms.add(parse_product_task_meta(self.task.meta_data)[0])
                self._retain_failed_task(
                    self.task, "等待到期换班确认最终产物", sorted(rooms)
                )
                self.skip()
                return False
        initial_fia_pending = any(
            getattr(task, "initial_fia", False) for task in self.tasks
        )
        if initial_fia_pending:
            self._protect_priority_tasks()
            candidate = next(
                iter(task_view(self.tasks, TaskScope.DISPATCH, self.op_data)), None
            )
            if (
                candidate is not None
                and candidate.time <= datetime.now()
                and getattr(candidate, "initial_fia", False)
            ):
                self.task = candidate
        if (
            getattr(self, "_emergency_startup_pending", False)
            # 初始充能只在实读完成后入队；等待充能结果不再阻挡独立任务。
            and not (
                initial_fia_pending and getattr(self, "_initial_fia_checked", False)
            )
            and not (
                self._emergency_continuation_checkpoint() is not None
                and self.task is not None
                and not self.task.plan
                and self.task.type
                in MANUAL_TASK_TYPES
                | MAINTENANCE_TASK_TYPES
                | {
                    TaskTypes.CLUE,
                    TaskTypes.CLUE_PARTY,
                    TaskTypes.DEPOT,
                    TaskTypes.FURNITURE,
                    TaskTypes.MAA_MALL,
                }
            )
        ) and not (
            getattr(self.task, "strict_mood_limit", False)
            or getattr(self.task, "initial_fia", False)
            or any(task is self.task for task in self._startup_priority_tasks())
        ):
            if self.task is not None:
                # 保留旧安排供实读后重算，但不让它反复派发或挡住独立任务。
                self.task.startup_observation_pending = True
            self.skip()
            return False
        return True

    def _dispatch_infra_task(self):
        if getattr(self.task, "run_order_restore_pending", False):
            self.task.prepare_run_order_restoration()
        # Navigation/reconnection may have consumed the margin since run().
        # Recheck at a safe boundary, before any staff arrangement has started.
        self._protect_priority_tasks()
        blocked_orders = blocked_run_order_ids(
            self.tasks, getattr(self, "op_data", None)
        )
        from arknights_mower.utils.group_recovery import mood_limit_release_yields

        if (
            self.task.time > datetime.now()
            or id(self.task) in blocked_orders
            or not any(task is self.task for task in self.tasks)
            or (
                self.tasks
                and self.tasks[0] is not self.task
                and not mood_limit_release_yields(
                    self.op_data, self.tasks[0], self.task
                )
                and (
                    getattr(self.tasks[0], "emergency_takeover", False)
                    or getattr(self.tasks[0], "strict_mood_limit", False)
                    or getattr(self.tasks[0], "initial_fia", False)
                    or (
                        self.tasks[0].type == TaskTypes.RUN_ORDER
                        and id(self.tasks[0]) not in blocked_orders
                        or config.conf.mastery_enabled
                        and self.tasks[0].type == TaskTypes.SWAP_SUPPORT
                    )
                )
                and (
                    self.task.retains_execution or self.tasks[0].time <= datetime.now()
                )
            )
        ):
            self.task = None
            self.skip()
            return True
        if (
            self.task.type in (TaskTypes.CLUE_PARTY, TaskTypes.CLUE)
            and getattr(self.task, "credit_shop_continuation", None) is None
            and (resume_time := self._clue_flow_resume_time()) is not None
        ):
            # 执行前再次检查，覆盖旧存档及被其他任务拖延的线索任务。
            self.task.time = resume_time
            logger.info(
                "临近 04:00 刷新，线索任务延后至 %s",
                resume_time,
                extra={"log_group": "clue"},
            )
            self.task = None
            self.skip()
            return True
        if not self._emergency_frozen() and not getattr(
            self.task, "initial_fia", False
        ):
            from arknights_mower.utils.group_recovery import mood_limit_group_return

            returning = mood_limit_group_return(self.op_data, self.task, self.tasks)
            if returning is not None:
                self.task = returning
        # 进基建后可能因初始化或纠错重新选中到期跑单。
        self._check_run_order_dispatch()
        product_tasks = []
        remove_current_task = True
        arrangement_deferred = False
        completed_task = None
        inserting_order = self.task.type == TaskTypes.RUN_ORDER and bool(
            self.task.meta_data
        )
        try:
            departure_ready = self._prepare_ordinary_departure(self.task)
            finish_mood_calculation()
            if not departure_ready:
                # 副表或心情变化已取消普通下班需求，重新规划尚未开始的整批安排。
                self.planned = False
            elif getattr(self.task, "replacement_check", None):
                remove_current_task = run_replacement_check(self, self.task)
                self.skip(["todo_task", "collect_notification"])
            elif self.task.meta_data == RESUME_META or (
                getattr(self.task, "emergency_recovery_release", False)
                and not getattr(self.task, "emergency_staffing", False)
            ):
                if self._emergency_active():
                    self._emergency_tick()
            elif self.task.type == TaskTypes.SKILL_UPGRADE:
                from arknights_mower.solvers.mastery import run_mastery_task

                self._run_mastery_with_recovery(run_mastery_task)
                from arknights_mower.utils.workshop_automation import (
                    restore_if_no_plans,
                )

                restore_if_no_plans()
            elif self.task.type == TaskTypes.SWAP_SUPPORT:
                from arknights_mower.solvers.mastery import run_swap_support

                self._run_mastery_with_recovery(run_swap_support)
            elif self.task.type == TaskTypes.FURNITURE:
                from arknights_mower.solvers.furniture import FurnitureDismantler
                from arknights_mower.utils.furniture_task import (
                    FurnitureNavigationError,
                )

                try:
                    FurnitureDismantler(self).run()
                except (MowerExit, FurnitureNavigationError, ConnectionError):
                    raise
                except Exception:
                    # 保护失败、识别异常及提交结果不明都只执行一次。
                    # 先移除再交给通用异常记录，避免下一轮重跑同一任务。
                    self.tasks[:] = [t for t in self.tasks if t is not self.task]
                    raise
            elif self.task.type == TaskTypes.SWITCH_PRODUCT:
                batch_cutoff = datetime.now()
                product_tasks = [
                    task
                    for task in self.tasks
                    if task.type == TaskTypes.SWITCH_PRODUCT
                    and task.time <= batch_cutoff
                    and not getattr(task, "execution_failure", None)
                ]
                self.switch_base_products(product_tasks)
                # 批量切换自行移除已完成任务；失败目标保留原任务。
                remove_current_task = False
            elif (
                self.task.plan
                or getattr(self.task, "group_shift_transitions", {})
                or getattr(self.task, "group_shift_expected", {})
            ):
                get_time = False
                if TaskTypes.SHIFT_OFF == self.task.type or (
                    self.task.type in (TaskTypes.SELF_CORRECTION, TaskTypes.RE_ORDER)
                    or (
                        self.task.type in (TaskTypes.NOT_SPECIFIC, TaskTypes.FILL_DORM)
                        and any(room.startswith("dorm") for room in self.task.plan)
                    )
                ):
                    # 纠偏／迁移／补床都可能更换单回目标；完成后以实际
                    # 读到的床位时间重建派生回班。
                    get_time = True
                if (
                    config.conf.run_order_grandet_mode.back_to_index
                    and TaskTypes.RUN_ORDER == self.task.type
                    and self.task.meta_data
                    and not self.refresh_connecting
                    and config.conf.run_order_buffer_time > 0
                    # 首页往返之外，还要在确认时刻前完成进站、校时和选人。
                    and datetime.now()
                    + timedelta(
                        seconds=45,
                        minutes=estimate_work_minutes(self.task.meta_data),
                    )
                    < self._run_order_confirm_at()
                ):
                    logger.info("跑单前返回主界面以保持登录状态")
                    self.back_to_index()
                    self.refresh_connecting = True
                    return
                self.refresh_connecting = False
                if self.task.type in (
                    TaskTypes.SHIFT_OFF,
                    TaskTypes.SHIFT_ON,
                    TaskTypes.EXHAUST_OFF,
                    TaskTypes.RE_ORDER,
                    TaskTypes.SELF_CORRECTION,
                ):
                    if (
                        getattr(self.task, "preferred_replacement_restore", False)
                        and not self.task.retains_execution
                        and not any(
                            getattr(self.task, flag, False)
                            for flag in (
                                "mood_physical_started",
                                "backup_shift_active",
                                "group_shift_expected",
                                "product_shift_locked",
                            )
                        )
                    ):
                        from arknights_mower.utils.replacement_coordination import (
                            coordination_reservations,
                            preferred_replacement_restore,
                            replacement_dependencies,
                        )

                        protected, slots = coordination_reservations(
                            self.op_data, self.tasks, self.task
                        )
                        protected.update(
                            self._protected_facility_names(include_configured=False)
                        )
                        for pending in self.tasks:
                            if (
                                pending is not self.task
                                and pending.type == TaskTypes.EXHAUST_OFF
                                and pending.time <= datetime.now()
                            ):
                                protected.update(
                                    replacement_dependencies(
                                        self.op_data, pending.meta_data.split(",")
                                    )
                                )
                        self.task.plan = preferred_replacement_restore(
                            self.op_data, _is_mastery_busy, protected, slots
                        )
                        if not self.task.plan:
                            self.tasks[:] = [
                                t for t in self.tasks if t is not self.task
                            ]
                            self.skip()
                            return True
                    if unstarted_product_wait(self.task):
                        # 依赖解除后重新复核整条准备流程；尚未派发时仍保留清理保护。
                        self.task.execution_retained = False
                        self.task.__dict__.pop("product_shift_waiting", None)
                    self._refresh_coordination_support(self.task)
                    self._prepare_correction_recovery(self.task)
                    self._prepare_group_shift(self.task)
                    self._prepare_shift_cycle(self.task)
                    if self.task.time > datetime.now():
                        self.tasks.sort(key=lambda pending: pending.time)
                        self.task = None
                        self.skip()
                        return True
                    self._defer_conflicting_product_shift_slots(self.task)
                    if getattr(self.task, "execution_failure", None):
                        self.skip()
                        return True
                    if (
                        getattr(self.task, "initial_staffing", False)
                        and not getattr(self.task, "derived_correction_started", False)
                        and not hasattr(self.task, "initial_staffing_idle_members")
                    ):
                        from arknights_mower.utils.recovery_execution import (
                            initial_idle_staffing_members,
                        )

                        self.task.initial_staffing_idle_members = (
                            initial_idle_staffing_members(
                                self.op_data, self.task, now=datetime.now()
                            )
                        )
                    if (
                        self.task.plan
                        and getattr(self.task, "exhaust_support", False)
                        and not self._coordination_commit_started(self.task)
                        and not self._coordination_support_valid(
                            self.task.plan, self.task.coordination_request_names
                        )
                    ):
                        if (
                            getattr(self.task, "ordinary_coordination", False)
                            and not getattr(self.task, "backup_shift_active", False)
                            and not getattr(self.task, "group_shift_expected", {})
                            and not self.task.retains_execution
                        ):
                            self.tasks[:] = [
                                t for t in self.tasks if t is not self.task
                            ]
                        else:
                            self._retain_failed_task(
                                self.task,
                                "替班交接条件已经变化",
                                list(self.task.plan),
                            )
                        self.skip()
                        return True
                    self._switch_products_before_arrangement(self.task)
                    self._activate_shift_backup(self.task)
                    self._prepare_group_shift(self.task, remember_targets=True)
                    get_time |= getattr(self.task, "backup_shift_active", False)
                    get_time |= any(room.startswith("dorm") for room in self.task.plan)
                if self.task.type == TaskTypes.RELEASE_DORM:
                    result, get_time = self.arrange_release_dorm()
                    arrangement_deferred = result is False
                else:
                    arrangement_deferred = (
                        self._arrange_with_shift_refresh_rules(self.task, get_time)
                        is False
                    )
                if not arrangement_deferred:
                    arrangement_deferred = not self._complete_group_shift(self.task)
                if not arrangement_deferred:
                    self.task.backup_shift_active = False
                if arrangement_deferred:
                    # 已处理的工作房间从原任务移除；副表覆盖的宿舍也会从
                    # 原任务移除。仅在还有未覆盖的宿舍时保留原任务续行。
                    remove_current_task = not self.task.plan
                    self.skip()
                elif get_time:
                    generated_tasks = []
                    if not self.backup_plan_solver(
                        generated_tasks=generated_tasks,
                    ):
                        self.plan_metadata()
                    else:
                        logger.info("排班表切换已在缓存中收敛为单次最终任务")
                if not arrangement_deferred and getattr(
                    self.task, "product_switched_before_arrangement", False
                ):
                    self._refresh_orders_after_product_switch()
                if not arrangement_deferred and TaskTypes.RE_ORDER == self.task.type:
                    self.skip()
            # 如果任务名称包含干员名,则为动态生成的
            elif self.task.type == TaskTypes.FIAMMETTA:
                self.plan_fia()
            elif self.task.type == TaskTypes.WORKSHOP:
                self.craft_material()
            elif (
                self.task.meta_data.split(",")[0] in agent_list
                and self.task.type == TaskTypes.EXHAUST_OFF
            ):
                remove_current_task = self.overtake_room() is not False
            elif self.task.type == TaskTypes.CLUE_PARTY:
                remove_current_task = self._run_clue_flow() is not False
            elif self.task.type == TaskTypes.CLUE:
                # 手动触发的会客室任务，与定时触发走同一条路径
                remove_current_task = self._run_clue_flow() is not False
            elif self.task.type == TaskTypes.REFRESH_TIME:
                self.plan_run_order(self.task.meta_data)
                self.skip(["todo_task", "collect_notification"])
            elif self.task.type == TaskTypes.DEPOT:
                self.仓库扫描()
            elif self.task.type in MANUAL_TASK_TYPES:
                from arknights_mower.solvers.manual_tasks import run_manual_task

                remove_current_task = run_manual_task(self, self.task)
                self.skip()
            elif self.task.type == TaskTypes.NOT_SPECIFIC:
                pass
            if getattr(self.task, "execution_failure", None):
                remove_current_task = False
            if remove_current_task:
                completed_task = self.task
                resolve_mastery_backup_tasks(self.tasks, (completed_task,))
                self.tasks[:] = [t for t in self.tasks if t is not self.task]
                self._refresh_deferred_product_reservations()
                self._prune_order_read_log_cohorts()
                self._prune_rescue_staffing_logs()
            if (
                not arrangement_deferred
                and self.tasks
                and self.tasks[0].type in [TaskTypes.SHIFT_ON]
            ):
                self.backup_plan_solver()
        except RunOrderMissed as e:
            # 漏单结束本次插拔；新订单使用正常读单流程，不保留失效时间。
            self.tasks[:] = [task for task in self.tasks if task is not self.task]
            self._queue_order_refresh(e.room)
            self.skip()
            self.back_to_infrastructure()
        except OrderReturnUnresolved:
            self.skip()
        except RunOrderConfirmationUnresolved as e:
            self._retain_run_order_restoration(failure=str(e))
            self.skip()
            self.back_to_infrastructure()
        except TrainingObservationError as e:
            self.task.mastery_observation_pending = True
            self._retain_failed_task(self.task, str(e), ["train"])
            self.skip()
            self.back_to_infrastructure()
        except MoodArrangementChanged:
            self.tasks[:] = [task for task in self.tasks if task is not self.task]
            self.planned = False
            self._refresh_deferred_product_reservations()
            self.back_to_infrastructure()
        except RoomArrangementDeferred as e:
            task = self.task
            attempts = (
                getattr(task, "arrangement_retry_count", 0)
                if getattr(task, "arrangement_retry_room", None) == e.room
                else 0
            ) + 1
            if not hasattr(task, "arrangement_retry_due_at"):
                task.arrangement_retry_due_at = task.time
            task.arrangement_retry_room = e.room
            task.arrangement_retry_count = attempts
            if not (
                inserting_order and getattr(task, "run_order_restore_pending", False)
            ):
                isolate_room = (
                    e.room in task.plan
                    and self._is_ordinary_facility_arrangement(task)
                    and (
                        len(task.plan) > 1
                        or getattr(task, "arrangement_failures", None)
                    )
                )
                self._retain_failed_task(
                    task,
                    str(e),
                    [e.room],
                    arrangement_room=e.room if isolate_room else None,
                )
                if e.submitted_training_slot is not None:
                    task.execution_failure["submitted_training_slot"] = (
                        e.submitted_training_slot
                    )
                if e.training_selection_wait is not None:
                    task.execution_failure["training_selection_wait"] = (
                        e.training_selection_wait
                    )
                if isolate_room:
                    self._set_arrangement_dispatch(task)
            self.skip()
            self.back_to_infrastructure()
        except ProductSwitchFailed as e:
            pending = (
                [self.task]
                if self.task.type != TaskTypes.SWITCH_PRODUCT
                else [
                    task
                    for task in self.tasks
                    if task.type == TaskTypes.SWITCH_PRODUCT
                    and task.meta_data.split(",", 1)[0] in e.rooms
                ]
            )
            for task in pending:
                self._retain_failed_task(task, str(e), e.rooms)
            self.skip()
        except GroupShiftBlocked as e:
            self._suspend_group_shift(
                self.task,
                e.groups,
                predecessors=e.predecessors,
                recovery_names=e.recovery_names,
            )
            if e.log_reason:
                logger.info("挂起原定于 %s 的换班，%s", self.task.time, e.log_reason)
            else:
                logger.debug(str(e))
            # Suspended arrangements must not occupy the dispatch queue or
            # prevent the returning groups from receiving their tasks.
            self.plan_metadata()
            self.skip()
        except ProductSwitchPriorityDeferred as e:
            for task in product_tasks or [self.task]:
                task.execution_retained = True
            self._protect_priority_tasks()
            logger.info(str(e))
            self.skip()
        except ProductSwitchDeferred as e:
            pending_ids = {id(task) for task in self.tasks}
            deferred_tasks = [
                task for task in product_tasks or [self.task] if id(task) in pending_ids
            ]
            for task in deferred_tasks:
                reason = e
                if task.type == TaskTypes.SWITCH_PRODUCT and e.room_deferrals:
                    room = task.meta_data.split(",", 1)[0]
                    reason = next(
                        (item for item in e.room_deferrals if room in item.rooms),
                        None,
                    )
                    if reason is None:
                        continue
                if reason.ready_at is not None:
                    task.time = max(task.time, reason.ready_at)
                    logger.info("%s，按实测进度等待至 %s", reason, reason.ready_at)
                else:
                    task.product_shift_waiting = True
                    if reason.dependencies:
                        task.product_shift_predecessors = reason.dependencies
                    self._retain_failed_task(
                        task,
                        str(reason),
                        reason.rooms
                        or tuple(task.plan)
                        or (task.meta_data.split(",", 1)[0],),
                        dependency=True,
                    )
            self._refresh_deferred_product_reservations()
            self.tasks.sort(
                key=lambda task: (
                    bool(getattr(task, "execution_failure", None)),
                    task.time,
                )
            )
            if self._unsubmitted_coordination(self.task):
                self._skip_during_handoff_wait()
            else:
                self.skip()
        except CreditShopIncomplete as e:
            self._retain_credit_shop_failure(self.task, e)
            self.skip()
        except FriendClueReceiptIncomplete as e:
            self._retain_clue_receipt_failure(self.task, e)
            self.skip()
        except (MowerExit, DeviceRecoveryError, SharedADBError) as error:
            self._fail_rescue_staffing_log(self.task, str(error))
            raise
        except Exception as e:
            save_exception(e)
            logger.exception(e)
            if (
                type(e) is ConnectionAbortedError
                or type(e) is AttributeError
                or type(e) is ConnectionError
            ):
                raise e
            else:
                pending = product_tasks or [self.task]
                for task in pending:
                    if inserting_order and getattr(
                        task, "run_order_restore_pending", False
                    ):
                        logger.warning("跑单插拔中断，原任务立即转为恢复原驻员")
                    elif getattr(task, "replacement_check", None):
                        self._retain_failed_task(
                            task, str(e), [task.replacement_check["room"]]
                        )
                    elif (
                        task.plan
                        or task.type == TaskTypes.SWITCH_PRODUCT
                        or task.type in MANUAL_TASK_TYPES
                    ) and any(queued is task for queued in self.tasks):
                        rooms = task.plan or (
                            [task.meta_data.split(",", 1)[0]]
                            if task.type == TaskTypes.SWITCH_PRODUCT
                            else []
                        )
                        self._retain_failed_task(task, str(e), rooms)
                    elif (
                        task.type == TaskTypes.REFRESH_TIME
                        and isinstance(e, RecognizeError)
                        and str(e) == ORDER_PAGE_ENTRY_FAILURE
                        and task.meta_data
                        and any(queued is task for queued in self.tasks)
                    ):
                        # 独立刷新与换班收尾的读单使用相同的失败保留规则。
                        self._retain_failed_task(task, str(e), [task.meta_data])
                    elif not task.plan:
                        self.error = True
                self.skip()
        finally:
            self._product_batch_active = False
            self._prune_rescue_staffing_logs()
        self.task = None
        if self._emergency_active() and not getattr(
            self, "_emergency_startup_pending", False
        ):
            self._emergency_tick(completed_task=completed_task)
        if completed_task is not None and (
            getattr(completed_task, "initial_fia", False)
            and not any(getattr(task, "initial_fia", False) for task in self.tasks)
            or not arrangement_deferred
            and (
                completed_task.type == TaskTypes.RE_ORDER
                or getattr(completed_task, "exhaust_support", False)
                and getattr(completed_task, "ordinary_coordination", False)
                or completed_task.type == TaskTypes.SELF_CORRECTION
                and completed_task.meta_data == "副表内存收敛"
            )
        ):
            # 延期或重启可能已消费切表时的空任务；完成边界补回规划责任。
            # 复用已到期的空任务，远期回班不能代替立即正常规划。
            self._ensure_ordinary_planning_wake()
            self.skip()
            return True

    def _plan_infra_tasks(self):
        if self._emergency_active():
            self._emergency_tick()
            self.planned = True
            # 队列无可派发任务时沿用轮末空闲唤醒，按可执行的复查时间提前。
            if self.find_next_task() is None:
                next_read = None
                if (
                    self._emergency_active()
                    and self._emergency_continuation_checkpoint() is None
                ):
                    next_read = self.emergency_state.get("next_read")
                return self.handle_error(idle_deadline=next_read)
            return True
        try:
            # 如果有任何type 则会最后修正
            if not self._initial_mood_read_pending() and not self.no_pending_task(1):
                self.skip(["planned", "todo_task", "collect_notification"])
            else:
                # 缓存过期才复核心情。缓存清零后 time_stamp 为空，会触发全量读取。
                if getattr(self, "defer_backup_plan_until_mood_read", False):
                    # 首次读取不生成主表纠错；副表确定后才按最终排班规划。
                    if not self._read_startup_moods():
                        # 跑单或训练换人进入临近窗口时，保留初始化门闸，
                        # 先让高优先级任务执行，下一轮继续剩余房间观测。
                        self.skip(["planned", "todo_task", "collect_notification"])
                        return True
                    self.defer_backup_plan_until_mood_read = False
                    if self._queue_initial_fia():
                        self.skip()
                        return True
                    self.backup_plan_solver()
                    self.queue_product_switches()
                    # 先执行副表差异、产物切换或扫描恢复出的训练室任务，
                    # 避免普通纠错覆盖这些任务的明确安排。
                    if not self.no_pending_task(1):
                        self.skip(["planned", "todo_task", "collect_notification"])
                        return True
                    # 初始化可能只排出远期回班，仍按各项待办的时间要求继续调度。
                    if self._reconcile_initial_staffing() and not self.no_pending_task(
                        1
                    ):
                        self.skip(["planned", "todo_task", "collect_notification"])
                        return True
                    mood_result = self.agent_get_mood(skip_dorm=True, read_rooms=False)
                else:
                    mood_result = self.agent_get_mood(skip_dorm=True)
                # 初始化完成后恢复正常规划。
                self.defer_backup_plan_until_mood_read = False
                if mood_result is not None:
                    self.skip(["planned", "todo_task", "collect_notification"])
                    return True
                self.run_order_solver()
                self.plan_solver()
        except OrderReturnUnresolved:
            return
        except (MowerExit, DeviceRecoveryError):
            raise
        except Exception as e:
            save_exception(e)
            logger.exception(e)
            if (
                type(e) is ConnectionAbortedError
                or type(e) is AttributeError
                or type(e) is ConnectionError
            ):
                raise e
            else:
                self.error = True
        self.planned = True

    def _run_infra_todos(self):
        if (
            (self.enable_party or getattr(config.conf, "should_run_mower_mall", False))
            and (
                self.last_clue is None
                or datetime.now() - self.last_clue > timedelta(hours=1)
            )
            and self.no_pending_task(3)
            and self._clue_flow_resume_time() is None
            and not (
                self.enable_party
                and any(
                    getattr(task, "clue_receipt_pending", False) for task in self.tasks
                )
            )
        ):
            clue_started_at = datetime.now()
            try:
                clue_result = (
                    self.clue_new() if self.enable_party else self._run_clue_shop()
                )
            except CreditShopIncomplete as e:
                task = SchedulerTask(time=clue_started_at, task_type=TaskTypes.CLUE)
                self.tasks.append(task)
                self._retain_credit_shop_failure(task, e)
                self.last_clue = datetime.now()
            except FriendClueReceiptIncomplete as e:
                task = SchedulerTask(time=clue_started_at, task_type=TaskTypes.CLUE)
                self.tasks.append(task)
                self._retain_clue_receipt_failure(task, e)
            else:
                if clue_result is not False:
                    self.last_clue = datetime.now()
        drone_room = self.drone_room
        pauses = getattr(self, "_routine_drone_pauses", {})
        pause = pauses.get(drone_room)
        if (
            drone_room is not None
            and drone_room not in self.op_data.run_order_rooms
            and not self._confirmed_empty_manufacture_room(drone_room)
            and (pause is None or pause.can_recheck())
            and (
                self.drone_time is None
                or self.drone_time
                < datetime.now() - timedelta(hours=config.conf.drone_interval)
            )
            and self.no_pending_task(2)
        ):
            if pause is not None:
                pause.checked_roster = pause.observed_roster
            self.drone(drone_room, routine=True)
            if drone_room not in pauses:
                self.drone_time = datetime.now()
                logger.info(f"记录本次无人机使用时间为:{self.drone_time}")
        if self.no_pending_task(2) and (
            self.reload_time is None
            or self.reload_time < datetime.now() - timedelta(hours=config.conf.maa_gap)
        ):
            self.reload()
            logger.info(f"记录本次补货时间为:{datetime.now()}")
        self.todo_task = True

    def _collect_infra_notification(self):
        if self.no_pending_task(1):
            if self.collect_recycling():
                return
            notification = detector.infra_notification(self.recog.img)
            if notification is None:
                self.sleep(1)
                notification = detector.infra_notification(self.recog.img)
            if notification is not None:
                self.tap(notification)
        self.collect_notification = True

    def translate_room(self, room):
        translations = {
            "room": lambda parts: f"B{parts[1]}0{parts[2]}",
            "dormitory": lambda parts: f"{parts[1]}层宿舍",
            "contact": lambda parts: "办公室",
            "central": lambda parts: "控制中枢",
            "factory": lambda parts: "加工站",
            "meeting": lambda parts: "会客室",
            "train": lambda parts: "训练室",
            "recycle": lambda parts: "回收站",
        }

        for keyword, translation_func in translations.items():
            if keyword in room:
                parts = room.split("_")
                return translation_func(parts)

        return room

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
                > datetime.now()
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
            id(task): failure
            for task, failure in self._run_order_restoration_failures()
        }
        restoration_observations = {
            room: (task, failure)
            for room, (task, failure) in getattr(
                self, "_run_order_restoration_observations", {}
            ).items()
            if current_failures.get(id(task)) is failure
            and room in self.op_data.plan
            and room in base_room_list
        }
        self._run_order_restoration_observations = restoration_observations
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
            now = datetime.now()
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
                isinstance(at, datetime) and datetime.now() - at < timedelta(hours=2.5)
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
                        self.last_train_mood_attempt = datetime.now()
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
            task.time <= datetime.now() + timedelta(minutes=1)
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

    def _log_arrangement(self, description, *, task=None, plan=None, log_group=None):
        """只读记录已有任务或尚未入队的安排，不参与规划或派发。"""
        agents = []
        if task is not None:
            snapshot = build_task_presentation(task, self.op_data)
            if not snapshot["title"]:
                snapshot["title"] = (
                    task.meta_data
                    if isinstance(task.meta_data, str) and task.meta_data
                    else task.display_name
                )
            header = f"{description}「{snapshot['title']}」，执行时间 {task.time}"
            if (
                not snapshot["rooms"]
                and isinstance(task.meta_data, str)
                and task.meta_data
                and not snapshot["targets"]
            ):
                if task.type == TaskTypes.SWITCH_PRODUCT:
                    room, target = parse_product_task_meta(task.meta_data)
                    product = (
                        MANUFACTURE_PRODUCTS[target].name
                        if target in MANUFACTURE_PRODUCTS
                        else TRADE_PRODUCTS[target].strategy_name
                    )
                    snapshot["targets"].append(
                        {
                            "id": room,
                            "label": f"{facility_label(room, self.op_data)} → {product}",
                        }
                    )
                elif task.meta_data not in snapshot["title"]:
                    if task.type == TaskTypes.WORKSHOP:
                        agents.append(task.meta_data)
                        header += f"，目标干员：[[operator:{task.meta_data}]]"
                    else:
                        header += f"，任务目标：{task.meta_data}"
        else:
            snapshot = {
                "title": description,
                "rooms": [
                    {
                        "id": room,
                        "label": facility_label(room, self.op_data),
                        "agents": list(agents),
                    }
                    for room, agents in plan.items()
                ],
                "backups": [],
                "targets": [],
                "actions": [],
            }
            header = description
        snapshot["header"] = header
        logger.info(
            format_task_log_message(snapshot, header),
            extra={"log_task": snapshot, "log_agents": agents, "log_group": log_group},
        )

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
            deadline = datetime.now() + timedelta(minutes=1)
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
        deadline = monotonic() + 45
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
                    monotonic() >= deadline or (not initial and not can_continue())
                ):
                    incomplete_reason = "达到扫描时间上限或临近任务"
                    return
                self.enter_room(room, max_attempts=1)
                self.turn_on_room_detail(room)
                for _ in range(4):
                    if self.find("confirm_blue") is not None:
                        break
                    if monotonic() >= deadline:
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
                if monotonic() >= deadline or (not initial and not can_continue()):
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
                observed_at = datetime.now()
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
                if full_card or page_index == 19 or monotonic() >= deadline:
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

    def _observed_group_return_plan(self):
        """完整在岗观测生成回班意图，实际组状态仍由任务确认提交。"""
        if self._initial_mood_read_pending() or self._emergency_frozen():
            return {}
        pending = [
            getattr(self, "task", None),
            *getattr(self, "tasks", []),
            *getattr(self, "waiting_group_shifts", []),
        ]
        if any(
            getattr(task, "group_shift_expected", {})
            or getattr(task, "backup_shift_active", False)
            or getattr(task, "dorm_recovery_restore", [])
            or task is not None
            and task.type == TaskTypes.FIAMMETTA
            and task.time <= datetime.now()
            for task in pending
        ):
            return {}
        protected_training = self._protected_facility_names()
        plan = {}
        for group, resting in self.op_data.group_shift_state.items():
            if not resting:
                continue
            members = [
                self.op_data.operators[name]
                for name in self.op_data.shift_group_members(group)
                if self.op_data.is_group_shift_anchor(self.op_data.operators[name])
                and name not in protected_training
            ]
            if not members or any(
                op.time_stamp is None
                or (op.current_room, op.current_index) != (op.room, op.index)
                for op in members
            ):
                continue
            anchor = next(
                (op for op in members if op.room not in ("train", "factory")), None
            )
            if anchor is None:
                training = {}
                for op in members:
                    if op.room == "train":
                        training.setdefault(
                            "train", ["Current"] * len(self.op_data.plan["train"])
                        )[op.index] = op.name
                self._suppress_train_correction(training)
                anchor = next(
                    (
                        self.op_data.operators[name]
                        for name in training.get("train", [])
                        if name != "Current"
                    ),
                    None,
                )
            if anchor is not None:
                plan.setdefault(
                    anchor.room, ["Current"] * len(self.op_data.plan[anchor.room])
                )[anchor.index] = anchor.name
        return plan

    def agent_get_mood(
        self,
        skip_dorm=False,
        force=False,
        *,
        read_rooms=True,
        return_plan=False,
        explicit_slots=(),
    ):
        """刷新缓存并生成纠偏计划。

        ``read_rooms=False`` 只使用已经缓存的干员位置和心情。副表切换使用
        这个模式在内存中收敛最终排班，禁止为了推导结果反复进入游戏房间。
        ``return_plan=True`` 返回差异而不把纠错任务塞进队列。
        ``explicit_slots`` 保留预演中已应用的副表显式驻员，优先于普通纠错。
        """
        if read_rooms:
            observations = getattr(self.op_data, "idle_dorm_release_observations", None)
            if (
                getattr(self.op_data, "idle_dorm_release_suspended", False)
                and observations is None
            ):
                # 旧运行状态没有暂停时的观测版本，从当前版本等待后续新观测。
                observations = dict(self.op_data.room_observations)
                self.op_data.idle_dorm_release_observations = observations
            if self._read_agent_mood() is False:
                return {} if return_plan else None
            if getattr(self.op_data, "idle_dorm_release_suspended", False) and any(
                revision != observations.get(room)
                for room, revision in self.op_data.room_observations.items()
            ):
                self.op_data.idle_dorm_release_suspended = False
                self.op_data.idle_dorm_release_observations = None
                self.op_data.refresh_idle_dorm_search(
                    reason="心情检测已取得新的房间观测"
                )
        if self._emergency_frozen():
            return {} if return_plan else None
        plan = self.op_data.plan
        fix_plan = {}
        for key in plan:
            need_fix = False
            _current_room = self.op_data.get_current_room(key, True)
            # 训练室读取固定两格；纠错只管理排班中明确配置的槽位。
            for idx, name in enumerate(_current_room[: len(plan[key])]):
                slot = plan[key][idx]
                owner = self.op_data.operators.get(slot.agent)
                replacements = (
                    owner.replacement if owner is not None else slot.replacement
                )
                if (key.startswith("dorm")) and plan[key][idx].agent == "Free":
                    # 动态床位允许空着；补床由需要休息的候选触发。
                    continue
                # 如果是空房间
                if name == "":
                    if not need_fix:
                        fix_plan[key] = ["Current"] * len(plan[key])
                        need_fix = True
                    fix_plan[key][idx] = plan[key][idx].agent
                    continue
                # 随意人员则跳过
                if plan[key][idx].agent == "Free":
                    continue
                if not (
                    name == plan[key][idx].agent
                    or (
                        (name in replacements and name not in TRADE_ORDER_AGENTS)
                        and len(replacements) > 0
                    )
                ):
                    if not need_fix:
                        fix_plan[key] = ["Current"] * len(plan[key])
                        need_fix = True
                    fix_plan[key][idx] = plan[key][idx].agent
        # 最后如果有任何高效组心情没有记录 或者高效组在宿舍
        # 宿舍绑组成员由组状态纠错处理；下班期间离开固定位置是正常状态。
        if (
            not config.conf.mastery_enabled
            and getattr(self, "train_room_state", None) is not None
        ):
            self.train_room_state = None
        protected_training = self._protected_facility_names()
        miss_list = {
            k: v
            for k, v in self.op_data.operators.items()
            if v.not_valid()
            # 列表预估已确认低心情时，不能按默认 24 将恢复成员清退回岗。
            and not (
                v.is_resting()
                and (mood := dorm_candidate_mood(self.op_data, k)) is not None
                and mood < v.upper_limit
            )
            and not (v.group and v.room.startswith("dorm"))
            and not v.multi_group
            and not self.op_data.is_standby(k)
            and k not in protected_training
        }
        if len(miss_list.keys()) > 0:
            # 替换到他应该的位置
            logger.debug(f"高效组心情没有记录{str(miss_list)}")
            for key in miss_list:
                _agent = miss_list[key]
                if (
                    _agent.group != ""
                    and self.op_data.group_is_resting(_agent.group)
                    and (
                        _agent.workaholic
                        or self.op_data.rest_mood_complete(key)
                        or _agent.time_stamp is not None
                        and (
                            _agent.current_mood() >= _agent.upper_limit
                            or not getattr(
                                self.op_data, "mood_calculation_enabled", False
                            )
                            and _agent.mood >= _agent.upper_limit
                        )
                    )
                ):
                    logger.debug(f"跳过检查{_agent}")
                    continue
                elif (
                    _agent.group
                    and self.op_data.is_group_shift_anchor(_agent)
                    and (_agent.current_room, _agent.current_index)
                    != (_agent.room, _agent.index)
                ):
                    # 原位重读只核对该成员，实际回岗才补齐组内回班安排。
                    _add_group_to_fix_plan(fix_plan, self.op_data, _agent.group)
                if _agent.room not in fix_plan.keys():
                    fix_plan[_agent.room] = ["Current"] * len(
                        self.op_data.plan[_agent.room]
                    )
                fix_plan[_agent.room][_agent.index] = key
                # 如果是错位：
                if (
                    _agent.current_index != -1 and _agent.current_index != _agent.index
                ) or (_agent.current_room != "" and _agent.room != _agent.current_room):
                    moved_room = _agent.current_room
                    moved_index = _agent.current_index
                    # 真实位置可能在未配置的训练室；只恢复排班明确管理的原槽位。
                    moved_slots = self.op_data.plan.get(moved_room, [])
                    if 0 <= moved_index < len(moved_slots):
                        fix_plan.setdefault(moved_room, ["Current"] * len(moved_slots))[
                            moved_index
                        ] = moved_slots[moved_index].agent
        from arknights_mower.utils.resting_correction import (
            covered_recovery_members,
            off_duty_full_recovery_members,
        )

        intentional_resting_groups = {
            self.op_data.operators[name].group
            for name in covered_recovery_members(self.op_data)
        }
        # 副表明确部分离岗后，同组仍有人在岗不等于需要提前召回恢复成员。
        for g in self.op_data.groups:
            if g in intentional_resting_groups:
                continue
            g_agents = [
                name
                for name in self.op_data.groups[g]
                if not self.op_data.operators[name].room.startswith("dorm")
                and not self.op_data.operators[name].multi_group
                and not self.op_data.operators[name].workaholic
                and not self.op_data._can_standby(self.op_data.operators[name])
            ]
            is_any_working = next(
                (
                    x
                    for x in g_agents
                    if self.op_data.operators[x].current_room != ""
                    and not self.op_data.operators[x].is_resting()
                ),
                None,
            )
            if is_any_working is not None:
                # 确保所有人同时在上班
                is_any_resting = next(
                    (
                        x
                        for x in g_agents
                        if self.op_data.operators[x].current_room == ""
                        or self.op_data.operators[x].is_resting()
                    ),
                    None,
                )
                if is_any_resting is not None:
                    # 生成纠错任务
                    for x in g_agents:
                        if (
                            self.op_data.operators[x].current_room == ""
                            or self.op_data.operators[x].is_resting()
                        ):
                            room = self.op_data.operators[x].room
                            if room not in fix_plan:
                                fix_plan[room] = ["Current"] * len(plan[room])
                            fix_plan[room][self.op_data.operators[x].index] = x
        if len(fix_plan.keys()) > 0:
            # 不能在房间里安排同一个人 如果有重复则换成Free
            remove_keys = []
            logger.debug(f"Fix_plan {str(fix_plan)}")
            for key in fix_plan:
                if "dormitory" in key:
                    # 如果宿舍差Free干员  则跳过
                    if (
                        next(
                            (e for e in fix_plan[key] if e not in ["Free", "Current"]),
                            None,
                        )
                        is None
                        and skip_dorm
                    ):
                        remove_keys.append(key)
                        continue
            if len(remove_keys) > 0:
                for item in remove_keys:
                    del fix_plan[item]
            # 训练室受专精管理或受保护时不参与纠错——弹掉 fix_plan 里的 train 项
            # （受保护时发节流提醒邮件）。fix_plan 拿 op_data 缓存比对静态计划，专精
            # 活跃/受保护时缓存与计划必然错位，不弹会每轮生成训练室纠错（反复进出）。
            self._suppress_train_correction(fix_plan)
            # Prefer replacements after all correction passes; if none are available,
            # retain the original correction's recall instead of blocking it.
            from arknights_mower.utils.resting_correction import (
                prefer_resting_replacements,
            )

            for room, index in explicit_slots:
                if room in fix_plan and 0 <= index < len(fix_plan[room]):
                    fix_plan[room][index] = "Current"
            prefer_resting_replacements(self.op_data, fix_plan, _is_mastery_busy)
            # 整组回班可能补入训练位，仍须经过相同的专精保护。
            self._suppress_train_correction(fix_plan)
        from arknights_mower.utils.resting_correction import (
            correct_group_dorms,
            suppress_completed_dorm_returns,
        )

        if read_rooms and not return_plan:
            _merge_plan_overlay(
                fix_plan, self._observed_group_return_plan(), self.op_data
            )
        if self.op_data.has_dorm_groups():
            correct_group_dorms(self.op_data, fix_plan, _is_mastery_busy)
        if read_rooms:
            from arknights_mower.utils.resting_correction import (
                reconsider_low_mood_replacements,
            )

            reconsider_low_mood_replacements(self.op_data, fix_plan, _is_mastery_busy)
        suppress_completed_dorm_returns(self.op_data, fix_plan)
        departed = (
            covered_recovery_members(self.op_data)
            | off_duty_full_recovery_members(self.op_data)
        ) - protected_training
        # 固定宿管位上的恢复成员也必须先迁入合法床位，不能在纠错中丢失。
        displaced_recovery = {
            name
            for name, op in self.op_data.operators.items()
            if op.is_high()
            and op.is_resting()
            and not op.room.startswith("dorm")
            and not op.workaholic
            and name not in protected_training
            and self.op_data.get_dorm_by_name(name)[1] is None
            and (mood := dorm_candidate_mood(self.op_data, name)) is not None
            and mood < op.upper_limit
            and fix_plan.get(op.current_room, [])[
                op.current_index : op.current_index + 1
            ]
            not in ([], ["Current"], [name])
        }
        departed.update(displaced_recovery)
        # 组内部分显式下班不授权纠错召回仍在恢复的成员。
        for room, row in fix_plan.items():
            for index, name in enumerate(row):
                if name in departed and not room.startswith("dorm"):
                    row[index] = "Current"
        recovery_plan = copy.deepcopy(fix_plan)
        if self._complete_departed_recovery(
            recovery_plan, departed, reserved_slots=explicit_slots
        ):
            fix_plan = recovery_plan
        else:
            for name in displaced_recovery:
                op = self.op_data.operators[name]
                fix_plan[op.current_room][op.current_index] = "Current"
        explicit = {}
        for room, index in explicit_slots:
            if room in plan and 0 <= index < len(plan[room]):
                current = self.op_data.get_current_operator(room, index)
                explicit.setdefault(room, ["Current"] * len(plan[room]))[index] = (
                    current.name if current else "Free"
                )
        _merge_shift_transition(fix_plan, explicit, self.op_data)
        # 先移除仍在等待恢复的回班动作，再由剩余意图解析共享宿舍岗位。
        self._suppress_retained_arrangements(fix_plan)
        changed_plan = copy.deepcopy(fix_plan)
        for room, names in changed_plan.items():
            for index, name in enumerate(names):
                current = self.op_data.get_current_operator(room, index)
                if current is not None and current.name == name:
                    names[index] = "Current"
        if not self.op_data.normalize_shared_arrangement(
            fix_plan,
            transitions=self.op_data.arrangement_group_transitions(changed_plan),
            explicit_slots=explicit_slots,
            excluded_names=self._protected_facility_names(),
            excluded_replacements=self._protected_facility_names(
                include_configured=False
            ),
        ):
            logger.debug("多绑组纠错替班暂不可用，保留当前安排")
            return {} if return_plan else None
        self._suppress_train_correction(fix_plan)
        self._suppress_retained_arrangements(fix_plan)
        if return_plan:
            return fix_plan
        if len(fix_plan.keys()) > 0:
            # 如果5分钟之内有任务则跳过心情读取
            next_task = self.find_next_task()
            next_shift_off = self.find_next_task(task_type=TaskTypes.SHIFT_OFF)
            second = (
                0
                if next_task is None
                else (next_task.time - datetime.now()).total_seconds()
            )
            # 如果下个任务的操作时间超过下个任务，则跳过
            shift_off_blocks = next_shift_off is not None and not (
                force and next_shift_off is self.task
            )
            if (
                not force
                and next_task is not None
                and len(fix_plan.keys()) * 45 > second
            ) or shift_off_blocks:
                logger.info("有未完成的任务，跳过纠错")
                self.skip()
                return
            else:
                correction = SchedulerTask(
                    task_plan=fix_plan, task_type=TaskTypes.SELF_CORRECTION
                )
                correction.derived_correction = True
                correction.initial_staffing = getattr(
                    self, "_initial_staffing_pending", False
                )
                correction.correction_skip_dorm = skip_dorm
                current_task = getattr(self, "task", None)
                duplicate = next(
                    (
                        task
                        for task in self.tasks
                        if task is not current_task
                        and task.type == TaskTypes.SELF_CORRECTION
                        and task.plan == fix_plan
                    ),
                    None,
                )
                if duplicate is not None:
                    logger.info("已存在相同纠错任务，跳过重复生成")
                    return "self_correction"
                self.tasks.append(correction)
                self._log_arrangement("已生成任务", task=correction)
                return "self_correction"

    def _train_mastery_active(self) -> bool:
        """训练室是否受专精管理：自动专精生效，且 DB 有 active 计划或队列有专精任务。

        队列重启后可能没补回来，DB 为准；队列补队覆盖「idle 计划即将排」的竞态窗口。
        """
        if not config.conf.mastery_enabled:
            return False
        try:
            from arknights_mower.utils.mastery_db import get_active_plan

            if get_active_plan() is not None:
                return True
        except Exception:
            pass
        return any(
            task.type in (TaskTypes.SKILL_UPGRADE, TaskTypes.SWAP_SUPPORT)
            for task in self.tasks
        )

    def _train_protected(self) -> bool:
        """复用可靠的空闲保护深读；缺少当前观察时按协助位保守保护。"""
        if not config.conf.mastery_enabled:
            return False
        state = getattr(self, "train_room_state", None)
        # 空闲房间的保护结论来自本次可靠的两槽读取和技能深读。此时不能再用
        # op_data 中的旧协助位推断保护，否则专精已结束仍会把训练位锁作替班。
        if (
            getattr(state, "state", None) == "empty"
            and getattr(state, "slots_read", False) is True
            and getattr(state, "slots_reliable", False) is True
            and getattr(state, "read_failed", False) is not True
            and self._training_observation_matches(state)
        ):
            return getattr(state, "protected", False) is True
        return self.op_data.get_train_support() in ("逻各斯", "艾丽妮")

    def _training_observation_matches(self, state) -> bool:
        """两槽观察必须仍对应实际缓存，换人后的旧空闲观察不能继续放行。"""
        observed = (
            getattr(state, "support_slot", ""),
            getattr(state, "train_slot", ""),
        )
        occupants = [
            op for op in self.op_data.operators.values() if op.current_room == "train"
        ]
        return len(occupants) == sum(bool(name) for name in observed) and all(
            op.current_index in (0, 1) and observed[op.current_index] == op.name
            for op in occupants
        )

    def _training_replacement_allowed(self, operator) -> bool:
        """可靠观察允许未被专精接管的训练室岗位参与普通替班。"""
        if operator.current_room != "train":
            return False
        if any(
            slot.agent == operator.name for slot in self.op_data.plan.get("train", [])
        ):
            return False
        state = getattr(self, "train_room_state", None)
        if not (
            config.conf.mastery_enabled
            and getattr(state, "state", None)
            in ("empty", "training", "waiting_collect")
            and getattr(state, "slots_read", False) is True
            and getattr(state, "slots_reliable", False) is True
            and getattr(state, "read_failed", False) is not True
            and operator.current_index not in self._protected_training_slots()
            and self._training_observation_matches(state)
        ):
            return False
        return True

    def _suppress_train_correction(self, fix_plan: dict) -> None:
        """纠错使用统一训练室保护范围。"""
        if "train" in fix_plan and not config.conf.mastery_enabled:
            self.train_room_state = None
        if self._suppress_facility_arrangement(fix_plan):
            self._notify_train_correction_skipped()

    def _evaluate_backup_selection(self, data=None):
        """副表条件和驻员过滤共用当前训练室保护判断。"""
        if data is None:
            data = self.op_data
        data.training_scheduling_protected = bool(self._protected_training_slots())
        return data.evaluate_backup_selection()

    def _protected_training_slots(self):
        """专精接管的岗位不参与普通排班；开启跟随时保留协助位。"""
        if not config.conf.mastery_enabled:
            return set()
        state = getattr(self, "train_room_state", None)
        protected = (
            self._train_mastery_active()
            or self._train_protected()
            or any(
                getattr(state, field, False) is True
                for field in (
                    "locked",
                    "protected",
                    "read_failed",
                    "amiya_form_waiting",
                )
            )
            or getattr(state, "slots_read", False) is True
            and getattr(state, "slots_reliable", False) is not True
        )
        if not protected:
            return set()
        if getattr(state, "amiya_form_waiting", False) is True:
            return {0, 1}
        return {1} if config.conf.assistant_follows_schedule else {0, 1}

    def _protected_training_names(self, *, include_configured=True):
        """换班可排除配置岗位成员；替班禁用只取实际训练室驻员。"""
        slots = self._protected_training_slots()
        return {
            op.name
            for op in self.op_data.operators.values()
            if op.current_room == "train"
            and op.current_index in slots
            or include_configured
            and op.room == "train"
            and op.index in slots
        }

    def _protected_facility_names(self, *, include_configured=True):
        """返回训练室及本轮停用回收站在对应判断中的保护名单。"""
        names = self._protected_training_names(include_configured=include_configured)
        if getattr(self, "_recycle_unavailable", False) is True:
            names.update(
                op.name
                for op in self.op_data.operators.values()
                if op.room == "recycle" or op.current_room == "recycle"
            )
        return names

    def _disable_recycling(self):
        """一级回收站的两人安排只告警一次，本轮运行不再操作该设施。"""
        if getattr(self, "_recycle_unavailable", False) is True:
            return
        self._recycle_unavailable = True
        logger.warning(
            "一级回收站仅有一个岗位，但排班配置了两名干员；"
            "本轮运行跳过回收站的读取、收取和换人，其他设施继续调度。"
            "请将回收站排班改为一人或升级设施，重新启动后再检查。"
        )

    def _suppress_facility_arrangement(self, plan: dict) -> bool:
        """排除受保护设施及相关驻员，保留其他房间的安排。"""
        notify_training = self._suppress_train_arrangement(plan)
        if (
            getattr(self.op_data, "recycle_capacity", 2) == 1
            and len(plan.get("recycle", ())) > 1
        ):
            self._disable_recycling()
        if getattr(self, "_recycle_unavailable", False) is not True:
            return notify_training
        plan.pop("recycle", None)
        protected = self._protected_facility_names(include_configured=False)
        for room, names in list(plan.items()):
            for index, name in enumerate(names):
                actual = self.op_data.get_current_operator(room, index)
                if name in protected or actual is not None and actual.name in protected:
                    names[index] = "Current"
            if all(name == "Current" for name in names):
                del plan[room]
        return notify_training

    def _suppress_train_arrangement(
        self, fix_plan: dict, *, rescue_staffing=False
    ) -> bool:
        """排除被接管的训练岗位与实际驻员，其他岗位继续换班。"""
        slots = self._protected_training_slots()
        if not slots:
            return False
        protected = self._protected_training_names(include_configured=False)
        removed = "train" in fix_plan and slots == {0, 1}
        for room, names in list(fix_plan.items()):
            changed = False
            for index, name in enumerate(names):
                actual = self.op_data.get_current_operator(room, index)
                if (
                    room == "train"
                    and index in slots
                    or name in protected
                    or actual is not None
                    and actual.name in protected
                ):
                    if (
                        rescue_staffing
                        and name != "Current"
                        and (actual is None or actual.name != name)
                    ):
                        self._emergency_record_training_recheck(room, index, name)
                    names[index] = "Current"
                    changed = True
            if changed and all(name == "Current" for name in names):
                del fix_plan[room]
        return (
            removed
            and not self._train_mastery_active()
            and (
                self._train_protected()
                or getattr(getattr(self, "train_room_state", None), "protected", False)
                is True
            )
        )

    def _notify_train_correction_skipped(self) -> None:
        """训练室受保护导致纠错跳过 → 发节流提醒邮件（⑤ protected，key=协助位:训练位）。

        复用 ⑤ 类型与其 key 约定（铁律 8 通知共 8 类）；与 mastery_reader 的
        _notify_protected（mower 无法开始训练）同 key 去重——同一受保护组合至多一封。
        """
        from arknights_mower.utils.email import send_message
        from arknights_mower.utils.mastery_db import should_notify

        current = self.op_data.get_current_room("train", True)
        support = current[0] if current and current[0] else "未知"
        train_slot = current[1] if current and len(current) > 1 and current[1] else "空"
        key = f"{support}:{train_slot}"
        if should_notify("protected", key):
            msg = (
                f"训练室受保护（协助位 {support}，训练位 {train_slot}），"
                "为保留当前训练位干员的专精减半效果，排班纠错已跳过该训练室。"
                "如需更换训练位干员，请先确认放弃减半效果，再手动清空训练室协助位的减半干员；"
                "mower 下次进入训练室确认保护解除后恢复换人。"
            )
            send_message(msg, subject="训练室受保护，已跳过排班纠错", level="WARNING")

    def _find_workshop_recipe(self, tab, candidates, *, ranked, reject, can_scan):
        """扫描当前页签；有优先级时记住候补所在页，返回前重新确认。"""
        active = dict.fromkeys(candidates)
        observed = {}
        previous = None
        page = 0

        def scroll():
            self.swipe_noinertia(
                (0.5 * self.recog.w, 0.9 * self.recog.h), (0, -700), interval=1
            )

        def visible_recipes(rows):
            visible = {}
            for name, box, valid in rows:
                if name not in active:
                    continue
                if valid:
                    visible[name] = box
                    if not ranked:
                        break
                else:
                    reject(name)
                    del active[name]
                    observed.pop(name, None)
                    visible.pop(name, None)
            return visible

        while active and can_scan():
            rows = self.item_list()
            visible = visible_recipes(rows)
            if visible and not ranked:
                return next(iter(visible.items()))
            for name in visible:
                observed.setdefault(name, page)

            preferred = next(iter(active), None)
            if preferred in visible:
                return preferred, visible[preferred]
            names = tuple(name for name, _, _ in rows)
            logger.debug(f"[workshop-scan] tab={tab} page={page} current_scan={names}")
            if not active or preferred in observed or names == previous:
                break
            previous = names
            scroll()
            page += 1

        target = next((name for name in active if name in observed), None)
        if target is None or not can_scan():
            return None
        if target in visible:
            return target, visible[target]

        # 只保存页码。返回候补所在页后，以当前画面确认名称、可用状态和点击位置。
        self.tap(scale_point(self.recog, FORMULA_TABS["芯片"]), interval=0.2)
        self.tap(scale_point(self.recog, FORMULA_TABS[tab]), interval=0.2)
        for _ in range(observed[target]):
            if not can_scan():
                return None
            scroll()
        if can_scan():
            visible = visible_recipes(self.item_list())
            for name in active:
                if name in visible:
                    return name, visible[name]
        return None

    def generate_product(self, agent: str, *, task=None, snapshot=None):
        """
        Process materials in a factory with specified operators
        Args:
            agent: List of operators that need two production cycles
        """

        from arknights_mower.utils.workshop_automation import (
            restore_if_no_plans,
            workshop_task_snapshot,
        )
        from arknights_mower.utils.workshop_config import workshop_lock
        from arknights_mower.utils.workshop_limits import (
            batch_delta,
            batch_limit,
            blocked_workshop_recipes,
            deer_batch_limit,
            deer_recipe_ready,
            recipe_quantities,
            reject_workshop_recipe,
            workshop_candidate_mood,
        )
        from arknights_mower.utils.workshop_mood import mood_cost, operator_mood_rules

        try:
            if snapshot is None:
                snapshot = workshop_task_snapshot(task)
            if snapshot is None or not snapshot.is_current():
                return
            settings = snapshot.settings
            is_9colored = agent == "九色鹿"
            deer_page_changed = object()

            def deer_gap():
                for attempt in range(3):
                    if attempt:
                        self.sleep()
                        self.recog.update()
                        if self.factory_scene() != Scene.FACTORY_DASHBOARD:
                            return deer_page_changed
                    causality = self.digit_reader.get_deer_causality(self.recog.gray)
                    if causality is not None:
                        return 40 - causality
                logger.error("九色鹿因果数字模板匹配失败，停止加工")
                return None

            operator_setting = next((s for s in settings if s.operator == agent), None)
            if operator_setting is None:
                logger.info(f"当前干员{agent}不在加工站配置中")
                return
            manual_selection = operator_setting.source == "manual" and not is_9colored
            from arknights_mower.utils.workshop_recipes import manual_elite_recipe_order
            from arknights_mower.utils.workshop_recommendation import (
                scope_workshop_items,
            )

            item_list = scope_workshop_items(
                agent, operator_setting.items, workshop_formula
            )
            if not item_list:
                logger.info(f"{agent}没有符合材料范围的加工配置，跳过")
                return
            operator = self.op_data.operators[agent]
            mood = workshop_candidate_mood(self.op_data, agent)
            mood_budget = max(0, min(24, mood)) if mood is not None else 0
            if mood_budget < 1:
                logger.info(f"{agent}心情不足1点，跳过加工任务")
                return
            if getattr(self.op_data, "mood_calculation_enabled", False):
                # 卡片下界只收紧预测，不写入房间实读或刷新观测时间。
                self.op_data.mood_model.moods[agent] = mood_budget
                self.op_data.mood_model.revision += 1
            restore_if_no_plans()
            if not snapshot.is_current():
                return
            mood_rules, mood_rules_known = operator_mood_rules(
                agent,
                assume_maximum=getattr(self.op_data, "mood_calculation_enabled", False),
            )
            unknown_cnt = 0
            inventory_data = get_inventory_counts()
            seen = set()
            group = defaultdict(dict)
            recipe_moods = {}
            for item in item_list:
                for name in item.item_names:
                    if name in seen:
                        logger.warning(
                            f"当前干员{agent}的加工站配置中存在重复材料{item.item_names}，以第一个设置为准"
                        )
                        continue
                    seen.add(name)
                    metadata = workshop_formula[name]
                    if is_9colored and metadata["apCost"] > 4:
                        logger.warning("跳过心情大于4消耗的材料")
                    else:
                        group[metadata["tab"]][name] = item
                        recipe_moods[name] = mood_cost(
                            name, metadata, mood_rules, mood_rules_known
                        )
            blocked_materials = set()
            gap = None

            def available_queue():
                rejected = blocked_workshop_recipes(inventory_data)
                queue = deque()
                for tab, entries in group.items():
                    eligible = {
                        name: setting
                        for name, setting in entries.items()
                        if name not in blocked_materials
                        and name not in rejected
                        and (
                            not is_9colored
                            or gap is None
                            or deer_recipe_ready(workshop_formula[name], gap)
                        )
                        and recipe_moods[name] <= mood_budget
                        and batch_limit(
                            name,
                            workshop_formula[name],
                            setting,
                            inventory_data,
                            operator=agent,
                        )
                        > 0
                    }
                    if not eligible:
                        continue
                    if is_9colored:
                        queue.append((tab, (next(iter(eligible)),)))
                        break
                    if manual_selection and tab == "精英材料":
                        eligible = tuple(
                            manual_elite_recipe_order(
                                eligible, workshop_formula, inventory_data
                            )
                        )
                    queue.append((tab, eligible))
                return queue

            tab_queue = available_queue()
            reset_scan = True
            if not tab_queue:
                logger.info(
                    f"{agent}当前心情{mood_budget:.2f}，没有可加工材料，跳过加工"
                )
                return
            tab_pos = {
                name: scale_point(self.recog, point)
                for name, point in FORMULA_TABS.items()
            }
            current_material = None
            current_name = None
            tasks = ["enter", "select", "process"]
            inf_material = "基建材料"
            deadline = datetime.now() + timedelta(minutes=5)

            def can_scan():
                return snapshot.is_current() and datetime.now() <= deadline

            def selection_log(name):
                quantities = recipe_quantities(name, workshop_formula[name])
                return {
                    "log_room": "factory",
                    "log_event": {
                        "type": "workshop-material",
                        "name": name,
                        "item": quantities[0] if quantities else name,
                    },
                }

            def reject_visible_recipe(name):
                reject_workshop_recipe(name, inventory_data)
                blocked_materials.add(name)
                logger.info(f"检测到{name}不满足条件，跳过", extra=selection_log(name))

            while tasks:
                if not snapshot.is_current():
                    break
                if datetime.now() > deadline:
                    raise Exception("循环运行时间超过 5 分钟，可能卡死")
                scene = self.factory_scene()
                if tasks[0] == "open_formula" and scene in (
                    Scene.FACTORY_ROOM,
                    Scene.INFRA_MAIN,
                ):
                    tasks[0] = "select"
                if scene == Scene.UNKNOWN:
                    unknown_cnt += 1
                    if unknown_cnt > 5:
                        unknown_cnt = 0
                        self.back_to_infrastructure()
                        self.enter_room("factory")
                        if tasks[0] == "open_formula":
                            tasks[0] = "select"
                    else:
                        self.sleep()
                elif scene == Scene.CONNECTING:
                    self.sleep()
                elif self.find("arrange_check_in") or self.find(
                    "arrange_check_in_small"
                ):
                    self.tap(scale_point(self.recog, CONFIRM_OPERATOR), interval=0.5)
                elif scene == Scene.FACTORY_DASHBOARD:
                    if tasks[0] == "enter":
                        if is_9colored:
                            observed_gap = deer_gap()
                            if observed_gap is deer_page_changed:
                                continue
                            gap = observed_gap
                            if gap is None:
                                return
                            logger.debug(f"初次记录九色鹿技能差值{gap}")
                        del tasks[0]
                    elif tasks[0] == "select":
                        if is_9colored:
                            observed_gap = deer_gap()
                            if observed_gap is deer_page_changed:
                                continue
                            gap = observed_gap
                            if gap is None:
                                return
                            tab_queue = available_queue()
                            if not tab_queue:
                                logger.info(
                                    "九色鹿当前因果阶段没有可加工材料，结束加工"
                                )
                                break
                        self.tap(scale_point(self.recog, OPEN_FORMULA), interval=0.5)
                        tasks[0] = "open_formula"
                    elif tasks[0] == "open_formula":
                        # 点击后迟到的工作台帧只继续现有观察，不重复输入或读因果。
                        pass
                    else:
                        add_btn = (self.recog.w * 0.84, self.recog.h * 0.4)
                        inventory_data = get_inventory_counts()
                        batch_count = batch_limit(
                            current_name,
                            current_material,
                            group[current_material["tab"]][current_name],
                            inventory_data,
                            operator=agent,
                        )
                        if batch_count == 0:
                            tasks.insert(0, "select")
                            tab_queue = available_queue()
                            reset_scan = True
                            continue
                        ap_cost = current_material["apCost"]
                        material_tab = current_material["tab"]
                        per_craft_mood = recipe_moods[current_name]
                        batch_count = min(
                            batch_count, int(mood_budget // per_craft_mood)
                        )
                        if batch_count == 0:
                            blocked_materials.add(current_name)
                            tasks.insert(0, "select")
                            tab_queue = available_queue()
                            reset_scan = True
                            continue
                        is_crit = ap_cost == 4 and material_tab == "精英材料"
                        if is_9colored:
                            mood = (
                                mood_budget
                                if getattr(
                                    self.op_data, "mood_calculation_enabled", False
                                )
                                else self.op_data.operators[agent].mood
                            )
                            observed_gap = deer_gap()
                            if observed_gap is deer_page_changed:
                                continue
                            gap = observed_gap
                            if gap is None:
                                return
                            logger.debug(f"九色鹿技能差值{gap}")
                            if gap > 40:
                                logger.error("识别九色鹿阈值出错拉!任务停止")
                                return
                            if 0 <= gap < 5:
                                if mood >= 4:
                                    if not is_crit:
                                        tasks.insert(0, "select")
                                        tab_queue = available_queue()
                                        reset_scan = True
                                        logger.info(
                                            "检测到九色鹿即将暴击，即将切换成暴击用材料"
                                        )
                                        continue
                                else:
                                    logger.info("暴击心情不足，任务结束")
                                    tasks = []
                                    continue
                            if gap >= 5:
                                if is_crit:
                                    tasks.insert(0, "select")
                                    tab_queue = available_queue()
                                    reset_scan = True
                                    logger.info("切换成垫刀材料")
                                    continue
                            batch_count = (
                                1
                                if is_crit
                                else min(batch_count, deer_batch_limit(gap, ap_cost))
                            )
                        produce_btn = (self.recog.w * 0.88, self.recog.h * 0.88)
                        batch_count = int(batch_count)
                        output, _, costs = recipe_quantities(
                            current_name, current_material
                        )
                        product = {"name": current_name, "item": output}
                        logger.info(
                            f"[[operator:{agent}]]加工{current_name}：库存{inventory_data[output]}，"
                            f"上限{group[material_tab][current_name].self_upper_limit}，"
                            f"本批最多{batch_count}次",
                            extra={
                                "log_room": "factory",
                                "log_agents": [agent],
                                "log_event": {"type": "workshop-material", **product},
                            },
                        )
                        # The selected formula starts at one, as in the deer logic.
                        # Never use MAX: mood can allow more than the stock deficit.
                        for _ in range(batch_count - 1):
                            self.tap(add_btn, interval=0.1)
                        warning = self.find("factory_warning")
                        valid = self.item_valid()
                        if warning or not valid:
                            if not valid and not warning:
                                # Retain the rejection across workers with the same stock.
                                reject_workshop_recipe(current_name, inventory_data)
                                blocked_materials.add(current_name)
                                tasks.insert(0, "select")
                                tab_queue = available_queue()
                                reset_scan = True
                                logger.info("检测到当前材料用完，切换其他材料")
                                continue
                            tasks = []
                            logger.info("检测到干员心情见底或材料不足，任务结束")
                            if not getattr(
                                self.op_data, "mood_calculation_enabled", False
                            ):
                                self.op_data.operators[agent].mood = 0
                                self.op_data.operators[
                                    agent
                                ].time_stamp = datetime.now()
                                self.op_data.operators[agent].mood_is_prediction = True
                            continue
                        batches = batch_count
                        mood_event_id = str(uuid4())
                        mood_delta = {agent: -batches * per_craft_mood}
                        submission_attempted = False
                        try:
                            # Only submission holds the config lock; result reads don't.
                            with workshop_lock:
                                if not snapshot.is_current():
                                    break
                                if getattr(
                                    self.op_data, "mood_calculation_enabled", False
                                ):
                                    self.op_data.mood_model.begin_event(
                                        mood_event_id, mood_delta
                                    )
                                    if save_current_state() is False:
                                        self.op_data.mood_model.pending_events.pop(
                                            mood_event_id, None
                                        )
                                        raise RuntimeError(
                                            "加工前无法保存心情事件，取消本次提交"
                                        )
                                submission_attempted = True
                                self.tap(produce_btn, interval=2)
                            for _ in range(11):
                                if (
                                    self.factory_scene()
                                    == Scene.FACTORY_PRODUCT_COLLECT
                                ):
                                    break
                                self.sleep()
                            else:
                                raise ValueError("未确认加工完成")
                            self.recog.save_screencap("workshop")
                            delta = batch_delta(
                                current_name, current_material, batches, operator=agent
                            )
                            apply_workshop_inventory(delta)
                            if getattr(self.op_data, "mood_calculation_enabled", False):
                                self.op_data.mood_model.event(mood_event_id, mood_delta)
                                # 固定成本给出保守预测；条件减耗与返还留待正常读房校准。
                                save_current_state()
                        except Exception:
                            if submission_attempted:
                                uncertain = [output, *costs]
                                if current_material.get("goldCost"):
                                    uncertain.append("龙门币")
                                invalidate_workshop_inventory(
                                    uncertain, keep_last_confirmed=True
                                )
                                send_message(
                                    f"{agent}加工{current_name}后未能确认加工完成，"
                                    "已暂停相关材料的加工，请重新读取仓库。",
                                    subject="材料加工结果未确认",
                                    level="WARNING",
                                )
                            raise
                        # Finish Deer's current fodder/T4 cycle before replacing
                        # its bounded quota or dispatching prepared training.
                        finish_deer_cycle = is_9colored and not is_crit
                        if config.conf.mastery_enabled and not finish_deer_cycle:
                            from arknights_mower.utils.mastery_recommendation import (
                                auto_schedule_mastery_tasks,
                            )

                            try:
                                ready = auto_schedule_mastery_tasks(
                                    inventory=get_inventory_counts()
                                )
                                self._dispatch_scan_start_tasks(ready["scheduled"])
                            except MowerExit:
                                raise
                            except Exception:
                                logger.exception("加工库存已确认，但专精任务派发失败")
                        if config.conf.workshop_auto_active and not finish_deer_cycle:
                            from arknights_mower.utils.workshop_automation import (
                                update_workshop_config,
                            )

                            update_workshop_config()
                        logger.info(
                            f"[[operator:{agent}]]加工{current_name}完成{batches}次，"
                            "库存变化："
                            + "、".join(
                                f"{name}{change:+d}" for name, change in delta.items()
                            ),
                            extra={
                                "log_room": "factory",
                                "log_agents": [agent],
                                "log_event": {
                                    "type": "workshop-result",
                                    "product": product,
                                    "changes": [
                                        {"name": name, "delta": change}
                                        for name, change in delta.items()
                                    ],
                                },
                            },
                        )
                        inventory_data = get_inventory_counts()
                        blocked_materials.clear()
                        mood_budget = max(0, mood_budget - batches * per_craft_mood)
                        if is_9colored:
                            gap = None
                        if not getattr(self.op_data, "mood_calculation_enabled", False):
                            operator.mood = mood_budget
                            operator.time_stamp = datetime.now()
                            operator.mood_is_prediction = True
                        tab_queue = available_queue()
                        if not tab_queue:
                            logger.info(
                                f"{agent}当前心情{mood_budget:.2f}，已无可加工材料，结束加工"
                            )
                            break
                        tasks.insert(0, "select")
                        reset_scan = True
                elif scene == Scene.FACTORY_FORMULA:
                    if tasks[0] == "open_formula":
                        tasks[0] = "select"
                    if tasks[0] in ["enter", "process"]:
                        self.back()
                    else:
                        if reset_scan:
                            # 重新切换材料则重头开始
                            self.tap(tab_pos["芯片"], interval=0.2)
                            self.tap(tab_pos[inf_material], interval=0.2)
                            logger.debug("切换到基建材料页")
                            reset_scan = False
                        if not tab_queue:
                            logger.info("没有任何材料满足条件，任务结束")
                            tasks = []
                            continue
                        tab, candidates = tab_queue.popleft()
                        self.tap(tab_pos[tab], interval=0.2)
                        logger.info(f"开始检索{tab}的材料")
                        selected = self._find_workshop_recipe(
                            tab,
                            candidates,
                            ranked=manual_selection and tab == "精英材料",
                            reject=reject_visible_recipe,
                            can_scan=can_scan,
                        )
                        if selected is not None:
                            current_name, pos = selected
                            current_material = workshop_formula[current_name]
                            logger.info(
                                f"检测到{current_name}满足条件，开始加工",
                                extra=selection_log(current_name),
                            )
                            self.tap(
                                (
                                    (pos[0][0] + pos[1][0]) / 2,
                                    (pos[0][1] + pos[1][1]) / 2,
                                ),
                                interval=0.5,
                            )
                            del tasks[0]
                        elif is_9colored and any(
                            name in blocked_materials for name in candidates
                        ):
                            tab_queue = available_queue()
                            reset_scan = True

                elif scene == Scene.FACTORY_PRODUCT_COLLECT:
                    self.recog.save_screencap("workshop")
                    self.back()
                elif scene == Scene.FACTORY_ROOM:
                    self.tap((self.recog.w * 0.1, self.recog.h * 0.95), 0.5)
                elif scene == Scene.INFRA_MAIN:
                    self.enter_room("factory")
                self.recog.update()
            self.back()
            self.back_to_infrastructure()
        except MowerExit:
            raise
        except Exception as e:
            save_exception(e)
            logger.exception(e)
            return False

    def _report_missed_order(self, room, remaining):
        if remaining is None:
            summary = "未确认出单"
            subject = "贸易站跑单结果未确认"
            logger.warning(
                "%s：%s 等待后未出现可收取订单",
                summary,
                room,
                extra={"archive_screenshots": True},
            )
        else:
            summary = "检测到漏单"
            subject = "贸易站漏单提醒"
            logger.error(
                "%s：%s 订单倒计时 %s 秒超出跑单窗口",
                summary,
                room,
                remaining,
                extra={"archive_screenshots": True},
            )
        save_exception(Exception(summary))
        room_label = self.translate_room(room) if room in base_room_list else str(room)
        send_message(
            f"{summary}：{room_label}。",
            subject=subject,
            level="WARNING",
            archive_screenshots=True,
            screenshot_source=getattr(self, "device", None),
        )
        self.reset_room_time(room)

    def _room_mood_signature(self, room):
        return tuple(
            sorted(
                (operator.name, operator.current_index, operator.time_stamp)
                for operator in self.op_data.operators.values()
                if operator.current_room == room
            )
        )

    def _initialize_startup_facilities(self):
        """进入基建后统一检查启动设施，沿用完整初始化及救急恢复顺序。"""
        if not getattr(self, "_state_restore_complete", True):
            return
        self._update_replan_pending = False
        self._check_startup_run_orders()
        if getattr(self, "_emergency_startup_pending", False):
            if (
                self.task is not None
                and self.task.type == TaskTypes.NOT_SPECIFIC
                and not self.task.plan
                and not self.task.meta_data
            ):
                self.tasks[:] = [task for task in self.tasks if task is not self.task]
                self.task = None
            self._emergency_startup()
            self._refresh_observed_recovery_tasks()
            if self._emergency_active() and not self._emergency_startup_pending:
                self._emergency_tick()
        elif "train" in getattr(self, "_initial_mood_refresh_rooms", ()):
            self._read_agent_mood(rooms={"train"} | set(self.op_data.run_order_rooms))

    def _arrangement_priority_tasks(self):
        from arknights_mower.utils.group_recovery import mood_limit_release_yields

        data = getattr(self, "op_data", None)
        return [
            pending
            for pending in task_view(self.tasks, TaskScope.DISPATCH, data)
            if pending is not getattr(self, "task", None)
            and not mood_limit_release_yields(
                data, pending, getattr(self, "task", None)
            )
            and (
                pending.type == TaskTypes.RUN_ORDER
                and pending.meta_data
                and not getattr(pending, "run_order_restore_pending", False)
                or pending.type == TaskTypes.SWAP_SUPPORT
                and config.conf.mastery_enabled
                or getattr(pending, "strict_mood_limit", False)
                and pending.plan
            )
        ]

    def _arrangement_room_budget(self, room, plan):
        # 逐房复核保留直接进房重试等状态，只计算当前房间的换班。
        operation = copy.copy(self.task)
        operation.plan = {room: plan[room]}
        operation.pending_product_targets = {}
        return estimate_task_duration(operation, op_data=self.op_data)

    def _can_defer_arrangement(self):
        task = self.task
        return (
            task.type
            in (
                TaskTypes.SELF_CORRECTION,
                TaskTypes.RE_ORDER,
                TaskTypes.SHIFT_ON,
                TaskTypes.SHIFT_OFF,
                TaskTypes.EXHAUST_OFF,
                TaskTypes.NOT_SPECIFIC,
                TaskTypes.FILL_DORM,
            )
            and not getattr(task, "strict_mood_limit", False)
            and not getattr(task, "dorm_recovery_restore", [])
        )

    def _arrangement_priority_window(self, room, plan):
        task = self.task
        now = datetime.now()
        has_dorm = room.startswith("dormitory_")
        finish = now + self._arrangement_room_budget(room, plan)
        ready = base_ready_for_run_order(staffing_recognizer(self), now, config.conf)
        deadline = blocking_staffing_priority(
            task, self._arrangement_priority_tasks(), finish, now, has_dorm, ready
        )
        return deadline, finish

    def _can_correct_dorm_recovery(self, room, plan):
        # 最终名单已经到位。只判断能否再调床，不把已完成的房间重新排队。
        if not self._is_ordinary_facility_arrangement(self.task):
            return True
        deadline, _ = self._arrangement_priority_window(room, plan)
        if deadline is None:
            return True
        logger.info(
            "%s 已按最终阵容入住，跳过单回调整，优先执行%s",
            facility_label(room, self.op_data),
            deadline.type.display_value,
        )
        return False

    def _defer_arrangement_for_priority_task(self, room, plan):
        """下一房操作可能挤占关键任务时，保留原安排并让出调度。"""
        if getattr(self, "_product_batch_active", False):
            return False
        task = self.task
        if self._unstarted_fia_charge(task, plan):
            # 复读心情或改为直接进房后，重算充能和原班恢复的完整预算。
            # 尚未提交的充能让行后仍需复核目标，不能标成已开始执行。
            if self._arrangement_priority_tasks():
                self._protect_priority_tasks()
                return self.tasks[0] is not task or task.time > datetime.now()
            return False
        if not self._can_defer_arrangement():
            return False
        deadline, finish = self._arrangement_priority_window(room, plan)
        if deadline is None:
            return False
        task.execution_retained = True
        if getattr(task, "emergency_takeover", False):
            task.emergency_priority_yield = (
                deadline,
                finish + timedelta(seconds=60 if room.startswith("dormitory_") else 15),
            )
        self._protect_priority_tasks()
        logger.info(
            "保留 %s 的剩余安排，先执行 %s（%s）",
            task.type.display_value,
            deadline.type.display_value,
            deadline.meta_data,
        )
        return True

    def _defer_overview_fallback(self, room, plan):
        if getattr(self, "_product_batch_active", False):
            return False
        return self._defer_arrangement_for_priority_task(room, plan) or (
            defer_dorm_before_priority_task(
                self.task,
                self.tasks,
                room,
                datetime.now(),
                self.op_data,
                staffing_recognizer(self),
            )
        )

    def _pending_group_exhaust_tasks(self, group):
        """每个组员只看首个预约，合并预约即使覆盖多名组员也只更新一次。"""
        if not group:
            return ()
        tasks = {}
        for name in self.op_data.groups[group]:
            if name not in self.op_data.exhaust_agent:
                continue
            task = self.find_next_task(
                task_type=TaskTypes.EXHAUST_OFF,
                operator_name=name,
                scope=TaskScope.PENDING,
            )
            if task is not None:
                tasks[id(task)] = task
        return tasks.values()

    @staffing_batch
    def _plan_exhausted_shifts(self):
        from arknights_mower.utils.backup_group_tasks import forced_work_groups

        working = forced_work_groups(self.op_data)
        for name in self.op_data.exhaust_agent:
            op = self.op_data.operators[name]
            if op.group in working:
                continue
            # skip operator_protected check (TrainingStateMachine removed)
            if (
                op.is_resting()
                or not op.is_high()
                or op.current_room not in base_room_list
            ):
                continue
            if op.current_mood() <= op.lower_limit + 2:
                candidates = self.op_data.groups[op.group] if op.group else [name]
                if self._has_pending_exhausted_shift(candidates):
                    continue
                if (
                    self.find_next_task(
                        task_type=TaskTypes.EXHAUST_OFF,
                        operator_name=op.name,
                        scope=TaskScope.PENDING,
                    )
                    is None
                ):
                    # 已保留的同组任务不再接受新读数，不能因此中断其他组的规划。
                    group_tasks = self._pending_group_exhaust_tasks(op.group)
                    if group_tasks and all(
                        task.retains_execution for task in group_tasks
                    ):
                        continue
                    observed_room, observed_index = op.current_room, op.current_index
                    enter_staffing_room(
                        self,
                        observed_room,
                        allow_overview=observed_room in _PRODUCTION_ROOMS
                        or observed_room in ("central", "meeting", "contact"),
                    )
                    result = self.get_agent_from_room(observed_room, [observed_index])
                    overview = active_overview(self, observed_room)
                    if not overview:
                        self.back()
                    observed = (
                        result[observed_index]
                        if 0 <= observed_index < len(result)
                        else {}
                    )
                    observed_time = observed.get("time")
                    if (
                        observed.get("observed") is False
                        or observed.get("agent") != name
                        or not isinstance(observed_time, datetime)
                    ):
                        logger.warning(f"干员 {name} 的用尽时间未核实，跳过本次预约")
                        continue
                    if overview and op.mood > op.lower_limit + 2:
                        # 旧心情只触发读数。总览核实后尚未接近下限，暂不预约。
                        continue
                    _time = datetime.now()
                    margin = (
                        0
                        if op.rest_in_full
                        or op.group in self.op_data.rest_in_full_group
                        else 20
                    )
                    if observed_time > _time:
                        zero_time = observed_time
                        zero_time = Operator.exhaust_time_at_lower_limit(
                            op, zero_time, _time
                        )
                        _time = zero_time - timedelta(minutes=10 + margin)
                    elif (
                        op.current_mood() > 0.25 + op.lower_limit
                        and op.depletion_rate != 0
                    ):
                        _time = (
                            datetime.now()
                            + timedelta(
                                hours=(op.current_mood() - op.lower_limit - 0.25)
                                / op.depletion_rate
                            )
                            - timedelta(minutes=10 + margin)
                        )
                    exhausted_time = _time < datetime.now()
                    if exhausted_time:
                        logger.info(
                            f"{op.name}的下班任务时间{_time}已早于当前时间，改为立即执行"
                        )
                        _time = datetime.now()
                    # 房间观测可能触发重排，使用读数后的队列重新确认预约。
                    group_tasks = self._pending_group_exhaust_tasks(op.group)
                    if group_tasks and all(
                        task.retains_execution for task in group_tasks
                    ):
                        continue
                    for exh_task in group_tasks:
                        if exh_task.retains_execution:
                            continue
                        if _time < exh_task.time:
                            logger.info(
                                f"检测到用尽同组{op.name}提前下班，更新任务时间为{_time}"
                            )
                            exh_task.time = _time
                        exh_task.meta_data += f",{op.name}"
                        logger.debug(f"更新用尽meta_data为{exh_task.meta_data}")
                    if not group_tasks:
                        logger.info(f"生成{op.name}的下班任务")

                        self.tasks.append(
                            SchedulerTask(
                                time=_time,
                                task_type=TaskTypes.EXHAUST_OFF,
                                meta_data=op.name,
                            )
                        )
                    # 如果是生成的过去时间，则停止 plan 其他
                    if exhausted_time:
                        break

    def _plan_primary_recovery(self, *, scan_moods=True):
        """共用主班轮休规划；普通补位和加工随后安排。"""
        if any(
            task.type == TaskTypes.FIAMMETTA and task.time <= datetime.now()
            for task in task_view(self.tasks, TaskScope.DISPATCH, self.op_data)
        ):
            logger.info("肥鸭任务已到期，充能回岗后再规划下班")
            return
        if scan_moods:
            self._read_missing_calculated_moods()
        # 准备数据
        # 根据剩余心情排序
        self.total_agent = list(
            v
            for v in self.op_data.operators.values()
            if (v.is_high() or (v.current_room == "" and v.room == ""))
            and not v.room.startswith("dorm")
        )
        if not getattr(self.op_data, "mood_calculation_enabled", False):
            self.total_agent.sort(key=lambda x: x.current_mood())
        # 目前有换班的计划后面改
        logger.debug("主班恢复候选：%d 名干员", len(self.total_agent))
        new_plan = {}
        try:
            # 重新排序
            if self.find_next_task(task_type=TaskTypes.SHIFT_OFF):
                logger.info("有未完成的下班任务")
                return
            if scan_moods and not self._initial_mood_read_pending():
                reserved, _ = dorm_task_reservations(
                    self.op_data, [self.task, *self.tasks]
                )
                candidates = dorm_candidates(self.op_data, reserved)
                if not (candidates.recovering or candidates.estimated_recovering):
                    self._scan_card_moods()
            new_plan = self.resting()
        except (
            MowerExit,
            DeviceRecoveryError,
            ConnectionError,
            ConnectionAbortedError,
        ):
            raise
        except Exception as e:
            save_exception(e)
            logger.exception(e)
        # 更新宿舍任务
        re_order_dorm_plan = self._reorder_dorm_recovery(new_plan)
        if re_order_dorm_plan:
            if new_plan:
                # resting() 已把 new_plan 原对象放入 SHIFT_OFF；直接合并可确保
                # 工作站换班与宿舍入住一次执行，副表不会在两者之间看到
                # “已离岗但尚未入住宿舍”的瞬时状态并错误叫回整组。
                logger.debug(f"合并宿舍任务{re_order_dorm_plan}")
                _merge_dorm_arrangement(new_plan, re_order_dorm_plan)
            else:
                logger.debug(f"新增宿舍任务{re_order_dorm_plan}")
                self.tasks.append(
                    SchedulerTask(
                        task_plan=re_order_dorm_plan,
                        task_type=TaskTypes.NOT_SPECIFIC,
                    )
                )
        return True

    def _plan_dorm_recovery(self, *, scan_moods=True):
        """共用主班、空床和不养闲人规划；宿舍事件不等待加工入队空档。"""
        if self._emergency_frozen():
            self._emergency_tick()
            return True
        if self._initial_mood_read_pending():
            return False
        if not self._plan_primary_recovery(scan_moods=scan_moods):
            return False
        self._plan_preferred_replacements()
        self._fill_empty_dorms(primary_planned=True)
        _, _, reserved_names, reserved_slots = self._dorm_recovery_reservations(
            self.tasks
        )
        try_add_release_dorm(
            {},
            None,
            self.op_data,
            self.tasks,
            reserved_names=reserved_names,
            reserved_slots=reserved_slots,
        )
        return True

    @log_mood_calculation("普通换班规划")
    def plan_solver(self):
        if self._emergency_frozen():
            self._emergency_tick()
            return
        if not self._plan_dorm_recovery():
            return
        if not self.find_next_task(datetime.now() + timedelta(minutes=5)):
            self._read_missing_workshop_moods()
            try_workshop_tasks(self.op_data, self.tasks)
        if self.find_next_task(datetime.now() + timedelta(seconds=15)):
            logger.info("有其他任务,跳过宿舍纠错")
            return
        if self.agent_get_mood() is None:
            self.backup_plan_solver()

    def resting(self, *, returning=(), returning_groups=()):
        from arknights_mower.utils.backup_group_tasks import forced_work_groups

        working = forced_work_groups(self.op_data)
        self._refresh_deferred_product_reservations()
        reserved_names = self.op_data.reserved_product_replacements
        now = getattr(self.op_data, "_projection_now", None) or datetime.now()
        # 沿用原下班顺序：只比较距心情下限的余量。显式名单、高低优和
        # 候补均属于宿舍分床规则，不能让仍有心情的组抢走红脸组的替班。
        calculated = getattr(self.op_data, "mood_calculation_enabled", False)
        if calculated:
            # 候选人和当前住客共用本轮读数，床位预约仍按规划进度判断。
            moods = self.op_data.calculated_moods(self.op_data.operators, now)
        else:
            moods = {
                op.name: dorm_candidate_mood(self.op_data, op.name, now)
                for op in self.total_agent
            }
        self.total_agent.sort(
            key=lambda op: (
                moods[op.name] is None,
                (moods[op.name] or 0) - op.lower_limit,
                moods[op.name] if calculated else None,
            )
        )
        shift_candidates = [
            op
            for op in self.total_agent
            if op.is_high()
            and (not op.multi_group or op.independent_rest or op.shift_group)
            and (not op.group or self.op_data.is_group_shift_anchor(op))
        ]
        # 宿舍的普通空闲者统一交给补床入口，不依赖不养闲人开关；否则先预约
        # 床位并生成普通重排任务，会使真空床又被跑单避让推迟。
        self.plan_metadata()
        # 理想休息人数只描述主力轮休；低优占床另由 available_free("low")
        # 管理，不能抬高这里的当前人数或挡住可接管床位上的大组。
        with dorm_mood_snapshot(self.op_data, now, moods=moods):
            current_resting = self.op_data.active_high_resting_count()
        effective_dorm_count = sum(
            1 for dorm in self.op_data.dorm if self.op_data.is_effective_free_slot(dorm)
        )
        # 阈值暂定为 0.5；理想休息人数不能超过当前副表下真实可用床位。
        self.ideal_resting_count = (
            min(4, effective_dorm_count)
            if self.op_data.average_mood(moods=moods if calculated else None)
            > self.op_data.config.resting_threshold
            * (self.op_data.runtime_conf or config.conf).rescue_threshold
            else effective_dorm_count
        )
        logger.debug(f"当前理想休息人数是{self.ideal_resting_count}")
        protected_training = self._protected_facility_names()
        _replacement = []
        _plan = {}
        dorm_admissions = {}
        _high_done = False
        attempted_groups = set()
        ordinary_requests = []
        # 工作组先取得床位预约，空闲干员随后由统一补床入口安排。
        for op in shift_candidates:
            if op.group in working:
                continue
            if op.independent_rest and self.op_data.resting_binding_groups(
                op, self.op_data.arrangement_group_transitions(_plan)
            ):
                continue
            mood = moods[op.name]
            if mood is None:
                continue
            if op.group in returning_groups or not op.group and op.name in returning:
                continue
            if op.name in _replacement:
                # 本轮已接工作替班的人不能又预约休息床位。
                continue
            if op.name in reserved_names:
                continue
            with dorm_mood_snapshot(self.op_data, now, moods=moods):
                tier = self._resting_tier(op)
                if tier == RestingTier.EXCLUDED:
                    continue
                standby_scope = self.op_data.groups[op.group] if op.group else [op.name]
                needs_bed = not (
                    self.op_data.standby_candidates(standby_scope)
                    or op.group
                    and self.op_data.group_dorm_bed_count(op.group)
                )
                if needs_bed and (
                    _high_done
                    or current_resting + len(_replacement) >= self.ideal_resting_count
                    and self.op_data.available_free() == 0
                ):
                    can_preempt = tier <= RestingTier.LOW_MAIN and any(
                        bed.name
                        and resting_tier(self.op_data, bed.name) > tier
                        and self.op_data._slot_takable(bed, requester=op.name)
                        for bed in self.op_data.dorm
                    )
                    if not can_preempt:
                        _high_done = True
                        continue
            if op.name in self.op_data.workaholic_agent:
                continue
            if (
                op.is_resting()
                or self.op_data.is_standby(op.name)
                or op.current_room in ["factory"]
                or op.name in protected_training
                or op.room in ["factory"]
            ):
                continue
            # 忽略掉心情太高的
            if (
                mood >= op.upper_limit
                if self.op_data.custom_mood_limits(op.name) is not None
                else op.upper_limit - mood < 2
            ):
                continue
            # 忽略 用尽，已经处理
            if op.name in self.op_data.exhaust_agent:
                continue
            # 忽略掉心情值没低于上限的的
            if mood > self.op_data.resting_mood_threshold(op):
                continue
            members = (
                self.op_data.shift_group_members(op.group) if op.group else [op.name]
            )
            if self._has_pending_exhausted_shift(members, request_names=[op.name]):
                continue
            previous_plan = copy.deepcopy(_plan)
            if op.group != "":
                if op.group in self.op_data.exhaust_group:
                    # 忽略掉用尽心情的分组
                    continue
                if op.group in attempted_groups:
                    continue
                attempted_groups.add(op.group)
                group_resting = self.op_data.groups[op.group]
                self.get_resting_plan(
                    group_resting,
                    _replacement,
                    _plan,
                    current_resting,
                    dorm_admissions=dorm_admissions,
                    request_names=[op.name],
                )
            else:
                self.get_resting_plan(
                    [op.name],
                    _replacement,
                    _plan,
                    current_resting,
                    dorm_admissions=dorm_admissions,
                    request_names=[op.name],
                )
            if _plan == previous_plan:
                self._schedule_group_coordination([op.name])
            else:
                ordinary_requests.append(op.name)
        if len(_plan.keys()) > 0:
            task = SchedulerTask(task_plan=_plan, task_type=TaskTypes.SHIFT_OFF)
            task.ordinary_coordination = True
            task.coordination_request_names = ordinary_requests
            self.tasks.append(task)
            self._log_arrangement("已生成任务", task=task)
        return _plan

    def _resting_tier(self, op):
        return resting_tier(self.op_data, op.name)

    def _reconcile_initial_staffing(self):
        """清零启动观测后生成驻员建议，与轮休和补床一起预演最终安排。"""
        if (
            not getattr(self, "_initial_staffing_pending", False)
            or self._initial_mood_read_pending()
            or self._emergency_active()
            or getattr(self, "_emergency_startup_pending", False)
        ):
            return False
        # 明确换班先完成；普通清退任务不能跳过初始化驻员纠错。
        if any(
            task.type
            in (TaskTypes.SHIFT_ON, TaskTypes.SHIFT_OFF, TaskTypes.SELF_CORRECTION)
            and task.plan
            and task.time <= datetime.now()
            or getattr(task, "backup_shift_active", False)
            or getattr(task, "initial_fia", False)
            or getattr(task, "group_shift_expected", {})
            for task in [*self.tasks, *getattr(self, "waiting_group_shifts", [])]
        ):
            return False
        result = self.agent_get_mood(force=True, read_rooms=False)
        self._initial_staffing_pending = False
        if result is not None:
            return True
        # 驻员无须纠错时也要检查主班轮休。已到期的副表和用尽任务自带换班预演。
        if any(
            t.time <= datetime.now()
            and t.type in (TaskTypes.RE_ORDER, TaskTypes.EXHAUST_OFF)
            for t in task_view(self.tasks, TaskScope.DISPATCH, self.op_data)
        ):
            return False
        previous = {id(t) for t in self.tasks}
        self._plan_primary_recovery(scan_moods=False)
        return any(id(t) not in previous for t in self.tasks)

    def _initial_mood_read_pending(self):
        return getattr(self, "defer_backup_plan_until_mood_read", False)

    @staticmethod
    def _merge_refresh_rules(left, right):
        drained = left[0] or right[0]
        active = [rule[1] for rule in (left, right) if rule[1][0]]
        rooms = (
            list(dict.fromkeys(room for _, targets in active for room in targets))
            if all(targets for _, targets in active)
            else []
        )
        return drained, [bool(active), rooms]

    def _capture_shift_refresh_rules(self, task, previous):
        """仅任务保留旧刷新规则，实际换人前不触发回调。"""
        rules = getattr(task, "backup_refresh_rules", {})
        for name, old in previous.items():
            current = (
                self.op_data.config.is_refresh_drained(name),
                self.op_data.config.is_refresh_trading(name),
            )
            if old != current or name in rules:
                rules[name] = self._merge_refresh_rules(
                    rules.get(name, (False, [False, []])), old
                )
        if rules:
            task.backup_refresh_rules = rules

    def _arrange_with_shift_refresh_rules(self, task, get_time):
        """旧规则只在本任务的实际换人期间生效，延期和失败均恢复配置值。"""
        rules = getattr(task, "backup_refresh_rules", {})
        try:
            for name, old in rules.items():
                op = self.op_data.operators.get(name)
                if op is None:
                    continue
                current = (
                    self.op_data.config.is_refresh_drained(name),
                    self.op_data.config.is_refresh_trading(name),
                )
                op.refresh_drained, op.refresh_order_room = self._merge_refresh_rules(
                    old, current
                )
            if getattr(task, "derived_correction", False):
                task.derived_correction_started = True
            if getattr(task, "backup_retention_admissions", ()) or getattr(
                task, "backup_retention_releases", ()
            ):
                task.backup_retention_started = True
            with log_parent_context(
                self._rescue_staffing_log_parent(task)
                if task is getattr(self, "task", None)
                else None
            ):
                return self.agent_arrange(task.plan, get_time)
        finally:
            for name in rules:
                op = self.op_data.operators.get(name)
                if op is not None:
                    op.refresh_drained = self.op_data.config.is_refresh_drained(name)
                    op.refresh_order_room = self.op_data.config.is_refresh_trading(name)

    def _exhaust_task_signatures(self, *, tasks=None):
        """动态用尽预约依赖生效岗位和组配置，不依赖临时驻员或心情读数。"""
        signatures = {}
        for task in task_view(self.tasks if tasks is None else tasks, TaskScope.REPLAN):
            if (
                task.type != TaskTypes.EXHAUST_OFF
                or task.plan
                or getattr(task, "backup_group_request", None)
            ):
                continue
            names = set(task.meta_data.split(","))
            for name in tuple(names):
                op = self.op_data.operators.get(name)
                if op is not None and op.group:
                    names.update(self.op_data.groups.get(op.group, []))
            members = []
            for name in sorted(names):
                op = self.op_data.operators.get(name)
                if op is None:
                    members.append((name, None))
                    continue
                slots = self.op_data.plan.get(op.room, [])
                facility = (
                    slots[op.index].facility if 0 <= op.index < len(slots) else None
                )
                members.append(
                    (
                        name,
                        op.room,
                        op.index,
                        op.group,
                        tuple(op.replacement),
                        op.is_high(),
                        op.exhaust_require,
                        op.workaholic,
                        op.rest_in_full,
                        op.lower_limit,
                        op.upper_limit,
                        facility,
                        self.op_data.products.get(op.room),
                    )
                )
            signatures[id(task)] = tuple(members)
        return signatures

    def _invalidate_changed_exhaust_tasks(self, previous, *, tasks=None):
        tasks = self.tasks if tasks is None else tasks
        current = self._exhaust_task_signatures(tasks=tasks)
        invalid = {
            task_id
            for task_id, signature in previous.items()
            if task_id in current and current[task_id] != signature
        }
        if invalid:
            tasks[:] = [task for task in tasks if id(task) not in invalid]
            if tasks is self.tasks:
                logger.info(
                    "副表生效后移除 %s 条配置已改变的动态用尽预约", len(invalid)
                )
            else:
                logger.debug("换班预演忽略 %s 条配置已改变的动态用尽预约", len(invalid))
        return bool(invalid)

    def _advance_orders_before_maintenance(self, conditions, backup_group=None):
        """先完成维护主班的跑单替班任务，或原有停服前跑单批次。"""
        entering = any(
            active
            and (
                not previous
                or backup_group is not None
                and backup_group != self.op_data.backup_group
                and not backup.uses_condition(
                    "major_maintenance_remaining_hours", self.op_data.backup_group
                )
            )
            and backup.uses_condition(
                "major_maintenance_remaining_hours",
                backup_group or self.op_data.backup_group,
            )
            for active, previous, backup in zip(
                conditions, self.op_data.plan_condition, self.op_data.backup_plans
            )
        )
        if not entering:
            self.maintenance_entry_pending = False
            return False
        projected = copy.deepcopy(
            self.op_data, {id(self.op_data.eval_model): self.op_data.eval_model}
        )
        if error := projected.swap_plan(conditions, backup_group=backup_group):
            raise ValueError(f"维护副表预演失败：{error}")
        if projected.run_order_paused:
            pending = [
                task
                for task in self.tasks
                if getattr(task, "maintenance_replacement_run", False)
            ]
            if not pending and not getattr(self, "maintenance_entry_pending", False):
                plans = {}
                for room, index in sorted(projected.maintenance_primary_slots):
                    if (
                        not room.startswith("room")
                        or projected.products.get(room) == "orundum"
                        or projected.facility_states.get(room, {}).get("product")
                        == "orundum"
                    ):
                        continue
                    slot = projected.plan[room][index]
                    replacement = next(
                        (
                            name
                            for name in slot.all_replacements
                            if name in TRADE_ORDER_AGENTS and name != slot.agent
                        ),
                        None,
                    )
                    if replacement is None:
                        continue
                    plans.setdefault(room, ["Current"] * len(projected.plan[room]))[
                        index
                    ] = replacement
                    if replacement not in self.op_data.operators:
                        self.op_data.add(Operator(replacement, ""))
                self._invalidate_order_estimates(plans)
                for room, names in plans.items():
                    task = SchedulerTask(
                        task_plan={room: names},
                        task_type=TaskTypes.RUN_ORDER,
                        meta_data=room,
                        adjusted=True,
                    )
                    task.maintenance_advance_before_backup = True
                    task.maintenance_replacement_run = True
                    pending.append(task)
                    self.tasks.append(task)
                if pending:
                    self.tasks.sort(
                        key=lambda task: (
                            bool(getattr(task, "execution_failure", None)),
                            task.time,
                        )
                    )
                    logger.info("先用维护主班的跑单替班加速订单，恢复原班后再切表")
            self.maintenance_entry_pending = bool(pending)
            return self.maintenance_entry_pending
        blocked_orders = blocked_run_order_ids(self.tasks, self.op_data)
        pending = [
            task
            for task in task_view(self.tasks, TaskScope.DISPATCH, self.op_data)
            if getattr(task, "maintenance_advance_before_backup", False)
            and id(task) not in blocked_orders
        ]
        if not pending and not getattr(self, "maintenance_entry_pending", False):
            pending = adjust_run_order_for_maintenance(
                self.tasks,
                config.conf.run_order_delay,
                advance_time=datetime.now(),
                op_data=self.op_data,
            )
            for task in pending:
                task.maintenance_advance_before_backup = True
            if pending:
                self.tasks.sort(
                    key=lambda task: (
                        bool(getattr(task, "execution_failure", None)),
                        task.time,
                    )
                )
                logger.info("提前执行停服前跑单任务，完成后再切换维护副表")
        self.maintenance_entry_pending = bool(pending)
        return self.maintenance_entry_pending

    def _schedule_maintenance_backup_check(self):
        if self._emergency_frozen():
            return
        op_data = getattr(self, "op_data", None)
        if not isinstance(op_data, Operators):
            return
        deadline = op_data.next_major_maintenance_check()
        checks = [
            task
            for task in self.tasks
            if task.type == TaskTypes.NOT_SPECIFIC
            and task.meta_data == "maintenance_backup_check"
        ]
        # 保留已到期检查，避免睡眠刚结束就删除尚未执行的唤醒。
        if any(task.time <= datetime.now() for task in checks):
            return
        if deadline is not None and len(checks) == 1 and checks[0].time == deadline:
            return
        check_ids = {id(task) for task in checks}
        self.tasks[:] = [task for task in self.tasks if id(task) not in check_ids]
        if deadline is not None:
            self.tasks.append(
                SchedulerTask(time=deadline, meta_data="maintenance_backup_check")
            )
            self.tasks.sort(
                key=lambda task: (
                    bool(getattr(task, "execution_failure", None)),
                    task.time,
                )
            )

    def _ensure_ordinary_planning_wake(self, custom_task_time=None):
        followup = SchedulerTask(time=custom_task_time)
        if any(
            task is not getattr(self, "task", None)
            and type(task) is type(followup)
            and task.time <= followup.time
            and vars(task) == {**vars(followup), "time": task.time}
            for task in task_view(self.tasks, TaskScope.DISPATCH, self.op_data)
        ):
            return None
        self.tasks.append(followup)
        return followup

    def rearrange_resting_priority(self, group):
        operators = [
            name
            for name in self.op_data.groups[group]
            if self.op_data.is_group_shift_anchor(self.op_data.operators[name])
        ]
        if len(operators) == len(self.op_data.groups[group]):
            operators = self.op_data.groups[group]
        # 肥鸭充能新模式：https://github.com/ArkMowers/arknights-mower/issues/551
        fia_plan, fia_room = self.check_fia()
        # 排序
        # 1. 肥鸭充能列表中的干员靠前
        # 2. 不在加工站的干员靠前
        # 3. 心情低的干员靠前
        operators.sort(
            key=lambda y: (
                y not in fia_plan if fia_plan else True,
                self.op_data.operators[y].current_room in ["factory", "train"],
                self.op_data.operators[y].current_mood()
                - self.op_data.operators[y].lower_limit,
            )
        )

        high_count = 0
        for operator in operators:
            if self.op_data.operators[operator].workaholic:
                continue
            if self.op_data.operators[operator].resting_priority == "high":
                high_count += 1
        for operator in operators:
            if self.op_data.operators[operator].workaholic:
                continue
            self.op_data.operators[operator].resting_priority = (
                "high" if high_count > 0 else "low"
            )
            high_count -= 1

    def get_resting_plan(
        self,
        agents,
        exist_replacement,
        plan,
        current_resting,
        *,
        dorm_admissions=None,
        request_names=None,
    ):
        excluded = self._protected_facility_names()
        if excluded:
            agents = [name for name in agents if name not in excluded]
        request_names = list(agents if request_names is None else request_names)
        request_names = [name for name in request_names if name not in excluded]
        groups = self.op_data.shift_request_groups(request_names)
        from arknights_mower.utils.backup_group_tasks import forced_work_groups

        if set(groups) & forced_work_groups(self.op_data):
            return False
        followers = {
            name
            for group in groups
            for name in self.op_data.shift_group_members(group)
            if self.op_data.operators[name].multi_group and name not in excluded
        }
        if not followers:
            return self._get_resting_plan(
                agents,
                exist_replacement,
                plan,
                current_resting,
                dorm_admissions=dorm_admissions,
                request_names=request_names,
            )
        transitions = self.op_data.arrangement_group_transitions(plan)
        transitions.update({group: True for group in groups})
        for name in followers:
            op = self.op_data.operators[name]
            resting = self.op_data.resting_binding_groups(op, transitions)
            common = self.op_data.shared_replacements(op, resting)
            if not common:
                logger.debug(
                    "多绑组替班不兼容，暂缓下班：%s，休息组：%s", name, resting
                )
                return
            if op.room.startswith("dorm"):
                bed = next(
                    (
                        bed
                        for bed in self.op_data.dorm
                        if bed.position == (op.room, op.index)
                    ),
                    None,
                )
                if bed is not None and bed.name and "Free" not in common:
                    return
        members = list(
            dict.fromkeys(
                [
                    *agents,
                    *(
                        name
                        for group in groups
                        for name in self.op_data.shift_group_members(group)
                        if name not in excluded
                    ),
                ]
            )
        )
        previous_groups = copy.deepcopy(self.op_data.groups)
        previous_state = self.op_data.group_shift_state
        previous_recovery = copy.deepcopy(
            getattr(self.op_data, "group_recovery_full_members", {})
        )
        previous_return_time = dict(
            getattr(self.op_data, "group_recovery_return_time", {})
        )
        previous = {
            name: (op.group, list(op.replacement))
            for name, op in self.op_data.operators.items()
            if op.multi_group
        }
        try:
            # Bed reservation is retained on admission; group state and bindings
            # remain hypothetical until the arrangement completes.
            self.op_data.group_shift_state = dict(previous_state)
            self.op_data.commit_group_shifts(transitions)
            return self._get_resting_plan(
                members,
                exist_replacement,
                plan,
                current_resting,
                dorm_admissions=dorm_admissions,
                request_names=request_names,
            )
        finally:
            self.op_data.group_shift_state = previous_state
            self.op_data.group_recovery_full_members = previous_recovery
            self.op_data.group_recovery_return_time = previous_return_time
            for name, (group, replacements) in previous.items():
                self.op_data.operators[name].group = group
                self.op_data.operators[name].replacement = replacements
            self.op_data.groups = previous_groups

    def _get_resting_plan(
        self,
        agents,
        exist_replacement,
        plan,
        current_resting,
        *,
        dorm_admissions=None,
        excluded_names=(),
        reserved_slots=(),
        failure_reasons=None,
        request_names=None,
    ):
        from arknights_mower.utils.exhaust_replacement import match_replacements

        excluded = self._protected_facility_names()
        request_names = list(agents if request_names is None else request_names)
        request_names = [name for name in request_names if name not in excluded]
        request_groups = self.op_data.shift_request_groups(request_names)
        if excluded:
            agents = [name for name in agents if name not in excluded]
        protected_training = self._protected_facility_names(include_configured=False)
        if not agents:
            if failure_reasons is not None:
                failure_reasons.append("待休息成员均受训练岗位保护")
            return
        self._refresh_deferred_product_reservations()
        retained_names, retained_slots = retained_task_reservations(
            self.op_data, self.tasks, current_task=getattr(self, "task", None)
        )
        waiting_names, waiting_slots = self._waiting_shift_reservations(
            returning_groups=self._returning_groups_releasing_waits(
                getattr(self, "task", None)
            ),
            current_task=getattr(self, "task", None),
        )
        retained_names.update(waiting_names)
        retained_slots.update(waiting_slots)
        retained_slots |= set(reserved_slots)
        reserved_names = (
            self.op_data.reserved_product_replacements
            | retained_names
            | set(excluded_names)
        )
        if any(name in reserved_names for name in agents):
            if failure_reasons is not None:
                failure_reasons.append(
                    "待休息成员已被其他任务预约："
                    + "、".join(sorted(set(agents) & reserved_names))
                )
            logger.debug(
                "整组含保留任务或延期切产物换班预约干员，保留当前安排：%s", agents
            )
            return
        # 宿舍成员只跟随换班，不以自身心情抢占组内替班或休息优先级。
        dorm_agents = [
            name
            for name in agents
            if self.op_data.operators[name].room.startswith("dorm")
        ]
        if dorm_agents:
            agents = [name for name in agents if name not in dorm_agents]
        __replacement = []
        __plan = {}
        replacement_options = {
            owner: [name]
            for owner, name in self.op_data.working_replacement_assignments(
                [*agents, *dorm_agents], plan
            ).items()
            if self.op_data.operators[name].multi_group
        }
        active_groups = {
            self.op_data.operators[name].group
            for name in [*agents, *dorm_agents]
            if self.op_data.operators[name].group
            and not self.op_data.operators[name].shift_group
        } | set(request_groups)
        if blockers := self.op_data.working_replacement_blockers(
            [*agents, *dorm_agents], plan, request_groups=request_groups
        ):
            if failure_reasons is not None:
                failure_reasons.append(
                    "待休息成员仍在为其他组替班：" + "、".join(sorted(blockers))
                )
            logger.debug("整组成员仍在为其他组替班，暂缓下班：%s", sorted(blockers))
            return
        already_resting = {
            name
            for name in [*agents, *dorm_agents]
            if not self.op_data.operators[name].multi_group
            and self.op_data.get_dorm_by_name(name)[0] is not None
        }
        required = 0
        for x in agents:
            op = self.op_data.operators[x]
            if op.workaholic or op.room.startswith("dorm") or x in already_resting:
                continue
            required += 1
        logger.debug(f"需求:{current_resting} 当前休息")
        logger.debug(f"需求:{required}宿舍空位")
        logger.debug(f"需求:{exist_replacement} 当前安排")
        logger.debug(f"当前计划{plan}")
        success = True

        fia_plan, fia_room = self.check_fia()
        agents.sort(
            key=lambda y: (
                y not in fia_plan if fia_plan else True,
                self.op_data.operators[y].current_room in ["factory", "train"],
                self.op_data.operators[y].current_mood()
                - self.op_data.operators[y].lower_limit,
            )
        )
        agents.extend(dorm_agents)
        logger.debug(f"计算排班:{agents}")
        superseded_covers = {
            previous[0]
            for name in agents
            if (op := self.op_data.operators[name]).independent_rest
            and (groups := self.op_data.resting_binding_groups(op))
            and (previous := plan.get(op.room, [])[op.index : op.index + 1])
            and previous[0] not in self.op_data.shared_replacements(op, groups)
        }
        for agent in agents:
            if not success:
                break
            x = self.op_data.operators[agent]
            if (x.room, x.index) in self.op_data.reserved_product_beds or (
                x.room,
                x.index,
            ) in retained_slots:
                if failure_reasons is not None:
                    failure_reasons.append(f"{agent}的主班岗位已被其他任务预约")
                success = False
                break
            if x.room not in base_room_list:
                if failure_reasons is not None:
                    failure_reasons.append(f"{agent}的主班房间无效：{x.room}")
                logger.debug(f"干员房间出错:{agent}")
                success = False
                break
            if agent in already_resting:
                # 已休息成员保留原床位和岗位替班，继续安排其余成员下班。
                continue

            if self.op_data.is_auto_free_dorm_operator(x):
                # 同组姓名只开启这张临时床；不把该姓名安排进宿舍，固定
                # 宿舍成员离岗期间由统一动态床位算法决定实际入住者。
                actual = self.op_data.get_current_operator(x.room, x.index)
                __plan.setdefault(x.room, ["Current"] * len(self.op_data.plan[x.room]))[
                    x.index
                ] = (
                    "Current"
                    if x.multi_group and actual is not None and actual.name != x.name
                    else "Free"
                )
                continue

            def replacement_available(obj):
                replacement = self.op_data.operators[obj]
                in_slot = (replacement.current_room, replacement.current_index) == (
                    x.room,
                    x.index,
                )
                same_group_cover = self.op_data.is_same_group_primary_replacement(
                    x, obj
                )
                if (
                    replacement.current_room
                    and not replacement.is_resting()
                    and not in_slot
                    and not self._training_replacement_allowed(replacement)
                    and not (
                        same_group_cover
                        and obj in agents
                        and (replacement.current_room, replacement.current_index)
                        == (replacement.room, replacement.index)
                    )
                ):
                    return False
                if not in_slot and self.op_data.replacement_exhausted(obj, operator=x):
                    return False
                return (
                    obj not in TRADE_ORDER_AGENTS
                    and obj not in already_resting
                    and not _is_mastery_busy(obj)
                    and obj not in protected_training
                    and (
                        obj not in exist_replacement
                        or obj in superseded_covers
                        or plan.get(x.room, [])[x.index : x.index + 1] == [obj]
                    )
                    and obj not in reserved_names
                    and (not self.op_data.is_dorm_replacement(obj) or in_slot)
                    and (
                        x.room.startswith("dorm")
                        or replacement.current_room != x.room
                        or same_group_cover
                        and obj in agents
                        or in_slot
                    )
                )

            replacement_options[agent] = [
                obj
                for obj in self.op_data.replacement_candidates(x)
                if replacement_available(obj)
            ]
        assignments = {}
        if success:
            assignments = match_replacements(replacement_options)
            if assignments is None:
                matched = match_replacements(replacement_options, allow_partial=True)
                missing = [name for name in replacement_options if name not in matched]
                if failure_reasons is not None:
                    failure_reasons.append(
                        f"无法为{'、'.join(missing)}匹配完整替班；"
                        f"可用替班：{replacement_options}"
                    )
                logger.debug(
                    "整组替班不足，暂缓下班：%s；缺%s名替班，未匹配成员：%s；可用替班：%s",
                    agents,
                    len(missing),
                    missing,
                    replacement_options,
                )
                return
        if success:
            working = tuple(
                name
                for name in agents
                if not self.op_data.operators[name].room.startswith("dorm")
                and not self.op_data.operators[name].workaholic
            )
            allocation_plan = copy.deepcopy({**plan, **__plan})
            admissions = {}
            for task in sorted(self.tasks, key=lambda task: task.time):
                if task is getattr(self, "task", None) or (
                    task.type != TaskTypes.SHIFT_OFF and not task.retains_execution
                ):
                    continue
                for room, names in task.plan.items():
                    if not room.startswith("dorm"):
                        continue
                    for index, name in enumerate(names):
                        if index < len(self.op_data.plan.get(room, [])) and (
                            name in self.op_data.operators
                        ):
                            admissions.setdefault((room, index), name)
            queued_slots = set(admissions)
            admissions.update(dorm_admissions or {})
            # 已入队和本轮成功分床显式占用额度，不从陈旧床位缓存推断预约。
            for (room, index), name in admissions.items():
                row = allocation_plan.setdefault(
                    room, ["Current"] * len(self.op_data.plan[room])
                )
                if row[index] in ("Current", "Free"):
                    row[index] = name
            for attempt in range(2):
                if attempt:
                    assignments = match_replacements(
                        replacement_options, preferred=working
                    )
                    if assignments is None:
                        if failure_reasons is not None:
                            failure_reasons.append(
                                f"保留恢复床位时无法匹配完整替班：{replacement_options}"
                            )
                        return
                assigned_covers = set(assignments.values())
                resting_agents = [
                    x
                    for x in agents
                    if not self.op_data.operators[x].workaholic
                    and not self.op_data.operators[x].room.startswith("dorm")
                    and x not in assigned_covers
                    and self.op_data.get_dorm_by_name(x)[0] is None
                    and not (
                        self.op_data.operators[x].multi_group
                        and any(bed.name == x for bed in self.op_data.all_dorms())
                        and plan.get(self.op_data.operators[x].room, [])[
                            self.op_data.operators[x].index : self.op_data.operators[
                                x
                            ].index
                            + 1
                        ]
                        not in ([], ["Current"])
                    )
                ]
                # 先按配置首选验证整组分床；床位不足时，完整匹配优先
                # 保留可恢复工作替班，不把固定宿舍位开放为普通 Free。
                cover_plan = copy.deepcopy(allocation_plan)
                for agent, replacement in assignments.items():
                    owner = self.op_data.operators[agent]
                    cover_plan.setdefault(
                        owner.room, ["Current"] * len(self.op_data.plan[owner.room])
                    )[owner.index] = replacement
                # 接岗替班先在副本离宿，分床才能使用同次换班腾出的床位。
                projected = self.op_data.project_arrangements([cover_plan])
                dorms = projected.assign_dorm_group(
                    resting_agents,
                    active_groups=active_groups,
                    plan=allocation_plan,
                    reserved_slots=retained_slots | queued_slots,
                )
                if dorms is not None:
                    actual_beds = {bed.position: bed for bed in self.op_data.dorm}
                    for bed in dorms:
                        actual_beds[bed.position].name = bed.name
                        actual_beds[bed.position].time = bed.time
                    dorms = [actual_beds[bed.position] for bed in dorms]
                    break
            else:
                if failure_reasons is not None:
                    failure_reasons.append(
                        "宿舍床位无法满足休息安排：" + "、".join(resting_agents)
                    )
                return
            for agent, replacement in assignments.items():
                x = self.op_data.operators[agent]
                __replacement.append(replacement)
                cover = self.op_data.operators[replacement]
                if agent not in agents and (
                    cover.current_room,
                    cover.current_index,
                ) == (
                    x.room,
                    x.index,
                ):
                    continue
                __plan.setdefault(x.room, ["Current"] * len(self.op_data.plan[x.room]))[
                    x.index
                ] = replacement
            logger.debug(f"当前替换{__replacement}")
            exist_replacement.extend(
                name for name in __replacement if name not in exist_replacement
            )
            logger.debug(dorms)
            for k, v in __plan.items():
                if k not in plan.keys():
                    plan[k] = __plan[k]
                for idx, name in enumerate(__plan[k]):
                    owner = self.op_data.operators.get(self.op_data.plan[k][idx].agent)
                    if name != "Current" and (
                        plan[k][idx] == "Current"
                        or owner is not None
                        and owner.multi_group
                    ):
                        previous_cover = plan[k][idx]
                        if (
                            previous_cover in exist_replacement
                            and previous_cover != name
                        ):
                            exist_replacement.remove(previous_cover)
                        plan[k][idx] = name
            logger.debug(f"当前plan{plan}")
            if dorm_admissions is not None:
                dorm_admissions.update({bed.position: bed.name for bed in dorms})
            return True

    def initialize_operators(self):
        self._confirmed_empty_work_rooms = set()
        self.op_data = Operators(
            self.global_plan,
            facility_levels=getattr(self, "source_plan", {}).get("facility_levels"),
        )
        Operators.current_room_changed_callback = self.current_room_changed
        return self.op_data.init_and_validate()

    @staticmethod
    def _product_switching_enabled():
        return getattr(getattr(config.conf, "product_switching", None), "enable", False)

    def _discard_product_switches(self):
        """停用切换时移除专用任务，释放预留并保留原换班安排。"""
        display_states = getattr(self, "_product_switch_log_states", {})
        for state in tuple(display_states.values()):
            self._publish_product_switch_log(state, "failed", "产物切换已停用")
        display_states.clear()
        self.tasks[:] = [
            task for task in self.tasks if task.type != TaskTypes.SWITCH_PRODUCT
        ]
        for task in self.tasks:
            if getattr(task, "product_shift_locked", False):
                task.time = min(task.time, datetime.now())
            for attr in (
                "pending_product_targets",
                "product_shift_locked",
                "product_lock_slots",
                "product_lock_names",
                "product_switched_before_arrangement",
                "product_switch_progress",
                "product_switch_budget_seconds",
            ):
                if hasattr(task, attr):
                    delattr(task, attr)
        self.tasks.sort(
            key=lambda task: (bool(getattr(task, "execution_failure", None)), task.time)
        )
        selected = getattr(self, "task", None)
        if selected is not None and selected.type == TaskTypes.SWITCH_PRODUCT:
            self.task = None
        self._refresh_deferred_product_reservations()

    def queue_product_switches(self):
        """仅为已识别且与当前排班目标不一致的生产站生成任务。"""
        if not self._product_switching_enabled():
            self._discard_product_switches()
            return
        products = getattr(self.op_data, "products", None)
        if products is None:
            return
        plan = getattr(self.op_data, "plan", {})
        facility_states = getattr(self.op_data, "facility_states", {})
        configured_rooms = set()
        pending_targets = {}
        for task in self.tasks if self._product_switching_enabled() else ():
            pending_targets.update(getattr(task, "pending_product_targets", {}))
        for room, target_product in (products | pending_targets).items():
            room_plan = plan.get(room) or []
            if not room_plan:
                continue
            facility = room_plan[0].facility
            supported = (
                facility == "制造站" and target_product in MANUFACTURE_PRODUCTS
            ) or (facility == "贸易站" and target_product in TRADE_PRODUCTS)
            if not supported:
                continue
            configured_rooms.add(room)

            existing = [
                task
                for task in self.tasks
                if task.type == TaskTypes.SWITCH_PRODUCT
                and task.meta_data.split(",", 1)[0] == room
            ]
            target_meta = product_task_meta(room, target_product)
            empty_manufacture = (
                facility == "制造站" and self._confirmed_empty_manufacture_room(room)
            )
            if room in pending_targets:
                # 关联换班或副表前置任务负责切换，不能被旧排班反向覆盖。
                obsolete_ids = {
                    id(task)
                    for task in existing
                    if not getattr(task, "pending_backup_product_switch", False)
                    and not (empty_manufacture and task.meta_data == target_meta)
                }
                self.tasks[:] = [
                    task for task in self.tasks if id(task) not in obsolete_ids
                ]
                continue
            if empty_manufacture:
                obsolete = {
                    id(task) for task in existing if task.meta_data != target_meta
                }
                self.tasks[:] = [
                    task for task in self.tasks if id(task) not in obsolete
                ]
                continue
            state = facility_states.get(room)
            expected_facility = "manufacture" if facility == "制造站" else "trade"
            if not state or state.get("facility") != expected_facility:
                self.tasks[:] = [
                    task
                    for task in self.tasks
                    if all(task is not previous for previous in existing)
                ]
                logger.debug(
                    f"{self.translate_room(room)}尚无设施状态缓存，暂不生成切换任务"
                )
                continue
            if state.get("product") == target_product:
                # 保留待续的制造切换，配方一致时仍需确认补货。
                obsolete_ids = {
                    id(task)
                    for task in existing
                    if facility != "制造站"
                    or task.meta_data != target_meta
                    or not task.retains_execution
                }
                if obsolete_ids:
                    self.tasks[:] = [
                        task for task in self.tasks if id(task) not in obsolete_ids
                    ]
                    logger.info(
                        f"{self.translate_room(room)}实际产物或订单已符合排班，"
                        "移除待切换任务"
                    )
                continue

            if len(existing) == 1 and existing[0].meta_data == target_meta:
                continue
            self.tasks[:] = [
                task
                for task in self.tasks
                if all(task is not previous for previous in existing)
            ]
            self.tasks.append(
                SchedulerTask(
                    task_type=TaskTypes.SWITCH_PRODUCT,
                    meta_data=target_meta,
                )
            )
            logger.info(
                f"生成{self.translate_room(room)}切换产物或订单的任务：{target_product}"
            )

        self.tasks[:] = [
            task
            for task in self.tasks
            if task.type != TaskTypes.SWITCH_PRODUCT
            or task.meta_data.split(",", 1)[0] in configured_rooms
        ]
        self._hold_empty_manufacture_switches()
        selected = getattr(self, "task", None)
        if (
            selected is not None
            and selected.type == TaskTypes.SWITCH_PRODUCT
            and selected not in self.tasks
        ):
            self.task = None

    def _hold_manufacture_switch_for_staffing(self, task, room):
        if getattr(task, "execution_failure", None):
            return
        self._retain_failed_task(
            task,
            f"{self.translate_room(room)}无人进驻，等待有干员上岗后切换产物",
            (room,),
            dependency=True,
        )
        task.execution_failure["manufacture_staffing_wait"] = room

    def _hold_empty_manufacture_switches(self):
        if not getattr(self, "_confirmed_empty_work_rooms", ()):
            return
        for task in self.tasks:
            if task.type != TaskTypes.SWITCH_PRODUCT:
                continue
            room, product = parse_product_task_meta(task.meta_data)
            if (
                product in MANUFACTURE_PRODUCTS
                and self._confirmed_empty_manufacture_room(room)
                and any(
                    slot.agent in self.op_data.operators
                    for slot in self.op_data.plan.get(room, ())
                )
            ):
                self._hold_manufacture_switch_for_staffing(task, room)

    def _products_after_arrangement(self, plan):
        """在排班快照上推演换班后的副表，不改动真实排班缓存。"""
        if self._initial_mood_read_pending():
            return self.op_data.products, self.op_data.plan
        projected = self.op_data.project_arrangements([plan])

        seen = {tuple(projected.plan_condition)}
        while projected.backup_plans:
            selection = self._evaluate_backup_selection(projected)
            conditions = selection.conditions
            if conditions == projected.plan_condition:
                break
            if tuple(conditions) in seen:
                logger.warning("换班前副表产物推演出现循环，维持当前目标")
                break
            seen.add(tuple(conditions))
            if error := projected.swap_plan(
                conditions, backup_group=selection.group_id
            ):
                raise ValueError(f"换班前副表产物推演失败：{error}")
        return projected.products, projected.plan

    @staticmethod
    def _plan_for_slots(plan, slots):
        return {
            room: [
                name if (room, index) in slots else "Current"
                for index, name in enumerate(names)
            ]
            for room, names in plan.items()
            if any((room, index) in slots for index in range(len(names)))
        }

    def _product_dependent_slots(self, plan, rooms, baseline, projected):
        """用单人变动及撤销单人变动的反事实找出触发副表的槽位。"""
        changed = {
            (room, index)
            for room, names in plan.items()
            for index, name in enumerate(names)
            if name != "Current"
        }
        occupants = {
            (op.current_room, op.current_index): op.name
            for op in self.op_data.operators.values()
        }
        involved = {}
        for room, index in changed:
            name = plan[room][index]
            for operator in (name, occupants.get((room, index))):
                if operator in self.op_data.operators:
                    involved.setdefault(operator, set()).add((room, index))
        held = set()
        for operator, slots in involved.items():
            only, _ = self._products_after_arrangement(
                self._plan_for_slots(plan, slots)
            )
            without, _ = self._products_after_arrangement(
                self._plan_for_slots(plan, changed - slots)
            )
            if any(
                only.get(room) != baseline.get(room)
                or without.get(room) != projected.get(room)
                for room in rooms
            ):
                held.update(slots)
                logger.debug("%s的排班动作影响副表产物", operator)
        return held or changed

    def _reserve_deferred_product_shift(
        self, task, slots, *, deferred=None, targets=None
    ):
        changed = {
            (room, index)
            for room, names in task.plan.items()
            for index, name in enumerate(names)
            if name != "Current"
        }
        if not changed:
            return
        if hasattr(task, "backup_shift_conditions"):
            # 收敛后的上下班是一个整体，不能拆出会让副表条件改变的中间态。
            slots = changed
        if failures := getattr(task, "arrangement_failures", None):
            # 原任务保留正在复核的房间，拆出的其他岗位不继承该房间的提交责任。
            slots = slots | {
                position for position in changed if position[0] in failures
            }
        independent_task = None
        if slots != changed:
            independent = self._plan_for_slots(task.plan, changed - slots)
            independent_task = SchedulerTask(
                task_plan=independent,
                task_type=task.type,
                meta_data=task.meta_data,
            )
            self.tasks.append(independent_task)
            task.plan = self._plan_for_slots(task.plan, slots)
        task.product_shift_locked = True
        task.product_lock_slots = slots
        task.product_lock_names = {
            name
            for room, names in task.plan.items()
            for name in names
            if name in self.op_data.operators
        }
        for room, index in slots:
            if room.startswith("dormitory_"):
                continue
            current = self.op_data.get_current_operator(room, index)
            if current is not None:
                task.product_lock_names.add(current.name)
        if (
            task.plan
            and (deferred is not None or independent_task is not None)
            and not (
                independent_task is None
                and getattr(task, "product_wait_return_task", None) is not None
                and any(
                    pending is task.product_wait_return_task for pending in self.tasks
                )
            )
        ):
            snapshot = build_task_presentation(task, self.op_data)
            descriptions = []
            waits = getattr(deferred, "room_deferrals", ()) or (deferred,)
            blocked = getattr(deferred, "rooms", ())
            for room, target in (
                targets or getattr(task, "pending_product_targets", {})
            ).items():
                if blocked and room not in blocked:
                    continue
                wait = next(
                    (item for item in waits if item is not None and room in item.rooms),
                    deferred,
                )
                definitions = (
                    MANUFACTURE_PRODUCTS
                    if target in MANUFACTURE_PRODUCTS
                    else TRADE_PRODUCTS
                )
                manufacture = target in MANUFACTURE_PRODUCTS
                actual = (
                    getattr(self.op_data, "facility_states", {})
                    .get(room, {})
                    .get("product")
                )
                before = definitions.get(actual)
                after = definitions.get(target)
                previous = (
                    (before.name if manufacture else before.strategy_name)
                    if before
                    else "尚未确认"
                )
                following = (
                    (after.name if manufacture else after.strategy_name)
                    if after
                    else "尚未确认"
                )
                operation = "切换产物" if manufacture else "切换订单类型"
                label = facility_label(room, self.op_data)
                if getattr(wait, "log_reason", None) == "production":
                    descriptions.append(
                        f"{label} 需等待当前产物完成，再{operation} {previous} → {following}"
                    )
                elif getattr(wait, "log_reason", None) == "confirmation":
                    descriptions.append(
                        f"{label} 需等待切换确认时间，再{operation} {previous} → {following}"
                    )
                elif wait is not None:
                    descriptions.append(
                        f"{label} 暂不能{operation} {previous} → {following}（{wait}）"
                    )
            reason = "；".join(descriptions)
            if not reason and deferred is not None:
                reason = str(deferred)
            header = (
                reason + "，" if reason else ""
            ) + f"任务「{snapshot['title']}」暂缓执行："
            snapshot["header"] = header
            logger.info(
                format_task_log_message(snapshot, header).replace("\n", "\n    "),
                extra={"log_task": snapshot},
            )
        if independent_task is not None:
            snapshot = build_task_presentation(independent_task, self.op_data)
            header = f"已生成可先执行的任务「{snapshot['title']}」，执行时间 {independent_task.time}"
            snapshot["header"] = header
            logger.info(
                format_task_log_message(snapshot, header).replace("\n", "\n    "),
                extra={"log_task": snapshot},
            )

    def _deferred_product_locks(self, exclude=None):
        return [
            task
            for task in self.tasks
            if task is not exclude and getattr(task, "product_shift_locked", False)
        ]

    def _refresh_deferred_product_reservations(self):
        locks = self._deferred_product_locks()
        self.op_data.reserved_product_beds = {
            (room, index): names[index]
            for task in locks
            for room, names in task.plan.items()
            if room.startswith("dormitory_")
            for index, name in enumerate(names)
            if name in self.op_data.operators
        }
        self.op_data.reserved_product_replacements = (
            set().union(*(task.product_lock_names for task in locks))
            if locks
            else set()
        )

    def _product_slot_conflicts(self, task):
        conflicts = []
        for lock in self._deferred_product_locks(exclude=task):
            if getattr(lock, "product_wait_return_task", None) is task:
                continue
            recovering = product_wait_resting_replacements(self.op_data, lock)
            slots = {
                (room, index)
                for room, row in task.plan.items()
                for index, name in enumerate(row)
                if name != "Current"
                and (
                    (room, index) in lock.product_lock_slots
                    or name in lock.product_lock_names
                    and not (room.startswith("dorm") and name in recovering)
                )
            }
            if slots:
                conflicts.append((lock, slots))
        return conflicts

    def _defer_conflicting_product_shift_slots(self, task):
        conflicts = self._product_slot_conflicts(task)
        if not conflicts:
            return
        conflicting = set().union(*(slots for _, slots in conflicts))
        changed = {
            (room, index)
            for room, names in task.plan.items()
            for index, name in enumerate(names)
            if name != "Current"
        }
        # 绑组换班保留完整安排和确认责任，不能只执行共享岗位就提交整组状态。
        independent = None
        if (
            changed - conflicting
            and not hasattr(task, "backup_shift_conditions")
            and not getattr(task, "group_shift_transitions", {})
            and not getattr(task, "group_shift_expected", {})
        ):
            if failures := getattr(task, "arrangement_failures", None):
                # 原任务已持有逐房进度，切产物只挂起实际冲突的房间。
                for room in sorted({room for room, _ in conflicting}):
                    if not failures.get(room):
                        self._retain_failed_task(
                            task,
                            "床位或替班已为切产物后的换班预留",
                            [room],
                            dependency=True,
                            arrangement_room=room,
                        )
                        task.execution_failure["product_reservation"] = True
                self._set_arrangement_dispatch(task)
                return
            independent = SchedulerTask(
                time=task.time,
                task_plan=self._plan_for_slots(task.plan, changed - conflicting),
                task_type=task.type,
                meta_data=task.meta_data,
            )
            self.tasks.append(independent)
            task.plan = self._plan_for_slots(task.plan, conflicting)
        dependencies = [lock for lock, _ in conflicts]
        snapshot = build_task_presentation(
            task, self.op_data, predecessors=dependencies
        )
        descriptions, agents = [], []
        for lock, slots in conflicts:
            owner = build_task_presentation(lock, self.op_data)
            agents.extend(
                action["subject"]
                for action in owner["actions"]
                if action["kind"] == "operator"
            )
            for room, names in task.plan.items():
                for index, name in enumerate(names):
                    if (room, index) not in slots:
                        continue
                    if (room, index) in lock.product_lock_slots:
                        position = (
                            f"第{index + 1}张床"
                            if room.startswith("dorm")
                            else f"第{index + 1}位"
                        )
                        label = f"{facility_label(room, self.op_data)} {position}"
                        reserved = lock.plan.get(room, [])
                        resident = reserved[index] if index < len(reserved) else None
                        if resident not in (None, "", "_", "Current", "Free"):
                            description = f"{label}已预留给{resident}"
                            agents.append(resident)
                        else:
                            description = f"{label}已被预留"
                    else:
                        description = f"干员{name}已被预留"
                        agents.append(name)
                    descriptions.append(
                        f"{description}，需等待任务「{owner['title']}」完成"
                    )
        header = (
            "；".join(dict.fromkeys(descriptions))
            + f"，任务「{snapshot['title']}」暂缓执行："
        )
        snapshot["header"] = header
        logger.info(
            format_task_log_message(snapshot, header).replace("\n", "\n    "),
            extra={"log_task": snapshot, "log_agents": list(dict.fromkeys(agents))},
        )
        if independent is not None:
            snapshot = build_task_presentation(independent, self.op_data)
            header = f"已生成可先执行的任务「{snapshot['title']}」，执行时间 {independent.time}"
            snapshot["header"] = header
            logger.info(
                format_task_log_message(snapshot, header).replace("\n", "\n    "),
                extra={"log_task": snapshot},
            )
        raise ProductSwitchDeferred(
            "床位或替班已为切产物后的换班预留", dependencies=dependencies
        )

    def _split_long_product_wait(self, task, error, baseline):
        """实测长等待允许先完成不改变产物的回班，原对象继续持有下班责任。"""
        if (
            task.type != TaskTypes.SHIFT_ON
            or getattr(task, "product_wait_return_task", None) is not None
            or task.retains_execution
            or getattr(task, "backup_shift_active", False)
            or any(
                getattr(task, field, False)
                for field in (
                    "group_shift_expected",
                    "initial_staffing",
                    "exhaust_support",
                    "coordination_admission_plan",
                    "urgent_recovery_request_names",
                    "urgent_recovery_support_names",
                )
            )
        ):
            return
        waits = error.room_deferrals or (error,)
        threshold = datetime.now() + timedelta(minutes=15)
        # 聚合异常给出最近进度时间；整批完成等待按所有已知房间中最晚者判断。
        if (
            any(wait.ready_at is None for wait in waits)
            or max(wait.ready_at for wait in waits) <= threshold
        ):
            return
        transitions = getattr(task, "group_shift_transitions", {})
        returning = {group for group, resting in transitions.items() if not resting}
        departing = {group for group, resting in transitions.items() if resting}
        if not returning or not departing:
            return
        simulation = copy.copy(self)
        simulation.op_data = self.op_data.project_arrangements([])
        simulation.tasks, simulation.waiting_group_shifts = copy.deepcopy(
            (
                [pending for pending in self.tasks if pending is not task],
                getattr(self, "waiting_group_shifts", []),
            )
        )
        simulation._refresh_deferred_product_reservations()
        intent = {}
        for group in returning:
            for name in simulation.op_data.shift_group_members(group):
                operator = simulation.op_data.operators[name]
                if operator.room and not operator.room.startswith("dorm"):
                    intent.setdefault(
                        operator.room,
                        ["Current"] * len(simulation.op_data.plan[operator.room]),
                    )[operator.index] = name
        if not intent:
            return
        early = SchedulerTask(task_type=TaskTypes.SHIFT_ON, task_plan=intent)
        simulation.task = early
        try:
            simulation._prepare_group_shift(early)
            simulation._prepare_shift_backup(early)
            simulation._prepare_group_shift(early)
            if any(getattr(early, "group_shift_transitions", {}).values()):
                return
            conditions = getattr(
                early, "backup_shift_conditions", simulation.op_data.plan_condition
            )
            backup_group = getattr(
                early, "backup_group", simulation.op_data.backup_group
            )
            if simulation.op_data.swap_plan(
                conditions, refresh=True, backup_group=backup_group
            ):
                return
            projected = simulation.op_data.project_arrangements([early.plan])
            projected.commit_group_shifts(early.group_shift_transitions)
            retained_dorm = {}
            for room, names in task.plan.items():
                if not room.startswith("dorm"):
                    continue
                for index, name in enumerate(names):
                    operator = projected.operators.get(name)
                    if operator is not None and (
                        operator.group not in departing
                        and not any(
                            binding["group"] in departing
                            for binding in operator.group_bindings
                        )
                        and not operator.is_working()
                    ):
                        retained_dorm.setdefault(room, ["Current"] * len(names))[
                            index
                        ] = name
            _merge_shift_transition(early.plan, retained_dorm, projected)
            projected = simulation.op_data.project_arrangements([early.plan])
            projected.commit_group_shifts(early.group_shift_transitions)
            simulation.op_data = projected
            reserved_names, reserved_slots, _, _ = (
                simulation._dorm_recovery_reservations(simulation.tasks)
            )
            fill = plan_dorm_fill(
                projected,
                simulation.tasks,
                empty_only=True,
                reserved_names=reserved_names,
                reserved_slots=reserved_slots,
                defer_allocation=True,
            )
            if fill is not None:
                _merge_shift_transition(early.plan, fill.plan, projected)
            early.plan = prioritize_new_dorm_recovery(
                projected, early.plan, reserved_slots, reserved_names=reserved_names
            )
            early.plan = plan_dorm_isolation(
                projected, early.plan, reserved_slots, reserved_names=reserved_names
            )
            # 回班和补床也可能触发产物条件；这时两批均继续等待。
            products, _ = self._products_after_arrangement(early.plan)
            if products != baseline:
                return
            after_return = simulation.op_data.project_arrangements([early.plan])
            after_return.commit_group_shifts(early.group_shift_transitions)
            selection = self._evaluate_backup_selection(after_return)
            if selection.conditions != conditions or selection.group_id != backup_group:
                return
            simulation.op_data = after_return
            # 从原最终安排提取下班目标，再按提前回班后的真实位置重建恢复床位。
            slots = set()
            for room, names in task.plan.items():
                for index, name in enumerate(names):
                    if name == "Current":
                        continue
                    owner = (
                        self.op_data.operators.get(name)
                        if room.startswith("dorm")
                        else self.op_data.operators.get(
                            self.op_data.plan[room][index].agent
                        )
                    )
                    if owner is not None and (
                        owner.group in departing
                        or any(
                            binding["group"] in departing
                            for binding in owner.group_bindings
                        )
                    ):
                        slots.add((room, index))
            remaining = SchedulerTask(
                task_type=task.type,
                task_plan=self._plan_for_slots(task.plan, slots),
            )
            remaining.group_shift_transitions = {group: True for group in departing}
            remaining.coordination_request_names = [
                name
                for name in getattr(task, "coordination_request_names", ())
                if (operator := after_return.operators.get(name)) is not None
                and (
                    operator.group in departing
                    or any(
                        binding["group"] in departing
                        for binding in operator.group_bindings
                    )
                )
            ]
            if set(getattr(task, "coordination_request_names", ())) - set(
                remaining.coordination_request_names
            ):
                return
            remaining.ordinary_coordination = bool(remaining.coordination_request_names)
            simulation.task = remaining
            simulation.tasks = [
                pending for pending in simulation.tasks if pending is not early
            ]
            simulation._prepare_group_shift(remaining)
            simulation._prepare_shift_backup(remaining)
            simulation._prepare_group_shift(remaining)
            if any(
                group not in departing or not resting
                for group, resting in remaining.group_shift_transitions.items()
            ):
                return
            final_products, _ = simulation._products_after_arrangement(remaining.plan)
            original_products, _ = self._products_after_arrangement(task.plan)
            if final_products != original_products:
                return
            final = after_return.project_arrangements([])
            if final.swap_plan(
                getattr(remaining, "backup_shift_conditions", final.plan_condition),
                refresh=True,
                backup_group=getattr(remaining, "backup_group", final.backup_group),
            ):
                return
            final._apply_projected_arrangements([remaining.plan])
            for room, names in task.plan.items():
                for index, name in enumerate(names):
                    if name == "Current":
                        continue
                    if name == "":
                        if final.get_current_operator(room, index) is not None:
                            return
                        continue
                    if name == "Free":
                        if not any(
                            index < len(step.plan.get(room, ()))
                            and step.plan[room][index] != "Current"
                            for step in (early, remaining)
                        ):
                            return
                        continue
                    if room.startswith("dorm"):
                        if not final.operators[name].is_resting():
                            return
                    elif (
                        actual := final.get_current_operator(room, index)
                    ) is None or actual.name != name:
                        return
        except (ProductSwitchDeferred, ValueError):
            # 不能证明前后两批均可执行时保留原批次，不制造新的恢复或重试时间。
            return
        early.product_wait_independent_return = True
        early.execution_retained = True
        early.dorm_fill_plan = {
            room: list(names)
            for room, names in early.plan.items()
            if room.startswith("dorm")
        }
        for field in (
            "backup_shift_intent",
            "backup_shift_conditions",
            "backup_group",
            "backup_explicit_slots",
            "backup_retention_releases",
            "backup_retention_admissions",
            "backup_retention_empty_slots",
            "group_shift_transitions",
            "group_shift_expected",
            "dorm_fill_plan",
            "ordinary_coordination",
            "coordination_request_names",
        ):
            task.__dict__.pop(field, None)
            if hasattr(remaining, field):
                setattr(task, field, copy.deepcopy(getattr(remaining, field)))
        task.plan = remaining.plan
        task.product_wait_return_task = early
        self.tasks.append(early)
        retained_snapshot = build_task_presentation(
            task, after_return, predecessors=(early,)
        )
        retained_snapshot["backups"] = [
            change for change in retained_snapshot["backups"] if change["name"].strip()
        ]
        descriptions = []
        targets = getattr(task, "pending_product_targets", None) or {
            room: target
            for room, target in original_products.items()
            if target != baseline.get(room)
        }
        for room, target in targets.items():
            if error.rooms and room not in error.rooms:
                continue
            room_wait = next((item for item in waits if room in item.rooms), None)
            wait = room_wait or error
            definitions = (
                MANUFACTURE_PRODUCTS
                if target in MANUFACTURE_PRODUCTS
                else TRADE_PRODUCTS
            )
            manufacture = target in MANUFACTURE_PRODUCTS
            actual = self.op_data.facility_states.get(room, {}).get("product")
            before = definitions.get(actual)
            after = definitions.get(target)
            previous = (
                (before.name if manufacture else before.strategy_name)
                if before
                else "尚未确认"
            )
            following = (
                (after.name if manufacture else after.strategy_name)
                if after
                else "尚未确认"
            )
            operation = "切换产物" if manufacture else "切换订单类型"
            transition = f"{facility_label(room, self.op_data)} {operation} {previous} → {following}"
            reason = str(wait)
            if reason.startswith(("无人机不足", "批量切产物无人机不足")):
                transition += "时无人机不足"
            elif getattr(wait, "log_reason", None) == "production":
                transition += "时当前产物尚未完成"
            elif getattr(wait, "log_reason", None) == "confirmation":
                transition += "的确认时间尚未到达"
            else:
                transition += f"暂缓（{reason}）"
            ready_at = (
                room_wait.ready_at
                if room_wait is not None
                else max(item.ready_at for item in waits)
            )
            duration = format_wait_duration(
                math.ceil((ready_at - datetime.now()).total_seconds())
            ).replace(" 分", " 分钟")
            descriptions.append(f"{transition}，预计还需等待 {duration}")
        if not descriptions:
            duration = format_wait_duration(
                math.ceil(
                    (
                        max(item.ready_at for item in waits) - datetime.now()
                    ).total_seconds()
                )
            ).replace(" 分", " 分钟")
            descriptions.append(f"{error}，预计还需等待 {duration}")
        header = (
            "；".join(descriptions)
            + f"，任务「{retained_snapshot['title']}」暂缓执行："
        )
        retained_snapshot["header"] = header
        logger.info(
            format_task_log_message(retained_snapshot, header).replace("\n", "\n    "),
            extra={"log_task": retained_snapshot},
        )
        early_snapshot = build_task_presentation(early, self.op_data)
        early_snapshot["backups"] = [
            change for change in early_snapshot["backups"] if change["name"].strip()
        ]
        header = (
            f"已生成可先执行的任务「{early_snapshot['title']}」，执行时间 {early.time}"
        )
        early_snapshot["header"] = header
        logger.info(
            format_task_log_message(early_snapshot, header).replace("\n", "\n    "),
            extra={"log_task": early_snapshot},
        )

    def _switch_products_before_arrangement(self, task):
        """把将由本次换班触发的切产物作为换班的前置操作。"""
        if not self._product_switching_enabled():
            self._discard_product_switches()
            return
        if not (
            getattr(task, "pending_product_targets", {})
            or getattr(task, "product_shift_locked", False)
        ) and (
            any(
                pending is not task and getattr(pending, "backup_shift_active", False)
                for pending in self.tasks
            )
            or any(
                pending.type == TaskTypes.FIAMMETTA and pending.time <= datetime.now()
                for pending in task_view(self.tasks, TaskScope.DISPATCH, self.op_data)
            )
        ):
            # 独立换人沿用生效配置，前一轮换班或充能完成后再推演产物。
            return
        if not getattr(self.op_data, "products", None) and not any(
            getattr(plan, "products", None)
            for plan in getattr(self.op_data, "backup_plans", [])
        ):
            return
        baseline = self.op_data.products
        baseline, _ = self._products_after_arrangement({})
        products, projected_plan = self._products_after_arrangement(task.plan)
        queued = [
            pending
            for pending in self.tasks
            if pending.type == TaskTypes.SWITCH_PRODUCT
            and pending.time <= datetime.now()
            and not getattr(pending, "execution_failure", None)
        ]
        queued_rooms = {
            parse_product_task_meta(pending.meta_data)[0] for pending in queued
        }
        targets = {}
        switches = []
        for room, target in products.items():
            if target == baseline.get(room) and room not in queued_rooms:
                continue
            room_plan = projected_plan.get(room) or []
            if not room_plan:
                continue
            facility = room_plan[0].facility
            valid = (facility == "制造站" and target in MANUFACTURE_PRODUCTS) or (
                facility == "贸易站" and target in TRADE_PRODUCTS
            )
            if not valid:
                continue
            actual = self.op_data.facility_states.get(room, {}).get("product")
            if actual == target or (
                actual is None and target == self.op_data.products.get(room)
            ):
                continue
            if (
                facility == "制造站"
                and self._confirmed_empty_manufacture_room(room)
                and any(slot.agent in self.op_data.operators for slot in room_plan)
            ):
                # 空站先等排班补岗，其他房间的换班可以继续执行。
                continue
            targets[room] = target
            switches.append(
                SchedulerTask(
                    task_type=TaskTypes.SWITCH_PRODUCT,
                    meta_data=product_task_meta(room, target),
                )
            )
        if switches:
            task.pending_product_targets = targets
            try:
                self.switch_base_products(switches, before_arrangement=True)
            except ProductSwitchDeferred as error:
                self._split_long_product_wait(task, error, baseline)
                slots = self._product_dependent_slots(
                    task.plan, targets, baseline, products
                )
                self._reserve_deferred_product_shift(
                    task, slots, deferred=error, targets=targets
                )
                self._refresh_deferred_product_reservations()
                raise
        unfinished = {
            room: target
            for room, target in targets.items()
            if self.op_data.facility_states.get(room, {}).get("product") != target
        }
        if unfinished:
            raise ProductSwitchFailed(
                f"换班前切换实测未达到目标：{unfinished}", unfinished
            )
        # 只撤销最终目标已实测满足的到期切换；未完成房间仍保留原任务。
        settled = {
            id(pending)
            for pending in queued
            for room, _ in (parse_product_task_meta(pending.meta_data),)
            if room in products
            and self.op_data.facility_states.get(room, {}).get("product")
            == products[room]
        }
        self.tasks[:] = [
            pending for pending in self.tasks if id(pending) not in settled
        ]
        if switches:
            task.product_switched_before_arrangement = True

    def _refresh_orders_after_product_switch(self):
        """产物切换及驻员安排完成后，作废旧订单估计并请求重新读取。"""
        rooms = set(self.op_data.run_order_rooms)
        if not rooms:
            return
        self._invalidate_order_estimates(rooms)
        refreshes = {}
        for room in sorted(rooms):
            refresh = self._queue_order_refresh(room)
            if refresh is not None:
                refreshes[room] = refresh
        if refreshes:
            self._remember_order_read_log_cohort(refreshes)

    def check_fia(self):
        if self._emergency_frozen():
            state = self.emergency_state
            targets = state.get("fia_targets", [])
            if not targets:
                return None, None
            fia = self.op_data.operators.get("菲亚梅塔")
            for room, row in state.get("dorm_layout", {}).items():
                if "菲亚梅塔" in row:
                    index = row.index("菲亚梅塔")
                    if (
                        fia is not None
                        and self.op_data.plan[room][index].agent == "菲亚梅塔"
                        and (fia.current_room, fia.current_index) == (room, index)
                    ):
                        return targets, room
            return None, None
        if "菲亚梅塔" in self.op_data.operators.keys() and self.op_data.operators[
            "菲亚梅塔"
        ].room.startswith("dormitory"):
            return self.op_data.operators[
                "菲亚梅塔"
            ].replacement, self.op_data.operators["菲亚梅塔"].room
        return None, None

    def scene_graph_navigation(
        self, scene, *, restart_on_unknown=False, stop_when=None
    ):
        # 上层恢复仍须先取消读单后迟到的暂选，才能交回通用场景图。
        if "_order_return_unresolved" in self.__dict__:
            self._return_after_order_countdown()
            if scene == Scene.INFRA_MAIN:
                return
        return super().scene_graph_navigation(
            scene, restart_on_unknown=restart_on_unknown, stop_when=stop_when
        )

    def collect_recycling(self):
        """Collect only a visible ready marker in the recycling facility."""
        if getattr(self, "_recycle_unavailable", False) is True:
            return False
        central = self.find("control_central")
        if central is None:
            return False
        room = segment.base(
            self.recog.img,
            central,
            right_side_room_order=config.conf.right_side_room_order,
        )["recycle"]
        (left, top), _, (right, bottom), _ = room
        if left < 0 or top < 0 or right > 1920 or bottom > 1080:
            return False
        # The ready hexagon is cyan and overlaps the facility's upper-right edge.
        size = max(24, round((bottom - top) * 0.65))
        region = self.recog.img[
            max(0, round(top) - size // 4) : round(top) + size,
            round(right) - size : min(1920, round(right) + size // 4),
        ]
        hsv = cv2.cvtColor(region, cv2.COLOR_RGB2HSV)
        ready = cv2.inRange(hsv, (80, 80, 120), (100, 255, 255))
        if cv2.countNonZero(ready) < size * size * 0.08:
            return False
        self._tap_recycling_collection((int(right - size / 3), int(top + size / 3)))
        return True

    def _handle_room_entry_reward(self, room):
        if room != "recycle" or self.scene() != Scene.MATERIEL:
            return False
        if not getattr(self, "_recycling_pending", None):
            self._recycling_pending = {"id": str(uuid4())}
        self._finish_recycling_collection()
        return True

    def _tap_recycling_collection(self, pos):
        if getattr(self, "_recycle_unavailable", False) is True:
            return
        self._recycling_pending = {"id": str(uuid4())}
        self.tap(pos)
        for attempt in range(3):
            if self.scene() == Scene.MATERIEL:
                self._finish_recycling_collection()
                return True
            if attempt < 2:
                self.sleep(0.25)
        self._recycling_pending = None
        return False

    def _read_recycling_operators(self):
        if getattr(self, "_recycle_unavailable", False) is True:
            return None
        self.scene_graph_navigation(Scene.INFRA_MAIN)
        self.enter_room("recycle")
        if self.detect_room() != "recycle":
            return None
        self.turn_on_room_detail("recycle")
        names = []
        tops = (
            (135,) if getattr(self.op_data, "recycle_capacity", 2) == 1 else (135, 344)
        )
        for top in tops:
            if self.find("infra_no_operator", scope=((1288, top), (1869, top + 191))):
                continue
            name = self.read_screen(
                cropimg(self.recog.gray, ((1460, top + 25), (1785, top + 80))),
                type="name",
            )
            if not name or name in names:
                return None
            names.append(name)
        return names

    def _finish_recycling_collection(self):
        from arknights_mower.utils.recycling import (
            read_recycling_materials,
            recycling_notifications_overlap_reward_row,
        )

        event = self._recycling_pending
        if not event.get("recorded"):
            event.setdefault("at", datetime.now().timestamp())
            materials = None
            notification_deadline = None
            notification_waits = 0
            for attempt in range(5):
                observed = read_recycling_materials(self.recog.img)
                # 读不全且提示可能遮住奖励时，等待提示消失；整次确认共用五秒预算。
                while (
                    observed is None
                    and notification_waits < 10
                    and recycling_notifications_overlap_reward_row(self.recog.img)
                ):
                    if notification_deadline is None:
                        notification_deadline = monotonic() + 5
                    remaining = notification_deadline - monotonic()
                    if remaining <= 0:
                        break
                    self.sleep(min(0.5, remaining))
                    notification_waits += 1
                    observed = read_recycling_materials(self.recog.img)
                if observed:
                    materials = observed
                    break
                if attempt < 4:
                    self.sleep(0.3)
            if materials is None:
                self.recog.save_screencap("recycling")
                logger.error("回收站材料未完整识别，记录保留为未知，请查看收取截图")
            save_recycling_collection(event["id"], event["at"], None, materials)
            event["recorded"] = True
        if self.scene() == Scene.MATERIEL:
            self.tap((960, 960))
            if self.scene() == Scene.MATERIEL:
                return
        try:
            names = self._read_recycling_operators()
        except (MowerExit, DeviceRecoveryError, SharedADBError):
            raise
        except Exception as exc:
            logger.warning(f"回收站进驻干员读取失败，保留未知：{exc}")
            names = None
        if names is not None:
            update_recycling_operators(event["id"], names)
        else:
            logger.warning("回收站进驻干员未确认，本次收取记录保留未知")
        from arknights_mower.utils.recycling_report import report_recycling_collection

        report_recycling_collection(event["id"])
        self._recycling_pending = None
        self.scene_graph_navigation(Scene.INFRA_MAIN)

    def todo_list(self) -> None:
        """处理基建 Todo 列表"""
        tapped = False
        collect = {
            "bill": "订单",
            "factory": "制造站产物",
            "trust": "信赖",
            "recycle": "回收站产物",
        }
        if self.last_execution["todo"] is None or self.last_execution[
            "todo"
        ] <= datetime.now() - timedelta(minutes=15):
            for res, name in collect.items():
                if (
                    res == "recycle"
                    and getattr(self, "_recycle_unavailable", False) is True
                ):
                    continue
                if pos := self.find(f"infra_collect_{res}"):
                    logger.info(f"收取{name}")
                    if res == "recycle":
                        if self._tap_recycling_collection(pos):
                            self.last_execution["todo"] = datetime.now()
                            return
                    else:
                        self.tap(pos)
                    tapped = True
            self.last_execution["todo"] = datetime.now()
        if not tapped:
            # 点击右上角的通知图标
            # 可能被产物收取提示挡住，所以直接点位置
            self.tap((1840, 140))
            # 启动时可能已停在收取面板。心情实读或更新重排前关面板仍须保留待办。
            if not self._initial_mood_read_pending() and not getattr(
                self, "_update_replan_pending", False
            ):
                self.todo_task = True

    def _run_clue_flow(self):
        task = getattr(self, "task", None)
        if getattr(task, "credit_shop_continuation", None) is not None:
            result = self._continue_clue_shop(task)
        else:
            try:
                result = self.clue_new()
            except CreditShopIncomplete:
                self.last_clue = datetime.now()
                raise
            if result is False:
                self._retain_clue_access_record_failure(task)
            else:
                self.last_clue = datetime.now()
        if result is False:
            return False
        self.skip(["collect_notification"])

    def _clue_receipt_observation(self):
        revision = getattr(self.op_data, "room_observations", {}).get("meeting", 0)
        scene = getattr(self.recog, "scene", None)
        frame = getattr(self.recog, "_img", None)
        if frame is None or scene not in CLUE_RECEIPT_SCENES:
            scene = None
        card = None
        if scene == Scene.CLUE_RECEIVE:
            try:
                card = clue_card_number(frame[122:338, 1305:1467])
            except (OSError, cv2.error):
                # 原异常可能正是模板无法读取，保留失败任务时只记未知编号。
                pass
        return {"room": revision, "scene": scene, "card": card}

    @staticmethod
    def _resume_clue_receipt(task, current):
        previous = task.execution_failure["snapshot"]
        if (
            current["room"] > previous["room"]
            or current["scene"] not in (None, previous["scene"])
            or current["card"] not in (None, previous["card"])
        ):
            del task.execution_failure
            del task.clue_receipt_pending
            task.execution_retained = True

    def _retain_clue_receipt_failure(self, task, error):
        task.clue_receipt_pending = True
        self._retain_failed_task(
            task, str(error), ("meeting",), dependency=True, log_group="clue"
        )

    def _retain_clue_access_record_failure(self, task):
        if task is not None and task.type in (TaskTypes.CLUE, TaskTypes.CLUE_PARTY):
            task.__dict__.pop("credit_shop_pending", None)
            task.clue_access_record_pending = True
            self._retain_failed_task(
                task,
                "访问记录关闭未确认",
                ("meeting",),
                dependency=True,
                log_group="clue",
            )

    def _continue_clue_shop(self, task):
        result = self._run_clue_shop(resume=task.credit_shop_continuation)
        if result is False:
            self._retain_clue_access_record_failure(task)
        else:
            task.__dict__.pop("credit_shop_pending", None)
            task.__dict__.pop("credit_shop_continuation", None)
        return result

    def _resume_queued_clue_shop(self):
        task = next(
            (
                task
                for task in getattr(self, "tasks", ())
                if task.type in (TaskTypes.CLUE, TaskTypes.CLUE_PARTY)
                and getattr(task, "credit_shop_continuation", None) is not None
            ),
            None,
        )
        if task is None:
            return False
        if task.time > datetime.now():
            return True
        if pending := getattr(task, "credit_shop_pending", None):
            if self.scene() not in (
                Scene.SHOP_CREDIT,
                Scene.SHOP_CREDIT_CONFIRM,
                Scene.MATERIEL,
            ):
                self.scene_graph_navigation(Scene.SHOP_CREDIT)
            if not CreditShop.can_resume(
                self.recog,
                pending,
                periodic_continuation=(
                    task.credit_shop_continuation if self.task is None else None
                ),
            ):
                return True
            task.__dict__.pop("execution_failure", None)
        elif getattr(task, "execution_failure", None):
            return True
        try:
            result = self._continue_clue_shop(task)
        except CreditShopIncomplete as error:
            self._retain_credit_shop_failure(task, error)
        else:
            if result is not False:
                self.tasks[:] = [queued for queued in self.tasks if queued is not task]
        return True

    def _run_clue_shop(self, *, settlement_checked=None, resume=None):
        on_demand = (
            resume["on_demand"] if resume is not None else self._clue_credit_enabled()
        )
        if on_demand:
            kwargs = {"settlement_checked": settlement_checked}
            if resume is None:
                kwargs["resume_queued"] = self._resume_queued_clue_shop
            else:
                kwargs["resume"] = resume
            return self._run_on_demand_clue_shop(**kwargs)
        conf = config.conf
        if getattr(
            conf,
            "should_run_mower_mall",
            getattr(conf, "maa_mall_enable", True)
            and getattr(conf, "maa_mall_mode", "maa") == "mower",
        ):
            if resume is None and self._resume_queued_clue_shop():
                return
            shop_solver = CreditShop(self.device, self.recog)
            try:
                if resume is None:
                    shop_solver.run()
                else:
                    shop_solver.run(resume=resume.get("reward"))
            except CreditShopIncomplete as e:
                e.continuation = {"on_demand": False, "reward": e.pending_reward}
                raise
            self.scene_graph_navigation(Scene.INFRA_MAIN)

    def _clue_receive_credit_capped(self):
        """确认接收页底部显示今日接受信用已达上限。"""
        if self.scene() != Scene.CLUE_RECEIVE:
            return False
        if rapidocr.engine is None:
            rapidocr.initialize_ocr()
        result = rapidocr.engine(
            cropimg(self.recog.img, ((1275, 900), (1920, 975))),
            use_det=True,
            use_cls=False,
            use_rec=True,
        )[0]
        return any(
            score >= 0.9 and "".join(text.split()) == "今日接受信用已达上限"
            for _, text, score in result or []
        )

    def clue_new(self):
        if getattr(self, "_clue_access_record_exhausted", False):
            self.recog.update()
            if not self._clue_access_record_cleared():
                return False
            self._clue_access_record_exhausted = False
        receiving_friend_clue = False
        try:
            settlement_checked = None
            logger.info("基建：线索", extra={"log_group": "clue"})
            self.scene_graph_navigation(Scene.INFRA_MAIN)
            if (
                getattr(self, "_clue_access_record_exhausted", False)
                and not self._clue_access_record_cleared()
            ):
                return False
            self.enter_room("meeting", log_group="clue")

            clue_size = (162, 216)
            clue_top_left = {
                "daily": (1118, 334),
                "receive": (1305, 122),
                "give_away": (30, 208),
                # 摆放线索界面，线索框的左上角
                1: (72, 228),
                2: (374, 334),
                3: (679, 198),
                4: (1003, 265),
                5: (495, 660),
                6: (805, 573),
                7: (154, 608),
            }
            dot_offset = (168, -8)
            main_offset = (425, 0)
            main_time_offset = (443, 257)

            def va(a, b):
                return a[0] + b[0], a[1] + b[1]

            def tl2p(top_left):
                return top_left, va(top_left, clue_size)

            def is_orange(dot):
                orange_dot = (255, 104, 1)
                return all([abs(dot[i] - orange_dot[i]) < 3 for i in range(3)])

            clue_scope = {}
            for index, top_left in clue_top_left.items():
                clue_scope[index] = tl2p(top_left)
            clue_dots = {}
            main_dots = {}
            main_time = {}
            main_scope = {}
            for i in range(1, 8):
                clue_dots[i] = va(clue_top_left[i], dot_offset)
                main_dots[i] = va(clue_dots[i], main_offset)
                main_time[i] = va(clue_top_left[i], main_time_offset)
                main_scope[i] = tl2p(va(clue_top_left[i], main_offset))

            class ClueTaskManager:
                def __init__(self):
                    # 操作顺序：信息板信用、领取每日线索、接收好友线索、摆线索、送线索、更新线索交流结束时间
                    self.task_list = [
                        "message_board",
                        "daily",
                        "receive",
                        "place",
                        "give_away",
                        "party_time",
                    ]
                    self.task = self.task_list[0]

                def complete(self, task):
                    task = task or self.task
                    if task in self.task_list:
                        self.task_list.remove(task)
                    self.task = self.task_list[0] if self.task_list else None

            tm_thres = 0.6

            def clue_cls(scope):
                scope_dict = clue_scope if isinstance(scope, str) else main_scope
                img = cropimg(self.recog.img, scope_dict[scope])
                for i in range(1, 8):
                    res = loadres(f"clue/{i}")
                    result = cv2.matchTemplate(img, res, cv2.TM_CCOEFF_NORMED)
                    min_val, max_val, min_loc, max_loc = cv2.minMaxLoc(result)
                    if max_val > tm_thres:
                        return i
                return None

            exit_pos = (1239, 144)

            ctm = ClueTaskManager()

            clue_status = {}
            placed_clues = frozenset()

            def place_index():
                for cl, st in clue_status.items():
                    if st in ["available", "self", "available_self_only"]:
                        return cl, st
                return None, None

            def detect_unlock():
                unlock_pos = self.find("clue/button_unlock")
                if unlock_pos is None:
                    return None
                color = self.get_color(self.get_pos(unlock_pos))
                if all(color > [252] * 3):
                    return unlock_pos
                return None

            while ctm.task:
                receiving_friend_clue = False
                scene = self.scene()

                if scene == Scene.INFRA_DETAILS:
                    logger.debug("INFRA_DETAILS", extra={"log_group": "clue"})
                    if ctm.task == "message_board":
                        if not config.conf.clue_message_board_enable:
                            self._prepare_clue_room()
                            ctm.complete("message_board")
                            continue
                        if self._clue_credit_enabled():
                            if get_server_weekday() == 6:
                                logger.info(
                                    "上周信息板结算将在周一 04:00 过期，准备打开信息板领取，本次不领取本周信用",
                                    extra={"log_group": "clue"},
                                )
                                settlement_checked = self._collect_clue_message_board(
                                    collect_current=False
                                )
                                if (
                                    getattr(
                                        self, "_clue_access_record_exhausted", False
                                    )
                                    and not self._clue_access_record_cleared()
                                ):
                                    return False
                                if not settlement_checked:
                                    self.scene_graph_navigation(Scene.INFRA_MAIN)
                                    if (
                                        getattr(
                                            self, "_clue_access_record_exhausted", False
                                        )
                                        and not self._clue_access_record_cleared()
                                    ):
                                        return False
                                    self.enter_room("meeting", log_group="clue")
                            else:
                                self._prepare_clue_room()
                            ctm.complete("message_board")
                            continue
                        # 普通领取与按需领取共用打开流程，领取规则保持原样。
                        bottom_left = (680, 1000)
                        logger.info(
                            "信息板按需领取未生效，按常规流程打开信息板领取可用信用",
                            extra={"log_group": "clue"},
                        )
                        if self._open_clue_message_board():
                            if collect := self.find("clue/message_board_collect"):
                                logger.info(
                                    "领取信息板信用", extra={"log_group": "clue"}
                                )
                                self.tap(collect)
                                for _ in range(6):
                                    self.sleep(0.5)
                                    self.recog.update()
                                    if not self.find("clue/message_board_collect"):
                                        # 领取后弹「领取物资」确认页，点任意位置关掉
                                        self.tap(bottom_left)
                                        break

                            self.back()
                            # 等淡出结束、确实回到房间详情页再往下走，否则后续的
                            # tap((330, 1000)) 会打在还在淡出的信息板上
                            for _ in range(4):
                                self.recog.update()
                                if self.scene() == Scene.INFRA_DETAILS:
                                    break
                                self.sleep(0.5)
                        if (
                            getattr(self, "_clue_access_record_exhausted", False)
                            and not self._clue_access_record_cleared()
                        ):
                            return False
                        ctm.complete("message_board")
                    elif ctm.task == "party_time":
                        self.wait_product_complete(log_group="clue")
                        if pos := self.find("clue/check_party"):
                            logger.debug("tap", extra={"log_group": "clue"})
                            self.tap(pos)
                        party_time = self.read_party_time()
                        if party_time is not None and party_time > datetime.now():
                            self.set_detected_party_time(party_time)
                            logger.info(
                                f"线索交流结束时间：{self.party_time}",
                                extra={"log_group": "clue"},
                            )
                            if not find_next_task(
                                self.tasks,
                                task_type=TaskTypes.CLUE_PARTY,
                                scope=TaskScope.PENDING,
                            ):
                                self.tasks.append(
                                    SchedulerTask(
                                        time=self._clue_flow_resume_time(
                                            self.party_time
                                        )
                                        or self.party_time - timedelta(milliseconds=1),
                                        task_type=TaskTypes.CLUE_PARTY,
                                    )
                                )
                        else:
                            self.set_detected_party_time(None)
                            logger.info(
                                "线索交流未开启或已结束", extra={"log_group": "clue"}
                            )
                        # party_time 是副表表达式可引用的状态。界面确认状态后立即
                        # 重算，不能等下一轮调度，否则跃跃等会客室副表不会及时触发。
                        self.backup_plan_solver()
                        ctm.complete("party_time")
                    else:
                        # 点击左下角，关闭进驻信息，进入线索界面
                        self.tap((330, 1000))

                elif scene == Scene.CLUE_ACCESS_RECORD:
                    if not self._wait_clue_message_board():
                        self._clue_access_record_exhausted = True
                        return False

                elif scene == Scene.CLUE_MESSAGE_BOARD:
                    # 停在信息板页面上：退回房间详情，后面的任务都在那里继续。
                    # 兜底用——message_board 分支正常会自己退出来，这里接住
                    # 淡出中途被识别成信息板、或者上一次没退干净的情况
                    logger.debug("CLUE_MESSAGE_BOARD", extra={"log_group": "clue"})
                    self.back()

                elif scene == Scene.INFRA_CONFIDENTIAL:
                    logger.debug("INFRA_CONFIDENTIAL", extra={"log_group": "clue"})
                    if ctm.task == "message_board":
                        # 进房后可能已在线索板，先返回房间处理信息板，再继续领取和摆放。
                        self.back()
                    elif ctm.task == "daily":
                        # 检查是否领过线索
                        daily_scope = ((1815, 200), (1895, 250))
                        if self.find("clue/badge_new", scope=daily_scope):
                            self.tap((1800, 270))
                        else:
                            ctm.complete("daily")
                    elif ctm.task == "receive":
                        receive_scope = ((1815, 360), (1895, 410))
                        if self.find("clue/badge_new", scope=receive_scope):
                            self.ctap((1800, 430))
                        else:
                            ctm.complete("receive")
                    elif ctm.task == "place":
                        if fast_place := self.find("clue/fast_place"):
                            logger.info("快速摆放线索", extra={"log_group": "clue"})
                            self.tap(fast_place, interval=2)
                            if unlock_pos := detect_unlock():
                                self.tap(unlock_pos)
                        ctm.complete("place")
                    elif ctm.task == "give_away":
                        observed_placed = self._read_placed_clue_numbers()
                        # 取帧时可能已进入赠送页，不能用非线索板的空结果覆盖已确认编号。
                        if observed_placed is None:
                            logger.debug(
                                "读取板上编号时页面已切换，保留上次结果：%s",
                                sorted(placed_clues),
                                extra={"log_group": "clue"},
                            )
                            continue
                        placed_clues = observed_placed
                        logger.debug(
                            "线索板已摆放编号：%s",
                            sorted(placed_clues),
                            extra={"log_group": "clue"},
                        )
                        self.ctap((1799, 578))
                    elif ctm.task == "party_time":
                        self.back()

                elif scene == Scene.CLUE_DAILY:
                    logger.debug("CLUE_DAILY", extra={"log_group": "clue"})
                    if not self.find(
                        "clue/icon_notification", scope=((1400, 0), (1920, 400))
                    ) and (clue := clue_cls("daily")):
                        logger.info(
                            f"领取今日线索（{clue}号）", extra={"log_group": "clue"}
                        )
                        self.tap_element("clue/button_get")
                        ctm.complete("daily")
                    else:
                        # 今日线索已领取，点X退出
                        self.tap((1484, 152))

                elif scene == Scene.CLUE_RECEIVE:
                    logger.debug("CLUE_RECEIVE", extra={"log_group": "clue"})
                    if ctm.task != "receive":
                        self.ctap(exit_pos)
                        continue
                    receiving_friend_clue = True
                    self.wait_product_complete(log_group="clue")
                    if self.scene() != Scene.CLUE_RECEIVE:
                        continue
                    if clue := clue_cls("receive"):
                        # 接收页的板位左移，须确认七张真实卡片，空槽数字不算已填满。
                        board_full = all(
                            clue_card_number(
                                cropimg(
                                    self.recog.img,
                                    (
                                        va(clue_top_left[number], (-16, -16)),
                                        va(clue_top_left[number], (178, 232)),
                                    ),
                                )
                            )
                            == number
                            for number in range(1, 8)
                        )
                        if board_full and self._clue_receive_credit_capped():
                            logger.info(
                                "线索板已填满，今日接受信用已达上限，暂不领取剩余好友线索",
                                extra={"log_group": "clue"},
                            )
                            ctm.complete("receive")
                            self.tap(exit_pos)
                            continue
                        name_scope = ((1580, 220), (1880, 255))
                        name_img = cropimg(self.recog.gray, name_scope)
                        name_img = cv2.copyMakeBorder(
                            name_img, 48, 48, 48, 48, cv2.BORDER_REPLICATE
                        )
                        sender_rows = rapidocr.engine(
                            name_img,
                            use_det=True,
                            use_cls=False,
                            use_rec=True,
                        )[0]
                        name = (sender_rows[0][1] or "").strip() if sender_rows else ""
                        logger.info(
                            f"接收{name or '好友'}的{clue}号线索",
                            extra={"log_group": "clue"},
                        )
                        self.tap(name_scope)
                    else:
                        ctm.complete("receive")
                        self.tap(exit_pos)

                elif scene == Scene.CLUE_PLACE:
                    logger.debug("CLUE_PLACE", extra={"log_group": "clue"})
                    cl, st = place_index()
                    if cl is None:
                        if unlock_pos := detect_unlock():
                            self.tap(unlock_pos)
                        else:
                            ctm.complete("place")
                            self.tap(exit_pos)
                        continue
                    if self.get_color((1328 + 77 * cl, 114))[0] < 150:
                        # 右上角 1-7
                        self.tap(clue_scope[cl])
                        continue
                    receive = st in ["available", "self"]
                    filter_receive = (1900, 45)
                    filter_self = (1610, 70)
                    filter_pos = filter_receive if receive else filter_self
                    if not all(self.get_color(filter_pos) > [252] * 3):
                        self.tap(filter_pos)
                        continue
                    clue_pos = ((1305, 208), (1305, 503), (1305, 797))
                    clue_list = []
                    for cp in clue_pos:
                        clue_img = cropimg(self.recog.img, tl2p(cp))
                        res = loadres(f"clue/{cl}")
                        result = cv2.matchTemplate(clue_img, res, cv2.TM_CCOEFF_NORMED)
                        min_val, max_val, min_loc, max_loc = cv2.minMaxLoc(result)
                        if max_val > tm_thres:
                            name_scope = (va(cp, (274, 99)), va(cp, (580, 134)))
                            name_img = cropimg(self.recog.gray, name_scope)
                            name_img = cv2.copyMakeBorder(
                                name_img, 48, 48, 48, 48, cv2.BORDER_REPLICATE
                            )
                            name = rapidocr.engine(
                                name_img,
                                use_det=True,
                                use_cls=False,
                                use_rec=True,
                            )[0][0][1]
                            if name:
                                name = name.strip()
                            time_scope = (va(cp, (45, 222)), va(cp, (168, 255)))
                            time_hsv = cropimg(self.recog.img, time_scope)
                            time_hsv = cv2.cvtColor(time_hsv, cv2.COLOR_RGB2HSV)
                            if 165 < time_hsv[0][0][0] < 175:
                                time_img = thres2(
                                    cropimg(self.recog.gray, time_scope), 180
                                )
                                time_img = cv2.copyMakeBorder(
                                    time_img, 48, 48, 48, 48, cv2.BORDER_REPLICATE
                                )
                                time = rapidocr.engine(
                                    time_img,
                                    use_det=True,
                                    use_cls=False,
                                    use_rec=True,
                                )[0][0][1]
                                if time:
                                    time = time.strip()
                            else:
                                time = None
                            clue_list.append(
                                {"name": name, "time": time, "scope": tl2p(cp)}
                            )
                        else:
                            break
                    if clue_list:
                        list_name = "接收库" if receive else "自有库"
                        logger.debug(
                            f"{cl}号线索{list_name}：{clue_list}",
                            extra={"log_group": "clue"},
                        )
                        selected = None
                        for c in clue_list:
                            if c["time"]:
                                selected = c
                                break
                        selected = selected or clue_list[0]
                        remaining_days = (
                            (selected["time"] or "").removeprefix("剩余").strip()
                        )
                        logger.info(
                            f"准备从{list_name}选取{cl}号线索，来源："
                            f"{selected['name'] or '未识别'}"
                            + (
                                f"，剩余天数：{remaining_days}"
                                if remaining_days
                                else ""
                            ),
                            extra={"log_group": "clue"},
                        )
                        self.tap(selected["scope"])
                        if clue_status[cl] == "available":
                            clue_status[cl] = "friend"
                        elif clue_status[cl] == "available_self_only":
                            clue_status[cl] = "self_only"
                        elif clue_status[cl] == "self":
                            clue_status[cl] = "friend"
                        else:
                            clue_status[cl] = None
                    else:
                        if clue_status[cl] == "available":
                            clue_status[cl] = "available_self_only"
                        elif clue_status[cl] == "available_self_only":
                            clue_status[cl] = None
                        elif clue_status[cl] == "self":
                            clue_status[cl] = "self_only"
                        else:
                            clue_status[cl] = None

                elif scene == Scene.CLUE_GIVE_AWAY:
                    self.wait_product_complete(log_group="clue")
                    self.recog.update()
                    capacity = self._read_clue_gift_capacity()
                    if capacity is not None:
                        self.clue_count = capacity[0]
                    give_away_true = self.leifeng_mode or (
                        capacity is not None and capacity[0] > self.clue_count_limit
                    )
                    if give_away_true and (
                        fast_giveaway := self.find("clue/fast_giveaway")
                    ):
                        logger.info("快速送出线索", extra={"log_group": "clue"})
                        self.tap(fast_giveaway)
                    self._give_one_placed_clue(placed_clues)
                    ctm.complete("give_away")
                    self.tap((1868, 54))

                elif scene == Scene.CLUE_SUMMARY:
                    logger.debug("CLUE_SUMMARY", extra={"log_group": "clue"})
                    self.back()
                elif scene == Scene.INFRA_ARRANGE_ORDER:
                    self.back()
                elif scene in self.waiting_scene:
                    logger.debug("waiting_scene", extra={"log_group": "clue"})
                    self.waiting_solver()

                else:
                    self.scene_graph_navigation(Scene.INFRA_MAIN)
                    if (
                        getattr(self, "_clue_access_record_exhausted", False)
                        and not self._clue_access_record_cleared()
                    ):
                        return False
                    self.enter_room("meeting", log_group="clue")
            if self._clue_credit_enabled():
                shop_result = self._run_clue_shop(settlement_checked=settlement_checked)
            else:
                shop_result = self._run_clue_shop()
            if shop_result is False:
                return False
        except CreditShopIncomplete:
            raise
        except (MowerExit, DeviceRecoveryError, SharedADBError):
            raise
        except Exception as e:
            save_exception(e)
            logger.exception(e, extra={"log_group": "clue"})
            if receiving_friend_clue:
                raise FriendClueReceiptIncomplete(f"接收好友线索中断：{e}") from e
            return

    def _tap_product_point(self, point, interval=0.5):
        x, y = point
        self.tap(
            (self.recog.w * x // 1920, self.recog.h * y // 1080),
            interval=interval,
        )

    def _wait_product_resource(self, resource, *, present=True, retries=8):
        for _ in range(retries):
            found = self.find(resource)
            if bool(found) == present:
                return found
            self.sleep(0.5)
            self.recog.update()
        state = "出现" if present else "消失"
        raise RecognizeError(f"等待 {resource} {state}超时")

    def _confirm_drone_count(self, count: int):
        """在已打开的加速面板中精确选择无人机数量并确认。"""
        if count <= 0:
            return
        for _ in range(count):
            self._tap_product_point((1320, 502), interval=0.1)
        self._tap_product_point((1440, 864), interval=0.5)
        if self.scene() in self.waiting_scene:
            if not self.waiting_solver():
                raise RecognizeError("无人机加速确认后界面未恢复")

    def _select_manufacture_product(
        self, target_product: str, confirm_after: datetime | None = None
    ):
        product = MANUFACTURE_PRODUCTS[target_product]
        self._select_manufacture_recipe(product, confirm_after=confirm_after)

    def _select_manufacture_recipe(self, product, *, confirm_after=None, count=None):
        """复用制造配方与双确认流程；双芯片只下达已核算的份数。"""
        self._tap_product_point((1680, 500))
        self._wait_product_resource("manufacture_product_select")
        self._tap_product_point(product.category)
        self._tap_product_point(product.recipe)
        self._wait_product_resource("manufacture_product_change_confirm")
        if count is not None:
            if not 1 <= count <= 99:
                raise ValueError("双芯片制造份数无效")
            for _ in range(count - 1):
                self._tap_product_point((1300, 305), interval=0.2)
            self.recog.update()
            selected = self._read_manufacture_queue_count()
            if selected != count:
                raise RecognizeError(
                    f"双芯片制造份数未确认：期望{count}，读到{selected or '未知'}"
                )
        self._tap_product_point((1425, 895))
        self._wait_product_resource("manufacture_product_change_confirm", present=False)

        # 更换配方还会二次确认取消旧制造计划。
        self._wait_product_resource("manufacture_product_cancel_confirm")
        if confirm_after is not None:
            remaining = (confirm_after - datetime.now()).total_seconds()
            if remaining > 0:
                logger.info("在制造计划取消确认页等待%.1f秒后确认", remaining)
                if count is None:
                    self.sleep(remaining)
                else:
                    while remaining > 0:
                        if self.find_next_task(datetime.now()) is not None:
                            raise ProductSwitchDeferred(
                                "双芯片切产物让出到期任务", ready_at=confirm_after
                            )
                        self.sleep(min(remaining, 1))
                        remaining = (confirm_after - datetime.now()).total_seconds()
                self.recog.update()
                self._wait_product_resource("manufacture_product_cancel_confirm")
        self._tap_product_point((1440, 742))
        self._wait_product_resource("manufacture_product_cancel_confirm", present=False)

        if count is None:
            self._fill_manufacture_queue(
                material_limited=product.name.startswith("源石碎片")
            )

    def _fill_manufacture_queue(self, *, material_limited=False):
        # 新配方默认只排一份；MAX 和数量确认都需要画面读数验证。
        for attempt in range(3):
            try:
                self.recog.update()
                self._tap_product_point((1450, 305), interval=1)
                selected_count = self._read_manufacture_queue_count()
                minimum_count = 2 if material_limited else 99
                if selected_count < minimum_count:
                    raise RecognizeError(
                        f"MAX 后生产份数为{selected_count}，期望至少{minimum_count}"
                    )
                if self.find("manufacture_product_change_confirm"):
                    self._wait_product_resource("manufacture_product_change_confirm")
                    self._tap_product_point((1425, 895))
                    self._wait_product_resource(
                        "manufacture_product_change_confirm", present=False
                    )
                self.recog.update()
                actual_count = self._read_manufacture_queue_count()
                if actual_count != selected_count:
                    raise RecognizeError(
                        f"确认后生产份数为{actual_count}，期望{selected_count}"
                    )
                logger.info("制造站 MAX 补货验证通过：生产份数=%d", actual_count)
                return
            except RecognizeError as error:
                logger.warning("制造站生产份数验证第%d次失败：%s", attempt + 1, error)
                if attempt < 2:
                    self.sleep(0.5)
        raise RecognizeError("制造站生产份数验证失败，未确认 MAX 补货生效")

    def _read_manufacture_queue_count(self) -> int:
        from arknights_mower.utils.manufacture_digits import read_manufacture_quantity

        scope = (
            (self.recog.w * 1280 // 1920, self.recog.h * 450 // 1080),
            (self.recog.w * 1415 // 1920, self.recog.h * 530 // 1080),
        )
        minimum_digits = 1
        if (self.recog.w, self.recog.h) == (1920, 1080) and isinstance(
            frame := getattr(self.recog, "img", None), np.ndarray
        ):
            count, complete = read_manufacture_quantity(cropimg(frame, scope))
            if count is not None:
                return count
            if not complete:
                raise RecognizeError("无法识别制造站生产份数：数字布局不完整")
            minimum_digits = 2
        text = self._product_ocr_text(scope)
        digits = re.sub(r"[^0-9]", "", text)
        if minimum_digits <= len(digits) <= 2:
            return int(digits)
        raise RecognizeError(f"无法识别制造站生产份数：{text or 'OCR 无结果'}")

    def _open_manufacture_product_detail(self, room: str):
        self.scene_graph_navigation(Scene.INFRA_MAIN)
        self.enter_room(room)
        self._wait_drone_interface(
            interval=3, accelerate_template="manufacture_accelerate"
        )

    def _read_manufacture_total_seconds(self) -> int:
        hours, minutes, seconds = self.digit_reader.识别制造加速总剩余时间(
            self.recog.gray, self.recog.h, self.recog.w
        )
        return hours * 3600 + minutes * 60 + seconds

    def _read_manufacture_adjusted_total_seconds(self) -> int:
        """读取制造站产品卡上计入生产力加成的总剩余时间。"""
        from arknights_mower.utils.manufacture_digits import (
            read_manufacture_adjusted_clock,
        )

        scope = (
            (self.recog.w * 1580 // 1920, self.recog.h * 615 // 1080),
            (self.recog.w * 1790 // 1920, self.recog.h * 680 // 1080),
        )
        hour_digits = None
        if (self.recog.w, self.recog.h) == (1920, 1080) and isinstance(
            frame := getattr(self.recog, "img", None), np.ndarray
        ):
            clock, hour_digits = read_manufacture_adjusted_clock(cropimg(frame, scope))
            if clock is not None:
                return self._time_seconds(clock)
            if hour_digits is None:
                raise RecognizeError("无法识别制造站实际剩余时间：数字布局不完整")
        text = self._product_ocr_text(scope).replace("：", ":")
        match = re.search(
            r"(?<![0-9])([0-9]{1,3}):([0-9]{2}):([0-9]{2})(?![0-9])", text
        )
        if not match or (hour_digits is not None and len(match[1]) != hour_digits):
            raise RecognizeError(f"无法识别制造站实际剩余时间：{text}")
        hours, minutes, seconds = map(int, match.groups())
        if minutes >= 60 or seconds >= 60:
            raise RecognizeError(f"制造站实际剩余时间无效：{text}")
        return hours * 3600 + minutes * 60 + seconds

    def _read_manufacture_speed(self) -> float:
        """从制造站页面的生产力一栏读取 1 + 干员加成。"""
        scope = (
            (self.recog.w * 1130 // 1920, self.recog.h * 940 // 1080),
            (self.recog.w * 1380 // 1920, self.recog.h * 1000 // 1080),
        )
        text = self._product_ocr_text(scope).replace("−", "-").replace("－", "-")
        expression = re.match(r"1(?:[+-]\d+(?:\.\d+)?)*", text)
        if expression is None:
            raise RecognizeError(f"无法识别制造站生产力：{text}")
        speed = 1 + sum(
            float(value)
            for value in re.findall(r"[+-]\d+(?:\.\d+)?", expression.group())
        )
        if not 0.1 <= speed <= 10:
            raise RecognizeError(f"制造站生产力无效：{text}")
        return speed

    def _product_switch_drone_plan(self, remaining: int, unit: int, max_loss: int):
        count, wait = drone_plan(remaining, unit, max_loss)
        limit = getattr(
            getattr(config.conf, "product_switching", None),
            "max_drones_per_switch",
            0,
        )
        if limit and count > limit:
            count = limit
            wait = max(0, remaining - count * DRONE_SECONDS)
        return count, wait

    def _require_manufacture_acceleration(self, room):
        frame = getattr(getattr(self, "recog", None), "img", None)
        if manufacture_detail_pause_state(frame) is True:
            raise RecognizeError(
                f"{self.translate_room(room)}制造暂停，无法加速当前制造队列"
            )

    def _survey_manufacture_switch(
        self, room: str, target_product: str, *, growth_chip=False
    ) -> dict:
        """只读取一个制造站，为批量计划收集快照，不消耗无人机。"""
        self._open_manufacture_product_detail(room)
        current_product = self.read_manufacture_product()
        self._cache_facility_state(room, "manufacture", current_product)
        if not growth_chip:
            self._start_product_switch_log(room, target_product, current_product)
        observation = {
            "room": room,
            "facility": "manufacture",
            "target_product": target_product,
            "current_product": current_product,
            "needs_switch": current_product != target_product,
            **({"growth_chip": True} if growth_chip else {}),
        }
        if not observation["needs_switch"]:
            return observation

        self._require_manufacture_acceleration(room)
        observation["available_drones"] = self.digit_reader.get_drone(
            self.recog.gray, self.recog.h, self.recog.w
        )
        if self._manufacture_is_idle():
            observation.update(
                total_seconds=0,
                current_remaining=0,
                drone_count=0,
                wait_seconds=0,
            )
            logger.info(f"{self.translate_room(room)}当前空闲，无需使用无人机")
            return observation
        rate = 1.0
        adjusted_total = None
        rate = None
        try:
            rate = self._read_manufacture_speed()
        except MowerExit:
            raise
        except Exception as e:
            logger.warning("读取制造站生产力失败：%s，尝试用页面倒计时估算", e)
            try:
                adjusted_total = self._read_manufacture_adjusted_total_seconds()
                adjusted_at = datetime.now()
            except MowerExit:
                raise
            except Exception as timer_error:
                logger.warning("读取制造站实际倒计时失败：%s", timer_error)
        self._tap_drone_accelerate("manufacture_accelerate", "all_in")
        total_seconds = self._read_manufacture_total_seconds()
        self._tap_product_point((480, 864))
        if rate is None and adjusted_total:
            adjusted_now = max(
                1, adjusted_total - (datetime.now() - adjusted_at).total_seconds()
            )
            rate = total_seconds / adjusted_now
        rate_observed = rate is not None and 0.1 <= rate <= 10
        if not rate_observed:
            logger.warning("制造速度估算异常，使用基础速度")
            rate = 1.0
        unit_seconds = MANUFACTURE_PRODUCTS[current_product].unit_seconds
        setting = getattr(config.conf, "product_switching", None)
        max_loss_seconds = (
            getattr(setting, "drone_loss_seconds", 30)
            if getattr(setting, "grandet_mode", True)
            else DRONE_SECONDS
        )
        if growth_chip:
            max_loss_seconds = 30
        drone_count, wait_seconds = self._product_switch_drone_plan(
            total_seconds, unit_seconds, max_loss_seconds
        )
        natural_only = (
            not growth_chip
            and (getattr(setting, "grandet_mode", True))
            and not getattr(setting, "use_drones_when_leaving_orirock", True)
            and current_product in {"orirock", "orirock_device"}
            and target_product not in {"orirock", "orirock_device"}
        )
        if natural_only:
            logger.info(
                "%s切出源石碎片按设置等待当前一份自然完成，不使用无人机",
                self.translate_room(room),
            )
            drone_count = 0
        observation.update(
            total_seconds=total_seconds,
            current_remaining=current_unit_remaining(total_seconds, unit_seconds),
            drone_count=drone_count,
            wait_seconds=wait_seconds,
            production_rate=rate,
            production_rate_observed=rate_observed,
            observed_at=datetime.now(),
            natural_only=natural_only,
        )
        logger.info(
            f"{self.translate_room(room)}计划：使用{drone_count}架无人机，"
            f"余下至多等待{wait_seconds}秒"
        )
        return observation

    @staticmethod
    def _product_switch_entry_lead_seconds():
        """只在当前份即将完成时进入确认页，保留短暂界面等待。"""
        return 3

    def _estimate_product_switch_ready_at(self, observations, available):
        """基础剩余量按页面生产速度减少，同时估算无人机恢复。"""
        if not observations or any(
            not item.get("production_rate_observed", True)
            or not 0.1 <= item.get("production_rate", 0) <= 10
            or not isinstance(item.get("observed_at"), datetime)
            or "current_remaining" not in item
            for item in observations
        ):
            return None
        observed_at = max(item["observed_at"] for item in observations)
        setting = getattr(config.conf, "product_switching", None)
        max_loss = (
            getattr(setting, "drone_loss_seconds", 30)
            if getattr(setting, "grandet_mode", True)
            else DRONE_SECONDS
        )

        def required_after(seconds):
            required = 0
            for item in observations:
                remaining = max(
                    0,
                    math.ceil(
                        item["current_remaining"]
                        - item["production_rate"]
                        * (
                            seconds
                            + (observed_at - item["observed_at"]).total_seconds()
                        )
                    ),
                )
                unit = MANUFACTURE_PRODUCTS[item["current_product"]].unit_seconds
                required += self._product_switch_drone_plan(remaining, unit, max_loss)[
                    0
                ]
            return required

        high = max(
            math.ceil(item["current_remaining"] / item["production_rate"])
            for item in observations
        )
        low = 0
        while low < high:
            middle = (low + high) // 2
            # 充能加成、当前一架的部分进度只会使实际可用时间更早。
            if required_after(middle) <= available + middle // 360:
                high = middle
            else:
                low = middle + 1
        logger.debug(
            "切产物实测制造速率：%s",
            [round(item.get("production_rate", 1.0), 2) for item in observations],
        )
        ready_at = observed_at + timedelta(seconds=low)
        seconds = max(0, math.ceil((ready_at - datetime.now()).total_seconds()))
        if len(observations) == 1:
            efficiency = f"{observations[0]['production_rate'] * 100:g}%"
            detail = (
                f"无人机数量不足，当前生产效率为 {efficiency}，"
                f"预计 {seconds} 秒后可满足加速计划"
            )
        else:
            detail = f"无人机数量不足，预计 {seconds} 秒后可满足整批加速计划"
        for observation in observations:
            self._update_product_switch_log(observation.get("room"), "waiting", detail)
        return ready_at

    def _retain_manufacture_switch_progress(
        self, task, observation, before_arrangement
    ):
        """重试沿用原当前份的队列边界，换班前由实际换班任务持有。"""
        owner = (getattr(self, "task", None) or task) if before_arrangement else task
        progress = getattr(owner, "product_switch_progress", {})
        owner.product_switch_progress = progress
        room = observation["room"]
        if not observation["needs_switch"]:
            progress.pop(room, None)
            return observation
        if not all(
            key in observation
            for key in ("total_seconds", "current_remaining", "current_product")
        ):
            return observation
        op_data = getattr(self, "op_data", None)
        plan = getattr(op_data, "plan", {})
        operators = getattr(op_data, "operators", {})
        signature = (
            observation["facility"],
            observation["current_product"],
            observation["target_product"],
            tuple(
                (slot.agent, slot.facility)
                for slot in (plan.get(room, ()) if isinstance(plan, dict) else ())
            ),
            tuple(
                sorted(
                    (name, operator.current_index)
                    for name, operator in (
                        operators.items() if isinstance(operators, dict) else ()
                    )
                    if operator.current_room == room
                )
            ),
        )
        state = progress.get(room)
        if state is None or state["signature"] != signature:
            state = {
                "signature": signature,
                "boundary_total": observation["total_seconds"]
                - observation["current_remaining"],
            }
            progress[room] = state
        remaining = max(0, observation["total_seconds"] - state["boundary_total"])
        observation["current_remaining"] = remaining
        observation["switch_progress"] = state
        if remaining == 0:
            state.setdefault(
                "completed_at", observation.get("observed_at", datetime.now())
            )
        if state.get("accelerated") or remaining == 0:
            observation.update(natural_only=True, drone_count=0, wait_seconds=0)
        elif not observation.get("natural_only", False):
            setting = config.conf.product_switching
            max_loss = (
                getattr(setting, "drone_loss_seconds", 30)
                if getattr(setting, "grandet_mode", True)
                else DRONE_SECONDS
            )
            observation["drone_count"], observation["wait_seconds"] = (
                self._product_switch_drone_plan(
                    remaining,
                    MANUFACTURE_PRODUCTS[observation["current_product"]].unit_seconds,
                    max_loss,
                )
            )
        return observation

    def _execute_manufacture_acceleration(self, observation: dict) -> int:
        """按快照复核当前份进度，只允许把计划中的无人机数向下修正。"""
        self._open_manufacture_product_detail(observation["room"])
        current_product = self.read_manufacture_product()
        if current_product == observation["target_product"]:
            return 0
        if current_product != observation["current_product"]:
            raise RecognizeError(
                f"{self.translate_room(observation['room'])}产物在规划期间发生变化"
            )

        self._require_manufacture_acceleration(observation["room"])
        if self._manufacture_is_idle():
            logger.info(
                f"{self.translate_room(observation['room'])}当前空闲，直接切换产物"
            )
            return 0

        available_drones = self.digit_reader.get_drone(
            self.recog.gray, self.recog.h, self.recog.w
        )
        self._tap_drone_accelerate("manufacture_accelerate", "all_in")
        current_total = self._read_manufacture_total_seconds()
        progressed = max(0, observation["total_seconds"] - current_total)
        remaining = max(0, observation["current_remaining"] - progressed)
        setting = getattr(config.conf, "product_switching", None)
        max_loss_seconds = (
            getattr(setting, "drone_loss_seconds", 30)
            if getattr(setting, "grandet_mode", True)
            else DRONE_SECONDS
        )
        if observation.get("growth_chip"):
            max_loss_seconds = 30
        unit_seconds = MANUFACTURE_PRODUCTS[current_product].unit_seconds
        drone_count, wait_seconds = self._product_switch_drone_plan(
            remaining, unit_seconds, max_loss_seconds
        )
        drone_count = min(drone_count, observation["drone_count"])
        wait_seconds = max(0, remaining - drone_count * DRONE_SECONDS)
        observed_at = datetime.now()
        if available_drones < drone_count:
            self._tap_product_point((480, 864))
            observation.update(
                total_seconds=current_total,
                current_remaining=remaining,
                drone_count=drone_count,
                available_drones=available_drones,
                observed_at=observed_at,
            )
            raise ProductSwitchDeferred(
                f"无人机不足：需要{drone_count}架，当前{available_drones}架",
                ready_at=self._estimate_product_switch_ready_at(
                    [observation], available_drones
                ),
                rooms=[observation["room"]],
            )
        if wait_seconds:
            rate = observation.get("production_rate")
            timing_observed = (
                observation.get("production_rate_observed", True)
                and rate is not None
                and 0.1 <= rate <= 10
            )
            if not timing_observed:
                self._tap_product_point((480, 864))
                raise ProductSwitchDeferred(
                    f"{self.translate_room(observation['room'])}缺少有效生产倒计时，"
                    "等待新的制造站观测",
                    rooms=[observation["room"]],
                )
        # 加速后记录同一份产物的剩余量，中断恢复仍沿用原当前份。
        if drone_count:
            self._confirm_drone_count(drone_count)
        else:
            self._tap_product_point((480, 864))
        observation["remaining_after_acceleration"] = max(
            0, remaining - drone_count * DRONE_SECONDS
        )
        observation["accelerated_at"] = datetime.now()
        if "switch_progress" in observation:
            observation["switch_progress"]["accelerated"] = True
            if observation["remaining_after_acceleration"] == 0:
                observation["switch_progress"].setdefault(
                    "completed_at", observation["accelerated_at"]
                )
        logger.info(
            f"{self.translate_room(observation['room'])}执行计划："
            f"使用{drone_count}架无人机，余下至多等待{wait_seconds}秒"
        )
        return wait_seconds

    def _change_manufacture_product(self, observation: dict, direct=False):
        self._open_manufacture_product_detail(observation["room"])
        current_product = self.read_manufacture_product()
        self._cache_facility_state(observation["room"], "manufacture", current_product)
        self._start_product_switch_log(
            observation["room"], observation["target_product"], current_product
        )
        if current_product == observation["target_product"]:
            self._fill_manufacture_queue(
                material_limited=current_product in {"orirock", "orirock_device"}
            )
            self._update_product_switch_log(observation["room"], "completed")
            return
        self._require_manufacture_acceleration(observation["room"])
        confirm_after = None
        if not direct and not self._manufacture_is_idle():
            state = observation.get("switch_progress")
            remaining_base = None
            if "accelerated_at" not in observation or state is not None:
                self._tap_drone_accelerate("manufacture_accelerate", "all_in")
                current_total = self._read_manufacture_total_seconds()
                self._tap_product_point((480, 864))
                boundary = (
                    state["boundary_total"]
                    if state is not None
                    else observation["total_seconds"] - observation["current_remaining"]
                )
                remaining_base = max(0, current_total - boundary)
            elif observation["remaining_after_acceleration"] == 0:
                remaining_base = 0
            if remaining_base == 0:
                completed_at = (
                    state.setdefault("completed_at", datetime.now())
                    if state is not None
                    else observation.get("accelerated_at", datetime.now())
                )
            else:
                try:
                    rate = self._read_manufacture_speed()
                except MowerExit:
                    raise
                except Exception as e:
                    logger.warning("切换前重读生产力失败：%s，使用巡检值", e)
                    rate = (
                        observation.get("production_rate")
                        if observation.get("production_rate_observed", True)
                        else None
                    )
                if rate is None or not 0.1 <= rate <= 10:
                    raise ProductSwitchDeferred(
                        f"{self.translate_room(observation['room'])}缺少有效生产速度，"
                        "等待新的制造站观测",
                        rooms=[observation["room"]],
                    )
                if "accelerated_at" in observation:
                    conservative_rate = (
                        min(rate, observation["production_rate"])
                        if observation.get("production_rate_observed", True)
                        and observation.get("production_rate") is not None
                        else rate
                    )
                    completed_at = observation["accelerated_at"] + timedelta(
                        seconds=observation["remaining_after_acceleration"]
                        / conservative_rate
                    )
                else:
                    completed_at = datetime.now() + timedelta(
                        seconds=remaining_base / rate
                    )
            setting = config.conf.product_switching
            buffer_seconds = (
                getattr(setting, "waiting_seconds", 2)
                if getattr(setting, "grandet_mode", True)
                else 0
            )
            confirm_after = completed_at + timedelta(seconds=buffer_seconds)
            wait_seconds = max(
                0, math.ceil((confirm_after - datetime.now()).total_seconds())
            )
            lead = self._product_switch_entry_lead_seconds()
            if wait_seconds > lead and not getattr(
                self, "_product_batch_active", False
            ):
                raise ProductSwitchDeferred(
                    f"{self.translate_room(observation['room'])}当前一份尚需约"
                    f"{wait_seconds}秒，稍后进入切换确认页",
                    ready_at=confirm_after - timedelta(seconds=lead),
                    rooms=[observation["room"]],
                    log_reason="production"
                    if completed_at > datetime.now()
                    else "confirmation",
                )
        self._select_manufacture_product(
            observation["target_product"], confirm_after=confirm_after
        )
        self.recog.update()
        final_product = self.read_manufacture_product()
        self._cache_facility_state(observation["room"], "manufacture", final_product)
        if final_product != observation["target_product"]:
            raise RecognizeError(
                f"制造站产物切换校验失败：期望"
                f"{MANUFACTURE_PRODUCTS[observation['target_product']].name}，"
                f"实际{MANUFACTURE_PRODUCTS[final_product].name}"
            )
        self._update_product_switch_log(observation["room"], "completed")

    def _open_trade_product_detail(self, room: str):
        self.scene_graph_navigation(Scene.INFRA_MAIN)
        self.enter_room(room)
        self._wait_drone_interface(
            interval=3,
            accelerate_template="bill_accelerate",
            page_template="order_label",
        )

    def _close_trade_product_select(self):
        # 订单类型点击后立即生效，但选择弹窗不会自行关闭。
        self._tap_product_point((1600, 200))
        self._wait_product_resource("trade_strategy_select", present=False)

    def _survey_trade_switch(self, room: str, target_product: str) -> dict:
        self._open_trade_product_detail(room)
        fixed = self._fixed_trade_product(room)
        current_product, switchable = (
            (fixed, False) if fixed else self._read_trade_product_card()
        )
        self._cache_facility_state(room, "trade", current_product)
        self._start_product_switch_log(room, target_product, current_product)
        return {
            "room": room,
            "facility": "trade",
            "target_product": target_product,
            "current_product": current_product,
            "needs_switch": current_product != target_product,
            "switchable": switchable,
        }

    def _change_trade_product(self, observation: dict):
        self._open_trade_product_detail(observation["room"])
        fixed = self._fixed_trade_product(observation["room"])
        current_product, switchable = (
            (fixed, False) if fixed else self._read_trade_product_card()
        )
        self._cache_facility_state(observation["room"], "trade", current_product)
        self._start_product_switch_log(
            observation["room"], observation["target_product"], current_product
        )
        if current_product == observation["target_product"]:
            self._update_product_switch_log(observation["room"], "completed")
            return
        if not switchable:
            if observation["target_product"] == "lmd":
                return
            message = (
                f"{self.translate_room(observation['room'])}实际贸易站未达到3级，"
                "无法切换至开采协力；请检查排班表设施等级与订单类型"
            )
            logger.error(message)
            raise ProductSwitchFailed(message, [observation["room"]])
        self._tap_product_point((1580, 955))
        self._wait_product_resource("trade_strategy_select")
        self._tap_product_point(TRADE_PRODUCTS[observation["target_product"]].option)
        self._close_trade_product_select()
        self.recog.update()
        final_product, _ = self._read_trade_product_card()
        self._cache_facility_state(observation["room"], "trade", final_product)
        if final_product != observation["target_product"]:
            raise RecognizeError(
                f"贸易站订单切换校验失败：期望"
                f"{TRADE_PRODUCTS[observation['target_product']].strategy_name}，"
                f"实际{TRADE_PRODUCTS[final_product].strategy_name}"
            )
        self._update_product_switch_log(observation["room"], "completed")

    def _admit_product_switch_batch(
        self,
        tasks,
        before_arrangement,
        observations=(),
        direct_rooms=(),
    ):
        """读数前和消耗无人机前复核整批窗口，已开始的批次不让出调度。"""
        if not tasks:
            return
        seconds = product_switch_seconds(len(tasks))
        if not observations:
            seconds = max(
                seconds,
                max(
                    getattr(task, "product_switch_budget_seconds", 0) for task in tasks
                ),
            )
        if observations:
            now = datetime.now()
            waits = 0
            setting = config.conf.product_switching
            buffer_seconds = setting.waiting_seconds if setting.grandet_mode else 0
            for item in observations:
                if (
                    item["facility"] != "manufacture"
                    or not item["needs_switch"]
                    or item["room"] in direct_rooms
                ):
                    continue
                remaining = max(
                    0,
                    item["current_remaining"]
                    - item.get("drone_count", 0) * DRONE_SECONDS
                    if "current_remaining" in item
                    else item.get("wait_seconds", 0),
                )
                rate = item.get("production_rate", 1.0)
                if (
                    not item.get("production_rate_observed", True)
                    or rate is None
                    or not 0.1 <= rate <= 10
                ):
                    continue
                elapsed = max(0, (now - item.get("observed_at", now)).total_seconds())
                completed_at = item.get("switch_progress", {}).get("completed_at")
                if completed_at is not None:
                    waits += max(
                        0, (completed_at - now).total_seconds() + buffer_seconds
                    )
                else:
                    waits += max(0, remaining / rate - elapsed + buffer_seconds)
            # 常规预算包含每站一分钟等待；长于该值时使用实测等待加操作时间。
            seconds = max(seconds, 60 + 60 * len(tasks) + math.ceil(waits))
        current = getattr(self, "task", None)
        for task in tasks:
            task.product_switch_budget_seconds = seconds
        duration = timedelta(seconds=seconds)
        if before_arrangement and current is not None:
            current.product_switch_budget_seconds = seconds
            staffing = copy.copy(current)
            staffing.pending_product_targets = {}
            staffing.product_switch_budget_seconds = 0
            duration += estimate_task_duration(
                staffing, op_data=getattr(self, "op_data", None)
            )
        has_dorm = (
            before_arrangement
            and current is not None
            and any(room.startswith("dormitory_") for room in current.plan)
        )
        finish = datetime.now() + duration + timedelta(seconds=60 if has_dorm else 15)
        deadline = next(
            (
                pending
                for pending in self._arrangement_priority_tasks()
                if (finish >= pending.time if has_dorm else finish > pending.time)
            ),
            None,
        )
        if deadline is not None:
            raise ProductSwitchPriorityDeferred(
                f"整批切产物预计需要{duration.total_seconds():.0f}秒，"
                f"先执行{deadline.type.display_value}（{deadline.meta_data}）"
            )

    def _product_switch_log_context(self, tasks, before_arrangement):
        """仅保留有限条展示状态，跨让出调度沿用同一任务的设施切换。"""
        if not self._product_switching_enabled():
            return {}
        states = getattr(self, "_product_switch_log_states", {})
        self._product_switch_log_states = states
        context = {}
        for task in tasks:
            room, target = parse_product_task_meta(task.meta_data)
            owner = (
                (getattr(self, "task", None) or task) if before_arrangement else task
            )
            key = (id(owner), room)
            state = states.get(key)
            if state is not None and state["target"] != target:
                self._publish_product_switch_log(
                    state, "failed", "切换目标已变更，原切换未完成"
                )
                states.pop(key, None)
                state = None
            if state is None:
                state = {
                    "id": uuid4().hex,
                    "owner": owner,
                    "target": target,
                    "key": key,
                    "event": None,
                }
                states[key] = state
                while len(states) > 32:
                    oldest = next(iter(states))
                    self._publish_product_switch_log(states[oldest], "failed")
                    states.pop(oldest, None)
            state["waiting_logged"] = False
            context[room] = state
            while len(context) > 32:
                context.pop(next(iter(context)))
        return context

    def _product_switch_log_scope(self, room):
        state = getattr(self, "_active_product_switch_logs", {}).get(room)
        if state is None or state.get("terminal"):
            return nullcontext()
        return log_parent_context({"type": "production-switch", "id": state["id"]})

    def _start_product_switch_log(self, room, target, previous=None):
        state = getattr(self, "_active_product_switch_logs", {}).get(room)
        if state is None or state["target"] != target:
            return
        manufacture = target in MANUFACTURE_PRODUCTS
        definitions = MANUFACTURE_PRODUCTS if manufacture else TRADE_PRODUCTS
        product = definitions.get(target)
        before = definitions.get(previous)
        if product is None:
            return
        if state["event"] is not None:
            if (
                "previous" not in state["event"]
                and before is not None
                and previous != target
            ):
                state["event"]["previous"] = (
                    before.name if manufacture else before.strategy_name
                )
            if state.get("phase") == "waiting":
                self._publish_product_switch_log(state, "started")
            return
        if previous == target:
            return
        event = {
            "type": "production-switch",
            "id": state["id"],
            "room": room,
            "label": facility_label(room, getattr(self, "op_data", None)),
            "facility": "manufacture" if manufacture else "trade",
            "product": product.name if manufacture else product.strategy_name,
        }
        if before is not None:
            event["previous"] = before.name if manufacture else before.strategy_name
        state["event"] = event
        self._publish_product_switch_log(state, "started")

    def _publish_product_switch_log(self, state, phase, detail=None):
        event = state["event"]
        if event is None or state.get("terminal"):
            return
        snapshot = {**event, "phase": phase, "anchor": phase == "started"}
        parent = {"type": event["type"], "id": event["id"]}
        log_context = {"log_parent": parent, "log_room": event["room"]}
        operation = "产物" if event["facility"] == "manufacture" else "订单类型"
        if phase == "waiting":
            reason = str(detail).strip() or "切换尚未完成"
            snapshot["detail"] = reason[:2048]
            message = f"等待切换{event['label']} 的{operation}"
            logger.info(reason, extra=log_context)
            state["waiting_logged"] = True
        elif phase == "failed":
            message = f"{event['label']} 的{operation}切换未完成"
            if detail is not None:
                reason = str(detail).strip() or "操作已中断"
                snapshot["detail"] = reason[:2048]
                message += f"：{reason}"
        elif phase == "completed":
            message = f"已将{event['label']} 的{operation}切换为{event['product']}"
        elif "previous" in event:
            message = f"正在切换{event['label']} 的{operation} {event['previous']} → {event['product']}"
        else:
            message = f"正在将{event['label']} 的{operation}切换为{event['product']}"
        state["phase"] = phase
        logger.info(message, extra={**log_context, "log_event": snapshot})
        if phase in ("completed", "failed"):
            state["terminal"] = True
            states = getattr(self, "_product_switch_log_states", {})
            if states.get(state["key"]) is state:
                states.pop(state["key"])

    def _update_product_switch_log(self, room, phase, detail=None):
        state = getattr(self, "_active_product_switch_logs", {}).get(room)
        if state is not None:
            self._publish_product_switch_log(state, phase, detail)

    def switch_base_products(
        self,
        tasks: list[SchedulerTask],
        before_arrangement: bool = False,
    ):
        """批次失败时解除连续执行状态，成功后覆盖依赖本次切换的换班。"""
        previous = getattr(self, "_active_product_switch_logs", None)
        self._active_product_switch_logs = self._product_switch_log_context(
            tasks, before_arrangement
        )
        try:
            self._execute_product_switch_batch(tasks, before_arrangement)
        except BaseException as error:
            self._product_batch_active = False
            rooms = getattr(error, "rooms", ())
            for room, state in self._active_product_switch_logs.items():
                if rooms and room not in rooms:
                    continue
                if isinstance(
                    error, (ProductSwitchDeferred, ProductSwitchPriorityDeferred)
                ):
                    if not state["waiting_logged"]:
                        self._publish_product_switch_log(state, "waiting", str(error))
                else:
                    self._publish_product_switch_log(state, "failed", str(error))
            raise
        finally:
            if previous is None:
                self.__dict__.pop("_active_product_switch_logs", None)
            else:
                self._active_product_switch_logs = previous
        if not before_arrangement:
            self._product_batch_active = False

    def _execute_product_switch_batch(self, tasks, before_arrangement):
        """先巡检全部目标站，再按等待余数从小到大逐站完成切换。"""
        if not self._product_switching_enabled():
            self._discard_product_switches()
            return
        self._admit_product_switch_batch(tasks, before_arrangement)
        task_observations = []
        for task in tasks:
            room, target_product = parse_product_task_meta(task.meta_data)
            try:
                with self._product_switch_log_scope(room):
                    if target_product in MANUFACTURE_PRODUCTS:
                        observation = self._survey_manufacture_switch(
                            room, target_product
                        )
                        self._retain_manufacture_switch_progress(
                            task, observation, before_arrangement
                        )
                    else:
                        observation = self._survey_trade_switch(room, target_product)
            except RecognizeError as error:
                raise ProductSwitchFailed(str(error), [room]) from error
            task_observations.append((task, observation))

        locked_trade = [
            (task, observation)
            for task, observation in task_observations
            if observation["facility"] == "trade"
            and observation["needs_switch"]
            and not observation.get("switchable", True)
        ]
        if locked_trade:
            rooms = "、".join(
                self.translate_room(observation["room"])
                for _, observation in locked_trade
            )
            message = (
                f"{rooms}实际贸易站未达到3级，无法切换订单类型；"
                "请检查排班表设施等级与订单类型"
            )
            logger.error(message)
            raise ProductSwitchFailed(
                message, [observation["room"] for _, observation in locked_trade]
            )

        pending_manufacture = [
            observation
            for _, observation in task_observations
            if observation["facility"] == "manufacture" and observation["needs_switch"]
        ]
        accelerated_manufacture = [
            item for item in pending_manufacture if not item.get("natural_only", False)
        ]
        planned_drones = sum(item["drone_count"] for item in accelerated_manufacture)
        available = min(
            (item["available_drones"] for item in accelerated_manufacture),
            default=planned_drones,
        )
        logger.info(
            f"制造站批量切产物计划共需至多{planned_drones}架无人机，"
            f"当前可用{available}架"
        )
        deferred = []
        deferred_rooms = set()
        insufficient_drones = planned_drones > available
        allow_direct = getattr(
            getattr(config.conf, "product_switching", None),
            "direct_when_drones_insufficient",
            False,
        )
        if insufficient_drones and not allow_direct:
            for item in accelerated_manufacture:
                try:
                    with self._product_switch_log_scope(item["room"]):
                        refreshed = dict(
                            self._survey_manufacture_switch(
                                item["room"], item["target_product"]
                            )
                        )
                except RecognizeError as error:
                    raise ProductSwitchFailed(str(error), [item["room"]]) from error
                source_task = next(
                    task
                    for task, observation in task_observations
                    if observation is item
                )
                self._retain_manufacture_switch_progress(
                    source_task, refreshed, before_arrangement
                )
                item.clear()
                item.update(refreshed)
            pending_manufacture = [
                item for item in pending_manufacture if item["needs_switch"]
            ]
            accelerated_manufacture = [
                item
                for item in pending_manufacture
                if not item.get("natural_only", False)
            ]
            planned_drones = sum(
                item["drone_count"] for item in accelerated_manufacture
            )
            available = min(
                (item["available_drones"] for item in accelerated_manufacture),
                default=planned_drones,
            )
            insufficient_drones = planned_drones > available
            if insufficient_drones:
                rooms = [item["room"] for item in accelerated_manufacture]
                deferred.append(
                    ProductSwitchDeferred(
                        f"批量切产物无人机不足：需要{planned_drones}架，当前{available}架",
                        ready_at=self._estimate_product_switch_ready_at(
                            accelerated_manufacture, available
                        ),
                        rooms=rooms,
                    )
                )
                deferred_rooms.update(rooms)

        direct_switch_rooms = (
            {item["room"] for item in accelerated_manufacture}
            if insufficient_drones and allow_direct
            else set()
        )
        self._admit_product_switch_batch(
            tasks,
            before_arrangement,
            [item for _, item in task_observations],
            direct_rooms=direct_switch_rooms,
        )
        self._product_batch_active = True
        # 独立订单不使用无人机，在制造站等待资源前完成。
        if not before_arrangement:
            for _, observation in task_observations:
                if observation["facility"] == "trade" and observation["needs_switch"]:
                    try:
                        with self._product_switch_log_scope(observation["room"]):
                            self._change_trade_product(observation)
                    except RecognizeError as error:
                        raise ProductSwitchFailed(
                            str(error), [observation["room"]]
                        ) from error
            resolved_trade = {
                id(task)
                for task, observation in task_observations
                if observation["facility"] == "trade"
            }
            self.tasks[:] = [
                task for task in self.tasks if id(task) not in resolved_trade
            ]

        # 配方已生效的重试仍需完成数量确认，再移除切换任务。
        for task, observation in task_observations:
            if (
                observation["facility"] == "manufacture"
                and not observation["needs_switch"]
            ):
                try:
                    with self._product_switch_log_scope(observation["room"]):
                        self._change_manufacture_product(observation)
                except RecognizeError as error:
                    raise ProductSwitchFailed(
                        str(error), [observation["room"]]
                    ) from error
                self.tasks[:] = [other for other in self.tasks if other is not task]

        execution_order = sorted(
            pending_manufacture,
            key=lambda item: (
                item.get("current_remaining", 0)
                if item.get("natural_only")
                else item.get("wait_seconds", 0)
            ),
        )
        for observation in execution_order:
            item = observation
            room = item["room"]
            if room in deferred_rooms:
                continue
            try:
                if not item.get("natural_only") and room not in direct_switch_rooms:
                    with self._product_switch_log_scope(room):
                        self._execute_manufacture_acceleration(item)
            except ProductSwitchDeferred as error:
                if not allow_direct or item["available_drones"] >= item["drone_count"]:
                    error.rooms = error.rooms or (item["room"],)
                    deferred.append(error)
                    deferred_rooms.add(item["room"])
                    continue
                logger.warning(
                    "%s无人机在执行前变得不足，直接切换产物",
                    self.translate_room(item["room"]),
                )
                direct_switch_rooms.add(item["room"])
            except RecognizeError as error:
                raise ProductSwitchFailed(str(error), [item["room"]]) from error

            try:
                if observation.get("natural_only") and observation.get(
                    "current_remaining", 0
                ):
                    rate = observation.get("production_rate")
                    observed_at = observation.get("observed_at")
                    if (
                        not observation.get("production_rate_observed", True)
                        or rate is None
                        or not 0.1 <= rate <= 10
                        or not isinstance(observed_at, datetime)
                    ):
                        raise ProductSwitchDeferred(
                            f"{self.translate_room(room)}缺少有效生产倒计时，等待新的制造站观测",
                            rooms=[room],
                        )
                with self._product_switch_log_scope(room):
                    if room in direct_switch_rooms:
                        self._change_manufacture_product(observation, direct=True)
                    else:
                        self._change_manufacture_product(observation)
            except ProductSwitchDeferred as error:
                error.rooms = error.rooms or (room,)
                deferred.append(error)
                continue
            except RecognizeError as error:
                raise ProductSwitchFailed(str(error), [room]) from error
            source = next(
                task for task, item in task_observations if item is observation
            )
            owner = (
                (getattr(self, "task", None) or source)
                if before_arrangement
                else source
            )
            getattr(owner, "product_switch_progress", {}).pop(room, None)
            self.tasks[:] = [task for task in self.tasks if task is not source]

        if deferred:
            timed = [error for error in deferred if error.ready_at is not None]
            next_wait = (
                min(timed, key=lambda error: error.ready_at) if timed else deferred[0]
            )
            raise ProductSwitchDeferred(
                str(next_wait),
                ready_at=next_wait.ready_at,
                rooms=tuple(
                    dict.fromkeys(room for error in deferred for room in error.rooms)
                ),
                room_deferrals=deferred,
                log_reason=getattr(next_wait, "log_reason", None),
            )
        if before_arrangement:
            for _, observation in task_observations:
                if observation["facility"] == "trade" and observation["needs_switch"]:
                    try:
                        with self._product_switch_log_scope(observation["room"]):
                            self._change_trade_product(observation)
                    except RecognizeError as error:
                        raise ProductSwitchFailed(
                            str(error), [observation["room"]]
                        ) from error

        task_ids = {id(task) for task, _ in task_observations}
        self.tasks[:] = [task for task in self.tasks if id(task) not in task_ids]
        self.tasks.sort(
            key=lambda task: (bool(getattr(task, "execution_failure", None)), task.time)
        )
        logger.info("基建批量切换完成，共处理%d个生产站", len(task_observations))

    def drone(
        self,
        room: str,
        not_customize=False,
        not_return=False,
        adjust_time=False,
        skip_enter=False,
        order_tasks=None,
        *,
        routine=False,
    ):
        if self.op_data.is_orundum_trade_room(room):
            logger.info("卖玉贸易站不使用无人机加速：%s", room)
            return False
        if not adjust_time:
            logger.info("基建：无人机加速")
        retain_reserve = not not_customize
        # 点击进入该房间
        if not skip_enter:
            self.enter_room(room)
        # 进入房间详情

        self.tap((self.recog.w * 0.05, self.recog.h * 0.95), interval=3)
        # 关闭掉房间总览
        self._wait_drone_interface(interval=3)

        accelerate = self.find("manufacture_accelerate")
        pause = (
            getattr(self, "_routine_drone_pauses", {}).get(room) if routine else None
        )
        paused = None
        reason = None
        if pause is not None:
            for sample in range(3):
                if sample:
                    self.sleep(0.2)
                    accelerate = self.find("manufacture_accelerate")
                if self.find("connecting") or self.detect_room() != room:
                    continue
                if accelerate:
                    paused = manufacture_detail_pause_state(self.recog.img)
                    if paused is not None:
                        break
                elif (
                    self.find("bill_accelerate") and self.detect_room_type() == "贸易站"
                ):
                    break
            else:
                reason = "未确认制造已恢复"
        elif routine and accelerate:
            paused = manufacture_detail_pause_state(self.recog.img)
        if reason is None and accelerate:
            self._cache_facility_state_from_current_page(room, "manufacture")
        if paused is True:
            if pause is None:
                # 暂停前的缓存名单无法证明当前进驻情况。
                self._routine_drone_pauses[room] = _RoutineDronePause()
            reason = "制造暂停"
        if reason is not None:
            logger.info(
                "%s%s，等待驻员或生产状态变化后再进行定期无人机加速",
                self.translate_room(room),
                reason,
                extra={"log_room": room},
            )
            self.scene_graph_navigation(Scene.INFRA_MAIN)
            return
        if accelerate:
            if pause is not None:
                del self._routine_drone_pauses[room]
            drone_count = self.digit_reader.get_drone(self.recog.gray)
            logger.info(f"当前无人机数量为：{drone_count}")
            if drone_count < self.drone_count_limit or (
                retain_reserve and drone_count == self.drone_count_limit
            ):
                logger.info(
                    f"无人机数量{drone_count}未满足加速条件，阈值为{self.drone_count_limit}->停止"
                )
                return
            logger.info("制造站加速")
            all_in_scope = self._tap_drone_accelerate(
                "manufacture_accelerate", "all_in"
            )
            if retain_reserve:
                self._confirm_drone_count(drone_count - self.drone_count_limit)
            else:
                self.tap(all_in_scope)
                self.tap(accelerate, y_rate=1)
        else:
            product = (
                self._fixed_trade_product(room) or self._read_trade_product_card()[0]
            )
            self.op_data.update_facility_state(room, "trade", product)
            if pause is not None:
                del self._routine_drone_pauses[room]
            if self.op_data.is_orundum_trade_room(room):
                self.scene_graph_navigation(Scene.INFRA_MAIN)
                return False
            accelerate = self.find("bill_accelerate")
            while accelerate and not adjust_time:
                logger.info("贸易站加速")
                all_in_scope = self._tap_drone_accelerate("bill_accelerate", "all_in")
                self.tap(all_in_scope)
                self.tap((self.recog.w * 0.75, self.recog.h * 0.8))
                if self.scene() in self.waiting_scene:
                    if not self.waiting_solver():
                        return
                self.recog.update()
                self.accept_order(room=room)
                if not (
                    self.drone_room is None
                    or (
                        self.drone_room == room and room in self.op_data.run_order_rooms
                    )
                ):
                    break
                if not_customize:
                    drone_count = self.digit_reader.get_drone(self.recog.gray)
                    logger.info(f"当前无人机数量为：{drone_count}")
                    if drone_count < self.drone_count_limit:
                        logger.info(f"无人机数量小于{self.drone_count_limit}->停止")
                        break
                accelerate = self.find("bill_accelerate")
            if adjust_time:
                return self.adjust_order_time(
                    accelerate,
                    room,
                    **({"order_tasks": order_tasks} if order_tasks is not None else {}),
                )
        if not_return:
            return
        self.scene_graph_navigation(Scene.INFRA_MAIN)

    # 用于制造站切换产物，请注意在调用该函数前有足够的无人机，并补足相应制造站产物，目前仅支持中级作战记录与赤金之间的切换
    # def 制造站切换产物(self, room: str, 目标产物: str, not_customize=False, not_return=False):
    #     # 点击进入该房间
    #     self.enter_room(room)
    #     while self.get_infra_scene() == 9:
    #         time.sleep(1)
    #         self.recog.update()
    #     # 进入房间详情
    #     self.tap((self.recog.w * 0.05, self.recog.h * 0.95), interval=3)
    #     # 关闭掉房间总览
    #     error_count = 0
    #     while self.find('manufacture_accelerate') is None:
    #         if error_count > 5:
    #             raise Exception('未成功进入制造详情界面')
    #         self.tap((self.recog.w * 0.05, self.recog.h * 0.95), interval=3)
    #         error_count += 1
    #     accelerate = self.find('manufacture_accelerate')
    #     无人机数量 = self.digit_reader.get_drone(self.recog.gray, self.recog.h, self.recog.w)
    #     if accelerate:
    #         self.tap_element('manufacture_accelerate')
    #         self.recog.update()
    #         剩余制造加速总时间 = self.digit_reader.识别制造加速总剩余时间(self.recog.gray, self.recog.h, self.recog.w)
    #         # logger.info(f'制造站 B{room[5]}0{room[7]} 剩余制造总时间为 {剩余制造加速总时间}')
    #         时 = int(剩余制造加速总时间[0:3])
    #         if 时 > 118: 当前产物 = '经验'
    #         else:   当前产物 = '赤金'
    #         if 当前产物 == 目标产物:
    #             logger.info('返回基建主界面')
    #             while self.get_infra_scene() != 201:
    #                 if self.find('index_infrastructure') is not None:
    #                     self.tap_element('index_infrastructure')
    #                 elif self.find('12cadpa') is not None:
    #                     self.device.tap((self.recog.w // 2, self.recog.h // 2))
    #                 else:
    #                     self.back()
    #                 self.recog.update()
    #         else:
    #             logger.info(f'制造站 B{room[5]}0{room[7]} 当前产物为{当前产物}，切换产物为{目标产物}')
    #             需要无人机数 = 0
    #             while 需要无人机数 < 10:
    #                 总分钟数 = int(剩余制造加速总时间[4:6]) + 60 * 时
    #                 if 当前产物 == '赤金':
    #                     需要无人机数 = (总分钟数 % 72) // 3 + 1
    #                 elif 当前产物 == '经验':
    #                     需要无人机数 = (总分钟数 % 180) // 3 + 1
    #                 else:
    #                     logger.warning('目前不支持该产物切换策略，尚待完善')
    #                     logger.info('返回基建主界面')
    #                     while self.get_infra_scene() != 201:
    #                         if self.find('index_infrastructure') is not None:
    #                             self.tap_element('index_infrastructure')
    #                         elif self.find('12cadpa') is not None:
    #                             self.device.tap((self.recog.w // 2, self.recog.h // 2))
    #                         else:
    #                             self.back()
    #                         self.recog.update()
    #                 if 需要无人机数 > 无人机数量 - 10:
    #                     logger.warning(f'''
    #                     切换产物需要无人机{需要无人机数}个，当前仅有{无人机数量}个，
    #                     无法切换产物，建议该任务至少在{(需要无人机数 - 无人机数量 + 10) * 3.5 // 3}分钟后再执行
    #                     ''')
    #                     logger.info('返回基建主界面')
    #                     while self.get_infra_scene() != 201:
    #                         if self.find('index_infrastructure') is not None:
    #                             self.tap_element('index_infrastructure')
    #                         elif self.find('12cadpa') is not None:
    #                             self.device.tap((self.recog.w // 2, self.recog.h // 2))
    #                         else:
    #                             self.back()
    #                         self.recog.update()
    #                 else:
    #                     logger.warning(f'需要加无人机{需要无人机数}个')
    #                     for 次数 in range(需要无人机数):
    #                         self.tap((self.recog.w * 1320 // 1920, self.recog.h * 502 // 1080), interval=0.05)
    #                     self.recog.update()
    #                     剩余制造加速总时间 = self.digit_reader.识别制造加速总剩余时间(
    #                         self.recog.gray, self.recog.h, self.recog.w)
    #                     # logger.info(f'制造站 B{room[5]}0{room[7]} 剩余制造总时间为 {剩余制造加速总时间}')
    #                 总分钟数 = int(剩余制造加速总时间[4:6]) + 60 * 时
    #                 if 当前产物 == '赤金':
    #                     需要无人机数 = (总分钟数 % 72) // 3 + 1
    #                 elif 当前产物 == '经验':
    #                     需要无人机数 = (总分钟数 % 180) // 3 + 1
    #                 else:
    #                     logger.warning('目前不支持该产物切换策略，尚待完善')
    #                     logger.info('返回基建主界面')
    #                     while self.get_infra_scene() != 201:
    #                         if self.find('index_infrastructure') is not None:
    #                             self.tap_element('index_infrastructure')
    #                         elif self.find('12cadpa') is not None:
    #                             self.device.tap((self.recog.w // 2, self.recog.h // 2))
    #                         else:
    #                             self.back()
    #                         self.recog.update()
    #             self.tap((self.recog.w * 3 // 4, self.recog.h * 4 // 5), interval=3)    # 确认加速
    #             self.tap((self.recog.w * 9 // 10, self.recog.h // 2), interval=1)     # 点击当前产品
    #             if 目标产物 == '经验':
    #                 self.tap((self.recog.w // 2, self.recog.h // 2), interval=1)    # 点击中级作战记录
    #             elif 目标产物 == '赤金':
    #                 self.tap((self.recog.w // 10, self.recog.h // 3), interval=1)   # 进入贵金属分类
    #                 self.tap((self.recog.w // 2, self.recog.h // 4), interval=1)    # 点击赤金
    #             self.tap((self.recog.w * 3 // 4, self.recog.h * 2 // 7), interval=1)    # 点击最多
    #             self.tap((self.recog.w * 3 // 4, self.recog.h * 5 // 6), interval=1)    # 确认数量
    #             self.tap((self.recog.w * 3 // 4, self.recog.h * 7 // 10), interval=1)   # 确认更改

    def _open_check_in_detail(self):
        """训练室主页面点 arrange_check_in（屏幕左侧 ~(101,441)）开进驻信息浮窗。

        旧代码 tap((0.25w, 0.95h))=(480,1026)——该坐标在训练室落在左下角技能/进度
        面板，弹出技能详情浮窗而非进驻信息浮窗（Scene -1 空转 7s 后出房重进）。
        与 turn_on_room_detail 同源：找不到模板就 sleep 等动画重扫。
        """
        if pos := self.find("arrange_check_in"):
            self.tap(pos, interval=0.5)
        elif pos := self.find("arrange_check_in_small"):
            self.tap(pos, interval=0.5)
        else:
            self.sleep()

    def _stationary_selection_button(self):
        buttons = self._profession_filter_buttons(stationary_only=True)
        if len(buttons) != 1:
            return None, None
        resource, x, y = buttons[0]
        h, w = loadres(resource).shape[:2]
        return resource, ((x, y), (x + w, y + h))

    def _require_training_selection(self, index):
        expected = "confirm_train" if index == 1 else "confirm_blue"
        interval, attempts = self.selection_transition_timing()
        deadline = monotonic() + (attempts - 1) * interval
        for attempt in range(attempts):
            if attempt:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    break
                self.sleep(min(interval, remaining))
            if self.recog.img.shape != (1080, 1920, 3):
                continue
            self.require_agent_selection_page()
            resource, pos = self._stationary_selection_button()
            if resource is None:
                continue
            if resource != expected:
                raise AgentSelectionPageChanged(
                    "训练室选人页与所点岗位不符，返回房间重试"
                )
            return pos
        raise AgentSelectionNotReady("训练室选人页的确认按钮未稳定，返回房间重试")

    def choose_train(self, agents: list[str], fast_mode=True, choose_error=0):
        target = None
        submitted = None
        clicks = 0
        retry_at = 0.0
        unknown_cnt = 0
        deadline = monotonic() + 120
        while monotonic() < deadline:
            scene = self.scene()
            if scene == Scene.UNKNOWN:
                unknown_cnt += 1
                if unknown_cnt > 5:
                    unknown_cnt = 0
                    target = None
                    self.back_to_infrastructure()
                    self.enter_room("train")
                else:
                    self.sleep()
            elif scene == Scene.CONNECTING:
                self.sleep(1)
            elif scene == Scene.INFRA_MAIN:
                target = None
                self.enter_room("train")
            elif scene == Scene.INFRA_DETAILS or (
                active_overview(self, "train") and overview_tab(self.recog.img)
            ):
                if not active_overview(self, "train") and not (
                    self.find("room_detail") or self.find("arrange_check_in_on")
                ):
                    self._open_check_in_detail()
                    continue
                remaining = retry_at - monotonic()
                if target is not None and remaining > 0:
                    self.sleep(min(remaining, 1))
                    continue
                observed = self.get_agent_from_room(
                    "train", departing_plan=agents, submitted_training_slot=submitted
                )
                occupants = BaseSchedulerSolver._observed_room_names(
                    "train", observed, RIGHT_SIDE_ROOM_CAPACITY["train"]
                )
                logger.debug("训练室两槽实际驻员：%s", occupants)
                missing = next(
                    (
                        (index, name)
                        for index, name in enumerate(agents)
                        if not BaseSchedulerSolver._training_slot_matches(
                            index, name, occupants[index]
                        )
                    ),
                    None,
                )
                if missing is None:
                    return
                if missing != target:
                    clicks = 0
                target, submitted = missing, None
                if clicks >= 2:
                    raise AgentSelectionNotReady("未能打开训练室选人页，返回房间重试")
                idx, _ = target
                retry_at = monotonic() + 10
                clicks += 1
                if active_overview(self, "train"):
                    self._open_room_selection("train", training_slot=idx)
                else:
                    self.tap((self.recog.w * 0.82, self.recog.h * 0.18 * (idx + 1)))
            elif scene == Scene.TRAIN_FINISH:
                self.tap((self.recog.w * 0.05, self.recog.h * 0.95), interval=0.5)
            elif scene == Scene.TRAIN_MAIN:
                self._open_check_in_detail()
            elif scene in (Scene.INFRA_ARRANGE_ORDER, Scene.RIIC_OPERATOR_SELECT):
                if target is None:
                    self.back()
                    continue
                idx, name = target
                self._require_training_selection(idx)
                label = name if name in ("", "Free") else f"[[operator:{name}]]"
                logger.info(
                    "正在安排 %s 进驻训练室%s",
                    label,
                    "协助位" if idx == 0 else "训练位",
                    extra={
                        "log_room": "train",
                        "log_agents": [name] if name not in ("", "Free") else [],
                        "log_event": {
                            "type": "training-selection",
                            "positions": [{"agent": name, "index": idx}]
                            if name
                            else [],
                        },
                    },
                )
                options = {"choose_error": choose_error} if choose_error else {}
                if idx == 0:
                    self.choose_agent([name], "train", fast_mode, **options)
                else:
                    self.choose_train_ope(name, **options)
                self.tap_confirm("train", training_slot=idx)
                submitted, target = target, None
            else:
                target = None
                self.back_to_infrastructure()
        raise AgentSelectionNotReady("训练室选人超时，返回房间重试")

    @fixed_selection_profile
    def choose_train_ope(self, ope: str, choose_error=0):
        from arknights_mower.utils.selection_branch import branch_filter_state

        order = self.detect_arrange_order("train_trainee")
        if (
            not choose_error
            and ope not in ("Free", "Current", "阿米娅")
            and order is not None
            and order[0] in ("等级", "稀有度")
            and self._select_visible_trainee(ope)
        ):
            self.last_room = "train"
            return
        if order is None or order[0] == "信赖值":
            self.switch_arrange_order("等级", "train_trainee", refresh=False)
        profession = "ALL"
        branch = None
        if ope != "阿米娅" and ope not in ["Current", "Free"]:
            profession = agent_profession[ope]
            self.profession_filter(profession)
            if not choose_error and branch_filter_state(
                getattr(self.recog, "img", None), profession
            ) == (False, False):
                if self._select_visible_trainee(ope, sidebar_open=True):
                    self.last_room = "train"
                    return
                if self.op_data.profession_filter:
                    branch = agent_branch.get(ope)
        if ope in ("Free", "阿米娅"):
            self.profession_filter("ALL")
        # 训练卡片延伸到屏幕右侧，职业栏会遮住末列姓名。
        self._close_profession_filter()
        right_swipe = 0
        max_swipe = 50
        observation = None
        previous_page = None
        narrowed = False
        named_target = ope != "Free"
        profession_pages = []
        while True:
            try:
                candidates = [ope] if named_target else self.get_free_list([])
                sel, ret = self.scan_agent(
                    candidates,
                    max_agent_count=1,
                    train=True,
                    observation=observation,
                    respect_train_selection=ope != "Free",
                )
                observation = None
                if sel and (sel == [ope] or ope == "Free"):
                    ope = sel[0]
                    break
                if (
                    branch
                    and any(name and scope for name, scope in ret)
                    and not any(
                        self.same_agent_page(ret, page, allow_unknown=True)
                        for page in profession_pages
                    )
                ):
                    # 首屏和之后的两个不同页面；同一手势重试、尾页回弹均不算新页。
                    profession_pages.append(tuple(ret))
                if branch and len(profession_pages) == 3:
                    self._set_profession_filter_open(True)
                    narrowed = select_visible_branch(self, profession, branch)
                    branch = None
                    if not narrowed:
                        self.profession_filter("ALL")
                        self.profession_filter(profession)
                    self._close_profession_filter()
                    right_swipe = 0
                    previous_page = observation = None
                    continue
                if right_swipe >= max_swipe:
                    raise AgentPageNotAdvanced("训练干员搜索达到上限，返回房间重试")
                if (
                    not self.low_frame_rate_mode
                    and right_swipe >= 3
                    and ret == previous_page
                ):
                    if not narrowed and getattr(self, "choose_error", None) is not None:
                        self.choose_error.add(ope)
                    raise AgentPageNotAdvanced("训练干员列表已到末尾，返回房间重试")
                previous_page = ret
                moved, observation = self.swipe_agent_page(
                    ret, [ope], train=True, return_page=True
                )
                right_swipe += moved
            except (AgentPageNotAdvanced, AgentCardObservationNotReady) as error:
                if not narrowed:
                    if isinstance(error, AgentPageNotAdvanced):
                        raise TraineeCardUnavailable(
                            ope,
                            getattr(self, "op_data", None),
                            error,
                            candidates=None if named_target else tuple(candidates),
                        ) from error
                    raise
                self.require_agent_selection_page()
                self.profession_filter(profession)
                self._close_profession_filter()
                narrowed = False
                right_swipe = 0
                previous_page = observation = None
        if named_target:
            # 训练位一次只选一人；在当前列表的新帧核对姓名与蓝框即可结束。
            try:
                verified = self.verify_agent([ope], "train", train=True)
            except AgentSelectionPageChanged:
                raise
            except AgentSelectionNotReady:
                verified = False
            if verified:
                self.last_room = "train"
                return
            self.require_agent_selection_page()
            if not self.find("confirm_train"):
                raise AgentSelectionNotReady("训练选人页尚未确认，返回房间重试")
        if narrowed:
            self.profession_filter(profession)
            self._close_profession_filter()
        else:
            self.swipe_left(right_swipe, special_filter=profession, train=True)
        self.ctap((1280, 60), 0.3)
        self.ctap((1280, 60), 0.3)
        logger.debug("验证训练位干员选择")
        if not self.verify_agent([ope], "train", train=True):
            logger.debug([ope])
            raise Exception("检测到干员选择错误，重新选择")
        self.last_room = "train"

    def _select_visible_trainee(self, name, *, sidebar_open=False):
        img = getattr(self.recog, "_img", None)
        if not isinstance(img, np.ndarray):
            return False
        button_x = 1554 if sidebar_open else 1669
        if self._profession_filter_buttons(stationary_only=True) != (
            ("confirm_train", button_x, 997),
        ):
            return False
        try:
            page = self.agent_page_reader(train=True)(img)
        except (cv2.error, ValueError):
            self.require_agent_selection_page()
            return False
        target = [card for card in page if card[0] == name]
        if len(target) != 1 or (
            sidebar_open and not self._cards_before_profession_sidebar(target)
        ):
            return False
        self.require_agent_selection_page()
        if self.find("connecting"):
            raise AgentSelectionNotReady("训练选人页仍在连接，返回房间重试")
        try:
            selected, _ = self.scan_agent(
                [name],
                max_agent_count=1,
                train=True,
                observation=self.observe_agent_page(page, train=True),
                respect_train_selection=True,
                exclude_sidebar=sidebar_open,
            )
            if selected and self.wait_for_arranged_agents(
                [name], train=True, quick_check=True
            ):
                self.require_agent_selection_page()
                return True
        except AgentSelectionPageChanged:
            raise
        except AgentSelectionNotReady:
            pass
        self.require_agent_selection_page()
        if not self.find("confirm_train"):
            raise AgentSelectionNotReady("训练选人页尚未确认，返回房间重试")
        return False

    def get_free_list(
        self,
        agents: list[str] = None,
        *,
        include_full=False,
        current_resident="",
        room=None,
    ) -> list[str]:
        agents = agents or []
        candidates = self.get_dorm_candidates(
            agents, current_resident=current_resident, room=room
        )
        return candidates.filling if include_full else candidates.recovering

    def get_dorm_candidates(
        self, agents=(), *, current_resident="", room=None, fill_slots=()
    ):
        current = self.task
        if fill_slots and room in current.plan:
            # 只在候选快照中解除本房普通补位的预约，保留其他任务与确认目标。
            current = copy.copy(current)
            current.plan = {
                **current.plan,
                room: [
                    "Free" if index in fill_slots else name
                    for index, name in enumerate(current.plan[room])
                ],
            }
        tasks = [
            current,
            *(t for t in getattr(self, "tasks", ()) if t is not self.task),
        ]
        excluded, _ = dorm_task_reservations(self.op_data, tasks, agents)
        waiting_names, _ = self._waiting_shift_reservations(
            current_task=getattr(self, "task", None)
        )
        excluded.update(waiting_names)
        # 当轮回班目标尚未落位时，宿舍补位不能把它当作候补占用。
        current_task = getattr(self, "task", None)
        if current_task is not None and current_task.type == TaskTypes.SHIFT_ON:
            excluded.update(
                name
                for target_room, row in current_task.plan.items()
                if not target_room.startswith("dorm")
                for name in row
                if name not in ("", "Current", "Free")
            )
        excluded.update(getattr(self.task, "backup_retention_releases", ()))
        residents = set(current_resident.split(",")) | set(
            getattr(self.task, "dorm_mood_residents", ())
        )
        if room is not None:
            residents = {
                name
                for name in residents
                if (op := self.op_data.operators.get(name)) is not None
                and op.current_room == room
            }
        return dorm_candidates(self.op_data, excluded, current_residents=residents)

    def dorm_mood_fallback_candidates(self, agents, room, candidates=None):
        """缓存无人需休息时仍搜索未知空闲者；原住者可参加最低心情比较。"""
        task = getattr(self, "task", None)
        if (
            (not room.startswith("dorm"))
            or task is None
            or task.type == TaskTypes.FIAMMETTA
        ):
            return []
        if candidates is None:
            candidates = self.get_dorm_candidates(
                agents,
                current_resident=(
                    task.meta_data if task.type == TaskTypes.RELEASE_DORM else ""
                ),
                room=room,
            )
        names = candidates.filling
        if (
            getattr(self.op_data, "idle_dorm_search_exhausted", False)
            and not candidates.estimated_recovering
        ):
            return []
        if (
            not any(
                not self.op_data.operators[name].current_room
                for name in candidates.recovering
            )
            and candidates.unknown
        ):
            # 空床、普通补床和清退共用游戏心情升序确认，未知缓存不能关闭搜索。
            return names
        resident_names = list(getattr(task, "dorm_mood_residents", ()))
        if task.type == TaskTypes.RELEASE_DORM:
            resident_names.extend(task.meta_data.split(","))
        if not resident_names:
            return []
        residents = [
            op
            for name in resident_names
            if (op := self.op_data.operators.get(name)) is not None
            and op.current_room == room
            and has_resting_mood(op)
            and resting_mood(op) >= op.upper_limit
            and not self.op_data.skip_idle_dorm_release(name)
            and not self.op_data.has_rest_mood_limit(name)
        ]
        if not residents:
            return []
        if self.op_data.config.mood_limits is None or not any(
            resting_mood(self.op_data.operators.get(name)) < resting_mood(current)
            for current in residents
            for name in names
        ):
            return []
        return names

    def _pending_group_transitions(self):
        """队列中已开始且仍待确认的换班保留已观测恢复上下文。"""
        transitions = {}
        for task in getattr(self, "tasks", ()):
            if getattr(task, "group_shift_expected", {}):
                transitions.update(
                    self.op_data.arrangement_group_transitions(
                        task.plan,
                        group_transitions=getattr(task, "group_shift_transitions", {}),
                    )
                )
        return transitions

    def _execution_group_transitions(self, plan=None):
        """执行与读房共用待确认状态，剩余明确安排优先覆盖。"""
        task = getattr(self, "task", None)
        return self.op_data.arrangement_group_transitions(
            (getattr(task, "plan", {}) if plan is None else plan) or {},
            group_transitions={
                **self._pending_group_transitions(),
                **getattr(task, "group_shift_transitions", {}),
            },
        )

    def _dorm_assignment_at_limit(self, task, name):
        if getattr(task, "emergency_dorm", False) or getattr(
            task, "emergency_recovery_release", False
        ):
            state = getattr(self, "emergency_state", None) or {}
            return self.op_data.rest_mood_complete(
                name, recovery_target=state.get("targets", {}).get(name)
            )
        return self.op_data.rest_mood_complete(name)

    def _cancel_dorm_recovery_targets(self, plan, group_transitions, *, task=None):
        """整批合法取消先于任何容量检查，确认目标与首次改写同步。"""
        if task is None:
            task = getattr(self, "task", None)
        expected = getattr(task, "group_shift_expected", {})
        for room, names in plan.items():
            if not room.startswith("dorm"):
                continue
            for index, name in enumerate(names):
                current = self.op_data.get_current_operator(room, index)
                if (
                    getattr(task, "simple_dorm_fill", False)
                    and current is not None
                    and current.name == name
                ):
                    continue
                if name in (
                    "",
                    "Current",
                    "Free",
                ) or not self.op_data.is_dynamic_dorm_position(
                    room, index, name, group_transitions=group_transitions
                ):
                    continue
                capped = self._dorm_assignment_at_limit(task, name)
                if resting_tier(self.op_data, name) != RestingTier.EXCLUDED and (
                    not capped or self.op_data.is_free_room_excluded(name)
                ):
                    continue
                if expected.get((room, index)) == name:
                    expected.pop((room, index))
                    remaining = task.plan.get(room, [])
                    if remaining[index : index + 1] == [name]:
                        remaining[index] = "Free"
                logger.info(
                    "取消动态恢复目标：房间=%s，位置=%s，干员=%s，原因=%s",
                    room,
                    index + 1,
                    name,
                    "达到个人心情上限" if capped else "宿舍恢复排除",
                )
                names[index] = "Free"

    def _cancel_released_group_shift_targets(self, name):
        """个人上限清退实测完成后，同步其他换班任务的动态恢复目标。"""
        for task in [*self.tasks, *getattr(self, "waiting_group_shifts", ())]:
            plan = {}
            for (room, index), expected in getattr(
                task, "group_shift_expected", {}
            ).items():
                if expected == name:
                    plan.setdefault(room, ["Current"] * len(self.op_data.plan[room]))[
                        index
                    ] = name
            if not plan:
                continue
            transitions = self.op_data.arrangement_group_transitions(
                task.plan,
                group_transitions=getattr(task, "group_shift_transitions", {}),
            )
            pending_slots = {
                (room, index)
                for room, names in plan.items()
                for index, target in enumerate(names)
                if target == name
                and task.plan.get(room, [])[index : index + 1] == [name]
            }
            self._cancel_dorm_recovery_targets(plan, transitions, task=task)
            for room, index in pending_slots:
                if (room, index) not in task.group_shift_expected:
                    # 清退已经完成，原任务只保留其他动作，不再重选这个床位。
                    task.plan[room][index] = "Current"
            for room in {room for room, _ in pending_slots}:
                if all(target == "Current" for target in task.plan[room]):
                    del task.plan[room]

    def _release_vacancies(self, room, row):
        """普通清退只顺带填同房已开放、无人且未被其他任务预约的空床。"""
        vacancies = {
            position
            for position in vacant_dorm_slots(
                self.op_data, self.op_data.reserved_product_beds
            )
            if position[0] == room and row[position[1]] == "Current"
        }
        if not vacancies:
            return ()
        _, reserved, _, _ = self._dorm_recovery_reservations(
            [t for t in self.tasks if t is not self.task], current_task=self.task
        )
        return sorted(index for _, index in vacancies - reserved)

    def _protect_dorm_residents(self, room, capacity_plan, group_transitions):
        """先核对具名安排和必须保留的住客，再决定哪些床可用于补位。"""
        agents = capacity_plan[room]
        self._cancel_dorm_recovery_targets(capacity_plan, group_transitions)
        # 补床任务入队后名单也可能改变；执行时重新检查明确写入的姓名。
        for index, name in enumerate(agents):
            current = self.op_data.get_current_operator(room, index)
            if (
                getattr(self.task, "simple_dorm_fill", False)
                and current is not None
                and current.name == name
            ):
                continue
            if name in (
                "",
                "Current",
                "Free",
            ) or not self.op_data.is_dynamic_dorm_position(
                room, index, name, group_transitions=group_transitions
            ):
                continue
            if (
                current is None or current.name != name
            ) and not self.op_data.dorm_capacity_allows(
                name,
                (room, index),
                plan=capacity_plan,
                group_transitions=group_transitions,
            ):
                agents[index] = "Free"
                self._check_group_shift_targets(
                    agents, room, reason=f"具名入住 {name} 未通过绑组宿舍额度检查"
                )
        moving = (
            {
                name
                for target_room, names in capacity_plan.items()
                for target_index, name in enumerate(names)
                if name not in ("Current", "Free", "")
                and (
                    (op := self.op_data.operators.get(name)) is None
                    or (op.current_room, op.current_index)
                    != (target_room, target_index)
                )
            }
            if self.task is not None
            else set()
        )
        departing = set()
        if getattr(self.task, "emergency_recovery_release", False):
            recovery_targets = (self.emergency_state or {}).get("targets", {})
            for name in getattr(self.task, "emergency_staffing_members", ()):
                op = self.op_data.operators.get(name)
                target = recovery_targets.get(name)
                if (
                    op is not None
                    and op.current_room == room
                    and target is not None
                    and not self.op_data.is_free_room_excluded(name)
                    and recovery_target_reached(op, target)
                ):
                    # 救急清退名单已核对恢复目标，补位不能把本人选回原床。
                    departing.add(name)
        moving.update(departing)
        # 名单可能在任务入队后才修改；已写明新入住者的旧补床任务也须保床。
        # 本次已明确上班或换床的原入住者可移动，不能仅因上限清退为空闲。
        for index in range(len(agents)):
            current = self.op_data.get_current_operator(room, index)
            if (
                current is not None
                and current.name not in agents
                and current.name not in moving
                and self.op_data.is_free_room_excluded(current.name)
                and self.op_data.is_dynamic_dorm_position(
                    room, index, current.name, group_transitions=group_transitions
                )
            ):
                agents[index] = current.name
        return moving, departing

    def preserve_resting_crafters(
        self, agents, room, *, review=None, fill_vacancies=False
    ):
        """按统一层级解析 Free，并让实际选人遵守正在休息者的接管规则。"""
        if not room.startswith("dorm") or (
            getattr(getattr(self, "task", None), "type", None) == TaskTypes.FIAMMETTA
        ):
            return
        capacity_plan = dict(getattr(self.task, "plan", {}) or {})
        capacity_plan[room] = agents
        group_transitions = self._execution_group_transitions(capacity_plan)
        moving, departing = self._protect_dorm_residents(
            room, capacity_plan, group_transitions
        )
        if "Free" not in agents:
            return
        free = [index for index, name in enumerate(agents) if name == "Free"]
        now = datetime.now()
        current_resident = (
            self.task.meta_data
            if self.task is not None and self.task.type == TaskTypes.RELEASE_DORM
            else ""
        )
        candidates = self.get_dorm_candidates(
            agents,
            current_resident=current_resident,
            room=room,
            fill_slots=review.slots if review else (),
        )
        mood_fallback = self.dorm_mood_fallback_candidates(agents, room, candidates)
        pool = DormFillPool(
            self.op_data,
            candidates,
            now,
            estimates=(*review.observed, *review.slots.values()) if review else (),
            rejected=review.rejected if review else (),
        )
        if review and pool.names and (review.observed or any(review.slots.values())):
            mood_fallback = []
        if review:
            free = review.ordered_slots(self.op_data, room, free, pool)
        beds = {bed.position: bed for bed in self.op_data.dorm}
        targets = self.task.release_dorm_targets() if current_resident else {}
        strict = getattr(self.task, "strict_mood_limit", False)
        for index in free:
            position = (room, index)
            current = self.op_data.get_current_operator(*position)
            if (
                current is not None
                and resting_tier(self.op_data, current.name, now)
                == RestingTier.EXCLUDED
            ):
                current = None
            measured_full = (
                current is not None
                and has_resting_mood(current, now)
                and resting_mood(current, now) >= current.upper_limit
            )
            # 按原床判断能否留给选人页搜索。救急离宿时须先用已知候选补齐菲亚梅塔前的床。
            search = mood_fallback and (
                current is None
                or measured_full
                and not self.op_data.is_free_room_excluded(current.name)
            )
            if current is not None and (
                current.name in moving
                or current.name in agents
                or strict
                and self.task.meta_data == current.name
                and self.op_data.has_rest_mood_limit(current.name)
                and not self.op_data.is_free_room_excluded(current.name)
            ):
                # 已另有去向或确需离宿的人不能被满员兜底选回原床。
                current = None
            occupied = None
            if current is not None:
                bed = beds.get(position)
                full = measured_full or (
                    bed is not None and bed.time is not None and bed.time <= now
                )
                if (
                    not full
                    and current.is_high()
                    and self.op_data.plan[room][index].agent == current.name
                    and self.op_data.is_auto_free_dorm_slot(
                        room, index, group_transitions=group_transitions
                    )
                ):
                    continue
                # 普通接管必须保护原住客。清退仍须核实已回满或计时到期。
                if not full or (
                    targets.get(current.name) != position
                    and not self.op_data.rest_mood_complete(current.name)
                    and self.op_data.is_dynamic_dorm_position(
                        room, index, current.name, group_transitions=group_transitions
                    )
                ):
                    if bed is None:
                        agents[index] = current.name
                        continue
                    occupied = bed
            replacement = pool.pick(
                position,
                capacity_plan,
                occupied=occupied,
                preferred=review.slots.get(index) if review else None,
                group_transitions=group_transitions,
            )
            if occupied is not None and replacement is None:
                agents[index] = current.name
                continue
            if search:
                continue
            if replacement is not None:
                agents[index] = replacement
                pool.names.remove(replacement)
            elif (
                current is not None
                and self.op_data.is_dynamic_dorm_position(
                    room, index, current.name, group_transitions=group_transitions
                )
                and not self.op_data.rest_mood_complete(current.name)
            ):
                # 无人需要接替时保留原住者，满心情本身不应制造空床。
                agents[index] = current.name
                if measured_full:
                    current.dorm_mood_fallback = room
                    logger.info(
                        f"{room} 保留满心情干员 {current.name}："
                        "没有缓存有效且需要恢复的空闲候选，优先保持宿舍满员"
                    )
            else:
                known = pool.pick_full(
                    (room, index), capacity_plan, group_transitions=group_transitions
                )
                if known is not None:
                    if known in self.op_data.operators:
                        agents[index] = known
                        self.op_data.operators[known].dorm_mood_fallback = room
                    else:
                        agents[index] = "Free"
                else:
                    # 未知心情统一交给游戏页面，不能直接按默认24指定姓名。
                    agents[index] = "Free" if candidates.unknown else ""
        if fill_vacancies and pool.names and not mood_fallback and "Free" not in agents:
            # 只使用本轮清退剩下的已知候选，不为额外空床开启搜索或新增房间。
            for index in self._release_vacancies(room, agents):
                incoming = pool.pick(
                    (room, index), capacity_plan, group_transitions=group_transitions
                )
                if incoming is None or self.op_data.dorm_isolation_cost(
                    incoming, room, index, plan=capacity_plan
                ):
                    continue
                agents[index] = incoming
                pool.names.remove(incoming)
                free.append(index)
        self._check_group_shift_targets(agents, room, reason="补位后恢复原任务目标")
        if self.task is not None:
            # 只跟踪本次 Free 解析出的姓名。后续换班在同一位置写入的其他人仍是明确安排。
            fillers = getattr(self.task, "dorm_selection_fillers", {})
            fillers.setdefault(room, {}).update(
                {index: agents[index] for index in free}
            )
            self.task.dorm_selection_fillers = fillers
        if (
            departing
            and "菲亚梅塔" in agents
            and "" in agents[: agents.index("菲亚梅塔")]
        ):
            raise RescueReleasePaddingUnavailable(
                room, "救急清退等待菲亚梅塔前的床位补位"
            )
        # 游戏确认后会把空位挤到末尾，后续读房和恢复计时使用同一位置。
        if "Current" not in agents:
            agents[:] = [name for name in agents if name] + [""] * agents.count("")
        return [name for name in mood_fallback if name not in agents]

    def _check_group_shift_targets(self, agents, room, *, reason):
        """原任务确认目标优先于执行期补位，返回是否需要重新选人。"""
        # 训练室分别选择协助位和训练位，单次选人名单不代表整房安排。
        if room == "train":
            return False
        task = getattr(self, "task", None)
        expected = getattr(task, "group_shift_expected", {})
        required = {
            index: name
            for (target_room, index), name in expected.items()
            if target_room == room
        }
        if required:
            targets = ["Current"] * (max(required) + 1)
            for index, name in required.items():
                targets[index] = name
            protected_plan = {room: targets}
            self._suppress_facility_arrangement(protected_plan)
            required = {
                index: name
                for index, name in enumerate(protected_plan.get(room, ()))
                if name != "Current"
            }
        conflicts = []
        for index, name in required.items():
            selected = agents[index] if index < len(agents) else ""
            if selected == name:
                continue
            if selected == "Current":
                actual = self.op_data.get_current_operator(room, index)
                if actual is not None and actual.name == name:
                    continue
            conflicts.append({"index": index, "expected": name, "selected": selected})
        duplicate_slots = [
            index
            for index, name in enumerate(agents)
            if name in required.values() and required.get(index) != name
        ]
        if not conflicts and not duplicate_slots:
            return False
        row = task.plan.setdefault(room, list(agents))
        for names in (agents, row):
            for index, name in enumerate(names):
                if name in required.values() and required.get(index) != name:
                    names[index] = "Free"
            for index, name in required.items():
                names.extend(["Current"] * max(0, index + 1 - len(names)))
                names[index] = name
        differences = "；".join(
            f"第{item['index'] + 1}位确认 {item['expected']}，选人 {item['selected'] or '空位'}"
            for item in conflicts
        )
        try:
            saved = save_current_state()
            save_error = ""
        except Exception as exc:
            saved, save_error = False, f"（{exc}）"
        preservation = (
            "恢复后的任务已保存"
            if saved
            else f"运行状态保存失败{save_error}，任务仅保留在内存，重启可能无法恢复本次目标"
        )
        logger.warning(
            f"换班确认目标冲突：任务={task.type.display_value}@{task.time.isoformat()}，"
            f"房间={room}，目标差异={differences}，重复位置={duplicate_slots}，"
            f"恢复名单={agents}，原因={reason}，"
            f"待确认换班={getattr(task, 'group_shift_transitions', {})}；"
            f"保留原任务目标，继续本次安排；{preservation}",
            extra={"archive_screenshots": False},
        )
        return True

    def prepare_dorm_selection(
        self, agents, room, *, preserve_dorm_occupants=False, review=None
    ):
        """执行边界统一解析名单；解析结果同时交给单回排序和实际选人。"""
        # 充能和归位均使用肥鸭任务的明确名单；不养闲人、上限清退及
        # 普通补床不能把充能对象改成 Free，也不能用原入住者覆盖它。
        if getattr(getattr(self, "task", None), "type", None) == TaskTypes.FIAMMETTA:
            return []
        task = getattr(self, "task", None)
        if review:
            original = agents
            agents = review.open_row(agents)
        for (target_room, index), expected in getattr(
            task, "backup_retention_empty_slots", {}
        ).items():
            if target_room != room or index >= len(agents) or agents[index] != "":
                continue
            current = self.op_data.get_current_operator(room, index)
            # 清空只作用于生成任务时的原住者，后续观测的其他住客不被误退。
            if current is not None and (
                current.name != expected
                or self.op_data.is_free_room_excluded(current.name)
                or self.op_data.operators[current.name].room
            ):
                agents[index] = current.name
        if preserve_dorm_occupants:
            plan = dict(getattr(task, "plan", {}) or {})
            plan[room] = agents
            group_transitions = self._execution_group_transitions(plan)
        current_list = set()
        for idx, n in enumerate(agents):
            if getattr(getattr(self, "task", None), "simple_dorm_fill", False):
                current = self.op_data.get_current_operator(room, idx)
                if current is not None and current.name == n:
                    current_list.add(n)
                    continue
            if n not in current_list:
                current_list.add(n)
            elif n not in ("", "Free", "Current"):
                agents[idx] = "Free"
            if (
                preserve_dorm_occupants
                and room.startswith("dorm")
                and agents[idx] in self.op_data.operators
                and self._dorm_assignment_at_limit(task, agents[idx])
                and not self.op_data.is_free_room_excluded(agents[idx])
                and self.op_data.is_dynamic_dorm_position(
                    room, idx, agents[idx], group_transitions=group_transitions
                )
            ):
                self.op_data.operators[agents[idx]].depletion_rate = 0
                agents[idx] = "Free"
                logger.info("检测个人心情上限释放休息位")
        if not preserve_dorm_occupants:
            fallback = self.preserve_resting_crafters(agents, room, review=review) or []
            expected = getattr(getattr(self, "task", None), "group_shift_expected", {})
            relocated = {}
            for slot, name in list(expected.items()):
                if slot[0] == room and name in agents:
                    # 空位整理可移动其他恢复目标；确认位置跟随最终名单。
                    relocated[room, agents.index(name)] = name
                    expected.pop(slot)
            expected.update(relocated)
            self._check_group_shift_targets(
                agents, room, reason="执行边界准入与床位整理"
            )
            if review:
                original[:] = agents
                row = task.plan.get(room)
                if row is not None and row is not original:
                    for index in review.slots:
                        if index < len(row):
                            row[index] = agents[index]
            return fallback
        return []

    def refresh_dorm_selection_candidates(self, agents, room):
        """补位前只核验心情升序首屏，缓存仍有恢复者时也发现新候选。"""
        task = getattr(self, "task", None)
        if (
            not room.startswith("dorm")
            or task is None
            or task.type == TaskTypes.FIAMMETTA
        ):
            return None
        slots = ordinary_fill_slots(self.op_data, task, room, agents)
        if not slots:
            return None
        planned = {name for name in slots.values() if name}
        if getattr(self.op_data, "idle_dorm_search_exhausted", False):
            # 搜索已结束时不再翻页，具名接管仍须通过当前准入条件。
            return DormFillReview(slots) if planned else None
        unreserved = [name for index, name in enumerate(agents) if index not in slots]
        snapshot = self.get_dorm_candidates(unreserved, room=room, fill_slots=slots)
        previous = getattr(self, "_dorm_fill_page", None)
        if previous is not None:
            remaining = previous.remaining(self.op_data, room, snapshot, len(slots))
            if remaining:
                # 本房重试不能将刚使用过的证据当作另一间宿舍的新首屏。
                self._dorm_fill_page = replace(previous, room=room)
                return DormFillReview(slots, remaining)
        if not snapshot.recovering and not planned.intersection(
            snapshot.estimated_recovering
        ):
            if planned.difference(snapshot.filling) or any(
                name and self.op_data.get_current_operator(room, index)
                for index, name in slots.items()
            ):
                return DormFillReview(slots)
            return None
        self.switch_arrange_order("心情", room, True, refresh=False)
        self.swipe_left(1, "ALL")
        _, page = self.scan_agent([], full_scan=True)
        eligible = self.observe_agent_moods(
            page,
            snapshot.filling,
            self.op_data.dorm_mood_estimates,
            False,
            verify_idle=True,
        )
        observed = []
        for name, _ in page:
            if name not in eligible or name in observed:
                continue
            mood = dorm_candidate_mood(self.op_data, name)
            if mood is None or mood >= getattr(
                self.op_data.operators.get(name), "upper_limit", 24
            ):
                continue
            if name not in self.op_data.operators:
                self.op_data.add(Operator(name, ""))
            observed.append(name)
        rejected = frozenset(name for name, _ in page if name not in eligible)
        if "_dorm_fill_page" in self.__dict__:
            estimates = self.op_data.dorm_mood_estimates
            self._dorm_fill_page = DormMoodPage(
                room,
                frozenset(name for name, _ in page),
                {
                    name: estimates[name]
                    for name, _ in page
                    if name in eligible and name in estimates
                },
                frozenset(
                    name
                    for name, op in self.op_data.operators.items()
                    if op.current_room
                ),
            )
        return DormFillReview(slots, tuple(observed), rejected)

    def _check_workshop_selection_mood(self, name, mood):
        """选择加工干员前复用当前卡片，低心情取消换入，未知沿用入站实读。"""
        from arknights_mower.utils.workshop_automation import workshop_task_snapshot
        from arknights_mower.utils.workshop_limits import workshop_material_block_reason

        if name != self.task.meta_data or mood is None:
            return
        observed_at = datetime.now()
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
                datetime.now()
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
            selection_time = datetime.now()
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
        verification_started_at = datetime.now()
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

    def _reconcile_room_observation(
        self, room, observed, *, group_transitions=None, expected_agents=None
    ):
        """提交已确认岗位的驻员归属、离宿结果及恢复责任。"""
        slots = {
            index: item["agent"]
            for index, item in enumerate(observed)
            if item.get("observed", True)
        }
        complete = len(slots) == len(observed)
        if room.startswith("room_") and observed:
            empty_rooms = getattr(self, "_confirmed_empty_work_rooms", None)
            if any(slots.values()):
                if empty_rooms is not None:
                    empty_rooms.discard(room)
            elif complete:
                if empty_rooms is None:
                    self._confirmed_empty_work_rooms = empty_rooms = set()
                empty_rooms.add(room)
        task = self.task
        if expected_agents is not None and room.startswith("dorm"):
            # 两人充能等短名单会清空其余床位，读房仍返回完整宿舍。
            expected_agents = expected_agents + [""] * (
                len(self.op_data.plan[room]) - len(expected_agents)
            )
        confirmed_release = (
            room.startswith("dorm")
            and complete
            and task is not None
            and (task.plan.get(room) if expected_agents is None else expected_agents)
            == [item["agent"] for item in observed]
        )
        for name, operator in self.op_data.operators.items():
            if (
                operator.current_room != room
                or not complete
                and operator.current_index not in slots
                or slots.get(operator.current_index) == name
            ):
                continue
            confirmed_departure = confirmed_release or (
                room.startswith("dorm")
                and complete
                and getattr(task, "strict_mood_limit", False)
                and task.meta_data == name
                and self.op_data.has_rest_mood_limit(name)
                and getattr(task, "mood_limit", None) in (None, operator.upper_limit)
            )
            retain_dorm_sample = (
                confirmed_departure
                and name not in slots.values()
                and operator.time_stamp is not None
                and has_resting_mood(operator)
                and not operator.mood_is_prediction
            )
            if room.startswith("dorm"):
                _, bed = self.op_data.get_dorm_by_name(
                    name, group_transitions=group_transitions
                )
                if bed is not None and bed.name == name:
                    bed.reset()
                if (
                    getattr(self.task, "strict_mood_limit", False)
                    and self.task.meta_data == name
                ):
                    operator.rest_mood_release_limit = operator.upper_limit
            operator.current_room, operator.current_index = "", -1
            if (
                confirmed_release
                and name not in slots.values()
                and getattr(task, "strict_mood_limit", False)
                and task.meta_data == name
                and self.op_data.has_rest_mood_limit(name)
                and getattr(task, "mood_limit", None) in (None, operator.upper_limit)
            ):
                self._cancel_released_group_shift_targets(name)
            if retain_dorm_sample:
                # 离宿保留原实读及采样时间，待命后停止沿用宿舍恢复速度。
                operator.depletion_rate = 0
            else:
                operator.time_stamp = None
            if name == "菲亚梅塔":
                self._refresh_fiammetta_task(None)
            if self.task is not None and self.task.type != TaskTypes.SHIFT_OFF:
                release_task = self.find_next_task(
                    task_type=TaskTypes.RELEASE_DORM, operator_name=name
                )
                if release_task and self.task is not release_task:
                    release_task.remove_release_dorm_operator(name)
                    if not release_task.plan:
                        remove_queued_task(self.tasks, release_task)
            logger.info(
                f"重设 [[operator:{name}]] 至空闲",
                extra={
                    "log_room": room,
                    "log_agents": [name],
                    "log_event": {"type": "operator-reset-idle"},
                },
            )
        if getattr(self.task, "emergency_staffing", False) and isinstance(
            self.emergency_state, dict
        ):
            targets = self.emergency_state.get("staffing_plan", {}).get(room, [])
            confirmed = [
                name if slots.get(index) == name else "Current"
                for index, name in enumerate(targets)
            ]
            self._emergency_sync_compensation({room: confirmed})
        if room.startswith("dorm") and slots:
            self._recovery_plan_dirty = True
        pause = getattr(self, "_routine_drone_pauses", {}).get(room)
        if pause is not None and observed:
            roster = frozenset((index, name) for index, name in slots.items() if name)
            if complete:
                pause.observed_roster = roster
                if not roster:
                    pause.checked_roster = roster
            elif pause.observed_roster is not None and roster - pause.observed_roster:
                pause.observed_roster = roster.union(
                    (index, name)
                    for index, name in pause.observed_roster
                    if index not in slots
                )
        if not complete:
            logger.warning("%s 名单识别未决，保留未确认驻员与床位缓存", room)
            return
        # 完整空房间同样产生成功观测；部分名单只更新已确认岗位。
        observations = getattr(self.op_data, "room_observations", {})
        observations[room] = observations.get(room, 0) + 1
        self.op_data.room_observations = observations
        if getattr(self, "defer_backup_plan_until_mood_read", False):
            self._initial_verified_rooms = getattr(
                self, "_initial_verified_rooms", set()
            )
            self._initial_verified_rooms.add(room)
        self._observe_rescue_staffing_log(room, observed)

    def refresh_current_room(self, room, current_index=None):
        _current_room = self.op_data.get_current_room(room, current_index=current_index)
        if _current_room is None:
            self.get_agent_from_room(room)
            _current_room = self.op_data.get_current_room(room, True)
        return _current_room

    def get_order_remaining_time(self):
        if self.task.type == TaskTypes.RUN_ORDER and self.task.meta_data:
            self._reach_run_order_trade_page(self.task.meta_data, order_list=True)
        else:
            self._wait_drone_interface()
        # 订单剩余时间
        execute_time = self.double_read_time(
            self._run_order_time_region(),
            use_digit_reader=True,
        )
        return round((execute_time - datetime.now()).total_seconds(), 1)

    def _cancel_pending_shift_on(self, name):
        """实际上岗只撤销本人的旧工作目标，保留宿舍迁移和其他人的动作。"""
        locks_changed = False
        for task in task_view(self.tasks, TaskScope.REPLAN):
            if (
                task is getattr(self, "task", None)
                or task.type != TaskTypes.SHIFT_ON
                or getattr(task, "group_shift_expected", {})
                or not any(
                    name in names
                    for plan in (task.plan, getattr(task, "backup_shift_intent", {}))
                    for room, names in plan.items()
                    if not room.startswith("dorm")
                )
            ):
                continue
            if hasattr(task, "backup_shift_intent") and not getattr(
                task, "backup_shift_active", False
            ):
                task.plan = copy.deepcopy(task.backup_shift_intent)
                del task.backup_shift_intent
                del task.backup_shift_conditions
            task.plan = {
                room: names
                if room.startswith("dorm")
                else ["Current" if agent == name else agent for agent in names]
                for room, names in task.plan.items()
                if room.startswith("dorm")
                or any(agent not in (name, "Current") for agent in names)
            }
            locked = getattr(task, "product_shift_locked", False)
            locks_changed |= locked
            # 只剩清床动作时也移除，不能留下无人回班的旧清床任务。
            if not any(
                agent not in ("Current", "Free", "")
                for names in task.plan.values()
                for agent in names
            ):
                self.tasks[:] = [queued for queued in self.tasks if queued is not task]
            elif locked:
                slots = {
                    (room, index)
                    for room, names in task.plan.items()
                    for index, agent in enumerate(names)
                    if agent != "Current"
                }
                self._reserve_deferred_product_shift(task, slots)
            logger.info(f"{name}已重新上岗，撤销其旧上班安排")
        if locks_changed:
            self._refresh_deferred_product_reservations()

    def current_room_changed(self, instance, *, started_working=False):
        if self._initial_mood_read_pending():
            return
        # 构造干员及副表演算也可能设置位置；仅实际登记对象的上岗使预约失效。
        if self.op_data.operators.get(instance.name) is not instance:
            return
        if started_working:
            self._cancel_pending_shift_on(instance.name)
        if not self.op_data.first_init:
            logger.info(f"{instance.name} 房间变动")
            if instance.refresh_order_room[0]:
                ref_rooms = (
                    instance.refresh_order_room[1]
                    if instance.refresh_order_room[1]
                    else list(self.op_data.run_order_rooms.keys())
                )
                for ref_room in ref_rooms:
                    self.refresh_run_order_time(ref_room)
            if (
                instance.name in self.op_data.operators
                and self.op_data.operators[instance.name].refresh_drained
            ):
                self.refresh_drained_time()

    def refresh_drained_time(self):
        logger.debug("刷新用尽倒计时")
        invalidate_replacement_checks(self)
        solved = []
        for agent in self.op_data.exhaust_agent:
            if agent in solved:
                continue
            logger.debug(f"开始检查{agent}")
            shift_off = self.find_next_task(
                datetime.now() + timedelta(minutes=1),
                task_type=TaskTypes.EXHAUST_OFF,
                operator_name=agent,
                compare_type=">",
                scope=TaskScope.REPLAN,
            )
            if shift_off:
                logger.info(f"移除 {shift_off.meta_data} 用尽下班任务以刷新时间")
                exhausts = shift_off.meta_data.split(",")
                solved.extend(exhausts)
                remove_queued_task(self.tasks, shift_off)
                for o in exhausts:
                    self.op_data.operators[o].time_stamp = None
                self.task
            else:
                self.op_data.operators[agent].time_stamp = None
        if solved:
            self.tasks.append(
                (
                    SchedulerTask(
                        time=datetime.now(),
                        task_plan={},
                        task_type=TaskTypes.NOT_SPECIFIC,
                    )
                )
            )

    def refresh_run_order_time(self, room):
        logger.debug("检测到插拔房间人员变动！")
        for pending in task_view(self.tasks, TaskScope.REPLAN):
            if pending.type != TaskTypes.RUN_ORDER or pending.meta_data != room:
                continue
            if pending is self.task or any(
                getattr(pending, field, False)
                for field in (
                    "run_order_original_roster",
                    "run_order_restore_pending",
                    "emergency_original_roster",
                    "maintenance_replacement_run",
                    "maintenance_advance_before_backup",
                )
            ):
                return
            remove_queued_task(self.tasks, pending)
            self._queue_order_refresh(room)
            logger.info("实际驻员变化，重新读取 %s 的跑单时间", room)
            return

    def _retain_dorm_recovery_plan(self, room):
        rooms = getattr(self.task, "dorm_recovery_restore", ())
        if room not in rooms:
            self.task.dorm_recovery_restore = [*rooms, room]

    def _remove_trailing_dorm_recipient(
        self, room, observed, retained, target, recipient
    ):
        """仅在末床一人需要离宿时，核对本帧姓名和移出按钮。"""
        index = len(retained)
        if (
            index not in (3, 4)
            or not recipient
            or retained[-1] != target
            or [row["agent"] for row in observed]
            != retained + [recipient] + [""] * (4 - index)
            or not observed[index].get("mood_sampled")
            or self.op_data.is_free_room_excluded(recipient)
            or any(
                row.get("measured_mood") != 24
                or row.get("recovery_seconds") is not None
                for row in observed[: index - 1]
            )
        ):
            return False
        return self._tap_dorm_remove_button(room, index, recipient)

    def _arrangement_frame(
        self, room, names, started_at, task
    ) -> _ArrangementFrame | None:
        recog = getattr(self, "recog", None)
        device = getattr(self, "device", None)
        if (
            not isinstance(recog, Recognizer)
            or device is None
            or recog.device is not device
            or task is None
            or task is not self.task
            or room in getattr(task, "dorm_recovery_restore", ())
        ):
            return None
        image, gray, stamp = recog._img, recog._gray, recog.capture_started_at
        if (
            not isinstance(image, np.ndarray)
            or image.shape != (1080, 1920, 3)
            or not isinstance(gray, np.ndarray)
            or gray.shape != image.shape[:2]
            or not isinstance(stamp, datetime)
            or stamp < started_at
            or not names
            or not all(names)
            or len(set(names)) != len(names)
            or names != tuple(task.plan.get(room, ()))
        ):
            return None
        return _ArrangementFrame(
            task=task,
            room=room,
            names=names,
            recognizer=recog,
            device=device,
            touch_control=getattr(device, "control", None),
            image=image,
            gray=gray,
            capture_started_at=stamp,
        )

    def _dorm_removal_frame(self, room, observed, started_at, task):
        if len(observed) != 5 or not all(row.get("observed", True) for row in observed):
            return None
        names = tuple(row["agent"] for row in observed)
        return self._arrangement_frame(room, names, started_at, task)

    def _dorm_remove_position(self, room, index, resident, bottom, expected_third):
        if self.find("connecting"):
            raise RecognizeError("移出宿舍住客前正在联网，重新核对房间")
        top = (532 if bottom else 762) if index == 3 else 741
        gray = self.recog.gray
        if expected_third and (
            not self.find("infra_no_operator", scope=((1288, 741), (1869, 932)))
            or self.read_operator_in_room(cropimg(gray, ((1460, 348), (1785, 403))))
            != expected_third
        ):
            return None
        name = self.read_operator_in_room(
            cropimg(gray, ((1460, top + 25), (1785, top + 80)))
        )
        if name != resident:
            raise RecognizeError(f"{room} 第{index + 1}床住客已变化，重新核对房间")
        try:
            icon = loadres("dorm_remove_resident", gray=True)
        except (OSError, cv2.error):
            return None
        if (
            not isinstance(icon, np.ndarray)
            or icon.dtype != np.uint8
            or icon.shape != (47, 47)
            or not np.ptp(icon)
        ):
            return None
        button = cropimg(gray, ((1804, top + 64), (1862, top + 132)))
        _, score, _, (left, upper) = cv2.minMaxLoc(
            cv2.matchTemplate(button, icon, cv2.TM_CCOEFF_NORMED)
        )
        if score < 0.95:
            return None
        return 1804 + left + icon.shape[1] // 2, top + 64 + upper + icon.shape[0] // 2

    def _tap_dorm_remove_button(
        self,
        room,
        index,
        resident,
        *,
        expected_third=None,
        read_frame: _ArrangementFrame | None = None,
    ):
        """移人前核对本人和床边按钮。第二次点击另取一帧核对第 3 人和第 5 床空位。"""
        position = None
        if read_frame is not None:
            image, read_frame.image = read_frame.image, None
            if (
                index in (3, 4)
                and expected_third is None
                and room == read_frame.room
                and resident == read_frame.names[index]
                and read_frame.is_current(self, image)
                and self.recog.check_current_focus() is False
                and read_frame.is_current(self, image)
            ):
                try:
                    self._require_room_list()
                    if self._room_list_at_end(True) and self.detect_room() == room:
                        position = self._dorm_remove_position(
                            room, index, resident, True, None
                        )
                except RecognizeError:
                    pass
                if not read_frame.is_current(self, image):
                    position = None
        if position is None:
            self.recog.update()
            bottom = self.scroll_room_operators(
                bottom=True if index == 4 or expected_third else None, room=room
            )
            position = self._dorm_remove_position(
                room, index, resident, bottom, expected_third
            )
            if position is None:
                return False
            if (
                read_frame is not None
                and room == read_frame.room
                and not read_frame.matches_plan(self.task)
            ):
                raise RecognizeError(f"{room} 最终名单已变，重新按当前任务核对床位")
        self._retain_dorm_recovery_plan(room)
        record_dorm_recovery()
        logger.info(
            f"{facility_label(room, self.op_data)}：暂时移出第{index + 1}床的{resident}，由本任务补回"
        )
        self.tap(position)
        return True

    def ensure_dorm_recovery_order(
        self,
        room,
        agents,
        fast_mode=True,
        *,
        allow_direct=True,
        correction_observation=None,
        continued=None,
        get_time=True,
    ) -> bool | list[dict] | DirectDormArrival:
        """确定是否直接入住，或用临时阵容锁定单回目标。

        中间名单只用于这次点击，不能覆盖持久化任务中的完整恢复名单。
        完整读回的临时阵容可供随后补位复用。没有可复用的读数时，
        返回本房是否仍需恢复最终阵容。
        """
        from arknights_mower.utils.calculated_mood import known_operator_stages
        from arknights_mower.utils.dorm_candidates import full_dorm_candidate
        from arknights_mower.utils.dorm_recovery import (
            already_attempted_recovery,
            direct_recovery_arrival,
            fourth_bed_removals,
            observed_recovery_recipient,
            record_recovery_target,
            recovery_attempt_signature,
            recovery_managers,
            recovery_order_plan,
            recovery_target,
        )
        from arknights_mower.utils.dorm_skills import is_single_recovery_manager

        if not room.startswith("dorm") or self.task.type == TaskTypes.FIAMMETTA:
            return False
        pending = getattr(self.task, "dorm_recovery_restore", [])
        if (getattr(self.task, "simple_dorm_fill", False)) and room not in pending:
            return False
        reserved_names = {
            name
            for task in self.tasks
            for task_room, names in task.plan.items()
            if task is not self.task or task_room != room
            for name in names
        }
        plan = dict(self.task.plan)
        plan[room] = agents
        group_transitions = self._execution_group_transitions(plan)
        retained = recovery_order_plan(
            self.op_data,
            room,
            agents,
            reserved_names,
            group_transitions=group_transitions,
            continued=continued,
        )
        if retained is None:
            if room in pending:
                return self.get_agent_from_room(
                    room, departing_plan=agents, read_dorm_evidence=True
                )
            return False
        target = recovery_target(
            self.op_data,
            room,
            agents,
            group_transitions=group_transitions,
            continued=continued,
        )
        if target is None:
            return room in pending
        vip_index = agents.index(target.name)
        if (
            room not in pending
            and getattr(self.task, "exhaust_support", False)
            and (room, vip_index, target.name)
            in getattr(self.task, "temporary_recovery_targets", ())
        ):
            return False
        # 卡片观测随入住换位失效；本次确认保留选人时的证据供阵容读回使用。
        padding_estimates = self.op_data.dorm_mood_estimates.copy()
        # 一轮下班先替班接岗、再分床；不要为即将被下一条分床任务换走的
        # 原占位者额外清房。以队列中明确的目标覆盖为准，不猜测未来排班。
        for task in self.tasks:
            upcoming = task.plan.get(room, [])
            if (
                task is not self.task
                and self.task.time <= task.time <= self.task.time + timedelta(seconds=1)
                and len(upcoming) > vip_index
                and upcoming[vip_index] not in ("Current", "Free", "", target.name)
            ):
                return room in pending
        expected = retained + [""] * (len(agents) - len(retained))
        observed = correction_observation
        read_frame = None
        if (
            observed is None
            or [row["agent"] for row in observed]
            not in (agents, self.op_data.get_current_room(room, True))
            or not dorm_departures_sampled(observed, expected)
        ):
            read_indexes = {}
            if self.op_data.get_current_room(room, True) == agents:
                # 冷启动也要读绑组固定床的缺失期限。仅核对归属时保留仍有效的床位时间。
                if get_time:
                    self.op_data.invalidate_dorm_time(room)
                read_indexes["read_time_index"] = self.op_data.get_refresh_index(
                    room, agents, group_transitions=group_transitions
                )
            read_task, read_started_at = self.task, datetime.now()
            observed = self.get_agent_from_room(
                room,
                departing_plan=agents if room in pending else expected,
                read_dorm_evidence=True,
                **read_indexes,
            )
            # 从这里到首次点床只计算归属和预约。外部传入的名单没有这段操作顺序。
            if not active_overview(self, room):
                read_frame = self._dorm_removal_frame(
                    room, observed, read_started_at, read_task
                )
        self._remember_facility_idle_origin(room, observed)
        if (
            room not in pending
            and len(observed) == len(agents)
            and any(not row.get("observed", True) for row in observed)
            and all(name and name not in ("Free", "Current") for name in agents)
            and any(
                row.get("observed", True) and row["agent"] != name
                for row, name in zip(observed, agents)
            )
        ):
            # 已读到另一床确实需要换班。未读全的原名单只供普通排班使用。
            return False
        current = self._observed_room_names(room, observed, len(agents))
        # 读房期间可能已回满。复用本轮实读和演算，不再为临时排序进入选人页。
        if self.op_data.mood_calculation_enabled and full_dorm_candidate(
            self.op_data, target.name
        ):
            return observed
        if target.name in current:
            slot = observed[current.index(target.name)]
            if slot.get("measured_mood") == 24 and slot.get("recovery_seconds") is None:
                return observed
        if (
            allow_direct
            and room not in pending
            and current != agents
            and active_overview(self, room)
            and self._is_ordinary_facility_arrangement(self.task)
            and all(name and name not in ("Free", "Current") for name in agents)
        ):
            # 总览换班后会实读整房倒计时。原阵容的单回归属不能证明新阵容需要调床。
            return DirectDormArrival(observed)
        stages = known_operator_stages(self.op_data)
        managers = recovery_managers(
            self.op_data, room, agents, update_cache=False, stages=stages
        )
        recipient = observed_recovery_recipient(observed, stages)
        if current == agents:
            # 名单相同而缓存丢失不构成清房依据。只有读数明确指向别人时才调整。
            if recipient == target.name:
                record_recovery_target(
                    self.op_data, room, target, vip_index, managers, current, stages
                )
                return observed
            if recipient is None:
                return observed
            attempt = recovery_attempt_signature(
                self.op_data, current, recipient, stages, observed
            )
            if already_attempted_recovery(target, attempt):
                return observed
            if room in pending:
                target.dorm_recovery_attempt = attempt
                # 原任务已进入恢复阶段，游戏里也已是最终名单。断线后只登记这次结果。
                return observed
        elif (
            current != expected
            and allow_direct
            and room not in pending
            and direct_recovery_arrival(
                agents, target.name, observed, stages, recipient, continued=continued
            )
        ):
            # 尚未发生临时换人，不登记清房；重启后从原任务和游戏名单重新判断。
            return DirectDormArrival(observed)
        if room in pending and current != expected:
            # 中途退出时点击可能已生效。原任务按刚读到的实际名单补齐最终床位。
            return observed
        if current != expected:
            try:
                beds = ()
                overview = active_overview(self, room)
                if not overview and retained == agents[:3]:
                    beds = fourth_bed_removals(
                        agents, target.name, observed, recipient, stages
                    )
                # 床边只移一人时，其余人可以保留预约。切回选人页前另查临时名单。
                protected_beds = set()
                if recipient:
                    booked, slots, _, _ = self._dorm_recovery_reservations(
                        [task for task in self.tasks if task is not self.task],
                        current_task=self.task,
                    )
                    protected_beds = {
                        i
                        for i, name in enumerate(current)
                        if name
                        and name in agents
                        and (
                            name in reserved_names
                            or name in booked
                            or (room, i) in slots
                            or self.op_data.is_free_room_excluded(name)
                        )
                    }
                cannot_clear = any(current[i] not in retained for i in protected_beds)
                if protected_beds.intersection(beds) or (not beds and cannot_clear):
                    return observed
                vacancy = current.copy()
                if beds:
                    for index in beds:
                        if not self._tap_dorm_remove_button(
                            room,
                            index,
                            current[index],
                            expected_third=target.name
                            if index == 3 and beds == (4, 3)
                            else None,
                            read_frame=read_frame
                            if (index == 4 and beds == (4, 3))
                            or (beds == (3,) and current == agents)
                            else None,
                        ):
                            break
                        vacancy[index] = ""
                elif (
                    not overview
                    and current == agents
                    and self._remove_trailing_dorm_recipient(
                        room, observed, retained, target.name, recipient
                    )
                ):
                    vacancy[len(retained)] = ""
                if vacancy != current:
                    return self.get_agent_from_room(
                        room,
                        expected_agents=vacancy,
                        departing_plan=agents,
                        read_dorm_evidence=True,
                    )
                if cannot_clear:
                    return observed
                if current == agents:
                    target.dorm_recovery_attempt = attempt
                if overview:
                    self._open_room_selection(room)
                for attempt in range(5):
                    if self.find("confirm_blue") is not None:
                        break
                    if overview or attempt == 4:
                        raise Exception(SELECTION_ENTRY_FAILURE)
                    # 首次点按可能被线索弹窗或过渡帧吞掉；ctap 的 10 秒去重
                    # 会使后续循环完全没有重试操作。
                    self.tap((self.recog.w * 0.82, self.recog.h * 0.2))
                self._prepare_named_station_filter()
                review = self.refresh_dorm_selection_candidates(agents, room)
                if review is not None:
                    self.prepare_dorm_selection(agents, room, review=review)
                    retained = recovery_order_plan(
                        self.op_data,
                        room,
                        agents,
                        reserved_names,
                        group_transitions=group_transitions,
                        continued=continued,
                    )
                    if retained is None:
                        # 新候选尚无实读时先完成普通入住，再由正常读房确认。
                        self.back()
                        return True
                    target = recovery_target(
                        self.op_data,
                        room,
                        agents,
                        group_transitions=group_transitions,
                        continued=continued,
                    )
                    if target is None:
                        self.back()
                        return True
                    vip_index = agents.index(target.name)
                label = facility_label(room, self.op_data)
                summary = (
                    f"{label}：准备将[[operator:{target.name}]]调整到第{vip_index + 1}位，"
                    "先安排临时阵容"
                )
                logger.debug("%s临时阵容：%s", label, retained)
                snapshot = {
                    "title": "临时驻员安排",
                    "header": summary,
                    "rooms": [{"id": room, "label": label, "agents": list(retained)}],
                    "backups": [],
                    "targets": [],
                    "actions": [],
                }
                logger.info(
                    format_task_log_message(snapshot, summary),
                    extra={
                        "log_room": room,
                        "log_agents": [target.name],
                        "log_task": snapshot,
                    },
                )
                record_dorm_recovery()
                self.choose_agent(
                    retained,
                    room,
                    fast_mode,
                    preserve_dorm_occupants=True,
                    recovery_padding=True,
                )
                expected = retained + [""] * (len(agents) - len(retained))
                padding_estimates = self.op_data.dorm_mood_estimates.copy()
                self._retain_dorm_recovery_plan(room)
                if overview:
                    overview.pending_plan = None
                clicked_at = self.tap_confirm(room, {})
                confirmation = {}
                if self.op_data.mood_calculation_enabled and isinstance(
                    clicked_at, datetime
                ):
                    confirmation["confirmation"] = (clicked_at, expected)
                # 临时名单确认也属于计划内离宿，不覆盖原任务的最终阵容。
                observed = self.get_agent_from_room(
                    room,
                    expected_agents=expected,
                    read_dorm_evidence=True,
                    **confirmation,
                )
                current = self._observed_room_names(room, observed, len(expected))
                if current != expected:
                    raise Exception("宿舍单回排序确认失败，保留原任务重试")
            except MowerExit:
                raise
            except DormRecoveryPaddingUnavailable:
                target.clear_dorm_recovery_target()
                self.back()
                logger.info(f"{room} 满心情空闲垫位不足，继续恢复正常阵容")
                return True
            except Exception as e:
                if (
                    isinstance(e, AgentSelectionNotReady)
                    or "检测到干员选择错误" in str(e)
                    or "宿舍单回排序确认失败" in str(e)
                    or (isinstance(e, RecognizeError) and str(e).startswith("干员确认"))
                ):
                    self.record_selection_failure()
                raise
        self._retain_dorm_recovery_plan(room)
        if current != agents:
            # 目标床位不再移动，不能因此沿用临时阵容下的恢复倒计时。
            # 补回宿管和其余入住者后，由紧接着的正常读房重新采样。
            _, bed = self.op_data.get_dorm_by_name(
                target.name, group_transitions=group_transitions
            )
            if bed is not None and bed.name == target.name:
                bed.time = None
        # 绿笑脸即可确认满心情；较新的低心情实读仍使本次确认失效。
        padding = {
            name
            for name in retained[:vip_index]
            if name != "菲亚梅塔" and not is_single_recovery_manager(name)
        }
        if any(
            not full_dorm_candidate(self.op_data, name, estimates=padding_estimates)
            for name in padding
        ):
            target.clear_dorm_recovery()
            logger.info(f"{room} 单回垫位者未确认满心情，恢复阵容后重新确认")
            return observed
        target_mood = (
            self.op_data.calculated_mood(target.name)
            if getattr(self.op_data, "mood_calculation_enabled", False)
            else target.mood
        )
        # 临时名单上的证据只对当前阵容有效；补齐住客后重新比较读数。
        managers = recovery_managers(
            self.op_data, room, agents, update_cache=False, stages=stages
        )
        if (
            target_mood is not None
            and target_mood < 24
            and len(managers) == 1
            and observed_recovery_recipient(observed, stages) == target.name
        ):
            record_recovery_target(
                self.op_data, room, target, vip_index, managers, current, stages
            )
        else:
            target.clear_dorm_recovery_target()
        logger.info(
            f"{facility_label(room, self.op_data)}：已确认[[operator:{target.name}]]位于第{vip_index + 1}位，"
            "继续按最终名单补齐其余位置",
            extra={"log_room": room, "log_agents": [target.name]},
        )
        return observed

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
                BaseSchedulerSolver._training_slot_matches(index, target, name)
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
            deadline = monotonic() + profile.transition_timeout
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
                remaining = deadline - monotonic()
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
                    deadline = monotonic() + profile.transition_timeout
                    poll_interval = profile.poll_interval
                remaining = deadline - monotonic()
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
                                datetime.now()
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
                                    if (remaining := deadline - monotonic()) > 0:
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
                                        monotonic() + entry_profile.transition_timeout,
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
                        and task.time <= datetime.now() + timedelta(minutes=1)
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
                deadline = monotonic() + self.performance_profile.transition_timeout
                should_exit = self._wait_for_room_entry_before_exit(
                    room, deadline=deadline
                )
            if should_exit:
                interval = 0.5
                if early_feedback:
                    profile = self.performance_profile
                    if deadline is None:
                        deadline = monotonic() + profile.transition_timeout + interval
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
            remaining = deadline - monotonic()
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
        started = monotonic()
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
                and monotonic() - started >= profile.screenshot_interval / 1000
                and self.detect_room() == retry_room
                and monotonic() < deadline
            ):
                # 进驻信息页仍显示原房间，只在本次退出中补发一次返回键。
                retry_room = None
                self.back(0)
                continue
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise RecognizeError("换人后未确认返回基建全局视角")
            poll_interval = (
                profile.poll_interval
                if early_feedback
                else profile.screenshot_interval / 1000
            )
            self.sleep(min(poll_interval, remaining))

    def _can_refresh_idle_dorm_search(self):
        return (
            not getattr(self, "defer_backup_plan_until_mood_read", False)
        ) and getattr(self.task, "type", None) != TaskTypes.FIAMMETTA

    def _track_idle_dorm_shift(self, plan):
        """任务首次执行时记录成组下班者，延期重试沿用同一份名单。"""
        if (
            not self._can_refresh_idle_dorm_search()
            or self.task.type
            not in (
                TaskTypes.SHIFT_OFF,
                TaskTypes.EXHAUST_OFF,
                TaskTypes.SELF_CORRECTION,
                TaskTypes.RE_ORDER,
            )
            or hasattr(self.task, "idle_dorm_shift_groups")
        ):
            return
        groups = {}
        for room, names in plan.items():
            if not room.startswith("dorm"):
                continue
            for name in names:
                op = self.op_data.operators.get(name)
                if (
                    op is not None
                    and op.group
                    and op.is_high()
                    and not op.room.startswith("dorm")
                    and not op.workaholic
                    and not op.is_resting()
                ):
                    groups.setdefault(op.group, set()).add(name)
        self.task.idle_dorm_shift_groups = {
            group: names for group, names in groups.items() if len(names) >= 2
        }

    def _finish_idle_dorm_shift(self):
        if not self._can_refresh_idle_dorm_search():
            return
        groups = getattr(self.task, "idle_dorm_shift_groups", {})
        completed = [
            group
            for group, names in groups.items()
            if all(
                (op := self.op_data.operators.get(name)) is not None and op.is_resting()
                for name in names
            )
        ]
        if completed:
            self.op_data.refresh_idle_dorm_search(
                reason=f"成组下班已完成：{', '.join(completed)}",
                names={name for group in completed for name in groups[group]},
            )
            for group in completed:
                del groups[group]

    def _retain_run_order_restoration(self, *, failure=None):
        """保留实测原班，后续调度仅恢复驻员，不重复插拔。"""
        self.task.prepare_run_order_restoration()
        pending = getattr(self.task, "run_order_confirmation_pending", None)
        if pending and not pending["submitted"]:
            self.task.__dict__.pop("run_order_confirmation_pending", None)
            pending = None
        if pending and pending["exhausted"]:
            failure = str(RunOrderConfirmationUnresolved(pending["room"]))
        if failure is not None:
            self._retain_failed_task(
                self.task, failure, self.task.plan, dependency=bool(pending)
            )
        if not any(task is self.task for task in self.tasks):
            self.tasks.append(self.task)
        return False

    def _should_prepare_run_order_dorm(self, room):
        task = self.task
        conf = config.conf
        if task.adjusted:
            return True
        if conf.run_order_buffer_time <= 0:
            return False
        confirm_at = self._run_order_confirm_at()
        preparation = timedelta(
            minutes=estimate_dorm_minutes(room) + estimate_work_minutes(task.meta_data)
        )
        return datetime.now() + preparation < confirm_at

    def _prepare_run_order_dorm_departures(self, plan):
        """跑单先替换宿舍中的换入者，避免连续跑单长期留下空床。"""
        task = self.task
        if (
            task.type != TaskTypes.RUN_ORDER
            or not task.meta_data
            or getattr(task, "run_order_restore_pending", False)
        ):
            return True
        targets = set(plan.get(task.meta_data, ())) & set(TRADE_ORDER_AGENTS)
        source_slots = {}
        for name in targets:
            op = self.op_data.operators.get(name)
            if op is not None and op.current_room.startswith("dorm"):
                positions = source_slots.setdefault(op.current_room, set())
                if op.current_index >= 0:
                    positions.add(op.current_index)
        pending = getattr(task, "run_order_dorm_slots", {})
        saved_plan = getattr(task, "run_order_dorm_plan", {})
        rooms = source_slots.keys() | pending.keys() | saved_plan.keys()
        if rooms:
            task.__dict__.pop("run_order_staffing_wait", None)
        for room in sorted(rooms):
            if (
                room not in pending
                and room not in saved_plan
                and not self._should_prepare_run_order_dorm(room)
            ):
                logger.info(
                    "本次跑单跳过%s补位，直接前往%s",
                    self.translate_room(room),
                    self.translate_room(task.meta_data),
                    extra={"log_room": room},
                )
                continue
            slots = pending.setdefault(room, set())
            slots.update(source_slots.get(room, ()))
            task.run_order_dorm_slots = pending
            try:
                self.enter_room(room)
                self.turn_on_room_detail(room)
                observed = self.get_agent_from_room(room, strict_observation=True)
                actual = [item["agent"] for item in observed]
                if len(actual) != len(self.op_data.plan[room]) or any(
                    not item.get("observed", True) for item in observed
                ):
                    raise RecognizeError("跑单前宿舍实际驻员未读完整")
                slots.update(
                    index for index, name in enumerate(actual) if name in targets
                )
                departing = [
                    index
                    for index in slots
                    if 0 <= index < len(actual) and actual[index] in targets | {""}
                ]
                if not departing and room not in saved_plan:
                    pending.pop(room)
                    self.back()
                    self._wait_for_room_exit()
                    continue
                if room not in saved_plan:
                    row = actual.copy()
                    for index in departing:
                        row[index] = "Free"
                    saved_plan[room] = row
                row = saved_plan[room]
                task.run_order_dorm_plan = saved_plan
                task.execution_retained = True
                dorm_plan = {room: row}
                logger.info("跑单前先补位 %s 的宿舍床位", room)
                result = self.agent_arrange_room({}, room, dorm_plan, skip_enter=True)
                if result is False or result is None:
                    return False
                self.enter_room(room)
                observed = self.get_agent_from_room(
                    room, strict_observation=True, expected_agents=row
                )
                current = [item["agent"] for item in observed]
                if len(current) != len(row) or any(
                    not item.get("observed", True) for item in observed
                ):
                    raise RecognizeError("跑单前宿舍最终驻员未核实")
                if any(
                    name != "Current"
                    and (
                        not current[index] if name == "Free" else current[index] != name
                    )
                    for index, name in enumerate(row)
                ):
                    raise AgentSelectionNotReady("跑单前宿舍完整恢复阵容未确认")
                if any(
                    index >= len(current) or current[index] in targets | {""}
                    for index in departing
                ):
                    raise AgentSelectionNotReady("跑单前未确认宿舍床位已由其他干员补齐")
                self.back(0.5)
                self._wait_for_room_exit()
                pending.pop(room)
                saved_plan.pop(room)
            except (
                MowerExit,
                DeviceRecoveryError,
                SharedADBError,
                RoomArrangementDeferred,
            ):
                raise
            except Exception as exc:
                raise RoomArrangementDeferred(room, exc) from exc
        task.__dict__.pop("run_order_dorm_slots", None)
        task.__dict__.pop("run_order_dorm_plan", None)
        return True

    def _log_facility_idle_results(self, observations):
        if any(
            (actual := self.op_data.get_current_operator(room, index)) is None
            or actual.name != name
            for (room, index), name in getattr(
                self.task, "group_shift_expected", {}
            ).items()
        ):
            return
        destinations = set()
        for _, evidence in observations.values():
            final = evidence.get("after", evidence["targets"])
            if final is None or any(name in ("Current", "Free", "_") for name in final):
                return
            if "after" not in evidence and "" in final:
                return
            destinations.update(final)
        for room, (attempt, evidence) in observations.items():
            before, after = evidence.get("before", ()), evidence.get("after")
            if after is None or len(before) != len(after):
                continue
            agents = [
                name
                for name, replacement in zip(before, after)
                if name
                and replacement
                and name not in destinations
                and before.count(name) == 1
                and (operator := self.op_data.operators.get(name)) is not None
                and (operator.current_room, operator.current_index) == ("", -1)
            ]
            if not agents:
                continue
            names = "、".join(f"[[operator:{name}]]" for name in agents)
            logger.info(
                f"已确认 {names} 转为空闲",
                extra={
                    "log_room": room,
                    "log_agents": agents,
                    "log_event": {
                        "type": "facility-idle",
                        "id": attempt,
                        "room": room,
                        "agents": agents,
                    },
                    "log_parent": {
                        "type": "facility-arrangement",
                        "id": attempt,
                        "room": room,
                    },
                },
            )

    @with_run_order_network
    @staffing_batch
    def agent_arrange(self, plan: tp.BasePlan, get_time=False):
        self._profession_search_pages = {}
        if self._unstarted_fia_charge(self.task, plan):
            self._refresh_fia_candidate_moods([self.task.meta_data])
            # 等待执行期间，其他干员的推算心情也可能跨过副表阈值。
            if self._initial_fia_uses_backup(self.task):
                targets, room = self._initial_fia_plan()
                if (
                    room not in plan
                    or not targets
                    or self.op_data.select_fiammetta_target(targets)
                    != self.task.meta_data
                ):
                    logger.info("换人前复核发现充能目标或宿舍已变，跳过本次充能")
                    return True
            if self._fia_targets_all_full([self.task.meta_data]):
                logger.info("菲亚充能目标已满心情，跳过尚未开始的充能")
                return True
        restoring_order = getattr(self.task, "run_order_restore_pending", False)
        if restoring_order:
            self.task.prepare_run_order_restoration()
            plan = self.task.plan
        if id(self.task) in blocked_run_order_ids(self.tasks, self.op_data):
            return False
        if (
            self.task.type == TaskTypes.RUN_ORDER
            and getattr(self.task, "run_order_collect_only", False)
            and not restoring_order
        ):
            room = self.task.meta_data
            self.enter_room(room)
            self._read_room_mood(room, force_mood=True, strict_observation=True)
            if (
                not self.op_data.run_order_paused
                and self.op_data.is_order_collection_room(room)
            ):
                self._wait_drone_interface(
                    interval=1,
                    accelerate_template="bill_accelerate",
                    page_template="order_label",
                )
                self.accept_order()
            self.scene_graph_navigation(Scene.INFRA_MAIN)
            plan.clear()
            return True
        if self._emergency_frozen():
            if (
                self.task.type == TaskTypes.RUN_ORDER
                and hasattr(self.task, "emergency_original_roster")
                and not self._emergency_compensation_available(plan)
            ):
                self._retain_failed_task(
                    self.task,
                    "跑单原班恢复等待其他工作站释放原驻员",
                    plan,
                    dependency=True,
                )
                return False
            if self.task.type in (TaskTypes.RUN_ORDER, TaskTypes.FIAMMETTA):
                if not restoring_order and not hasattr(
                    self.task, "emergency_original_roster"
                ):
                    self.task.emergency_original_roster = {
                        room: self.op_data.get_current_room(room, True) for room in plan
                    }
            elif (
                not getattr(self.task, "emergency_staffing", False)
                and any(not room.startswith("dorm") for room in plan)
                and not (
                    self.task.type == TaskTypes.SELF_CORRECTION
                    and getattr(self.task, "exhaust_support", False)
                    and self._coordination_commit_started(self.task)
                    and plan == self.task.plan
                )
                and self.task.type
                not in (
                    TaskTypes.WORKSHOP,
                    TaskTypes.SKILL_UPGRADE,
                    TaskTypes.SWAP_SUPPORT,
                )
            ):
                raise RuntimeError("救急期间暂停普通工作站换班")
        held = (
            self._blocked_arrangement_rooms(self.task)
            if plan is self.task.plan
            and getattr(self.task, "arrangement_failures", None)
            else set()
        )
        if getattr(self.task, "product_switched_before_arrangement", False):
            # 产物核对可能停在设施列表，先回地图再核实训练岗位或打开总览。
            self.back_to_infrastructure()
        self._suppress_dispatchable_arrangement(self.task, plan)
        # 救急到训练室时会核实两岗，其他设施想调走其驻员仍须先检查源岗位。
        rescue = getattr(self.task, "emergency_staffing", False)
        keep_training = (
            "train" in plan
            and self._arrangement_overview() is not None
            and (
                rescue
                or config.conf.mastery_enabled
                and training_roster_matches(
                    self, plan["train"], idle_training_roster(self)
                )
            )
        )
        if any(
            name in self.op_data.operators
            and self.op_data.operators[name].current_room == "train"
            for room, row in plan.items()
            if room not in held and not (room == "train" and keep_training)
            for name in row
        ) and (rescue or config.conf.mastery_enabled):
            # 先核实源岗位，不能通过其他房间的换人间接打断训练。
            from arknights_mower.solvers.mastery_reader import (
                RoomState,
                read_room_state,
            )

            session = self._arrangement_overview() if rescue else None
            try:
                room_state, _ = session.rescue_training() if session else (None, None)
                if room_state is None:
                    room_state = read_room_state(self)
            except (MowerExit, DeviceRecoveryError):
                raise
            except Exception as e:
                logger.warning(f"换人前训练室状态读取失败: {e}")
                room_state = None
            self.train_room_state = room_state or RoomState(read_failed=True)
            if rescue:
                # 先记下需复查的目标，再让专精保护过滤本轮换班。
                self._emergency_protect_training(plan, room_state)
                self._emergency_protect_training(
                    self.emergency_state.setdefault("staffing_plan", {}), room_state
                )
            if config.conf.mastery_enabled:
                self._suppress_dispatchable_arrangement(self.task, plan)
            for room in plan.keys() - held:
                if all(name == "Current" for name in plan[room]):
                    del plan[room]
            if not active_overview(self, "train"):
                self.back_to_infrastructure()
        self._prepare_group_shift_execution_targets(self.task)
        logger.info("基建：排班")
        if (
            self.task.type in (TaskTypes.NOT_SPECIFIC, TaskTypes.FILL_DORM)
            and hasattr(self.task, "dorm_fill_plan")
            and not self.task.retains_execution
            and not has_pending_roommate_readback(self.task)
            and not getattr(self.task, "emergency_dorm", False)
            and not any(
                getattr(self.task, attribute, False)
                for attribute in (
                    "arrangement_retry_room",
                    "dorm_recovery_restore",
                    "product_shift_locked",
                    "backup_shift_active",
                    "strict_mood_limit",
                )
            )
            and not self._emergency_frozen()
        ):
            # 复核排队期间的身份、心情和预约变化，沿用原任务及其时间。
            pending = [task for task in self.tasks if task is not self.task]
            projected = self.op_data.project_arrangements([{}])
            _, _, reserved_names, reserved_slots = self._dorm_recovery_reservations(
                pending, op_data=projected, current_task=self.task
            )
            updated = plan_dorm_fill(
                projected,
                pending,
                reserved_names=reserved_names,
                reserved_slots=reserved_slots,
            )
            self.task.plan.clear()
            self.task.plan.update(updated.plan if updated is not None else {})
            if updated is not None:
                self.task.type = updated.type
            for attribute in (
                "dorm_fill_plan",
                "dorm_mood_residents",
                "dorm_selection_fillers",
                "simple_dorm_fill",
            ):
                if hasattr(updated, attribute):
                    setattr(self.task, attribute, getattr(updated, attribute))
                elif hasattr(self.task, attribute):
                    delattr(self.task, attribute)
            if updated is not None:
                self._protect_priority_tasks()
                if (
                    self.task.time > datetime.now()
                    or not self.tasks
                    or self.tasks[0] is not self.task
                ):
                    return False
            for dorm_room, names in self.task.plan.items():
                if dorm_room.startswith("dorm"):
                    for name in names:
                        if name in self.op_data.operators:
                            self.op_data.operators[name].dorm_mood_fallback = (
                                dorm_room
                                if projected.operators[name].dorm_mood_fallback
                                else ""
                            )
            plan = self.task.plan
        self._track_idle_dorm_shift(plan)
        if self.task.type == TaskTypes.FILL_DORM and not getattr(
            self.task, "emergency_dorm", False
        ):
            simplify_dorm_fill(self.task, self.tasks, op_data=self.op_data)
            if getattr(self.task, "simple_dorm_fill", False):
                if (
                    self.task.plan
                    and not getattr(self, "_product_batch_active", False)
                    and defer_dorm_before_priority_task(
                        self.task,
                        self.tasks,
                        next(iter(self.task.plan)),
                        datetime.now(),
                        self.op_data,
                        staffing_recognizer(self),
                    )
                ):
                    return False
                # 任务等待期间床位可能已变化；简化补位只碰现在仍为空的床。
                vacancies = vacant_dorm_slots(self.op_data)
                remaining = {}
                for room, names in self.task.plan.items():
                    for index, name in enumerate(names):
                        if name == "Current" or (room, index) not in vacancies:
                            continue
                        op = self.op_data.operators.get(name)
                        if op is not None and op.current_room:
                            name = "Free"
                        remaining.setdefault(room, ["Current"] * len(names))[index] = (
                            name
                        )
                self.task.plan.clear()
                self.task.plan.update(remaining)
            plan = self.task.plan
        if self.task.type != TaskTypes.FIAMMETTA and not self._emergency_frozen():
            for dorm_room in list(plan):
                if dorm_room.startswith("dorm"):
                    self._resolve_dorm_arrangement(plan, dorm_room)
            self._allocate_release_batch(plan)
        if not self._prepare_run_order_dorm_departures(plan):
            return False
        overview = self._arrangement_overview()
        room_order = partial(
            _arrangement_room_order,
            plan,
            self.op_data,
            prefer_visible=(
                plan is self.task.plan
                and self.task.type
                in (
                    TaskTypes.SHIFT_ON,
                    TaskTypes.SHIFT_OFF,
                    TaskTypes.SELF_CORRECTION,
                    TaskTypes.NOT_SPECIFIC,
                )
                and not self.task.retains_execution
                and not getattr(self.task, "strict_mood_limit", False)
                and not getattr(self.task, "arrangement_retry_room", None)
                and not getattr(self.task, "dorm_recovery_restore", [])
                and not getattr(self.task, "product_shift_locked", False)
                and not getattr(self.task, "exhaust_support", False)
                and not getattr(self, "_product_batch_active", False)
                and not getattr(self.task, "emergency_staffing", False)
                and not self._emergency_active()
            ),
            shift_off=self.task.type == TaskTypes.SHIFT_OFF
            and getattr(self.task, "ordinary_coordination", False)
            and not getattr(self.task, "mood_physical_started", False),
            allow_open_end=(
                not getattr(self.op_data, "run_order_rooms", True)
                and getattr(self, "_workshop_room_handoff", False) is not True
            ),
        )
        # 救急跑单失败沿用换入意图；普通跑单由实测原班补偿接续。
        original_plan = (
            copy.deepcopy(plan)
            if self.task.type == TaskTypes.RUN_ORDER and self._emergency_frozen()
            else None
        )
        new_plan = {}
        facility_observations = {}
        room_args = (
            {"facility_observations": facility_observations}
            if plan is self.task.plan
            and self._is_ordinary_facility_arrangement(self.task)
            and not self._emergency_frozen()
            else {}
        )
        from arknights_mower.solvers.mastery_support_runtime import (
            central_training_occupants,
            refresh_after_central_change,
        )

        central_before = central_training_occupants(self)
        blocked = (
            self._blocked_arrangement_rooms(self.task)
            if plan is self.task.plan
            and getattr(self.task, "arrangement_failures", None)
            else set()
        )

        def switch_to_direct_entry():
            room_args["overview_route"] = "direct"
            direct_rooms = [r for r in room_order() if r not in blocked]
            self.op_data.overview_rooms.difference_update(direct_rooms)
            return direct_rooms

        rooms = [r for r in room_order(overview=overview) if r not in blocked]
        if overview is not None and len(rooms) > 1:
            # 重试房必须进房核对，首次判断跑单让行前就能确定走地图。
            if _requires_direct_retry(self.task, rooms[0]):
                rooms = switch_to_direct_entry()
            else:
                room_args["overview_route"] = "first"
        pending_rooms = deque(rooms)
        dorm_page = None
        share_page = (
            "facility_observations" in room_args
            and sum(room.startswith("dorm") for room in rooms) > 1
        )
        while pending_rooms:
            room = pending_rooms.popleft()
            if room in blocked:
                continue
            if not new_plan and self._defer_arrangement_for_priority_task(room, plan):
                self._finish_idle_dorm_shift()
                refresh_after_central_change(self, central_before)
                return False
            if (
                not new_plan
                and not getattr(self, "_product_batch_active", False)
                and defer_dorm_before_priority_task(
                    self.task,
                    self.tasks,
                    room,
                    datetime.now(),
                    self.op_data,
                    staffing_recognizer(self),
                )
            ):
                return False
            release_row = (
                plan[room].copy()
                if getattr(self.task, "emergency_recovery_release", False)
                else None
            )
            try:
                if share_page and room.startswith("dorm"):
                    self._dorm_fill_page = dorm_page
                dorm_page = None
                new_plan = self.agent_arrange_room(
                    new_plan, room, plan, get_time=get_time, **room_args
                )
                dorm_page = getattr(self, "_dorm_fill_page", None)
            except OverviewEntryUnavailable:
                rooms = switch_to_direct_entry()
                pending_rooms = deque(rooms)
                continue
            except RescueReleasePaddingUnavailable as error:
                plan[room] = release_row
                self._retain_failed_task(
                    self.task,
                    str(error),
                    [room],
                    dependency=True,
                    arrangement_room=room,
                )
                blocked = self._blocked_arrangement_rooms(self.task)
                self.back_to_infrastructure()
                continue
            except BaseException as e:
                if getattr(self.task, "run_order_restore_pending", False):
                    self._retain_run_order_restoration(
                        failure=(
                            str(e)
                            if restoring_order
                            and isinstance(e, Exception)
                            and not isinstance(
                                e, (MowerExit, DeviceRecoveryError, SharedADBError)
                            )
                            else None
                        )
                    )
                raise
            finally:
                self.__dict__.pop("_dorm_fill_page", None)
                if room_args.get("overview_route") == "first":
                    room_args.pop("overview_route")
            if new_plan is False or new_plan is None:
                self._finish_idle_dorm_shift()
                refresh_after_central_change(self, central_before)
                if getattr(self.task, "run_order_restore_pending", False):
                    return self._retain_run_order_restoration(
                        failure="跑单原班恢复未完成" if restoring_order else None
                    )
                return False
        if new_plan and self.task.type == TaskTypes.FIAMMETTA and self.task.meta_data:
            # 充能已腾空工作位，原班恢复沿用本次准入和总览会话。
            self.task.plan = new_plan
            self.task.meta_data = ""
            self.task.execution_retained = True
            if hasattr(self.task, "emergency_original_roster"):
                self.task.emergency_original_roster = copy.deepcopy(new_plan)
            self.skip()
            if save_current_state() is False:
                logger.warning("充能后未能保存原班名单，继续恢复原班")
            return self.agent_arrange(new_plan, get_time=get_time)
        if plan is self.task.plan and getattr(self.task, "arrangement_failures", None):
            self._resume_arrangement_rooms(self.task)
            if plan:
                self._finish_idle_dorm_shift()
                refresh_after_central_change(self, central_before)
                return False
        if (
            rooms
            and not new_plan
            and self.task.type not in (TaskTypes.RUN_ORDER, TaskTypes.FIAMMETTA)
            and getattr(self, "_workshop_room_handoff", False) is not True
        ):
            self._read_arrangement_order_times(room)
        self._finish_idle_dorm_shift()
        if restoring_order:
            del self.task.run_order_original_roster
            del self.task.run_order_restore_pending
            finish_run_order_network(self.task, getattr(self, "recog", None))
            if getattr(self.task, "maintenance_replacement_run", False):
                self.maintenance_entry_pending = True
        if (
            rooms
            and room != "train"
            and self.task.type == TaskTypes.RUN_ORDER
            and (
                len(new_plan) == 1
                or not restoring_order
                and len(rooms) == 1
                and self.task.meta_data == room
            )
        ):
            missed_order = False
            try:
                if config.conf.run_order_buffer_time <= 0 or self.task.adjusted:
                    if self.task.adjusted:
                        logger.info("检测到跑单已调整，强制使用无人机跑单")
                    logger.info("开始插拔")
                    try:
                        self.drone(room, not_customize=True)
                    except Exception:
                        if original_plan is not None:
                            self.task.plan = original_plan
                        raise
                else:
                    # 葛朗台跑单模式
                    # agent_arrange_room 已完成换人并读屏校验进驻结果；
                    # 此时才进入订单页读倒计时，避免换人前往返进入房间。
                    wait_time = self.get_order_remaining_time()
                    logger.debug(f"订单剩余时间 {wait_time} 秒")
                    window_end = run_order_entry_seconds(
                        self.task, config.conf
                    ) + run_order_network_allowance(self.task)
                    if 0 < wait_time < window_end:
                        logger.info(f"停止{wait_time}秒等待订单完成")
                        self._wait_for_run_order_completion(room, wait_time)
                    else:
                        self._report_missed_order(room, wait_time)
                        missed_order = True
                    if self.accept_order(verify=True) is False and not missed_order:
                        self._report_missed_order(room, None)
                        missed_order = True
                    if self.drone_room is None or (
                        self.drone_room == room and room in self.op_data.run_order_rooms
                    ):
                        drone_count = self.digit_reader.get_drone(self.recog.gray)
                        logger.info(f"当前无人机数量为：{drone_count}")
                        if drone_count >= self.drone_count_limit:
                            self.drone(
                                room,
                                not_return=True,
                                not_customize=True,
                                skip_enter=True,
                            )
                    self._reach_run_order_trade_page(room, order_list=False)
                if not new_plan:
                    del plan[room]
                    if getattr(self.task, "maintenance_replacement_run", False):
                        self.maintenance_entry_pending = True
                    if missed_order:
                        raise RunOrderMissed(room)
                    return True
                # 防止由于意外导致的死循环
                run_order_room = next(iter(new_plan))
                if getattr(self.task, "run_order_restore_pending", False):
                    new_plan = copy.deepcopy(self.task.run_order_original_roster)
                    if config.conf.run_order_buffer_time <= 0:
                        return self._retain_run_order_restoration()
                elif self._emergency_frozen() and hasattr(
                    self.task, "emergency_original_roster"
                ):
                    new_plan = copy.deepcopy(self.task.emergency_original_roster)
                if config.conf.run_order_buffer_time > 0 and (
                    not self._emergency_frozen()
                    or self._emergency_compensation_available(new_plan)
                ):
                    restoring_order = getattr(
                        self.task, "run_order_restore_pending", False
                    )
                    restored = self.agent_arrange_room(
                        {}, run_order_room, new_plan, skip_enter=True
                    )
                    if getattr(self.task, "run_order_restore_pending", False):
                        if restored is False or restored is None:
                            return self._retain_run_order_restoration(
                                failure="跑单原班恢复未完成"
                            )
                        del self.task.run_order_original_roster
                        del self.task.run_order_restore_pending
                        finish_run_order_network(
                            self.task, getattr(self, "recog", None)
                        )
                        if getattr(self.task, "maintenance_replacement_run", False):
                            self.maintenance_entry_pending = True
                else:
                    restore_task = SchedulerTask(
                        time=self.tasks[0].time,
                        task_plan=new_plan,
                        task_type=TaskTypes.RUN_ORDER,
                    )
                    if self._emergency_frozen():
                        restore_task.emergency_original_roster = copy.deepcopy(
                            self.task.emergency_original_roster
                        )
                    if getattr(self.task, "maintenance_advance_before_backup", False):
                        restore_task.maintenance_advance_before_backup = True
                    if getattr(self.task, "maintenance_replacement_run", False):
                        restore_task.maintenance_replacement_run = True
                    if hasattr(self.task, "maintenance_start"):
                        restore_task.maintenance_start = self.task.maintenance_start
                    self.tasks.append(restore_task)
                    self.skip()
                if missed_order:
                    raise RunOrderMissed(room)
            except BaseException as e:
                if getattr(self.task, "run_order_restore_pending", False):
                    self._retain_run_order_restoration(
                        failure=(
                            str(e)
                            if restoring_order
                            and isinstance(e, Exception)
                            and not isinstance(
                                e, (MowerExit, DeviceRecoveryError, SharedADBError)
                            )
                            else None
                        )
                    )
                raise
        elif self.task.type == TaskTypes.FIAMMETTA:
            self._queue_fia_return()
        refresh_after_central_change(self, central_before)
        if (
            facility_observations
            and not plan
            and not self.task.plan
            and set(facility_observations) == set(rooms)
        ):
            self._log_facility_idle_results(facility_observations)

    def skip(self, task_names="All"):
        if task_names == "All":
            task_names = ["planned", "collect_notification", "todo_task"]
        if "planned" in task_names:
            self.planned = True
        if "todo_task" in task_names:
            self.todo_task = True
        if "collect_notification" in task_names:
            self.collect_notification = True

    def no_pending_task(self, minute=0):
        return self.find_next_task(datetime.now() + timedelta(minutes=minute)) is None

    def reload(self):
        """按生效排班表配置的源石碎片房间补货，不读取当前产物。"""
        error = False
        pending_targets = {}
        for task in self.tasks:
            pending_targets.update(getattr(task, "pending_product_targets", {}))
            if task.type == TaskTypes.SWITCH_PRODUCT:
                room, target = parse_product_task_meta(task.meta_data)
                pending_targets[room] = target
        for room, product in self.op_data.products.items():
            if not room.startswith("room_") or product not in (
                "orirock",
                "orirock_device",
            ):
                continue
            if room in pending_targets and pending_targets[room] != product:
                logger.info(
                    "%s正在等待切换产物，本轮不补充旧配方队列",
                    self.translate_room(room),
                )
                continue
            try:
                self.enter_room(room)
                self._wait_drone_interface(
                    interval=0.25, accelerate_template="manufacture_accelerate"
                )
                logger.info(
                    f"开始搓玉补货:{room}（{MANUFACTURE_PRODUCTS[product].name}）"
                )
                self._fill_manufacture_queue(material_limited=True)
                self.scene_graph_navigation(Scene.INFRA_MAIN)
            except MowerExit:
                raise
            except Exception as e:
                save_exception(e)
                logger.exception(e)
                error = True
                self.recog.update()
                back_count = 0
                while self.scene() != Scene.INFRA_MAIN:
                    self.back()
                    back_count += 1
                    if back_count > 3:
                        raise e
        if not error:
            self.reload_time = datetime.now()

    def _maa_daily_done(self, key):
        today = get_server_time().date()
        if key == "visit_friends":
            return getattr(self, "daily_visit_friend", None) == today
        return maa_check_done(
            key, getattr(self, "maa_daily_completed", {}).get(key), today
        )

    def _remember_maa_daily_task(self, task_id, chain, keys):
        if type(task_id) is not int or task_id <= 0 or not keys:
            return
        if not hasattr(self, "maa_daily_tasks"):
            self.maa_daily_tasks = {}
        self.maa_daily_tasks[task_id] = {
            "chain": chain,
            "day": get_server_time().date(),
            "keys": set(keys),
            "failed": False,
        }

    def _record_maa_daily_callback(self, msg, details):
        tasks = getattr(self, "maa_daily_tasks", {})
        task_id = details.get("taskid")
        task = tasks.get(task_id) if type(task_id) is int else None
        if task is not None and task["chain"] == details.get("taskchain"):
            completed = set()
            if msg == 20000:
                task["failed"] = True
            elif msg == 10002 and task["chain"] == "Award" and not task["failed"]:
                completed = task["keys"].intersection(DAILY_REWARDS)
            elif (
                msg == 20002
                and task["chain"] == "Award"
                and details.get("subtask") == "ProcessTask"
            ):
                inner = details.get("details")
                node = inner.get("task") if isinstance(inner, dict) else None
                if isinstance(node, str):
                    completed = task["keys"].intersection(
                        TICKET_MILESTONES.get(node, ())
                    )
            elif msg == 20002 and task["chain"] == "Mall":
                inner = details.get("details")
                node = inner.get("task") if isinstance(inner, dict) else None
                if node in ("VisitLimited", "VisitNextBlack"):
                    completed = {"visit_friends"} & task["keys"]
                elif node == "StageDrops-Stars-3":
                    completed = {"credit_fight"} & task["keys"]
            if completed:
                if not hasattr(self, "maa_daily_completed"):
                    self.maa_daily_completed = {}
                for key in completed:
                    if key == "visit_friends":
                        self.daily_visit_friend = task["day"]
                    else:
                        self.maa_daily_completed[key] = task["day"]
                task["keys"].difference_update(completed)
                save_current_state()
            if msg in (10000, 10002, 10004):
                tasks.pop(task_id, None)
        if msg == 3:
            tasks.clear()

    @maa_control.execution()
    def run_maa_event_shop(self, deadline, *, manual=False):
        from time import monotonic

        from arknights_mower.solvers.event_shop import EventShopNavigation
        from arknights_mower.utils.config.weekly_plan_loader import (
            get_weekly_plan_manager,
        )
        from arknights_mower.utils.config_backup import backup_lock
        from arknights_mower.utils.device.io_budget import device_io_budget
        from arknights_mower.utils.maa_event_shop import (
            SHOP_SWIPE_LIMIT,
            ShopTaskProgress,
            select_shop,
            shop_identity,
            shop_params,
            switch_after_shop,
        )

        if config.stop_mower.is_set():
            raise MowerExit

        def defer_for_refresh():
            if (refresh := self._maa_refresh_deadline()) is not None:
                self._defer_maa_event_shop_for_refresh(refresh, manual=manual)
                return True
            return False

        if config.stop_maa.is_set():
            return
        with backup_lock:
            settings = config.conf.maa_event_shop.model_copy(deep=True)
            if not settings.enable:
                return
            manager = get_weekly_plan_manager()
            shop = select_shop(manager, manager._current_server_timestamp())
            if shop is None:
                logger.info(
                    "没有符合当前理智周计划的当期 SS 活动，跳过商店兑换",
                    extra={"log_group": "maa-integration"},
                )
                return
            activity_key = shop_identity(shop)
            if maa_event_shop_completed(*activity_key):
                logger.debug(
                    "活动「%s」的商店兑换已完成，跳过本次兑换", shop["activity"]
                )
                return
            if shop_params(settings, shop) is None:
                logger.warning(
                    "活动「%s」缺少黑名单所需的商品名称，跳过兑换，请更新资源包",
                    shop["activity"],
                    extra={"log_group": "maa-integration"},
                )
                return
            source = manager.get_active_plan_key()
            task = {
                "settings": settings.model_dump(),
                "source": source,
                "target": manager.get_activity_fallbacks().get(source, ""),
                "revision": manager.get_active_plan_revision(),
            }
        if defer_for_refresh():
            return False
        if (deadline() - datetime.now()).total_seconds() <= 300:
            return
        self.release_maa()
        navigation_end = monotonic() + min(
            120, (deadline() - datetime.now()).total_seconds() - 300
        )

        def remaining():
            seconds = navigation_end - monotonic()
            if seconds <= 0:
                raise TimeoutError("活动商店导航超时")
            if config.stop_maa.is_set():
                raise InterruptedError("活动商店导航已停止")
            return seconds

        try:
            with device_io_budget(remaining):
                ready = EventShopNavigation(self.device, self.recog).run(shop)
        except (TimeoutError, InterruptedError):
            logger.warning(
                "活动商店导航超时或收到停止指令，跳过兑换",
                extra={"log_group": "maa-integration"},
            )
            return
        if not ready:
            logger.warning(
                "未确认活动商店页面，跳过兑换", extra={"log_group": "maa-integration"}
            )
            return
        if config.stop_mower.is_set():
            raise MowerExit
        if config.stop_maa.is_set():
            return
        if defer_for_refresh():
            return False

        def recheck_shop(previous_shop):
            with backup_lock:
                current_shop = select_shop(manager, manager._current_server_timestamp())
                if (
                    manager.get_active_plan_revision() != task["revision"]
                    or config.conf.maa_event_shop != settings
                    or current_shop is None
                    or shop_identity(current_shop) != activity_key
                ):
                    logger.info(
                        "理智周计划、商店设置或当期活动已更改，跳过本次活动商店兑换",
                        extra={"log_group": "maa-integration"},
                    )
                    return
                params = shop_params(
                    settings, current_shop, previous_shop=previous_shop
                )
                if params is None:
                    logger.warning(
                        "活动「%s」的商品清单已变更且缺少黑名单所需的名称，跳过兑换",
                        shop["activity"],
                        extra={"log_group": "maa-integration"},
                    )
                    return
                return current_shop, params

        after_navigation = recheck_shop(shop)
        if after_navigation is None:
            return
        try:
            self.initialize_maa()
            if config.stop_mower.is_set():
                raise MowerExit
            if config.stop_maa.is_set():
                return
            if defer_for_refresh():
                return False
            # 加载资源和连接设备期间，商店清单、设置或周计划仍可能变化。
            checked = recheck_shop(after_navigation[0])
            if checked is None:
                return
            _, params = checked
            task_id = self.MAA.append_task("Custom", params)
            if not task_id:
                raise ValueError("MAA 未接受活动商店任务，请检查核心与资源版本")
            progress = self.maa_event_shop_task = ShopTaskProgress(task_id)
            if defer_for_refresh():
                return False
            if config.stop_mower.is_set():
                raise MowerExit
            if config.stop_maa.is_set():
                return
            if not self.MAA.start():
                raise ValueError("MAA 活动商店任务启动失败")
            while self.MAA.running():
                if config.stop_mower.is_set():
                    raise MowerExit
                if (
                    config.stop_maa.is_set()
                    or (deadline() - datetime.now()).total_seconds() <= 300
                ):
                    self.maa_stop()
                    return
                csleep(1)
            if config.stop_mower.is_set():
                raise MowerExit
            if not config.stop_maa.is_set():
                # Close the native handle before applying a configuration change.
                self.release_maa()
                if (
                    not progress.completed
                    or progress.underfunded
                    or not (progress.finite_done or progress.scan_exhausted)
                ):
                    return
                with backup_lock:
                    mark_maa_event_shop_complete(*activity_key)
                    reason = (
                        "已遇到无限商品"
                        if progress.finite_done
                        else f"连续滑动 {SHOP_SWIPE_LIMIT} 次后仍未选中下一件商品"
                    )
                    logger.info(
                        "活动「%s」的商店%s，已记录兑换完成",
                        shop["activity"],
                        reason,
                        extra={"log_group": "maa-integration"},
                    )
                    if switch_after_shop(task, config.conf.maa_event_shop, manager):
                        logger.info(
                            "活动商店有限商品已兑换完毕，刷理智方案从 %s 切换为 %s",
                            task["source"],
                            task["target"],
                            extra={"log_group": "maa-integration"},
                        )
        finally:
            if getattr(self, "MAA", None) is not None:
                self.maa_stop()
            self.release_maa()
            self.recog.reset_after_external_control()

    def _maa_copilot_run(self, conf, *, paradox=False):
        attr = "maa_paradox_progress" if paradox else "maa_copilot_progress"
        pending_attr = "_unsaved_" + attr
        if pending := getattr(self, pending_attr, None):
            finish_copilot_item(*pending, paradox=paradox)
            delattr(self, pending_attr)
        fallback = {}
        if not paradox and not getattr(self, "_maa_copilot_progress_loaded", False):
            fallback = getattr(self, attr, {})
        progress = prepare_copilot_progress(conf, fallback, paradox=paradox)
        if not paradox:
            self._maa_copilot_progress_loaded = True
        setattr(self, attr, progress)
        return progress

    def _finish_copilot_item(self, progress, token, outcome, *, paradox):
        attr = "maa_paradox_progress" if paradox else "maa_copilot_progress"
        pending_attr = "_unsaved_" + attr
        result = (progress["key"], token, outcome)
        try:
            saved = finish_copilot_item(*result, paradox=paradox)
        except Exception:
            setattr(self, pending_attr, result)
            apply_copilot_result(progress, *result)
            raise
        if saved is None:
            return False
        setattr(self, attr, saved)
        return True

    def _maa_blackflow_run(self, conf):
        from arknights_mower.utils.maa_long_task import (
            blackflow_boss_run_key,
            blackflow_preserved_run,
            blackflow_start_run_key,
        )

        boss = blackflow_preserved_run(conf) == "boss"
        key = (blackflow_boss_run_key if boss else blackflow_start_run_key)(conf)
        progress = load_maa_blackflow_progress(boss=boss)
        if progress.get("key") != key:
            progress = {"key": key, "completed": False}
            save_maa_blackflow_progress(progress, boss=boss)
        progress["kind"] = "boss" if boss else "opening"
        return progress

    def _record_maa_blackflow_callback(self, msg, details):
        task = getattr(self, "maa_blackflow_task", None)
        if (
            task is None
            or type(details.get("taskid")) is not int
            or details["taskid"] != task[0]
            or details.get("taskchain") != "Roguelike"
            or msg != 20003
        ):
            return
        inner = details.get("details")
        if not isinstance(inner, dict):
            return
        boss = task[1].get("kind") == "boss"
        if boss:
            completed = blackflow_boss_stop_reached(details)
        else:
            completed = (
                details.get("what") == "BlackFlowStartRun"
                and inner.get("status") == "completed"
            )
        if completed:
            task[1]["completed"] = True
            save_maa_blackflow_progress(task[1], boss=boss)

    def _record_maa_copilot_callback(self, msg, details, *, paradox=False):
        task_attr = "maa_paradox_task" if paradox else "maa_copilot_task"
        chain = "ParadoxCopilot" if paradox else "Copilot"
        name = "悖论模拟" if paradox else "自动战斗"
        task = getattr(self, task_attr, None)
        if (
            task is None
            or type(details.get("taskid")) is not int
            or details["taskid"] != task[0]
            or details.get("taskchain") != chain
            or msg not in (10000, 10002, 10004)
        ):
            return
        setattr(self, task_attr, None)
        progress = self.maa_paradox_progress if paradox else self.maa_copilot_progress
        if progress.get("key") != task[1]:
            return
        outcome = {10002: "completed", 10000: "failed", 10004: "stopped"}[msg]
        if not self._finish_copilot_item(progress, task[3], outcome, paradox=paradox):
            return
        if msg == 10002:
            self._completed_copilot_attempt = task[3]
            logger.info(
                f"{name}队列第 {task[2] + 1} 项已完成",
                extra={"log_group": "maa-integration"},
            )
        elif msg == 10000:
            logger.warning(
                "%s作业失败，保留进度，等待修改作业或手动调整该项状态",
                name,
                extra={"log_group": "maa-integration"},
            )

    def _maa_sss_run(self, conf):
        from arknights_mower.utils.maa_copilot import queue_key

        # Read the independent record for each dispatch, including after a profile switch.
        progress = load_maa_sss_progress()
        key = queue_key(conf)
        if progress.get("key") != key:
            progress = {"key": key, "next": 0, "completed": 0, "failed": False}
            save_maa_sss_progress(progress)
        self.maa_sss_progress = progress
        return progress

    def _record_maa_sss_callback(self, msg, details):
        task = getattr(self, "maa_sss_task", None)
        if (
            task is None
            or type(details.get("taskid")) is not int
            or details["taskid"] != task["id"]
            or details.get("taskchain") != "SSSCopilot"
        ):
            return
        progress = self.maa_sss_progress
        if (
            progress.get("key"),
            progress.get("next"),
            progress.get("completed"),
        ) != task["position"]:
            return
        if msg == 20003:
            if details.get("what") == "SSSGamePass":
                task["passed"] = True
            elif details.get("what") == "SSSSettlement":
                task["settled"] = True
            return
        if msg not in (10000, 10002, 10004):
            return
        self.maa_sss_task = None
        if msg == 10004:
            return
        if msg == 10002 and task["passed"] and not task["settled"]:
            progress["completed"] += 1
            logger.info(
                f"保全队列第 {progress['next'] + 1} 项已完成 {progress['completed']}/{task['times']} 轮",
                extra={"log_group": "maa-integration"},
            )
            if progress["completed"] >= task["times"]:
                progress["next"] += 1
                progress["completed"] = 0
        else:
            progress["failed"] = True
            logger.warning(
                "保全作业未通关，保留进度，等待修改队列或手动重新执行",
                extra={"log_group": "maa-integration"},
            )
        save_maa_sss_progress(progress)

    def on_maa_callback(self, msg, details, arg, *, observation_run=None):
        """MAA 回调入口：累积掉落统计、代发上报请求、输出可读日志行。"""
        d = parse_details(details)
        from arknights_mower.solvers.growth import record_growth_callback

        record_growth_callback(self, msg, d, observation_run)
        from arknights_mower.utils.maa_catalyst import record_callback

        record_callback(self, msg, d, observation_run)
        observe_maa_callback(self, msg, d, generation=observation_run)
        logger.debug("MAA 回调 %s %s", msg, d, extra={"log_group": "maa-integration"})
        try:
            self._record_maa_daily_callback(msg, d)
        except Exception:
            logger.exception(
                "保存 MAA 每日任务完成记录失败", extra={"log_group": "maa-integration"}
            )
        try:
            self._record_maa_copilot_callback(msg, d)
            self._record_maa_copilot_callback(msg, d, paradox=True)
        except Exception:
            logger.exception(
                "保存 MAA 自动战斗作业进度失败", extra={"log_group": "maa-integration"}
            )
        if (shop_task := getattr(self, "maa_event_shop_task", None)) is not None:
            shop_task.record(msg, d)
        try:
            self._record_maa_sss_callback(msg, d)
        except Exception:
            logger.exception(
                "保存 MAA 保全派驻进度失败", extra={"log_group": "maa-integration"}
            )
        try:
            self._record_maa_blackflow_callback(msg, d)
        except Exception:
            logger.exception(
                "保存 MAA 黑流树海刷开局完成记录失败",
                extra={"log_group": "maa-integration"},
            )
        if msg == 3:  # AllTasksCompleted follows the final StageDrops receipt.
            battle_inventory_active.clear()
        if msg == 20003 and d.get("what") == "StageDrops":
            try:
                from arknights_mower.utils.maa_inventory import MaaDropInventory

                if getattr(self, "maa_drop_inventory", None) is None:
                    self.maa_drop_inventory = MaaDropInventory()
                self.maa_drop_inventory.record(d)
                self.refresh_maa_inventory_targets()
            except Exception:
                logger.exception(
                    "MAA 掉落入库或停止目标更新失败，请检查库存",
                    extra={"log_group": "maa-integration"},
                )
            inner = d.get("details")
            inner = inner if isinstance(inner, dict) else {}
            drops = _drop_entries(inner.get("drops"))
            stats = _drop_entries(inner.get("stats"))
            if drops:
                stage_drop["details"].append(drops)
            if stats:
                stage_drop["summary"] = stats
        if msg in (10002, 10000, 10004) and type(d.get("taskid")) is int:
            getattr(self, "maa_inventory_tasks", {}).pop(d["taskid"], None)
        if msg == 10001 and d.get("taskchain") == "Fight":
            try:
                self.refresh_maa_inventory_targets()
            except Exception:
                logger.exception(
                    "MAA 库存目标更新失败", extra={"log_group": "maa-integration"}
                )
        if msg == REPORT_REQUEST:
            # 上报在守护线程里进行；此处仍要兜住线程创建失败，回调不得抛错。
            try:
                upload_report(d)
            except Exception as e:
                logger.warning(
                    f"MAA 上报请求处理失败：{e}", extra={"log_group": "maa-integration"}
                )
        if self.maa_callback is None:
            return
        line = self.maa_callback.describe(msg, d)
        if line is not None:
            logger.log(line.level, line.text, extra={"log_group": "maa-integration"})

    def refresh_maa_inventory_targets(self):
        """Update only inventory-bound Fight tasks; preserve all other parameters."""
        tasks = getattr(self, "maa_inventory_tasks", {})
        if not tasks:
            return
        from arknights_mower.utils.maa_stage_inventory import (
            load_inventory_snapshot,
            maa_fight_drop_targets,
        )

        inventory, _ = load_inventory_snapshot()
        for task_id, entry in list(tasks.items()):
            params, rules = entry
            targets = maa_fight_drop_targets(
                params["stage"],
                rules,
                inventory,
                self.maa_drop_inventory.accumulated(task_id),
            )
            updated = {**params, "drops": targets["drops"]}
            if targets["reached"]:
                updated.update(times=0, medicine=0, stone=0, expiring_medicine=0)
            if updated == params:
                continue
            if self.MAA.set_task_params(task_id, updated):
                tasks[task_id] = (updated, rules)
                if targets["reached"] and params["times"]:
                    logger.info(
                        "%s 库存已达上限，结束该关并继续后续任务",
                        params["stage"],
                        extra={"log_group": "maa-integration"},
                    )
            else:
                logger.warning(
                    "%s 库存停止目标未被 MAA 接受",
                    params["stage"],
                    extra={"log_group": "maa-integration"},
                )

    def report_maa_progress(self):
        """按间隔播报 MAA 进度；未到间隔不产生日志行。"""
        if self.maa_callback is None:
            return
        line = self.maa_callback.heartbeat()
        if line is not None:
            logger.log(line.level, line.text, extra={"log_group": "maa-integration"})

    def update_maa_navigation(self, ota_tasks_path):
        """Download navigation atomically, falling back to an intact local cache."""
        from arknights_mower.utils.update_runtime import read_json, write_json

        try:
            logger.debug(
                "开始更新MAA活动关卡导航……", extra={"log_group": "software-update"}
            )
            ota_tasks_url = (
                "https://api.maa.plus/MaaAssistantArknights/api/resource/tasks.json"
            )
            ota_tasks_path.parent.mkdir(parents=True, exist_ok=True)
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36 Edg/133.0.0.0"
            }
            with requests.get(ota_tasks_url, headers=headers, timeout=60) as response:
                response.raise_for_status()
                res = response.content.decode("utf-8")
            tasks = json.loads(res)
            if (
                not isinstance(tasks, dict)
                or not tasks
                or not all(isinstance(task, dict) for task in tasks.values())
            ):
                raise ValueError("MAA 活动导航必须是非空任务定义对象")
            if getattr(config.conf, "maa_growth_enabled", False):
                from arknights_mower.utils.growth_execution import merge_growth_tasks

                tasks = merge_growth_tasks(tasks)
            write_json(ota_tasks_path, tasks)
            logger.info(
                "MAA 活动关卡导航下载完成，等待资源加载确认",
                extra={"log_group": "software-update"},
            )
            return tasks
        except Exception as e:
            logger.error(
                f"MAA活动关卡导航更新失败：{str(e)}",
                extra={"log_group": "software-update", "archive_screenshots": False},
            )
            save_exception(e)

        cached = read_json(ota_tasks_path, None)
        if (
            isinstance(cached, dict)
            and cached
            and getattr(config.conf, "maa_growth_enabled", False)
        ):
            from arknights_mower.utils.growth_execution import merge_growth_tasks

            guarded = merge_growth_tasks(cached)
            if guarded != cached:
                write_json(ota_tasks_path, guarded)
            return guarded
        return cached if isinstance(cached, dict) and cached else None

    def initialize_maa(self, *, on_task_event=None):
        from arknights_mower.utils.maa_backup import (
            MaaCallError,
            VerifiedAsst,
        )
        from arknights_mower.utils.maa_inventory import MaaDropInventory
        from arknights_mower.utils.update_runtime import read_json

        observation_run = begin_maa_observations(self)

        def callback(msg, details, arg):
            if on_task_event is not None and msg in (10000, 10002, 10004):
                on_task_event(msg, parse_details(details))
            return self.on_maa_callback(
                msg, details, arg, observation_run=observation_run
            )

        self.maa_drop_inventory = MaaDropInventory()
        self.maa_inventory_tasks = {}
        self.maa_daily_tasks = {}
        self.maa_copilot_task = None
        self.maa_paradox_task = None
        self.maa_sss_task = None
        self.maa_blackflow_task = None
        self.maa_event_shop_task = None
        battle_inventory_active.set()

        if os.environ.get("MOWER_ANDROID") == "1":
            from mower_android.maa import Asst

            from arknights_mower.utils.maa_runtime import navigation_cache_path

            self.maa_callback = MaaCallbackLog()
            self.MAA = VerifiedAsst(Asst, config.conf.maa_path, callback)
            self.stages = []
            path = pathlib.Path(resolve_config_path(config.conf.maa_path))
            ota_tasks_path = navigation_cache_path(path, android=True)
            navigation = self.update_maa_navigation(ota_tasks_path)
            if getattr(config.conf, "maa_growth_enabled", False):
                from arknights_mower.utils.growth_execution import merge_growth_tasks

                navigation = merge_growth_tasks(navigation or {})
                from arknights_mower.utils.update_runtime import write_json

                write_json(ota_tasks_path, navigation)
            if navigation is not None:
                from arknights_mower.utils.maa_resource_update import (
                    load_android_maa_navigation,
                )

                if not load_android_maa_navigation(path, navigation):
                    raise MaaCallError("load", detail="Android 活动导航加载失败")
                logger.info(
                    "MAA Android 活动关卡导航加载成功",
                    extra={"log_group": "maa-runtime"},
                )
            if not self.MAA.connect():
                raise RuntimeError("安卓 MAA 引擎未连接")
            return
        from arknights_mower.utils.maa_bridge import CONNECTION, selected_profile
        from arknights_mower.utils.maa_runtime import (
            load_maa_with_navigation,
            maa_adb_command,
        )

        conf = config.conf
        path = pathlib.Path(resolve_config_path(conf.maa_path))
        self.maa_callback = MaaCallbackLog()
        selected = selected_profile(conf, self.device)
        options = {"bridge_device": self.device} if selected is not None else {}
        self.MAA = load_maa_with_navigation(
            path, callback, self.update_maa_navigation, **options
        )
        InstanceOptionType = self.MAA.instance_options

        resource = read_json(path / "resource" / "version.json", {})
        resource_version = (
            resource.get("last_updated", "未知")
            if isinstance(resource, dict)
            else "未知"
        )
        from arknights_mower.utils.maa_storage import storage_root

        logger.info(
            "MAA 资源加载成功 | core=%s | resource=%s | path=%s | incremental_path=%s",
            self.MAA.get_version(),
            resource_version,
            path,
            storage_root(path) / "cache",
            extra={"log_group": "maa-runtime"},
        )
        self.stages = []
        touch_set = self.MAA.set_instance_option(
            InstanceOptionType.touch_type,
            "adb" if selected is not None else conf.maa_touch_option,
        )
        if selected is not None and not touch_set:
            raise RuntimeError("MAA 无法使用 MowerBridge 触控模式。")
        adb_path = getattr(self.device.client, "adb_bin", None) or resolve_config_path(
            conf.maa_adb_path
        )
        for name in ("adblite_enabled", "kill_on_adb_exit"):
            option = getattr(InstanceOptionType, name, None)
            if option is not None:
                self.MAA.set_instance_option(option, "0")
        guard_adb(adb_path, timeout=io_timeout(10))
        connection = (
            CONNECTION
            if selected is not None
            else (
                maa_adb_command(adb_path),
                self.device.client.device_id,
                conf.maa_conn_preset,
            )
        )
        if self.MAA.connect(*connection):
            logger.info("MAA 连接成功", extra={"log_group": "maa-runtime"})
        else:
            logger.info("MAA 连接失败", extra={"log_group": "maa-runtime"})
            raise Exception("MAA 连接失败")

    def append_maa_task(self, type, *, mall_action=None):
        if type == "StartUp":
            self.MAA.append_task(
                "StartUp",
                {"client_type": _maa_client_type(getattr(self, "device", None))},
            )
        elif type == "Fight":
            from arknights_mower.utils.config_backup import backup_lock
            from arknights_mower.utils.growth_farming import active_chip_farming_target
            from arknights_mower.utils.maa_stage_inventory import (
                SUPPLY_PRESETS,
                load_inventory_snapshot,
                maa_fight_drop_targets,
                supports_auto_supply,
            )

            with backup_lock:
                settings = self.maybe_switch_expired_activity_plan()
                conf = config.conf
                _plan = conf.maa_weekly_plan[get_server_weekday()]
                use_all_medicine = is_game_date(
                    getattr(conf, "medicine_use_all_date", None)
                )
            logger.info(
                f"现在服务器是{_plan.weekday}", extra={"log_group": "maa-integration"}
            )
            growth = active_chip_farming_target(
                _plan.weekday, settings.filter_by_availability if settings else None
            )
            if growth and growth.rules:
                stages = (
                    ["Annihilation"] if "Annihilation" in _plan.stage else []
                ) + list(growth.rules)
                plan = StagePlan(stages, growth=growth)
            else:
                plan = self.apply_maa_stage_inventory_rules(_plan.stage)

            saved_rules = (
                copy.deepcopy(conf.maa_stage_limit_rules)
                if conf.maa_stage_inventory_enable
                else []
            )
            inventory = {} if plan.limit_fallback else load_inventory_snapshot()[0]
            if not hasattr(self, "maa_inventory_tasks"):
                self.maa_inventory_tasks = {}
            auto_supply = any(
                stage in SUPPLY_PRESETS for stage in plan.stages
            ) and supports_auto_supply(self.MAA.get_version())
            for stage in plan.stages:
                rules = plan.limit_rules(stage, saved_rules)
                targets = maa_fight_drop_targets(stage, rules, inventory)
                if targets["reached"]:
                    continue
                # 低级关可能不掉落库存目标材料。绑定上限时保留原关号。
                fight_stage = (
                    stage.split("-")[0]
                    if auto_supply and stage in SUPPLY_PRESETS and not targets["bound"]
                    else stage
                )
                logger.info(
                    f"提交关卡:{fight_stage}", extra={"log_group": "maa-integration"}
                )
                params = {
                    "stage": fight_stage,
                    "medicine": _MAA_UNLIMITED_MEDICINE
                    if use_all_medicine
                    else _plan.medicine,
                    "stone": 999 if conf.maa_eat_stone else 0,
                    "times": 999,
                    "series": 0,
                    "report_to_penguin": conf.maa_report_to_penguin,
                    "client_type": _maa_client_type(getattr(self, "device", None)),
                    "penguin_id": conf.maa_penguin_id,
                    "DrGrandet": False,
                    "server": "CN",
                    "medicine_expire_days": max(0, conf.medicine_expire_days),
                    "report_to_yituliu": conf.maa_report_to_yituliu,
                    "yituliu_id": conf.maa_yituliu_id,
                }
                if targets["bound"]:
                    params.update(drops=targets["drops"])
                task_id = self.MAA.append_task("Fight", params)
                remember_maa_activity(
                    self, task_id, "Fight", "stage-plan", stage=fight_stage
                )
                if targets["bound"] and task_id:
                    self.maa_inventory_tasks[task_id] = (params, rules)
                self.stages.append(fight_stage)
                logger.info(
                    "MAA 已接受关卡:%s | task_id=%s",
                    fight_stage,
                    task_id,
                    extra={"log_group": "maa-integration"},
                )

        elif type == "Mall":
            conf = config.conf
            params = {
                "shopping": mall_action == "shopping"
                if mall_action
                else getattr(
                    conf,
                    "should_run_maa_mall",
                    getattr(conf, "maa_mall_enable", True)
                    and getattr(conf, "maa_mall_mode", "maa") == "maa",
                ),
                "buy_first": conf.maa_mall_buy.split(","),
                "blacklist": conf.maa_mall_blacklist.split(","),
                "credit_fight": not mall_action
                and conf.maa_credit_fight
                and "" not in self.stages
                and self.credit_fight is None
                and not self._maa_daily_done("credit_fight"),
                "formation_index": max(0, min(4, conf.credit_fight.squad)),
                "force_shopping_if_credit_full": conf.maa_mall_ignore_blacklist_when_full,
                "visit_friends": mall_action == "visit_friends"
                if mall_action
                else getattr(
                    conf,
                    "should_run_maa_visit_friend",
                    getattr(conf, "visit_friend_enable", False)
                    and getattr(conf, "visit_friend_mode", "maa") == "maa",
                ),
                "only_buy_discount": conf.maa_mall_only_buy_discount,
                "reserve_max_credit": conf.maa_mall_reserve_max_credit,
            }
            params["visit_friends"] = params[
                "visit_friends"
            ] and not self._maa_daily_done("visit_friends")
            task_id = self.MAA.append_task("Mall", params)
            self._remember_maa_daily_task(
                task_id,
                "Mall",
                [key for key in ("visit_friends", "credit_fight") if params[key]],
            )
        elif type == "Award":
            params = {
                "award": True,
                "mail": getattr(config.conf, "maa_mail", False),
                **{
                    key: getattr(config.conf, f"maa_{key}", False)
                    and not self._maa_daily_done(key)
                    for key in AWARD_CHECKS
                },
            }
            try:
                task_id = self.MAA.append_task("Award", params)
            except MaaCallError as error:
                if (
                    error.operation != "append_task"
                    or error.task_type != "Award"
                    or not any(params[key] for key in MONTHLY_EXCHANGES)
                ):
                    raise
                logger.warning(
                    "MAA 拒绝带凭证兑换的领取奖励任务，本次仅领取常规奖励，请更新 MAA 核心和资源",
                    extra={"log_group": "maa-integration"},
                )
                params = {k: v for k, v in params.items() if k not in MONTHLY_EXCHANGES}
                task_id = self.MAA.append_task("Award", params)
            if params["award"]:
                remember_maa_activity(self, task_id, "Award", "mission")
            self._remember_maa_daily_task(
                task_id,
                "Award",
                [key for key in AWARD_CHECKS if params.get(key)],
            )

    def maybe_switch_expired_activity_plan(self) -> _WeeklyPlanSettings | None:
        """Read the active plan and its growth setting after any due switch."""
        try:
            from arknights_mower.utils.config.weekly_plan_loader import (
                get_weekly_plan_manager,
            )
            from arknights_mower.utils.config_backup import backup_lock

            with backup_lock:
                manager = get_weekly_plan_manager()
                manager.maybe_switch_expired_activity_plan()
                key = manager.get_active_plan_key()
                return _WeeklyPlanSettings(
                    key, manager.get_growth_chip_farming().get(key)
                )
        except Exception:
            logger.exception(
                "检测活动结束并切换刷理智周计划失败，继续使用当前方案",
                extra={"log_group": "weekly-plan-editor", "archive_screenshots": False},
            )
            return None

    def maa_stop(self, stop=True):
        stopped = None
        if stop:
            stopped = self.MAA.stop()
            clear_maa_observations(self)
        battle_inventory_active.clear()
        logger.debug(stage_drop, extra={"log_group": "maa-runtime"})
        # 有掉落东西再发
        if stage_drop["details"] and not self.drop_send:
            send_message(
                maa_template.render(stage_drop=stage_drop),
                "MAA 作战掉落汇总",
                body_is_html=True,
            )
            self.drop_send = True
        return stopped

    def release_maa(self):
        return maa_control.release(self)

    def append_maa_theme_task(self):
        """将主题恢复追加到当前队列，由调用者统一启动并处理停止。"""
        conf = config.conf
        if not conf.maa_restore_theme_enable or self.MAA is None:
            return
        theme = conf.maa_restore_theme.strip()
        if not theme:
            logger.warning(
                "未选择目标主题，跳过恢复主题", extra={"log_group": "maa-integration"}
            )
            return
        if config.stop_maa.is_set() or config.stop_mower.is_set():
            return
        try:
            version = self.MAA.get_version()
            try:
                supported = Version(version) >= Version("6.17.3")
            except InvalidVersion:
                supported = False
            if not supported:
                logger.warning(
                    f"恢复主题需要 MAA v6.17.3 或更高版本，当前为 {version}，跳过恢复",
                    extra={"log_group": "maa-integration"},
                )
                return
            if not self.MAA.append_task("SwitchTheme", {"themes": [theme]}):
                logger.warning(
                    "添加恢复主题任务失败，请检查 MAA 核心及配套资源版本",
                    extra={"log_group": "maa-integration"},
                )
                return
            logger.info(
                f"已将恢复游戏主题加入 MAA 任务队列：{theme}",
                extra={"log_group": "maa-integration"},
            )
        except MowerExit:
            raise
        except Exception:
            logger.exception(
                "添加恢复主题任务失败，继续原定任务",
                extra={"log_group": "maa-integration"},
            )

    def has_maa_daily_tasks(self) -> bool:
        conf = config.conf
        if hasattr(conf, "has_maa_daily_tasks"):
            return conf.has_maa_daily_tasks
        return (
            getattr(conf, "maa_credit_fight", False)
            or (
                getattr(conf, "stage_plan_enable", True)
                and getattr(conf, "stage_plan_runner", "maa") == "maa"
            )
            or (
                getattr(conf, "maa_mall_enable", True)
                and getattr(conf, "maa_mall_mode", "maa") == "maa"
            )
            or (
                getattr(conf, "visit_friend_enable", False)
                and getattr(conf, "visit_friend_mode", "maa") == "maa"
            )
            or has_maa_award_tasks(conf)
        )

    def has_maa_tasks(self) -> bool:
        conf = config.conf
        kind, _, _ = long_task_schedule(conf, datetime.now())
        return (
            self.has_maa_daily_tasks()
            or getattr(conf, "maa_growth_enabled", False)
            or kind in MAA_LONG_TASK_TYPES
        )

    def _maa_refresh_deadline(self):
        """用同一次观测判断禁启时段并返回其结束时间。"""
        from arknights_mower.utils.news_checker import NewsChecker

        now = datetime.now()
        refresh = NewsChecker.get_daily_reset(now).start
        return refresh if now >= refresh - timedelta(minutes=15) else None

    def _defer_maa_event_shop_for_refresh(self, refresh, *, manual=False):
        """将商店保留为独立剩余步骤，不重复执行已完成日常。"""
        if manual:
            pending = self.task
            steps = getattr(pending, "manual_steps", ["maa_event_shop"])
            if steps and steps[0] == "maa_daily":
                steps[0] = "maa_event_shop"
            pending.manual_steps = steps
        else:
            pending = next(
                (
                    task
                    for task in self.tasks
                    if task.type == TaskTypes.DAILY
                    and task.meta_data == "maa_event_shop_refresh"
                ),
                None,
            )
            if pending is None:
                pending = SchedulerTask(
                    time=datetime.now(),
                    task_type=TaskTypes.DAILY,
                    meta_data="maa_event_shop_refresh",
                )
                pending.manual_steps = ["maa_event_shop"]
                self.tasks.append(pending)
        pending.maa_daily_completion_pending = True
        pending.maa_refresh_until = refresh
        self._defer_maa_for_refresh(refresh)
        self._retain_failed_task(
            pending, "等待每日刷新后兑换活动商店", [], dependency=True
        )

    def _defer_maa_for_refresh(self, refresh, *, manual=False):
        """按每日刷新的确定时间恢复 MAA，不改变原任务时间。"""
        if manual:
            self.task.maa_refresh_until = refresh
        if refresh > datetime.now() and not any(
            getattr(task, "meta_data", "") == "maa_daily_refresh"
            and task.time == refresh
            for task in self.tasks
        ):
            self.tasks.append(
                SchedulerTask(time=refresh, meta_data="maa_daily_refresh")
            )
            self.tasks.sort(
                key=lambda task: (
                    bool(getattr(task, "execution_failure", None)),
                    task.time,
                )
            )
        logger.info("每日刷新前 15 分钟不启动 MAA，刷新后继续")
        return False

    def maa_plan_solver(
        self,
        tasks="All",
        one_time=False,
        *,
        manual=False,
        long_task=None,
        mall_action=None,
        outer_idle_loop=False,
    ):
        with maa_control.execution(), ExitStack() as run_files:
            result = self._run_maa_plan(
                tasks,
                one_time,
                manual=manual,
                long_task=long_task,
                mall_action=mall_action,
                outer_idle_loop=outer_idle_loop,
                run_files=run_files,
            )
        # 正常休息已经离开 MAA 执行范围，唤醒故障仍交回设备恢复。
        if result is True and not manual and not outer_idle_loop:
            self.rest_until_next_task()
        return result

    def _run_maa_plan(
        self,
        tasks,
        one_time,
        *,
        manual,
        long_task,
        mall_action,
        outer_idle_loop,
        run_files,
    ):
        """清日常"""
        copilot_run = None
        copilot_dir = None
        copilot_token = None
        copilot_conf = None
        paradox = False
        sss_run = None
        blackflow_run = None
        large_task_started = False
        shop_started = False
        daily_all = tasks == "All" and not one_time
        try:
            from arknights_mower.solvers.manual_tasks import (
                long_task_deadline,
                manual_task_deadline,
                resume_dorm_releases,
            )

            def release_copilot_attempt():
                if copilot_token is None:
                    return
                progress = (
                    self.maa_paradox_progress if paradox else self.maa_copilot_progress
                )
                if progress.get("attempt", {}).get("token") == copilot_token:
                    self._finish_copilot_item(
                        progress, copilot_token, "released", paradox=paradox
                    )

            run_files.callback(release_copilot_attempt)
            running_long_task = False
            long_limit = datetime.now() + timedelta(hours=24)

            refresh_deferred = False

            def defer_refresh(refresh):
                nonlocal refresh_deferred
                refresh_deferred = True
                return self._defer_maa_for_refresh(refresh, manual=manual)

            def deadline():
                if manual:
                    return manual_task_deadline(self)
                if running_long_task:
                    return long_task_deadline(self, long_limit)
                return self.tasks[0].time

            def large_task_start_allowed():
                if config.stop_mower.is_set():
                    raise MowerExit
                if (refresh := self._maa_refresh_deadline()) is not None:
                    defer_refresh(refresh)
                    return False
                return (
                    not config.stop_maa.is_set()
                    and (deadline() - datetime.now()).total_seconds() > 30
                )

            if config.stop_mower.is_set():
                raise MowerExit
            if (refresh := self._maa_refresh_deadline()) is not None:
                return defer_refresh(refresh)

            record_execution = not one_time and (
                not manual or tasks == "All" or "Fight" in tasks
            )
            self.drop_send = False
            conf = config.conf
            if (
                not one_time
                and not manual
                and tasks
                and len(self.tasks) > 0
                and (deadline() - datetime.now()).total_seconds() < 300
            ):
                logger.info(
                    "距离下次基建任务不足5分钟，跳过MAA日常任务",
                    extra={"log_group": "maa-integration"},
                )
                return
            if (
                not one_time
                and not manual
                and self.last_execution["maa"] is not None
                and (
                    delta := (
                        timedelta(hours=conf.maa_gap)
                        + self.last_execution["maa"]
                        - datetime.now()
                    )
                )
                > timedelta()
            ):
                logger.info(
                    f"{format_time(delta.total_seconds())}后开始做日常任务",
                    extra={"log_group": "maa-integration"},
                )
            elif not tasks or tasks == "All" and not self.has_maa_daily_tasks():
                logger.info(
                    "没有启用的 MAA 日常任务，跳过日常",
                    extra={"log_group": "maa-integration"},
                )
            else:
                if tasks == "All":
                    tasks = ["StartUp"]
                    if getattr(
                        conf,
                        "should_run_maa_stage_plan",
                        getattr(conf, "stage_plan_enable", True)
                        and getattr(conf, "stage_plan_runner", "maa") == "maa",
                    ):
                        tasks.append("Fight")
                    if getattr(
                        conf,
                        "should_run_maa_mall_task",
                        (
                            getattr(conf, "maa_mall_enable", True)
                            and getattr(conf, "maa_mall_mode", "maa") == "maa"
                        )
                        or (
                            getattr(conf, "visit_friend_enable", False)
                            and getattr(conf, "visit_friend_mode", "maa") == "maa"
                        )
                        or getattr(conf, "maa_credit_fight", False),
                    ):
                        tasks.append("Mall")
                    tasks.append("Award")
                if "Fight" in tasks and not one_time:
                    from arknights_mower.solvers.event_rerun import run_event_rerun

                    try:
                        rerun_played = run_event_rerun(self, deadline)
                    except SceneRecoveryExhausted:
                        logger.warning("复刻SS活动的场景恢复次数已用完，结束本轮刷理智")
                        return
                    if rerun_played is not None:
                        if (
                            config.maintenance_recheck.is_set()
                            or (deadline() - datetime.now()).total_seconds() < 300
                        ):
                            return False if manual else None
                        if (refresh := self._maa_refresh_deadline()) is not None:
                            return defer_refresh(refresh)
                send_message("启动MAA", subject="准备启动 MAA")
                self.back_to_index()
                # 任务及参数请参考 docs/集成文档.md
                self.initialize_maa()
                for maa_task in tasks:
                    if mall_action:
                        self.append_maa_task(maa_task, mall_action=mall_action)
                    else:
                        self.append_maa_task(maa_task)
                self.append_maa_theme_task()
                if (refresh := self._maa_refresh_deadline()) is not None:
                    self.maa_stop()
                    return defer_refresh(refresh)
                if config.stop_mower.is_set():
                    raise MowerExit
                if config.stop_maa.is_set():
                    self.maa_stop()
                    return not manual
                self.MAA.start()
                stop_time = None
                if one_time:
                    stop_time = datetime.now() + timedelta(minutes=5)
                else:
                    reset_stage_drop()

                logger.info("MAA 启动", extra={"log_group": "maa-integration"})
                hard_stop = False
                while self.MAA.running():
                    self.report_maa_progress()
                    self.recog.update()
                    self.recog.save_screencap(None)
                    # 单次任务默认5分钟
                    if one_time and stop_time < datetime.now():
                        self.maa_stop()
                        hard_stop = True
                    # 5分钟之前就停止
                    elif (
                        not one_time
                        and (deadline() - datetime.now()).total_seconds() < 300
                    ):
                        self.maa_stop()
                        hard_stop = True
                    elif config.stop_maa.is_set() or config.stop_mower.is_set():
                        self.maa_stop()
                        hard_stop = True
                    else:
                        self.sleep(5)
                if config.stop_mower.is_set():
                    raise MowerExit
                # MAA 运行期间只保存截图，没有连续执行 Mower 场景识别。
                self.recog.reset_after_external_control()
                if hard_stop and manual:
                    return False
                if hard_stop:
                    hard_stop_msg = "MAA任务未完成，等待3分钟后按空闲设置处理"
                    logger.info(hard_stop_msg, extra={"log_group": "maa-integration"})
                    send_message(hard_stop_msg, subject="MAA 任务未完成")
                    self.sleep(180)
                    next_task = self.find_next_task()
                    remaining_time = (
                        (next_task.time - datetime.now()).total_seconds()
                        if next_task is not None
                        else 0
                    )
                    if self._get_idle_action(remaining_time) not in ("exit", "close"):
                        self.device.exit()
                        self.device.check_current_focus()
                        self.recog.update()
                        # 返回游戏主页时完成登录，空闲处理再按设置切回安卓首页。
                        self.back_to_index()
                elif record_execution:
                    if daily_all and getattr(
                        getattr(config.conf, "maa_event_shop", None), "enable", False
                    ):
                        shop_started = True
                        if self.run_maa_event_shop(deadline, manual=manual) is False:
                            return False
                    logger.info(
                        "记录MAA 本次执行时间", extra={"log_group": "maa-integration"}
                    )
                    self.last_execution["maa"] = datetime.now()
                    logger.info(
                        self.last_execution["maa"],
                        extra={"log_group": "maa-integration"},
                    )
                    if "Mall" in tasks and self._maa_daily_done("credit_fight"):
                        self.maa_stop(False)
                elif not manual:
                    send_message("MAA单次任务停止", subject="MAA 单次任务停止")
                    if (
                        self.find_next_task(datetime.now() + timedelta(minutes=15))
                        is None
                    ):
                        logger.debug(
                            "MAA单次任务结束15分钟内没有其他任务，新增单次任务防止漏单",
                            extra={"log_group": "maa-integration"},
                        )
                        self.tasks.insert(0, SchedulerTask(time=datetime.now()))
            conf = config.conf
            now = datetime.now()
            selected_long = long_task
            if not manual:
                selected_long, cutoff, _ = long_task_schedule(conf, now)
                long_limit = min(long_limit, cutoff)
                if (
                    cutoff - now < timedelta(minutes=9)
                    or selected_long == "garrison"
                    or outer_idle_loop
                    and selected_long not in MAA_LONG_TASK_TYPES
                ):
                    selected_long = None
            running_long_task = True
            if selected_long and (refresh := self._maa_refresh_deadline()) is not None:
                return defer_refresh(refresh)
            if selected_long and deadline() - datetime.now() < timedelta(seconds=30):
                selected_long = None
            paradox = selected_long == "paradox"
            from arknights_mower.utils.maa_long_task import blackflow_preserved_run

            if (
                selected_long == "rogue"
                and conf.maa_rg_theme == "BlackFlow"
                and blackflow_preserved_run(conf.rogue) is not None
            ):
                blackflow_run = self._maa_blackflow_run(conf.rogue)
                if blackflow_run.get("completed") is True:
                    selected_long = None
            if selected_long in ("copilot", "paradox"):
                from arknights_mower.utils.config_backup import backup_lock

                with backup_lock:
                    copilot_conf = getattr(config.conf, selected_long)
                    copilot_run = self._maa_copilot_run(copilot_conf, paradox=paradox)
            if selected_long == "sss":
                sss_run = self._maa_sss_run(conf.sss)
            if (
                selected_long in ("rogue", "rcl")
                or (
                    sss_run is not None
                    and not sss_run["failed"]
                    and sss_run["next"] < len(conf.sss.scripts)
                )
                or (
                    copilot_run is not None
                    and not copilot_run["failed"]
                    and copilot_run["next"] < len(copilot_conf.scripts)
                )
            ):
                logger.info(
                    "准备开始 MAA 大型任务", extra={"log_group": "maa-integration"}
                )
                send_message("启动 MAA 大型任务", subject="准备启动 MAA 大型任务")
                while True:
                    if config.stop_mower.is_set():
                        raise MowerExit
                    if config.stop_maa.is_set():
                        break
                    if (refresh := self._maa_refresh_deadline()) is not None:
                        return defer_refresh(refresh)
                    if copilot_run is not None:
                        token = uuid4().hex
                        with backup_lock:
                            conf = config.conf
                            if not manual:
                                current_long, cutoff, _ = long_task_schedule(
                                    conf, datetime.now()
                                )
                                if current_long != selected_long:
                                    break
                                long_limit = min(long_limit, cutoff)
                            copilot_conf = getattr(conf, selected_long)
                            claim = claim_copilot_item(
                                copilot_conf, copilot_run["key"], token, paradox=paradox
                            )
                        if claim is None:
                            break
                        copilot_token = token
                        copilot_run = claim
                        copilot_index = claim["next"]
                        if paradox:
                            self.maa_paradox_progress = claim
                        else:
                            self.maa_copilot_progress = claim
                    self.release_maa()
                    if not paradox:
                        self.initialize_maa()
                    if selected_long not in ("sss", "rcl"):
                        from arknights_mower.utils.device.io_budget import (
                            device_io_budget,
                        )

                        large_task_started = True
                        navigation_end = monotonic() + 60

                        def navigation_remaining():
                            if config.stop_mower.is_set():
                                raise MowerExit
                            if (
                                config.stop_maa.is_set()
                                or (deadline() - datetime.now()).total_seconds() <= 30
                            ):
                                raise InterruptedError
                            seconds = navigation_end - monotonic()
                            if seconds <= 0:
                                raise TimeoutError("MAA 大型任务启动前导航超时")
                            return min(
                                seconds,
                                (deadline() - datetime.now()).total_seconds() - 30,
                            )

                        try:
                            with device_io_budget(navigation_remaining):
                                self.recog.reset_after_external_control()
                                self.back_to_index()
                                if paradox:
                                    ready = self.to_operator_list()
                                else:
                                    self.scene_graph_navigation(Scene.TERMINAL_MAIN)
                                    navigation_remaining()
                                    if selected_long == "copilot":
                                        from arknights_mower.utils.maa_copilot import (
                                            copilot_navigation_target,
                                        )

                                        target = copilot_navigation_target(
                                            copilot_conf.scripts[copilot_index]
                                        )
                                        navigator = NavigationSolver(
                                            self.device, self.recog
                                        )
                                        ready = navigator.run(target)
                                        navigation_remaining()
                                        if ready:
                                            ready = navigator.confirm_selected_stage()
                                        if ready:
                                            navigation_remaining()
                                            navigator.back()
                                    else:
                                        ready = self.scene() == Scene.TERMINAL_MAIN
                                navigation_remaining()
                                if not ready:
                                    if paradox:
                                        raise ValueError(
                                            "未确认干员列表，未启动悖论模拟"
                                        )
                                    if selected_long == "copilot":
                                        raise ValueError(
                                            "未确认作业关卡详情，请检查导航关卡名与 Mower AI 配置"
                                        )
                                    raise ValueError(
                                        "未确认终端首页，未启动 MAA 大型任务"
                                    )
                        except InterruptedError:
                            break
                        if paradox:
                            self.initialize_maa()
                        if config.stop_mower.is_set():
                            raise MowerExit
                        if (
                            config.stop_maa.is_set()
                            or (deadline() - datetime.now()).total_seconds() <= 30
                        ):
                            break
                    else:
                        self.recog.reset_after_external_control()
                        self.back_to_index()
                    if not large_task_start_allowed():
                        break
                    large_task_interrupted = False
                    if selected_long == "rogue":
                        professional = conf.rogue.squad in _PROFESSIONAL_SQUADS
                        rogue_params = {
                            "theme": conf.maa_rg_theme,
                            "squad": conf.rogue.squad,
                            "roles": conf.rogue.roles,
                            "core_char": conf.rogue.core_char,
                            "use_support": conf.rogue.use_support,
                            "use_nonfriend_support": conf.rogue.use_nonfriend_support,
                            "mode": conf.rogue.mode,
                            "starts_count": 9999999,
                            "investments_count": 9999999,
                            "difficulty": conf.rogue.difficulty,
                            "investment_enabled": conf.rogue.investment_enabled,
                            "refresh_trader_with_dice": (
                                conf.maa_rg_theme == "Mizuki"
                                and conf.rogue.refresh_trader_with_dice
                            ),
                        }
                        if conf.rogue.investment_enabled:
                            rogue_params["investment_with_more_score"] = (
                                conf.maa_rg_theme != "BlackFlow"
                                and conf.rogue.investment_with_more_score
                                and conf.rogue.mode == 1
                            )
                            rogue_params["stop_when_investment_full"] = (
                                conf.rogue.stop_when_investment_full
                                and conf.rogue.mode == 1
                            )
                        if conf.maa_rg_theme != "Phantom" and conf.rogue.mode == 0:
                            rogue_params["stop_at_final_boss"] = (
                                conf.rogue.stop_at_final_boss
                            )
                        if conf.rogue.mode == 0:
                            rogue_params["stop_at_max_level"] = (
                                conf.rogue.stop_at_max_level
                            )
                        if (
                            conf.maa_rg_theme == "Sami"
                            and conf.rogue.mode == 5
                            and conf.rogue.expected_collapsal_paradigms
                        ):
                            rogue_params["expected_collapsal_paradigms"] = (
                                conf.rogue.expected_collapsal_paradigms
                            )
                        if conf.rogue.mode == 4:
                            rogue_params["collectible_mode_shopping"] = (
                                conf.rogue.collectible_mode_shopping
                            )
                            rogue_params["collectible_mode_squad"] = (
                                conf.rogue.collectible_mode_squad
                            )
                            # 协议值语义：直升需与战术分队类同步，只凹仅受主题/策略限制
                            rogue_params["start_with_elite_two"] = (
                                conf.rogue.start_with_elite_two
                                and professional
                                and conf.maa_rg_theme in ("Mizuki", "Sami")
                            )
                            rogue_params["only_start_with_elite_two"] = (
                                conf.rogue.only_start_with_elite_two
                                and conf.maa_rg_theme in ("Mizuki", "Sami")
                            )
                            # 勾选「只凹开局干员直升精二」时不刷奖励，撤销下发
                            elite_two_only = (
                                conf.rogue.only_start_with_elite_two
                                and conf.rogue.start_with_elite_two
                                and conf.maa_rg_theme != "Phantom"
                                and professional
                            )
                            if not elite_two_only:
                                rogue_params["collectible_mode_start_list"] = {
                                    key: conf.rogue.collectible_mode_start_list.get(
                                        key, False
                                    )
                                    for key in _COLLECTIBLE_START_KEYS
                                }
                        if conf.rogue.mode == 6:
                            rogue_params["monthly_squad_auto_iterate"] = (
                                conf.rogue.monthly_squad_auto_iterate
                            )
                            if conf.rogue.monthly_squad_auto_iterate:
                                rogue_params["monthly_squad_check_comms"] = (
                                    conf.rogue.monthly_squad_check_comms
                                )
                        if conf.rogue.mode == 7:
                            rogue_params["deep_exploration_auto_iterate"] = (
                                conf.rogue.deep_exploration_auto_iterate
                            )
                        if (
                            conf.maa_rg_theme == "Sami"
                            and conf.rogue.mode == 4
                            and conf.rogue.first_floor_foldartal
                        ):
                            rogue_params["first_floor_foldartal"] = (
                                conf.rogue.first_floor_foldartal
                            )
                        if (
                            conf.maa_rg_theme == "Sami"
                            and conf.rogue.mode == 4
                            and conf.rogue.squad == "生活至上分队"
                            and conf.rogue.start_foldartal_list
                        ):
                            rogue_params["start_foldartal_list"] = (
                                conf.rogue.start_foldartal_list
                            )
                        if (
                            conf.maa_rg_theme == "BlackFlow"
                            and conf.rogue.mode == 30001
                        ):
                            # 协议固定刷襁褓动物策略，仅目标品种可选
                            rogue_params["blackflow_strategy"] = "baby_animal"
                            rogue_params["blackflow_cultivation_target"] = (
                                conf.rogue.blackflow_cultivation_target
                            )
                        if (
                            conf.maa_rg_theme == "JieGarden"
                            and conf.rogue.mode == 20001
                        ):
                            rogue_params["find_playTime_target"] = (
                                conf.rogue.find_playtime_target
                            )
                        recruits = getattr(conf.rogue, "core_char_list", [])
                        if recruits:
                            rogue_params["core_char_list"] = [
                                item.model_dump() for item in recruits
                            ]
                        if conf.maa_rg_theme == "Sami":
                            for key in (
                                "use_foldartal",
                                "check_collapsal_paradigms",
                                "double_check_collapsal_paradigms",
                            ):
                                value = getattr(conf.rogue, key, None)
                                checking = getattr(
                                    conf.rogue, "check_collapsal_paradigms", None
                                )
                                if checking is None:
                                    checking = conf.rogue.mode == 5
                                if value is not None and (
                                    key != "double_check_collapsal_paradigms"
                                    or checking
                                ):
                                    rogue_params[key] = value
                        if (
                            conf.maa_rg_theme == "Sarkaz"
                            and conf.rogue.mode == 1
                            and conf.rogue.squad in ("点刺成锭分队", "后勤分队")
                        ):
                            seed = getattr(conf.rogue, "start_with_seed", "")
                            if seed:
                                rogue_params["start_with_seed"] = seed
                        if conf.maa_rg_theme == "BlackFlow":
                            if conf.rogue.mode == 0:
                                rogue_params["blackflow_strategy"] = "ending1"
                            if conf.rogue.mode == 30003:
                                for key, default in (
                                    ("blackflow_start_animals", []),
                                    ("blackflow_start_rewards", 0),
                                    ("blackflow_start_utopia", False),
                                    ("collectible_mode_squad", ""),
                                ):
                                    rogue_params[key] = getattr(
                                        conf.rogue, key, default
                                    )
                                if rogue_params["blackflow_start_utopia"]:
                                    rogue_params["blackflow_start_reward_priority"] = (
                                        conf.rogue.blackflow_start_reward_priority
                                    )
                                if getattr(conf.rogue, "collectible_mode_roles", ""):
                                    rogue_params["collectible_mode_roles"] = (
                                        conf.rogue.collectible_mode_roles
                                    )
                                preparation = getattr(
                                    conf.rogue, "collectible_mode_core_char_list", []
                                )
                                if preparation:
                                    rogue_params["collectible_mode_core_char_list"] = [
                                        item.model_dump() for item in preparation
                                    ]
                            flight_prefix = None
                            if conf.rogue.mode == 0 and getattr(
                                conf.rogue, "blackflow_fast_flight", False
                            ):
                                flight_prefix = ""
                                rogue_params.pop("blackflow_strategy", None)
                            elif conf.rogue.mode == 30003 and getattr(
                                conf.rogue, "blackflow_start_run_fast_flight", False
                            ):
                                flight_prefix = "collectible_mode_"
                            if flight_prefix is not None:
                                rogue_params[flight_prefix + "squad"] = "特勤分队"
                                rogue_params[flight_prefix + "roles"] = "稳扎稳打"
                                rogue_params[flight_prefix + "core_char_list"] = [
                                    {"name": "机械师", "use_support": False}
                                ]
                                if not flight_prefix:
                                    rogue_params["core_char"] = "机械师"
                                    rogue_params["use_support"] = False
                        if not large_task_start_allowed():
                            break
                        task_id = self.MAA.append_task("Roguelike", rogue_params)
                        if (
                            blackflow_run is not None
                            and type(task_id) is int
                            and task_id > 0
                        ):
                            self.maa_blackflow_task = (task_id, blackflow_run)
                    elif selected_long in ("copilot", "paradox"):
                        from arknights_mower.utils.maa_copilot import (
                            build_copilot_params,
                            build_paradox_params,
                        )

                        if paradox:
                            params = build_paradox_params(
                                copilot_conf.scripts[copilot_index], copilot_index
                            )
                        else:
                            if copilot_dir is None:
                                copilot_dir = pathlib.Path(
                                    run_files.enter_context(
                                        TemporaryDirectory(
                                            dir=temporary_root(), prefix="copilot-"
                                        )
                                    )
                                )
                            params = build_copilot_params(
                                copilot_conf, copilot_dir, index=copilot_index
                            )
                            params["copilot_list"][0]["nav_name_override"] = target
                        if not large_task_start_allowed():
                            break
                        task_id = self.MAA.append_task(
                            "ParadoxCopilot" if paradox else "Copilot", params
                        )
                        if not task_id:
                            raise ValueError("MAA 未接受作业，请检查核心版本和作业文件")
                        setattr(
                            self,
                            "maa_paradox_task" if paradox else "maa_copilot_task",
                            (task_id, copilot_run["key"], copilot_index, copilot_token),
                        )
                    elif selected_long == "sss":
                        from arknights_mower.utils.maa_sss import build_sss_params

                        sss_index = sss_run["next"]
                        completed_before = sss_run["completed"]
                        item = conf.sss.scripts[sss_index]
                        params = build_sss_params(item)
                        if self.to_sss(item.type, item.ec):
                            raise ValueError("保全派驻导航失败")
                        if not large_task_start_allowed():
                            break
                        task_id = self.MAA.append_task("SSSCopilot", params)
                        self.maa_sss_task = {
                            "id": task_id,
                            "position": (sss_run["key"], sss_index, completed_before),
                            "times": item.times,
                            "passed": False,
                            "settled": False,
                        }
                    elif selected_long == "rcl":
                        self.to_reclamation(conf.maa_rcl_theme, conf.rcl.mode)
                        rcl_params = {
                            "theme": conf.maa_rcl_theme,
                            "mode": conf.rcl.mode,
                        }
                        if conf.maa_rcl_theme == "Tales":
                            if conf.rcl.mode == 0:
                                rcl_params["clear_store"] = getattr(
                                    conf.rcl, "clear_store", False
                                )
                            elif conf.rcl.mode == 1:
                                for key in (
                                    "tools_to_craft",
                                    "increment_mode",
                                    "num_craft_batches",
                                ):
                                    rcl_params[key] = getattr(conf.rcl, key)
                        if not large_task_start_allowed():
                            break
                        self.MAA.append_task("Reclamation", rcl_params)
                    if not large_task_start_allowed():
                        self.maa_stop()
                        break
                    logger.info("启动", extra={"log_group": "maa-integration"})
                    large_task_started = True
                    self.MAA.start()
                    while self.MAA.running():
                        csleep(5)
                        if config.stop_mower.is_set():
                            raise MowerExit
                        self.report_maa_progress()
                        self.recog.update()
                        self.recog.save_screencap(None)
                        if config.stop_mower.is_set():
                            raise MowerExit
                        if (
                            deadline() - datetime.now() < timedelta(seconds=30)
                            or config.stop_maa.is_set()
                        ):
                            self.maa_stop()
                            large_task_interrupted = True
                            break
                    if config.stop_mower.is_set():
                        raise MowerExit
                    self.recog.reset_after_external_control()
                    more_copilot = (
                        copilot_token is not None
                        and copilot_token
                        == getattr(self, "_completed_copilot_attempt", None)
                    )
                    more_sss = (
                        sss_run is not None
                        and (sss_run["next"], sss_run["completed"])
                        != (sss_index, completed_before)
                        and not sss_run["failed"]
                        and sss_run["next"] < len(conf.sss.scripts)
                    )
                    if (
                        (more_copilot or more_sss)
                        and not config.stop_maa.is_set()
                        and not config.stop_mower.is_set()
                        and not large_task_interrupted
                        and deadline() - datetime.now() > timedelta(seconds=30)
                    ):
                        continue
                    break

                if refresh_deferred:
                    return False

            elif not outer_idle_loop:
                if selected_long == "ra":
                    self.back_to_index()
                    ra_solver = ReclamationAlgorithm(self.device, self.recog)
                    try:
                        ra_solver.run(deadline() - datetime.now())
                    finally:
                        resume_dorm_releases(self)
                elif selected_long == "sf":
                    self.back_to_index()
                    sf_solver = SecretFront(self.device, self.recog)
                    try:
                        sf_solver.run(deadline() - datetime.now())
                    finally:
                        resume_dorm_releases(self)

            if not manual and (refresh := self._maa_refresh_deadline()) is not None:
                defer_refresh(refresh)
            self.release_maa()
        except MowerExit:
            maa_control.stop_for_mower_exit(self, large_task_started, shop_started)
            raise
        except (DeviceRecoveryError, SharedADBError):
            try:
                if getattr(self, "MAA", None) is not None:
                    self.maa_stop()
                    logger.info("停止MAA", extra={"log_group": "maa-integration"})
            finally:
                self.release_maa()
            raise
        except Exception as e:
            if sss_run is not None:
                sss_run["failed"] = True
                try:
                    save_maa_sss_progress(sss_run)
                except Exception:
                    logger.exception(
                        "保存 MAA 保全派驻进度失败",
                        extra={"log_group": "maa-integration"},
                    )
            if copilot_token is not None:
                try:
                    self._finish_copilot_item(
                        copilot_run, copilot_token, "failed", paradox=paradox
                    )
                except Exception:
                    logger.exception(
                        "保存 MAA 自动战斗作业进度失败",
                        extra={"log_group": "maa-integration"},
                    )
            save_exception(e)
            logger.exception(e, extra={"log_group": "maa-integration"})
            if getattr(self, "MAA", None) is not None:
                try:
                    self.MAA.stop()
                except (MowerExit, DeviceRecoveryError, SharedADBError):
                    raise
                except Exception:
                    logger.exception(
                        "MAA 异常后的任务清理失败，保留原始调用错误",
                        extra={"log_group": "maa-integration"},
                    )
            self.release_maa()
            battle_inventory_active.clear()
            send_message(str(e), "MAA 调用出错", level="ERROR")
            if manual:
                raise
            if large_task_started:
                resume_dorm_releases(self)
                large_task_started = False
            running_long_task = False
            self.recog.last_scene = None
        else:
            battle_inventory_active.clear()
            if large_task_started:
                resume_dorm_releases(self)
                large_task_started = False
        finally:
            if large_task_started:
                resume_dorm_releases(self)
            self.release_maa()
            battle_inventory_active.clear()
        return True

    def skland_plan_solver(self):
        today = get_server_time().date()
        solver = None
        try:
            solver = SKLand()
            completed = solver.start()
        except MowerExit:
            raise
        except Exception as e:
            secrets = getattr(solver, "_log_secrets", ()) if solver else ()
            message = (
                f"森空岛签到失败（{type(e).__name__}）："
                f"{redact_signing_text(e, *secrets)}"
            )
            save_log(message, level="ERROR")
            logger.error(
                message,
                extra={"log_group": "local-operation", "archive_screenshots": False},
            )
            send_message(message, subject="森空岛签到失败", level="ERROR")
            completed = False
        if completed is None:
            return False
        self.daily_skland_attempt = today
        if completed:
            self.daily_skland = today
        save_current_state()
        return completed

    def recruit_plan_solver(self):
        if self.last_execution[
            "recruit"
        ] is None or datetime.now() > self.last_execution["recruit"] + timedelta(
            hours=config.conf.recruit_gap
        ):
            logger.info("开始定时公开招募", extra={"log_group": "recruitment"})
            RecruitSolver(self.device, self.recog).run()

            self.last_execution["recruit"] = datetime.now()
            logger.info(
                f"下一次公开招募执行时间在{config.conf.recruit_gap}小时之后",
                extra={"log_group": "recruitment"},
            )

    def apply_maa_stage_inventory_rules(
        self, stages, *, fallback_order=None
    ) -> StagePlan:
        conf = config.conf
        original = list(stages)
        if not conf.maa_stage_inventory_enable:
            return StagePlan(original)

        from arknights_mower.utils.maa_stage_inventory import (
            default_materials_for_stage,
            load_inventory_snapshot,
            reached_stage_limit_materials,
            select_stages_by_inventory,
        )

        if not conf.maa_stage_limit_rules and not conf.maa_stage_ratio_rules:
            return StagePlan(select_stages_by_inventory(original)["stages"])

        inventory, updated_at = load_inventory_snapshot()
        selection = select_stages_by_inventory(
            original,
            limit_rules=conf.maa_stage_limit_rules,
            ratio_rules=conf.maa_stage_ratio_rules,
            inventory=inventory,
            fallback_order=fallback_order,
        )
        if selection["limit_fallback"]:
            logger.info(
                "所有关卡均已达到库存上限，本轮按原计划顺序刷取",
                extra={"log_group": "weekly-plan-editor"},
            )
        for stage in selection["limit_skipped"]:
            materials = reached_stage_limit_materials(
                stage, conf.maa_stage_limit_rules, inventory
            )
            stage_metadata = next(
                (item for item in stage_data_full if item.get("id") == stage), None
            )
            drops = [
                item["name"]
                for item in default_materials_for_stage(stage, stage_metadata)
                if item["name"] != item["id"]
            ]
            logger.info(
                "%s库存已达到设定上限，本轮跳过%s",
                "、".join(materials) or "对应材料",
                stage,
                extra={
                    "log_group": "weekly-plan-editor",
                    "log_event": {
                        "type": "stage-inventory-limit",
                        "stage": {"code": stage, "drops": drops},
                    },
                },
            )
        for decision in selection["ratio_decisions"]:
            logger.debug(
                "库存比例选关 | rule=%s | selected=%s | candidates=%s",
                decision["name"],
                decision["selected"],
                decision["candidates"],
                extra={"log_group": "weekly-plan-editor"},
            )
            ratios = [item["ratio"] for item in decision["candidates"]]
            ratio_text = ":".join(
                str(int(value)) if value.is_integer() else str(value)
                for value in ratios
            )
            rule = (
                f"比例规则「{decision['name']}」"
                if decision["name"].strip()
                else "比例规则"
            )
            comparison = (
                f"相同（{ratio_text}）"
                if all(value == ratios[0] for value in ratios)
                else f"为 {ratio_text}"
            )
            stage = decision["selected"]
            stage_metadata = next(
                (item for item in stage_data_full if item.get("id") == stage), None
            )
            drops = [
                item["name"]
                for item in default_materials_for_stage(stage, stage_metadata)
                if item["name"] != item["id"]
            ]
            logger.info(
                f"{rule}的刷取比例{comparison}，优先刷取库存相对不足的材料，本轮选择 {stage}",
                extra={
                    "log_group": "weekly-plan-editor",
                    "log_event": {
                        "type": "stage-inventory-ratio",
                        "stage": {"code": stage, "drops": drops},
                    },
                },
            )
        logger.debug(
            "库存选关完成 | snapshot=%s | original=%s | selected=%s",
            updated_at,
            original,
            selection["stages"],
            extra={"log_group": "weekly-plan-editor"},
        )
        self._log_stage_inventory_plan(selection["stages"])
        return StagePlan(
            selection["stages"], limit_fallback=selection["limit_fallback"]
        )

    @staticmethod
    def _log_stage_inventory_plan(stages):
        """按实际结果显示刷取顺序，特殊关卡只转换名称，不虚构固定掉落。"""
        from arknights_mower.utils.maa_stage_inventory import (
            default_materials_for_stage,
        )

        aliases = {"Annihilation": "当期剿灭", "": "上次作战"}
        entries = []
        for stage in stages:
            stage_metadata = next(
                (item for item in stage_data_full if item.get("id") == stage), None
            )
            drops = (
                []
                if stage in aliases
                else [
                    item["name"]
                    for item in default_materials_for_stage(stage, stage_metadata)
                    if item["name"] != item["id"]
                ]
            )
            entries.append(
                {"code": stage, "label": aliases.get(stage, stage), "drops": drops}
            )
        message = (
            "接下来计划依次刷取" + " → ".join(item["label"] for item in entries)
            if entries
            else "当前没有待刷关卡"
        )
        logger.info(
            message,
            extra={
                "log_group": "weekly-plan-editor",
                "log_event": {"type": "stage-inventory-plan", "stages": entries},
            },
        )

    def mower_stage_plan(
        self,
        excluded_stages=(),
        attempted_growth=(),
        *,
        initial_plan: StagePlan | None = None,
        skipped_annihilation=False,
    ) -> StagePlan:
        from arknights_mower.utils.config_backup import backup_lock
        from arknights_mower.utils.growth_farming import active_chip_farming_target

        with backup_lock:
            settings = self.maybe_switch_expired_activity_plan()
            weekday = get_server_weekday()
            plan = config.conf.maa_weekly_plan[weekday]
        growth = None
        if settings and type(settings.filter_by_availability) is bool:
            growth = active_chip_farming_target(
                plan.weekday, settings.filter_by_availability
            )
        if growth and growth.rules:
            stages = [
                stage
                for stage in growth.rules
                if (growth.char_id, stage) not in attempted_growth
            ]
            if stages:
                if (
                    "Annihilation" in plan.stage
                    and "Annihilation" not in excluded_stages
                ):
                    stages.insert(0, "Annihilation")
                return StagePlan(stages, growth=growth)
        excluded = set(excluded_stages) | {stage for _, stage in attempted_growth}
        stages = [
            stage.strip()
            for stage in plan.stage
            if isinstance(stage, str)
            and stage.strip()
            and stage.strip() not in excluded
        ]
        source = (settings.key if settings else None, weekday)
        fallback_order = None if initial_plan is None and not excluded else ()
        if initial_plan is not None and initial_plan.fallback_source == source:
            if not stages:
                return StagePlan([])
            if initial_plan.limit_fallback:
                remaining = [stage for stage in initial_plan.stages if stage in stages]
                if remaining:
                    return replace(initial_plan, stages=remaining)
            elif skipped_annihilation:
                fallback_order = initial_plan.after_annihilation
        selection = self.apply_maa_stage_inventory_rules(
            stages, fallback_order=fallback_order
        )
        if selection.limit_fallback:
            return replace(selection, fallback_source=source)
        if initial_plan is None and selection.stages == ["Annihilation"]:
            return replace(
                selection,
                fallback_source=source,
                after_annihilation=tuple(
                    stage for stage in stages if stage != "Annihilation"
                ),
            )
        return selection

    def mower_stage_ap_cost(self, stage_id: str) -> int | None:
        stage_meta = next(
            (item for item in stage_data_full if item.get("id") == stage_id),
            None,
        )
        if stage_meta is None:
            return self._ap_fallback_or_none()
        ap_cost = stage_meta.get("apCost")
        if not isinstance(ap_cost, int) or ap_cost <= 0:
            return self._ap_fallback_or_none()
        return ap_cost

    def _ap_fallback_or_none(self) -> int | None:
        from arknights_mower.utils.config import conf

        fallback = conf.ap_fallback
        if isinstance(fallback, int) and fallback > 0:
            return fallback
        return None

    def clear_local_operation_followups(self):
        existing_count = sum(
            1 for task in self.tasks if task.meta_data == FOLLOWUP_TASK_META
        )
        self.tasks = [
            task for task in self.tasks if task.meta_data != FOLLOWUP_TASK_META
        ]
        self.local_operation_followup_time = None
        if existing_count:
            logger.debug(
                "clear local operation follow-up tasks | count=%s",
                existing_count,
                extra={"log_group": "local-operation"},
            )

    def upsert_local_operation_followup(self, run_at: datetime | None):
        self.clear_local_operation_followups()
        if run_at is None:
            logger.debug(
                "skip local operation follow-up insert because run_at is empty",
                extra={"log_group": "local-operation"},
            )
            return
        self.tasks.append(SchedulerTask(time=run_at, meta_data=FOLLOWUP_TASK_META))
        self.tasks.sort(
            key=lambda task: (bool(getattr(task, "execution_failure", None)), task.time)
        )
        self.local_operation_followup_time = run_at
        logger.debug(
            "schedule local operation follow-up task | run_at=%s",
            run_at.strftime("%Y-%m-%d %H:%M:%S"),
            extra={"log_group": "local-operation"},
        )

    def get_local_operation_stage_target(
        self,
        stage: str,
        simulated_current_ap: int | None,
        threshold_control_failed: bool,
        threshold: int,
        maa_gap: float,
    ):
        ap_cost = self.mower_stage_ap_cost(stage)
        projection = None
        if threshold_control_failed:
            target_total_runs = get_stage_drain_runs_total(
                simulated_current_ap,
                ap_cost,
            )
        else:
            target_total_runs, projection = get_required_runs_total(
                simulated_current_ap,
                threshold,
                maa_gap,
                ap_cost,
            )
        return ap_cost, target_total_runs, projection

    def report_annihilation_agency_locked(self):
        subject = "剿灭代理指挥未解锁"
        body = (
            "本次刷理智跳过了剿灭，继续后面的关卡。"
            "请检查是否已在不使用助战干员的情况下手动通关当期剿灭并达到 400 击杀；"
            "解锁代理指挥后，下次刷理智会自动代理剿灭。"
        )
        today = get_server_time().date()
        if self.annihilation_lock_mail_day == today:
            # 同一游戏日只发一封邮件、归档一次截图，之后每次跳过只写日志。
            logger.error(
                "%s：%s",
                subject,
                body,
                extra={"log_group": "local-operation", "archive_screenshots": False},
            )
            return
        self.annihilation_lock_mail_day = today
        send_message(
            body,
            subject,
            level="ERROR",
            archive_screenshots=True,
            screenshot_source=getattr(self, "device", None),
        )
        try:
            save_current_state()
        except Exception as exc:
            if is_memory_error(exc):
                raise
            logger.warning(
                "未能保存剿灭代理指挥提醒日期：%s",
                exc,
                extra={"log_group": "local-operation"},
            )

    @observed_activity("stage-plan", "mower", stopped_exceptions=(MowerExit,))
    def run_local_operation_stage(
        self,
        stage: str,
        next_task_time: datetime,
        simulated_current_ap: int | None,
        ap_cost: int | None,
        target_total_runs: int | None,
        mode: str,
        threshold: int | None = None,
        inventory_limit_rules=None,
    ):
        remaining_runs = target_total_runs
        executed_any = False
        executed_runs = 0
        observe_activity(self, "stage-plan", "mower", "running", stage=stage)

        while True:
            if next_task_time - datetime.now() < timedelta(minutes=5):
                observe_activity(
                    self,
                    "stage-plan",
                    "mower",
                    "checked",
                    stage=stage,
                    executed_runs=executed_runs,
                    reason="stopped_by_deadline",
                )
                logger.info(
                    "离下一个任务开始不到 5 分钟，结束本次刷关",
                    extra={"log_group": "local-operation"},
                )
                return {
                    "simulated_current_ap": simulated_current_ap,
                    "executed_any": executed_any,
                    "should_break": True,
                }
            if remaining_runs is not None and remaining_runs <= 0:
                observe_activity(
                    self,
                    "stage-plan",
                    "mower",
                    "checked",
                    stage=stage,
                    executed_runs=executed_runs,
                    reason="target_reached",
                )
                logger.debug(
                    "local operation stage completed | stage=%s | mode=%s",
                    stage,
                    mode,
                    extra={"log_group": "local-operation"},
                )
                return {
                    "simulated_current_ap": simulated_current_ap,
                    "executed_any": executed_any,
                    "should_break": False,
                }

            if remaining_runs is not None:
                logger.info(
                    "前往 %s，计划打 %s 次",
                    stage,
                    remaining_runs,
                    extra={"log_group": "local-operation"},
                )
            else:
                logger.info(
                    "前往 %s，打一轮", stage, extra={"log_group": "local-operation"}
                )
            logger.debug(
                "start navigation before operation | stage=%s | mode=%s | simulated_current_ap=%s | ap_cost=%s | remaining_runs=%s",
                stage,
                mode,
                simulated_current_ap,
                ap_cost,
                remaining_runs,
                extra={"log_group": "local-operation"},
            )
            observe_activity(
                self,
                "stage-plan",
                "mower",
                "running",
                stage=stage,
                executed_runs=executed_runs,
            )
            if not NavigationSolver(self.device, self.recog).run(stage):
                observe_activity(
                    self,
                    "stage-plan",
                    "mower",
                    "incomplete",
                    stage=stage,
                    executed_runs=executed_runs,
                    reason="navigation",
                )
                logger.warning(
                    "导航到 %s 失败，跳过这一关",
                    stage,
                    extra={"log_group": "local-operation"},
                )
                return {
                    "simulated_current_ap": simulated_current_ap,
                    "executed_any": executed_any,
                    "should_break": False,
                }

            logger.debug(
                "navigation succeeded, start operation | stage=%s | mode=%s | target_total_runs=%s",
                stage,
                mode,
                remaining_runs,
                extra={"log_group": "local-operation"},
            )
            result = OperationSolver(self.device, self.recog).run(
                next_task_time=next_task_time,
                stage_id=stage,
                target_total_runs=remaining_runs,
                simulated_current_ap=simulated_current_ap,
                ap_cost=ap_cost,
                sanity_threshold=threshold,
                inventory_limit_rules=inventory_limit_rules,
            )
            executed_runs += result["executed_runs"]
            reason = next(
                (
                    flag
                    for flag in (
                        "inventory_unconfirmed",
                        "annihilation_agency_locked",
                        "annihilation_reward_full",
                        "sanity_drain",
                        "stopped_by_deadline",
                        "stopped_by_inventory",
                    )
                    if result.get(flag)
                ),
                "returned",
            )
            observe_activity(
                self,
                "stage-plan",
                "mower",
                "incomplete" if result.get("inventory_unconfirmed") else "checked",
                stage=stage,
                executed_runs=executed_runs,
                reason=reason,
            )
            if result.get("annihilation_reward_full") or result.get(
                "annihilation_agency_locked"
            ):
                observe_activity(
                    self,
                    "annihilation",
                    "mower",
                    "agency_locked"
                    if result.get("annihilation_agency_locked")
                    else "reward_full",
                    stage=stage,
                )
            elif stage == "Annihilation" and result["executed_runs"] > 0:
                observe_activity(
                    self,
                    "annihilation",
                    "mower",
                    "completed",
                    stage=stage,
                    executed_runs=executed_runs,
                )
            logger.debug(
                "local operation stage result | stage=%s | mode=%s | result=%s",
                stage,
                mode,
                result,
                extra={"log_group": "local-operation"},
            )

            simulated_current_ap = (
                simulated_current_ap
                if result["simulated_current_ap"] is None
                else result["simulated_current_ap"]
            )
            if result["executed_runs"] > 0:
                executed_any = True
            if result.get("inventory_unconfirmed", False):
                return {
                    "simulated_current_ap": simulated_current_ap,
                    "executed_any": executed_any,
                    "should_break": True,
                    "inventory_unconfirmed": True,
                }
            locked = result.get("annihilation_agency_locked", False)
            if locked or result.get("annihilation_reward_full", False):
                # A full weekly reward or locked Proxy Command ends only this stage,
                # before any battle, so later stages in this dispatch can still run.
                if locked:
                    self.report_annihilation_agency_locked()
                return {
                    "simulated_current_ap": simulated_current_ap,
                    "executed_any": executed_any,
                    "should_break": False,
                    "annihilation_skipped": True,
                }
            if result["sanity_drain"] or result["stopped_by_deadline"]:
                logger.debug(
                    "stop local operation stage loop | stage=%s | mode=%s | sanity_drain=%s | stopped_by_deadline=%s",
                    stage,
                    mode,
                    result["sanity_drain"],
                    result["stopped_by_deadline"],
                    extra={"log_group": "local-operation"},
                )
                return {
                    "simulated_current_ap": simulated_current_ap,
                    "executed_any": executed_any,
                    "should_break": True,
                }
            if result.get("stopped_by_inventory", False):
                logger.info(
                    "库存达到上限，结束当前本地刷关: %s",
                    stage,
                    extra={"log_group": "local-operation"},
                )
                return {
                    "simulated_current_ap": simulated_current_ap,
                    "executed_any": executed_any,
                    "should_break": False,
                }
            if remaining_runs is None:
                return {
                    "simulated_current_ap": simulated_current_ap,
                    "executed_any": executed_any,
                    "should_break": False,
                }

            next_remaining_runs = result["remaining_runs"]
            if next_remaining_runs is None or next_remaining_runs <= 0:
                return {
                    "simulated_current_ap": simulated_current_ap,
                    "executed_any": executed_any,
                    "should_break": False,
                }
            if result["executed_runs"] <= 0:
                logger.warning(
                    "跳过 %s 剩下的 %s 次作战",
                    stage,
                    next_remaining_runs,
                    extra={"log_group": "local-operation"},
                )
                return {
                    "simulated_current_ap": simulated_current_ap,
                    "executed_any": executed_any,
                    "should_break": False,
                }

            remaining_runs = next_remaining_runs
            if remaining_runs is not None:
                logger.info(
                    "重新前往 %s，还要打 %s 次",
                    stage,
                    remaining_runs,
                    extra={"log_group": "local-operation"},
                )
            else:
                logger.info(
                    "重新前往 %s，打一轮", stage, extra={"log_group": "local-operation"}
                )
            logger.debug(
                "local operation stage has remaining runs, rerun after renavigation | stage=%s | mode=%s | remaining_runs=%s | simulated_current_ap=%s",
                stage,
                mode,
                remaining_runs,
                simulated_current_ap,
                extra={"log_group": "local-operation"},
            )

    def mower_plan_solver(self, one_time=False, *, manual=False):
        return run_local_operation(self, one_time=one_time, manual=manual)

    def mail_plan_solver(self):
        if config.conf.check_mail_enable:
            MailSolver(self.device, self.recog).run()
        return True

    def event_sign_in_plan_solver(self):
        if not config.conf.event_sign_in_enable:
            if self.daily_event_sign_in_attempt is not None:
                self.daily_event_sign_in_attempt = None
                save_current_state()
            return False
        today = get_server_time().date()
        if self.daily_event_sign_in >= today:
            return False

        from arknights_mower.solvers.event_sign_in import EventSignInSolver

        completed = EventSignInSolver(self.device, self.recog).run()
        self.daily_event_sign_in_attempt = today
        if completed:
            self.daily_event_sign_in = today
        save_current_state()
        return completed

    def report_plan_solver(self):
        if config.conf.report_enable:
            return ReportSolver(self.device, self.recog).run()

    def visit_friend_plan_solver(self):
        if config.conf.visit_friend_enable and config.conf.visit_friend_mode == "mower":
            if self._clue_credit_enabled():
                if config.stop_mower.is_set():
                    raise MowerExit
                solver = CreditSolver(self.device, self.recog)
                visit_day = get_server_time().date()
                try:
                    return solver.run()
                finally:
                    # 只记录实际执行过的游戏日；保留原返回值、异常及重试行为。
                    self.daily_visit_friend_attempt = visit_day
                    try:
                        save_current_state()
                    except Exception:
                        logger.exception(
                            "保存访友尝试日期失败",
                            extra={"log_group": "local-operation"},
                        )
            return CreditSolver(self.device, self.recog).run()

    def sign_in_plan_solver(self):
        if not config.conf.sign_in.enable:
            return
        try:
            import sign_in

            sign_in_solver = sign_in.SignInSolver(self.device, self.recog)
            return sign_in_solver.run()
        except MowerExit:
            raise
        except Exception as e:
            save_exception(e)
            logger.exception(e, extra={"log_group": "local-operation"})
            return True

    @observed_activity("depot", "mower", stopped_exceptions=(MowerExit,))
    def 仓库扫描(self):
        from arknights_mower.utils.depot import restore_cached_inventory

        parent = {"type": "depot-scan", "id": uuid4().hex}

        def log_status(status, *, phase="updated"):
            summary = f"仓库扫描 · {status}"
            logger.info(
                summary,
                extra={
                    "log_group": "depot-recognition",
                    "log_event": {
                        **parent,
                        "phase": phase,
                        "anchor": phase == "started",
                        "summary": summary,
                    },
                    "log_parent": None,
                },
            )

        def keep_cached_inventory():
            observe_activity(self, "depot", "mower", "incomplete", reason="cloud_sync")
            logger.warning(
                "森空岛同步未成功，跳过本次仓库扫描",
                extra={"log_group": "depot-recognition"},
            )
            restore_cached_inventory()
            log_status("森空岛库存同步失败", phase="failed")
            return False

        log_status("正在同步森空岛库存", phase="started")
        try:
            with log_parent_context(parent):
                try:
                    synchronized = cultivateDepotSolver().start(force_inventory=True)
                except (MowerExit, DeviceRecoveryError, SharedADBError):
                    raise
                except Exception as error:
                    logger.debug("森空岛库存同步异常（%s）", type(error).__name__)
                    synchronized = False
                if not synchronized:
                    return keep_cached_inventory()
                log_status("正在进入游戏内仓库")
                scanner = DepotSolver(self.device, self.recog)
                if not scanner.run(report_progress=log_status):
                    observe_activity(
                        self, "depot", "mower", "incomplete", reason="scan_unconfirmed"
                    )
                    log_status("扫描结果未确认", phase="failed")
                    return False
                item_count = len(scanner.结果字典)
        except MowerExit:
            log_status("已停止扫描", phase="stopped")
            raise
        except (DeviceRecoveryError, SharedADBError):
            log_status("设备异常，扫描中断", phase="failed")
            raise
        except Exception as e:
            observe_activity(self, "depot", "mower", "error", reason="exception")
            save_exception(e)
            logger.exception(
                "仓库扫描失败：%s",
                e,
                extra={"log_group": "depot-recognition", "log_parent": parent},
            )
            log_status("扫描未完成", phase="failed")
            return False
        log_status(
            f"已更新库存，识别 {item_count} 种物品"
            if item_count
            else "已更新库存，无需额外数量扫描",
            phase="completed",
        )
        self._auto_schedule_mastery_after_scan()
        observe_activity(self, "depot", "mower", "completed")
        return True

    def _auto_schedule_mastery_after_scan(self):
        try:
            from arknights_mower.utils.mastery_db import retry_failed_plans

            retried = retry_failed_plans()
            if retried > 0:
                logger.info(
                    f"仓库扫描: 已重置 {retried} 个失败的专精计划为待执行",
                    extra={"log_group": "growth-planning"},
                )

            from arknights_mower.utils.mastery_recommendation import (
                auto_schedule_mastery_tasks,
            )

            res = auto_schedule_mastery_tasks()
            logger.debug(
                "仓库扫描: 专精调度完毕, "
                f"scheduled={len(res.get('scheduled', []))}, "
                f"skipped={len(res.get('skipped', []))}",
                extra={"log_group": "growth-planning"},
            )

            # 扫描确认材料后，复用单个开始任务的派发入口。
            if config.conf.mastery_enabled:
                self._dispatch_scan_start_tasks(res.get("scheduled", []))

            from arknights_mower.utils.workshop_automation import update_workshop_config

            update_workshop_config()
        except Exception as e:
            logger.exception(
                f"自动安排专精/合成配置失败: {e}",
                extra={"log_group": "growth-planning", "archive_screenshots": False},
            )

    def _dispatch_scan_start_tasks(self, scheduled):
        """训练室没有训练或专精任务时，仅派发首个材料就绪的待执行计划。

        候选由 auto_schedule_mastery_tasks 核算，计划按 priority、id 选择。
        已有安排中、训练中、待收取的计划或已观测的占用均阻止新开始任务；
        跳过已观测保护不允许的干员，重复触发保留已排任务及时间。
        材料等待计划仍优先于其他待执行计划。
        """
        if not scheduled or not config.conf.mastery_enabled:
            return
        from arknights_mower.solvers.mastery_reader import (
            _notify_protected,
            _protected_trainee_matches,
            _schedule_scan_start,
        )
        from arknights_mower.utils.mastery_db import (
            get_all_plans,
            get_material_waiting_plan,
        )

        plans = get_all_plans()  # 非终态，按 priority, id 排序
        if any(
            plan["status"] in ("arranging", "training", "waiting_collect")
            for plan in plans
        ):
            return
        room = getattr(self, "train_room_state", None)
        if getattr(room, "state", None) in (
            "training",
            "waiting_collect",
        ) and not getattr(room, "collected", False):
            return
        current = getattr(self, "task", None)
        waiting_starts = {
            str(task.mastery_mood_wait["plan_id"])
            for task in getattr(self, "tasks", [])
            if task.type == TaskTypes.SKILL_UPGRADE
            and getattr(task, "execution_failure", None)
            and getattr(task, "mastery_mood_wait", None)
        }
        waiting_starts.update(
            str(task.plan_key)
            for task in getattr(self, "tasks", [])
            if task.type == TaskTypes.SKILL_UPGRADE
            and getattr(task, "execution_failure", None)
            and getattr(task, "mastery_trainee_wait", None)
        )
        if any(
            task is not current
            and task.type in (TaskTypes.SKILL_UPGRADE, TaskTypes.SWAP_SUPPORT)
            and not (
                task.type == TaskTypes.SKILL_UPGRADE
                and getattr(task, "execution_failure", None)
                and (
                    getattr(task, "mastery_mood_wait", None)
                    or getattr(task, "mastery_trainee_wait", None)
                )
            )
            for task in getattr(self, "tasks", [])
        ):
            return

        confirmed = {
            (entry.get("char_id"), entry.get("skill_index")): entry
            for entry in scheduled
        }
        waiting = get_material_waiting_plan(plans)
        if waiting is not None:
            plans = [waiting]
        protection_notified = False
        for plan in plans:
            if plan["status"] != "idle" or str(plan["id"]) in waiting_starts:
                continue
            key = (plan["char_id"], plan["skill_index"])
            entry = confirmed.get(key)
            if entry is None:
                continue
            if getattr(
                room, "protected", False
            ) is True and not _protected_trainee_matches(plan, room):
                if not protection_notified:
                    _notify_protected(self, room)
                    protection_notified = True
                continue
            step_level = entry.get("current_level", 0) + 1
            _schedule_scan_start(self, plan, step_level=step_level)
            logger.info(
                "已为 1 个材料足够的空闲专精计划安排开始训练",
                extra={"log_group": "growth-planning"},
            )
            return

    def _sync_idle_device(self):
        """接收空闲生命周期操作后设备控制持有的设备对象。"""
        if control := getattr(self.device, "session_control", None):
            device = control.start().unwrap()
            self.device = device
            self.recog.device = device

    def _stop_after_round(self, body=""):
        if not round_stop.finish_if_requested():
            return
        message = "本轮任务结束，已按要求停止"
        logger.info(message)
        try:
            if body:
                stopped_body = (
                    f"<p>以下是停止前尚未执行的任务，重新启动前不会自动执行。</p>{body}"
                )
                send_message(stopped_body, message, body_is_html=True)
            else:
                send_message(message, message)
        except Exception:
            logger.exception("发送本轮结束停止通知失败")
        raise MowerExit

    def _idle_sleep(
        self,
        remaining_time,
        allow_wakeup=True,
        *,
        round_end=False,
        cancelled=None,
        next_task_time=None,
    ):
        """等待任务并统一维护 `sleeping` 与连续场景观测边界。

        普通等待响应调度器唤醒；维护等待响应停止或当前暂停的明确取消。
        长时间等待开始前释放缓存画面和本地 OCR 模型。
        成功恢复时清理标准画面帧、场景和计时；设备恢复失败时保留待完成的识别复位。
        主循环成功恢复设备后完成复位；取消与错误始终复位 `sleeping`。
        """
        restoration_failures = (
            self._run_order_restoration_failures()
            if allow_wakeup and remaining_time > 0
            else None
        )
        emergency_checkpoint = (
            self._emergency_continuation_checkpoint()
            if allow_wakeup and remaining_time > 0
            else None
        )
        release_idle_memory = remaining_time > _LONG_IDLE_SECONDS
        self.sleeping = True
        try:
            end_time = datetime.now() + timedelta(seconds=remaining_time)
            while True:
                if datetime.now() >= end_time:
                    if next_task_time is None or automatic_long_tasks_enabled(
                        config.conf
                    ):
                        break
                    # 原大型任务时段已停用，继续等到队列中的任务到期。
                    end_time = next_task_time
                    next_task_time = None
                    continue
                if config.software_update_shutdown_requested():
                    config.stop_mower.set()
                    raise MowerExit
                if cancelled is not None and cancelled():
                    break
                if round_end:
                    self._stop_after_round()
                refresh_resource_at_boundary()
                if allow_wakeup and config.wake_scheduler.is_set():
                    config.wake_scheduler.clear()
                    break
                if release_idle_memory and not config.stop_mower.is_set():
                    self.recog.release_frame()
                    rapidocr.release_idle_local_model()
                    release_idle_memory = False
                csleep(min(1, (end_time - datetime.now()).total_seconds()))
            if config.software_update_shutdown_requested():
                config.stop_mower.set()
            if config.stop_mower.is_set():
                raise MowerExit
            if round_end:
                self._stop_after_round()
            self._idle_observation_pending = True
            if restoration_failures is not None:
                self._idle_run_order_restoration_failures = restoration_failures
            if emergency_checkpoint is not None:
                self._idle_emergency_checkpoint = emergency_checkpoint
            refresh_resource_at_boundary()
            if allow_wakeup and config.maintenance_recheck.is_set():
                # 先交回主循环检查维护，保留关闭标记和待恢复的观察责任。
                config.wake_scheduler.clear()
                return
            if (
                config.conf.close_simulator_when_idle
                and self._simulator_closed_for_idle
            ):
                logger.info("休眠结束，启动自动关闭的模拟器")
                if not restart_simulator(stop=False, start=True):
                    raise ConnectionError("休眠结束后模拟器启动失败")
                # 启动成功即结束本轮的主动启动，后续连接故障交由正常重连恢复。
                self._simulator_closed_for_idle = False
                self._sync_idle_device()
                self.device.reconnect()
            BaseSchedulerSolver._complete_idle_observation(self)
        except MowerExit:
            self.__dict__.pop("_idle_run_order_restoration_failures", None)
            self.__dict__.pop("_idle_emergency_checkpoint", None)
            raise
        finally:
            self.sleeping = False

    def _complete_idle_observation(self):
        """画面成功复位后，完成原有正常等待的补充观察责任。"""
        self.recog.reset_after_external_control()
        failures = self.__dict__.pop("_idle_run_order_restoration_failures", None)
        if failures is not None:
            self._request_run_order_restoration_observations(failures)
        checkpoint = self.__dict__.pop("_idle_emergency_checkpoint", None)
        if checkpoint is not None:
            self._request_emergency_continuation_observation(checkpoint)
        self._idle_observation_pending = False

    def _refresh_workshop_inventory(self):
        """Reconcile committed drops after external control and before idle sleep."""
        from arknights_mower.utils.workshop_automation import (
            refresh_workshop_after_inventory_change,
        )

        if (
            not workshop_inventory_changed.is_set()
            or battle_inventory_active.is_set()
            or config.stop_mower.is_set()
            or getattr(self, "MAA", None) is not None
            or getattr(self, "op_data", None) is None
            or any(
                getattr(task, "emergency_staffing", False)
                for task in task_view(self.tasks, TaskScope.DISPATCH, self.op_data)
            )
            or any(task.type == TaskTypes.WORKSHOP and task.plan for task in self.tasks)
        ):
            return
        if not refresh_workshop_after_inventory_change():
            return
        if not self.find_next_task(datetime.now() + timedelta(minutes=5)):
            self._read_missing_calculated_moods()
            self._read_missing_workshop_moods()
            try_workshop_tasks(self.op_data, self.tasks)
            self._schedule_tasks()

    def rest_until_next_task(self, *, window_observed_at=None):
        """完成本轮任务后，休息到下个可派发任务或大型任务时段开始。

        发休息通知、累计任务计数、并真正睡到下个任务。
        maa_plan_solver / mower_plan_solver / __main__ 主循环此前各自复制了
        一份几乎相同的实现，其中两份漏掉了 `sleeping`，正是 /status 卡在
        working 的根因。现在全部收口到这里，只有 `_idle_sleep` 一个状态写入点。
        """
        if config.maintenance_recheck.is_set():
            first = self.find_next_task()
            if first is None or first.time > datetime.now():
                self._stop_after_round()
            return
        opening_before_cleanup = None
        if config.conf.maa_rg_enable:
            _, opening_before_cleanup = long_task_window(
                config.conf, window_observed_at or datetime.now()
            )
        from arknights_mower.solvers.mastery_reader import (
            discard_completed_mastery_tasks,
        )

        discard_completed_mastery_tasks(self)
        from arknights_mower.solvers.growth import run_growth

        run_growth(self)
        self._refresh_workshop_inventory()
        self._refresh_observed_recovery_tasks()
        if any(getattr(task, "execution_failure", None) for task in self.tasks):
            # 本轮末尾可能已有新观测，或刚完成最后一单；休眠前恢复派发责任。
            self._resume_failed_tasks()
            self._queue_missing_run_order_reads()
            self._schedule_tasks()
        self._schedule_maintenance_backup_check()
        # 保留任务的原时间不代表当前可执行；休眠预算沿用关键任务避让顺序。
        self._protect_priority_tasks()
        first = self.find_next_task()
        now = datetime.now()
        if first is None or (
            opening_before_cleanup is not None
            and automatic_long_tasks_enabled(config.conf)
            and opening_before_cleanup <= now
        ):
            self._stop_after_round()
            return
        wake_at = first.time
        if config.conf.maa_rg_enable:
            _, opening = long_task_window(config.conf, now)
            if opening is not None:
                wake_at = min(wake_at, opening)
        remaining_time = (wake_at - now).total_seconds()
        if remaining_time <= 0:
            return
        for pending in self.tasks:
            if failure := getattr(pending, "execution_failure", None):
                if failure.get("dependency", False):
                    continue
                logger.warning(
                    "未完成任务暂停派发：原时间=%s，任务=%s，原因=%s",
                    pending.time,
                    pending.display_name,
                    failure["reason"],
                )
        self.handle_idle_action(remaining_time)
        timezone_offset = config.conf.timezone_offset
        self.task_count += 1
        logger.info(f"第{self.task_count}次任务结束")
        body = task_template.render(
            tasks=[obj.format(timezone_offset) for obj in self.tasks],
            base_scheduler=self,
        )
        self._stop_after_round(body)
        window_opens_first = wake_at < first.time
        presentation = (
            {}
            if window_opens_first
            else build_task_presentation(first, getattr(self, "op_data", None))
        )
        forecast_now = datetime.now()
        display_remaining = max(0, (wake_at - forecast_now).total_seconds())
        next_time = wake_at.strftime(
            "%m-%d %H:%M:%S" if wake_at.date() != forecast_now.date() else "%H:%M:%S"
        )
        header = f"休息 {format_wait_duration(display_remaining)}，至 {next_time}"
        agents = []
        if window_opens_first:
            header += "，随后进入大型任务执行时段"
        elif presentation["title"]:
            header += f"，随后执行「{presentation['title']}」"
        if (
            not window_opens_first
            and first.type == TaskTypes.EXHAUST_OFF
            and not presentation["rooms"]
            and isinstance(first.meta_data, str)
            and first.meta_data
        ):
            agents = first.meta_data.split(",")
            header += "，目标干员：" + "、".join(
                f"[[operator:{name}]]" for name in agents
            )
        logger.info(
            header
            if window_opens_first
            else format_task_log_message(presentation, header),
            extra={
                "log_agents": agents,
                "log_task": {
                    **presentation,
                    "header": header,
                    "wait_seconds": display_remaining,
                },
            },
        )
        send_message(
            body,
            f"休息 {format_time(display_remaining)}，到{(wake_at + timedelta(hours=timezone_offset)).strftime('%H:%M:%S')}开始工作",
            body_is_html=True,
        )
        remaining_time = max(0, (wake_at - datetime.now()).total_seconds())
        if window_opens_first:
            self._idle_sleep(remaining_time, round_end=True, next_task_time=first.time)
        else:
            self._idle_sleep(remaining_time, round_end=True)
        if config.maintenance_recheck.is_set():
            return
        self.check_current_focus()

    def _get_idle_action(self, remaining_time=0):
        shared = (
            getattr(getattr(config.conf, "device", None), "mumu_app_index", None)
            is not None
        )
        if (
            not shared
            and config.conf.close_simulator_when_idle
            and remaining_time > _LONG_IDLE_SECONDS
        ):
            return "close"
        if config.conf.exit_game_when_idle and remaining_time > _LONG_IDLE_SECONDS:
            return "exit"
        if not shared and config.conf.return_home_when_idle:
            return "home"
        return "idle"

    def handle_idle_action(self, remaining_time=0):
        if getattr(self, "_simulator_closed_for_idle", False):
            return
        action = self._get_idle_action(remaining_time)
        if action == "close":
            if restart_simulator(start=False):
                self._simulator_closed_for_idle = True
            else:
                self._sync_idle_device()
                logger.warning(
                    "空闲关闭模拟器失败，继续等待；请检查所选实例和管理程序。"
                )
        elif action == "exit":
            self.device.exit()
        elif action == "home":
            self.device.return_home()
