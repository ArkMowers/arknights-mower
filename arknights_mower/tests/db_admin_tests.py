"""数据库管理接口（db_admin）测试。

- `/db-admin/stats`：返回每类可删数据的行数 + 专精计划 active 数。
- `/db-admin/delete`：按白名单类删行（DELETE FROM），**绝不 DROP TABLE**（建表守卫
  进程内只跑一次，被 DROP 的表不会重建，下次读写即 no-such-table）；未知键整体拒绝。
"""

import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch, sentinel

from flask import Flask

from arknights_mower.solvers import record
from arknights_mower.utils import mastery_db
from arknights_mower.views.db_admin import db_admin_bp

# 独立列出接口允许清理的类别和对应表的初始行数。
SEED_COUNTS = {
    "mastery_plan": 2,
    "mastery_route": 2,
    "mastery_notify": 1,
    "log": 1,
    "agent_action": 1,
    "operation_history": 1,
    "trading_history": 1,
    "inventory": 1,
    "saved_state": 1,
}


def _seed_db(path):
    with (
        patch.object(record, "_tables_created", False),
        patch.object(mastery_db, "_tables_created", set()),
        closing(sqlite3.connect(path)) as conn,
        conn,
    ):
        conn.execute("BEGIN")
        record._ensure_tables(conn)
        mastery_db._ensure_tables(conn, str(path))
        conn.executescript(
            """
            BEGIN;
            INSERT INTO mastery_plan (char_id, skill_index, target_level, status)
                VALUES ('char_a', 0, 3, 'idle');
            INSERT INTO mastery_plan (char_id, skill_index, target_level, status)
                VALUES ('char_b', 1, 3, 'training');
            INSERT INTO mastery_route (profession, supports, is_default) VALUES ('近卫', '[]', 1);
            INSERT INTO mastery_route (profession, supports, is_default) VALUES ('术师', '[]', 0);
            INSERT INTO mastery_notify (notify_type, dedup_key) VALUES ('blocked', 'k1');
            INSERT INTO log (time, task, level, message) VALUES (1, 'x', 'INFO', 'm');
            INSERT INTO agent_action (name) VALUES ('能天使');
            INSERT INTO operation_history (stage_id) VALUES ('stage_a');
            INSERT INTO trading_history (time, server_date, type, price)
                VALUES (1, '2026-01-01', 'buy', 100);
            INSERT INTO inventory (item_name, count) VALUES ('碳素', 5);
            INSERT INTO saved_state (time, state) VALUES ('2026-01-01', X'00');
            """
        )


def _rows(path):
    """另开连接检查已提交的行，避免统计接口与删除接口共用错误的表名。"""
    with closing(sqlite3.connect(path)) as conn:
        return {
            table: conn.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall()
            for table in SEED_COUNTS
        }


def _make_app():
    app = Flask(__name__)
    app.register_blueprint(db_admin_bp)
    return app


@contextmanager
def _patch_conn(path, scheduler=None):
    """只重定向已建表的临时库，保留 record._conn 的元组结果、提交边界和关闭逻辑。"""

    def get_path(name):
        return {"@app/tmp": path.parent, "@app/tmp/data.db": path}[name]

    name = "arknights_mower.__main__"
    main = ModuleType(name)
    main.base_scheduler = scheduler
    # 只恢复替换的模块，保留请求期间正常导入的其他模块。
    previous = sys.modules.get(name, sentinel.absent)
    with (
        patch.object(record, "get_path", get_path),
        patch.object(record, "_tables_created", True),
    ):
        sys.modules[name] = main
        try:
            yield
        finally:
            if previous is sentinel.absent:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous


class _DbAdminCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # 仅复用已关闭的种子库内容。每次请求仍读写用例自己的数据库文件。
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "seed.db"
            _seed_db(path)
            cls.seed = path.read_bytes()
            cls.addClassCleanup(delattr, cls, "seed")

    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.db_path = Path(directory) / "data.db"
        self.db_path.write_bytes(self.seed)
        self.client = _make_app().test_client()


class TestDbAdminStats(_DbAdminCase):
    def test_stats_returns_counts(self):
        with _patch_conn(self.db_path):
            resp = self.client.get("/db-admin/stats")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json(), {**SEED_COUNTS, "mastery_plan_active": 1})

    def test_token_required(self):
        app = _make_app()
        app.token = "secret"
        client = app.test_client()
        with patch.object(record, "_conn") as connect:
            resp = client.get("/db-admin/stats")
        self.assertEqual(resp.status_code, 403)
        connect.assert_not_called()

    def test_stats_fresh_install_mastery_tables_missing(self):
        fresh_path = self.db_path.with_name("fresh.db")
        with (
            patch.object(record, "_tables_created", False),
            closing(sqlite3.connect(fresh_path)) as conn,
            conn,
        ):
            conn.execute("BEGIN")
            record._ensure_tables(conn)
            conn.execute(
                "INSERT INTO log (time, task, level, message) VALUES (1, 'x', 'I', 'm')"
            )
        with _patch_conn(fresh_path):
            resp = self.client.get("/db-admin/stats")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertEqual(data["mastery_plan"], 0, "未建表按 0，不 500")
        self.assertEqual(data["mastery_plan_active"], 0)
        self.assertEqual(data["log"], 1, "record 表照常统计")


class TestDbAdminDelete(_DbAdminCase):
    def test_delete_rejects_credentials_before_parsing_or_accessing_state(self):
        app = _make_app()
        app.token = "delete-instance-token"
        client = app.test_client()
        for headers in ({}, {"token": "wrong-instance-token"}):
            with (
                self.subTest(headers=headers),
                patch.object(app.request_class, "get_json") as parse_request,
                patch.object(record, "_conn") as connect,
                patch(
                    "arknights_mower.views.db_admin._purge_plan_tasks"
                ) as purge_tasks,
            ):
                response = client.post(
                    "/db-admin/delete",
                    headers=headers,
                    data="invalid json",
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 403)
                parse_request.assert_not_called()
                connect.assert_not_called()
                purge_tasks.assert_not_called()

    def test_delete_each_category_preserves_other_tables(self):
        original = _rows(self.db_path)
        self.assertEqual(
            {name: len(rows) for name, rows in original.items()}, SEED_COUNTS
        )
        for table, count in SEED_COUNTS.items():
            with self.subTest(category=table):
                path = self.db_path.with_name(f"{table}.db")
                path.write_bytes(self.seed)
                with _patch_conn(path):
                    response = self.client.post(
                        "/db-admin/delete", json={"categories": [table]}
                    )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.get_json()["deleted"], {table: count})
                self.assertEqual(_rows(path), {**original, table: []})

    def test_delete_rows(self):
        before = _rows(self.db_path)
        self.client.application.token = "delete-instance-token"
        headers = {"token": self.client.application.token}
        with _patch_conn(self.db_path):
            resp = self.client.post(
                "/db-admin/delete",
                json={"categories": ["mastery_plan", "log"]},
                headers=headers,
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["deleted"], {"mastery_plan": 2, "log": 1})
        self.assertEqual(_rows(self.db_path), {**before, "mastery_plan": [], "log": []})
        with _patch_conn(self.db_path):
            resp2 = self.client.get("/db-admin/stats", headers=headers)
        self.assertEqual(resp2.status_code, 200)
        self.assertEqual(
            resp2.get_json(),
            {**SEED_COUNTS, "mastery_plan": 0, "log": 0, "mastery_plan_active": 0},
        )

    def test_delete_does_not_drop_table(self):
        with _patch_conn(self.db_path):
            resp = self.client.post(
                "/db-admin/delete", json={"categories": list(SEED_COUNTS)}
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["deleted"], SEED_COUNTS)
        self.assertEqual(_rows(self.db_path), {name: [] for name in SEED_COUNTS})
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            names = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            self.assertEqual(SEED_COUNTS.keys() - names, set())
            conn.execute(
                "INSERT INTO mastery_plan (char_id, skill_index, target_level)"
                " VALUES ('char_x', 2, 3)"
            )

    def test_unknown_category_rejected(self):
        before = _rows(self.db_path)
        with _patch_conn(self.db_path):
            resp = self.client.post(
                "/db-admin/delete",
                json={"categories": ["mastery_plan", "secret_table"]},
            )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(_rows(self.db_path), before)
        with _patch_conn(self.db_path):
            resp2 = self.client.get("/db-admin/stats")
        self.assertEqual(resp2.get_json()["mastery_plan"], 2)

    def test_empty_categories_rejected(self):
        before = _rows(self.db_path)
        with _patch_conn(self.db_path):
            resp = self.client.post("/db-admin/delete", json={"categories": []})
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(_rows(self.db_path), before)

    def test_delete_saved_state_then_reinsert_works(self):
        with _patch_conn(self.db_path):
            resp = self.client.post(
                "/db-admin/delete", json={"categories": ["saved_state"]}
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["deleted"], {"saved_state": 1})
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            self.assertEqual(conn.execute("SELECT * FROM saved_state").fetchall(), [])
            conn.execute(
                "INSERT INTO saved_state (time, state) VALUES ('2026-01-02', X'01')"
            )
        self.assertEqual(_rows(self.db_path)["saved_state"], [("2026-01-02", b"\x01")])

    def test_delete_mastery_plan_purges_queued_tasks(self):
        # 批量删计划后清队列残留任务（plan_key=旧id 的 SKILL_UPGRADE/SWAP
        # 照常派发到已删计划），与 DELETE /mastery-plan 的清理对齐
        from datetime import datetime

        from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes

        t1 = SchedulerTask(time=datetime.now(), task_type=TaskTypes.SKILL_UPGRADE)
        t1.plan_key = "1"
        t2 = SchedulerTask(time=datetime.now(), task_type=TaskTypes.SWAP_SUPPORT)
        t2.plan_key = "2"
        t3 = SchedulerTask(time=datetime.now(), task_type=TaskTypes.SKILL_UPGRADE)
        t3.plan_key = "9"
        tasks = [t1, t2, t3]
        sched = SimpleNamespace(tasks=tasks, op_data=None)
        self.client.application.token = "delete-instance-token"
        with _patch_conn(self.db_path, sched):
            resp = self.client.post(
                "/db-admin/delete",
                json={"categories": ["mastery_plan"]},
                headers={"token": self.client.application.token},
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["deleted"], {"mastery_plan": 2})
        self.assertIs(sched.tasks, tasks)
        remaining = [getattr(t, "plan_key", None) for t in sched.tasks]
        self.assertEqual(
            remaining, ["9"], "plan_key=种子库计划id(1/2) 应清掉，plan_key=9 保留"
        )
        self.assertIs(sched.tasks[0], t3)

    def test_delete_other_tables_keeps_queued_tasks(self):
        # 删非 mastery_plan 类别不触发队列清理（只清计划类）
        from datetime import datetime

        from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes

        t1 = SchedulerTask(time=datetime.now(), task_type=TaskTypes.SKILL_UPGRADE)
        t1.plan_key = "1"
        sched = SimpleNamespace(tasks=[t1], op_data=None)
        with _patch_conn(self.db_path, sched):
            resp = self.client.post("/db-admin/delete", json={"categories": ["log"]})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["deleted"], {"log": 1})
        remaining = [getattr(t, "plan_key", None) for t in sched.tasks]
        self.assertEqual(remaining, ["1"], "删 log 不应清计划队列任务")
        self.assertIs(sched.tasks[0], t1)


if __name__ == "__main__":
    unittest.main()
