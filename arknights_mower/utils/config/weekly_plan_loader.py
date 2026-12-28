import time
from copy import deepcopy
from typing import Optional
from uuid import uuid4

import yaml
from pydantic import ValidationError

from arknights_mower.utils.config import atomic_write, weekly_plans_path
from arknights_mower.utils.config.app_state import read_app_state, write_app_state
from arknights_mower.utils.log import logger

_UNSET = object()


class WeeklyPlanManager:
    """Persist weekly plan presets and keep the active plan synced to runtime config."""

    WEEKLY_PLANS_FILE = weekly_plans_path
    DEFAULT_PLAN_KEY = "默认"
    ACTIVITY_FALLBACKS_KEY = "activity_fallbacks"
    ACTIVITY_FALLBACK_END_TIMES_KEY = "activity_fallback_end_times"
    ACTIVITY_FALLBACK_SWITCH_TIMES_KEY = "activity_fallback_switch_times"
    SWITCH_ACTIVITY_ENDS_KEY = "activity_switch_bound_ends"
    SWITCH_EVENTS_KEY = "activity_switch_bound_events"
    ACTIVITY_STAGE_END_TIMES_KEY = "activity_stage_end_times"
    INVENTORY_CONFIGS_KEY = "inventory_configs"
    BINDING_REVISIONS_KEY = "activity_binding_revisions"
    GROWTH_CHIP_FARMING_KEY = "growth_chip_farming"

    def __init__(self):
        self._ensure_weekly_plans_exists()
        self.sync_active_plan_to_config()

    @staticmethod
    def _empty_inventory_config() -> dict:
        return {"enabled": False, "limit_rules": [], "ratio_rules": []}

    @staticmethod
    def _normalize_inventory_config(raw_config) -> dict:
        from arknights_mower.utils.config.conf import (
            MaaStageLimitRule,
            MaaStageRatioRule,
        )

        raw_config = raw_config if isinstance(raw_config, dict) else {}
        limit_rules = raw_config.get("limit_rules") or []
        ratio_rules = raw_config.get("ratio_rules") or []
        if not isinstance(limit_rules, list) or not isinstance(ratio_rules, list):
            raise ValueError("库存选关规则必须是列表")
        return {
            "enabled": raw_config.get("enabled") is True,
            "limit_rules": [
                MaaStageLimitRule(**rule).model_dump() for rule in limit_rules
            ],
            "ratio_rules": [
                MaaStageRatioRule(**rule).model_dump(exclude_none=True)
                for rule in ratio_rules
            ],
        }

    @classmethod
    def _runtime_inventory_config(cls) -> dict:
        from arknights_mower.utils import config

        return cls._normalize_inventory_config(
            {
                "enabled": config.conf.maa_stage_inventory_enable,
                "limit_rules": [
                    rule.model_dump() for rule in config.conf.maa_stage_limit_rules
                ],
                "ratio_rules": [
                    rule.model_dump() for rule in config.conf.maa_stage_ratio_rules
                ],
            }
        )

    def _ensure_inventory_configs(self, data: dict) -> bool:
        """补齐逐方案库存配置；升级时把原全局配置迁入当前方案。"""
        plans = data.get("plans") or {}
        raw_configs = data.get(self.INVENTORY_CONFIGS_KEY)
        configs = dict(raw_configs) if isinstance(raw_configs, dict) else {}
        changed = not isinstance(raw_configs, dict)

        active_key = str(self._read_state().get("active_weekly_plan", "")).strip()
        if active_key not in plans:
            active_key = self.DEFAULT_PLAN_KEY if self.DEFAULT_PLAN_KEY in plans else ""
        if not active_key and plans:
            active_key = next(iter(plans))

        migrated_runtime = self._runtime_inventory_config()
        normalized = {}
        for key in plans:
            if key in configs:
                try:
                    normalized[key] = self._normalize_inventory_config(configs[key])
                except (TypeError, ValueError):
                    normalized[key] = self._empty_inventory_config()
                    changed = True
            elif key == active_key:
                normalized[key] = deepcopy(migrated_runtime)
                changed = True
            else:
                normalized[key] = self._empty_inventory_config()
                changed = True

        if normalized != configs:
            changed = True
        data[self.INVENTORY_CONFIGS_KEY] = normalized
        return changed

    @staticmethod
    def _is_blank_plan(plan_data) -> bool:
        if not isinstance(plan_data, list):
            return False
        for item in plan_data:
            if not isinstance(item, dict):
                return False
            if item.get("medicine") not in (0, None):
                return False
            if item.get("sanity_threshold") not in (0, None):
                return False
            if item.get("stage") not in ([], [""], None):
                return False
        return True

    def _normalize_legacy_plans(self, data: dict) -> dict:
        plans = dict(data.get("plans") or {})
        changed = False

        if "default" in plans and self.DEFAULT_PLAN_KEY not in plans:
            plans[self.DEFAULT_PLAN_KEY] = plans.pop("default")
            changed = True

        for legacy_key in ("holiday", "light"):
            if legacy_key in plans and self._is_blank_plan(plans[legacy_key]):
                del plans[legacy_key]
                changed = True

        if not plans:
            from arknights_mower.utils import config

            plans[self.DEFAULT_PLAN_KEY] = [
                item.model_dump() for item in config.conf.maa_weekly_plan
            ]
            changed = True

        if changed:
            data["plans"] = plans
            self._write_weekly_plans(data)

            state = self._read_state()
            active_key = state.get("active_weekly_plan", "")
            if active_key == "default" or active_key not in plans:
                state["active_weekly_plan"] = self.DEFAULT_PLAN_KEY
                self._write_state(state)

        data["plans"] = plans
        return data

    def _ensure_weekly_plans_exists(self):
        if not self.WEEKLY_PLANS_FILE.exists():
            logger.info("weekly_plans.yml not found, creating from current config")
            from arknights_mower.utils import config

            default_plan = [item.model_dump() for item in config.conf.maa_weekly_plan]
            self._write_weekly_plans(
                {
                    "plans": {self.DEFAULT_PLAN_KEY: default_plan},
                    self.INVENTORY_CONFIGS_KEY: {
                        self.DEFAULT_PLAN_KEY: self._runtime_inventory_config()
                    },
                }
            )
            return

        data = self._normalize_legacy_plans(self._read_weekly_plans())
        plans = data.get("plans") or {}
        if plans:
            if self._ensure_inventory_configs(data):
                self._write_weekly_plans(data)
            return

        logger.warning("weekly_plans.yml contains no plans, recreating default")
        from arknights_mower.utils import config

        default_plan = [item.model_dump() for item in config.conf.maa_weekly_plan]
        self._write_weekly_plans(
            {
                "plans": {self.DEFAULT_PLAN_KEY: default_plan},
                self.INVENTORY_CONFIGS_KEY: {
                    self.DEFAULT_PLAN_KEY: self._runtime_inventory_config()
                },
            }
        )

    def _read_weekly_plans(self) -> dict:
        if not self.WEEKLY_PLANS_FILE.exists():
            return {"plans": {}}
        with self.WEEKLY_PLANS_FILE.open("r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {"plans": {}}

    def _write_weekly_plans(self, data: dict):
        # 清空预约、解除绑定或删除方案时，预约所属的活动期随预约一同移除。
        times = data.get(self.ACTIVITY_FALLBACK_SWITCH_TIMES_KEY)
        if not isinstance(times, dict):
            times = {}
        for field in (self.SWITCH_ACTIVITY_ENDS_KEY, self.SWITCH_EVENTS_KEY):
            bound = data.get(field)
            if not isinstance(bound, dict):
                continue
            for key in list(bound):
                if key not in times:
                    del bound[key]
            if not bound:
                data.pop(field)

        def dump(f):
            yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)

        atomic_write(self.WEEKLY_PLANS_FILE, dump)

    def _read_state(self) -> dict:
        return read_app_state()

    def _write_state(self, data: dict):
        write_app_state(data)

    def get_overview(self) -> dict:
        """从同一份周计划数据生成概览，每次请求重新读取。"""
        selected = self._read_selected_plan()
        data = self._read_weekly_plans()
        plans = self._plan_keys(data)
        active = self._resolve_active_plan(selected, plans)
        fallbacks = self._activity_fallbacks(data)
        return {
            "active": active,
            "plans": plans,
            "growth_chip_farming": self._growth_chip_farming_settings(data),
            "inventory_config": self._inventory_config(data, active),
            "activity_fallbacks": fallbacks,
            "activity_fallback_switch_times": self._switch_times(data, fallbacks),
            "activity_plan_end_times": self._plan_end_times(
                data, self._current_stages()
            ),
        }

    @staticmethod
    def _plan_keys(data: dict) -> list[str]:
        return list((data.get("plans") or {}).keys())

    def get_plans(self) -> list[str]:
        return self._plan_keys(self._read_weekly_plans())

    def _read_selected_plan(self) -> str:
        return (self._read_state().get("active_weekly_plan") or "").strip()

    def get_active_plan_key(self) -> str:
        return self._resolve_active_plan(self._read_selected_plan(), self.get_plans())

    def _resolve_active_plan(self, active: str, plans: list[str]) -> str:
        if active in plans:
            return active
        if self.DEFAULT_PLAN_KEY in plans:
            return self.DEFAULT_PLAN_KEY
        if plans:
            return plans[0]
        return ""

    def get_active_plan_revision(self) -> str:
        return self._read_state().get("active_weekly_plan_revision", "")

    def get_plan(self, key: str) -> Optional[list[dict]]:
        if not key:
            return None
        return (self._read_weekly_plans().get("plans") or {}).get(key)

    def get_inventory_config(self, key: str) -> dict:
        if not key:
            return self._empty_inventory_config()
        return self._inventory_config(self._read_weekly_plans(), key)

    def _inventory_config(self, data: dict, key: str) -> dict:
        if not key or key not in (data.get("plans") or {}):
            return self._empty_inventory_config()
        raw_configs = data.get(self.INVENTORY_CONFIGS_KEY) or {}
        try:
            inventory = self._normalize_inventory_config(raw_configs.get(key))
        except (AttributeError, TypeError, ValueError):
            inventory = self._empty_inventory_config()

        revisions = data.get(self.BINDING_REVISIONS_KEY)
        if isinstance(revisions, dict) and isinstance(revisions.get(key), str):
            inventory["binding_revision"] = revisions[key]
        return inventory

    def set_inventory_config(self, key: str, inventory_config) -> bool:
        key = (key or "").strip()
        data = self._read_weekly_plans()
        if key not in (data.get("plans") or {}):
            return False
        try:
            normalized = self._normalize_inventory_config(inventory_config)
        except (TypeError, ValueError):
            return False
        raw_configs = data.get(self.INVENTORY_CONFIGS_KEY)
        configs = dict(raw_configs) if isinstance(raw_configs, dict) else {}
        configs[key] = normalized
        data[self.INVENTORY_CONFIGS_KEY] = configs
        self._write_weekly_plans(data)
        return True

    @staticmethod
    def _growth_chip_farming_settings(data: dict) -> dict[str, bool]:
        settings = data.get(WeeklyPlanManager.GROWTH_CHIP_FARMING_KEY)
        if not isinstance(settings, dict):
            return {}
        plans = data.get("plans") or {}
        return {
            key: filter_by_availability
            for key, filter_by_availability in settings.items()
            if key in plans and type(filter_by_availability) is bool
        }

    def get_growth_chip_farming(self) -> dict[str, bool]:
        return self._growth_chip_farming_settings(self._read_weekly_plans())

    def set_growth_chip_farming(
        self, key: str, filter_by_availability: bool | None
    ) -> bool:
        data = self._read_weekly_plans()
        if key not in (data.get("plans") or {}):
            return False
        settings = self._growth_chip_farming_settings(data)
        original = settings.copy()
        if filter_by_availability is None:
            settings.pop(key, None)
        else:
            settings[key] = filter_by_availability
        if settings != original:
            if settings:
                data[self.GROWTH_CHIP_FARMING_KEY] = settings
            else:
                data.pop(self.GROWTH_CHIP_FARMING_KEY, None)
            self._write_weekly_plans(data)
        return True

    def get_activity_fallbacks(self) -> dict[str, str]:
        return self._activity_fallbacks(self._read_weekly_plans())

    def _activity_fallbacks(self, data: dict) -> dict[str, str]:
        plans = data.get("plans") or {}
        raw_fallbacks = data.get(self.ACTIVITY_FALLBACKS_KEY) or {}
        if not isinstance(raw_fallbacks, dict):
            return {}
        return {
            str(source): str(target)
            for source, target in raw_fallbacks.items()
            if source in plans and target in plans and source != target
        }

    @staticmethod
    def _timestamp(value) -> int | None:
        if value in (None, ""):
            return None
        try:
            result = int(value)
        except (TypeError, ValueError):
            raise ValueError("切换时间必须是有效时间戳") from None
        if result <= 0:
            raise ValueError("切换时间必须大于 0")
        return result

    def get_activity_fallback_switch_times(self) -> dict[str, int]:
        data = self._read_weekly_plans()
        return self._switch_times(data, self._activity_fallbacks(data))

    def _switch_times(self, data: dict, fallbacks: dict[str, str]) -> dict[str, int]:
        raw_switch_times = data.get(self.ACTIVITY_FALLBACK_SWITCH_TIMES_KEY) or {}
        if not isinstance(raw_switch_times, dict):
            return {}
        result = {}
        for source, value in raw_switch_times.items():
            if source not in fallbacks:
                continue
            try:
                timestamp = self._timestamp(value)
            except ValueError:
                continue
            if timestamp is not None:
                result[str(source)] = timestamp
        return result

    def get_activity_plan_end_times(self, stages=None) -> dict[str, int]:
        """返回各方案可识别或已缓存的活动结束时间。"""
        if stages is None:
            stages = self._current_stages()
        return self._plan_end_times(self._read_weekly_plans(), stages)

    @staticmethod
    def _current_stages() -> list:
        from arknights_mower.data import stage_data_full

        return list(stage_data_full)

    def _plan_end_times(self, data: dict, stages) -> dict[str, int]:
        plans = data.get("plans") or {}
        raw_end_times = data.get(self.ACTIVITY_FALLBACK_END_TIMES_KEY) or {}
        cached_end_times = raw_end_times if isinstance(raw_end_times, dict) else {}
        result = {}
        for key, plan_data in plans.items():
            _, stage_ends, _ = self._selected_activity_windows(
                data, key, plan_data, stages
            )
            detected = self._activity_end_ts_for_plan_data(
                plan_data, stages, stage_ends=stage_ends
            )
            if detected is not None:
                result[str(key)] = detected
                continue
            try:
                cached = self._timestamp(cached_end_times.get(key))
            except ValueError:
                cached = None
            if cached is not None and not self._only_regular_stages(plan_data, stages):
                result[str(key)] = cached
        return result

    def set_activity_fallback(
        self, source: str, target: str = "", switch_time=_UNSET
    ) -> bool:
        source = (source or "").strip()
        target = (target or "").strip()
        data = self._read_weekly_plans()
        plans = data.get("plans") or {}
        if source not in plans or (
            target and (target not in plans or target == source)
        ):
            return False

        raw_fallbacks = data.get(self.ACTIVITY_FALLBACKS_KEY)
        fallbacks = dict(raw_fallbacks) if isinstance(raw_fallbacks, dict) else {}
        raw_end_times = data.get(self.ACTIVITY_FALLBACK_END_TIMES_KEY)
        end_times = raw_end_times if isinstance(raw_end_times, dict) else {}
        raw_switch_times = data.get(self.ACTIVITY_FALLBACK_SWITCH_TIMES_KEY)
        switch_times = (
            dict(raw_switch_times) if isinstance(raw_switch_times, dict) else {}
        )
        if switch_time is not _UNSET:
            try:
                switch_time = self._timestamp(switch_time)
            except ValueError:
                return False
        if target:
            fallbacks[source] = target
            stage_ends = self._refresh_activity_windows(
                data,
                source,
                plans[source],
                bind_switch=switch_time is not _UNSET and switch_time is not None,
            )
            activity_end_ts = self._activity_end_ts_for_plan_data(
                plans[source], stage_ends=stage_ends
            )
            if activity_end_ts is not None:
                end_times[source] = activity_end_ts
            if switch_time is not _UNSET:
                if switch_time is None:
                    switch_times.pop(source, None)
                else:
                    switch_times[source] = switch_time
                    self._switch_activity_ends(data)[source] = activity_end_ts or 0
        else:
            fallbacks.pop(source, None)
            end_times.pop(source, None)
            switch_times.pop(source, None)
            stage_ends = data.get(self.ACTIVITY_STAGE_END_TIMES_KEY)
            if isinstance(stage_ends, dict):
                stage_ends.pop(source, None)
        if fallbacks:
            data[self.ACTIVITY_FALLBACKS_KEY] = fallbacks
        else:
            data.pop(self.ACTIVITY_FALLBACKS_KEY, None)
        if end_times:
            data[self.ACTIVITY_FALLBACK_END_TIMES_KEY] = end_times
        else:
            data.pop(self.ACTIVITY_FALLBACK_END_TIMES_KEY, None)
        if switch_times:
            data[self.ACTIVITY_FALLBACK_SWITCH_TIMES_KEY] = switch_times
        else:
            data.pop(self.ACTIVITY_FALLBACK_SWITCH_TIMES_KEY, None)
        self._write_weekly_plans(data)
        return True

    @staticmethod
    def _plan_stage_ids(plan_data) -> list[str]:
        result = []
        for item in plan_data or []:
            if not isinstance(item, dict):
                continue
            for stage in item.get("stage") or []:
                if isinstance(stage, str) and stage.strip():
                    result.append(stage.strip())
        return result

    def _only_regular_stages(self, plan_data, stages) -> bool:
        """只有逐关确认是主线、资源关或剿灭时，才能丢弃旧方案的结束时间。"""
        selected = set(self._plan_stage_ids(plan_data))
        if not selected:
            return False
        selected.discard("Annihilation")
        if not selected:
            return True
        regular = set()
        for stage in self._current_stages() if stages is None else stages:
            code = stage.get("id") or stage.get("code")
            if code not in selected:
                continue
            if stage.get("stageType") not in ("MAIN", "DAILY"):
                return False
            regular.add(code)
        return selected == regular

    def _activity_end_ts_for_plan_data(
        self, plan_data, stages=None, *, stage_ends
    ) -> int | None:
        # 资源可能只包含部分关卡。已刷新的记录也包括仍在方案里的其他活动。
        if stage_ends:
            return max(stage_ends.values())

        from arknights_mower.data import stage_data_full
        from arknights_mower.utils.weekly_stage import activity_end_ts_for_stages

        return activity_end_ts_for_stages(
            list(stage_data_full) if stages is None else stages,
            self._plan_stage_ids(plan_data),
        )

    def _selected_activity_windows(self, data, key, plan_data, stages):
        """只对仍选中的关卡合并缓存与当前活动信息，不改动方案。"""
        from arknights_mower.data import stage_data_full

        selected = set(self._plan_stage_ids(plan_data))
        raw = data.get(self.ACTIVITY_STAGE_END_TIMES_KEY)
        previous = raw.get(key) if isinstance(raw, dict) else None
        ends = (
            {
                code: timestamp
                for code, timestamp in (previous or {}).items()
                if code in selected and type(timestamp) is int and timestamp > 0
            }
            if isinstance(previous, dict)
            else {}
        )
        starts = {}
        current_ends = {}
        events = set()
        for stage in list(stage_data_full) if stages is None else stages:
            code = stage.get("id") or stage.get("code")
            window = stage.get("endTs")
            if (
                code in selected
                and stage.get("stageType") == "ACTIVITY"
                and isinstance(window, dict)
            ):
                end = window.get("endTs")
                if type(end) is int and end > 0:
                    current_ends[code] = max(current_ends.get(code, 0), end)
                    start = window.get("startTs")
                    if type(start) is int and 0 < start < end:
                        starts[code] = min(start, starts.get(code, start))
                        # 同一期活动的普通关和 EX 关属于不同区域。
                        zone = stage.get("zoneId") or ""
                        events.add(
                            zone.partition("_zone")[0]
                            or stage.get("zoneNameSecond")
                            or code
                        )
        # 同一关卡可能同时有原活动和复刻记录。本次资源也可能修正旧缓存中的结束时间。
        ends.update(current_ends)
        return starts, ends, events

    def _refresh_activity_windows(
        self, data, key, plan_data, stages=None, *, now=None, bind_switch=False
    ):
        """保留所选活动关卡的结束时间，保存或调度时清理早于本期的切换时间。"""
        starts, ends, events = self._selected_activity_windows(
            data, key, plan_data, stages
        )
        if bind_switch:
            if not isinstance(data.get(self.SWITCH_EVENTS_KEY), dict):
                data[self.SWITCH_EVENTS_KEY] = {}
            data[self.SWITCH_EVENTS_KEY][key] = (
                sorted(events) if starts.keys() == ends.keys() else []
            )
        else:
            self._check_switch_activity(data, key, starts, ends, events, now)
        # 旧预约可能只靠方案结束时间识别所属活动，确认归属后再清理。
        cached = data.get(self.ACTIVITY_FALLBACK_END_TIMES_KEY)
        if (
            not ends
            and isinstance(cached, dict)
            and key in cached
            and self._only_regular_stages(plan_data, stages)
        ):
            del cached[key]
            if not cached:
                del data[self.ACTIVITY_FALLBACK_END_TIMES_KEY]
        raw = data.get(self.ACTIVITY_STAGE_END_TIMES_KEY)
        by_plan = dict(raw) if isinstance(raw, dict) else {}
        if ends:
            by_plan[key] = ends
        else:
            by_plan.pop(key, None)
        if by_plan:
            data[self.ACTIVITY_STAGE_END_TIMES_KEY] = by_plan
        else:
            data.pop(self.ACTIVITY_STAGE_END_TIMES_KEY, None)
        return ends

    @classmethod
    def _switch_activity_ends(cls, data):
        if not isinstance(data.get(cls.SWITCH_ACTIVITY_ENDS_KEY), dict):
            data[cls.SWITCH_ACTIVITY_ENDS_KEY] = {}
        return data[cls.SWITCH_ACTIVITY_ENDS_KEY]

    def _check_switch_activity(self, data, key, starts, ends, events, now):
        times = data.get(self.ACTIVITY_FALLBACK_SWITCH_TIMES_KEY)
        if not isinstance(times, dict) or key not in times:
            return
        try:
            switch = self._timestamp(times[key])
        except ValueError:
            return
        # 旧配置只能从刷新前的方案缓存推断预约所属活动。没有依据时保留预约。
        bound = self._switch_activity_ends(data)
        if key not in bound:
            cached = data.get(self.ACTIVITY_FALLBACK_END_TIMES_KEY)
            previous = cached.get(key) if isinstance(cached, dict) else None
            if type(previous) is int and previous > 0:
                bound[key] = previous
        if not bound.get(key) and ends:
            bound[key] = max(ends.values())
        if now is None or not starts or starts.keys() != ends.keys():
            return
        first_start = min(starts.values())
        if switch is None or switch >= first_start:
            return
        bindings = data.get(self.SWITCH_EVENTS_KEY)
        original = bindings.get(key) if isinstance(bindings, dict) else None
        replaced = (
            isinstance(original, list)
            and bool(original)
            and all(isinstance(event, str) and event.strip() for event in original)
            and events.isdisjoint(original)
        )
        # 活动已全部换掉时，旧预约可能在新活动开放前就到期。
        bound_end = bound.get(key)
        if replaced or (type(bound_end) is int and 0 < bound_end < first_start <= now):
            del times[key]
            if not times:
                data.pop(self.ACTIVITY_FALLBACK_SWITCH_TIMES_KEY)

    @classmethod
    def _remove_activity_bindings(cls, data, source, expired):
        """一键绑定按整条规则删除，只匹配原方案本次清理的关卡。"""
        configs = data.get(cls.INVENTORY_CONFIGS_KEY)
        inventory = configs.get(source) if isinstance(configs, dict) else None
        rules = inventory.get("ratio_rules") if isinstance(inventory, dict) else None
        if not isinstance(rules, list):
            return

        def matches(rule):
            if not isinstance(rule, dict) or rule.get("activity_binding") is not True:
                return False
            members = rule.get("members")
            return isinstance(members, list) and any(
                isinstance(member, dict)
                and isinstance(member.get("stage"), str)
                and member["stage"] in expired
                for member in members
            )

        kept = [rule for rule in rules if not matches(rule)]
        if len(kept) == len(rules):
            return
        inventory["ratio_rules"] = kept
        # 版本与清理结果一同落盘，用户切回原方案后仍可识别清理前的草稿。
        revisions = data.get(cls.BINDING_REVISIONS_KEY)
        if not isinstance(revisions, dict):
            revisions = data[cls.BINDING_REVISIONS_KEY] = {}
        revisions[source] = uuid4().hex

    def maybe_switch_expired_activity_plan(
        self, stages=None, now: int | None = None
    ) -> dict | None:
        """到达活动默认结束时间或用户设定时间后切换绑定方案。"""
        data = self._read_weekly_plans()
        source = self._resolve_active_plan(
            self._read_selected_plan(), self._plan_keys(data)
        )
        fallbacks = self._activity_fallbacks(data)
        target = fallbacks.get(source)
        if not target:
            return None

        plan_data = data["plans"][source] or []
        before = deepcopy(data)
        current_ts = self._current_server_timestamp() if now is None else int(now)
        stage_ends = self._refresh_activity_windows(
            data, source, plan_data, stages, now=current_ts
        )
        raw_end_times = data.get(self.ACTIVITY_FALLBACK_END_TIMES_KEY)
        end_times = dict(raw_end_times) if isinstance(raw_end_times, dict) else {}
        stored_end_ts = end_times.get(source)
        try:
            stored_end_ts = int(stored_end_ts) if stored_end_ts is not None else None
        except (TypeError, ValueError):
            stored_end_ts = None
        detected_end_ts = self._activity_end_ts_for_plan_data(
            plan_data, stages, stage_ends=stage_ends
        )
        activity_end_ts = (
            detected_end_ts if detected_end_ts is not None else stored_end_ts
        )
        if detected_end_ts is not None and detected_end_ts != stored_end_ts:
            end_times[source] = detected_end_ts
            data[self.ACTIVITY_FALLBACK_END_TIMES_KEY] = end_times
        switch_ts = self._switch_times(data, fallbacks).get(source) or activity_end_ts
        if switch_ts is None or switch_ts > current_ts:
            if data != before:
                self._write_weekly_plans(data)
            return None

        expired = {code for code, end in stage_ends.items() if end <= current_ts}
        if expired:
            for day in plan_data:
                if isinstance(day, dict):
                    day["stage"] = [
                        code for code in day.get("stage", []) if code not in expired
                    ]
            self._remove_activity_bindings(data, source, expired)
            stage_ends = self._refresh_activity_windows(data, source, plan_data, stages)

        # 只有方案级过期时间时也要清掉已用过的时间，保留无法确认过期的关卡。
        if stage_ends:
            end_times[source] = max(stage_ends.values())
        elif activity_end_ts is not None and activity_end_ts <= current_ts:
            end_times.pop(source, None)
        if end_times:
            data[self.ACTIVITY_FALLBACK_END_TIMES_KEY] = end_times
        else:
            data.pop(self.ACTIVITY_FALLBACK_END_TIMES_KEY, None)
        if not self._activate_plan(target, before, data):
            return None

        result = {
            "source": source,
            "target": target,
            "activity_end_ts": activity_end_ts,
            "switch_ts": switch_ts,
        }
        logger.info(
            "weekly plan switch time reached | source=%s | target=%s | "
            "activity_end=%s | switch=%s",
            source,
            target,
            activity_end_ts,
            switch_ts,
        )
        return result

    @staticmethod
    def _current_server_timestamp() -> int:
        """使用已校准的服务器时钟偏移，避免设备时间误差影响切换。"""
        try:
            from arknights_mower.utils import skland

            offset = int(getattr(skland, "server_time_offset", 0) or 0)
        except (ImportError, TypeError, ValueError):
            offset = 0
        return int(time.time()) + offset

    def set_active_plan(self, key: str, *, source_inventory_config=_UNSET) -> bool:
        before = self._read_weekly_plans()
        return self._activate_plan(
            (key or "").strip(),
            before,
            deepcopy(before),
            source_inventory_config=source_inventory_config,
        )

    def _activate_plan(
        self,
        key,
        before,
        data,
        *,
        source_inventory_config=_UNSET,
        inventory_config=_UNSET,
    ):
        """从修改前的方案列表确定来源，目标和库存校验通过后再保存。"""
        if not key or key not in (data.get("plans") or {}):
            return False
        state = self._read_state()
        source = self._resolve_active_plan(
            (state.get("active_weekly_plan") or "").strip(), self._plan_keys(before)
        )
        try:
            for name, draft in (
                (source, source_inventory_config),
                (key, inventory_config),
            ):
                if draft is _UNSET:
                    continue
                if not name or not isinstance(draft, dict):
                    return False
                if not isinstance(data.get(self.INVENTORY_CONFIGS_KEY), dict):
                    data[self.INVENTORY_CONFIGS_KEY] = {}
                data[self.INVENTORY_CONFIGS_KEY][name] = (
                    self._normalize_inventory_config(draft)
                )
            runtime = self._runtime_plan(data, key)
        except (TypeError, ValueError):
            return False

        times = data.get(self.ACTIVITY_FALLBACK_SWITCH_TIMES_KEY)
        if source != key and isinstance(times, dict) and source in times:
            del times[source]
            if not times:
                del data[self.ACTIVITY_FALLBACK_SWITCH_TIMES_KEY]

        self._write_state(
            {
                **state,
                "active_weekly_plan": key,
                "active_weekly_plan_revision": uuid4().hex,
            }
        )
        if data != before:
            try:
                self._write_weekly_plans(data)
            except Exception:
                # 两个文件各自原子替换。周计划写入失败时还原选中方案和版本。
                self._write_state(state)
                raise
        self._apply_runtime_plan(runtime)
        return True

    def create_or_update_plan(
        self,
        key: str,
        plan_data: list[dict],
        inventory_config=_UNSET,
        *,
        create_only: bool = False,
        source_inventory_config=_UNSET,
    ) -> bool:
        key = (key or "").strip()
        if not key or not isinstance(plan_data, list):
            return False
        before = self._read_weekly_plans()
        data = deepcopy(before)
        plans = data.setdefault("plans", {})
        if create_only and key in plans:
            return False
        from arknights_mower.utils.config.conf import RegularTaskPart

        try:
            rows = [
                RegularTaskPart.MaaDailyPlan.model_validate(row) for row in plan_data
            ]
        except ValidationError:
            return False
        if create_only:
            plan_data = [row.model_dump() for row in rows]
        if key not in plans and inventory_config is _UNSET:
            inventory_config = self._empty_inventory_config()
        plans[key] = plan_data
        if key in self._activity_fallbacks(data):
            cached = data.get(self.ACTIVITY_STAGE_END_TIMES_KEY)
            previous = cached.get(key) if isinstance(cached, dict) else None
            stage_ends = self._refresh_activity_windows(
                data, key, plan_data, now=self._current_server_timestamp()
            )
            raw_end_times = data.get(self.ACTIVITY_FALLBACK_END_TIMES_KEY)
            end_times = dict(raw_end_times) if isinstance(raw_end_times, dict) else {}
            activity_end_ts = self._activity_end_ts_for_plan_data(
                plan_data, stage_ends=stage_ends
            )
            if activity_end_ts is not None:
                end_times[key] = activity_end_ts
            elif isinstance(previous, dict) and previous:
                # 删完最后一个活动关卡。旧配置只有方案结束时间时保留原值。
                end_times.pop(key, None)
            if end_times:
                data[self.ACTIVITY_FALLBACK_END_TIMES_KEY] = end_times
            else:
                data.pop(self.ACTIVITY_FALLBACK_END_TIMES_KEY, None)
        return self._activate_plan(
            key,
            before,
            data,
            source_inventory_config=source_inventory_config,
            inventory_config=inventory_config,
        )

    def delete_plan(self, key: str) -> bool:
        before = self._read_weekly_plans()
        plans = self._plan_keys(before)
        if len(plans) <= 1 or key not in plans:
            return False
        active_before = self._resolve_active_plan(self._read_selected_plan(), plans)
        data = deepcopy(before)
        del data["plans"][key]
        if self.GROWTH_CHIP_FARMING_KEY in data:
            settings = self._growth_chip_farming_settings(data)
            if settings:
                data[self.GROWTH_CHIP_FARMING_KEY] = settings
            else:
                data.pop(self.GROWTH_CHIP_FARMING_KEY)
        stage_ends = data.get(self.ACTIVITY_STAGE_END_TIMES_KEY)
        if isinstance(stage_ends, dict):
            stage_ends.pop(key, None)
        raw_fallbacks = data.get(self.ACTIVITY_FALLBACKS_KEY)
        fallbacks = dict(raw_fallbacks) if isinstance(raw_fallbacks, dict) else {}
        raw_end_times = data.get(self.ACTIVITY_FALLBACK_END_TIMES_KEY)
        end_times = dict(raw_end_times) if isinstance(raw_end_times, dict) else {}
        raw_switch_times = data.get(self.ACTIVITY_FALLBACK_SWITCH_TIMES_KEY)
        switch_times = (
            dict(raw_switch_times) if isinstance(raw_switch_times, dict) else {}
        )
        raw_inventory_configs = data.get(self.INVENTORY_CONFIGS_KEY)
        inventory_configs = (
            dict(raw_inventory_configs)
            if isinstance(raw_inventory_configs, dict)
            else {}
        )
        fallbacks.pop(key, None)
        end_times.pop(key, None)
        switch_times.pop(key, None)
        inventory_configs.pop(key, None)
        revisions = data.get(self.BINDING_REVISIONS_KEY)
        if isinstance(revisions, dict):
            revisions.pop(key, None)
            if not revisions:
                data.pop(self.BINDING_REVISIONS_KEY, None)
        fallbacks = {
            source: target for source, target in fallbacks.items() if target != key
        }
        end_times = {
            source: end for source, end in end_times.items() if source in fallbacks
        }
        switch_times = {
            source: switch
            for source, switch in switch_times.items()
            if source in fallbacks
        }
        if isinstance(stage_ends, dict):
            stage_ends = {
                source: ends
                for source, ends in stage_ends.items()
                if source in fallbacks
            }
            if stage_ends:
                data[self.ACTIVITY_STAGE_END_TIMES_KEY] = stage_ends
            else:
                data.pop(self.ACTIVITY_STAGE_END_TIMES_KEY, None)
        if fallbacks:
            data[self.ACTIVITY_FALLBACKS_KEY] = fallbacks
        else:
            data.pop(self.ACTIVITY_FALLBACKS_KEY, None)
        if end_times:
            data[self.ACTIVITY_FALLBACK_END_TIMES_KEY] = end_times
        else:
            data.pop(self.ACTIVITY_FALLBACK_END_TIMES_KEY, None)
        if switch_times:
            data[self.ACTIVITY_FALLBACK_SWITCH_TIMES_KEY] = switch_times
        else:
            data.pop(self.ACTIVITY_FALLBACK_SWITCH_TIMES_KEY, None)
        data[self.INVENTORY_CONFIGS_KEY] = inventory_configs
        if active_before == key:
            return self._activate_plan(next(iter(data["plans"])), before, data)
        self._write_weekly_plans(data)
        return True

    def _runtime_plan(self, data, key):
        from arknights_mower.utils.config.conf import (
            MaaStageLimitRule,
            MaaStageRatioRule,
            RegularTaskPart,
        )

        inventory = self._inventory_config(data, key)
        return (
            [RegularTaskPart.MaaDailyPlan(**row) for row in data["plans"][key]],
            inventory["enabled"],
            [MaaStageLimitRule(**rule) for rule in inventory["limit_rules"]],
            [MaaStageRatioRule(**rule) for rule in inventory["ratio_rules"]],
        )

    @staticmethod
    def _apply_runtime_plan(runtime):
        from arknights_mower.utils import config

        (
            config.conf.maa_weekly_plan,
            config.conf.maa_stage_inventory_enable,
            config.conf.maa_stage_limit_rules,
            config.conf.maa_stage_ratio_rules,
        ) = runtime

    def sync_active_plan_to_config(self, key: Optional[str] = None) -> bool:
        data = self._read_weekly_plans()
        active_key = key or self._resolve_active_plan(
            self._read_selected_plan(), self._plan_keys(data)
        )
        if active_key not in (data.get("plans") or {}):
            return False
        try:
            self._apply_runtime_plan(self._runtime_plan(data, active_key))
            return True
        except Exception as exc:
            logger.error("failed to sync active weekly plan '%s': %s", active_key, exc)
            return False


_weekly_plan_manager: Optional[WeeklyPlanManager] = None


def get_weekly_plan_manager() -> WeeklyPlanManager:
    global _weekly_plan_manager
    if _weekly_plan_manager is None:
        _weekly_plan_manager = WeeklyPlanManager()
    return _weekly_plan_manager
