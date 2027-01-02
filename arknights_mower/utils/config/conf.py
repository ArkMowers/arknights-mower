import os
import sys
from datetime import date
from pathlib import Path
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    TypeAdapter,
    field_serializer,
    field_validator,
    model_serializer,
    model_validator,
)

from arknights_mower import __rootdir__
from arknights_mower.utils.config.device_profile import (
    LEGACY_NAMES,
    DeviceProfile,
    capture_compatibility_error,
    default_adb_path,
    profile_from_legacy,
    updated_legacy_profile_fields,
)
from arknights_mower.utils.datetime import get_server_time
from arknights_mower.utils.long_task_windows import validate_long_task_windows
from arknights_mower.utils.performance import (
    PERFORMANCE_PRESETS,
    default_performance_mode,
    default_performance_profile,
)


def validate_drone_count_limit(value):
    limit = TypeAdapter(int).validate_python(value)
    return max(20, limit)


DEFAULT_LAUNCH_COMMAND = (
    "input keyevent KEYCODE_WAKEUP; "
    "wm dismiss-keyguard; "
    "am start -n {package}/{activity}"
)


def default_maa_directory():
    return "@app/MAA"


class ConfModel(BaseModel):
    # 用户没配置的字段由 pydantic 用默认值在运行时补齐，不写回配置文件。
    # validate_default=True 让带默认值的字段（如 maa_weekly_plan 的 dict 默认值）也经历一次
    # 校验、转成模型实例；配合 save_conf 的 model_dump(exclude_unset=True)，落盘的只有
    # 用户显式配置过的键，未配置的字段不写入磁盘（新字段默认值由运行时补齐）。
    model_config = ConfigDict(validate_default=True)


def _merge_model_fields(model, updates):
    data = model.model_dump()
    for name, value in updates.items():
        current = getattr(model, name, None)
        data[name] = (
            _merge_model_fields(current, value)
            if isinstance(current, BaseModel) and isinstance(value, dict)
            else value
        )
    return data


class CluePart(ConfModel):
    class CreditFightConf(ConfModel):
        direction: str = "Right"
        "部署方向"
        operator: str = "风笛"
        "使用干员"
        squad: int = 1
        "编队序号"
        x: int = 5
        "横坐标"
        y: int = 3
        "纵坐标"

    maa_credit_fight: bool = True
    "信用作战开关"
    credit_fight: CreditFightConf = Field(default_factory=CreditFightConf)
    "信用作战设置"
    enable_party: int = 1
    "线索搜集"
    leifeng_mode: int = 1
    "雷锋模式"
    clue_message_board_enable: bool = True
    "在线索流程和购物中进入会客室信息板领取信用"
    maa_mall_enable: bool = True
    "信用商店购物开关"
    maa_mall_mode: Literal["maa", "mower"] = "mower"
    "信用商店购物处理方式，旧配置统一使用 Mower"
    clue_credit_on_demand: bool = True
    "仅在 Mower 访友及购物均启用时按需领取信息板信用"
    credit_shop_by_value: bool = True
    "信用商店购物固定按性价比执行"
    credit_shop_value_threshold: float = Field(default=0.045, ge=0, allow_inf_nan=False)
    "购物性价比阈值，单位为理智/信用"
    maa_mall_blacklist: str = "加急许可,碳,碳素,家具零件"
    "黑名单"
    maa_mall_buy: str = "招聘许可,技巧概要·卷2"
    "优先购买"
    maa_mall_ignore_blacklist_when_full: bool = False
    "信用溢出时无视黑名单"
    maa_mall_only_buy_discount: bool = False
    "只购买折扣物品（仅第二轮购买）"
    maa_mall_reserve_max_credit: bool = False
    "保留最大信用点：信用点低于 300 时停止购买（仅第二轮购买）"


class EmailPart(ConfModel):
    class CustomSMTPServerConf(ConfModel):
        enable: bool = False
        "启用自定义邮箱"
        server: str = ""
        "SMTP服务器"
        encryption: str = "starttls"
        "加密方式"
        ssl_port: int = 587
        "端口号"

    mail_enable: int = 0
    "邮件提醒"
    account: str = ""
    "邮箱用户名"
    pass_code: str = ""
    "邮箱密码"
    recipient: list[str] = []
    "收件人"
    custom_smtp_server: CustomSMTPServerConf = Field(
        default_factory=CustomSMTPServerConf
    )
    "自定义邮箱"
    mail_subject: str = "[Mower通知]"
    "标题前缀"
    notification_level: str = "INFO"
    "邮件通知等级"
    mail_attach_error_screenshot: bool = False
    "画面相关的异常邮件附带截图"
    timezone_offset: int = 0
    "时差修正"


class ExtraPart(ConfModel):
    class WebViewConf(ConfModel):
        port: int = 58000
        "端口号"
        token: str = ""
        "远程连接密钥"
        scale: float = 1
        "网页缩放"
        tray: bool = True
        "托盘图标"

    class WaitingSceneConf(ConfModel):
        CONNECTING: tuple[int, int] = (1, 10)
        UNKNOWN: tuple[int, int] = (1, 10)
        LOADING: tuple[int, int] = (2, 30)
        LOGIN_LOADING: tuple[int, int] = (3, 10)
        LOGIN_MAIN_NOENTRY: tuple[int, int] = (3, 10)
        OPERATOR_ONGOING: tuple[int, int] = (10, 30)

    start_automatically: bool = False
    "启动后自动开始任务"
    webview: WebViewConf = Field(default_factory=WebViewConf)
    "GUI相关设置"
    theme: str = "light"
    "界面主题"
    screenshot_interval: int = 500
    "截图最短间隔（毫秒）"
    screenshot: float = 1
    "截图保留时长（小时），0 不保存日常截图，正数不足 5 分钟按 5 分钟保留"
    screenshot_archive_limit_mb: int = Field(default=5120, ge=0)
    "报错归档磁盘上限（MiB），0 不限制"
    waiting_scene: WaitingSceneConf = Field(default_factory=WaitingSceneConf)
    "等待时间"
    waiting_scene_network_adaptive: bool = False
    "等待场景网络自适应"


class CopilotScriptConf(ConfModel):
    id: str = Field(pattern=r"^[a-f0-9]{64}$")
    nav_name_override: str = ""
    is_raid: bool = False


class CopilotAdditionalConf(ConfModel):
    name: str = ""
    skill: int = Field(default=0, ge=0, le=3)


class CopilotConf(ConfModel):
    run_id: str = Field(default="", max_length=64)
    scripts: list[CopilotScriptConf] = Field(default_factory=list)
    formation: bool = False
    formation_index: int = Field(default=0, ge=0, le=4)
    use_sanity_potion: bool = False
    add_trust: bool = False
    ignore_requirements: bool = False
    support_unit_usage: int = Field(default=0, ge=0, le=3)
    support_unit_name: str = ""
    user_additional: list[CopilotAdditionalConf] = Field(
        default_factory=list, max_length=12
    )


class EventRerunConf(ConfModel):
    enabled: bool = False
    use_sanity_potion: bool = True


class RogueRecruitConf(ConfModel):
    name: str = ""
    use_support: bool = False


class LongTaskWindow(ConfModel):
    start: Annotated[str, Field(pattern=r"^(?:[01]?[0-9]|2[0-3]):[0-5][0-9]$")]
    end: Annotated[str, Field(pattern=r"^(?:[01]?[0-9]|2[0-3]):[0-5][0-9]$")]


class WeeklyLongTaskWindow(LongTaskWindow):
    weekdays: list[Annotated[int, Field(strict=True, ge=0, le=6)]]
    task_type: (
        Literal[
            "rogue",
            "copilot",
            "paradox",
            "sss",
            "rcl",
            "ra",
            "sf",
            "garrison",
        ]
        | None
    ) = None


class LongTaskPart(ConfModel):
    maa_long_task_extra_windows: list[LongTaskWindow] = Field(default_factory=list)
    maa_long_task_weekly_windows: list[WeeklyLongTaskWindow] | None = None

    @model_validator(mode="after")
    def validate_weekly_long_task_windows(self):
        validate_long_task_windows(
            self.maa_long_task_weekly_windows, self.maa_long_task_type
        )
        return self

    class GarrisonConf(ConfModel):
        mode: Literal["medals", "matches"] = "medals"
        match_limit: int = Field(default=1, ge=0, strict=True)
        target_wins: Literal[3, 6] = 3
        run_id: str = Field(default="", max_length=128)

        @field_validator("mode", mode="before")
        @classmethod
        def migrate_preview_engine(cls, value):
            if value == "maa_medals":
                return "medals"
            if value == "maa_score":
                return "matches"
            return value

    garrison: GarrisonConf = Field(default_factory=GarrisonConf)

    class ParadoxQueueItem(ConfModel):
        id: str = Field(pattern=r"^[a-f0-9]{64}$")

    class ParadoxConf(ConfModel):
        scripts: list["LongTaskPart.ParadoxQueueItem"] = Field(default_factory=list)
        run_id: str = Field(default="", max_length=128)

    paradox: ParadoxConf = Field(default_factory=ParadoxConf)

    class RogueConf(ConfModel):
        squad: str = ""
        "分队"
        roles: str = ""
        "职业"
        core_char_list: list[RogueRecruitConf] = Field(
            default_factory=list, max_length=3
        )
        use_foldartal: bool | None = None
        check_collapsal_paradigms: bool | None = None
        double_check_collapsal_paradigms: bool | None = None
        start_with_seed: str = ""
        blackflow_strategy: Literal[
            "", "burn", "burn_with_investment", "ending1", "ending2", "ending3"
        ] = "ending1"
        blackflow_fast_flight: bool = False
        blackflow_start_run_fast_flight: bool = False
        blackflow_start_run_id: str = Field(default="", max_length=128)
        blackflow_boss_run_id: str = Field(default="", max_length=128)
        blackflow_start_animals: list[
            Literal[
                "swaddled_cat",
                "swaddled_dog",
                "swaddled_cerberus",
                "swaddled_feathered_serpent",
            ]
        ] = Field(default_factory=list, max_length=2)
        blackflow_start_rewards: int = Field(default=0, ge=0, le=4095)
        blackflow_start_utopia: bool = False
        blackflow_start_reward_priority: list[
            Literal[
                "unnumbered_item",
                "survey_advance",
                "space_lease",
                "regression_compensation",
                "forest_ride",
                "nest_parasitism",
                "pegasus",
                "hippogriff",
                "dragon",
                "hydra",
                "bai_ze",
                "golden_crow",
            ]
        ] = Field(default_factory=list)
        collectible_mode_roles: str = ""
        collectible_mode_core_char_list: list[RogueRecruitConf] = Field(
            default_factory=list, max_length=3
        )
        core_char: str = ""
        "干员"
        use_support: bool = False
        "开局干员使用助战"
        use_nonfriend_support: bool = False
        "开局干员使用非好友助战"
        start_with_elite_two: bool = False
        "凹开局干员直升精二（仅刷开局策略下的水月/萨米主题，且开局分队为战术分队类）"
        only_start_with_elite_two: bool = False
        "只凹开局干员直升精二，不进行作战（仅在刷开局策略且已勾直升时生效）"
        collectible_mode_start_list: dict[str, bool] = Field(default_factory=dict)
        "刷开局期望的奖励（键值见协议，仅刷开局策略生效）"
        mode: int = 1
        "策略"
        refresh_trader_with_dice: bool = False
        "刷新商店（指路鳞）"
        expected_collapsal_paradigms: list[str] = [
            "目空一些",
            "睁眼瞎",
            "图像损坏",
            "一抹黑",
        ]
        "需要刷的坍缩范式"
        difficulty: int = -1
        "肉鸽难度（-1 = 不指定难度；2147483647 = 主题最高难度）"
        stop_at_final_boss: bool = False
        "第五层险路恶敌前停止；黑流树海停在编队页，尚未扣除此次移动的行动力"
        stop_at_max_level: bool = False
        "肉鸽等级刷满后停止"
        investment_enabled: bool = True
        "是否投资源石锭"
        stop_when_investment_full: bool = False
        "源石锭投资满时停止"
        investment_with_more_score: bool = False
        "投资模式启用购物、招募、进2层"
        collectible_mode_shopping: bool = False
        "烧水时是否启用购物"
        collectible_mode_squad: str = ""
        "烧水使用的分队（默认与 squad 同步）"
        monthly_squad_auto_iterate: bool = False
        "月度小队自动切换（仅策略 6 生效）"
        monthly_squad_check_comms: bool = False
        "将月度小队通信也作为切换依据（需勾选月度小队自动切换）"
        deep_exploration_auto_iterate: bool = False
        "深入调查自动切换（仅策略 7 生效）"
        first_floor_foldartal: str = ""
        "凹第一层远见板子（板子名，非空才生效，仅萨米刷开局）"
        start_foldartal_list: list[str] = Field(default_factory=list)
        "凹开局板子列表（最多 3 个，仅萨米刷开局且生活至上分队）"
        blackflow_cultivation_target: str = "swaddled_cat"
        "刷襁褓动物目标品种（swaddled_cat/swaddled_feathered_serpent/swaddled_dog/swaddled_cerberus）"
        find_playtime_target: int = 1
        "目标常乐节点子类型（1=令/2=黍/3=年，仅界园刷常乐节点）"

        @model_validator(mode="after")
        def validate_blackflow_start(self):
            if self.blackflow_start_animals.count("swaddled_feathered_serpent") > 1:
                raise ValueError("准备局最多要求一只襁褓羽蛇")
            priority = self.blackflow_start_reward_priority
            if len(priority) != len(set(priority)):
                raise ValueError("开局奖励优先级不能重复")
            if self.mode == 30003 and self.blackflow_start_utopia:
                if not priority:
                    raise ValueError("凹第一层实托邦需要选择奖励优先级")
                if 0 <= self.difficulty < 6:
                    raise ValueError("第一层实托邦需要难度 6 及以上")
            return self

    class SSSQueueItem(ConfModel):
        id: str = Field(pattern=r"^[a-f0-9]{64}$")
        type: Literal[1, 2] = 1
        ec: Literal[1, 2, 3] = 1
        times: int = Field(default=1, ge=1, le=9999, strict=True)

    class SSSConf(ConfModel):
        scripts: list["LongTaskPart.SSSQueueItem"] = Field(default_factory=list)
        run_id: str = Field(default="", max_length=128)
        type: int = 1
        "关卡"
        ec: int = 1
        "导能单元"

    class ReclamationAlgorithmConf(ConfModel):
        timeout: int = 30
        "生息演算和隐秘战线的超时时间"

    class SecretFrontConf(ConfModel):
        target: str = "结局A"
        "隐秘战线结局"

    class RclConf(ConfModel):
        clear_store: bool = False
        mode: int = 0
        "模式（0=Tales无存档/1=Tales有存档/16=RA1/32=RA15/48=RA4）"
        tools_to_craft: list[str] = ["荧光棒"]
        "自动制造的物品（仅Tales有效）"
        increment_mode: int = 0
        "点击类型（0=连点/1=长按，仅Tales有效）"
        num_craft_batches: int = 16
        "单次最大制造轮数（仅Tales有效）"

    class SignInConf(ConfModel):
        enable: bool = True
        "签到活动开关"

    copilot: CopilotConf = Field(default_factory=CopilotConf)

    maa_rg_enable: int = 0
    "大型任务"
    maa_long_task_type: str = "rogue"
    "大型任务类型"
    maa_rg_sleep_max: str = "0:00"
    "开始时间"
    maa_rg_sleep_min: str = "0:00"
    "停止时间"
    maa_rg_theme: str = "Mizuki"
    "肉鸽主题"
    maa_rcl_theme: str = "Tales"
    "生息演算主题（Tales/Fire/RelaunchAnchor）"
    rcl: RclConf = Field(default_factory=RclConf)
    "生息演算设置"
    rogue: RogueConf = Field(default_factory=RogueConf)
    "肉鸽设置"

    @model_validator(mode="before")
    @classmethod
    def migrate_blackflow_strategy(cls, value):
        if not isinstance(value, dict) or value.get("maa_rg_theme") != "BlackFlow":
            return value
        rogue = value.get("rogue")
        if not isinstance(rogue, dict) or rogue.get("mode", 1) != 0:
            return value
        strategy = rogue.get("blackflow_strategy")
        if not isinstance(strategy, str) or strategy not in (
            "",
            "burn",
            "burn_with_investment",
            "ending2",
            "ending3",
        ):
            return value
        rogue = dict(rogue, blackflow_strategy="ending1")
        if strategy in ("burn", "burn_with_investment"):
            rogue["blackflow_fast_flight"] = True
            rogue["investment_enabled"] = strategy == "burn_with_investment"
        return dict(value, rogue=rogue)

    sss: SSSConf = Field(default_factory=SSSConf)
    "保全设置"
    reclamation_algorithm: ReclamationAlgorithmConf = Field(
        default_factory=ReclamationAlgorithmConf
    )
    "生息演算"
    secret_front: SecretFrontConf = Field(default_factory=SecretFrontConf)
    "隐秘战线结局"
    sign_in: SignInConf = Field(default_factory=SignInConf)
    "签到活动"

    class ResourceUpdateConf(ConfModel):
        enable: bool = False
        "资源更新检查开关（默认关）"
        auto_update: bool = False
        "发现资源包更新时自动安装"

        @model_validator(mode="after")
        def auto_update_requires_check(self):
            if self.auto_update:
                self.enable = True
            return self

    resource_update: ResourceUpdateConf = Field(default_factory=ResourceUpdateConf)
    "资源更新"


class MaaPart(ConfModel):
    class EventShopConf(ConfModel):
        enable: bool = False
        blacklist: list[Annotated[str, Field(min_length=1, max_length=128)]] = Field(
            default_factory=lambda: ["数据增补条", "数据增补仪", "家具零件"],
            max_length=64,
        )
        rerun_blacklist: list[
            Annotated[str, Field(pattern=r"^act[0-9]+sre$", max_length=32)]
        ] = Field(default_factory=list, max_length=128)
        switch_source: str = Field(default="", max_length=256)

    maa_event_shop: EventShopConf = Field(default_factory=EventShopConf)

    maa_path: str = Field(default_factory=default_maa_directory)
    maa_mirrorchyan_token: str = ""
    "Mirror酱下载 Token"
    maa_update_channel: str = "stable"
    "MAA 版本通道：stable 正式版，beta 公测版"
    maa_auto_check_update: bool = False
    "进入 MAA 设置页后自动检查 MAA 本体更新"
    maa_auto_update: bool = False
    "检查发现 MAA 本体新版本时自动更新"
    maa_resource_auto_check_update: bool = False
    "进入 MAA 设置页后自动检查 MAA 资源更新"
    maa_resource_auto_update: bool = False
    "检查发现 MAA 资源新版本时自动更新"

    @model_validator(mode="before")
    @classmethod
    def migrate_maa_update_policy(cls, values):
        if (
            isinstance(values, dict)
            and "maa_auto_check_update" in values
            and "maa_resource_auto_check_update" not in values
        ):
            values = dict(values)
            values["maa_resource_auto_check_update"] = values.get(
                "maa_auto_check_update", False
            )
        return values

    @model_validator(mode="after")
    def maa_install_requires_check(self):
        if self.maa_auto_update:
            self.maa_auto_check_update = True
        if self.maa_resource_auto_update:
            self.maa_resource_auto_check_update = True
        return self

    maa_conn_preset: str = Field(
        default_factory=lambda: "CompatMac" if sys.platform == "darwin" else "General"
    )
    maa_touch_option: str = "maatouch"
    maa_restore_theme_enable: bool = False
    "MAA 任务结束后恢复游戏主界面主题，需要 MAA v6.17.3 或更高版本"
    maa_restore_theme: str = ""
    "要恢复的游戏主题名称"


class RecruitPart(ConfModel):
    recruit_enable: bool = True
    "公招开关"
    recruit_robot: bool = True
    "保留支援机械标签"
    recruit_auto_robot: bool = False
    "自动招募未满潜支援机械"
    recruitment_permit: int = 30
    "三星招募阈值"
    recruit_gap: float = 9
    "启动间隔"
    recruit_auto_5: int = 1
    "五星招募策略，1自动，2手动"
    recruit_auto_only5: bool = False
    "五星词条组合唯一时自动选择"


class MaaStageLimitItem(ConfModel):
    item_id: str = ""
    item_name: str = ""
    limit: int = 0


class MaaStageLimitRule(ConfModel):
    stage: str = ""
    operator: str = "and"
    enabled: bool = True
    items: list[MaaStageLimitItem] = []


class MaaStageRatioMember(ConfModel):
    stage: str = ""
    item_id: str = ""
    item_name: str = ""
    ratio: float = 0


class MaaStageRatioRule(ConfModel):
    name: str = ""
    enabled: bool = True
    members: list[MaaStageRatioMember] = []
    activity_binding: bool | None = None


def _unexpired_medicine_date(value: str | None) -> str | None:
    if value is not None and value < get_server_time().date().isoformat():
        return None
    return value


class RegularTaskPart(ConfModel):
    class MaaDailyPlan(BaseModel):
        medicine: int = 0
        sanity_threshold: int = 0
        stage: list[str]
        weekday: str

    check_mail_enable: bool = True
    "领取邮件奖励"
    mail_skip_clear_read: bool = True
    "领取邮件后跳过清除已读邮件"
    event_sign_in_enable: bool = False
    "活动签到"
    maa_enable: bool = True
    "日常任务（兼容旧字段）"
    event_rerun: EventRerunConf = Field(default_factory=EventRerunConf)
    stage_plan_enable: bool = True
    "刷理智周计划开关"
    stage_plan_runner: Literal["maa", "mower"] = "maa"
    "刷理智周计划执行方式：maa / mower"
    maa_gap: float = 3
    "日常任务间隔"
    medicine_expire_days: int = 0
    "自动使用将要过期的理智药（剩余天数，0 表示不使用）"
    medicine_use_all_date: str | None = None
    "允许使用全部理智药的游戏日"
    ap_fallback: int = 0
    "关卡体力消耗默认值（数据中找不到关卡时的兜底，0 表示不启用）"
    maa_eat_stone: bool = False
    "无限吃源石"
    maa_report_to_yituliu: bool = False
    "向一图流上报掉落数据"
    maa_yituliu_id: str = ""
    "一图流上报 id（仅在开启上报时有效）"
    maa_report_to_penguin: bool = False
    "向企鹅物流上报掉落数据"
    maa_penguin_id: str = ""
    "企鹅物流上报 id（仅在开启上报时有效）"
    maa_weekly_plan: list[MaaDailyPlan] = [
        {"medicine": 0, "sanity_threshold": 0, "stage": [""], "weekday": "周一"},
        {"medicine": 0, "sanity_threshold": 0, "stage": [""], "weekday": "周二"},
        {"medicine": 0, "sanity_threshold": 0, "stage": [""], "weekday": "周三"},
        {"medicine": 0, "sanity_threshold": 0, "stage": [""], "weekday": "周四"},
        {"medicine": 0, "sanity_threshold": 0, "stage": [""], "weekday": "周五"},
        {"medicine": 0, "sanity_threshold": 0, "stage": [""], "weekday": "周六"},
        {"medicine": 0, "sanity_threshold": 0, "stage": [""], "weekday": "周日"},
    ]
    "周计划"
    maa_stage_inventory_enable: bool = False
    "按库存上限与比例选择刷理智关卡"
    maa_stage_limit_rules: list[MaaStageLimitRule] = []
    "每个关卡的物品库存上限规则"
    maa_stage_ratio_rules: list[MaaStageRatioRule] = []
    "多关卡物品库存比例规则"
    maa_depot_enable: bool = False
    "仓库物品混合读取"
    depot_history_limit: int = 3000
    "仓库页历史条数：趋势、环比与快照对比最多用多少次扫描记录"
    depot_history_keep: int = 0
    "仓库历史保留条数：扫描记录最多留多少条，超出的从最早的删起，0 表示一直留着"
    visit_friend_enable: bool = True
    "访问好友"
    visit_friend_mode: str = "mower"
    "访问好友处理方式，旧配置统一使用 Mower"
    report_enable: bool = True
    "读取基报"
    trust_rotation_enable: bool = False
    "日常窗口检查基建副手与活动室信赖"
    trust_rotation_prefer_low: bool = False
    "优先选择低于信赖阈值的干员"
    trust_rotation_threshold: int = Field(default=100, ge=1, le=200)
    "优先信赖阈值（百分比）"
    trust_rotation_interval: float = Field(default=24, ge=1, le=168)
    "信赖检查间隔（小时）"

    @field_validator("medicine_use_all_date")
    @classmethod
    def validate_medicine_use_all_date(cls, value: str | None) -> str | None:
        if value is not None and date.fromisoformat(value).isoformat() != value:
            raise ValueError("日期格式须为 YYYY-MM-DD")
        return _unexpired_medicine_date(value)

    @field_serializer("medicine_use_all_date")
    def serialize_medicine_use_all_date(self, value: str | None) -> str | None:
        return _unexpired_medicine_date(value)


class WorkShopItem(ConfModel):
    item_names: list[str] = []
    "材料名称"
    children_lower_limit: int = 20
    "子项下限"
    self_upper_limit: int = 30
    "自己上限"
    material_rarities: list[Literal[2, 3, 4, 5]] = Field(default_factory=list)
    "整档选择的精英材料稀有度"

    @model_serializer(mode="wrap")
    def serialize_workshop_item(self, handler):
        data = handler(self)
        if not data.get("material_rarities"):
            data.pop("material_rarities", None)
        return data


class WorkshopDeerFodderItem(WorkShopItem):
    material_rarities: list[Literal[2, 3]] = Field(default_factory=list)
    children_lower_limit: int = Field(default=20, ge=0, le=999999)
    self_upper_limit: int = Field(default=0, ge=0, le=999999)


class RIICPart(ConfModel):
    right_side_room_order: list[Literal["contact", "train", "recycle"]] = Field(
        default_factory=lambda: ["contact", "train", "recycle"],
        min_length=3,
        max_length=3,
    )
    "右侧第二至四层的设施顺序，仅保存在本机配置"

    @model_validator(mode="before")
    @classmethod
    def migrate_right_side_room_order(cls, data):
        if isinstance(data, dict) and "swap_contact_train" in data:
            data = data.copy()
            swapped = data.pop("swap_contact_train")
            data.setdefault(
                "right_side_room_order",
                ["train", "contact", "recycle"]
                if swapped
                else ["contact", "train", "recycle"],
            )
        return data

    @field_validator("right_side_room_order")
    @classmethod
    def validate_right_side_room_order(cls, value):
        if len(set(value)) != 3:
            raise ValueError("办公室、训练室和回收站必须各出现一次")
        return value

    class RunOrderGrandetModeConf(ConfModel):
        enable: bool = True
        "葛朗台跑单开关"
        buffer_time: int = 15
        "缓冲时间"
        back_to_index: bool = False
        "跑单前返回基建首页"

    class ProductSwitchingConf(ConfModel):
        enable: bool = False
        "自动切换产物与订单，并读取相关设施状态"
        max_drones_per_switch: int = Field(default=0, ge=0, le=200)
        "单次切换产物最多使用的无人机数量；0 表示不限制"
        grandet_mode: bool = True
        "仅使用不会超过损耗容限的无人机，余下时间自然等待"
        use_drones_when_leaving_orirock: bool = True
        "切出源石碎片时允许使用无人机完成当前一份"
        direct_when_drones_insufficient: bool = False
        "无人机不足时取消当前份制造进度并直接切换产物"
        drone_loss_seconds: int = Field(default=30, ge=0, le=180)
        "允许额外一架无人机浪费的加速秒数"
        waiting_seconds: int = Field(default=2, ge=0, le=60)
        "制造计划取消确认前的缓冲时间"

    class WorkShopSetting(ConfModel):
        items: list[WorkShopItem] = []
        "材料列表"
        operator: str = ""
        "干员"
        enabled: bool = True
        "启用"
        source: Literal["manual", "mastery", "stockpile"] = "manual"
        "配置来源；旧配置按手动配置保留"

    performance_mode: Literal["auto", "xhigh", "high", "medium", "low"] = Field(
        default_factory=default_performance_mode
    )
    "选人策略：自动 / 极高 / 高 / 中 / 低；时间参数独立设置"
    selection_poll_interval: float = Field(
        default_factory=lambda: default_performance_profile().poll_interval,
        ge=0.1,
        le=2,
    )
    "选人界面稳定帧采样间隔（秒）"
    selection_transition_timeout: float = Field(default=2.5, ge=1, le=20)
    "基建操作反馈超时（秒）"
    low_frame_rate_mode: bool = False
    "旧版低帧率适配兼容字段；档位决定实际选人策略"
    drone_count_limit: int = 100
    "无人机使用阈值"

    @field_validator("drone_count_limit")
    @classmethod
    def normalize_drone_count_limit(cls, value):
        return validate_drone_count_limit(value)

    drone_room: str = ""
    "无人机使用房间"
    drone_interval: float = 3
    "无人机加速间隔"
    free_blacklist: str = ""
    "宿舍黑名单"
    run_order_delay: float = Field(
        default_factory=lambda: default_performance_profile().run_order_delay
    )
    "跑单前置延时"
    run_order_network_adaptive: bool = False
    "跑单网络自适应"
    resting_threshold: float = Field(default=0.65, ge=0.35, le=1, allow_inf_nan=False)
    "心情阈值"
    group_resting_thresholds: dict[
        Annotated[str, Field(min_length=1, pattern=r"\S")],
        Annotated[float, Field(ge=0.35, le=1, allow_inf_nan=False)],
    ] = Field(default_factory=dict)
    "各绑组心情阈值；未设置的组沿用全局值"
    version_update_resting_threshold: float = Field(default=0.8, ge=0, le=1)
    "版本维护心情阈值"
    version_update_threshold_advance_hours: float = Field(default=12, ge=0, le=168)
    "版本维护心情阈值提前启用时长（小时）"
    run_order_grandet_mode: RunOrderGrandetModeConf = Field(
        default_factory=RunOrderGrandetModeConf
    )
    "葛朗台跑单"

    @model_validator(mode="before")
    @classmethod
    def migrate_performance_mode(cls, data):
        if not isinstance(data, dict):
            return data
        data = dict(data)
        if data.get("performance_mode") == "ultra":
            data["performance_mode"] = "xhigh"
        if data.get("performance_mode") == "custom":
            if "low_frame_rate_mode" in data:
                data["performance_mode"] = (
                    "medium" if data["low_frame_rate_mode"] else "high"
                )
            else:
                data["performance_mode"] = default_performance_mode()
        mode = data.get("performance_mode")
        if mode in PERFORMANCE_PRESETS:
            data["low_frame_rate_mode"] = PERFORMANCE_PRESETS[mode].low_frame_rate
        return data

    product_switching: ProductSwitchingConf = Field(
        default_factory=ProductSwitchingConf
    )
    "葛朗台切产物与订单"

    free_room: bool = False
    "宿舍不养闲人模式"
    dorm_isolation: list[list[str]] = Field(default_factory=list)
    "宿舍隔离分组；在原有分床优先级下尽量分散同组干员"

    @field_validator("dorm_isolation")
    @classmethod
    def validate_dorm_isolation(cls, groups):
        for group in groups:
            if any(not name.strip() or name in {"Free", "Current"} for name in group):
                raise ValueError("宿舍隔离分组只能填写干员姓名")
            if len(group) != len(set(group)):
                raise ValueError("宿舍隔离分组内不能重复填写干员")
        return groups

    test_mood_calculation: bool = False
    "使用共用技能规则计算心情，并预测调控普通基建轮班"
    group_rest_in_full_on_mood_gap: bool = True
    "组内高优先干员预计恢复时间差过大时，等待整组回满"
    group_mood_gap_threshold_minutes: int | None = Field(default=None, ge=1, le=1440)
    "组内预计恢复时间差阈值（分钟）；未设置时两电90，其余60"
    group_mood_gap_max_extra_wait_hours: float = Field(default=0, ge=0, le=24)
    "组内恢复时间差过大时最多额外等待的小时数；0 表示不限时"
    group_mood_gap_exclusions: list[str] = Field(default_factory=list)
    "不因组内恢复时间差延后回班的组名"

    @field_validator("group_mood_gap_exclusions")
    @classmethod
    def validate_group_mood_gap_exclusions(cls, groups):
        if any(not group.strip() for group in groups):
            raise ValueError("延后回班排除组的组名不能为空")
        return list(dict.fromkeys(groups))

    fia_fool: bool = True
    "菲亚防呆"
    fia_threshold: float = 0.9
    "菲亚阈值"
    automatic_rescue_enable: bool = False
    "初始化确认原生轮休无法周转时，使用用户救急主表"

    rescue_threshold: float = 0.75
    "急救阈值"
    favorite: str = ""
    "替换组心情监视"
    workshop_settings: list[WorkShopSetting] = []
    "工作室设置"
    workshop_manual_backup: list[WorkShopSetting] | None = None
    "独立保存、可编辑的手动加工表单；None 表示尚未初始化"
    workshop_auto_active: bool = False
    "自动合成是否正在接管运行配置"
    growth_crafting_order: list[str] = Field(default_factory=list)
    "养成项目的合成顺序；空列表按专精计划优先，训练中的计划固定在前"
    workshop_manual_revision: int = 0
    "手动表单版本，与自动运行配置版本独立"

    @model_validator(mode="before")
    @classmethod
    def migrate_workshop_active(cls, data):
        if (
            isinstance(data, dict)
            and "workshop_auto_active" not in data
            and data.get("workshop_manual_backup") is not None
        ):
            data = dict(data)
            data["workshop_auto_active"] = True
        return data

    workshop_preset_migrated: bool = False
    "旧版手动保存的加工配置是否已接续"
    workshop_generation: int = 0
    "加工配置接管版本，防止旧页面和旧任务覆盖恢复后的配置"
    workshop_deer_fodder: list[WorkshopDeerFodderItem] = [
        {
            "item_names": ["碳素", "碳素组", "家具零件_碳素组"],
            "children_lower_limit": 20,
            "self_upper_limit": 0,
        }
    ]
    "九色鹿垫刀素材，独立于自动生成的配置"
    workshop_min_bonus: int = Field(default=80, ge=0, le=1000)
    "加工站一键设置的副产品概率加成下限（百分比）"
    workshop_protect_t2_device_rock: bool = False
    "禁止加工消耗装置、固源岩（仅 T2），材料预算也排除对应合成配方"
    workshop_t1_reserve: int = Field(default=100, ge=0, le=999999)
    "加工时保留的 T1 精英材料数量"
    workshop_t2_reserve: int = Field(default=100, ge=0, le=999999)
    "加工时保留的 T2 精英材料数量"
    t5_operators: list[str] = ["年"]
    "自动专精 T5 加工干员"
    book_operators: list[str] = ["司霆惊蛰"]
    "自动专精 技巧概要加工干员"
    fodder_operators: list[str] = ["九色鹿"]
    "自动专精 非 T5 材料加工干员"
    merge_interval: float = 10
    "不养闲人合并间隔"
    assistant_follows_schedule: bool = False
    "协助位跟随排班（专精时协助位不固定，由排班系统管理）"
    enable_crafting: bool = True
    "自动合成养成材料；关闭时同时禁用自动专精和 MAA 干员培养"
    enable_mastery: bool = True
    "自动专精开关：关闭时禁用全部训练室动作、通知和守卫，不影响自动合成"
    maa_growth_enable: bool = False
    "MAA 干员培养：成品材料齐全时执行精英化及基础技能升级"

    @model_validator(mode="before")
    @classmethod
    def migrate_growth_automation(cls, data):
        if (
            isinstance(data, dict)
            and "enable_crafting" not in data
            and "enable_mastery" in data
        ):
            data = {**data, "enable_crafting": data["enable_mastery"]}
        return data

    @property
    def mastery_enabled(self) -> bool:
        return self.enable_crafting and self.enable_mastery

    @property
    def maa_growth_enabled(self) -> bool:
        return self.enable_crafting and self.maa_growth_enable

    mastery_consecutive_skills: bool = False
    "同干员技能接续训练"
    save_mastery_screenshots: bool = False
    "保存专精收取期间的截图"

    # 中枢加成（0/5）与换人缓冲时间已迁到路线配置全局设置行（见 mastery-route.json），
    # 不再存 conf


class SimulatorPart(ConfModel):
    device: DeviceProfile = Field(default_factory=DeviceProfile)
    "稳定设备配置，字段集为投影视图"

    class SimulatorConf(ConfModel):
        name: str = ""
        "名称"
        index: str | int = "-1"
        "多开编号"
        simulator_folder: str = ""
        "文件夹"
        wait_time: int = 30
        "启动时间"
        hotkey: str = ""
        "老板键"
        hotkey_delay: float = 3.0
        "老板键延迟"

    class CustomScreenshotConf(ConfModel):
        command: str = "adb exec-out screencap -p"
        "截图命令"
        enable: bool = False
        "是否启用自定义截图"

    class TapToLaunchGameConf(ConfModel):
        enable: bool = False
        "点击屏幕启动游戏"
        mode: str | None = None
        "启动游戏方式"
        x: int = 0
        "横坐标"
        y: int = 0
        "纵坐标"
        command: str = DEFAULT_LAUNCH_COMMAND
        "自定义启动命令"

        @model_validator(mode="after")
        def normalize_mode(self):
            if self.mode not in {"adb", "tap", "custom"}:
                self.mode = "tap" if self.enable else "adb"
            self.enable = self.mode == "tap"
            if not self.command:
                self.command = DEFAULT_LAUNCH_COMMAND
            return self

    class DroidCastConf(ConfModel):
        enable: bool = True
        "使用DroidCast截图"
        rotate: bool = False
        "将截图旋转180度"

    adb: str = "127.0.0.1:16384"
    "ADB连接地址"
    simulator: SimulatorConf = Field(default_factory=SimulatorConf)
    "模拟器"
    maa_adb_path: str = Field(default_factory=default_adb_path)
    "ADB路径"
    close_simulator_when_idle: bool = False
    "任务结束后关闭游戏"
    package_type: int = 1
    "游戏服务器"
    custom_screenshot: CustomScreenshotConf = Field(
        default_factory=CustomScreenshotConf
    )
    "自定义截图"
    tap_to_launch_game: TapToLaunchGameConf = Field(default_factory=TapToLaunchGameConf)
    "点击屏幕启动游戏"
    exit_game_when_idle: bool = False
    "任务结束后退出游戏"
    return_home_when_idle: bool = False
    "任务结束后返回设备桌面"
    close_simulator_when_idle: bool = False
    "任务结束后关闭模拟器"
    fix_mumu12_adb_disconnect: bool = False
    "关闭MuMu模拟器12时断开该实例的adb连接"
    touch_method: str = "scrcpy"
    "触控模式"
    droidcast: DroidCastConf = Field(default_factory=DroidCastConf)
    "DroidCast截图设置"
    mumu12IPC: bool = False
    "MuMu12IPC截图设置"


class SKLandPart(ConfModel):
    class SKLandAccount(BaseModel):
        account: str = ""
        "账号"
        password: str = ""
        "密码"
        cultivate_select: bool = True
        "服务器"
        arknights_isCheck: bool = True
        "明日方舟签到"
        endfield_isCheck: bool = True
        "终末地签到"
        sign_in_official: bool = False
        "官服签到"
        sign_in_bilibili: bool = False
        "B服签到"
        sign_in_endfield_official: bool = False
        "终末地官服签到"
        sign_in_endfield_bilibili: bool = False
        "终末地b服签到"

    skland_enable: bool = False
    "森空岛签到"
    skland_info: list[SKLandAccount] = []
    "森空岛账号"


class AIAgentPart(ConfModel):
    ai_assistant_enabled: StrictBool | None = None
    "多开管理器保存的助手授权；未设置时采用启动模式默认值"

    def assistant_enabled_for_launch(self, *, managed: bool) -> bool:
        return not managed or self.ai_assistant_enabled is True

    ai_type: str = ""
    "名称"
    ai_key: str = ""
    "DeepSeek 密钥"
    ai_custom_key: str = ""
    "自定义接口密钥"
    ai_base_url: str = ""
    "自定义 OpenAI 兼容接口地址"
    ai_api_protocol: Literal["auto", "chat-completions", "responses"] = "auto"
    "自定义模型 API 协议"
    ai_model: str = ""
    "自定义模型名称"
    ai_deepseek_model: str = "deepseek-flash"
    "DeepSeek 模型 ID"
    ai_context_tokens: int = Field(default=256000, ge=8192, le=4000000, strict=True)
    "自定义模型上下文长度，单位 token"
    ai_deepseek_context_tokens: int = Field(
        default=1000000, ge=8192, le=4000000, strict=True
    )
    "DeepSeek 上下文长度，单位 token"

    @property
    def resolved_ai_context_tokens(self) -> int:
        return (
            self.ai_deepseek_context_tokens
            if self.ai_type == "deepseek"
            else self.ai_context_tokens
        )

    @model_validator(mode="before")
    @classmethod
    def migrate_deepseek_selection(cls, data):
        if isinstance(data, dict) and data.get("ai_type") in (
            "deepseek-v4-flash",
            "deepseek-flash",
            "deepseek-v4-pro",
        ):
            model = data["ai_type"]
            data = {
                **data,
                "ai_type": "deepseek",
                "ai_deepseek_model": (
                    "deepseek-flash" if model == "deepseek-v4-flash" else model
                ),
            }
        return data

    @property
    def resolved_ai_key(self) -> str:
        # A legacy Deepseek fallback key must never be sent to a custom endpoint.
        if self.ai_type in {"custom-local", "custom-online"}:
            return self.ai_custom_key.strip()
        if self.ai_key:
            return self.ai_key
        token_path = Path(__rootdir__).parent / "token.txt"
        if token_path.exists():
            return token_path.read_text(encoding="utf-8").strip()
        return ""


class MaaRewardPart(ConfModel):
    maa_mail: bool = False
    "领取所有邮件奖励"
    maa_recruit: bool = False
    "进行限定池赠送的每日免费单抽"
    maa_orundum: bool = False
    "领取幸运墙的每日合成玉奖励"
    maa_mining: bool = False
    "领取限时开采许可的每日合成玉奖励"
    maa_signinevent: bool = False
    "领取限时签到活动奖励（常见横向版型）"
    maa_specialaccess: bool = False
    "领取赠送月卡奖励"
    maa_green_ticket_floor1: StrictBool = False
    "绿票兑换第一层全部商品"
    maa_green_ticket_floor2_headhunting_permit: StrictBool = False
    "绿票兑换第二层寻访凭证"
    maa_green_ticket_floor2_recruitment_permit: StrictBool = False
    "绿票兑换第二层招聘许可"
    maa_yellow_ticket_headhunting_permit: StrictBool = False
    "黄票兑换寻访凭证"
    maa_yellow_ticket_module_data_block: StrictBool = False
    "黄票兑换模组数据块"
    maa_red_ticket_module_data_block: StrictBool = False
    "红票兑换模组数据块"


def has_maa_award_tasks(conf) -> bool:
    return any(getattr(conf, key, False) for key in MaaRewardPart.model_fields)


# 旧配置文件及旧前端提交的字段在校验层统一迁移；新旧并存时以新键为准。
_LEGACY_KEY_MIGRATIONS = {
    "hot_update": "resource_update",
}


class Conf(
    CluePart,
    EmailPart,
    ExtraPart,
    LongTaskPart,
    MaaPart,
    RecruitPart,
    RegularTaskPart,
    RIICPart,
    SimulatorPart,
    SKLandPart,
    MaaRewardPart,
    AIAgentPart,
):
    extra_settings_visible: StrictBool = False
    "多开管理器启动的实例是否允许使用更新与维护设置"

    @model_validator(mode="before")
    @classmethod
    def merge_update_permission(cls, data):
        if not isinstance(data, dict) or "updates_enabled" not in data:
            return data
        data = dict(data)
        legacy = data.pop("updates_enabled")
        if type(legacy) is not bool:
            raise ValueError("旧版允许更新开关必须是布尔值")
        if (
            "extra_settings_visible" in data
            and type(data["extra_settings_visible"]) is not bool
        ):
            raise ValueError("更新与维护开关必须是布尔值")
        data["extra_settings_visible"] = legacy
        return data

    @property
    def updates_enabled(self) -> bool:
        return self.extra_settings_visible

    def updates_enabled_for_launch(self, *, managed: bool) -> bool:
        return not managed or self.extra_settings_visible

    @model_validator(mode="after")
    def migrate_device_profile(self):
        if "device" not in self.model_fields_set:
            # A read must not mark default fields as explicitly saved or write disk.
            object.__setattr__(self, "device", profile_from_legacy(self.model_dump()))
        else:
            self.sync_legacy_device_fields()
        return self

    def sync_legacy_device_fields(self):
        """Keep old Device readers and downgrade saves on the selected backends."""
        profile = self.device
        if profile.preset_id in LEGACY_NAMES:
            self.simulator.name = LEGACY_NAMES[profile.preset_id][0]
        elif profile.preset_id != "manual.other":
            self.simulator.name = ""
        self.simulator.simulator_folder = profile.installation_path
        self.simulator.index = profile.instance_id
        # A stored profile that predates these two fields still carries its value in
        # the legacy keys, so adopt it once. Afterwards the profile owns the field:
        # an explicitly cleared boss key stays empty instead of being refilled from
        # the legacy copy. Legacy form submissions are merged into the profile by
        # ``updated`` before this runs, so nothing else is lost.
        if "simulator_hotkey" not in profile.model_fields_set and self.simulator.hotkey:
            profile.simulator_hotkey = self.simulator.hotkey
        if (
            "simulator_hotkey_delay" not in profile.model_fields_set
            and self.simulator.hotkey_delay != 3.0
        ):
            profile.simulator_hotkey_delay = self.simulator.hotkey_delay
        self.simulator.hotkey = profile.simulator_hotkey
        self.simulator.hotkey_delay = profile.simulator_hotkey_delay
        self.maa_adb_path = profile.adb_path
        self.adb = profile.last_serial
        self.package_type = (
            1 if profile.game_package == "com.hypergryph.arknights" else 2
        )
        self.mumu12IPC = profile.screenshot_backend == "mumu_ipc"
        self.droidcast.enable = profile.screenshot_backend == "droidcast"
        self.custom_screenshot.enable = profile.screenshot_backend == "custom"
        self.touch_method = (
            "maatouch" if profile.touch_backend == "maatouch" else "scrcpy"
        )
        # Nested mutations alone do not mark a default parent as set in Pydantic.
        self.model_fields_set.update(
            {"device", "simulator", "droidcast", "custom_screenshot"}
        )

    def set_device_endpoint(self, serial: str):
        """A legacy discovery adapter refreshes the endpoint of the current profile."""
        self.device.last_serial = serial
        self.adb = serial

    def updated(self, updates: dict) -> "Conf":
        """Validate a partial or legacy full form against the current Conf."""
        data = _merge_model_fields(self, updates)
        if os.environ.get("MOWER_ANDROID") == "1":
            return type(self)(**data)
        explicit_profile = updates.get("device", {})
        if not isinstance(explicit_profile, dict):
            return type(self)(**data)  # Produce the ordinary model validation error.
        profile = self.device.model_dump()
        legacy_fields = updated_legacy_profile_fields(updates)
        if legacy_fields:
            legacy_data = {key: value for key, value in data.items() if key != "device"}
            legacy_profile = type(self)(**legacy_data).device.model_dump()
            for key in legacy_fields:
                profile[key] = legacy_profile[key]
        profile.update(explicit_profile)
        identity_fields = (
            "preset_id",
            "installation_path",
            "manager_path",
            "config_path",
            "instance_id",
        )
        identity_changed = any(
            profile[key] != getattr(self.device, key)
            for key in (*identity_fields, "instance_name")
        )
        if identity_changed:
            profile["mumu_app_index"] = explicit_profile.get("mumu_app_index")
            profile["mumu_manual_serial"] = ""
            profile["mumu_created_timestamp"] = (
                explicit_profile.get(
                    "mumu_created_timestamp", self.device.mumu_created_timestamp
                )
                if profile["preset_id"] == "windows.mumu12"
                else ""
            )
        elif profile["mumu_manual_serial"] and self.device.mumu_created_timestamp:
            profile["mumu_created_timestamp"] = self.device.mumu_created_timestamp
        profile = DeviceProfile.model_validate(profile).model_dump()
        if reason := capture_compatibility_error(
            profile["preset_id"], profile["screenshot_backend"]
        ):
            raise ValueError(reason)
        if "config_path" not in explicit_profile and any(
            profile[key] != getattr(self.device, key)
            for key in ("preset_id", "installation_path", "manager_path")
        ):
            profile["config_path"] = ""
        if any(profile[key] != getattr(self.device, key) for key in identity_fields):
            # A full legacy form may explicitly submit a new endpoint together
            # with its binding. Never carry the previous endpoint into a new one.
            if profile["last_serial"] == self.device.last_serial:
                profile["last_serial"] = ""
            if "instance_name" not in explicit_profile:
                profile["instance_name"] = ""
            for key in ("instance_uuid", "topology_fingerprint"):
                if key not in explicit_profile:
                    profile[key] = ""
        if (
            any(
                profile[key] != getattr(self.device, key)
                for key in ("mumu_manual_serial", "mumu_created_timestamp")
            )
            and profile["last_serial"] == self.device.last_serial
        ):
            profile["last_serial"] = ""
        if profile["preset_id"] != self.device.preset_id:
            if "manager_path" not in explicit_profile:
                profile["manager_path"] = ""
            if profile["preset_id"] in {"manual.other", "manual.physical"}:
                if "preset_id" in explicit_profile:
                    data["simulator"]["name"] = ""
        target_changed = any(
            profile[key] != getattr(self.device, key)
            for key in (
                *identity_fields,
                "last_serial",
                "mumu_app_index",
                "mumu_manual_serial",
                "mumu_created_timestamp",
            )
        )
        if target_changed:
            profile["game_package_confirmed"] = False
        # A historical default package is not evidence of a user's choice.
        # Explicit saves remember the choice for this binding and serial only.
        if "game_package" in explicit_profile or (
            "package_type" in updates
            and profile["game_package"] != self.device.game_package
        ):
            profile["game_package_confirmed"] = explicit_profile.get(
                "game_package_confirmed", True
            )
        if any(
            profile[key] != getattr(self.device, key)
            for key in ("instance_uuid", "topology_fingerprint")
        ):
            # A renewed topology or VM identity needs its own endpoint preflight.
            profile["last_serial"] = ""
            profile["game_package_confirmed"] = False
        data["device"] = profile
        return type(self)(**data)

    # 迁移放在校验层而不是 load_conf：/conf POST 等所有构造路径都能统一兼容旧字段，
    # 否则旧前端整包提交旧键名会被当未知键忽略、新键落成默认值。
    @model_validator(mode="before")
    @classmethod
    def migrate_legacy_keys(cls, data):
        if isinstance(data, dict) and os.environ.get("MOWER_ANDROID") == "1":
            from mower_android.managed import normalize

            profile = data.get("device")
            if "package_type" not in data and isinstance(profile, dict):
                game_package = profile.get("game_package")
                if game_package in {
                    "com.hypergryph.arknights",
                    "com.hypergryph.arknights.bilibili",
                }:
                    data = {
                        **data,
                        "package_type": (
                            1 if game_package == "com.hypergryph.arknights" else 2
                        ),
                    }
            data = normalize(data)
            data.pop("device", None)
        if not isinstance(data, dict):
            return data
        # Retire only the windows that selected the former rerun long task.
        rerun_default = data.get("maa_long_task_type") == "event_rerun"
        weekly = data.get("maa_long_task_weekly_windows")
        if rerun_default:
            data["maa_long_task_type"] = "rogue"
            if weekly is None:
                data["maa_long_task_weekly_windows"] = []
        if isinstance(weekly, list):
            data["maa_long_task_weekly_windows"] = [
                row
                for row in weekly
                if not (
                    isinstance(row, dict)
                    and (
                        row.get("task_type") == "event_rerun"
                        or (rerun_default and not row.get("task_type"))
                    )
                )
            ]
        # 旧访友开关只迁移启用状态，访友和购物统一交给 Mower。
        old_visit_friend = data.pop("visit_friend", None)
        if old_visit_friend is not None:
            if "visit_friend_enable" not in data:
                data["visit_friend_enable"] = old_visit_friend
        if "maa_enable" in data:
            old_maa_enable = bool(data["maa_enable"])
            if "stage_plan_enable" not in data:
                data["stage_plan_enable"] = old_maa_enable
            if "stage_plan_runner" not in data:
                data["stage_plan_runner"] = "maa" if old_maa_enable else "mower"
            if "maa_mall_enable" not in data:
                data["maa_mall_enable"] = old_maa_enable
        # 已移除的策略选项回到固定默认值，兼容旧配置、档案导入及部分更新。
        for key in (
            "visit_friend_mode",
            "maa_mall_mode",
            "clue_credit_on_demand",
            "credit_shop_by_value",
            "maa_mall_ignore_blacklist_when_full",
            "maa_mall_only_buy_discount",
            "maa_mall_reserve_max_credit",
        ):
            data.pop(key, None)
        for old, new in _LEGACY_KEY_MIGRATIONS.items():
            if old not in data:
                continue
            if new not in data:
                data[new] = data[old]
            data.pop(old, None)
        return data

    @property
    def APPNAME(self):
        return (
            "com.hypergryph.arknights"
            if self.package_type == 1
            else "com.hypergryph.arknights.bilibili"
        )

    @property
    def RG(self):
        return self.maa_rg_enable == 1 and self.maa_long_task_type == "rogue"

    @property
    def COPILOT(self):
        return self.maa_rg_enable == 1 and self.maa_long_task_type == "copilot"

    @property
    def PARADOX(self):
        return self.maa_rg_enable == 1 and self.maa_long_task_type == "paradox"

    @property
    def SSS(self):
        return self.maa_rg_enable == 1 and self.maa_long_task_type == "sss"

    @property
    def RA(self):
        return self.maa_rg_enable == 1 and self.maa_long_task_type == "ra"

    @property
    def SF(self):
        return self.maa_rg_enable == 1 and self.maa_long_task_type == "sf"

    @property
    def GARRISON(self):
        return self.maa_rg_enable == 1 and self.maa_long_task_type == "garrison"

    @property
    def RCL(self):
        return self.maa_rg_enable == 1 and self.maa_long_task_type == "rcl"

    @property
    def should_run_maa_stage_plan(self) -> bool:
        return bool(self.stage_plan_enable and self.stage_plan_runner == "maa")

    @property
    def should_run_mower_stage_plan(self) -> bool:
        return bool(self.stage_plan_enable and self.stage_plan_runner == "mower")

    @property
    def should_run_maa_mall(self) -> bool:
        return bool(self.maa_mall_enable and self.maa_mall_mode == "maa")

    @property
    def should_run_mower_mall(self) -> bool:
        return bool(self.maa_mall_enable and self.maa_mall_mode == "mower")

    @property
    def should_defer_clue_credit(self) -> bool:
        return bool(
            self.clue_message_board_enable
            and self.clue_credit_on_demand
            and self.should_run_mower_mall
            and self.visit_friend_enable
            and self.visit_friend_mode == "mower"
        )

    @property
    def should_use_credit_shop_value(self) -> bool:
        return bool(self.credit_shop_by_value and self.should_run_mower_mall)

    @property
    def should_run_maa_visit_friend(self) -> bool:
        return bool(self.visit_friend_enable and self.visit_friend_mode == "maa")

    @property
    def should_run_maa_mall_task(self) -> bool:
        return (
            self.maa_credit_fight
            or self.should_run_maa_mall
            or self.should_run_maa_visit_friend
        )

    @property
    def has_maa_daily_tasks(self) -> bool:
        return (
            self.maa_event_shop.enable
            or self.should_run_maa_stage_plan
            or self.should_run_maa_mall_task
            or has_maa_award_tasks(self)
        )

    @property
    def has_maa_tasks(self) -> bool:
        return (
            self.has_maa_daily_tasks
            or self.maa_growth_enabled
            or self.RG
            or self.SSS
            or self.RCL
            or self.COPILOT
            or self.PARADOX
        )

    @property
    def run_order_buffer_time(self):
        """
        >  0 葛朗台跑单的缓冲时间
        <= 0 无人机跑单
        """
        if self.run_order_grandet_mode.enable:
            return self.run_order_grandet_mode.buffer_time
        return -1
