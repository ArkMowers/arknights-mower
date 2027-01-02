"""合并工作岗位和宿舍目标，声明换班与产物切换共用的等待原因。"""

from arknights_mower.utils.operators import Operators
from arknights_mower.utils.plan import RIGHT_SIDE_ROOM_CAPACITY


def _merge_dorm_arrangement(plan: dict, dorm_plan: dict) -> None:
    """把同一轮演算出的动态床位直接并入下班任务。"""
    for room, names in dorm_plan.items():
        target = plan.setdefault(room, ["Current"] * len(names))
        for index, name in enumerate(names):
            if name != "Current":
                target[index] = name


def _merge_shift_transition(plan: dict, overlay: dict, op_data: Operators) -> None:
    """新换班位置覆盖旧位置；未执行的旧入住取消，不为它额外清床。"""
    destinations = {
        name: (room, index)
        for room, names in overlay.items()
        for index, name in enumerate(names)
        if name not in ("Current", "Free", "")
    }
    for room, names in plan.items():
        for index, name in enumerate(names):
            if name in destinations and destinations[name] != (room, index):
                names[index] = "Current"
    _merge_plan_overlay(plan, overlay, op_data)


def _merge_plan_overlay(plan: dict, overlay: dict, op_data: Operators) -> None:
    """把内存演算的一层结果覆盖到最终任务，不产生中间任务。"""
    for room, names in overlay.items():
        if room in RIGHT_SIDE_ROOM_CAPACITY:
            if not names:
                continue
            target = plan.setdefault(room, [])
            target.extend(["Current"] * (len(names) - len(target)))
        else:
            if room not in op_data.plan:
                continue
            target = plan.setdefault(room, ["Current"] * len(op_data.plan[room]))
            target.extend(
                ["Current"] * (min(len(names), len(op_data.plan[room])) - len(target))
            )
        for index, name in enumerate(names[: len(target)]):
            if name != "Current":
                target[index] = name


def _requires_direct_retry(task, room):
    return getattr(task, "arrangement_retry_room", None) == room or room in getattr(
        task, "arrangement_failures", ()
    )


def _assigned_operator_names(plan: dict) -> set[str]:
    return {
        name
        for room, names in plan.items()
        if not room.startswith("dormitory_")
        for name in names
        if name not in ("", "Current", "Free")
    }


class ProductSwitchDeferred(Exception):
    def __init__(
        self,
        message: str,
        *,
        ready_at=None,
        dependencies=(),
        rooms=(),
        room_deferrals=(),
        log_reason=None,
    ):
        super().__init__(message)
        self.ready_at = ready_at
        self.dependencies = tuple(dependencies)
        self.rooms = tuple(rooms)
        self.room_deferrals = tuple(room_deferrals)
        self.log_reason = log_reason


class ProductSwitchFailed(RuntimeError):
    def __init__(self, message, rooms):
        super().__init__(message)
        self.rooms = tuple(rooms)


class ProductSwitchPriorityDeferred(Exception):
    """整批操作尚未开始，等待已有关键任务完成后重新准入。"""


class GroupShiftBlocked(ProductSwitchDeferred):
    def __init__(
        self,
        groups=(),
        *,
        predecessors=(),
        recovery_names=(),
        recovery_reason="离岗成员的恢复床位",
        log_reason=None,
    ):
        self.groups = set(groups)
        self.predecessors = tuple(predecessors)
        self.recovery_names = tuple(recovery_names)
        waiting = (
            "前置换班确认"
            if self.predecessors
            else recovery_reason
            if self.recovery_names
            else "、".join(sorted(groups)) + "回班"
            if groups
            else "替班可用"
        )
        super().__init__(
            f"绑组依赖未解除，挂起换班，等待{waiting}", log_reason=log_reason
        )


class RunOrderMissed(Exception):
    """本次跑单已错过倒计时窗口，交回调度重新读单规划。"""

    def __init__(self, room):
        super().__init__("检测到漏单！")
        self.room = room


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
