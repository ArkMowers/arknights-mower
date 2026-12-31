import copy

from arknights_mower.solvers.base_scheduler.arrangement import (
    GroupShiftBlocked,
    ProductSwitchDeferred,
    _assigned_operator_names,
    _merge_shift_transition,
)
from arknights_mower.solvers.record import save_current_state
from arknights_mower.utils.dorm_candidates import (
    dorm_task_reservations,
    retained_task_reservations,
)
from arknights_mower.utils.dorm_recovery import (
    continuing_roommate,
    has_pending_roommate_readback,
    keep_measured_dorm_swap,
    recovery_target,
)
from arknights_mower.utils.log import logger
from arknights_mower.utils.scheduler_task import TaskTypes, resolve_mastery_backup_tasks


class GroupShiftMixin:
    """核对整组上下班目标、前置换班和等待期间的预约。"""

    def _has_pending_exhausted_shift(self, candidates, *, request_names=None):
        """A concrete off-shift task covers every recovery-requiring member."""
        request_names = candidates if request_names is None else request_names
        members = [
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
        if not members:
            return False
        for task in [*self.tasks, *getattr(self, "waiting_group_shifts", ())]:
            if task.type != TaskTypes.SHIFT_OFF:
                continue
            resting = {
                name
                for room, names in task.plan.items()
                if room.startswith("dorm")
                for name in names
                if name not in ("", "Current", "Free")
            }
            working = {
                name
                for room, names in task.plan.items()
                if not room.startswith("dorm")
                for name in names
            }
            for member in members:
                if not member.is_resting():
                    continue
                target = task.plan.get(member.current_room)
                if target is None or (
                    member.current_index >= 0
                    and target[member.current_index : member.current_index + 1]
                    in (["Current"], [member.name])
                ):
                    resting.add(member.name)
            resting.difference_update(working)
            if all(member.name in resting for member in members):
                return True
        return False

    def _waiting_shift_reservations(
        self,
        *,
        returning_groups=(),
        returning_names=(),
        current_task=None,
        recovering_name=None,
    ):
        """等待任务保留目标，但不阻止其依赖组回班释放替班。"""
        names, slots = set(), set()
        for task in getattr(self, "waiting_group_shifts", ()):
            if task is current_task:
                continue
            if set(returning_groups).intersection(
                getattr(task, "group_shift_waiting", ())
            ):
                continue
            released = set()
            if not task.retains_execution and not any(
                getattr(task, flag, False)
                for flag in (
                    "mood_physical_started",
                    "derived_correction_started",
                    "group_shift_expected",
                    "product_shift_locked",
                )
            ):
                # 副表生效不等于已经换人；相同回班目标可先独立执行并释放床位。
                for name in returning_names:
                    op = self.op_data.operators.get(name)
                    if (
                        op is not None
                        and op.room
                        and not op.room.startswith("dorm")
                        and task.plan.get(op.room, [])[op.index : op.index + 1]
                        == [name]
                    ):
                        released.add(name)
            from arknights_mower.utils.retained_recovery import (
                pending_return_allows_recovery,
                pending_return_recovery_slots,
            )

            recovering = (
                {recovering_name}
                if recovering_name
                and pending_return_allows_recovery(self.op_data, task, recovering_name)
                else set()
            )
            recovery_slots = (
                pending_return_recovery_slots(self.op_data, task, recovering_name)
                if recovering
                else set()
            )
            names.update(
                name
                for row in task.plan.values()
                for name in row
                if name in self.op_data.operators and name not in released | recovering
            )
            # 尚未离岗的干员同样占有目标床位，不能仅预约其当前源岗位。
            slots.update(
                (room, index)
                for room, row in task.plan.items()
                if room.startswith("dorm")
                for index, name in enumerate(row)
                if name != "Current"
                and name not in released
                and (room, index) not in recovery_slots
            )
            for position, name in getattr(task, "group_shift_expected", {}).items():
                if name != "Current" and name not in released:
                    slots.add(position)
                    if name in self.op_data.operators:
                        names.add(name)
        slots.update(
            (op.current_room, op.current_index)
            for name in names
            if (op := self.op_data.operators[name]).current_room
        )
        return names, slots

    def _dorm_recovery_reservations(
        self,
        tasks,
        *,
        op_data=None,
        returning_groups=(),
        current_task=None,
        recovering_name=None,
    ):
        """返回合并预约及等待队列预约，保留各规划阶段的释放边界。

        普通补床调用仅取后两项作为额外保护，由补床器自行读取主队列。
        """
        data = self.op_data if op_data is None else op_data
        names, slots = dorm_task_reservations(
            data, tasks, recovering_name=recovering_name
        )
        view = self
        if data is not self.op_data:
            view = copy.copy(self)
            view.op_data = data
        waiting_names, waiting_slots = view._waiting_shift_reservations(
            returning_groups=returning_groups,
            current_task=current_task,
            recovering_name=recovering_name,
        )
        names.update(waiting_names)
        slots.update(waiting_slots)
        return names, slots, waiting_names, waiting_slots

    def _initial_staffing_backup_waits(self, transitions):
        """找出启动纠错可以解除回班依赖的未开始副表任务。"""
        returning = {group for group, resting in transitions.items() if not resting}
        still_waiting, releasable = [], []
        for task in getattr(self, "waiting_group_shifts", ()):
            if (
                task.meta_data == "副表内存收敛"
                and task.group_shift_waiting
                and task.group_shift_waiting <= returning
                and not task.retains_execution
                and not has_pending_roommate_readback(task)
                and not hasattr(task, "backup_shift_intent")
                and not hasattr(task, "backup_shift_conditions")
                and not any(
                    getattr(task, flag, False)
                    for flag in (
                        "mood_physical_started",
                        "derived_correction_started",
                        "group_shift_expected",
                        "backup_shift_active",
                        "backup_retention_started",
                        "ordinary_coordination",
                        "product_shift_locked",
                        "product_switched_before_arrangement",
                        "group_shift_predecessors",
                        "departure_recovery_names",
                    )
                )
            ):
                releasable.append(task)
            else:
                still_waiting.append(task)
        return still_waiting, releasable

    def _returning_groups_releasing_waits(self, task):
        return {
            group
            for group, resting in getattr(task, "group_shift_transitions", {}).items()
            if not getattr(task, "initial_staffing", False)
            and not resting
            and self.op_data.group_is_resting(group)
        }

    def _backup_explicit_slots(self, original, conditions):
        """Return concrete entry-task slots owned by newly activated backups."""
        return {
            (room, index)
            for active, enabled, bp in zip(
                original, conditions, self.op_data.backup_plans
            )
            if enabled and not active
            for room, names in (bp.task or {}).items()
            for index, name in enumerate(names)
            if name != "Current"
        }

    def _prepare_group_shift(self, task, *, remember_targets=False):
        """Complete group targets and admit only independent unconfirmed shifts."""
        self._prepare_fia_return(task)
        self._prepare_group_shift_execution_targets(task)
        self.op_data.commit_group_shifts({})
        proposed = copy.deepcopy(task.plan)
        returning_zero_groups = {
            op.group
            for room, row in proposed.items()
            if not room.startswith("dorm")
            for index, name in enumerate(row)
            if (op := self.op_data.operators.get(name)) is not None
            and not op.multi_group
            and (op.room, op.index) == (room, index)
            and self.op_data.group_is_resting(op.group)
            and self.op_data.is_workaholic_group(op.group)
        }
        for group in returning_zero_groups:
            for name in self.op_data.shift_group_members(group):
                op = self.op_data.operators[name]
                if op.multi_group:
                    continue
                target = proposed.get(op.room, [])[op.index : op.index + 1]
                if target in ([], ["Current"]) and (
                    op.current_room,
                    op.current_index,
                ) != (op.room, op.index):
                    proposed.setdefault(
                        op.room, ["Current"] * len(self.op_data.plan[op.room])
                    )[op.index] = name
        self._suppress_dispatchable_arrangement(task, proposed)
        complete_returns = self.op_data.arrangement_group_transitions(proposed)
        incomplete_rooms = {
            op.room
            for group in returning_zero_groups
            if complete_returns.get(group) is not False
            for name in self.op_data.shift_group_members(group)
            if not (op := self.op_data.operators[name]).multi_group
            and proposed.get(op.room, [])[op.index : op.index + 1] != [name]
            and not (
                proposed.get(op.room, [])[op.index : op.index + 1] in ([], ["Current"])
                and (op.current_room, op.current_index) == (op.room, op.index)
            )
        }
        if incomplete_rooms:
            raise ProductSwitchDeferred(
                "全零心情组的完整回班安排尚不可用",
                rooms=tuple(sorted(incomplete_rooms)),
            )
        transitions = dict(getattr(task, "group_shift_transitions", {}))
        transitions.update(complete_returns)
        from arknights_mower.utils.backup_group_tasks import (
            forced_work_groups,
            held_rest_groups,
        )

        predecessors = self._group_shift_predecessors(task, proposed, transitions)
        if predecessors:
            raise GroupShiftBlocked(predecessors=predecessors)
        reserved = {
            name
            for pending in self._deferred_product_locks(exclude=task)
            for name in pending.product_lock_names
        }
        if not task.retains_execution and not getattr(
            task, "product_shift_locked", False
        ):
            # Resolve fixed shared dormitory covers before allocating recovery beds.
            if not self.op_data.normalize_shared_arrangement(
                proposed,
                transitions,
                reserved_replacements=reserved,
                explicit_slots=getattr(task, "backup_explicit_slots", ()),
                excluded_names=self._protected_facility_names(),
                excluded_replacements=self._protected_facility_names(
                    include_configured=False
                ),
            ):
                raise GroupShiftBlocked(self._shared_shift_blockers(task, transitions))
            self._complete_ordinary_group_targets(task, proposed, transitions)
        normalized = copy.deepcopy(proposed) if task.retains_execution else proposed
        if (
            not self.op_data.normalize_shared_arrangement(
                normalized,
                transitions,
                reserved_replacements=reserved,
                explicit_slots=getattr(task, "backup_explicit_slots", ()),
                excluded_names=self._protected_facility_names(),
                excluded_replacements=self._protected_facility_names(
                    include_configured=False
                ),
            )
            or task.retains_execution
            and any(
                name != "Current"
                and normalized.get(room, [])[index : index + 1] != [name]
                and not (
                    normalized.get(room, [])[index : index + 1] in ([], ["Current"])
                    and (actual := self.op_data.get_current_operator(room, index))
                    is not None
                    and actual.name == name
                )
                for room, row in proposed.items()
                for index, name in enumerate(row)
            )
        ):
            raise GroupShiftBlocked(self._shared_shift_blockers(task, transitions))
        predecessors = self._group_shift_predecessors(task, proposed, transitions)
        if predecessors:
            raise GroupShiftBlocked(predecessors=predecessors)
        forced = held_rest_groups(self.op_data, forced_only=True)
        if any(
            not resting and group in forced for group, resting in transitions.items()
        ) and not (
            getattr(task, "mood_physical_started", False)
            or getattr(task, "group_shift_expected", {})
        ):
            raise ProductSwitchDeferred(
                "副表要求整组强制下班，等待副表退出", rooms=tuple(proposed)
            )
        if any(
            resting and group in forced_work_groups(self.op_data)
            for group, resting in transitions.items()
        ) and not (
            getattr(task, "mood_physical_started", False)
            or getattr(task, "group_shift_expected", {})
        ):
            raise ProductSwitchDeferred(
                "副表要求整组强制上班，等待副表退出", rooms=tuple(proposed)
            )
        task.plan = proposed
        task.group_shift_transitions = transitions
        if getattr(task, "exhaust_support", False):
            from arknights_mower.utils.urgent_recovery import prepare_urgent_support

            prepare_urgent_support(self.op_data, task, task.coordination_request_names)
            if getattr(task, "ordinary_coordination", False) and getattr(
                task, "urgent_recovery_support_names", ()
            ):
                admission = self._coordination_admission_plan(
                    self.op_data.project_arrangements([task.plan]),
                    task.coordination_request_names,
                )
                if admission:
                    task.coordination_admission_plan = admission
        if remember_targets and transitions:
            expected = getattr(task, "group_shift_expected", {})
            for room, names in proposed.items():
                for index, name in enumerate(names):
                    if name == "Current":
                        continue
                    expected.pop((room, index), None)
                    if name not in ("Free", ""):
                        expected = {
                            slot: occupant
                            for slot, occupant in expected.items()
                            if occupant != name
                        }
                        expected[room, index] = name
            task.group_shift_expected = expected
        self._prepare_group_shift_execution_targets(task)

    def _prepare_group_shift_execution_targets(self, task):
        """执行前同步合法取消与岗位保护，不补回已经完成的房间。"""
        if not hasattr(task, "group_shift_transitions"):
            return
        pending_zero_returns = {}
        for (room, index), name in getattr(task, "group_shift_expected", {}).items():
            op = self.op_data.operators.get(name)
            if (
                op is not None
                and not op.multi_group
                and getattr(task, "group_shift_transitions", {}).get(op.group) is False
                and self.op_data.group_is_resting(op.group)
                and self.op_data.is_workaholic_group(op.group)
                and (op.current_room, op.current_index) != (room, index)
            ):
                pending_zero_returns.setdefault(
                    room, ["Current"] * len(self.op_data.plan[room])
                )[index] = name
        permitted = copy.deepcopy(pending_zero_returns)
        self._suppress_facility_arrangement(permitted)
        blocked_rooms = {
            room
            for room, row in pending_zero_returns.items()
            for index, name in enumerate(row)
            if name != "Current"
            and permitted.get(room, [])[index : index + 1] != [name]
        }
        if blocked_rooms:
            raise ProductSwitchDeferred(
                "全零心情组的未完成回班岗位仍受保护",
                rooms=tuple(sorted(blocked_rooms)),
            )
        for room, row in pending_zero_returns.items():
            for index, name in enumerate(row):
                if name != "Current":
                    task.plan.setdefault(
                        room, ["Current"] * len(self.op_data.plan[room])
                    )[index] = name
        expected_plan = {}
        for (room, index), name in getattr(task, "group_shift_expected", {}).items():
            expected_plan.setdefault(
                room, ["Current"] * len(self.op_data.get_current_room(room, True))
            )[index] = name
        original_transitions = self.op_data.arrangement_group_transitions(expected_plan)
        transitions = self.op_data.arrangement_group_transitions(
            task.plan, group_transitions=task.group_shift_transitions
        )
        self._cancel_dorm_recovery_targets(expected_plan, transitions, task=task)
        skipped = getattr(task, "training_skipped_slots", ())
        if skipped and getattr(task, "arrangement_failures", {}).get("train"):
            skipped = ()
        for plan in (task.plan, expected_plan):
            for index in skipped:
                if index < len(plan.get("train", [])) and pending_zero_returns.get(
                    "train", []
                )[index : index + 1] in ([], ["Current"]):
                    plan["train"][index] = "Current"
            self._suppress_dispatchable_arrangement(task, plan)
        remaining_transitions = self.op_data.arrangement_group_transitions(
            expected_plan
        )
        for group in original_transitions.keys() - remaining_transitions.keys():
            task.group_shift_transitions.pop(group, None)
        for group, resting in remaining_transitions.items():
            if resting != original_transitions[group]:
                task.group_shift_transitions[group] = resting
        task.group_shift_expected = {
            (room, index): name
            for room, names in expected_plan.items()
            for index, name in enumerate(names)
            if name not in ("Current", "Free", "")
        }

    def _complete_ordinary_group_targets(self, task, plan, transitions):
        """Complete fixed and shared departures with both covers and recovery beds."""
        explicit = set(getattr(task, "backup_explicit_slots", ()))
        explicit_names = {
            row[index]
            for room, index in explicit
            if index < len(row := plan.get(room, []))
        }
        training_targets = {
            "train": [slot.agent for slot in self.op_data.plan.get("train", [])]
        }
        self._suppress_facility_arrangement(training_targets)
        protected_training = self._protected_facility_names()
        skipped_training = set(getattr(task, "training_skipped_slots", ()))
        missing = set()
        returns = {}
        ordinary_intent = self.op_data.arrangement_group_transitions(
            {room: row for room, row in plan.items() if room != "train"}
        )
        for group, resting in transitions.items():
            if (
                self.op_data.group_is_resting(group) == resting
                or group not in ordinary_intent
            ):
                continue
            for name in self.op_data.shift_group_members(group):
                op = self.op_data.operators[name]
                if (
                    name in protected_training
                    or self.op_data._can_standby(op)
                    or op.multi_group
                    and (op.workaholic or op.room.startswith("dorm"))
                ):
                    continue
                if (op.room, op.index) in explicit or name in explicit_names:
                    continue
                if op.room == "train" and (
                    op.index in skipped_training
                    or op.index >= len(training_targets.get("train", []))
                    or training_targets["train"][op.index] == "Current"
                ):
                    continue
                target = plan.get(op.room, [])[op.index : op.index + 1]
                member_resting = (
                    bool(self.op_data.resting_binding_groups(op, transitions))
                    if op.multi_group
                    else resting
                )
                if not member_resting and not (op.independent_rest and op.is_resting()):
                    returns.setdefault(
                        op.room, ["Current"] * len(self.op_data.plan[op.room])
                    )[op.index] = name
                else:
                    if not target or target == ["Current"]:
                        actual = self.op_data.get_current_operator(op.room, op.index)
                        if actual is not None and actual.name in op.replacement:
                            plan.setdefault(
                                op.room, ["Current"] * len(self.op_data.plan[op.room])
                            )[op.index] = actual.name
                        elif not op.is_resting():
                            missing.add(name)
                    if (
                        not op.workaholic
                        and not op.room.startswith("dorm")
                        and not op.is_resting()
                        and not any(name in row for row in plan.values())
                    ):
                        missing.add(name)
        _merge_shift_transition(plan, returns, self.op_data)
        if missing:
            simulation = copy.copy(self)
            simulation.op_data = self.op_data.project_arrangements([plan])
            simulation.op_data.commit_group_shifts(transitions)
            simulation.tasks = [
                pending for pending in self.tasks if pending is not task
            ]
            simulation.task = task
            replacements = list(_assigned_operator_names(plan))
            admissions = {}
            if not simulation._get_resting_plan(
                sorted(missing),
                replacements,
                plan,
                self.op_data.active_high_resting_count(),
                dorm_admissions=admissions,
                request_names=[],
            ):
                raise GroupShiftBlocked(self._shared_shift_blockers(task, transitions))
            for (room, index), name in admissions.items():
                plan.setdefault(room, ["Current"] * len(self.op_data.plan[room]))[
                    index
                ] = name
        before_training = self.op_data.arrangement_group_transitions(plan)
        self._suppress_facility_arrangement(plan)
        after_training = self.op_data.arrangement_group_transitions(plan)
        for group in before_training.keys() - after_training.keys():
            transitions.pop(group, None)

    def _group_shift_predecessors(self, task, plan, transitions):
        """Started shifts own their group, shared bindings, named slots and occupants."""
        protected_training = self._protected_facility_names()

        def footprint(arrangement, shifts):
            arrangement = copy.deepcopy(arrangement)
            original = self.op_data.arrangement_group_transitions(arrangement)
            self._suppress_facility_arrangement(arrangement)
            remaining = self.op_data.arrangement_group_transitions(arrangement)
            if not arrangement:
                return set(), set(), set()
            shifts = {
                key: value
                for key, value in shifts.items()
                if key not in original.keys() - remaining.keys()
            }
            groups = set(shifts)
            slots = {
                (room, index)
                for room, row in arrangement.items()
                for index, name in enumerate(row)
                if name != "Current"
            }
            names = set(_assigned_operator_names(arrangement))
            for op in self.op_data.operators.values():
                if (
                    op.multi_group
                    and op.name not in protected_training
                    and any(binding["group"] in groups for binding in op.group_bindings)
                ):
                    names.add(op.name)
                    slots.add((op.room, op.index))
            names.update(
                actual.name
                for room, index in slots
                if (actual := self.op_data.get_current_operator(room, index))
                is not None
            )
            return groups, slots, names

        desired = footprint(plan, transitions)
        predecessors = []
        for pending in self.tasks:
            expected = getattr(pending, "group_shift_expected", {})
            if pending is task or not expected:
                continue
            from arknights_mower.utils.retained_recovery import (
                retained_recovery_may_return,
            )

            returning = [group for group, resting in transitions.items() if not resting]
            arrangement = copy.deepcopy(pending.plan)
            for (room, index), name in expected.items():
                arrangement.setdefault(
                    room, ["Current"] * len(self.op_data.get_current_room(room, True))
                )[index] = name
            owned = footprint(
                arrangement, getattr(pending, "group_shift_transitions", {})
            )
            released_groups = {
                group
                for group in returning
                if retained_recovery_may_return(self.op_data, pending, group)
            }
            released_names = {
                name
                for group in released_groups
                for name in self.op_data.shift_group_members(group)
            }
            released_slots = {
                position
                for name in released_names
                for op in (self.op_data.operators[name],)
                for position in (
                    (op.room, op.index),
                    (op.current_room, op.current_index),
                )
            }
            owned = (
                owned[0] - released_groups,
                owned[1] - released_slots,
                owned[2] - released_names,
            )
            if any(left & right for left, right in zip(desired, owned)):
                predecessors.append(pending)
        return predecessors

    def _shared_shift_blockers(self, task, transitions):
        """Identify confirmed resting dependencies without guessing return times."""
        protected_training = self._protected_facility_names()
        groups = self.op_data.working_replacement_blockers(
            {
                name
                for group, resting in transitions.items()
                if resting
                for name in self.op_data.shift_group_members(group)
                if name not in protected_training
            },
            task.plan,
            request_groups=[group for group, resting in transitions.items() if resting],
        )
        if (
            any(transitions.values())
            and not task.retains_execution
            and not any(
                getattr(task, flag, False)
                for flag in (
                    "mood_physical_started",
                    "derived_correction_started",
                    "group_shift_expected",
                    "product_shift_locked",
                )
            )
        ):
            groups.update(
                group
                for group, resting in transitions.items()
                if not resting and self.op_data.group_is_resting(group)
            )
        explicit = getattr(task, "backup_explicit_slots", ())
        for op in self.op_data.operators.values():
            if (
                not op.multi_group
                or op.name in protected_training
                or (op.room, op.index) in explicit
                or not (
                    op.index < len(task.plan.get(op.room, []))
                    or any(b["group"] in transitions for b in op.group_bindings)
                )
            ):
                continue
            groups.update(
                group
                for group in self.op_data.resting_binding_groups(op, transitions)
                if self.op_data.group_is_resting(group)
            )
        return groups

    def _departure_recovery_signature(self, names, *, current_task=None):
        members = set(names)
        members.update(
            cover
            for name in names
            if name in self.op_data.operators
            for cover in self.op_data.replacement_candidates(
                self.op_data.operators[name]
            )
        )
        members.update(
            op.name for op in self.op_data.operators.values() if op.is_resting()
        )
        reserved_names, reserved_slots, _, _ = self._dorm_recovery_reservations(
            [task for task in self.tasks if task is not current_task],
            current_task=current_task,
        )
        return (
            tuple(self.op_data.plan_condition),
            tuple(sorted(reserved_names & members)),
            tuple(sorted(reserved_slots)),
            tuple(sorted(self.op_data.reserved_product_beds.items())),
            tuple(
                (name, op.current_room, op.current_index, op.time_stamp, op.mood)
                for name in sorted(members)
                if (op := self.op_data.operators.get(name)) is not None
            ),
            tuple(
                (bed.position, bed.name, bed.time) for bed in self.op_data.all_dorms()
            ),
        )

    def _suspend_group_shift(self, task, groups, *, predecessors=(), recovery_names=()):
        task.group_shift_waiting = set(groups)
        if recovery_names:
            task.departure_recovery_names = tuple(recovery_names)
            task.departure_recovery_observation = self._departure_recovery_signature(
                recovery_names, current_task=task
            )
        task.group_shift_predecessors = tuple(predecessors)
        waiting = getattr(self, "waiting_group_shifts", [])
        if all(pending is not task for pending in waiting):
            waiting.append(task)
        self.waiting_group_shifts = waiting
        self.tasks[:] = [pending for pending in self.tasks if pending is not task]
        self._refresh_deferred_product_reservations()
        self.op_data.correct_dorm(group_transitions=self._pending_group_transitions())

    def _resume_waiting_group_shifts(self, *, refresh_migrations_only=False):
        """Cached state changes release suspended work; no timer dispatch is used."""
        if not refresh_migrations_only:
            self._discard_legacy_recovery_checks()
        if not getattr(self, "waiting_group_shifts", ()):
            return
        if self._initial_mood_read_pending() or self._emergency_frozen():
            return
        for task in list(getattr(self, "waiting_group_shifts", ())):
            refreshed_migration = (
                task.type == TaskTypes.RE_ORDER
                and self._refresh_derived_correction(task)
            )
            if refresh_migrations_only and not refreshed_migration:
                continue
            departure_names = getattr(task, "departure_recovery_names", ())
            if departure_names and getattr(
                task, "departure_recovery_observation", None
            ) == (
                self._departure_recovery_signature(departure_names, current_task=task)
            ):
                continue
            if any(
                getattr(pending, "group_shift_expected", {})
                and any(queued is pending for queued in self.tasks)
                for pending in getattr(task, "group_shift_predecessors", ())
            ):
                continue
            if not refreshed_migration and any(
                self.op_data.group_is_resting(group)
                for group in task.group_shift_waiting
            ):
                continue
            try:
                if departure_names:
                    self._prepare_shift_backup(task)
                    task.__dict__.pop("departure_recovery_names", None)
                    task.__dict__.pop("departure_recovery_observation", None)
                self._refresh_derived_correction(task)
                self._prepare_group_shift(task)
            except GroupShiftBlocked as error:
                task.group_shift_waiting = error.groups
                task.group_shift_predecessors = error.predecessors
                if error.recovery_names:
                    task.departure_recovery_names = error.recovery_names
                    task.departure_recovery_observation = (
                        self._departure_recovery_signature(
                            error.recovery_names, current_task=task
                        )
                    )
                continue
            except ProductSwitchDeferred as error:
                task.product_shift_waiting = True
                if error.dependencies:
                    task.product_shift_predecessors = error.dependencies
                self._retain_failed_task(
                    task,
                    str(error),
                    error.rooms or tuple(task.plan),
                    dependency=True,
                )
            task.__dict__.pop("departure_recovery_names", None)
            task.__dict__.pop("departure_recovery_observation", None)
            del task.group_shift_waiting
            task.__dict__.pop("group_shift_predecessors", None)
            self.waiting_group_shifts[:] = [
                pending for pending in self.waiting_group_shifts if pending is not task
            ]
            self.tasks.append(task)
            self._refresh_deferred_product_reservations()
            logger.debug("换班等待条件已满足，恢复原安排：%s", task.plan)

    def _reconcile_initial_staffing_backup_waits(self, transitions, confirmed):
        """启动换人确认后，撤销旧副表安排中已完成或被覆盖的动作。"""
        _, releasable = self._initial_staffing_backup_waits(transitions)
        confirmed_names = set(confirmed.values())
        completed = []
        for pending in releasable:
            remaining_slots = {
                (room, index)
                for room, row in pending.plan.items()
                for index, name in enumerate(row)
                if name != "Current"
                and (room, index) not in confirmed
                and name not in confirmed_names
            }
            remaining = self._plan_for_slots(pending.plan, remaining_slots)
            if remaining == pending.plan:
                continue
            pending.plan = remaining
            if not remaining:
                completed.append(pending)
                pending.__dict__.pop("group_shift_waiting", None)
                continue
            for field in ("group_shift_transitions", "dorm_fill_plan"):
                pending.__dict__.pop(field, None)
            if hasattr(pending, "backup_explicit_slots"):
                pending.backup_explicit_slots &= remaining_slots
            if getattr(pending, "backup_retention_admissions", None):
                pending.backup_retention_admissions &= _assigned_operator_names(
                    remaining
                )
            if getattr(pending, "backup_retention_releases", None):
                pending.backup_retention_releases = {
                    name: slot
                    for name, slot in pending.backup_retention_releases.items()
                    if slot not in confirmed and name not in confirmed_names
                }
            if getattr(pending, "backup_retention_empty_slots", None):
                pending.backup_retention_empty_slots = {
                    slot: name
                    for slot, name in pending.backup_retention_empty_slots.items()
                    if slot in remaining_slots
                }
        if completed:
            completed_ids = {id(pending) for pending in completed}
            self.waiting_group_shifts[:] = [
                pending
                for pending in self.waiting_group_shifts
                if id(pending) not in completed_ids
            ]
            resolve_mastery_backup_tasks(
                [*self.tasks, *self.waiting_group_shifts], completed
            )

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

    def _complete_group_shift(self, task):
        """Confirm required targets; mastery-owned slots retain their protection."""
        if not hasattr(task, "group_shift_transitions"):
            task.__dict__.pop("backup_refresh_rules", None)
            from arknights_mower.utils.urgent_recovery import complete_urgent_recovery

            self._queue_ordinary_coordination_admission(task)
            complete_urgent_recovery(self.op_data, task, self.tasks)
            return True
        missing = {}
        differences = []
        expected = getattr(task, "group_shift_expected", {})
        for (room, index), name in expected.items():
            actual = self.op_data.get_current_operator(room, index)
            if actual is None or actual.name != name:
                missing.setdefault(
                    room, ["Current"] * len(self.op_data.get_current_room(room, True))
                )[index] = name
                differences.append(
                    {
                        "room": room,
                        "position": index + 1,
                        "expected": name,
                        "actual": actual.name if actual is not None else "",
                    }
                )
        if missing:
            task.plan = missing
            logger.warning(
                "换班核验差异：任务=%s@%s，差异=%s",
                task.type.display_value,
                task.time.isoformat(),
                differences,
            )
            self._retain_failed_task(task, "换班实测驻员与目标不一致", missing)
            return False
        transitions = getattr(task, "group_shift_transitions", {})
        changes = {
            group: "下班" if resting else "上班"
            for group, resting in transitions.items()
            if self.op_data.group_is_resting(group) != resting
        }
        self.op_data.commit_group_shifts(transitions)
        if expected and getattr(task, "initial_staffing", False):
            self._reconcile_initial_staffing_backup_waits(transitions, expected)
        from arknights_mower.utils.urgent_recovery import complete_urgent_recovery

        self._queue_ordinary_coordination_admission(task)
        complete_urgent_recovery(self.op_data, task, self.tasks)
        if changes:
            descriptions, agents = [], []
            for group, action in changes.items():
                members = self.op_data.shift_group_members(group)
                if len(members) == 1:
                    agents.append(members[0])
                    subject = f"[[operator:{members[0]}]]"
                else:
                    subject = group
                descriptions.append(subject + action)
            logger.info(
                "绑组换班确认完成：%s",
                "；".join(descriptions),
                extra={"log_agents": agents},
            )
        task.group_shift_expected = {}
        task.__dict__.pop("training_skipped_slots", None)
        # 全部目标已实测确认，完成的换班不再占用失败保留预约。
        task.__dict__.pop("execution_failure", None)
        task.__dict__.pop("execution_retained", None)
        task.__dict__.pop("backup_refresh_rules", None)
        self._resume_waiting_group_shifts()
        return True

    def _suppress_retained_arrangements(
        self, plan, *, returning_groups=(), reservation_tasks=None
    ):
        """派生安排不重做保留任务，也不挪用其目标和当前驻员。"""
        returning = [
            group
            for group, resting in self.op_data.arrangement_group_transitions(
                plan
            ).items()
            if not resting
        ]

        def reservations(recovering_name=None):
            waiting_names, waiting_slots = self._waiting_shift_reservations(
                returning_groups=returning_groups, recovering_name=recovering_name
            )
            names, slots = retained_task_reservations(
                self.op_data,
                self.tasks if reservation_tasks is None else reservation_tasks,
                current_task=getattr(self, "task", None),
                returning_groups=returning,
                recovering_name=recovering_name,
            )
            return names | waiting_names, slots | waiting_slots

        names, slots = reservations()
        recovery = {}
        for room, row in list(plan.items()):
            for index, name in enumerate(row):
                if (room, index) in slots or name in names:
                    if room.startswith("dorm") and name in self.op_data.operators:
                        if name not in recovery:
                            recovery[name] = reservations(name)
                        actor_names, actor_slots = recovery[name]
                        if name not in actor_names and (room, index) not in actor_slots:
                            bed = next(
                                (
                                    bed
                                    for bed in self.op_data.all_dorms()
                                    if bed.position == (room, index)
                                ),
                                None,
                            )
                            if bed is not None and self.op_data._slot_takable(
                                bed,
                                requester=name,
                                active_groups={self.op_data.operators[name].group},
                                plan=plan,
                            ):
                                continue
                    row[index] = "Current"
            if all(name == "Current" for name in row):
                del plan[room]

    def _waiting_return_can_progress(self, task):
        """只放行与挂起整批目标一致、且不占用其余预约的正常回班。"""
        if task.type != TaskTypes.SHIFT_ON:
            return False
        returning_names = {
            name
            for room, row in task.plan.items()
            if not room.startswith("dorm")
            for index, name in enumerate(row)
            if (op := self.op_data.operators.get(name)) is not None
            and (op.room, op.index) == (room, index)
        }
        original_names, _ = self._waiting_shift_reservations()
        returning_groups = {
            group
            for group, resting in self.op_data.arrangement_group_transitions(
                task.plan,
                group_transitions=getattr(task, "group_shift_transitions", {}),
            ).items()
            if not resting and self.op_data.group_is_resting(group)
        }
        names, slots = self._waiting_shift_reservations(
            returning_groups=returning_groups, returning_names=returning_names
        )
        return bool(original_names - names) and not any(
            name != "Current" and (name in names or (room, index) in slots)
            for room, row in task.plan.items()
            for index, name in enumerate(row)
        )

    def _return_releases_waiting_recovery(self, task, plan, *, now):
        """预演回班腾床后，核对挂起任务能否恢复并使用该床位。"""
        returning_names = _assigned_operator_names(
            {room: row for room, row in plan.items() if not room.startswith("dorm")}
        )
        source_beds = {
            bed.position
            for bed in self.op_data.dorm
            if (op := self.op_data.get_current_operator(*bed.position)) is not None
            and op.name in returning_names
        }
        if not source_beds:
            return False
        admissible = copy.deepcopy(plan)
        self._suppress_retained_arrangements(
            admissible, returning_groups=self._returning_groups_releasing_waits(task)
        )
        if admissible != plan:
            return False
        simulation = copy.copy(self)
        simulation.op_data = self.op_data.project_arrangements([plan], now=now)
        vacancies = {
            slot
            for slot in source_beds
            if simulation.op_data.get_current_operator(*slot) is None
        }
        if not vacancies:
            return False
        simulation.tasks, simulation.waiting_group_shifts = copy.deepcopy(
            (
                [pending for pending in self.tasks if pending is not task],
                self.waiting_group_shifts,
            )
        )
        simulation.task = None
        waiting = {id(pending) for pending in simulation.waiting_group_shifts}
        simulation._resume_waiting_group_shifts()
        return any(
            id(pending) in waiting
            and not getattr(pending, "execution_failure", None)
            and any(
                (room, index) in vacancies and name in simulation.op_data.operators
                for room, row in pending.plan.items()
                if room.startswith("dorm")
                for index, name in enumerate(row)
            )
            for pending in simulation.tasks
        )

    def _keep_measured_shift_beds(
        self, data, step, requested, vacated_beds, protected_slots, reserved_names
    ):
        """核对已有分床结果，只保留仍能满足本次换班的实测座次。"""
        locked_rooms = {
            room for room, _ in protected_slots.union(data.reserved_product_beds)
        }
        # 本轮从别房抽人时，那间房的原名单随之失效。
        for destination, row in step.plan.items():
            for name in row:
                op = data.operators.get(name)
                if op is not None and op.current_room != destination:
                    locked_rooms.add(op.current_room)

        targets = {}
        for room, allocation in list(step.plan.items()):
            if not room.startswith("dorm") or room in locked_rooms:
                continue
            current = data.get_current_room(room, True)
            if not reserved_names.isdisjoint((*current, *allocation)):
                continue
            if (
                room not in requested or step.type == TaskTypes.RE_ORDER
            ) and keep_measured_dorm_swap(data, room, allocation):
                del step.plan[room]
                continue

            fill = step.dorm_fill_plan.get(room)
            if not fill or fill != requested.get(room):
                continue
            if not any(
                (room, i) in vacated_beds and not current[i] and name in data.operators
                for i, name in enumerate(fill)
            ):
                continue
            intended = [
                old if name == "Current" else name for old, name in zip(current, fill)
            ]
            if "" in intended and any(intended[intended.index("") + 1 :]):
                # 进本房确认会把中间空床挤到末尾。
                continue
            target = continuing_roommate(self.op_data, room, intended)
            if not target:
                continue
            allocated = [
                old if name == "Current" else name
                for old, name in zip(current, allocation)
            ]
            if sorted(allocated) != sorted(intended) or any(
                new != planned and slot.agent != "Free"
                for new, planned, slot in zip(intended, allocated, data.plan[room])
            ):
                continue
            chosen = recovery_target(data, room, allocated)
            if chosen and chosen.name == target:
                step.plan[room] = fill.copy()
                targets[room] = (intended, target)
        return targets
