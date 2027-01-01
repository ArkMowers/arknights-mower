import copy
from datetime import timedelta

from arknights_mower.solvers.base_mixin import AgentSelectionNotReady
from arknights_mower.solvers.shop import CreditShop
from arknights_mower.utils import config
from arknights_mower.utils.dorm_candidates import (
    dorm_candidate_mood,
    dorm_candidates,
    dorm_task_reservations,
    run_order_waits_for_staffing,
)
from arknights_mower.utils.log import logger
from arknights_mower.utils.replacement_check import replacement_check_snapshot
from arknights_mower.utils.scheduler_task import (
    MANUAL_TASK_TYPES,
    ORDINARY_ARRANGEMENT_TYPES,
    TaskScope,
    TaskTypes,
    task_view,
)


class TrainingSubmissionUnconfirmed(AgentSelectionNotReady):
    messages = (
        "训练室协助位提交后未确认目标驻员，返回房间重试",
        "训练室训练位提交后未确认目标驻员，返回房间重试",
    )

    def __init__(self, index, target):
        super().__init__(self.messages[index])
        self.slot = (index, target)

    @classmethod
    def retained_slot(cls, task, failure):
        if "submitted_training_slot" in failure:
            return failure["submitted_training_slot"]
        # 旧存档只有提交后失败的岗位名称，目标取自原任务的该岗位。
        if (
            "train" in failure.get("rooms", ())
            and failure.get("reason") in cls.messages
        ):
            index = cls.messages.index(failure["reason"])
            targets = task.plan.get("train", ())
            if index < len(targets):
                return index, targets[index]
        return None


class TaskRecoveryMixin:
    """记录未完成的任务，根据新的观测或安排变化恢复派发。"""

    def _task_failure_snapshot(self, task, rooms, *, arrangement_room=None):
        """失败任务仅由新观测或相关安排变化重新准入，不使用时钟计时。"""
        if pending := getattr(task, "credit_shop_pending", None):
            return copy.deepcopy(pending["observation"])
        if getattr(task, "clue_access_record_pending", False):
            return {"access_record_visible": self._clue_access_record_visible()}
        if getattr(task, "clue_receipt_pending", False):
            return self._clue_receipt_observation()
        if task.type in MANUAL_TASK_TYPES:
            from arknights_mower.solvers.manual_tasks import manual_task_snapshot

            return manual_task_snapshot(self, task)
        data = self.op_data
        plan = (
            task.plan
            if arrangement_room is None
            else {arrangement_room: task.plan.get(arrangement_room, [])}
        )
        names = {name for row in plan.values() for name in row}
        from arknights_mower.utils.replacement_coordination import (
            coordination_reservations,
            replacement_dependencies,
        )

        if arrangement_room is None and (
            task.type == TaskTypes.EXHAUST_OFF
            or getattr(task, "coordination_request_names", ())
        ):
            names.update(
                replacement_dependencies(
                    data,
                    getattr(task, "coordination_request_names", ())
                    or task.meta_data.split(","),
                )
            )
            rooms = tuple(
                dict.fromkeys(
                    [
                        *rooms,
                        *(room for room in data.plan if room.startswith("dorm")),
                        *(
                            op.room
                            for name in names
                            if (op := data.operators.get(name)) is not None
                        ),
                        *(
                            op.current_room
                            for name in names
                            if (op := data.operators.get(name)) is not None
                            and op.current_room
                        ),
                    ]
                )
            )
        reserved, slots = coordination_reservations(data, self.tasks, task)
        dorm_plan = getattr(task, "run_order_dorm_plan", {})
        dorm_slots = getattr(task, "run_order_dorm_slots", {})
        if dorm_plan or dorm_slots:
            rooms = tuple(dict.fromkeys([*rooms, *dorm_plan, *dorm_slots]))
            names.update(name for row in dorm_plan.values() for name in row)
            if not dorm_plan or any(
                name in ("", "Free") for row in dorm_plan.values() for name in row
            ):
                # 空闲候选的释放及实测可解除缺人；忙碌者读数和预测计时不触发重试。
                names.update(
                    name
                    for name, op in data.operators.items()
                    if not op.current_room
                    and (not op.is_high() or data.is_standby(name))
                    and name not in reserved
                    and name not in data.config.free_blacklist
                    and not op.workaholic
                )
        correction_groups = set()
        if getattr(task, "derived_correction", False):
            owners = names | {
                data.plan[room][index].agent
                for room, row in plan.items()
                for index, name in enumerate(row)
                if name != "Current" and index < len(data.plan.get(room, ()))
            }
            correction_groups = {
                binding["group"]
                for name in owners
                if (op := data.operators.get(name)) is not None
                for binding in op.group_bindings
                if binding["group"]
            }
        from arknights_mower.utils.backup_group_tasks import active_group_tasks

        snapshot = {
            "plan": plan,
            "correction_groups": {
                group: data.group_is_resting(group) for group in correction_groups
            },
            "reservations": (
                sorted(names & reserved),
                sorted(slot for slot in slots if slot[0] in rooms),
            ),
            "effective_plan": {
                room: [vars(slot) for slot in data.plan.get(room, [])] for room in rooms
            },
            "products": {
                room: getattr(data, "products", {}).get(room) for room in rooms
            },
            "observations": {
                name: (
                    op.current_room,
                    op.current_index,
                    None if getattr(op, "mood_is_prediction", False) else op.time_stamp,
                )
                for name, op in data.operators.items()
                if name in names or op.current_room in rooms
            },
            "facilities": {
                room: getattr(data, "facility_states", {}).get(room) for room in rooms
            },
            "room_observations": {
                room: getattr(data, "room_observations", {}).get(room) for room in rooms
            },
        }
        if arrangement_room is None:
            snapshot["meta_data"] = task.meta_data
            snapshot["backup_group_tasks"] = tuple(active_group_tasks(data))
        if dorm_plan or dorm_slots:
            snapshot["run_order_dorm_plan"] = dorm_plan
        if (
            task.type == TaskTypes.EXHAUST_OFF
            and not task.plan
            and not getattr(task, "mood_physical_started", False)
            and getattr(data, "mood_calculation_enabled", False)
        ):
            model = data.mood_model
            snapshot["calculated_exhaustion"] = {
                "rules_hash": model.rules_hash,
                "rooms": model.rooms,
                "stages": model.stages,
                "single_targets": model.single_targets,
                "limits": {
                    name: (op.lower_limit, op.upper_limit)
                    for name, op in data.operators.items()
                    if name in names or name in task.meta_data.split(",")
                },
                "known": sorted(model.moods),
                "observed": model.observed,
                "pending_events": model.pending_events,
                "observations": {
                    name: (
                        op.current_room,
                        op.current_index,
                        op.mood
                        if op.time_stamp is not None
                        and not getattr(op, "mood_is_prediction", False)
                        else None,
                        None
                        if getattr(op, "mood_is_prediction", False)
                        else op.time_stamp,
                    )
                    for name, op in data.operators.items()
                },
            }
        if plan:
            snapshot["card_moods"] = {
                name: getattr(data, "dorm_mood_estimates", {}).get(name)
                for name in names
                if (op := data.operators.get(name)) is not None
                and (getattr(op, "rest_in_full", False) or getattr(op, "group", ""))
            }
        if arrangement_room is not None and getattr(
            task, "emergency_recovery_release", False
        ):
            excluded, _ = dorm_task_reservations(data, self.tasks, names)
            waiting, _ = self._waiting_shift_reservations(current_task=task)
            candidates = dorm_candidates(data, excluded | waiting)
            snapshot["rescue_padding_candidates"] = (
                sorted(candidates.recovering),
                sorted(candidates.full),
                sorted(candidates.unknown),
                sorted(candidates.filling),
            )
        if getattr(task, "mastery_observation_pending", False):
            from arknights_mower.solvers.mastery import PROF_MAP
            from arknights_mower.utils.mastery_db import (
                get_active_plan,
                get_all_plans,
                get_plan_by_id,
                get_route,
                get_route_settings,
            )
            from arknights_mower.utils.mastery_recommendation import get_skill_data

            plan_key = getattr(task, "plan_key", None)
            plan = get_plan_by_id(plan_key) if plan_key else get_active_plan()
            try:
                character = (
                    get_skill_data()
                    .get("characters", {})
                    .get((plan or {}).get("char_id"), {})
                )
                profession = PROF_MAP.get(character.get("profession"))
            except Exception:
                # 静态资源读取失败也不能阻止保留原任务。
                profession = None
            snapshot["mastery"] = {
                "observation": getattr(self, "last_mastery_observation", None),
                "enabled": config.conf.mastery_enabled,
                "assistant_follows_schedule": config.conf.assistant_follows_schedule,
                "plan": plan,
                "route": get_route(profession) if profession else None,
                "successors": [
                    item
                    for item in get_all_plans()
                    if plan and item["char_id"] == plan.get("char_id")
                ],
                "settings": get_route_settings(),
            }
        if getattr(task, "replacement_check", None):
            snapshot["replacement_check"] = replacement_check_snapshot(self, task)
        if run_order_waits_for_staffing(task):
            # 缺员订单等待实际驻员或安排变化，同一空房的新读数不重启读取。
            snapshot["reservations"] = ([], [])
            snapshot["observations"] = {}
            snapshot["room_observations"] = {}
            snapshot["facilities"] = {
                room: {
                    key: getattr(data, "facility_states", {}).get(room, {}).get(key)
                    for key in ("facility", "product")
                }
                for room in rooms
            }
            snapshot["staffing"] = {
                room: data.get_current_room(room, bypass=True) for room in rooms
            }
            snapshot["run_order_eligible"] = data.is_run_order_room(task.meta_data)
        if pending := getattr(task, "run_order_confirmation_pending", None):
            # 同名单的新时间戳不证明迟到提交已结束，不能重启已耗尽的观察。
            snapshot["observations"] = {}
            snapshot["room_observations"] = {}
            snapshot.pop("card_moods", None)
            snapshot["staffing"] = {
                room: data.get_current_room(room, bypass=True) for room in rooms
            }
            snapshot["facilities"] = {
                room: {
                    key: getattr(data, "facility_states", {}).get(room, {}).get(key)
                    for key in ("facility", "product")
                }
                for room in rooms
            }
            snapshot["confirmation_target"] = pending["target"]
        return copy.deepcopy(snapshot)

    def _retain_failed_task(
        self,
        task,
        reason,
        rooms,
        *,
        dependency=False,
        log_group=None,
        arrangement_room=None,
    ):
        rooms = tuple(rooms)
        task.execution_failure = {
            "reason": reason,
            "rooms": rooms,
            "snapshot": self._task_failure_snapshot(
                task, rooms, arrangement_room=arrangement_room
            ),
            "dependency": dependency,
        }
        if arrangement_room is not None:
            task.execution_failure["arrangement_room"] = arrangement_room
            task.__dict__.setdefault("arrangement_failures", {})[arrangement_room] = (
                task.execution_failure
            )
        parent = self._rescue_staffing_log_parent(task)
        self._fail_rescue_staffing_log(task, reason)
        log = logger.info if dependency else logger.error
        log(
            "%s；保留原任务及时间，相关观测或安排更新后复核",
            reason,
            extra={
                "log_group": log_group,
                **({"log_parent": parent} if parent else {}),
            },
        )

    def _retain_credit_shop_failure(self, task, error):
        pending = copy.deepcopy(
            {"reward": error.pending_reward, "observation": error.observation}
        )
        continuation = copy.deepcopy(getattr(error, "continuation", None) or {})
        continuation.setdefault("on_demand", False)
        continuation["reward"] = pending["reward"]
        task.credit_shop_pending = pending
        task.credit_shop_continuation = continuation
        self._retain_failed_task(
            task, str(error), (), dependency=True, log_group="credit-shop"
        )

    def _pending_arrangement_recovery(self):
        """先核对已提交的换人，再处理跑单导航失败。"""

        def failures_for(task):
            active = getattr(task, "execution_failure", None)
            if active and "arrangement_room" not in active:
                return (active,)
            return getattr(task, "arrangement_failures", {}).values()

        pending = [
            (task, failure, training_slot, None)
            for task in self.tasks
            if (
                task.type in ORDINARY_ARRANGEMENT_TYPES
                or task.type == TaskTypes.RUN_ORDER
                and getattr(task, "run_order_restore_pending", False)
                and not task.meta_data
            )
            for failure in failures_for(task)
            if failure
            and (
                (
                    training_slot := TrainingSubmissionUnconfirmed.retained_slot(
                        task, failure
                    )
                )
                is not None
                or failure.get("reason", "").startswith("干员确认")
            )
        ]
        for task in self.tasks:
            if task.type not in (TaskTypes.RUN_ORDER, TaskTypes.REFRESH_TIME):
                continue
            failure = getattr(task, "execution_failure", None)
            if failure and (
                stage := self._order_navigation_failure_stage(task, failure)
            ):
                pending.append((task, failure, None, stage))
        return pending

    def _roster_restoration_failures(self):
        """读取仍在原队列中的原班恢复失败，保留本次失败的引用。"""
        return [
            (task, failure)
            for task in getattr(self, "tasks", ())
            if (failure := getattr(task, "execution_failure", None))
            and (
                task.type == TaskTypes.RUN_ORDER
                and getattr(task, "run_order_restore_pending", False)
                or task.type == TaskTypes.WORKSHOP
                and failure.get("workshop")
            )
        ]

    def _request_roster_restoration_observations(self, failures=None):
        """正常唤醒或载入后，由既有巡检为原有失败补一次实际驻员观察。"""
        current = {
            id(task): failure for task, failure in self._roster_restoration_failures()
        }
        if failures is None:
            failures = self._roster_restoration_failures()
        self._roster_restoration_observations = {
            room: (task, failure)
            for task, failure in failures
            if current.get(id(task)) is failure
            for room in (
                failure["rooms"]
                if task.type == TaskTypes.WORKSHOP
                else task.run_order_original_roster
            )
        }

    def _submitted_training_occupant_changed(self, failure, index, occupant):
        previous = next(
            (
                name
                for name, observation in failure["snapshot"]["observations"].items()
                if tuple(observation[:2]) == ("train", index)
            ),
            "",
        )
        saved_revision = (
            failure["snapshot"].get("room_observations", {}).get("train") or 0
        )
        revision = getattr(self.op_data, "room_observations", {}).get("train", 0)
        return revision > saved_revision and occupant != previous

    def _failure_snapshot_changed(self, task, failure):
        if task.type == TaskTypes.REFRESH_TIME and task.meta_data in getattr(
            self, "_confirmed_empty_work_rooms", ()
        ):
            return False
        if room := failure.get("manufacture_staffing_wait"):
            return not self._confirmed_empty_manufacture_room(room) and any(
                op.current_room == room for op in self.op_data.operators.values()
            )
        if wait := failure.get("training_selection_wait"):
            from arknights_mower.utils.training_selection_recovery import (
                training_selection_ready,
            )

            ready = training_selection_ready(self, task, wait)
            if ready is not None:
                return ready
        if submitted := TrainingSubmissionUnconfirmed.retained_slot(task, failure):
            index, target = submitted
            if task.plan.get("train", [])[index : index + 1] == [target]:
                operator = self.op_data.get_current_operator("train", index)
                occupant = operator.name if operator is not None else ""
                if not self._training_slot_matches(
                    index, target, occupant
                ) and not self._submitted_training_occupant_changed(
                    failure, index, occupant
                ):
                    return False
        current_snapshot = self._task_failure_snapshot(
            task, failure["rooms"], arrangement_room=failure.get("arrangement_room")
        )
        if "arrangement_room" in failure:
            failure["snapshot"].pop("meta_data", None)
        current_cards = current_snapshot.get("card_moods", {})
        now = self._scheduler_now()
        saved_cards = failure["snapshot"].setdefault("card_moods", current_cards)
        for name, estimate in current_cards.items():
            # 预估失效或丢失不构成新观测，也不能按时钟重新准入。
            if (
                dorm_candidate_mood(self.op_data, name, now) or 0
            ) < self.op_data.operators[name].upper_limit:
                saved_cards[name] = estimate
        if "card_moods" not in current_snapshot:
            failure["snapshot"].pop("card_moods", None)
        failure["snapshot"].setdefault("correction_groups", {})
        failure["snapshot"].setdefault(
            "reservations",
            current_snapshot["reservations"],
        )
        failure["snapshot"].setdefault(
            "room_observations", {room: None for room in failure["rooms"]}
        )
        mastery = failure["snapshot"].get("mastery")
        if mastery and getattr(self, "last_mastery_observation", None) is None:
            # 重启丢失进程内观测时间不构成新的训练实测。
            mastery["observation"] = None
        # 旧快照中的预测时间也不构成实测证据；预测失效不解除失败。
        for name, observation in failure["snapshot"]["observations"].items():
            op = self.op_data.operators.get(name)
            if op is not None and getattr(op, "mood_is_prediction", False):
                failure["snapshot"]["observations"][name] = (
                    *observation[:2],
                    None,
                )
        return current_snapshot != failure["snapshot"]

    def _blocked_arrangement_rooms(self, task, failed_room=None):
        blocked = {
            room
            for room, failure in getattr(task, "arrangement_failures", {}).items()
            if failure and room in task.plan
        }
        if failed_room in task.plan:
            blocked.add(failed_room)
        while blocked:
            reserved = {
                name
                for room in blocked
                for name in task.plan[room]
                if name not in ("", "Free", "Current")
            }
            reserved.update(
                name
                for name, op in self.op_data.operators.items()
                if op.current_room in blocked
            )
            dependents = {
                room
                for room, row in task.plan.items()
                if room not in blocked and not reserved.isdisjoint(row)
            }
            if not dependents:
                break
            blocked.update(dependents)
        return blocked

    def _suppress_dispatchable_arrangement(self, task, plan):
        held = (
            self._blocked_arrangement_rooms(task)
            if getattr(task, "arrangement_failures", None)
            else set()
        )
        if not held:
            self._suppress_facility_arrangement(plan)
            return
        # 保护规则只修改本次能执行的岗位，尤其不能在续做宿舍时撤销尚待补读的训练位。
        ready = {room: row for room, row in plan.items() if room not in held}
        self._suppress_facility_arrangement(ready)
        for room in plan.keys() - held - ready.keys():
            del plan[room]

    def _resume_observed_task(self, task):
        from arknights_mower.utils.retained_recovery import (
            reconcile_retained_recovery,
        )

        refreshed = self._refresh_derived_correction(task)
        if not refreshed:
            reconcile_retained_recovery(self.op_data, task)
        # 已开始的剩余执行继续保留；普通派生纠错重新经过完整预演。
        task.execution_retained = not refreshed
        del task.execution_failure
        task.__dict__.pop("product_shift_predecessors", None)
        task.__dict__.pop("process_recovery_fia_wait", None)
        self._log_arrangement(
            "相关观测或安排已更新，恢复原任务",
            task=task,
            log_group="credit-shop"
            if task.type in (TaskTypes.CREDIT_SHOP, TaskTypes.MAA_MALL)
            else "clue"
            if task.type in (TaskTypes.CLUE, TaskTypes.CLUE_PARTY)
            else None,
        )

    def _set_arrangement_dispatch(self, task):
        failures = task.arrangement_failures
        if task.plan and self._blocked_arrangement_rooms(task) == task.plan.keys():
            task.execution_failure = next(
                failure for failure in failures.values() if failure
            )
        else:
            task.__dict__.pop("execution_failure", None)
        if not failures:
            del task.arrangement_failures
        task.execution_retained = True

    def _resume_arrangement_rooms(self, task):
        if any(
            failure and failure.get("product_reservation")
            for failure in task.arrangement_failures.values()
        ):
            reserved_rooms = {
                room
                for _, slots in self._product_slot_conflicts(task)
                for room, _ in slots
            }
        else:
            reserved_rooms = set()
        for room, failure in list(task.arrangement_failures.items()):
            if room not in task.plan:
                del task.arrangement_failures[room]
            elif failure and (
                room not in reserved_rooms
                if failure.get("product_reservation")
                else self._failure_snapshot_changed(task, failure)
            ):
                task.execution_failure = failure
                self._resume_observed_task(task)
                # 新观测允许执行。保留房间标记，重入时先核对实读，再决定是否重选。
                task.arrangement_failures[room] = None
        self._set_arrangement_dispatch(task)

    @classmethod
    def _legacy_selection_failure(cls, task, failure):
        # 旧存档的重试房间也可能残留在切产物等前置失败上，只迁移可辨认的选人失败。
        room = getattr(task, "arrangement_retry_room", None)
        return (
            room in task.plan
            and len(task.plan) > 1
            and tuple(failure["rooms"]) == (room,)
            and not failure.get("dependency")
            and not getattr(task, "arrangement_failures", None)
            and cls._is_ordinary_facility_arrangement(task)
            and (
                failure["reason"].startswith(
                    (
                        "干员确认",
                        "检测到干员选择错误",
                        "检测到安排干员未成功",
                        "两次滑动后整页干员及位置均未变化",
                    )
                )
                or failure["reason"].endswith("返回房间重试")
                or TrainingSubmissionUnconfirmed.retained_slot(task, failure)
                is not None
            )
        )

    def _restore_legacy_room_failure(self, task, failure):
        room = task.arrangement_retry_room
        saved = failure["snapshot"]
        names = set(saved["plan"].get(room, ()))
        # 从失败时的整项快照中提取旧读数，保留此后已发生的相关变化。
        saved.pop("backup_group_tasks", None)
        for key in (
            "plan",
            "effective_plan",
            "room_observations",
            "facilities",
            "products",
        ):
            if key in saved:
                saved[key] = {room: saved[key][room]} if room in saved[key] else {}
        saved["observations"] = {
            name: value
            for name, value in saved["observations"].items()
            if name in names or value[0] == room
        }
        if "card_moods" in saved:
            saved["card_moods"] = {
                name: value
                for name, value in saved["card_moods"].items()
                if name in names
            }
        if "reservations" in saved:
            reserved, slots = saved["reservations"]
            saved["reservations"] = (
                sorted(names.intersection(reserved)),
                [slot for slot in slots if slot[0] == room],
            )
        if groups := saved.get("correction_groups"):
            relevant = self._task_failure_snapshot(
                task, (room,), arrangement_room=room
            )["correction_groups"]
            saved["correction_groups"] = {
                group: groups[group] for group in groups.keys() & relevant.keys()
            }
        failure["arrangement_room"] = room
        task.arrangement_failures = {room: failure}

    def _resume_failed_tasks(self):
        self._discard_legacy_ordinary_requests()
        self._discard_legacy_recovery_checks()
        self._discard_legacy_run_order_waits()
        waiting_for_initial_charge = getattr(
            self, "_initial_fia_checked", False
        ) and any(getattr(task, "initial_fia", False) for task in self.tasks)
        for task in list(self.tasks):
            if waiting_for_initial_charge or self._is_startup_priority_task(task):
                # 实读完成或任务本身是读取前置时，不保留旧门控的观察挂起。
                task.__dict__.pop("startup_observation_pending", None)
            failure = getattr(task, "execution_failure", None)
            if failure and failure.get("workshop"):
                from arknights_mower.solvers.base_scheduler.workshop_restoration import (
                    workshop_observation,
                )

                restore = getattr(task, "workshop_restore", None)
                if workshop_observation(self.op_data, restore) != failure["snapshot"]:
                    # 借人前取消的请求仍可重排。只有待归位的原班沿用原执行时间。
                    if restore:
                        task.execution_retained = True
                    else:
                        task.__dict__.pop("execution_retained", None)
                    del task.execution_failure
                    logger.debug("加工原班相关观测已更新，可重新核对")
                continue
            if (
                task.type == TaskTypes.NOT_SPECIFIC
                and isinstance(task.plan, dict)
                and task.plan.get("") == []
            ):
                task.plan = {room: row for room, row in task.plan.items() if room != ""}
                if failure and tuple(failure.get("rooms", ())) == ("",):
                    del task.execution_failure
                    task.execution_retained = True
                    failure = None
                elif failure:
                    # 清理旧快照的占位行，避免把它当成实房间的安排变化。
                    saved_plan = failure.get("snapshot", {}).get("plan", {})
                    if saved_plan.get("") == []:
                        del saved_plan[""]
            if (
                failure
                and (refresh := getattr(task, "maa_refresh_until", None)) is not None
                and self._scheduler_now() >= refresh
            ):
                del task.execution_failure
                del task.maa_refresh_until
                task.execution_retained = True
                continue
            if failure:
                from arknights_mower.utils.retained_recovery import (
                    completed_ordinary_rest_request,
                )

                if completed_ordinary_rest_request(self.op_data, task):
                    self.tasks = [
                        pending for pending in self.tasks if pending is not task
                    ]
                    logger.debug("普通下班目标已实际入住，完成原请求：%s", task)
                    continue
            if failure and (trainee := getattr(task, "mastery_trainee_wait", None)):
                from arknights_mower.utils.mastery_schedule import (
                    trainee_runtime_conflict,
                )

                if trainee_runtime_conflict(self, trainee):
                    continue
                del task.execution_failure
                del task.mastery_trainee_wait
                task.execution_retained = True
                continue
            if failure and (waiting := getattr(task, "mastery_mood_wait", None)):
                from arknights_mower.utils.mastery_mood import (
                    support_mood_context,
                    support_mood_shortages,
                )

                changed = (
                    support_mood_context(waiting["plan_id"], self.op_data)
                    != waiting["context"]
                )
                shortages = support_mood_shortages(self.op_data, waiting["required"])
                observation_pending = getattr(
                    task, "mastery_mood_observation_pending", False
                ) and not any(
                    pending is not task
                    and pending.time <= self._scheduler_now() + timedelta(minutes=1)
                    for pending in task_view(
                        self.tasks, TaskScope.DISPATCH, self.op_data
                    )
                )
                replacement_ready = any(
                    not support_mood_shortages(self.op_data, required)
                    for required in waiting.get("alternatives", ())
                )
                if (
                    not config.conf.assistant_follows_schedule
                    and not changed
                    and shortages
                    and not observation_pending
                    and not replacement_ready
                ):
                    continue
                del task.execution_failure
                del task.mastery_mood_wait
                task.execution_retained = True
                continue
            if failure and (pending := getattr(task, "credit_shop_pending", None)):
                if CreditShop.can_resume(self.recog, pending):
                    del task.execution_failure
                continue
            if failure and getattr(task, "clue_access_record_pending", False):
                if self._clue_access_record_cleared():
                    del task.execution_failure
                    del task.clue_access_record_pending
                continue
            if failure and getattr(task, "clue_receipt_pending", False):
                self._resume_clue_receipt(task, self._clue_receipt_observation())
                continue
            predecessors = getattr(task, "product_shift_predecessors", ())
            if failure and predecessors:
                dispatch = task_view(self.tasks, TaskScope.DISPATCH, self.op_data)
                if any(
                    any(queued is predecessor for queued in self.tasks)
                    and (
                        getattr(predecessor, "product_shift_locked", False)
                        or getattr(predecessor, "backup_shift_active", False)
                        or any(queued is predecessor for queued in dispatch)
                    )
                    for predecessor in predecessors
                ):
                    continue
            if failure and getattr(task, "process_recovery_fia_wait", False):
                fia = self.op_data.operators.get("菲亚梅塔")
                if (
                    fia is None
                    or (dorm_candidate_mood(self.op_data, fia.name) or 0) < 24
                ):
                    continue
            if failure and "arrangement_room" not in failure:
                if self._legacy_selection_failure(task, failure) and not predecessors:
                    self._restore_legacy_room_failure(task, failure)
                elif predecessors or self._failure_snapshot_changed(task, failure):
                    self._resume_observed_task(task)
                else:
                    continue
            if getattr(task, "arrangement_failures", None):
                self._resume_arrangement_rooms(task)
        self._hold_empty_manufacture_switches()
        self._hold_empty_run_order_tasks()
