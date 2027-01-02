import json
import os
import sqlite3
from contextlib import contextmanager
from itertools import batched, chain
from typing import Optional

from arknights_mower.utils.log import logger
from arknights_mower.utils.mastery_order import (
    interleave_mastery_plans,
    mastery_current_level,
)
from arknights_mower.utils.mastery_support_types import (
    DEFAULT_SWAP_BUFFER_MINUTES,
    DEFAULT_SWAP_BUFFERS,
    TrainingInputs,
    configured_swap_buffer,
    encode_supports,
)
from arknights_mower.utils.path import get_path
from arknights_mower.utils.skill_label import format_skill_label

_PLAN_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS mastery_plan ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT,"
    "char_id TEXT NOT NULL,"
    "char_name TEXT,"
    "skill_index INTEGER NOT NULL,"
    "skill_name TEXT,"
    "target_level INTEGER NOT NULL,"
    "status TEXT NOT NULL DEFAULT 'idle',"
    "failed_reason TEXT,"
    "priority INTEGER NOT NULL DEFAULT 0,"
    "expires_at TEXT,"
    "swap_frozen INTEGER DEFAULT 0,"
    "support_plan TEXT,"
    "support_runtime TEXT,"
    "created_at TEXT DEFAULT (datetime('now','localtime'))"
    ")"
)

_ROUTE_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS mastery_route ("
    "profession TEXT NOT NULL,"
    "supports TEXT NOT NULL DEFAULT '{}',"
    "is_default INTEGER DEFAULT 0,"
    "optimal INTEGER NOT NULL DEFAULT 0,"
    "half_off INTEGER NOT NULL DEFAULT 1,"
    "created_at TEXT DEFAULT (datetime('now','localtime')),"
    "UNIQUE(profession, is_default)"
    ")"
)

_NOTIFY_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS mastery_notify ("
    "notify_type TEXT NOT NULL,"
    "dedup_key TEXT NOT NULL,"
    "sent_at TEXT DEFAULT (datetime('now','localtime')),"
    "PRIMARY KEY (notify_type, dedup_key)"
    ")"
)

VALID_STATUSES = (
    "idle",
    "arranging",
    "training",
    "waiting_collect",
    "completed",
    "failed",
)


def _db(path: Optional[str] = None) -> sqlite3.Connection:
    if path is None:
        get_path("@app/tmp").mkdir(exist_ok=True)
        path = str(get_path("@app/tmp/data.db"))
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


# 已建表库路径集合：`_ensure_tables` 进程内每个库只跑一次（表结构只在代码升级时变）。
# 连接仍每次新开（避开 sqlite 跨线程复用）。
_tables_created: set = set()
# 写锁阻止清除时，只屏蔽同一数据库、同一计划中已中断的那段出勤。
_interrupted_work: set[tuple[str, int, str]] = set()


@contextmanager
def _conn(path: Optional[str] = None):
    if path is None:
        get_path("@app/tmp").mkdir(exist_ok=True)
        path = str(get_path("@app/tmp/data.db"))
    # 数据库文件被删/为空（新库）→ 重置该库建表标记，本次连接重建表（守卫，
    # 防运行中丢库后 no-such-table；空文件=全新库尚未建表）
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        _tables_created.discard(path)
    conn = _db(path)
    try:
        _ensure_tables(conn, path)
        yield conn
    finally:
        conn.close()


def _ensure_tables(conn: sqlite3.Connection, path: str):
    """建表/迁移检查，每个库路径进程内只跑一次。"""
    if path in _tables_created:
        return
    cur = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='mastery_plan'"
    )
    if cur.fetchone():
        cols = {row[1] for row in conn.execute("PRAGMA table_info(mastery_plan)")}
        if "target_level" not in cols:
            conn.execute("DROP TABLE mastery_plan")
    conn.execute(_PLAN_SCHEMA)
    conn.execute(_ROUTE_SCHEMA)
    conn.execute(_NOTIFY_SCHEMA)
    plan_cols = {row[1] for row in conn.execute("PRAGMA table_info(mastery_plan)")}
    for column in ("support_plan", "support_runtime"):
        if column not in plan_cols:
            conn.execute(f"ALTER TABLE mastery_plan ADD COLUMN {column} TEXT")
    route_cols = {row[1] for row in conn.execute("PRAGMA table_info(mastery_route)")}
    if "optimal" not in route_cols:
        conn.execute(
            "ALTER TABLE mastery_route ADD COLUMN optimal INTEGER NOT NULL DEFAULT 0"
        )
    if "half_off" not in route_cols:
        conn.execute(
            "ALTER TABLE mastery_route ADD COLUMN half_off INTEGER NOT NULL DEFAULT 1"
        )
    conn.commit()
    _tables_created.add(path)


# --- Plan CRUD ---


def _work_key(conn, plan):
    previous = plan["support_runtime"]
    if not isinstance(previous, str):
        previous = encode_supports(previous)
    return conn.execute("PRAGMA database_list").fetchone()[2], plan["id"], previous


def _clear_route_attendance(conn, key):
    conn.execute("PRAGMA busy_timeout=0")
    conn.execute(
        "UPDATE mastery_plan SET support_runtime=NULL WHERE id=? AND support_runtime=?",
        key[1:],
    )
    conn.commit()
    _interrupted_work.discard(key)


def discard_route_attendance(plan):
    """按观测前的出勤记录清除，保留后来写入的阶段和协助方案。"""
    with _conn() as conn:
        key = _work_key(conn, plan)
        try:
            _clear_route_attendance(conn, key)
        except sqlite3.Error:
            _interrupted_work.add(key)
            raise


def _read_plan(row, conn):
    """读到已中断的旧出勤时补写清除，仍有写锁时仅屏蔽该记录。"""
    plan = lazy_fill_plan_names(dict(row), conn)
    if _interrupted_work and plan.get("support_runtime"):
        key = _work_key(conn, plan)
        if key in _interrupted_work:
            try:
                _clear_route_attendance(conn, key)
            except sqlite3.Error:
                conn.rollback()
            plan["support_runtime"] = None
    return plan


def lazy_fill_plan_names(plan: dict, conn: sqlite3.Connection = None) -> dict:
    """存量计划懒填充：char_name 为 NULL 补干员名；skill_name 为占位
    `技能{N}` 时并入真名、写成规范格式 `{序数}技能·真名`。

    不改变行为；只在缺字段时写库，返回补全后的计划 dict。
    """
    changed = False
    if not plan.get("char_name"):
        name = _resolve_char_name(plan.get("char_id", ""))
        if name:
            plan["char_name"] = name
            changed = True
    skill_name = plan.get("skill_name") or ""
    if _is_placeholder_skill_name(skill_name):
        real = _resolve_skill_name(plan.get("char_id", ""), plan.get("skill_index", 0))
        plan["skill_name"] = format_skill_label(plan.get("skill_index", 0), real)
        changed = True
    if changed and conn is not None:
        conn.execute(
            "UPDATE mastery_plan SET char_name=?, skill_name=? WHERE id=?",
            (plan.get("char_name"), plan.get("skill_name"), plan["id"]),
        )
    return plan


def _is_placeholder_skill_name(skill_name) -> bool:
    from arknights_mower.utils.skill_label import is_placeholder_skill_name

    return is_placeholder_skill_name(skill_name)


def _resolve_char_name(char_id: str) -> str:
    from arknights_mower.utils.mastery_recommendation import get_skill_data

    try:
        return (
            get_skill_data().get("characters", {}).get(char_id, {}).get("name", char_id)
        )
    except Exception:
        return char_id


def _resolve_skill_name(char_id: str, skill_index: int):
    from arknights_mower.utils.mastery_recommendation import get_skill_real_name

    return get_skill_real_name(char_id, skill_index)


def insert_plan(
    char_id: str,
    skill_index: int,
    target_level: int,
    skill_name: Optional[str] = None,
    char_name: Optional[str] = None,
    priority: int = 0,
    path: Optional[str] = None,
    support_plan: Optional[dict] = None,
) -> int:
    # 技能名存规范格式 `{序数}技能·真名`；占位/缺名时用真名懒填充再格式化。
    if not skill_name or _is_placeholder_skill_name(skill_name):
        skill_name = _resolve_skill_name(char_id, skill_index)
    skill_name = format_skill_label(skill_index, skill_name)
    if not char_name:
        char_name = _resolve_char_name(char_id)
    try:
        with _conn(path) as conn:
            cursor = conn.execute(
                "INSERT INTO mastery_plan (char_id, char_name, skill_index, skill_name, target_level, priority, support_plan) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    char_id,
                    char_name,
                    skill_index,
                    skill_name,
                    target_level,
                    priority,
                    encode_supports(support_plan),
                ),
            )
            conn.commit()
            return cursor.lastrowid
    except Exception as e:
        logger.error(f"insert_plan failed: {e}")
        return -1


DEFAULT_TARGET_LEVEL = 3  # 与推荐层一致（R-03：推荐恒专三），B7 统一计划创建目标


def get_plan_by_skill(
    char_id: str, skill_index: int, path: Optional[str] = None
) -> Optional[dict]:
    """按 (干员, 技能) 取一条未结束的计划（completed 除外）；没有则 None。

    判「未结束」而不是「未完成」：failed 也算已有（重复添加时不新建行，由调用方把它
    放回待执行再派发）。completed 不拦——先练到专一完成、过一阵想继续练专三，要能再建。

    同一技能可能有多条存量重复行（`insert_plan` 无去重，表上也没有唯一约束，见
    doc/mastery-constraints.md §5.1）——按 (priority, id) 取第一条，与
    `get_all_plans` / `get_reconcile_plans` 的「重复计划（同干员技能）时优先高优先级
    一条，不重复管理」口径一致。
    """
    try:
        with _conn(path) as conn:
            row = conn.execute(
                "SELECT * FROM mastery_plan WHERE char_id=? AND skill_index=? "
                "AND status != 'completed' ORDER BY priority, id LIMIT 1",
                (char_id, skill_index),
            ).fetchone()
            return _read_plan(row, conn) if row else None
    except Exception as e:
        logger.error(f"get_plan_by_skill failed: {e}")
        return None


def describe_existing_plan(plan: dict) -> str:
    """已有计划的一句话状态描述（重复添加时给用户看的原因）。"""
    status = plan.get("status")
    if status == "failed":
        reason = plan.get("failed_reason") or "原因未知"
        return f"此前失败：{reason}"
    if status == "idle":
        return "已在待执行队列"
    return "已在训练中"


def add_plan_checked(
    char_id: str,
    skill_index: int,
    target_level: Optional[int] = None,
    skill_name: Optional[str] = None,
    char_name: Optional[str] = None,
    priority: int = 0,
    path: Optional[str] = None,
    support_mode: str = "auto",
    planning: bool = False,
) -> tuple[int, Optional[str]]:
    """统一计划创建入口（B7）：校验 target_level 范围 + 干员当前等级 + 技能是否已有计划。

    target_level 缺省 = 专三（与推荐一致，消除「推荐专三、创建专一」分歧）。
    返回 (plan_id, error)：成功 (id>0, None)；拒绝/失败 (<=0, 错误文案)。
    干员当前等级取自 cultivate.json，读不到（文件缺失/干员不在）则跳过该校验——
    执行层已到target检测按截图兜底，档位读失败保守化不回退。

    (干员, 技能) 已有未结束的计划时拒绝：统一入口拦一次，HTTP API 和 agent 工具两条路
    一起覆盖，不会再累积重复行（重复行会让派发按行各发一条一模一样的「开始训练」，
    队列里只有一条能真跑、其余扑空）。要「马上开始已有计划」由 views/mastery.py 的
    重复添加分支处理，不在这里建新行。
    """
    if target_level is None:
        target_level = DEFAULT_TARGET_LEVEL
    if support_mode not in ("auto", "route"):
        return -1, "协助方式无效（需 auto/route）"
    if type(skill_index) is not int or skill_index not in (0, 1, 2):
        return -1, "技能序号无效（需 0/1/2）"
    # bool 是 int 子类（True==1），JSON true 不得被当作 target=1 静默接受
    if (
        isinstance(target_level, bool)
        or not isinstance(target_level, int)
        or target_level not in (1, 2, 3)
    ):
        return -1, f"目标专精等级无效: {target_level}（需 1/2/3）"
    from arknights_mower.utils.mastery_recommendation import (
        UNTRAINABLE_CHAR_IDS,
        get_current_mastery_level,
        get_mastery_requirement_error,
    )

    if char_id in UNTRAINABLE_CHAR_IDS:
        return -1, "该干员为肉鸽赠送干员，无法在训练室专精技能"
    requirement_error = get_mastery_requirement_error(char_id)
    if requirement_error and not planning:
        return -1, requirement_error
    if planning:
        from arknights_mower.utils.mastery_recommendation import get_skill_data

        levels = (
            get_skill_data().get("characters", {}).get(char_id, {}).get("skills", [])
        )
        if skill_index >= len(levels) or not levels[skill_index].get("levels"):
            return -1, "该技能不支持专精"
    existing = get_plan_by_skill(char_id, skill_index, path)
    if existing is not None:
        return -1, (
            f"该干员该技能已有计划（{describe_existing_plan(existing)}，"
            f"目标专{existing.get('target_level')}），未新建"
        )
    current_level = get_current_mastery_level(char_id, skill_index)
    if current_level is not None and current_level >= target_level:
        return -1, f"该干员技能已专{current_level}，无需再练到专{target_level}"
    from arknights_mower.utils.mastery_support import (
        RosterUnavailableError,
        SupportPlanError,
        plan_supports,
    )

    try:
        support_plan = (
            None
            if support_mode == "route" or requirement_error
            else plan_supports(
                char_id,
                current_level or 0,
                target_level,
                inputs=TrainingInputs(
                    buffer=configured_swap_buffer(get_route_settings(path))
                ),
            )
        )
    except RosterUnavailableError:
        support_plan = None  # Keep the pre-existing manual route entry without BOX.
    except SupportPlanError as exc:
        return -1, str(exc)
    plan_id = insert_plan(
        char_id=char_id,
        skill_index=skill_index,
        target_level=target_level,
        skill_name=skill_name,
        char_name=char_name,
        priority=priority,
        path=path,
        support_plan=support_plan,
    )
    if plan_id > 0:
        return plan_id, None
    return -1, "插入失败"


def save_support_plan(plan_id, support_plan, *, runtime=False, expected=None):
    """Persist a route snapshot; UI edits cannot change a stage while it is executing."""
    column = "support_runtime" if runtime else "support_plan"
    with _conn() as conn:
        guard = "" if runtime else " AND status IN ('idle','failed')"
        clear_runtime = "" if runtime else ", support_runtime=NULL"
        parameters = [encode_supports(support_plan), plan_id]
        if not runtime and expected is not None:
            guard = " AND status=? AND support_plan IS ? AND support_runtime IS ?"
            parameters.extend(
                [
                    expected["status"],
                    expected.get("support_plan"),
                    expected.get("support_runtime"),
                ]
            )
            if expected["status"] not in ("idle", "failed"):
                clear_runtime = ""
        cursor = conn.execute(
            f"UPDATE mastery_plan SET {column}=?{clear_runtime} WHERE id=?{guard}",
            parameters,
        )
        conn.commit()
        return cursor.rowcount == 1


def get_all_plans(path: Optional[str] = None) -> list[dict]:
    try:
        with _conn(path) as conn:
            rows = conn.execute(
                "SELECT * FROM mastery_plan WHERE status NOT IN ('completed', 'failed') "
                "ORDER BY priority, id"
            ).fetchall()
            return [_read_plan(r, conn) for r in rows]
    except Exception as e:
        logger.error(f"get_all_plans failed: {e}")
        return []


def get_plan_by_id(plan_id: int, path: Optional[str] = None) -> Optional[dict]:
    try:
        with _conn(path) as conn:
            row = conn.execute(
                "SELECT * FROM mastery_plan WHERE id=?", (plan_id,)
            ).fetchone()
            return _read_plan(row, conn) if row else None
    except Exception as e:
        logger.error(f"get_plan_by_id failed: {e}")
        return None


def complete_satisfied_idle_plans(levels, path: Optional[str] = None) -> int:
    """Close waiting plans whose target is already reached in the synchronized BOX."""
    known = [
        (char_id, index, level)
        for (char_id, index), level in levels.items()
        if type(level) is int and 1 <= level <= 3
    ]
    if not known:
        return 0
    with _conn(path) as conn:
        cursor = conn.executemany(
            "UPDATE mastery_plan SET status='completed' "
            "WHERE status='idle' AND char_id=? AND skill_index=? AND target_level<=?",
            known,
        )
        conn.commit()
        return cursor.rowcount


def _synced_mastery_keys(box):
    return [
        (char["id"], index)
        for char in box.get("characters", [])
        if isinstance(char, dict)
        and isinstance(char.get("id"), str)
        and isinstance(char.get("skills"), list)
        for index, skill in enumerate(char["skills"][:3])
        if isinstance(skill, dict)
        and type(skill.get("level")) is int
        and skill["level"] == 3
    ]


def has_synced_mastery_completion(box) -> bool:
    """Check whether this snapshot requires recalibrating a collected plan's stock."""
    known = set(_synced_mastery_keys(box))
    if not known:
        return False
    with _conn() as conn:
        return any(
            (row["char_id"], row["skill_index"]) in known
            for row in conn.execute(
                "SELECT char_id, skill_index FROM mastery_plan "
                "WHERE status!='completed' AND target_level=3"
            )
        )


def complete_synced_mastery_plans(box, path=None) -> int:
    """Fresh mastery three confirms that the matching training was collected."""
    known = _synced_mastery_keys(box)
    if not known:
        return 0
    with _conn(path) as conn:
        # Match pairs in bounded batches without adding an index to existing databases.
        limit = conn.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER)
        batch_size = max(1, min(500, limit // 2))
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='trigger' "
            "AND tbl_name='mastery_plan' COLLATE NOCASE"
        ).fetchone():
            # Triggers can observe the order of skills in the snapshot.
            batch_size = 1
        completed = 0
        for batch in batched(known, batch_size):
            pairs = ",".join(["(?,?)"] * len(batch))
            completed += conn.execute(
                "UPDATE mastery_plan SET status='completed', failed_reason=NULL, "
                "expires_at=NULL, swap_frozen=0, support_runtime=NULL "
                "WHERE status IN ('idle', 'arranging', 'training', 'waiting_collect', 'failed') "
                "AND target_level=3 "
                f"AND (char_id, skill_index) IN (VALUES {pairs})",
                tuple(chain.from_iterable(batch)),
            ).rowcount
        conn.commit()
        return completed


def get_completed_mastery_plan(char_name, skill_index):
    """Find a completed mastery-three plan matching a cached room identity."""
    try:
        with _conn() as conn:
            row = conn.execute(
                "SELECT * FROM mastery_plan WHERE status='completed' AND target_level=3 "
                "AND char_name=? AND skill_index=? ORDER BY id DESC LIMIT 1",
                (char_name, skill_index),
            ).fetchone()
            return dict(row) if row else None
    except sqlite3.Error:
        logger.exception("已完成专精计划读取失败，保留训练室缓存")
        return None


def get_active_plan(path: Optional[str] = None) -> Optional[dict]:
    try:
        with _conn(path) as conn:
            row = conn.execute(
                "SELECT * FROM mastery_plan WHERE status IN ('arranging', 'training', 'waiting_collect') "
                "LIMIT 1"
            ).fetchone()
            return _read_plan(row, conn) if row else None
    except Exception as e:
        logger.error(f"get_active_plan failed: {e}")
        return None


def get_next_idle_plan(path: Optional[str] = None) -> Optional[dict]:
    try:
        with _conn(path) as conn:
            row = conn.execute(
                "SELECT * FROM mastery_plan WHERE status='idle' ORDER BY priority, id LIMIT 1"
            ).fetchone()
            return _read_plan(row, conn) if row else None
    except Exception as e:
        logger.error(f"get_next_idle_plan failed: {e}")
        return None


def normalize_mastery_queue(levels, path=None):
    """Persist consecutive skill priority without changing active training."""
    from .mastery_order import consecutive_mastery_plans

    with _conn(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        plans = [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM mastery_plan WHERE status NOT IN ('completed', 'failed') "
                "ORDER BY priority, id"
            )
        ]
        from . import config

        ordered = consecutive_mastery_plans(
            plans, levels, consecutive_skills=config.conf.mastery_consecutive_skills
        )
        conn.executemany(
            "UPDATE mastery_plan SET priority=? WHERE id=?",
            [
                (index, plan["id"])
                for index, plan in enumerate(ordered)
                if plan["priority"] != index
            ],
        )
        conn.commit()
    return get_all_plans(path) if path is not None else get_all_plans()


def get_failed_plans(path: Optional[str] = None) -> list[dict]:
    """failed 状态的计划（含 failed_reason）。

    消费方：① 前端展示失败原因（避免计划"凭空消失"）；② `get_reconcile_plans`
    （reconcile 计划集 = 非终态 + failed，按截图恢复 training——§4 SM-09 的
    「执行循环不含 failed」已修改，reconcile 现在能看到 failed）。
    """
    try:
        with _conn(path) as conn:
            rows = conn.execute(
                "SELECT * FROM mastery_plan WHERE status='failed' ORDER BY priority, id"
            ).fetchall()
            return [_read_plan(r, conn) for r in rows]
    except Exception as e:
        logger.error(f"get_failed_plans failed: {e}")
        return []


def get_reconcile_plans(path: Optional[str] = None) -> list[dict]:
    """reconcile 用计划集 = 非终态 + failed（completed 仍排除）。

    此前 get_all_plans 排除 failed → `_match_plan` 永不命中 failed，DB failed 但实际
    在训练时计划状态永不改正（2026-08-16 若叶睦事故）。reconcile 需要看到 failed 以便
    按截图恢复 training；completed 是真正终态（已收取完成），不恢复。按 (priority, id)
    排序——重复计划（同干员技能）时优先高优先级一条，不重复管理。
    """
    plans = get_all_plans(path) + get_failed_plans(path)
    plans.sort(key=lambda p: (p.get("priority", 0), p.get("id", 0)))
    return plans


def get_material_waiting_plan(plans: list[dict]) -> Optional[dict]:
    """已确认开训后缺料的未完成计划阻止后续计划开始。"""
    return next(
        (
            plan
            for plan in plans
            if plan.get("status") in ("idle", "failed")
            and plan.get("expires_at")
            and plan.get("failed_reason") == "材料不足"
        ),
        None,
    )


def update_plan_status(
    plan_id: int,
    status: str,
    failed_reason: Optional[str] = None,
    expires_at: Optional[str] = None,
    swap_frozen: Optional[int] = None,
    path: Optional[str] = None,
) -> bool:
    if status not in VALID_STATUSES:
        logger.error(f"Invalid status: {status}")
        return False
    try:
        with _conn(path) as conn:
            fields = ["status=?"]
            values: list = [status]
            if failed_reason is not None:
                fields.append("failed_reason=?")
                values.append(failed_reason)
            if expires_at is not None:
                fields.append("expires_at=?")
                values.append(expires_at)
            if swap_frozen is not None:
                fields.append("swap_frozen=?")
                values.append(swap_frozen)
            values.append(plan_id)
            cursor = conn.execute(
                f"UPDATE mastery_plan SET {', '.join(fields)} WHERE id=? "
                "AND (status!='completed' OR ?='completed')",
                [*values, status],
            )
            conn.commit()
            return cursor.rowcount > 0
    except Exception as e:
        logger.error(f"update_plan_status failed: {e}")
        return False


def update_plan_priority(
    plan_id: int, priority: int, path: Optional[str] = None
) -> bool:
    try:
        with _conn(path) as conn:
            conn.execute(
                "UPDATE mastery_plan SET priority=? WHERE id=?", (priority, plan_id)
            )
            conn.commit()
            return True
    except Exception as e:
        logger.error(f"update_plan_priority failed: {e}")
        return False


@contextmanager
def reordered_plan_priorities(skill_order, locked_keys, path=None):
    """Commit all skill priorities together with the caller's configuration save."""
    try:
        with _conn(path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            plans = [
                dict(row)
                for row in conn.execute(
                    "SELECT * FROM mastery_plan WHERE status NOT IN ('completed', 'failed') "
                    "ORDER BY priority, id"
                )
            ]
            keys = {f"skill:{p['char_id']}:{p['skill_index']}" for p in plans}
            waiting = get_material_waiting_plan(plans)
            protected = {
                f"skill:{p['char_id']}:{p['skill_index']}"
                for p in plans
                if p["status"] in ("arranging", "training", "waiting_collect")
                or p is waiting
            }
            if keys != set(skill_order) or protected != set(locked_keys):
                raise ValueError("专精计划已变化，请刷新养成计划后重试")
            ranks = {key: index for index, key in enumerate(skill_order)}
            conn.executemany(
                "UPDATE mastery_plan SET priority=? WHERE id=?",
                [
                    (ranks[f"skill:{p['char_id']}:{p['skill_index']}"], p["id"])
                    for p in plans
                ],
            )
            yield
            conn.commit()
    except sqlite3.Error as exc:
        raise OSError("专精顺序保存失败") from exc


def auto_interleave_new_plans(
    new_plan_ids: list[int],
    path: Optional[str] = None,
    order=(),
) -> bool:
    """Append new plans to saved order, or alternate default operator groups."""
    if not new_plan_ids:
        return True
    try:
        with _conn(path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = [
                dict(row)
                for row in conn.execute(
                    "SELECT * FROM mastery_plan "
                    "WHERE status NOT IN ('completed', 'failed') ORDER BY priority, id"
                ).fetchall()
            ]
            new_ids = set(new_plan_ids)
            plans = [row for row in rows if row["id"] not in new_ids]
            plans.extend(row for row in rows if row["id"] in new_ids)
            if order:
                ranks = {key: index for index, key in enumerate(order)}
                waiting = get_material_waiting_plan(plans)
                ordered = sorted(
                    plans,
                    key=lambda p: (
                        not (
                            p["status"] in ("arranging", "training", "waiting_collect")
                            or p is waiting
                        ),
                        ranks.get(
                            f"skill:{p['char_id']}:{p['skill_index']}", len(ranks)
                        ),
                    ),
                )
            else:
                from . import config
                from .mastery_recommendation import get_current_mastery_level

                levels = {}
                for plan in plans:
                    key = (plan["char_id"], plan["skill_index"])
                    current = get_current_mastery_level(*key)
                    levels[key] = (
                        current if current is not None else mastery_current_level(plan)
                    )
                ordered = interleave_mastery_plans(
                    plans,
                    levels,
                    consecutive_skills=config.conf.mastery_consecutive_skills,
                )
            conn.executemany(
                "UPDATE mastery_plan SET priority=? WHERE id=?",
                (
                    (priority, plan["id"])
                    for priority, plan in enumerate(ordered)
                    if plan["priority"] != priority
                ),
            )
            conn.commit()
        return True
    except Exception as exc:
        logger.error(f"auto_interleave_new_plans failed: {exc}")
        return False


def delete_plan(plan_id: int, path: Optional[str] = None) -> bool:
    try:
        with _conn(path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM mastery_plan WHERE id=?", (plan_id,))
            # 删计划顺带清通知去重（②③⑥⑦⑧ 用 str(plan_id) 作 dedup_key）——
            # 避免孤儿 dedup 残留；重加同计划（新 id）本就会重新通知，这里是卫生清理。
            conn.execute(
                "DELETE FROM mastery_notify WHERE dedup_key=?", (str(plan_id),)
            )
            prefix = f"{plan_id}:"
            conn.execute(
                "DELETE FROM mastery_notify WHERE notify_type IN ('support_swap', 'amiya_form') "
                "AND substr(dedup_key, 1, ?) = ?",
                (len(prefix), prefix),
            )
            conn.commit()
            return True
    except Exception as e:
        logger.error(f"delete_plan failed: {e}")
        return False


def get_all_history(path: Optional[str] = None) -> list[dict]:
    try:
        with _conn(path) as conn:
            rows = conn.execute(
                "SELECT * FROM mastery_plan ORDER BY id DESC LIMIT 200"
            ).fetchall()
            return [dict(r) for r in rows]
    except Exception as e:
        logger.error(f"get_all_history failed: {e}")
        return []


def is_operator_busy(name_or_id: str, path: Optional[str] = None) -> bool:
    """干员是否被专精占用（arranging/training/waiting_collect）。

    状态集补 waiting_collect（练完没收时干员仍锁在训练室）；
    名/ID 归一化——按 char_id 或 char_name 匹配，NULL char_name 的存量
    计划回退查表（char_name 填充前按名会漏判 → 训练中干员被当空闲挪走）。
    """
    try:
        with _conn(path) as conn:
            rows = conn.execute(
                "SELECT char_id, char_name FROM mastery_plan "
                "WHERE status IN ('arranging', 'training', 'waiting_collect')"
            ).fetchall()
        for row in rows:
            if row["char_id"] == name_or_id or row["char_name"] == name_or_id:
                return True
            if (
                row["char_name"] is None
                and _resolve_char_name(row["char_id"]) == name_or_id
            ):
                return True
        return False
    except Exception:
        return False


def retry_failed_plans(path: Optional[str] = None) -> int:
    """仓库扫描后调用：将 failed 重置为 idle，保留确认开训后的缺料原因。返回重置数量。"""
    try:
        with _conn(path) as conn:
            cursor = conn.execute(
                "UPDATE mastery_plan SET status='idle', "
                "failed_reason=CASE WHEN failed_reason='材料不足' "
                "AND expires_at IS NOT NULL AND expires_at != '' "
                "THEN failed_reason ELSE NULL END "
                "WHERE status='failed'"
            )
            conn.commit()
            return cursor.rowcount
    except Exception as e:
        logger.error(f"retry_failed_plans failed: {e}")
        return 0


# --- 通知去重（仅三类各一次） ---


def should_notify(notify_type: str, dedup_key: str, path: Optional[str] = None) -> bool:
    """某类型通知的 (type, dedup_key) 是否尚未发过；首次为 True 并落库去重。

    dedup_key：① 用倒计时结束时刻（训练未变不重发）；②③ 用 plan id。
    """
    try:
        with _conn(path) as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO mastery_notify (notify_type, dedup_key) VALUES (?, ?)",
                (notify_type, dedup_key),
            )
            conn.commit()
            return cur.rowcount > 0
    except Exception as e:
        logger.error(f"should_notify failed: {e}")
        return True


# --- Route CRUD ---


def save_route(
    profession: str,
    supports_json: str,
    is_default: int = 0,
    optimal: bool = False,
    half_off: bool = True,
    path: Optional[str] = None,
):
    try:
        with _conn(path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO mastery_route "
                "(profession, supports, is_default, optimal, half_off) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    profession,
                    supports_json,
                    is_default,
                    int(optimal),
                    int(half_off),
                ),
            )
            conn.commit()
    except Exception as e:
        logger.error(f"save_route failed: {e}")


# 全局路线设置的保留职业行：中枢加成 + 换人缓冲时间，存 supports JSON。
# 归在「路线配置」里——DB 管理删「专精路线配置」会一起清掉（回默认）；get_all_routes 排除。
_SETTINGS_PROFESSION = "__mastery_settings__"
_SETTINGS_DEFAULTS = {
    "central_bonus": 0,
    "mastery_swap_buffer": DEFAULT_SWAP_BUFFER_MINUTES,
}


def get_route_settings(path: Optional[str] = None) -> dict:
    """读取中枢加成及兼容旧键的减半换人缓冲（分钟）。

    存 `mastery_route` 保留行（_SETTINGS_PROFESSION 的 supports JSON）。
    缺行统一使用十分钟，显式设置保持用户选择。
    """
    defaults = {
        **_SETTINGS_DEFAULTS,
        "mastery_swap_buffers": dict(DEFAULT_SWAP_BUFFERS),
    }
    try:
        with _conn(path) as conn:
            row = conn.execute(
                "SELECT * FROM mastery_route WHERE profession=? AND is_default=0",
                (_SETTINGS_PROFESSION,),
            ).fetchone()
            if row:
                try:
                    parsed = json.loads(row["supports"])
                except (TypeError, ValueError):
                    parsed = {}
                if isinstance(parsed, dict):
                    defaults.update({k: parsed[k] for k in defaults if k in parsed})
                    if parsed.get("mastery_swap_buffers") == {
                        "no_central": 10,
                        "central": 15,
                        "central_unhalved_m2": 30,
                    }:
                        parsed["mastery_swap_buffers"] = dict(DEFAULT_SWAP_BUFFERS)
                        cursor = conn.execute(
                            "UPDATE mastery_route SET supports=? WHERE profession=? AND supports=?",
                            (
                                json.dumps(parsed, ensure_ascii=False),
                                _SETTINGS_PROFESSION,
                                row["supports"],
                            ),
                        )
                        conn.commit()
                        if cursor.rowcount == 0:
                            return get_route_settings(path)
                    if isinstance(parsed.get("mastery_swap_buffers"), dict):
                        defaults["mastery_swap_buffers"] = {
                            **DEFAULT_SWAP_BUFFERS,
                            **parsed["mastery_swap_buffers"],
                        }
                    elif "mastery_swap_buffer" in parsed:
                        defaults["mastery_swap_buffers"] = dict(DEFAULT_SWAP_BUFFERS)
                        # The persisted map is the migration marker. Subsequent
                        # reads must preserve even user-selected 10/10/10 values.
                        migrated = {
                            **parsed,
                            "mastery_swap_buffers": defaults["mastery_swap_buffers"],
                        }
                        cursor = conn.execute(
                            "UPDATE mastery_route SET supports=? "
                            "WHERE profession=? AND is_default=0 AND supports=?",
                            (
                                json.dumps(migrated, ensure_ascii=False),
                                _SETTINGS_PROFESSION,
                                row["supports"],
                            ),
                        )
                        conn.commit()
                        if cursor.rowcount == 0:
                            # A concurrent save takes precedence over migration.
                            return get_route_settings(path)
    except Exception as e:
        logger.error(f"get_route_settings failed: {e}")
    return defaults


def save_route_settings(
    central_bonus: int = 0,
    mastery_swap_buffer: int = DEFAULT_SWAP_BUFFER_MINUTES,
    path: Optional[str] = None,
    *,
    mastery_swap_buffers: dict | None = None,
):
    try:
        payload = json.dumps(
            {
                "central_bonus": int(central_bonus),
                "mastery_swap_buffer": int(mastery_swap_buffer),
                "mastery_swap_buffers": (
                    {**DEFAULT_SWAP_BUFFERS, **mastery_swap_buffers}
                    if mastery_swap_buffers is not None
                    else {key: int(mastery_swap_buffer) for key in DEFAULT_SWAP_BUFFERS}
                ),
            },
            ensure_ascii=False,
        )
        with _conn(path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO mastery_route "
                "(profession, supports, is_default) VALUES (?, ?, 0)",
                (_SETTINGS_PROFESSION, payload),
            )
            conn.commit()
    except Exception as e:
        logger.error(f"save_route_settings failed: {e}")


def get_route(profession: str, path: Optional[str] = None) -> Optional[dict]:
    try:
        with _conn(path) as conn:
            row = conn.execute(
                "SELECT * FROM mastery_route WHERE profession=? AND is_default=0",
                (profession,),
            ).fetchone()
            if row:
                return dict(row)
            row = conn.execute(
                "SELECT * FROM mastery_route WHERE profession=? AND is_default=1",
                (profession,),
            ).fetchone()
            return dict(row) if row else None
    except Exception as e:
        logger.error(f"get_route failed: {e}")
        return None


def get_all_routes(path: Optional[str] = None) -> list[dict]:
    try:
        with _conn(path) as conn:
            rows = conn.execute(
                "SELECT * FROM mastery_route WHERE profession != ? ORDER BY profession",
                (_SETTINGS_PROFESSION,),
            ).fetchall()
            return [dict(r) for r in rows]
    except Exception as e:
        logger.error(f"get_all_routes failed: {e}")
        return []


def change_plan_target(plan_id, target, path=None):
    """Only an unstarted plan may replace its target and assistant route together."""
    if type(plan_id) is not int or type(target) is not int or target not in (1, 2, 3):
        raise ValueError("目标专精等级无效")
    plan = get_plan_by_id(plan_id, path)
    if plan is None or plan["status"] not in ("idle", "failed"):
        raise ValueError("已开始的专精计划不能修改目标")
    from arknights_mower.utils.mastery_recommendation import (
        get_current_mastery_level,
        get_mastery_requirement_error,
    )
    from arknights_mower.utils.mastery_support import (
        RosterUnavailableError,
        plan_supports,
    )

    current = get_current_mastery_level(plan["char_id"], plan["skill_index"]) or 0
    if target <= current:
        raise ValueError("目标等级必须高于当前专精等级")
    support = None
    if not get_mastery_requirement_error(plan["char_id"]):
        try:
            support = plan_supports(
                plan["char_id"],
                current,
                target,
                inputs=TrainingInputs(
                    buffer=configured_swap_buffer(get_route_settings(path))
                ),
            )
        except RosterUnavailableError:
            pass
    with _conn(path) as conn:
        cursor = conn.execute(
            "UPDATE mastery_plan SET target_level=?, support_plan=?, support_runtime=NULL "
            "WHERE id=? AND status=? AND target_level=? AND support_runtime IS ?",
            (
                target,
                encode_supports(support),
                plan_id,
                plan["status"],
                plan["target_level"],
                plan.get("support_runtime"),
            ),
        )
        if cursor.rowcount != 1:
            raise ValueError("专精状态已变化，请刷新后重试")
        conn.commit()


def save_confirmed_route(profession, supports_json, expected, path=None):
    """Replace a confirmed route only while its observed value still matches."""
    with _conn(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM mastery_route WHERE profession=? ORDER BY is_default LIMIT 1",
            (profession,),
        ).fetchone()
        current = dict(row) if row else None
        if current != expected:
            raise ValueError("专精路线已改变，请重新查看并确认")
        conn.execute(
            "INSERT OR REPLACE INTO mastery_route (profession,supports,is_default,optimal,half_off) VALUES (?,?,0,0,1)",
            (profession, supports_json),
        )
        saved = conn.execute(
            "SELECT supports FROM mastery_route WHERE profession=? AND is_default=0",
            (profession,),
        ).fetchone()
        if saved is None or saved[0] != supports_json:
            raise ValueError("路线保存后核对失败")
        conn.commit()


def retry_confirmed_plans(expected_plans, path=None):
    """Reset failed plans only while their confirmed contents still match."""
    with _conn(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        current = [
            lazy_fill_plan_names(dict(row))
            for row in conn.execute(
                "SELECT * FROM mastery_plan WHERE status='failed' ORDER BY id"
            )
        ]
        if current != sorted(expected_plans, key=lambda plan: plan["id"]):
            raise ValueError("失败计划列表或内容已改变，请重新查看并确认")
        ids = [plan["id"] for plan in current]
        conn.execute(
            "UPDATE mastery_plan SET status='idle', failed_reason=CASE WHEN failed_reason='材料不足' "
            "AND expires_at IS NOT NULL AND expires_at != '' THEN failed_reason ELSE NULL END WHERE status='failed'"
        )
        if any(
            conn.execute(
                "SELECT status FROM mastery_plan WHERE id=?", (identifier,)
            ).fetchone()[0]
            != "idle"
            for identifier in ids
        ):
            raise ValueError("计划重置后核对失败")
        conn.commit()
        return len(ids)
