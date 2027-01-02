"""公招位操作。仓库保留扫描原值，显示库存扣除排队和扫描后实际使用的许可。"""

import json
from time import time

from arknights_mower.solvers import record
from arknights_mower.utils import recruitment_manual as manual
from arknights_mower.utils.recruitment_record import current_slots
from arknights_mower.utils.recruitment_refresh import refresh_spent_after

_ACTIVE = "status IN ('queued','running')"
_FIELDS = (
    "id,slot,action,params,rush,status,updated_at,error,hire_at,rush_at,refresh_at"
)


class Conflict(Exception):
    pass


def _binding_id(binding):
    return binding["binding_id"] if binding else None


def _decode(row):
    item = dict(zip(_FIELDS.split(","), row))
    item.update(json.loads(item.pop("params")))
    item["rush"] = bool(item["rush"])
    return item


def _active(db, key):
    return [
        _decode(row)
        for row in db.execute(
            f"SELECT {_FIELDS} FROM recruitment_action WHERE binding_id IS ? AND {_ACTIVE} ORDER BY id",
            (key,),
        )
    ]


def _manual(db, key):
    return [
        manual._decode(manual._raw(db, row[0]))
        for row in db.execute(
            "SELECT id FROM recruitment_manual_selection WHERE account_binding_id IS ? AND status IN ('queued','awaiting_choice') ORDER BY id DESC",
            (key,),
        )
    ]


def _stock(db, key, active, entries):
    stock = {}
    for name, count, at in db.execute(
        "SELECT i.item_name,i.count,u.observed_at FROM inventory i "
        "LEFT JOIN workshop_inventory_updates u ON u.item_name=i.item_name "
        "WHERE i.item_name IN ('招聘许可','加急许可')"
    ):
        if type(count) is not int or count < 0:
            continue
        kind = "hire" if name == "招聘许可" else "rush"
        at = at if isinstance(at, (int, float)) and at > 0 else None
        spent = db.execute(
            f"SELECT count(*) FROM recruitment_action WHERE binding_id IS ? AND {kind}_at > ?",
            (key, at or 0),
        ).fetchone()[0]
        reserved = sum(
            1
            for item in active
            if not item[f"{kind}_at"]
            and (item["action"] == kind or (kind == "rush" and item["rush"]))
        )
        if kind == "hire":
            # 自动公招没有排队记录，只有同一轮确认成功的开始事件才计入消耗。
            spent += db.execute(
                "SELECT count(*) FROM recruitment_event c JOIN recruitment_event r "
                "ON r.event_id=json_extract(c.payload_json,'$.request_event_id') "
                "WHERE c.kind='start_confirmed' AND c.occurred_at>? "
                "AND json_extract(c.payload_json,'$.account_binding_id') IS ? "
                "AND json_extract(r.payload_json,'$.automatic')=1",
                (at or 0, key),
            ).fetchone()[0]
            spent += db.execute(
                "SELECT count(*) FROM recruitment_manual_selection WHERE account_binding_id IS ? AND applied_at > ?",
                (key, at or 0),
            ).fetchone()[0]
            reserved += sum(x["status"] == "queued" for x in entries)
        stock[kind] = dict(
            count=max(0, count - spent - reserved),
            observed_at=at,
            reserved=reserved,
            spent=spent,
        )
    return stock


def snapshot():
    with record._conn() as db:
        db.execute("BEGIN")
        binding = manual._read_binding(db)
        key = _binding_id(binding)
        active, entries = _active(db, key), _manual(db, key)
        latest = db.execute(
            "SELECT observed_at,available,remaining_seconds,progress_percent,source,capacity,event_cursor "
            "FROM recruitment_refresh_observation WHERE binding_id IS ? ORDER BY id DESC LIMIT 1",
            (key,),
        ).fetchone()
        office = (
            dict(
                zip(
                    (
                        "observed_at",
                        "available",
                        "remaining_seconds",
                        "progress_percent",
                        "source",
                        "capacity",
                    ),
                    latest[:-1],
                )
            )
            if latest and not refresh_spent_after(db, key, latest[-1])
            else None
        )
        errors = [
            dict(id=i, slot=s, action=action, error=e, updated_at=t)
            for i, s, action, e, t in db.execute(
                "SELECT id,slot,action,error,updated_at FROM recruitment_action WHERE status='failed' AND id IN ("
                "SELECT max(id) FROM recruitment_action WHERE binding_id IS ? GROUP BY slot)",
                (key,),
            )
        ]
        return dict(
            slots=current_slots(db, binding),
            actions=active,
            errors=errors,
            manual=entries,
            office=office,
            stock=_stock(db, key, active, entries),
        )


def hire_choice(tags, minutes=None):
    if minutes is None:
        minutes = 230 if "支援机械" in tags else 60 if "新手" in tags else 540
    combination = manual.timed_combination(tags, minutes)
    return dict(
        tags=tags,
        minutes=minutes,
        level=combination["stars"],
        result=[
            dict(id=op["char_id"], name=op["name"], star=op["stars"])
            for op in combination["candidates"]
        ],
        choosed=False,
    )


def _validate(data):
    if not isinstance(data, dict) or data.get("action") not in (
        "hire",
        "rush",
        "refresh",
        "collect",
        "check",
    ):
        raise ValueError("公招操作无效")
    fields = {"slot", "action", "version"}
    if data["action"] == "hire":
        fields.add("tags")
        if "minutes" in data:
            fields.add("minutes")
            if type(data["minutes"]) is not int:
                raise ValueError("招募时长无效")
        tags = data.get("tags")
        if (
            not isinstance(tags, list)
            or len(tags) > 3
            or any(not isinstance(x, str) or not x for x in tags)
            or len(set(tags)) != len(tags)
        ):
            raise ValueError("最多选择三个不同的标签")
    if data["action"] == "rush":
        for field in ("parent_id", "manual_id"):
            if field in data:
                fields.add(field)
                if type(data[field]) is not int or data[field] < 1:
                    raise ValueError("招募编号无效")
    if (
        set(data) != fields
        or type(data["slot"]) is not int
        or not 1 <= data["slot"] <= 4
        or (
            not (data["action"] == "check" and data["version"] is None)
            and (not isinstance(data["version"], str) or not data["version"])
        )
    ):
        raise ValueError("请先更新公招位信息")


def submit(data):
    _validate(data)
    slot, action = data["slot"], data["action"]
    with record._conn() as db:
        db.execute("BEGIN IMMEDIATE")
        binding = manual._read_binding(db)
        key = _binding_id(binding)
        current = current_slots(db, binding)[slot - 1]
        if current.get("version") != data["version"] or (
            action != "check" and current.get("collected")
        ):
            raise Conflict("公招位已变化，请重新选择")
        active, entries = _active(db, key), _manual(db, key)
        parent = next((a for a in active if a["slot"] == slot), None)
        entry = next((x for x in entries if x["slot"] == slot), None)
        if entry and entry["status_detail"] == "starting":
            raise Conflict("正在确认招募是否开始，请更新公招位后重试")
        if _stock(db, key, active, entries).get(action, {}).get("count") == 0:
            raise Conflict("许可不足，请核对仓库库存")
        if parent or "parent_id" in data:
            if (
                not parent
                or parent["id"] != data.get("parent_id")
                or "manual_id" in data
                or parent["action"] != "hire"
                or parent["status"] != "queued"
                or parent["rush"]
            ):
                raise Conflict("这个公招位已有操作或已开始执行")
            db.execute(
                "UPDATE recruitment_action SET rush=1,updated_at=? WHERE id=?",
                (time(), parent["id"]),
            )
        else:
            params = dict(version=data["version"])
            state = current["state"]
            if action == "check":
                if entry and entry["status"] == "queued":
                    raise Conflict("该公招位已有招募请求")
                if entry:
                    params.update(entry_id=entry["id"], original=entry["tags"])
            elif entry and entry["status"] == "queued" or "manual_id" in data:
                if (
                    not entry
                    or entry["status"] != "queued"
                    or entry["id"] != data.get("manual_id")
                    or state != "available"
                ):
                    raise Conflict("手动招募已变化")
                params.update(
                    manual_id=entry["id"],
                    tags=entry["selected_tags"],
                    original=entry["tags"],
                )
            elif action in ("hire", "refresh"):
                original = [t["tag"] for t in current["tags"] or []]
                if (
                    state != "available"
                    or len(set(original)) != 5
                    or (
                        entry
                        and (action == "hire" or set(entry["tags"]) != set(original))
                    )
                ):
                    raise Conflict("请重新读取标签或处理稀有标签")
                params.update(original=original, entry_id=entry and entry["id"])
                if action == "hire":
                    if not set(data["tags"]) <= set(original):
                        raise ValueError("所选标签不属于当前公招位")
                    params.update(
                        tags=data["tags"],
                        minutes=hire_choice(data["tags"], data.get("minutes"))[
                            "minutes"
                        ],
                    )
            else:
                finish = current["observed_finish_at"] or current["expected_finish_at"]
                if action == "rush" and (
                    state != "recruiting" or not finish or finish <= time()
                ):
                    raise Conflict("没有可加急的招募")
                if action == "collect" and not (
                    state == "completed"
                    or (state == "recruiting" and finish and finish <= time())
                ):
                    raise Conflict("还没到预计完成时间")
                params.update(finish=finish)
            db.execute(
                "INSERT INTO recruitment_action(binding_id,slot,action,params,status,updated_at) VALUES(?,?,?,?,'queued',?)",
                (key, slot, action, json.dumps(params), time()),
            )
        db.commit()


def cancel(action_id, rush_only):
    with record._conn() as db:
        db.execute("BEGIN IMMEDIATE")
        key = _binding_id(manual._read_binding(db))
        change = "rush=0" if rush_only else "status='cancelled'"
        if not db.execute(
            f"UPDATE recruitment_action SET {change},updated_at=? WHERE id=? AND binding_id IS ? AND status='queued' AND rush=?",
            (time(), action_id, key, int(rush_only)),
        ).rowcount:
            raise Conflict("操作已变化或已开始执行，无法撤回")
        db.commit()


def restore_pending(scheduler):
    """调度器启动时只恢复未派发的操作。中断时可能已经点过确认，不能重放。"""
    from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes

    with record._conn() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "UPDATE recruitment_action SET status='failed',error=?,updated_at=? WHERE status='running'",
            ("上次执行中断，请核对公招位", time()),
        )
        # 上次进程已退出。手动选择仍需按原规则核对空位和全部标签。
        db.execute(
            "UPDATE recruitment_manual_selection SET status_detail=NULL,updated_at=? "
            "WHERE status='queued' AND status_detail='starting'",
            (time(),),
        )
        db.commit()
    if (waiting() or manual.get_queued_for_slots()) and not any(
        task.type == TaskTypes.RECRUIT
        and getattr(task, "meta_data", "") == "recruit_actions"
        and not getattr(task, "retains_execution", False)
        and not getattr(task, "execution_failure", None)
        for task in scheduler.tasks
    ):
        scheduler.tasks.append(
            SchedulerTask(task_type=TaskTypes.RECRUIT, meta_data="recruit_actions")
        )


def waiting():
    with record._conn() as db:
        key = _binding_id(manual._read_binding(db))
        return [a["id"] for a in _active(db, key) if a["status"] == "queued"]


def claim(action_id):
    with record._conn() as db:
        db.execute("BEGIN IMMEDIATE")
        binding = manual._read_binding(db)
        key = _binding_id(binding)
        item = next(
            (
                a
                for a in _active(db, key)
                if a["id"] == action_id and a["status"] == "queued"
            ),
            None,
        )
        if not item:
            return None
        slot = item["slot"]
        entry = next((x for x in _manual(db, key) if x["slot"] == slot), None)
        expected = item.get("manual_id") or item.get("entry_id")
        changed = current_slots(db, binding)[slot - 1].get("version") != item["version"]
        valid = not changed and expected == (entry and entry["id"])
        if entry:
            valid = valid and (
                entry["status"] == "awaiting_choice"
                if not item.get("manual_id")
                else entry["status"] == "queued"
                and entry["selected_tags"] == item["tags"]
            )
        if valid:
            status, error = "running", None
        elif changed and item["action"] == "collect":
            # 排队期间已读到新状态，不能拿旧请求收取另一轮招募。
            status, error = "skipped", None
        else:
            status, error = "failed", "公招位已变化，请重新选择"
        db.execute(
            "UPDATE recruitment_action SET status=?,error=?,updated_at=? WHERE id=?",
            (status, error, time(), action_id),
        )
        db.commit()
        return item if valid else None


def check_running(item):
    with record._conn() as db:
        key = _binding_id(manual._read_binding(db))
        if not db.execute(
            "SELECT 1 FROM recruitment_action WHERE id=? AND binding_id IS ? AND status='running'",
            (item["id"], key),
        ).fetchone():
            raise Conflict("账号或操作已变化")


def spent(item, kind):
    if kind not in ("hire", "rush", "refresh"):
        raise ValueError("公招消耗类型无效")
    with record._conn() as db:
        db.execute(
            f"UPDATE recruitment_action SET {kind}_at=? WHERE id=? AND status='running'",
            (time(), item["id"]),
        )
        db.commit()


def finish(item, error=None, *, skipped=False):
    with record._conn() as db:
        if skipped:
            # 记录器写入失败时不会中断游戏操作，不能把旧的完成状态当成新读数。
            binding = manual._read_binding(db)
            current = current_slots(db, binding)[item["slot"] - 1]
            if current.get("version") == item["version"]:
                error = "未能保存公招位状态"
        status = "failed" if error else "skipped" if skipped else "succeeded"
        db.execute(
            "UPDATE recruitment_action SET status=?,error=?,updated_at=? WHERE id=? AND status='running'",
            (status, error, time(), item["id"]),
        )
        db.commit()
