import tempfile
import unittest
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import yaml

from arknights_mower.utils.config.weekly_plan_loader import WeeklyPlanManager


def _activity_stage(stage_id: str, end: int, *, start: int = 100) -> dict:
    return {
        "id": stage_id,
        "stageType": "ACTIVITY",
        "endTs": {"startTs": start, "endTs": end},
    }


def _inventory_config(stage: str, item_id: str, limit: int) -> dict:
    return {
        "enabled": True,
        "limit_rules": [
            {
                "stage": stage,
                "operator": "and",
                "enabled": True,
                "items": [
                    {
                        "item_id": item_id,
                        "item_name": item_id,
                        "limit": limit,
                    }
                ],
            }
        ],
        "ratio_rules": [],
    }


class WeeklyPlanManagerTests(unittest.TestCase):
    def setUp(self):
        self.manager = object.__new__(WeeklyPlanManager)

    @contextmanager
    def automatic_switch_fixture(self, switch_time=None):
        from arknights_mower.utils import config

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "weekly_plans.yml"
            plans = {
                "活动": [
                    {
                        "weekday": "周一",
                        "stage": ["ACT-1", "1-7", "NEXT-1"],
                        "medicine": 2,
                    },
                    {
                        "weekday": "周二",
                        "stage": ["ACT-1", "Annihilation"],
                        "sanity_threshold": 50,
                    },
                ],
                "常规": [{"weekday": "周一", "stage": ["ACT-1", "CE-6"]}],
            }
            data = {
                "plans": plans,
                "activity_fallbacks": {"活动": "常规"},
                "inventory_configs": {"活动": _inventory_config("ACT-1", "30012", 100)},
            }
            data["inventory_configs"]["活动"]["ratio_rules"] = [
                {
                    "name": "改过名字的活动",
                    "activity_binding": True,
                    "members": [
                        {"stage": "ACT-1", "ratio": 2},
                        {"stage": "ACT-2", "ratio": 1},
                    ],
                }
            ]
            if switch_time:
                data["activity_fallback_switch_times"] = {"活动": switch_time}
            path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
            state = {"active_weekly_plan": "活动"}
            with (
                patch.object(WeeklyPlanManager, "WEEKLY_PLANS_FILE", path),
                patch.object(
                    self.manager, "_read_state", side_effect=lambda: dict(state)
                ),
                patch.object(self.manager, "_write_state", side_effect=state.update),
                patch.object(config, "conf", deepcopy(config.conf)),
            ):
                yield path, state, deepcopy(data), config

    def test_extended_activity_keeps_binding_until_cached_stage_is_removed(self):
        with self.automatic_switch_fixture() as (path, state, original, config):
            for end, now in [(200, 199), (300, 201)]:
                self.assertIsNone(
                    self.manager.maybe_switch_expired_activity_plan(
                        stages=[_activity_stage("ACT-1", end)], now=now
                    )
                )
                saved = yaml.safe_load(path.read_text())
                self.assertEqual(
                    saved["inventory_configs"], original["inventory_configs"]
                )
                self.assertEqual(saved["plans"], original["plans"])

            self.manager.maybe_switch_expired_activity_plan(stages=[], now=300)
            saved = yaml.safe_load(path.read_text())
            self.assertEqual(saved["plans"]["活动"][0]["stage"], ["1-7", "NEXT-1"])
            self.assertEqual(saved["inventory_configs"]["活动"]["ratio_rules"], [])

    def test_no_fallback_or_manual_switch_keeps_activity_binding(self):
        with self.automatic_switch_fixture() as (path, state, data, config):
            data.pop("activity_fallbacks")
            self.manager._write_weekly_plans(data)
            self.assertIsNone(
                self.manager.maybe_switch_expired_activity_plan(
                    stages=[_activity_stage("ACT-1", 200)], now=201
                )
            )
            self.assertTrue(self.manager.set_active_plan("常规"))
            self.assertEqual(yaml.safe_load(path.read_text()), data)

    def test_automatic_switch_cleans_only_expired_source_selections(self):
        with self.automatic_switch_fixture() as (path, state, original, config):
            # NEXT-1 has no time window yet and is preserved.
            stages = [_activity_stage("ACT-1", 200)]
            result = self.manager.maybe_switch_expired_activity_plan(
                stages=stages, now=200
            )
            saved = yaml.safe_load(path.read_text())
            self.assertEqual(state["active_weekly_plan"], "常规")
            self.assertEqual(
                saved["plans"]["活动"],
                [
                    {"weekday": "周一", "stage": ["1-7", "NEXT-1"], "medicine": 2},
                    {
                        "weekday": "周二",
                        "stage": ["Annihilation"],
                        "sanity_threshold": 50,
                    },
                ],
            )
            self.assertEqual(saved["plans"]["常规"], original["plans"]["常规"])
            original["inventory_configs"]["活动"]["ratio_rules"] = []
            self.assertEqual(saved["inventory_configs"], original["inventory_configs"])
            self.assertNotIn("活动", saved.get("activity_fallback_end_times", {}))
            self.assertEqual(config.conf.maa_weekly_plan[0].stage, ["ACT-1", "CE-6"])
            self.assertEqual(result["target"], "常规")
            self.assertIsNone(
                self.manager.maybe_switch_expired_activity_plan(stages=stages, now=201)
            )

    def test_remembered_stage_end_allows_cleanup_after_resource_removes_event(self):
        with self.automatic_switch_fixture() as (path, state, original, config):
            self.assertIsNone(
                self.manager.maybe_switch_expired_activity_plan(
                    stages=[_activity_stage("ACT-1", 200)], now=199
                )
            )
            self.assertEqual(
                yaml.safe_load(path.read_text())["plans"], original["plans"]
            )
            self.manager.maybe_switch_expired_activity_plan(stages=[], now=201)
            saved = yaml.safe_load(path.read_text())
            self.assertEqual(saved["plans"]["活动"][0]["stage"], ["1-7", "NEXT-1"])
            self.assertEqual(saved["plans"]["常规"], original["plans"]["常规"])

    def test_saving_new_activity_drops_only_the_previous_opening_switch_time(self):
        with self.automatic_switch_fixture(switch_time=200) as (path, state, data, _):
            data["activity_fallback_end_times"] = {"活动": 200}
            data["activity_fallback_switch_times"]["常规"] = 180
            self.manager._write_weekly_plans(data)
            new = _activity_stage("NEW-1", 300)
            new["endTs"]["startTs"] = 201
            plan = [{"weekday": "周一", "stage": ["NEW-1", "1-7"]}]
            with (
                patch("arknights_mower.data.stage_data_full", [new]),
                patch.object(
                    self.manager, "_current_server_timestamp", return_value=210
                ),
            ):
                self.assertTrue(self.manager.create_or_update_plan("活动", plan))
            saved = yaml.safe_load(path.read_text())
            self.assertEqual(saved["activity_fallback_switch_times"], {"常规": 180})
            self.assertEqual(saved["activity_fallback_end_times"], {"活动": 300})
            self.assertEqual(saved["activity_fallbacks"], {"活动": "常规"})
            self.assertEqual(saved["plans"]["活动"], plan)
            self.assertEqual(state["active_weekly_plan"], "活动")

    def test_check_before_opening_drops_old_switch_when_new_stages_become_known(self):
        with self.automatic_switch_fixture() as (path, state, data, _):
            previous = _activity_stage("OLD-1", 99)
            previous["endTs"]["startTs"] = 1
            with patch("arknights_mower.data.stage_data_full", [previous]):
                self.assertTrue(
                    self.manager.create_or_update_plan(
                        "活动", [{"weekday": "周一", "stage": ["OLD-1"]}]
                    )
                )
                self.assertTrue(self.manager.set_activity_fallback("活动", "常规", 99))
            stages = [_activity_stage("ACT-1", 200), _activity_stage("NEXT-1", 300)]
            with (
                patch("arknights_mower.data.stage_data_full", []),
                patch.object(
                    self.manager, "_current_server_timestamp", return_value=98
                ),
            ):
                self.assertTrue(
                    self.manager.create_or_update_plan("活动", data["plans"]["活动"])
                )
            saved = yaml.safe_load(path.read_text())
            self.assertEqual(saved["activity_fallback_switch_times"], {"活动": 99})
            self.assertIsNone(
                self.manager.maybe_switch_expired_activity_plan(stages, now=99)
            )
            saved = yaml.safe_load(path.read_text())
            self.assertEqual(saved["activity_fallback_end_times"], {"活动": 300})
            self.assertNotIn("activity_fallback_switch_times", saved)
            self.assertNotIn("activity_switch_bound_ends", saved)
            self.assertEqual(state["active_weekly_plan"], "活动")
            self.assertIsNone(
                self.manager.maybe_switch_expired_activity_plan([], now=299)
            )
            result = self.manager.maybe_switch_expired_activity_plan([], now=300)
            self.assertEqual(result["switch_ts"], 300)
            self.assertEqual(state["active_weekly_plan"], "常规")

    def test_switch_for_replaced_activity_expires_even_when_windows_overlap(self):
        for old_end in (98, 100, 200):
            for saved_at in (98, 101):
                previous = dict(
                    _activity_stage("OLD-1", old_end), zoneId="act1side_zone1"
                )
                previous["endTs"]["startTs"] = 1
                current = dict(_activity_stage("NEW-1", 300), zoneId="act2sre_zone1")
                with (
                    self.subTest(old_end=old_end, saved_at=saved_at),
                    self.automatic_switch_fixture() as (path, state, _, _),
                    patch("arknights_mower.data.stage_data_full", [previous, current]),
                    patch.object(
                        self.manager, "_current_server_timestamp", return_value=97
                    ) as clock,
                ):
                    self.assertTrue(
                        self.manager.create_or_update_plan(
                            "活动", [{"weekday": "周一", "stage": ["OLD-1"]}]
                        )
                    )
                    self.assertTrue(
                        self.manager.set_activity_fallback("活动", "常规", 99)
                    )
                    clock.return_value = saved_at
                    self.assertTrue(
                        self.manager.create_or_update_plan(
                            "活动", [{"weekday": "周一", "stage": ["NEW-1"]}]
                        )
                    )
                    self.assertEqual(
                        self.manager.get_activity_fallback_switch_times(), {}
                    )
                    if saved_at == 98:
                        self.assertIsNone(
                            self.manager.maybe_switch_expired_activity_plan(now=99)
                        )
                    self.assertIsNone(
                        self.manager.maybe_switch_expired_activity_plan(now=101)
                    )
                    self.assertEqual(state["active_weekly_plan"], "活动")
                    saved = yaml.safe_load(path.read_text())
                    self.assertNotIn("activity_fallback_switch_times", saved)
                    self.assertNotIn("activity_switch_bound_events", saved)
                    result = self.manager.maybe_switch_expired_activity_plan(now=300)
                    self.assertEqual(result["switch_ts"], 300)

    def test_switch_survives_retained_activity_or_another_zone_of_it(self):
        stages = [
            dict(_activity_stage("OLD-1", 200), zoneId="act1side_zone1"),
            dict(_activity_stage("OLD-EX-1", 200), zoneId="act1side_zone2"),
            dict(_activity_stage("NEW-1", 300), zoneId="act2sre_zone1"),
        ]
        for selected in (["OLD-1", "NEW-1"], ["OLD-EX-1"]):
            with (
                self.subTest(selected=selected),
                self.automatic_switch_fixture() as (_, state, _, _),
                patch("arknights_mower.data.stage_data_full", stages),
                patch.object(
                    self.manager, "_current_server_timestamp", return_value=98
                ) as clock,
            ):
                self.assertTrue(
                    self.manager.create_or_update_plan(
                        "活动", [{"weekday": "周一", "stage": ["OLD-1"]}]
                    )
                )
                self.assertTrue(self.manager.set_activity_fallback("活动", "常规", 99))
                clock.return_value = 101
                self.assertTrue(
                    self.manager.create_or_update_plan(
                        "活动", [{"weekday": "周一", "stage": selected}]
                    )
                )
                result = self.manager.maybe_switch_expired_activity_plan()
                self.assertEqual(result["switch_ts"], 99)
                self.assertEqual(state["active_weekly_plan"], "常规")

    def test_setting_same_time_again_binds_it_to_the_new_preloaded_activity(self):
        stages = [
            dict(_activity_stage("OLD-1", 200), zoneId="act1side_zone1"),
            dict(_activity_stage("NEW-1", 300), zoneId="act2sre_zone1"),
        ]
        with (
            self.automatic_switch_fixture() as (path, state, _, _),
            patch("arknights_mower.data.stage_data_full", stages),
            patch.object(self.manager, "_current_server_timestamp", return_value=98),
        ):
            for code in ("OLD-1", "NEW-1"):
                self.assertTrue(
                    self.manager.create_or_update_plan(
                        "活动", [{"weekday": "周一", "stage": [code]}]
                    )
                )
                self.assertTrue(self.manager.set_activity_fallback("活动", "常规", 99))
            result = self.manager.maybe_switch_expired_activity_plan(now=101)
            self.assertEqual(result["switch_ts"], 99)
            self.assertEqual(state["active_weekly_plan"], "常规")
            self.assertTrue(self.manager.set_activity_fallback("活动", "常规", None))
            self.assertNotIn(
                "activity_switch_bound_events", yaml.safe_load(path.read_text())
            )

    def test_legacy_switch_without_prior_opening_evidence_is_honored(self):
        with self.automatic_switch_fixture(switch_time=99) as (_, state, data, _):
            data["activity_fallback_end_times"] = {"活动": 300}
            self.manager._write_weekly_plans(data)
            stages = [_activity_stage("ACT-1", 200), _activity_stage("NEXT-1", 300)]
            result = self.manager.maybe_switch_expired_activity_plan(stages, now=101)
            self.assertEqual(result["switch_ts"], 99)
            self.assertEqual(state["active_weekly_plan"], "常规")

    def test_late_restart_honors_explicit_switch_before_this_opening(self):
        stages = [_activity_stage("UR-5", 300)]
        plan = [{"weekday": "周一", "stage": ["UR-5"]}]
        with (
            self.automatic_switch_fixture() as (path, state, _, _),
            patch("arknights_mower.data.stage_data_full", stages),
            patch.object(
                WeeklyPlanManager, "_read_state", side_effect=lambda: dict(state)
            ),
            patch.object(WeeklyPlanManager, "_write_state", side_effect=state.update),
            patch.object(
                WeeklyPlanManager, "_current_server_timestamp", return_value=98
            ) as clock,
        ):
            self.assertTrue(self.manager.create_or_update_plan("活动", plan))
            self.assertTrue(self.manager.set_activity_fallback("活动", "常规", 99))
            self.assertIsNone(self.manager.maybe_switch_expired_activity_plan())
            clock.return_value = 101
            restarted = WeeklyPlanManager()
            result = restarted.maybe_switch_expired_activity_plan()
            self.assertEqual(state["active_weekly_plan"], "常规")
            self.assertEqual(result["switch_ts"], 99)
            self.assertEqual(result["activity_end_ts"], 300)
            self.assertEqual(yaml.safe_load(path.read_text())["plans"]["活动"], plan)

    def test_resaving_same_opening_after_start_keeps_explicit_switch(self):
        plan = [{"weekday": "周一", "stage": ["UR-5"]}]
        with (
            self.automatic_switch_fixture(),
            patch(
                "arknights_mower.data.stage_data_full", [_activity_stage("UR-5", 300)]
            ),
            patch.object(
                self.manager, "_current_server_timestamp", return_value=98
            ) as clock,
        ):
            self.assertTrue(self.manager.create_or_update_plan("活动", plan))
            self.assertTrue(self.manager.set_activity_fallback("活动", "常规", 99))
            clock.return_value = 101
            self.assertTrue(self.manager.create_or_update_plan("活动", plan))
            self.assertEqual(
                self.manager.get_activity_fallback_switch_times(), {"活动": 99}
            )

    def test_legacy_switch_before_a_preloaded_activity_still_runs_on_time(self):
        with self.automatic_switch_fixture(switch_time=99) as (_, state, data, _):
            data["activity_fallback_end_times"] = {"活动": 98}
            self.manager._write_weekly_plans(data)
            stages = [_activity_stage("ACT-1", 200)]
            self.assertIsNone(
                self.manager.maybe_switch_expired_activity_plan(stages, now=98)
            )
            result = self.manager.maybe_switch_expired_activity_plan(stages, now=99)
            self.assertEqual(result["switch_ts"], 99)
            self.assertEqual(state["active_weekly_plan"], "常规")

    def test_cached_end_without_start_keeps_custom_switch(self):
        with self.automatic_switch_fixture(switch_time=99) as (_, state, data, _):
            data["activity_stage_end_times"] = {"活动": {"ACT-1": 200}}
            self.manager._write_weekly_plans(data)
            result = self.manager.maybe_switch_expired_activity_plan(
                [_activity_stage("NEXT-1", 300)], now=110
            )
            self.assertEqual(result["switch_ts"], 99)
            self.assertEqual(state["active_weekly_plan"], "常规")

    def test_switch_during_one_selected_activity_survives_a_later_opening(self):
        with self.automatic_switch_fixture(switch_time=100) as (_, state, _, _):
            later = _activity_stage("NEXT-1", 300)
            later["endTs"]["startTs"] = 150
            result = self.manager.maybe_switch_expired_activity_plan(
                [_activity_stage("ACT-1", 200), later], now=160
            )
            self.assertEqual(result["switch_ts"], 100)
            self.assertEqual(state["active_weekly_plan"], "常规")

    def test_manual_switch_consumes_only_the_departing_plan_schedule(self):
        with self.automatic_switch_fixture(switch_time=250) as (path, state, data, _):
            data["activity_fallbacks"]["常规"] = "活动"
            data["activity_fallback_switch_times"]["常规"] = 350
            data["activity_switch_bound_ends"] = {"活动": 300, "常规": 400}
            data["activity_switch_bound_events"] = {"活动": ["OLD"], "常规": ["NEW"]}
            self.manager._write_weekly_plans(data)

            self.assertTrue(self.manager.set_active_plan("活动"))
            self.assertFalse(self.manager.set_active_plan("不存在"))
            with patch.object(
                self.manager, "sync_active_plan_to_config", return_value=False
            ):
                self.assertFalse(self.manager.set_active_plan("常规"))
            self.assertEqual(state["active_weekly_plan"], "活动")
            self.assertEqual(yaml.safe_load(path.read_text()), data)
            self.assertTrue(self.manager.set_active_plan("常规"))
            saved = yaml.safe_load(path.read_text())
            self.assertEqual(saved["activity_fallback_switch_times"], {"常规": 350})
            self.assertEqual(saved["activity_switch_bound_ends"], {"常规": 400})
            self.assertEqual(saved["activity_switch_bound_events"], {"常规": ["NEW"]})
            self.assertEqual(saved["activity_fallbacks"], data["activity_fallbacks"])
            self.assertEqual(saved["plans"], data["plans"])

    def test_custom_switch_does_not_fire_again_after_reselection(self):
        stages = [_activity_stage("ACT-1", 200), _activity_stage("NEXT-1", 300)]
        for switch in (150, 250, 350):
            with (
                self.subTest(switch=switch),
                self.automatic_switch_fixture(switch_time=switch) as (_, state, _, _),
            ):
                result = self.manager.maybe_switch_expired_activity_plan(stages, switch)
                self.assertEqual(result["target"], "常规")
                self.assertEqual(self.manager.get_activity_fallback_switch_times(), {})
                self.assertTrue(self.manager.set_active_plan("活动"))
                self.assertIsNone(
                    self.manager.maybe_switch_expired_activity_plan(stages, switch + 1)
                )
                self.assertEqual(state["active_weekly_plan"], "活动")
                if switch < 300:
                    result = self.manager.maybe_switch_expired_activity_plan(
                        stages, 300
                    )
                    self.assertEqual(result["switch_ts"], 300)

    def test_early_custom_switch_preserves_still_open_activity(self):
        with self.automatic_switch_fixture(switch_time=150) as (
            path,
            state,
            original,
            config,
        ):
            self.manager.maybe_switch_expired_activity_plan(
                stages=[_activity_stage("ACT-1", 200), _activity_stage("NEXT-1", 300)],
                now=150,
            )
            self.assertEqual(state["active_weekly_plan"], "常规")
            self.assertEqual(
                yaml.safe_load(path.read_text())["plans"], original["plans"]
            )
            self.assertEqual(
                yaml.safe_load(path.read_text())["inventory_configs"],
                original["inventory_configs"],
            )

    def test_custom_switch_cleans_expired_event_and_preserves_newer_event(self):
        with self.automatic_switch_fixture(switch_time=201) as (
            path,
            state,
            original,
            config,
        ):
            inventories = original["inventory_configs"]
            rules = inventories["活动"]["ratio_rules"]
            rules.extend(
                [
                    {"name": "手动", "members": [{"stage": "ACT-1"}]},
                    {
                        "name": "复刻",
                        "activity_binding": True,
                        "members": [{"stage": "NEXT-1"}],
                    },
                    {
                        "name": "未选关卡",
                        "activity_binding": True,
                        "members": [{"stage": "OTHER-1"}],
                    },
                ]
            )
            inventories["常规"] = deepcopy(inventories["活动"])
            inventories["其他"] = None
            self.manager._write_weekly_plans(original)
            self.manager.maybe_switch_expired_activity_plan(
                stages=[
                    _activity_stage("ACT-1", 200),
                    _activity_stage("NEXT-1", 300),
                    _activity_stage("OTHER-1", 200),
                ],
                now=201,
            )
            saved = yaml.safe_load(path.read_text())
            self.assertEqual(saved["plans"]["活动"][0]["stage"], ["1-7", "NEXT-1"])
            self.assertEqual(saved["plans"]["常规"], original["plans"]["常规"])
            self.assertEqual(state["active_weekly_plan"], "常规")
            self.assertEqual(len(config.conf.maa_stage_ratio_rules), 4)
            inventories["活动"]["ratio_rules"] = rules[1:]
            self.assertEqual(saved["inventory_configs"], inventories)

    def test_failed_target_switch_keeps_source_selections(self):
        with self.automatic_switch_fixture(switch_time=201) as (
            path,
            state,
            original,
            config,
        ):
            with patch.object(self.manager, "set_active_plan", return_value=False):
                self.assertIsNone(
                    self.manager.maybe_switch_expired_activity_plan(
                        stages=[_activity_stage("ACT-1", 200)], now=201
                    )
                )
            self.assertEqual(
                yaml.safe_load(path.read_text())["plans"], original["plans"]
            )
            self.assertEqual(state["active_weekly_plan"], "活动")
            self.assertEqual(
                self.manager.get_activity_fallback_switch_times(), {"活动": 201}
            )
            self.assertEqual(
                yaml.safe_load(path.read_text())["inventory_configs"],
                original["inventory_configs"],
            )

    def test_removing_last_activity_clears_its_deadline_after_restart(self):
        with self.automatic_switch_fixture() as (path, state, _, _):
            self.assertIsNone(
                self.manager.maybe_switch_expired_activity_plan(
                    stages=[_activity_stage("ACT-1", 200)], now=150
                )
            )
            self.assertEqual(
                self.manager.get_activity_plan_end_times([]), {"活动": 200}
            )

            plan = [{"weekday": "周一", "stage": ["1-7"]}]
            with (
                patch("arknights_mower.data.stage_data_full", []),
                patch.object(
                    self.manager, "_current_server_timestamp", return_value=160
                ),
            ):
                self.assertTrue(self.manager.create_or_update_plan("活动", plan))
            with (
                patch.object(WeeklyPlanManager, "_read_state", return_value=state),
                patch.object(
                    WeeklyPlanManager, "_write_state", side_effect=state.update
                ),
            ):
                reloaded = WeeklyPlanManager()
                self.assertEqual(reloaded.get_active_plan_key(), "活动")
                self.assertIsNone(
                    reloaded.maybe_switch_expired_activity_plan(stages=[], now=201)
                )
            self.assertEqual(state["active_weekly_plan"], "活动")
            self.assertEqual(reloaded.get_activity_plan_end_times([]), {})
            self.assertEqual(reloaded.get_activity_fallbacks(), {"活动": "常规"})
            self.assertEqual(yaml.safe_load(path.read_text())["plans"]["活动"], plan)

    def test_edit_keeps_only_selected_stage_deadlines_when_resources_disappear(self):
        with self.automatic_switch_fixture() as (_, state, _, _):
            stages = [_activity_stage("ACT-1", 200), _activity_stage("NEXT-1", 300)]
            self.assertIsNone(
                self.manager.maybe_switch_expired_activity_plan(stages=stages, now=150)
            )
            with (
                patch("arknights_mower.data.stage_data_full", []),
                patch.object(
                    self.manager, "_current_server_timestamp", return_value=160
                ),
            ):
                self.assertTrue(
                    self.manager.create_or_update_plan(
                        "活动", [{"weekday": "周一", "stage": ["ACT-1", "1-7"]}]
                    )
                )

            self.assertEqual(
                self.manager.get_activity_plan_end_times([]), {"活动": 200}
            )
            self.manager.maybe_switch_expired_activity_plan(stages=[], now=201)
            self.assertEqual(state["active_weekly_plan"], "常规")

    def test_partial_resources_keep_the_latest_selected_deadline_after_edit(self):
        with self.automatic_switch_fixture() as (path, state, data, _):
            data["plans"]["活动"][0]["stage"].append("LAST-1")
            self.manager._write_weekly_plans(data)
            stages = [
                _activity_stage("ACT-1", 200),
                _activity_stage("NEXT-1", 300),
                _activity_stage("LAST-1", 400),
            ]
            self.manager.maybe_switch_expired_activity_plan(stages=stages, now=150)
            partial = stages[:1]
            with (
                patch("arknights_mower.data.stage_data_full", partial),
                patch.object(
                    self.manager, "_current_server_timestamp", return_value=160
                ),
            ):
                self.assertTrue(
                    self.manager.create_or_update_plan(
                        "活动", [{"weekday": "周一", "stage": ["ACT-1", "NEXT-1"]}]
                    )
                )

            with self.subTest("保存"):
                saved = yaml.safe_load(path.read_text("utf-8"))
                self.assertEqual(saved["activity_fallback_end_times"]["活动"], 300)
            with self.subTest("显示"):
                self.assertEqual(
                    self.manager.get_activity_plan_end_times(partial)["活动"], 300
                )
            self.assertIsNone(
                self.manager.maybe_switch_expired_activity_plan(stages=partial, now=201)
            )
            self.assertEqual(state["active_weekly_plan"], "活动")
            result = self.manager.maybe_switch_expired_activity_plan(
                stages=partial, now=300
            )
            self.assertEqual(result["switch_ts"], 300)
            self.assertEqual(state["active_weekly_plan"], "常规")

    def test_rerun_keeps_stage_until_latest_end_in_either_resource_order(self):
        original = _activity_stage("UR-8", 2000, start=1000)
        rerun = _activity_stage("UR-8", 3000, start=2001)
        plan = [{"weekday": "周一", "stage": ["UR-8", "1-7"]}]
        for stages in ([rerun, original], [original, rerun]):
            with (
                self.subTest(first=stages[0]["endTs"]["endTs"]),
                self.automatic_switch_fixture() as (path, state, data, _),
                patch("arknights_mower.data.stage_data_full", stages),
                patch.object(
                    self.manager, "_current_server_timestamp", return_value=2100
                ),
            ):
                data["activity_stage_end_times"] = {"活动": {"UR-8": 4000}}
                self.manager._write_weekly_plans(data)
                self.assertTrue(self.manager.create_or_update_plan("活动", plan))
                saved = yaml.safe_load(path.read_text("utf-8"))
                self.assertEqual(saved["activity_fallback_end_times"]["活动"], 3000)
                self.assertEqual(
                    saved["activity_stage_end_times"]["活动"]["UR-8"], 3000
                )
                self.assertEqual(
                    self.manager.get_activity_plan_end_times()["活动"], 3000
                )
                self.assertIsNone(
                    self.manager.maybe_switch_expired_activity_plan(now=2100)
                )
                self.assertEqual(state["active_weekly_plan"], "活动")
                self.assertEqual(self.manager.get_plan("活动"), plan)

                result = self.manager.maybe_switch_expired_activity_plan(now=3000)
                self.assertEqual(result["switch_ts"], 3000)
                self.assertEqual(state["active_weekly_plan"], "常规")
                self.assertEqual(self.manager.get_plan("活动")[0]["stage"], ["1-7"])

    def test_partial_resources_keep_manual_switch_and_accept_revised_end(self):
        with self.automatic_switch_fixture() as (path, state, _, _):
            stages = [_activity_stage("ACT-1", 200), _activity_stage("NEXT-1", 300)]
            self.manager.maybe_switch_expired_activity_plan(stages=stages, now=150)
            with patch("arknights_mower.data.stage_data_full", stages[:1]):
                self.assertTrue(
                    self.manager.set_activity_fallback("活动", "常规", switch_time=250)
                )
            saved = yaml.safe_load(path.read_text("utf-8"))
            self.assertEqual(saved["activity_fallback_end_times"]["活动"], 300)
            revised = [stages[0], _activity_stage("NEXT-1", 230)]
            self.assertIsNone(
                self.manager.maybe_switch_expired_activity_plan(stages=revised, now=231)
            )
            self.assertEqual(self.manager.get_activity_plan_end_times([])["活动"], 230)
            result = self.manager.maybe_switch_expired_activity_plan(stages=[], now=250)
            self.assertEqual(result["activity_end_ts"], 230)
            self.assertEqual(result["switch_ts"], 250)
            self.assertEqual(state["active_weekly_plan"], "常规")

    def test_removing_activity_keeps_custom_switch_time(self):
        with self.automatic_switch_fixture(switch_time=250) as (_, state, _, _):
            self.assertIsNone(
                self.manager.maybe_switch_expired_activity_plan(
                    stages=[_activity_stage("ACT-1", 200)], now=150
                )
            )
            with (
                patch("arknights_mower.data.stage_data_full", []),
                patch.object(
                    self.manager, "_current_server_timestamp", return_value=160
                ),
            ):
                self.assertTrue(
                    self.manager.create_or_update_plan(
                        "活动", [{"weekday": "周一", "stage": ["1-7"]}]
                    )
                )
            self.assertIsNone(
                self.manager.maybe_switch_expired_activity_plan(stages=[], now=201)
            )
            self.manager.maybe_switch_expired_activity_plan(stages=[], now=250)
            self.assertEqual(state["active_weekly_plan"], "常规")

    def test_plan_edits_drop_cached_stage_ids_that_are_no_longer_selected(self):
        data = {"activity_stage_end_times": {"活动": {"ACT-1": 200, "REMOVED-1": 100}}}
        ends = self.manager._refresh_activity_windows(
            data, "活动", [{"stage": ["ACT-1"]}], []
        )
        self.assertEqual(ends, {"ACT-1": 200})
        self.assertEqual(data["activity_stage_end_times"], {"活动": {"ACT-1": 200}})

    def test_switches_to_bound_plan_after_activity_ends(self):
        plan = [{"weekday": "周一", "stage": ["ACT-1"]}]
        with (
            patch.object(self.manager, "get_active_plan_key", return_value="活动"),
            patch.object(
                self.manager,
                "get_activity_fallbacks",
                return_value={"活动": "常规"},
            ),
            patch.object(self.manager, "get_plan", return_value=plan),
            patch.object(self.manager, "_read_weekly_plans", return_value={}),
            patch.object(self.manager, "_write_weekly_plans"),
            patch.object(
                self.manager, "get_activity_fallback_switch_times", return_value={}
            ),
            patch.object(self.manager, "set_active_plan", return_value=True) as switch,
        ):
            result = self.manager.maybe_switch_expired_activity_plan(
                stages=[_activity_stage("ACT-1", 200)],
                now=200,
            )

        switch.assert_called_once_with("常规")
        self.assertEqual(
            result,
            {
                "source": "活动",
                "target": "常规",
                "activity_end_ts": 200,
                "switch_ts": 200,
            },
        )

    def test_keeps_activity_plan_before_detected_end_time(self):
        plan = [{"weekday": "周一", "stage": ["ACT-1"]}]
        with (
            patch.object(self.manager, "get_active_plan_key", return_value="活动"),
            patch.object(
                self.manager,
                "get_activity_fallbacks",
                return_value={"活动": "常规"},
            ),
            patch.object(self.manager, "get_plan", return_value=plan),
            patch.object(self.manager, "_read_weekly_plans", return_value={}),
            patch.object(self.manager, "_write_weekly_plans"),
            patch.object(
                self.manager, "get_activity_fallback_switch_times", return_value={}
            ),
            patch.object(self.manager, "set_active_plan", return_value=True) as switch,
        ):
            result = self.manager.maybe_switch_expired_activity_plan(
                stages=[_activity_stage("ACT-1", 200)],
                now=199,
            )

        switch.assert_not_called()
        self.assertIsNone(result)

    def test_uses_saved_end_time_after_activity_leaves_resource_overlay(self):
        plan = [{"weekday": "周一", "stage": ["ACT-1"]}]
        with (
            patch.object(self.manager, "get_active_plan_key", return_value="活动"),
            patch.object(
                self.manager,
                "get_activity_fallbacks",
                return_value={"活动": "常规"},
            ),
            patch.object(self.manager, "get_plan", return_value=plan),
            patch.object(
                self.manager,
                "_read_weekly_plans",
                return_value={"activity_fallback_end_times": {"活动": 200}},
            ),
            patch.object(
                self.manager, "get_activity_fallback_switch_times", return_value={}
            ),
            patch.object(self.manager, "set_active_plan", return_value=True) as switch,
        ):
            result = self.manager.maybe_switch_expired_activity_plan(stages=[], now=201)

        switch.assert_called_once_with("常规")
        self.assertEqual(result["activity_end_ts"], 200)

    def test_custom_switch_time_overrides_detected_activity_end(self):
        plan = [{"weekday": "周一", "stage": ["ACT-1"]}]
        with (
            patch.object(self.manager, "get_active_plan_key", return_value="活动"),
            patch.object(
                self.manager,
                "get_activity_fallbacks",
                return_value={"活动": "常规"},
            ),
            patch.object(self.manager, "get_plan", return_value=plan),
            patch.object(self.manager, "_read_weekly_plans", return_value={}),
            patch.object(self.manager, "_write_weekly_plans"),
            patch.object(
                self.manager,
                "get_activity_fallback_switch_times",
                return_value={"活动": 300},
            ),
            patch.object(self.manager, "set_active_plan", return_value=True) as switch,
        ):
            before = self.manager.maybe_switch_expired_activity_plan(
                stages=[_activity_stage("ACT-1", 200)],
                now=250,
            )
            after = self.manager.maybe_switch_expired_activity_plan(
                stages=[_activity_stage("ACT-1", 200)],
                now=301,
            )

        self.assertIsNone(before)
        switch.assert_called_once_with("常规")
        self.assertEqual(after["activity_end_ts"], 200)
        self.assertEqual(after["switch_ts"], 300)

    def test_server_clock_offset_corrects_device_time(self):
        from arknights_mower.utils import skland

        with (
            patch(
                "arknights_mower.utils.config.weekly_plan_loader.time.time",
                return_value=100,
            ),
            patch.object(skland, "server_time_offset", 25),
        ):
            self.assertEqual(self.manager._current_server_timestamp(), 125)

    def test_saved_end_time_switches_persisted_active_plan(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "weekly_plans.yml"
            path.write_text(
                yaml.safe_dump(
                    {
                        "plans": {
                            "活动": [{"weekday": "周一", "stage": ["ACT-1"]}],
                            "常规": [{"weekday": "周一", "stage": ["1-7"]}],
                        },
                        "activity_fallbacks": {"活动": "常规"},
                        "activity_fallback_end_times": {"活动": 200},
                    },
                    allow_unicode=True,
                    sort_keys=False,
                ),
                encoding="utf-8",
            )
            state = {"active_weekly_plan": "活动"}
            with (
                patch.object(WeeklyPlanManager, "WEEKLY_PLANS_FILE", path),
                patch.object(
                    self.manager, "_read_state", side_effect=lambda: dict(state)
                ),
                patch.object(self.manager, "_write_state", side_effect=state.update),
                patch.object(
                    self.manager, "sync_active_plan_to_config", return_value=True
                ) as sync,
            ):
                result = self.manager.maybe_switch_expired_activity_plan(
                    stages=[], now=201
                )

            self.assertEqual(state["active_weekly_plan"], "常规")
            sync.assert_called_once_with("常规")
            self.assertEqual(result["target"], "常规")
            self.assertNotIn(
                "activity_fallback_end_times", yaml.safe_load(path.read_text())
            )

    def test_activity_fallback_binding_is_persisted_and_can_be_cleared(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "weekly_plans.yml"
            path.write_text(
                yaml.safe_dump(
                    {"plans": {"活动": [], "常规": []}},
                    allow_unicode=True,
                    sort_keys=False,
                ),
                encoding="utf-8",
            )
            with patch.object(WeeklyPlanManager, "WEEKLY_PLANS_FILE", path):
                with patch.object(
                    self.manager,
                    "_activity_end_ts_for_plan_data",
                    return_value=200,
                ):
                    self.assertTrue(self.manager.set_activity_fallback("活动", "常规"))
                self.assertEqual(
                    self.manager.get_activity_fallbacks(), {"活动": "常规"}
                )
                self.assertEqual(
                    yaml.safe_load(path.read_text("utf-8"))[
                        "activity_fallback_end_times"
                    ],
                    {"活动": 200},
                )
                self.assertTrue(self.manager.set_activity_fallback("活动", ""))
                self.assertEqual(self.manager.get_activity_fallbacks(), {})

    def test_custom_switch_time_can_reset_to_activity_end(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "weekly_plans.yml"
            path.write_text(
                yaml.safe_dump(
                    {"plans": {"活动": [], "常规": []}},
                    allow_unicode=True,
                    sort_keys=False,
                ),
                encoding="utf-8",
            )
            with (
                patch.object(WeeklyPlanManager, "WEEKLY_PLANS_FILE", path),
                patch.object(
                    self.manager,
                    "_activity_end_ts_for_plan_data",
                    return_value=200,
                ),
            ):
                self.assertTrue(
                    self.manager.set_activity_fallback("活动", "常规", switch_time=250)
                )
                self.assertEqual(
                    self.manager.get_activity_fallback_switch_times(), {"活动": 250}
                )
                self.assertEqual(
                    self.manager.get_activity_plan_end_times(),
                    {"活动": 200, "常规": 200},
                )
                self.assertTrue(
                    self.manager.set_activity_fallback("活动", "常规", switch_time=None)
                )
                self.assertEqual(self.manager.get_activity_fallback_switch_times(), {})
                self.assertNotIn(
                    "activity_switch_bound_ends",
                    yaml.safe_load(path.read_text("utf-8")),
                )
                self.assertEqual(
                    yaml.safe_load(path.read_text("utf-8"))[
                        "activity_fallback_end_times"
                    ],
                    {"活动": 200},
                )

    def test_single_plan_exposes_detected_activity_end_time(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "weekly_plans.yml"
            path.write_text(
                yaml.safe_dump(
                    {"plans": {"活动": []}},
                    allow_unicode=True,
                    sort_keys=False,
                ),
                encoding="utf-8",
            )
            with (
                patch.object(WeeklyPlanManager, "WEEKLY_PLANS_FILE", path),
                patch.object(
                    self.manager,
                    "_activity_end_ts_for_plan_data",
                    return_value=200,
                ),
            ):
                self.assertEqual(
                    self.manager.get_activity_plan_end_times(), {"活动": 200}
                )

    def test_plan_update_preserves_cached_end_when_activity_data_disappears(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "weekly_plans.yml"
            path.write_text(
                yaml.safe_dump(
                    {
                        "plans": {"活动": [], "常规": []},
                        "activity_fallbacks": {"活动": "常规"},
                        "activity_fallback_end_times": {"活动": 200},
                    },
                    allow_unicode=True,
                    sort_keys=False,
                ),
                encoding="utf-8",
            )
            with (
                patch.object(WeeklyPlanManager, "WEEKLY_PLANS_FILE", path),
                patch.object(
                    self.manager,
                    "_activity_end_ts_for_plan_data",
                    return_value=None,
                ),
                patch.object(self.manager, "set_active_plan", return_value=True),
            ):
                self.assertTrue(self.manager.create_or_update_plan("活动", []))

            self.assertEqual(
                yaml.safe_load(path.read_text("utf-8"))["activity_fallback_end_times"],
                {"活动": 200},
            )

    def test_legacy_inventory_rules_migrate_only_to_active_plan(self):
        data = {"plans": {"活动": [], "常规": []}}
        legacy = _inventory_config("ACT-1", "30012", 100)
        with (
            patch.object(
                self.manager, "_read_state", return_value={"active_weekly_plan": "活动"}
            ),
            patch.object(
                self.manager, "_runtime_inventory_config", return_value=legacy
            ),
        ):
            changed = self.manager._ensure_inventory_configs(data)

        self.assertTrue(changed)
        self.assertEqual(data["inventory_configs"]["活动"], legacy)
        self.assertEqual(
            data["inventory_configs"]["常规"],
            {"enabled": False, "limit_rules": [], "ratio_rules": []},
        )

    def test_inventory_rules_are_saved_independently_per_plan(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "weekly_plans.yml"
            path.write_text(
                yaml.safe_dump(
                    {"plans": {"活动": [], "常规": []}},
                    allow_unicode=True,
                    sort_keys=False,
                ),
                encoding="utf-8",
            )
            activity = _inventory_config("ACT-1", "30012", 100)
            regular = _inventory_config("1-7", "30011", 300)
            with patch.object(WeeklyPlanManager, "WEEKLY_PLANS_FILE", path):
                self.assertTrue(self.manager.set_inventory_config("活动", activity))
                self.assertTrue(self.manager.set_inventory_config("常规", regular))
                self.assertEqual(self.manager.get_inventory_config("活动"), activity)
                self.assertEqual(self.manager.get_inventory_config("常规"), regular)

            saved = yaml.safe_load(path.read_text("utf-8"))["inventory_configs"]
            self.assertEqual(saved["活动"], activity)
            self.assertEqual(saved["常规"], regular)

    def test_switching_plan_syncs_its_inventory_rules_to_runtime(self):
        from arknights_mower.utils import config

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "weekly_plans.yml"
            regular = _inventory_config("1-7", "30011", 300)
            path.write_text(
                yaml.safe_dump(
                    {
                        "plans": {"活动": [], "常规": []},
                        "inventory_configs": {
                            "活动": _inventory_config("ACT-1", "30012", 100),
                            "常规": regular,
                        },
                    },
                    allow_unicode=True,
                    sort_keys=False,
                ),
                encoding="utf-8",
            )
            with (
                patch.object(WeeklyPlanManager, "WEEKLY_PLANS_FILE", path),
                patch.object(config, "conf", config.Conf()),
            ):
                self.assertTrue(self.manager.sync_active_plan_to_config("常规"))
                self.assertTrue(config.conf.maa_stage_inventory_enable)
                self.assertEqual(
                    [rule.model_dump() for rule in config.conf.maa_stage_limit_rules],
                    regular["limit_rules"],
                )
                self.assertEqual(config.conf.maa_stage_ratio_rules, [])

    def test_deleting_plan_removes_its_inventory_rules(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "weekly_plans.yml"
            path.write_text(
                yaml.safe_dump(
                    {
                        "plans": {"活动": [], "常规": []},
                        "inventory_configs": {
                            "活动": _inventory_config("ACT-1", "30012", 100),
                            "常规": _inventory_config("1-7", "30011", 300),
                        },
                    },
                    allow_unicode=True,
                    sort_keys=False,
                ),
                encoding="utf-8",
            )
            with (
                patch.object(WeeklyPlanManager, "WEEKLY_PLANS_FILE", path),
                patch.object(self.manager, "get_active_plan_key", return_value="活动"),
            ):
                self.assertTrue(self.manager.delete_plan("常规"))

            saved = yaml.safe_load(path.read_text("utf-8"))
            self.assertNotIn("常规", saved["plans"])
            self.assertNotIn("常规", saved["inventory_configs"])


if __name__ == "__main__":
    unittest.main()
