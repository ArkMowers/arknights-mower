import copy

from packaging.version import InvalidVersion, Version

from arknights_mower.solvers.base_scheduler.stage_planning import StagePlan
from arknights_mower.utils import config
from arknights_mower.utils.activity_observations import remember_maa_activity
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.datetime import get_server_weekday, is_game_date
from arknights_mower.utils.log import logger
from arknights_mower.utils.maa_award import AWARD_CHECKS, MONTHLY_EXCHANGES
from arknights_mower.utils.maa_backup import MaaCallError

_MAA_UNLIMITED_MEDICINE = 2**31 - 1


def _maa_client_type(device=None) -> str:
    """推导 MAA 集成协议的客户端类型：官服 Official，B 服 Bilibili。"""
    package = getattr(device, "game_package", None)
    if package in {"com.hypergryph.arknights", "com.hypergryph.arknights.bilibili"}:
        return "Official" if package == "com.hypergryph.arknights" else "Bilibili"
    return "Official" if config.conf.package_type == 1 else "Bilibili"


# 战术分队类（对照 RoguelikeSquadIsProfessional），凹开局直升精二仅对这类分队下发
_PROFESSIONAL_SQUADS = (
    "突击战术分队",
    "堡垒战术分队",
    "远程战术分队",
    "破坏战术分队",
)


# 刷开局期望奖励键，与协议 collectible_mode_start_list 的九项一致
_COLLECTIBLE_START_KEYS = (
    "hot_water",
    "shield",
    "ingot",
    "hope",
    "random",
    "key",
    "dice",
    "ideas",
    "ticket",
)


def _daily_task_chain(conf):
    tasks = ["StartUp"]
    if getattr(
        conf,
        "should_run_maa_stage_plan",
        getattr(conf, "stage_plan_enable", True)
        and getattr(conf, "stage_plan_runner", "maa") == "maa",
    ):
        tasks.append("Fight")
    if getattr(
        conf,
        "should_run_maa_mall_task",
        (
            getattr(conf, "maa_mall_enable", True)
            and getattr(conf, "maa_mall_mode", "maa") == "maa"
        )
        or (
            getattr(conf, "visit_friend_enable", False)
            and getattr(conf, "visit_friend_mode", "maa") == "maa"
        )
        or getattr(conf, "maa_credit_fight", False),
    ):
        tasks.append("Mall")
    tasks.append("Award")
    return tasks


def _reclamation_params(conf):
    rcl_params = {
        "theme": conf.maa_rcl_theme,
        "mode": conf.rcl.mode,
    }
    if conf.maa_rcl_theme == "Tales":
        if conf.rcl.mode == 0:
            rcl_params["clear_store"] = getattr(conf.rcl, "clear_store", False)
        elif conf.rcl.mode == 1:
            for key in (
                "tools_to_craft",
                "increment_mode",
                "num_craft_batches",
            ):
                rcl_params[key] = getattr(conf.rcl, key)
    return rcl_params


def _rogue_params(conf):
    """按主题、模式和分队构造集成战略参数。"""
    professional = conf.rogue.squad in _PROFESSIONAL_SQUADS
    rogue_params = {
        "theme": conf.maa_rg_theme,
        "squad": conf.rogue.squad,
        "roles": conf.rogue.roles,
        "core_char": conf.rogue.core_char,
        "use_support": conf.rogue.use_support,
        "use_nonfriend_support": conf.rogue.use_nonfriend_support,
        "mode": conf.rogue.mode,
        "starts_count": 9999999,
        "investments_count": 9999999,
        "difficulty": conf.rogue.difficulty,
        "investment_enabled": conf.rogue.investment_enabled,
        "refresh_trader_with_dice": (
            conf.maa_rg_theme == "Mizuki" and conf.rogue.refresh_trader_with_dice
        ),
    }
    if conf.rogue.investment_enabled:
        rogue_params["investment_with_more_score"] = (
            conf.maa_rg_theme != "BlackFlow"
            and conf.rogue.investment_with_more_score
            and conf.rogue.mode == 1
        )
        rogue_params["stop_when_investment_full"] = (
            conf.rogue.stop_when_investment_full and conf.rogue.mode == 1
        )
    if conf.maa_rg_theme != "Phantom" and conf.rogue.mode == 0:
        rogue_params["stop_at_final_boss"] = conf.rogue.stop_at_final_boss
    if conf.rogue.mode == 0:
        rogue_params["stop_at_max_level"] = conf.rogue.stop_at_max_level
    if (
        conf.maa_rg_theme == "Sami"
        and conf.rogue.mode == 5
        and conf.rogue.expected_collapsal_paradigms
    ):
        rogue_params["expected_collapsal_paradigms"] = (
            conf.rogue.expected_collapsal_paradigms
        )
    if conf.rogue.mode == 4:
        rogue_params["collectible_mode_shopping"] = conf.rogue.collectible_mode_shopping
        rogue_params["collectible_mode_squad"] = conf.rogue.collectible_mode_squad
        # 协议值语义：直升需与战术分队类同步，只凹仅受主题/策略限制
        rogue_params["start_with_elite_two"] = (
            conf.rogue.start_with_elite_two
            and professional
            and conf.maa_rg_theme in ("Mizuki", "Sami")
        )
        rogue_params["only_start_with_elite_two"] = (
            conf.rogue.only_start_with_elite_two
            and conf.maa_rg_theme in ("Mizuki", "Sami")
        )
        # 勾选「只凹开局干员直升精二」时不刷奖励，撤销下发
        elite_two_only = (
            conf.rogue.only_start_with_elite_two
            and conf.rogue.start_with_elite_two
            and conf.maa_rg_theme != "Phantom"
            and professional
        )
        if not elite_two_only:
            rogue_params["collectible_mode_start_list"] = {
                key: conf.rogue.collectible_mode_start_list.get(key, False)
                for key in _COLLECTIBLE_START_KEYS
            }
    if conf.rogue.mode == 6:
        rogue_params["monthly_squad_auto_iterate"] = (
            conf.rogue.monthly_squad_auto_iterate
        )
        if conf.rogue.monthly_squad_auto_iterate:
            rogue_params["monthly_squad_check_comms"] = (
                conf.rogue.monthly_squad_check_comms
            )
    if conf.rogue.mode == 7:
        rogue_params["deep_exploration_auto_iterate"] = (
            conf.rogue.deep_exploration_auto_iterate
        )
    if (
        conf.maa_rg_theme == "Sami"
        and conf.rogue.mode == 4
        and conf.rogue.first_floor_foldartal
    ):
        rogue_params["first_floor_foldartal"] = conf.rogue.first_floor_foldartal
    if (
        conf.maa_rg_theme == "Sami"
        and conf.rogue.mode == 4
        and conf.rogue.squad == "生活至上分队"
        and conf.rogue.start_foldartal_list
    ):
        rogue_params["start_foldartal_list"] = conf.rogue.start_foldartal_list
    if conf.maa_rg_theme == "BlackFlow" and conf.rogue.mode == 30001:
        # 协议固定刷襁褓动物策略，仅目标品种可选
        rogue_params["blackflow_strategy"] = "baby_animal"
        rogue_params["blackflow_cultivation_target"] = (
            conf.rogue.blackflow_cultivation_target
        )
    if conf.maa_rg_theme == "JieGarden" and conf.rogue.mode == 20001:
        rogue_params["find_playTime_target"] = conf.rogue.find_playtime_target
    recruits = getattr(conf.rogue, "core_char_list", [])
    if recruits:
        rogue_params["core_char_list"] = [item.model_dump() for item in recruits]
    if conf.maa_rg_theme == "Sami":
        for key in (
            "use_foldartal",
            "check_collapsal_paradigms",
            "double_check_collapsal_paradigms",
        ):
            value = getattr(conf.rogue, key, None)
            checking = getattr(conf.rogue, "check_collapsal_paradigms", None)
            if checking is None:
                checking = conf.rogue.mode == 5
            if value is not None and (
                key != "double_check_collapsal_paradigms" or checking
            ):
                rogue_params[key] = value
    if (
        conf.maa_rg_theme == "Sarkaz"
        and conf.rogue.mode == 1
        and conf.rogue.squad in ("点刺成锭分队", "后勤分队")
    ):
        seed = getattr(conf.rogue, "start_with_seed", "")
        if seed:
            rogue_params["start_with_seed"] = seed
    if conf.maa_rg_theme == "BlackFlow":
        if conf.rogue.mode == 0:
            rogue_params["blackflow_strategy"] = "ending1"
        if conf.rogue.mode == 30003:
            for key, default in (
                ("blackflow_start_animals", []),
                ("blackflow_start_rewards", 0),
                ("blackflow_start_utopia", False),
                ("collectible_mode_squad", ""),
            ):
                rogue_params[key] = getattr(conf.rogue, key, default)
            if rogue_params["blackflow_start_utopia"]:
                rogue_params["blackflow_start_reward_priority"] = (
                    conf.rogue.blackflow_start_reward_priority
                )
            if getattr(conf.rogue, "collectible_mode_roles", ""):
                rogue_params["collectible_mode_roles"] = (
                    conf.rogue.collectible_mode_roles
                )
            preparation = getattr(conf.rogue, "collectible_mode_core_char_list", [])
            if preparation:
                rogue_params["collectible_mode_core_char_list"] = [
                    item.model_dump() for item in preparation
                ]
        flight_prefix = None
        if conf.rogue.mode == 0 and getattr(conf.rogue, "blackflow_fast_flight", False):
            flight_prefix = ""
            rogue_params.pop("blackflow_strategy", None)
        elif conf.rogue.mode == 30003 and getattr(
            conf.rogue, "blackflow_start_run_fast_flight", False
        ):
            flight_prefix = "collectible_mode_"
        if flight_prefix is not None:
            rogue_params[flight_prefix + "squad"] = "特勤分队"
            rogue_params[flight_prefix + "roles"] = "稳扎稳打"
            rogue_params[flight_prefix + "core_char_list"] = [
                {"name": "机械师", "use_support": False}
            ]
            if not flight_prefix:
                rogue_params["core_char"] = "机械师"
                rogue_params["use_support"] = False
    return rogue_params


class MaaParametersMixin:
    """根据日常计划与作战配置向 MAA 添加任务。"""

    def append_maa_task(self, type, *, mall_action=None):
        if type == "StartUp":
            self.MAA.append_task(
                "StartUp",
                {"client_type": _maa_client_type(getattr(self, "device", None))},
            )
        elif type == "Fight":
            from arknights_mower.utils.config_backup import backup_lock
            from arknights_mower.utils.growth_farming import active_chip_farming_target
            from arknights_mower.utils.maa_stage_inventory import (
                SUPPLY_PRESETS,
                load_inventory_snapshot,
                maa_fight_drop_targets,
                supports_auto_supply,
            )

            with backup_lock:
                settings = self.maybe_switch_expired_activity_plan()
                conf = config.conf
                _plan = conf.maa_weekly_plan[get_server_weekday()]
                use_all_medicine = is_game_date(
                    getattr(conf, "medicine_use_all_date", None)
                )
            logger.info(
                f"现在服务器是{_plan.weekday}", extra={"log_group": "maa-integration"}
            )
            growth = active_chip_farming_target(
                _plan.weekday, settings.filter_by_availability if settings else None
            )
            if growth and growth.rules:
                stages = (
                    ["Annihilation"] if "Annihilation" in _plan.stage else []
                ) + list(growth.rules)
                plan = StagePlan(stages, growth=growth)
            else:
                plan = self.apply_maa_stage_inventory_rules(_plan.stage)

            saved_rules = (
                copy.deepcopy(conf.maa_stage_limit_rules)
                if conf.maa_stage_inventory_enable
                else []
            )
            inventory = {} if plan.limit_fallback else load_inventory_snapshot()[0]
            if not hasattr(self, "maa_inventory_tasks"):
                self.maa_inventory_tasks = {}
            auto_supply = any(
                stage in SUPPLY_PRESETS for stage in plan.stages
            ) and supports_auto_supply(self.MAA.get_version())
            for stage in plan.stages:
                rules = plan.limit_rules(stage, saved_rules)
                targets = maa_fight_drop_targets(stage, rules, inventory)
                if targets["reached"]:
                    continue
                # 低级关可能不掉落库存目标材料。绑定上限时保留原关号。
                fight_stage = (
                    stage.split("-")[0]
                    if auto_supply and stage in SUPPLY_PRESETS and not targets["bound"]
                    else stage
                )
                logger.info(
                    f"提交关卡:{fight_stage}", extra={"log_group": "maa-integration"}
                )
                params = {
                    "stage": fight_stage,
                    "medicine": _MAA_UNLIMITED_MEDICINE
                    if use_all_medicine
                    else _plan.medicine,
                    "stone": 999 if conf.maa_eat_stone else 0,
                    "times": 999,
                    "series": 0,
                    "report_to_penguin": conf.maa_report_to_penguin,
                    "client_type": _maa_client_type(getattr(self, "device", None)),
                    "penguin_id": conf.maa_penguin_id,
                    "DrGrandet": False,
                    "server": "CN",
                    "medicine_expire_days": max(0, conf.medicine_expire_days),
                    "report_to_yituliu": conf.maa_report_to_yituliu,
                    "yituliu_id": conf.maa_yituliu_id,
                }
                if targets["bound"]:
                    params.update(drops=targets["drops"])
                task_id = self.MAA.append_task("Fight", params)
                remember_maa_activity(
                    self, task_id, "Fight", "stage-plan", stage=fight_stage
                )
                if targets["bound"] and task_id:
                    self.maa_inventory_tasks[task_id] = (params, rules)
                self.stages.append(fight_stage)
                logger.info(
                    "MAA 已接受关卡:%s | task_id=%s",
                    fight_stage,
                    task_id,
                    extra={"log_group": "maa-integration"},
                )

        elif type == "Mall":
            conf = config.conf
            params = {
                "shopping": mall_action == "shopping"
                if mall_action
                else getattr(
                    conf,
                    "should_run_maa_mall",
                    getattr(conf, "maa_mall_enable", True)
                    and getattr(conf, "maa_mall_mode", "maa") == "maa",
                ),
                "buy_first": conf.maa_mall_buy.split(","),
                "blacklist": conf.maa_mall_blacklist.split(","),
                "credit_fight": not mall_action
                and conf.maa_credit_fight
                and "" not in self.stages
                and self.credit_fight is None
                and not self._maa_daily_done("credit_fight"),
                "formation_index": max(0, min(4, conf.credit_fight.squad)),
                "force_shopping_if_credit_full": conf.maa_mall_ignore_blacklist_when_full,
                "visit_friends": mall_action == "visit_friends"
                if mall_action
                else getattr(
                    conf,
                    "should_run_maa_visit_friend",
                    getattr(conf, "visit_friend_enable", False)
                    and getattr(conf, "visit_friend_mode", "maa") == "maa",
                ),
                "only_buy_discount": conf.maa_mall_only_buy_discount,
                "reserve_max_credit": conf.maa_mall_reserve_max_credit,
            }
            params["visit_friends"] = params[
                "visit_friends"
            ] and not self._maa_daily_done("visit_friends")
            task_id = self.MAA.append_task("Mall", params)
            self._remember_maa_daily_task(
                task_id,
                "Mall",
                [key for key in ("visit_friends", "credit_fight") if params[key]],
            )
        elif type == "Award":
            params = {
                "award": True,
                "mail": getattr(config.conf, "maa_mail", False),
                **{
                    key: getattr(config.conf, f"maa_{key}", False)
                    and not self._maa_daily_done(key)
                    for key in AWARD_CHECKS
                },
            }
            try:
                task_id = self.MAA.append_task("Award", params)
            except MaaCallError as error:
                if (
                    error.operation != "append_task"
                    or error.task_type != "Award"
                    or not any(params[key] for key in MONTHLY_EXCHANGES)
                ):
                    raise
                logger.warning(
                    "MAA 拒绝带凭证兑换的领取奖励任务，本次仅领取常规奖励，请更新 MAA 核心和资源",
                    extra={"log_group": "maa-integration"},
                )
                params = {k: v for k, v in params.items() if k not in MONTHLY_EXCHANGES}
                task_id = self.MAA.append_task("Award", params)
            if params["award"]:
                remember_maa_activity(self, task_id, "Award", "mission")
            self._remember_maa_daily_task(
                task_id,
                "Award",
                [key for key in AWARD_CHECKS if params.get(key)],
            )

    def append_maa_theme_task(self):
        """将主题恢复追加到当前队列，由调用者统一启动并处理停止。"""
        conf = config.conf
        if not conf.maa_restore_theme_enable or self.MAA is None:
            return
        theme = conf.maa_restore_theme.strip()
        if not theme:
            logger.warning(
                "未选择目标主题，跳过恢复主题", extra={"log_group": "maa-integration"}
            )
            return
        if config.stop_maa.is_set() or config.stop_mower.is_set():
            return
        try:
            version = self.MAA.get_version()
            try:
                supported = Version(version) >= Version("6.17.3")
            except InvalidVersion:
                supported = False
            if not supported:
                logger.warning(
                    f"恢复主题需要 MAA v6.17.3 或更高版本，当前为 {version}，跳过恢复",
                    extra={"log_group": "maa-integration"},
                )
                return
            if not self.MAA.append_task("SwitchTheme", {"themes": [theme]}):
                logger.warning(
                    "添加恢复主题任务失败，请检查 MAA 核心及配套资源版本",
                    extra={"log_group": "maa-integration"},
                )
                return
            logger.info(
                f"已将恢复游戏主题加入 MAA 任务队列：{theme}",
                extra={"log_group": "maa-integration"},
            )
        except MowerExit:
            raise
        except Exception:
            logger.exception(
                "添加恢复主题任务失败，继续原定任务",
                extra={"log_group": "maa-integration"},
            )
