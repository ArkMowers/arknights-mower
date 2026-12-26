"""Select backup groups without mutating actual or projected scheduling state."""

from dataclasses import dataclass

DEFAULT_BACKUP_GROUP = "default"


def selected_group_ids(selection):
    """Accept saved single-group state and concurrent group selections."""
    return (selection,) if isinstance(selection, str) else tuple(selection)


def normalize_backup_groups(groups):
    """Preserve legacy exclusions and make explicit exclusions symmetric."""
    result = [dict(group) for group in groups]
    ids = {group["id"] for group in result}
    if len(ids) != len(result):
        raise ValueError("副表分组标识不能重复")
    legacy = [
        group["id"]
        for group in result
        if group["id"] != DEFAULT_BACKUP_GROUP and "exclusive_with" not in group
    ]
    for group in result:
        key = group["id"]
        if "exclusive_with" not in group:
            group.setdefault("trigger", {})
            group["exclusive_with"] = (
                []
                if key == DEFAULT_BACKUP_GROUP
                else [other for other in legacy if other != key]
            )
            continue
        if "trigger" not in group:
            group["trigger"] = (
                {}
                if key == DEFAULT_BACKUP_GROUP
                else {"left": "True", "operator": "", "right": ""}
            )
        excluded = list(group["exclusive_with"])
        _validate_exclusions(group, excluded, ids)
        group["exclusive_with"] = excluded

    if DEFAULT_BACKUP_GROUP not in ids:
        result.insert(
            0,
            {
                "id": DEFAULT_BACKUP_GROUP,
                "name": "默认分组",
                "trigger": {},
                "exclusive_with": [],
            },
        )
    _complete_exclusions(result)
    return sorted(result, key=lambda group: group["id"] != DEFAULT_BACKUP_GROUP)


def _validate_exclusions(group, excluded, ids):
    targets = set(excluded)
    if len(excluded) != len(targets):
        raise ValueError("副表分组的互斥对象不能重复")
    if not targets.issubset(ids):
        raise ValueError(f"副表分组 {group['name']} 的互斥对象不存在")
    if group["id"] in targets:
        raise ValueError("副表分组不能与自身互斥")
    if targets and (
        group["id"] == DEFAULT_BACKUP_GROUP or DEFAULT_BACKUP_GROUP in targets
    ):
        raise ValueError("默认分组始终生效，不能配置分组互斥")


def _complete_exclusions(groups):
    # 已与其余自定义分组全部互斥的组无需补全，避免为旧排班再保存一份反向关系。
    custom_count = len(groups) - 1
    incoming = {
        group["id"]: []
        for group in groups
        if group["id"] != DEFAULT_BACKUP_GROUP
        and len(group["exclusive_with"]) < custom_count - 1
    }
    if not incoming:
        return
    for group in groups:
        for key in group["exclusive_with"]:
            if key in incoming:
                incoming[key].append(group["id"])
    # 先保留显式顺序，再按来源分组的声明顺序追加缺少的互斥。
    for group in groups:
        if sources := incoming.get(group["id"]):
            excluded = group["exclusive_with"]
            declared = set(excluded)
            excluded.extend(key for key in sources if key not in declared)


def select_group_ids(groups, eligible):
    selected = [DEFAULT_BACKUP_GROUP]
    active = {DEFAULT_BACKUP_GROUP}
    for group in groups:
        key = group["id"]
        if key == DEFAULT_BACKUP_GROUP or key not in eligible:
            continue
        if active.isdisjoint(group["exclusive_with"]):
            selected.append(key)
            active.add(key)
    return tuple(selected)


@dataclass(frozen=True)
class BackupSelection:
    group_id: str | tuple[str, ...]
    conditions: list[bool]

    @property
    def group_ids(self):
        return selected_group_ids(self.group_id)


def backup_group_ids(backup):
    return getattr(backup, "group_ids", [DEFAULT_BACKUP_GROUP])


def select_exclusive_backups(backups, eligible, groups, *, current=()):
    """A shared exclusive backup reserves every selected membership once."""
    flags = list(eligible)
    exclusive = [
        index
        for index, backup in enumerate(backups)
        if flags[index] and getattr(backup, "backup_type", "global") == "exclusive"
    ]
    occupied = set()
    for index in sorted(
        exclusive, key=lambda index: not (index < len(current) and current[index])
    ):
        memberships = set(backup_group_ids(backups[index])).intersection(groups)
        flags[index] = memberships.isdisjoint(occupied)
        if flags[index]:
            occupied.update(memberships)
    return flags


def select_backup_plans(
    backups, groups, evaluate, *, current_group="default", current=()
):
    groups = normalize_backup_groups(groups)
    selected = select_group_ids(
        groups,
        {
            group["id"]
            for group in groups
            if group["id"] != DEFAULT_BACKUP_GROUP and evaluate(group["trigger"])
        },
    )
    active = set(selected)
    flags = [
        bool(evaluate(backup.trigger))
        if not active.isdisjoint(backup_group_ids(backup))
        else False
        for backup in backups
    ]
    flags = select_exclusive_backups(backups, flags, active, current=current)
    return BackupSelection(selected[0] if len(selected) == 1 else selected, flags)
