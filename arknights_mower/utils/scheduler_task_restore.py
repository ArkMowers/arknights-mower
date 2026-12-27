"""迁移存档中的任务本身，再按原对象身份恢复任务间的引用。"""

import copy

from arknights_mower.utils.config.plan import migrate_backup_tasks
from arknights_mower.utils.scheduler_task import (
    SchedulerTask,
    merge_restored_waiting_shifts,
    retain_mastery_backup_tasks,
)

_PREDECESSORS = (
    "group_shift_predecessors",
    "product_shift_predecessors",
    "mastery_backup_predecessors",
)


def _copy_task_payload(source):
    """每个任务独立复制可变状态，前置和救急让行目标由队列统一回接。"""
    if type(source) is not SchedulerTask:
        return copy.deepcopy(source)
    task = copy.copy(source)
    for field in (*_PREDECESSORS, "emergency_priority_yield"):
        vars(task).pop(field, None)
    task.__dict__ = copy.deepcopy(vars(task), {id(source): task})
    return task


def _restore_links(source, task, owners):
    for field in _PREDECESSORS:
        if not hasattr(source, field):
            continue
        # 不在队列中的前置仍供后续核验，只有明确退役的前置才解除。
        remaining = tuple(
            owner
            for previous in getattr(source, field)
            if (owner := owners.get(id(previous), previous)) is not None
        )
        setattr(task, field, remaining)

    handoff = getattr(source, "emergency_priority_yield", None)
    if handoff is not None:
        target, finish = handoff
        owner = owners.get(id(target))
        if owner is None:
            vars(task).pop("emergency_priority_yield", None)
        else:
            # 任务能否派发、是否仍在让行窗口内，仍由正常调度复核。
            task.emergency_priority_yield = (owner, finish)


def restore_scheduler_tasks(tasks, waiting, old_names, new_names, indices, *, retired):
    """返回活动队列和等待区。等待区沿用合并后的原任务，保留其时间和身份。"""

    def migrate(source):
        migrated = migrate_backup_tasks(
            [source],
            old_names,
            new_names,
            indices,
            retired=retired,
            copy_task=_copy_task_payload,
        )
        return migrated[0] if migrated else None

    # 未登记的前置仍保留原引用。已登记的 None 表示迁移时明确移除。
    owners = {}
    suspended = merge_restored_waiting_shifts(waiting, replacements=owners)
    # 不可合并的等待记录可能重复指向同一对象。保留各个位置，只原地迁移和重连一次。
    distinct = {id(task): task for task in suspended}
    removed = set()
    pairs = []
    pending = []
    for task in distinct.values():
        migrated = migrate(task)
        if migrated is None:
            removed.add(id(task))
            continue
        if hasattr(task, "backup_shift_conditions"):
            task.backup_shift_conditions = migrated.backup_shift_conditions
        pairs.append((task, task))
        pending.extend(getattr(task, "mastery_backup_predecessors", ()))
    if removed:
        suspended = [task for task in suspended if id(task) not in removed]
        for key, owner in owners.items():
            if id(owner) in removed:
                owners[key] = None

    def restore_once(source):
        key = id(source)
        if key not in owners:
            task = migrate(source)
            owners[key] = task
            if task is not None:
                pairs.append((source, task))
                pending.extend(getattr(source, "mastery_backup_predecessors", ()))
        return owners[key]

    active = []
    for source in tasks:
        if id(source) in owners and hasattr(source, "group_shift_waiting"):
            continue
        if (task := restore_once(source)) is not None:
            active.append(task)

    # 专精可单独持有队列之外的副表前置。沿引用迭代迁移，避免复活退役安排。
    while pending:
        restore_once(pending.pop())

    for source, task in pairs:
        _restore_links(source, task, owners)
    retain_mastery_backup_tasks(active, suspended)
    return active, suspended
