from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from arknights_mower.data import stage_data_full
from arknights_mower.utils import config
from arknights_mower.utils.datetime import get_server_weekday
from arknights_mower.utils.log import logger

if TYPE_CHECKING:
    from arknights_mower.utils.growth_farming import ChipFarmingTarget


@dataclass(frozen=True, slots=True)
class _WeeklyPlanSettings:
    key: str
    filter_by_availability: bool | None


@dataclass(frozen=True, slots=True)
class StagePlan:
    stages: list[str]
    growth: "ChipFarmingTarget | None" = None
    limit_fallback: bool = False
    fallback_source: tuple[str | None, int] | None = None
    after_annihilation: tuple[str, ...] = ()

    def limit_rules(self, stage, saved_rules=None):
        if self.limit_fallback:
            return []
        if self.growth:
            return [self.growth.rules[stage]] if stage in self.growth.rules else []
        return saved_rules


class StagePlanningMixin:
    """按周计划、养成目标和库存选择关卡，计算理智需求。"""

    def maybe_switch_expired_activity_plan(self) -> _WeeklyPlanSettings | None:
        """Read the active plan and its growth setting after any due switch."""
        try:
            from arknights_mower.utils.config.weekly_plan_loader import (
                get_weekly_plan_manager,
            )
            from arknights_mower.utils.config_backup import backup_lock

            with backup_lock:
                manager = get_weekly_plan_manager()
                manager.maybe_switch_expired_activity_plan()
                key = manager.get_active_plan_key()
                return _WeeklyPlanSettings(
                    key, manager.get_growth_chip_farming().get(key)
                )
        except Exception:
            logger.exception(
                "检测活动结束并切换刷理智周计划失败，继续使用当前方案",
                extra={"log_group": "weekly-plan-editor", "archive_screenshots": False},
            )
            return None

    def apply_maa_stage_inventory_rules(
        self, stages, *, fallback_order=None
    ) -> StagePlan:
        conf = config.conf
        original = list(stages)
        if not conf.maa_stage_inventory_enable:
            return StagePlan(original)

        from arknights_mower.utils.maa_stage_inventory import (
            default_materials_for_stage,
            load_inventory_snapshot,
            reached_stage_limit_materials,
            select_stages_by_inventory,
        )

        if not conf.maa_stage_limit_rules and not conf.maa_stage_ratio_rules:
            return StagePlan(select_stages_by_inventory(original)["stages"])

        inventory, updated_at = load_inventory_snapshot()
        selection = select_stages_by_inventory(
            original,
            limit_rules=conf.maa_stage_limit_rules,
            ratio_rules=conf.maa_stage_ratio_rules,
            inventory=inventory,
            fallback_order=fallback_order,
        )
        if selection["limit_fallback"]:
            logger.info(
                "所有关卡均已达到库存上限，本轮按原计划顺序刷取",
                extra={"log_group": "weekly-plan-editor"},
            )
        for stage in selection["limit_skipped"]:
            materials = reached_stage_limit_materials(
                stage, conf.maa_stage_limit_rules, inventory
            )
            stage_metadata = next(
                (item for item in stage_data_full if item.get("id") == stage), None
            )
            drops = [
                item["name"]
                for item in default_materials_for_stage(stage, stage_metadata)
                if item["name"] != item["id"]
            ]
            logger.info(
                "%s库存已达到设定上限，本轮跳过%s",
                "、".join(materials) or "对应材料",
                stage,
                extra={
                    "log_group": "weekly-plan-editor",
                    "log_event": {
                        "type": "stage-inventory-limit",
                        "stage": {"code": stage, "drops": drops},
                    },
                },
            )
        for decision in selection["ratio_decisions"]:
            logger.debug(
                "库存比例选关 | rule=%s | selected=%s | candidates=%s",
                decision["name"],
                decision["selected"],
                decision["candidates"],
                extra={"log_group": "weekly-plan-editor"},
            )
            ratios = [item["ratio"] for item in decision["candidates"]]
            ratio_text = ":".join(
                str(int(value)) if value.is_integer() else str(value)
                for value in ratios
            )
            rule = (
                f"比例规则「{decision['name']}」"
                if decision["name"].strip()
                else "比例规则"
            )
            comparison = (
                f"相同（{ratio_text}）"
                if all(value == ratios[0] for value in ratios)
                else f"为 {ratio_text}"
            )
            stage = decision["selected"]
            stage_metadata = next(
                (item for item in stage_data_full if item.get("id") == stage), None
            )
            drops = [
                item["name"]
                for item in default_materials_for_stage(stage, stage_metadata)
                if item["name"] != item["id"]
            ]
            logger.info(
                f"{rule}的刷取比例{comparison}，优先刷取库存相对不足的材料，本轮选择 {stage}",
                extra={
                    "log_group": "weekly-plan-editor",
                    "log_event": {
                        "type": "stage-inventory-ratio",
                        "stage": {"code": stage, "drops": drops},
                    },
                },
            )
        logger.debug(
            "库存选关完成 | snapshot=%s | original=%s | selected=%s",
            updated_at,
            original,
            selection["stages"],
            extra={"log_group": "weekly-plan-editor"},
        )
        self._log_stage_inventory_plan(selection["stages"])
        return StagePlan(
            selection["stages"], limit_fallback=selection["limit_fallback"]
        )

    @staticmethod
    def _log_stage_inventory_plan(stages):
        """按实际结果显示刷取顺序，特殊关卡只转换名称，不虚构固定掉落。"""
        from arknights_mower.utils.maa_stage_inventory import (
            default_materials_for_stage,
        )

        aliases = {"Annihilation": "当期剿灭", "": "上次作战"}
        entries = []
        for stage in stages:
            stage_metadata = next(
                (item for item in stage_data_full if item.get("id") == stage), None
            )
            drops = (
                []
                if stage in aliases
                else [
                    item["name"]
                    for item in default_materials_for_stage(stage, stage_metadata)
                    if item["name"] != item["id"]
                ]
            )
            entries.append(
                {"code": stage, "label": aliases.get(stage, stage), "drops": drops}
            )
        message = (
            "接下来计划依次刷取" + " → ".join(item["label"] for item in entries)
            if entries
            else "当前没有待刷关卡"
        )
        logger.info(
            message,
            extra={
                "log_group": "weekly-plan-editor",
                "log_event": {"type": "stage-inventory-plan", "stages": entries},
            },
        )

    def mower_stage_plan(
        self,
        excluded_stages=(),
        attempted_growth=(),
        *,
        initial_plan: StagePlan | None = None,
        skipped_annihilation=False,
    ) -> StagePlan:
        from arknights_mower.utils.config_backup import backup_lock
        from arknights_mower.utils.growth_farming import active_chip_farming_target

        with backup_lock:
            settings = self.maybe_switch_expired_activity_plan()
            weekday = get_server_weekday()
            plan = config.conf.maa_weekly_plan[weekday]
        growth = None
        if settings and type(settings.filter_by_availability) is bool:
            growth = active_chip_farming_target(
                plan.weekday, settings.filter_by_availability
            )
        if growth and growth.rules:
            stages = [
                stage
                for stage in growth.rules
                if (growth.char_id, stage) not in attempted_growth
            ]
            if stages:
                if (
                    "Annihilation" in plan.stage
                    and "Annihilation" not in excluded_stages
                ):
                    stages.insert(0, "Annihilation")
                return StagePlan(stages, growth=growth)
        excluded = set(excluded_stages) | {stage for _, stage in attempted_growth}
        stages = [
            stage.strip()
            for stage in plan.stage
            if isinstance(stage, str)
            and stage.strip()
            and stage.strip() not in excluded
        ]
        source = (settings.key if settings else None, weekday)
        fallback_order = None if initial_plan is None and not excluded else ()
        if initial_plan is not None and initial_plan.fallback_source == source:
            if not stages:
                return StagePlan([])
            if initial_plan.limit_fallback:
                remaining = [stage for stage in initial_plan.stages if stage in stages]
                if remaining:
                    return replace(initial_plan, stages=remaining)
            elif skipped_annihilation:
                fallback_order = initial_plan.after_annihilation
        selection = self.apply_maa_stage_inventory_rules(
            stages, fallback_order=fallback_order
        )
        if selection.limit_fallback:
            return replace(selection, fallback_source=source)
        if initial_plan is None and selection.stages == ["Annihilation"]:
            return replace(
                selection,
                fallback_source=source,
                after_annihilation=tuple(
                    stage for stage in stages if stage != "Annihilation"
                ),
            )
        return selection

    def mower_stage_ap_cost(self, stage_id: str) -> int | None:
        stage_meta = next(
            (item for item in stage_data_full if item.get("id") == stage_id),
            None,
        )
        if stage_meta is None:
            return self._ap_fallback_or_none()
        ap_cost = stage_meta.get("apCost")
        if not isinstance(ap_cost, int) or ap_cost <= 0:
            return self._ap_fallback_or_none()
        return ap_cost

    def _ap_fallback_or_none(self) -> int | None:
        from arknights_mower.utils.config import conf

        fallback = conf.ap_fallback
        if isinstance(fallback, int) and fallback > 0:
            return fallback
        return None
