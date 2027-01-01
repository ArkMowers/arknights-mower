import copy

from arknights_mower.solvers.base_scheduler.workshop_restoration import (
    WorkshopRestorationMixin,
    workshop_checkpoint,
)
from arknights_mower.solvers.record import (
    get_inventory_counts,
    save_current_state,
    save_exception,
)
from arknights_mower.utils import config
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.device.adb_client.server import SharedADBError
from arknights_mower.utils.device.recovery import DeviceRecoveryError
from arknights_mower.utils.log import logger
from arknights_mower.utils.scheduler_task import (
    TaskScope,
    TaskTypes,
    protect_priority_tasks,
    staffing_recognizer,
    task_view,
    try_workshop_tasks,
)
from arknights_mower.utils.workshop_limits import WorkshopSelectionBlocked


class _BorrowingCancelled(Exception):
    """原班无法确认或保存，结束本轮借人。"""


class WorkshopBatchMixin(WorkshopRestorationMixin):
    """按调度队列连续安排加工干员，结束后统一恢复原班和宿舍。"""

    def _save_workshop_state(self):
        try:
            saved = save_current_state()
        except (MowerExit, DeviceRecoveryError, SharedADBError):
            raise
        except Exception:
            logger.debug("加工原班存档异常", exc_info=True)
            saved = False
        if not saved and not getattr(self, "_workshop_save_failed", False):
            logger.warning(
                "加工原班存档失败，暂不进行新的借调", extra={"log_room": "factory"}
            )
        self._workshop_save_failed = not saved
        return saved

    def craft_material(self):
        first_task = self.task
        if getattr(first_task, "workshop_restore", None):
            return self._resume_workshop_restoration(first_task)
        if (
            first_task.type == TaskTypes.WORKSHOP
            and not first_task.plan
            and self._read_missing_workshop_moods(refresh=True)
        ):
            try_workshop_tasks(self.op_data, self.tasks)
        restore_plan = {}
        last_agent = None
        processed_agents = set()
        self._workshop_batch_owner = first_task
        try:
            while True:
                try:
                    agent = self._craft_material(restore_plan)
                    if agent is False:
                        last_agent = None
                        break
                    if agent is not None:
                        last_agent = agent
                        processed_agents.add(agent)
                except _BorrowingCancelled as reason:
                    self._wait_for_workshop_observation(self.task, str(reason))
                    if self.task is first_task:
                        return False
                    break
                except (MowerExit, DeviceRecoveryError, SharedADBError):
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
            del self._workshop_batch_owner
            self.task = first_task

        if restore_plan and (
            len(restore_plan) > 1 or restore_plan["factory"] != [last_agent]
        ):
            try:
                logger.info("本轮加工结束，统一恢复干员位置")
                if self.agent_arrange(restore_plan, get_time=True) is False:
                    if getattr(first_task, "workshop_restore", None):
                        if self.tasks[0] is not first_task:
                            return False
                        return self._wait_for_workshop_observation(first_task)
                    return
            except (MowerExit, DeviceRecoveryError, SharedADBError):
                raise
            except Exception as e:
                if getattr(first_task, "workshop_restore", None):
                    logger.debug("加工后恢复干员异常", exc_info=True)
                    return self._wait_for_workshop_observation(first_task)
                save_exception(e)
                logger.exception("加工后恢复干员失败: %s", e)
                return
        self._finish_workshop_staffing(first_task, processed_agents)

    def _finish_workshop_staffing(self, first_task, processed_agents):
        if first_task.__dict__.pop("workshop_restore", None):
            first_task.__dict__.pop("execution_retained", None)
            for pending in self.tasks:
                pending.__dict__.pop("workshop_handoff", None)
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
        # 本次连续换人尚未结束，只有后续任务需要重新核算可用窗口。
        queue = getattr(self, "tasks", [])
        tasks = [t for t in queue if t is not first_task]
        op_data = getattr(self, "op_data", None)
        protect_priority_tasks(tasks, op_data=op_data, recog=staffing_recognizer(self))
        # 让行可能拆分其他换班，必须将剩余安排一并写回队列。
        if any(t is first_task for t in queue):
            queue[:] = [first_task, *tasks]
        task = next(iter(task_view(tasks, TaskScope.DISPATCH, op_data)), None)
        if task is None:
            return None
        if (
            task.type == TaskTypes.WORKSHOP
            and not task.plan
            and task.time <= self._scheduler_now()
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
            rows = self.get_agent_from_room("factory")
            if not rows or not rows[0].get("observed", True):
                if not getattr(self, "_workshop_roster_unknown", False):
                    logger.warning(
                        "未能确认加工站原班，本轮不借调干员",
                        extra={"log_room": "factory"},
                    )
                    self._workshop_roster_unknown = True
                raise _BorrowingCancelled("未能确认加工站原班")
            self._workshop_roster_unknown = False
            restore_plan["factory"] = [rows[0]["agent"] or task.meta_data]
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
        owner = getattr(self, "_workshop_batch_owner", None)
        previous = getattr(owner, "workshop_restore", None)

        def rollback():
            restore_plan.clear()
            restore_plan.update(previous_restore_plan)
            if owner is not None:
                if previous:
                    owner.workshop_restore = previous
                else:
                    owner.__dict__.pop("workshop_restore", None)
                    owner.__dict__.pop("execution_retained", None)
                task.__dict__.pop("workshop_handoff", None)

        if owner is not None:
            owner.workshop_restore = workshop_checkpoint(
                self.op_data, owner, task, restore_plan
            )
            owner.execution_retained = True
            if task is not owner:
                task.workshop_handoff = True
            try:
                saved = self._save_workshop_state()
            except (MowerExit, DeviceRecoveryError, SharedADBError):
                rollback()
                raise
            if not saved:
                rollback()
                raise _BorrowingCancelled("加工原班存档失败")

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
            rollback()
            self.back_to_infrastructure()
            logger.info(f"{task.meta_data}加工跳过：{reason}")
            return
        finally:
            self._workshop_selection_target = previous_selection_target
            self._workshop_room_handoff = previous_handoff
        if self.generate_product(task.meta_data, snapshot=snapshot) is False:
            return False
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
