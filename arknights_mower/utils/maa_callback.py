"""Translate MAA callback messages into readable progress lines.

MAA reports every task chain, sub task and recognition result through a single C
callback carrying an ``AsstMsg`` code and a JSON detail payload. The scheduler
hands the device to MAA for the whole run, so these messages are the only
progress signal a MAA run contributes to the runtime log.

``MaaCallbackLog.describe`` maps one callback to the line worth showing, and
``MaaCallbackLog.heartbeat`` supplies the periodic progress line that replaces a
per-poll "still running" message. Callers perform the logging so the records keep
the screenshot archive policy of the module that owns the MAA run.

Wording and severity follow the MAA desktop client's callback handler. The tables
cover the task chains this scheduler submits — StartUp, Fight, Mall, Award,
Recruit, Roguelike, SSSCopilot, Reclamation and SwitchTheme — and carry other
known chains so an unexpected one still reads as a name rather than a code.

One consequence is worth knowing: an ERROR line logged from the scheduler module
also archives surrounding screenshots, so every client-level error carries that
side effect here.
"""

import json
import logging
import time
from typing import NamedTuple

# 心跳间隔：MAA 运行时调度循环每 5 秒轮询一次，逐次播报会淹没日志。
HEARTBEAT_INTERVAL = 60.0
# 超过该时长没有收到任何回调时，心跳额外说明 MAA 已静默。
STALL_AFTER = 180.0
# 单条公招结论最多列出的干员数，避免日志行过长。
RECRUIT_OPER_LIMIT = 8
# 核心要求客户端代发的 HTTP 请求，此处不产出日志行，由上传模块处理。
REPORT_REQUEST = 30000

TASK_CHAIN_TEXT = {
    "StartUp": "开始唤醒",
    "CloseDown": "关闭游戏",
    "Fight": "理智作战",
    "Mall": "信用收支",
    "Recruit": "自动公招",
    "Infrast": "基建换班",
    "Award": "领取奖励",
    "Roguelike": "自动肉鸽",
    "Copilot": "自动战斗",
    "SSSCopilot": "SSS 自动战斗",
    "ParadoxCopilot": "悖论模拟",
    "Depot": "仓库识别",
    "OperBox": "干员识别",
    "Reclamation": "生息演算",
    "SwitchTheme": "更换主题",
    "DepotMaintain": "库存保持",
    "UserDataUpdate": "更新数据",
    "Custom": "自定任务",
    "SingleStep": "单步任务",
    "VideoRecognition": "视频识别",
    "Debug": "调试",
}

# 上传失败原因由 MAA 以英文短语回传，此处转为中文结论。
REPORT_WHY_TEXT = {
    "recognition error": "识别错误",
    "refresh count reached the limit": "刷新次数达到上限",
    "UnknownStage": "未识别关卡",
    "NotThreeStars": "非三星结算",
    "UnknownTimes": "未识别关卡次数",
    "UnknownDropType": "未识别掉落类型",
    "UnknownDrops": "未识别掉落物",
}

# 连接信息。周期回传的截图耗时没有可读结论，因此不在此表内（原始负载仍在调试日志）；
# 模拟器帧率等其余遥测只保留在调试日志里。
CONNECTION_TEXT = {
    "ConnectFailed": (logging.ERROR, "MAA 连接失败"),
    "UnsupportedResolution": (logging.ERROR, "MAA 不支持当前模拟器分辨率"),
    "ResolutionError": (logging.ERROR, "MAA 获取分辨率失败"),
    "ResolutionChanged": (
        logging.ERROR,
        "模拟器分辨率已变更，连接已断开，请重新开始任务以应用新分辨率",
    ),
    "TouchModeNotAvailable": (
        logging.ERROR,
        "MAA 触控模式不可用，请切换其他触控模式",
    ),
    "Disconnect": (logging.ERROR, "MAA 重连失败，连接已断开"),
    "ScreencapFailed": (
        logging.ERROR,
        "MAA 截图失败，如反复出现请尝试重启或更换模拟器",
    ),
    "Reconnecting": (logging.ERROR, "MAA 连接断开，正在重连"),
    "Reconnected": (logging.INFO, "MAA 重连成功，继续任务"),
    "ResolutionGot": (logging.DEBUG, "MAA 已获取分辨率"),
    "ResolutionInfo": (logging.DEBUG, "MAA 已获取分辨率"),
    "UuidGot": (logging.DEBUG, "MAA 已获取设备唯一码"),
    "Connected": (logging.DEBUG, "MAA 已连接设备"),
    "FastestWayToScreencap": (logging.DEBUG, "MAA 已测出最快截图方式"),
    "EmulatorFPS": (logging.DEBUG, "MAA 已上报模拟器帧率"),
    "MuMuExtrasInputStatus": (logging.DEBUG, "MAA 已上报 MuMu 触控增强状态"),
}

# SubTaskExtraInfo 的 what 字段。表项为 (日志级别, 文本)；文本可以是取 details 的函数。
SUB_TASK_INFO = {
    # 战斗与关卡
    "StageDrops": (logging.INFO, lambda details: _stage_drops(details)),
    "StageInfo": (
        logging.INFO,
        lambda details: f"开始战斗：{_inner(details).get('name', '')}",
    ),
    "StageInfoError": (logging.ERROR, "MAA 关卡识别错误"),
    "StageQueueMissionCompleted": (
        logging.INFO,
        lambda details: (
            f"关卡队列：{_inner(details).get('stage_code', '')} - "
            f"{_inner(details).get('stars', '')} ★"
        ),
    ),
    "StageQueueUnableToAgent": (
        logging.INFO,
        lambda details: (
            f"关卡队列：{_inner(details).get('stage_code', '')} 无法使用代理指挥"
        ),
    ),
    "UnsupportedLevel": (
        logging.ERROR,
        lambda details: f"MAA 不支持该关卡：{_inner(details).get('level', '')}",
    ),
    # 普通作业与自动编队
    "CopilotPrecheckFile": (
        logging.INFO,
        lambda details: f"作业预检：{_inner(details).get('nav_name', '')}",
    ),
    "CopilotListLoadTaskFileSuccess": (
        logging.INFO,
        lambda details: f"已加载作业：{_inner(details).get('stage_name', '')}",
    ),
    "BattleFormation": (
        logging.INFO,
        lambda details: (
            "作业编队："
            + "、".join(
                str(item) for item in _sequence(_inner(details).get("formation"))[:12]
            )
        ),
    ),
    "BattleFormationParseFailed": (logging.WARNING, "作业编队解析失败"),
    "BattleFormationSelected": (
        logging.INFO,
        lambda details: (
            f"作业已选择干员：{_inner(details).get('group_name', '')} → {_inner(details).get('selected', '')}"
        ),
    ),
    "BattleFormationOperUnavailable": (
        logging.WARNING,
        lambda details: (
            f"作业干员未满足练度要求：{_inner(details).get('oper_name', '')}（{_inner(details).get('requirement_type', '')}）"
        ),
    ),
    "BattleFormationOperboxMatched": (
        logging.INFO,
        lambda details: (
            "已匹配作业编队："
            + "、".join(
                f"{item.get('group_name', '')} → {item.get('oper_name', '')}"
                for item in (
                    _mapping(value)
                    for value in _sequence(_inner(details).get("matched_groups"))[:12]
                )
            )
        ),
    ),
    "BattleFormationOperbox1Unmatched": (
        logging.WARNING,
        lambda details: (
            f"作业编队可借助战补全：{_inner(details).get('group_name', '')} → {_inner(details).get('may_borrow_oper', '')}"
        ),
    ),
    "CopilotAction": (logging.INFO, lambda details: _copilot_action(details)),
    # 公招
    "RecruitTagsDetected": (
        logging.INFO,
        lambda details: f"公招识别到标签：{_tag_list(details)}",
    ),
    "RecruitTagsSelected": (
        logging.INFO,
        lambda details: f"公招已选择标签：{_tag_list(details)}",
    ),
    "RecruitSpecialTag": (
        logging.INFO,
        lambda details: f"公招识别到特殊标签：{_inner(details).get('tag', '')}",
    ),
    "RecruitPreservedTag": (
        logging.INFO,
        lambda details: f"公招保留标签：{_inner(details).get('tag', '')}",
    ),
    "RecruitResult": (logging.INFO, lambda details: _recruit_result(details)),
    "RecruitSupportOperator": (
        logging.INFO,
        lambda details: f"编入助战干员：{_inner(details).get('name', '')}",
    ),
    "RecruitTagsRefreshed": (
        logging.INFO,
        lambda details: (
            f"公招刷新标签：{_inner(details).get('count', 0)}/"
            f"{_inner(details).get('refresh_limit', 0)}"
        ),
    ),
    "RecruitNoPermit": (
        logging.INFO,
        lambda details: (
            "公招没有招聘许可"
            + ("，继续刷新标签" if _inner(details).get("continue") else "，已返回")
        ),
    ),
    "RecruitPermitReserved": (
        logging.INFO,
        lambda details: (
            f"招聘许可剩余 {_inner(details).get('current', 0)}，跳过当前 3 星招募"
        ),
    ),
    "RecruitPermitCountRecognitionFailed": (
        logging.WARNING,
        "招聘许可数量识别失败，已跳过当前 3 星招募",
    ),
    "RecruitError": (logging.WARNING, "MAA 公招识别错误"),
    # 信用收支：只买折扣是配置出来的正常行为，不是需要用户处理的异常。
    "CreditFullOnlyBuyDiscount": (
        logging.INFO,
        lambda details: (
            "只购买折扣商品让信用点数溢出了，剩余信用点数："
            f"{_inner(details).get('credit', 0)}"
        ),
    ),
    # 基建
    "ProductIncorrect": (logging.ERROR, "基建产物与配置不相符"),
    "ProductUnknown": (logging.ERROR, "无法识别的基建产物"),
    "ProductChangeFail": (logging.ERROR, "基建产物切换失败"),
    "ProductChanged": (logging.INFO, "基建产物已切换"),
    "NotEnoughStaff": (
        logging.ERROR,
        lambda details: f"{_facility(details)} 可用干员不足",
    ),
    # 肉鸽
    "ExceededLimit": (
        logging.INFO,
        lambda details: (
            f"任务 {_inner(details).get('task', '')} 达到执行上限"
            f"（{_inner(details).get('exec_times', 0)}/"
            f"{_inner(details).get('max_times', 0)}）"
        ),
    ),
    # 保全派驻
    "SSSStage": (
        logging.INFO,
        lambda details: f"保全派驻当前关卡：{_inner(details).get('stage', '')}",
    ),
    "SSSGamePass": (logging.INFO, "保全派驻通关"),
    "SSSSettlement": (logging.INFO, lambda details: str(details.get("why", ""))),
    # 生息演算
    "ReclamationProcedureStart": (
        logging.INFO,
        lambda details: f"生息演算已开始行动 {_inner(details).get('times', 0)} 次",
    ),
    "ReclamationSmeltGold": (
        logging.INFO,
        lambda details: f"生息演算锻造赤金 {_inner(details).get('times', 0)} 次",
    ),
    "ReclamationReport": (logging.INFO, lambda details: _reclamation_report(details)),
    # 更换主题
    "SwitchThemeSkipped": (logging.INFO, "未填写主题名称，跳过更换主题"),
    "SwitchThemeNotFound": (
        logging.ERROR,
        lambda details: f"未找到主题：{_inner(details).get('theme', '')}",
    ),
    # 识别过程；设施进出沿用客户端的常规级别。
    "EnterFacility": (
        logging.INFO,
        lambda details: f"MAA 进入{_facility(details)}",
    ),
    "ProductOfFacility": (
        logging.DEBUG,
        lambda details: (
            f"MAA 收取{_facility(details)}的{_inner(details).get('product', '')}"
        ),
    ),
    "DepotInfo": (
        logging.DEBUG,
        lambda details: "MAA 仓库识别完成" if _inner(details).get("done") else "",
    ),
    "OperBoxInfo": (
        logging.DEBUG,
        lambda details: "MAA 干员识别完成" if _inner(details).get("done") else "",
    ),
}

# ProcessTask 的原子动作。识别动作每秒多次回传，未列出的节点不产生日志行。
PROCESS_TASK_START = {
    "SS@Store@Begin": (logging.INFO, "开始兑换活动商店商品"),
    "SignInEventBegin": (logging.INFO, "检查限时签到活动奖励"),
    "StartButton2": (logging.INFO, "开始战斗"),
    "AnnihilationConfirm": (logging.INFO, "开始剿灭行动"),
    "MedicineConfirm": (logging.INFO, "使用理智药"),
    "StoneConfirm": (
        logging.INFO,
        lambda details: f"已使用源石 {_inner(details).get('exec_times', 0)} 次",
    ),
    "AbandonAction": (logging.ERROR, "代理指挥失误"),
    "FightMissionFailedAndStop": (
        logging.ERROR,
        "代理失败次数已达上限，任务已停止",
    ),
    "OfflineConfirm": (logging.ERROR, lambda details: _offline_confirm(details)),
    "OfflineConfirmAfterBattle": (
        logging.ERROR,
        lambda details: _offline_confirm(details),
    ),
    "CheckEncounter-Uncollected": (
        logging.WARNING,
        "MAA 已停止自动探索，请返回游戏完成战斗",
    ),
    "DeepExplorationNotUnlockedComplain": (logging.WARNING, "深入调查未解锁"),
    "PNS-Resume": (
        logging.ERROR,
        "当前使用无存档任务模式，请手动删除现有存档后再试",
    ),
    "PIS-Commence": (logging.ERROR, "当前任务模式需要拥有可合成道具的存档"),
    "RecruitRefreshConfirm": (logging.INFO, "已刷新公招标签"),
    "RecruitConfirm": (logging.INFO, "已确认招募"),
    "RecruitNowConfirm": (logging.INFO, "使用加急许可"),
    "InfrastDormDoubleConfirmButton": (
        logging.INFO,
        "检测到干员已进驻其他设施，已自动确认将其调动",
    ),
    "ExitThenAbandon": (logging.INFO, "已放弃本次探索"),
    "MissionCompletedFlag": (logging.INFO, "肉鸽战斗完成"),
    "MissionFailedFlag": (logging.ERROR, "肉鸽战斗失败"),
    "GamePass": (logging.INFO, "肉鸽通关"),
    # 肉鸽节点在不同 MAA 版本间改过名，两种拼写都列出来。
    "StageTrader": (logging.INFO, "肉鸽节点：诡意行商"),
    "StageTraderEnter": (logging.INFO, "肉鸽节点：诡意行商"),
    "StageTraderInvestConfirm": (logging.INFO, "肉鸽投资源石锭"),
    "StageTraderInvestSystemFull": (logging.INFO, "肉鸽投资达到上限"),
    "StageTraderSpecialShoppingAfterRefresh": (
        logging.INFO,
        "已购买肉鸽特殊商品",
    ),
    "StageSafeHouse": (logging.INFO, "肉鸽节点：安全的角落"),
    "StageSafeHouseEnter": (logging.INFO, "肉鸽节点：安全的角落"),
    "StageFilterTruth": (logging.INFO, "肉鸽节点：去伪存真"),
    "StageEncounterEnter": (logging.INFO, "肉鸽节点：不期而遇"),
    "StageCombatOps": (logging.INFO, "肉鸽关卡：普通作战"),
    "StageCombatOpsEnter": (logging.INFO, "肉鸽关卡：普通作战"),
    "StageEmergencyOps": (logging.INFO, "肉鸽关卡：紧急作战"),
    "StageDreadfulFoe": (logging.INFO, "肉鸽关卡：险路恶敌"),
    "StageDreadfulFoe-5": (logging.INFO, "肉鸽关卡：险路恶敌"),
}

BLACKFLOW_START_STATUS = {
    "preparing": (logging.INFO, "黑流树海刷开局：准备局开始"),
    "target_run": (logging.INFO, "黑流树海刷开局：目标局开始"),
    "reward_missed": (logging.INFO, "黑流树海刷开局：未命中期望奖励，重新准备"),
    "reward_picked": (logging.INFO, "黑流树海刷开局：已选择奖励，检查第一层实托邦"),
    "completed": (logging.INFO, "黑流树海刷开局完成，已保留目标局"),
    "reward_unrecognized": (
        logging.WARNING,
        "黑流树海刷开局：无法识别奖励，已停在选择支援页",
    ),
    "reward_page_missing": (
        logging.WARNING,
        "黑流树海刷开局：未出现选择支援页，已停止",
    ),
    "reward_recognition_failed": (
        logging.WARNING,
        "黑流树海刷开局：选择奖励失败，已停止",
    ),
}


BLACKFLOW_PROFILES = {
    "ending1": "一结局 · 强制重启",
    "ending2": "二结局 · 维度重构",
    "ending3": "三结局 · 纠缠，调和",
    "investment": "刷源石锭，投资完成后自动退出",
    "burn": "快速到达第三层",
    "burn_with_investment": "投资后快速到达第三层",
    "baby_animal": "刷襁褓动物",
    "baby_animal_floor3": "刷襁褓动物",
    "start_run_animals": "刷开局准备局：培育目标动物",
    "start_run_rewards": "刷开局准备局：快速到达第三层",
    "start_run_rewards_with_investment": "刷开局准备局：投资后快速到达第三层",
}

BLACKFLOW_MOVEMENTS = {
    "walk": "徒步",
    "rogue_6_scrap_M_01": "使用加工品「报废轮子」",
    "rogue_6_scrap_M_02": "使用加工品「报废假肢」",
    "rogue_6_scrap_M_03": "使用加工品「标准引擎」",
    "rogue_6_scrap_M_04": "使用加工品「重弹簧」",
    "rogue_6_scrap_M_05": "使用加工品「气垫底座」",
    "rogue_6_scrap_M_06": "使用加工品「试作外骨骼」",
    "rogue_6_scrap_M_07": "使用加工品「小八界」",
    "rogue_6_scrap_M_08": "使用加工品「一次性喷气背包」",
    "rogue_6_scrap_M_09": "使用加工品「老妈妈的融雪」",
    "rogue_6_scrap_M_10": "使用加工品「坎诺特的触须」",
    "rogue_6_scrap_M_11": "使用加工品「结构性原理」",
    "rogue_6_scrap_M_12": "使用加工品「简易遥控器」",
    "rogue_6_scrap_M_13": "使用加工品「紧急逃生座椅」",
    "rogue_6_scrap_M_14": "使用加工品「力反馈方向盘」",
    "rogue_6_scrap_M_15": "使用加工品「鸣笛」",
    "rogue_6_scrap_M_16": "使用加工品「坎诺特特快」",
}


BLACKFLOW_NODES = {
    "empty": "空节点",
    "battle_normal": "作战",
    "combat": "作战",
    "battle_elite": "紧急作战",
    "emergency_combat": "紧急作战",
    "battle_boss": "险路恶敌",
    "boss": "险路恶敌",
    "shop": "普通商店",
    "battle_shop": "普通商店",
    "scrap_shop": "秘境行商",
    "incident": "不期而遇",
    "encounter": "不期而遇",
    "hide_invisible": "未知的诡秘",
    "mysterious_presage": "未知的诡秘",
    "hide_battle": "未知的凶戾",
    "ferocious_presage": "未知的凶戾",
    "expedition": "先行一步",
    "scout": "先行一步",
    "battle_savage": "｢居民｣ 据点",
    "duel": "狭路相逢",
    "face_off": "狭路相逢",
    "employ": "应急助力",
    "emergency_aid": "应急助力",
    "rest": "休整节点",
    "light": "羽瞰点",
    "feather_point": "羽瞰点",
    "door": "曲折密道",
    "winding_passage": "曲折密道",
    "sacrifice": "奉献节点",
    "wish": "得偿所愿",
    "portal": "误入奇境",
    "bosky_passage": "误入奇境",
    "resident_stronghold": "｢居民｣ 据点",
    "final": "险路尽头",
    "fate": "命运所指",
    "evacuate": "撤离点",
    "teleporter": "传送点",
    "unclassified": "未知节点",
    "other": "其他节点",
}

BLACKFLOW_MILESTONE_STATUS = {
    "available": "可以执行",
    "satisfied": "已经完成",
    "missed": "已经错过",
    "impossible": "无法完成",
}

BLACKFLOW_OUTCOMES = {
    "start_run_prepared": "开局准备已完成",
    "start_run_utopia_missed": "第一层不是实托邦",
    "investment_completed": "投资路线完成",
    "investment_missed": "投资路线错过",
    "burn_completed": "第三层速通路线完成",
    "baby_cultivation_completed": "目标襁褓动物培育完成",
    "baby_cultivation_target_missed": "未获得目标襁褓动物",
    "ending_prerequisite_failed": "结局前置条件未完成",
    "strategy_completed": "本局策略目标已经完成",
    "page_recovery_failed": "无法返回地图",
    "ending2_completed": "二结局已经完成",
    "ending3_completed": "三结局已经完成",
    "ending2_prerequisite_failed": "二结局前置条件未完成",
    "ending3_prerequisite_failed": "三结局前置条件未完成",
    "baby_cultivation_unfinished": "襁褓动物培育未完成",
    "task_event_failed": "节点结果处理失败",
    "perception_port_missing": "地图识别接口不可用",
    "map_rebuild_failed": "地图重建失败",
    "planning_failed": "路线规划失败",
    "transaction_proposal_failed": "无法准备本次移动",
    "move_preview_failed": "无法打开移动预览",
    "move_preview_rejected": "移动预览拒绝当前路线",
    "move_confirmation_failed": "无法确认本次移动",
    "post_move_validation_failed": "移动后的状态校验失败",
    "planning_retry_exhausted": "路线重新规划次数已经用尽",
    "state_machine_dead_end": "内部状态机错误",
    "map_recovery_exhausted": "地图恢复重试次数已经用尽",
    "floor_recognition_failed": "楼层识别失败",
    "movement_inventory_observation_failed": "移动加工品识别失败",
    "movement_selection_failed": "移动加工品选择失败",
    "node_dispatch_failed": "节点分派失败",
    "node_result_failed": "节点结果处理失败",
    "internal_failure": "内部状态异常",
}

BLACKFLOW_REASONS = {
    "start_run_prepared": "已到达第三层，将按目标难度和分队开启下一局",
    "first_floor_without_utopia": "将放弃这一局，重新进行准备局",
    "investment_finished": "投资已经完成，本局结束",
    "investment_shop_window_closed": "已经离开第一层且尚未投资，本局重开",
    "third_floor_reached": "已抵达第三层，本局路线完成",
    "cultivation_result_reported": "已经取得培育结果，本局结束",
    "cultivation_target_obtained": "培育结果包含目标品种，任务结束",
    "cultivation_target_not_obtained": "培育结果未包含目标品种，本局重开",
    "floor1_shop_has_no_seed": "第一层商店没有种子，本局结束",
    "mandatory_prerequisite_missed": "必须完成的结局前置条件已经错过",
    "strategy_terminal_reached": "已经抵达策略终点",
    "node_page_could_not_return_to_map": "无法从节点页面返回地图",
    "ending2_terminal_completed": "已完成二结局战斗",
    "ending3_terminal_completed": "已完成三结局战斗",
    "fifth_floor_reached_without_valid_sandtable_payment": "第五层前仍未满足二结局的沙盘要求",
    "fifth_floor_reached_without_special_device": "第五层前仍未取得三结局所需藏品",
    "third_floor_has_no_portal": "第三层未发现误入奇境，本局路线完成",
    "third_floor_action_points_exhausted": "第三层行动力耗尽，未完成培育",
    "scrap_shop_never_reached": "没有到达秘境行商，本局结束",
    "map recovery port is unavailable": "地图恢复接口不可用",
    "BlackFlow perception and task port is not attached": "地图识别与任务接口不可用",
    "map rebuild failed twice": "连续两次地图重建失败",
    "preview replanning exceeded the finite candidate limit": "预览反复改变可选路线，已经超过重新规划次数",
}

BLACKFLOW_WARNINGS = {
    "map_rebuild_failed": "地图重建失败",
    "page_recovery_failed": "无法从节点页面返回地图",
    "preview_cost_changed": "移动预览显示的行动力消耗发生变化，正在重新规划",
    "route_blocked": "路线被阻断",
    "insufficient_action_points": "当前行动力不足",
    "target_state_changed": "目标状态已变化",
    "target_unreachable": "目标当前不可达，正在探测未知节点并重新规划",
    "inferred_edge_selected": "本次移动使用了推断的连线",
    "post_move_mismatch": "移动后的节点或行动力状态不一致",
    "identity_conflict": "预览显示的节点类型与当前地图不一致",
}

BLACKFLOW_TRADE_FAILURES = {
    "market_unavailable": "物品数据不可用，跳过交易并离店",
    "inventory_incomplete": "持有物清点失败，停止交易并离店",
    "page_switch_failed": "买入与出售页面切换失败，停止交易并离店",
    "sale_search_failed": "出售列表查找失败，停止交易并离店",
    "sell_back_search_failed": "未能找到要卖回的「{0}」，停止交易并离店",
    "sale_failed": "出售「{0}」未得到确认，停止交易并离店",
}

BLACKFLOW_MILESTONES = {
    "ending1_floor1_battles": "第一层优先作战",
    "ending1_floor1_hidden": "第一层尽量探索未知的诡秘",
    "ending1_floor2_expedition": "第二层优先先行一步",
    "ending1_floor2_hidden": "第二层尽量探索未知的诡秘",
    "ending1_floor2_incident": "第二层尽量经过不期而遇",
    "ending1_informant": "第二、三层优先经过带线人角标的不期而遇",
    "ending1_floor2_employ": "第二层顺路经过应急助力",
    "ending1_floor2_light": "第二层顺路经过羽瞰点",
    "ending1_floor2_wish": "第二层顺路经过得偿所愿",
    "ending1_late_expedition": "第三至五层优先先行一步",
    "ending1_late_employ": "第三至五层优先应急助力",
    "ending1_late_hidden": "第三至五层尽量探索未知的诡秘",
    "ending1_late_incident": "第三至五层尽量经过不期而遇",
    "ending1_late_combat": "第三至五层顺路经过作战",
    "ending1_late_light": "第三至五层顺路经过羽瞰点",
    "ending1_late_wish": "第三至五层顺路经过得偿所愿",
    "ending1_floor1_scrap_shop": "第一层顺路进入秘境行商交易",
    "ending1_floor2_scrap_shop": "第二层优先秘境行商",
    "ending1_late_scrap_shop": "第三至五层优先秘境行商",
    "investment_shop": "进入第一层固定商店并完成投资",
    "burn_floor1_shop": "第一层进入商店",
    "burn_floor1_final": "第一层抵达险路尽头",
    "burn_floor2_final": "第二层抵达险路尽头",
    "baby_check_seed_shop": "第一层检查商店中的种子",
    "baby_explore_hidden": "尚未发现秘境行商时尽量多开未知的诡秘",
    "baby_visit_incident": "顺路进入不期而遇",
    "baby_floor2_shops": "第二层经过普通商店时继续获取种子",
    "baby_floor3_shops": "第三层经过普通商店时继续获取种子",
    "baby_cultivate_scrap_shop_transit": "第一、二层进入秘境行商培育种子后前往层出口",
    "baby_cultivate_scrap_shop_final": "第三层进入秘境行商培育种子",
    "ending2_sandtable_a": "获得沙盘 A",
    "ending2_sandtable_b": "获得沙盘 B",
    "ending2_fate": "第五层进入命运所指并完成二结局",
    "ending3_device_option2": "在先行一步选择第二项并获得三结局所需藏品",
    "ending3_relics": "获得三件降低三结局难度的特殊藏品",
    "ending3_floor5_boss": "完成第五层首领战斗",
    "ending3_floor6": "在第六层完成三结局",
}

BLACKFLOW_CALLBACKS = {
    "BlackFlowRoutingDecision",
    "BlackFlowRoutingWarning",
    "BlackFlowMilestoneChanged",
    "BlackFlowInventoryCleanup",
    "BlackFlowScrapTradeAborted",
    "BlackFlowStrategyStarted",
    "BlackFlowStrategyResult",
}


# ProcessTask 的完成动作，按 (任务链, 节点) 区分。
PROCESS_TASK_COMPLETED = {
    ("Custom", "SS@Store@CheckUnlimited"): (
        logging.INFO,
        "已到达无限商品，按设置视为有限商品已兑换完毕",
    ),
    ("Custom", "SS@Store@UnderfundedOCR"): (
        logging.INFO,
        "活动商店货币不足，结束本次兑换",
    ),
    ("Custom", "SS@Store@Underfunded"): (
        logging.INFO,
        "活动商店货币不足，结束本次兑换",
    ),
    ("Custom", "SS@Store@PurchasedConfirm"): (logging.INFO, "活动商店商品兑换成功"),
    ("Award", "MonthlyGreenTicketCompleted"): (
        logging.INFO,
        "绿票商店本月所选商品已兑换完毕",
    ),
    ("Award", "MonthlyGreenTicketUnderfunded"): (
        logging.WARNING,
        "绿票不足，本次兑换未完成",
    ),
    ("Award", "MonthlyYellowTicketCompleted"): (
        logging.INFO,
        "黄票商店本月所选商品已兑换完毕",
    ),
    ("Award", "MonthlyYellowTicketUnderfunded"): (
        logging.WARNING,
        "黄票不足，本次兑换未完成",
    ),
    ("Award", "MonthlyRedTicketCompleted"): (
        logging.INFO,
        "红票商店本月所选商品已兑换完毕",
    ),
    ("Award", "MonthlyRedTicketUnderfunded"): (
        logging.WARNING,
        "红票不足，本次兑换未完成",
    ),
    ("Award", "MonthlyYellowTicketBalanceUnrecognized"): (
        logging.WARNING,
        "未识别到黄票余额，本次兑换未完成",
    ),
    ("Award", "SignInEventReturn"): (logging.INFO, "限时签到活动检查结束"),
    ("Infrast", "UnlockClues"): (logging.INFO, "已开启线索交流"),
    ("Roguelike", "StartExplore"): (
        logging.INFO,
        lambda details: f"肉鸽已开始探索 {_inner(details).get('exec_times', 0)} 次",
    ),
    ("Mall", "StageDrops-Stars-3"): (logging.INFO, "借助战打 OF-1 赚信用完成"),
    ("Mall", "VisitLimited"): (logging.INFO, "访问好友完成"),
    ("Mall", "VisitNextBlack"): (logging.INFO, "访问好友完成"),
    ("SwitchTheme", "SwitchThemeByNameConfirmTheme"): (
        logging.INFO,
        lambda details: f"已更换主题：{_theme_name(details)}",
    ),
    ("SwitchTheme", "SwitchThemeByNameAlreadySet"): (
        logging.INFO,
        lambda details: f"目标已是当前主题：{_theme_name(details)}，无需更换",
    ),
    ("SwitchTheme", "SwitchThemeByNameLockedTheme"): (
        logging.ERROR,
        lambda details: f"主题未解锁，无法更换：{_theme_name(details)}",
    ),
}

# SubTaskError 的 subtask 字段。未列出的子任务给出通用出错行。
SUB_TASK_ERROR = {
    "CopilotTask": (logging.ERROR, lambda details: _copilot_error(details)),
    "BattleFormationTask": (logging.ERROR, lambda details: _copilot_error(details)),
    "StartGameTask": (logging.ERROR, "MAA 打开客户端失败，请检查客户端配置"),
    "StopGameTask": (logging.ERROR, "MAA 关闭游戏失败"),
    "CheckStageValid": (logging.ERROR, "无奖励关卡，已停止"),
    "RecognizeDrops": (logging.ERROR, "MAA 掉落识别错误"),
    "AutoRecruitTask": (
        logging.ERROR,
        lambda details: f"MAA 公招出错：{_why_text(details)}，已返回",
    ),
    # 上报跳过沿用客户端的告警级别；客户端对剿灭另有平静文案，此处不区分。
    "ReportToPenguinStats": (
        logging.WARNING,
        lambda details: f"{_why_text(details)}，放弃上传企鹅物流",
    ),
    "ReportToYituliu": (
        logging.WARNING,
        lambda details: f"{_why_text(details)}，放弃上传一图流",
    ),
}


class MaaLogLine(NamedTuple):
    """One ready-to-log line derived from a MAA callback."""

    level: int
    text: str


def parse_details(raw) -> dict:
    """Decode a callback detail payload.

    MAA sends no payload for some codes and an empty string for others, so a
    missing or unparsable payload yields an empty mapping instead of failing
    inside the C callback.
    """
    if not raw:
        return {}
    try:
        value = json.loads(raw.decode("utf-8"))
    except (AttributeError, UnicodeDecodeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _duration(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _key(value) -> str:
    """Payload fields index translation tables, so they must be plain strings."""
    return value if isinstance(value, str) else ""


def _mapping(value) -> dict:
    return value if isinstance(value, dict) else {}


def _sequence(value) -> list:
    return value if isinstance(value, list) else []


def _inner(details: dict) -> dict:
    """Sub-task payloads nest their fields under ``details``; require an object."""
    return _mapping(details.get("details"))


def blackflow_boss_stop_reached(details: dict) -> bool:
    inner = _inner(details)
    return (
        details.get("taskchain") == "Roguelike"
        and details.get("subtask") == "ProcessTask"
        and details.get("what") == "ExceededLimit"
        and inner.get("task") == "BlackFlow@Roguelike@StageDreadfulFoe-5"
        and type(inner.get("max_times")) is int
        and inner["max_times"] == 0
        and type(inner.get("exec_times")) is int
        and inner["exec_times"] == 0
    )


def _blackflow_line(what: str, inner: dict) -> MaaLogLine | None:
    def translated(table, field, fallback):
        key = _key(inner.get(field))
        return table.get(key, key[:128] or fallback)

    if what == "BlackFlowStrategyStarted":
        profile = translated(BLACKFLOW_PROFILES, "profile", "未知策略")
        return MaaLogLine(logging.INFO, f"黑流树海策略开始：{profile}")
    if what == "BlackFlowRoutingDecision":

        def number(field):
            value = inner.get(field)
            return value if type(value) is int else "?"

        movement = translated(BLACKFLOW_MOVEMENTS, "movement", "以未知方式")
        node = _key(inner.get("node_name"))[:128] or translated(
            BLACKFLOW_NODES, "node_type", "未知节点"
        )
        return MaaLogLine(
            logging.INFO,
            f"黑流树海第 {number('floor')} 层：计划{movement}前往{node}，预计行动力 "
            f"{number('action_points_before')}→{number('action_points_after')}，"
            f"安全余量 {number('safety_margin')}",
        )
    if what == "BlackFlowRoutingWarning":
        warning = translated(BLACKFLOW_WARNINGS, "code", "路线出现异常")
        return MaaLogLine(logging.WARNING, f"黑流树海：{warning}")
    if what == "BlackFlowMilestoneChanged":
        status = _key(inner.get("status"))
        if status not in BLACKFLOW_MILESTONE_STATUS:
            return None
        milestone = translated(BLACKFLOW_MILESTONES, "milestone_id", "未知阶段目标")
        level = logging.WARNING if status in ("missed", "impossible") else logging.INFO
        return MaaLogLine(
            level,
            f"黑流树海阶段目标：{milestone}（{BLACKFLOW_MILESTONE_STATUS[status]}）",
        )
    if what == "BlackFlowInventoryCleanup":
        item = _key(inner.get("name"))[:128] or "未知零件"
        entry = {
            "started": (logging.WARNING, "零件箱超载，开始清理"),
            "discarded": (logging.INFO, f"已丢弃零件：{item}"),
            "completed": (logging.INFO, "零件箱清理完成"),
            "failed": (logging.ERROR, "零件箱清理失败"),
        }.get(_key(inner.get("status")))
        return MaaLogLine(entry[0], f"黑流树海：{entry[1]}") if entry else None
    if what == "BlackFlowScrapTradeAborted":
        item = _key(inner.get("item"))[:128]
        reason = translated(BLACKFLOW_TRADE_FAILURES, "reason", "交易出现异常")
        suffix = f"（{item}）" if item and "{0}" not in reason else ""
        return MaaLogLine(
            logging.WARNING,
            f"黑流树海秘境行商交易中止：{reason.replace('{0}', item or '未知物品')}{suffix}",
        )
    if what == "BlackFlowStrategyResult":
        outcome = translated(BLACKFLOW_OUTCOMES, "outcome", "结果未知")
        reason = translated(BLACKFLOW_REASONS, "termination_reason", "原因未知")
        level = logging.INFO if inner.get("succeeded") is True else logging.WARNING
        return MaaLogLine(level, f"黑流树海本局策略结束：{outcome}（{reason}）")
    return None


def _chain(details: dict) -> str:
    name = _key(details.get("taskchain"))
    return TASK_CHAIN_TEXT.get(name, name) or "MAA"


def _tag_list(details: dict) -> str:
    return "、".join(str(tag) for tag in _sequence(_inner(details).get("tags")))


def _facility(details: dict) -> str:
    inner = _inner(details)
    return f"{inner.get('facility', '')} {inner.get('index', '')}".strip()


def _theme_name(details: dict) -> str:
    return str(_mapping(_inner(details).get("result")).get("text", ""))


def _why_text(details: dict) -> str:
    raw = _key(details.get("why"))
    return REPORT_WHY_TEXT.get(raw, raw) or "出现错误"


def _stage_drops(details: dict) -> str:
    inner = _inner(details)
    stage = _key(_mapping(inner.get("stage")).get("stageCode")) or "关卡"
    items = "、".join(
        f"{drop.get('itemName') or drop.get('itemId', '?')}×{drop.get('quantity', 0)}"
        for drop in (_mapping(drop) for drop in _sequence(inner.get("drops")))
    )
    return f"{stage} 作战结束，掉落：{items}" if items else f"{stage} 作战结束，无掉落"


def _recruit_result(details: dict) -> str:
    inner = _inner(details)
    names = list(
        dict.fromkeys(
            oper["name"]
            for combo in (_mapping(combo) for combo in _sequence(inner.get("result")))
            for oper in (_mapping(oper) for oper in _sequence(combo.get("opers")))
            # 干员名可能缺失或不是字符串；哈希与拼接都只接受字符串。
            if _key(oper.get("name"))
        )
    )
    text = f"公招识别到 {inner.get('level', 0)} 星组合"
    if not names:
        return text
    shown = "、".join(names[:RECRUIT_OPER_LIMIT])
    if len(names) > RECRUIT_OPER_LIMIT:
        shown += f" 等 {len(names)} 名干员"
    return f"{text}：{shown}"


def _offline_confirm(details: dict) -> str:
    """开始唤醒链本来就要在游戏未启动时接管，只有运行中的掉线才需要用户处理。"""
    if _key(details.get("taskchain")) == "StartUp":
        return ""
    return "游戏掉线，任务已停止"


def _routing_restart(details: dict) -> str:
    # TaskChainExtraInfo 把 what / why / node_cost 放在顶层，与子任务消息的嵌套不同。
    return f"前方战斗数：{details.get('node_cost', '?')}，重开路线"


def _copilot_action(details):
    inner = _inner(details)
    action = _key(inner.get("action"))
    names = {
        "Deploy": "部署",
        "Skill": "技能",
        "Retreat": "撤退",
        "SpeedUp": "切换倍速",
        "BulletTime": "子弹时间",
        "SkillUsage": "技能用法",
        "Output": "打印",
        "SkillDaemon": "摆完挂机",
        "MoveCamera": "移动镜头",
        "ResetStopwatch": "重置计时",
        "Click": "点击",
        "Swipe": "滑动",
        "SetUnitLocation": "设置单位坐标",
    }
    text = f"作业步骤：{names.get(action, action)} {inner.get('target', '')}".strip()
    doc = _key(inner.get("doc"))[:512]
    elapsed = inner.get("elapsed_time")
    if type(elapsed) is int and elapsed >= 0:
        text += f"（已用时 {elapsed} 毫秒）"
    return f"{text}：{doc}" if doc else text


def _copilot_error(details):
    what = _key(details.get("what"))
    text = {
        "CopilotFileReadError": "作业文件读取失败",
        "CopilotStageNotSupported": "不支持作业关卡",
        "UserAdditionalOperInvalid": "补充干员名称无效",
        "OperboxDataParseFailed": "作业干员数据解析失败",
    }.get(what)
    if text:
        inner = _inner(details)
        return f"{text}：{inner.get('stage_name', inner.get('name', ''))}".rstrip("：")
    if details.get("why") == "OperatorMissing":
        names = list(_mapping(_inner(details).get("opers")))[:12]
        return "作业编队缺少干员：" + "、".join(str(name) for name in names)
    return "作业执行失败：" + _why_text(details)


def _reclamation_report(details: dict) -> str:
    inner = _inner(details)
    return (
        f"生息演算结束：繁荣证章 {inner.get('total_badges', 0)}"
        f"(+{inner.get('badges', 0)})，建造点数 "
        f"{inner.get('total_construction_points', 0)}"
        f"(+{inner.get('construction_points', 0)})"
    )


def _entry_line(entry, details: dict) -> MaaLogLine | None:
    """Render one table entry; entries hold literal text or a details reader."""
    if entry is None:
        return None
    level, value = entry
    text = value(details) if callable(value) else value
    return MaaLogLine(level, text) if text else None


class MaaCallbackLog:
    """State of one MAA run: the readable lines it produces and its heartbeat."""

    def __init__(
        self,
        *,
        interval: float = HEARTBEAT_INTERVAL,
        stall_after: float = STALL_AFTER,
        clock=time.monotonic,
    ) -> None:
        self._interval = interval
        self._stall_after = stall_after
        self._clock = clock
        self._started = clock()
        self._last_heartbeat = self._started
        self._last_event = self._started
        self.taskchain = ""

    def describe(self, message: int, details: dict) -> MaaLogLine | None:
        """Return the line to log for one callback, or None when it carries none."""
        self._last_event = self._clock()
        details = _mapping(details)
        if message == 0:
            return MaaLogLine(logging.ERROR, "MAA 内部错误")
        if message == 1:
            what = details.get("what", "")
            why = details.get("why", "")
            text = f"MAA 初始化失败：{what}"
            return MaaLogLine(logging.ERROR, f"{text}（{why}）" if why else text)
        if message == 2:
            return _entry_line(CONNECTION_TEXT.get(_key(details.get("what"))), details)
        if message == 3:
            self.taskchain = ""
            return MaaLogLine(
                logging.INFO, f"MAA 全部任务完成（最后：{_chain(details)}）"
            )
        if message == 4:
            return self._async_call(details)
        if 10000 <= message <= 10004:
            return self._task_chain(message, details)
        if 20000 <= message <= 20004:
            return self._sub_task(message, details)
        return None

    def heartbeat(self) -> MaaLogLine | None:
        """Return the periodic progress line, or None until the interval elapses."""
        now = self._clock()
        if now - self._last_heartbeat < self._interval:
            return None
        self._last_heartbeat = now
        stage = TASK_CHAIN_TEXT.get(self.taskchain, self.taskchain)
        facts = [f"已运行 {_duration(now - self._started)}"]
        silence = now - self._last_event
        if silence >= self._stall_after:
            facts.append(f"最近 {_duration(silence)} 没有收到 MAA 回调")
        scope = f"：{stage}" if stage else ""
        return MaaLogLine(logging.INFO, f"MAA 运行中{scope}（{'，'.join(facts)}）")

    @staticmethod
    def _async_call(details: dict) -> MaaLogLine | None:
        inner = _inner(details)
        if inner.get("error") or inner.get("ret") is False:
            return MaaLogLine(
                logging.WARNING,
                f"MAA 异步调用 {details.get('what', '')} 失败：{inner.get('error', '')}",
            )
        return None

    def _task_chain(self, message: int, details: dict) -> MaaLogLine | None:
        self.taskchain = _key(details.get("taskchain")) or self.taskchain
        chain = _chain(details)
        if message == 10001:
            return MaaLogLine(logging.INFO, f"开始任务：{chain}")
        if message in (10002, 10004):
            # 任务链结束后不再声称它仍在运行；下一条链开始时重新写入。
            # 停止多为调度器自己发起，用 INFO 记录链路终止，避免日志里出现没有下文的链。
            self.taskchain = ""
            verb = "完成任务" if message == 10002 else "已停止任务"
            return MaaLogLine(logging.INFO, f"{verb}：{chain}")
        if message == 10000:
            error = _inner(details).get("error", "")
            if error == "OutOfMemory":
                return MaaLogLine(
                    logging.ERROR,
                    f"{chain}任务因内存不足停止，请关闭部分程序或重启 MAA 后重试",
                )
            suffix = f"（{error}）" if error else ""
            return MaaLogLine(logging.ERROR, f"任务出错：{chain}{suffix}")
        # 10003：其余额外信息没有可读结论。
        if details.get("what") == "RoutingRestart":
            return MaaLogLine(logging.WARNING, _routing_restart(details))
        return None

    @staticmethod
    def _sub_task(message: int, details: dict) -> MaaLogLine | None:
        subtask = _key(details.get("subtask"))
        if message == 20000:
            if subtask == "ProcessTask":
                if details.get("what") == "UnknownTask":
                    return MaaLogLine(
                        logging.ERROR,
                        "MAA 任务定义缺失，请检查核心和资源版本是否匹配",
                    )
                # 可选画面探测未命中也发此消息；原始负载保留在调试日志。
                # 整条任务链失败由 TaskChainError 单独报告。
                return None
            entry = SUB_TASK_ERROR.get(subtask)
            if entry is None:
                entry = (logging.WARNING, f"{_chain(details)}：{subtask} 出错")
            return _entry_line(entry, details)
        if message == 20003:
            if blackflow_boss_stop_reached(details):
                return MaaLogLine(
                    logging.INFO, "黑流树海已在第五层 BOSS 前暂停，可手动接管本局"
                )
            what = _key(details.get("what"))
            if what in BLACKFLOW_CALLBACKS:
                return _blackflow_line(what, _inner(details))
            if details.get("what") == "BlackFlowStartRun":
                inner = _inner(details)
                entry = BLACKFLOW_START_STATUS.get(_key(inner.get("status")))
                if entry is None:
                    return None
                level, text = entry
                rewards = "、".join(
                    str(value) for value in _sequence(inner.get("rewards"))
                )
                return MaaLogLine(
                    level, f"{text}（识别奖励：{rewards}）" if rewards else text
                )
            return _entry_line(SUB_TASK_INFO.get(_key(details.get("what"))), details)
        # 子任务开始与完成只播报 ProcessTask 白名单里的节点。
        if subtask != "ProcessTask":
            return None
        task = _key(_inner(details).get("task"))
        if message == 20001:
            return _entry_line(PROCESS_TASK_START.get(task), details)
        if message == 20002:
            key = (_key(details.get("taskchain")), task)
            return _entry_line(PROCESS_TASK_COMPLETED.get(key), details)
        return None
