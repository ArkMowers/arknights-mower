import copy
from dataclasses import replace
from datetime import datetime, timedelta

import cv2
import numpy as np

from arknights_mower.solvers.base_mixin import AgentSelectionNotReady
from arknights_mower.solvers.base_scheduler.arrangement import (
    RescueReleasePaddingUnavailable,
)
from arknights_mower.solvers.base_scheduler.operator_selection import _ArrangementFrame
from arknights_mower.solvers.base_scheduler.order_planning import (
    SELECTION_ENTRY_FAILURE,
)
from arknights_mower.solvers.staffing_overview import active_overview
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.dorm_candidates import (
    dorm_candidate_mood,
    dorm_candidates,
    dorm_task_reservations,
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
    dorm_departures_sampled,
)
from arknights_mower.utils.emergency_recovery import recovery_target_reached
from arknights_mower.utils.image import cropimg, loadres
from arknights_mower.utils.log import logger
from arknights_mower.utils.operation_timing import record_dorm_recovery
from arknights_mower.utils.operators import Operator
from arknights_mower.utils.recognize import RecognizeError, Recognizer
from arknights_mower.utils.resting_priority import (
    RestingTier,
    has_resting_mood,
    resting_mood,
    resting_tier,
)
from arknights_mower.utils.scheduler_task import TaskTypes
from arknights_mower.utils.task_presentation import (
    facility_label,
    format_task_log_message,
)


class DormSelectionMixin:
    """选择宿舍入住和离宿人选，核对床位、恢复目标及清退顺序。"""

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
        now = self._scheduler_now()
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
            read_task, read_started_at = self.task, self._scheduler_now()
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
