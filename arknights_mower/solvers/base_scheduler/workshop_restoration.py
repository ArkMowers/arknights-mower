"""加工中断后的原班核对。存档只记录换人所需的信息，不重放加工操作。"""

import copy

from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.device.adb_client.server import SharedADBError
from arknights_mower.utils.device.recovery import DeviceRecoveryError
from arknights_mower.utils.log import logger


def _slot_plan(data, room, index):
    row = data.plan.get(room, ())
    if index >= len(row):
        return None
    slot = row[index]
    return getattr(slot, "agent", slot)


def workshop_checkpoint(data, first, task, plan):
    """连续加工始终沿用首次借人时的原班和各槽排班。"""
    previous = getattr(first, "workshop_restore", {})
    layout = dict(previous.get("layout", {}))
    for room, row in plan.items():
        for index, name in enumerate(row):
            if name != "Current":
                layout.setdefault((room, index), _slot_plan(data, room, index))
    return {
        "plan": copy.deepcopy(plan),
        "layout": layout,
        "agents": previous.get("agents", set()) | {task.meta_data},
    }


def workshop_observation(data, state):
    if state is None:
        # 借人前没有发生换班。下次正常巡检读到实际原班后再尝试保存。
        return {
            "rooms": {"factory": getattr(data, "room_observations", {}).get("factory")}
        }
    names = set(state["agents"])
    slots = state["layout"]
    names.update(state["plan"][room][index] for room, index in slots)
    return {
        "layout": {slot: _slot_plan(data, *slot) for slot in slots},
        "positions": {
            name: (op.current_room, op.current_index)
            for name, op in data.operators.items()
            if name in names or (op.current_room, op.current_index) in slots
        },
        "rooms": {
            room: getattr(data, "room_observations", {}).get(room)
            for room in state["plan"]
        },
    }


class WorkshopRestorationMixin:
    def _read_workshop_restoration(self, state):
        """仅归还仍由本批占用或腾空的槽位，不能覆盖后来换班的干员。"""
        remaining = {}
        data = self.op_data
        for room, targets in state["plan"].items():
            if room != "factory" and room not in data.plan:
                continue
            self.back_to_infrastructure()
            self._protect_priority_tasks()
            if self.tasks[0] is not self.task:
                return None
            self.enter_room(room)
            rows = self.get_agent_from_room(room)
            for i, name in enumerate(targets):
                if name == "Current" or state["layout"][room, i] != _slot_plan(
                    data, room, i
                ):
                    continue
                if i >= len(rows) or not rows[i].get("observed", True):
                    self.back_to_infrastructure()
                    return None
                occupant = rows[i]["agent"]
                if occupant == name:
                    continue
                if occupant and (room != "factory" or occupant not in state["agents"]):
                    continue
                operator = data.operators.get(name)
                if (
                    operator
                    and operator.current_room
                    and operator.current_room != "factory"
                    and (operator.current_room, operator.current_index) != (room, i)
                ):
                    continue
                remaining.setdefault(room, ["Current"] * len(rows))[i] = name
        self.back_to_infrastructure()
        return remaining

    def _wait_for_workshop_observation(self, task, reason=None):
        state = getattr(task, "workshop_restore", None)
        reason = reason or "加工原班尚未确认，相关房间有新观测后再核对"
        task.execution_failure = {
            "reason": reason,
            "rooms": tuple(state["plan"]) if state else ("factory",),
            "snapshot": workshop_observation(self.op_data, state),
            "dependency": True,
            "workshop": True,
        }
        if state is None:
            return False
        if not state.get("warned"):
            logger.warning(
                reason,
                extra={"log_room": "factory", "log_agents": sorted(state["agents"])},
            )
            state["warned"] = True
        self._save_workshop_state()
        return False

    def _resume_workshop_restoration(self, task):
        state = task.workshop_restore
        try:
            remaining = self._read_workshop_restoration(state)
            if remaining:
                self._protect_priority_tasks()
                if self.tasks[0] is not task:
                    return False
                self.agent_arrange(remaining, get_time=True)
                remaining = self._read_workshop_restoration(state)
        except (MowerExit, DeviceRecoveryError, SharedADBError):
            raise
        except Exception:
            logger.debug("加工原班复核异常", exc_info=True)
            remaining = None
        if self.tasks[0] is not task:
            return False
        if remaining != {}:
            return self._wait_for_workshop_observation(task)
        logger.info(
            "加工中断后已核对原班",
            extra={"log_room": "factory", "log_agents": sorted(state["agents"])},
        )
        # 中断时正在加工的后续干员也不能从旧任务重新提交。
        self.tasks[:] = [
            t for t in self.tasks if not getattr(t, "workshop_handoff", False)
        ]
        self._finish_workshop_staffing(task, state["agents"])
        return True
