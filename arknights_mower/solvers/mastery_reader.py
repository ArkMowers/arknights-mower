"""共享训练室状态读取器。

训练室**一次进房读全部状态**，在自然触发点（SKILL_UPGRADE dispatch、排班房间
循环、仓库扫描）顺路调用，并按状态矩阵更新对应状态。

铁律：
- training 状态永远先读房（主页面面板干员名），`expires_at` 只是调度提示；
- DB 与截图冲突**以截图为准**；
- 一次进房做完全部动作（读+动作不拆两次）；短动作（核实/帮收/重置/更新状态）可排班路径
  内联，长动作（开始训练）返回给调用方（SKILL_UPGRADE dispatch）执行。

重设计（doc/mastery-constraints.md §4.2/§4.3/§4.4/§5.3/§3.3）：
- 三态倒计时（有值 / 00:00:00 / 读失败），不再把读失败和 00:00:00 都压成 now；
- 状态矩阵（倒计时×干员/技能存在×图标亮点），OCR 失败组合原地重试 5 次；
- 待收取 7 格动作（图标×协助位×计划）、保护检查（逻各斯/艾丽妮）、恢复流程、
  逐轮结构化判定日志（材料门控当年定案时已撤回，未实现）。

读取能力（坐标已钉）：
- 主页面面板（主读取器）：`[干员名]技能名`、倒计时、专精图标（亮 N 颗 = 在专N/专N完成）；
- 进驻详情浮窗：协助位/训练位干员（保护检查用）；
- 技能选择页 lit_zones 按 DB skill_index 直接读对应槽（已到target检测）；
- 收集页只截图不读文本。
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional

from arknights_mower.data import agent_list
from arknights_mower.utils import config
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.device.recovery import DeviceRecoveryError
from arknights_mower.utils.image import cropimg
from arknights_mower.utils.log import logger
from arknights_mower.utils.mastery_panel_template import (
    recognize_operator,
    recognize_skill,
)
from arknights_mower.utils.mastery_support_types import has_planned_supports
from arknights_mower.utils.recognize import RecognizeError
from arknights_mower.utils.scene import Scene
from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes
from arknights_mower.utils.skill_label import (
    PANEL_LEFT_BRACKETS,
    PANEL_RIGHT_BRACKETS,
    _resolve_operator_char_id,
    format_skill_label,
    is_placeholder_skill_name,
    panel_skill_matches,
    resolve_panel_skill,
    resolve_panel_skill_fuzzy,
    strip_panel_brackets,
)
from arknights_mower.utils.task_presentation import format_wait_duration

# 主页面面板坐标（已钉，2026-08-19 实测校准：面板整体下移）
PANEL_REGION = ((235, 930), (755, 972))  # `[干员名]技能名`
COUNTDOWN_REGION = ((236, 978), (380, 1020))  # 训练位倒计时
MASTERY_ICON_REGION = ((337, 833), (373, 866))  # 专精图标（亮N颗=在专N/专N完成）
# 主面板专精图标区内三颗星（1080p 实测校准）。点亮顺序 顶→右下→左下。
MASTERY_ICON_PIPS = [
    ((346, 835), (358, 847)),  # 专一（顶）
    ((353, 848), (365, 860)),  # 专二（右下）
    ((338, 848), (350, 860)),  # 专三（左下）
]

# 重排缓冲：读取器与 dispatch（`mastery.py` 从这里导入）共用一份，两种用法——
# 占用且有倒计时 → 排到「练完时刻 + 缓冲」；结束时刻读不出来 → 排到「now + 缓冲」。
ARRANGING_RETRY_BUFFER = timedelta(minutes=2)

# §4.4 保护检查：协助位是这些干员时训练室受保护（不能被排班/mower 改动）
PROTECT_OPERATORS = ("逻各斯", "艾丽妮")
AMIYA_FORM_IDS = ("char_002_amiya", "char_1001_amiya2", "char_1037_amiya3")
AMIYA_SKILL_LIST_REGION = ((0, 125), (1000, 1080))
AMIYA_FORM_WAIT_REASON = "等待确认阿米娅升变技能"

# 技能选择页目标技能槽的专精星（已到target检测）。实机坐标已校准：
# 每个技能 3 颗星，三角排列，点亮顺序 顶→右下→左下：专一=顶、专二=右下、
# 专三=左下（专N 亮前 N 颗）。键为 skill_index（0/1/2）。
SKILL_SLOT_PIPS = {
    0: [
        ((596, 167), (631, 202)),  # 专一（顶）
        ((618, 203), (653, 238)),  # 专二（右下）
        ((575, 203), (610, 238)),  # 专三（左下）
    ],
    1: [
        ((596, 483), (631, 518)),
        ((618, 518), (653, 553)),
        ((575, 518), (610, 553)),
    ],
    2: [
        ((596, 799), (631, 834)),
        ((618, 835), (653, 870)),
        ((575, 835), (610, 870)),
    ],
}
# 单颗星判亮阈值（在框内缩进 PIP_INSET 的内核区域统计，避开抗锯齿边缘/框线）
PIP_BRIGHTNESS = 150
PIP_LIT_RATIO = 0.45
PIP_INSET = 2


@dataclass
class RoomPanel:
    """主页面面板读取结果（全部信息源）。"""

    operator_name: str = ""
    skill_name: str = ""
    mastery_tier: int = 0  # 专精图标亮灯计数 0-3
    # 三态倒计时（§4.2）：
    # - "active"：countdown = 结束时刻（读到非 0 秒）；
    # - "zero"：读到 00:00:00（countdown=None）；
    # - "failed"：读失败（countdown=None）。不再把读失败和 00:00:00 都压成 now。
    countdown: Optional[datetime] = None
    countdown_state: str = "failed"
    # 「空闲中」模板命中（游戏直接给出的空闲正证据）。命中时上面三项都不读，
    # 所以本字段为 True 的面板里 operator_name/skill_name/mastery_tier 都是空的。
    idle_marker: bool = False


@dataclass
class RoomState:
    """训练室房间状态（截图权威）。"""

    state: str = "empty"  # "training" | "waiting_collect" | "empty"
    panel: RoomPanel = field(default_factory=RoomPanel)
    support_slot: str = ""  # 协助位干员（进驻详情浮窗，§4.3）
    train_slot: str = ""  # 训练位干员（进驻详情浮窗，§4.3）
    protected: bool = False  # §4.4 保护检查（逻各斯/艾丽妮）
    read_failed: bool = False  # 状态矩阵 OCR 失败 5 次仍不一致 → 保守训练中
    collected: bool = False  # reconcile 是否收走了待收取训练（房间物理变空闲）
    slots_read: bool = False  # 是否读过进驻槽位（TRAIN_FINISH 横幅页首次进房时未读）
    # 槽位读取是否可信（_read_slots_checked 的场景闸门 + 读失败闸门）。False 时
    # train_slot 的空串分不清「真空位」与「读浮窗失败」——调用方不得据此做补位/换人。
    slots_reliable: bool = False
    support_mood: Optional[float] = None  # 协助位心情（浮窗扫描，仅 reliable 时有效）
    train_mood: Optional[float] = None  # 训练位心情（浮窗扫描，仅 reliable 时有效）
    amiya_form_waiting: bool = False

    @property
    def locked(self) -> bool:
        """训练位是否锁定（gate 用）：🔴 训练中 / 🟡 待收取 都算锁定。"""
        return self.state in ("training", "waiting_collect")


# --- 纯函数：技能名/面板解析/像素计数/状态分类 ---


# 面板上的括号定界符与残渣清理统一来自 utils.skill_label（同一份表，避免两处分叉）。


def _strip_bracket_noise(text: str) -> str:
    """去掉字符串两端残留的括号字符，中间不动。"""
    return strip_panel_brackets(text).strip()


_joint_panel_cache = None


def _joint_panel_candidates():
    """干员名候选，按名字长度倒序。

    用于「只有左括号、右括号丢了」时的名字边界消歧：右括号没了就没有定界符，
    单靠字符串切不出名字到哪结束，改成拿「干员名 + 技能名」这一对回查
    `skill_data.json` 校验；同名多形态由技能真名消歧。
    """
    global _joint_panel_cache
    if _joint_panel_cache is None:
        try:
            from arknights_mower.utils.mastery_recommendation import get_skill_data

            characters = get_skill_data().get("characters", {})
        except Exception:
            characters = {}
        _joint_panel_cache = sorted(
            {char["name"] for char in characters.values() if char.get("name")},
            key=len,
            reverse=True,
        )
    return _joint_panel_cache


def _split_name_by_skill_data(remainder, skip_leading_noise=False):
    """在 `remainder` 上做「干员名 + 技能名」联合匹配，返回 (干员名, 技能名)。

    有括号的残缺串（`[泡泡“挨打”`）用：逐个试已知干员名做前缀，再用该干员的技能池
    校验剩下的部分（`resolve_panel_skill` 只在无歧义唯一命中时才给序号）。命中即
    返回；都不中就返回 None，交回调用方按原语义当纯技能名处理。

    `skip_leading_noise` 给「定界符没切出来」的形态用：那种串没有可依据的左括号，
    OCR 前置的噪点（引号/×/残留符号）会顶在名字前面，纯前缀匹配会全部落空。打开后
    从第一个中日韩字符起试，最多退到该位置（名字含非汉字的干员靠括号分支覆盖，
    不指望这一支）。

    返回前把名字两侧及技能名开头残留的括号字符清掉——没预料到的括号形、或只读到
    半个括号时，残渣会粘在切分结果上，技能名带残渣会导致下游技能比对直接失败。
    """
    if not remainder:
        return None
    from arknights_mower.utils.skill_label import resolve_panel_skill

    start = 0
    if skip_leading_noise:
        first_cjk = next(
            (i for i, ch in enumerate(remainder) if "\u4e00" <= ch <= "\u9fff"), -1
        )
        if first_cjk == -1:
            return None
        start = first_cjk
    for name in _joint_panel_candidates():
        if not remainder.startswith(name, start):
            continue
        rest = remainder[start + len(name) :].strip()
        rest = _strip_bracket_noise(rest)
        if rest and resolve_panel_skill(name, rest) is not None:
            return name, rest
    return None


def _parse_panel_text(text):
    """`[干员名]技能名` → (干员名, 技能名)。无方括号视为纯技能名。

    OCR 常在括号前带噪声（前置引号/残缺字符/零宽字符），旧逻辑要求 `[` 恰为首字符，
    噪声一前置就把整串 `[干员]技能` 当纯技能名返回 → 干员名被误判不可读 → 状态矩阵走
    ocr_fail → 5 次重读仍不一致 → 保守训练中。改为「找第一个左括号」：括号前的噪声丢弃，
    括号内容作干员名、其后作技能名——信息 OCR 其实已读到，不因噪声丢失。
    同时兼容全角括号（【】、［］）、OCR 把方括号读成其它括号形（花括号/直角/书名号/
    圆括号等，见 PANEL_LEFT_BRACKETS）以及混合括号（如 `[干员】`）。
    左括号整个丢了（`干员]技能`，OCR 在符号边界处漏字）时，右括号左边的文本作干员名、
    其后作技能名——右括号左边只可能是干员名（`skill_data.json` 的 1147 条技能名条目
    实测零条含方括号，见 §8.2），不靠干员表猜断点。
    括号残缺到没有定界符可用时（右括号丢、左括号还在的 `[泡泡“挨打”`；两个括号都丢的
    `泡泡“挨打”`）改走 `_split_name_by_skill_data` 的「干员名 + 技能名」联合回查
    （后者另开 skip_leading_noise 从首个汉字起试）。实机日志
    `干员=空 技能=[泡泡】“挨打”` 就是右括号丢这一种，名字与技能其实都还在串里。
    校验不中时名字仍为空，行为与原语义一致（当纯技能名交回上层，照常走重试→保守）。
    """
    if not text:
        return "", ""
    t = str(text).strip()
    left_brackets = PANEL_LEFT_BRACKETS
    right_brackets = PANEL_RIGHT_BRACKETS

    def _first(chars, begin=0):
        for i in range(begin, len(t)):
            if t[i] in chars:
                return i
        return -1

    def _clean(name, skill):
        # 名字两侧与技能名开头残留的括号字符（没预料到的括号形、或只读到半个括号时
        # 会粘上来）统一清掉：技能名带残渣会让下游技能比对直接失败。
        return _strip_bracket_noise(name), _strip_bracket_noise(skill)

    start = _first(left_brackets)
    if start != -1:
        end = _first(right_brackets, start + 1)
        if end != -1:
            return _clean(t[start + 1 : end], t[end + 1 :])
        matched = _split_name_by_skill_data(t[start + 1 :].strip())
        if matched is not None:
            return matched
    else:
        end = _first(right_brackets)
        if end != -1:
            # 右括号左边含噪声（`“干员]技能`）时名字会带上噪声（`“干员`），调用方按
            # 「不在干员表」处理：不当作计划干员，该走的重读照走。右括号打头（无名字）
            # 不切，交回旧口径当纯技能名。
            name = _strip_bracket_noise(t[:end])
            if name:
                return name, _strip_bracket_noise(t[end + 1 :])
        else:
            matched = _split_name_by_skill_data(t, skip_leading_noise=True)
            if matched is not None:
                return matched
    return "", t


def _box_is_lit(img, box, brightness=None, lit_ratio=None, inset=PIP_INSET):
    """单颗专精星判亮：在框内缩进 inset 像素的内核区域统计亮像素占比。

    35x35 的框只装一颗圆（占框约六成），缩进避开圆的抗锯齿边缘和框线；
    亮像素占比 ≥ lit_ratio 计为点亮。
    """
    import numpy as np

    (x0, y0), (x1, y1) = box
    x0, y0 = x0 + inset, y0 + inset
    x1, y1 = x1 - inset, y1 - inset
    if x1 <= x0 or y1 <= y0:
        return False
    seg = img[y0:y1, x0:x1]
    if seg.size == 0:
        return False
    brightness = brightness if brightness is not None else PIP_BRIGHTNESS
    lit_ratio = lit_ratio if lit_ratio is not None else PIP_LIT_RATIO
    if seg.ndim == 3:
        gray = np.mean(seg.astype(np.float32), axis=2)
    else:
        gray = seg.astype(np.float32)
    return float((gray > brightness).mean()) >= lit_ratio


def classify_room_state(scene, countdown_state, identity_present, icon_lit) -> str:
    """纯函数：场景 + 三态倒计时 + 干员/技能存在性 + 图标亮点 → 房间状态（§4.3）。

    - TRAIN_FINISH → 🟡 waiting_collect
    - TRAIN_MAIN：
      - 倒计时为 0（00:00:00）→ 🟡 waiting_collect（完成房间不再被当空房重置重开）
      - 倒计时非 0 + 名存在 + 有亮点 → 🔴 training（训练中）
      - 其余组合 → "ocr_fail"（读取器原地重试 5 次，仍不一致保守训练中）
    - 其他房内场景保守视为占用（🔴）。

    ⚪ empty（空闲）**不在这里判**：那三项都是否定式证据（「没读到」不等于「读到了
    空」），三项全否只能说明这次没读到东西。空闲要的是正证据——「空闲中」模板，由
    `_classify_panel` 优先判定；模板没命中就保守按训练中（`ocr_fail` → 重试 → 保守），
    绝不动数据库、绝不换人开训。
    """
    if scene == Scene.TRAIN_FINISH:
        return "waiting_collect"
    if scene == Scene.TRAIN_MAIN:
        if countdown_state == "zero":
            return "waiting_collect"
        if countdown_state == "active" and identity_present and icon_lit:
            return "training"
        return "ocr_fail"
    return "training"


# --- 读取原语 ---


def _idle_marker_visible(solver) -> bool:
    """主页面左下角是否显示「空闲中」标记（训练位没在专精）。

    模板与 scope/阈值见 recognize.find 的 training_idle 分支。只做模板
    匹配，不额外截图——用的是最近一次 recog.update() 的画面，与同一次读出的面板文本、
    专精图标同源。

    命中与未命中都记一条 debug 日志（定案 6）：阈值 0.45 的取舍要靠「漏检率」数据说话，
    此前只有命中才留痕，跑一段两份都有的日志之后再谈要不要调。

    读不到/异常一律返回 False（不采信）。
    """
    try:
        hit = bool(solver.find("training_idle"))
    except (MowerExit, DeviceRecoveryError):
        raise
    except Exception as e:
        logger.debug(f"空闲标记读取失败: {e}")
        return False
    logger.debug(f"[mastery] 「空闲中」标记{'命中' if hit else '未命中'}")
    return hit


def _read_train_countdown3(solver):
    """三态倒计时读取（§4.2）：返回 (state, end_time)。

    - state="active"：读到非 0 秒，end_time=结束时刻；
    - state="zero"：读到 00:00:00，end_time=None；
    - state="failed"：读失败（OCR 无结果），end_time=None。
    不再把读失败和 00:00:00 都压成 now（旧 double_read_time 三态缺失）。
    """
    try:
        seconds = solver.read_time(COUNTDOWN_REGION, None)
    except (MowerExit, DeviceRecoveryError):
        raise
    except Exception as e:
        logger.debug(f"倒计时读取异常: {e}")
        return "failed", None
    if seconds is None:
        return "failed", None
    if seconds <= 0:
        return "zero", None
    return "active", datetime.now() + timedelta(seconds=seconds)


def _read_train_countdown(solver) -> Optional[datetime]:
    """兼容旧契约（start 流程/占用判定用）：仅返回「有值」的结束时刻；为0/读失败 → None。"""
    state, end = _read_train_countdown3(solver)
    return end if state == "active" else None


def _count_lit_mastery_icons(solver, img=None) -> int:
    if img is None:
        img = getattr(getattr(solver, "recog", None), "img", None)
    if img is None:
        return 0
    return sum(1 for box in MASTERY_ICON_PIPS if _box_is_lit(img, box))


def _read_slot_mastery_tier(solver, skill_index):
    """读技能选择页目标技能槽的专精档位（亮灯计数），用于已到target检测。

    按 SKILL_SLOT_PIPS[skill_index] 的三颗星（专一顶/专二右下/专三左下）逐框
    判亮计数 → 0-3。读失败（无此技能/无截图/异常）→ 返回 None，调用方
    保守处理：保持 idle 重排退出，绝不盲点技能行（可能重训已到 target 的档位）。
    """
    boxes = SKILL_SLOT_PIPS.get(skill_index)
    if boxes is None:
        return None
    try:
        img = getattr(getattr(solver, "recog", None), "img", None)
        if img is None:
            return None
        return sum(1 for box in boxes if _box_is_lit(img, box))
    except Exception:
        # 读不到（非数组/越界等）→ 返回 None，调用方保守处理（保持 idle 重排）
        return None


def read_amiya_skill_available(solver, plan):
    """Confirm the requested skill or another form; unreadable text stays unknown."""
    from arknights_mower.utils import rapidocr
    from arknights_mower.utils.csleep import MowerExit
    from arknights_mower.utils.device.recovery import DeviceRecoveryError
    from arknights_mower.utils.mastery_recommendation import get_skill_data
    from arknights_mower.utils.skill_label import normalize_skill_text

    characters = get_skill_data().get("characters", {})
    names = {}
    for cid in AMIYA_FORM_IDS:
        for index, skill in enumerate(characters.get(cid, {}).get("skills", [])):
            name = normalize_skill_text(skill.get("name")).replace("·", "")
            if name:
                names[name] = (cid, index)
    requested = (plan["char_id"], plan["skill_index"])
    for attempt in range(3):
        if solver.train_scene() != Scene.TRAIN_SKILL_SELECT:
            return None
        image = cropimg(solver.recog.img, AMIYA_SKILL_LIST_REGION)
        try:
            results, _ = rapidocr.engine(
                image, use_det=True, use_cls=False, use_rec=True
            )
        except (MowerExit, DeviceRecoveryError):
            raise
        except Exception as exc:
            logger.debug(f"阿米娅技能名本次读取失败：{exc}")
            results = None
        matches = set()
        for box, text, confidence in results or []:
            key = normalize_skill_text(text).replace("·", "")
            match = names.get(key)
            row = int(sum(point[1] for point in box) / len(box) / 316)
            if confidence >= 0.8 and match and match[1] == row:
                matches.add(match)
        forms = {cid for cid, _ in matches}
        if len(forms) == 1:
            if plan["char_id"] not in forms:
                return False
            if requested in matches:
                return True
        if attempt < 2:
            solver.sleep(0.5)
            solver.recog.update()
    return None


def _schedule_amiya_form_recheck(solver, plan):
    _upsert_skill_upgrade_task(
        solver,
        datetime.now() + ARRANGING_RETRY_BUFFER,
        meta_data=f"{_plan_label(plan)} 检查升变技能",
        plan_key=str(plan["id"]),
    )


def _check_pending_amiya_form(solver, room, *, observe_only=False):
    """保留待升变组合的保护，并在专精流程中核对所需技能。"""
    from arknights_mower.utils.csleep import MowerExit
    from arknights_mower.utils.device.recovery import DeviceRecoveryError
    from arknights_mower.utils.mastery_db import (
        get_all_plans,
        get_plan_by_id,
        update_plan_status,
    )

    pending_id = getattr(solver, "amiya_pending_plan_id", None)
    if not isinstance(pending_id, int):
        if not (
            room.slots_reliable
            and room.state == "empty"
            and room.train_slot == "阿米娅"
            and room.support_slot in PROTECT_OPERATORS
        ):
            return
        pending = next(
            (
                p
                for p in get_all_plans()
                if p["status"] == "idle"
                and p["char_id"] in AMIYA_FORM_IDS
                and p.get("failed_reason") == AMIYA_FORM_WAIT_REASON
            ),
            None,
        )
        if pending is None:
            return
        pending_id = pending["id"]
        if not observe_only:
            solver.amiya_pending_plan_id = pending_id
    plan = get_plan_by_id(pending_id)
    if not plan or plan["status"] in ("completed", "failed"):
        if not observe_only:
            solver.amiya_pending_plan_id = None
        return
    if observe_only:
        # 只保持待升变组合的保护，技能核对与任务队列留给专精流程。
        if not room.slots_reliable or (
            room.train_slot == "阿米娅" and room.support_slot in PROTECT_OPERATORS
        ):
            room.amiya_form_waiting = True
            room.protected = True
        return
    if not room.slots_reliable:
        room.amiya_form_waiting = True
    elif room.train_slot != "阿米娅" or room.support_slot not in PROTECT_OPERATORS:
        solver.amiya_pending_plan_id = None
        return
    elif room.state == "empty":
        solver.tap((solver.recog.w * 0.05, solver.recog.h * 0.95), interval=0.5)
        try:
            for _ in range(5):
                if solver.train_scene() == Scene.TRAIN_SKILL_SELECT:
                    break
                solver.sleep(0.5)
            available = read_amiya_skill_available(solver, plan)
        except (MowerExit, DeviceRecoveryError):
            raise
        except Exception as exc:
            logger.warning(f"阿米娅升变本次检查失败：{exc}")
            available = None
        returned = _back_to_train_main(solver)
        if available is True and returned:
            update_plan_status(plan["id"], "idle", failed_reason="")
            solver.amiya_pending_plan_id = None
            _schedule_scan_start(solver, plan)
            return
        if available is not True:
            from arknights_mower.solvers.mastery import _notify_amiya_form_wait

            _notify_amiya_form_wait(
                plan,
                available,
                holding=True,
                screenshot_source=getattr(solver, "device", None),
            )
        room.amiya_form_waiting = True
    elif _plan_matches_room(plan, room):
        solver.amiya_pending_plan_id = None
        return
    else:
        room.amiya_form_waiting = True
    room.protected = True
    _schedule_amiya_form_recheck(solver, plan)


def _read_panel_text(solver, img=None) -> RoomPanel:
    """主面板姓名由完整模板确认，技能保留 OCR 与模板校验。"""
    from arknights_mower.utils.mastery_recommendation import get_skill_data

    if img is None:
        try:
            solver.recog.update()
            img = solver.recog.img
        except (MowerExit, DeviceRecoveryError):
            raise
        except Exception as e:
            logger.debug(f"面板截图失败: {e}")
            return RoomPanel()
    data = get_skill_data()
    region = cropimg(img, PANEL_REGION)
    operator_name = recognize_operator(region, data)
    if not operator_name:
        return RoomPanel()
    try:
        text = solver.read_screen(img, type="text", cord=PANEL_REGION)
    except (MowerExit, DeviceRecoveryError):
        raise
    except Exception as e:
        logger.debug(f"面板技能 OCR 失败: {e}")
        return RoomPanel(operator_name=operator_name)
    _, skill_name = _parse_panel_text(text)
    if operator_name in agent_list:
        # OCR can confidently drop one character (e.g. 沙缚镣锁 → 沙缚锁).
        # Compare the same pixels with this operator's known skill templates.
        # Only named skill rosters can make a failed template check meaningful;
        # operators absent from skill_data keep the OCR-only behavior.
        has_named_skills = any(
            any(s.get("name") for s in c.get("skills", []))
            for c in data.get("characters", {}).values()
            if c.get("name") == operator_name
        )
        if has_named_skills:
            ocr_skill_index = resolve_panel_skill(operator_name, skill_name)
            result = recognize_skill(region, operator_name, data)
            if result is not None:
                if ocr_skill_index is None:
                    logger.info(
                        f"训练室面板模板纠正技能：{operator_name} {skill_name!r} → "
                        f"{result.name}（姓名 {result.name_score:.3f}，"
                        f"技能 {result.skill_score:.3f}，差距 {result.margin:.3f}）"
                    )
                    skill_name = result.name
                elif result.index != ocr_skill_index or not panel_skill_matches(
                    skill_name, result.name
                ):
                    logger.warning(
                        f"训练室技能 OCR 与模板冲突：{operator_name} "
                        f"OCR={skill_name!r}，模板={result.name}，本次按未知处理"
                    )
                    skill_name = ""
            elif ocr_skill_index is None:
                fuzzy = resolve_panel_skill_fuzzy(operator_name, skill_name)
                if fuzzy is not None:
                    logger.info(
                        f"训练室面板近似纠正技能：{operator_name} {skill_name!r} → "
                        f"{fuzzy[1]}"
                    )
                    skill_name = fuzzy[1]
                else:
                    logger.debug(
                        f"训练室技能 OCR 未能由模板确认：{operator_name} {skill_name!r}"
                    )
                    skill_name = ""
    return RoomPanel(operator_name=operator_name, skill_name=skill_name)


def read_main_panel(solver, img=None) -> Optional[RoomPanel]:
    """读主页面面板：干员名/技能名/专精图标档位/三态倒计时。

    顺序（定案 3）：「空闲中」模板匹配提到最前——命中就直接判空闲，面板文字、专精
    图标、倒计时三项都不读（正证据优先，而且省掉倒计时那次最多 5 次的重试）；没命中
    才读那三项。

    画面必须还是训练室主界面，读数才算数：返回 None = 「这张图不在训练室主界面」。
    调用方拿到 None 一律走保守分支（按训练中处理），不得把面板区域当通用区域读。

    为什么要在这里再确认一次画面：本函数只是读取链条的一环，链条要 5 次重试、每次
    重新截图，整段可能持续数秒。画面在这期间被换掉时，非主页面的左下角不是主面板
    （219 技能选择页那里是协助位天赋文本），会被 OCR 当成身份/倒计时读出来，凭空
    造出「干员名不符」或「读到了空」的结论。宁可作废这一次读数。

    img 由调用方传入时不做这次确认：「空闲中」模板与画面确认走的都是 `solver.find` /
    `solver.train_scene()`，判的是 `recog.img`（当前屏），而 OCR 读的是传入的 `img`——
    两张图不保证同帧，拿旧帧的判据去否掉新帧的读数只会把有效读数误作废、把非空闲房
    误判成空闲。传入 img 的调用方对场景与标记自行负责（生产路径都传 `img=None`，即由
    本函数自己截图，那时两张图才保证同源）。
    """
    current_frame = img is None
    if current_frame:
        solver.recog.update()
        img = solver.recog.img
        scene = solver.train_scene()
        if scene != Scene.TRAIN_MAIN:
            logger.warning(
                f"[mastery] 读面板时画面不是训练室主界面（{scene}），本次读数作废"
            )
            return None
        if _idle_marker_visible(solver):
            # 「空闲中」是游戏直接给出的正证据，优先级最高的空闲判据，命中即判空闲。
            logger.debug("[mastery] 检测到「空闲中」标记，直接判空闲，面板三项不读")
            panel = RoomPanel()
            panel.idle_marker = True
            solver.last_mastery_observation = datetime.now()
            return panel
    panel = _read_panel_text(solver, img)
    panel.mastery_tier = _count_lit_mastery_icons(solver, img)
    state, countdown = _read_train_countdown3(solver)
    panel.countdown_state = state
    panel.countdown = countdown
    if (
        current_frame
        and panel.operator_name
        and panel.skill_name
        and panel.mastery_tier >= 1
        and state in ("active", "zero")
    ):
        solver.last_mastery_observation = datetime.now()
    return panel


def _close_room_detail(solver, max_retries=3):
    """关进驻详情浮窗回训练室主界面：点浮窗关闭按钮（arrange_check_in_on）。

    205 是基建放大视角，back() 会退到基建主界面而非训练室主界面（graph.py:
    INFRA_DETAILS→INFRA_MAIN），专精流程一律用点关闭按钮的方式关浮窗。
    浮窗开着时画面出现 arrange_check_in_on（浮窗上的关闭按钮），点它关浮窗。
    """
    for _ in range(max_retries):
        pos = solver.find("arrange_check_in_on")
        if pos:
            solver.tap(pos, interval=0.5)
            return True
        solver.sleep(0.5)
    return False


def _settle_in_room(solver, max_iters=15) -> int:
    """把场景稳定到房内可判定状态（TRAIN_MAIN / TRAIN_FINISH / 其他房内场景）。

    瞬态场景（未连接/未知/基建首页/详情浮层）循环收敛；稳定房内场景立即返回。
    """
    transient = (
        Scene.INFRA_MAIN,
        Scene.INFRA_DETAILS,
        Scene.CONNECTING,
        Scene.UNKNOWN,
    )
    for _ in range(max_iters):
        scene = solver.train_scene()
        if scene not in transient:
            return scene
        if scene == Scene.INFRA_MAIN:
            solver.enter_room("train")
        elif scene == Scene.INFRA_DETAILS:
            _close_room_detail(solver)
        else:
            solver.sleep()
    return solver.train_scene()


def _read_slots_raw(solver):
    """消费公共读房入口校验过的两槽观察；失败不能当作空位。"""
    try:
        scan = solver.get_agent_from_room("train")
    except (MowerExit, DeviceRecoveryError):
        raise
    except Exception as e:
        logger.debug(f"进驻详情读取失败: {e}")
        return [], False
    if not isinstance(scan, list):
        logger.debug(f"进驻详情返回非列表: {type(scan)}")
        return [], False
    return scan, True


def _read_slots_checked(solver):
    """返回可信协助位、训练位和心情观察，随后关闭进驻详情。

    公共读房入口在修改实际缓存前校验场景与两槽身份。读取失败返回
    reliable=False；关窗或离开训练室属于导航失败，不否决已提交的可信观察。
    """
    popup_is_ours = False
    try:
        scene = solver.train_scene()
        if scene == Scene.INFRA_DETAILS:
            try:
                popup_is_ours = solver.detect_room() == "train"
            except (MowerExit, DeviceRecoveryError):
                raise
            except Exception:
                popup_is_ours = False
            if popup_is_ours:
                logger.debug("[mastery] 浮窗已开且门牌是训练室，就地读槽位")
            else:
                _close_room_detail(solver)
                scene = solver.train_scene()
        if not popup_is_ours and scene != Scene.TRAIN_MAIN:
            logger.debug(f"[mastery] 读槽位前置场景不符：{scene}，不读")
            return "", "", [], False
    except (MowerExit, DeviceRecoveryError):
        raise
    except Exception:
        return "", "", [], False
    scan, reliable = _read_slots_raw(solver)
    scene = solver.train_scene()
    if scene == Scene.INFRA_DETAILS:
        if not _close_room_detail(solver):
            raise RecognizeError("训练室进驻详情未关闭")
    elif scene != Scene.TRAIN_MAIN:
        raise RecognizeError("读取槽位后离开训练室")
    if not reliable or len(scan) != 2:
        return "", "", scan, False
    return scan[0].get("agent", ""), scan[1].get("agent", ""), scan, reliable


def _train_slot_has_mastery(solver, train_slot) -> bool:
    """§5.2 空闲保护深读：进技能选择页读训练位干员所有技能。

    只读训练位干员实际拥有的技能，避免把空技能槽背景当成专精亮点。
    有专一/专二 → True（保护，不能动）；全专三或专0 → False（可动）；
    技能数量未知、进不去技能页或读不到档位 → 保守 True（保护）。
    进入技能选择页后，finally 保证必定 back 回 TRAIN_MAIN 并等待转场。
    """
    entered_skill_select = False
    try:
        from arknights_mower.utils.mastery_recommendation import get_skill_data

        char_id = _resolve_operator_char_id(train_slot)
        skills = get_skill_data().get("characters", {}).get(char_id, {}).get("skills")
        if not isinstance(skills, list) or not 1 <= len(skills) <= len(SKILL_SLOT_PIPS):
            return True
        scene = solver.train_scene()
        if scene == Scene.TRAIN_MAIN:
            solver.tap((solver.recog.w * 0.05, solver.recog.h * 0.95), interval=0.5)
            for _ in range(5):
                if solver.train_scene() == Scene.TRAIN_SKILL_SELECT:
                    entered_skill_select = True
                    break
                solver.sleep(0.5)
            else:
                return True
        elif scene == Scene.TRAIN_SKILL_SELECT:
            entered_skill_select = True
        else:
            return True

        if solver.train_scene() != Scene.TRAIN_SKILL_SELECT:
            return True

        for idx in range(len(skills)):
            tier = _read_slot_mastery_tier(solver, idx)
            if tier is None:
                return True  # 读不到 → 保守保护
            if tier in (1, 2):
                return True
        return False
    except Exception:
        return True
    finally:
        if entered_skill_select:
            try:
                _back_to_train_main(solver)
            except Exception:
                pass


def _back_to_train_main(solver, max_retries: int = 5, interval: float = 0.5) -> bool:
    """从次级界面（如技能选择页）返回训练室主界面，轮询确认场景转场。"""
    solver.back()
    for _ in range(max_retries):
        if solver.train_scene() == Scene.TRAIN_MAIN:
            return True
        solver.sleep(interval)
    return False


def _compute_protected(solver, room, scan_plan=None) -> bool:
    """§4.4 保护检查（现读现判）：协助位为逻各斯/艾丽妮时房间受保护。

    - 待收取：仅非专三（链未走完）保护；专三完成 → §5.3 第1格「无论如何不保护 → 可排班」；
    - 空闲 + 训练位有人 → 深读技能页，有专一/专二 → 保护；全专三/专0 → 可动；
    - 空闲 + 训练位没人 → 可排班。
    - 计划干员匹配不解除保护；同一训练位干员可以开始其他技能。
    每次排班进训练室重读重判，条件一变自动解除；自动合成或自动专精关闭时保护全停（§7.3）。
    """
    if not config.conf.mastery_enabled:
        return False
    if room.support_slot not in PROTECT_OPERATORS:
        return False
    if room.state == "waiting_collect":
        return room.panel.mastery_tier != 3
    if room.state == "empty":
        if not room.train_slot:
            return False
        return _train_slot_has_mastery(solver, room.train_slot)
    return False


def _classify_panel(solver, panel) -> str:
    """主面板 → 状态矩阵分类（含「空闲中」正证据与 training_completed 模板兜底）。

    panel 为 None = 读的时候画面不在训练室主界面（见 read_main_panel）→ ocr_fail，
    交给重试循环；重试也拿不到主界面时由调用方保守按训练中处理。
    """
    if panel is None:
        return "ocr_fail"
    if panel.idle_marker:
        # 「空闲中」模板命中 = 游戏直接给出的空闲正证据，优先级最高（定案 3）
        return "empty"
    state = classify_room_state(
        Scene.TRAIN_MAIN,
        panel.countdown_state,
        bool(panel.operator_name and panel.skill_name),
        panel.mastery_tier > 0,
    )
    if state == "ocr_fail" and solver.find("training_completed"):
        # "刚完成"的 TRAIN_MAIN（训练完成横幅）→ 🟡 待收取。横幅和「空闲中」标记一样
        # 是正证据，可以盖过「三项都没读出来」的保守结论；否则这条兜底会随
        # classify_room_state 不再返回 empty 一起失效。
        state = "waiting_collect"
    return state


def _fill_slots_and_protection(
    solver, room, want_mood=False, scan_plan=None, *, observe_only=False
):
    # enable_mastery OFF：槽位/保护无人消费（reconcile 被 gate、_compute_protected 恒 False），
    # 不白开进驻浮窗（§7.3 防卡检查只看 locked，面板态即可）。
    if config.conf.mastery_enabled:
        # 直接消费 _read_slots_checked 的 reliable——「真空位」与「读失败」在
        # RoomState 里分得开，开训换人与排班 gate 都据此判空。
        room.support_slot, room.train_slot, scan, room.slots_reliable = (
            _read_slots_checked(solver)
        )
        if len(scan) >= 2 and room.slots_reliable:
            room.support_mood = scan[0].get("mood")
            room.train_mood = scan[1].get("mood")
        # 心情数据 = 同一张浮窗扫描（get_agent_from_room 原始列表，含 mood）；读失败 /
        # 浮窗没确认时 scan 为空（没有有效心情可交付）。
        mood = scan if want_mood else None
        room.slots_read = (
            True  # gate 据此区分「① 读过槽位」可复用 / TRAIN_FINISH 未读需重读
        )
    else:
        mood = None
    if config.conf.mastery_enabled:
        _check_pending_amiya_form(solver, room, observe_only=observe_only)
    if not room.amiya_form_waiting:
        room.protected = _compute_protected(solver, room, scan_plan=scan_plan)
    return mood


def _retry_ocr(solver, scan_plan=None, *, observe_only=False) -> RoomState:
    """§4.3：OCR/亮点计算失败 → 原地重试 5 次（重读截图，不点动画）。

    每一轮都重新确认画面在训练室主界面（read_main_panel 内部判，判不到返回 None）：
    画面在重试期间被换掉时读出来的东西不算数，直接结束重试、保守按训练中处理。
    仍不一致时保留训练状态；状态核对保留已有任务，并恢复缺失的换人意图。
    """
    first = None
    for i in range(5):
        panel = _safe_read_panel(solver)
        if panel is None:
            logger.warning(
                "[mastery] 重读时画面已不在训练室主界面，停止重试，保守按训练中处理"
            )
            return RoomState("training", first or RoomPanel(), read_failed=True)
        if first is None:
            first = panel
        state = _classify_panel(solver, panel)
        if state != "ocr_fail":
            room = RoomState(state, panel)
            if state in ("waiting_collect", "empty"):
                _fill_slots_and_protection(
                    solver, room, scan_plan=scan_plan, observe_only=observe_only
                )
            return room
        logger.warning(
            f"[mastery] 训练室倒计时与面板状态不一致（第{i + 1}次），重读截图"
        )
    logger.warning(
        "[mastery] 训练室倒计时与面板状态连续 5 次不一致，保守按训练中处理",
        extra={"archive_screenshots": True},
    )
    return RoomState("training", first or RoomPanel(), read_failed=True)


def read_room_state(
    solver, enter=True, want_mood=False, scan_plan=None, *, observe_only=False
):
    """进房读全部状态。enter=False 表示已在房内（排班 gate 用）。

    observe_only=True 只观察当前训练室并判保护。进房由调用方负责，离开训练室
    主界面或待收取界面时保守按读取失败处理，不重新进房或推进专精计划。

    §4.3 读全：进驻详情浮窗（协助位/训练位）+ 左下角（干员/技能/倒计时/图标）；
    按 §4.3 状态矩阵判定；OCR 失败组合原地重试 5 次，仍不一致保守训练中。
    房间停留在 TRAIN_MAIN / TRAIN_FINISH；返回 RoomState（截图权威）。
    读的过程中画面离开训练室主界面（`read_main_panel` 返回 None）→ 保守按训练中，
    不读槽位、不判空房（非主页面上的面板区与槽位都是垃圾读）。

    want_mood=True 时浮窗读槽位顺带收集心情，返回 (RoomState, mood_data)——mood_data
    为进驻浮窗槽位扫描（get_agent_from_room 返回值，含 mood，供 agent_get_mood 格式化
    mood_info）；心情取不到的状态返回空列表 []（TRAIN_FINISH 横幅页浮窗不可靠 /
    OCR 失败保守训练中只读面板）。否则返回 RoomState（不破坏现有调用）。
    """
    if enter and not observe_only:
        solver.enter_room("train")
    scene = solver.train_scene() if observe_only else _settle_in_room(solver)
    if observe_only and scene not in (Scene.TRAIN_MAIN, Scene.TRAIN_FINISH):
        room = RoomState("training", read_failed=True)
        return (room, []) if want_mood else room
    if scene == Scene.TRAIN_FINISH:
        # 完成横幅页：只读左下角面板供收取，不读进驻详情/不算保护（该页 get_agent_from_room
        # 不可靠）。保护判定等收取完成回 TRAIN_MAIN 后再读（§4.3 读全以主页面为主）。
        room = RoomState("waiting_collect", _safe_read_panel(solver) or RoomPanel())
        solver.last_mastery_observation = datetime.now()
        if config.conf.mastery_enabled:
            _check_pending_amiya_form(solver, room, observe_only=observe_only)
        return (room, []) if want_mood else room
    if scene == Scene.TRAIN_MAIN:
        panel = read_main_panel(solver)
        if panel is None:
            # 读的过程中画面离开了训练室主界面 → 这块画面上的读数不算数。保守按训练中
            # 处理，不读左下角面板、不开进驻浮窗（非主页面上的面板区域与槽位都是垃圾）。
            room = RoomState("training", RoomPanel())
            if config.conf.mastery_enabled:
                _check_pending_amiya_form(solver, room, observe_only=observe_only)
            return (room, []) if want_mood else room
        state = _classify_panel(solver, panel)
        if state == "ocr_fail":
            room = _retry_ocr(solver, scan_plan=scan_plan, observe_only=observe_only)
            if config.conf.mastery_enabled and not room.slots_read:
                _check_pending_amiya_form(solver, room, observe_only=observe_only)
            # OCR 失败路径（含重试成功后的槽位填，未带心情）→ 心情取不到
            return (room, []) if want_mood else room
        room = RoomState(state, panel)
        # training 也读槽位：判定日志要记下当时的协助位，否则倒计时读数跳变时
        # 无从对照是不是换了人（`support_slot`/`train_slot` 留空 = 没读，不是没人）。
        if want_mood or state in ("waiting_collect", "empty", "training"):
            mood = _fill_slots_and_protection(
                solver,
                room,
                want_mood=want_mood,
                scan_plan=scan_plan,
                observe_only=observe_only,
            )
            return (room, mood) if want_mood else room
        return room
    # 其他房内场景（技能选择/确认/未知/浮窗残留）→ 保守视为占用，**不读左下角面板**
    # （非 TRAIN_MAIN/220 时面板区域可能是协助位天赋文本或浮窗遮挡，读了是垃圾
    # 身份/假倒计时——219 尤其会反复 OCR 出类时间文本；空面板 = 不可读 = 匹配保守，
    # 不消费假干员/假倒计时，等下次自然进房到主页面再读）。
    room = RoomState("training", RoomPanel())
    if config.conf.mastery_enabled:
        _check_pending_amiya_form(solver, room, observe_only=observe_only)
    return (room, []) if want_mood else room


def _safe_read_panel(solver) -> Optional[RoomPanel]:
    """read_main_panel 的异常兜底：读失败 → 空面板；画面不是主界面 → None 照传。"""
    try:
        return read_main_panel(solver)
    except (MowerExit, DeviceRecoveryError):
        raise
    except Exception as e:
        logger.debug(f"面板读取失败: {e}")
        return RoomPanel()


# --- 计划匹配（截图权威） ---


def _plan_operator_matches(plan, operator_name: str) -> bool:
    if not operator_name:
        return False
    return operator_name == plan.get("char_name") or operator_name == plan.get(
        "char_id"
    )


def _plan_skill_matches(plan, operator_name, panel_skill) -> bool:
    """计划 skill_name 与面板技能文本是否一致（panel_skill 为空 → True，不可读=匹配）。

    解析器唯一命中 → 对照计划 skill_index（占位计划也能与面板真名对照）；
    计划 skill_name 是占位 `技能{N}`（真名未知）且面板解析不出 → 不算不符（
    占位符不应否决真实面板技能名；干员名已全等匹配，技能无法证伪时稳为先）；
    否则归一化包含匹配（panel ⊂ plan，容忍长名截断与 OCR 尾噪声）。
    """
    if not panel_skill:
        return True
    resolved = resolve_panel_skill(operator_name, panel_skill, plan.get("char_id"))
    if resolved is not None:
        return resolved == plan.get("skill_index")
    if is_placeholder_skill_name(plan.get("skill_name")):
        return True
    return panel_skill_matches(panel_skill, plan.get("skill_name"))


def _plan_matches_room(plan, room: RoomState) -> bool:
    """active 计划与截图是否一致：干员名必须匹配；技能可读时经 `_plan_skill_matches`。

    干员名/技能名不可读（OCR 失败）时不判不一致，防误重置（铁律：截图为准，稳为先）。
    """
    if not room.panel.operator_name:
        return True
    if not _plan_operator_matches(plan, room.panel.operator_name):
        return False
    return _plan_skill_matches(plan, room.panel.operator_name, room.panel.skill_name)


def _match_plan(plans, room: RoomState):
    """截图 (干员,技能) → 计划命中；未命中返回 None。

    failed 也纳入匹配（此前排除 → DB failed 但实际在训练时永不命中，见
    `get_reconcile_plans`）；completed 仍排除（真正终态，不恢复）。命中后按状态决定
    动作：failed/idle → 恢复 training（`_reconcile_training`），failed 待收取不接管
    （`_reconcile_waiting_collect` 守卫）。
    """
    op = room.panel.operator_name
    if not op:
        return None
    sk = room.panel.skill_name
    for p in plans:
        if p["status"] == "completed":
            continue
        if not _plan_operator_matches(p, op):
            continue
        if not _plan_skill_matches(p, op, sk):
            continue
        return p
    return None


def _can_adopt_expiry(plan, room: RoomState) -> bool:
    """B8：倒计时采纳门——面板**干员名与技能名都可读且匹配**才采纳倒计时。

    复用 `_plan_matches_room`（干员匹配 + 技能匹配）再叠加「两者都可读」：
    与 reset/通知守卫的「不可读=匹配」（C-36）语义相反——任一名不可读 → 不采纳
    （幻影/外人倒计时不得「祝福」计划，也不能认不可读的技能）。
    """
    return (
        bool(room.panel.operator_name)
        and bool(room.panel.skill_name)
        and _plan_matches_room(plan, room)
    )


def _can_recover_plan(plan, room: RoomState) -> bool:
    """恢复门：比 B8 采纳门更严——技能必须被解析器无歧义命中且等于计划 skill_index。

    恢复的后果重（failed→training 写库 + 清 failed_reason + 排收取/换人），若技能 OCR
    退化片段走 `_plan_matches_room` 的子串回退（如「技能」⊂ 所有技能名），会把同干员
    另一技能的计划误恢复。故不允许子串回退：只有 `resolve_panel_skill` 唯一命中且等于
    计划技能才恢复——截断前缀 OCR 由解析器正确解析（不受影响）；未知干员/含混片段 →
    None → 不恢复，静默等待（B8 稳为先）。
    """
    op = room.panel.operator_name
    sk = room.panel.skill_name
    if not op or not sk:
        return False
    if not _plan_operator_matches(plan, op):
        return False
    resolved = resolve_panel_skill(op, sk, plan.get("char_id"))
    return resolved is not None and resolved == plan.get("skill_index")


def _protected_trainee_matches(plan, room: RoomState) -> bool:
    """受保护房间只限制训练位干员；同一干员的技能不受此限制。"""
    if room.read_failed:
        return False
    if room.state == "waiting_collect" or room.collected:
        return _plan_operator_matches(plan, room.panel.operator_name)
    return (
        room.state == "empty"
        and room.slots_reliable
        and _plan_operator_matches(plan, room.train_slot)
    )


def _plan_label(plan) -> str:
    name = plan.get("char_name") or plan.get("char_id")
    return f"{name} {plan.get('skill_name') or format_skill_label(plan.get('skill_index', 0))}"


# --- 调度原语 ---


def discard_completed_mastery_tasks(solver):
    """按计划状态清理已完成任务及已离开开训阶段的副表依赖。"""
    from arknights_mower.utils.mastery_db import (
        get_completed_mastery_plan,
        get_plan_by_id,
    )

    completed = set()
    checked = {}
    tasks = list(solver.tasks)
    current = getattr(solver, "task", None)
    if current is not None and all(current is not task for task in tasks):
        tasks.append(current)
    for task in tasks:
        if task.type not in (TaskTypes.SKILL_UPGRADE, TaskTypes.SWAP_SUPPORT):
            continue
        key = getattr(task, "plan_key", None)
        if key is None:
            task.__dict__.pop("mastery_backup_predecessors", None)
            continue
        if str(key) not in checked:
            try:
                checked[str(key)] = get_plan_by_id(int(key))
            except (TypeError, ValueError):
                continue
        plan = checked[str(key)]
        if (
            not config.conf.mastery_enabled
            or task.type != TaskTypes.SKILL_UPGRADE
            or plan is None
            or plan["status"] != "idle"
        ):
            task.__dict__.pop("mastery_backup_predecessors", None)
        if plan and plan["status"] == "completed":
            completed.add(str(key))

    def obsolete(task):
        return (
            task.type in (TaskTypes.SKILL_UPGRADE, TaskTypes.SWAP_SUPPORT)
            and str(getattr(task, "plan_key", None)) in completed
        )

    solver.tasks[:] = [task for task in solver.tasks if not obsolete(task)]
    if current is not None and obsolete(current):
        solver.task = None
    if str(getattr(solver, "amiya_pending_plan_id", None)) in completed:
        solver.amiya_pending_plan_id = None
    room = getattr(solver, "train_room_state", None)
    if room is not None and room.panel.operator_name and room.panel.skill_name:
        index = resolve_panel_skill(room.panel.operator_name, room.panel.skill_name)
        if index is not None:
            plan = get_completed_mastery_plan(room.panel.operator_name, index)
            if plan is not None and _can_recover_plan(plan, room):
                solver.train_room_state = None


def _find_plan_task(solver, plan_key):
    """队列中该 plan_key 的一条 SKILL_UPGRADE 任务（排除当前 dispatch），无则 None。

    `_upsert_skill_upgrade_task` 用它找改期目标（按 plan_key 去重，每计划恒 ≤1 条）。
    防御：solver.tasks 可能不可迭代（测试 MagicMock）或读失败 → 按无任务处理（调用方
    走兜底/新建，不崩）。
    """
    current = getattr(solver, "task", None)
    try:
        tasks = solver.tasks
        return next(
            (
                t
                for t in tasks
                if t.type == TaskTypes.SKILL_UPGRADE
                and t is not current
                and getattr(t, "plan_key", None) == plan_key
            ),
            None,
        )
    except (AttributeError, TypeError):
        return None


def _find_swap_task(solver, plan_key):
    """队列中该计划的一条 SWAP_SUPPORT 任务（排除当前 dispatch），无则 None。

    补排去重用：SWAP 任务带 plan_key=计划ID（与 SKILL_UPGRADE 同形），避免
    reconcile 每轮进房重复补排。防御：solver.tasks 可能不可迭代 → 按无任务处理。
    """
    current = getattr(solver, "task", None)
    try:
        tasks = solver.tasks
        return next(
            (
                t
                for t in tasks
                if t.type == TaskTypes.SWAP_SUPPORT
                and t is not current
                and getattr(t, "plan_key", None) == plan_key
            ),
            None,
        )
    except (AttributeError, TypeError):
        return None


def _upsert_skill_upgrade_task(solver, target_time, meta_data="", plan_key=None):
    """入队/改期一条 SKILL_UPGRADE 任务，队列恒 ≤1 条同形任务。

    - plan_key=None：占用重检（meta_data 为描述性重读标签，形如
      `艾丽妮（三技能·风刃） 专2 重读训练室状态`；不再留空，
      任务列表不再只显示类型名）；
    - plan_key=计划ID：某计划的到点收取任务 或 仓库扫描驱动的「开始训练」任务
      （meta_data 均为描述性标签，无逻辑标记；去重按 plan_key，房间状态决定开始/收集）。
      keepalive 已删，不再有「DB 有计划就自动入队 now-task」。
    """
    task = _find_plan_task(solver, plan_key)
    if task is None:
        task = SchedulerTask(
            time=target_time, task_type=TaskTypes.SKILL_UPGRADE, meta_data=meta_data
        )
        task.plan_key = plan_key
        solver.tasks.append(task)
    else:
        if getattr(task, "execution_failure", None) or getattr(
            task, "execution_retained", False
        ):
            return
        task.time = target_time
        if meta_data:
            task.meta_data = meta_data


def _target_label(level: int) -> str:
    """专精等级中文标签：0→未专精、1→专一、2→专二、3→专三。"""
    return ("未专精", "专一", "专二", "专三")[level]


def _schedule_collect(solver, plan, execute_time, tier=None):
    """安排某计划到点收取任务；同计划已有一条时原地改时间（统一入队原语）。

    去重按 plan_key=计划ID；meta_data 存描述性标签，如
    `焰狐龙梓兰 二技能·飞翔瞪射 专一 → 专二`（当前 → 目标）。
    图标亮灯数即目标等级（亮 2 颗 = 专一→专二），可读时作目标来源，
    否则回退计划 target_level；当前档位 = 目标 - 1。
    """
    target = tier if isinstance(tier, int) and tier >= 1 else plan["target_level"]
    current = max(0, target - 1)
    label = f"{_plan_label(plan)} {_target_label(current)} → {_target_label(target)}"
    _upsert_skill_upgrade_task(
        solver, execute_time, meta_data=label, plan_key=str(plan["id"])
    )
    task = _find_plan_task(solver, str(plan["id"]))
    if task is not None:
        task.__dict__.pop("mastery_backup_predecessors", None)


def _schedule_scan_start(solver, plan, step_level=None):
    """仓库扫描确认材料后，为材料足够的 idle 计划入队「开始训练」任务。

    时间=now（扫描完尽快开练）；plan_key=计划ID 定位 + 复用 TASK-01 按 plan_key 去重
    （每计划恒 ≤1 条 SKILL_UPGRADE，重复扫描原地刷新不新增）。开始/收取/重检任务
    同形（均 plan_key 定位，房间状态决定行为：空闲→开始、待收取→收集），故无专门
    标记。计划开始训练后该任务按 plan_key 原位升级为收取任务（_schedule_collect 去重命中）。

    step_level：扫描算出的本次安排步级（current_level+1，森空岛数据），存在任务上，
    供 dispatch 传给安排流程——失败邮件要报「这次要练的专几」，不依赖现场图标。
    """
    _upsert_skill_upgrade_task(
        solver,
        datetime.now(),
        meta_data=f"{_plan_label(plan)} 开始训练",
        plan_key=str(plan["id"]),
    )
    task = _find_plan_task(solver, str(plan["id"]))
    if task is not None:
        task.step_level = step_level


# --- 矩阵动作 ---


def _queue_has_mastery_task(solver):
    """队列是否已有任一 SKILL_UPGRADE 任务（排除当前 dispatch）。

    方案 C：gate 用——待收取格只要队列有专精任务就跳过本次收集、留给队列任务收。
    不区分任务属于哪个计划（任何 SKILL_UPGRADE dispatch 进房都会收待收取格，
    _reconcile_waiting_collect 的 hit/帮收分支均收集，与任务自身 plan_key 无关），
    plan_key=None 的占用重检同理。队列空 → 照常收集（恢复兜底）。
    防御：solver.tasks 可能不可迭代（测试 MagicMock）→ 按无任务处理。
    """
    current = getattr(solver, "task", None)
    try:
        return any(
            t.type == TaskTypes.SKILL_UPGRADE and t is not current for t in solver.tasks
        )
    except (AttributeError, TypeError):
        return False


def _log_judgment(solver, room, state, action="", *, swaps=(), **extra):
    """保留训练室观察、读取可靠性与下一步动作，内部计划字段留在 DEBUG。"""
    state_map = {
        "training": "训练中",
        "waiting_collect": "待收取",
        "empty": "空闲",
        "ocr_fail": "本次未能确认训练状态",
    }
    tier_map = {1: "专精一", 2: "专精二", 3: "专精三"}
    items = [f"训练室：{state_map.get(state, state)}"]
    agents = []

    def operator(name):
        if name not in agents:
            agents.append(name)
        return f"[[operator:{name}]]"

    def slot_detail(name, mood):
        if not room.slots_read:
            return "未读取进驻详情"
        if not room.slots_reliable:
            return "未能确认进驻干员和心情"
        if not name:
            return "空位"
        return operator(name) + (
            f"，心情 {mood:.1f}" if mood is not None else "，心情未能确认"
        )

    if state == "empty":
        training = slot_detail(room.train_slot, room.train_mood)
    else:
        panel = room.panel
        observed_slots = room.slots_read and room.slots_reliable
        trainee = panel.operator_name or (room.train_slot if observed_slots else "")
        subject = operator(trainee) if trainee else ""
        if panel.skill_name:
            subject += ("的" if subject else "") + f"「{panel.skill_name}」"
        tier = tier_map.get(panel.mastery_tier, "")
        if state == "ocr_fail":
            details = [f"读到{subject}" if subject else "未能确认训练干员和技能"]
            if tier:
                if panel.skill_name:
                    details[0] += tier
                else:
                    details.append(f"读到专精档位为{tier}")
        elif state == "waiting_collect":
            details = [f"{subject}已完成{tier or '训练'}"]
        else:
            details = [f"{subject}正在{tier or '训练'}"]
        if state != "ocr_fail" and not subject:
            details.append("未能确认训练干员和技能")
        if state != "waiting_collect" and panel.countdown is not None:
            remaining = (panel.countdown - datetime.now()).total_seconds()
            details.append(f"剩余 {format_wait_duration(remaining)}")
        elif state == "ocr_fail" and panel.countdown_state == "failed":
            panel_read = panel.operator_name or panel.skill_name or tier
            details.append("剩余时间读取失败" if panel_read else "剩余时间未确认")
        if observed_slots and trainee and trainee == room.train_slot:
            mood = room.train_mood
            details.append(f"心情 {mood:.1f}" if mood is not None else "心情未能确认")
        elif not room.slots_read and state == "training":
            details.append("心情未读取")
        training = "，".join(details)
    items.append(f"训练位　{training}")
    items.append(f"协助位　{slot_detail(room.support_slot, room.support_mood)}")
    if action:
        items.append(action)
    for swap_task, original_time in swaps:
        verify_only = getattr(swap_task, "mastery_swap_verify_only", False)
        title = "协助位换人复核任务" if verify_only else "协助位换人任务"
        task_time = swap_task.time.strftime("%Y-%m-%d %H:%M:%S")
        if original_time is None:
            decision = f"已安排{title}，定于 {task_time}"
        elif original_time == swap_task.time:
            decision = f"保留{title}，原定 {task_time}"
        else:
            original = original_time.strftime("%Y-%m-%d %H:%M:%S")
            decision = f"调整{title}，原定 {original}，改为 {task_time}"
        positions = swap_task.plan.get("train") or []
        target = positions[0] if positions else ""
        if verify_only:
            items.append(f"{decision} 执行")
        elif target and target not in ("Current", "Free", "_"):
            items.append(f"{decision} 安排{operator(target)}进驻")
        elif swap_task.meta_data:
            items.append(f"{decision} 执行「{swap_task.meta_data}」")
        else:
            items.append(f"{decision} 执行，换入干员未确认")

    logger.debug("训练室判定上下文：状态=%s，附加信息=%s", state, extra)
    logger.info(
        "\n".join(items),
        extra={"log_room": "train", "log_agents": agents},
    )


def _reset_to_idle(solver, plan):
    """重置计划为 idle。退出训练室由调用方统一处理（dispatch 或排班 gate）。"""
    from arknights_mower.utils.mastery_db import update_plan_status

    logger.warning(f"Plan {plan['id']} 异常状态，重置为 idle")
    update_plan_status(plan["id"], "idle")


def _reset_fake(solver, plan, room):
    """假记录：DB active 与截图不一致 → 重置该计划 idle + 通知②。"""
    from arknights_mower.solvers.mastery_support_state import discard_route_work
    from arknights_mower.utils.email import send_message
    from arknights_mower.utils.mastery_db import should_notify, update_plan_status

    discard_route_work(plan)
    update_plan_status(plan["id"], "idle")
    if should_notify("fake_reset", str(plan["id"])):
        msg = (
            f"专精计划 {_plan_label(plan)} 与训练室实际状态不符，"
            f"已重置为待执行（截图：{room.panel.operator_name or '空房'}）"
        )
        send_message(msg, subject="专精计划状态已重置", level="WARNING")


def _update_expiry(solver, plan, room):
    """training×🔴 一致：同步训练状态与 expires_at，两者均一致时跳过写入。

    B8：本函数不校验采纳条件——两个调用点（active/hit）都先过 `_can_adopt_expiry`
    （面板干员名+技能名可读且匹配）。任一采纳漏掉该门，不可读的外人倒计时会持续
    「祝福」计划、或把 waiting_collect 无校验降回 training。
    收取由调用方在换人判定后决定；本函数只同步状态和截止时间，
    排了换人则不排收取（§5.2 半重叠消除）。
    """
    from arknights_mower.utils.mastery_db import update_plan_status

    countdown = room.panel.countdown
    if countdown is None:
        return
    expires_at = countdown.strftime("%Y-%m-%d %H:%M:%S")
    if plan.get("status") != "training" or plan.get("expires_at") != expires_at:
        update_plan_status(plan["id"], "training", expires_at=expires_at)


def _recover_to_training(solver, plan, room):
    """failed/idle 计划读到面板匹配 + 倒计时 active → 恢复 training（截图为准）。

    failed 撤销 false-failure（归属校验的误判）；同一 update_plan_status 写
    status=training + expires_at + swap_frozen=0（对齐 SM-03），并清 failed_reason。
    本地 plan dict 同步更新，供调用方继续 `_refresh_training_plan`（换人/收取）使用。
    """
    from arknights_mower.utils.mastery_db import update_plan_status

    prev = plan["status"]
    countdown = room.panel.countdown
    expires_at = (
        countdown.strftime("%Y-%m-%d %H:%M:%S") if countdown is not None else None
    )
    update_plan_status(
        plan["id"],
        "training",
        expires_at=expires_at,
        swap_frozen=0,
        failed_reason="",  # 清 false-failure 原因（update_plan_status 仅非 None 才写）
    )
    plan["status"] = "training"
    plan["swap_frozen"] = 0
    plan["failed_reason"] = None
    if expires_at is not None:
        plan["expires_at"] = expires_at
    logger.info(
        f"[mastery] #98 截图为准：{_plan_label(plan)} 由 {prev} 恢复为 training"
        f"（面板匹配 + 倒计时 {expires_at}）"
    )


def _refresh_training_plan(solver, plan, room):
    """training×一致（采纳门通过）：B8 采纳倒计时 + 半重叠消除。

    先写 expires_at（同值跳过 DB 写），再跑换人判定（_maybe_recover_swap：重启补排 /
    陌生人纠错）；排了换人（或队列已有换人任务）就不排收取，没排换人才排收取——
    消除「收取+换人两任务同队列」的中间态（§5.2，排了换人等 SWAP 完成后重读再排收取）。
    """
    from arknights_mower.utils.mastery_support_types import (
        SupportPlanError,
        TrainingObservationError,
    )

    _update_expiry(solver, plan, room)
    try:
        if room.slots_reliable:
            from arknights_mower.solvers.mastery_support_state import (
                record_route_work,
                refresh_end,
            )
            from arknights_mower.utils.mastery_support import stage_for

            level = room.panel.mastery_tier
            if has_planned_supports(plan) and plan.get("swap_frozen"):
                route = stage_for(plan, level)
                if route and route.get("working_operator") == room.support_slot:
                    refresh_end(plan, level, room.panel.countdown)
            elif not config.conf.assistant_follows_schedule:
                record_route_work(
                    plan,
                    level,
                    (room.support_slot, room.train_slot),
                    room.panel.countdown,
                )
        if not _maybe_recover_swap(solver, plan, room):
            countdown = room.panel.countdown
            if countdown is not None:
                _schedule_collect(solver, plan, countdown, tier=room.panel.mastery_tier)
    except (TrainingObservationError, SupportPlanError) as exc:
        _queue_swap_verification(solver, plan)
        logger.warning("训练协助方案未确认，保留待核验的换人任务：%s", exc)


def _queue_swap_verification(solver, plan):
    plan_key = str(plan["id"])
    for task in solver.tasks:
        if (
            task.type == TaskTypes.SWAP_SUPPORT
            and str(getattr(task, "plan_key", None)) == plan_key
        ):
            return task
    task = SchedulerTask(
        time=datetime.now(),
        task_type=TaskTypes.SWAP_SUPPORT,
        meta_data=f"{_plan_label(plan)} 复核协助位换人",
    )
    task.plan_key = plan_key
    task.mastery_swap_verify_only = True
    solver.tasks.append(task)
    return task


def _restore_unconfirmed_swap(solver, plan):
    """Restore missing work without treating persisted timing as an observation."""
    if (
        plan is None
        or plan.get("status") != "training"
        or plan.get("swap_frozen")
        or not config.conf.mastery_enabled
        or config.conf.assistant_follows_schedule
    ):
        return
    plan_key = str(plan["id"])
    if any(
        task.type == TaskTypes.SWAP_SUPPORT
        and str(getattr(task, "plan_key", None)) == plan_key
        for task in solver.tasks
    ):
        return

    from arknights_mower.utils.mastery_order import halving_successor
    from arknights_mower.utils.mastery_support_types import decode_json, stage_for

    if has_planned_supports(plan):
        runtime = decode_json(plan.get("support_runtime")) or {}
        level = runtime.get("level")
        route = stage_for(plan, level) if isinstance(level, int) else None
        if route:
            if (
                not route.get("swap_target")
                or not halving_successor(plan, level)
                or route.get("working_operator") == route["swap_target"]
            ):
                return
            try:
                deadline = datetime.fromisoformat(plan.get("expires_at") or "")
            except (TypeError, ValueError):
                deadline = None
            if deadline is not None:
                from arknights_mower.solvers.mastery_support_state import (
                    schedule_support_swap,
                )

                if schedule_support_swap(solver, plan, deadline, level) is not None:
                    return
            routes = [route]
        else:
            routes = (decode_json(plan["support_plan"]) or {}).get("stages", [])
            routes = [
                route for route in routes if halving_successor(plan, route.get("level"))
            ]
    else:
        from arknights_mower.solvers.mastery import _get_plan_route

        routes = [
            _get_plan_route(plan, level) for level in range(1, plan["target_level"] + 1)
        ]
    if not any(route and route.get("swap_target") for route in routes) and all(
        route is not None for route in routes
    ):
        return

    _queue_swap_verification(solver, plan)
    logger.info(f"训练室面板未确认，恢复待核验的换人任务 id={plan['id']}")


def _maybe_recover_swap(solver, plan, room) -> bool:
    """重启恢复 training×一致 时补排丢失的 SWAP_SUPPORT；陌生人协助位纠错。

    只补排任务（短动作，不碰房间、不退出）；实际读协助位/纠错/换人由 SWAP dispatch
    的 `run_swap_support` 完成——补排直接复用 `_schedule_swap_if_needed`，
    换人公式/路线判定口径与正常排程完全一致，不重复实现。
    门控（照搬 run_swap_support / _schedule_swap_if_needed）：
    - 自动专精生效、非跟随排班（协助位归排班系统管）；
    - swap_frozen=1（换人已完成）→ 跳过；
    - 队列已有同计划 SWAP 任务 → 半程换人不重复排（去重，重启恢复的队列可能还留着旧任务）；
    - 倒计时可读且 `calc_swap_threshold` 判剩余够（<5h 不补排）→ 补排 SWAP 任务。
    判陌生人时**自己读协助位**（作为读房的一部分，铁律 3 一次进房做完全部；
    不依赖排班读心情的数据——数据未留存、时间点不可控）——协助位 ∉ {operator,
    swap_target}（陌生人/坐错）且队列无换人任务 → 排一个纠错任务（派发走
    run_swap_support：先纠成路线 operator，重读倒计时判值不值得再换 swap_target）。
    无后续减半需求或时间不足的步仍纠正协助位为路线人。
    已减半（协助位 == swap_target）→ 不再排换人，只排收取。
    协助位**可靠地空着**（`_read_slots_checked` 读成功，读失败不算空）同样需纠——
    确保一条 plan_key=id SWAP 任务现在执行（`_upsert_swap_task_now`，已有则改到 now）；
    dispatch 时按 calc_swap_threshold(0,...) 一步定夺放 operator 还是 swap_target
    （不再排独立 fill-{id} 补位任务）。已减半（协助位 == swap_target）→ 不排换人。
    返回 True = 已排补位/换人任务（或队列已有）→ 调用方不排收取。
    """
    from arknights_mower.utils import config
    from arknights_mower.utils.mastery_order import basic_mastery_successor

    if not config.conf.mastery_enabled:
        return False
    if config.conf.assistant_follows_schedule:
        return False
    if plan.get("swap_frozen") and not basic_mastery_successor(
        plan, room.panel.mastery_tier
    ):
        return False
    countdown = room.panel.countdown
    if countdown is None:
        return False
    # 当前步目标级 = 主面板专精图标（亮 N 颗=专N），读不到回退 target_level
    step_level = room.panel.mastery_tier or None
    if has_planned_supports(plan):
        from arknights_mower.solvers.mastery_support_runtime import recover

        return recover(solver, plan, room)
    from arknights_mower.solvers.mastery import (
        _get_plan_route,
        _schedule_swap_if_needed,
    )

    route = _get_plan_route(plan, step_level)
    scheduled = False
    if route and route.get("operator"):
        operator = route["operator"]
        swap_target = route.get("swap_target")
        support_slot, trainee, _, reliable = _read_slots_checked(solver)
        if reliable:
            from arknights_mower.solvers.mastery_support_state import record_route_work

            record_route_work(plan, step_level, (support_slot, trainee), countdown)
        if reliable and not support_slot:
            # 协助位**可靠地**空着（读失败不算空）→ 确保一条 plan_key=id SWAP
            # 任务现在执行（已有则改到 now）。空位当前效率已知=0，dispatch 时按
            # calc_swap_threshold(0,...) 一步定夺放 operator 还是 swap_target——不再排
            # 独立 fill-{id} 补位任务（补位与半程换人共用一条任务、顺序执行）。
            _upsert_swap_task_now(solver, plan, operator)
            scheduled = True
        elif (
            reliable
            and support_slot
            and support_slot not in (operator, swap_target)
            and _find_swap_task(solver, str(plan["id"])) is None
        ):
            # 陌生人/坐错 → 排纠错任务（纠成 operator；减半与否由 dispatch 时再判）
            # 保护门（2026-08-17）：逻各斯/艾丽妮在协助位（非路线干员/减半对象）
            # 且剩余不足 5h+缓冲 → 不纠不换（她们本身是最优加成；expires_at 已由调用方
            # _update_expiry 刷新），返回 False 让调用方排收取；剩余足够才照常纠错。
            if support_slot in PROTECT_OPERATORS and not route.get("exclude_reducer"):
                remaining = (countdown - datetime.now()).total_seconds() / 60
                buffer_min = route.get("mastery_swap_buffer", 10)
                if remaining < 300 + buffer_min:
                    logger.info(
                        f"[mastery] #107 协助位保护：{support_slot} 剩余不足 "
                        f"{300 + buffer_min} 分钟，不纠错换人，仅刷新时间"
                    )
                    return False
            _schedule_correction_swap(solver, plan, operator)
            scheduled = True
        elif reliable and support_slot == swap_target:
            # 已减半（协助位已是 swap_target）→ 不再排换人，调用方排收取
            return False

    # 纠错任务保持立即执行；普通换人按最新倒计时原位更新时间。
    if scheduled:
        return True
    if _schedule_swap_if_needed(solver, plan, countdown, step_level) is not None:
        logger.info(f"[mastery] #77 重启恢复：补排换人任务 id={plan['id']}")
        scheduled = True
    return scheduled


def _schedule_correction_swap(solver, plan, operator):
    """陌生人协助位纠错——排一条立即执行的 SWAP_SUPPORT 纠错任务。

    派发走 run_swap_support：先纠成路线 operator → 重读倒计时 → calc_swap_threshold
    判值不值得 → 值得才换 swap_target，不值只排收取。任务带 plan_key 去重键
    （与 SWAP 任务同形），reconcile 不重复补排。
    """
    from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes

    task = SchedulerTask(
        time=datetime.now(),
        task_type=TaskTypes.SWAP_SUPPORT,
        meta_data=f"{_plan_label(plan)} 协助位纠错为 {operator}",
    )
    task.plan_key = str(plan["id"])
    solver.tasks.append(task)
    logger.info(
        f"[mastery] #80 陌生人协助位纠错：排换人任务 id={plan['id']} 期望={operator}"
    )


def _upsert_swap_task_now(solver, plan, operator):
    """协助位空着 → 确保一条 plan_key=id SWAP 任务现在执行（已有则改到 now）。

    空位当前效率已知=0，dispatch（run_swap_support）用 calc_swap_threshold(0,...)
    一步定夺放 operator 还是 swap_target——补位与半程换人共用一条 plan_key=id 任务、
    顺序执行，不再排独立 fill-{id} 补位任务（原独立键已删）。
    """
    from arknights_mower.utils.scheduler_task import SchedulerTask, TaskTypes

    meta_data = f"{_plan_label(plan)} 协助位补位为 {operator}"
    task = _find_swap_task(solver, str(plan["id"]))
    if task is None:
        task = SchedulerTask(
            time=datetime.now(),
            task_type=TaskTypes.SWAP_SUPPORT,
            meta_data=meta_data,
        )
        task.plan_key = str(plan["id"])
        solver.tasks.append(task)
    else:
        if getattr(task, "execution_failure", None) or getattr(
            task, "execution_retained", False
        ):
            return
        task.time = datetime.now()
        task.meta_data = meta_data
    logger.info(
        f"[mastery] #101 协助位补位：SWAP 任务改到 now id={plan['id']} 期望={operator}"
    )


def _panel_skill_label(op, skill) -> str:
    """面板干员名 + 技能文本 → 展示技能标签。

    对照 skill_data 解析序号（resolve_panel_skill，数据缓存、热路径复用，成本低）：
    唯一命中 → `{序数}技能·真名`（skill_data 真名，去 OCR 噪声）；解析不出/查无 →
    回退面板原文。
    """
    if not skill:
        return "技能未知"
    if op:
        try:
            idx = resolve_panel_skill(op, skill)
            if idx is not None:
                char_id = _resolve_operator_char_id(op)
                if char_id is not None:
                    from arknights_mower.utils.mastery_recommendation import (
                        get_skill_real_name,
                    )

                    real = get_skill_real_name(char_id, idx)
                    if real:
                        return format_skill_label(idx, real)
        except Exception:
            pass
    return skill


def _occupant_label(panel) -> str:
    """房间里坐着谁（面板读数）：`艾丽妮（三技能·风刃）`；读不到干员名 → ""。

    只认真正读到的面板——空字符串表示「没读到」，不表示「房间里没人」。
    """
    op = panel.operator_name
    if not op:
        return ""
    sk = _panel_skill_label(op, panel.skill_name)
    return f"{op}（{sk}）" if sk != "技能未知" else op


def _occupancy_recheck_label(room) -> str:
    """占用重检（plan_key=None）任务的描述性 meta_data。

    纯描述、不影响逻辑——只写**真正从屏幕上读到**的房间内容，末尾统一跟
    「重读训练室状态」：

    - 读到人 → `艾丽妮（三技能·风刃） 重读训练室状态`
    - 读不到 → `重读训练室状态`

    读不到人是**必然的、预期内的**（219 技能选择页左下角是协助位天赋文本，主面板区
    域在那里本来就不存在），不是 OCR 出错，所以不写「未知干员」之类的话。

    原版把计划自己的干员名/技能名造进面板再拼标签，任务列表会写成
    `结城理（三技能·开辟明日的剑刃） 占用中`——那是计划要练的人，不是房间里的人。

    统一后缀是因为队列里所有重检任务其实是**同一条**：它们都不带计划编号，而
    `_find_plan_task` 比的是「任务类型 + 计划编号」，所以第二条进来只会把第一条改期。
    标签里那个干员名本来就不表示「这条任务针对谁」——谁读到了、因为什么退出，都在
    日志里（`_exit_occupied` / `_log_judgment`）。
    """
    label = _occupant_label(room.panel)
    if not label:
        return "重读训练室状态"
    tier = room.panel.mastery_tier
    if tier:
        label = f"{label} 专{tier}"
    return f"{label} 重读训练室状态"


def _wait_for_training(solver, room):
    """idle×🔴 命中：保持 idle，静默等它练完（重排到倒计时+2min），级联靠后续收取。"""
    countdown = room.panel.countdown
    if countdown is None:
        return
    logger.info(
        f"训练室使用中，计划保持待执行，任务重排到 {countdown + ARRANGING_RETRY_BUFFER}"
    )
    _upsert_skill_upgrade_task(
        solver,
        countdown + ARRANGING_RETRY_BUFFER,
        meta_data=_occupancy_recheck_label(room),
    )


def _notify_blocked(solver, room):
    """① 队列被计划外训练阻塞至X + mower会帮忙收取（各一次）。"""
    from arknights_mower.utils.email import send_message
    from arknights_mower.utils.mastery_db import should_notify

    countdown = room.panel.countdown
    if countdown is None:
        key = "unknown"
        tail = ""
    else:
        key = countdown.strftime("%Y-%m-%d %H:%M:%S")
        tail = f"至 {key}"
    if should_notify("blocked", key):
        op = room.panel.operator_name or "未知干员"
        skill = _panel_skill_label(op, room.panel.skill_name)
        tier = room.panel.mastery_tier
        tier_text = f"专{tier}" if tier else "专精等级未知"
        msg = (
            f"训练室被计划外训练占用{tail}（{op}（{skill}）{tier_text}），"
            "mower 会在其完成后帮忙收取，期间队列保持待执行"
        )
        send_message(msg, subject="训练室被计划外训练占用", level="WARNING")


def _notify_help_collect(solver, room):
    """④ 帮收：非专三收取 + 干员/技能不在计划 → 通知「mower 帮忙收取」（§10.2）。"""
    from arknights_mower.utils.email import send_message
    from arknights_mower.utils.mastery_db import should_notify

    op = room.panel.operator_name or "未知干员"
    key = f"{op}:{room.panel.skill_name or ''}"
    if should_notify("help_collect", key):
        tier = room.panel.mastery_tier
        tier_text = f"专{tier}" if tier else "专精等级未知"
        msg = (
            f"训练室 {op}（{room.panel.skill_name or '技能未知'}）{tier_text} 训练完成，"
            "不在专精计划中，Mower 将尝试收取"
        )
        send_message(msg, subject="计划外训练待收取", level="INFO")


def _notify_protected(solver, room):
    """⑤ 训练室受保护（逻各斯/艾丽妮）、mower 无法开始训练（§10.2）。"""
    from arknights_mower.utils.email import send_message
    from arknights_mower.utils.mastery_db import should_notify

    key = f"{room.support_slot}:{room.train_slot}"
    if should_notify("protected", key):
        msg = (
            f"训练室受保护（协助位 {room.support_slot or '未知'}，"
            f"训练位 {room.train_slot or room.panel.operator_name or '未知'}），"
            "为保留当前训练位干员的专精减半效果，mower 不换出该干员，其他干员的计划保持待执行。"
            "如需更换训练位干员，请先确认放弃减半效果，再手动清空训练室协助位的减半干员；"
            "mower 下次进入训练室确认保护解除后恢复换人。"
        )
        send_message(msg, subject="训练室受保护", level="WARNING")


def _notify_at_target(solver, plan, tier):
    """⑥ 已到target：开始训练时发现技能已到目标档位 → 邮件 + DB 标完成（§10.2）。"""
    from arknights_mower.utils.email import send_message
    from arknights_mower.utils.mastery_db import should_notify

    if should_notify("at_target", str(plan["id"])):
        msg = f"{_plan_label(plan)} 已到目标档位（专{tier}），无需训练，已标记完成"
        send_message(msg, subject="专精目标已达成", level="INFO")


def _promote_plan(solver, plan):
    """恢复流程：计划「插队」到 idle 队列最前。

    先看是否已最前；不是则把最前基准让给本计划、原最前计划们后移一位
    （其他计划优先级按需变动），避免无限负漂移。
    """
    from arknights_mower.utils.mastery_db import get_all_plans, update_plan_priority

    idle = [p for p in get_all_plans() if p["status"] == "idle"]
    if not idle:
        return
    min_p = min(p["priority"] for p in idle)
    if plan["priority"] <= min_p:
        logger.info(f"[mastery] {_plan_label(plan)} 已在 idle 队列最前，无需排前")
        return
    update_plan_priority(plan["id"], min_p)
    for p in idle:
        if p["id"] != plan["id"] and p["priority"] == min_p:
            update_plan_priority(p["id"], p["priority"] + 1)
    logger.info(
        f"[mastery] {_plan_label(plan)} 恢复流程：插队到 idle 队列最前（优先级 {min_p}）"
    )


# --- 收取流程（定死） ---


def _tap_finish_mark(solver):
    """点主页面左下角完成标记（training_completed）进横幅页，兜底旧坐标。

    training_completed 只在训练室主页面、且仅在待收取状态时出现；点了才进横幅页，
    横幅页才有 skill_collect_confirm。旧坐标 (0.05w,0.95h) 实机疑似打不中（
    待实现细节），模板命中时优先。
    """
    pos = solver.find("training_completed")
    if pos:
        solver.tap(pos, interval=0.5)
        return
    solver.tap((solver.recog.w * 0.05, solver.recog.h * 0.95), interval=0.5)


def _save_collect_screenshot(solver):
    if config.conf.save_mastery_screenshots:
        try:
            solver.recog.save_screencap("mastery")
        except (MowerExit, DeviceRecoveryError):
            raise
        except Exception as exc:
            logger.warning(
                f"专精收取截图保存失败：{exc}", extra={"archive_screenshots": False}
            )


def _wait_collect_button(solver, retries=6):
    """等横幅页出现 skill_collect_confirm（领奖/跳动画按钮），返回位置或 None。

    每轮 sleep(1) 刷新截图再找（solver.sleep = 等待 + 刷帧），共 retries 轮。超时后
    识别页面：training_completed 仍可见（还在主页面）说明 _tap_finish_mark 那下没
    点进去 → 重试点一次再等一轮；否则判横幅页按钮认不出，返回 None 交给调用方保守处理。
    """
    for _ in range(retries):
        pos = solver.find("skill_collect_confirm")
        if _ == 0 or pos:
            _save_collect_screenshot(solver)
        if pos:
            return pos
        solver.sleep(1)
    if solver.find("training_completed"):
        _tap_finish_mark(solver)
        for _ in range(retries):
            pos = solver.find("skill_collect_confirm")
            if pos:
                _save_collect_screenshot(solver)
                return pos
            solver.sleep(1)
    return None


def _tap_collect_confirm(solver):
    """收取后点横幅页真确认（skill_collect_confirm）收尾，轮询退场。

    真确认是横幅页按钮 skill_collect_confirm（不是 confirm_train）。先等 1s
    让收取动画稳定再点，防点早漏帧；找不到就不盲点兜底坐标，直接轮询退场。
    """
    solver.sleep(1)
    pos = solver.find("skill_collect_confirm")
    if pos:
        solver.tap(pos, interval=0.5)
    for _ in range(6):
        scene = solver.train_scene()
        if scene in (Scene.TRAIN_MAIN, Scene.INFRA_MAIN):
            return
        solver.sleep(1)


def collect_flow(solver, plan, panel: RoomPanel):
    """定死收取流程。plan 可为 None（未命中纯收取）。返回收集页截图。

    1. 主页面已读（panel，全部信息源）
    2. _tap_finish_mark：点主页面 training_completed → 进横幅页（动画）
    3. _wait_collect_button：等横幅页出现 skill_collect_confirm（sleep(1) 刷新找，
       6 轮；超时识别页面）→ 找到点它跳过动画
    4. sleep(1) → recog.update() → 截图（收集页不读文本）
    5. 档位==专3 → 邮件（截图 + 第1步信息）
    6. 更新状态、7. 点勾确认：由调用方按 C-34 固定顺序执行（先更新状态、后确认）
    """
    from arknights_mower.utils.email import send_message
    from arknights_mower.utils.mastery_db import should_notify

    _tap_finish_mark(solver)
    pos = _wait_collect_button(solver)
    if pos is not None:
        solver.tap(pos, interval=0.5)  # 跳动画
    solver.sleep(1)
    solver.recog.update()
    screenshot = solver.recog.img
    _save_collect_screenshot(solver)

    tier = panel.mastery_tier
    if tier == 3 and plan is not None:
        if should_notify("m3_collect", str(plan["id"])):
            # 技能名用计划真名（面板 OCR 可能带噪声，如「破坏与滋养A」）
            from arknights_mower.solvers.mastery import _plan_char_label

            body = (
                f"{_plan_label(plan)} 专精三级训练完成\n"
                f"干员：{_plan_char_label(plan)}｜技能：{plan['skill_name']}｜档位：专{tier}"
            )
            send_message(
                body,
                subject="专精三级训练完成",
                level="INFO",
                attach_image=screenshot,
            )
    return screenshot


def _reconcile_after_collect(solver, plan, panel: RoomPanel):
    """收取按实读档位结算；同干员可承接减半的下一技能材料就绪时继续。

    实读档位高于目标时保持 idle，不将本次收取记为该计划完成。
    非最终阶段返回当前计划，最终阶段仅返回可承接减半且材料就绪的相邻技能。
    """
    from arknights_mower.utils.mastery_db import update_plan_status

    if plan is None:
        return None
    tier = panel.mastery_tier
    if tier == plan["target_level"]:
        from arknights_mower.utils.mastery_order import halving_successor

        successor = halving_successor(plan, tier)
        logger.info(
            f"{_plan_label(plan)} 专{plan['target_level']} 完成（收集档位 专{tier}）"
        )
        update_plan_status(plan["id"], "completed")
        if successor is not None:
            from arknights_mower.solvers.mastery_support_state import save_runtime
            from arknights_mower.utils.mastery_recommendation import (
                auto_schedule_mastery_tasks,
            )
            from arknights_mower.utils.mastery_support import decode_json

            try:
                previous = decode_json(plan.get("support_runtime")) or {}
                if previous:
                    save_runtime(
                        successor, {**previous, "carry_from_skill": plan["skill_index"]}
                    )
                ready = auto_schedule_mastery_tasks().get("scheduled", [])
                if any(
                    entry["char_id"] == successor["char_id"]
                    and entry["skill_index"] == successor["skill_index"]
                    for entry in ready
                ):
                    _schedule_scan_start(solver, successor)
                    return successor
            except Exception as exc:
                from arknights_mower.utils.csleep import MowerExit
                from arknights_mower.utils.device.recovery import DeviceRecoveryError

                if isinstance(exc, (MowerExit, DeviceRecoveryError)):
                    raise
                logger.warning(f"专精收取已完成，同干员后续技能暂不衔接：{exc}")
        return None
    if tier > plan["target_level"]:
        logger.warning(
            f"{_plan_label(plan)} 收集档位 专{tier} 高于目标专{plan['target_level']}，"
            "不将本次收取记为该计划完成"
        )
    else:
        logger.info(
            f"{_plan_label(plan)} 收集档位 专{tier} < 目标专{plan['target_level']}，继续下一级"
        )
    update_plan_status(plan["id"], "idle")
    return plan


def _collect_plan(solver, plan, room: RoomState):
    """收取、结算并确认，返回续训计划或派发下一就绪技能。"""
    room.collected = True  # 收集后房间物理变空闲（面板全空），gate 据此免重读
    collect_flow(solver, plan, room.panel)
    result = _reconcile_after_collect(solver, plan, room.panel)
    _tap_collect_confirm(solver)
    solver.train_room_state = room
    if result is None:
        _dispatch_after_collect(solver)
    return result


def _collect_silent(solver, room: RoomState, suppress_help=False):
    """未命中计划纯收取：非专三 → 通知④帮收（§5.3）；专三/档位读失败 → 静默。

    守卫用 mastery_tier 自身（像素读取）而非 operator_name（文本 OCR）判可读性：
    待收取语境真实档位必 ≥1，tier 读成 0 = 图标像素读失败 → 不算专三也不算非专三，
    抑制④（否则专三完成会被误发「帮收」）；tier ∈ (1,2) 才发④。
    suppress_help：干员其实在 failed 计划里（failed 待收取不接管），发
    「不在专精计划中」的帮收通知会误导 → 抑制。
    """
    room.collected = True  # 同 _collect_plan，收完即空闲
    if not suppress_help and room.panel.mastery_tier in (1, 2):
        _notify_help_collect(solver, room)
    collect_flow(solver, None, room.panel)
    _tap_collect_confirm(solver)
    solver.train_room_state = room
    _dispatch_after_collect(solver)


def _dispatch_after_collect(solver):
    """收取确认后，用当前库存为下一个就绪技能派发一条开始任务。"""
    if not config.conf.mastery_enabled:
        return
    from arknights_mower.utils.mastery_recommendation import auto_schedule_mastery_tasks

    try:
        ready = auto_schedule_mastery_tasks().get("scheduled", [])
        if ready:
            solver._dispatch_scan_start_tasks(ready)
    except (MowerExit, DeviceRecoveryError):
        raise
    except Exception as exc:
        logger.exception(
            f"专精收取已完成，后续技能派发失败：{exc}",
            extra={"archive_screenshots": False},
        )


def _next_idle_to_start(solver):
    from arknights_mower.utils.mastery_db import get_next_idle_plan

    return get_next_idle_plan()


# --- 状态矩阵更新 ---


def reconcile_and_act(solver, scan_plan=None):
    """共享读取器主入口：进房读全部 + 按状态矩阵更新状态。

    返回 (start_plan, arrange_support, room)：
    - start_plan：需要开始训练的计划（长动作由 SKILL_UPGRADE dispatch 执行），无则 None；
    - arrange_support：是否安排路线 operator（2026-08-17 用户拍板恒 True——「收取→
      下一次开始」边界也照常安排；减半与否由路线 swap_target 决定，不再有减半守卫的
      False）；
    - room：本次进房读取的 RoomState（截图权威）。dispatch 把它传给 _start_new_training，
      开始流程直接复用已读的槽位/面板，不再重复进房、重复开浮窗。
    一次进房做完全部动作；无开始计划时保证离开训练室。

    scan_plan：任务 plan_key 指定的开始计划——任何带 plan_key 的
    SKILL_UPGRADE 任务（扫描开始/收取/重检）都会解析其指定计划；plan_key=None（占用
    重检）无指定计划。空闲×未保护格只在 scan_plan 非 None（且计划仍 idle）时返回该
    计划开始训练，其他情况交还排班。材料判断在扫描时完成（auto_schedule 的 scheduled
    结果），不违背「删材料门控」。
    """
    from arknights_mower.utils.mastery_db import get_active_plan, get_reconcile_plans

    if not config.conf.mastery_enabled:
        return None, True, None
    room = read_room_state(solver, scan_plan=scan_plan)
    solver.train_room_state = room
    active = get_active_plan()
    plans = get_reconcile_plans()
    plan, arrange_support = _reconcile(solver, room, active, plans, scan_plan=scan_plan)
    if plan is None:
        # 各矩阵路径已 back 的不会重复退出；收集后无级联 / 空房无计划时在此退出
        try:
            scene = solver.train_scene()
            if scene in (Scene.TRAIN_MAIN, Scene.TRAIN_FINISH):
                solver.back()
        except Exception:
            pass
    return plan, arrange_support, room


def _reconcile(
    solver, room: RoomState, active, plans, scan_plan=None, defer_collect=False
):
    """状态矩阵。行=DB 状态，列=截图房间状态。

    返回 (start_plan, arrange_support)：start_plan 为需要开始训练的计划或 None；
    arrange_support 是否安排路线 operator（2026-08-17 用户拍板恒 True——「收取→下一
    次开始」边界也照常安排，不再有减半守卫的 False）。

    §4.3 矩阵：待收取/空闲/训练中；OCR 失败 5 次仍不一致 → 保守训练中。
    scan_plan：任务 plan_key 指定的开始计划；None 表示无指定（plan_key=None）。
    defer_collect（方案 C）：排班 gate（reconcile_short）传 True 时待收取格跳过
    「队列已有专精任务」的计划的收集（见 _reconcile_waiting_collect）；dispatch 恒 False。
    """
    from arknights_mower.utils.mastery_db import (
        get_material_waiting_plan,
        update_plan_status,
    )

    if room.slots_reliable:
        from arknights_mower.solvers.mastery_support_state import (
            discard_interrupted_route_work,
        )

        discard_interrupted_route_work(
            (room.support_slot, room.train_slot), active, scan_plan, *plans
        )

    if room.amiya_form_waiting:
        logger.info("阿米娅升变技能尚未确认，本轮跳过训练室操作，下次进房继续检查")
        return None, True

    # arranging × 任何列 → 重置 idle
    if active is not None and active["status"] == "arranging":
        _reset_to_idle(solver, active)
        for plan in plans:
            if plan["id"] == active["id"]:
                plan["status"] = "idle"
        active = None

    if room.read_failed:
        queued_swaps = {
            id(task): task.time
            for task in solver.tasks
            if task.type == TaskTypes.SWAP_SUPPORT
        }
        _restore_unconfirmed_swap(solver, active)
        swaps = [
            (task, queued_swaps.get(id(task)))
            for task in solver.tasks
            if task.type == TaskTypes.SWAP_SUPPORT
        ]
        _log_judgment(solver, room, "ocr_fail", swaps=swaps)
        return None, True

    if room.state == "empty":
        waiting = get_material_waiting_plan(plans)
        if waiting is not None and (
            scan_plan is None or scan_plan["id"] != waiting["id"]
        ):
            logger.info("专精链中途材料不足，保留当前计划，不开始后续计划")
            return None, True
        # ⚪ 空闲：DB active 与截图冲突 → 截图权威重置 idle；受保护 → mower 不能开始。
        if active is not None:
            logger.info(
                f"训练室为空但计划 {active['id']} 显示 {active['status']}，重置 idle 重开"
            )
            update_plan_status(active["id"], "idle")
        if room.protected:
            # 保护始终保留，只允许实读同一训练位干员，不限制技能。
            if (
                scan_plan is not None
                and scan_plan["status"] == "idle"
                and _protected_trainee_matches(scan_plan, room)
            ):
                return scan_plan, True
            idle = _next_idle_to_start(solver)
            if idle is not None:
                # §4.4 保护挡住 mower 自己开始训练 → 通知⑤ + 保持 idle。
                # 不主动轮询：保护解除靠「每次排班进训练室重读重判」（§4.4 解除时机）。
                _notify_protected(solver, room)
            return None, True
        # §5.2 空闲×未保护：scan_plan（任务 plan_key 指定的计划，仍 idle）→ 返回该
        # 开始计划。任何带 plan_key 的 SKILL_UPGRADE 任务（扫描开始/收取/重检）在空闲格
        # 都会返回其指定计划开始（2026-08-14 用户拍板「都去掉」：不再区分
        # 扫描标记；开始/继续一律当场，重启后不再保守等扫描）。
        if scan_plan is not None and scan_plan["status"] == "idle":
            return scan_plan, True
        return None, True

    if room.state == "training":
        return _reconcile_training(solver, room, active, plans)

    return _reconcile_waiting_collect(
        solver, room, active, plans, defer_collect=defer_collect
    )


def _reconcile_training(solver, room, active, plans):
    """§5.2 训练中（倒计时非 0）：
    跟随排班 → 训练位冻结（gate 负责）；未开跟随排班 + 计划匹配 → 静默重读+重排收取
    （保护训练室）；不匹配 → 通知① blocked（不动房间，下次排班再看）。

    采纳倒计时只在 `_can_adopt_expiry` 通过时发生。面板干员名或技能名不可读时，
    保留训练状态和已有任务；训练中的计划缺少换人任务时恢复一次执行意图，执行前重读。
    failed/idle 命中训练 + 面板可读且匹配（倒计时 active 由本函数前提保证）→
    恢复 training（截图为准适用于所有状态），此后进入正常 active×训练中管理。
    """
    hit = _match_plan(plans, room)
    if active is not None:
        if _can_adopt_expiry(active, room):
            plan_key = str(active["id"])
            previous_swap = _find_swap_task(solver, plan_key)
            original_time = previous_swap.time if previous_swap is not None else None
            _refresh_training_plan(solver, active, room)
            swap = _find_swap_task(solver, plan_key)
            swaps = (
                ((swap, original_time if swap is previous_swap else None),)
                if swap is not None
                else ()
            )
            _log_judgment(solver, room, "training", "核对专精到期时间", swaps=swaps)
            return None, True
        if not _plan_matches_room(active, room):
            # 干员/技能可读但不匹配 → 假记录 → 重置 + 通知②
            _reset_fake(solver, active, room)
        else:
            _restore_unconfirmed_swap(solver, active)
            logger.debug("训练室占用但面板不可读，不采纳倒计时，保留待核验的换人任务")
            return None, True

    if hit is not None:
        if hit["status"] in ("failed", "idle"):
            if room.panel.countdown is not None and _can_recover_plan(hit, room):
                # 截图为准——failed/idle 计划对应干员正在训练（面板干员名可读且
                # 技能被解析器无歧义命中计划技能 + 倒计时 active）→ 恢复 training，
                # 进入正常 active×训练中管理（换人/收取，_refresh_training_plan）。
                _recover_to_training(solver, hit, room)
                _refresh_training_plan(solver, hit, room)
            else:
                # 恢复门不通过（B8 稳为先，技能解析不可靠/倒计时不可读）→ 不误恢复；
                # 技能可读时保留原重检（练完由 dispatch/gate 收），不可读静默等待。
                if room.panel.skill_name:
                    _wait_for_training(solver, room)
                else:
                    logger.debug("命中计划但技能不可读，不恢复、不排重检，静默等待")
            return None, True
        if _can_adopt_expiry(hit, room):
            # hit 为另一条 active 状态计划（active 重置后），面板可读且匹配 → 采纳
            _refresh_training_plan(solver, hit, room)
            return None, True
        # hit 技能名不可读 → 不采纳（不判计划外、不重检），静默等待
        logger.debug("命中计划但面板技能不可读，不采纳倒计时，静默等待")
        return None, True

    if room.panel.operator_name:
        # 计划外训练 → 通知① + B1 未来重检（倒计时结束 + 缓冲），否则 dispatch
        # 删除当前任务后队列空，计划外训练要等到下次排班进房才被注意到。
        # _upsert_skill_upgrade_task 按 plan_key 去重，多轮不新增。
        _notify_blocked(solver, room)
        countdown = room.panel.countdown
        if countdown is not None:
            _wait_for_training(solver, room)
        else:
            _upsert_skill_upgrade_task(
                solver,
                datetime.now() + ARRANGING_RETRY_BUFFER,
                meta_data=_occupancy_recheck_label(room),
            )
    else:
        # 干员名不可读（B8）：不判计划外、不排重检，静默等排班下次自然进房重读
        logger.debug("训练室占用但面板干员名不可读，不排重检，静默等待")
    return None, True


def _reconcile_waiting_collect(solver, room, active, plans, defer_collect=False):
    """§5.3 待收取（00:00:00）7 格动作：图标（专三/非专三）× 协助位（逻各斯/艾丽妮）× 计划。

    返回 (start_plan, arrange_support)。「可排班/不可排班」由 gate 读 room.protected 决定；
    §5.2 空闲保护（训练位有人+有专一/专二）由 read_room_state 预先算好 protected。

    defer_collect（方案 C）：排班 gate（reconcile_short）传 True——命中计划且队列
    已有任一 SKILL_UPGRADE 任务时跳过本次收集，留给队列任务收（任何 dispatch 进房都
    会收待收取格，收完被消费 → 无残留任务）；队列空（如缓存清零重启丢了）→ 照常收集
    （恢复兜底）。专三同样纳入 skip（2026-08-14 用户撤回例外：gate 不抢收，由任务收完
    训练室再回归排班）。dispatch（reconcile_and_act）defer 恒 False 永不跳过。
    """
    hit = (
        next(
            (
                p
                for p in plans
                if p["status"] != "completed" and _can_recover_plan(p, room)
            ),
            None,
        )
        if room.protected
        else _match_plan(plans, room)
    )
    suppress_help = False
    if hit is not None and hit["status"] == "failed":
        # failed 计划不在收取阶段接管——训练中已按截图恢复 training；收取阶段
        # 若仍 failed（恢复错过了训练期），保持静默收取、不按该计划记进度/续训（避免
        # 无材料强开下一级、把他人训练误记为计划进度），由扫描 retry_failed_plans 兜底。
        # 干员确实在 failed 计划里，「不在专精计划中」的帮收通知会误导 → 抑制④。
        suppress_help = True
        hit = None
    tier = room.panel.mastery_tier
    # 日志用真实保护状态（_compute_protected 已按档位/状态算好）：专三待收取即使协助位
    # 是逻各斯/艾丽妮也不保护（§5.3 第1格），只看协助位会误报保护=True。
    protective = room.protected

    # 截图权威：DB active 与待收取房内干员不一致 → 假记录重置
    if active is not None and not _plan_matches_room(active, room):
        _reset_fake(solver, active, room)
        active = None
    if (
        hit is None
        and active is not None
        and _plan_matches_room(active, room)
        and (not protective or _can_recover_plan(active, room))
    ):
        # 干员名/技能名 OCR 不可读时 _match_plan 判不了命中，但 active 计划视为
        # 匹配（稳为先，铁律），照常更新状态后收取——否则 active 计划会永远停在 training
        hit = active

    if defer_collect and hit is not None and _queue_has_mastery_task(solver):
        _log_judgment(
            solver,
            room,
            "waiting_collect",
            "队列已有专精任务，跳过本次收集（留给任务收）",
            计划=hit["id"],
            协助位=room.support_slot,
            保护=protective,
        )
        return None, True

    if tier == 3:
        # 专三：正常收取 → 邮件③（截图）→ 无论如何不保护 → 可排班
        _log_judgment(
            solver,
            room,
            "waiting_collect",
            "专三完成，正常收取",
            协助位=room.support_slot,
            保护=protective,
        )
        if hit is not None:
            return _collect_plan(solver, hit, room), True
        _collect_silent(solver, room)
        return None, True

    if hit is not None:
        # 收取后按实读档位继续本技能或符合条件的同干员下一技能。
        # 开始时按路线安排协助位，继承减半由实读身份和出勤记录确认。
        _log_judgment(
            solver,
            room,
            "waiting_collect",
            "都在计划，恢复流程（收取→排前→idle→当场开）",
            协助位=room.support_slot,
            保护=protective,
        )
        plan = _collect_plan(solver, hit, room)
        if plan is not None and plan["id"] == hit["id"]:
            _promote_plan(solver, plan)  # 非专三继续本级 → 排前
            return plan, True
        # 最终阶段仅衔接材料就绪且可承接减半的同干员技能。
        return plan, True

    # 干员不在计划 / 干员在技能不在：收取 + 通知④帮收（非专三，无论保护与否）
    _log_judgment(
        solver,
        room,
        "waiting_collect",
        "非专三不在计划，帮收（通知④）",
        协助位=room.support_slot,
        保护=protective,
    )
    _collect_silent(solver, room, suppress_help=suppress_help)
    return None, True


def reconcile_short(solver, room_state: RoomState, defer_collect=False):
    """排班路径顺路短动作：核实/帮收/重置/更新状态，不开始训练、不退出房间。

    供 agent_arrange_room 的 gate 在所有房间状态上调用（gate L0 先读再判：
    空闲格也据截图修正 DB）；开始训练（长动作）留给 SKILL_UPGRADE dispatch。
    退出训练室由调用方（gate）统一负责。

    defer_collect（方案 C）：gate 传 True——待收取格跳过「队列已有专精任务」的
    收集，留给队列任务收；dispatch 不经由本函数。

    返回 room_state.collected：gate 用「是否收集」代替收集后重读 read_room_state。
    """
    from arknights_mower.utils.mastery_db import get_active_plan, get_reconcile_plans

    start_plan, _ = _reconcile(
        solver,
        room_state,
        get_active_plan(),
        get_reconcile_plans(),
        defer_collect=defer_collect,
    )
    if start_plan is not None:
        _schedule_scan_start(solver, start_plan)
    return room_state.collected
