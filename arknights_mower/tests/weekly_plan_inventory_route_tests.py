import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, call, patch

import server
from arknights_mower.utils import config
from arknights_mower.utils.config import app_state
from arknights_mower.utils.config.weekly_plan_loader import WeeklyPlanManager


def _headers():
    token = getattr(server.app, "token", "")
    return {"token": token} if token else {}


class WeeklyPlanInventoryRouteTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(
            patch(
                "arknights_mower.utils.config_profiles.current_generation",
                return_value="0",
            )
        )
        self.client = server.app.test_client()
        self.manager = MagicMock()
        self.manager.get_active_plan_key.return_value = "活动"
        self.manager.get_plans.return_value = ["活动", "常规"]

    def test_plan_create_requires_token_before_reading_the_request(self):
        with (
            patch.object(server.app, "token", "weekly-plan-token", create=True),
            patch(
                "arknights_mower.utils.config.weekly_plan_loader.get_weekly_plan_manager"
            ) as get_manager,
        ):
            for headers in ({}, {"token": "wrong-token"}):
                with self.subTest(headers=headers):
                    response = self.client.post(
                        "/weekly-plans/active",
                        headers=headers,
                        data="{",
                        content_type="application/json",
                    )
                    self.assertEqual(response.status_code, 403)

        get_manager.assert_not_called()

    def test_create_rejects_invalid_flag_and_missing_or_invalid_plan(self):
        with patch(
            "arknights_mower.utils.config.weekly_plan_loader.get_weekly_plan_manager"
        ) as get_manager:
            for fields in (
                {"create_only": "true", "plan": []},
                {"create_only": 1, "plan": []},
                {"create_only": True},
                {"create_only": True, "plan": None},
                {"create_only": True, "plan": {}},
                {"create_only": True, "plan": [], "active": None},
                {"create_only": True, "plan": [], "active": 12},
            ):
                with self.subTest(fields=fields):
                    response = self.client.post(
                        "/weekly-plans/active",
                        json={"active": "新方案", **fields},
                        headers=_headers(),
                    )
                    self.assertEqual(response.status_code, 400)

        get_manager.assert_not_called()

    def test_create_rejects_existing_name_before_writing_either_plan(self):
        with patch(
            "arknights_mower.utils.config.weekly_plan_loader.get_weekly_plan_manager",
            return_value=self.manager,
        ):
            response = self.client.post(
                "/weekly-plans/active",
                json={
                    "active": " 常规 ",
                    "create_only": True,
                    "plan": [],
                    "source_inventory_config": {"enabled": True},
                    "inventory_config": {"enabled": True},
                },
                headers=_headers(),
            )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            response.get_json(),
            {"error": "weekly_plan_already_exists", "message": "同名方案已存在"},
        )
        self.assertEqual(self.manager.mock_calls, [call.get_plans()])

    def isolated_weekly_manager(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        plan_path = directory / "weekly_plans.yml"
        state_path = directory / "state.json"
        self.enterContext(
            patch.object(WeeklyPlanManager, "WEEKLY_PLANS_FILE", plan_path)
        )
        self.enterContext(patch.object(app_state, "STATE_FILE", state_path))
        self.enterContext(
            patch.object(config, "conf", config.conf.model_copy(deep=True))
        )
        manager = WeeklyPlanManager()
        self.enterContext(
            patch(
                "arknights_mower.utils.config.weekly_plan_loader.get_weekly_plan_manager",
                return_value=manager,
            )
        )
        self.assertTrue(manager.set_active_plan(manager.DEFAULT_PLAN_KEY))
        return manager

    def test_stale_ratio_patch_cannot_restore_an_expired_binding(self):
        manager = self.isolated_weekly_manager()
        rules = [
            {"name": "当期", "activity_end_ts": 200},
            {"name": "复刻", "activity_end_ts": 300},
            {"name": "手动"},
        ]
        with (
            patch.object(
                WeeklyPlanManager, "_current_server_timestamp", return_value=201
            ),
            patch(
                "arknights_mower.utils.workshop_config.save_user_config",
                return_value={},
            ) as save,
        ):
            response = self.client.patch(
                "/conf", json={"maa_stage_ratio_rules": rules}, headers=_headers()
            )
            self.assertEqual(response.status_code, 200)
            stored = manager.get_inventory_config(manager.DEFAULT_PLAN_KEY)[
                "ratio_rules"
            ]
            self.assertEqual([item["name"] for item in stored], ["复刻", "手动"])
            self.assertEqual(save.call_args.args[0]["maa_stage_ratio_rules"], stored)

    def test_create_validates_both_plans_before_saving_or_changing_the_active_key(self):
        manager = self.isolated_weekly_manager()
        plan_path = manager.WEEKLY_PLANS_FILE
        state_path = app_state.STATE_FILE
        before_plans = plan_path.read_bytes()
        before_state = state_path.read_bytes()
        plan = [{"weekday": "周一", "stage": ["1-7"]}]
        source_rules = {"enabled": True, "limit_rules": [], "ratio_rules": []}
        target_rules = {"enabled": False, "limit_rules": [], "ratio_rules": []}
        payload = {
            "active": "新方案",
            "create_only": True,
            "plan": plan,
            "source_inventory_config": source_rules,
            "inventory_config": target_rules,
        }

        for fields in (
            {"plan": [None]},
            {"plan": [{"weekday": "周一", "stage": 1}]},
            {"inventory_config": {"limit_rules": {"invalid": True}}},
            {"source_inventory_config": {"ratio_rules": {"invalid": True}}},
            {"source_inventory_config": None},
        ):
            with self.subTest(fields=fields):
                response = self.client.post(
                    "/weekly-plans/active",
                    json={**payload, **fields},
                    headers=_headers(),
                )
                self.assertEqual(response.status_code, 400)
                self.assertEqual(plan_path.read_bytes(), before_plans)
                self.assertEqual(state_path.read_bytes(), before_state)

        with patch.object(
            manager, "_write_weekly_plans", wraps=manager._write_weekly_plans
        ) as save:
            response = self.client.post(
                "/weekly-plans/active", json=payload, headers=_headers()
            )
            save.assert_called_once()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            manager.get_inventory_config(manager.DEFAULT_PLAN_KEY), source_rules
        )
        self.assertEqual(manager.get_inventory_config("新方案"), target_rules)
        self.assertEqual(manager.get_active_plan_key(), "新方案")
        self.assertEqual(config.conf.maa_weekly_plan[0].stage, ["1-7"])

    def test_legacy_edit_reuses_the_existing_plan(self):
        plan = [{"weekday": "周一", "stage": ["1-7"]}]
        inventory = {"enabled": True, "limit_rules": [], "ratio_rules": []}
        self.manager.set_inventory_config.return_value = True
        self.manager.create_or_update_plan.return_value = True
        self.manager.get_plan.return_value = plan
        self.manager.get_inventory_config.return_value = inventory
        self.manager.get_activity_fallbacks.return_value = {}
        self.manager.get_activity_fallback_switch_times.return_value = {}
        self.manager.get_activity_plan_end_times.return_value = {}

        with patch(
            "arknights_mower.utils.config.weekly_plan_loader.get_weekly_plan_manager",
            return_value=self.manager,
        ):
            for fields in ({"create_only": False}, {}):
                with self.subTest(fields=fields):
                    self.manager.reset_mock()
                    response = self.client.post(
                        "/weekly-plans/active",
                        json={
                            "active": "常规",
                            "plan": plan,
                            "source_inventory_config": inventory,
                            "inventory_config": inventory,
                            **fields,
                        },
                        headers=_headers(),
                    )
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.get_json()["active"], "常规")
                    self.assertEqual(response.get_json()["plan"], plan)
                    self.assertEqual(response.get_json()["inventory_config"], inventory)
                    self.manager.set_inventory_config.assert_called_once_with(
                        "活动", inventory
                    )
                    self.manager.create_or_update_plan.assert_called_once_with(
                        "常规", plan, inventory_config=inventory
                    )

    def test_switch_plan_saves_source_rules_and_returns_target_rules(self):
        source = {"enabled": True, "limit_rules": [], "ratio_rules": []}
        target = {"enabled": False, "limit_rules": [], "ratio_rules": []}
        self.manager.set_inventory_config.return_value = True
        self.manager.set_active_plan.return_value = True
        self.manager.get_plan.return_value = []
        self.manager.get_inventory_config.return_value = target
        self.manager.get_activity_fallbacks.return_value = {}
        self.manager.get_activity_fallback_switch_times.return_value = {}
        self.manager.get_activity_plan_end_times.return_value = {}

        with patch(
            "arknights_mower.utils.config.weekly_plan_loader.get_weekly_plan_manager",
            return_value=self.manager,
        ):
            response = self.client.post(
                "/weekly-plans/active",
                json={"active": "常规", "source_inventory_config": source},
                headers=_headers(),
            )

        self.assertEqual(response.status_code, 200)
        self.manager.set_inventory_config.assert_called_once_with("活动", source)
        self.manager.set_active_plan.assert_called_once_with("常规")
        self.assertEqual(response.get_json()["inventory_config"], target)

    def test_conf_partial_inventory_edit_keeps_other_rules_for_that_plan(self):
        stored = {
            "enabled": False,
            "limit_rules": [{"stage": "ACT-1"}],
            "ratio_rules": [{"name": "活动比例"}],
        }
        self.manager.get_inventory_config.return_value = stored
        self.manager.set_inventory_config.return_value = True

        with (
            patch(
                "arknights_mower.utils.config.weekly_plan_loader.get_weekly_plan_manager",
                return_value=self.manager,
            ),
            patch(
                "arknights_mower.utils.workshop_config.save_user_config",
                return_value={},
            ) as save,
        ):
            response = self.client.post(
                "/conf",
                json={
                    "maa_weekly_plan_active": "活动",
                    "maa_stage_inventory_enable": True,
                },
                headers=_headers(),
            )

        self.assertEqual(response.status_code, 200)
        self.manager.set_inventory_config.assert_called_once_with(
            "活动",
            {
                "enabled": True,
                "limit_rules": [{"stage": "ACT-1"}],
                "ratio_rules": [{"name": "活动比例"}],
            },
        )
        payload = save.call_args.args[0]
        self.assertNotIn("maa_weekly_plan_active", payload)
        self.assertEqual(
            payload["maa_weekly_plan"],
            [item.model_dump() for item in config.conf.maa_weekly_plan],
        )

    def test_delayed_source_autosave_keeps_active_runtime_rules(self):
        source = {"enabled": True, "limit_rules": [], "ratio_rules": []}
        active = {
            "enabled": False,
            "limit_rules": [{"stage": "1-7"}],
            "ratio_rules": [{"name": "常规比例"}],
        }
        self.manager.get_active_plan_key.return_value = "常规"
        self.manager.get_inventory_config.side_effect = lambda key: {
            "活动": source,
            "常规": active,
        }[key]
        self.manager.set_inventory_config.return_value = True

        with (
            patch(
                "arknights_mower.utils.config.weekly_plan_loader.get_weekly_plan_manager",
                return_value=self.manager,
            ),
            patch(
                "arknights_mower.utils.workshop_config.save_user_config",
                return_value={},
            ) as save,
        ):
            response = self.response_for_plan_autosave(source)

        self.assertEqual(response.status_code, 200)
        self.manager.set_inventory_config.assert_called_once_with("活动", source)
        payload = save.call_args.args[0]
        self.assertFalse(payload["maa_stage_inventory_enable"])
        self.assertEqual(payload["maa_stage_limit_rules"], active["limit_rules"])
        self.assertEqual(payload["maa_stage_ratio_rules"], active["ratio_rules"])

    def response_for_plan_autosave(self, source):
        return self.client.post(
            "/conf",
            json={
                "maa_weekly_plan_active": "活动",
                "maa_stage_inventory_enable": source["enabled"],
                "maa_stage_limit_rules": source["limit_rules"],
                "maa_stage_ratio_rules": source["ratio_rules"],
            },
            headers=_headers(),
        )

    def test_deleted_plan_autosave_is_not_applied_to_active_plan(self):
        source = {"enabled": True, "limit_rules": [], "ratio_rules": []}
        active = {"enabled": False, "limit_rules": [], "ratio_rules": []}
        self.manager.get_active_plan_key.return_value = "常规"
        self.manager.get_plans.return_value = ["常规"]
        self.manager.get_inventory_config.return_value = active

        with (
            patch(
                "arknights_mower.utils.config.weekly_plan_loader.get_weekly_plan_manager",
                return_value=self.manager,
            ),
            patch(
                "arknights_mower.utils.workshop_config.save_user_config",
                return_value={},
            ) as save,
        ):
            response = self.response_for_plan_autosave(source)

        self.assertEqual(response.status_code, 200)
        self.manager.set_inventory_config.assert_not_called()
        payload = save.call_args.args[0]
        self.assertFalse(payload["maa_stage_inventory_enable"])
        self.assertEqual(payload["maa_stage_limit_rules"], [])
        self.assertEqual(payload["maa_stage_ratio_rules"], [])


if __name__ == "__main__":
    unittest.main()
