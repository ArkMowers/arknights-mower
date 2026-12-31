import copy

from arknights_mower.solvers.base_scheduler.arrangement import (
    _merge_plan_overlay,
    _merge_shift_transition,
)
from arknights_mower.utils import config
from arknights_mower.utils.dorm_candidates import dorm_candidate_mood
from arknights_mower.utils.log import logger
from arknights_mower.utils.operators import TRADE_ORDER_AGENTS, Operators
from arknights_mower.utils.scheduler_task import (
    SchedulerTask,
    TaskScope,
    TaskTypes,
    task_view,
)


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


class StaffingCorrectionMixin:
    """根据驻员和心情观测核对整组回班与纠错计划。"""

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
            and task.time <= self._scheduler_now()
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
            prefer_resting_replacements(self.op_data, fix_plan, self._mastery_busy)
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
            correct_group_dorms(self.op_data, fix_plan, self._mastery_busy)
        if read_rooms:
            from arknights_mower.utils.resting_correction import (
                reconsider_low_mood_replacements,
            )

            reconsider_low_mood_replacements(self.op_data, fix_plan, self._mastery_busy)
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
                else (next_task.time - self._scheduler_now()).total_seconds()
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
            and task.time <= self._scheduler_now()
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
            t.time <= self._scheduler_now()
            and t.type in (TaskTypes.RE_ORDER, TaskTypes.EXHAUST_OFF)
            for t in task_view(self.tasks, TaskScope.DISPATCH, self.op_data)
        ):
            return False
        previous = {id(t) for t in self.tasks}
        self._plan_primary_recovery(scan_moods=False)
        return any(id(t) not in previous for t in self.tasks)

    def _initial_mood_read_pending(self):
        return getattr(self, "defer_backup_plan_until_mood_read", False)
