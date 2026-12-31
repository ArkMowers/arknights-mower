# 用于记录Mower操作行为
import collections
import copy
import json
import os
import pickle
import re
import sqlite3
import traceback
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta
from threading import Event, Lock

from tzlocal import get_localzone

from arknights_mower.solvers import mood_history_query
from arknights_mower.utils import config
from arknights_mower.utils.activity_observations import snapshot_observations
from arknights_mower.utils.datetime import SERVER_ZONE
from arknights_mower.utils.log import logger
from arknights_mower.utils.path import get_path

battle_inventory_active = Event()
workshop_inventory_changed = Event()


# 全部 DB 表定义（建表/迁移检查进程内只跑一次，避免每调用重跑 CREATE TABLE + PRAGMA + commit）
_DB_TABLE_STMTS = (
    "CREATE TABLE IF NOT EXISTS growth_execution (id TEXT PRIMARY KEY, payload TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS growth_chip_restore (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS growth_catalyst_execution (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS agent_action ("
    "name TEXT,"
    "agent_current_room TEXT,"
    "current_room TEXT,"
    "is_high INTEGER,"
    "agent_group TEXT,"
    "mood REAL,"
    "current_time TEXT,"
    "related_operator TEXT,"
    "mood_event TEXT"
    ")",
    "CREATE TABLE IF NOT EXISTS saved_state (time TEXT,state BLOB)",
    "CREATE TABLE IF NOT EXISTS monthly_card_reminder ("
    "id INTEGER PRIMARY KEY CHECK(id = 1), game_day TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS maa_paradox_progress ("
    "id INTEGER PRIMARY KEY CHECK(id = 1), payload TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS maa_sss_progress ("
    "id INTEGER PRIMARY KEY CHECK(id = 1), payload TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS event_rerun_progress ("
    "event_key TEXT NOT NULL, stage TEXT NOT NULL, status TEXT NOT NULL,"
    "PRIMARY KEY (event_key, stage))",
    "CREATE TABLE IF NOT EXISTS garrison_progress ("
    "id INTEGER PRIMARY KEY CHECK(id = 1), payload TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS maa_copilot_progress ("
    "id INTEGER PRIMARY KEY CHECK(id = 1), payload TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS maa_event_shop_completion ("
    "activity_id TEXT NOT NULL, start_ts INTEGER NOT NULL,"
    "PRIMARY KEY (activity_id, start_ts))",
    "CREATE TABLE IF NOT EXISTS maa_blackflow_progress ("
    "id INTEGER PRIMARY KEY CHECK(id = 1), payload TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS maa_blackflow_boss_progress ("
    "id INTEGER PRIMARY KEY CHECK(id = 1), payload TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS trading_history ("
    "time INTEGER PRIMARY KEY,"
    "server_date TEXT,"
    "type TEXT,"
    "price INTEGER"
    ")",
    "CREATE TABLE IF NOT EXISTS inventory (item_name TEXT PRIMARY KEY, count INTEGER)",
    "CREATE TABLE IF NOT EXISTS inventory_last_confirmed (item_name TEXT PRIMARY KEY, count INTEGER)",
    "CREATE TABLE IF NOT EXISTS mastery_inventory_consumption ("
    "char_id TEXT NOT NULL, skill_index INTEGER NOT NULL, level INTEGER NOT NULL,"
    "PRIMARY KEY (char_id, skill_index, level))",
    "CREATE TABLE IF NOT EXISTS recycling_collection ("
    "event_id TEXT PRIMARY KEY, collected_at REAL NOT NULL,"
    "operators TEXT, materials TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS recycling_collection_time "
    "ON recycling_collection(collected_at)",
    "CREATE TABLE IF NOT EXISTS recycling_report_progress ("
    "event_id TEXT PRIMARY KEY, status TEXT NOT NULL, next_unit INTEGER NOT NULL DEFAULT 0,"
    "base_ms INTEGER, end_ms INTEGER)",
    "CREATE TABLE IF NOT EXISTS recycling_valuation ("
    "id INTEGER PRIMARY KEY CHECK(id = 1), payload TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS workshop_inventory_updates ("
    "item_name TEXT PRIMARY KEY, observed_at REAL NOT NULL)",
    "CREATE TABLE IF NOT EXISTS workshop_inventory_pending ("
    "item_name TEXT PRIMARY KEY, baseline INTEGER NOT NULL, directions INTEGER NOT NULL DEFAULT 3)",
    "CREATE TABLE IF NOT EXISTS log (time INTEGER,task TEXT,level TEXT,message TEXT)",
    "CREATE TABLE IF NOT EXISTS recruitment_event ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL UNIQUE,"
    "schema_version INTEGER NOT NULL, kind TEXT NOT NULL, slot INTEGER NOT NULL,"
    "run_id TEXT NOT NULL, tag_group_id TEXT, recruitment_id TEXT,"
    "occurred_at REAL NOT NULL, payload_json TEXT NOT NULL,"
    "source TEXT NOT NULL, link_status TEXT NOT NULL, app_version TEXT,"
    "resource_version TEXT, data_fingerprint TEXT, account_uid TEXT, server TEXT)",
    "CREATE INDEX IF NOT EXISTS recruitment_event_slot_id "
    "ON recruitment_event(slot, id)",
    "CREATE INDEX IF NOT EXISTS recruitment_event_kind_id "
    "ON recruitment_event(kind, id)",
    "CREATE INDEX IF NOT EXISTS recruitment_event_time "
    "ON recruitment_event(occurred_at)",
    "CREATE INDEX IF NOT EXISTS recruitment_event_group_kind "
    "ON recruitment_event(tag_group_id, kind, id)",
    "CREATE INDEX IF NOT EXISTS recruitment_event_recruitment_kind "
    "ON recruitment_event(recruitment_id, kind, id)",
    "CREATE TABLE IF NOT EXISTS recruitment_slot_state ("
    "slot INTEGER PRIMARY KEY, state_json TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS recruitment_refresh_observation ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, account_uid TEXT, channel_id TEXT,"
    "binding_id TEXT, observed_at REAL NOT NULL, source TEXT NOT NULL,"
    "available INTEGER NOT NULL, remaining_seconds INTEGER, progress_percent INTEGER,"
    "operators_json TEXT, staffing_changed INTEGER NOT NULL, event_cursor INTEGER NOT NULL,"
    "capacity INTEGER NOT NULL DEFAULT 3)",
    "CREATE INDEX IF NOT EXISTS recruitment_refresh_observation_account "
    "ON recruitment_refresh_observation(account_uid,channel_id,id)",
    "CREATE TABLE IF NOT EXISTS recruitment_potential_snapshot ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, snapshot_id TEXT NOT NULL UNIQUE,"
    "schema_version INTEGER NOT NULL, account_uid TEXT NOT NULL, channel_id TEXT NOT NULL,"
    "source TEXT NOT NULL, source_at REAL, observed_at REAL NOT NULL, recorded_at REAL NOT NULL,"
    "content_hash TEXT NOT NULL, roster_json TEXT NOT NULL, items_json TEXT)",
    "CREATE INDEX IF NOT EXISTS recruitment_potential_snapshot_account_observed "
    "ON recruitment_potential_snapshot(account_uid, channel_id, observed_at, id)",
    "CREATE INDEX IF NOT EXISTS recruitment_potential_snapshot_account_source "
    "ON recruitment_potential_snapshot(account_uid, channel_id, source_at, id)",
    "CREATE TABLE IF NOT EXISTS recruitment_account_binding ("
    "id INTEGER PRIMARY KEY CHECK(id=1), account_uid TEXT NOT NULL, channel_id TEXT NOT NULL,"
    "bound_at REAL NOT NULL, binding_id TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS recruitment_action ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, binding_id TEXT, slot INTEGER NOT NULL,"
    "action TEXT NOT NULL, params TEXT NOT NULL, rush INTEGER NOT NULL DEFAULT 0,"
    "status TEXT NOT NULL, updated_at REAL NOT NULL, error TEXT,"
    "hire_at REAL, rush_at REAL, refresh_at REAL)",
    "CREATE INDEX IF NOT EXISTS recruitment_action_binding "
    "ON recruitment_action(binding_id,status,slot)",
    "CREATE TABLE IF NOT EXISTS recruitment_manual_selection ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, slot INTEGER NOT NULL,"
    "tag_group_id TEXT NOT NULL, reason TEXT NOT NULL, expected_star INTEGER,"
    "tags_json TEXT NOT NULL, combinations_json TEXT NOT NULL,"
    "recommended_json TEXT, selected_tags_json TEXT, duration_minutes INTEGER,"
    "status TEXT NOT NULL, status_detail TEXT, account_uid TEXT, server TEXT,"
    "account_binding_id TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL,"
    "applied_at REAL)",
    "CREATE INDEX IF NOT EXISTS recruitment_manual_selection_slot_status "
    "ON recruitment_manual_selection(slot, status)",
    "CREATE INDEX IF NOT EXISTS recruitment_manual_selection_status_id "
    "ON recruitment_manual_selection(status, id)",
    "CREATE INDEX IF NOT EXISTS recruitment_manual_selection_group "
    "ON recruitment_manual_selection(tag_group_id)",
    "CREATE TABLE IF NOT EXISTS operation_history ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT,"
    "stage_id TEXT,"
    "run_count INTEGER,"
    "ap_cost INTEGER,"
    "started_at TEXT,"
    "finished_at TEXT,"
    "duration_seconds REAL,"
    "status TEXT,"
    "drop_json TEXT,"
    "created_at TEXT"
    ")",
)
_tables_created = False
_tables_lock = Lock()


def _ensure_tables(conn):
    """建表检查进程内只跑一次（表结构只在代码升级时变，重启后首访即建表）。"""
    global _tables_created
    if _tables_created:
        return
    with _tables_lock:
        if _tables_created:
            return
        conn.execute("DROP TRIGGER IF EXISTS inventory_observed")
        for stmt in _DB_TABLE_STMTS:
            conn.execute(stmt)
        if not any(
            row[1] == "capacity"
            for row in conn.execute(
                "PRAGMA table_info(recruitment_refresh_observation)"
            )
        ):
            # 旧版只接受分母为 3 的读数。
            conn.execute(
                "ALTER TABLE recruitment_refresh_observation ADD COLUMN capacity INTEGER NOT NULL DEFAULT 3"
            )
        pending_columns = {
            row[1]
            for row in conn.execute("PRAGMA table_info(workshop_inventory_pending)")
        }
        if "directions" not in pending_columns:
            conn.execute(
                "ALTER TABLE workshop_inventory_pending ADD COLUMN directions INTEGER NOT NULL DEFAULT 3"
            )
        agent_action_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(agent_action)").fetchall()
        }
        if "related_operator" not in agent_action_columns:
            conn.execute("ALTER TABLE agent_action ADD COLUMN related_operator TEXT")
        if "mood_event" not in agent_action_columns:
            conn.execute("ALTER TABLE agent_action ADD COLUMN mood_event TEXT")
        for name, column_type in (
            ("context_key", "TEXT"),
            ("current_index", "INTEGER"),
            ("mood_is_coarse", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if name not in agent_action_columns:
                conn.execute(
                    f"ALTER TABLE agent_action ADD COLUMN {name} {column_type}"
                )
        conn.execute(
            'CREATE INDEX IF NOT EXISTS agent_action_name_time ON agent_action(name, "current_time")'
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS agent_action_mood_directory "
            'ON agent_action(name, "current_time", mood) '
            "WHERE name IS NOT NULL AND TRIM(name) <> '' "
            'AND mood IS NOT NULL AND "current_time" IS NOT NULL'
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS agent_action_working_time "
            'ON agent_action("current_time", name) '
            "WHERE is_high = 1 AND current_room NOT LIKE 'dormitory%'"
        )
        conn.commit()
        _tables_created = True


@contextmanager
def _conn():
    """共享连接上下文：每次新开连接（避开 sqlite 跨线程复用），建表检查只跑一次。"""
    global _tables_created
    get_path("@app/tmp").mkdir(exist_ok=True)
    db_path = get_path("@app/tmp/data.db")
    # 数据库文件被删/首次 → 重置建表标记，下次连接重建表（防运行中丢库后 no-such-table）
    if not db_path.exists():
        _tables_created = False
    conn = sqlite3.connect(db_path)
    try:
        _ensure_tables(conn)
        yield conn
    finally:
        conn.close()


def _fetchall(sql, *params):
    """共享连接上执行只读查询（建表检查只跑一次）。"""
    with _conn() as conn:
        return conn.execute(sql, params).fetchall()


def save_agent_action(
    name,
    agent_current_room,
    current_room,
    is_high,
    agent_group,
    mood,
    related_operator=None,
    mood_event=None,
    current_time=None,
    context_key=None,
    current_index=None,
    mood_is_coarse=False,
):
    """写入一条心情历史；允许充能事件指定成对的展示时间。"""
    current_time = current_time or datetime.now()
    try:
        with _conn() as connection:
            connection.execute(
                """
                INSERT INTO agent_action (
                    name, agent_current_room, current_room, is_high,
                    agent_group, mood, current_time, related_operator, mood_event, context_key,
                    current_index, mood_is_coarse
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    name,
                    agent_current_room,
                    current_room,
                    int(is_high),
                    agent_group,
                    mood,
                    str(current_time),
                    related_operator,
                    mood_event,
                    context_key,
                    current_index,
                    int(mood_is_coarse),
                ),
            )
            connection.commit()
        logger.debug(
            f"Saved action to SQLite: Name: {name}, Agent's Room: {agent_current_room}, "
            f"Agent's group: {agent_group}, Current Room: {current_room}, "
            f"Is High: {is_high}, Current Time: {current_time}, Mood Event: {mood_event}"
        )
    except sqlite3.Error as e:
        logger.error(f"SQLite error: {e}")


# 记录干员进出站以及心情数据，将记录信息存入agent_action表里
def save_action_to_sqlite_decorator(func):
    def wrapper(
        self,
        name,
        mood,
        current_room,
        current_index,
        update_time=False,
        related_operator=None,
        mood_event=None,
        recorded_at=None,
        preserve_depletion_rate=False,
        *,
        group_transitions=None,
        sampled_at=None,
        learn_work_rate=True,
    ):
        agent = self.operators[name]  # 干员

        agent_current_room = agent.current_room  # 干员所在房间
        agent_is_high = agent.is_high()  # 是否高优先级

        # 调用原函数
        recovery_context = (
            {"group_transitions": group_transitions}
            if group_transitions is not None
            else {}
        )
        if sampled_at is not None:
            recovery_context["sampled_at"] = sampled_at
        if not learn_work_rate:
            recovery_context["learn_work_rate"] = False
        result = func(
            self,
            name,
            mood,
            current_room,
            current_index,
            update_time,
            preserve_depletion_rate=preserve_depletion_rate,
            **recovery_context,
        )
        if not update_time:
            return
        from arknights_mower.utils.emergency_recovery import mood_context

        save_agent_action(
            name,
            agent_current_room,
            current_room,
            agent_is_high,
            agent.group,
            mood,
            related_operator=related_operator,
            mood_event=mood_event
            or ("crafting" if current_room == "factory" else None),
            current_time=recorded_at or sampled_at,
            context_key=mood_context(self, current_room),
            mood_is_coarse=not learn_work_rate,
            current_index=current_index,
        )

        return result

    return wrapper


def current_state():
    from arknights_mower.__main__ import base_scheduler

    if (
        base_scheduler is None
        or base_scheduler.op_data is None
        or not getattr(base_scheduler, "_state_restore_complete", True)
    ):
        return None
    data, tasks = base_scheduler.op_data, base_scheduler.tasks
    if any(getattr(task, "mood_control_event", None) for task in tasks):
        tasks = [
            task for task in tasks if not getattr(task, "mood_control_event", None)
        ]
    return {
        "dorm": data.all_dorms(),
        "tasks": tasks,
        "waiting_group_shifts": getattr(base_scheduler, "waiting_group_shifts", []),
        "backup_group_task_issued": getattr(
            base_scheduler, "backup_group_task_issued", set()
        ),
        "party_time": data.party_time,
        "operators": data.operators,
        "calculated_mood": copy.deepcopy(vars(data.mood_model))
        if getattr(data, "mood_model", None) is not None
        else None,
        "facility_states": getattr(data, "facility_states", {}),
        "room_observations": getattr(data, "room_observations", {}),
        "recall_recovery_rates": copy.deepcopy(
            getattr(data, "recall_recovery_rates", {})
        ),
        "group_shift_state": dict(getattr(data, "group_shift_state", {})),
        "group_recovery_full_members": copy.deepcopy(
            getattr(data, "group_recovery_full_members", {})
        ),
        "group_recovery_return_time": dict(
            getattr(data, "group_recovery_return_time", {})
        ),
        "urgent_recovery_supporters": copy.deepcopy(
            getattr(data, "urgent_recovery_supporters", {})
        ),
        "automatic_rescue_state": getattr(base_scheduler, "emergency_state", None),
        "backup_plan_names": [backup.name for backup in data.backup_plans],
        "idle_dorm_search_exhausted": getattr(
            data, "idle_dorm_search_exhausted", False
        ),
        "idle_dorm_release_suspended": getattr(
            data, "idle_dorm_release_suspended", False
        ),
        "idle_dorm_release_observations": copy.deepcopy(
            getattr(data, "idle_dorm_release_observations", None)
        ),
        "idle_dorm_search_stopped_at": getattr(
            data, "idle_dorm_search_stopped_at", None
        ),
        "initial_staffing_pending": bool(
            getattr(base_scheduler, "_initial_staffing_pending", False)
        ),
        "initial_mood_pending": bool(
            getattr(base_scheduler, "defer_backup_plan_until_mood_read", False)
        ),
        "initial_mood_refresh_rooms": sorted(
            getattr(base_scheduler, "_initial_mood_refresh_rooms", ())
        ),
        "daily_visit_friend": base_scheduler.daily_visit_friend,
        "maa_daily_completed": getattr(base_scheduler, "maa_daily_completed", {}),
        "annihilation_lock_mail_day": getattr(
            base_scheduler, "annihilation_lock_mail_day", None
        ),
        "display_observations": snapshot_observations(base_scheduler),
        "daily_visit_friend_attempt": getattr(
            base_scheduler, "daily_visit_friend_attempt", None
        ),
        "daily_report": base_scheduler.daily_report,
        "daily_skland": base_scheduler.daily_skland,
        "daily_skland_attempt": getattr(base_scheduler, "daily_skland_attempt", None),
        "daily_mail": base_scheduler.daily_mail,
        "daily_event_sign_in": getattr(base_scheduler, "daily_event_sign_in", date.min),
        "daily_event_sign_in_attempt": getattr(
            base_scheduler, "daily_event_sign_in_attempt", None
        ),
        "task_count": base_scheduler.task_count,
    }


def emergency_mood_history(name, now=None):
    """返回最近两周最多二百条实测记录；旧记录的环境保持未知。"""
    now = now or datetime.now()
    rows = _fetchall(
        # 保留粗读这一行，让测速在此中断，换岗周期仍按原事件计算。
        'SELECT CASE WHEN mood_is_coarse = 0 THEN mood END, "current_time", '
        "agent_current_room, current_room, mood_event, "
        "context_key, current_index FROM agent_action WHERE name = ? "
        'AND "current_time" >= ? AND "current_time" <= ? '
        'ORDER BY "current_time" DESC, rowid DESC LIMIT 200',
        name,
        str(now - timedelta(days=14)),
        str(now),
    )
    return list(reversed(rows))


def save_state_to_db(saved_state):
    if saved_state is None:
        logger.debug("没有可保存的Mower状态")
        return False

    current_time = datetime.now()

    # 运行引用不写进 pickle，旧版本仍能读取实际驻员及未完成任务。
    persisted = dict(saved_state)
    if "operators" in persisted:
        persisted["operators"] = {}
        for name, operator in saved_state["operators"].items():
            detached = copy.copy(operator)
            detached.__dict__.pop("_mood_model", None)
            detached.__dict__.pop("_mood_conf", None)
            persisted["operators"][name] = detached

    try:
        with _conn() as connection:
            cursor = connection.cursor()
            cursor.execute("DELETE FROM saved_state")
            cursor.execute(
                "INSERT INTO saved_state VALUES (?, ?)",
                (
                    str(current_time),
                    sqlite3.Binary(pickle.dumps(persisted)),
                ),
            )
            connection.commit()

        logger.debug(f"储存缓存数据至数据库 {current_time}")
        return True

    except sqlite3.Error as e:
        logger.error(f"SQLite error: {e}")
        return False


def save_current_state():
    return save_state_to_db(current_state())


def has_monthly_card_reminder(day: date) -> bool:
    return bool(
        _fetchall(
            "SELECT 1 FROM monthly_card_reminder WHERE id = 1 AND game_day >= ?",
            day.isoformat(),
        )
    )


def claim_monthly_card_reminder(day: date) -> tuple[bool, str | None]:
    with _conn() as connection:
        connection.execute("BEGIN IMMEDIATE")
        previous = connection.execute(
            "SELECT game_day FROM monthly_card_reminder WHERE id = 1"
        ).fetchone()
        changed = connection.execute(
            "INSERT INTO monthly_card_reminder VALUES (1, ?) "
            "ON CONFLICT(id) DO UPDATE SET game_day = excluded.game_day "
            "WHERE monthly_card_reminder.game_day < excluded.game_day",
            (day.isoformat(),),
        ).rowcount
        connection.commit()
    return changed == 1, previous[0] if previous else None


def restore_monthly_card_reminder(day: date, previous_day: str | None) -> None:
    with _conn() as connection:
        if previous_day is None:
            connection.execute(
                "DELETE FROM monthly_card_reminder WHERE id = 1 AND game_day = ?",
                (day.isoformat(),),
            )
        else:
            connection.execute(
                "UPDATE monthly_card_reminder SET game_day = ? WHERE id = 1 AND game_day = ?",
                (previous_day, day.isoformat()),
            )
        connection.commit()


def maa_event_shop_completed(activity_id, start_ts):
    return bool(
        _fetchall(
            "SELECT 1 FROM maa_event_shop_completion WHERE activity_id = ? AND start_ts = ?",
            activity_id,
            start_ts,
        )
    )


def mark_maa_event_shop_complete(activity_id, start_ts):
    with _conn() as connection:
        connection.execute(
            "INSERT OR IGNORE INTO maa_event_shop_completion VALUES (?, ?)",
            (activity_id, start_ts),
        )
        connection.commit()


def load_long_task_progress():
    rows = _fetchall(
        """
        SELECT 'copilot', payload FROM maa_copilot_progress WHERE id = 1
        UNION ALL SELECT 'paradox', payload FROM maa_paradox_progress WHERE id = 1
        UNION ALL SELECT 'sss', payload FROM maa_sss_progress WHERE id = 1
        UNION ALL SELECT 'blackflow', payload FROM maa_blackflow_progress WHERE id = 1
        UNION ALL SELECT 'blackflow_boss', payload FROM maa_blackflow_boss_progress WHERE id = 1
        UNION ALL SELECT 'garrison', payload FROM garrison_progress WHERE id = 1
        """
    )
    return {kind: json.loads(payload) for kind, payload in rows}


def load_maa_copilot_progress():
    with _conn() as connection:
        row = connection.execute(
            "SELECT payload FROM maa_copilot_progress WHERE id = 1"
        ).fetchone()
    return json.loads(row[0]) if row else {}


@contextmanager
def _edit_copilot_progress(paradox):
    table = "maa_paradox_progress" if paradox else "maa_copilot_progress"
    with _conn() as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(f"SELECT payload FROM {table} WHERE id = 1").fetchone()
        progress = json.loads(row[0]) if row else {}
        before = progress.copy()
        yield progress
        if progress != before:
            connection.execute(
                f"INSERT OR REPLACE INTO {table} VALUES (1, ?)",
                (json.dumps(progress),),
            )


def _clear_copilot_failure(progress):
    progress["failed"] = False
    progress.pop("failed_index", None)
    progress.pop("waiting_for_roster", None)


def _prepare_copilot_progress(progress, conf, key, *, paradox):
    from arknights_mower.utils.maa_copilot import run_key

    settings_key = key if paradox else run_key(conf)
    if not paradox:
        # Older ordinary queues hashed the opt-in roster setting only when enabled.
        field = "settings_key" if "settings_key" in progress else "key"
        previous = progress.get(field)
        if previous and previous not in (key, settings_key):
            if previous == run_key(conf, legacy_roster=True):
                progress[field] = settings_key
        if progress.get("waiting_for_roster"):
            _clear_copilot_failure(progress)

    if "settings_key" not in progress and progress.get("key") == settings_key:
        progress.update(key=key, settings_key=settings_key)
    if progress.get("key") != key:
        progress.clear()
        progress.update(key=key, next=0, failed=False, settings_key=settings_key)
    elif progress.get("settings_key") != settings_key:
        if "settings_key" in progress:
            _clear_copilot_failure(progress)
        progress["settings_key"] = settings_key


def prepare_copilot_progress(conf, fallback, *, paradox=False):
    from arknights_mower.utils.maa_copilot import queue_key

    key = queue_key(conf)
    with _edit_copilot_progress(paradox) as progress:
        if not progress:
            progress.update(fallback)
        _prepare_copilot_progress(progress, conf, key, paradox=paradox)
    return progress


def _copilot_attempt_path(paradox):
    kind = "paradox" if paradox else "copilot"
    return get_path(f"@app/tmp/{kind}-attempt.json")


def _running_copilot_item(progress, paradox):
    from arknights_mower.utils.update_runtime import read_json, registered_process_alive

    attempt = progress.get("attempt") or {}
    if attempt.get("active"):
        # A backup or another profile can carry the progress row, but not its live owner.
        owner = read_json(_copilot_attempt_path(paradox), {})
        if owner.get("token") == attempt["token"] and registered_process_alive(owner):
            return attempt["index"]
    return None


def copilot_item_statuses(conf, saved, *, paradox=False):
    from arknights_mower.utils.maa_copilot import queue_key

    key = queue_key(conf)
    saved = saved.copy()
    _prepare_copilot_progress(saved, conf, key, paradox=paradox)
    first = saved.get("next", 0)
    if type(first) is not int or not 0 <= first <= len(conf.scripts):
        return ["pending"] * len(conf.scripts)
    result = ["completed"] * first + ["pending"] * (len(conf.scripts) - first)
    for index in saved.get("completed_items", ()):
        result[index] = "completed"
    if saved.get("failed") and first < len(result):
        result[saved.get("failed_index", first)] = "failed"
    running = _running_copilot_item(saved, paradox)
    if running is not None:
        result[running] = "running"
    return result


def _mark_copilot_item(progress, index, completed):
    first = progress["next"]
    extra = set(progress.get("completed_items", ()))
    if completed:
        extra.add(index)
        while first in extra:
            extra.remove(first)
            first += 1
    elif index < first:
        extra.update(range(index + 1, first))
        first = index
    else:
        extra.discard(index)
    progress.update(next=first, completed_items=sorted(extra))


def set_copilot_item_completion(
    conf, key, index, expected, completed, *, paradox=False
):
    from arknights_mower.utils.maa_copilot import queue_key

    if (
        key != queue_key(conf)
        or type(index) is not int
        or not 0 <= index < len(conf.scripts)
    ):
        return False
    with _edit_copilot_progress(paradox) as progress:
        current = copilot_item_statuses(conf, progress, paradox=paradox)[index]
        desired = "completed" if completed else "pending"
        if current == "running" or current not in (expected, desired):
            return False
        if current == desired:
            return True
        _prepare_copilot_progress(progress, conf, key, paradox=paradox)
        if progress.get("failed"):
            failed = progress.get("failed_index", progress["next"])
            if index == failed:
                _clear_copilot_failure(progress)
            else:
                progress["failed_index"] = failed
        if progress.get("attempt", {}).get("index") == index:
            progress.pop("attempt")
        _mark_copilot_item(progress, index, completed)
        return True


def claim_copilot_item(conf, expected_key, token, *, paradox=False):
    from arknights_mower.utils.maa_copilot import queue_key
    from arknights_mower.utils.update_runtime import process_identity, write_json

    key = queue_key(conf)
    if key != expected_key:
        return None
    with _edit_copilot_progress(paradox) as progress:
        if progress.get("key") != key:
            return None
        _prepare_copilot_progress(progress, conf, key, paradox=paradox)
        if (
            progress["failed"]
            or progress["next"] >= len(conf.scripts)
            or _running_copilot_item(progress, paradox) is not None
        ):
            return None
        pid = os.getpid()
        write_json(
            _copilot_attempt_path(paradox),
            dict(token=token, pid=pid, **process_identity(pid)),
        )
        progress["attempt"] = {
            "index": progress["next"],
            "token": token,
            "active": True,
        }
    return progress


def apply_copilot_result(progress, key, token, outcome):
    attempt = progress.get("attempt", {})
    if progress.get("key") != key or attempt.get("token") != token:
        return
    index = attempt["index"]
    if outcome == "released":
        # A matching terminal callback may arrive after running() returns.
        progress["attempt"] = {"index": index, "token": token}
    else:
        progress.pop("attempt")
        if outcome == "completed":
            _mark_copilot_item(progress, index, True)
        elif outcome == "failed":
            progress.update(failed=True, failed_index=index)


def finish_copilot_item(key, token, outcome, *, paradox=False):
    with _edit_copilot_progress(paradox) as progress:
        if (
            progress.get("key") != key
            or progress.get("attempt", {}).get("token") != token
        ):
            return None
        _copilot_attempt_path(paradox).unlink(missing_ok=True)
        apply_copilot_result(progress, key, token, outcome)
    return progress


def load_maa_blackflow_progress(*, boss=False):
    table = "maa_blackflow_boss_progress" if boss else "maa_blackflow_progress"
    with _conn() as connection:
        row = connection.execute(f"SELECT payload FROM {table} WHERE id = 1").fetchone()
    return json.loads(row[0]) if row else {}


def save_maa_blackflow_progress(progress, *, boss=False):
    table = "maa_blackflow_boss_progress" if boss else "maa_blackflow_progress"
    with _conn() as connection:
        connection.execute(
            f"INSERT OR REPLACE INTO {table} VALUES (1, ?)",
            (json.dumps(progress),),
        )
        connection.commit()


def save_maa_copilot_progress(progress):
    with _conn() as connection:
        connection.execute(
            "INSERT OR REPLACE INTO maa_copilot_progress VALUES (1, ?)",
            (json.dumps(progress),),
        )
        connection.commit()


def load_maa_paradox_progress():
    with _conn() as connection:
        row = connection.execute(
            "SELECT payload FROM maa_paradox_progress WHERE id = 1"
        ).fetchone()
    return json.loads(row[0]) if row else {}


def save_maa_paradox_progress(progress):
    with _conn() as connection:
        connection.execute(
            "INSERT OR REPLACE INTO maa_paradox_progress VALUES (1, ?)",
            (json.dumps(progress),),
        )
        connection.commit()


def load_maa_sss_progress():
    with _conn() as connection:
        row = connection.execute(
            "SELECT payload FROM maa_sss_progress WHERE id = 1"
        ).fetchone()
    return json.loads(row[0]) if row else {}


def save_maa_sss_progress(progress):
    with _conn() as connection:
        connection.execute(
            "INSERT OR REPLACE INTO maa_sss_progress VALUES (1, ?)",
            (json.dumps(progress),),
        )
        connection.commit()


EVENT_RERUN_PROXY_LOCKED = "目标关卡尚未解锁代理指挥"


def event_rerun_failure_retries(reason):
    return reason != EVENT_RERUN_PROXY_LOCKED


def _event_rerun_records(event_key):
    path = get_path("@app/tmp/data.db")
    try:
        path.stat()
    except FileNotFoundError:
        return {}
    with closing(
        sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    ) as conn:
        if not conn.execute(
            "SELECT 1 FROM sqlite_schema WHERE type = 'table' "
            "AND name = 'event_rerun_progress'"
        ).fetchone():
            return {}
        return dict(
            conn.execute(
                "SELECT stage, status FROM event_rerun_progress WHERE event_key = ?",
                (event_key,),
            )
        )


def load_event_rerun_progress(event_key, *, failure_reasons=None):
    progress = {}
    for stage, value in _event_rerun_records(event_key).items():
        status, _, reason = value.partition(":")
        progress[stage] = status
        if failure_reasons is not None and status == "failed" and reason:
            failure_reasons[stage] = reason
    return progress


def _replace_event_rerun_stage(event_key, stage, previous, status):
    with _conn() as connection, connection:
        if previous == "pending":
            changed = connection.execute(
                "INSERT OR IGNORE INTO event_rerun_progress VALUES (?, ?, ?)",
                (event_key, stage, status),
            )
        else:
            changed = connection.execute(
                "UPDATE event_rerun_progress SET status = ? "
                "WHERE event_key = ? AND stage = ? AND status = ?",
                (status, event_key, stage, previous),
            )
        return changed.rowcount == 1


def claim_event_rerun_stage(event_key, stage, previous="pending"):
    return _replace_event_rerun_stage(event_key, stage, previous, "attempted")


_event_rerun_lock = Lock()
_active_rerun_stages = set()


@contextmanager
def event_rerun_execution(event_key, stage):
    key = (event_key, stage)
    with _event_rerun_lock:
        previous = _event_rerun_records(event_key).get(stage, "pending")
        status, _, reason = previous.partition(":")
        admitted = key not in _active_rerun_stages and (
            status == "pending"
            or (status == "failed" and event_rerun_failure_retries(reason))
        )
        if admitted:
            _active_rerun_stages.add(key)
    try:
        yield previous if admitted else None
    finally:
        if admitted:
            with _event_rerun_lock:
                _active_rerun_stages.discard(key)


def event_rerun_status(event_key, *, failure_reasons=None):
    with _event_rerun_lock:
        progress = load_event_rerun_progress(event_key, failure_reasons=failure_reasons)
        for opening, stage in _active_rerun_stages:
            if opening == event_key:
                progress[stage] = "running"
                if failure_reasons is not None:
                    failure_reasons.pop(stage, None)
        return progress


def set_event_rerun_completion(event_key, stage, expected, completed):
    with _event_rerun_lock:
        if (event_key, stage) in _active_rerun_stages:
            return False
        with _conn() as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            key = (event_key, stage)
            row = connection.execute(
                "SELECT status FROM event_rerun_progress WHERE event_key = ? AND stage = ?",
                key,
            ).fetchone()
            current = row[0].partition(":")[0] if row else "pending"
            desired = "completed" if completed else "pending"
            if current == desired:
                return True
            if current != expected:
                return False
            if completed:
                connection.execute(
                    "INSERT OR REPLACE INTO event_rerun_progress VALUES (?, ?, 'completed')",
                    key,
                )
            else:
                connection.execute(
                    "DELETE FROM event_rerun_progress WHERE event_key = ? AND stage = ?",
                    key,
                )
            return True


def release_event_rerun_stage(event_key, stage, previous="pending"):
    if previous != "pending":
        _replace_event_rerun_stage(event_key, stage, "attempted", previous)
        return
    with _conn() as connection, connection:
        connection.execute(
            "DELETE FROM event_rerun_progress "
            "WHERE event_key = ? AND stage = ? AND status = 'attempted'",
            (event_key, stage),
        )


def fail_event_rerun_stage(event_key, stage, reason, *, attempted, previous="pending"):
    _replace_event_rerun_stage(
        event_key, stage, "attempted" if attempted else previous, f"failed:{reason}"
    )


def complete_event_rerun_stage(event_key, stage):
    _replace_event_rerun_stage(event_key, stage, "attempted", "completed")


def load_garrison_progress():
    with _conn() as connection:
        row = connection.execute(
            "SELECT payload FROM garrison_progress WHERE id = 1"
        ).fetchone()
    return json.loads(row[0]) if row else {}


def save_garrison_progress(progress):
    with _conn() as connection:
        connection.execute(
            "INSERT OR REPLACE INTO garrison_progress VALUES (1, ?)",
            (json.dumps(progress),),
        )
        connection.commit()


def save_state(func):
    def save_wrapper(*args, **kwargs):
        from arknights_mower.__main__ import base_scheduler

        saved_state = current_state()
        result = func(*args, **kwargs)
        if getattr(base_scheduler, "_state_restore_complete", True):
            save_state_to_db(saved_state)
        return result

    return save_wrapper


def load_state(*, strict=False):
    # Initialize an empty variable to hold the loaded state
    loaded_state = None

    try:
        with _conn() as connection:
            cursor = connection.cursor()
            # Query the last saved state
            cursor.execute("SELECT state FROM saved_state ORDER BY time DESC LIMIT 1")
            row = cursor.fetchone()

        if row is not None:
            loaded_state = pickle.loads(row[0])  # Deserialize the state
            if strict:
                required = {
                    "tasks",
                    "operators",
                    "dorm",
                    "party_time",
                    "daily_visit_friend",
                    "daily_report",
                    "daily_skland",
                    "daily_mail",
                    "task_count",
                }
                if not isinstance(loaded_state, dict) or required - set(loaded_state):
                    raise ValueError("保存的调度状态缺少必要字段，不能核实待办与补偿")
                if (
                    not isinstance(loaded_state["tasks"], list)
                    or not isinstance(loaded_state["operators"], dict)
                    or not isinstance(loaded_state["dorm"], list)
                ):
                    raise ValueError("保存的任务、驻员或宿舍状态格式无效")
        else:
            logger.debug("No saved state found in the database")

    except sqlite3.Error as e:
        if strict:
            raise
        logger.error(f"SQLite error: {e}")

    return loaded_state


def clear_data(date_time):
    """清理已有心情记录，提交失败时由调用方报告错误。"""
    path = get_path("@app/tmp/data.db")
    try:
        path.stat()
    except FileNotFoundError:
        return

    # 同一时刻可能写成整秒或不同位数的小数。严格小于最短表示才算早于截止时间。
    if isinstance(date_time, datetime):
        date_time = date_time.isoformat(" ", "microseconds").rstrip("0").rstrip(".")

    # 清理请求持有配置锁，遇到占用立即返回。只打开现有库，不在清理时触发建表迁移。
    with (
        closing(
            sqlite3.connect(f"{path.resolve().as_uri()}?mode=rw", uri=True, timeout=0)
        ) as db,
        db,
    ):
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_action'"
        ).fetchone():
            return
        db.execute(
            "DELETE FROM agent_action WHERE agent_action.current_time < ?", (date_time,)
        )
    logger.info("已删除早于 %s 的干员心情记录", date_time)


def _mood_report_bindings():
    """Collect shared report memberships from saved main and backup plans."""
    memberships = {}
    saved_plan = config.plan
    plans = [saved_plan.plan1, *(backup.plan for backup in saved_plan.backup_plans)]
    for plan in plans:
        for _, facility in plan:
            if facility is None:
                continue
            for operator in facility.plans:
                groups = list(
                    dict.fromkeys(
                        binding.group
                        for binding in [operator, *operator.group_bindings]
                        if binding.group
                    )
                )
                if len(groups) > 1:
                    bound = memberships.setdefault(operator.agent, [])
                    bound.extend(group for group in groups if group not in bound)
    return memberships


_MOOD_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}"
)


def _mood_timestamp(value):
    # 标准写入格式走快速解析。旧记录仍按原格式检查，拒绝时区、缺失小数等输入。
    if _MOOD_TIMESTAMP.fullmatch(value):
        return datetime.fromisoformat(value)
    return datetime.strptime(value, "%Y-%m-%d %H:%M:%S.%f")


def _mood_report_members(bindings):
    favorite = config.conf.favorite
    names = favorite.split(",") if favorite else []
    names = tuple(dict.fromkeys([*names, *bindings]))
    extra = " UNION SELECT ?" * len(names)
    members = f"""
        SELECT DISTINCT b.name
        FROM agent_action b
        WHERE b.current_time >= {mood_history_query.MOOD_CURVE_START_SQL}
          AND b.is_high = 1 AND b.current_room NOT LIKE 'dormitory%'
        UNION SELECT '菲亚梅塔' AS name
        {extra}
    """
    return members, (mood_history_query.mood_report_time(), *names)


class _WorkRestHistory:
    """仅在合并报表计算工休比期间提供本次读取的记录。"""

    def __init__(self):
        from contextvars import ContextVar

        self._rows = ContextVar("work_rest_history", default=None)

    def take(self):
        # 统计期间如有嵌套调用，应重新读取它自己的历史。
        rows = self._rows.get()
        if rows is not None:
            self._rows.set(None)
        return rows

    def ratios(self, rows):
        token = self._rows.set(rows)
        try:
            return get_work_rest_ratios()
        finally:
            self._rows.reset(token)


_work_rest_history = _WorkRestHistory()


def get_work_rest_ratios():
    rows = _work_rest_history.take()
    if rows is not None:
        data = ((row[0], row[2], row[6]) for row in rows)
    else:
        members, params = _mood_report_members(_mood_report_bindings())
        try:
            data = _fetchall(
                f"""
                SELECT a.name, a.current_room, a.current_time
                FROM agent_action a JOIN ({members}) m ON a.name = m.name
                WHERE a.current_time >= DATE(?1, '-1 month', 'localtime')
                ORDER BY a.current_time, a.name, a.rowid
                """,
                *params,
            )
        except sqlite3.Error:
            logger.exception("工休统计读取失败")
            return {}
    previous = {}
    totals = {}
    for name, room, timestamp in data:
        current = _mood_timestamp(timestamp)
        last_time, last_room = previous.get(name, (current, room))
        elapsed = (current - last_time).total_seconds()
        durations = totals.setdefault(name, [0, 0])
        if last_room.startswith("dormitory"):
            durations[0] += elapsed
        else:
            durations[1] += elapsed
        previous[name] = (current, room)

    return {
        name: {
            "labels": ["休息时间", "工作时间"],
            "datasets": [{"data": durations}],
        }
        for name, durations in totals.items()
    }


def get_mood_ratios(*, include_work_rest=True):
    bindings = _mood_report_bindings()
    members, params = _mood_report_members(bindings)
    try:
        columns = {row[1] for row in _fetchall("PRAGMA table_info(agent_action)")}
        curve = mood_history_query.mood_curve_filter(columns)
        if include_work_rest:
            related = "a.related_operator" if "related_operator" in columns else "NULL"
            event = "a.mood_event" if "mood_event" in columns else "NULL"
            # 同一条语句读取月度原始记录，只给周内记录计算曲线标记。
            # 更早的记录先从索引取行号，再按行号读表，避免按姓名反复跳读。
            data = _fetchall(
                f"""
                SELECT * FROM (
                    WITH members AS ({members})
                    SELECT a.name AS operator_name, {curve} AS on_curve,
                           a.current_room, a.rowid AS observation_id,
                           a.agent_group, a.mood, a.current_time AS observed_at,
                           {related}, {event}
                    FROM agent_action a JOIN members m ON a.name = m.name
                    WHERE a.current_time >= {mood_history_query.MOOD_CURVE_START_SQL}
                    UNION ALL
                    SELECT h.name, 0, h.current_room, h.rowid,
                           NULL, NULL, h.current_time, NULL, NULL
                    FROM agent_action h
                    WHERE h.rowid IN (
                        SELECT a.rowid
                        FROM agent_action a JOIN members m ON a.name = m.name
                        WHERE a.current_time >= DATE(?1, '-1 month', 'localtime')
                          AND a.current_time < {mood_history_query.MOOD_CURVE_START_SQL}
                    )
                )
                ORDER BY observed_at, operator_name, observation_id
                """,
                *params,
            )
        else:
            data = _fetchall(
                f"""
                SELECT a.*
                FROM agent_action a JOIN ({members}) m ON a.name = m.name
                WHERE a.current_time >= {mood_history_query.MOOD_CURVE_START_SQL}
                  AND {curve}
                ORDER BY a.agent_group DESC, a.current_time, a.name, a.rowid
                """,
                *params,
            )
    except sqlite3.Error:
        if include_work_rest:
            raise
        logger.exception("心情曲线读取失败")
        return []

    if include_work_rest:
        work_rest_data_ratios = _work_rest_history.ratios(data)
        # 同组首人决定工休数据。稳定排序保留与仅曲线查询一致的时间、姓名、行号顺序。
        data = [row for row in data if row[1]]
        data.sort(key=lambda row: (row[4] is not None, row[4]), reverse=True)
    grouped_data = {}
    grouped_work_rest_data = {}
    for row in data:
        current_time = (
            _mood_timestamp(row[6]).isoformat(timespec="microseconds") + "+08:00"
        )

        mood_label = row[0]  # Assuming 'name' is at index 0
        mood_value = row[5]  # Assuming 'mood' is at index 5
        related_operator = row[7] if len(row) > 7 else None
        mood_event = row[8] if len(row) > 8 else None
        point = {"x": current_time, "y": mood_value}
        if related_operator:
            point["relatedOperator"] = related_operator
        if mood_event:
            point["moodEvent"] = mood_event

        for group_name in bindings.get(mood_label, [row[4] or mood_label]):
            mood_data = grouped_data.setdefault(
                group_name, {"labels": [], "datasets": []}
            )
            if include_work_rest:
                grouped_work_rest_data.setdefault(
                    group_name, work_rest_data_ratios[mood_label]
                )
            mood_data["labels"].append(current_time)
            for dataset in mood_data["datasets"]:
                if dataset["label"] == mood_label:
                    dataset["data"].append(point.copy())
                    break
            else:
                mood_data["datasets"].append(
                    {"label": mood_label, "data": [point.copy()]}
                )

    logger.debug("分组作息记录：%s", grouped_work_rest_data)
    # 将数据格式整理为数组
    formatted_data = []
    for group_name, mood_data in grouped_data.items():
        mood_data["labels"].sort()
        for dataset in mood_data["datasets"]:
            dataset["data"].sort(key=lambda point: point["x"])
        group = {"groupName": group_name, "moodData": mood_data}
        if include_work_rest:
            group["workRestData"] = grouped_work_rest_data[group_name]
        formatted_data.append(group)
    return formatted_data


def save_trading_info(func):
    def wrapper(*args, log_group=None, **kwargs):
        log_extra = {"log_group": log_group} if log_group is not None else None
        try:
            result = None
            with _conn() as connection:
                cursor = connection.cursor()
                if len(args) > 2:
                    dt = args[2]
                    cursor.execute(
                        "SELECT COUNT(*) FROM trading_history WHERE time = ?",
                        (int(dt.timestamp()),),
                    )
                    exists = cursor.fetchone()[0] > 0
                    if exists:
                        logger.debug("当前订单信息已经存在数据库，跳过.")
                        return
                result = func(*args, **kwargs)

                if result:
                    cursor.execute(
                        "INSERT INTO trading_history VALUES (?, ?, ?, ?)",
                        (
                            int(result.time.timestamp()),
                            result.time.astimezone(SERVER_ZONE).date().isoformat(),
                            result.buff,
                            result.price,
                        ),
                    )
                    logger.info(
                        f"当前为 {result.buff} 订单, 订单价值为: {result.price}",
                        extra=log_extra,
                    )
                    logger.info(
                        f"储存订单信息至数据库 {datetime.now()}", extra=log_extra
                    )
                    connection.commit()
        except sqlite3.Error as e:
            logger.error(f"SQLite error: {e}", extra=log_extra)
        return result

    return wrapper


def get_trading_history(start_date: str, end_date: str):
    server_start = datetime.strptime(start_date, "%Y-%m-%d").replace(tzinfo=SERVER_ZONE)
    server_end = (
        datetime.strptime(end_date, "%Y-%m-%d").replace(tzinfo=SERVER_ZONE)
        + timedelta(days=1)
        - timedelta(seconds=1)
    )
    local_tz = get_localzone()

    start_dt = server_start.astimezone(local_tz)
    end_dt = server_end.astimezone(local_tz)

    start_timestamp = int(start_dt.timestamp())
    end_timestamp = int(end_dt.timestamp())

    result_dict = collections.defaultdict(list)
    logger.debug(f"分析数据从{start_dt}")
    logger.debug(f"分析数据至{end_dt}")

    try:
        with _conn() as connection:
            cursor = connection.cursor()
            cursor.execute(
                """
                SELECT server_date, type, price, COUNT(*)
                FROM trading_history
                WHERE time BETWEEN ? AND ?
                GROUP BY server_date, type, price
                """,
                (start_timestamp, end_timestamp),
            )
            for row in cursor.fetchall():
                trade_date, trade_type, price, count = row
                # 构建每个记录的统计信息
                key = (
                    trade_type
                    if trade_type in ["佩佩", "龙舌兰", "可露希尔"]
                    else f"{trade_type}_{price}"
                )
                result_dict[trade_date].append({key: count})

    except sqlite3.Error as e:
        logger.exception(e)
    result_list = [
        {"日期": date, **{k: v for stat in stats for k, v in stat.items()}}
        for date, stats in result_dict.items()
    ]
    return result_list


def save_recycling_collection(event_id, collected_at, operators, materials):
    """Store one observed collection; retries retain the same event identity."""
    if (
        not isinstance(event_id, str)
        or not event_id
        or not isinstance(collected_at, (int, float))
        or not 0 < collected_at < 253402300800
        or (
            materials is not None and (not isinstance(materials, dict) or not materials)
        )
        or any(
            not isinstance(name, str)
            or not name
            or type(count) is not int
            or count <= 0
            for name, count in (materials or {}).items()
        )
        or (
            operators is not None
            and (
                not isinstance(operators, list)
                or any(not isinstance(name, str) or not name for name in operators)
            )
        )
    ):
        raise ValueError("回收站收取记录必须包含有效时间、材料和数量")
    with _conn() as connection:
        cursor = connection.execute(
            "INSERT OR IGNORE INTO recycling_collection VALUES (?, ?, ?, ?)",
            (
                event_id,
                collected_at,
                json.dumps(operators, ensure_ascii=False),
                json.dumps(materials or {}, ensure_ascii=False),
            ),
        )
        if cursor.rowcount == 1:
            connection.execute(
                "INSERT INTO recycling_report_progress (event_id, status) VALUES (?, 'waiting')",
                (event_id,),
            )
        connection.commit()
        return cursor.rowcount == 1


def update_recycling_operators(event_id, operators):
    """Complete an unknown roster after reward dismissal without replacing evidence."""
    if not isinstance(operators, list) or any(
        not isinstance(name, str) or not name for name in operators
    ):
        raise ValueError("回收站进驻干员必须来自实际房间读数")
    with _conn() as connection:
        connection.execute(
            "UPDATE recycling_collection SET operators = ? "
            "WHERE event_id = ? AND operators = 'null'",
            (json.dumps(operators, ensure_ascii=False), event_id),
        )
        connection.commit()


def _recycling_date_bounds(start_date, end_date):
    if start_date is None and end_date is None:
        return float("-inf"), float("inf")
    start = datetime.strptime(start_date, "%Y-%m-%d")
    end = datetime.strptime(end_date, "%Y-%m-%d")
    if end < start:
        raise ValueError("日期范围无效")
    return start.timestamp(), (end + timedelta(days=1)).timestamp()


def _recycling_valuation(connection):
    from arknights_mower.utils.recycling_valuation import (
        BASE_ALGORITHMS,
        default_valuation,
    )

    row = connection.execute(
        "SELECT payload FROM recycling_valuation WHERE id = 1"
    ).fetchone()
    current = default_valuation()
    if not row:
        return current
    saved = json.loads(row[0])
    if saved.get("source") == "计算器内置价值快照" or (
        saved.get("source") == "明日方舟一图流 · SS 活动（代币折币）"
        and saved.get("imported_at") is None
    ):
        for key in ("prices", "item_ids", "lmd_sanity", "source", "metadata"):
            saved.pop(key, None)
    current["prices"].update(saved.pop("prices", {}))
    current["item_ids"].update(saved.pop("item_ids", {}))
    current.update(saved)
    if "metadata" not in saved and current["source"] != default_valuation()["source"]:
        current["metadata"] = {
            **current["metadata"],
            "source": current["source"],
            "imported_at": current["imported_at"],
            "pricing_mode": "imported",
        }
    if "base_algorithm" not in saved:
        current["base_algorithm"] = next(
            (
                key
                for key, values in BASE_ALGORITHMS.items()
                if all(
                    current["ratios"][name] == value for name, value in values.items()
                )
            ),
            -1,
        )
        current["base_algorithm_saved"] = False
    return current


def get_recycling_valuation():
    with _conn() as connection:
        return _recycling_valuation(connection)


def update_recycling_valuation(
    *,
    ratios=None,
    imported=None,
    reset=False,
    base_algorithm=None,
    prices=None,
    lmd_sanity=None,
    income_unit_values=None,
    income_options=None,
):
    """Atomically update assumptions while retaining independent saved inputs."""
    from arknights_mower.utils.recycling_valuation import (
        BASE_ALGORITHMS,
        default_valuation,
        validate_base_algorithm,
        validate_income_value,
        validate_income_value_updates,
        validate_ratios,
    )

    if ratios is not None:
        ratios = validate_ratios(ratios)
        if base_algorithm is None:
            base_algorithm = next(
                (
                    key
                    for key, values in BASE_ALGORITHMS.items()
                    if all(ratios[name] == value for name, value in values.items())
                ),
                -1,
            )
        base_algorithm = validate_base_algorithm(base_algorithm, ratios)
    elif base_algorithm is not None:
        raise ValueError("请同时提供收益系数")
    with _conn() as connection:
        connection.execute("BEGIN IMMEDIATE")
        current = default_valuation() if reset else _recycling_valuation(connection)
        validate_income_value_updates(
            prices, income_unit_values, current["prices"].keys(), income_options
        )
        if lmd_sanity is not None:
            validate_income_value(lmd_sanity, minimum=0.000000001)
        if reset:
            current["base_algorithm_saved"] = True
        if ratios is not None:
            current["ratios"] = ratios
            current["base_algorithm"] = base_algorithm
            current["base_algorithm_saved"] = True
        if imported is not None:
            known_ids = current.get("item_ids", {})
            for name, item_id in imported["item_ids"].items():
                if name in known_ids and known_ids[name] != item_id:
                    raise ValueError(f"物品名称与已保存 ID 不符：{name}")
                if any(
                    saved_id == item_id and saved_name != name
                    for saved_name, saved_id in known_ids.items()
                ):
                    raise ValueError(f"物品 ID 与已保存名称不符：{item_id}")
            current["last_import"] = {
                "updated": len(imported["prices"]),
                "added": len(imported["prices"].keys() - current["prices"].keys()),
                "retained": len(current["prices"].keys() - imported["prices"].keys()),
                "unpriced": imported.get("unpriced", []),
            }
            current["prices"].update(imported["prices"])
            current.setdefault("item_ids", {}).update(imported["item_ids"])
            if "lmd_sanity" in imported:
                current["lmd_sanity"] = imported["lmd_sanity"]
            current["source"] = "一图流导入（未提供的价值保留原值）"
            current["imported_at"] = datetime.now().timestamp()
            current["metadata"] = {
                **current["metadata"],
                "source": current["source"],
                "imported_at": current["imported_at"],
                "pricing_mode": "imported",
            }
        if prices or lmd_sanity is not None:
            current["prices"].update(prices or {})
            if lmd_sanity is not None:
                current["lmd_sanity"] = lmd_sanity
            current["source"] = "手动设置（未修改的价值保留原值）"
            current["metadata"] = {
                **current["metadata"],
                "source": current["source"],
                "pricing_mode": "custom",
            }
        for field, patch in (
            ("income_unit_values", income_unit_values),
            ("income_options", income_options),
        ):
            if patch is not None:
                values = dict(current.get(field, {}))
                for key, value in patch.items():
                    if value is None:
                        values.pop(key, None)
                    else:
                        values[key] = value
                current[field] = values
        connection.execute(
            "INSERT OR REPLACE INTO recycling_valuation VALUES (1, ?)",
            (json.dumps(current, ensure_ascii=False, allow_nan=False),),
        )
        connection.commit()
        return current


def _recycling_summary(connection, bounds):
    from arknights_mower.data import key_mapping
    from arknights_mower.utils.mastery_recommendation import get_skill_data
    from arknights_mower.utils.recycling import recycling_expectation

    where = " WHERE collected_at >= ? AND collected_at < ?"
    total = connection.execute(
        "SELECT COUNT(*) FROM recycling_collection" + where, bounds
    ).fetchone()[0]
    unknown_collections = connection.execute(
        "SELECT COUNT(*) FROM recycling_collection" + where + " AND materials = '{}'",
        bounds,
    ).fetchone()[0]
    totals = [
        {"name": name, "count": count}
        for name, count in connection.execute(
            "SELECT item.key, SUM(item.value) FROM recycling_collection, "
            "json_each(materials) AS item"
            + where
            + " GROUP BY item.key ORDER BY SUM(item.value) DESC, item.key",
            bounds,
        )
    ]
    item_data = get_skill_data().get("items", {})
    quality = collections.Counter()
    for item in totals:
        item_id = key_mapping.get(item["name"], [None])[0]
        item["rarity"] = item_data.get(item_id, {}).get("rarity")
        quality[item["rarity"]] += item["count"]
    return {
        "total": total,
        "materials": totals,
        "comparison": recycling_expectation(
            totals, unknown_collections, _recycling_valuation(connection)
        ),
        "qualities": [
            {"rarity": rarity, "count": count}
            for rarity, count in sorted(quality.items(), key=lambda row: row[0] or 0)
        ],
    }


def _recycling_snapshot(row):
    event_id, collected_at, operators, materials = row
    return {
        "id": event_id,
        "collected_at": collected_at,
        "operators": json.loads(operators) if operators else None,
        "materials": json.loads(materials) or None,
    }


def get_recycling_history(start_date, end_date, page=1, page_size=50):
    """Return local-calendar totals and a bounded page of collection snapshots."""
    bounds = _recycling_date_bounds(start_date, end_date)
    if not 1 <= page or not 1 <= page_size <= 200:
        raise ValueError("分页参数无效")
    with _conn() as connection:
        # One read transaction keeps counts, totals and details consistent.
        connection.execute("BEGIN")
        result = _recycling_summary(connection, bounds)
        rows = connection.execute(
            "SELECT c.event_id, c.collected_at, c.operators, c.materials, p.status "
            "FROM recycling_collection c LEFT JOIN recycling_report_progress p "
            "ON p.event_id = c.event_id "
            "WHERE c.collected_at >= ? AND c.collected_at < ? "
            "ORDER BY c.collected_at DESC, c.event_id DESC LIMIT ? OFFSET ?",
            (*bounds, page_size, (page - 1) * page_size),
        )
        result["records"] = [
            {
                **_recycling_snapshot(row[:4]),
                "upload_status": (row[4] or "pending")
                if json.loads(row[3])
                else "skipped",
            }
            for row in rows
        ]
        return result


def export_recycling_history(start_date, end_date):
    """Export all selected records and summaries from the same read snapshot."""
    from arknights_mower.utils.recycling_export import write_recycling_workbook

    bounds = _recycling_date_bounds(start_date, end_date)
    with _conn() as connection:
        connection.execute("BEGIN")
        summary = _recycling_summary(connection, bounds)
        rows = connection.execute(
            "SELECT event_id, collected_at, operators, materials "
            "FROM recycling_collection WHERE collected_at >= ? AND collected_at < ? "
            "ORDER BY collected_at DESC, event_id DESC",
            bounds,
        )
        return write_recycling_workbook(
            start_date, end_date, summary, (_recycling_snapshot(row) for row in rows)
        )


def _write_inventory_counts(conn, counts):
    conn.executemany(
        "INSERT INTO inventory (item_name, count) VALUES (?, ?) "
        "ON CONFLICT(item_name) DO UPDATE SET count = excluded.count",
        counts.items(),
    )
    conn.executemany(
        "DELETE FROM inventory_last_confirmed WHERE item_name = ?",
        [(name,) for name in counts],
    )


def save_inventory_counts(
    inventorys: dict[str, int],
    *,
    scanned_counts=None,
    scanned_at=0,
    scanned_observed_at=None,
    cloud_counts=None,
    cloud_at=0,
    inventory_uid="",
    force_cloud=False,
    invalidate_missing=False,
    invalidation_scope=None,
    discard_unobserved=False,
    preserve_cloud=(),
    display_fallbacks=None,
):
    with _conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        before_receipt = conn.total_changes
        if inventory_uid:
            from arknights_mower.utils.maa_catalyst import protect_cloud_balances

            blocked = set(preserve_cloud)
            if battle_inventory_active.is_set():
                blocked.update(("芯片助剂", "采购凭证"))
            preserve_cloud = blocked | protect_cloud_balances(
                conn, inventory_uid, cloud_counts or {}, cloud_at, blocked
            )
        receipt_changed = conn.total_changes != before_receipt
        effective = dict(inventorys)
        current = dict(conn.execute("SELECT item_name, count FROM inventory"))
        protected = dict(
            conn.execute(
                "SELECT item_name, observed_at FROM workshop_inventory_updates"
            )
        )
        pending = {
            name: (baseline, directions)
            for name, baseline, directions in conn.execute(
                "SELECT item_name, baseline, directions FROM workshop_inventory_pending"
            )
        }
        invalidated = set()
        if discard_unobserved and not battle_inventory_active.is_set():
            # Rows without a source or observation marker can outlive cleaned CSVs.
            invalidated = (
                current.keys()
                - effective.keys()
                - protected.keys()
                - pending.keys()
                - (scanned_counts or {}).keys()
                - (cloud_counts or {}).keys()
            )
        if invalidate_missing and cloud_at > 0 and not battle_inventory_active.is_set():
            missing = current.keys() - (cloud_counts or {}).keys()
            if invalidation_scope is not None:
                missing &= set(invalidation_scope)
            invalidated |= {
                name for name in missing if protected.get(name, 0) < cloud_at
            }
        invalidated.difference_update(preserve_cloud)
        if invalidated:
            conn.executemany(
                "DELETE FROM inventory WHERE item_name = ?",
                [(name,) for name in invalidated],
            )
            conn.executemany(
                "DELETE FROM workshop_inventory_pending WHERE item_name = ?",
                [(name,) for name in invalidated],
            )
            conn.executemany(
                "INSERT INTO workshop_inventory_updates (item_name, observed_at) VALUES (?, ?) "
                "ON CONFLICT(item_name) DO UPDATE SET observed_at = excluded.observed_at",
                [(name, cloud_at) for name in invalidated if invalidate_missing],
            )
            for name in invalidated:
                effective.pop(name, None)
                current.pop(name, None)
        if scanned_counts is not None:
            for name in (
                protected.keys()
                | (scanned_counts.keys() & effective.keys())
                | (cloud_counts or {}).keys()
            ):
                observed_at = protected.get(name, 0)
                # Depot scans cover only some categories. An absent item is not
                # an observed zero and must not advance its freshness marker.
                scanned = scanned_counts.get(name)
                source_at = (scanned_observed_at or {}).get(name, scanned_at)
                from_cloud = False
                if (
                    cloud_counts is not None
                    and name in cloud_counts
                    and (scanned is None or cloud_at >= source_at)
                ):
                    scanned = cloud_counts[name]
                    source_at = cloud_at
                    from_cloud = True
                if from_cloud and (
                    battle_inventory_active.is_set() or name in preserve_cloud
                ):
                    # Cloud can already include drops whose settlement receipt is pending.
                    # Keep the run's local baseline until all drop receipts are consumed.
                    if name in current:
                        effective[name] = current[name]
                    else:
                        effective.pop(name, None)
                    continue
                # Request time does not prove Skland inventory freshness. Keep
                # confirmed batch changes until the cloud reaches the predicted
                # count in its net direction; an actual game read can reconcile.
                # Once an item was both made and consumed, an intermediate cloud
                # count can cross that range. Only exact convergence is sufficient.
                if (
                    from_cloud
                    and not force_cloud
                    and name in pending
                    and name in current
                ):
                    (baseline, directions), expected = pending[name], current[name]
                    caught_up = (
                        scanned == expected
                        if directions == 3 or not isinstance(scanned, int)
                        else scanned >= expected
                        if expected > baseline
                        else scanned <= expected
                        if expected < baseline
                        else scanned == expected
                    )
                    if not caught_up:
                        effective[name] = expected
                        continue
                if (
                    source_at > observed_at
                    and isinstance(scanned, int)
                    and scanned >= 0
                ):
                    # A fresh source can reconcile crafting, loot and spending.
                    # Keep its marker: reopening the page must not restore cloud cache.
                    effective[name] = scanned
                    conn.execute(
                        "DELETE FROM workshop_inventory_pending WHERE item_name = ?",
                        (name,),
                    )
                    conn.execute(
                        "INSERT INTO workshop_inventory_updates (item_name, observed_at) VALUES (?, ?) "
                        "ON CONFLICT(item_name) DO UPDATE SET observed_at = excluded.observed_at",
                        (name, source_at),
                    )
                elif name in current:
                    effective[name] = current[name]
                else:
                    effective.pop(name, None)  # Preserve an unconfirmed/unknown count.
        else:
            conn.executemany(
                "DELETE FROM workshop_inventory_pending WHERE item_name = ?",
                [(name,) for name in effective],
            )
            conn.executemany(
                "UPDATE workshop_inventory_updates SET observed_at = ? WHERE item_name = ?",
                [
                    (datetime.now().timestamp(), name)
                    for name in effective
                    if name in protected
                ],
            )
        _write_inventory_counts(conn, effective)
        if display_fallbacks is not None:
            # A legacy row without a dated source can be shown, but cannot date a new snapshot.
            display_fallbacks.update(
                (name, current[name]) for name in current.keys() - effective.keys()
            )
            display_fallbacks.update(
                conn.execute("SELECT item_name, count FROM inventory_last_confirmed")
            )
        conn.commit()
        from arknights_mower.utils.workshop_limits import (
            clear_workshop_recipe_rejections,
        )

        observed = {}
        if scanned_counts is None:
            observed = dict.fromkeys(effective, datetime.now().timestamp())
        else:
            for counts, timestamp in (
                (scanned_counts, scanned_at),
                (
                    {} if battle_inventory_active.is_set() else cloud_counts or {},
                    cloud_at,
                ),
            ):
                for name, count in counts.items():
                    if name in effective and effective[name] == count:
                        source_at = (
                            (scanned_observed_at or {}).get(name, timestamp)
                            if counts is scanned_counts
                            else timestamp
                        )
                        observed[name] = max(source_at, observed.get(name, 0))
        clear_workshop_recipe_rejections(observed)
        if (
            invalidated
            or receipt_changed
            or any(current.get(name) != count for name, count in effective.items())
            or any(
                timestamp > protected.get(name, 0)
                for name, timestamp in observed.items()
            )
        ):
            workshop_inventory_changed.set()
        return effective


def restore_cached_inventory_counts(snapshots):
    """Seed missing baselines without rebasing current stock or renewing observations."""
    restored = {}
    with _conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if battle_inventory_active.is_set():
            return restored
        current = dict(conn.execute("SELECT item_name, count FROM inventory"))
        protected = dict(
            conn.execute(
                "SELECT item_name, observed_at FROM workshop_inventory_updates"
            )
        )
        for timestamp, counts in sorted(
            snapshots, key=lambda entry: entry[0], reverse=True
        ):
            for name, count in counts.items():
                if (
                    name in current
                    or name in restored
                    or timestamp <= protected.get(name, 0)
                ):
                    continue
                conn.execute(
                    "INSERT INTO workshop_inventory_updates (item_name, observed_at) VALUES (?, ?) "
                    "ON CONFLICT(item_name) DO UPDATE SET observed_at = excluded.observed_at",
                    (name, timestamp),
                )
                conn.execute(
                    "DELETE FROM workshop_inventory_pending WHERE item_name = ?",
                    (name,),
                )
                restored[name] = count
        _write_inventory_counts(conn, restored)
        conn.commit()
    if restored:
        workshop_inventory_changed.set()
    return restored


def get_inventory_counts(item_names: list[str] | None = None, *, for_display=False):
    query = "SELECT item_name, count FROM inventory"
    if for_display:
        query += " UNION ALL SELECT item_name, count FROM inventory_last_confirmed"
    if item_names:
        placeholders = ",".join("?" for _ in item_names)
        query = f"SELECT * FROM ({query}) WHERE item_name IN ({placeholders})"
    with _conn() as conn:
        return dict(conn.execute(query, item_names or ()))


def get_growth_preview_inventory(uid):
    """Read spendable quantities and their display fallbacks from one SQLite snapshot."""
    from arknights_mower.utils.maa_catalyst import unconfirmed_balance_items

    with _conn() as conn:
        conn.execute("BEGIN")
        available = dict(conn.execute("SELECT item_name, count FROM inventory"))
        retained = dict(
            conn.execute("SELECT item_name, count FROM inventory_last_confirmed")
        )
        for name in unconfirmed_balance_items(conn, uid):
            if name in available:
                retained[name] = available.pop(name)
    return available, retained


def _apply_inventory_delta(conn, delta):
    conn.executemany(
        "INSERT INTO workshop_inventory_pending (item_name, baseline, directions) "
        "SELECT item_name, count, ? FROM inventory WHERE item_name = ? "
        "ON CONFLICT(item_name) DO UPDATE SET directions = directions | excluded.directions",
        [(1 if amount > 0 else 2, name) for name, amount in delta.items() if amount],
    )
    conn.executemany(
        "UPDATE inventory SET count = MAX(0, count + ?) WHERE item_name = ?",
        [(amount, name) for name, amount in delta.items()],
    )
    _mark_workshop_inventory(conn, delta)


def apply_workshop_inventory(delta: dict[str, int]):
    """Persist confirmed crafting or drop deltas without restoring invalidated stock."""
    with _conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        before = dict(conn.execute("SELECT item_name, count FROM inventory"))
        _apply_inventory_delta(conn, delta)
        conn.commit()
        if any(
            name in before and max(0, before[name] + amount) != before[name]
            for name, amount in delta.items()
        ):
            workshop_inventory_changed.set()


def apply_mastery_inventory(char_id, skill_index, level):
    """Deduct a confirmed mastery stage once, including across restarts and replans."""
    from arknights_mower.utils.mastery_recommendation import get_skill_data

    if type(level) is not int or not 1 <= level <= 3:
        raise ValueError("无法确认专精材料扣减档位")
    data = get_skill_data()
    stage = data["characters"][char_id]["skills"][skill_index]["levels"][level - 1]
    costs = collections.Counter()
    for material in stage["materials"]:
        count = material["count"]
        if type(count) is not int or count <= 0:
            raise ValueError("专精材料消耗数量无效")
        costs[data["items"][material["id"]]["name"]] += count
    if not costs:
        raise ValueError("缺少当前专精档位的材料消耗")
    with _conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        receipt = conn.execute(
            "INSERT OR IGNORE INTO mastery_inventory_consumption "
            "(char_id, skill_index, level) VALUES (?, ?, ?)",
            (char_id, skill_index, level),
        )
        if receipt.rowcount == 0:
            return False
        current = dict(conn.execute("SELECT item_name, count FROM inventory"))
        # A confirmed payment cannot establish zero from an inconsistent baseline.
        unknown = [
            name for name, count in costs.items() if current.get(name, 0) < count
        ]
        conn.executemany(
            "DELETE FROM inventory WHERE item_name = ?", [(name,) for name in unknown]
        )
        conn.executemany(
            "DELETE FROM workshop_inventory_pending WHERE item_name = ?",
            [(name,) for name in unknown],
        )
        _apply_inventory_delta(conn, {name: -count for name, count in costs.items()})
        conn.commit()
    workshop_inventory_changed.set()
    return True


def _invalidate_inventory(conn, names, *, keep_last_confirmed):
    items = [(name,) for name in names]
    if keep_last_confirmed:
        conn.executemany(
            "INSERT OR IGNORE INTO inventory_last_confirmed(item_name, count) "
            "VALUES (?1, (SELECT count FROM inventory WHERE item_name = ?1))",
            items,
        )
    else:
        conn.executemany(
            "DELETE FROM inventory_last_confirmed WHERE item_name=?", items
        )
    conn.executemany("DELETE FROM inventory WHERE item_name=?", items)
    conn.executemany("DELETE FROM workshop_inventory_pending WHERE item_name=?", items)
    _mark_workshop_inventory(conn, names)


def invalidate_workshop_inventory(names, *, keep_last_confirmed=False):
    """An unconfirmed batch requires a depot read before these materials are reused."""
    with _conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        _invalidate_inventory(conn, names, keep_last_confirmed=keep_last_confirmed)
        conn.commit()
        workshop_inventory_changed.set()


def _mark_workshop_inventory(conn, names, observed_at=None):
    if observed_at is None:
        observed_at = datetime.now().timestamp()
    conn.executemany(
        "INSERT INTO workshop_inventory_updates (item_name, observed_at) VALUES (?, ?) "
        "ON CONFLICT(item_name) DO UPDATE SET observed_at = excluded.observed_at",
        [(name, observed_at) for name in names],
    )
    return observed_at


def save_log(message: str, task: str = "{}", level: str = "INFO"):
    try:
        with _conn() as conn:
            cursor = conn.cursor()
            if not task:
                task = "{}"
            if not isinstance(task, str):
                task = json.dumps(task, ensure_ascii=False)
            cursor.execute(
                "INSERT INTO log VALUES (?, ?, ?, ?)",
                (int(datetime.now().timestamp()), task, level, message),
            )
            conn.commit()
    except Exception as e:
        logger.error(f"Log DB error: {e}")


def save_exception(e: Exception):
    tb = traceback.format_exc()
    save_log(f"Exception: {str(e)}\n{tb}", task="{}", level="ERROR")


def record_operation_batch(
    stage_id: str,
    run_count: int,
    ap_cost: int | None,
    started_at: datetime,
    finished_at: datetime,
    duration_seconds: float,
    status: str = "success",
    drop_json: str | None = None,
):
    created_at = datetime.now().isoformat(sep=" ", timespec="seconds")
    with _conn() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO operation_history (stage_id, run_count, ap_cost, started_at, finished_at, duration_seconds, status, drop_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                stage_id,
                run_count,
                ap_cost,
                started_at.isoformat(sep=" ", timespec="seconds"),
                finished_at.isoformat(sep=" ", timespec="seconds"),
                duration_seconds,
                status,
                drop_json,
                created_at,
            ),
        )
        conn.commit()


def get_stage_operation_duration(
    stage_id: str,
    fallback_seconds: int,
):
    with _conn() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT duration_seconds FROM operation_history "
            "WHERE stage_id = ? AND status = 'success' "
            "ORDER BY id DESC LIMIT 1",
            (stage_id,),
        )
        row = cursor.fetchone()
    if row is None or row[0] is None:
        return fallback_seconds
    try:
        return max(1, int(row[0]))
    except (TypeError, ValueError):
        return fallback_seconds
