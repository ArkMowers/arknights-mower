import json
import sys
import types
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from flask import Flask

from arknights_mower.tests.mastery_plan_helpers import stub_support_planner
from arknights_mower.views.mastery import mastery_bp


class TestMasteryRouteView(unittest.TestCase):
    def setUp(self):
        app = Flask(__name__)
        app.register_blueprint(mastery_bp)
        self.client = app.test_client()

    @patch("arknights_mower.views.mastery.save_route")
    def test_route_post_forwards_all_persisted_settings(self, save_route_mock):
        response = self.client.post(
            "/mastery-route",
            json={
                "profession": "近卫",
                "supports": [],
                "optimal": True,
                "half_off": False,
            },
        )

        self.assertEqual(response.status_code, 200)
        save_route_mock.assert_called_once_with(
            "近卫",
            "[]",
            is_default=0,
            optimal=True,
            half_off=False,
        )

    @patch("arknights_mower.views.mastery.save_route")
    def test_route_post_rejects_invalid_json(self, save_route_mock):
        # supports 不是合法 JSON → 400 拒绝保存（坏数据不得进库，读取端无守卫）
        for bad in ("not json", "{", "", '"broken'):
            r = self.client.post(
                "/mastery-route", json={"profession": "近卫", "supports": bad}
            )
            self.assertEqual(r.status_code, 400, f"supports={bad!r} 应 400")
            self.assertIn("合法 JSON", r.get_json()["error"])
        save_route_mock.assert_not_called()

    @patch("arknights_mower.views.mastery.save_route")
    def test_route_post_rejects_wrong_shape(self, save_route_mock):
        # 合法 JSON 但形态不是数组/包装对象/旧字典 → 400
        # （读取端 _route_entry_from_supports 返回 None 静默回退默认路线）；
        # level_N 值非 dict（如字符串）能过 json.loads 却在读取端 dict() 抛 ValueError
        # 被 _get_plan_route 吞掉静默回退 → 同样拒绝
        for bad in (
            "42",
            '"hello"',
            "null",
            '{"foo": 1}',
            "true",
            '{"level_1": "garbage"}',
            '{"level_1": 42}',
        ):
            r = self.client.post(
                "/mastery-route", json={"profession": "近卫", "supports": bad}
            )
            self.assertEqual(r.status_code, 400, f"supports={bad!r} 应 400")
        save_route_mock.assert_not_called()

    @patch("arknights_mower.views.mastery.save_route")
    def test_route_post_accepts_valid_shapes(self, save_route_mock):
        # 三种合法形态（数组/包装对象/旧字典）都放行保存
        valid = (
            '[{"name": "银灰", "skill_level": 1}]',
            '{"supports": [{"name": "银灰", "skill_level": 1}]}',
            '{"level_1": {"operator": "赤冬"}}',
        )
        for good in valid:
            r = self.client.post(
                "/mastery-route", json={"profession": "近卫", "supports": good}
            )
            self.assertEqual(r.status_code, 200, f"supports={good!r} 应 200")
        self.assertEqual(save_route_mock.call_count, len(valid))

    @patch("arknights_mower.views.mastery.get_route_settings")
    @patch("arknights_mower.views.mastery.get_all_routes")
    def test_route_get_includes_settings(self, routes_mock, settings_mock):
        # 修订：GET /mastery-route 带全局设置（中枢加成 + 换人缓冲），前端一个开关读它
        routes_mock.return_value = []
        settings_mock.return_value = {"central_bonus": 5, "mastery_swap_buffer": 15}
        response = self.client.get("/mastery-route")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(
            data["settings"], {"central_bonus": 5, "mastery_swap_buffer": 15}
        )
        self.assertEqual(data["routes"], [])

    @patch("arknights_mower.views.mastery.save_route_settings")
    def test_route_settings_post_forwards_values(self, save_mock):
        response = self.client.post(
            "/mastery-route/settings",
            json={"central_bonus": 5, "mastery_swap_buffer": 15},
        )
        self.assertEqual(response.status_code, 200)
        save_mock.assert_called_once_with(
            central_bonus=5, mastery_swap_buffer=15, mastery_swap_buffers=None
        )

    @patch("arknights_mower.views.mastery.save_route_settings")
    def test_route_settings_post_forwards_independent_buffers(self, save_mock):
        buffers = {"no_central": 0, "central": 5, "central_unhalved_m2": 7}
        response = self.client.post(
            "/mastery-route/settings",
            json={"central_bonus": 5, "mastery_swap_buffers": buffers},
        )
        self.assertEqual(response.status_code, 200)
        save_mock.assert_called_once_with(
            central_bonus=5, mastery_swap_buffer=10, mastery_swap_buffers=buffers
        )

    @patch("arknights_mower.views.mastery.save_route_settings")
    def test_route_settings_rejects_invalid_buffer_map(self, save_mock):
        for buffers in ([], {"central": -1}, {"central": True}, {"unknown": 5}):
            response = self.client.post(
                "/mastery-route/settings", json={"mastery_swap_buffers": buffers}
            )
            self.assertEqual(response.status_code, 400)
        save_mock.assert_not_called()

    @patch("arknights_mower.views.mastery.save_route_settings")
    def test_route_settings_post_keeps_zero_buffer(self, save_mock):
        # review 修复：显式 buffer=0 合法（UI min=0），不得被 or 10 吞成 10
        response = self.client.post(
            "/mastery-route/settings",
            json={"central_bonus": 0, "mastery_swap_buffer": 0},
        )
        self.assertEqual(response.status_code, 200)
        save_mock.assert_called_once_with(
            central_bonus=0, mastery_swap_buffer=0, mastery_swap_buffers=None
        )


class TestMasteryPlanView(unittest.TestCase):
    def setUp(self):
        sync_patch = patch(
            "arknights_mower.solvers.cultivate_depot.cultivate.start", return_value=True
        )
        self.refresh_skland = sync_patch.start()
        self.addCleanup(sync_patch.stop)
        stub_support_planner(self)
        order_patch = patch(
            "arknights_mower.views.mastery.config.conf.growth_crafting_order", []
        )
        order_patch.start()
        self.addCleanup(order_patch.stop)
        auto_order_patch = patch(
            "arknights_mower.views.mastery.auto_interleave_new_plans"
        )
        self.auto_order = auto_order_patch.start()
        self.addCleanup(auto_order_patch.stop)
        app = Flask(__name__)
        app.register_blueprint(mastery_bp)
        self.client = app.test_client()

    @patch("arknights_mower.views.mastery.get_skill_data")
    @patch("arknights_mower.views.mastery.get_all_history")
    @patch("arknights_mower.views.mastery.get_failed_plans")
    @patch("arknights_mower.views.mastery.get_all_plans")
    def test_plan_get_includes_failed_plans(
        self, get_all, get_failed, get_history, get_skill
    ):
        # failed 计划要带给前端（含 failed_reason），不能"凭空消失"
        get_all.return_value = [
            {
                "id": 1,
                "char_id": "char_001",
                "char_name": "测试干员",
                "skill_index": 0,
                "skill_name": "一技能",
                "target_level": 1,
                "status": "idle",
                "priority": 0,
                "expires_at": None,
                "failed_reason": None,
            }
        ]
        get_failed.return_value = [
            {
                "id": 2,
                "char_id": "char_002",
                "char_name": "失败干员",
                "skill_index": 1,
                "skill_name": "二技能",
                "target_level": 2,
                "status": "failed",
                "priority": 0,
                "expires_at": None,
                "failed_reason": "材料不足",
            }
        ]
        get_history.return_value = []
        get_skill.return_value = {"characters": {}}

        response = self.client.get("/mastery-plan")
        self.assertEqual(response.status_code, 200)
        plans = response.get_json()["plans"]
        self.assertEqual([p["status"] for p in plans], ["idle", "failed"])
        failed = next(p for p in plans if p["status"] == "failed")
        self.assertEqual(failed["failed_reason"], "材料不足")
        self.assertEqual(failed["name"], "失败干员")

    def _char_table(self):
        return {
            "characters": {
                "char_001": {
                    "name": "阿米娅",
                    "skills": [
                        {"name": "一技能"},
                        {"name": "二技能"},
                        {"name": "三技能"},
                    ],
                }
            }
        }

    @patch("arknights_mower.views.mastery._add_or_reuse_plan")
    @patch("arknights_mower.views.mastery.get_skill_data")
    def test_explicit_form_ids_resolve_same_name_skills_independently(
        self, get_skill, add
    ):
        forms = {
            "char_002_amiya": "战术咏唱·γ型",
            "char_1001_amiya2": "影霄·奔夜",
            "char_1037_amiya3": "哀恸共情",
        }
        get_skill.return_value = {
            "characters": {
                cid: {"name": "阿米娅", "skills": [{"name": skill}]}
                for cid, skill in forms.items()
            },
            "training": {"operators": dict.fromkeys(forms)},
        }
        add.return_value = ({"status": "existing"}, None, False)
        response = self.client.post(
            "/mastery-plan",
            json={
                "items": [
                    {"char_id": cid, "name": "阿米娅", "skill_index": 0}
                    for cid in forms
                ]
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [(c.args[1], c.args[3]) for c in add.call_args_list],
            list(forms.items()),
        )

    def _use_bundled_skills(self):
        # Both the POST and plan validation read the same complete skill table.
        resource = Path(__file__).resolve().parents[1] / "data/skill_data.json"
        self.enterContext(
            patch(
                "arknights_mower.utils.mastery_recommendation._skill_data_cache",
                json.loads(resource.read_text(encoding="utf-8")),
            )
        )

    @patch(
        "arknights_mower.utils.mastery_recommendation.get_mastery_requirement_error",
        return_value=None,
    )
    @patch("arknights_mower.views.mastery._add_or_reuse_plan")
    def test_bundled_amiya_forms_pass_plan_validation(self, add, requirement):
        self._use_bundled_skills()
        forms = {
            "char_002_amiya": ["战术咏唱·γ型", "精神爆发", "奇美拉"],
            "char_1001_amiya2": ["影霄·奔夜", "影霄·绝影"],
            "char_1037_amiya3": ["哀恸共情", "慈悲愿景"],
        }
        add.return_value = ({"status": "existing"}, None, False)
        response = self.client.post(
            "/mastery-plan",
            json={
                "planning": True,
                "items": [
                    {"char_id": cid, "name": "阿米娅", "skill_index": index}
                    for cid, skills in forms.items()
                    for index in range(len(skills))
                ],
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [result["status"] for result in response.get_json()["results"]],
            ["existing"] * 7,
        )
        self.assertEqual(
            [(call.args[1], call.args[2], call.args[3]) for call in add.call_args_list],
            [
                (cid, index, skill)
                for cid, skills in forms.items()
                for index, skill in enumerate(skills)
            ],
        )

    def _assert_legacy_amiya_plans_use_caster(self, *, flat):
        from arknights_mower.utils import mastery_db

        self._use_bundled_skills()
        roster = {
            cid: {
                "id": cid,
                "evolvePhase": 2,
                "mainSkillLevel": 7,
                "skills": [{"level": 0} for _ in range(count)],
            }
            for cid, count in (
                ("char_002_amiya", 3),
                ("char_1001_amiya2", 2),
                ("char_1037_amiya3", 2),
            )
        }
        self.client.application.token = "current-token"
        connect = mastery_db._conn
        for has_box in (False, True):
            with self.subTest(has_box=has_box), TemporaryDirectory() as directory:
                db_path = str(Path(directory) / "mastery.db")
                with (
                    patch.object(
                        mastery_db, "_conn", lambda path=None: connect(db_path)
                    ),
                    patch(
                        "arknights_mower.utils.mastery_recommendation.get_cultivate_characters",
                        return_value=roster if has_box else None,
                    ),
                    patch("arknights_mower.views.mastery._dispatch_new_plans_async"),
                    patch(
                        "arknights_mower.views.mastery.refresh_workshop_after_plan_change"
                    ),
                ):
                    statuses = []
                    for index in range(3):
                        body = (
                            {"阿米娅": index}
                            if flat
                            else {
                                "planning": True,
                                "items": [{"name": "阿米娅", "skill_index": index}],
                            }
                        )
                        response = self.client.post(
                            "/mastery-plan",
                            json=body,
                            headers={"token": "current-token"},
                        )
                        self.assertEqual(response.status_code, 200)
                        statuses.append(response.get_json()["results"][0]["status"])
                    self.assertEqual(statuses, ["added"] * 3)
                    plans = mastery_db.get_all_plans()
                    self.assertEqual(
                        [
                            (p["char_id"], p["skill_index"], p["skill_name"])
                            for p in plans
                        ],
                        [
                            ("char_002_amiya", 0, "一技能·战术咏唱·γ型"),
                            ("char_002_amiya", 1, "二技能·精神爆发"),
                            ("char_002_amiya", 2, "三技能·奇美拉"),
                        ],
                    )

    def test_legacy_name_only_items_keep_caster_amiya(self):
        self._assert_legacy_amiya_plans_use_caster(flat=False)

    def test_legacy_flat_request_keeps_caster_amiya(self):
        self._assert_legacy_amiya_plans_use_caster(flat=True)

    @patch("arknights_mower.views.mastery._add_or_reuse_plan")
    @patch("arknights_mower.views.mastery.get_skill_data")
    def test_invalid_explicit_form_never_falls_back_to_same_name(self, get_skill, add):
        get_skill.return_value = {
            **self._char_table(),
            "training": {"operators": {"char_001": {}}},
        }
        get_skill.return_value["characters"]["char_other"] = {"name": "能天使"}
        get_skill.return_value["characters"]["char_summon"] = {"name": "阿米娅"}
        for cid in (None, [], 1, "char_missing", "char_other", "char_summon"):
            with self.subTest(char_id=cid):
                response = self.client.post(
                    "/mastery-plan",
                    json={
                        "items": [{"char_id": cid, "name": "阿米娅", "skill_index": 0}]
                    },
                )
                result = response.get_json()["results"][0]
                self.assertEqual(result["status"], "error")
                self.assertIn("干员形态", result["reason"])
        add.assert_not_called()

    @patch("arknights_mower.utils.mastery_db.insert_plan")
    @patch("arknights_mower.views.mastery.get_skill_data")
    def test_bulk_rejects_out_of_range_target(self, get_skill, insert):
        # bulk 路径 target_level 越界（0/4/布尔 true）拒绝，不落库
        get_skill.return_value = self._char_table()
        for bad in (0, 4, True):
            r = self.client.post(
                "/mastery-plan",
                json={
                    "items": [{"name": "阿米娅", "skill_index": 0, "target_level": bad}]
                },
            )
            res = r.get_json()["results"][0]
            self.assertEqual(res["status"], "error")
            self.assertIn("无效", res["reason"])
        insert.assert_not_called()

    @patch("arknights_mower.utils.mastery_db.insert_plan")
    @patch("arknights_mower.views.mastery.get_skill_data")
    def test_bulk_rejects_non_int_target(self, get_skill, insert):
        # target_level 非整数（如字符串 "3"）拒绝
        get_skill.return_value = self._char_table()
        r = self.client.post(
            "/mastery-plan",
            json={"items": [{"name": "阿米娅", "skill_index": 0, "target_level": "3"}]},
        )
        res = r.get_json()["results"][0]
        self.assertEqual(res["status"], "error")
        self.assertIn("无效", res["reason"])
        insert.assert_not_called()

    @patch("arknights_mower.views.mastery._dispatch_new_plans_async")
    @patch("arknights_mower.utils.mastery_db.insert_plan")
    @patch("arknights_mower.views.mastery.get_skill_data")
    @patch("arknights_mower.utils.mastery_recommendation.get_current_mastery_level")
    def test_bulk_defaults_target_to_three(
        self, get_level, get_skill, insert, dispatch
    ):
        # bulk 未传 target_level 默认专三（与推荐一致），不再硬编码专一
        get_skill.return_value = self._char_table()
        get_level.return_value = 1
        insert.return_value = 5
        r = self.client.post(
            "/mastery-plan",
            json={"items": [{"name": "阿米娅", "skill_index": 0}]},
        )
        res = r.get_json()["results"][0]
        self.assertEqual(res["status"], "added")
        self.assertEqual(res["id"], 5)
        self.assertEqual(insert.call_args.kwargs["target_level"], 3)
        self.auto_order.assert_called_once_with([5], order=[])
        dispatch.assert_called_once_with(targets=[("char_001", 0)])

    @patch("arknights_mower.views.mastery._dispatch_new_plans_async")
    @patch("arknights_mower.utils.mastery_db.insert_plan")
    @patch("arknights_mower.views.mastery.get_skill_data")
    @patch("arknights_mower.utils.mastery_recommendation.get_current_mastery_level")
    def test_bulk_keeps_draft_priority_before_dispatch(
        self, get_level, get_skill, insert, dispatch
    ):
        get_skill.return_value = self._char_table()
        get_level.return_value = 0
        insert.return_value = 9
        response = self.client.post(
            "/mastery-plan",
            json={"items": [{"name": "阿米娅", "skill_index": 0, "priority": 4}]},
        )
        self.assertEqual(response.get_json()["results"][0]["status"], "added")
        self.assertEqual(insert.call_args.kwargs["priority"], 4)
        self.auto_order.assert_not_called()
        dispatch.assert_called_once_with(targets=[("char_001", 0)])

    @patch("arknights_mower.views.mastery._dispatch_new_plans_async")
    @patch("arknights_mower.views.mastery._add_or_reuse_plan")
    @patch("arknights_mower.views.mastery.get_skill_data")
    def test_quick_add_auto_orders_before_dispatch(self, get_skill, add, dispatch):
        from arknights_mower.views.mastery import config

        config.conf.growth_crafting_order = ["skill:existing:0", "module:existing:x"]
        data = self._char_table()
        data["characters"]["char_001"]["profession"] = "CASTER"
        get_skill.return_value = data
        add.return_value = (
            {"key": "阿米娅", "status": "added", "id": 7},
            ("char_001", 0),
            True,
        )

        def dispatch_after_order(targets):
            # 保存响应路径里先完成自动排序，再启动后台派发（派发收窄到新增的几条）
            self.auto_order.assert_called_once_with(
                [7],
                order=["skill:existing:0", "module:existing:x"],
            )

        dispatch.side_effect = dispatch_after_order
        response = self.client.post(
            "/mastery-plan", json={"items": [{"name": "阿米娅", "skill_index": 0}]}
        )
        self.assertEqual(response.status_code, 200)
        dispatch.assert_called_once_with(targets=[("char_001", 0)])

    @patch("arknights_mower.utils.mastery_db.insert_plan")
    @patch("arknights_mower.views.mastery.get_skill_data")
    def test_bulk_rejects_non_integer_priority(self, get_skill, insert):
        get_skill.return_value = self._char_table()
        for bad in (True, "1", 1.5):
            response = self.client.post(
                "/mastery-plan",
                json={"items": [{"name": "阿米娅", "skill_index": 0, "priority": bad}]},
            )
            result = response.get_json()["results"][0]
            self.assertEqual(result["reason"], "invalid priority")
        insert.assert_not_called()

    @patch("arknights_mower.views.mastery._dispatch_new_plans_async")
    @patch("arknights_mower.utils.mastery_db.insert_plan")
    @patch("arknights_mower.views.mastery.get_skill_data")
    @patch("arknights_mower.utils.mastery_recommendation.get_current_mastery_level")
    def test_bulk_honors_explicit_target(self, get_level, get_skill, insert, dispatch):
        # bulk 显式 target_level 被采纳（在范围内且低于当前等级）
        get_skill.return_value = self._char_table()
        get_level.return_value = 1
        insert.return_value = 8
        r = self.client.post(
            "/mastery-plan",
            json={"items": [{"name": "阿米娅", "skill_index": 1, "target_level": 2}]},
        )
        res = r.get_json()["results"][0]
        self.assertEqual(res["status"], "added")
        self.assertEqual(insert.call_args.kwargs["target_level"], 2)
        dispatch.assert_called_once_with(targets=[("char_001", 1)])

    @patch("arknights_mower.utils.mastery_db.insert_plan")
    @patch("arknights_mower.views.mastery.get_skill_data")
    @patch("arknights_mower.utils.mastery_recommendation.get_current_mastery_level")
    def test_bulk_rejects_operator_already_at_target(
        self, get_level, get_skill, insert
    ):
        # 干员已到目标档位 → 拒绝并给清晰文案，不落库
        get_skill.return_value = self._char_table()
        get_level.return_value = 2
        r = self.client.post(
            "/mastery-plan",
            json={"items": [{"name": "阿米娅", "skill_index": 0, "target_level": 2}]},
        )
        res = r.get_json()["results"][0]
        self.assertEqual(res["status"], "error")
        self.assertIn("无需再练", res["reason"])
        insert.assert_not_called()

    @patch("arknights_mower.views.mastery._dispatch_new_plans_async")
    @patch("arknights_mower.utils.mastery_db.insert_plan")
    @patch("arknights_mower.views.mastery.get_skill_data")
    @patch("arknights_mower.utils.mastery_recommendation.get_current_mastery_level")
    def test_flat_defaults_target_to_three(
        self, get_level, get_skill, insert, dispatch
    ):
        # 扁平路径不传 target_level，默认专三（不再硬编码专一）
        get_skill.return_value = self._char_table()
        get_level.return_value = 1
        insert.return_value = 7
        r = self.client.post("/mastery-plan", json={"阿米娅": 0})
        res = r.get_json()["results"][0]
        self.assertEqual(res["status"], "added")
        self.assertEqual(res["id"], 7)
        self.assertEqual(insert.call_args.kwargs["target_level"], 3)
        dispatch.assert_called_once_with(targets=[("char_001", 0)])

    @patch("arknights_mower.utils.mastery_db.insert_plan")
    @patch("arknights_mower.views.mastery.get_skill_data")
    @patch("arknights_mower.utils.mastery_recommendation.get_current_mastery_level")
    def test_flat_rejects_operator_already_at_target(
        self, get_level, get_skill, insert
    ):
        # 干员已专三（≥ 默认目标）→ 扁平路径也拒绝
        get_skill.return_value = self._char_table()
        get_level.return_value = 3
        r = self.client.post("/mastery-plan", json={"阿米娅": 0})
        res = r.get_json()["results"][0]
        self.assertEqual(res["status"], "error")
        self.assertIn("已专", res["reason"])
        insert.assert_not_called()

    @patch("arknights_mower.utils.mastery_db.insert_plan")
    @patch("arknights_mower.views.mastery.get_skill_data")
    def test_flat_rejects_bool_skill_index(self, get_skill, insert):
        # bool 是 int 子类（True in (0,1,2) 为真）——JSON true 必须被拒绝为
        # invalid skill_index，不得静默当成二技能建错计划
        get_skill.return_value = self._char_table()
        for bad in (True, False):
            r = self.client.post("/mastery-plan", json={"阿米娅": bad})
            res = r.get_json()["results"][0]
            self.assertEqual(res["status"], "error")
            self.assertEqual(res["reason"], "invalid skill_index")
        insert.assert_not_called()

    # --- 删除清理 ---

    @patch("arknights_mower.views.mastery._purge_plan_tasks")
    @patch("arknights_mower.views.mastery.delete_plan")
    def test_delete_purges_queued_tasks(self, delete_mock, purge_mock):
        # 删除计划后清残留队列任务（该 plan_key 的 SKILL_UPGRADE/SWAP/fill）
        delete_mock.return_value = True
        r = self.client.delete("/mastery-plan", json={"id": 3})
        self.assertEqual(r.status_code, 200)
        delete_mock.assert_called_once_with(3)
        purge_mock.assert_called_once_with(3)

    @patch("arknights_mower.views.mastery.delete_plan")
    def test_delete_requires_id(self, delete_mock):
        # 存量：无 id → 400
        r = self.client.delete("/mastery-plan", json={})
        self.assertEqual(r.status_code, 400)
        delete_mock.assert_not_called()

    @patch("arknights_mower.views.mastery.delete_plan")
    def test_delete_rejects_non_numeric_id(self, delete_mock):
        # 非数字 id 不再 int() ValueError → 500，应 400（对齐 retry）
        for bad in ("abc", True, 1.5):
            r = self.client.delete("/mastery-plan", json={"id": bad})
            self.assertEqual(r.status_code, 400, f"id={bad!r} 应 400")
            self.assertIn("invalid id", r.get_json()["error"])
        delete_mock.assert_not_called()

    @patch("arknights_mower.views.mastery.update_plan_priority")
    def test_order_rejects_non_numeric_id(self, update_mock):
        # PATCH order 非数字 id → 400（不再 int() ValueError → 500）
        r = self.client.patch(
            "/mastery-plan/order", json=[{"id": "abc", "priority": 1}]
        )
        self.assertEqual(r.status_code, 400)
        self.assertIn("invalid id", r.get_json()["error"])
        update_mock.assert_not_called()

    @patch("arknights_mower.views.mastery.update_plan_priority")
    def test_order_rejects_non_numeric_priority(self, update_mock):
        # PATCH order 非数字 priority → 400（与 id 同型）
        r = self.client.patch(
            "/mastery-plan/order", json=[{"id": 3, "priority": "abc"}]
        )
        self.assertEqual(r.status_code, 400)
        self.assertIn("invalid priority", r.get_json()["error"])
        update_mock.assert_not_called()

    def test_purge_plan_tasks_removes_plan_key_tasks(self):
        # _purge_plan_tasks 清掉该计划 plan_key 的队列任务（SKILL_UPGRADE/SWAP，
        # 补位不再有独立 fill-{id} 键），保留其它
        from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes
        from arknights_mower.views.mastery import _purge_plan_tasks

        fake = types.ModuleType("arknights_mower.__main__")
        sched = types.SimpleNamespace()
        t1 = SchedulerTask(time=datetime.now(), task_type=TaskTypes.SKILL_UPGRADE)
        t1.plan_key = "5"
        t2 = SchedulerTask(time=datetime.now(), task_type=TaskTypes.SWAP_SUPPORT)
        t2.plan_key = "5"
        t3 = SchedulerTask(time=datetime.now(), task_type=TaskTypes.SKILL_UPGRADE)
        t3.plan_key = "9"
        sched.tasks = [t1, t2, t3]
        fake.base_scheduler = sched
        with patch.dict(sys.modules, {"arknights_mower.__main__": fake}):
            _purge_plan_tasks(5)
        remaining = [getattr(t, "plan_key", None) for t in sched.tasks]
        self.assertEqual(remaining, ["9"], "plan_key=5 应清掉，plan_key=9 保留")

    def test_purge_plan_tasks_keeps_current_dispatch(self):
        # review 修复：当前派发任务（base_scheduler.task）不删——主循环 dispatch 完
        # 按 `del self.tasks[0]` 删除它，若移走会误删下一个排队任务
        from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes
        from arknights_mower.views.mastery import _purge_plan_tasks

        fake = types.ModuleType("arknights_mower.__main__")
        sched = types.SimpleNamespace()
        t1 = SchedulerTask(time=datetime.now(), task_type=TaskTypes.SKILL_UPGRADE)
        t1.plan_key = "5"
        t2 = SchedulerTask(time=datetime.now(), task_type=TaskTypes.SWAP_SUPPORT)
        t2.plan_key = "5"
        t3 = SchedulerTask(time=datetime.now(), task_type=TaskTypes.SKILL_UPGRADE)
        t3.plan_key = "9"
        sched.tasks = [t1, t2, t3]
        sched.task = t1  # t1（计划5 的任务）正在派发
        fake.base_scheduler = sched
        with patch.dict(sys.modules, {"arknights_mower.__main__": fake}):
            _purge_plan_tasks(5)
        remaining = [getattr(t, "plan_key", None) for t in sched.tasks]
        self.assertEqual(
            remaining,
            ["5", "9"],
            "当前派发任务(plan_key=5)保留（del self.tasks[0] 会删它），另一条 plan_key=5 清掉",
        )

    def test_purge_plan_tasks_guards_no_scheduler(self):
        from arknights_mower.views.mastery import _purge_plan_tasks

        fake = types.ModuleType("arknights_mower.__main__")
        fake.base_scheduler = None
        with (
            patch.dict(sys.modules, {"arknights_mower.__main__": fake}),
            patch("arknights_mower.solvers.record.current_state") as snapshot,
            patch("arknights_mower.solvers.record.save_state_to_db") as save,
        ):
            _purge_plan_tasks(5)
        snapshot.assert_not_called()
        save.assert_not_called()

    def test_purge_deleted_amiya_plan_releases_only_its_waiting_flag(self):
        from arknights_mower.solvers.mastery_reader import RoomState
        from arknights_mower.views.mastery import _purge_plan_tasks

        room = RoomState("empty", protected=True, amiya_form_waiting=True)
        sched = types.SimpleNamespace(
            tasks=[], task=None, amiya_pending_plan_id=5, train_room_state=room
        )
        fake = types.ModuleType("arknights_mower.__main__")
        fake.base_scheduler = sched
        with (
            patch.dict(sys.modules, {"arknights_mower.__main__": fake}),
            patch("arknights_mower.solvers.record.current_state", return_value=None),
        ):
            _purge_plan_tasks(9)
            self.assertEqual(sched.amiya_pending_plan_id, 5)
            self.assertTrue(room.amiya_form_waiting)
            _purge_plan_tasks(5)
        self.assertIsNone(sched.amiya_pending_plan_id)
        self.assertFalse(room.amiya_form_waiting)
        self.assertTrue(room.protected)

    def test_purge_plan_tasks_snapshot_excludes_current_deleted_plan(self):
        # 边界：被删计划的任务当前正被派发（base_scheduler.task）→ live 队列保留
        # （del self.tasks[0] 占位），但持久化快照必须剔除它——否则重启 load_state 复活
        from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes
        from arknights_mower.views.mastery import _purge_plan_tasks

        fake = types.ModuleType("arknights_mower.__main__")
        sched = types.SimpleNamespace()
        t1 = SchedulerTask(time=datetime.now(), task_type=TaskTypes.SKILL_UPGRADE)
        t1.plan_key = "5"
        t2 = SchedulerTask(time=datetime.now(), task_type=TaskTypes.SKILL_UPGRADE)
        t2.plan_key = "9"
        sched.tasks = [t1, t2]
        sched.task = t1  # 计划5 的任务正在派发
        fake.base_scheduler = sched
        saved = {}
        with patch.dict(sys.modules, {"arknights_mower.__main__": fake}):
            with (
                patch(
                    "arknights_mower.solvers.record.current_state",
                    return_value={"tasks": list(sched.tasks)},
                ) as cs,
                patch(
                    "arknights_mower.solvers.record.save_state_to_db",
                    side_effect=lambda st: saved.update(st) or True,
                ),
            ):
                _purge_plan_tasks(5)
        cs.assert_called_once()
        persisted = [getattr(t, "plan_key", None) for t in saved["tasks"]]
        self.assertEqual(persisted, ["9"], "快照应剔除被删计划的当前派发任务")
        live = [getattr(t, "plan_key", None) for t in sched.tasks]
        self.assertEqual(
            live, ["5", "9"], "live 队列仍保留 current（del tasks[0] 占位）"
        )

    # --- 一键专精立即派发 ---

    @patch("arknights_mower.views.mastery._dispatch_new_plans_immediately")
    @patch("arknights_mower.views.mastery._dispatch_new_plans_async")
    @patch("arknights_mower.views.mastery.get_plan_by_skill", return_value=None)
    @patch("arknights_mower.utils.mastery_db.insert_plan")
    @patch("arknights_mower.views.mastery.get_skill_data")
    @patch("arknights_mower.utils.mastery_recommendation.get_current_mastery_level")
    def test_post_added_dispatches_in_background(
        self, get_level, get_skill, insert, get_existing, dispatch, inline
    ):
        # 一键专精建计划成功后由后台线程立即派发（保存与森空岛同步解耦），
        # 响应即时返回 added，请求路径不再内联调用同步派发
        get_skill.return_value = self._char_table()
        get_level.return_value = 1
        insert.return_value = 5
        r = self.client.post(
            "/mastery-plan", json={"items": [{"name": "阿米娅", "skill_index": 0}]}
        )
        self.assertEqual(r.get_json()["results"][0]["status"], "added")
        dispatch.assert_called_once()
        # 派发范围收窄到刚点的那一条（定案 2：按钮字面意思优先）
        self.assertEqual(dispatch.call_args.kwargs["targets"], [("char_001", 0)])
        inline.assert_not_called()

    @patch("arknights_mower.views.mastery._dispatch_new_plans_async")
    @patch("arknights_mower.views.mastery.get_plan_by_id", return_value=None)
    @patch("arknights_mower.views.mastery.get_plan_by_skill", return_value=None)
    @patch("arknights_mower.utils.mastery_db.insert_plan")
    @patch("arknights_mower.views.mastery.get_skill_data")
    @patch("arknights_mower.utils.mastery_recommendation.get_current_mastery_level")
    def test_post_added_passes_path_to_plan_lookup(
        self, get_level, get_skill, insert, get_existing, get_by_id, dispatch
    ):
        # 新建后回读那条计划也要带上 path，否则 path 非 None（临时库）时读不到刚建的行，
        # 会把 automatic 误判成 False、误报「此计划使用职业路线」。
        get_skill.return_value = self._char_table()
        get_level.return_value = 1
        insert.return_value = 5
        self.client.post(
            "/mastery-plan", json={"items": [{"name": "阿米娅", "skill_index": 0}]}
        )
        get_by_id.assert_called_once_with(5, None)

    @patch("arknights_mower.views.mastery._dispatch_new_plans_async")
    @patch("arknights_mower.views.mastery.get_skill_data")
    def test_post_no_add_no_dispatch(self, get_skill, dispatch):
        # 全部 error（无新计划落库）→ 不派发
        get_skill.return_value = self._char_table()
        r = self.client.post(
            "/mastery-plan", json={"items": [{"name": "不存在", "skill_index": 0}]}
        )
        self.assertEqual(r.get_json()["results"][0]["status"], "error")
        dispatch.assert_not_called()

    @patch("arknights_mower.views.mastery._dispatch_new_plans_async")
    @patch("arknights_mower.views.mastery.get_skill_data")
    def test_post_batch_all_errors_no_dispatch(self, get_skill, dispatch):
        # batch 多计划全部 error（无 added）→ 不派发
        get_skill.return_value = self._char_table()
        r = self.client.post(
            "/mastery-plan",
            json={
                "items": [
                    {"name": "不存在1", "skill_index": 0},
                    {"name": "不存在2", "skill_index": 1},
                ]
            },
        )
        statuses = [x["status"] for x in r.get_json()["results"]]
        self.assertEqual(statuses, ["error", "error"])
        dispatch.assert_not_called()

    # --- plan-dedup：重复添加不建新行，「立即开始」改成复用已有计划 ---

    def _existing(self, **overrides):
        plan = {
            "id": 11,
            "char_id": "char_001",
            "char_name": "阿米娅",
            "skill_index": 0,
            "skill_name": "一技能",
            "target_level": 3,
            "status": "idle",
            "priority": 0,
        }
        plan.update(overrides)
        return plan

    @patch("arknights_mower.views.mastery._dispatch_new_plans_async")
    @patch("arknights_mower.views.mastery.get_plan_by_skill")
    @patch("arknights_mower.utils.mastery_db.insert_plan")
    @patch("arknights_mower.views.mastery.get_skill_data")
    def test_post_duplicate_idle_reuses_existing_and_dispatches(
        self, get_skill, insert, get_existing, dispatch
    ):
        # 已有一条待执行的计划：不建新行，走后台派发让它排上（前端出绿字）
        get_skill.return_value = self._char_table()
        get_existing.return_value = self._existing()
        r = self.client.post(
            "/mastery-plan", json={"items": [{"name": "阿米娅", "skill_index": 0}]}
        )
        result = r.get_json()["results"][0]
        self.assertEqual(result["status"], "existing")
        self.assertEqual(result["id"], 11)
        self.assertIn("已在计划中", result["reason"])
        insert.assert_not_called()
        self.assertEqual(dispatch.call_args.kwargs["targets"], [("char_001", 0)])

    @patch("arknights_mower.views.mastery._dispatch_new_plans_async")
    @patch("arknights_mower.views.mastery.get_plan_by_skill")
    @patch("arknights_mower.utils.mastery_db.insert_plan")
    @patch("arknights_mower.views.mastery.get_skill_data")
    def test_post_duplicate_training_not_touched(
        self, get_skill, insert, get_existing, dispatch
    ):
        # 已有一条在训练/等着收的计划：不建、不碰、不派发
        get_skill.return_value = self._char_table()
        get_existing.return_value = self._existing(status="training")
        r = self.client.post(
            "/mastery-plan", json={"items": [{"name": "阿米娅", "skill_index": 0}]}
        )
        result = r.get_json()["results"][0]
        self.assertEqual(result["status"], "existing")
        self.assertIn("已在训练中", result["reason"])
        insert.assert_not_called()
        dispatch.assert_not_called()

    @patch("arknights_mower.views.mastery._dispatch_new_plans_async")
    @patch("arknights_mower.views.mastery.get_plan_by_skill")
    @patch("arknights_mower.views.mastery.update_plan_status")
    @patch("arknights_mower.utils.mastery_db.insert_plan")
    @patch("arknights_mower.views.mastery.get_skill_data")
    def test_post_duplicate_failed_requeued(
        self, get_skill, insert, update_status, get_existing, dispatch
    ):
        # failed 算「已有」：放回待执行（否则进不了待练名单），再交后台派发；
        # 材料不足不再改写响应状态（走日志），计划状态保持 existing
        get_skill.return_value = self._char_table()
        get_existing.return_value = self._existing(
            status="failed", failed_reason="材料不足"
        )
        r = self.client.post(
            "/mastery-plan", json={"items": [{"name": "阿米娅", "skill_index": 0}]}
        )
        result = r.get_json()["results"][0]
        self.assertEqual(result["status"], "existing")
        self.assertIn("已重新排入待执行", result["reason"])
        # 置回待执行时必须连 failed_reason 一起清（与 retry_failed_plans 同口径）
        update_status.assert_called_once_with(11, "idle", failed_reason="", path=None)
        insert.assert_not_called()
        dispatch.assert_called_once_with(targets=[("char_001", 0)])

    @patch("arknights_mower.views.mastery._dispatch_new_plans_async")
    @patch("arknights_mower.views.mastery.get_plan_by_skill")
    @patch("arknights_mower.views.mastery.update_plan_status", return_value=False)
    @patch("arknights_mower.utils.mastery_db.insert_plan")
    @patch("arknights_mower.views.mastery.get_skill_data")
    def test_post_duplicate_failed_requeue_failure_reports_error(
        self, get_skill, insert, update_status, get_existing, dispatch
    ):
        # 状态没置回去就派发不了（派发按 status=='idle' 过滤）——此时回「已重新排入
        # 待执行」就是骗人，必须按 error 报出去
        get_skill.return_value = self._char_table()
        get_existing.return_value = self._existing(
            status="failed", failed_reason="材料不足"
        )
        r = self.client.post(
            "/mastery-plan", json={"items": [{"name": "阿米娅", "skill_index": 0}]}
        )
        result = r.get_json()["results"][0]
        self.assertEqual(result["status"], "error")
        self.assertIn("没能置回待执行", result["reason"])
        insert.assert_not_called()
        dispatch.assert_not_called()

    def test_post_material_shortage_keeps_added_and_defers_to_background(self):
        self._assert_deferred_plan(stock=0, rooms={}, reason="材料不足，暂不开始")

    def test_post_schedule_conflict_keeps_added_and_defers_to_background(self):
        rooms = {"room_1_1": {"plans": [{"agent": "阿米娅"}]}}
        self._assert_deferred_plan(stock=1, rooms=rooms, reason="room_1_1 的固定主班")

    def _post_while_refresh_is_blocked(self):
        import threading

        from arknights_mower.utils import mastery_db
        from arknights_mower.views import mastery as view

        workers = []
        refreshing = threading.Event()
        release = threading.Event()

        def worker(*args, **kwargs):
            thread = threading.Thread(*args, **kwargs)
            workers.append(thread)
            return thread

        def refresh():
            if threading.current_thread() in workers:
                refreshing.set()
                return release.wait(5)
            return False

        # Keep the real worker inside the offline refresh until the POST returns.
        self.refresh_skland.side_effect = refresh
        with (
            patch.object(view, "Thread", worker),
            patch.object(
                view, "_dispatch_new_plans_async", wraps=view._dispatch_new_plans_async
            ) as dispatch,
        ):
            try:
                response = self.client.post(
                    "/mastery-plan",
                    json={"items": [{"name": "阿米娅", "skill_index": 0}]},
                )
                self.assertEqual(response.status_code, 200)
                result = response.get_json()["results"][0]
                self.assertEqual(result["status"], "added")
                dispatch.assert_called_once_with(targets=[("char_001", 0)])
                self.assertEqual(len(workers), 1)
                self.assertIsNotNone(workers[0].ident)
                self.assertTrue(refreshing.wait(2))
                self.assertEqual(
                    mastery_db.get_plan_by_id(result["id"])["status"], "idle"
                )
                self.assertTrue(workers[0].is_alive())
            finally:
                release.set()
                for thread in workers:
                    if thread.ident is not None:
                        thread.join(5)
                self.refresh_skland.side_effect = None
                self.assertFalse(any(thread.is_alive() for thread in workers))
            self.refresh_skland.assert_called_once_with()
            return result["id"]

    def _assert_deferred_plan(self, *, stock, rooms, reason):
        from pytest import MonkeyPatch

        from arknights_mower.solvers import record
        from arknights_mower.utils import mastery_db as db
        from arknights_mower.utils import mastery_recommendation as rec
        from arknights_mower.views import mastery as view

        inventory = {"试验材料": stock}
        operator = {
            "char_id": "char_001",
            "name": "阿米娅",
            "profession": "CASTER",
            "recommendations": [
                {
                    "skill_index": 0,
                    "skill_name": "一技能",
                    "current_level": 1,
                    "chain_needed_materials": [{"name": "试验材料", "count": 1}],
                }
            ],
        }
        other = dict(operator, char_id="char_002", name="其他干员")
        scheduler = MagicMock()
        main = types.SimpleNamespace(base_scheduler=scheduler)
        conf = view.config.conf.model_copy(
            update={"enable_mastery": True, "enable_crafting": True}
        )
        with (
            TemporaryDirectory() as directory,
            patch.object(
                db, "get_path", lambda key: Path(directory) / key.removeprefix("@app/")
            ),
            patch.object(db, "_tables_created", set()),
            patch.object(rec, "_skill_data_cache", self._char_table()),
            patch.object(
                rec,
                "get_cultivate_characters",
                return_value={
                    "char_001": {
                        "evolvePhase": 2,
                        "mainSkillLevel": 7,
                        "skills": [{"level": 1}],
                    }
                },
            ),
            patch.object(
                rec, "_find_skill_data", lambda: Path(directory) / "missing.json"
            ),
            patch.object(
                rec,
                "get_mastery_recommendations",
                return_value={"has_data": True, "operators": [operator, other]},
            ),
            patch.object(record, "get_inventory_counts", lambda: inventory),
            patch.object(view.config, "plan", {"plan1": rooms}),
            patch.object(view.config, "conf", conf),
            patch.object(view.config, "wake_scheduler") as wake,
            patch.object(view, "refresh_workshop_after_plan_change"),
            patch.object(view, "logger") as logger,
            MonkeyPatch.context() as modules,
        ):
            modules.setitem(sys.modules, "arknights_mower.__main__", main)
            # The unrelated plan must neither be dispatched nor reported by this POST.
            self.assertGreater(
                db.insert_plan("char_002", 0, 3, "其他技能", "其他干员"), 0
            )
            plan_id = self._post_while_refresh_is_blocked()
            plan = db.get_plan_by_id(plan_id)
            self.assertEqual(
                (plan["char_id"], plan["skill_index"], plan["status"]),
                ("char_001", 0, "idle"),
            )
            scheduler._dispatch_scan_start_tasks.assert_called_once_with([])
            wake.set.assert_not_called()
            logger.exception.assert_not_called()
            logger.warning.assert_not_called()
            logger.info.assert_called_once()
            message = logger.info.call_args.args[0]
            for detail in ("阿米娅", "一技能", reason):
                self.assertIn(detail, message)
            self.assertNotIn("其他干员", message)

            # Supply only the missing stock or release the fixed shift, then retry.
            inventory["试验材料"] = 1
            rooms.clear()
            ready = view._dispatch_new_plans_immediately(targets=[("char_001", 0)])
            self.assertEqual(ready["skipped"], [])
            self.assertEqual(
                [(item["char_id"], item["skill_index"]) for item in ready["scheduled"]],
                [("char_001", 0)],
            )
            self.assertEqual(scheduler._dispatch_scan_start_tasks.call_count, 2)
            started = scheduler._dispatch_scan_start_tasks.call_args.args[0]
            self.assertEqual(
                [(task["char_id"], task["skill_index"]) for task in started],
                [("char_001", 0)],
            )
            wake.set.assert_called_once_with()

    # --- 后台立即派发（保存与森空岛同步解耦） ---

    @patch("arknights_mower.views.mastery.logger")
    @patch("arknights_mower.views.mastery._dispatch_new_plans_immediately")
    def test_background_dispatch_logs_sync_failure_as_warning(self, dispatch, logger):
        # 森空岛同步失败 → WARNING 提示计划已保留（用户要看到），不再改写响应
        from arknights_mower.views.mastery import _dispatch_new_plans_in_background

        dispatch.return_value = {
            "scheduled": [],
            "skipped": [
                {
                    "char_id": "char_001",
                    "skill_index": 0,
                    "reason": "森空岛同步失败，计划已保留，请刷新后重试",
                }
            ],
        }
        _dispatch_new_plans_in_background([("char_001", 0)])
        logger.warning.assert_called_once()
        self.assertIn("已保留", logger.warning.call_args.args[0])
        logger.info.assert_not_called()

    @patch("arknights_mower.views.mastery.logger")
    @patch("arknights_mower.views.mastery._dispatch_new_plans_immediately")
    def test_background_dispatch_logs_scheduled_as_info(self, dispatch, logger):
        # 派发成功 → INFO 给用户结果
        from arknights_mower.views.mastery import _dispatch_new_plans_in_background

        dispatch.return_value = {
            "scheduled": [
                {
                    "char_id": "char_001",
                    "name": "阿米娅",
                    "skill_index": 0,
                    "skill_name": "一技能",
                }
            ],
            "skipped": [],
        }
        _dispatch_new_plans_in_background([("char_001", 0)])
        logger.info.assert_called_once()
        self.assertIn("阿米娅", logger.info.call_args.args[0])
        logger.warning.assert_not_called()

    @patch("arknights_mower.views.mastery.logger")
    @patch("arknights_mower.views.mastery._dispatch_new_plans_immediately")
    def test_background_dispatch_logs_skipped_reasons(self, dispatch, logger):
        # 材料不足/排班冲突 → INFO 逐条给出真实原因
        from arknights_mower.views.mastery import _dispatch_new_plans_in_background

        reason = "阿米娅 出现在非训练室排班（room_1_1），不能进行专精训练"
        dispatch.return_value = {
            "scheduled": [],
            "skipped": [
                {
                    "char_id": "char_001",
                    "name": "阿米娅",
                    "skill_index": 0,
                    "skill_name": "一技能",
                    "reason": reason,
                }
            ],
        }
        _dispatch_new_plans_in_background([("char_001", 0)])
        logger.info.assert_called_once()
        self.assertIn(reason, logger.info.call_args.args[0])
        logger.warning.assert_not_called()

    @patch("arknights_mower.views.mastery.logger")
    @patch(
        "arknights_mower.views.mastery._dispatch_new_plans_immediately",
        side_effect=RuntimeError("boom"),
    )
    def test_background_dispatch_swallows_thread_exceptions(self, dispatch, logger):
        # 后台线程异常必须兜底记录（logger.exception），不得让线程静默死亡
        from arknights_mower.views.mastery import _dispatch_new_plans_in_background

        _dispatch_new_plans_in_background([("char_001", 0)])  # 不应抛异常
        logger.exception.assert_called_once()

    def test_background_dispatch_serializes_concurrent_calls(self):
        import threading

        from arknights_mower.views import mastery as view

        lock = view._dispatch_lock
        contended = threading.Event()
        release_first = threading.Event()
        timed_out = threading.Event()
        entered = threading.Semaphore(0)
        calls = []

        class ObservedLock:
            def __enter__(self):
                # A failed acquisition proves contention independently of OS scheduling.
                if not lock.acquire(blocking=False):
                    contended.set()
                    if not lock.acquire(timeout=2):
                        timed_out.set()
                        raise TimeoutError("dispatch lock was not released")

            def __exit__(self, *args):
                lock.release()

        def slow_dispatch(*, targets):
            calls.append(targets)
            entered.release()
            if len(calls) == 1 and not release_first.wait(5):
                timed_out.set()
            return {"scheduled": [], "skipped": []}

        expected = [[(f"char_{i}", 0)] for i in range(3)]
        with (
            patch.object(view, "_dispatch_new_plans_immediately", slow_dispatch),
            patch.object(view, "_dispatch_lock", ObservedLock()),
        ):
            threads = [
                threading.Thread(
                    target=view._dispatch_new_plans_in_background,
                    args=(target.copy(),),
                    daemon=True,
                )
                for target in expected
            ]
            try:
                threads[0].start()
                self.assertTrue(entered.acquire(timeout=2))
                self.assertEqual(calls, expected[:1])
                threads[1].start()
                self.assertTrue(contended.wait(2), "第二个线程应在派发锁上等待")
                self.assertEqual(calls, expected[:1])
                release_first.set()
                self.assertTrue(entered.acquire(timeout=2))
                self.assertEqual(calls, expected[:2])
                threads[2].start()
                self.assertTrue(entered.acquire(timeout=2))
            finally:
                release_first.set()
                for thread in threads:
                    if thread.ident is not None:
                        thread.join(5)
                self.assertFalse(any(thread.is_alive() for thread in threads))
            self.assertFalse(timed_out.is_set())
            self.assertEqual(calls, expected)

    def test_dispatch_new_plans_targets_filter(self):
        # targets 给了就只派发这几条（定案 2：按钮字面意思优先）
        from arknights_mower.views.mastery import _dispatch_new_plans_immediately

        fake = types.ModuleType("arknights_mower.__main__")
        sched = MagicMock()
        fake.base_scheduler = sched
        scheduled = [
            {"char_id": "char_a", "skill_index": 1},
            {"char_id": "char_b", "skill_index": 0},
        ]
        skipped = [{"char_id": "char_c", "skill_index": 2}]
        with (
            patch.dict(sys.modules, {"arknights_mower.__main__": fake}),
            patch("arknights_mower.views.mastery.config.conf.enable_mastery", True),
            patch(
                "arknights_mower.utils.mastery_recommendation.auto_schedule_mastery_tasks",
                return_value={"scheduled": scheduled, "skipped": skipped},
            ),
            patch(
                "arknights_mower.views.mastery._refresh_cultivate", return_value=True
            ),
            patch("arknights_mower.utils.config.wake_scheduler", MagicMock()),
        ):
            info = _dispatch_new_plans_immediately(targets=[("char_b", 0)])
        sched._dispatch_scan_start_tasks.assert_called_once_with(
            [{"char_id": "char_b", "skill_index": 0}]
        )
        self.assertEqual(info["skipped"], [])

    def test_dispatch_new_plans_reports_skipped(self):
        # 材料不足的条目要回给调用方，前端才能明说「暂不开始」
        from arknights_mower.views.mastery import _dispatch_new_plans_immediately

        fake = types.ModuleType("arknights_mower.__main__")
        fake.base_scheduler = MagicMock()
        skipped = [{"char_id": "char_a", "skill_index": 1}]
        with (
            patch.dict(sys.modules, {"arknights_mower.__main__": fake}),
            patch("arknights_mower.views.mastery.config.conf.enable_mastery", True),
            patch(
                "arknights_mower.utils.mastery_recommendation.auto_schedule_mastery_tasks",
                return_value={"scheduled": [], "skipped": skipped},
            ),
            patch(
                "arknights_mower.views.mastery._refresh_cultivate", return_value=True
            ),
            patch("arknights_mower.utils.config.wake_scheduler", MagicMock()),
        ):
            info = _dispatch_new_plans_immediately()
        self.assertEqual(info, {"scheduled": [], "skipped": skipped})

    def test_dispatch_new_plans_immediately_calls_dispatch(self):
        # 材料核算后把 scheduled 交给 _dispatch_scan_start_tasks（复用扫描派发逻辑）
        from arknights_mower.views.mastery import _dispatch_new_plans_immediately

        fake = types.ModuleType("arknights_mower.__main__")
        sched = MagicMock()
        fake.base_scheduler = sched
        scheduled = [{"char_id": "char_a", "skill_index": 1}]
        with (
            patch.dict(sys.modules, {"arknights_mower.__main__": fake}),
            patch("arknights_mower.views.mastery.config.conf.enable_mastery", True),
            patch(
                "arknights_mower.utils.mastery_recommendation.auto_schedule_mastery_tasks",
                return_value={"scheduled": scheduled, "skipped": []},
            ),
            patch(
                "arknights_mower.views.mastery._refresh_cultivate", return_value=True
            ),
            patch("arknights_mower.utils.config.wake_scheduler", MagicMock()),
        ):
            _dispatch_new_plans_immediately()
        sched._dispatch_scan_start_tasks.assert_called_once_with(scheduled)

    def test_dispatch_new_plans_immediately_noop_when_nothing_scheduled(self):
        # 材料不足（scheduled 空）→ dispatch 拿空列表（_dispatch_scan_start_tasks 空返回
        # no-op，不产生开始任务）——钉死「材料不足不派发」行为
        from arknights_mower.views.mastery import _dispatch_new_plans_immediately

        fake = types.ModuleType("arknights_mower.__main__")
        sched = MagicMock()
        fake.base_scheduler = sched
        with (
            patch.dict(sys.modules, {"arknights_mower.__main__": fake}),
            patch("arknights_mower.views.mastery.config.conf.enable_mastery", True),
            patch(
                "arknights_mower.utils.mastery_recommendation.auto_schedule_mastery_tasks",
                return_value={
                    "scheduled": [],
                    "skipped": [{"char_id": "char_a", "skill_index": 1}],
                },
            ),
            patch(
                "arknights_mower.views.mastery._refresh_cultivate", return_value=True
            ),
            patch("arknights_mower.utils.config.wake_scheduler", MagicMock()),
        ):
            _dispatch_new_plans_immediately()
        sched._dispatch_scan_start_tasks.assert_called_once_with([])

    def test_dispatch_refreshes_latest_cultivate_and_wakes(self):
        # New-plan admission requests current roster data, then wakes dispatch.
        from arknights_mower.views.mastery import _dispatch_new_plans_immediately

        fake = types.ModuleType("arknights_mower.__main__")
        sched = MagicMock()
        fake.base_scheduler = sched
        scheduled = [{"char_id": "char_a", "skill_index": 1}]
        with (
            patch.dict(sys.modules, {"arknights_mower.__main__": fake}),
            patch("arknights_mower.views.mastery.config.conf.enable_mastery", True),
            patch(
                "arknights_mower.utils.mastery_recommendation.auto_schedule_mastery_tasks",
                return_value={"scheduled": scheduled, "skipped": []},
            ),
            patch("arknights_mower.views.mastery._refresh_cultivate") as refresh,
            patch("arknights_mower.utils.config.wake_scheduler", MagicMock()) as wake,
        ):
            _dispatch_new_plans_immediately()
        refresh.assert_called_once()
        sched._dispatch_scan_start_tasks.assert_called_once_with(scheduled)
        wake.set.assert_called_once()

    def test_dispatch_no_wake_when_nothing_scheduled(self):
        # 材料不足（scheduled 空）→ 派发空列表、不唤醒（无任务可执行，唤醒无意义）
        from arknights_mower.views.mastery import _dispatch_new_plans_immediately

        fake = types.ModuleType("arknights_mower.__main__")
        fake.base_scheduler = MagicMock()
        with (
            patch.dict(sys.modules, {"arknights_mower.__main__": fake}),
            patch("arknights_mower.views.mastery.config.conf.enable_mastery", True),
            patch(
                "arknights_mower.utils.mastery_recommendation.auto_schedule_mastery_tasks",
                return_value={"scheduled": [], "skipped": [{"char_id": "a"}]},
            ),
            patch(
                "arknights_mower.views.mastery._refresh_cultivate", return_value=True
            ),
            patch("arknights_mower.utils.config.wake_scheduler", MagicMock()) as wake,
        ):
            _dispatch_new_plans_immediately()
        wake.set.assert_not_called()

    def test_new_plan_refresh_does_not_skip_fresh_cached_data(self):
        from arknights_mower.views.mastery import _refresh_cultivate

        with patch(
            "arknights_mower.solvers.cultivate_depot.cultivate.start", return_value=True
        ) as start:
            self.assertTrue(_refresh_cultivate())
            self.assertTrue(_refresh_cultivate())
        self.assertEqual(start.call_count, 2)

    def test_dispatch_does_not_admit_when_latest_roster_sync_fails(self):
        from arknights_mower.views.mastery import _dispatch_new_plans_immediately

        fake = types.ModuleType("arknights_mower.__main__")
        fake.base_scheduler = MagicMock()
        with (
            patch.dict(sys.modules, {"arknights_mower.__main__": fake}),
            patch("arknights_mower.views.mastery.config.conf.enable_mastery", True),
            patch(
                "arknights_mower.views.mastery._refresh_cultivate", return_value=False
            ),
            patch(
                "arknights_mower.utils.mastery_recommendation.auto_schedule_mastery_tasks"
            ) as admit,
        ):
            result = _dispatch_new_plans_immediately(targets=[("char_new", 0)])
            self.assertEqual(result["scheduled"], [])
            self.assertEqual(result["skipped"][0]["char_id"], "char_new")
            self.assertIn("森空岛同步失败", result["skipped"][0]["reason"])
        admit.assert_not_called()
        fake.base_scheduler._dispatch_scan_start_tasks.assert_not_called()

    def test_dispatch_new_plans_immediately_gated_off(self):
        # enable_mastery=OFF 不派发（与扫描派发一致，铁律10「留」半边）
        from arknights_mower.views.mastery import _dispatch_new_plans_immediately

        fake = types.ModuleType("arknights_mower.__main__")
        fake.base_scheduler = MagicMock()
        with (
            patch.dict(sys.modules, {"arknights_mower.__main__": fake}),
            patch("arknights_mower.views.mastery.config.conf.enable_mastery", False),
            patch(
                "arknights_mower.utils.mastery_recommendation.auto_schedule_mastery_tasks"
            ) as mock_auto,
        ):
            _dispatch_new_plans_immediately()
        mock_auto.assert_not_called()
        fake.base_scheduler._dispatch_scan_start_tasks.assert_not_called()
        self.refresh_skland.assert_called_once_with()

    def test_dispatch_new_plans_immediately_guards_no_scheduler(self):
        # base_scheduler 未运行（None）→ 防御不崩
        from arknights_mower.views.mastery import _dispatch_new_plans_immediately

        fake = types.ModuleType("arknights_mower.__main__")
        fake.base_scheduler = None
        with (
            patch.dict(sys.modules, {"arknights_mower.__main__": fake}),
            patch("arknights_mower.views.mastery.config.conf.enable_mastery", True),
        ):
            _dispatch_new_plans_immediately()  # 不应抛异常
        self.refresh_skland.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()


class TestMasteryPlanToken(unittest.TestCase):
    def test_post_requires_instance_token_before_reading_or_ordering(self):
        app = Flask(__name__)
        app.token = "current-token"
        app.register_blueprint(mastery_bp)
        with (
            patch(
                "arknights_mower.views.mastery.get_skill_data", return_value={}
            ) as read,
            patch("arknights_mower.views.mastery.auto_interleave_new_plans") as order,
            patch("arknights_mower.views.mastery.refresh_workshop_after_plan_change"),
        ):
            client = app.test_client()
            for headers in ({}, {"token": "incorrect"}):
                response = client.post(
                    "/mastery-plan",
                    data="not-json",
                    content_type="application/json",
                    headers=headers,
                )
                self.assertEqual(response.status_code, 403)
            read.assert_not_called()
            order.assert_not_called()
            response = client.post(
                "/mastery-plan", json={"items": []}, headers={"token": "current-token"}
            )
            self.assertEqual(response.status_code, 200)
            read.assert_called_once()
